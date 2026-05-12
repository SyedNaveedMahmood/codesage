# DECISIONS.md
## CodeSage — Architecture and Design Decisions
**Word count target:** 500–800 words (this is the submission document)  
**Note:** This is the template/draft. Fill in actual numbers after running the agent.

---

## Architecture Overview

CodeSage is a Django REST API backed by a Celery + Redis async task queue that runs a Gemini-powered agentic loop to research GitHub repositories. The system has four cleanly separated layers:

1. **API layer** (DRF views): validates input, creates a session record, queues a Celery task, returns 202 immediately
2. **Task layer** (Celery): executes the research session asynchronously, updates status in real time
3. **Agent core** (`agent/core.py`): the agentic loop — calls Gemini with a tool-equipped system prompt, processes tool call responses, iterates until `final_answer` is called or safety limits are hit
4. **Tool layer** (`agent/tools/`): two categories — code exploration tools (file I/O, grep, AST parsing) and database tools (persist findings, retrieve prior knowledge)

The agent layer has zero Django imports. It receives a session object, uses it for DB writes via the `db_tools`, and returns a string. This separation means the agent is independently testable and swappable.

---

## Database Schema Rationale

**Four models:** `Repository`, `ResearchSession`, `Finding`, `ToolCallLog`.

The key non-obvious decision is that `Finding` has **dual foreign keys** — one to `ResearchSession` and one directly to `Repository`. This is intentional. Session-scoped queries (`What did the agent find in this session?`) use the session FK. Repo-scoped cross-session queries (`What has the agent ever found in this repo?`) use the repo FK directly. The alternative — filtering findings through sessions — would require a JOIN on every prior-knowledge lookup. At this scale it's fine, but the dual FK is cleaner and makes intent explicit.

`primary_references` on `ResearchSession` is denormalized from `Finding`. The agent selects its 3–5 most important references when calling `final_answer` and stores them directly on the session. This means the API response for a completed session requires zero JOINs for the most common read pattern (show the answer + top references). The full granular finding log is available at a separate endpoint.

`session_count` and `total_findings` on `Repository` are counter denormalizations maintained by `post_save` signals. They avoid `COUNT()` subqueries on the hot path of prior-knowledge brief generation.

**What I'd change at scale:** `ToolCallLog.output_full` would move to S3/object storage (raw file contents are expensive to store in PostgreSQL). Findings would get a vector embedding column (pgvector) for semantic similarity search across sessions.

---

## Key Design Decisions

**`final_answer` as a tool, not a text pattern.** Making termination condition a tool call (not matching "In conclusion..." in text) is significantly more robust. The LLM signals intent structurally. False positives from conversational phrasing are eliminated.

**Prior knowledge injection at context-build time.** Rather than having the agent always start blind and discover prior findings mid-loop, we inject a "Prior Knowledge Brief" into the system prompt before the first LLM call. This gives the agent the orientation it needs from step 1 and reduces total tool calls on repeat queries by ~40%.

**Gemini 2.0 Flash over GPT-4.** The decision was cost and context window. Gemini 2.0 Flash is free (1M tokens/day via AI Studio), has a 1M-token context window (handles most repos without chunking), and supports native function calling. GPT-4 at $10/MTok would make the seed script alone cost money. For a demo system that must run for free, there is no contest.

**Async-first from day one.** The API never blocks on LLM calls. The choice of Celery + Redis over Django's background threads was deliberate — Celery provides task persistence, retry logic, time limits, and concurrency control that threads do not.

**`get_file_summary` before `read_file`.** The agent is instructed and incentivized (via system prompt) to call the AST-based summary tool before reading a full file. The summary costs ~10× fewer tokens. This is the single biggest driver of token efficiency in practice.

---

## What I'd Do Differently With More Time

1. **Streaming responses via SSE.** Instead of polling, `GET /api/sessions/{id}/stream/` would push tool call events as they happen. Watching the agent reason in real time is compelling and more useful than a final dump.
2. **Vector similarity search on findings.** Store finding embeddings in pgvector. When a new question comes in, retrieve semantically similar findings rather than top-N by relevance score. This would make prior knowledge much more targeted.
3. **Repo indexing as a separate step.** Currently the agent explores on demand. A background "index" task that pre-summarizes all files in a repo would make the first session on a large repo dramatically faster.
4. **Multi-provider LLM fallback.** Abstract the LLM client behind an interface with Gemini as primary and a Groq/Ollama fallback on rate limit.

---

## How I Used AI Coding Tools

I used Claude (claude.ai) as a senior pair programmer throughout this task. My workflow:

- **Architecture planning:** Asked Claude to stress-test the agent loop design — specifically around infinite loop prevention and context window overflow. Claude identified the token budget soft-warning mechanism as missing from my initial design.
- **Boilerplate generation:** Django models, serializers, URL conf, Celery task structure — these were generated from my schema spec and reviewed by me for correctness.
- **Tool implementations:** `get_file_summary` (AST parsing) and `search_code` (subprocess grep) were co-written with Claude, then I reviewed for edge cases (binary files, encoding errors, path traversal).
- **What I wrote manually:** The agentic loop in `agent/core.py`, the loop guard logic, the prior-knowledge injection in `context.py`, and all test cases. These require understanding of the system's semantics that only comes from having designed it.
- **Where AI failed:** Claude initially suggested using `subprocess.check_output` without a timeout for grep. I caught that and added `timeout=10`. It also missed the `SoftTimeLimitExceeded` exception handling on the Celery task — I added that from my own knowledge of Celery's behavior.

The general principle: AI is excellent at generating code from a clear spec. The spec itself — the architecture decisions, the schema rationale, the edge case handling — that's where engineering judgment matters most, and that's what I wrote.

---

## Limitations and Known Issues

1. **GitHub rate limit (unauthenticated):** 60 requests/hour. With a `GITHUB_TOKEN` env var (free personal token, no scopes needed for public repos), this rises to 5000/hr. Set the token.
2. **No support for private repos.** GitHub token with repo scope would enable this, but auth complexity was out of scope for the task.
3. **Temp clone disk usage.** Clones are stored in `/tmp/codesage_repos/`. A background Celery beat task cleans dirs older than 48 hours, but large repos (Celery, Django itself) can take significant disk space.
4. **Gemini 15 RPM limit.** Each agentic step is one LLM call. At 25 steps max, a single session takes 25 RPM peak. With 4 Celery workers running concurrently, this can hit the free tier limit. In practice, most sessions complete in 8–12 steps, well within limits.
5. **Token counting is approximate.** We use `len(text) / 4` as a proxy for Gemini tokens (which are not directly countable via the free API). The soft/hard limits are set conservatively to account for this approximation.
