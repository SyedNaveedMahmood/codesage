# UI/UX Design Brief
## CodeSage — REST API Developer Experience
**Version:** 1.0  
**Scope:** API consumer experience (no frontend — design applies to the API contract itself)

---

## 1. Design Philosophy

CodeSage has no UI. But it has a consumer experience: the developer using the API. This document treats the API as a product and applies UX thinking to it.

**Core principle:** The API should be predictable, forggiving, and informative. A developer hitting an endpoint for the first time should be able to understand what happened from the response alone — no docs required.

---

## 2. API Experience Principles

### 2.1 Immediate Feedback, Async Processing

**Problem:** LLM research sessions take 30–120 seconds. A synchronous API would force the client to wait, hold the connection open, and handle timeouts.

**Solution:** The API responds *immediately* with a `session_id` and `poll_url`. The client knows exactly where to look for results. No guessing.

```json
// POST /api/sessions/ responds in < 500ms:
{
  "session_id": "a1b2c3d4-e5f6-...",
  "status": "pending",
  "poll_url": "/api/sessions/a1b2c3d4-e5f6-.../",
  "message": "Research session queued. Poll poll_url for results."
}
```

**Why this matters:** A developer copy-pasting `curl` commands doesn't want to stare at a hanging terminal. They want to start the request, go explore, and come back.

### 2.2 Self-Documenting Responses

Every response tells the developer what it contains and why:

```json
// Bad (opaque):
{ "answer": "FastAPI uses...", "refs": [...], "n": 14 }

// Good (self-documenting):
{
  "session_id": "...",
  "status": "complete",
  "question": "How does FastAPI handle dependency injection?",
  "answer": "FastAPI handles dependency injection via the Depends() function...",
  "answer_confidence": "high",
  "references": [
    {
      "file_path": "fastapi/dependencies/utils.py",
      "start_line": 45,
      "end_line": 98,
      "function_name": "solve_dependencies",
      "note": "Core function that resolves the full dependency graph"
    }
  ],
  "metadata": {
    "total_tool_calls": 12,
    "files_read": 4,
    "prior_knowledge_used": true,
    "prior_findings_count": 7,
    "token_usage": {
      "prompt_tokens": 18400,
      "completion_tokens": 820,
      "total": 19220
    },
    "duration_seconds": 47.3
  },
  "created_at": "2025-05-12T09:15:00Z",
  "completed_at": "2025-05-12T09:15:47Z"
}
```

A developer reading this response understands: what was asked, what was found, how confident the agent was, what files it looked at, how expensive it was, and whether it used existing knowledge.

### 2.3 Errors are Informative, Never Cryptic

```json
// Bad:
{ "error": "invalid input", "code": 400 }

// Good:
{
  "error": "validation_failed",
  "message": "repo_url must be a valid public GitHub repository URL",
  "fields": {
    "repo_url": "URL 'https://gitlab.com/...' is not a GitHub repository. Only GitHub repos are supported in this version."
  },
  "docs": "Submit requests to https://github.com/{owner}/{repo}"
}
```

### 2.4 Status is Always Explicit

The `status` field is always present and always one of: `pending`, `running`, `complete`, `failed`. No ambiguity. The client polls the same endpoint regardless of status — it just checks the field.

```json
// Pending:
{ "status": "pending", "message": "Queued, waiting for worker" }

// Running:
{ "status": "running", "message": "Agent is exploring the repository", 
  "progress": { "tool_calls_so_far": 8, "files_read_so_far": 3 } }

// Complete:
{ "status": "complete", "answer": "...", "references": [...] }

// Failed:
{ "status": "failed", "error_message": "Failed to clone repo: Repository not found (404)" }
```

The `progress` field on `running` status is a bonus — it lets the client show "8 tool calls made, 3 files read" even before completion.

---

## 3. Endpoint Design

### 3.1 URL Structure

```
/api/
  sessions/               POST (start session), GET (list all sessions)
  sessions/{id}/          GET (detail + results)
  sessions/{id}/findings/ GET (granular finding log)
  repos/                  GET (list researched repos)
  repos/{id}/             GET (repo detail with stats)
  repos/{id}/sessions/    GET (all sessions for this repo)
```

**Naming decisions:**
- `sessions` not `queries` or `tasks`: a "research session" is the domain concept. It implies continuity (multiple sessions on a repo build on each other).
- Nested `/repos/{id}/sessions/` for repo-scoped access: RESTful and predictable. A developer wanting all research on a repo goes to the repo resource, not to a filtered sessions endpoint.
- `/sessions/{id}/findings/` separate from `/sessions/{id}/`: The main session detail has the final answer and primary references. The findings endpoint has the granular per-file discovery log. Separating them keeps the main response clean.

### 3.2 HTTP Methods and Status Codes

| Endpoint | Method | Success | Error cases |
|---|---|---|---|
| `/api/sessions/` | POST | 202 Accepted | 400 (invalid URL/question), 429 (rate limit) |
| `/api/sessions/` | GET | 200 OK | — |
| `/api/sessions/{id}/` | GET | 200 OK | 404 (not found) |
| `/api/sessions/{id}/findings/` | GET | 200 OK | 404 |
| `/api/repos/` | GET | 200 OK | — |
| `/api/repos/{id}/` | GET | 200 OK | 404 |
| `/api/repos/{id}/sessions/` | GET | 200 OK | 404 |

