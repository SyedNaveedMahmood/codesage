# Product Requirements Document
## CodeSage — Codebase Research Agent
**Version:** 1.0  
**Author:** Naveed (Candidate)  
**Target:** CodeFusion AI Take-Home Task  
**Status:** Draft

---

## 1. Problem Statement

Engineers lose significant time navigating unfamiliar codebases. Reading source files linearly, grep-searching without context, and re-exploring the same territory across sessions is expensive and frustrating. There is no tool that:

1. Understands a codebase the way a senior engineer would (by *reasoning* about it, not just indexing it)
2. Persists its discoveries so the next question builds on the last
3. Cites exactly what it found and where

**CodeSage** solves this. It is an AI agent that researches GitHub repositories on demand, answers technical questions with file-level citations, and accumulates institutional knowledge about a repo across sessions.

---

## 2. Goals and Non-Goals

### Goals
- Accept a GitHub repo URL + a natural-language question via REST API
- Return a structured answer with file paths, function names, and line number references
- Persist every research session (questions asked, tool calls made, findings saved, final answer)
- Allow the agent to recall prior findings before re-exploring a repo from scratch
- Run entirely on **free-tier APIs** (Gemini 2.0 Flash via Google AI Studio, GitHub REST API)
- Return a `session_id` immediately (202 Accepted) and process asynchronously via Celery

### Non-Goals (explicit, not forgotten)
- No user authentication or multi-tenancy
- No frontend UI
- No support for private GitHub repos (Phase 1)
- No production-grade error handling for every edge case
- No horizontal scaling or Kubernetes

---

## 3. Users

**Primary user:** A backend engineer evaluating an unfamiliar codebase (e.g., "How does FastAPI handle dependency injection?")

**Secondary user:** A tech lead reviewing how a team member used the agent (session history, findings log)

---

## 4. Functional Requirements

### 4.1 Research Session Lifecycle

| Step | Description |
|---|---|
| 1 | Client POSTs `{repo_url, question}` to `/api/sessions/` |
| 2 | Django validates input, creates `ResearchSession` record with `status=pending` |
| 3 | Returns `202 Accepted` with `session_id` immediately |
| 4 | Celery worker picks up `run_research_session(session_id)` |
| 5 | Agent checks DB for prior findings on this repo |
| 6 | Agent clones/re-uses repo locally in temp dir |
| 7 | Agent enters agentic loop: calls tools, saves findings, reasons |
| 8 | Agent calls `final_answer` tool → loop terminates |
| 9 | Session `status` → `complete`, `final_answer` persisted to DB |
| 10 | Client polls `GET /api/sessions/{id}/` and receives full result |

### 4.2 API Endpoints

#### `POST /api/sessions/`
**Purpose:** Start a new research session  
**Request body:**
```json
{
  "repo_url": "https://github.com/tiangolo/fastapi",
  "question": "How does FastAPI handle dependency injection internally?"
}
```
**Response (202):**
```json
{
  "session_id": "uuid",
  "status": "pending",
  "poll_url": "/api/sessions/uuid/"
}
```

#### `GET /api/sessions/{session_id}/`
**Purpose:** Retrieve session result (poll this until `status=complete`)  
**Response:**
```json
{
  "session_id": "uuid",
  "status": "complete",
  "repo": { "url": "...", "name": "fastapi" },
  "question": "...",
  "answer": "FastAPI handles dependency injection via...",
  "references": [
    { "file": "fastapi/dependencies/utils.py", "lines": "45-98", "note": "Core solve_dependencies function" }
  ],
  "tool_calls": [...],
  "findings": [...],
  "token_usage": { "prompt_tokens": 12400, "completion_tokens": 840 },
  "created_at": "...",
  "completed_at": "..."
}
```

#### `GET /api/repos/{repo_id}/sessions/`
**Purpose:** List all past research sessions for a given repo  
**Response:** Paginated list of sessions (question, status, created_at, summary)

