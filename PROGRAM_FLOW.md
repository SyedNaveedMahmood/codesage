# Program Flow
## CodeSage — Codebase Research Agent
**Version:** 1.0  
**Scope:** Every meaningful execution path in the system

---

## 1. Primary Flow — New Session on New Repo

```
CLIENT
  │
  │  POST /api/sessions/
  │  { repo_url: "https://github.com/tiangolo/fastapi",
  │    question: "How does FastAPI handle dependency injection?" }
  │
  ▼
SESSIONCREATEVIEW (views.py)
  │
  ├─ Validate: repo_url is a valid GitHub URL
  ├─ Validate: question is non-empty, ≤ 2000 chars
  ├─ Check idempotency: same {repo_url, question} submitted < 60s ago?
  │     YES → return existing session (200)
  │     NO  → continue
  │
  ├─ get_or_create Repository from URL
  │     NEW repo: parse owner/name, fetch metadata from GitHub API
  │               create Repository record
  │     EXISTING: update last_analyzed_at timestamp
  │
  ├─ Create ResearchSession(status=PENDING, task_id='')
  │
  ├─ Dispatch: run_research_session.delay(session.id)
  │     → Celery task queued in Redis
  │     → Returns Celery task_id
  │
  ├─ Update session.task_id = celery_task_id
  ├─ Save session
  │
  └─ Return 202 { session_id, status: "pending", poll_url }

───────────────────────────────────────────────────────────────
CELERY WORKER (tasks.py)
  │
  ├─ Pick up run_research_session(session_id)
  ├─ Load ResearchSession from DB
  ├─ Update status → RUNNING, started_at = now()
  │
  ├─ Instantiate ResearchAgent(session)
  │
  └─ agent.run(session)
       │
       ├─ [CONTEXT BUILDER]
       │    ├─ Clone repo (or reuse cached clone)
       │    ├─ Fetch repo metadata (language, stars, top-level tree)
       │    ├─ Check: does this repo have prior sessions?
       │    │    YES → load top-30 findings by relevance_score
       │    │          format as "Prior Knowledge Brief"
       │    │          set session.prior_findings_used = True
       │    │          set session.prior_findings_count = N
       │    │    NO  → prior brief = empty
       │    │
       │    └─ Build system prompt:
       │         "You are a codebase research agent.
       │          Repo: {owner}/{name} | Language: {lang} | Stars: {N}
       │          Top-level structure: [2-level tree]
       │          Prior knowledge brief: [findings or empty]
       │          Rules: call get_prior_findings first if prior exists,
       │                 use get_file_summary before read_file,
       │                 call save_finding on every relevant discovery,
       │                 call final_answer when ready (min 2 tool calls)."
       │
       ├─ [AGENTIC LOOP — max 25 iterations]
       │    │
       │    ├─ Step 0: LLM call with system_prompt + question
       │    │    LLM response: tool_call(get_repo_structure, {})
       │    │
       │    ├─ Tool Router: dispatch get_repo_structure()
       │    │    → Returns 2-level directory tree as string
       │    │    → ToolCallLog saved (step=1, tool=get_repo_structure, latency=Xms)
       │    │    → session.total_tool_calls += 1
       │    │
       │    ├─ Step 1: LLM call with tool result appended
       │    │    LLM response: tool_call(get_file_summary, {path: "fastapi/dependencies/utils.py"})
       │    │
       │    ├─ Tool Router: dispatch get_file_summary("fastapi/dependencies/utils.py")
       │    │    → AST parse: returns class list, function list, imports (~200 tokens)
       │    │    → ToolCallLog saved
       │    │
       │    ├─ Step 2: LLM → tool_call(read_file, {path: "...", start_line: 1, end_line: 300})
       │    │    → Returns file chunk (has_more: false | true)
       │    │    → session.files_read += 1
       │    │
       │    ├─ Step 3: LLM → tool_call(search_code, {query: "solve_dependencies"})
       │    │    → grep returns matches with 3-line context
       │    │
       │    ├─ Step 4: LLM → tool_call(save_finding, {
       │    │              file_path: "fastapi/dependencies/utils.py",
       │    │              note: "Core dependency resolution in solve_dependencies()",
       │    │              start_line: 45, end_line: 98,
       │    │              function_name: "solve_dependencies",
       │    │              relevance_score: 0.95
       │    │            })
       │    │    → Finding record created in DB
       │    │    → repo.total_findings += 1 (signal)
       │    │
       │    ├─ ... (more steps exploring concretely)
       │    │
       │    ├─ Step N: LLM → tool_call(final_answer, {
       │    │              answer: "FastAPI handles dependency injection via...",
       │    │              confidence: "high",
       │    │              references: [{file_path: ..., start_line: ..., note: ...}]
       │    │            })
       │    │
       │    └─ [LOOP TERMINATES]
       │
       ├─ Persist final answer:
       │    session.final_answer = answer_text
       │    session.answer_confidence = confidence
       │    session.primary_references = references
       │    session.status = COMPLETE
       │    session.completed_at = now()
       │    session.save()
       │
       └─ Update repo.last_analyzed_at = now()
          repo.session_count += 1
          repo.save()

───────────────────────────────────────────────────────────────
CLIENT (polling)
  │
  │  GET /api/sessions/{session_id}/
  │
  ├─ status: "pending" → client waits, polls again in 5s
  ├─ status: "running" → client waits, polls again in 5s
  └─ status: "complete" → client receives full response:
       {
         session_id, status, repo, question,
         answer, answer_confidence,
         references: [{file_path, start_line, end_line, note}],
         findings_count, total_tool_calls, files_read,
         token_usage: {prompt, completion, total},
         duration_seconds,
         prior_knowledge_used: bool
       }
```

