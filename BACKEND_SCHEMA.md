# Backend Schema Reference
## CodeSage — Codebase Research Agent
**Version:** 1.0  
**ORM:** Django 5.x (PostgreSQL backend)  
**Migration strategy:** Django migrations, no raw SQL

---

## Entity Relationship Overview

```
Repository
  │
  ├── ResearchSession (many)
  │     ├── Finding (many)          ← also linked to Repository directly
  │     └── ToolCallLog (many)
  │
  └── Finding (many, cross-session) ← queried for prior knowledge
```

**Key insight:** `Finding` has a direct FK to both `ResearchSession` AND `Repository`. This is intentional — not a normalization violation. The dual-FK enables:
- Session-scoped query: "What did the agent find in this session?" (`finding.session`)
- Repo-scoped query: "What has the agent ever found in this repo?" (`finding.repo`) — used for prior knowledge injection

---

## 1. Repository

```python
import uuid
from django.db import models

class Repository(models.Model):
    # Identity
    id = models.UUIDField(
        primary_key=True, 
        default=uuid.uuid4, 
        editable=False
    )
    url = models.URLField(
        unique=True, 
        db_index=True,
        max_length=500,
        help_text="Full GitHub URL, e.g. https://github.com/tiangolo/fastapi"
    )
    name = models.CharField(
        max_length=255,
        help_text="Repo name, e.g. fastapi"
    )
    owner = models.CharField(
        max_length=255,
        help_text="GitHub username or org, e.g. tiangolo"
    )
    
    # GitHub metadata (fetched on first session)
    default_branch = models.CharField(max_length=100, default="main")
    primary_language = models.CharField(max_length=100, blank=True)
    language_breakdown = models.JSONField(
        default=dict,
        help_text="e.g. {'Python': 89.2, 'Shell': 10.8}"
    )
    stars = models.IntegerField(default=0)
    description = models.TextField(blank=True)
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_analyzed_at = models.DateTimeField(
        null=True, 
        blank=True,
        help_text="Timestamp of most recently completed session"
    )
    
    # Denormalized counters (updated by signals or explicit save)
    session_count = models.IntegerField(default=0)
    total_findings = models.IntegerField(default=0)
    
    class Meta:
        verbose_name_plural = "repositories"
        ordering = ['-last_analyzed_at']
        indexes = [
            models.Index(fields=['owner', 'name']),
        ]
    
    def __str__(self):
        return f"{self.owner}/{self.name}"
    
    @property
    def full_name(self):
        return f"{self.owner}/{self.name}"
    
    def get_or_create_from_url(cls, url: str) -> tuple['Repository', bool]:
        """Parse owner/name from URL and get-or-create the record."""
        # Implementation in models.py
        ...
```

**Schema decisions:**
- `language_breakdown` as JSONField: GitHub returns a dict of language→byte count. Storing it raw avoids a separate LanguageBreakdown table that adds join complexity with no query benefit at this scale.
- `session_count` and `total_findings` as denormalized counters: avoids `COUNT()` queries on the hot path of prior-knowledge brief generation. Maintained via `post_save` signal on `ResearchSession` and `Finding`.

---

## 2. ResearchSession