#### `GET /api/repos/`
**Purpose:** List all repos that have been researched

#### `GET /api/sessions/{session_id}/findings/`
**Purpose:** Get the granular finding log for a session (what the agent found file by file)

### 4.3 Agent Functional Requirements

- The agent **must** call at least 2 tools before producing a final answer (enforced by loop guard)
- The agent **must** check `get_prior_findings(repo_url)` as its **first** tool call on any repo that already has sessions
- The agent **must** call `save_finding()` whenever it locates a substantively relevant code location
- The agent **must** stop when any of the following conditions are met:
  - It calls the `final_answer` tool
  - It has made 25 tool calls (hard cap to control cost)
  - The accumulated context exceeds 80,000 tokens (chunking fallback kicks in)
- The agent **must** log every tool call (tool name, input args, output summary, latency_ms, tokens_used)

### 4.4 Twist Features (Beyond Requirements)

#### Smart Context Injection
Before the agent starts, the system injects:
- Repo language distribution (from GitHub API)
- Top-level directory tree (2 levels deep)
- Number of prior sessions + their questions (to avoid redundant searches)

This means the agent starts *oriented*, not blind.

#### Cross-Session Knowledge Accumulation
When a new session starts on a repo that has been researched before:
- The agent receives a **"prior knowledge brief"**: summarized findings from past sessions grouped by file
- The agent can answer questions partially from the brief without re-reading files
- This drastically reduces token usage on repeated repo queries

#### File-Level Deduplication
The agent tracks which files it has already read in the current session (`mark_file_visited`, `get_visited_files`). It will not re-read a file it already processed in the same session.

#### Token Budget Tracking
Every tool call reports token cost back to the agent loop. When the budget reaches 60k tokens used, the agent receives a soft warning in its context: "You are approaching the context limit. Prioritize synthesizing findings and calling final_answer soon." At 80k, it forces a summary and terminates.

#### Chunked File Reading
Files over 300 lines are chunked automatically. `read_file(path, start_line=0, end_line=300)` returns a chunk plus a `has_more: true` flag. The agent decides whether to request more chunks based on relevance.

---

## 5. Non-Functional Requirements

| Category | Requirement |
|---|---|
| Latency | `POST /api/sessions/` responds in < 500ms (async, no blocking) |
| Throughput | Handle at least 5 concurrent sessions (Celery worker pool) |
| Storage | All session data persisted in PostgreSQL, never lost on restart |
| Idempotency | Submitting the same `{repo_url, question}` within 60s returns existing session |
| Cost | Max 25 LLM tool-call rounds per session (Gemini free tier: 1M tokens/day) |
| Observability | Every tool call logged with latency, token count, and status |

---

## 6. Constraints

- **LLM:** Gemini 2.0 Flash (free via Google AI Studio — 1M tokens/day free)
- **GitHub:** Public repos only via unauthenticated GitHub API (60 req/hr) or authenticated (5000 req/hr with free token)
- **Database:** PostgreSQL (preferred) or SQLite
- **Framework:** Django + DRF + Celery + Redis
- **Language:** Python 3.11+

---

## 7. Success Criteria

1. Agent answers the two example questions from the task brief with accurate file references
2. A second query on the same repo completes faster and with fewer tool calls (prior knowledge used)
3. All three deliverable endpoints return correct data
4. Session data is visible in Django admin and DB after agent runs
5. DECISIONS.md accurately describes every architectural choice made

---

## 8. Milestones

| Milestone | Deliverable |
|---|---|
| M1 | Django project scaffold + models + migrations |
| M2 | Agent core loop with Gemini tool calling |
| M3 | All 8 agent tools implemented and tested |
| M4 | Celery integration + async session lifecycle |
| M5 | REST API + serializers + all endpoints |
| M6 | Seed script + sample data + README |
| M7 | DECISIONS.md + video walkthrough |
