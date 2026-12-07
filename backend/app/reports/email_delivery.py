"""Completion report email delivery with <= 4.5 MB attachment size enforcement."""

from __future__ import annotations

import html
from io import BytesIO
import os
from typing import Any
from urllib.parse import urlencode
import zipfile

from PIL import Image, ImageOps

from ..auth.config import APP_BASE_URL
from ..auth.database import connection
from ..auth.mailer import send_email
from ..workflow.digest import digest_recipients

MAX_ATTACHMENT_BYTES = 4_500_000  # Strictly below 5 MB to protect SMTP/inbox delivery.

MIME_BY_EXTENSION = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
}

_IMAGE_COMPRESSION_STEPS: tuple[tuple[tuple[int, int], int], ...] = (
    ((1200, 1200), 76),
    ((960, 960), 68),
    ((760, 760), 58),
    ((600, 600), 48),
)


def mime_type_for(filename: str) -> str:
    lowered = filename.lower()
    for ext, mime in MIME_BY_EXTENSION.items():
        if lowered.endswith(ext):
            return mime
    return "application/octet-stream"


def _reencode_media_entry(name: str, raw: bytes, max_dim: tuple[int, int], quality: int) -> bytes:
    lowered = name.lower()
    if not lowered.endswith((".jpg", ".jpeg", ".png")):
        return raw
    try:
        image = ImageOps.exif_transpose(Image.open(BytesIO(raw)))
        image.thumbnail(max_dim, Image.Resampling.LANCZOS)
        out = BytesIO()
        if lowered.endswith(".png"):
            image.save(out, format="PNG", optimize=True)
        else:
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image.save(out, format="JPEG", quality=quality, optimize=True)
        encoded = out.getvalue()
        return encoded if len(encoded) < len(raw) else raw
    except Exception:
        return raw


def _compress_docx_images(docx_bytes: bytes, max_bytes: int) -> bytes | None:
    try:
        with zipfile.ZipFile(BytesIO(docx_bytes), "r") as src:
            entries = [(info, src.read(info.filename)) for info in src.infolist()]
    except zipfile.BadZipFile:
        return None

    for max_dim, quality in _IMAGE_COMPRESSION_STEPS:
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as dst:
            for info, data in entries:
                payload = (
                    _reencode_media_entry(info.filename, data, max_dim, quality)
                    if info.filename.startswith("word/media/")
                    else data
                )
                clone = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                clone.compress_type = zipfile.ZIP_DEFLATED
                clone.external_attr = info.external_attr
                dst.writestr(clone, payload)
        candidate = buf.getvalue()
        if len(candidate) <= max_bytes:
            return candidate
    return None


def prepare_email_attachment(
    filename: str,
    content: bytes,
    *,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
) -> tuple[bytes | None, str | None]:
    """Ensure attached copy never exceeds max_bytes; compress DOCX media if needed."""
    if len(content) <= max_bytes:
        return content, None
    if filename.lower().endswith(".docx"):
        compressed = _compress_docx_images(content, max_bytes)
        if compressed is not None and len(compressed) <= max_bytes:
            return compressed, "compressed"
    return None, "exceeds_limit"


def resolve_completion_email_recipients(database: Any) -> tuple[list[str], list[str]]:
    """Return (to_ceo_emails, cc_employee_emails) from verified active accounts."""
    rows = database.execute(
        """
        SELECT role, email
        FROM auth.users
        WHERE status = 'active'
          AND COALESCE(read_only, FALSE) = FALSE
          AND email_verified_at IS NOT NULL
          AND COALESCE(BTRIM(email), '') <> ''
        ORDER BY user_id ASC
        """
    ).fetchall()
    father_emails: list[str] = []
    employee_emails: list[str] = []
    seen_to: set[str] = set()
    for row in rows:
        email = (row["email"] or "").strip()
        if not email:
            continue
        if row["role"] == "father":
            lowered = email.lower()
            if lowered not in seen_to:
                seen_to.add(lowered)
                father_emails.append(email)
    if not father_emails:
        for item in digest_recipients(os.environ.get("WORKFLOW_DIGEST_TO", "")):
            lowered = item.lower()
            if lowered not in seen_to:
                seen_to.add(lowered)
                father_emails.append(item)

    seen_cc: set[str] = set()
    for row in rows:
        if row["role"] != "employee":
            continue
        email = (row["email"] or "").strip()
        lowered = email.lower()
        if not email or lowered in seen_to or lowered in seen_cc:
            continue
        seen_cc.add(lowered)
        employee_emails.append(email)
    return father_emails, employee_emails


def _task_detail_url(task_code: str) -> str:
    base = APP_BASE_URL.strip().rstrip("/") or "https://app.valuxtech.com"
    return f"{base}/tasks/detail?{urlencode({'id': task_code})}"


def _format_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{max(1, round(size_bytes / 1024.0))} KB"


