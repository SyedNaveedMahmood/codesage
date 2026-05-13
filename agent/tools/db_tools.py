import json
from uuid import UUID

from django.db.models import Max

from research.models import Finding, ResearchSession, ToolCallLog


def _get_session(session_id) -> ResearchSession:
    if isinstance(session_id, UUID):
        session_id = str(session_id)
    return ResearchSession.objects.select_related("repo").get(id=session_id)


def save_finding(
    session_id,
    file_path,
    note,
    start_line=None,
    end_line=None,
    function_name="",
    class_name="",
    relevance_score=0.5,
) -> dict:
    """Create a Finding record for the current session."""
    session = _get_session(session_id)
    max_sequence = session.findings.aggregate(Max("sequence"))["sequence__max"] or 0
    finding = Finding.objects.create(
        session=session,
        repo=session.repo,
        file_path=file_path,
        note=note,
        start_line=start_line,
        end_line=end_line,
        function_name=function_name or "",
        class_name=class_name or "",
        relevance_score=relevance_score,
        sequence=max_sequence + 1,
    )
    return {"finding_id": str(finding.id), "saved": True}


def get_prior_findings(session_id, limit=20) -> dict:
    """Return the highest-scoring findings from previous work on this repo."""
    session = _get_session(session_id)
    findings = (
        Finding.objects.filter(repo=session.repo)
        .exclude(session=session)
        .order_by("-relevance_score", "-created_at")[: int(limit or 20)]
    )
    return {
        "findings": [
            {
                "file_path": finding.file_path,
                "start_line": finding.start_line,
                "end_line": finding.end_line,
                "function_name": finding.function_name,
                "class_name": finding.class_name,
                "note": finding.note,
                "relevance_score": finding.relevance_score,
                "session_id": str(finding.session_id),
                "created_at": finding.created_at.isoformat(),
            }
            for finding in findings
        ],
        "count": len(findings),
        "repo_sessions_total": session.repo.sessions.count(),
    }


def list_past_sessions(session_id) -> dict:
    """List completed questions previously asked about this repository."""
    session = _get_session(session_id)
    sessions = (
        ResearchSession.objects.filter(repo=session.repo, status=ResearchSession.Status.COMPLETE)
        .exclude(id=session.id)
        .order_by("-created_at")
    )
    return {
        "sessions": [
            {
                "session_id": str(item.id),
                "question": item.question,
                "created_at": item.created_at.isoformat(),
                "answer_summary": item.final_answer[:200],
            }
            for item in sessions
        ],
        "count": sessions.count(),
    }


def get_visited_files(session_id) -> dict:
    """Derive files read in this session from read_file tool logs."""
    session = _get_session(session_id)
    visited = []
    seen = set()
    for log in ToolCallLog.objects.filter(session=session, tool_name="read_file").order_by("step_number"):
        path = log.input_args.get("path")
        if path and path not in seen:
            seen.add(path)
            visited.append(path)
    return {"visited_files": visited}


def log_tool_call(
    session_id,
    tool_name,
    input_args,
    output_summary,
    output_full="",
    tokens=0,
    latency_ms=0,
    step_number=0,
    success=True,
    error="",
) -> None:
    """Persist a tool invocation log row."""
    input_args = input_args or {}
    session = _get_session(session_id)
    full_output = output_full or output_summary
    ToolCallLog.objects.create(
        session=session,
        tool_name=tool_name,
        input_args=input_args,
        output_summary=output_summary[:500],
        output_was_truncated=len(output_summary) > 500,
        output_full=full_output if isinstance(full_output, str) else json.dumps(full_output),
        tokens_in_output=tokens,
        latency_ms=latency_ms,
        step_number=step_number,
        success=success,
        error_message=error,
    )
