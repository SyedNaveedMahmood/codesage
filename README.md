# CodeSage — Codebase Research Agent

> An AI agent that researches GitHub repositories and answers technical questions with file-level citations. Built with Django, Celery, and Gemini 2.0 Flash (free).

---

## What It Does

POST a GitHub repo URL + a natural language question. CodeSage clones the repo, deploys an AI agent that explores it using tool calling (read files, search code, summarize structures), and returns a precise answer with references to specific files and line numbers.

Every session is persisted. When you ask a second question about the same repo, the agent starts with institutional memory from previous sessions — finding answers faster and with fewer LLM calls.

**Example:**
```bash
curl -X POST http://localhost:8000/api/sessions/ \
  -H "Content-Type: application/json" \
  -d '{
    "repo_url": "https://github.com/tiangolo/fastapi",
    "question": "How does FastAPI handle dependency injection internally?"
  }'
```

Response (immediately):
```json
{ "session_id": "uuid", "status": "pending", "poll_url": "/api/sessions/uuid/" }
```

Poll until complete, then:
```json
{
  "answer": "FastAPI implements dependency injection through the Depends() marker...",
  "references": [
    { "file_path": "fastapi/dependencies/utils.py", "start_line": 45, "end_line": 98,
      "note": "Core solve_dependencies() function that resolves the full dependency tree" }
  ],
  "metadata": { "total_tool_calls": 11, "prior_knowledge_used": false }
}
```

---

## Architecture

```
REST API (DRF) → 202 Accepted immediately
     ↓
Celery + Redis (async task queue)
     ↓
ResearchAgent (Gemini 2.0 Flash with tool calling)
  ├─ Code tools: list_files, read_file, search_code, get_file_summary
  └─ DB tools: save_finding, get_prior_findings, log_tool_call, final_answer
     ↓
PostgreSQL (persists everything: sessions, findings, tool call logs)
```

---

## Setup

### Prerequisites
- Python 3.11+
- Docker (for PostgreSQL + Redis)
- A free Gemini API key (get one in 90 seconds at [aistudio.google.com/apikey](https://aistudio.google.com/apikey))

### 1. Clone and install

```bash
git clone https://github.com/YOUR_USERNAME/codesage
cd codesage
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` — the only required value is `GEMINI_API_KEY`:
```
GEMINI_API_KEY=your-key-from-aistudio.google.com
```

Everything else has working defaults for local dev.

### 3. Start infrastructure

```bash
docker-compose up -d   # PostgreSQL + Redis
```

### 4. Run migrations

```bash
python manage.py migrate
python manage.py createsuperuser   # Optional: for Django admin
```

### 5. Start services

**Terminal 1 — Django:**
```bash
python manage.py runserver
```

**Terminal 2 — Celery worker:**
```bash
celery -A codesage worker -l info
```

### 6. (Optional) Seed sample data

Runs the agent on 3 real repo questions. Creates sample records visible in Django admin.

```bash
python scripts/seed_data.py
```

---

## API Reference

### Start a research session
```
POST /api/sessions/
Content-Type: application/json

{
  "repo_url": "https://github.com/tiangolo/fastapi",
  "question": "How does FastAPI handle dependency injection internally?"
}
```

Returns `202 Accepted` immediately with `session_id`.

### Poll for results
```
GET /api/sessions/{session_id}/
```

Returns `status: pending | running | complete | failed`. Poll every 5 seconds until `complete`.

### List all sessions for a repo
```
GET /api/repos/{repo_id}/sessions/
```

### Full finding log for a session
```
GET /api/sessions/{session_id}/findings/
```

### List all researched repos
```
GET /api/repos/
```

---

## Example Curl Session

```bash
# Start session
SESSION=$(curl -s -X POST http://localhost:8000/api/sessions/ \
  -H "Content-Type: application/json" \
  -d '{"repo_url":"https://github.com/tiangolo/fastapi","question":"How does FastAPI handle dependency injection?"}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['session_id'])")

echo "Session ID: $SESSION"

# Poll until done (simple loop)
while true; do
  STATUS=$(curl -s http://localhost:8000/api/sessions/$SESSION/ | python -c "import sys,json; d=json.load(sys.stdin); print(d['status'])")
  echo "Status: $STATUS"
  [ "$STATUS" = "complete" ] && break
  [ "$STATUS" = "failed" ] && break
  sleep 5
done

# Get full result
curl -s http://localhost:8000/api/sessions/$SESSION/ | python -m json.tool
```

---

## Key Design Decisions

See [DECISIONS.md](DECISIONS.md) for the full architectural rationale. Short version:

- **Async-first**: API returns 202 immediately, Celery handles the long-running work
- **`final_answer` as a tool**: Termination condition is structural (tool call), not pattern-matched text — more robust
- **Prior knowledge injection**: Second query on same repo starts with findings from past sessions — ~40% fewer tool calls
- **Gemini 2.0 Flash**: Free (1M tokens/day), 1M context window, native function calling
- **Dual FK on Finding**: `session` FK for session-scoped queries, `repo` FK for cross-session prior knowledge lookup

---

## Django Admin

Visit `http://localhost:8000/admin/` to browse all sessions, findings, and tool call logs with a readable UI.

---

## Running Tests

```bash
pytest tests/ -v
```

---

## Free APIs Used

| Service | Free Tier |
|---|---|
| Gemini 2.0 Flash | 1M tokens/day (AI Studio) |
| GitHub API | 5,000 req/hr (with free PAT) |
| Redis | Self-hosted via Docker |
| PostgreSQL | Self-hosted via Docker |

**Total cost: $0.00**
