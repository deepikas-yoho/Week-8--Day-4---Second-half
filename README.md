# Week 8 Day 4 - AI Agents + Capstone

This add-on implements:
- Approval-required actions: `draft_email` and `update_crm`
- `pending_actions` table and approve/reject endpoints
- Persisted full agent state and resume after approval
- `agent_steps` audit trail
- `GET /runs` and `GET /runs/{id}`
- Basic redaction of email addresses, phone numbers and common secrets
- PDF export endpoint
- Tests for approval, rejection, history and redaction

## Run in your existing project folder

1. Copy `app/hitl_audit.py` into your existing `app` folder and `tests/test_hitl_audit.py` into `tests`.
2. Install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

   Merge the listed dependencies into your existing `requirements.txt`; do not replace existing dependencies blindly.

3. Make sure your `.env` has `DATABASE_URL` pointing to `ai_chat_db`. Load `.env` before starting the app (for example with `python-dotenv` if your project does not already do so).

4. For a standalone test of this module, run:

   ```powershell
   uvicorn app.hitl_audit:app --reload
   ```

   This standalone app creates its audit tables on startup. If you want these endpoints in your existing `app.main:app`, use:

   ```python
   from app.hitl_audit import router as hitl_router, create_tables
   app.include_router(hitl_router)
   ```

   Call `create_tables()` during your application's startup. The module uses a separate `AuditBase` metadata so it does not interfere with your existing SQLAlchemy models.

## API examples

Start an approval-required email run:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/runs `
  -ContentType "application/json" `
  -Body '{"action":"draft_email","payload":{"to":"customer@example.com","subject":"Welcome","body":"Hello"},"thought":"Prepare welcome email"}'
```

The response contains `run_id` and `pending_action_id`. Approve it:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/pending-actions/PENDING_ID/approve `
  -ContentType "application/json" `
  -Body '{"reviewer":"reviewer1","note":"Approved"}'
```

Reject an action using `/pending-actions/PENDING_ID/reject` with the same JSON body.

Read run history:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/runs
Invoke-RestMethod http://127.0.0.1:8000/runs/RUN_ID
```

Download PDF report in a browser:

`http://127.0.0.1:8000/runs/RUN_ID/report.pdf`

## Tests

```powershell
python -m pytest -q
```

## Important integration notes

- The email and CRM handlers are demo placeholders in `execute_action()`. Connect your actual email and CRM services there. Do not send or modify real records until the reviewer has approved.
- Add authentication and role-based authorization to reviewer endpoints before production use.
- The redaction function is a basic safety filter, not a guarantee that all PII is removed. Extend it for the fields and data formats used by your application.
- For production, use database migrations (Alembic) rather than relying only on `create_all()`.
