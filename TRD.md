# Technical Requirements Document
## CodeSage — Codebase Research Agent
**Version:** 1.0  
**Stack:** Python 3.11 · Django 5.x · DRF · Celery · Redis · PostgreSQL · Gemini 2.0 Flash

---

## 1. Architecture Overview

```
Client
  │
  ▼
Django REST Framework (sync, thin views)
  │  202 Accepted immediately
  ▼
Celery Task Queue (Redis broker)
  │
  ▼
ResearchAgent (agentic loop)
  ├── Tool Router
  │     ├── Code Exploration Tools  → GitHub API / local clone
  │     └── Database Tools          → Django ORM (PostgreSQL)
  ├── Context Builder               → prior findings injection
  └── Loop Guard                    → max steps / token budget
```

The key architectural decision is **full async separation**: the API layer never blocks on LLM calls. A client gets a `session_id` in <500ms and polls for completion. This enables multiple concurrent sessions without thread starvation.

---

## 2. Technology Stack

| Component | Technology | Rationale |
|---|---|---|
| Web framework | Django 5.x + DRF | Required by task spec |
| Async task | Celery 5.x + Redis | De facto Django async solution; Redis doubles as cache |
| LLM | Gemini 2.0 Flash (google-generativeai SDK) | Free tier: 1M tokens/day, 15 RPM; supports function calling natively |
| GitHub access | PyGithub + gitpython | PyGithub for API metadata; gitpython for sparse clone |
| Database | PostgreSQL (Django ORM only) | Required; no raw SQL |
| Token counting | `tiktoken` (cl100k_base proxy) | Approximate budget tracking without exact Gemini tokenizer |
| Code search | `grep` subprocess + `ast` module | Zero-cost, no vector DB needed for this scope |
| Schema validation | Pydantic v2 | Tool input/output contracts |

---

## 3. Project Structure

```
codesage/
├── manage.py
├── requirements.txt
├── .env.example
├── docker-compose.yml          # postgres + redis
├── codesage/
│   ├── settings.py
│   ├── urls.py
│   └── celery.py
├── research/                   # Main Django app
│   ├── models.py               # Repository, ResearchSession, Finding, ToolCallLog
│   ├── views.py                # DRF APIViews
│   ├── serializers.py
│   ├── urls.py
│   ├── tasks.py                # Celery task: run_research_session
│   ├── admin.py
│   └── migrations/
├── agent/                      # Agent logic (no Django imports)
│   ├── core.py                 # ResearchAgent class
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── code_tools.py       # list_files, read_file, search_code, get_file_summary, get_structure
│   │   ├── db_tools.py         # save_finding, get_prior_findings, log_tool_call, etc.
│   │   └── registry.py         # Tool schema definitions for Gemini function calling
│   ├── context.py              # Context builder + prior knowledge injection
│   ├── loop_guard.py           # Step counter, token budget, dedup
│   └── github_client.py        # Repo cloning, file access abstraction
├── scripts/
│   └── seed_data.py            # Run agent on 2 sample repos, persist sample records
└── tests/
    ├── test_tools.py
    ├── test_agent.py
    └── test_api.py
```

---

## 4. Database Schema

### 4.1 Repository

```python
class Repository(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    url = models.URLField(unique=True, db_index=True)
    name = models.CharField(max_length=255)          # e.g. "fastapi"
    owner = models.CharField(max_length=255)          # e.g. "tiangolo"
    default_branch = models.CharField(max_length=100, default="main")
    language = models.CharField(max_length=100, blank=True)
    stars = models.IntegerField(default=0)
    last_analyzed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    # Denormalized for quick prior-knowledge brief generation
    session_count = models.IntegerField(default=0)
    total_findings = models.IntegerField(default=0)
```

**Design note:** `session_count` and `total_findings` are denormalized counters. They trade write complexity (increment on each save) for read speed on the prior-knowledge brief. At this scale, the trade-off is clearly correct.

### 4.2 ResearchSession

