from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from agent.core import ResearchAgent
from research.models import Finding, Repository, ResearchSession


@pytest.fixture
def repo(db):
    return Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
        primary_language="Python",
        stars=42,
    )


@pytest.fixture
def session(repo):
    return ResearchSession.objects.create(repo=repo, question="How does it work?")


def test_build_system_prompt_injects_prior_findings(tmp_path: Path, repo, session):
    past = ResearchSession.objects.create(
        repo=repo,
        question="Past question",
        status=ResearchSession.Status.COMPLETE,
    )
    Finding.objects.create(
        session=past,
        repo=repo,
        file_path="app/core.py",
        note="Core behavior lives here",
        relevance_score=0.95,
        sequence=1,
    )

    agent = ResearchAgent(session)
    agent.repo_path = tmp_path
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "core.py").write_text("def core(): pass\n", encoding="utf-8")

    prompt = agent._build_system_prompt()
    session.refresh_from_db()

    assert "PRIOR KNOWLEDGE BRIEF" in prompt
    assert "app/core.py" in prompt
    assert session.prior_findings_used is True
    assert session.prior_findings_count == 1


def test_persist_final_answer(session):
    agent = ResearchAgent(session)

    agent._persist_final_answer(
        {
            "answer": "It works through app/core.py.",
            "confidence": "high",
            "references": [{"file_path": "app/core.py", "note": "Core behavior"}],
        }
    )

    session.refresh_from_db()
    assert session.final_answer == "It works through app/core.py."
    assert session.answer_confidence == "high"
    assert session.primary_references[0]["file_path"] == "app/core.py"


def test_run_returns_final_answer_after_minimum_tool_calls(tmp_path: Path, session):
    session.total_tool_calls = 2
    session.save(update_fields=["total_tool_calls"])
    function_call = Mock()
    function_call.name = "final_answer"
    function_call.args = {
        "answer": "Final answer",
        "confidence": "medium",
        "references": [],
    }
    part = Mock()
    part.function_call = function_call
    response = Mock()
    response.candidates = [Mock(content=Mock(parts=[part]))]

    with patch("agent.core.GitHubClient.clone_or_refresh", return_value=tmp_path), patch.object(
        ResearchAgent,
        "_call_llm",
        return_value=response,
    ):
        result = ResearchAgent(session).run()

    session.refresh_from_db()
    assert result == "Final answer"
    assert session.final_answer == "Final answer"
    assert session.answer_confidence == "medium"


def test_run_rejects_final_answer_before_two_tool_calls(tmp_path: Path, session):
    function_call = Mock()
    function_call.name = "final_answer"
    function_call.args = {
        "answer": "Too early",
        "confidence": "low",
        "references": [],
    }
    part = Mock()
    part.function_call = function_call
    response = Mock()
    response.candidates = [Mock(content=Mock(parts=[part]))]

    with patch("agent.core.GitHubClient.clone_or_refresh", return_value=tmp_path), patch.object(
        ResearchAgent,
        "_call_llm",
        return_value=response,
    ):
        agent = ResearchAgent(session)
        agent.MAX_STEPS = 1
        result = agent.run()

    session.refresh_from_db()
    assert result == "Too early"
    assert session.final_answer == "Too early"
    assert session.answer_confidence == "low"