**Why 202 (Accepted) not 201 (Created)?**  
201 implies the resource is ready. 202 communicates "received and will be processed." This is the correct semantic for async task creation.

### 3.3 Pagination

All list endpoints return paginated results:

```json
{
  "count": 47,
  "next": "/api/repos/abc/sessions/?page=2",
  "previous": null,
  "results": [...]
}
```

Default page size: 20. Max: 100. DRF's `PageNumberPagination`.

---

## 4. Request Contract

### POST /api/sessions/ Request Body

```json
{
  "repo_url": "https://github.com/tiangolo/fastapi",
  "question": "How does FastAPI handle dependency injection internally?"
}
```

**Validation rules:**
- `repo_url`: must match `https://github.com/{owner}/{repo}` pattern
- `repo_url`: must not end in `.git` (we normalize it internally)
- `question`: 10–2000 characters
- `question`: must not be empty or whitespace-only

**Normalization (silent, no error):**
- Trailing slashes removed from URL
- `.git` suffix stripped
- Question trimmed of leading/trailing whitespace

### Query Parameters (list endpoints)

```
GET /api/repos/{id}/sessions/?status=complete&ordering=-created_at&page=1
```

| Param | Options | Default |
|---|---|---|
| `status` | pending, running, complete, failed | all |
| `ordering` | created_at, -created_at, duration_seconds | -created_at |
| `page` | integer | 1 |

---

## 5. Response Schema Reference

### Session Detail (complete)

```json
{
  "session_id": "uuid",
  "status": "complete",
  "repo": {
    "id": "uuid",
    "url": "https://github.com/tiangolo/fastapi",
    "name": "fastapi",
    "owner": "tiangolo",
    "primary_language": "Python",
    "stars": 73400
  },
  "question": "How does FastAPI handle dependency injection internally?",
  "answer": "FastAPI implements dependency injection through the Depends() ...",
  "answer_confidence": "high",
  "references": [
    {
      "file_path": "fastapi/dependencies/utils.py",
      "start_line": 45,
      "end_line": 98,
      "function_name": "solve_dependencies",
      "class_name": null,
      "note": "Core function that resolves the full dependency tree"
    }
  ],
  "metadata": {
    "total_tool_calls": 12,
    "files_read": 4,
    "prior_knowledge_used": true,
    "prior_findings_count": 7,
    "token_usage": {
      "prompt_tokens": 18400,
      "completion_tokens": 820,
      "total": 19220
    },
    "duration_seconds": 47.3
  },
  "created_at": "2025-05-12T09:15:00Z",
  "started_at": "2025-05-12T09:15:01Z",
  "completed_at": "2025-05-12T09:15:48Z"
}
```

### Session Detail (running — progress update)

```json
{
  "session_id": "uuid",
  "status": "running",
  "question": "...",
  "progress": {
    "tool_calls_so_far": 8,
    "files_read_so_far": 3,
    "started_at": "2025-05-12T09:15:01Z",
    "elapsed_seconds": 23
  }
}
```

### Session Detail (failed)

```json
{
  "session_id": "uuid",
  "status": "failed",
  "question": "...",
  "error_message": "Failed to clone repository: Repository 'example/private-repo' is not accessible. Only public repositories are supported.",
  "created_at": "...",
  "completed_at": "..."
}
```

---

## 6. Developer Experience Extras

### 6.1 Django Admin as "Internal UI"

All four models are registered in Django admin with:
- Readable list views (question truncated to 80 chars, status badge, tool call count)
- Session detail shows all findings in inline table
- Filtering by status, repo, language
- Search on question text and final answer

This serves as the "DB browser" for the video walkthrough.

### 6.2 Browsable API (DRF)

DRF's browsable API is enabled in DEBUG mode. Visiting any endpoint in a browser shows a rendered form for POST and a formatted JSON response. This makes the API self-demonstrating.

### 6.3 .env.example

```bash
# .env.example — copy to .env and fill in values
DJANGO_SECRET_KEY=            # Generate: python -c "import secrets; print(secrets.token_hex(32))"
DEBUG=True
DATABASE_URL=postgresql://codesage:codesage@localhost:5432/codesage
REDIS_URL=redis://localhost:6379/0
GEMINI_API_KEY=               # Free from: https://aistudio.google.com/apikey
GITHUB_TOKEN=                 # Optional: github.com/settings/tokens (no scopes needed for public repos)
REPO_CLONE_DIR=/tmp/codesage_repos
MAX_AGENT_STEPS=25
TOKEN_BUDGET=80000
```

Every key is documented inline. No undocumented magic strings.

### 6.4 Quick-Start (README excerpt target)

```bash
git clone https://github.com/naveed/codesage
cd codesage
cp .env.example .env          # Fill in GEMINI_API_KEY (5 seconds on aistudio.google.com)
docker-compose up -d          # PostgreSQL + Redis
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser

# Terminal 2:
celery -A codesage worker -l info

# Terminal 3 (optional — seeds sample data):
python scripts/seed_data.py

# Try it:
curl -X POST http://localhost:8000/api/sessions/ \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/tiangolo/fastapi", 
       "question": "How does FastAPI handle dependency injection?"}'
```

The README target: zero friction from clone to first working API call. A developer should hit a real answer in under 5 minutes of setup.
