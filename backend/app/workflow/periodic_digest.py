"""Monthly and yearly CEO summary email digests (HTML tables + plain-text fallback)."""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import html
import os
import re
from typing import Any

from ..auth.config import APP_BASE_URL
from ..auth.database import connection
from ..auth.mailer import send_email
from ..business_time import TENANT_TIME_ZONE_NAME, tenant_today
from .digest import _format_inr, digest_recipients

DEFAULT_CEO_CC = "rachevenkatasainarasimha@gmail.com"
MONTHLY_PERIOD_RE = re.compile(r"^(\d{4})-(\d{2})$")
YEARLY_PERIOD_RE = re.compile(r"^(\d{4})$")

REPORT_TYPE_ROWS: tuple[tuple[str, str], ...] = (
    ("valuation", "Valuation"),
    ("revaluation", "Re-Valuation"),
    ("estimation", "Estimation"),
    ("progress", "Progress"),
    ("completion", "Completion"),
)
ACTIVE_MATRIX_STATUSES: tuple[str, ...] = (
    "Unassigned",
    "In Progress",
    "On Hold",
    "Completed",
    "Closed",
)


@dataclass(frozen=True)
class PaymentTotals:
    task_count: int
    earned: Decimal
    received: Decimal
    due: Decimal
    overdue_due: Decimal
    due_task_count: int
    not_set_count: int

    @property
    def collection_rate_pct(self) -> str:
        if self.earned <= 0:
            return "-"
        pct = (float(self.received) / float(self.earned)) * 100.0
        return f"{pct:.1f}%"


@dataclass(frozen=True)
class InstitutionRankItem:
    institution_code: str
    institution_name: str
    task_count: int
    amount: Decimal


@dataclass(frozen=True)
class CeoPeriodicSummary:
    period_kind: str  # "monthly" or "yearly"
    period_key: str
    period_label: str
    start_date: date
    end_date: date
    as_of_date: date
    matrix: dict[str, dict[str, int]]
    period_payments: PaymentTotals
    open_dues_totals: PaymentTotals
    top_due_institutions: list[InstitutionRankItem]
    top_earned_institutions: list[InstitutionRankItem]
    top_received_institutions: list[InstitutionRankItem]

    @property
    def total_tasks(self) -> int:
        return sum(
            self.matrix[group][status]
            for group, _ in REPORT_TYPE_ROWS
            for status in (*ACTIVE_MATRIX_STATUSES, "Cancelled")
        )

    @property
    def cancelled_tasks(self) -> int:
        return sum(self.matrix[group]["Cancelled"] for group, _ in REPORT_TYPE_ROWS)


def ceo_summary_recipients() -> list[str]:
    """Return CEO summary primary To recipients."""
    raw = os.environ.get("CEO_SUMMARY_TO", "").strip() or os.environ.get("WORKFLOW_DIGEST_TO", "")
    return digest_recipients(raw)


def ceo_summary_cc(primary_recipients: list[str]) -> list[str]:
    """Return deduplicated CC recipients excluding addresses already in To."""
    raw = os.environ.get("CEO_SUMMARY_CC")
    source = DEFAULT_CEO_CC if raw is None else raw
    primary_lower = {item.lower() for item in primary_recipients}
    return [item for item in digest_recipients(source) if item.lower() not in primary_lower]


def resolve_monthly_window(run_date: date | None = None, period: str | None = None) -> tuple[str, str, date, date]:
    """Return (period_key, label, start_date, end_date) for a completed or explicit month."""
    if period:
        match = MONTHLY_PERIOD_RE.fullmatch(period.strip())
        if not match:
            raise ValueError(f"Monthly period must use YYYY-MM format (got {period!r}).")
        year, month = int(match.group(1)), int(match.group(2))
        if not 1 <= month <= 12:
            raise ValueError(f"Invalid month in period: {period!r}.")
    else:
        today = run_date or tenant_today()
        if today.month == 1:
            year, month = today.year - 1, 12
        else:
            year, month = today.year, today.month - 1
    start_date = date(year, month, 1)
    end_date = date(year, month, monthrange(year, month)[1])
    return f"{year:04d}-{month:02d}", start_date.strftime("%B %Y"), start_date, end_date


