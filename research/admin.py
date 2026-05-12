from django.contrib import admin

from research.models import Finding, Repository, ResearchSession, ToolCallLog


class FindingInline(admin.TabularInline):
    model = Finding
    extra = 0
    fields = [
        "sequence",
        "file_path",
        "start_line",
        "end_line",
        "function_name",
        "class_name",
        "relevance_score",
        "note",
    ]
    readonly_fields = fields
    can_delete = False


class ToolCallLogInline(admin.TabularInline):
    model = ToolCallLog
    extra = 0
    fields = [
        "step_number",
        "tool_name",
        "success",
        "latency_ms",
        "tokens_in_output",
        "output_was_truncated",
        "output_summary",
    ]
    readonly_fields = fields
    can_delete = False


@admin.register(Repository)
class RepositoryAdmin(admin.ModelAdmin):
    list_display = [
        "full_name",
        "primary_language",
        "stars",
        "session_count",
        "total_findings",
        "last_analyzed_at",
    ]
    list_filter = ["primary_language", "created_at", "last_analyzed_at"]
    search_fields = ["url", "owner", "name", "description"]
    readonly_fields = ["id", "created_at", "updated_at", "last_analyzed_at"]


@admin.register(ResearchSession)
class ResearchSessionAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "repo",
        "question_truncated",
        "status",
        "answer_confidence",
        "total_tool_calls",
        "files_read",
        "total_tokens",
        "created_at",
    ]
    list_filter = ["status", "answer_confidence", "repo__primary_language", "created_at"]
    search_fields = ["question", "final_answer", "repo__url", "repo__owner", "repo__name"]
    readonly_fields = [
        "id",
        "task_id",
        "created_at",
        "started_at",
        "completed_at",
        "duration_seconds",
        "total_tokens",
    ]
    inlines = [FindingInline, ToolCallLogInline]

    @admin.display(description="Question")
    def question_truncated(self, obj):
        return obj.question[:80] + "..." if len(obj.question) > 80 else obj.question


@admin.register(Finding)
class FindingAdmin(admin.ModelAdmin):
    list_display = [
        "file_path",
        "repo",
        "session",
        "location_str",
        "function_name",
        "class_name",
        "relevance_score",
        "sequence",
        "created_at",
    ]
    list_filter = ["repo", "created_at"]
    search_fields = ["file_path", "function_name", "class_name", "note", "repo__url"]
    readonly_fields = ["id", "created_at", "location_str"]


@admin.register(ToolCallLog)
class ToolCallLogAdmin(admin.ModelAdmin):
    list_display = [
        "step_number",
        "tool_name",
        "session",
        "success",
        "latency_ms",
        "tokens_in_output",
        "created_at",
    ]
    list_filter = ["tool_name", "success", "created_at"]
    search_fields = ["tool_name", "output_summary", "error_message", "session__question"]
    readonly_fields = ["id", "created_at"]
