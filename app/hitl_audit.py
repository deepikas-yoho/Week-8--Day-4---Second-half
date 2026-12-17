"""Human-in-the-loop approval and audit trail for the Week 8 Day 4 capstone.

This is a self-contained module. It uses its own SQLAlchemy metadata (AuditBase)
so it can be added to an existing FastAPI project without changing existing models.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import DateTime, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


# Use DATABASE_URL from your .env. Example:
# postgresql+psycopg2://postgres:YOUR_PASSWORD@localhost:5432/ai_chat_db
import os
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./hitl_audit.db")
_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class AuditBase(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AgentRun(AuditBase):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    status: Mapped[str] = mapped_column(String(30), default="running", index=True)
    state_json: Mapped[str] = mapped_column(Text, default="{}")  # Full resumable agent state
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PendingAction(AuditBase):
    __tablename__ = "pending_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(100))
    input_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reviewer: Mapped[str | None] = mapped_column(String(150), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentStep(AuditBase):
    __tablename__ = "agent_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    thought: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(String(100), default="")
    input_json: Mapped[str] = mapped_column(Text, default="{}")
    observation: Mapped[str] = mapped_column(Text, default="")
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30), default="completed")
    reviewer: Mapped[str | None] = mapped_column(String(150), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# Basic privacy filter: never persist common credentials, emails, or phone numbers.
_SECRET_PATTERNS = [
    (re.compile(r"(?i)(api[_-]?key|password|secret|token)\s*[:=]\s*[^,\s\"']+"), r"\1=[REDACTED]"),
    (re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I), "[EMAIL_REDACTED]"),
    (re.compile(r"(?<!\w)(?:\+?\d[\d .()-]{7,}\d)(?!\w)"), "[PHONE_REDACTED]"),
]

def redact(value: Any) -> Any:
    """Redact likely secrets and direct identifiers before writing audit data."""
    if isinstance(value, dict):
        return {str(k): ("[REDACTED]" if re.search(r"(?i)(password|secret|api[_-]?key|access[_-]?token)", str(k))
                         else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        result = value
        for pattern, replacement in _SECRET_PATTERNS:
            result = pattern.sub(replacement, result)
        return result
    return value


def safe_json(value: Any) -> str:
    return json.dumps(redact(value), default=str)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


APPROVAL_REQUIRED = {"draft_email", "update_crm"}


def log_step(
    db: Session, run_id: str, *, thought: str = "", action: str = "",
    input_data: Any = None, observation: str = "", tokens: int = 0,
    status: str = "completed", reviewer: str | None = None,
    reviewed_at: datetime | None = None,
) -> AgentStep:
    step = AgentStep(
        run_id=run_id,
        thought=redact(thought),
        action=action,
        input_json=safe_json(input_data or {}),
        observation=redact(observation),
        tokens=max(0, int(tokens)),
        status=status,
        reviewer=reviewer,
        reviewed_at=reviewed_at,
    )
    db.add(step)
    db.flush()
    return step


def execute_action(action: str, payload: dict[str, Any]) -> str:
    """Replace these demo handlers with your real email/CRM integrations."""
    if action == "draft_email":
        return "Email sent successfully (demo handler)."  # Call email provider here.
    if action == "update_crm":
        return "CRM record updated successfully (demo handler)."  # Call CRM here.
    if action == "summarize":
        return "Summary generated successfully."
    raise ValueError(f"Unsupported action: {action}")


def create_agent_run(db: Session, action: str, payload: dict[str, Any], thought: str = "") -> dict:
    """Start a run; protected actions pause and persist all state for later resume."""
    if action not in APPROVAL_REQUIRED and action != "summarize":
        raise HTTPException(status_code=400, detail="Unsupported action")

    run = AgentRun(status="running", state_json=safe_json({
        "current_action": action,
        "action_input": payload,
        "next_step": "execute",
        "agent_context": {"thought": thought},
    }))
    db.add(run)
    db.flush()

    if action in APPROVAL_REQUIRED:
        pending = PendingAction(run_id=run.id, action=action, input_json=safe_json(payload))
        db.add(pending)
        run.status = "paused_for_approval"
        log_step(db, run.id, thought=thought or "Action requires human approval.",
                 action=action, input_data=payload,
                 observation="Paused: waiting for reviewer approval.",
                 status="awaiting_approval")
        db.commit()
        return {"run_id": run.id, "status": run.status, "pending_action_id": pending.id}

    observation = execute_action(action, payload)
    run.status = "completed"
    run.updated_at = utcnow()
    log_step(db, run.id, thought=thought, action=action, input_data=payload,
             observation=observation, status="completed")
    db.commit()
    return {"run_id": run.id, "status": run.status, "observation": observation}


def review_action(db: Session, pending_id: str, *, approve: bool,
                  reviewer: str, note: str = "") -> dict:
    pending = db.get(PendingAction, pending_id)
    if not pending:
        raise HTTPException(status_code=404, detail="Pending action not found")
    if pending.status != "pending":
        raise HTTPException(status_code=409, detail="This action has already been reviewed")

    run = db.get(AgentRun, pending.run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Agent run not found")

    now = utcnow()
    pending.status = "approved" if approve else "rejected"
    pending.reviewer = redact(reviewer)
    pending.reviewed_at = now
    pending.decision_note = redact(note)

    if approve:
        # Resume from the persisted full state after reviewer approval.
        state = json.loads(run.state_json)
        observation = execute_action(state["current_action"], state["action_input"])
        state["next_step"] = "done"
        state["last_observation"] = observation
        run.state_json = safe_json(state)
        run.status = "completed"
        step_status = "approved_and_completed"
    else:
        observation = f"Action rejected by reviewer {reviewer}. Agent will not execute it."
        run.status = "rejected"
        step_status = "rejected"

    run.updated_at = now
    log_step(db, run.id, thought="Human reviewer decision recorded.",
             action=pending.action, input_data=json.loads(pending.input_json),
             observation=observation, status=step_status,
             reviewer=reviewer, reviewed_at=now)
    db.commit()
    return {"run_id": run.id, "status": run.status, "decision": pending.status,
            "reviewer": reviewer, "observation": observation}


class StartRunRequest(BaseModel):
    action: str = Field(..., examples=["draft_email", "update_crm", "summarize"])
    payload: dict[str, Any] = Field(default_factory=dict)
    thought: str = ""


class ReviewRequest(BaseModel):
    reviewer: str = Field(..., min_length=1, max_length=150)
    note: str = ""


router = APIRouter()


@router.post("/runs")
def start_run(body: StartRunRequest, db: Session = Depends(get_db)):
    return create_agent_run(db, body.action, body.payload, body.thought)


@router.post("/pending-actions/{pending_id}/approve")
def approve_action(pending_id: str, body: ReviewRequest, db: Session = Depends(get_db)):
    return review_action(db, pending_id, approve=True, reviewer=body.reviewer, note=body.note)


@router.post("/pending-actions/{pending_id}/reject")
def reject_action(pending_id: str, body: ReviewRequest, db: Session = Depends(get_db)):
    return review_action(db, pending_id, approve=False, reviewer=body.reviewer, note=body.note)


@router.get("/runs")
def list_runs(db: Session = Depends(get_db)):
    runs = db.scalars(select(AgentRun).order_by(AgentRun.created_at.desc())).all()
    return [{"id": r.id, "status": r.status, "created_at": r.created_at,
             "updated_at": r.updated_at} for r in runs]


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)):
    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    steps = db.scalars(select(AgentStep).where(AgentStep.run_id == run_id)
                       .order_by(AgentStep.timestamp)).all()
    pending = db.scalars(select(PendingAction).where(PendingAction.run_id == run_id)).all()
    return {
        "id": run.id,
        "status": run.status,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "state": json.loads(run.state_json),
        "pending_actions": [{
            "id": p.id, "action": p.action, "status": p.status,
            "reviewer": p.reviewer, "reviewed_at": p.reviewed_at,
            "decision_note": p.decision_note,
        } for p in pending],
        "steps": [{
            "id": s.id, "timestamp": s.timestamp, "thought": s.thought,
            "action": s.action, "input": json.loads(s.input_json),
            "observation": s.observation, "tokens": s.tokens, "status": s.status,
            "reviewer": s.reviewer, "reviewed_at": s.reviewed_at,
        } for s in steps],
    }


@router.get("/runs/{run_id}/report.pdf")
def export_run_pdf(run_id: str, db: Session = Depends(get_db)):
    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    steps = db.scalars(select(AgentStep).where(AgentStep.run_id == run_id)
                       .order_by(AgentStep.timestamp)).all()
    from io import BytesIO
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 50
    pdf.setTitle(f"Agent Run {run_id}")
    pdf.setFont("Helvetica-Bold", 15)
    pdf.drawString(40, y, "Agent Run Audit Report")
    y -= 28
    pdf.setFont("Helvetica", 9)
    for line in [f"Run ID: {run.id}", f"Status: {run.status}",
                 f"Created: {run.created_at}", f"Updated: {run.updated_at}", ""]:
        pdf.drawString(40, y, line[:115]); y -= 15
    for step in steps:
        lines = [
            f"Step {step.id} | {step.timestamp} | {step.status}",
            f"Action: {step.action} | Tokens: {step.tokens}",
            f"Thought: {step.thought}",
            f"Input: {step.input_json}",
            f"Observation: {step.observation}",
            f"Reviewer: {step.reviewer or '-'} | Reviewed: {step.reviewed_at or '-'}",
            "",
        ]
        for line in lines:
            # Basic wrapping keeps long audit fields within the page.
            chunks = [line[i:i+105] for i in range(0, max(1, len(line)), 105)]
            for chunk in chunks:
                if y < 55:
                    pdf.showPage(); pdf.setFont("Helvetica", 9); y = height - 50
                pdf.drawString(40, y, chunk)
                y -= 13
    pdf.save()
    return Response(content=buffer.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="run-{run_id}.pdf"'})


def create_tables():
    AuditBase.metadata.create_all(bind=engine)


# Standalone app entry point: uvicorn app.hitl_audit:app --reload
app = FastAPI(title="Week 8 Day 4 - HITL Agent Audit")
app.include_router(router)
@app.on_event("startup")
def startup():
    create_tables()
