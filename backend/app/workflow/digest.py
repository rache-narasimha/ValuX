"""Daily morning business follow-up digest for management (email via SMTP/Resend)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import os
import re
from typing import Any
from urllib.parse import urlencode

from ..auth.config import APP_BASE_URL, DATABASE_URL
from ..auth.database import connection, database_pool, wait_for_database
from ..auth.mailer import send_email
from ..business_time import TENANT_TIME_ZONE_NAME, tenant_date, tenant_today
from .service import _payment_values

ON_HOLD_ALERT_MIN_DAYS = 3
ACTIVE_QUEUE_STATUSES = ("Unassigned", "In Progress", "On Hold")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class DigestItem:
    task_code: str
    customer_name: str
    institution_code: str
    assignee_name: str
    status: str
    priority: str
    summary: str
    detail: str


@dataclass(frozen=True)
class DigestReport:
    run_date: date
    due_or_overdue: list[DigestItem]
    on_hold_stale: list[DigestItem]
    payment_followups: list[DigestItem]

    @property
    def total_count(self) -> int:
        return len(self.due_or_overdue) + len(self.on_hold_stale) + len(self.payment_followups)

    @property
    def is_empty(self) -> bool:
        return self.total_count == 0


@dataclass(frozen=True)
class EmployeeDigestReport:
    user_id: Any
    login_id: str
    display_name: str
    verified_email: str
    run_date: date
    due_or_overdue: list[DigestItem]
    active_tasks: list[DigestItem]
    payment_pending_tasks: list[DigestItem]

    @property
    def total_count(self) -> int:
        return len(self.due_or_overdue) + len(self.active_tasks) + len(self.payment_pending_tasks)

    @property
    def is_empty(self) -> bool:
        return self.total_count == 0


def digest_recipients(raw_value: str | None = None) -> list[str]:
    """Return deduplicated recipient emails from WORKFLOW_DIGEST_TO."""
    source = raw_value if raw_value is not None else os.environ.get("WORKFLOW_DIGEST_TO", "")
    recipients: list[str] = []
    seen: set[str] = set()
    for part in source.split(","):
        email = part.strip()
        if not email:
            continue
        if not EMAIL_PATTERN.match(email):
            raise ValueError(f"WORKFLOW_DIGEST_TO contains invalid email address: {email!r}")
        lowered = email.lower()
        if lowered not in seen:
            seen.add(lowered)
            recipients.append(email)
    return recipients


def _format_inr(amount: float | int | Decimal | None) -> str:
    if amount is None:
        return "-"
    value = int(round(float(amount)))
    return f"Rs. {value:,}"


def _task_url(task_code: str) -> str:
    base = APP_BASE_URL.strip().rstrip("/")
    if not base:
        return ""
    return f"{base}/tasks/detail?{urlencode({'id': task_code})}"


def _fetch_due_or_overdue(database: Any, run_date: date) -> list[DigestItem]:
    rows = database.execute(
        """
        SELECT
            t.task_code,
            t.customer_name,
            t.institution_code_snapshot,
            COALESCE(t.assignee_name_snapshot, 'Unassigned') AS assignee_name,
            t.status,
            t.priority,
            t.due_date
        FROM app.tasks t
        WHERE t.status = ANY(%s)
          AND t.due_date <= %s
        ORDER BY t.due_date ASC, t.priority DESC, t.task_code ASC
        """,
        (list(ACTIVE_QUEUE_STATUSES), run_date),
    ).fetchall()
    items: list[DigestItem] = []
    for row in rows:
        due = tenant_date(row["due_date"])
        days_late = (run_date - due).days
        if days_late > 0:
            summary = f"Overdue by {days_late} day{'s' if days_late != 1 else ''} (due {due.isoformat()})"
        else:
            summary = f"Due today ({due.isoformat()})"
        items.append(
            DigestItem(
                task_code=row["task_code"],
                customer_name=row["customer_name"],
                institution_code=row["institution_code_snapshot"],
                assignee_name=row["assignee_name"],
                status=row["status"],
                priority=row["priority"],
                summary=summary,
                detail=f"Priority: {row['priority']} | Status: {row['status']}",
            )
        )
    return items


def _fetch_stale_holds(database: Any, run_date: date) -> list[DigestItem]:
    rows = database.execute(
        """
        SELECT
            t.task_code,
            t.customer_name,
            t.institution_code_snapshot,
            COALESCE(t.assignee_name_snapshot, 'Unassigned') AS assignee_name,
            t.priority,
            COALESCE(t.hold_reason, '') AS hold_reason,
            COALESCE(hold_act.last_hold_at, t.updated_at) AS hold_since
        FROM app.tasks t
        LEFT JOIN LATERAL (
            SELECT MAX(a.created_at) AS last_hold_at
            FROM app.task_activities a
            WHERE a.task_id = t.id
              AND a.event_type = 'status'
              AND a.message LIKE 'Task placed on hold:%%'
        ) hold_act ON TRUE
        WHERE t.status = 'On Hold'
        ORDER BY hold_since ASC, t.task_code ASC
        """
    ).fetchall()
    items: list[DigestItem] = []
    for row in rows:
        held_date = tenant_date(row["hold_since"])
        held_days = (run_date - held_date).days
        if held_days <= ON_HOLD_ALERT_MIN_DAYS:
            continue
        reason = (row["hold_reason"] or "").strip() or "No hold reason recorded"
        items.append(
            DigestItem(
                task_code=row["task_code"],
                customer_name=row["customer_name"],
                institution_code=row["institution_code_snapshot"],
                assignee_name=row["assignee_name"],
                status="On Hold",
                priority=row["priority"],
                summary=f"On hold for {held_days} days (since {held_date.isoformat()})",
                detail=f"Reason: {reason}",
            )
        )
    return items


def _fetch_payment_followups(database: Any, run_date: date) -> list[DigestItem]:
    rows = database.execute(
        """
        SELECT
            t.task_code,
            t.customer_name,
            t.institution_code_snapshot,
            COALESCE(t.assignee_name_snapshot, 'Unassigned') AS assignee_name,
            t.status,
            t.priority,
            t.completed_at,
            p.estimated_fee,
            p.agreed_fee,
            p.received_amount,
            p.due_date AS payment_due_date,
            p.updated_at AS payment_updated_at,
            p.version AS payment_version
        FROM app.tasks t
        JOIN app.task_payments p ON p.task_id = t.id
        WHERE t.status <> 'Cancelled'
          AND (
              COALESCE(p.agreed_fee, p.estimated_fee, 0) > p.received_amount
              OR (
                  COALESCE(p.agreed_fee, p.estimated_fee) IS NULL
                  AND t.status IN ('Completed', 'Closed')
              )
          )
        ORDER BY p.due_date ASC NULLS LAST, t.completed_at ASC NULLS LAST, t.task_code ASC
        """
    ).fetchall()
    overdue_items: list[DigestItem] = []
    pending_items: list[DigestItem] = []
    for row in rows:
        payment = _payment_values(row)
        due_str = payment["dueDate"] or "-"
        if payment["status"] == "Not Set":
            if payment["dueDate"] and date.fromisoformat(payment["dueDate"]) < run_date:
                summary = f"Fee not set (past due {due_str})"
                target = overdue_items
            else:
                summary = f"Completed task awaiting fee setup (due {due_str})"
                target = pending_items
            detail = "No agreed or estimated fee entered"
        else:
            outstanding = payment["outstanding"] or 0
            basis = payment["basis"] or 0
            is_overdue = bool(payment["dueDate"] and date.fromisoformat(payment["dueDate"]) < run_date and outstanding > 0)
            summary = (
                f"{'Payment OVERDUE' if is_overdue else payment['status']}: "
                f"{_format_inr(outstanding)} balance (due {due_str})"
            )
            detail = (
                f"{payment['basisSource'] or 'Fee'}: {_format_inr(basis)} | "
                f"Received: {_format_inr(payment['received'])}"
            )
            target = overdue_items if is_overdue else pending_items
        target.append(
            DigestItem(
                task_code=row["task_code"],
                customer_name=row["customer_name"],
                institution_code=row["institution_code_snapshot"],
                assignee_name=row["assignee_name"],
                status=row["status"],
                priority=row["priority"],
                summary=summary,
                detail=detail,
            )
        )
    return overdue_items + pending_items


def collect_digest(database: Any, run_date: date | None = None) -> DigestReport:
    """Collect the three follow-up categories using tenant business date."""
    target_date = run_date or tenant_today()
    return DigestReport(
        run_date=target_date,
        due_or_overdue=_fetch_due_or_overdue(database, target_date),
        on_hold_stale=_fetch_stale_holds(database, target_date),
        payment_followups=_fetch_payment_followups(database, target_date),
    )


def _render_section(title: str, items: list[DigestItem]) -> list[str]:
    lines = [f"{title} ({len(items)})", "-" * 60]
    if not items:
        lines.append("  None")
        lines.append("")
        return lines
    for item in items:
        link = _task_url(item.task_code)
        lines.append(
            f"- {item.task_code} | {item.institution_code} | {item.customer_name} | "
            f"Assignee: {item.assignee_name}"
        )
        lines.append(f"  {item.summary}")
        if item.detail:
            lines.append(f"  {item.detail}")
        if link:
            lines.append(f"  Open: {link}")
    lines.append("")
    return lines


def format_digest_email(report: DigestReport) -> tuple[str, str]:
    """Return plain-text email (subject, body) for the daily morning digest."""
    date_label = report.run_date.isoformat()
    subject = (
        f"[ValuX] Daily Follow-up Digest ({date_label}) — "
        f"{len(report.due_or_overdue)} due/overdue, "
        f"{len(report.on_hold_stale)} on hold >{ON_HOLD_ALERT_MIN_DAYS}d, "
        f"{len(report.payment_followups)} payments"
    )
    lines = [
        f"ValuX Daily Morning Follow-up Digest ({date_label}, {TENANT_TIME_ZONE_NAME})",
        "",
        "Summary:",
        f"  1. Tasks due today / overdue : {len(report.due_or_overdue)}",
        f"  2. On-Hold tasks > {ON_HOLD_ALERT_MIN_DAYS} days     : {len(report.on_hold_stale)}",
        f"  3. Pending / overdue payments: {len(report.payment_followups)}",
        "",
    ]
    lines.extend(_render_section("1. Tasks Due Today / Overdue", report.due_or_overdue))
    lines.extend(_render_section(f"2. On-Hold Tasks (> {ON_HOLD_ALERT_MIN_DAYS} Days)", report.on_hold_stale))
    lines.extend(_render_section("3. Pending / Overdue Payments", report.payment_followups))
    lines.append("Automated daily follow-up from ValuX Operations.")
    return subject, "\n".join(lines)


def _claim_run(database: Any, run_date: date, *, force: bool = False) -> bool:
    if force:
        database.execute(
            """
            INSERT INTO app.workflow_digest_runs (digest_date, status, updated_at)
            VALUES (%s, 'sending', NOW())
            ON CONFLICT (digest_date) DO UPDATE
            SET status = 'sending', updated_at = NOW()
            """,
            (run_date,),
        )
        return True
    row = database.execute(
        """
        INSERT INTO app.workflow_digest_runs (digest_date, status, updated_at)
        VALUES (%s, 'sending', NOW())
        ON CONFLICT (digest_date) DO UPDATE
        SET status = 'sending', updated_at = NOW()
        WHERE app.workflow_digest_runs.status = 'failed'
           OR (
               app.workflow_digest_runs.status = 'sending'
               AND app.workflow_digest_runs.updated_at < NOW() - INTERVAL '10 minutes'
           )
        RETURNING digest_date
        """,
        (run_date,),
    ).fetchone()
    return row is not None


def _finish_run(
    database: Any,
    run_date: date,
    *,
    status: str,
    recipient_count: int,
    report: DigestReport,
    mark_sent: bool = False,
) -> None:
    database.execute(
        """
        UPDATE app.workflow_digest_runs
        SET status = %s,
            recipient_count = %s,
            due_count = %s,
            hold_count = %s,
            payment_count = %s,
            sent_at = CASE WHEN %s THEN NOW() ELSE sent_at END,
            updated_at = NOW()
        WHERE digest_date = %s
        """,
        (
            status,
            recipient_count,
            len(report.due_or_overdue),
            len(report.on_hold_stale),
            len(report.payment_followups),
            mark_sent,
            run_date,
        ),
    )


def run_digest(
    *,
    run_date: date | None = None,
    dry_run: bool = False,
    force: bool = False,
    send_empty: bool = False,
    recipients_override: list[str] | None = None,
) -> dict[str, Any]:
    """Build and optionally deliver the daily morning digest, returning a status dict."""
    target_date = run_date or tenant_today()
    recipients = recipients_override if recipients_override is not None else digest_recipients()

    if dry_run:
        with connection() as database:
            report = collect_digest(database, target_date)
        subject, body = format_digest_email(report)
        return {
            "status": "dry_run",
            "date": target_date.isoformat(),
            "recipients": recipients,
            "due": len(report.due_or_overdue),
            "hold": len(report.on_hold_stale),
            "payment": len(report.payment_followups),
            "subject": subject,
            "body": body,
        }

    with connection() as database:
        claimed = _claim_run(database, target_date, force=force)
        if not claimed:
            return {
                "status": "already_sent",
                "date": target_date.isoformat(),
                "recipients": recipients,
            }
        report = collect_digest(database, target_date)
        if report.is_empty and not send_empty:
            _finish_run(database, target_date, status="empty", recipient_count=0, report=report)
            return {
                "status": "skipped_empty",
                "date": target_date.isoformat(),
                "recipients": recipients,
                "due": 0,
                "hold": 0,
                "payment": 0,
            }
        if not recipients:
            _finish_run(database, target_date, status="empty", recipient_count=0, report=report)
            return {
                "status": "skipped_no_recipients",
                "date": target_date.isoformat(),
                "recipients": [],
                "due": len(report.due_or_overdue),
                "hold": len(report.on_hold_stale),
                "payment": len(report.payment_followups),
            }

    subject, body = format_digest_email(report)
    try:
        for recipient in recipients:
            send_email(recipient, subject, body)
    except Exception:
        with connection() as database:
            _finish_run(database, target_date, status="failed", recipient_count=0, report=report)
        raise

    with connection() as database:
        _finish_run(
            database,
            target_date,
            status="sent",
            recipient_count=len(recipients),
            report=report,
            mark_sent=True,
        )
    return {
        "status": "sent",
        "date": target_date.isoformat(),
        "recipients": recipients,
        "due": len(report.due_or_overdue),
        "hold": len(report.on_hold_stale),
        "payment": len(report.payment_followups),
        "subject": subject,
    }


def _render_employee_item(item: DigestItem) -> list[str]:
    link = _task_url(item.task_code)
    lines = [
        f"- {item.task_code} | {item.institution_code} | {item.customer_name}",
        f"  {item.summary}",
    ]
    if item.detail:
        lines.append(f"  {item.detail}")
    if link:
        lines.append(f"  Open: {link}")
    return lines


def _render_employee_section(title: str, items: list[DigestItem]) -> list[str]:
    lines = [f"{title} ({len(items)})", "-" * 60]
    if not items:
        lines.append("  None")
        lines.append("")
        return lines
    for item in items:
        lines.extend(_render_employee_item(item))
    lines.append("")
    return lines


def _employee_digest_enabled() -> bool:
    return os.environ.get("EMPLOYEE_DIGEST_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}


def _employee_test_recipients() -> list[str]:
    return digest_recipients(os.environ.get("EMPLOYEE_DIGEST_TEST_TO", ""))


def collect_employee_digests(database: Any, run_date: date | None = None) -> list[EmployeeDigestReport]:
    """Collect assigned open/payment-pending tasks for each active employee."""
    target_date = run_date or tenant_today()
    employees = database.execute(
        """
        SELECT id, user_id, display_name,
               COALESCE(CASE WHEN email_verified_at IS NOT NULL THEN email END, '') AS email
        FROM auth.users
        WHERE role = 'employee'
          AND status = 'active'
        ORDER BY display_name ASC, user_id ASC
        """
    ).fetchall()
    if not employees:
        return []

    rows = database.execute(
        """
        SELECT
            t.assignee_user_id,
            t.task_code,
            t.customer_name,
            t.institution_code_snapshot,
            COALESCE(t.assignee_name_snapshot, '') AS assignee_name,
            t.status,
            t.priority,
            t.due_date,
            t.completed_at,
            COALESCE(t.hold_reason, '') AS hold_reason,
            COALESCE(hold_act.last_hold_at, t.updated_at) AS hold_since,
            p.estimated_fee,
            p.agreed_fee,
            p.received_amount,
            p.due_date AS payment_due_date,
            p.updated_at AS payment_updated_at,
            p.version AS payment_version
        FROM app.tasks t
        LEFT JOIN app.task_payments p ON p.task_id = t.id
        LEFT JOIN LATERAL (
            SELECT MAX(a.created_at) AS last_hold_at
            FROM app.task_activities a
            WHERE a.task_id = t.id
              AND a.event_type = 'status'
              AND a.message LIKE 'Task placed on hold:%%'
        ) hold_act ON TRUE
        WHERE t.assignee_user_id = ANY(%s)
          AND t.status <> 'Cancelled'
        ORDER BY t.due_date ASC, t.priority DESC, t.task_code ASC
        """,
        ([emp["id"] for emp in employees],),
    ).fetchall()

    grouped: dict[Any, list[dict[str, Any]]] = {emp["id"]: [] for emp in employees}
    for row in rows:
        grouped.setdefault(row["assignee_user_id"], []).append(row)

    reports: list[EmployeeDigestReport] = []
    for emp in employees:
        due_or_overdue: list[DigestItem] = []
        active_tasks: list[DigestItem] = []
        payment_pending: list[DigestItem] = []

        for row in grouped.get(emp["id"], []):
            payment = _payment_values(row)
            outstanding = payment["outstanding"] or 0
            # A task is fully closed only when marked Closed and has 0 payment due.
            if row["status"] == "Closed" and outstanding <= 0:
                continue

            if row["status"] in ("Completed", "Closed"):
                due_str = payment["dueDate"] or "-"
                if payment["status"] == "Not Set":
                    summary = f"{row['status']} — fee not entered yet (due {due_str})"
                elif outstanding <= 0:
                    summary = f"{row['status']} — payment settled (ready to close)"
                else:
                    summary = f"{row['status']} — payment {payment['status']}: {_format_inr(outstanding)} due (due {due_str})"
                detail = (
                    f"{payment['basisSource']}: {_format_inr(payment['basis'])} | Received: {_format_inr(payment['received'])}"
                    if payment["basis"] is not None
                    else "Awaiting payment details"
                )
                payment_pending.append(
                    DigestItem(
                        task_code=row["task_code"],
                        customer_name=row["customer_name"],
                        institution_code=row["institution_code_snapshot"],
                        assignee_name=emp["display_name"],
                        status=row["status"],
                        priority=row["priority"],
                        summary=summary,
                        detail=detail,
                    )
                )
                continue

            due = tenant_date(row["due_date"])
            days_late = (target_date - due).days
            hold_note = ""
            if row["status"] == "On Hold":
                held_days = max(0, (target_date - tenant_date(row["hold_since"])).days)
                reason = (row["hold_reason"] or "").strip() or "No hold reason recorded"
                hold_note = f" | On Hold ({held_days}d: {reason})"

            if days_late > 0:
                summary = f"OVERDUE by {days_late} day{'s' if days_late != 1 else ''} (due {due.isoformat()})"
                target = due_or_overdue
            elif days_late == 0:
                summary = f"Due today ({due.isoformat()})"
                target = due_or_overdue
            else:
                summary = f"{row['status']} (due {due.isoformat()})"
                target = active_tasks

            target.append(
                DigestItem(
                    task_code=row["task_code"],
                    customer_name=row["customer_name"],
                    institution_code=row["institution_code_snapshot"],
                    assignee_name=emp["display_name"],
                    status=row["status"],
                    priority=row["priority"],
                    summary=summary,
                    detail=f"Priority: {row['priority']} | Status: {row['status']}{hold_note}",
                )
            )

        reports.append(
            EmployeeDigestReport(
                user_id=emp["id"],
                login_id=emp["user_id"],
                display_name=emp["display_name"],
                verified_email=emp["email"].strip(),
                run_date=target_date,
                due_or_overdue=due_or_overdue,
                active_tasks=active_tasks,
                payment_pending_tasks=payment_pending,
            )
        )
    return reports


def format_employee_digest_email(report: EmployeeDigestReport, *, test_override: bool = False) -> tuple[str, str]:
    """Return plain-text (subject, body) for a single employee's morning summary."""
    date_label = report.run_date.isoformat()
    prefix = f"[ValuX TEST · {report.display_name}]" if test_override else "[ValuX]"
    subject = (
        f"{prefix} Your Daily Task Summary ({date_label}) — "
        f"{len(report.due_or_overdue)} due/overdue, "
        f"{len(report.active_tasks)} active, "
        f"{len(report.payment_pending_tasks)} payment/closure"
    )
    lines = [
        f"Hello {report.display_name},",
        "",
        f"Here is your ValuX assigned task summary for {date_label} ({TENANT_TIME_ZONE_NAME}):",
        f"  1. Due today / overdue           : {len(report.due_or_overdue)}",
        f"  2. Active In-Progress / On-Hold  : {len(report.active_tasks)}",
        f"  3. Completed / Payment Pending   : {len(report.payment_pending_tasks)}",
        "",
    ]
    lines.extend(_render_employee_section("1. Due Today / Overdue", report.due_or_overdue))
    lines.extend(_render_employee_section("2. Active In-Progress / On-Hold Tasks", report.active_tasks))
    lines.extend(_render_employee_section("3. Completed / Payment Pending Closure", report.payment_pending_tasks))
    lines.append("Automated daily task reminder from ValuX Operations.")
    return subject, "\n".join(lines)


