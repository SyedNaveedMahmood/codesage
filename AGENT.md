# AGENT.md
## CodeSage — Codebase Research Agent
**Purpose:** Instructions for an AI coding agent (Codex, Claude Code, Cursor, Copilot) to implement this project autonomously.  
**Read PRD.md, TRD.md, BACKEND_SCHEMA.md, and PROGRAM_FLOW.md first.**

---

## Your Mission

Build a fully working Django REST API that powers an AI agent which researches GitHub repositories and answers technical questions about them. The system must persist all session data to PostgreSQL and use Gemini 2.0 Flash (free) as the LLM with native function calling.

**Non-negotiable constraints:**
- Django 5.x + DRF only (no FastAPI, no Flask)
- PostgreSQL via Django ORM only (no raw SQL)
- Gemini 2.0 Flash via `google-generativeai` SDK (free API key from aistudio.google.com)
- Celery + Redis for async task execution
- All API keys come from `.env` — never hardcoded

---

## Implementation Order

**Follow this order exactly. Each step has a verification gate before proceeding.**

### Step 1: Project Scaffold

```bash
django-admin startproject codesage .
python manage.py startapp research
mkdir -p agent/tools scripts tests
```

Create `codesage/celery.py`:
```python
import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'codesage.settings')
app = Celery('codesage')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
```

Add to `codesage/__init__.py`:
```python
from .celery import app as celery_app
__all__ = ('celery_app',)
```

Install requirements:
```
django>=5.0
djangorestframework
celery[redis]
redis
google-generativeai
PyGithub
gitpython
python-decouple
psycopg2-binary
tiktoken
pydantic>=2.0
pytest
pytest-django
```

**GATE:** `python manage.py check` passes with zero errors.

---

### Step 2: Settings

In `codesage/settings.py`, configure:

```python
from decouple import config

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'research',
]

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': config('DB_NAME', default='codesage'),
        'USER': config('DB_USER', default='codesage'),
        'PASSWORD': config('DB_PASSWORD', default='codesage'),
        'HOST': config('DB_HOST', default='localhost'),
        'PORT': config('DB_PORT', default='5432'),
    }
}

CELERY_BROKER_URL = config('REDIS_URL', default='redis://localhost:6379/0')
CELERY_RESULT_BACKEND = config('REDIS_URL', default='redis://localhost:6379/0')
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_TIME_LIMIT = 600
CELERY_TASK_SOFT_TIME_LIMIT = 540
CELERY_WORKER_CONCURRENCY = 4

REST_FRAMEWORK = {
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
}

GEMINI_API_KEY = config('GEMINI_API_KEY')
GITHUB_TOKEN = config('GITHUB_TOKEN', default='')
REPO_CLONE_DIR = config('REPO_CLONE_DIR', default='/tmp/codesage_repos')
MAX_AGENT_STEPS = config('MAX_AGENT_STEPS', default=25, cast=int)
TOKEN_BUDGET = config('TOKEN_BUDGET', default=80000, cast=int)
```

**GATE:** `python manage.py check --database default` passes.

---

### Step 3: Models (research/models.py)

Implement all four models exactly as specified in BACKEND_SCHEMA.md:
- `Repository`
- `ResearchSession` (with `Status` and `Confidence` TextChoices)
- `Finding` (dual FK to session AND repo)
- `ToolCallLog`

**Critical details:**
- All primary keys are UUIDField with `default=uuid.uuid4, editable=False`
- `ResearchSession` has `primary_references = models.JSONField(default=list)`
- `Finding` has BOTH `session` FK and `repo` FK
- All timestamp fields use `auto_now_add` or `null=True, blank=True` as specified
- Add `__str__` methods to all models
- Add `Meta.ordering` and `Meta.indexes` as specified

Add `post_save` signals to increment denormalized counters:
```python
from django.db.models.signals import post_save
from django.dispatch import receiver

@receiver(post_save, sender=ResearchSession)
def update_repo_session_count(sender, instance, created, **kwargs):
    if created:
        Repository.objects.filter(pk=instance.repo_id).update(
            session_count=models.F('session_count') + 1
        )

@receiver(post_save, sender=Finding)
def update_repo_finding_count(sender, instance, created, **kwargs):
    if created:
        Repository.objects.filter(pk=instance.repo_id).update(
            total_findings=models.F('total_findings') + 1
        )
```

