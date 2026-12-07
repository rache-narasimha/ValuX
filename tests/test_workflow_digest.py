"""Regression tests for the daily morning workflow follow-up digest."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
import uuid

import psycopg
from psycopg.rows import dict_row

from backend.app.auth import mailer
from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.workflow import digest, service


suffix = uuid.uuid4().hex[:8]
father_id = uuid.uuid4()
employee_id = uuid.uuid4()
father = {
    "user_id": father_id,
    "display_name": f"Digest Father {suffix}",
    "role": "father",
    "login_id": f"digest-father-{suffix}",
}
employee = {
    "user_id": employee_id,
    "display_name": f"Digest Employee {suffix}",
    "role": "employee",
    "login_id": f"digest-employee-{suffix}",
}

# Verify recipient parsing & validation cleanly before DB setup.
assert digest.digest_recipients("racheshiva@gmail.com, RACHESHIVA@GMAIL.COM, ops@valuxtech.com") == [
    "racheshiva@gmail.com",
    "ops@valuxtech.com",
]
try:
    digest.digest_recipients("not-an-email")
except ValueError:
    pass
else:
    raise AssertionError("Expected invalid recipient address to raise ValueError.")


today = tenant_today()
database = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield database


original_service_conn = service.connection
original_digest_conn = digest.connection
original_send_email = digest.send_email

service.connection = shared_connection
digest.connection = shared_connection

try:
    for actor in (father, employee):
        database.execute(
            """
            INSERT INTO auth.users
                (id, user_id, display_name, role, status, password_hash, must_change_password)
            VALUES (%s, %s, %s, %s, 'active', 'digest-test-only', FALSE)
            """,
            (actor["user_id"], actor["login_id"], actor["display_name"], actor["role"]),
        )

    def create_sample_task(customer: str, *, assigned_days_ago: int, due_offset_days: int) -> dict:
        assigned = today - timedelta(days=assigned_days_ago)
        due = today + timedelta(days=due_offset_days)
        return service.create_task(
            {
                "institutionCode": "CANARA",
                "branch": "Adoni",
                "customerName": f"{customer} {suffix}",
                "propertyBrief": f"Plot at {customer}",
                "reportKey": "valuation-general",
                "priority": "High",
                "assignee": employee["display_name"],
                "assignedDate": assigned.isoformat(),
                "dueDate": due.isoformat(),
                "initialNote": "Acknowledged for digest testing.",
                "allowDuplicate": True,
            },
            father,
        )

    # 1. Due today & overdue active tasks, plus future active task (should be ignored).
    due_today_task = create_sample_task("Due Today", assigned_days_ago=1, due_offset_days=0)
    overdue_task = create_sample_task("Overdue Active", assigned_days_ago=3, due_offset_days=-1)
    future_task = create_sample_task("Future Task", assigned_days_ago=0, due_offset_days=3)

    # 2. On-Hold task created today: 3 days later (must NOT alert yet) vs 4 days later (must alert).
    hold_task = create_sample_task("Stale Hold", assigned_days_ago=6, due_offset_days=10)
    hold_task = service.put_on_hold(
        hold_task["id"],
        {"version": hold_task["version"], "reason": "Awaiting Documents", "note": "Need EC copy"},
        employee,
    )

    # 3. Payment follow-ups: overdue completed task + pending active task + cancelled task.
    overdue_payment_task = create_sample_task("Overdue Payment", assigned_days_ago=10, due_offset_days=10)
    database.execute(
        "UPDATE app.tasks SET status = 'Completed', completed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
        (uuid.UUID(overdue_payment_task["internalId"]),),
    )
    database.execute(
        """
        UPDATE app.task_payments
        SET agreed_fee = 15000, received_amount = 5000, due_date = %s
        WHERE task_id = %s
        """,
        (today - timedelta(days=2), uuid.UUID(overdue_payment_task["internalId"])),
    )

    pending_payment_task = create_sample_task("Pending Payment", assigned_days_ago=2, due_offset_days=10)
    database.execute(
        """
        UPDATE app.task_payments
        SET estimated_fee = 8000, received_amount = 0, due_date = %s
        WHERE task_id = %s
        """,
        (today + timedelta(days=6), uuid.UUID(pending_payment_task["internalId"])),
    )

    cancelled_task = create_sample_task("Cancelled With Fee", assigned_days_ago=4, due_offset_days=-2)
    database.execute(
        "UPDATE app.tasks SET status = 'Cancelled', cancellation_reason = 'Created by Mistake' WHERE id = %s",
        (uuid.UUID(cancelled_task["internalId"]),),
    )
    database.execute(
        "UPDATE app.task_payments SET agreed_fee = 9000, due_date = %s WHERE task_id = %s",
        (today - timedelta(days=1), uuid.UUID(cancelled_task["internalId"])),
    )

    today_report = digest.collect_digest(database, today)
    due_codes = {item.task_code for item in today_report.due_or_overdue}
    payment_codes = [item.task_code for item in today_report.payment_followups]

    assert overdue_task["id"] in due_codes
    assert due_today_task["id"] in due_codes
    assert future_task["id"] not in due_codes
    assert cancelled_task["id"] not in due_codes

    assert overdue_payment_task["id"] in payment_codes
    assert pending_payment_task["id"] in payment_codes
    assert cancelled_task["id"] not in payment_codes
    assert payment_codes.index(overdue_payment_task["id"]) < payment_codes.index(pending_payment_task["id"])

    # Verify strict > 3 days boundary without mutating immutable activity logs.
    three_day_report = digest.collect_digest(database, today + timedelta(days=3))
    assert hold_task["id"] not in {item.task_code for item in three_day_report.on_hold_stale}

    four_day_date = today + timedelta(days=4)
    four_day_report = digest.collect_digest(database, four_day_date)
    assert hold_task["id"] in {item.task_code for item in four_day_report.on_hold_stale}

    sent_emails: list[tuple[str, str, str]] = []

    def fake_send_email(recipient: str, subject: str, body: str) -> None:
        sent_emails.append((recipient, subject, body))

    digest.send_email = fake_send_email

    dry = digest.run_digest(run_date=four_day_date, dry_run=True, recipients_override=["racheshiva@gmail.com"])
    assert dry["status"] == "dry_run"
    assert len(sent_emails) == 0

    first = digest.run_digest(run_date=four_day_date, recipients_override=["racheshiva@gmail.com"])
    assert first["status"] == "sent"
    assert len(sent_emails) == 1
    assert "racheshiva@gmail.com" == sent_emails[0][0]
    assert hold_task["id"] in sent_emails[0][2]
    assert f"/tasks/detail?id={hold_task['id']}" in sent_emails[0][2]
    assert "Rs. 10,000 balance" in sent_emails[0][2]

    second = digest.run_digest(run_date=four_day_date, recipients_override=["racheshiva@gmail.com"])
    assert second["status"] == "already_sent"
    assert len(sent_emails) == 1

    forced = digest.run_digest(run_date=four_day_date, force=True, recipients_override=["racheshiva@gmail.com"])
    assert forced["status"] == "sent"
    assert len(sent_emails) == 2

    def failing_send_email(_recipient: str, _subject: str, _body: str) -> None:
        raise RuntimeError("SMTP temporarily down")

    digest.send_email = failing_send_email
    try:
        digest.run_digest(run_date=four_day_date, force=True, recipients_override=["racheshiva@gmail.com"])
    except RuntimeError:
        pass
    else:
        raise AssertionError("Expected SMTP error to propagate.")

    failed_row = database.execute(
        "SELECT status FROM app.workflow_digest_runs WHERE digest_date = %s",
        (four_day_date,),
    ).fetchone()
    assert failed_row["status"] == "failed"

    digest.send_email = fake_send_email
    recovered = digest.run_digest(run_date=four_day_date, recipients_override=["racheshiva@gmail.com"])
    assert recovered["status"] == "sent"
    assert len(sent_emails) == 3

    # Verify branded ValuX inline logo email signature construction.
    built_msg = mailer.build_message(
        "rachesai4@gmail.com",
        "ValuX Test",
        "Check task https://staging-app.valuxtech.com/tasks/detail?id=TEST-1",
    )
    html_body = built_msg.get_body(preferencelist=("html",)).get_content()
    msg_bytes = built_msg.as_bytes()
    assert "cid:valux-logo@valuxtech.com" in html_body
    assert b"valux-monogram.png" in msg_bytes
    assert 'href="https://staging-app.valuxtech.com/tasks/detail?id=TEST-1"' in html_body

    # Verify Employee Daily Task Summary rules:
    # - Active employee with open/payment-due tasks gets summary.
    # - Closed + 0 payment due is excluded (fully closed); Closed + balance due is included.
    # - Active employee with only fully-closed tasks gets skipped cleanly without email.
    idle_employee_id = uuid.uuid4()
    idle_employee = {
        "user_id": idle_employee_id,
        "display_name": f"Idle Employee {suffix}",
        "role": "employee",
        "login_id": f"digest-idle-{suffix}",
    }
    database.execute(
        """
        INSERT INTO auth.users
            (id, user_id, display_name, email, email_verified_at, role, status, password_hash, must_change_password)
        VALUES (%s, %s, %s, %s, NOW(), %s, 'active', 'digest-test-only', FALSE)
        """,
        (idle_employee_id, idle_employee["login_id"], idle_employee["display_name"], f"{idle_employee['login_id']}@valux.local", "employee"),
    )
    database.execute(
        "UPDATE auth.users SET email = %s, email_verified_at = NOW() WHERE id = %s",
        (f"{employee['login_id']}@valux.local", employee_id),
    )

    fully_closed = create_sample_task("Fully Closed", assigned_days_ago=8, due_offset_days=2)
    database.execute(
        "UPDATE app.tasks SET status = 'Closed', completed_at = NOW(), closed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
        (uuid.UUID(fully_closed["internalId"]),),
    )
    database.execute(
        "UPDATE app.task_payments SET agreed_fee = 5000, received_amount = 5000 WHERE task_id = %s",
        (uuid.UUID(fully_closed["internalId"]),),
    )

    closed_unpaid = create_sample_task("Closed Unpaid", assigned_days_ago=8, due_offset_days=2)
    database.execute(
        "UPDATE app.tasks SET status = 'Closed', completed_at = NOW(), closed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
        (uuid.UUID(closed_unpaid["internalId"]),),
    )
    database.execute(
        "UPDATE app.task_payments SET agreed_fee = 7000, received_amount = 2000 WHERE task_id = %s",
        (uuid.UUID(closed_unpaid["internalId"]),),
    )

    idle_closed = service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": "Adoni",
            "customerName": f"Idle Settled {suffix}",
            "propertyBrief": "Settled Plot",
            "reportKey": "valuation-general",
            "priority": "Normal",
            "assignee": idle_employee["display_name"],
            "assignedDate": (today - timedelta(days=5)).isoformat(),
            "dueDate": today.isoformat(),
            "initialNote": "Settled note.",
            "allowDuplicate": True,
        },
        father,
    )
    database.execute(
        "UPDATE app.tasks SET status = 'Closed', completed_at = NOW(), closed_at = NOW(), report_generated_at = NOW() WHERE id = %s",
        (uuid.UUID(idle_closed["internalId"]),),
    )
    database.execute(
        "UPDATE app.task_payments SET agreed_fee = 4000, received_amount = 4000 WHERE task_id = %s",
        (uuid.UUID(idle_closed["internalId"]),),
    )

    sent_emails.clear()
    database.execute(
        "UPDATE auth.users SET status = 'disabled' WHERE role = 'employee' AND id <> ALL(%s)",
        ([employee_id, idle_employee_id],),
    )
    emp_run = digest.run_employee_digests(run_date=four_day_date, test_recipients_override=["rachesai4@gmail.com"])
    by_user = {item["user_id"]: item for item in emp_run["results"]}
    assert by_user[employee["login_id"]]["status"] == "sent"
    assert by_user[idle_employee["login_id"]]["status"] == "skipped_empty"
    assert len(sent_emails) == 1
    assert sent_emails[0][0] == "rachesai4@gmail.com"
    assert "[ValuX TEST" in sent_emails[0][1]
    assert closed_unpaid["id"] in sent_emails[0][2]
    assert fully_closed["id"] not in sent_emails[0][2]

    emp_repeat = digest.run_employee_digests(run_date=four_day_date, test_recipients_override=["rachesai4@gmail.com"])
    repeat_by_user = {item["user_id"]: item for item in emp_repeat["results"]}
    assert repeat_by_user[employee["login_id"]]["status"] == "already_sent"
    assert len(sent_emails) == 1

    print("PASS: workflow digest queries, thresholds, formatting, idempotency, and retry recovery")
finally:
    database.rollback()
    database.close()
    service.connection = original_service_conn
    digest.connection = original_digest_conn
    digest.send_email = original_send_email
