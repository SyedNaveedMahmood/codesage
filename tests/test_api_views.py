from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from research.models import Finding, Repository, ResearchSession


@pytest.fixture
def api_client():
    return APIClient()


def test_api_root(api_client):
    response = api_client.get("/api/")

    assert response.status_code == 200
    assert response.data["name"] == "CodeSage API"
    assert response.data["endpoints"]["sessions"] == "/api/sessions/"


def test_home_returns_api_root(api_client):
    response = api_client.get("/")

    assert response.status_code == 200
    assert response.data["name"] == "CodeSage API"


@pytest.mark.django_db
def test_session_create_queues_task(api_client):
    metadata = {
        "name": "project",
        "owner": "example",
        "default_branch": "main",
        "primary_language": "Python",
        "language_breakdown": {"Python": 100.0},
        "stars": 1,
        "description": "Example repo",
    }

    with patch("research.views.GitHubClient.get_repo_metadata", return_value=metadata), patch(
        "research.views.run_research_session.delay"
    ) as delay:
        delay.return_value.id = "task-123"
        response = api_client.post(
            "/api/sessions/",
            {
                "repo_url": "https://github.com/example/project",
                "question": "Where is the API layer implemented?",
            },
            format="json",
        )

    assert response.status_code == 202
    assert response.data["status"] == "pending"
    assert ResearchSession.objects.count() == 1
    assert ResearchSession.objects.get().task_id == "task-123"


@pytest.mark.django_db
def test_session_detail_not_found(api_client):
    response = api_client.get("/api/sessions/00000000-0000-0000-0000-000000000000/")

    assert response.status_code == 404


@pytest.mark.django_db
def test_repo_sessions(api_client):
    repo = Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
    )
    ResearchSession.objects.create(repo=repo, question="Where is the API?")

    response = api_client.get(f"/api/repos/{repo.id}/sessions/")

    assert response.status_code == 200
    assert response.data["results"][0]["question"] == "Where is the API?"


@pytest.mark.django_db
def test_session_detail_returns_metadata_and_findings(api_client):
    repo = Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
    )
    session = ResearchSession.objects.create(
        repo=repo,
        question="Where is the API?",
        status=ResearchSession.Status.COMPLETE,
        final_answer="In app/views.py",
        answer_confidence=ResearchSession.Confidence.HIGH,
        primary_references=[{"file_path": "app/views.py", "note": "API view"}],
        total_tool_calls=2,
        files_read=1,
    )
    Finding.objects.create(
        session=session,
        repo=repo,
        file_path="app/views.py",
        note="API view",
        sequence=1,
    )

    response = api_client.get(f"/api/sessions/{session.id}/")

    assert response.status_code == 200
    assert response.data["answer"] == "In app/views.py"
    assert response.data["references"][0]["file_path"] == "app/views.py"
    assert response.data["metadata"]["findings_count"] == 1
    assert response.data["metadata"]["total_tool_calls"] == 2
    assert response.data["findings"][0]["file_path"] == "app/views.py"


@pytest.mark.django_db
def test_session_findings(api_client):
    repo = Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
    )
    session = ResearchSession.objects.create(repo=repo, question="Where is the API?")
    Finding.objects.create(
        session=session,
        repo=repo,
        file_path="app/views.py",
        note="API view",
        sequence=1,
    )

    response = api_client.get(f"/api/sessions/{session.id}/findings/")

    assert response.status_code == 200
    assert response.data[0]["file_path"] == "app/views.py"


@pytest.mark.django_db
def test_repo_list_and_detail(api_client):
    repo = Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
        primary_language="Python",
    )

    list_response = api_client.get("/api/repos/")
    detail_response = api_client.get(f"/api/repos/{repo.id}/")

    assert list_response.status_code == 200
    assert list_response.data["results"][0]["full_name"] == "example/project"
    assert detail_response.status_code == 200
    assert detail_response.data["primary_language"] == "Python"