def send_completed_report_email(
    *,
    task: dict[str, Any],
    work_note: str,
    attachment_filename: str,
    attachment_bytes: bytes,
    actor: dict[str, Any],
    database: Any | None = None,
) -> dict[str, Any]:
    """Send generated report attachment (<= 4.5 MB) to CEO with CC to verified employees."""
    if database is not None:
        to_list, cc_list = resolve_completion_email_recipients(database)
    else:
        with connection() as db:
            to_list, cc_list = resolve_completion_email_recipients(db)

    if not to_list:
        return {
            "emailSent": False,
            "emailWarning": (
                "Document generated and task marked Completed, but no CEO email recipient "
                "is configured — please download from task details and share manually."
            ),
            "recipients": [],
            "cc": [],
            "attachmentOmitted": False,
        }

    final_bytes, prep_state = prepare_email_attachment(attachment_filename, attachment_bytes)
    task_code = task.get("id") or task.get("taskCode") or ""
    customer = task.get("customerName") or ""
    institution = task.get("institutionName") or task.get("institution") or ""
    branch = task.get("branch") or ""
    inst_label = f"{institution} — {branch}".strip(" —")
    report_name = task.get("reportName") or task.get("reportKey") or "Report"
    property_brief = task.get("propertyBrief") or ""
    completed_by = actor.get("name") or actor.get("display_name") or ""
    task_url = _task_detail_url(task_code)

    if final_bytes is not None:
        size_text = _format_size(len(final_bytes))
        attach_note = (
            f"{attachment_filename} ({size_text}, optimized for email delivery)"
            if prep_state == "compressed"
            else f"{attachment_filename} ({size_text})"
        )
        attachments = ((attachment_filename, final_bytes, mime_type_for(attachment_filename)),)
        omitted = False
    else:
        attach_note = (
            f"Attachment omitted ({attachment_filename} exceeds the 4.5 MB email attachment limit). "
            "Download the full report directly from ValuX."
        )
        attachments = ()
        omitted = True

    subject = f"[ValuX] Completed Report — {task_code} ({customer})"
    plain_lines = [
        f"Hello,",
        "",
        f"The report for assignment {task_code} has been generated and marked Completed.",
        "",
        f"Assignment Code : {task_code}",
        f"Report Type     : {report_name}",
        f"Institution     : {inst_label}",
        f"Applicant / Cust: {customer}",
        f"Property        : {property_brief}",
        f"Completed By    : {completed_by}",
        f"Work Note       : {work_note.strip()}",
        f"Attachment      : {attach_note}",
        f"Open in ValuX   : {task_url}",
    ]
    rows = [
        ("Assignment Code", task_code),
        ("Report Type", report_name),
        ("Institution & Branch", inst_label),
        ("Customer / Applicant", customer),
        ("Property", property_brief),
        ("Completed By", completed_by),
        ("Work Note", work_note.strip()),
        ("Report Attachment", attach_note),
    ]
    rows_html = "".join(
        '<tr>'
        '<td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;color:#475569;font-size:13px;white-space:nowrap;vertical-align:top;">'
        f"{html.escape(label)}</td>"
        '<td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;color:#101f32;font-size:13px;font-weight:600;">'
        f"{html.escape(val)}</td>"
        "</tr>"
        for label, val in rows
    )
    html_body = (
        f'<h1 style="margin:0 0 8px;font-size:18px;color:#101f32;">Completed Report — {html.escape(task_code)}</h1>'
        f'<p style="margin:0 0 14px;font-size:14px;color:#334155;">'
        f"The report for <strong>{html.escape(customer)}</strong> has been generated and marked <strong>Completed</strong>.</p>"
        '<table style="width:100%;border-collapse:collapse;border:1px solid #e2e8f0;">'
        f"<tbody>{rows_html}</tbody></table>"
        '<div style="margin-top:16px;padding:11px 14px;background:#fff7ed;border:1px solid #fed7aa;border-radius:6px;font-size:13px;">'
        f'Open assignment in ValuX: <a href="{html.escape(task_url)}" style="color:#a64112;font-weight:600;text-decoration:underline;">'
        f"{html.escape(task_url)}</a></div>"
    )
    try:
        send_email(
            ", ".join(to_list),
            subject,
            "\n".join(plain_lines),
            cc=cc_list,
            html_body=html_body,
            attachments=attachments,
        )
        return {
            "emailSent": True,
            "recipients": to_list,
            "cc": cc_list,
            "attachmentOmitted": omitted,
            "attachmentCompressed": prep_state == "compressed",
            "attachmentSizeBytes": len(final_bytes) if final_bytes is not None else 0,
        }
    except Exception:
        return {
            "emailSent": False,
            "emailWarning": (
                "Document generated and task marked Completed, but the email failed to send "
                "— please download from task details and forward manually."
            ),
            "recipients": to_list,
            "cc": cc_list,
            "attachmentOmitted": omitted,
        }