Run migrations:
```bash
python manage.py makemigrations research
python manage.py migrate
```

**GATE:** `python manage.py shell -c "from research.models import Repository; print(Repository.objects.count())"` prints `0` without error.

---

### Step 4: GitHub Client (agent/github_client.py)

```python
import os
import subprocess
from pathlib import Path
from datetime import datetime, timedelta
from django.conf import settings
import github  # PyGithub

class GitHubClient:
    def __init__(self):
        self.clone_dir = Path(settings.REPO_CLONE_DIR)
        self.clone_dir.mkdir(parents=True, exist_ok=True)
        token = settings.GITHUB_TOKEN
        self.gh = github.Github(token) if token else github.Github()
    
    def parse_repo_url(self, url: str) -> tuple[str, str]:
        """Extract (owner, name) from GitHub URL."""
        url = url.rstrip('/').replace('.git', '')
        parts = url.split('github.com/')[-1].split('/')
        return parts[0], parts[1]
    
    def get_repo_metadata(self, repo_url: str) -> dict:
        """Fetch repo info from GitHub API."""
        owner, name = self.parse_repo_url(repo_url)
        repo = self.gh.get_repo(f"{owner}/{name}")
        languages = repo.get_languages()
        total = sum(languages.values()) or 1
        return {
            'name': repo.name,
            'owner': owner,
            'default_branch': repo.default_branch,
            'primary_language': repo.language or '',
            'language_breakdown': {k: round(v/total*100, 1) for k, v in languages.items()},
            'stars': repo.stargazers_count,
            'description': repo.description or '',
        }
    
    def clone_or_refresh(self, repo_url: str) -> Path:
        """
        Clone to /tmp/codesage_repos/{owner}_{name}/.
        Reuse if < 24h old. Pull if older.
        """
        owner, name = self.parse_repo_url(repo_url)
        dest = self.clone_dir / f"{owner}_{name}"
        
        if dest.exists():
            # Check age
            mtime = datetime.fromtimestamp(dest.stat().st_mtime)
            if datetime.now() - mtime < timedelta(hours=24):
                return dest  # Reuse
            else:
                subprocess.run(['git', '-C', str(dest), 'pull', '--quiet'], 
                             timeout=60, check=False)
                return dest
        
        subprocess.run(
            ['git', 'clone', '--depth=1', '--quiet', repo_url, str(dest)],
            timeout=120, check=True
        )
        return dest
```

**GATE:** `python -c "from agent.github_client import GitHubClient; c = GitHubClient(); print(c.parse_repo_url('https://github.com/tiangolo/fastapi'))"` prints `('tiangolo', 'fastapi')`.

---

### Step 5: Tool Registry (agent/tools/registry.py)

Define all tool schemas as Gemini `FunctionDeclaration` objects. Import `google.generativeai.protos` for type definitions.