def resolve_yearly_window(run_date: date | None = None, period: str | None = None) -> tuple[str, str, date, date]:
    """Return (period_key, label, start_date, end_date) for a completed or explicit year."""
    if period:
        match = YEARLY_PERIOD_RE.fullmatch(period.strip())
        if not match:
            raise ValueError(f"Yearly period must use YYYY format (got {period!r}).")
        year = int(match.group(1))
    else:
        today = run_date or tenant_today()
        year = today.year - 1
    return f"{year:04d}", f"{year:04d}", date(year, 1, 1), date(year, 12, 31)


def _fetch_task_matrix(database: Any, start_date: date, end_date: date) -> dict[str, dict[str, int]]:
    statuses = (*ACTIVE_MATRIX_STATUSES, "Cancelled")
    matrix = {group: {status: 0 for status in statuses} for group, _ in REPORT_TYPE_ROWS}
    rows = database.execute(
        """
        SELECT t.report_group, t.status, COUNT(*) AS task_count
        FROM app.tasks t
        WHERE t.assigned_date BETWEEN %s AND %s
        GROUP BY t.report_group, t.status
        """,
        (start_date, end_date),
    ).fetchall()
    for row in rows:
        group = row["report_group"]
        status = row["status"]
        if group in matrix and status in matrix[group]:
            matrix[group][status] = int(row["task_count"] or 0)
    return matrix


def _fetch_payment_totals(
    database: Any,
    *,
    as_of_date: date,
    start_date: date | None = None,
    end_date: date | None = None,
) -> PaymentTotals:
    date_filter = "AND t.assigned_date BETWEEN %s AND %s" if start_date and end_date else ""
    params: tuple[Any, ...] = (as_of_date, start_date, end_date) if date_filter else (as_of_date,)
    row = database.execute(
        f"""
        SELECT
            COUNT(*) AS task_count,
            COALESCE(SUM(COALESCE(p.agreed_fee, p.estimated_fee, 0)), 0) AS total_earned,
            COALESCE(SUM(COALESCE(p.received_amount, 0)), 0) AS total_received,
            COALESCE(SUM(GREATEST(0, COALESCE(p.agreed_fee, p.estimated_fee, 0) - COALESCE(p.received_amount, 0))), 0) AS total_due,
            COALESCE(SUM(
                CASE
                    WHEN p.due_date IS NOT NULL
                     AND p.due_date < %s
                     AND COALESCE(p.agreed_fee, p.estimated_fee, 0) > COALESCE(p.received_amount, 0)
                    THEN GREATEST(0, COALESCE(p.agreed_fee, p.estimated_fee, 0) - COALESCE(p.received_amount, 0))
                    ELSE 0
                END
            ), 0) AS overdue_due,
            COALESCE(SUM(
                CASE
                    WHEN COALESCE(p.agreed_fee, p.estimated_fee, 0) > COALESCE(p.received_amount, 0) THEN 1
                    ELSE 0
                END
            ), 0) AS due_task_count,
            COALESCE(SUM(
                CASE
                    WHEN COALESCE(p.agreed_fee, p.estimated_fee) IS NULL
                     AND t.status IN ('Completed', 'Closed')
                    THEN 1
                    ELSE 0
                END
            ), 0) AS not_set_count
        FROM app.tasks t
        JOIN app.institutions i ON i.id = t.institution_id
        LEFT JOIN app.task_payments p ON p.task_id = t.id
        WHERE i.active = TRUE
          AND t.status <> 'Cancelled'
          {date_filter}
        """,
        params,
    ).fetchone()
    return PaymentTotals(
        task_count=int(row["task_count"] or 0),
        earned=Decimal(row["total_earned"] or 0),
        received=Decimal(row["total_received"] or 0),
        due=Decimal(row["total_due"] or 0),
        overdue_due=Decimal(row["overdue_due"] or 0),
        due_task_count=int(row["due_task_count"] or 0),
        not_set_count=int(row["not_set_count"] or 0),
    )


