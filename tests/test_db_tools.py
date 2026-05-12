import pytest

from agent.tools.db_tools import (
    get_prior_findings,
    get_visited_files,
    list_past_sessions,
    log_tool_call,
    save_finding,
)
from research.models import Finding, Repository, ResearchSession, ToolCallLog


@pytest.fixture
def repo(db):
    return Repository.objects.create(
        url="https://github.com/example/project",
        owner="example",
        name="project",
    )


@pytest.fixture
def session(repo):
    return ResearchSession.objects.create(repo=repo, question="Where is the API?")


def test_save_finding_creates_finding_and_sequence(session):
    result = save_finding(
        session.id,
        file_path="app/views.py",
        note="API entry point",
        start_line=10,
        end_line=20,
        relevance_score=0.9,
    )

    finding = Finding.objects.get(id=result["finding_id"])
    assert result == {"finding_id": str(finding.id), "saved": True}
    assert finding.session == session
    assert finding.repo == session.repo
    assert finding.sequence == 1


def test_get_prior_findings_excludes_current_session(repo, session):
    past = ResearchSession.objects.create(
        repo=repo,
        question="Past question",
        status=ResearchSession.Status.COMPLETE,
        final_answer="Past answer",
    )
    Finding.objects.create(
        session=past,
        repo=repo,
        file_path="core.py",
        note="Relevant prior finding",
        relevance_score=0.95,
        sequence=1,
    )

    result = get_prior_findings(session.id)

    assert result["count"] == 1
    assert result["findings"][0]["file_path"] == "core.py"
    assert result["repo_sessions_total"] == 2


def test_list_past_sessions(repo, session):
    ResearchSession.objects.create(
        repo=repo,
        question="Past question",
        status=ResearchSession.Status.COMPLETE,
        final_answer="Past answer" * 30,
    )

    result = list_past_sessions(session.id)

    assert result["count"] == 1
    assert result["sessions"][0]["question"] == "Past question"
    assert len(result["sessions"][0]["answer_summary"]) == 200


def test_log_tool_call_and_get_visited_files(session):
    log_tool_call(
        session.id,
        tool_name="read_file",
        input_args={"path": "app/models.py"},
        output_summary="read app/models.py",
        step_number=1,
        success=True,
    )

    assert ToolCallLog.objects.filter(session=session).count() == 1
    assert get_visited_files(session.id) == {"visited_files": ["app/models.py"]}