```python
import google.generativeai as genai

# Define each tool as a dict (Gemini SDK accepts dicts too)
TOOL_SCHEMAS = [
    {
        "name": "list_files",
        "description": "List files in a directory of the repository.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path relative to repo root"},
                "pattern": {"type": "string", "description": "Optional glob pattern, e.g. '*.py'"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "read_file",
        "description": "Read file content. Files over 300 lines are chunked — check has_more in response.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "description": "1-indexed start line (default: 1)"},
                "end_line": {"type": "integer", "description": "1-indexed end line (default: 300)"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "search_code",
        "description": "Search for a string or pattern across all files in the repository using grep.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search term or pattern"},
                "file_pattern": {"type": "string", "description": "Optional file glob, e.g. '*.py'"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "get_file_summary",
        "description": "Get an AST-based structural summary of a Python file: classes, functions, imports. Much cheaper than read_file. Always call this before read_file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "get_repo_structure",
        "description": "Get the top-level directory structure of the repository (2 levels deep).",
        "parameters": {"type": "object", "properties": {}}
    },
    {
        "name": "get_prior_findings",
        "description": "Retrieve findings from past research sessions on this repository. Call this FIRST if prior sessions exist.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max findings to return (default: 20)"}
            }
        }
    },
    {
        "name": "save_finding",
        "description": "Save a relevant code discovery to the database.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "note": {"type": "string", "description": "Why this location is relevant to the question"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
                "function_name": {"type": "string"},
                "class_name": {"type": "string"},
                "relevance_score": {"type": "number", "description": "0.0 to 1.0"}
            },
            "required": ["file_path", "note"]
        }
    },
    {
        "name": "list_past_sessions",
        "description": "List questions previously asked about this repository.",
        "parameters": {"type": "object", "properties": {}}
    },
    {
        "name": "get_visited_files",
        "description": "Get list of files already read in this session (to avoid re-reading).",
        "parameters": {"type": "object", "properties": {}}
    },
    {
        "name": "final_answer",
        "description": "Submit your final answer. This TERMINATES the research session. Call only when you have enough information to give a complete, accurate answer.",
        "parameters": {
            "type": "object",
            "properties": {
                "answer": {"type": "string", "description": "Complete answer to the user's question"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "references": {
                    "type": "array",
                    "description": "Key files/functions that support the answer",
                    "items": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string"},
                            "start_line": {"type": "integer"},
                            "end_line": {"type": "integer"},
                            "note": {"type": "string"}
                        }
                    }
                }
            },
            "required": ["answer", "confidence", "references"]
        }
    }
]

GEMINI_TOOLS = [genai.protos.Tool(
    function_declarations=[
        genai.protos.FunctionDeclaration(**tool) for tool in TOOL_SCHEMAS
    ]
)]
```

---

### Step 6: Code Tools (agent/tools/code_tools.py)

Implement all code exploration functions. Key contracts:

```python
from pathlib import Path
import ast, subprocess, json

def list_files(repo_path: Path, path: str, pattern: str = None) -> dict:
    """Returns {'files': [...], 'directories': [...], 'total_count': N}"""

def read_file(repo_path: Path, path: str, start_line: int = 1, end_line: int = 300) -> dict:
    """
    Returns {'content': str, 'start_line': int, 'end_line': int, 
             'has_more': bool, 'next_start': int, 'total_lines': int}
    Safety: resolve path, ensure it's within repo_path (no traversal).
    Encoding: open with errors='replace' to handle binary/encoding issues.
    """

def search_code(repo_path: Path, query: str, file_pattern: str = "*.py") -> dict:
    """
    Returns {'matches': [{'file': str, 'line': int, 'content': str, 
                          'context_before': str, 'context_after': str}], 
             'total': int}
    Use subprocess(['grep', '-rn', '--include=pattern', '-B', '2', '-A', '2', query, str(repo_path)])
    timeout=10s. Max 50 matches.
    """

def get_file_summary(repo_path: Path, path: str) -> dict:
    """
    AST parse → {'classes': [{'name': str, 'methods': [...]}], 
                 'functions': [...], 'imports': [...], 'docstring': str}
    On parse failure: fall back to regex extraction of def/class/import lines.
    """

def get_repo_structure(repo_path: Path) -> dict:
    """
    Walk 2 levels deep. Skip: .git, __pycache__, node_modules, .venv
    Returns {'structure': str}  (formatted tree string)
    """
```

**GATE:** Unit test each function against a known repo (clone `https://github.com/kennethreitz/requests` or use any small public repo).

---

### Step 7: DB Tools (agent/tools/db_tools.py)

