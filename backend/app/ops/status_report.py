"""Daily production health, backup, digest, WhatsApp, and runtime error status report."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import html
import json
import os
import socket
import ssl
import time
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from ..auth.config import APP_BASE_URL, DATABASE_URL
from ..auth.database import connection, database_pool, wait_for_database
from ..auth.mailer import send_email
from ..business_time import TENANT_TIME_ZONE_NAME, tenant_now
from ..workflow.digest import digest_recipients
from .backup import RESTORE_DRILL_STATUS_KEY, _list_objects, _r2_client

DEFAULT_OPS_STATUS_TO = "rachevenkatasainarasimha@gmail.com"
HTTP_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class CheckResult:
    name: str
    state: str  # "OK", "WARN", "FAIL"
    summary: str
    detail: str = ""


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def status_recipients(override: str | None = None) -> list[str]:
    raw = (
        override
        if override is not None
        else (_env("OPS_STATUS_TO") or _env("OPS_ALERT_TO") or DEFAULT_OPS_STATUS_TO)
    )
    return digest_recipients(raw)


def _overall_state(checks: list[CheckResult]) -> str:
    if any(item.state == "FAIL" for item in checks):
        return "FAIL"
    if any(item.state == "WARN" for item in checks):
        return "WARN"
    return "OK"


def _http_get(url: str) -> tuple[int, bytes, int]:
    started = time.monotonic()
    req = Request(url, headers={"User-Agent": "ValuX-OpsStatus/1.0"})
    with urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
        body = resp.read(65536)
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        return int(resp.status), body, elapsed_ms


def _tls_days_remaining(base_url: str) -> int | None:
    parsed = urlparse(base_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    port = parsed.port or 443
    ctx = ssl.create_default_context()
    with socket.create_connection((parsed.hostname, port), timeout=HTTP_TIMEOUT_SECONDS) as sock:
        with ctx.wrap_socket(sock, server_hostname=parsed.hostname) as ssock:
            cert = ssock.getpeercert()
    not_after = cert.get("notAfter") if cert else None
    if not not_after:
        return None
    expiry = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    return int((expiry - datetime.now(UTC)).total_seconds() // 86400)


def check_web_and_tls(base_url: str) -> CheckResult:
    target = base_url.strip().rstrip("/")
    if not target:
        return CheckResult("Web App & TLS", "WARN", "APP_BASE_URL not configured")
    try:
        health_code, health_body, health_ms = _http_get(f"{target}/api/health?db=1")
        health_json = json.loads(health_body.decode("utf-8"))
        auth_code, _auth_body, auth_ms = _http_get(f"{target}/auth")
        if health_code != 200 or not health_json.get("ok") or auth_code != 200:
            return CheckResult(
                "Web App & TLS",
                "FAIL",
                f"Unexpected endpoint status (/api/health?db=1={health_code}, /auth={auth_code})",
            )
        days_left = _tls_days_remaining(target)
        tls_note = f" | TLS valid ({days_left}d left)" if days_left is not None else ""
        detail = f"/api/health?db=1 200 ({health_ms}ms) | /auth 200 ({auth_ms}ms){tls_note}"
        if days_left is not None and days_left < 7:
            return CheckResult("Web App & TLS", "FAIL", f"TLS certificate expires in {days_left}d", detail)
        if days_left is not None and days_left < 21:
            return CheckResult("Web App & TLS", "WARN", f"TLS certificate expires in {days_left}d", detail)
        return CheckResult("Web App & TLS", "OK", f"Healthy ({health_ms}ms)", detail)
    except Exception as error:
        return CheckResult("Web App & TLS", "FAIL", f"Health check failed: {type(error).__name__}", str(error))


def check_database(database: Any) -> CheckResult:
    try:
        with database.transaction():
            now_utc = datetime.now(UTC)
            warn_cutoff = now_utc + timedelta(hours=48)
            user_rows = database.execute(
                """
                SELECT status, COUNT(*) AS c,
                       COALESCE(SUM(CASE WHEN status = 'provisioned' AND activation_expires_at <= %s THEN 1 ELSE 0 END), 0) AS expiring_soon,
                       COALESCE(SUM(CASE WHEN locked_until IS NOT NULL AND locked_until > NOW() THEN 1 ELSE 0 END), 0) AS locked_now
                FROM auth.users
                GROUP BY status
                """,
                (warn_cutoff,),
            ).fetchall()
            counts = {r["status"]: int(r["c"]) for r in user_rows}
            expiring_soon = sum(int(r["expiring_soon"] or 0) for r in user_rows)
            locked_now = sum(int(r["locked_now"] or 0) for r in user_rows)

            inst_count = int(
                database.execute("SELECT COUNT(*) AS c FROM app.institutions WHERE active = TRUE").fetchone()["c"]
            )
            task_rows = database.execute(
                "SELECT status, COUNT(*) AS c FROM app.tasks GROUP BY status"
            ).fetchall()
            t_counts = {r["status"]: int(r["c"]) for r in task_rows}
            total_tasks = sum(t_counts.values())
            active_queue = t_counts.get("Unassigned", 0) + t_counts.get("In Progress", 0) + t_counts.get("On Hold", 0)

            failed_logins = int(
                database.execute(
                    "SELECT COUNT(*) AS c FROM auth.login_attempts WHERE succeeded = FALSE AND attempted_at >= NOW() - INTERVAL '24 hours'"
                ).fetchone()["c"]
            )

        summary_parts = [
            f"Users: {counts.get('active', 0)} active / {counts.get('provisioned', 0)} provisioned",
            f"Tasks: {total_tasks} ({active_queue} active)",
            f"Institutions: {inst_count}",
        ]
        detail_parts = []
        state = "OK"
        if expiring_soon > 0:
            state = "WARN"
            detail_parts.append(f"{expiring_soon} provisioned user(s) expiring within 48h")
        if locked_now > 0 or failed_logins >= 10:
            state = "WARN"
            detail_parts.append(f"{locked_now} locked account(s), {failed_logins} failed login(s) in 24h")
        elif failed_logins > 0:
            detail_parts.append(f"{failed_logins} failed login attempt(s) in 24h")
        return CheckResult("Database & Auth", state, " | ".join(summary_parts), "; ".join(detail_parts))
    except Exception as error:
        return CheckResult("Database & Auth", "FAIL", f"Database check failed: {type(error).__name__}", str(error))


def check_object_storage(database: Any) -> CheckResult:
    endpoint = _env("R2_ENDPOINT_URL")
    bucket = _env("R2_BUCKET")
    access_key = _env("R2_ACCESS_KEY_ID")
    secret_key = _env("R2_SECRET_ACCESS_KEY")
    if not (endpoint and bucket and access_key and secret_key):
        return CheckResult("R2 Object Storage", "WARN", "Source R2 credentials not configured")
    try:
        client = _r2_client(endpoint, access_key, secret_key)
        objs = _list_objects(client, bucket)
        with database.transaction():
            db_active = int(
                database.execute(
                    "SELECT COUNT(*) AS c FROM app.stored_files WHERE storage_backend = 'object' AND removed_at IS NULL"
                ).fetchone()["c"]
            )
        summary = f"Bucket reachable ({len(objs)} object(s), {db_active} active DB file(s))"
        if db_active > len(objs):
            return CheckResult("R2 Object Storage", "WARN", summary, "Active DB stored_files exceed R2 objects.")
        return CheckResult("R2 Object Storage", "OK", summary)
    except Exception as error:
        return CheckResult("R2 Object Storage", "FAIL", f"R2 check failed: {type(error).__name__}", str(error))


def check_backups_and_drill() -> tuple[CheckResult, CheckResult]:
    endpoint = _env("BACKUP_R2_ENDPOINT_URL") or _env("R2_ENDPOINT_URL")
    bucket = _env("BACKUP_R2_BUCKET")
    access_key = _env("BACKUP_R2_ACCESS_KEY_ID") or _env("R2_ACCESS_KEY_ID")
    secret_key = _env("BACKUP_R2_SECRET_ACCESS_KEY") or _env("R2_SECRET_ACCESS_KEY")
    if not (endpoint and bucket and access_key and secret_key):
        return (
            CheckResult("Daily Backups", "WARN", "Backup R2 credentials not configured"),
            CheckResult("Sunday Restore Drill", "WARN", "Backup R2 credentials not configured"),
        )
    try:
        client = _r2_client(endpoint, access_key, secret_key)
        db_objects = _list_objects(client, bucket, prefix="db/")
        dumps = sorted(
            (item for key, item in db_objects.items() if key.endswith(".dump")),
            key=lambda item: item["LastModified"],
            reverse=True,
        )
        if not dumps:
            backup_res = CheckResult("Daily Backups", "FAIL", "No database dumps found in backup bucket")
        else:
            latest = dumps[0]
            dump_key = latest["Key"]
            age_h = (datetime.now(UTC) - latest["LastModified"]).total_seconds() / 3600.0
            has_sha = f"{dump_key}.sha256" in db_objects
            size_kb = round(int(latest["Size"]) / 1024.0, 1)
            detail = f"{dump_key} ({size_kb} KB, age {age_h:.1f}h)"
            if not has_sha:
                backup_res = CheckResult("Daily Backups", "FAIL", "Latest backup missing .sha256 sidecar", detail)
            elif age_h > 50:
                backup_res = CheckResult("Daily Backups", "FAIL", f"Latest backup stale ({age_h:.1f}h old)", detail)
            elif age_h > 26:
                backup_res = CheckResult("Daily Backups", "WARN", f"Latest backup older than 26h ({age_h:.1f}h)", detail)
            else:
                backup_res = CheckResult("Daily Backups", "OK", f"Fresh backup ({age_h:.1f}h old, {size_kb} KB)", detail)

        ops_objs = _list_objects(client, bucket, prefix=RESTORE_DRILL_STATUS_KEY)
        if RESTORE_DRILL_STATUS_KEY not in ops_objs:
            drill_res = CheckResult(
                "Sunday Restore Drill",
                "WARN",
                "No Sunday restore drill recorded yet",
                "Waiting for first weekly drill execution.",
            )
        else:
            raw = client.get_object(Bucket=bucket, Key=RESTORE_DRILL_STATUS_KEY)["Body"].read(16384)
            payload = json.loads(raw.decode("utf-8"))
            ts = datetime.fromisoformat(payload["timestamp"])
            age_days = (datetime.now(UTC) - ts).total_seconds() / 86400.0
            if payload.get("status") != "ok":
                drill_res = CheckResult(
                    "Sunday Restore Drill",
                    "FAIL",
                    f"Last drill FAILED ({age_days:.1f}d ago)",
                    str(payload.get("error") or ""),
                )
            elif age_days > 8.5:
                drill_res = CheckResult(
                    "Sunday Restore Drill",
                    "WARN",
                    f"Last drill PASS but stale ({age_days:.1f}d ago)",
                    f"{payload.get('dump_key', '')}",
                )
            else:
                drill_res = CheckResult(
                    "Sunday Restore Drill",
                    "OK",
                    f"PASS ({age_days:.1f}d ago)",
                    f"server={payload.get('server_version')} mfa={payload.get('mfa_checked')} "
                    f"contacts={payload.get('contacts_checked')} media={payload.get('media_checked')}",
                )
        return backup_res, drill_res
    except Exception as error:
        err = f"Backup bucket check failed: {type(error).__name__}"
        return (
            CheckResult("Daily Backups", "FAIL", err, str(error)),
            CheckResult("Sunday Restore Drill", "FAIL", err),
        )


def check_daily_digests(database: Any) -> CheckResult:
    try:
        now_local = tenant_now()
        today_local = now_local.date()
        if today_local.isoweekday() == 7:
            return CheckResult("Morning Digests", "OK", "Sunday — daily digest not scheduled today")

        with database.transaction():
            mgmt = database.execute(
                "SELECT status, recipient_count, due_count, hold_count, payment_count FROM app.workflow_digest_runs WHERE digest_date = %s",
                (today_local,),
            ).fetchone()
            emp_rows = database.execute(
                "SELECT status, COUNT(*) AS c FROM app.employee_digest_runs WHERE digest_date = %s GROUP BY status",
                (today_local,),
            ).fetchall()
        emp_counts = {r["status"]: int(r["c"]) for r in emp_rows}

        digest_hour = max(0, min(23, int(_env("OPS_DIGEST_CHECK_HOUR", "7") or 7)))
        digest_minute = max(0, min(59, int(_env("OPS_DIGEST_CHECK_MINUTE", "40") or 40)))
        past_schedule = (now_local.hour > digest_hour) or (now_local.hour == digest_hour and now_local.minute >= digest_minute)
        if not mgmt:
            if past_schedule:
                return CheckResult("Morning Digests", "WARN", f"No management digest record for {today_local.isoformat()} yet")
            return CheckResult("Morning Digests", "OK", f"Pending scheduled 07:30 {TENANT_TIME_ZONE_NAME} run")

        emp_summary = (
            f"Employees: sent={emp_counts.get('sent', 0)}, empty={emp_counts.get('empty', 0)}, "
            f"failed={emp_counts.get('failed', 0)}"
        )
        mgmt_summary = f"CEO digest={mgmt['status']}"
        if mgmt["status"] == "failed" or emp_counts.get("failed", 0) > 0:
            return CheckResult("Morning Digests", "FAIL", f"{mgmt_summary} | {emp_summary}")
        if mgmt["status"] == "sending" or emp_counts.get("sending", 0) > 0:
            return CheckResult("Morning Digests", "WARN", f"{mgmt_summary} | {emp_summary}")
        return CheckResult("Morning Digests", "OK", f"{mgmt_summary} | {emp_summary}")
    except Exception as error:
        return CheckResult("Morning Digests", "FAIL", f"Digest check failed: {type(error).__name__}", str(error))


def check_whatsapp(database: Any) -> CheckResult:
    try:
        with database.transaction():
            contacts = database.execute(
                """
                SELECT
                    COUNT(*) AS verified,
                    COALESCE(SUM(
                        CASE
                            WHEN opted_in_at IS NOT NULL
                             AND (opted_out_at IS NULL OR opted_in_at > opted_out_at)
                            THEN 1 ELSE 0
                        END
                    ), 0) AS active_alerts
                FROM app.whatsapp_contacts
                """
            ).fetchone()
            outbox = database.execute(
                """
                SELECT status, COUNT(*) AS c
                FROM app.whatsapp_outbox
                WHERE created_at >= NOW() - INTERVAL '24 hours'
                GROUP BY status
                """
            ).fetchall()
            stale_queued = int(
                database.execute(
                    """
                    SELECT COUNT(*) AS c FROM app.whatsapp_outbox
                    WHERE status IN ('queued', 'sending')
                      AND created_at < NOW() - INTERVAL '20 minutes'
                    """
                ).fetchone()["c"]
            )
        o_counts = {r["status"]: int(r["c"]) for r in outbox}
        sent_total = o_counts.get("sent", 0) + o_counts.get("delivered", 0) + o_counts.get("read", 0)
        queued_total = o_counts.get("queued", 0) + o_counts.get("sending", 0)
        failed_total = o_counts.get("failed", 0) + o_counts.get("uncertain", 0)
        summary = (
            f"Verified alerts: {int(contacts['active_alerts'] or 0)}/{int(contacts['verified'] or 0)} | "
            f"24h outbox: sent={sent_total}, queued={queued_total}, failed={failed_total}"
        )
        if failed_total > 0 or stale_queued > 0:
            return CheckResult(
                "WhatsApp Outbox",
                "WARN",
                summary,
                f"stale_queued={stale_queued}, failed_or_uncertain_24h={failed_total}",
            )
        return CheckResult("WhatsApp Outbox", "OK", summary)
    except Exception as error:
        return CheckResult("WhatsApp Outbox", "FAIL", f"WhatsApp check failed: {type(error).__name__}", str(error))


def check_gcp_runtime() -> CheckResult:
    project = _env("OPS_GCP_PROJECT")
    if not project:
        return CheckResult("Cloud Run Errors (24h)", "OK", "Skipped (OPS_GCP_PROJECT not set)")
    try:
        token_req = Request(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
        )
        with urlopen(token_req, timeout=3) as resp:
            token = json.loads(resp.read(4096).decode("utf-8"))["access_token"]
    except Exception as error:
        return CheckResult(
            "Cloud Run Errors (24h)",
            "WARN",
            f"Logging check skipped (GCP metadata unavailable: {type(error).__name__})",
        )

    try:
        since = (datetime.now(UTC) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = json.dumps(
            {
                "resourceNames": [f"projects/{project}"],
                "filter": (
                    '(resource.type="cloud_run_revision" OR resource.type="cloud_run_job") '
                    f'AND severity>=ERROR AND timestamp>="{since}"'
                ),
                "orderBy": "timestamp desc",
                "pageSize": 25,
            }
        ).encode("utf-8")
        req = Request(
            "https://logging.googleapis.com/v2/entries:list",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            entries = json.loads(resp.read(131072).decode("utf-8")).get("entries", [])
        if not entries:
            return CheckResult("Cloud Run Errors (24h)", "OK", f"0 ERROR entries in {project} (24h)")
        first = entries[0]
        labels = (first.get("resource") or {}).get("labels") or {}
        source = (
            labels.get("service_name")
            or labels.get("job_name")
            or (first.get("resource") or {}).get("type")
            or "cloud-run"
        )
        http_status = (first.get("httpRequest") or {}).get("status")
        msg = (
            first.get("textPayload")
            or (f"HTTP {http_status}" if http_status else None)
            or (first.get("jsonPayload") or {}).get("message")
            or "See Cloud Logging"
        )
        detail = f"Latest ({source}): {str(msg)[:140]}"
        label = "25+" if len(entries) >= 25 else str(len(entries))
        return CheckResult("Cloud Run Errors (24h)", "WARN", f"{label} ERROR log(s) in {project} (24h)", detail)
    except Exception as error:
        return CheckResult("Cloud Run Errors (24h)", "WARN", f"Logging query skipped ({type(error).__name__})")


def collect_status_report(*, base_url: str | None = None) -> dict[str, Any]:
    target_url = base_url if base_url is not None else APP_BASE_URL
    env_name = _env("VALUX_ENV_NAME") or _env("R2_BUCKET") or "valux"
    now_local = tenant_now()
    checks: list[CheckResult] = [check_web_and_tls(target_url)]
    with connection() as database:
        checks.append(check_database(database))
        checks.append(check_object_storage(database))
        backup_res, drill_res = check_backups_and_drill()
        checks.extend([backup_res, drill_res])
        checks.append(check_daily_digests(database))
        checks.append(check_whatsapp(database))
    checks.append(check_gcp_runtime())
    return {
        "environment": env_name,
        "date": now_local.date().isoformat(),
        "generated_at": now_local.strftime("%Y-%m-%d %H:%M %Z"),
        "overall": _overall_state(checks),
        "checks": checks,
    }


_BADGE_STYLES = {
    "OK": "background:#dcfce7;color:#166534;",
    "WARN": "background:#fef9c3;color:#854d0e;",
    "FAIL": "background:#fee2e2;color:#991b1b;",
}


def format_status_email(report: dict[str, Any]) -> tuple[str, str, str]:
    overall = report["overall"]
    env_name = report["environment"]
    date_iso = report["date"]
    checks: list[CheckResult] = report["checks"]
    subject = f"[ValuX Ops Status: {overall}] {env_name} — {date_iso}"

    plain_lines = [
        f"ValuX Daily Production Ops Status — {env_name} ({report['generated_at']})",
        f"Overall Status: {overall}",
        "",
        f"{'Check':<24} {'State':<6} Summary",
        "-" * 78,
    ]
    rows_html = ""
    for item in checks:
        plain_lines.append(f"{item.name:<24} {item.state:<6} {item.summary}")
        if item.detail:
            plain_lines.append(f"  Detail: {item.detail}")
        badge_style = _BADGE_STYLES.get(item.state, _BADGE_STYLES["WARN"])
        detail_html = (
            f'<div style="margin-top:3px;font-size:12px;color:#64748b;">{html.escape(item.detail)}</div>'
            if item.detail
            else ""
        )
        rows_html += (
            "<tr>"
            '<td style="padding:9px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;font-weight:600;color:#101f32;white-space:nowrap;">'
            f"{html.escape(item.name)}</td>"
            '<td style="padding:9px 10px;border-bottom:1px solid #e2e8f0;text-align:center;white-space:nowrap;">'
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;{badge_style}">'
            f"{html.escape(item.state)}</span></td>"
            '<td style="padding:9px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#1e293b;">'
            f"{html.escape(item.summary)}{detail_html}</td>"
            "</tr>"
        )
    plain_lines.extend(["", "Automated daily operations check from ValuX Operations."])

    overall_badge = _BADGE_STYLES.get(overall, _BADGE_STYLES["WARN"])
    html_body = (
        f'<h1 style="margin:0 0 6px;font-size:18px;color:#101f32;">ValuX Daily Ops Status — {html.escape(env_name)}</h1>'
        f'<p style="margin:0 0 16px;font-size:13px;color:#475569;">Checked at <strong>{html.escape(report["generated_at"])}</strong> · '
        f'Overall: <span style="display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700;{overall_badge}">'
        f"{html.escape(overall)}</span></p>"
        '<div style="overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;">'
        "<thead><tr>"
        '<th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;background:#f8fafc;font-size:12px;text-align:left;">Check</th>'
        '<th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;background:#f8fafc;font-size:12px;text-align:center;">Status</th>'
        '<th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;background:#f8fafc;font-size:12px;text-align:left;">Details</th>'
        "</tr></thead>"
        f"<tbody>{rows_html}</tbody>"
        "</table></div>"
    )
    return subject, "\n".join(plain_lines), html_body


def run_status_report(*, dry_run: bool = False, recipients_override: list[str] | None = None) -> dict[str, Any]:
    recipients = recipients_override if recipients_override is not None else status_recipients()
    report = collect_status_report()
    subject, plain_body, html_body = format_status_email(report)
    if dry_run or not recipients:
        return {
            "status": "dry_run" if dry_run else "skipped_no_recipients",
            "overall": report["overall"],
            "recipients": recipients,
            "subject": subject,
            "body": plain_body,
            "html_body": html_body,
        }
    send_email(", ".join(recipients), subject, plain_body, html_body=html_body)
    return {
        "status": "sent",
        "overall": report["overall"],
        "recipients": recipients,
        "subject": subject,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send daily ValuX production operations status email.")
    parser.add_argument("--once", action="store_true", help="Collect and email daily ops status.")
    parser.add_argument("--dry-run", action="store_true", help="Collect and print status without emailing.")
    parser.add_argument("--to", help="Comma-separated recipient override.")
    return parser.parse_args()


def main() -> int:
    options = _parse_args()
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required to run the daily ops status report.")
    override = status_recipients(options.to) if options.to is not None else None
    with database_pool():
        wait_for_database()
        result = run_status_report(dry_run=options.dry_run, recipients_override=override)
    print(f"Ops status [{result['status']}]: overall={result['overall']} to={result['recipients']}")
    if options.dry_run:
        print(f"\nSubject: {result['subject']}\n\n{result['body']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
