from rest_framework import serializers

from research.models import Finding, Repository, ResearchSession, ToolCallLog


class RepositorySerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)

    class Meta:
        model = Repository
        fields = [
            "id",
            "url",
            "name",
            "owner",
            "full_name",
            "default_branch",
            "primary_language",
            "language_breakdown",
            "stars",
            "description",
            "created_at",
            "updated_at",
            "last_analyzed_at",
            "session_count",
            "total_findings",
        ]


class FindingSerializer(serializers.ModelSerializer):
    location_str = serializers.CharField(read_only=True)

    class Meta:
        model = Finding
        fields = [
            "id",
            "session",
            "repo",
            "file_path",
            "start_line",
            "end_line",
            "function_name",
            "class_name",
            "note",
            "relevance_score",
            "sequence",
            "location_str",
            "created_at",
        ]
        read_only_fields = fields


class ToolCallLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = ToolCallLog
        exclude = ["output_full"]
        read_only_fields = [field.name for field in ToolCallLog._meta.fields if field.name != "output_full"]


class ResearchSessionListSerializer(serializers.ModelSerializer):
    repo = RepositorySerializer(read_only=True)
    duration_seconds = serializers.FloatField(read_only=True)

    class Meta:
        model = ResearchSession
        fields = [
            "id",
            "repo",
            "question",
            "status",
            "total_tool_calls",
            "created_at",
            "duration_seconds",
        ]


class ResearchSessionDetailSerializer(serializers.ModelSerializer):
    session_id = serializers.UUIDField(source="id", read_only=True)
    repo = RepositorySerializer(read_only=True)
    answer = serializers.CharField(source="final_answer", read_only=True)
    references = serializers.JSONField(source="primary_references", read_only=True)
    findings = FindingSerializer(many=True, read_only=True)
    tool_calls = ToolCallLogSerializer(many=True, read_only=True)
    metadata = serializers.SerializerMethodField()
    progress = serializers.SerializerMethodField()

    class Meta:
        model = ResearchSession
        fields = [
            "session_id",
            "status",
            "repo",
            "question",
            "answer",
            "answer_confidence",
            "references",
            "findings",
            "tool_calls",
            "metadata",
            "progress",
            "error_message",
            "created_at",
            "started_at",
            "completed_at",
        ]

    def get_metadata(self, obj):
        return {
            "total_tool_calls": obj.total_tool_calls,
            "files_read": obj.files_read,
            "prior_knowledge_used": obj.prior_findings_used,
            "prior_findings_count": obj.prior_findings_count,
            "findings_count": obj.findings.count(),
            "token_usage": {
                "prompt_tokens": obj.prompt_tokens_used,
                "completion_tokens": obj.completion_tokens_used,
                "total": obj.total_tokens,
            },
            "duration_seconds": obj.duration_seconds,
        }

    def get_progress(self, obj):
        if obj.status not in (ResearchSession.Status.PENDING, ResearchSession.Status.RUNNING):
            return None
        return {
            "tool_calls_so_far": obj.total_tool_calls,
            "files_read_so_far": obj.files_read,
            "started_at": obj.started_at,
            "elapsed_seconds": obj.duration_seconds,
        }


class ResearchSessionCreateSerializer(serializers.Serializer):
    repo_url = serializers.URLField()
    question = serializers.CharField(min_length=10, max_length=2000, trim_whitespace=True)

    def validate_repo_url(self, value):
        normalized = value.rstrip("/").removesuffix(".git")
        if "github.com/" not in normalized:
            raise serializers.ValidationError("Only GitHub repository URLs are supported.")
        parts = normalized.split("github.com/")[-1].split("/")
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise serializers.ValidationError("repo_url must be https://github.com/{owner}/{repo}.")
        return normalized
