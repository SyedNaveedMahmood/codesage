#!/usr/bin/env python
"""
Run after starting Django and a Celery worker:
  python scripts/seed_data.py
"""
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "codesage.settings")

import django

django.setup()

BASE_URL = os.environ.get("CODESAGE_API_BASE_URL", "http://localhost:8000/api")

SESSIONS = [
    {
        "repo_url": "https://github.com/tiangolo/fastapi",
        "question": "How does FastAPI handle dependency injection internally?",
    },
    {
        "repo_url": "https://github.com/tiangolo/fastapi",
        "question": "Where is response validation error handling implemented?",
    },
    {
        "repo_url": "https://github.com/celery/celery",
        "question": "Where is task retry logic implemented, and what backoff strategies are supported?",
    },
]


def raise_with_body(response: requests.Response):
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        print(f"HTTP {response.status_code} from {response.url}")
        try:
            print(response.json())
        except ValueError:
            print(response.text)
        raise exc


def poll_until_done(session_id: str, timeout: int = 300) -> dict:
    for _ in range(timeout // 5):
        response = requests.get(f"{BASE_URL}/sessions/{session_id}/", timeout=15)
        raise_with_body(response)
        data = response.json()
        if data["status"] in ("complete", "failed"):
            return data
        print(f"  [{data['status']}] waiting...")
        time.sleep(5)
    return {"status": "timeout"}


def main():
    for index, payload in enumerate(SESSIONS, 1):
        print(f"\n=== Session {index}/{len(SESSIONS)} ===")
        print(f"Repo: {payload['repo_url']}")
        print(f"Q: {payload['question']}")

        response = requests.post(f"{BASE_URL}/sessions/", json=payload, timeout=30)
        raise_with_body(response)
        data = response.json()
        session_id = data.get("session_id")
        print(f"Session ID: {session_id} | Status: {data.get('status')}")

        result = poll_until_done(session_id)
        print(f"Final status: {result['status']}")
        if result["status"] == "complete":
            print(f"Answer preview: {result.get('answer', '')[:200]}...")
            refs = result.get("references", [])
            metadata = result.get("metadata", {})
            print(f"References: {len(refs)}")
            print(
                "Tool calls: "
                f"{metadata.get('total_tool_calls')} | "
                f"Prior knowledge used: {metadata.get('prior_knowledge_used')}"
            )
        elif result["status"] == "failed":
            print(f"Error: {result.get('error_message')}")

        if index < len(SESSIONS):
            time.sleep(10)

    print("\nSeed complete. Visit http://localhost:8000/admin/ to browse data.")


if __name__ == "__main__":
    main()