---

## 2. Secondary Flow — Same Repo, New Question (Knowledge Accumulation)

This is the key "twist" flow that elevates the system beyond a basic agent.

```
POST /api/sessions/
  { repo_url: "https://github.com/tiangolo/fastapi",   ← SAME REPO
    question: "Where are response validation errors raised?" }

CONTEXT BUILDER:
  ├─ repo.session_count = 1 (prior session exists)
  ├─ repo.total_findings = 7
  ├─ Load top findings by relevance_score:
  │    [
  │      Finding(file="fastapi/dependencies/utils.py", score=0.95, note="Core DI..."),
  │      Finding(file="fastapi/routing.py", score=0.80, note="Route endpoint handling..."),
  │      Finding(file="fastapi/exception_handlers.py", score=0.72, note="..."),
  │      ...
  │    ]
  │
  └─ System prompt includes:
       "Prior knowledge brief (from 1 past session):
        High-relevance files identified previously:
        - fastapi/dependencies/utils.py (score: 0.95): Core DI in solve_dependencies()
        - fastapi/routing.py (score: 0.80): Route endpoint handling
        - fastapi/exception_handlers.py (score: 0.72): ...
        
        Start by calling get_prior_findings() for full detail.
        You may skip files already thoroughly documented unless your question requires it."

AGENT LOOP (fewer steps needed):
  ├─ Step 1: get_prior_findings() → receives structured finding list
  ├─ Step 2: get_file_summary("fastapi/routing.py")  ← already flagged as relevant
  ├─ Step 3: search_code("ValidationError")
  ├─ Step 4: read_file("fastapi/routing.py", 200, 280)
  ├─ Step 5: save_finding(...)
  └─ Step 6: final_answer(...)  ← terminates in 6 steps vs ~12 for first session

RESULT:
  prior_knowledge_used: true
  prior_findings_count: 7
  total_tool_calls: 6   ← significantly lower
  Duration: ~40% faster
  Token usage: ~35% lower
```

---

## 3. Tool Execution Flows

### 3.1 `list_files(path, pattern?)`

```
input: { path: "fastapi/", pattern: "*.py" }
  │
  ├─ Resolve path relative to cloned repo root
  ├─ os.walk(resolved_path) or glob.glob(pattern)
  ├─ Filter hidden files and __pycache__
  ├─ Return: { files: [...], directories: [...], total_count: N }
  └─ ToolCallLog: tool=list_files, args=input, output_summary=first-500-chars
```

### 3.2 `read_file(path, start_line?, end_line?)`

