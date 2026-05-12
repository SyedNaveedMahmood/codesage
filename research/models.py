import uuid

from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver


class Repository(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    url = models.URLField(
        unique=True,
        db_index=True,
        max_length=500,
        help_text="Full GitHub URL, e.g. https://github.com/tiangolo/fastapi",
    )
    name = models.CharField(max_length=255, help_text="Repo name, e.g. fastapi")
    owner = models.CharField(max_length=255, help_text="GitHub username or org, e.g. tiangolo")
    default_branch = models.CharField(max_length=100, default="main")
    primary_language = models.CharField(max_length=100, blank=True)
    language_breakdown = models.JSONField(
        default=dict,
        help_text="e.g. {'Python': 89.2, 'Shell': 10.8}",
    )
    stars = models.IntegerField(default=0)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_analyzed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp of most recently completed session",
    )
    session_count = models.IntegerField(default=0)
    total_findings = models.IntegerField(default=0)

    class Meta:
        verbose_name_plural = "repositories"
        ordering = ["-last_analyzed_at"]
        indexes = [
            models.Index(fields=["owner", "name"]),
        ]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self):
        return f"{self.owner}/{self.name}"

    @classmethod
    def get_or_create_from_url(cls, url: str):
        normalized = url.rstrip("/").removesuffix(".git")
        owner, name = normalized.split("github.com/")[-1].split("/")[:2]
        return cls.objects.get_or_create(
            url=normalized,
            defaults={
                "owner": owner,
                "name": name,
            },
        )


class ResearchSession(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETE = "complete", "Complete"
        FAILED = "failed", "Failed"

    class Confidence(models.TextChoices):
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        LOW = "low", "Low"
        UNKNOWN = "unknown", "Unknown"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    repo = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="sessions")
    question = models.TextField(help_text="Natural language question submitted by client")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    task_id = models.CharField(
        max_length=255,
        blank=True,
        help_text="Celery task UUID for status tracking",
    )
    final_answer = models.TextField(
        blank=True,
        help_text="The agent's final synthesized answer",
    )
    answer_confidence = models.CharField(
        max_length=20,
        choices=Confidence.choices,
        default=Confidence.UNKNOWN,
        help_text="Agent-assessed confidence level",
    )
    primary_references = models.JSONField(
        default=list,
        help_text="[{file_path, start_line, end_line, note}, ...] - agent-selected key refs",
    )
    prompt_tokens_used = models.IntegerField(default=0)
    completion_tokens_used = models.IntegerField(default=0)
    total_tool_calls = models.IntegerField(default=0)
    files_read = models.IntegerField(default=0)
    prior_findings_used = models.BooleanField(
        default=False,
        help_text="True if agent had access to findings from prior sessions",
    )
    prior_findings_count = models.IntegerField(
        default=0,
        help_text="Number of prior findings injected into context",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(
        blank=True,
        help_text="Agent or system error if status=failed",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["repo", "status"]),
            models.Index(fields=["repo", "created_at"]),
            models.Index(fields=["status", "created_at"]),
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


class Finding(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        ResearchSession,
        on_delete=models.CASCADE,
        related_name="findings",
    )
    repo = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        related_name="findings",
    )
    file_path = models.CharField(
        max_length=1000,
        db_index=True,
        help_text="Relative path from repo root, e.g. fastapi/dependencies/utils.py",
    )
    start_line = models.IntegerField(
        null=True,
        blank=True,
        help_text="First relevant line (1-indexed)",
    )
    end_line = models.IntegerField(
        null=True,
        blank=True,
        help_text="Last relevant line (inclusive)",
    )
    function_name = models.CharField(
        max_length=255,
        blank=True,
        help_text="Function or method name if applicable",
    )
    class_name = models.CharField(
        max_length=255,
        blank=True,
        help_text="Enclosing class name if applicable",
    )
    note = models.TextField(help_text="Agent's explanation of why this location is relevant")
    relevance_score = models.FloatField(
        default=0.5,
        help_text="0.0=low, 1.0=high relevance, agent-assigned",
    )
    sequence = models.IntegerField(
        default=0,
        help_text="Order in which this finding was made during the session",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sequence"]
        indexes = [
            models.Index(fields=["repo", "file_path"]),
            models.Index(fields=["repo", "relevance_score"]),
            models.Index(fields=["session", "sequence"]),
        ]

    def __str__(self):
        loc = f":{self.start_line}" if self.start_line else ""
        return f"{self.file_path}{loc} (score={self.relevance_score:.2f})"

    @property
    def location_str(self):
        if self.start_line and self.end_line:
            return f"{self.file_path}:{self.start_line}-{self.end_line}"
        if self.start_line:
            return f"{self.file_path}:{self.start_line}"
        return self.file_path


class ToolCallLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        ResearchSession,
        on_delete=models.CASCADE,
        related_name="tool_calls",
    )
    tool_name = models.CharField(
        max_length=100,
        db_index=True,
        help_text="e.g. read_file, search_code, save_finding",
    )
    input_args = models.JSONField(help_text="Exact arguments passed by LLM to this tool")
    output_summary = models.TextField(help_text="First 500 chars of output")
    output_was_truncated = models.BooleanField(default=False)
    output_full = models.TextField(
        blank=True,
        help_text="Complete tool output - kept for debugging, not shown in API",
    )
    success = models.BooleanField(default=True)
    error_message = models.TextField(blank=True)
    tokens_in_output = models.IntegerField(
        default=0,
        help_text="Approximate tokens this result contributed to context",
    )
    latency_ms = models.IntegerField(
        default=0,
        help_text="Wall-clock time for tool execution in milliseconds",
    )
    step_number = models.IntegerField(help_text="1-indexed step number in the agentic loop")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["step_number"]
        indexes = [
            models.Index(fields=["session", "step_number"]),
            models.Index(fields=["tool_name", "created_at"]),
        ]

    def __str__(self):
        status = "ok" if self.success else "err"
        return f"Step {self.step_number}: {self.tool_name} ({status})"


@receiver(post_save, sender=ResearchSession)
def update_repo_session_count(sender, instance, created, **kwargs):
    if created:
        Repository.objects.filter(pk=instance.repo_id).update(
            session_count=models.F("session_count") + 1
        )


@receiver(post_save, sender=Finding)
def update_repo_finding_count(sender, instance, created, **kwargs):
    if created:
        Repository.objects.filter(pk=instance.repo_id).update(
            total_findings=models.F("total_findings") + 1
        )