```python
# All functions receive session_id as parameter, look up the session

def save_finding(session_id, file_path, note, start_line=None, end_line=None, 
                  function_name='', class_name='', relevance_score=0.5) -> dict:
    """Creates Finding record. Returns {'finding_id': str, 'saved': True}"""

def get_prior_findings(session_id, limit=20) -> dict:
    """
    Query Finding.objects.filter(repo=session.repo).order_by('-relevance_score')[:limit]
    Returns {'findings': [...], 'count': N, 'repos_sessions_total': M}
    """

def list_past_sessions(session_id) -> dict:
    """
    Query ResearchSession.objects.filter(repo=session.repo, status='complete')
    Returns {'sessions': [{'question': ..., 'created_at': ..., 'answer_summary': first-200-chars}]}
    """

def get_visited_files(session_id) -> dict:
    """
    Query ToolCallLog.objects.filter(session=session, tool_name='read_file')
    Extract unique file paths from input_args
    Returns {'visited_files': [...]}
    """

def log_tool_call(session_id, tool_name, input_args, output_summary, 
                   output_full='', tokens=0, latency_ms=0, step_number=0, 
                   success=True, error='') -> None:
    """Creates ToolCallLog record. Called internally by the tool router."""
```

---

### Step 8: Agent Core (agent/core.py)

This is the most important file. Implement the `ResearchAgent` class:

