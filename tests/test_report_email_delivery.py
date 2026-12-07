"""Regression tests for report email attachments, <= 4.5 MB compression, and completion guards."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
import os
from unittest.mock import patch
import uuid
import zipfile

from PIL import Image
import psycopg
from psycopg.rows import dict_row

from backend.app.auth import mailer
from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.reports import email_delivery
from backend.app.workflow import service

# 1. Verify attachment building & MIME types.
sample_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
msg = mailer.build_message(
    "ceo@valux.test",
    "Completed Report",
    "Report attached.",
    cc=["lava@valux.test", "srikanth@valux.test", "LAVA@valux.test"],
    html_body="<p>Report attached.</p>",
    attachments=[("Report.pdf", sample_pdf, email_delivery.mime_type_for("Report.pdf"))],
)
assert msg["To"] == "ceo@valux.test"
assert msg["Cc"] == "lava@valux.test, srikanth@valux.test"
att_parts = list(msg.iter_attachments())
assert len(att_parts) == 1
assert att_parts[0].get_filename() == "Report.pdf"
assert att_parts[0].get_content() == sample_pdf

# 2. Verify <= 4.5 MB attachment size enforcement & DOCX media compression.
small_bytes, small_state = email_delivery.prepare_email_attachment("small.docx", b"tiny-docx")
assert small_bytes == b"tiny-docx" and small_state is None

# Build an oversized synthetic DOCX (> 5 MB) filled with high-noise uncompressed-like JPEGs.
buf = BytesIO()
with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("[Content_Types].xml", "<Types></Types>")
    zf.writestr("word/document.xml", "<w:document/>")
    for idx in range(4):
        noise = Image.frombytes("RGB", (1800, 1400), os.urandom(1800 * 1400 * 3))
        img_out = BytesIO()
        noise.save(img_out, format="JPEG", quality=98)
        zf.writestr(f"word/media/photo{idx}.jpg", img_out.getvalue())

oversized_docx = buf.getvalue()
assert len(oversized_docx) > email_delivery.MAX_ATTACHMENT_BYTES, f"Expected >4.5MB fixture, got {len(oversized_docx)}"
compressed_docx, comp_state = email_delivery.prepare_email_attachment("big.docx", oversized_docx)
assert comp_state == "compressed"
assert compressed_docx is not None
assert len(compressed_docx) <= email_delivery.MAX_ATTACHMENT_BYTES
with zipfile.ZipFile(BytesIO(compressed_docx), "r") as check_zip:
    assert "word/document.xml" in check_zip.namelist()
    assert "word/media/photo0.jpg" in check_zip.namelist()

# Non-DOCX oversized attachment (> 4.5 MB) must be omitted cleanly rather than exceeding limit.
omitted_pdf, omitted_state = email_delivery.prepare_email_attachment("huge.pdf", b"x" * (email_delivery.MAX_ATTACHMENT_BYTES + 100))
assert omitted_pdf is None and omitted_state == "exceeds_limit"

# 3. Verify role-based recipient resolution + validate_completion_ready + email resilience.
suffix = uuid.uuid4().hex[:8]
ceo_id = uuid.uuid4()
emp1_id = uuid.uuid4()
emp2_id = uuid.uuid4()
unverified_emp_id = uuid.uuid4()

database = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield database


orig_service_conn = service.connection
service.connection = shared_connection

try:
    database.execute(
        """
        INSERT INTO auth.users
            (id, user_id, display_name, email, email_verified_at, role, status, password_hash, must_change_password)
        VALUES
            (%s, %s, %s, %s, NOW(), 'father', 'active', 'test', FALSE),
            (%s, %s, %s, %s, NOW(), 'employee', 'active', 'test', FALSE),
            (%s, %s, %s, %s, NOW(), 'employee', 'active', 'test', FALSE),
            (%s, %s, %s, %s, NULL, 'employee', 'active', 'test', FALSE)
        """,
        (
            ceo_id, f"ceo-{suffix}", f"CEO {suffix}", f"ceo-{suffix}@valux.test",
            emp1_id, f"emp1-{suffix}", f"Lava {suffix}", f"lava-{suffix}@valux.test",
            emp2_id, f"emp2-{suffix}", f"Sreekanth {suffix}", f"sreekanth-{suffix}@valux.test",
            unverified_emp_id, f"emp3-{suffix}", f"Unverified {suffix}", f"unverified-{suffix}@valux.test",
        ),
    )

    to_list, cc_list = email_delivery.resolve_completion_email_recipients(database)
    assert f"ceo-{suffix}@valux.test" in to_list
    assert f"lava-{suffix}@valux.test" in cc_list
    assert f"sreekanth-{suffix}@valux.test" in cc_list
    assert f"unverified-{suffix}@valux.test" not in cc_list

    today = tenant_today()
    task = service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": f"Branch-{suffix}",
            "customerName": f"Email Cust {suffix}",
            "propertyBrief": f"Plot {suffix}",
            "reportKey": "valuation-general",
            "priority": "Normal",
            "assignee": f"Lava {suffix}",
            "assignedDate": today.isoformat(),
            "dueDate": (today + timedelta(days=3)).isoformat(),
            "initialNote": "Initial assignment.",
            "allowDuplicate": True,
        },
        {"user_id": ceo_id, "display_name": f"CEO {suffix}", "role": "father", "login_id": f"ceo-{suffix}"},
    )
    emp1_session = {"user_id": emp1_id, "display_name": f"Lava {suffix}", "role": "employee", "login_id": f"emp1-{suffix}"}
    emp2_session = {"user_id": emp2_id, "display_name": f"Sreekanth {suffix}", "role": "employee", "login_id": f"emp2-{suffix}"}

    # Blank work note rejected.
    try:
        service.validate_completion_ready(task["id"], "   ", emp1_session)
    except service.WorkflowError as err:
        assert err.code == "work_note_required"
    else:
        raise AssertionError("Expected empty work note to fail preflight validation.")

    # Non-owner employee rejected.
    try:
        service.validate_completion_ready(task["id"], "Ready", emp2_session)
    except service.WorkflowError as err:
        assert err.status == 403
    else:
        raise AssertionError("Expected non-assigned employee to fail preflight validation.")

    # Assigned employee accepted.
    assert service.validate_completion_ready(task["id"], "  Completed inspection  ", emp1_session) == "Completed inspection"

    # Completion email helper delivers attachment & handles SMTP failure gracefully.
    sent_calls: list[dict] = []

    def fake_send_email(recipient, subject, body, *, cc=None, html_body=None, attachments=None):
        sent_calls.append({"to": recipient, "cc": list(cc or []), "subject": subject, "attachments": list(attachments or [])})

    with patch.object(email_delivery, "send_email", side_effect=fake_send_email):
        res_ok = email_delivery.send_completed_report_email(
            task=task,
            work_note="Completed inspection",
            attachment_filename="Report.pdf",
            attachment_bytes=sample_pdf,
            actor={"name": f"Lava {suffix}"},
            database=database,
        )
    assert res_ok["emailSent"] is True
    assert res_ok["attachmentOmitted"] is False
    assert len(sent_calls) == 1
    assert sent_calls[0]["attachments"][0][0] == "Report.pdf"

    with patch.object(email_delivery, "send_email", side_effect=RuntimeError("SMTP unavailable")):
        res_fail = email_delivery.send_completed_report_email(
            task=task,
            work_note="Completed inspection",
            attachment_filename="Report.docx",
            attachment_bytes=b"docx",
            actor={"name": f"Lava {suffix}"},
            database=database,
        )
    assert res_fail["emailSent"] is False
    assert "marked Completed" in res_fail["emailWarning"]

    print("PASS: attachment compression (<= 4.5 MB), dynamic CEO/employee recipients, preflight checks, and SMTP fault tolerance")
finally:
    database.rollback()
    database.close()
    service.connection = orig_service_conn