```
input: { path: "fastapi/dependencies/utils.py", start_line: 1, end_line: 300 }
  │
  ├─ Resolve path
  ├─ Safety check: path must be within repo root (no path traversal)
  ├─ Read lines[start_line-1:end_line] (0-indexed internally)
  ├─ Count approximate tokens (chars / 4)
  ├─ if total_file_lines > end_line: has_more = True, next_start = end_line + 1
  ├─ Mark file visited: mark_file_visited(path) called internally
  └─ Return: { content: "...", start_line, end_line, has_more, next_start, total_lines }
```

### 3.3 `search_code(query, file_pattern?)`

```
input: { query: "solve_dependencies", file_pattern: "*.py" }
  │
  ├─ Construct: grep -rn --include="*.py" "solve_dependencies" {repo_root}
  ├─ Run as subprocess with timeout=10s
  ├─ Parse output: filename, line_number, line_content for each match
  ├─ Add 2-line context above/below each match (grep -B2 -A2)
  ├─ Deduplicate if same file matches > 10 times (keep first 10)
  └─ Return: { matches: [{file, line, content, context_before, context_after}], total: N }
```

### 3.4 `get_file_summary(path)`

```
input: { path: "fastapi/dependencies/utils.py" }
  │
  ├─ Read file content
  ├─ Try AST parse (ast.parse)
  │    SUCCESS:
  │      ├─ Extract: all class names + their method names
  │      ├─ Extract: all top-level function names
  │      ├─ Extract: all import statements
  │      ├─ Extract: module-level docstring (first 200 chars)
  │      └─ Return structured summary (~200 tokens, not raw code)
  │    FAILURE (non-Python or syntax error):
  │      ├─ Fall back to regex: extract def/class/import lines
  │      └─ Return partial summary with "AST parse failed" note
  └─ Return: { classes: [...], functions: [...], imports: [...], docstring: "..." }
```

### 3.5 `save_finding(file_path, note, ...)`

```
input: {
  file_path: "fastapi/dependencies/utils.py",
  note: "Core dependency resolution...",
  start_line: 45, end_line: 98,
  function_name: "solve_dependencies",
  relevance_score: 0.95
}
  │
  ├─ Create Finding(session=current_session, repo=session.repo, ...all fields)
  ├─ sequence = session.findings.count() + 1
  ├─ finding.save()
  ├─ Increment session.findings_count (in-memory, bulk saved at end)
  └─ Return: { finding_id: "uuid", saved: true }
```

### 3.6 `final_answer(answer, confidence, references)`

```
input: {
  answer: "FastAPI handles dependency injection via...",
  confidence: "high",
  references: [
    { file_path: "fastapi/dependencies/utils.py", start_line: 45, end_line: 98,
      note: "Core solve_dependencies function" },
    { file_path: "fastapi/params.py", start_line: 12, end_line: 34,
      note: "Depends() parameter declaration" }
  ]
}
  │
  ├─ This is a SENTINEL tool — its detection terminates the loop
  ├─ Agent loop checks: if tool_name == "final_answer": exit loop
  ├─ session.final_answer = answer
  ├─ session.answer_confidence = confidence
  ├─ session.primary_references = references
  └─ Return: (loop terminates, no tool result injected back)
```

---

## 4. Error and Edge Case Flows

### 4.1 GitHub Clone Failure

```
GitHubClient.clone_or_refresh(repo_url)
  │
  ├─ git clone fails (network, 404, private repo, etc.)
  ├─ Raises GitHubCloneError
  │
  ▼
Celery task catches exception
  ├─ session.status = FAILED
  ├─ session.error_message = "Failed to clone repository: {reason}"
  ├─ session.completed_at = now()
  └─ session.save()

Client polls → receives { status: "failed", error_message: "..." }
```

### 4.2 Max Steps Reached

```
Loop reaches step 25 (MAX_STEPS)
  │
  ├─ Agent did NOT call final_answer
  │
  ▼
_force_summarize(messages, session)
  │
  ├─ Make one final LLM call with special prompt:
  │    "You have reached the maximum number of steps.
  │     Based on everything you have found so far, provide your best answer.
  │     Call final_answer immediately."
  │
  ├─ LLM calls final_answer with partial/best-effort answer
  ├─ session.answer_confidence forced to "low" or "medium"
  └─ session.status = COMPLETE (partial answer is still an answer)
```

### 4.3 Token Budget Exceeded Mid-Loop