```python
class ResearchSession(models.Model):
    class Status(models.TextChoices):
        PENDING   = 'pending',   'Pending'
        RUNNING   = 'running',   'Running'
        COMPLETE  = 'complete',  'Complete'
        FAILED    = 'failed',    'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    repo = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name='sessions')
    question = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    
    # Agent output
    final_answer = models.TextField(blank=True)
    answer_confidence = models.CharField(max_length=20, blank=True)  # "high" / "medium" / "low"
    
    # Token tracking
    prompt_tokens_used = models.IntegerField(default=0)
    completion_tokens_used = models.IntegerField(default=0)
    total_tool_calls = models.IntegerField(default=0)
    
    # Timing
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    
    # Error state
    error_message = models.TextField(blank=True)
    
    # Celery task ID for status tracking
    task_id = models.CharField(max_length=255, blank=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['repo', 'status']),
            models.Index(fields=['repo', 'created_at']),
        ]
```

### 4.3 Finding

```python
class Finding(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    session = models.ForeignKey(ResearchSession, on_delete=models.CASCADE, related_name='findings')
    repo = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name='findings')
    
    # Code location
    file_path = models.CharField(max_length=1000)
    start_line = models.IntegerField(null=True, blank=True)
    end_line = models.IntegerField(null=True, blank=True)
    function_name = models.CharField(max_length=255, blank=True)
    class_name = models.CharField(max_length=255, blank=True)
    
    # Agent's assessment
    note = models.TextField()                          # Why this is relevant
    relevance_score = models.FloatField(default=0.0)   # 0.0-1.0, agent-assigned
    
    # Ordering within session
    sequence = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['sequence']
        indexes = [
            models.Index(fields=['repo', 'file_path']),   # For prior knowledge lookup by file
            models.Index(fields=['session', 'sequence']),
        ]
```

**Design note:** `Finding` is cross-session aware via `repo` FK. When a new session starts on the same repo, `get_prior_findings(repo_url)` queries `Finding.objects.filter(repo=repo).order_by('-relevance_score')[:30]`. This gives the agent the top 30 historically relevant findings across all past sessions — genuinely useful institutional memory, not just a log dump.

### 4.4 ToolCallLog

```python
class ToolCallLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    session = models.ForeignKey(ResearchSession, on_delete=models.CASCADE, related_name='tool_calls')
    
    # Tool invocation details
    tool_name = models.CharField(max_length=100, db_index=True)
    input_args = models.JSONField()                    # Exact args sent by LLM
    output_summary = models.TextField()                # Truncated tool result
    output_full = models.TextField(blank=True)         # Full output (for debugging)
    
    # Cost tracking
    tokens_in_output = models.IntegerField(default=0)  # Approx tokens this result injected
    latency_ms = models.IntegerField(default=0)
    
    # Sequence
    step_number = models.IntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['step_number']
```

---

## 5. Agent Design

### 5.1 Agentic Loop (core.py)

```python
class ResearchAgent:
    MAX_STEPS = 25
    TOKEN_BUDGET = 80_000
    SOFT_WARNING_AT = 60_000

    def run(self, session: ResearchSession) -> str:
        """
        Main agentic loop. Returns final answer string.
        Persists everything to DB via db_tools.
        """
        self._setup_session_context(session)
        
        # Step 0: inject prior knowledge if repo was seen before
        system_prompt = self._build_system_prompt(session)
        messages = [{"role": "user", "content": session.question}]
        
        step = 0
        while step < self.MAX_STEPS:
            response = self._call_llm(messages, system_prompt)
            
            # Check for final_answer tool call → terminate
            if self._has_final_answer(response):
                return self._extract_and_persist_answer(response, session)
            
            # Process tool calls
            tool_results = self._execute_tool_calls(response, session, step)
            
            # Append to conversation
            messages.append({"role": "model", "content": response})
            messages.append({"role": "user", "content": tool_results})
            
            step += 1
            self._check_token_budget(messages, step, session)
        
        # Forced termination: summarize what was found
        return self._force_summarize(messages, session)
```

### 5.2 Tool Definitions for Gemini Function Calling

All tools are declared as `FunctionDeclaration` objects in `registry.py` and passed to `GenerativeModel` via `tools=[Tool(function_declarations=[...])]`.

**Code Exploration Tools:**