def _claim_employee_run(database: Any, run_date: date, user_id: Any, *, force: bool = False) -> bool:
    if force:
        database.execute(
            """
            INSERT INTO app.employee_digest_runs (digest_date, user_id, status, updated_at)
            VALUES (%s, %s, 'sending', NOW())
            ON CONFLICT (digest_date, user_id) DO UPDATE
            SET status = 'sending', updated_at = NOW()
            """,
            (run_date, user_id),
        )
        return True
    row = database.execute(
        """
        INSERT INTO app.employee_digest_runs (digest_date, user_id, status, updated_at)
        VALUES (%s, %s, 'sending', NOW())
        ON CONFLICT (digest_date, user_id) DO UPDATE
        SET status = 'sending', updated_at = NOW()
        WHERE app.employee_digest_runs.status = 'failed'
           OR (
               app.employee_digest_runs.status = 'sending'
               AND app.employee_digest_runs.updated_at < NOW() - INTERVAL '10 minutes'
           )
        RETURNING digest_date
        """,
        (run_date, user_id),
    ).fetchone()
    return row is not None


def _finish_employee_run(
    database: Any,
    run_date: date,
    user_id: Any,
    *,
    status: str,
    task_count: int,
    mark_sent: bool = False,
) -> None:
    database.execute(
        """
        UPDATE app.employee_digest_runs
        SET status = %s,
            task_count = %s,
            sent_at = CASE WHEN %s THEN NOW() ELSE sent_at END,
            updated_at = NOW()
        WHERE digest_date = %s
          AND user_id = %s
        """,
        (status, task_count, mark_sent, run_date, user_id),
    )