```python
class ResearchSession(models.Model):
    class Status(models.TextChoices):
        PENDING   = 'pending',   'Pending'
        RUNNING   = 'running',   'Running'
        COMPLETE  = 'complete',  'Complete'
        FAILED    = 'failed',    'Failed'
    
    class Confidence(models.TextChoices):
        HIGH    = 'high',    'High'
        MEDIUM  = 'medium',  'Medium'
        LOW     = 'low',     'Low'
        UNKNOWN = 'unknown', 'Unknown'
    
    # Identity
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    repo = models.ForeignKey(
        Repository, 
        on_delete=models.CASCADE,
        related_name='sessions'
    )
    
    # Input
    question = models.TextField(
        help_text="Natural language question submitted by client"
    )
    
    # Session lifecycle
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True
    )
    task_id = models.CharField(
        max_length=255, 
        blank=True,
        help_text="Celery task UUID for status tracking"
    )
    
    # Agent output
    final_answer = models.TextField(
        blank=True,
        help_text="The agent's final synthesized answer"
    )
    answer_confidence = models.CharField(
        max_length=20,
        choices=Confidence.choices,
        default=Confidence.UNKNOWN,
        help_text="Agent-assessed confidence level"
    )
    
    # Structured references (subset of findings selected by agent as primary evidence)
    primary_references = models.JSONField(
        default=list,
        help_text="[{file_path, start_line, end_line, note}, ...] — agent-selected key refs"
    )
    
    # Token tracking
    prompt_tokens_used = models.IntegerField(default=0)
    completion_tokens_used = models.IntegerField(default=0)
    
    # Performance counters
    total_tool_calls = models.IntegerField(default=0)
    files_read = models.IntegerField(default=0)
    
    # Prior knowledge usage
    prior_findings_used = models.BooleanField(
        default=False,
        help_text="True if agent had access to findings from prior sessions"
    )
    prior_findings_count = models.IntegerField(
        default=0,
        help_text="Number of prior findings injected into context"
    )
    
    # Timing
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    
    # Error handling
    error_message = models.TextField(
        blank=True,
        help_text="Agent or system error if status=failed"
    )
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['repo', 'status']),
            models.Index(fields=['repo', 'created_at']),
            models.Index(fields=['status', 'created_at']),
        ]
    
    def __str__(self):
        return f"Session {self.id} | {self.repo.full_name} | {self.status}"
    
    @property
    def duration_seconds(self):
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None
    
    @property
    def total_tokens(self):
        return self.prompt_tokens_used + self.completion_tokens_used
```

**Schema decisions:**
- `primary_references` as JSONField: The agent selects its top 3-5 most important references when calling `final_answer`. These are the references shown in the API response. All granular findings are in the `Finding` table. This avoids a join on every API read of the session detail.
- `prior_findings_used` and `prior_findings_count`: Makes the "was prior knowledge used?" question answerable without parsing tool call logs. Useful for measuring the knowledge accumulation benefit over time.

---

## 3. Finding

```python
class Finding(models.Model):
    # Identity
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    
    # Dual FK — intentional (see design note above)
    session = models.ForeignKey(
        ResearchSession,
        on_delete=models.CASCADE,
        related_name='findings'
    )
    repo = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        related_name='findings'
    )
    
    # Code location
    file_path = models.CharField(
        max_length=1000,
        db_index=True,
        help_text="Relative path from repo root, e.g. fastapi/dependencies/utils.py"
    )
    start_line = models.IntegerField(
        null=True, blank=True,
        help_text="First relevant line (1-indexed)"
    )
    end_line = models.IntegerField(
        null=True, blank=True,
        help_text="Last relevant line (inclusive)"
    )
    function_name = models.CharField(
        max_length=255, 
        blank=True,
        help_text="Function or method name if applicable"
    )
    class_name = models.CharField(
        max_length=255,
        blank=True,
        help_text="Enclosing class name if applicable"
    )
    
    # Agent's assessment
    note = models.TextField(
        help_text="Agent's explanation of why this location is relevant"
    )
    relevance_score = models.FloatField(
        default=0.5,
        help_text="0.0=low, 1.0=high relevance, agent-assigned"
    )
    
    # Sequence within session
    sequence = models.IntegerField(
        default=0,
        help_text="Order in which this finding was made during the session"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['sequence']
        indexes = [
            # Cross-session prior knowledge lookup
            models.Index(fields=['repo', 'file_path']),
            models.Index(fields=['repo', 'relevance_score']),
            # Session-scoped ordered access
            models.Index(fields=['session', 'sequence']),
        ]
    
    def __str__(self):
        loc = f":{self.start_line}" if self.start_line else ""
        return f"{self.file_path}{loc} (score={self.relevance_score:.2f})"
    
    @property
    def location_str(self):
        """Human-readable location, e.g. 'fastapi/dependencies/utils.py:45-98'"""
        if self.start_line and self.end_line:
            return f"{self.file_path}:{self.start_line}-{self.end_line}"
        elif self.start_line:
            return f"{self.file_path}:{self.start_line}"
        return self.file_path
```

