from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent.github_client import GitHubClient


def test_get_repo_metadata_coerces_language_counts():
    fake_repo = SimpleNamespace(
        name="project",
        default_branch="main",
        language="Python",
        stargazers_count="17",
        description=None,
        get_languages=Mock(return_value={"Python": "90", "Shell": 10, "Docs": "not-a-number"}),
    )

    with patch("agent.github_client.github.Github") as github_cls:
        github_instance = github_cls.return_value
        github_instance.get_repo.return_value = fake_repo

        client = GitHubClient()
        metadata = client.get_repo_metadata("https://github.com/example/project")

    assert metadata["stars"] == 17
    assert metadata["language_breakdown"] == {"Python": 90.0, "Shell": 10.0}
    assert metadata["name"] == "project"
    assert metadata["owner"] == "example"