def run_employee_digests(
    *,
    run_date: date | None = None,
    dry_run: bool = False,
    force: bool = False,
    test_recipients_override: list[str] | None = None,
) -> dict[str, Any]:
    """Send daily assigned task summaries to active employees with open/unpaid tasks."""
    target_date = run_date or tenant_today()
    if not _employee_digest_enabled() and not dry_run:
        return {"status": "disabled", "date": target_date.isoformat(), "sent": 0, "empty": 0, "already_sent": 0, "results": []}

    test_override = test_recipients_override if test_recipients_override is not None else _employee_test_recipients()
    with connection() as database:
        reports = collect_employee_digests(database, target_date)

    results: list[dict[str, Any]] = []
    sent_count = 0
    empty_count = 0
    already_sent_count = 0

    for report in reports:
        recipients = test_override if test_override else ([report.verified_email] if report.verified_email else [])
        is_test = bool(test_override)
        if dry_run:
            if report.is_empty:
                empty_count += 1
                results.append({"user_id": report.login_id, "status": "dry_run_empty", "tasks": 0, "recipients": recipients})
            else:
                subject, body = format_employee_digest_email(report, test_override=is_test)
                sent_count += 1
                results.append({"user_id": report.login_id, "status": "dry_run", "tasks": report.total_count, "recipients": recipients, "subject": subject, "body": body})
            continue

        with connection() as database:
            if not _claim_employee_run(database, target_date, report.user_id, force=force):
                already_sent_count += 1
                results.append({"user_id": report.login_id, "status": "already_sent", "tasks": report.total_count})
                continue
            if report.is_empty:
                _finish_employee_run(database, target_date, report.user_id, status="empty", task_count=0)
                empty_count += 1
                results.append({"user_id": report.login_id, "status": "skipped_empty", "tasks": 0})
                continue
            if not recipients:
                _finish_employee_run(database, target_date, report.user_id, status="empty", task_count=report.total_count)
                empty_count += 1
                results.append({"user_id": report.login_id, "status": "skipped_no_email", "tasks": report.total_count})
                continue

        subject, body = format_employee_digest_email(report, test_override=is_test)
        try:
            for recipient in recipients:
                send_email(recipient, subject, body)
        except Exception:
            with connection() as database:
                _finish_employee_run(database, target_date, report.user_id, status="failed", task_count=report.total_count)
            raise

        with connection() as database:
            _finish_employee_run(database, target_date, report.user_id, status="sent", task_count=report.total_count, mark_sent=True)
        sent_count += 1
        results.append({"user_id": report.login_id, "status": "sent", "tasks": report.total_count, "recipients": recipients, "subject": subject})

    return {
        "status": "dry_run" if dry_run else "ok",
        "date": target_date.isoformat(),
        "sent": sent_count,
        "empty": empty_count,
        "already_sent": already_sent_count,
        "results": results,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send ValuX workflow follow-up and executive summary digests.")
    parser.add_argument("--once", action="store_true", help="Run a single digest cycle and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Collect and print digest without recording or emailing.")
    parser.add_argument("--force", action="store_true", help="Send even if this business date or period already succeeded.")
    parser.add_argument("--send-empty", action="store_true", help="Send management digest even when empty.")
    parser.add_argument(
        "--scope",
        choices=("all", "ceo", "employees", "monthly-ceo", "yearly-ceo"),
        default="all",
        help="Which digests to run.",
    )
    parser.add_argument("--date", help="Override business date (YYYY-MM-DD) for dry runs or backfills.")
    parser.add_argument("--period", help="Override summary period (YYYY-MM for monthly-ceo, YYYY for yearly-ceo).")
    return parser.parse_args()


def main() -> int:
    options = _parse_args()
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required to run the workflow digest.")
    run_date = date.fromisoformat(options.date) if options.date else None
    with database_pool():
        wait_for_database()
        if options.scope in {"monthly-ceo", "yearly-ceo"}:
            from .periodic_digest import run_ceo_periodic_summary

            kind = "monthly" if options.scope == "monthly-ceo" else "yearly"
            result = run_ceo_periodic_summary(
                kind,
                run_date=run_date,
                period=options.period,
                dry_run=options.dry_run,
                force=options.force,
            )
            print(
                f"CEO {kind} summary [{result['period_key']}]: status={result['status']} "
                f"tasks={result.get('total_tasks', '-')} to={result.get('recipients', [])} cc={result.get('cc', [])}"
            )
            if options.dry_run and "body" in result:
                print(f"\nSubject: {result['subject']}\n\n{result['body']}")
            return 0
        if options.scope in {"all", "ceo"}:
            result = run_digest(
                run_date=run_date,
                dry_run=options.dry_run,
                force=options.force,
                send_empty=options.send_empty,
            )
            print(
                f"Workflow digest [{result['date']}]: status={result['status']} "
                f"due={result.get('due', '-')} hold={result.get('hold', '-')} payment={result.get('payment', '-')}"
            )
            if options.dry_run and "body" in result:
                print(f"\nSubject: {result['subject']}\n\n{result['body']}")
        if options.scope in {"all", "employees"}:
            emp_result = run_employee_digests(
                run_date=run_date,
                dry_run=options.dry_run,
                force=options.force,
            )
            print(
                f"Employee digests [{emp_result['date']}]: status={emp_result['status']} "
                f"sent={emp_result['sent']} empty={emp_result['empty']} already_sent={emp_result['already_sent']}"
            )
            if options.dry_run:
                for item in emp_result["results"]:
                    if "body" in item:
                        print(f"\n--- {item['user_id']} ({item['recipients']}) ---\nSubject: {item['subject']}\n\n{item['body']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
