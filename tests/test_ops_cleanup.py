"""Tests for /api/health liveness split, SMTP retry behavior, and safe/staging cleanup."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import smtplib
from unittest.mock import patch
import uuid

import psycopg
from psycopg.rows import dict_row
from starlette.requests import Request

from backend.app.auth import database as auth_db, mailer
from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.ops import cleanup
from backend.app.reports import service as report_service
from backend.app.web import handler
from backend.app.workflow import service as workflow_service


def _health_request(query: str = ""):
    req = Request({"type": "http", "method": "GET", "path": "/api/health", "query_string": query.encode("ascii"), "headers": []})
    return handler.Handler(req).dispatch()


# 1. Verify /api/health skips DB by default and checks DB only on ?db=1.
with patch.object(auth_db, "healthcheck", side_effect=AssertionError("Default /api/health must not wake Postgres")):
    live_res = _health_request("")
    assert live_res.status_code == 200 and json.loads(live_res.body) == {"ok": True}

with patch.object(auth_db, "healthcheck", return_value=True) as db_chk:
    ready_res = _health_request("db=1")
    assert ready_res.status_code == 200 and json.loads(ready_res.body) == {"ok": True, "db": True}
    assert db_chk.call_count == 1

with patch.object(auth_db, "healthcheck", return_value=False):
    down_res = _health_request("db=1")
    assert down_res.status_code == 503 and json.loads(down_res.body) == {"ok": False, "db": False}

# 2. Verify transient SMTP errors retry up to 3 total attempts; permanent auth errors fail immediately.
class _FlakySmtp:
    attempts = 0

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def starttls(self, context=None):
        pass

    def login(self, *_args):
        pass

    def send_message(self, _message):
        _FlakySmtp.attempts += 1
        if _FlakySmtp.attempts < 3:
            raise TimeoutError("Temporary SMTP timeout")


class _AuthFailSmtp(_FlakySmtp):
    auth_attempts = 0

    def login(self, *_args):
        _AuthFailSmtp.auth_attempts += 1
        raise smtplib.SMTPAuthenticationError(535, b"Invalid credentials")


with patch.object(mailer, "SMTP_RETRY_DELAYS", (0.0, 0.0)), patch.object(mailer.smtplib, "SMTP", _FlakySmtp):
    _FlakySmtp.attempts = 0
    mailer.send_email("test@valux.test", "Subject", "Body")
    assert _FlakySmtp.attempts == 3

with patch.object(mailer, "SMTP_RETRY_DELAYS", (0.0, 0.0)), patch.object(mailer, "SMTP_USERNAME", "smtp-user"), patch.object(mailer.smtplib, "SMTP", _AuthFailSmtp):
    _AuthFailSmtp.auth_attempts = 0
    try:
        mailer.send_email("test@valux.test", "Subject", "Body")
        raise AssertionError("Expected SMTPAuthenticationError")
    except smtplib.SMTPAuthenticationError:
        assert _AuthFailSmtp.auth_attempts == 1

# 3. Verify cleanup module staging guard, expired session/token purge, preview cleanup, and staging FK deletion.
database = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield database


try:
    with patch.dict("os.environ", {"VALUX_ENV_NAME": "prod"}):
        try:
            cleanup.run_cleanup(include_staging_tasks=True)
            raise AssertionError("Staging task purge must refuse non-staging environments")
        except RuntimeError as error:
            assert "VALUX_ENV_NAME=staging" in str(error)

    suffix = uuid.uuid4().hex[:8]
    ceo_id = uuid.uuid4()
    database.execute(
        "INSERT INTO auth.users (id, user_id, display_name, role, status, password_hash) VALUES (%s, %s, %s, 'father', 'active', 'test')",
        (ceo_id, f"cln-{suffix}", f"Cleanup User {suffix}"),
    )
    ceo_session = {"user_id": ceo_id, "display_name": f"Cleanup User {suffix}", "role": "father", "login_id": f"cln-{suffix}"}

    with patch.object(cleanup, "connection", shared_connection), \
            patch.object(workflow_service, "connection", shared_connection), \
            patch.object(report_service, "connection", shared_connection), \
            patch.object(report_service, "_delete_physical") as physical_delete:
        old_instant = datetime.now(UTC) - timedelta(days=20)
        database.execute(
            "INSERT INTO auth.sessions (id, user_id, token_hash, scope, expires_at) VALUES (%s, %s, %s, 'full', %s)",
            (uuid.uuid4(), ceo_id, f"expired-sess-{suffix}", old_instant),
        )
        database.execute(
            "INSERT INTO auth.account_tokens (id, user_id, token_type, token_hash, target_email, expires_at) VALUES (%s, %s, 'password_reset', %s, 'a@valux.test', %s)",
            (uuid.uuid4(), ceo_id, f"expired-tok-{suffix}", old_instant),
        )
        today = tenant_today()
        est = workflow_service.create_task({
            "institutionCode": "CANARA", "branch": "Cleanup Branch", "customerName": f"Est Cleanup {suffix}",
            "propertyBrief": "Site", "reportKey": "estimation", "priority": "Normal",
            "assignee": ceo_session["login_id"], "initialNote": "Created",
            "assignedDate": today.isoformat(), "dueDate": today.isoformat(),
        }, ceo_session)
        draft_res = report_service.save_draft(est["id"], {"reportKey": "estimation", "payload": {"details": {"workMode": "online"}, "summary": {"totalEstimatedCost": 100}}}, ceo_session)
        report_service.register_artifact(
            est["id"], ceo_session, content=b"%PDF-1.4\n1\n%%EOF\n",
            filename="old-preview.pdf", artifact_type="preview_pdf", source="generated",
            payload=draft_res["payload"], current=False,
        )
        fresh_version = workflow_service.get_task(est["id"])["version"]
        est = workflow_service.cancel(est["id"], {"version": fresh_version, "reason": "Created by Mistake", "note": "Cancelled"}, ceo_session)
        assert physical_delete.call_count >= 1
        assert database.execute(
            "SELECT COUNT(*) AS count FROM app.stored_files sf JOIN app.task_artifacts a ON a.stored_file_id = sf.id WHERE a.task_id = %s AND sf.removed_at IS NULL",
            (uuid.UUID(est["internalId"]),),
        ).fetchone()["count"] == 0

        # Routine hygiene (include_staging_tasks=False) runs cleanly under the least-privilege runtime role.
        old_preview_task = workflow_service.create_task({
            "institutionCode": "CANARA", "branch": "Cleanup Branch", "customerName": f"Stale Preview {suffix}",
            "propertyBrief": "Site", "reportKey": "estimation", "priority": "Normal",
            "assignee": ceo_session["login_id"], "initialNote": "Created",
            "assignedDate": today.isoformat(), "dueDate": today.isoformat(),
        }, ceo_session)
        old_draft = report_service.save_draft(old_preview_task["id"], {"reportKey": "estimation", "payload": {"details": {"workMode": "online"}, "summary": {"totalEstimatedCost": 100}}}, ceo_session)
        old_preview = report_service.register_artifact(
            old_preview_task["id"], ceo_session, content=b"%PDF-1.4\n1\n%%EOF\n",
            filename="stale-preview.pdf", artifact_type="preview_pdf", source="generated",
            payload=old_draft["payload"], current=False,
        )
        database.execute("UPDATE app.task_artifacts SET created_at = %s WHERE id = %s", (old_instant, uuid.UUID(old_preview["artifactId"])))
        database.execute("UPDATE app.report_drafts SET preview_artifact_id = NULL WHERE task_id = %s", (uuid.UUID(old_preview_task["internalId"]),))
        with patch.dict("os.environ", {"VALUX_ENV_NAME": "prod"}):
            hygiene = cleanup.run_cleanup(include_staging_tasks=False)
            assert hygiene["previews_pruned"] >= 1
            assert hygiene["sessions_pruned"] >= 1
            assert hygiene["tokens_pruned"] >= 1
            assert hygiene["staging_tasks_pruned"] == 0
            assert database.execute("SELECT 1 FROM app.tasks WHERE id = %s", (uuid.UUID(est["internalId"]),)).fetchone() is not None

        # Staging QA task purge requires both VALUX_ENV_NAME=staging and owner privileges (MIGRATION_DATABASE_URL).
        migration_url = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
        if migration_url:
            owner_db = psycopg.connect(migration_url, row_factory=dict_row, autocommit=False)
            try:
                @contextmanager
                def owner_connection(*_args, **_kwargs):
                    yield owner_db

                with patch.object(cleanup, "connection", owner_connection), \
                        patch.object(workflow_service, "connection", owner_connection), \
                        patch.dict("os.environ", {"VALUX_ENV_NAME": "staging", "STAGING_TASK_RETENTION_DAYS": "14"}):
                    owner_db.execute(
                        "INSERT INTO auth.users (id, user_id, display_name, role, status, password_hash) VALUES (%s, %s, %s, 'father', 'active', 'test')",
                        (ceo_id, f"cln-own-{suffix}", f"Cleanup Owner {suffix}"),
                    )
                    stg_task = workflow_service.create_task({
                        "institutionCode": "CANARA", "branch": "Cleanup Branch", "customerName": f"Staging Purge {suffix}",
                        "propertyBrief": "Site", "reportKey": "estimation", "priority": "Normal",
                        "assignee": f"cln-own-{suffix}", "initialNote": "Created",
                        "assignedDate": today.isoformat(), "dueDate": today.isoformat(),
                    }, {**ceo_session, "login_id": f"cln-own-{suffix}", "display_name": f"Cleanup Owner {suffix}"})
                    owner_db.execute("UPDATE app.tasks SET created_at = %s WHERE id = %s", (old_instant, uuid.UUID(stg_task["internalId"])))
                    res = cleanup.run_cleanup(include_staging_tasks=True)
                    assert res["staging_tasks_pruned"] >= 1
                    assert owner_db.execute("SELECT 1 FROM app.tasks WHERE id = %s", (uuid.UUID(stg_task["internalId"]),)).fetchone() is None
                    assert owner_db.execute("SELECT 1 FROM auth.users WHERE id = %s", (ceo_id,)).fetchone() is not None
            finally:
                owner_db.rollback()
                owner_db.close()

    print("PASS: /api/health liveness split, transient SMTP retry, and staging-guarded cleanup verified")
finally:
    database.rollback()
    database.close()