| Tool | Signature | Purpose |
|---|---|---|
| `list_files` | `(path: str, pattern: str?)` | List files in a directory, optionally filtered by glob pattern |
| `read_file` | `(path: str, start_line: int?, end_line: int?)` | Read file content with optional line range |
| `search_code` | `(query: str, file_pattern: str?)` | Grep-based search, returns matches with context |
| `get_file_summary` | `(path: str)` | AST-parsed summary: classes, functions, imports (no raw code) |
| `get_repo_structure` | `()` | Top 2-level directory tree with file counts |
| `count_file_tokens` | `(path: str)` | Estimate token cost before reading |

**Database Tools:**

| Tool | Signature | Purpose |
|---|---|---|
| `save_finding` | `(file_path, note, start_line?, end_line?, function_name?, relevance_score?)` | Persist a code discovery |
| `get_prior_findings` | `(limit: int?)` | Retrieve top-N findings from past sessions on this repo |
| `list_past_sessions` | `()` | List previous questions asked about this repo |
| `mark_file_visited` | `(file_path: str)` | Record that this file has been read this session |
| `get_visited_files` | `()` | Return set of files already read this session |
| `final_answer` | `(answer: str, confidence: str, references: list)` | Terminate loop and return answer |

**Design decision — `final_answer` as a tool:** Making the termination condition a tool call (not a text pattern match) is significantly more robust. The LLM signals intent structurally, not linguistically. This eliminates false positives from phrases like "in conclusion" or "to summarize" appearing mid-reasoning.

### 5.3 Context Window Management

Large repos (Django, Celery) have thousands of files. Strategy:

1. **Never read full repo at once.** Agent starts with `get_repo_structure()` only.
2. **`get_file_summary` before `read_file`.** Summary via AST costs ~10x fewer tokens than full read. Agent reads the full file only if summary confirms relevance.
3. **Chunked reading.** `read_file` returns max 300 lines per call. `has_more: true` flag lets agent decide to continue.
4. **Token budget injection.** At 60k tokens, system context is appended: "Token budget 75% used. Prioritize synthesizing and calling final_answer."
5. **Prior findings deduplication.** If a file path appears in prior findings with high relevance, agent is told "this file was identified as highly relevant in a past session" — it can read it immediately without exploration overhead.

### 5.4 Loop Guard

```python
class LoopGuard:
    def __init__(self, max_steps: int, token_budget: int):
        self.step = 0
        self.visited_tools = []     # (tool_name, args_hash) pairs
    
    def check_duplicate(self, tool_name: str, args: dict) -> bool:
        """Return True if this exact tool call was made before (infinite loop detection)."""
        key = (tool_name, hash(json.dumps(args, sort_keys=True)))
        if key in self.visited_tools:
            return True
        self.visited_tools.append(key)
        return False
```

If `check_duplicate` returns True, the tool call is short-circuited and the agent receives: "This exact call was already made. Use a different approach or call final_answer."

---

## 6. GitHub Client (github_client.py)

```python
class GitHubClient:
    def clone_or_refresh(self, repo_url: str) -> Path:
        """
        Clone repo to /tmp/codesage_repos/{owner}_{name}/.
        If already cloned and < 24h old: reuse.
        If > 24h: git pull to refresh.
        Returns local path.
        """
    
    def get_repo_metadata(self, repo_url: str) -> dict:
        """
        Fetch language, stars, default_branch from GitHub API.
        Uses GITHUB_TOKEN if set (5000 req/hr), else unauthenticated (60/hr).
        """
```

**Temp dir lifecycle:** Clones live in `/tmp/codesage_repos/`. A background Celery beat task cleans dirs older than 48 hours. This avoids disk bloat without complicating the main session lifecycle.

---

## 7. API Design

### 7.1 URL Structure

```
/api/
  sessions/                   POST (create), GET (list all)
  sessions/{id}/              GET (detail with full output)
  sessions/{id}/findings/     GET (granular finding log)
  repos/                      GET (list researched repos)
  repos/{id}/                 GET (repo detail)
  repos/{id}/sessions/        GET (all sessions for this repo)
```

### 7.2 Status Codes

| Scenario | Code |
|---|---|
| Session created | 202 Accepted |
| Session found | 200 OK |
| Session not found | 404 Not Found |
| Invalid repo URL | 400 Bad Request |
| Rate limit hit | 429 Too Many Requests |
| Agent internal error | 200 OK with `status=failed`, `error_message` populated |

