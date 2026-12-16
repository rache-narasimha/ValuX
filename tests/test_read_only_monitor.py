"""Regression suite for read-only CEO (Monitor) accounts: read-only exports/downloads stay allowed while mutations stay blocked."""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
import json
import re
import shutil
import uuid
from urllib.parse import urlsplit

from PIL import Image
from docx import Document
import psycopg
from psycopg.rows import dict_row

from backend import server
from backend.app.auth import account as auth_account, mfa as auth_mfa, models as auth_models, security, service as auth_service
from backend.app.auth.config import COOKIE_SECURE, CSRF_COOKIE, DATABASE_URL, SESSION_COOKIE
from backend.app.business_time import tenant_today
from backend.app.reference import service as reference_service
from backend.app.reports import email_delivery, service as report_service
from backend.app.valuation.config import OUTPUT_DIR
from backend.app.valuation.schemas import schema_payload
from backend.app.web import handler as web_handler
from backend.app.whatsapp import contacts as whatsapp_contacts, outbox as whatsapp_outbox
from backend.app.workflow import notifications as workflow_notifications, routes as workflow_routes, service as workflow_service

database = psycopg.connect(DATABASE_URL, row_factory=dict_row)
originals: list[tuple[object, object]] = []
modules_with_connection = (
    auth_account,
    auth_mfa,
    auth_models,
    auth_service,
    email_delivery,
    reference_service,
    report_service,
    whatsapp_contacts,
    whatsapp_outbox,
    workflow_notifications,
    workflow_routes,
    workflow_service,
)


class _RollbackSafeConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    @contextmanager
    def pipeline(self):
        with self._conn.pipeline():
            yield


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield _RollbackSafeConnection(database)


class _Response:
    def __init__(self, status_code: int, headers: list[tuple[bytes, bytes]], content: bytes):
        self.status_code = status_code
        self.headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in headers}
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content)


class _AsgiClient:
    def __init__(self, app):
        self.app = app

    def request(self, method: str, url: str, *, cookies=None, headers=None, json_data=None, content: bytes = b""):
        split = urlsplit(url)
        req_headers = dict(headers or {})
        body = content
        if json_data is not None:
            body = json.dumps(json_data).encode("utf-8")
            req_headers.setdefault("content-type", "application/json")
        if body:
            req_headers.setdefault("content-length", str(len(body)))
        if cookies:
            req_headers["cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers = [(k.lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in req_headers.items()]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": split.path or "/",
            "raw_path": (split.path or "/").encode("latin-1"),
            "query_string": split.query.encode("latin-1"),
            "headers": raw_headers,
            "client": ("127.0.0.1", 0),
            "server": ("localhost", 4173),
        }

        async def _call():
            sent = False
            status_code = 500
            resp_headers: list[tuple[bytes, bytes]] = []
            chunks: list[bytes] = []

            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message):
                nonlocal status_code, resp_headers
                if message["type"] == "http.response.start":
                    status_code = message["status"]
                    resp_headers = list(message.get("headers", []))
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body", b""))

            await self.app(scope, receive, send)
            return _Response(status_code, resp_headers, b"".join(chunks))

        return asyncio.run(_call())

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, *, json=None, content=b"", **kwargs):
        return self.request("POST", url, json_data=json, content=content, **kwargs)

    def delete(self, url: str, **kwargs):
        return self.request("DELETE", url, **kwargs)


def _savepoint(callback):
    database.execute("SAVEPOINT ro_test_sp")
    try:
        return callback()
    finally:
        database.execute("ROLLBACK TO SAVEPOINT ro_test_sp")
        database.execute("RELEASE SAVEPOINT ro_test_sp")


def _png_data_url(color="#2e6b4f") -> str:
    image = Image.new("RGB", (48, 36), color)
    out = BytesIO()
    image.save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def _minimal_general_values(institution_name: str, branch: str) -> dict[str, str]:
    schema = schema_payload()
    values: dict[str, str] = {}
    for field in [*schema["setup_fields"], *schema["fields"]]:
        if not field.get("required") or field.get("calculated") or field.get("source") or field.get("conditional") == "property.has_building":
            continue
        options = field.get("options") or []
        values[field["id"]] = options[0] if options else "Monitor Check"
    values.update({
        "institution.type": "Bank",
        "bank.name": institution_name,
        "bank.branch": branch,
        "property.category": "residential_plot",
        "report.valuation_date": tenant_today().isoformat(),
        "land.extent_value": "1200",
        "land.adopted_rate_value": "2500",
        "documents.1.type": "Sale Deed",
        "documents.1.details": "Document No. 1",
    })
    return values