```
After each LLM call: estimate_token_count(messages)
  │
  ├─ < 60,000 tokens: continue normally
  │
  ├─ 60,000-80,000 tokens (SOFT WARNING):
  │    Append to next user message:
  │    "[SYSTEM: Context is 75% full. Prioritize synthesis.
  │              Do not read more files unless essential.
  │              Call final_answer within 3 steps.]"
  │
  └─ > 80,000 tokens (HARD LIMIT):
       Call _force_summarize() → terminates loop immediately
       session.answer_confidence set to "medium" or "low"
```

### 4.4 Duplicate Tool Call (Infinite Loop Prevention)

```
LoopGuard.check_duplicate(tool_name, args)
  │
  ├─ Compute: key = (tool_name, hash(json.dumps(args, sort_keys=True)))
  ├─ If key in visited_tool_calls:
  │    ├─ DO NOT execute the tool
  │    └─ Return error result to LLM:
  │         "Error: You have already called {tool_name} with identical arguments.
  │          Use a different approach or different arguments."
  │
  └─ If key not in visited_tool_calls:
       ├─ Add to visited_tool_calls
       └─ Execute tool normally
```

### 4.5 Gemini Rate Limit

```
LLM call → 429 Too Many Requests (15 RPM limit)
  │
  ├─ Exponential backoff: wait 4s, retry
  ├─ If 3 retries exhausted:
  │    ├─ session.status = FAILED
  │    └─ session.error_message = "LLM API rate limit exceeded after retries"
  │
  └─ Back off respects Celery task time limit
     (soft limit = 540s, hard = 600s)
```

---

## 5. Celery Soft Time Limit Flow

```
Celery worker enforces soft limit at 540 seconds
  │
  ├─ SoftTimeLimitExceeded exception raised in task
  │
  ├─ Caught by Celery task try/except:
  │    ├─ If session.status == RUNNING:
  │    │    Call _force_summarize(current_messages, session)
  │    │    → Produces partial answer, marks COMPLETE
  │    └─ If session has no findings at all:
  │         → status = FAILED, error = "Research session timed out"
  │
  └─ Hard limit at 600s: Celery kills worker process
       → Session remains RUNNING in DB
       → Separate cleanup task (runs every 5 min via Celery beat):
            Finds sessions stuck in RUNNING for > 10 min
            Marks them FAILED with error = "Session timed out (worker killed)"
```

---

## 6. Seed Data Flow (scripts/seed_data.py)

```
python scripts/seed_data.py
  │
  ├─ Setup: ensure DB is migrated, Redis/Celery running
  │
  ├─ Session 1:
  │    POST /api/sessions/
  │    repo_url: "https://github.com/tiangolo/fastapi"
  │    question: "How does FastAPI handle dependency injection internally?"
  │    → Poll until complete (timeout 300s)
  │    → Print answer + references
  │
  ├─ Session 2 (same repo, demonstrates knowledge accumulation):
  │    POST /api/sessions/
  │    repo_url: "https://github.com/tiangolo/fastapi"
  │    question: "Where is response validation error handling implemented?"
  │    → Poll until complete
  │    → Print: prior_findings_used=True, tool_calls count
  │
  ├─ Session 3 (different repo):
  │    POST /api/sessions/
  │    repo_url: "https://github.com/celery/celery"
  │    question: "Where is task retry logic implemented, and what backoff strategies are supported?"
  │    → Poll until complete
  │
  └─ Print summary:
       "3 sessions created. Sample data is available in Django admin at /admin/"
       "Repos seeded: fastapi (2 sessions), celery (1 session)"
       "Total findings: N"
```

---

## 7. API Polling Contract

The client is responsible for polling. Recommended strategy:

```python
# Pseudo-code polling pattern
session = POST("/api/sessions/", data)
session_id = session["session_id"]

for attempt in range(60):   # Max 5 minutes (60 × 5s)
    result = GET(f"/api/sessions/{session_id}/")
    
    if result["status"] == "complete":
        print(result["answer"])
        break
    elif result["status"] == "failed":
        print("Error:", result["error_message"])
        break
    
    time.sleep(5)   # Poll every 5 seconds
else:
    print("Timed out waiting for session to complete")
```

The API does **not** implement SSE or WebSockets in Phase 1. A simple polling approach is sufficient and appropriate for the task constraints. (SSE would be the natural Phase 2 upgrade.)
