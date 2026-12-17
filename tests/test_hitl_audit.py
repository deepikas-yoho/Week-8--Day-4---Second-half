import json
import os
import tempfile

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Use an isolated SQLite database for tests.
fd, db_path = tempfile.mkstemp(suffix=".db")
os.close(fd)
test_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
TestSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

from app.hitl_audit import AuditBase, app, get_db, AgentRun, AgentStep, PendingAction, redact

AuditBase.metadata.create_all(test_engine)

def override_get_db():
    db = TestSession()
    try:
        yield db
    finally:
        db.close()

app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


def test_protected_action_pauses_then_approves_and_completes():
    response = client.post("/runs", json={
        "action": "draft_email",
        "payload": {"to": "customer@example.com", "subject": "Hello"},
        "thought": "Prepare customer email"
    })
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "paused_for_approval"

    review = client.post(f"/pending-actions/{data['pending_action_id']}/approve",
                         json={"reviewer": "team_lead", "note": "Looks good"})
    assert review.status_code == 200
    assert review.json()["status"] == "completed"

    history = client.get(f"/runs/{data['run_id']}").json()
    assert history["status"] == "completed"
    assert history["pending_actions"][0]["status"] == "approved"
    assert len(history["steps"]) == 2


def test_protected_action_can_be_rejected():
    response = client.post("/runs", json={
        "action": "update_crm",
        "payload": {"record_id": "123", "status": "qualified"}
    })
    data = response.json()
    review = client.post(f"/pending-actions/{data['pending_action_id']}/reject",
                         json={"reviewer": "supervisor", "note": "Incorrect record"})
    assert review.status_code == 200
    assert review.json()["status"] == "rejected"
    assert "rejected" in review.json()["observation"].lower()


def test_audit_redacts_email_and_secret():
    cleaned = redact({"email": "person@example.com", "api_key": "abc123"})
    assert "person@example.com" not in json.dumps(cleaned)
    assert cleaned["api_key"] == "[REDACTED]"


def test_run_history_endpoint():
    response = client.post("/runs", json={"action": "summarize", "payload": {"text": "hello"}})
    run_id = response.json()["run_id"]
    assert client.get("/runs").status_code == 200
    assert client.get(f"/runs/{run_id}").status_code == 200
