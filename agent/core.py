import json
import os
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "codesage.settings")

import django
from django.apps import apps
from django.conf import settings
from google import genai
from google.genai import types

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
from agent.tools.registry import GEMINI_TOOLS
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
        self.client = genai.Client(api_key=settings.GEMINI_API_KEY)

    def run(self) -> str:
        """Main agentic loop. Called by the Celery task."""
        client = GitHubClient()
        self.repo_path = client.clone_or_refresh(self.session.repo.url)
        system_prompt = self._build_system_prompt()
        messages = [
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=self.session.question)],
            )
        ]

        while self.step < self.MAX_STEPS:
            response = self._call_llm(messages, system_prompt)
            final = self._extract_final_answer(response)
            if final:
                if self.session.total_tool_calls >= 2:
                    self._persist_final_answer(final)
                    return final.get("answer", "")
                messages.append(response.candidates[0].content)
                messages.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    "[SYSTEM] final_answer cannot be accepted yet. Make at least "
                                    "2 substantive tool calls before final_answer."
                                )
                            )
                        ],
                    )
                )
                self.step += 1
                self._check_budget(messages)
                continue

            tool_results = self._process_tool_calls(response)
            messages.append(response.candidates[0].content)
            if self._soft_warning_injected:
                tool_results.append(
                    types.Part.from_text(
                        text=(
                            "[SYSTEM] Token budget is 75% used. Prioritize synthesis and "
                            "call final_answer soon."
                        )
                    )
                )
                self._soft_warning_injected = False
            messages.append(types.Content(role="tool", parts=tool_results))

            self.step += 1
            self._check_budget(messages)

        return self._force_summarize(messages, system_prompt)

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

    def _call_llm(self, messages, system_prompt):
        for attempt in range(3):
            try:
                return self.client.models.generate_content(
                    model="gemini-2.0-flash",
                    contents=messages,
                    config=types.GenerateContentConfig(
                        tools=GEMINI_TOOLS,
                        system_instruction=system_prompt,
                        temperature=0.1,
                        max_output_tokens=2048,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(
                            disable=True
                        ),
                    ),
                )
            except Exception as exc:
                if "429" in str(exc) and attempt < 2:
                    time.sleep(4 * (attempt + 1))
                    continue
                raise

    def _extract_final_answer(self, response) -> dict | None:
        for part in response.candidates[0].content.parts:
            function_call = getattr(part, "function_call", None)
            if function_call and function_call.name == "final_answer":
                return dict(function_call.args)
        return None

    def _process_tool_calls(self, response) -> list:
        results = []
        for part in response.candidates[0].content.parts:
            function_call = getattr(part, "function_call", None)
            if not function_call:
                continue

            tool_name = function_call.name
            args = dict(function_call.args)
            args_hash = hash(json.dumps(args, sort_keys=True))
            dedup_key = (tool_name, args_hash)
            if dedup_key in self.visited_tools:
                result = {"error": f"Duplicate call to {tool_name} with same args."}
                results.append(self._tool_response(tool_name, result))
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
            results.append(self._tool_response(tool_name, result))
        return results

    def _tool_response(self, tool_name: str, result: dict):
        return types.Part.from_function_response(
            name=tool_name,
            response=result,
        )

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
        self.session.answer_confidence = final.get("confidence", ResearchSession.Confidence.UNKNOWN)
        self.session.primary_references = final.get("references", [])
        self.session.save(
            update_fields=["final_answer", "answer_confidence", "primary_references"]
        )

    def _check_budget(self, messages) -> None:
        approx_tokens = sum(len(str(message)) // 4 for message in messages)
        self.session.prompt_tokens_used = approx_tokens
        self.session.save(update_fields=["prompt_tokens_used"])
        if approx_tokens > self.TOKEN_BUDGET:
            raise TokenBudgetExceeded("Token budget exceeded")
        if approx_tokens > self.SOFT_WARNING:
            self._soft_warning_injected = True

    def _force_summarize(self, messages, system_prompt) -> str:
        messages.append(
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text=(
                            "[SYSTEM] You have reached the step limit. Based on everything found so far, "
                            "call final_answer immediately with your best answer. Do not make more "
                            "exploratory tool calls."
                        )
                    )
                ],
            )
        )
        response = self._call_llm(messages, system_prompt)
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