---

## 4. ToolCallLog

```python
class ToolCallLog(models.Model):
    # Identity
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        ResearchSession,
        on_delete=models.CASCADE,
        related_name='tool_calls'
    )
    
    # Tool invocation
    tool_name = models.CharField(
        max_length=100,
        db_index=True,
        help_text="e.g. read_file, search_code, save_finding"
    )
    input_args = models.JSONField(
        help_text="Exact arguments passed by LLM to this tool"
    )
    
    # Result
    output_summary = models.TextField(
        help_text="First 500 chars of output (for quick inspection)"
    )
    output_was_truncated = models.BooleanField(default=False)
    output_full = models.TextField(
        blank=True,
        help_text="Complete tool output — kept for debugging, not shown in API"
    )
    
    # Status
    success = models.BooleanField(default=True)
    error_message = models.TextField(blank=True)
    
    # Performance
    tokens_in_output = models.IntegerField(
        default=0,
        help_text="Approximate tokens this result contributed to context"
    )
    latency_ms = models.IntegerField(
        default=0,
        help_text="Wall-clock time for tool execution in milliseconds"
    )
    
    # Sequence
    step_number = models.IntegerField(
        help_text="1-indexed step number in the agentic loop"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['step_number']
        indexes = [
            models.Index(fields=['session', 'step_number']),
            models.Index(fields=['tool_name', 'created_at']),
        ]
    
    def __str__(self):
        return f"Step {self.step_number}: {self.tool_name} ({'ok' if self.success else 'err'})"
```

**Schema decisions:**
- `output_summary` vs `output_full`: Full tool output (e.g., reading a 300-line file) would bloat the DB with raw code. `output_summary` (first 500 chars) supports quick inspection. `output_full` is retained for debugging but excluded from all API responses. In production, `output_full` would be moved to S3/object storage and referenced by URL.
- `latency_ms` per tool call: This reveals which tools are slow (large file reads, grep on deep repos). Useful for optimizing the agent's tool selection strategy.

---

## 5. Migration Plan

```
0001_initial.py                 — Repository model
0002_researchsession.py         — ResearchSession model
0003_finding.py                 — Finding model (with dual FK)
0004_toolcalllog.py             — ToolCallLog model
0005_add_indexes.py             — Composite indexes on hot query paths
0006_add_prior_knowledge_fields.py — prior_findings_used, prior_findings_count on Session
```

Run: `python manage.py migrate`

---

## 6. Admin Registration

All four models are registered with `ModelAdmin` classes:

```python
# research/admin.py
@admin.register(ResearchSession)
class ResearchSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'repo', 'question_truncated', 'status', 
                    'total_tool_calls', 'total_tokens', 'created_at']
    list_filter = ['status', 'repo__primary_language']
    search_fields = ['question', 'final_answer', 'repo__url']
    readonly_fields = ['id', 'task_id', 'created_at', 'started_at', 'completed_at']
    
    def question_truncated(self, obj):
        return obj.question[:80] + '...' if len(obj.question) > 80 else obj.question
    question_truncated.short_description = 'Question'
```

The Django admin view serves as the "DB browser" shown in the video walkthrough.

---

## 7. Query Patterns and Expected Performance

| Query | Index used | Expected rows |
|---|---|---|
| Prior findings for repo | `(repo, relevance_score)` | <500 per repo |
| Sessions for repo | `(repo, created_at)` | <100 per repo |
| Tool calls for session | `(session, step_number)` | <25 per session |
| Findings for session | `(session, sequence)` | <50 per session |
| All pending sessions | `(status, created_at)` | <10 at any time |

All queries are O(log N) with the composite indexes. No query requires a full table scan.
