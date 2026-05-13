import json
import os
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "codesage.settings")

import django
from django.apps import apps
from django.conf import settings
from openai import OpenAI

if not apps.ready:
    django.setup()

from agent.github_client import GitHubClient
from agent.tools.code_tools import (
    get_file_summary,
    get_repo_structure,
    list_files,
    read_file,
    search_code,
)
from agent.tools.db_tools import (
    get_prior_findings,
    get_visited_files,
    list_past_sessions,
    log_tool_call,
    save_finding,
)
from agent.tools.registry import TOOL_SCHEMAS
from research.models import Finding, ResearchSession


class TokenBudgetExceeded(Exception):
    pass


class ResearchAgent:
    MAX_STEPS = settings.MAX_AGENT_STEPS
    TOKEN_BUDGET = settings.TOKEN_BUDGET
    SOFT_WARNING = int(settings.TOKEN_BUDGET * 0.75)

    def __init__(self, session: ResearchSession):
        self.session = session
        self.repo_path = None
        self.visited_tools = {}
        self.step = 0
        self._soft_warning_injected = False
        self.client = OpenAI(
            api_key=settings.OPENROUTER_API_KEY,
            base_url="https://openrouter.ai/api/v1",
        )

    def run(self) -> str:
        """Main agentic loop. Called by the Celery task."""
        client = GitHubClient()
        self.repo_path = client.clone_or_refresh(self.session.repo.url)
        system_prompt = self._build_system_prompt()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": self.session.question},
        ]

        while self.step < self.MAX_STEPS:
            messages = self._trim_messages(messages)
            response = self._call_llm(messages)
            final = self._extract_final_answer(response)
            if final:
                if self.session.total_tool_calls >= 2:
                    self._persist_final_answer(final)
                    return final.get("answer", "")

                messages.append(self._assistant_message_from_response(response))
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "[SYSTEM] final_answer cannot be accepted yet. Make at least "
                            "2 substantive tool calls before final_answer."
                        ),
                    }
                )
                self.step += 1
                self._check_budget(messages)
                continue

            tool_results = self._process_tool_calls(response)
            messages.append(self._assistant_message_from_response(response))
            if self._soft_warning_injected:
                tool_results.append(
                    {
                        "tool_call_id": "__system_warning__",
                        "role": "tool",
                        "content": json.dumps(
                            {
                                "warning": (
                                    "Token budget is 75% used. Prioritize synthesis and "
                                    "call final_answer soon."
                                )
                            }
                        ),
                    }
                )
                self._soft_warning_injected = False
            messages.extend(tool_results)

            self.step += 1
            self._check_budget(messages)

        return self._force_summarize(messages)

    def _build_system_prompt(self) -> str:
        repo = self.session.repo
        prior_count = Finding.objects.filter(repo=repo).exclude(session=self.session).count()

        prior_section = ""
        if prior_count > 0:
            findings = (
                Finding.objects.filter(repo=repo)
                .exclude(session=self.session)
                .order_by("-relevance_score")[:15]
            )
            self.session.prior_findings_used = True
            self.session.prior_findings_count = prior_count
            self.session.save(update_fields=["prior_findings_used", "prior_findings_count"])

            finding_lines = [
                f"  - {finding.file_path} (score: {finding.relevance_score:.2f}): "
                f"{finding.note[:100]}"
                for finding in findings
            ]
            prior_section = (
                f"\nPRIOR KNOWLEDGE BRIEF ({prior_count} findings from "
                f"{repo.session_count} past session(s)):\n"
                + "\n".join(finding_lines)
                + "\n\nCall get_prior_findings() first for complete details.\n"
            )

        structure = get_repo_structure(self.repo_path) if self.repo_path else {"structure": ""}

        return f"""You are CodeSage, an expert codebase research agent.

REPOSITORY: {repo.owner}/{repo.name}
Language: {repo.primary_language} | Stars: {repo.stars:,}
{prior_section}
TOP-LEVEL STRUCTURE:
{structure["structure"]}

INSTRUCTIONS:
1. Start with get_prior_findings() if prior knowledge exists.
2. Use get_file_summary() BEFORE read_file() to check relevance cheaply.
3. Call save_finding() every time you locate a relevant code location.
4. Use search_code() to find specific function/class names.
5. When you have enough information, call final_answer() with your complete answer and file references.
6. Minimum 2 tool calls before final_answer.
7. Be specific: reference exact file paths, function names, and line numbers.
"""

    def _call_llm(self, messages):
        messages = self._trim_messages(messages)
        for attempt in range(3):
            try:
                response = self.client.chat.completions.create(
                    model="meta-llama/llama-3.3-70b-instruct:free",
                    messages=messages,
                    tools=TOOL_SCHEMAS,
                    tool_choice="auto",
                    temperature=0.1,
                    max_tokens=2048,
                )
                time.sleep(3)
                return response
            except Exception as exc:
                if "429" in str(exc) and attempt < 2:
                    time.sleep(4 * (attempt + 1))
                    continue
                raise

    def _trim_messages(self, messages):
        if len(messages) <= 7:
            return messages

        system_message = messages[0]
        tail = messages[-6:]
        return [system_message, *tail]

    def _assistant_message_from_response(self, response):
        message = response.choices[0].message
        tool_calls = getattr(message, "tool_calls", None) or []
        payload = {
            "role": "assistant",
            "content": getattr(message, "content", None),
        }
        if tool_calls:
            payload["tool_calls"] = [
                {
                    "id": tool_call.id,
                    "type": tool_call.type,
                    "function": {
                        "name": tool_call.function.name,
                        "arguments": tool_call.function.arguments,
                    },
                }
                for tool_call in tool_calls
            ]
        return payload

    def _extract_final_answer(self, response) -> dict | None:
        message = response.choices[0].message
        for tool_call in getattr(message, "tool_calls", None) or []:
            if tool_call.function.name == "final_answer":
                return self._parse_tool_arguments(tool_call.function.arguments)
        return None

    def _parse_tool_arguments(self, arguments):
        if isinstance(arguments, dict):
            return arguments
        if arguments in (None, ""):
            return {}
        return json.loads(arguments)

    def _process_tool_calls(self, response) -> list:
        results = []
        message = response.choices[0].message
        for tool_call in getattr(message, "tool_calls", None) or []:
            tool_name = tool_call.function.name
            args = self._parse_tool_arguments(tool_call.function.arguments)
            args_hash = hash(json.dumps(args, sort_keys=True))
            dedup_key = (tool_name, args_hash)
            if dedup_key in self.visited_tools:
                result = {"error": f"Duplicate call to {tool_name} with same args."}
                results.append(self._tool_response(tool_call.id, result))
                continue
            self.visited_tools[dedup_key] = True

            started = time.time()
            try:
                result = self._dispatch_tool(tool_name, args)
                success = True
                error = ""
            except Exception as exc:
                result = {"error": str(exc)}
                success = False
                error = str(exc)
            latency_ms = int((time.time() - started) * 1000)

            output_text = json.dumps(result, default=str)
            log_tool_call(
                session_id=self.session.id,
                tool_name=tool_name,
                input_args=args,
                output_summary=output_text[:500],
                output_full=output_text,
                tokens=len(output_text) // 4,
                latency_ms=latency_ms,
                step_number=self.step + 1,
                success=success,
                error=error,
            )

            self.session.total_tool_calls += 1
            if tool_name == "read_file":
                self.session.files_read += 1
            self.session.save(update_fields=["total_tool_calls", "files_read"])
            results.append(self._tool_response(tool_call.id, result))
        return results

    def _tool_response(self, tool_call_id: str, result: dict):
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": json.dumps(result, default=str),
        }

    def _dispatch_tool(self, tool_name: str, args: dict) -> dict:
        session_id = self.session.id
        repo_path = self.repo_path
        dispatch = {
            "list_files": lambda: list_files(repo_path, **args),
            "read_file": lambda: read_file(repo_path, **args),
            "search_code": lambda: search_code(repo_path, **args),
            "get_file_summary": lambda: get_file_summary(repo_path, **args),
            "get_repo_structure": lambda: get_repo_structure(repo_path),
            "get_prior_findings": lambda: get_prior_findings(session_id, **args),
            "save_finding": lambda: save_finding(session_id, **args),
            "list_past_sessions": lambda: list_past_sessions(session_id),
            "get_visited_files": lambda: get_visited_files(session_id),
        }
        if tool_name not in dispatch:
            return {"error": f"Unknown tool: {tool_name}"}
        return dispatch[tool_name]()

    def _persist_final_answer(self, final: dict) -> None:
        self.session.final_answer = final.get("answer", "")
        self.session.answer_confidence = final.get(
            "confidence", ResearchSession.Confidence.UNKNOWN
        )
        self.session.primary_references = final.get("references", [])
        self.session.save(
            update_fields=["final_answer", "answer_confidence", "primary_references"]
        )

    def _check_budget(self, messages) -> None:
        approx_tokens = sum(len(json.dumps(message, default=str)) // 4 for message in messages)
        self.session.prompt_tokens_used = approx_tokens
        self.session.save(update_fields=["prompt_tokens_used"])
        if approx_tokens > self.TOKEN_BUDGET:
            raise TokenBudgetExceeded("Token budget exceeded")
        if approx_tokens > self.SOFT_WARNING:
            self._soft_warning_injected = True

    def _force_summarize(self, messages) -> str:
        messages = self._trim_messages(messages)
        messages.append(
            {
                "role": "user",
                "content": (
                    "[SYSTEM] You have reached the step limit. Based on everything found so far, "
                    "call final_answer immediately with your best answer. Do not make more "
                    "exploratory tool calls."
                ),
            }
        )
        response = self._call_llm(messages)
        final = self._extract_final_answer(response)
        if final:
            final["confidence"] = final.get("confidence") or ResearchSession.Confidence.LOW
            self._persist_final_answer(final)
            return final.get("answer", "")
        fallback = "Research session reached its step limit. Partial findings are available."
        self._persist_final_answer(
            {"answer": fallback, "confidence": ResearchSession.Confidence.LOW, "references": []}
        )
        return fallback