```python
import google.generativeai as genai
from django.conf import settings
from .tools.code_tools import list_files, read_file, search_code, get_file_summary, get_repo_structure
from .tools.db_tools import save_finding, get_prior_findings, list_past_sessions, get_visited_files, log_tool_call
from .tools.registry import GEMINI_TOOLS
from .github_client import GitHubClient
from research.models import ResearchSession, Finding, Repository
import time, json
from datetime import datetime

class ResearchAgent:
    MAX_STEPS = settings.MAX_AGENT_STEPS
    TOKEN_BUDGET = settings.TOKEN_BUDGET
    SOFT_WARNING = int(settings.TOKEN_BUDGET * 0.75)

    def __init__(self, session: ResearchSession):
        self.session = session
        self.repo_path = None
        self.visited_tools = {}  # (tool_name, args_hash) → True (dedup)
        self.step = 0
        
        genai.configure(api_key=settings.GEMINI_API_KEY)
        self.model = genai.GenerativeModel(
            model_name="gemini-2.0-flash",
            tools=GEMINI_TOOLS,
        )
    
    def run(self) -> str:
        """Main entry point. Called by Celery task."""
        # Clone repo
        client = GitHubClient()
        self.repo_path = client.clone_or_refresh(self.session.repo.url)
        
        # Build system prompt with prior knowledge
        system_prompt = self._build_system_prompt()
        
        # Initialize conversation
        messages = []
        
        # First user message = the question
        messages.append({
            "role": "user",
            "parts": [self.session.question]
        })
        
        # Agentic loop
        while self.step < self.MAX_STEPS:
            response = self._call_llm(messages, system_prompt)
            
            # Check for final_answer
            final = self._extract_final_answer(response)
            if final:
                self._persist_final_answer(final)
                return final['answer']
            
            # Process tool calls
            tool_results = self._process_tool_calls(response)
            
            # Append model response and tool results to conversation
            messages.append({"role": "model", "parts": response.candidates[0].content.parts})
            messages.append({"role": "user", "parts": tool_results})
            
            self.step += 1
            
            # Token budget check
            self._check_budget(messages)
        
        # Max steps reached
        return self._force_summarize(messages, system_prompt)
    
    def _build_system_prompt(self) -> str:
        repo = self.session.repo
        prior_count = Finding.objects.filter(repo=repo).count()
        
        prior_section = ""
        if prior_count > 0:
            findings = Finding.objects.filter(repo=repo).order_by('-relevance_score')[:15]
            self.session.prior_findings_used = True
            self.session.prior_findings_count = prior_count
            self.session.save(update_fields=['prior_findings_used', 'prior_findings_count'])
            
            finding_strs = [
                f"  - {f.file_path} (score: {f.relevance_score:.2f}): {f.note[:100]}"
                for f in findings
            ]
            prior_section = f"""
PRIOR KNOWLEDGE BRIEF ({prior_count} findings from {repo.session_count} past session(s)):
{chr(10).join(finding_strs)}

Call get_prior_findings() first for complete details. You may skip files already thoroughly documented.
"""
        
        # Get top-level structure
        structure = get_repo_structure(self.repo_path)
        
        return f"""You are CodeSage, an expert codebase research agent.

REPOSITORY: {repo.owner}/{repo.name}
Language: {repo.primary_language} | Stars: {repo.stars:,}
{prior_section}
TOP-LEVEL STRUCTURE:
{structure['structure']}

INSTRUCTIONS:
1. Start with get_prior_findings() if prior knowledge exists (already shown above if so)
2. Use get_file_summary() BEFORE read_file() to check relevance cheaply
3. Call save_finding() every time you locate a relevant code location
4. Use search_code() to find specific function/class names
5. When you have enough information, call final_answer() with your complete answer and file references
6. Minimum 2 tool calls before final_answer
7. Be specific — reference exact file paths, function names, and line numbers in your answer
"""
    
    def _call_llm(self, messages, system_prompt):
        """Call Gemini with retry on rate limit."""
        for attempt in range(3):
            try:
                chat = self.model.start_chat(history=messages[:-1])
                return chat.send_message(
                    messages[-1]['parts'],
                    generation_config=genai.GenerationConfig(
                        temperature=0.1,
                        max_output_tokens=2048,
                    ),
                    system_instruction=system_prompt if attempt == 0 else None,
                )
            except Exception as e:
                if '429' in str(e) and attempt < 2:
                    time.sleep(4 * (attempt + 1))
                    continue
                raise
    
    def _extract_final_answer(self, response) -> dict | None:
        """Check if response contains final_answer tool call."""
        for part in response.candidates[0].content.parts:
            if hasattr(part, 'function_call') and part.function_call.name == 'final_answer':
                args = dict(part.function_call.args)
                return args
        return None
    
    def _process_tool_calls(self, response) -> list:
        """Execute all tool calls in response, return results for next LLM message."""
        results = []
        for part in response.candidates[0].content.parts:
            if not hasattr(part, 'function_call'):
                continue
            fc = part.function_call
            tool_name = fc.name
            args = dict(fc.args)
            
            # Dedup check
            args_hash = hash(json.dumps(args, sort_keys=True))
            dedup_key = (tool_name, args_hash)
            if dedup_key in self.visited_tools:
                result = {"error": f"Duplicate call to {tool_name} with same args. Try different arguments."}
                results.append(genai.protos.Part(
                    function_response=genai.protos.FunctionResponse(
                        name=tool_name, response=result
                    )
                ))
                continue
            self.visited_tools[dedup_key] = True
            
            # Execute
            start = time.time()
            try:
                result = self._dispatch_tool(tool_name, args)
                success = True
                error = ''
            except Exception as e:
                result = {"error": str(e)}
                success = False
                error = str(e)
            latency = int((time.time() - start) * 1000)
            
            # Log
            output_str = json.dumps(result)
            log_tool_call(
                session_id=self.session.id,
                tool_name=tool_name,
                input_args=args,
                output_summary=output_str[:500],
                output_full=output_str,
                latency_ms=latency,
                step_number=self.step,
                success=success,
                error=error,
            )
            
            # Update session counters
            self.session.total_tool_calls += 1
            if tool_name == 'read_file':
                self.session.files_read += 1
            self.session.save(update_fields=['total_tool_calls', 'files_read'])
            
            results.append(genai.protos.Part(
                function_response=genai.protos.FunctionResponse(
                    name=tool_name, response=result
                )
            ))
        
        return results
    
    def _dispatch_tool(self, tool_name: str, args: dict) -> dict:
        """Route tool name to implementation."""
        sid = self.session.id
        rp = self.repo_path
        
        dispatch = {
            'list_files': lambda: list_files(rp, **args),
            'read_file': lambda: read_file(rp, **args),
            'search_code': lambda: search_code(rp, **args),
            'get_file_summary': lambda: get_file_summary(rp, **args),
            'get_repo_structure': lambda: get_repo_structure(rp),
            'get_prior_findings': lambda: get_prior_findings(sid, **args),
            'save_finding': lambda: save_finding(sid, **args),
            'list_past_sessions': lambda: list_past_sessions(sid),
            'get_visited_files': lambda: get_visited_files(sid),
        }
        
        if tool_name not in dispatch:
            return {"error": f"Unknown tool: {tool_name}"}
        
        return dispatch[tool_name]()
    
    def _persist_final_answer(self, final: dict) -> None:
        self.session.final_answer = final.get('answer', '')
        self.session.answer_confidence = final.get('confidence', 'unknown')
        self.session.primary_references = final.get('references', [])
        self.session.save(update_fields=['final_answer', 'answer_confidence', 'primary_references'])
    
    def _check_budget(self, messages) -> None:
        """Estimate token usage and inject warning or force-terminate."""
        approx_tokens = sum(len(str(m)) // 4 for m in messages)
        if approx_tokens > self.TOKEN_BUDGET:
            raise TokenBudgetExceeded("Token budget exceeded")
        if approx_tokens > self.SOFT_WARNING:
            # Will be appended on next iteration
            self._soft_warning_injected = True
    
    def _force_summarize(self, messages, system_prompt) -> str:
        """Force a final answer when max steps or token budget hit."""
        messages.append({
            "role": "user",
            "parts": ["[SYSTEM] You have reached the step limit. Based on everything found so far, call final_answer immediately with your best answer. Do not make any more exploratory tool calls."]
        })
        response = self._call_llm(messages, system_prompt)
        final = self._extract_final_answer(response)
        if final:
            self.session.answer_confidence = 'low'
            self._persist_final_answer(final)
            return final['answer']
        return "Research session reached its step limit. Partial findings are available in the findings log."

class TokenBudgetExceeded(Exception):
    pass
```

