from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from agent.core import ResearchAgent
from research.models import ResearchSession


@shared_task(bind=True, max_retries=0)
def run_research_session(self, session_id: str):
    session = None
    try:
        session = ResearchSession.objects.select_related("repo").get(id=session_id)
        session.status = ResearchSession.Status.RUNNING
        session.started_at = timezone.now()
        session.task_id = self.request.id
        session.save(update_fields=["status", "started_at", "task_id"])

        agent = ResearchAgent(session)
        agent.run()

        session.refresh_from_db()
        session.status = ResearchSession.Status.COMPLETE
        session.completed_at = timezone.now()
        session.save(update_fields=["status", "completed_at"])

        session.repo.last_analyzed_at = timezone.now()
        session.repo.save(update_fields=["last_analyzed_at"])
        return {"session_id": str(session.id), "status": session.status}

    except SoftTimeLimitExceeded:
        if session and session.status == ResearchSession.Status.RUNNING:
            session.status = ResearchSession.Status.FAILED
            session.error_message = "Session timed out (9 minute limit)"
            session.completed_at = timezone.now()
            session.save(update_fields=["status", "error_message", "completed_at"])
        return {"session_id": str(session_id), "status": "failed", "error": "soft_time_limit"}

    except Exception as exc:
        if session is None:
            session = ResearchSession.objects.filter(id=session_id).first()
        if session:
            session.status = ResearchSession.Status.FAILED
            session.error_message = str(exc)[:1000]
            session.completed_at = timezone.now()
            session.save(update_fields=["status", "error_message", "completed_at"])
        raise
