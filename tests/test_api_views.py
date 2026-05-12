from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from research.models import Repository, ResearchSession


@pytest.fixture
def api_client():
    return APIClient()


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
    assert response.data[0]["question"] == "Where is the API?"