**GATE:** The agent class imports cleanly: `python -c "from agent.core import ResearchAgent; print('ok')"`.

---

### Step 9: Celery Task (research/tasks.py)

```python
from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone
from research.models import ResearchSession
from agent.core import ResearchAgent

@shared_task(bind=True, max_retries=0)
def run_research_session(self, session_id: str):
    try:
        session = ResearchSession.objects.select_related('repo').get(id=session_id)
        session.status = ResearchSession.Status.RUNNING
        session.started_at = timezone.now()
        session.task_id = self.request.id
        session.save(update_fields=['status', 'started_at', 'task_id'])
        
        agent = ResearchAgent(session)
        answer = agent.run()
        
        session.status = ResearchSession.Status.COMPLETE
        session.completed_at = timezone.now()
        session.save(update_fields=['status', 'completed_at'])
        
        # Update repo
        session.repo.last_analyzed_at = timezone.now()
        session.repo.save(update_fields=['last_analyzed_at'])
        
    except SoftTimeLimitExceeded:
        if session.status == ResearchSession.Status.RUNNING:
            session.status = ResearchSession.Status.FAILED
            session.error_message = "Session timed out (9 minute limit)"
            session.completed_at = timezone.now()
            session.save(update_fields=['status', 'error_message', 'completed_at'])
    
    except Exception as e:
        session.status = ResearchSession.Status.FAILED
        session.error_message = str(e)[:1000]
        session.completed_at = timezone.now()
        session.save(update_fields=['status', 'error_message', 'completed_at'])
        raise  # Re-raise for Celery logging
```

---

### Step 10: Serializers (research/serializers.py)

Create serializers for all four models:

- `RepositorySerializer`: all fields
- `ResearchSessionListSerializer`: id, repo (nested, read-only), question, status, total_tool_calls, created_at, duration_seconds
- `ResearchSessionDetailSerializer`: all fields including nested findings (via `FindingSerializer`)
- `FindingSerializer`: all fields
- `ToolCallLogSerializer`: all fields except `output_full`
- `ResearchSessionCreateSerializer`: write-only, accepts `repo_url` (not repo FK) and `question`

---

### Step 11: Views (research/views.py)