_METRIC_EXPRS: dict[str, tuple[str, str]] = {
    "due": (
        "COALESCE(SUM(GREATEST(0, COALESCE(p.agreed_fee, p.estimated_fee, 0) - COALESCE(p.received_amount, 0))), 0)",
        "COALESCE(SUM(CASE WHEN COALESCE(p.agreed_fee, p.estimated_fee, 0) > COALESCE(p.received_amount, 0) THEN 1 ELSE 0 END), 0)",
    ),
    "earned": (
        "COALESCE(SUM(COALESCE(p.agreed_fee, p.estimated_fee, 0)), 0)",
        "COUNT(*)",
    ),
    "received": (
        "COALESCE(SUM(COALESCE(p.received_amount, 0)), 0)",
        "COALESCE(SUM(CASE WHEN COALESCE(p.received_amount, 0) > 0 THEN 1 ELSE 0 END), 0)",
    ),
}


def _fetch_top_institutions(
    database: Any,
    *,
    metric: str,
    limit: int = 3,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[InstitutionRankItem]:
    amount_expr, count_expr = _METRIC_EXPRS[metric]
    date_filter = "AND t.assigned_date BETWEEN %s AND %s" if start_date and end_date else ""
    params: list[Any] = [start_date, end_date] if date_filter else []
    params.append(limit)
    rows = database.execute(
        f"""
        SELECT
            i.code AS institution_code,
            i.name AS institution_name,
            {count_expr} AS matched_count,
            {amount_expr} AS metric_amount
        FROM app.tasks t
        JOIN app.institutions i ON i.id = t.institution_id
        LEFT JOIN app.task_payments p ON p.task_id = t.id
        WHERE i.active = TRUE
          AND t.status <> 'Cancelled'
          {date_filter}
        GROUP BY i.id, i.code, i.name
        HAVING {amount_expr} > 0
        ORDER BY metric_amount DESC, matched_count DESC, i.code ASC
        LIMIT %s
        """,
        tuple(params),
    ).fetchall()
    return [
        InstitutionRankItem(
            institution_code=row["institution_code"],
            institution_name=row["institution_name"],
            task_count=int(row["matched_count"] or 0),
            amount=Decimal(row["metric_amount"] or 0),
        )
        for row in rows
    ]


def collect_ceo_summary(
    database: Any,
    period_kind: str,
    *,
    run_date: date | None = None,
    period: str | None = None,
) -> CeoPeriodicSummary:
    """Collect task counts matrix, payment totals, and Top-3 institutions for a month or year."""
    as_of_date = run_date or tenant_today()
    if period_kind == "monthly":
        period_key, period_label, start_date, end_date = resolve_monthly_window(as_of_date, period)
        top_due = _fetch_top_institutions(database, metric="due")
        top_earned: list[InstitutionRankItem] = []
        top_received: list[InstitutionRankItem] = []
    elif period_kind == "yearly":
        period_key, period_label, start_date, end_date = resolve_yearly_window(as_of_date, period)
        top_due = _fetch_top_institutions(database, metric="due", start_date=start_date, end_date=end_date)
        top_earned = _fetch_top_institutions(database, metric="earned", start_date=start_date, end_date=end_date)
        top_received = _fetch_top_institutions(database, metric="received", start_date=start_date, end_date=end_date)
    else:
        raise ValueError(f"Unsupported CEO summary period_kind: {period_kind!r}")

    return CeoPeriodicSummary(
        period_kind=period_kind,
        period_key=period_key,
        period_label=period_label,
        start_date=start_date,
        end_date=end_date,
        as_of_date=as_of_date,
        matrix=_fetch_task_matrix(database, start_date, end_date),
        period_payments=_fetch_payment_totals(
            database, as_of_date=as_of_date, start_date=start_date, end_date=end_date
        ),
        open_dues_totals=_fetch_payment_totals(database, as_of_date=as_of_date),
        top_due_institutions=top_due,
        top_earned_institutions=top_earned,
        top_received_institutions=top_received,
    )


def _app_dashboard_url() -> str:
    return APP_BASE_URL.strip().rstrip("/") or "https://app.valuxtech.com"


def _matrix_headers(summary: CeoPeriodicSummary) -> list[str]:
    cols = list(ACTIVE_MATRIX_STATUSES)
    if summary.cancelled_tasks > 0:
        cols.append("Cancelled")
    return cols


def _format_plain_summary(summary: CeoPeriodicSummary) -> str:
    title_kind = "Monthly" if summary.period_kind == "monthly" else "Yearly"
    cols = _matrix_headers(summary)
    lines = [
        f"ValuX {title_kind} Executive Summary — {summary.period_label} ({TENANT_TIME_ZONE_NAME})",
        f"Reporting window (Assigned Date): {summary.start_date.isoformat()} to {summary.end_date.isoformat()}",
        "",
        f"1. Tasks Summary (Total: {summary.total_tasks})",
        "-" * 76,
        f"{'Report Type':<14} " + " ".join(f"{c:>11}" for c in cols) + f" {'Total':>8}",
    ]
    col_totals = {c: 0 for c in cols}
    for group, label in REPORT_TYPE_ROWS:
        row_counts = [summary.matrix[group][c] for c in cols]
        for c, val in zip(cols, row_counts):
            col_totals[c] += val
        row_total = sum(row_counts)
        lines.append(f"{label:<14} " + " ".join(f"{v:>11}" for v in row_counts) + f" {row_total:>8}")
    lines.append(
        f"{'Total':<14} " + " ".join(f"{col_totals[c]:>11}" for c in cols) + f" {summary.total_tasks:>8}"
    )
    if summary.cancelled_tasks > 0:
        lines.append("Note: Cancelled assignments are shown above for count completeness and excluded from financial totals.")
    lines.append("")

    p = summary.period_payments
    lines.extend(
        [
            f"2. Payment Summary ({summary.period_label})",
            "-" * 76,
            f"  Active assignments  : {p.task_count}",
            f"  Total Income Earned : {_format_inr(p.earned)}",
            f"  Income Received     : {_format_inr(p.received)}",
            f"  Income Due          : {_format_inr(p.due)} ({p.due_task_count} task(s))",
            f"  Collection Rate     : {p.collection_rate_pct}",
            f"  Completed awaiting fee entry: {p.not_set_count}",
            "",
        ]
    )

    if summary.period_kind == "monthly":
        all_open = summary.open_dues_totals
        lines.extend(
            [
                f"3. Overall Open Dues & Top 3 Pending Institutions (As of {summary.as_of_date.isoformat()})",
                "-" * 76,
                f"  Total Open Dues (All Months): {_format_inr(all_open.due)} across {all_open.due_task_count} task(s)",
                f"  Past-Due Portion            : {_format_inr(all_open.overdue_due)}",
                "",
                "  Top 3 Institutions with Highest Dues Pending:",
            ]
        )
        lines.extend(_plain_rank_lines(summary.top_due_institutions, "No pending dues across active institutions."))
    else:
        lines.append(f"3. Top 3 Institutions ({summary.period_label})")
        lines.append("-" * 76)
        lines.append("  Top 3 by Total Income Earned:")
        lines.extend(_plain_rank_lines(summary.top_earned_institutions, "No earned fees recorded for this year."))
        lines.append("  Top 3 by Income Received:")
        lines.extend(_plain_rank_lines(summary.top_received_institutions, "No payments received for this year."))
        lines.append("  Top 3 by Income Due / Pending:")
        lines.extend(_plain_rank_lines(summary.top_due_institutions, "No pending dues for this year."))
        prior_open = summary.open_dues_totals.due - summary.period_payments.due
        if prior_open > 0:
            lines.append(
                f"  All-time open dues including prior years: {_format_inr(summary.open_dues_totals.due)} "
                f"({summary.open_dues_totals.due_task_count} task(s))."
            )
        lines.append("")

    lines.extend(
        [
            f"Please review task-wise breakdowns in Income & Payments in ValuX: {_app_dashboard_url()}",
            "",
            "Automated executive summary from ValuX Operations.",
        ]
    )
    return "\n".join(lines)


def _plain_rank_lines(items: list[InstitutionRankItem], empty_message: str) -> list[str]:
    if not items:
        return [f"    - {empty_message}", ""]
    out = [
        f"    {idx}. {item.institution_name} ({item.institution_code}) — "
        f"{_format_inr(item.amount)} ({item.task_count} task{'s' if item.task_count != 1 else ''})"
        for idx, item in enumerate(items, start=1)
    ]
    out.append("")
    return out


_TH_STYLE = (
    "padding:8px 10px;border-bottom:2px solid #cbd5e1;background:#f8fafc;"
    "font-size:12px;font-weight:700;color:#101f32;white-space:nowrap;"
)
_TD_STYLE = "padding:8px 10px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#1e293b;"
_TOT_STYLE = (
    "padding:9px 10px;border-top:2px solid #94a3b8;background:#f1f5f9;"
    "font-size:13px;font-weight:700;color:#101f32;"
)


def _render_rank_html_table(title: str, items: list[InstitutionRankItem], amount_header: str, empty_text: str) -> str:
    rows_html = ""
    if not items:
        rows_html = (
            f'<tr><td colspan="4" style="{_TD_STYLE}color:#64748b;">{html.escape(empty_text)}</td></tr>'
        )
    else:
        for idx, item in enumerate(items, start=1):
            label = f"{item.institution_name} ({item.institution_code})"
            rows_html += (
                "<tr>"
                f'<td style="{_TD_STYLE}text-align:center;width:36px;">{idx}</td>'
                f'<td style="{_TD_STYLE}">{html.escape(label)}</td>'
                f'<td style="{_TD_STYLE}text-align:right;white-space:nowrap;">{item.task_count}</td>'
                f'<td style="{_TD_STYLE}text-align:right;font-weight:600;white-space:nowrap;">{html.escape(_format_inr(item.amount))}</td>'
                "</tr>"
            )
    return (
        f'<h3 style="margin:18px 0 8px;font-size:14px;color:#101f32;">{html.escape(title)}</h3>'
        '<div style="overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;border-radius:6px;">'
        "<thead><tr>"
        f'<th style="{_TH_STYLE}text-align:center;">#</th>'
        f'<th style="{_TH_STYLE}text-align:left;">Institution</th>'
        f'<th style="{_TH_STYLE}text-align:right;">Tasks</th>'
        f'<th style="{_TH_STYLE}text-align:right;">{html.escape(amount_header)}</th>'
        "</tr></thead>"
        f"<tbody>{rows_html}</tbody></table></div>"
    )


def _format_html_summary(summary: CeoPeriodicSummary) -> str:
    title_kind = "Monthly" if summary.period_kind == "monthly" else "Yearly"
    cols = _matrix_headers(summary)
    dashboard_url = _app_dashboard_url()

    header_cells = f'<th style="{_TH_STYLE}text-align:left;">Report Type</th>' + "".join(
        f'<th style="{_TH_STYLE}text-align:right;">{html.escape(c)}</th>' for c in cols
    ) + f'<th style="{_TH_STYLE}text-align:right;">Total</th>'

    col_totals = {c: 0 for c in cols}
    body_rows = ""
    for group, label in REPORT_TYPE_ROWS:
        cells = f'<td style="{_TD_STYLE}font-weight:600;white-space:nowrap;">{html.escape(label)}</td>'
        row_total = 0
        for c in cols:
            val = summary.matrix[group][c]
            col_totals[c] += val
            row_total += val
            cells += f'<td style="{_TD_STYLE}text-align:right;">{val}</td>'
        cells += f'<td style="{_TD_STYLE}text-align:right;font-weight:700;">{row_total}</td>'
        body_rows += f"<tr>{cells}</tr>"

    total_row = f'<td style="{_TOT_STYLE}text-align:left;">Total</td>' + "".join(
        f'<td style="{_TOT_STYLE}text-align:right;">{col_totals[c]}</td>' for c in cols
    ) + f'<td style="{_TOT_STYLE}text-align:right;">{summary.total_tasks}</td>'

    cancelled_note = (
        '<p style="margin:6px 0 0;font-size:12px;color:#64748b;">'
        "Note: Cancelled assignments are included above for task count completeness and excluded from financial totals.</p>"
        if summary.cancelled_tasks > 0
        else ""
    )

    p = summary.period_payments
    payment_rows = [
        ("Active Assignments (Non-Cancelled)", str(p.task_count)),
        ("Total Income Earned", _format_inr(p.earned)),
        ("Income Received", _format_inr(p.received)),
        ("Income Due / Pending", f"{_format_inr(p.due)} ({p.due_task_count} task{'s' if p.due_task_count != 1 else ''})"),
        ("Collection Rate", p.collection_rate_pct),
        ("Completed / Closed Awaiting Fee Entry", str(p.not_set_count)),
    ]
    if summary.period_kind == "monthly":
        all_open = summary.open_dues_totals
        payment_rows.append(
            (
                f"All-Time Open Dues (As of {summary.as_of_date.isoformat()})",
                f"{_format_inr(all_open.due)} across {all_open.due_task_count} task(s) (Past due: {_format_inr(all_open.overdue_due)})",
            )
        )

    payment_rows_html = "".join(
        f'<tr><td style="{_TD_STYLE}color:#475569;">{html.escape(k)}</td>'
        f'<td style="{_TD_STYLE}text-align:right;font-weight:700;white-space:nowrap;">{html.escape(v)}</td></tr>'
        for k, v in payment_rows
    )

    if summary.period_kind == "monthly":
        rankings_html = _render_rank_html_table(
            f"3. Top 3 Institutions with Highest Dues Pending (All Open Dues as of {summary.as_of_date.isoformat()})",
            summary.top_due_institutions,
            "Dues Pending",
            "No pending dues across active institutions.",
        )
    else:
        prior_open = summary.open_dues_totals.due - summary.period_payments.due
        prior_note = (
            f'<p style="margin:8px 0 0;font-size:12px;color:#475569;">All-time open dues including prior years: '
            f'<strong>{html.escape(_format_inr(summary.open_dues_totals.due))}</strong> '
            f'({summary.open_dues_totals.due_task_count} task(s)).</p>'
            if prior_open > 0
            else ""
        )
        rankings_html = (
            '<h2 style="margin:22px 0 6px;font-size:16px;color:#101f32;">3. Top 3 Institutions ('
            + html.escape(summary.period_label)
            + ")</h2>"
            + _render_rank_html_table(
                "Top 3 by Total Income Earned",
                summary.top_earned_institutions,
                "Income Earned",
                "No earned fees recorded for this year.",
            )
            + _render_rank_html_table(
                "Top 3 by Income Received",
                summary.top_received_institutions,
                "Income Received",
                "No payments received for this year.",
            )
            + _render_rank_html_table(
                "Top 3 by Income Due / Pending",
                summary.top_due_institutions,
                "Income Due",
                "No pending dues for this year.",
            )
            + prior_note
        )

    return (
        f'<h1 style="margin:0 0 6px;font-size:18px;color:#101f32;">'
        f"ValuX {title_kind} Executive Summary — {html.escape(summary.period_label)}</h1>"
        f'<p style="margin:0 0 18px;font-size:13px;color:#475569;">'
        f"Assigned Date Window: <strong>{summary.start_date.isoformat()}</strong> to "
        f"<strong>{summary.end_date.isoformat()}</strong> ({html.escape(TENANT_TIME_ZONE_NAME)})</p>"
        f'<h2 style="margin:0 0 8px;font-size:16px;color:#101f32;">1. Tasks Summary ({html.escape(summary.period_label)})</h2>'
        '<div style="overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;">'
        f"<thead><tr>{header_cells}</tr></thead>"
        f"<tbody>{body_rows}<tr>{total_row}</tr></tbody>"
        "</table></div>"
        f"{cancelled_note}"
        f'<h2 style="margin:22px 0 8px;font-size:16px;color:#101f32;">2. Payment Summary ({html.escape(summary.period_label)})</h2>'
        '<div style="overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;">'
        f"<tbody>{payment_rows_html}</tbody></table></div>"
        f"{rankings_html}"
        '<div style="margin-top:22px;padding:12px 14px;background:#fff7ed;border:1px solid #fed7aa;border-radius:6px;font-size:13px;color:#1e293b;">'
        "Please check full task-level breakdowns in <strong>Income &amp; Payments</strong> inside the ValuX app: "
        f'<a href="{html.escape(dashboard_url)}" style="color:#a64112;font-weight:600;text-decoration:underline;">'
        f"{html.escape(dashboard_url)}</a></div>"
    )


def format_ceo_summary_email(summary: CeoPeriodicSummary) -> tuple[str, str, str]:
    """Return (subject, plain_body, html_body) for monthly or yearly CEO summaries."""
    if summary.period_kind == "monthly":
        subject = (
            f"[ValuX] Monthly Summary ({summary.period_label}) — "
            f"{summary.total_tasks} tasks, {_format_inr(summary.open_dues_totals.due)} open dues"
        )
    else:
        subject = (
            f"[ValuX] Yearly Summary ({summary.period_label}) — "
            f"{summary.total_tasks} tasks, Earned {_format_inr(summary.period_payments.earned)}"
        )
    return subject, _format_plain_summary(summary), _format_html_summary(summary)


def _claim_periodic_run(database: Any, period_kind: str, period_key: str, *, force: bool = False) -> bool:
    if force:
        database.execute(
            """
            INSERT INTO app.ceo_summary_runs (period_kind, period_key, status, updated_at)
            VALUES (%s, %s, 'sending', NOW())
            ON CONFLICT (period_kind, period_key) DO UPDATE
            SET status = 'sending', updated_at = NOW()
            """,
            (period_kind, period_key),
        )
        return True
    row = database.execute(
        """
        INSERT INTO app.ceo_summary_runs (period_kind, period_key, status, updated_at)
        VALUES (%s, %s, 'sending', NOW())
        ON CONFLICT (period_kind, period_key) DO UPDATE
        SET status = 'sending', updated_at = NOW()
        WHERE app.ceo_summary_runs.status = 'failed'
           OR (
               app.ceo_summary_runs.status = 'sending'
               AND app.ceo_summary_runs.updated_at < NOW() - INTERVAL '10 minutes'
           )
        RETURNING period_key
        """,
        (period_kind, period_key),
    ).fetchone()
    return row is not None


def _finish_periodic_run(
    database: Any,
    period_kind: str,
    period_key: str,
    *,
    status: str,
    recipient_count: int,
    total_tasks: int,
    mark_sent: bool = False,
) -> None:
    database.execute(
        """
        UPDATE app.ceo_summary_runs
        SET status = %s,
            recipient_count = %s,
            total_tasks = %s,
            sent_at = CASE WHEN %s THEN NOW() ELSE sent_at END,
            updated_at = NOW()
        WHERE period_kind = %s
          AND period_key = %s
        """,
        (status, recipient_count, total_tasks, mark_sent, period_kind, period_key),
    )


def run_ceo_periodic_summary(
    period_kind: str,
    *,
    run_date: date | None = None,
    period: str | None = None,
    dry_run: bool = False,
    force: bool = False,
    recipients_override: list[str] | None = None,
    cc_override: list[str] | None = None,
) -> dict[str, Any]:
    """Collect, render, and idempotently email the monthly or yearly CEO summary."""
    recipients = recipients_override if recipients_override is not None else ceo_summary_recipients()
    cc_list = cc_override if cc_override is not None else ceo_summary_cc(recipients)

    if dry_run:
        with connection() as database:
            summary = collect_ceo_summary(database, period_kind, run_date=run_date, period=period)
        subject, plain_body, html_body = format_ceo_summary_email(summary)
        return {
            "status": "dry_run",
            "period_kind": period_kind,
            "period_key": summary.period_key,
            "recipients": recipients,
            "cc": cc_list,
            "total_tasks": summary.total_tasks,
            "subject": subject,
            "body": plain_body,
            "html_body": html_body,
        }

    with connection() as database:
        summary = collect_ceo_summary(database, period_kind, run_date=run_date, period=period)
        if not recipients:
            return {
                "status": "skipped_no_recipients",
                "period_kind": period_kind,
                "period_key": summary.period_key,
                "recipients": [],
                "cc": [],
                "total_tasks": summary.total_tasks,
            }
        claimed = _claim_periodic_run(database, period_kind, summary.period_key, force=force)
        if not claimed:
            return {
                "status": "already_sent",
                "period_kind": period_kind,
                "period_key": summary.period_key,
                "recipients": recipients,
                "cc": cc_list,
            }

    subject, plain_body, html_body = format_ceo_summary_email(summary)
    try:
        send_email(
            ", ".join(recipients),
            subject,
            plain_body,
            cc=cc_list,
            html_body=html_body,
        )
    except Exception:
        with connection() as database:
            _finish_periodic_run(
                database,
                period_kind,
                summary.period_key,
                status="failed",
                recipient_count=0,
                total_tasks=summary.total_tasks,
            )
        raise

    with connection() as database:
        _finish_periodic_run(
            database,
            period_kind,
            summary.period_key,
            status="sent",
            recipient_count=len(recipients) + len(cc_list),
            total_tasks=summary.total_tasks,
            mark_sent=True,
        )
    return {
        "status": "sent",
        "period_kind": period_kind,
        "period_key": summary.period_key,
        "recipients": recipients,
        "cc": cc_list,
        "total_tasks": summary.total_tasks,
        "subject": subject,
    }
