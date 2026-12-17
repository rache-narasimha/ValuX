"""Regression tests for monthly/yearly CEO HTML summaries, CC mailer, and daily ops status."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
import json
from unittest.mock import patch
import uuid

import psycopg
from psycopg.rows import dict_row

from backend.app.auth import mailer
from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.ops import backup, status_report
from backend.app.workflow import periodic_digest, service
from tests.test_ops_backup import FakeS3Client

suffix = uuid.uuid4().hex[:8]
father_id = uuid.uuid4()
employee_id = uuid.uuid4()
father = {
    "user_id": father_id,
    "display_name": f"CEO Summary {suffix}",
    "role": "father",
    "login_id": f"ceo-sum-{suffix}",
}
employee = {
    "user_id": employee_id,
    "display_name": f"Emp Summary {suffix}",
    "role": "employee",
    "login_id": f"emp-sum-{suffix}",
}

# Verify window resolution.
assert periodic_digest.resolve_monthly_window(date(2027, 1, 1)) == (
    "2026-12",
    "December 2026",
    date(2026, 12, 1),
    date(2026, 12, 31),
)
assert periodic_digest.resolve_monthly_window(period="2026-02") == (
    "2026-02",
    "February 2026",
    date(2026, 2, 1),
    date(2026, 2, 28),
)
assert periodic_digest.resolve_yearly_window(date(2027, 1, 1)) == (
    "2026",
    "2026",
    date(2026, 1, 1),
    date(2026, 12, 31),
)

# Verify CC + HTML table message construction cleanly.
msg = mailer.build_message(
    "racheshiva@gmail.com",
    "Periodic Test",
    "Plain fallback",
    cc=["rachevenkatasainarasimha@gmail.com", "RACHEVENKATASAINARASIMHA@gmail.com"],
    html_body="<table><tr><td>OK</td></tr></table>",
)
assert msg["To"] == "racheshiva@gmail.com"
assert msg["Cc"] == "rachevenkatasainarasimha@gmail.com"
assert "<table><tr><td>OK</td></tr></table>" in msg.get_body(preferencelist=("html",)).get_content()

today = tenant_today()
database = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield database


orig_service_conn = service.connection
orig_periodic_conn = periodic_digest.connection
orig_status_conn = status_report.connection
orig_send_periodic = periodic_digest.send_email

service.connection = shared_connection
periodic_digest.connection = shared_connection
status_report.connection = shared_connection

try:
    for actor in (father, employee):
        database.execute(
            """
            INSERT INTO auth.users
                (id, user_id, display_name, role, status, password_hash, must_change_password)
            VALUES (%s, %s, %s, %s, 'active', 'test-hash', FALSE)
            """,
            (actor["user_id"], actor["login_id"], actor["display_name"], actor["role"]),
        )

    # Create isolated test institutions inside this rolled-back transaction so
    # existing dev tasks in local DB can never interfere with Top-3 ranking checks.
    inst_codes = []
    for idx in range(1, 6):
        code = f"Z{idx}{suffix[:4].upper()}"
        database.execute(
            """
            INSERT INTO app.institutions (id, code, name, institution_type, color, active)
            VALUES (%s, %s, %s, 'Bank', '#087ea4', TRUE)
            """,
            (uuid.uuid4(), code, f"Test Bank {idx} {suffix}"),
        )
        inst_codes.append(code)
    c1, c2, c3, c4, c5 = inst_codes

    # Use a synthetic prior month/year window isolated from any other test rows.
    # Choose a fixed historical test year so assigned_date won't collide with today's tasks.
    jan_1_next = date(2025, 1, 1)
    dec_date = date(2024, 12, 12)
    nov_date = date(2024, 11, 10)
    oct_date = date(2024, 10, 8)
    older_year_date = date(2023, 9, 15)

    def make_task(
        inst_code: str,
        report_key: str,
        assigned: date,
        status_target: str,
        *,
        agreed: int | None,
        received: int = 0,
        linked_estimation_id: str | None = None,
        linked_valuation_id: str | None = None,
    ) -> str:
        payload: dict = {
            "institutionCode": inst_code,
            "branch": f"Branch-{uuid.uuid4().hex[:4]}",
            "customerName": f"Owner {uuid.uuid4().hex[:8]} {suffix}",
            "propertyBrief": f"Survey {uuid.uuid4().hex[:6]}",
            "reportKey": report_key,
            "priority": "Normal",
            "assignee": None if status_target == "Unassigned" else employee["display_name"],
            "assignedDate": assigned.isoformat(),
            "dueDate": (assigned + timedelta(days=5)).isoformat(),
            "initialNote": "Test note.",
            "allowDuplicate": True,
        }
        if linked_estimation_id:
            payload["linkedEstimationId"] = linked_estimation_id
        if linked_valuation_id:
            payload["linkedValuationId"] = linked_valuation_id
        created = service.create_task(payload, father)
        tid = uuid.UUID(created["internalId"])
        if status_target == "On Hold":
            database.execute(
                "UPDATE app.tasks SET status = 'On Hold', hold_reason = 'Awaiting Documents' WHERE id = %s",
                (tid,),
            )
        elif status_target == "Completed":
            database.execute(
                "UPDATE app.tasks SET status = 'Completed', completed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
                (tid,),
            )
        elif status_target == "Closed":
            database.execute(
                "UPDATE app.tasks SET status = 'Closed', completed_at = NOW(), closed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
                (tid,),
            )
        elif status_target == "Cancelled":
            database.execute(
                "UPDATE app.tasks SET status = 'Cancelled', assignee_user_id = NULL, assignee_name_snapshot = NULL, cancellation_reason = 'Duplicate Entry' WHERE id = %s",
                (tid,),
            )
        database.execute(
            "UPDATE app.task_payments SET agreed_fee = %s, received_amount = %s WHERE task_id = %s",
            (agreed, received, tid),
        )
        return created["id"]

    def make_direct_linked_task(
        inst_code: str,
        report_key: str,
        report_group: str,
        assigned: date,
        status_target: str,
        *,
        agreed: int,
        received: int,
        linked_estimation_uuid: str | None = None,
        linked_valuation_uuid: str | None = None,
    ) -> None:
        inst = database.execute("SELECT id, name, institution_type FROM app.institutions WHERE code = %s", (inst_code,)).fetchone()
        tid = uuid.uuid4()
        code = f"TST-{report_group[:3].upper()}-{uuid.uuid4().hex[:8].upper()}"
        is_completed = status_target in ("Completed", "Closed")
        database.execute(
            """
            INSERT INTO app.tasks (
                id, task_code, report_key, report_group, institution_id,
                institution_code_snapshot, institution_name_snapshot, institution_type_snapshot,
                branch, customer_name, property_brief, assignee_user_id, assignee_name_snapshot,
                created_by_user_id, priority, status, hold_reason, assigned_date, due_date,
                linked_estimation_task_id, linked_valuation_task_id,
                completed_at, closed_at, report_generated_at
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                'Adoni', %s, 'Plot 12', %s, %s,
                %s, 'Normal', %s, %s, %s, %s,
                %s, %s,
                CASE WHEN %s THEN NOW() ELSE NULL END,
                CASE WHEN %s THEN NOW() ELSE NULL END,
                CASE WHEN %s THEN NOW() ELSE NULL END
            )
            """,
            (
                tid, code, report_key, report_group, inst["id"],
                inst_code, inst["name"], inst["institution_type"],
                f"Direct {inst_code} {report_group} {suffix}", employee["user_id"], employee["display_name"],
                father["user_id"], status_target, "Awaiting Documents" if status_target == "On Hold" else None,
                assigned, assigned + timedelta(days=5),
                uuid.UUID(linked_estimation_uuid) if linked_estimation_uuid else None,
                uuid.UUID(linked_valuation_uuid) if linked_valuation_uuid else None,
                is_completed, status_target == "Closed", is_completed,
            ),
        )
        database.execute(
            "INSERT INTO app.task_payments (task_id, agreed_fee, received_amount) VALUES (%s, %s, %s)",
            (tid, agreed, received),
        )

    # Monthly (2024-12) tasks across institutions & all 5 report types.
    val_dec = make_task(c1, "valuation-general", dec_date, "Completed", agreed=7000000, received=1000000)      # due 6M
    est_dec = make_task(c2, "estimation", dec_date, "Completed", agreed=200000, received=0)                 # due 200k
    val_row = database.execute("SELECT id FROM app.tasks WHERE task_code = %s", (val_dec,)).fetchone()
    est_row = database.execute("SELECT id FROM app.tasks WHERE task_code = %s", (est_dec,)).fetchone()
    make_direct_linked_task(c2, "progress", "progress", dec_date, "On Hold", agreed=80000, received=40000, linked_estimation_uuid=str(est_row["id"]))   # c2 due 240k (4th)
    make_direct_linked_task(c2, "completion", "completion", dec_date, "Closed", agreed=120000, received=120000, linked_estimation_uuid=str(est_row["id"])) # due 0
    make_task(c5, "valuation-agricultural", dec_date, "Unassigned", agreed=None, received=0)                # not set
    make_direct_linked_task(c1, "valuation-general", "revaluation", dec_date, "In Progress", agreed=50000, received=50000, linked_valuation_uuid=str(val_row["id"]))  # revaluation
    make_task(c1, "valuation-general", dec_date, "Cancelled", agreed=99000000, received=0)                  # excluded from finance

    # Earlier in 2024 (2024-11 / 2024-10) plus 2023 carry-forward open due on c5.
    make_task(c3, "valuation-general", nov_date, "Completed", agreed=8000000, received=0)           # due 8M (#2 all-time)
    make_task(c4, "estimation", oct_date, "Closed", agreed=250000, received=250000)                 # earned 250k, received 250k
    make_task(c5, "valuation-general", older_year_date, "Completed", agreed=9000000, received=0)    # 2023 due 9M (#1 all-time)

    sent: list[dict] = []

    def fake_send_email(recipient, subject, body, *, cc=None, html_body=None):
        sent.append({"to": recipient, "cc": list(cc or []), "subject": subject, "body": body, "html": html_body or ""})

    periodic_digest.send_email = fake_send_email

    # Test Monthly CEO Summary for 2024-12 (run_date 2025-01-01).
    m_res = periodic_digest.run_ceo_periodic_summary(
        "monthly",
        run_date=jan_1_next,
        recipients_override=["racheshiva@gmail.com"],
        cc_override=["rachevenkatasainarasimha@gmail.com"],
    )
    assert m_res["status"] == "sent"
    assert m_res["period_key"] == "2024-12"
    assert m_res["total_tasks"] == 7  # includes 1 Re-Valuation and 1 Cancelled task in the matrix
    assert len(sent) == 1
    assert sent[0]["cc"] == ["rachevenkatasainarasimha@gmail.com"]
    m_html = sent[0]["html"]
    assert "Report Type" in m_html and "Valuation" in m_html and "Re-Valuation" in m_html and "Cancelled" in m_html
    # Top 3 all-time open dues: c5 (9M), c3 (8M), c1 (6M) > c2 (240k)
    assert m_html.index(c5) < m_html.index(c3) < m_html.index(c1)
    assert c2 not in m_html  # ranked 4th in open dues, so excluded from Top 3

    # Verify idempotency on repeat monthly run.
    m_repeat = periodic_digest.run_ceo_periodic_summary(
        "monthly",
        run_date=jan_1_next,
        recipients_override=["racheshiva@gmail.com"],
        cc_override=["rachevenkatasainarasimha@gmail.com"],
    )
    assert m_repeat["status"] == "already_sent"
    assert len(sent) == 1

    # Test Yearly CEO Summary on Jan 1, 2025 (for 2024).
    y_res = periodic_digest.run_ceo_periodic_summary(
        "yearly",
        run_date=jan_1_next,
        recipients_override=["racheshiva@gmail.com"],
        cc_override=["rachevenkatasainarasimha@gmail.com"],
    )
    assert y_res["status"] == "sent"
    assert y_res["period_key"] == "2024"
    assert len(sent) == 2
    y_body = sent[1]["body"]
    # 2024 non-cancelled earned: 7M + 200k + 80k + 120k + 50k + 8M + 250k = 15,700,000
    # 2024 received: 1M + 40k + 120k + 50k + 250k = 1,460,000; due = 14,240,000
    assert "Rs. 15,700,000" in y_body
    assert "Rs. 1,460,000" in y_body
    assert "Rs. 14,240,000" in y_body
    assert "Top 3 by Total Income Earned" in sent[1]["html"]
    assert "Top 3 by Income Received" in sent[1]["html"]
    assert "Top 3 by Income Due / Pending" in sent[1]["html"]
    assert "All-time open dues including prior years" in sent[1]["html"]

    # Test Daily Ops Status collection & email formatting (with mocked HTTP + R2 + GCP metadata).
    now_utc = datetime.now(UTC)
    src_bucket = FakeS3Client({"sample/a.pdf": (b"hello", now_utc)})
    bkp_bucket = FakeS3Client(
        {
            f"db/2026-12-06/valux-prod-20261206T020000Z.dump": (b"dumpbytes", now_utc - timedelta(hours=3)),
            f"db/2026-12-06/valux-prod-20261206T020000Z.dump.sha256": (b"abc", now_utc - timedelta(hours=3)),
            backup.RESTORE_DRILL_STATUS_KEY: (
                json.dumps(
                    {
                        "status": "ok",
                        "timestamp": (now_utc - timedelta(days=1)).isoformat(),
                        "dump_key": "db/2026-12-06/valux-prod-20261206T020000Z.dump",
                        "server_version": 170012,
                        "mfa_checked": 3,
                        "contacts_checked": 2,
                        "media_checked": 0,
                    }
                ).encode("utf-8"),
                now_utc - timedelta(days=1),
            ),
        }
    )

    def fake_r2(endpoint, access_key, secret_key):
        return bkp_bucket if access_key == "bkp-k" else src_bucket

    with patch.dict(
        "os.environ",
        {
            "VALUX_ENV_NAME": "valux-prod",
            "R2_ENDPOINT_URL": "https://src.invalid",
            "R2_BUCKET": "valux-prod",
            "R2_ACCESS_KEY_ID": "src-k",
            "R2_SECRET_ACCESS_KEY": "src-s",
            "BACKUP_R2_ENDPOINT_URL": "https://bkp.invalid",
            "BACKUP_R2_BUCKET": "valux-prod-backups",
            "BACKUP_R2_ACCESS_KEY_ID": "bkp-k",
            "BACKUP_R2_SECRET_ACCESS_KEY": "bkp-s",
            "OPS_GCP_PROJECT": "",
        },
    ), patch.object(status_report, "_http_get", return_value=(200, b'{"ok": true, "db": true}', 24)) as http_mock, patch.object(
        status_report, "_tls_days_remaining", return_value=75
    ), patch.object(status_report, "_r2_client", side_effect=fake_r2):
        rep = status_report.collect_status_report(base_url="https://app.valuxtech.com")
        assert http_mock.call_args_list[0][0][0] == "https://app.valuxtech.com/api/health?db=1"
        for chk in rep["checks"]:
            assert chk.state != "FAIL", f"Unexpected FAIL in {chk.name}: {chk.summary} ({chk.detail})"
        by_name = {chk.name: chk for chk in rep["checks"]}
        assert by_name["Web App & TLS"].state == "OK"
        assert by_name["Database & Auth"].state == "OK"
        assert by_name["R2 Object Storage"].state == "OK"
        assert by_name["Daily Backups"].state == "OK"
        assert by_name["Sunday Restore Drill"].state == "OK"
        assert by_name["WhatsApp Outbox"].state == "OK"
        subj, plain, html_body = status_report.format_status_email(rep)
        assert "[ValuX Ops Status:" in subj
        assert "valux-prod" in subj
        assert "Web App &amp; TLS" in html_body
        assert "Daily Backups" in html_body
        assert "Sunday Restore Drill" in html_body
        assert "WhatsApp Outbox" in plain

    # Test Cloud Run Errors (24h) check: metadata error must WARN (never silently OK),
    # and ERROR log entries must surface the service/job source in WARN details.
    class _FakeResp:
        def __init__(self, payload: dict):
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    with patch.dict("os.environ", {"OPS_GCP_PROJECT": "valux-prod"}), patch.object(
        status_report, "urlopen", side_effect=OSError("metadata down")
    ):
        meta_err = status_report.check_gcp_runtime()
        assert meta_err.state == "WARN", f"Expected WARN on metadata failure, got {meta_err}"
        assert "metadata unavailable" in meta_err.summary

    def fake_urlopen(req, timeout=0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "metadata.google.internal" in url:
            return _FakeResp({"access_token": "tok-test"})
        return _FakeResp(
            {
                "entries": [
                    {
                        "resource": {
                            "type": "cloud_run_revision",
                            "labels": {"service_name": "valux-prod-wa-worker"},
                        },
                        "httpRequest": {"status": 500},
                    }
                ]
            }
        )

    with patch.dict("os.environ", {"OPS_GCP_PROJECT": "valux-prod"}), patch.object(
        status_report, "urlopen", side_effect=fake_urlopen
    ):
        log_warn = status_report.check_gcp_runtime()
        assert log_warn.state == "WARN", f"Expected WARN on error entries, got {log_warn}"
        assert "1 ERROR log(s)" in log_warn.summary
        assert "valux-prod-wa-worker" in log_warn.detail
        assert "HTTP 500" in log_warn.detail

    print("PASS: monthly/yearly CEO matrix & Top-3 summaries, HTML/CC emails, and daily ops status report")
finally:
    database.rollback()
    database.close()
    service.connection = orig_service_conn
    periodic_digest.connection = orig_periodic_conn
    status_report.connection = orig_status_conn
    periodic_digest.send_email = orig_send_periodic