```python
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.utils import timezone
from datetime import timedelta
from research.models import Repository, ResearchSession
from research.serializers import *
from research.tasks import run_research_session
from agent.github_client import GitHubClient

class SessionCreateView(APIView):
    def post(self, request):
        serializer = ResearchSessionCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        repo_url = serializer.validated_data['repo_url']
        question = serializer.validated_data['question']
        
        # Idempotency: same {repo_url, question} in last 60s?
        cutoff = timezone.now() - timedelta(seconds=60)
        existing = ResearchSession.objects.filter(
            repo__url=repo_url,
            question=question,
            created_at__gte=cutoff,
            status__in=['pending', 'running']
        ).first()
        if existing:
            return Response(
                ResearchSessionDetailSerializer(existing).data,
                status=status.HTTP_200_OK
            )
        
        # Get or create repo
        client = GitHubClient()
        try:
            metadata = client.get_repo_metadata(repo_url)
        except Exception as e:
            return Response(
                {'error': f'Could not access repository: {str(e)}'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        repo, _ = Repository.objects.get_or_create(
            url=repo_url.rstrip('/').replace('.git', ''),
            defaults={**metadata}
        )
        
        session = ResearchSession.objects.create(repo=repo, question=question)
        
        # Queue task
        task = run_research_session.delay(str(session.id))
        session.task_id = task.id
        session.save(update_fields=['task_id'])
        
        return Response({
            'session_id': str(session.id),
            'status': session.status,
            'poll_url': f'/api/sessions/{session.id}/',
            'message': 'Research session queued. Poll poll_url for results.'
        }, status=status.HTTP_202_ACCEPTED)


class SessionDetailView(APIView):
    def get(self, request, session_id):
        try:
            session = ResearchSession.objects.select_related('repo').get(id=session_id)
        except ResearchSession.DoesNotExist:
            return Response({'error': 'Session not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(ResearchSessionDetailSerializer(session).data)


class SessionFindingsView(APIView):
    def get(self, request, session_id):
        try:
            session = ResearchSession.objects.get(id=session_id)
        except ResearchSession.DoesNotExist:
            return Response({'error': 'Session not found'}, status=status.HTTP_404_NOT_FOUND)
        findings = session.findings.all()
        return Response(FindingSerializer(findings, many=True).data)


class RepositoryListView(APIView):
    def get(self, request):
        repos = Repository.objects.all()
        return Response(RepositorySerializer(repos, many=True).data)


class RepositoryDetailView(APIView):
    def get(self, request, repo_id):
        try:
            repo = Repository.objects.get(id=repo_id)
        except Repository.DoesNotExist:
            return Response({'error': 'Repository not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(RepositorySerializer(repo).data)


class RepoSessionsView(APIView):
    def get(self, request, repo_id):
        try:
            repo = Repository.objects.get(id=repo_id)
        except Repository.DoesNotExist:
            return Response({'error': 'Repository not found'}, status=status.HTTP_404_NOT_FOUND)
        sessions = repo.sessions.all()
        return Response(ResearchSessionListSerializer(sessions, many=True).data)
```

---

### Step 12: URLs (research/urls.py and codesage/urls.py)

```python
# research/urls.py
from django.urls import path
from . import views

urlpatterns = [
    path('sessions/', views.SessionCreateView.as_view()),
    path('sessions/<uuid:session_id>/', views.SessionDetailView.as_view()),
    path('sessions/<uuid:session_id>/findings/', views.SessionFindingsView.as_view()),
    path('repos/', views.RepositoryListView.as_view()),
    path('repos/<uuid:repo_id>/', views.RepositoryDetailView.as_view()),
    path('repos/<uuid:repo_id>/sessions/', views.RepoSessionsView.as_view()),
]

# codesage/urls.py
urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/', include('research.urls')),
]
```

---

### Step 13: Admin (research/admin.py)

Register all models with readable `list_display`, `list_filter`, `search_fields`. Use `TabularInline` for findings and tool calls on the session admin.

---

### Step 14: Seed Script (scripts/seed_data.py)