for module in modules_with_connection:
    originals.append((module, module.connection))
    module.connection = shared_connection

created_files = []
try:
    suffix = uuid.uuid4().hex[:8]
    ceo_login = f"ro-ceo-{suffix}"
    mon_login = f"ro-mon-{suffix}"
    emp_login = f"ro-emp-{suffix}"

    # 1. Provisioning validation: --read-only requires CEO role ('father').
    try:
        auth_service.provision_user(
            f"bad-{suffix}", "Bad Monitor", "employee", "TmpPass!123456", read_only=True
        )
    except auth_service.AuthError as error:
        assert "CEO" in str(error) or "father" in str(error), str(error)
    else:
        raise AssertionError("Employee accounts must not allow read_only=True")

    ceo_pub = auth_service.provision_user(
        ceo_login, f"CEO {suffix}", "father", "TmpPass!123456", email=f"{ceo_login}@valux.test"
    )
    mon_pub = auth_service.provision_user(
        mon_login, f"Monitor {suffix}", "father", "TmpPass!123456", email=f"{mon_login}@valux.test", read_only=True
    )
    emp_pub = auth_service.provision_user(
        emp_login, f"Employee {suffix}", "employee", "TmpPass!123456", email=f"{emp_login}@valux.test"
    )
    assert mon_pub["readOnly"] is True
    assert mon_pub["role"] == "father"
    assert mon_pub["roleLabel"] == "Monitor"
    assert ceo_pub["readOnly"] is False and ceo_pub["roleLabel"] == "CEO"

    # Activate all three test accounts and verify emails (leaving WhatsApp satisfied too).
    for login, email in ((ceo_login, f"{ceo_login}@valux.test"), (mon_login, f"{mon_login}@valux.test"), (emp_login, f"{emp_login}@valux.test")):
        database.execute(
            """
            UPDATE auth.users
               SET status = 'active',
                   must_change_password = FALSE,
                   email = %s,
                   email_verified_at = NOW(),
                   updated_at = NOW()
             WHERE user_id = %s
            """,
            (email, login),
        )
        row = database.execute("SELECT id FROM auth.users WHERE user_id = %s", (login,)).fetchone()
        database.execute(
            """
            INSERT INTO app.whatsapp_contacts (user_id, phone_key, phone_encrypted, revision, verified_at, opted_in_at)
            VALUES (%s, %s, 'enc', %s, NOW(), NOW())
            ON CONFLICT (user_id) DO NOTHING
            """,
            (row["id"], f"key-{login}", uuid.uuid4()),
        )

    ceo_token = auth_service.create_session(uuid.UUID(ceo_pub["id"]), "full", None, "127.0.0.1", "monitor-test")
    mon_token = auth_service.create_session(uuid.UUID(mon_pub["id"]), "full", None, "127.0.0.1", "monitor-test")
    ceo_session = auth_service.session_for_token(ceo_token, refresh=False)
    mon_session = auth_service.session_for_token(mon_token, refresh=False)
    assert mon_session is not None and mon_session["read_only"] is True
    assert ceo_session is not None and ceo_session["read_only"] is False

    # 2. Monitor excluded from assignee picker and automated email recipients.
    employee_ids = {item["id"] for item in workflow_service.employees()}
    assert ceo_login in employee_ids
    assert emp_login in employee_ids
    assert mon_login not in employee_ids, "Monitor account must not appear in assignee list"

    to_emails, cc_emails = email_delivery.resolve_completion_email_recipients(database)
    assert f"{ceo_login}@valux.test" in to_emails
    assert f"{emp_login}@valux.test" in cc_emails
    assert f"{mon_login}@valux.test" not in to_emails
    assert f"{mon_login}@valux.test" not in cc_emails

    # 3. Prepare real task, draft, preview PDF, and retained artifact as normal CEO.
    today = tenant_today()
    active_task = workflow_service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": f"MonitorQA-{suffix}",
            "customerName": f"Monitor Customer {suffix}",
            "propertyBrief": f"Plot {suffix}",
            "reportKey": "valuation-general",
            "priority": "Normal",
            "assignee": f"Employee {suffix}",
            "assignedDate": today.isoformat(),
            "dueDate": (today + timedelta(days=3)).isoformat(),
            "initialNote": "Seed active task for monitor tests.",
        },
        ceo_session,
    )
    task_code = active_task["id"]
    task_uuid = database.execute("SELECT id FROM app.tasks WHERE task_code = %s", (task_code,)).fetchone()["id"]
    img_url = _png_data_url()
    map_url = _png_data_url("#5c496e")
    draft_values = _minimal_general_values(active_task["institutionName"], active_task["branch"])
    saved = report_service.save_draft(
        task_code,
        {
            "reportKey": "valuation-general",
            "schemaVersion": "1",
            "revision": 0,
            "payload": {
                "values": draft_values,
                "photos": [{"name": "site.png", "data": img_url, "title": "Front View"}],
                "map": {"name": "map.png", "data": map_url},
                "floorCount": 1,
                "documentCount": 1,
                "preparationMethod": "online",
            },
        },
        ceo_session,
    )
    sample_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    preview_art = report_service.register_artifact(
        task_code,
        ceo_session,
        content=sample_pdf,
        filename=f"{task_code}_preview.pdf",
        artifact_type="preview_pdf",
        source="generated",
        payload=saved["payload"],
        current=False,
        preview_token="12345",
        preview_input=report_service.preview_input_fingerprint(task_code, ceo_session),
    )
    issued_doc = Document()
    issued_doc.add_paragraph("Issued valuation with a site photograph and map")
    for image_url in (img_url, map_url):
        issued_doc.add_picture(BytesIO(base64.b64decode(image_url.split(",", 1)[1])))
    issued_content = BytesIO()
    issued_doc.save(issued_content)
    docx_art = report_service.register_artifact(
        task_code,
        ceo_session,
        content=issued_content.getvalue(),
        filename=f"{task_code}.docx",
        artifact_type="valuation_docx",
        source="generated",
        payload=saved["payload"],
    )

    # Assigning/creating a task assigned to Monitor fails even if forced via API payload.
    def _assign_to_monitor():
        workflow_service.assign(
            task_code,
            {"assignee": mon_login, "note": "Should fail", "version": docx_art["task"]["version"]},
            ceo_session,
        )

    _savepoint_err = None
    try:
        _savepoint(_assign_to_monitor)
    except workflow_service.WorkflowError as exc:
        _savepoint_err = exc
    assert _savepoint_err is not None, "Must not allow assigning tasks to Monitor account"

    # 4. Backend domain mutations blocked with 403 forbidden for Monitor.
    def expect_forbidden(fn, exc_type):
        try:
            _savepoint(fn)
        except exc_type as error:
            assert error.status == 403 and error.code == "forbidden", (error.status, error.code, str(error))
        else:
            raise AssertionError(f"Expected {exc_type.__name__}(403, forbidden)")

    v = docx_art["task"]["version"]
    expect_forbidden(lambda: workflow_service.create_task(
        {"institutionCode": "CANARA", "branch": "B", "customerName": "C", "propertyBrief": "P",
         "reportKey": "valuation-general", "priority": "Normal", "assignee": emp_login,
         "assignedDate": today.isoformat(), "dueDate": today.isoformat()}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.add_note(task_code, {"note": "x", "version": v}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.assign(task_code, {"assignee": emp_login, "note": "x", "version": v}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.put_on_hold(task_code, {"reason": "Client Request", "note": "x", "version": v}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.update_payment(task_code, {"estimated": 1000, "agreed": 1000, "received": 0, "version": v}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.cancel(task_code, {"reason": "Custom", "note": "x", "version": v}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.record_template_download(task_code, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: workflow_service.validate_completion_ready(task_code, "note", mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: reference_service.upsert({"code": "MONQA", "name": "No", "type": "Bank", "color": "#111111"}, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: reference_service.set_active("CANARA", False, mon_session), workflow_service.WorkflowError)
    expect_forbidden(lambda: reference_service.reset(mon_session), workflow_service.WorkflowError)
    assert any(item["code"] == "CANARA" for item in reference_service.list_institutions(True))
    expect_forbidden(lambda: report_service.save_draft(task_code, {"reportKey": "valuation-general", "schemaVersion": "1", "revision": 1, "payload": saved["payload"]}, mon_session), report_service.ReportDataError)
    expect_forbidden(lambda: report_service.delete_draft(task_code, mon_session), report_service.ReportDataError)
    expect_forbidden(lambda: report_service.remove_latest_artifact(task_code, mon_session), report_service.ReportDataError)

    mon_draft = report_service.get_draft(task_code, mon_session)
    assert mon_draft is not None and mon_draft["readOnly"] is True

    # 5. Live HTTP verification through ASGI FastAPI app.
    client = _AsgiClient(server.app)
    csrf = "M" * 44
    mon_cookies = {SESSION_COOKIE: mon_token, CSRF_COOKIE: csrf}
    csrf_headers = {"X-CSRF-Token": csrf}

    # Dismissal is per account, durable, date-based, and requires session + CSRF.
    prompt_endpoint = "/api/payment-prompt/dismiss"
    ceo_cookies = {SESSION_COOKIE: ceo_token, CSRF_COOKIE: csrf}
    assert client.post(prompt_endpoint, json={}).status_code == 401
    assert client.post(prompt_endpoint, cookies=ceo_cookies, json={}).status_code == 403
    assert client.post(prompt_endpoint, cookies=mon_cookies, headers=csrf_headers, json={}).status_code == 403
    assert '"paymentPromptDismissedToday":false' in client.get("/", cookies=ceo_cookies).text
    for _ in range(2):
        assert client.post(prompt_endpoint, cookies=ceo_cookies, headers=csrf_headers, json={}).status_code == 200
    assert auth_service.session_for_token(ceo_token)["payment_prompt_dismissed_date"] == tenant_today()
    assert auth_service.session_for_token(mon_token)["payment_prompt_dismissed_date"] is None
    assert '"paymentPromptDismissedToday":true' in client.get("/", cookies=ceo_cookies).text
    assert '"paymentPromptDismissedToday":false' in client.get("/", cookies=mon_cookies).text
    database.execute(
        "UPDATE auth.users SET payment_prompt_dismissed_date = %s WHERE user_id = %s",
        (tenant_today() - timedelta(days=1), ceo_login),
    )
    assert '"paymentPromptDismissedToday":false' in client.get("/", cookies=ceo_cookies).text

    # Read pages & APIs allowed
    assert client.get("/", cookies=mon_cookies).status_code == 200
    assert client.get("/tasks", cookies=mon_cookies).status_code == 200
    assert client.get(f"/tasks/detail?id={task_code}", cookies=mon_cookies).status_code == 200
    assert client.get("/settings/institutions", cookies=mon_cookies).status_code == 200
    me = client.get("/api/auth/me", cookies=mon_cookies)
    assert me.status_code == 200
    assert me.json()["user"]["readOnly"] is True and me.json()["user"]["roleLabel"] == "Monitor"
    assert client.get("/api/tasks", cookies=mon_cookies).status_code == 200
    assert client.get("/api/institutions?includeInactive=true", cookies=mon_cookies).status_code == 200
    emp_res = client.get("/api/employees", cookies=mon_cookies)
    assert emp_res.status_code == 200
    assert all(e["id"] != mon_login for e in emp_res.json()["employees"])

    # Direct /tasks/new blocked/redirected
    new_page = client.get("/tasks/new", cookies=mon_cookies)
    assert new_page.status_code == 303 and "access-denied" in new_page.headers["location"]

    # Notifications read allowed for own monitor notifications
    notif_res = client.post("/api/notifications/read", cookies=mon_cookies, headers=csrf_headers, json={"all": True})
    assert notif_res.status_code == 200

    # Read-only downloads and Excel workbook exports are allowed (zero DB/storage mutations).
    allowed_gets = [
        "/templates/general-master.docx",
        "/templates/agricultural-master.docx",
        "/templates/kvb-valuation.xlsx",
        f"/api/tasks/{task_code}/artifacts/{docx_art['artifactId']}/download",
        f"/api/tasks/{task_code}/artifacts/{preview_art['artifactId']}/download?download=1",
    ]
    for path in allowed_gets:
        r = client.get(path, cookies=mon_cookies)
        assert r.status_code == 200, (path, r.status_code, r.text)
    export_res = client.post(
        "/api/exports/workbook",
        cookies=mon_cookies,
        headers=csrf_headers,
        json={
            "title": "ValuX assignments",
            "fileName": "ValuX_Monitor_Test.xlsx",
            "sheetName": "Assignments",
            "columns": [{"key": "taskId", "label": "Task ID"}],
            "rows": [{"taskId": task_code}],
        },
    )
    assert export_res.status_code == 200 and export_res.content.startswith(b"PK"), (export_res.status_code, export_res.text)

    # Task-linked template downloads that record DB state remain blocked (403).
    for path in (
        f"/templates/general-master.docx?task={task_code}",
        f"/templates/agricultural-master.docx?task={task_code}",
    ):
        r = client.get(path, cookies=mon_cookies)
        assert r.status_code == 403, (path, r.status_code, r.text)

    # Inline preview_pdf without ?download=1 succeeds with Content-Disposition: inline
    inline_pdf = client.get(
        f"/api/tasks/{task_code}/artifacts/{preview_art['artifactId']}/download",
        cookies=mon_cookies,
    )
    assert inline_pdf.status_code == 200
    assert inline_pdf.headers.get("content-disposition", "").startswith("inline")
    assert inline_pdf.content == sample_pdf

    # Also verify draft files remain readable so preview images can be viewed/hydrated
    draft_file_id = mon_draft["payload"]["photos"][0]["storedFileId"]
    df_res = client.get(f"/api/tasks/{task_code}/draft-files/{draft_file_id}", cookies=mon_cookies)
    assert df_res.status_code == 200

    blocked_posts = [
        ("/api/progress/template", {"taskCode": task_code, "requestedReportType": "progress"}),
        ("/api/generate", {"taskCode": task_code, "values": draft_values, "photos": mon_draft["payload"]["photos"], "map": mon_draft["payload"]["map"]}),
        ("/api/agricultural/generate", {"taskCode": task_code, "values": draft_values, "photos": mon_draft["payload"]["photos"], "map": mon_draft["payload"]["map"]}),
        ("/api/estimation/workbook", {"state": {"details": {}}, "mode": "completed"}),
        ("/api/progress/generate", {"taskCode": task_code, "requestedReportType": "progress"}),
        ("/api/estimation/upload", {"fileName": "test.xlsx", "content": ""}),
        ("/api/estimation/upload/analyze", {"fileName": "test.xlsx", "content": ""}),
        ("/api/valuation/kvb/upload", b""),
        ("/api/valuation/karnataka/upload", b""),
        ("/api/valuation/retrospective/upload", b""),
        ("/api/progress/retrospective/upload", b""),
        ("/api/tasks", {"reportKey": "valuation-general"}),
        (f"/api/tasks/{task_code}/notes", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/assign", {"assignee": emp_login, "note": "x", "version": v}),
        (f"/api/tasks/{task_code}/hold", {"reason": "Client Request", "note": "x", "version": v}),
        (f"/api/tasks/{task_code}/resume", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/complete", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/payment", {"estimated": 1000, "agreed": 1000, "received": 0, "version": v}),
        (f"/api/tasks/{task_code}/close", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/cancel", {"reason": "Custom", "note": "x", "version": v}),
        (f"/api/tasks/{task_code}/reopen", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/reopen-request", {"note": "x", "version": v}),
        (f"/api/tasks/{task_code}/draft", {"reportKey": "valuation-general", "schemaVersion": "1", "revision": 1, "payload": saved["payload"]}),
        ("/api/institutions", {"code": "MONQA", "name": "Test", "type": "Bank", "color": "#123456"}),
        (f"/api/institutions/CANARA/activation", {"active": False}),
        ("/api/institutions/reset", {}),
    ]
    for path, body in blocked_posts:
        if isinstance(body, bytes):
            r = client.post(path, cookies=mon_cookies, headers=csrf_headers, content=body)
        else:
            r = client.post(path, cookies=mon_cookies, headers=csrf_headers, json=body)
        assert r.status_code == 403, (path, r.status_code, r.text)

    assert client.delete("/api/valuation/kvb/upload", cookies=mon_cookies, headers=csrf_headers).status_code == 403
    assert client.delete("/api/valuation/karnataka/upload", cookies=mon_cookies, headers=csrf_headers).status_code == 403
    assert client.delete(f"/api/tasks/{task_code}/draft", cookies=mon_cookies, headers=csrf_headers).status_code == 403

    # Live preview works for Monitor WITHOUT creating DB artifacts or revisions!
    before_artifacts = database.execute("SELECT COUNT(*) AS c FROM app.task_artifacts WHERE task_id = (SELECT id FROM app.tasks WHERE task_code = %s)", (task_code,)).fetchone()["c"]
    before_revisions = database.execute("SELECT COUNT(*) AS c FROM app.report_revisions WHERE task_id = (SELECT id FROM app.tasks WHERE task_code = %s)", (task_code,)).fetchone()["c"]
    preview_res = client.post(
        "/api/preview",
        cookies=mon_cookies,
        headers=csrf_headers,
        json={
            "taskCode": task_code,
            "values": draft_values,
            "photos": mon_draft["payload"]["photos"],
            "map": mon_draft["payload"]["map"],
            "floorCount": 1,
            "documentCount": 1,
        },
    )
    assert preview_res.status_code == 200, preview_res.text
    preview_url = preview_res.json()["preview"]
    assert preview_url.startswith(f"/previews/practice-report-{mon_pub['id']}-"), preview_url
    pdf_name = preview_url.split("?", 1)[0].rsplit("/", 1)[-1]
    created_files.append(OUTPUT_DIR / pdf_name)
    fetched_preview = client.get(preview_url, cookies=mon_cookies)
    assert fetched_preview.status_code == 200
    assert fetched_preview.content.startswith(b"%PDF-")
    after_artifacts = database.execute("SELECT COUNT(*) AS c FROM app.task_artifacts WHERE task_id = (SELECT id FROM app.tasks WHERE task_code = %s)", (task_code,)).fetchone()["c"]
    after_revisions = database.execute("SELECT COUNT(*) AS c FROM app.report_revisions WHERE task_id = (SELECT id FROM app.tasks WHERE task_code = %s)", (task_code,)).fetchone()["c"]
    assert before_artifacts == after_artifacts and before_revisions == after_revisions

    retained_url = f"/api/tasks/{task_code}/retained-preview"
    assert client.get(retained_url, cookies=mon_cookies).status_code == 409
    # The completed report stays viewable even after its separate draft media has been removed.
    active_task = workflow_service.get_task(task_code)
    active_task = workflow_service.assign(task_code, {
        "version": active_task["version"], "assignee": ceo_login, "note": "Transfer for issued preview test.",
    }, ceo_session)
    active_task = workflow_service.complete(task_code, {"version": active_task["version"], "note": "Issued."}, ceo_session)
    emp_token = auth_service.create_session(uuid.UUID(emp_pub["id"]), "full", None, "127.0.0.1", "monitor-test")
    emp_cookies = {SESSION_COOKIE: emp_token, CSRF_COOKIE: csrf}
    retained_draft = client.get(f"/api/tasks/{task_code}/draft", cookies=emp_cookies).json()["draft"]
    assert retained_draft["readOnly"] and not retained_draft["payload"]["photos"] and not retained_draft["payload"]["map"]
    assert client.get(retained_url).status_code == 401
    assert client.get(retained_url + "?download=1", cookies=mon_cookies).status_code == 200
    for cookies in (emp_cookies, ceo_cookies, mon_cookies):
        issued_preview = client.get(retained_url, cookies=cookies)
        assert issued_preview.status_code == 200, issued_preview.text
        assert issued_preview.headers["content-type"] == "application/pdf"
        assert issued_preview.headers["content-disposition"].startswith("inline")
        assert issued_preview.headers["cache-control"] == "private, no-store"
        assert len(re.findall(rb"/Subtype\s*/Image", issued_preview.content)) >= 2
    active_task = workflow_service.update_payment(task_code, {
        "version": active_task["version"], "agreed": 1000, "received": 1000,
    }, ceo_session)
    closed = workflow_service.close(task_code, {"version": active_task["version"]}, ceo_session)
    assert closed["status"] == "Closed"
    assert client.get(retained_url, cookies=mon_cookies).status_code == 200
    assert database.execute("SELECT count(*) AS c FROM app.task_artifacts WHERE task_id = %s", (task_uuid,)).fetchone()["c"] == after_artifacts
    assert database.execute("SELECT count(*) AS c FROM app.report_revisions WHERE task_id = %s", (task_uuid,)).fetchone()["c"] == after_revisions

    print("PASS: read-only Monitor account allows read-only exports/downloads and blocks all mutations")
finally:
    for path in created_files:
        path.unlink(missing_ok=True)
    if "task_uuid" in locals():
        shutil.rmtree(report_service.STORAGE_ROOT / str(task_uuid), ignore_errors=True)
    for module, original in originals:
        module.connection = original
    database.rollback()
    database.close()
