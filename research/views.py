from datetime import timedelta

from django.utils import timezone
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from agent.github_client import GitHubClient
from research.models import Repository, ResearchSession
from research.serializers import (
    FindingSerializer,
    RepositorySerializer,
    ResearchSessionCreateSerializer,
    ResearchSessionDetailSerializer,
    ResearchSessionListSerializer,
)
from research.tasks import run_research_session


def paginated_response(request, queryset, serializer_class):
    paginator = PageNumberPagination()
    page = paginator.paginate_queryset(queryset, request)
    if page is not None:
        serializer = serializer_class(page, many=True)
        return paginator.get_paginated_response(serializer.data)
    serializer = serializer_class(queryset, many=True)
    return Response(serializer.data)


class APIRootView(APIView):
    def get(self, request):
        return Response(
            {
                "name": "CodeSage API",
                "endpoints": {
                    "sessions": "/api/sessions/",
                    "repos": "/api/repos/",
                    "session_detail": "/api/sessions/{session_id}/",
                    "session_findings": "/api/sessions/{session_id}/findings/",
                    "repo_detail": "/api/repos/{repo_id}/",
                    "repo_sessions": "/api/repos/{repo_id}/sessions/",
                    "admin": "/admin/",
                },
            }
        )


class SessionCreateView(APIView):
    def post(self, request):
        serializer = ResearchSessionCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {
                    "error": "validation_failed",
                    "message": "Request body is invalid.",
                    "fields": serializer.errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        repo_url = serializer.validated_data["repo_url"]
        question = serializer.validated_data["question"]

        cutoff = timezone.now() - timedelta(seconds=60)
        existing = (
            ResearchSession.objects.select_related("repo")
            .filter(
                repo__url=repo_url,
                question=question,
                created_at__gte=cutoff,
                status__in=[ResearchSession.Status.PENDING, ResearchSession.Status.RUNNING],
            )
            .first()
        )
        if existing:
            return Response(ResearchSessionDetailSerializer(existing).data, status=status.HTTP_200_OK)

        client = GitHubClient()
        try:
            metadata = client.get_repo_metadata(repo_url)
        except Exception as exc:
            return Response(
                {
                    "error": "repository_access_failed",
                    "message": f"Could not access repository: {str(exc)}",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        normalized_url = client.normalize_repo_url(repo_url)
        repo, created = Repository.objects.get_or_create(
            url=normalized_url,
            defaults=metadata,
        )
        if not created:
            for field, value in metadata.items():
                setattr(repo, field, value)
            repo.save(update_fields=[*metadata.keys(), "updated_at"])

        session = ResearchSession.objects.create(repo=repo, question=question)
        task = run_research_session.delay(str(session.id))
        session.task_id = task.id
        session.save(update_fields=["task_id"])

        return Response(
            {
                "session_id": str(session.id),
                "status": session.status,
                "poll_url": f"/api/sessions/{session.id}/",
                "message": "Research session queued. Poll poll_url for results.",
            },
            status=status.HTTP_202_ACCEPTED,
        )

    def get(self, request):
        sessions = ResearchSession.objects.select_related("repo").all()
        return paginated_response(request, sessions, ResearchSessionListSerializer)


class SessionDetailView(APIView):
    def get(self, request, session_id):
        try:
            session = ResearchSession.objects.select_related("repo").get(id=session_id)
        except ResearchSession.DoesNotExist:
            return Response({"error": "Session not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(ResearchSessionDetailSerializer(session).data)


class SessionFindingsView(APIView):
    def get(self, request, session_id):
        try:
            session = ResearchSession.objects.get(id=session_id)
        except ResearchSession.DoesNotExist:
            return Response({"error": "Session not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(FindingSerializer(session.findings.all(), many=True).data)


class RepositoryListView(APIView):
    def get(self, request):
        repos = Repository.objects.all()
        return paginated_response(request, repos, RepositorySerializer)


class RepositoryDetailView(APIView):
    def get(self, request, repo_id):
        try:
            repo = Repository.objects.get(id=repo_id)
        except Repository.DoesNotExist:
            return Response({"error": "Repository not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(RepositorySerializer(repo).data)


class RepoSessionsView(APIView):
    def get(self, request, repo_id):
        try:
            repo = Repository.objects.get(id=repo_id)
        except Repository.DoesNotExist:
            return Response({"error": "Repository not found"}, status=status.HTTP_404_NOT_FOUND)
        sessions = repo.sessions.select_related("repo").all()
        return paginated_response(request, sessions, ResearchSessionListSerializer)