```python
#!/usr/bin/env python
"""
Run: python scripts/seed_data.py
Requires: Django running, Celery worker running, DB migrated
"""
import os, sys, time, requests
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'codesage.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import django
django.setup()

BASE_URL = "http://localhost:8000/api"

SESSIONS = [
    {
        "repo_url": "https://github.com/tiangolo/fastapi",
        "question": "How does FastAPI handle dependency injection internally?"
    },
    {
        "repo_url": "https://github.com/tiangolo/fastapi",  # Same repo
        "question": "Where is response validation error handling implemented?"
    },
    {
        "repo_url": "https://github.com/celery/celery",
        "question": "Where is task retry logic implemented, and what backoff strategies are supported?"
    },
]

def poll_until_done(session_id: str, timeout: int = 300) -> dict:
    for _ in range(timeout // 5):
        r = requests.get(f"{BASE_URL}/sessions/{session_id}/")
        data = r.json()
        if data['status'] in ('complete', 'failed'):
            return data
        print(f"  [{data['status']}] waiting...")
        time.sleep(5)
    return {'status': 'timeout'}

for i, payload in enumerate(SESSIONS, 1):
    print(f"\n=== Session {i}/{len(SESSIONS)} ===")
    print(f"Repo: {payload['repo_url']}")
    print(f"Q: {payload['question']}")
    
    r = requests.post(f"{BASE_URL}/sessions/", json=payload)
    data = r.json()
    session_id = data.get('session_id')
    print(f"Session ID: {session_id} | Status: {data.get('status')}")
    
    result = poll_until_done(session_id)
    print(f"Final status: {result['status']}")
    if result['status'] == 'complete':
        print(f"Answer (first 200 chars): {result.get('answer', '')[:200]}...")
        refs = result.get('references', [])
        print(f"References: {len(refs)} files cited")
        meta = result.get('metadata', {})
        print(f"Tool calls: {meta.get('total_tool_calls')} | Prior knowledge used: {meta.get('prior_knowledge_used')}")

print("\n\nSeed complete. Visit http://localhost:8000/admin/ to browse data.")
```

---

### Step 15: Tests

Write tests for:
- `tests/test_tools.py`: each code tool function against a real cloned repo
- `tests/test_agent.py`: agent loop with mocked Gemini (use `unittest.mock.patch`)
- `tests/test_api.py`: all endpoints using `pytest-django` and `APIClient`

Conftest:
```python
# conftest.py
import pytest
from django.test import override_settings

@pytest.fixture(scope='session')
def django_db_setup():
    pass  # Use test DB

@pytest.fixture
def api_client():
    from rest_framework.test import APIClient
    return APIClient()
```

---

## Final Checklist

Before submitting:

- [ ] `python manage.py check` → zero errors
- [ ] `python manage.py migrate` → all migrations applied
- [ ] `python scripts/seed_data.py` → 3 sessions created, data in DB
- [ ] `GET /api/repos/` → returns 2 repos
- [ ] `GET /api/sessions/{id}/` → returns complete session with references
- [ ] Django admin → sessions, findings, tool call logs visible
- [ ] `.env.example` → all vars documented, no real keys
- [ ] `README.md` → setup instructions, curl examples
- [ ] `DECISIONS.md` → filled in with actual numbers from seed run
- [ ] `pytest tests/` → key tests pass

---

## Common Pitfalls

1. **Gemini API format changes:** The `google-generativeai` SDK has had breaking changes. Pin to `google-generativeai==0.8.x` and use the message format shown above. If `start_chat()` fails, use `generate_content()` with the full message list.

2. **Path traversal in read_file:** Always do `resolved = (repo_path / path).resolve()` and check `resolved.is_relative_to(repo_path.resolve())` before opening. Fail with `{"error": "Path not allowed"}` otherwise.

3. **Gemini function calling format:** Tool results must be returned as `genai.protos.Part(function_response=...)`. Plain text won't work for multi-turn tool use.

4. **Celery autodiscover:** `app.autodiscover_tasks()` only finds tasks if `tasks.py` is in an `INSTALLED_APPS` app. `research` must be in `INSTALLED_APPS`.

5. **UUID URL converters:** Use `<uuid:session_id>` in URL patterns, not `<str:session_id>`. Django will return 404 automatically for non-UUID strings.

6. **Signal import:** In `research/apps.py`, override `ready()` to import signals: `def ready(self): import research.signals`. Otherwise signals won't fire.