**Design note:** Agent failures return 200 (not 500) because the HTTP request succeeded — it's the agent that failed. The error is a domain error, not a protocol error.

### 7.3 Idempotency

On `POST /api/sessions/`, if an identical `{repo_url, question}` was submitted within the last 60 seconds and is still pending/running, return the existing session (200) rather than creating a duplicate. Prevents accidental double-submission.

---

## 8. Gemini Integration

```python
import google.generativeai as genai

genai.configure(api_key=settings.GEMINI_API_KEY)  # Free from aistudio.google.com

model = genai.GenerativeModel(
    model_name="gemini-2.0-flash",
    tools=TOOL_REGISTRY,             # All FunctionDeclarations
    system_instruction=system_prompt,
)

# Agentic loop call
response = model.generate_content(
    messages,
    generation_config=genai.GenerationConfig(
        temperature=0.1,             # Low temp for factual code analysis
        max_output_tokens=2048,
    ),
)
```

**Why Gemini 2.0 Flash (free)?**
- 1M tokens/day free on AI Studio
- 15 requests/minute (sufficient for sequential agentic loop)
- Native function calling support (tool_use blocks in response)
- 1M token context window (handles large codebases without chunking for most cases)
- No credit card required

**Fallback:** If Gemini quota is hit, the system supports plugging in any OpenAI-compatible API (Groq, Together, local Ollama) by swapping the client in `agent/core.py`. The tool schema is provider-agnostic (declared in Pydantic, converted to provider format in `registry.py`).

---

## 9. Celery Configuration

```python
# codesage/celery.py
CELERY_BROKER_URL = env('REDIS_URL', default='redis://localhost:6379/0')
CELERY_RESULT_BACKEND = env('REDIS_URL', default='redis://localhost:6379/0')
CELERY_TASK_SERIALIZER = 'json'
CELERY_TASK_TIME_LIMIT = 600       # 10 min hard kill
CELERY_TASK_SOFT_TIME_LIMIT = 540  # 9 min soft (raises exception, allows cleanup)
CELERY_WORKER_CONCURRENCY = 4      # 4 concurrent research sessions
```

On soft time limit: the agent catches `SoftTimeLimitExceeded`, calls `_force_summarize()`, and marks session `complete` with a partial answer rather than `failed`. Partial answers are better than no answer.

---

## 10. Testing Strategy

| Test | What it covers |
|---|---|
| `test_tools.py::test_list_files` | Returns correct file list for known repo |
| `test_tools.py::test_search_code` | Returns correct matches for known pattern |
| `test_tools.py::test_chunked_read` | `has_more=True` for files > 300 lines |
| `test_agent.py::test_prior_findings_injected` | Agent receives prior findings on second session |
| `test_agent.py::test_loop_guard_dedup` | Duplicate tool call short-circuited |
| `test_agent.py::test_max_steps_termination` | Agent terminates at step 25, returns partial answer |
| `test_api.py::test_create_session_202` | POST returns 202 with session_id |
| `test_api.py::test_poll_complete` | GET returns complete session after Celery task |
| `test_api.py::test_idempotency` | Double-submit returns existing session |

Run with: `pytest tests/ -v --reuse-db`

---

## 11. Environment Variables

```bash
# .env.example
DJANGO_SECRET_KEY=your-secret-key-here
DEBUG=True
DATABASE_URL=postgresql://user:pass@localhost:5432/codesage
REDIS_URL=redis://localhost:6379/0
GEMINI_API_KEY=your-gemini-api-key-from-aistudio.google.com
GITHUB_TOKEN=optional-github-pat-for-higher-rate-limits
REPO_CLONE_DIR=/tmp/codesage_repos
MAX_AGENT_STEPS=25
TOKEN_BUDGET=80000
```

---

## 12. Deployment (local dev)

```bash
# Start infrastructure
docker-compose up -d  # postgres + redis

# Django setup
python manage.py migrate
python manage.py createsuperuser

# Start services (3 terminals)
python manage.py runserver          # Django dev server
celery -A codesage worker -l info   # Celery worker
python scripts/seed_data.py         # Run agent on 2 repos, populate sample data
```
