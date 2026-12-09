"""HTTP routing, static-file delivery, previews, and report downloads."""

import json
import base64
import hashlib
import logging
import mimetypes
import os
import re
import shutil
import secrets
import subprocess
import time
from datetime import date
from functools import lru_cache
from http import HTTPStatus
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from anyio import from_thread
from fastapi import Request, Response
from openpyxl.utils.exceptions import InvalidFileException

from ..auth import routes as auth_routes
from ..auth.config import COOKIE_SECURE
from ..auth.service import AuthError
from ..estimation import generate_estimation_workbook
from ..estimation.generator import online_estimation_summary
from ..estimation.summary import WorkbookTotalsMismatch, verify_generated_estimation
from ..exports import generate_table_export
from ..progress import generate_progress_report
from ..valuation.media import require_online_media
from ..progress.generator import generate_progress_template
from ..reports import email_delivery as report_email_delivery
from ..reports import routes as report_routes
from ..reports import service as report_service
from ..reports.workbook_uploads import extract_uploaded_estimation_summary, inspect_uploaded_workbook, validate_uploaded_workbook
from ..valuation.config import AGRICULTURAL_TEMPLATE, ASSETS_DIR, OUTPUT_DIR, PAGES_DIR, SOFFICE, TEMPLATE
from ..valuation.kvb_template import generate_kvb_template
from ..valuation.reports import generate_agricultural_docx, generate_docx, generate_offline_template
from ..valuation.schemas import agricultural_schema_payload, schema_payload, validate_report_values
from ..workflow import routes as workflow_routes
from ..workflow import service as workflow_service
from ..whatsapp import outbox as whatsapp_outbox, webhook as whatsapp_webhook
from . import website_enquiries
from .browser_security import response_headers, trusted_inline_script


XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ASSET_RELEASE = os.environ.get("K_REVISION", "")
ASSET_RELEASE_PREFIX = "/assets/_release/"
LOGGER = logging.getLogger(__name__)
PRIVACY_PAGE = PAGES_DIR / "privacy.html"


def valuation_schema_script(kind: str) -> bytes:
    schema = schema_payload() if kind == "general" else agricultural_schema_payload()
    safe_json = json.dumps(schema, separators=(",", ":")).replace("<", "\\u003c")
    return f"<script>window.__VALUX_VALUATION_SCHEMA__={safe_json};</script>".encode("utf-8")


if ASSET_RELEASE:
    valuation_schema_script = lru_cache(maxsize=2)(valuation_schema_script)


def versioned_page_assets(content: bytes) -> bytes:
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", ASSET_RELEASE):
        return content
    base = f"{ASSET_RELEASE_PREFIX}{ASSET_RELEASE}/".encode("ascii")
    return re.sub(rb'''(\b(?:src|href)=["'])/assets/''', lambda match: match[1] + base, content)


def report_content_type(file_path):
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".xlsx":
        return XLSX_CONTENT_TYPE
    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def convert_document_bytes_to_pdf(source_path: Path, *, timeout: int = 90) -> bytes:
    """Convert a DOCX or XLSX file to PDF bytes using an isolated LibreOffice profile."""
    with TemporaryDirectory(prefix="valux-soffice-") as temporary:
        root = Path(temporary)
        subprocess.run(
            [
                str(SOFFICE),
                f"-env:UserInstallation={(root / 'profile').as_uri()}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(root),
                str(source_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        converted = root / f"{source_path.stem}.pdf"
        if not converted.is_file():
            raise RuntimeError("PDF conversion did not produce an output file")
        return converted.read_bytes()


def convert_document_to_pdf(source_path: Path, pdf_path: Path, *, timeout: int = 90) -> None:
    """Convert a DOCX or XLSX file to PDF at pdf_path using an isolated LibreOffice profile."""
    pdf_path.write_bytes(convert_document_bytes_to_pdf(source_path, timeout=timeout))


def safe_xlsx_name(value):
    name = Path(unquote(str(value or "completed-estimation.xlsx"))).name
    name = re.sub(r"[^a-z0-9._ -]+", "_", name, flags=re.IGNORECASE)
    return name if name.lower().endswith(".xlsx") else "completed-estimation.xlsx"


def safe_upload_name(value, allowed_suffixes, fallback):
    name = Path(unquote(str(value or fallback))).name
    name = re.sub(r"[^a-z0-9._ -]+", "_", name, flags=re.IGNORECASE).strip(" .")
    return name if Path(name).suffix.lower() in allowed_suffixes else fallback


def practice_report_accessible(name, user_id):
    # Older temporary uploads have no trustworthy owner metadata. Their links
    # expire rather than assigning another user's attachment to the requester.
    if name.startswith(("estimation-upload-", "kvb-valuation-upload-", "karnataka-valuation-upload-")):
        return False
    return not name.startswith("practice-report-") or name.startswith(f"practice-report-{user_id}-")


def _require_writable_session(session, message="Read-only monitor accounts cannot perform this action."):
    if session.get("read_only"):
        raise AuthError(message, 403, "forbidden")


def _require_complete_and_email_preflight(task_code, payload, session, *, practice_error: str):
    complete_and_email = bool(payload.get("completeAndEmail"))
    work_note = str(payload.get("workNote") or "")
    if not complete_and_email:
        return False, ""
    if not task_code:
        raise ValueError(practice_error)
    return True, workflow_service.validate_completion_ready(task_code, work_note, session)


def _complete_and_email_report(task_code, session, work_note: str, registered_artifact, attachment_filename: str, attachment_bytes: bytes):
    completed_task = workflow_service.complete(
        task_code,
        {"note": work_note, "version": registered_artifact["task"]["version"]},
        session,
    )
    email_result = report_email_delivery.send_completed_report_email(
        task=completed_task,
        work_note=work_note,
        attachment_filename=attachment_filename,
        attachment_bytes=attachment_bytes,
        actor=session,
    )
    return {
        "ok": True,
        "download": registered_artifact["download"],
        "filename": attachment_filename,
        "registered": True,
        "completed": True,
        "task": completed_task,
        **email_result,
    }


def estimation_summary(state, extracted=None):
    """Combine validated workbook costs with the task-linked form identity."""
    state = state if isinstance(state, dict) else {}
    details = state.get("details") if isinstance(state.get("details"), dict) else {}
    extracted = extracted if isinstance(extracted, dict) else {}
    components = extracted.get("components") or []
    return {
        "version": 1,
        "propertyType": str(state.get("propertyType") or "property"),
        "propertyTypeLabel": str(state.get("propertyType") or "property"),
        "construction": str(state.get("construction") or ""),
        "subtype": str(state.get("subtype") or ""),
        "estimateDate": str(details.get("estimateDate") or ""),
        "identityVersion": 2 if details.get("identityVersion") == 2 or "workAddress" in details else 1,
        "applicantName": str(details.get("applicantName") or ""),
        "applicantAddress": str(details.get("applicantAddress") or ""),
        "workAddress": str(details.get("workAddress") or ""),
        "projectLocation": str(details.get("workAddress") if "workAddress" in details else details.get("projectLocation") or ""),
        "workDescription": str(details.get("workDescription") or ""),
        "components": components,
        "totalEstimatedCost": extracted.get("totalEstimatedCost", sum(float(item.get("estimatedCost") or 0) for item in components)),
    }


def task_code_from(handler, payload=None):
    task_code = str((payload or {}).get("taskCode") or handler.headers.get("X-Task-Code") or "").strip()
    if task_code and handler.headers.get("X-Practice-Mode") == "1":
        raise ValueError("Practice requests cannot update an assignment.")
    return task_code


def validate_online_estimation(state):
    details = state.get("details")
    if not isinstance(details, dict) or details.get("workMode") != "online":
        raise ValueError("Select Fill online before preparing a completed estimate.")
    fields = {"estimateDate": "Date of Estimation", "place": "Place", "applicantName": "Name of the Applicant",
              "workAddress": "Address of the Work", "workDescription": "Name of the Work"}
    for key, label in fields.items():
        if not isinstance(details.get(key), str) or not details[key].strip():
            raise ValueError(f"Enter {label} before preparing the estimate.")
    try:
        date.fromisoformat(details["estimateDate"])
    except ValueError:
        raise ValueError("Enter a valid Date of Estimation.") from None
    if state.get("propertyType") not in {"residential", "commercial", "industrial"} or not all(
        isinstance(state.get(key), str) and state[key].strip() for key in ("construction", "subtype")
    ):
        raise ValueError("Complete the property configuration before preparing the estimate.")
    if not isinstance(state.get("components"), list) or not state["components"]:
        raise ValueError("Add at least one property component.")
    for component in state["components"]:
        if not isinstance(component, dict) or not isinstance(component.get("sheets", []), list):
            raise ValueError("Review the estimation component configuration.")
        if any(not isinstance(sheet, dict) for sheet in component.get("sheets", [])):
            raise ValueError("Review the estimation floor configuration.")


class Handler:
    """Adapt the existing ValuX routes to one FastAPI request and response."""

    def __init__(self, request: Request):
        self.request = request
        self.headers = request.headers
        self.client_address = request.client or ("", 0)
        scope = request.scope
        raw_path = scope.get("raw_path")
        path = raw_path.decode("latin-1") if raw_path is not None else quote(scope["path"])
        if path.startswith("//"):
            path = "/" + path.lstrip("/")
        query = scope["query_string"].decode("latin-1")
        self.path = f"{path}?{query}" if query else path
        self.response: Response | None = None
        self._browser_nonce: str | None = None

    def dispatch(self) -> Response:
        routes = {"GET": self.do_GET, "HEAD": self.do_HEAD, "POST": self.do_POST, "DELETE": self.do_DELETE}
        routes[self.request.method]()
        if self.response is None:
            raise RuntimeError("A ValuX route returned without a response")
        return self.response

    def read_body(self, size: int) -> bytes:
        # Callers check their own size and session requirements before reading.
        # Return to the event loop only to receive bytes from the ASGI server.
        return from_thread.run(self._read_body, size) if size > 0 else b""

    async def _read_body(self, size: int) -> bytes:
        body = BytesIO()
        async for chunk in self.request.stream():
            if body.tell() + len(chunk) > size:
                raise ValueError("Invalid request length.")
            body.write(chunk)
        if body.tell() != size:
            raise ValueError("Invalid request length.")
        return body.getvalue()

    def _response_nonce(self):
        if self._browser_nonce is None:
            self._browser_nonce = secrets.token_urlsafe(24)
        return self._browser_nonce

    def _send(self, status, body=b"", headers=()):
        response = Response(body, status_code=status)
        # Keep repeated fields, particularly session and CSRF Set-Cookie values.
        security_headers = response_headers(self._response_nonce(), secure_transport=COOKIE_SECURE)
        for name, value in [("Server", "ValuX"), *headers, *security_headers]:
            if name.lower() == "content-length":
                response.headers[name] = value
            else:
                response.headers.append(name, value)
        self.response = response
        return response

    def send_json(self, payload, status=200, headers=None):
        data = json.dumps(payload).encode("utf-8")
        self._send(status, data, [
            ("Content-Type", "application/json"), ("Cache-Control", "no-store"), *(headers or ()),
        ])

    def send_file(self, file_path, cache="no-store", data=None, headers=None):
        content = file_path.read_bytes() if data is None else data
        self._send(200, content, [
            ("Content-Type", mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"),
            ("Cache-Control", cache), *(headers or ()),
        ])

    def send_redirect(self, location, status=303):
        self._send(status, headers=[("Location", location), ("Cache-Control", "no-store")])

    def send_error(self, status) -> Response:
        description = HTTPStatus(status)
        body = (
            '<!DOCTYPE HTML>\n<html lang="en">\n'
            '    <head>\n        <meta charset="utf-8">\n'
            '        <title>Error response</title>\n    </head>\n    <body>\n'
            f'        <h1>Error response</h1>\n        <p>Error code: {status}</p>\n'
            f'        <p>Message: {description.phrase}.</p>\n'
            f'        <p>Error code explanation: {status} - {description.description}.</p>\n'
            '    </body>\n</html>\n'
        ).encode("utf-8")
        return self._send(
            status, b"" if self.request.method == "HEAD" else body,
            [("Content-Type", "text/html;charset=utf-8"), ("Content-Length", str(len(body)))],
        )

    def log_error(self, message, *args):
        LOGGER.error(message, *args)

    def send_internal_error(self, error, message):
        """Log operational details server-side without exposing them to the browser."""
        self.log_error("%s: %s", message, type(error).__name__)
        self.send_json({"ok": False, "error": message}, 500)

    def do_HEAD(self):
        """Support availability checks for the privacy policy and retained files."""
        path = urlparse(self.path).path
        if path == "/privacy":
            self.send_file(PRIVACY_PAGE, data=b"", headers=[
                ("Content-Length", str(PRIVACY_PAGE.stat().st_size)),
            ])
            return
        if not path.startswith("/downloads/"):
            self.send_error(404)
            return
        try:
            session = auth_routes.require_full_session(self)
        except AuthError:
            self.send_error(401)
            return
        file_path = OUTPUT_DIR / Path(unquote(path)).name
        if not practice_report_accessible(file_path.name, session["user_id"]):
            self.send_error(404)
            return
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return
        self._send(200, headers=[
            ("Content-Type", report_content_type(file_path)),
            ("Content-Length", str(file_path.stat().st_size)),
        ])

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path in {"/privacy", "/privacy/"}:
                self.send_file(PRIVACY_PAGE)
                return
            if path == whatsapp_webhook.PATH:
                whatsapp_webhook.verify_callback(self)
                return
            if re.fullmatch(r"/google[0-9a-f]{16}\.html", path):
                proof = PAGES_DIR / path[1:]
                if proof.is_file():
                    self.send_file(proof)
                    return
            if auth_routes.handle_get(self, path):
                return
            if path.startswith("/assets/"):
                assets_root = ASSETS_DIR.resolve()
                relative_path = path.removeprefix("/assets/")
                release = ""
                if path.startswith(ASSET_RELEASE_PREFIX):
                    release, _, relative_path = path.removeprefix(ASSET_RELEASE_PREFIX).partition("/")
                file_path = (assets_root / relative_path).resolve()
                if not file_path.is_relative_to(assets_root) or not file_path.is_file():
                    self.send_error(404)
                    return
                if release and release != ASSET_RELEASE:
                    # Never store a response for one release under another release's URL.
                    self.send_redirect("/assets/" + quote(file_path.relative_to(assets_root).as_posix()), status=302)
                    return
                cache = "public, max-age=31536000, immutable" if release else "no-store"
                self.send_file(file_path, cache=cache)
                return

            if report_routes.handle_get(self, path):
                return
            if workflow_routes.handle_get(self, path):
                return

            session = auth_routes.require_full_session(
                self, role="father" if path.startswith("/settings/") else None
            )
            if path.startswith("/alerts/assignment/"):
                reference = path.removeprefix("/alerts/assignment/")
                task = whatsapp_outbox.task_reference(reference, session["user_id"])
                if task:
                    self.send_redirect(f"/tasks/detail?id={quote(task, safe='')}")
                else:
                    self.send_error(404)
                return
            if path == "/api/schema":
                self.send_json(schema_payload())
                return
            if path == "/api/agricultural/schema":
                self.send_json(agricultural_schema_payload())
                return
            if path.startswith("/downloads/"):
                _require_writable_session(session, "Read-only monitor accounts can preview only and cannot download files.")
                file_path = OUTPUT_DIR / Path(unquote(path)).name
                if not practice_report_accessible(file_path.name, session["user_id"]):
                    self.send_error(404)
                    return
                if not file_path.exists():
                    self.send_error(404)
                    return
                data = file_path.read_bytes()
                self._send(200, data, [
                    ("Content-Type", report_content_type(file_path)),
                    ("Content-Disposition", f'attachment; filename="{file_path.name}"'),
                ])
                return
            if path.startswith("/previews/"):
                file_path = OUTPUT_DIR / Path(unquote(path)).name
                if not practice_report_accessible(file_path.name, session["user_id"]) or not file_path.exists() or file_path.suffix.lower() != ".pdf":
                    self.send_error(404)
                    return
                self.send_file(
                    file_path,
                    headers=[("Content-Disposition", f'inline; filename="{file_path.name}"')],
                )
                return
            if path in {"/templates/general-master.docx", "/templates/agricultural-master.docx"}:
                _require_writable_session(session, "Read-only monitor accounts cannot download report templates.")
                kind = "agricultural" if "agricultural" in path else "general"
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                template_path = OUTPUT_DIR / f"{kind}-offline-template-{time.time_ns()}.docx"
                template_task = (parse_qs(urlparse(self.path).query).get("task") or [""])[-1]
                report_key = f"valuation-{kind}"
                template_context = report_service.require_report_key(template_task, session, report_key) if template_task else {}
                revaluation = template_context.get("report_group") == "revaluation"
                generate_offline_template(report_key, template_path, revaluation=revaluation)
                if template_task:
                    workflow_service.record_template_download(template_task, session)
                self.send_file(
                    template_path,
                    headers=[("Content-Disposition", f'attachment; filename="{kind.title()}_{"Revaluation" if revaluation else "Valuation"}_Offline_Template.docx"')],
                )
                return
            if path == "/templates/kvb-valuation.xlsx":
                _require_writable_session(session, "Read-only monitor accounts cannot download report templates.")
                try:
                    generated = generate_kvb_template()
                except FileNotFoundError:
                    self.send_error(404)
                    return
                except Exception as exc:
                    self.send_internal_error(exc, "The KVB valuation template could not be prepared. Please try again.")
                    return
                self.send_file(
                    Path(generated.file_name),
                    data=generated.content,
                    headers=[("Content-Disposition", f'attachment; filename="{generated.file_name}"')],
                )
                return
            pages = {
                "/account": PAGES_DIR / "account.html",
                "/account/": PAGES_DIR / "account.html",
                "/": PAGES_DIR / "index.html",
                "/tasks": PAGES_DIR / "tasks.html",
                "/tasks/": PAGES_DIR / "tasks.html",
                "/requests": PAGES_DIR / "requests.html",
                "/tasks/new": PAGES_DIR / "new-task.html",
                "/tasks/new/": PAGES_DIR / "new-task.html",
                "/tasks/detail": PAGES_DIR / "task.html",
                "/tasks/detail/": PAGES_DIR / "task.html",
                "/practice": PAGES_DIR / "practice.html",
                "/practice/": PAGES_DIR / "practice.html",
                "/settings/institutions": PAGES_DIR / "institutions.html",
                "/settings/institutions/": PAGES_DIR / "institutions.html",
                "/valuation/general": PAGES_DIR / "general.html",
                "/valuation/general/": PAGES_DIR / "general.html",
                "/valuation/agricultural": PAGES_DIR / "agricultural.html",
                "/valuation/agricultural/": PAGES_DIR / "agricultural.html",
                "/estimation": PAGES_DIR / "estimation.html",
                "/estimation/": PAGES_DIR / "estimation.html",
                "/progress-completion": PAGES_DIR / "progress-completion.html",
                "/progress-completion/": PAGES_DIR / "progress-completion.html",
            }
            file_path = pages.get(path)
            if file_path is None:
                self.send_error(404)
                return
            if path in {"/tasks/new", "/tasks/new/"} and session.get("read_only"):
                raise AuthError("Read-only monitor accounts cannot create tasks.", 403, "forbidden")
            valuation_kind = {
                "/valuation/general": "general",
                "/valuation/agricultural": "agricultural",
            }.get(path.rstrip("/"))
            nonce = self._response_nonce()
            page_context = trusted_inline_script(workflow_routes.page_context_script(
                session, self.path, load_valuation_draft=valuation_kind is not None
            ), nonce)
            if valuation_kind:
                page_context += trusted_inline_script(valuation_schema_script(valuation_kind), nonce)
            csrf, headers = auth_routes.csrf_context(self)
            data = versioned_page_assets(file_path.read_bytes()).replace(
                b"</head>", trusted_inline_script(auth_routes.authentication_context_script(session, csrf), nonce) + page_context + b"</head>", 1
            )
            self.send_file(file_path, data=data, headers=headers)
        except (workflow_service.WorkflowError, report_service.ReportDataError) as error:
            self.send_json({"ok": False, "error": str(error), "code": error.code}, error.status)
        except AuthError as error:
            if path.startswith("/api/") or path.startswith(("/downloads/", "/previews/", "/templates/")):
                self.send_json({"ok": False, "error": str(error), "code": error.code}, error.status)
            elif error.status == 403:
                self.send_redirect("/?notice=access-denied")
            else:
                destination = self.path if self.path.startswith("/") else "/"
                self.send_redirect(f"/auth?next={quote(destination, safe='')}")

    def do_POST(self):
        request_path = urlparse(self.path).path
        if website_enquiries.handle_post(self, request_path):
            return
        if request_path == whatsapp_webhook.PATH:
            whatsapp_webhook.receive_callback(self)
            return
        if auth_routes.handle_post(self, request_path):
            return
        if report_routes.handle_post(self, request_path):
            return
        if workflow_routes.handle_post(self, request_path):
            return
        if request_path in {"/api/estimation/upload", "/api/estimation/upload/analyze"}:
            self.handle_estimation_upload()
            return
        if request_path == "/api/valuation/kvb/upload":
            self.handle_institution_valuation_upload("kvb")
            return
        if request_path == "/api/valuation/karnataka/upload":
            self.handle_institution_valuation_upload("karnataka")
            return
        if request_path in {"/api/valuation/retrospective/upload", "/api/progress/retrospective/upload"}:
            self.handle_retrospective_report_upload(progress=request_path.startswith("/api/progress/"))
            return
        if request_path in {"/api/estimation/workbook", "/api/estimation/preview", "/api/estimation/totals"}:
            self.handle_estimation_generation(request_path)
            return
        if request_path in {"/api/progress/generate", "/api/progress/preview", "/api/progress/template"}:
            self.handle_progress_generation(request_path)
            return
        if request_path == "/api/exports/workbook":
            self.handle_table_export()
            return
        general_paths = {"/api/generate", "/api/preview"}
        agricultural_paths = {"/api/agricultural/generate", "/api/agricultural/preview"}
        if request_path not in general_paths | agricultural_paths:
            self.send_error(404)
            return
        try:
            session = auth_routes.require_full_session(self)
            size = int(self.headers.get("Content-Length", "0"))
            if size > 60 * 1024 * 1024:
                raise ValueError("Upload is too large. Please reduce the photo file sizes.")
            payload = json.loads(self.read_body(size))
            task_code = task_code_from(self, payload)
            if task_code:
                auth_routes.verify_csrf(self)
                is_preview = request_path.endswith("/preview")
                payload = report_service.hydrate_media(
                    task_code, payload, session, readonly_preview=is_preview
                )
            require_online_media(payload.get("photos"), payload.get("map"))
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            is_agricultural = request_path in agricultural_paths
            is_preview = request_path.endswith("/preview")
            complete_and_email = False
            work_note = ""
            if not is_preview:
                _require_writable_session(session, "Read-only monitor accounts cannot generate or download reports.")
                complete_and_email, work_note = _require_complete_and_email_preflight(
                    task_code,
                    payload,
                    session,
                    practice_error="Open an assigned valuation task to complete and email its report.",
                )
            expected_report_key = "valuation-agricultural" if is_agricultural else "valuation-general"
            revaluation = False
            if task_code:
                report_task = report_service.require_report_key(
                    task_code, session, expected_report_key, readonly_preview=is_preview
                )
                payload = report_service.lock_task_report_payload(report_task, payload)
                revaluation = report_task["report_group"] == "revaluation"
                if not is_preview:
                    report_service.require_current_preview(task_code, session, payload.get("preview_id", ""))
                if not is_agricultural and not complete_and_email and not session.get("read_only"):
                    cached = report_service.cached_general_report(task_code, session, payload, preview=is_preview, pdf=payload.get("format") == "pdf")
                    if cached:
                        self.send_json(cached)
                        return
            values = payload.get("values", {})
            validate_report_values(expected_report_key, values)
            prefix = "agricultural-valuation" if is_agricultural else "valuation"
            preview_id = str(time.time_ns()) if is_preview else str(payload.get("preview_id", ""))
            if not task_code and not is_agricultural:
                fingerprint = report_service.report_input_fingerprint(payload, expected_report_key, "practice", report_service._current_template_version(expected_report_key))
                expected_token = str(int(hashlib.sha256(f"{session['user_id']}:{fingerprint}".encode()).hexdigest(), 16))
                if not is_preview and preview_id != expected_token:
                    raise ValueError("The form changed after preview. Preview the latest report before downloading.")
                preview_id = expected_token
                cached_name = f"{prefix}-preview-{preview_id}"
                if is_preview and not session.get("read_only") and all((OUTPUT_DIR / f"{cached_name}{suffix}").is_file() for suffix in (".docx", ".pdf")):
                    self.send_json({"ok": True, "preview": f"/previews/{cached_name}.pdf", "preview_id": preview_id, "reused": True})
                    return
            if preview_id and not re.fullmatch(r"\d+", preview_id):
                raise ValueError("Invalid preview identifier")
            generation_id = str(time.time_ns())
            readonly_preview = bool(is_preview and session.get("read_only"))
            preview_input = report_service.preview_input_fingerprint(task_code, session) if task_code and is_preview and not readonly_preview else None
            base_name = (
                f"practice-report-{session['user_id']}-{prefix}-monitor-{generation_id}"
                if readonly_preview
                else (f"{prefix}-preview-{preview_id}" if is_preview else f"{prefix}-report-{generation_id}")
            )
            docx_name = f"{base_name}.docx"
            docx_path = OUTPUT_DIR / docx_name
            generator = generate_agricultural_docx if is_agricultural else generate_docx
            requested_format = "pdf" if is_preview else payload.get("format", "docx")
            preview_docx = OUTPUT_DIR / f"{prefix}-preview-{preview_id}.docx" if preview_id and not readonly_preview else None
            preview_pdf = OUTPUT_DIR / f"{prefix}-preview-{preview_id}.pdf" if preview_id and not readonly_preview else None
            reuse_preview = not is_preview and preview_docx is not None and preview_docx.exists()
            if reuse_preview:
                shutil.copyfile(preview_docx, docx_path)
            else:
                generator(values, docx_path, payload.get("photos", []), payload.get("map"), revaluation=revaluation)
            if task_code and is_preview and not is_agricultural and not readonly_preview:
                report_service.register_artifact(
                    task_code, session, content=docx_path.read_bytes(),
                    filename=report_service.valuation_download_filename(task_code, session, ".docx"),
                    artifact_type="valuation_docx", source="generated", payload=payload, current=False,
                    preview_token=preview_id, preview_input=preview_input,
                )
            if requested_format == "pdf":
                docx_artifact = None
                if complete_and_email:
                    docx_artifact = report_service.register_artifact(
                        task_code, session, content=docx_path.read_bytes(),
                        filename=report_service.valuation_download_filename(task_code, session, ".docx"),
                        artifact_type="valuation_docx", source="generated", payload=payload,
                    )
                pdf_name = f"{base_name}.pdf"
                pdf_path = OUTPUT_DIR / pdf_name
                if pdf_path.exists():
                    pdf_path.unlink()
                if reuse_preview and preview_pdf is not None and preview_pdf.exists():
                    shutil.copyfile(preview_pdf, pdf_path)
                else:
                    convert_document_to_pdf(docx_path, pdf_path, timeout=60)
                if readonly_preview and docx_path.exists():
                    docx_path.unlink()
                if not pdf_path.exists():
                    raise RuntimeError("PDF conversion did not produce an output file")
                pdf_bytes = pdf_path.read_bytes()
                artifact = None
                if task_code and not readonly_preview:
                    artifact = report_service.register_artifact(
                        task_code, session, content=pdf_bytes, filename=pdf_name if is_preview and is_agricultural else report_service.valuation_download_filename(task_code, session, ".pdf"),
                        artifact_type="preview_pdf", source="generated", payload=payload, current=False,
                        preview_token=preview_id if is_preview else "", preview_input=preview_input,
                    )
                if is_preview:
                    self.send_json({"ok": True, "preview": artifact["download"] if artifact else f"/previews/{pdf_name}?v={time.time_ns()}", "preview_id": preview_id})
                elif complete_and_email:
                    email_filename = artifact["filename"] if artifact else report_service.valuation_download_filename(task_code, session, ".pdf")
                    self.send_json(_complete_and_email_report(task_code, session, work_note, docx_artifact, email_filename, pdf_bytes))
                else:
                    download = f'{artifact["download"]}?download=1' if artifact else f"/downloads/{pdf_name}"
                    self.send_json({"ok": True, "download": download, "filename": artifact["filename"] if artifact else pdf_name, "registered": False})
            else:
                artifact = None
                docx_bytes = docx_path.read_bytes()
                if task_code:
                    artifact = report_service.register_artifact(
                        task_code, session, content=docx_bytes, filename=report_service.valuation_download_filename(task_code, session, ".docx"),
                        artifact_type="valuation_docx", source="generated", payload=payload,
                    )
                if complete_and_email:
                    self.send_json(_complete_and_email_report(task_code, session, work_note, artifact, artifact["filename"], docx_bytes))
                else:
                    self.send_json({
                        "ok": True,
                        "download": artifact["download"] if artifact else f"/downloads/{docx_name}",
                        "filename": artifact["filename"] if artifact else docx_name,
                        "registered": bool(artifact),
                        "task": artifact.get("task") if artifact else None,
                    })
        except (AuthError, report_service.ReportDataError, workflow_service.WorkflowError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The valuation report could not be prepared. Please try again.")

    def do_DELETE(self):
        request_path = urlparse(self.path).path
        if report_routes.handle_delete(self, request_path):
            return
        if request_path == "/api/valuation/kvb/upload":
            self.handle_institution_valuation_removal("kvb")
            return
        if request_path == "/api/valuation/karnataka/upload":
            self.handle_institution_valuation_removal("karnataka")
            return
        self.send_error(404)

    def handle_estimation_generation(self, request_path):
        try:
            session = auth_routes.require_full_session(self)
            size = int(self.headers.get("Content-Length", "0"))
            if size > 20 * 1024 * 1024:
                raise ValueError("The estimation form payload is too large.")
            payload = json.loads(self.read_body(size))
            task_code = task_code_from(self, payload)
            if task_code:
                auth_routes.verify_csrf(self)
            state = payload.get("state")
            if not isinstance(state, dict):
                raise ValueError("The estimation form state is missing.")
            is_preview = request_path.endswith("/preview")
            mode = "offline" if payload.get("mode") == "offline" else "completed"
            requested_format = "pdf" if payload.get("format") == "pdf" else "xlsx"
            preview_id = str(payload.get("preview_id") or "")
            preview_input = None
            totals_only = request_path.endswith("/totals")
            complete_and_email = False
            work_note = ""
            if not is_preview and not totals_only:
                _require_writable_session(session, "Read-only monitor accounts cannot generate or download workbooks.")
                if bool(payload.get("completeAndEmail")) and mode != "completed":
                    raise ValueError("Generate and send email is available only in Fill online mode.")
                complete_and_email, work_note = _require_complete_and_email_preflight(
                    task_code,
                    payload,
                    session,
                    practice_error="Open an assigned estimation task to complete and email its report.",
                )
            if task_code and mode == "completed":
                state, preview_input = report_service.online_estimation_draft(
                    task_code, session, None if is_preview else preview_id,
                    readonly_preview=is_preview,
                )
            if mode == "completed":
                validate_online_estimation(state)
            if totals_only:
                if mode != "completed":
                    raise ValueError("Select Fill online to calculate estimation totals.")
                self.send_json({"ok": True, "summary": online_estimation_summary(state)})
                return
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            generation_id = str(time.time_ns())
            generated = generate_estimation_workbook(state, mode=mode)
            if is_preview:
                readonly_preview = bool(session.get("read_only"))
                pdf_name = (
                    f"practice-report-{session['user_id']}-estimation-preview-{generation_id}.pdf"
                    if readonly_preview
                    else f"estimation-preview-{generation_id}.pdf"
                )
                with TemporaryDirectory(prefix="valux-estimation-preview-") as temporary:
                    root = Path(temporary)
                    xlsx_path = generated.save(root / Path(pdf_name).with_suffix(".xlsx"))
                    pdf = convert_document_bytes_to_pdf(xlsx_path, timeout=90)
                artifact = None
                if task_code and mode == "completed" and not readonly_preview:
                    artifact = report_service.register_artifact(
                        task_code, session, content=pdf, filename=pdf_name,
                        artifact_type="preview_pdf", source="generated", payload=state, current=False,
                        preview_token=generation_id, preview_input=preview_input,
                    )
                else:
                    (OUTPUT_DIR / pdf_name).write_bytes(pdf)
                self.send_json({"ok": True, "preview": artifact["download"] if artifact else f"/previews/{pdf_name}?v={generation_id}",
                                "preview_id": generation_id, "summary": generated.summary})
                return

            if mode == "offline" and task_code:
                workflow_service.record_template_download(task_code, session)
            report_url = ""
            registered = False
            artifact = None
            if mode == "completed":
                try:
                    verify_generated_estimation(generated, SOFFICE)
                except WorkbookTotalsMismatch as error:
                    raise report_service.ReportDataError(str(error), 409, "estimation_workbook_mismatch") from error
                if task_code:
                    artifact = report_service.register_artifact(
                        task_code, session, content=generated.content, filename=generated.file_name,
                        artifact_type="estimation_xlsx", source="generated", payload=state,
                        summary=generated.summary,
                        estimation_preview=(preview_id, preview_input),
                    )
                    report_url = artifact["download"]
                    registered = True
                else:
                    stored_path = OUTPUT_DIR / f"estimation-report-{generation_id}.xlsx"
                    stored_path.write_bytes(generated.content)
                    report_url = f"/downloads/{stored_path.name}"
            delivery_name = generated.file_name
            delivery_bytes = generated.content
            if mode == "completed" and requested_format == "pdf":
                pdf_name = f"{Path(generated.file_name).stem}.pdf"
                with TemporaryDirectory(prefix="valux-estimation-pdf-") as temporary:
                    xlsx_path = generated.save(Path(temporary) / pdf_name.replace(".pdf", ".xlsx"))
                    delivery_bytes = convert_document_bytes_to_pdf(xlsx_path, timeout=90)
                delivery_name = pdf_name
            if complete_and_email:
                self.send_json(_complete_and_email_report(task_code, session, work_note, artifact, delivery_name, delivery_bytes))
                return
            self.send_file(
                Path(delivery_name),
                data=delivery_bytes,
                headers=[
                    ("Content-Disposition", f'attachment; filename="{delivery_name}"'),
                    ("X-Estimation-Sheets", quote("|".join(generated.sheet_names), safe="")),
                    ("X-Report-Url", report_url),
                    ("X-Task-Registered", "true" if registered else "false"),
                ],
            )
        except (AuthError, report_service.ReportDataError, workflow_service.WorkflowError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The estimation workbook could not be prepared. Please try again.")

    def handle_estimation_upload(self):
        try:
            session = auth_routes.require_full_session(self)
            auth_routes.verify_csrf(self)
            _require_writable_session(session, "Read-only monitor accounts cannot upload estimation workbooks.")
            task_code = task_code_from(self)
            if task_code:
                report_service.require_report_key(task_code, session, "estimation")
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > 36 * 1024 * 1024:
                raise ValueError("Select a completed report up to 25 MB.")
            raw = self.read_body(size)
            metadata = {}
            if "application/json" in self.headers.get("Content-Type", ""):
                metadata = json.loads(raw)
                content = base64.b64decode(metadata.get("content", ""), validate=True)
                requested_name = metadata.get("fileName")
            else:
                content = raw
                requested_name = self.headers.get("X-File-Name")
            if Path(str(requested_name or "")).suffix.lower() not in {".xlsx", ".docx", ".pdf"}:
                raise ValueError("Attach an XLSX, DOCX or PDF report.")
            file_name = safe_upload_name(requested_name, {".xlsx", ".docx", ".pdf"}, "completed-estimation.xlsx")
            suffix = Path(file_name).suffix.lower()
            if len(content) > 25 * 1024 * 1024:
                raise ValueError("The report is larger than 25 MB.")
            if suffix == ".pdf":
                if not content.startswith(b"%PDF-"):
                    raise ValueError("Select a readable PDF report.")
            elif suffix == ".docx":
                with ZipFile(BytesIO(content)) as archive:
                    if "word/document.xml" not in archive.namelist():
                        raise ValueError("The selected report package is invalid.")
            extracted = None
            if suffix == ".xlsx":
                if isinstance(metadata.get("summary"), dict) and not urlparse(self.path).path.endswith("/analyze"):
                    inspect_uploaded_workbook(content)
                else:
                    extracted = extract_uploaded_estimation_summary(content)
            if urlparse(self.path).path.endswith("/analyze"):
                notice = "" if suffix != ".xlsx" or extracted else "No totals were extracted. The attachment is kept. Enter the component totals manually."
                self.send_json({"ok": True, "components": (extracted or {}).get("components", []), "totalEstimatedCost": (extracted or {}).get("totalEstimatedCost"), "extractionNotice": notice})
                return
            upload_type = metadata.get("uploadType") or self.headers.get("X-Upload-Type")
            if upload_type not in {"template", "retrospective"}:
                raise ValueError("Select Filled template or Retrospective report.")
            note = str(metadata.get("workNote") or unquote(self.headers.get("X-Work-Note", ""))).strip()
            if task_code and not note:
                raise ValueError("Add the upload work note.")
            draft = report_service.get_draft(task_code, session) if task_code else None
            state = (draft or {}).get("payload") or {}
            supplied = metadata.get("summary")
            reviewed = supplied if isinstance(supplied, dict) else extracted
            components = (reviewed or {}).get("components")
            if not isinstance(components, list) or not components:
                raise ValueError("Enter or review at least one component total before submitting.")
            for item in components:
                if not isinstance(item, dict) or not str(item.get("label") or "").strip():
                    raise ValueError("Enter a name for every component.")
                if item.get("estimatedCost") is None or not str(item["estimatedCost"]).strip():
                    raise ValueError("Enter an amount for every component. Zero is valid.")
                # Use the same numeric validation as the retained snapshot.
                item["estimatedCost"] = float(report_service._decimal(item.get("estimatedCost")))
            summary = estimation_summary(state, reviewed)
            summary["totalEstimatedCost"] = sum(item["estimatedCost"] for item in summary["components"])
            artifact = None
            if task_code:
                artifact = report_service.register_artifact(task_code, session, content=content, filename=file_name,
                    artifact_type={".xlsx": "estimation_xlsx", ".docx": "estimation_docx", ".pdf": "estimation_pdf"}[suffix],
                    source="uploaded", payload={"retrospective": True, "preparationSource": upload_type}, summary=summary, work_note=note)
                download = artifact["download"]
            else:
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                stored = OUTPUT_DIR / f"practice-report-{session['user_id']}-estimation-upload-{secrets.token_hex(16)}-{file_name}"
                stored.write_bytes(content)
                download = f"/downloads/{stored.name}"
            self.send_json({"ok": True, "fileName": file_name, "savedName": artifact["artifactId"] if artifact else stored.name,
                "size": len(content), "download": download, "estimationSummary": summary,
                "registered": bool(artifact), "task": artifact["task"] if artifact else None}, 201)
        except (ValueError, json.JSONDecodeError, BadZipFile) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except (AuthError, report_service.ReportDataError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except Exception as exc:
            self.send_internal_error(exc, "The estimation report could not be attached.")

    def handle_institution_valuation_upload(self, institution):
        """Retain the offline artifact required by an institution-specific valuation."""
        try:
            session = auth_routes.require_full_session(self)
            auth_routes.verify_csrf(self)
            _require_writable_session(session, "Read-only monitor accounts cannot attach valuation reports.")
            task_code = task_code_from(self)
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0:
                raise ValueError("Select the completed report file to attach.")
            if size > 25 * 1024 * 1024:
                raise ValueError("The report file is larger than the 25 MB limit.")
            content = self.read_body(size)
            if institution == "kvb":
                file_name = safe_upload_name(self.headers.get("X-File-Name"), {".xlsx"}, "completed-kvb-valuation.xlsx")
                if len(content) < 4 or content[:2] != b"PK":
                    raise ValueError("Select a completed KVB Excel workbook (.xlsx).")
                validate_uploaded_workbook(content)
                prefix = "kvb-valuation-upload"
            else:
                file_name = safe_upload_name(self.headers.get("X-File-Name"), {".docx", ".pdf"}, "completed-valocity-report.pdf")
                suffix = Path(file_name).suffix.lower()
                if suffix == ".pdf" and not content.startswith(b"%PDF-"):
                    raise ValueError("The selected file is not a valid PDF report.")
                if suffix == ".docx":
                    if len(content) < 4 or content[:2] != b"PK":
                        raise ValueError("The selected file is not a valid DOCX report.")
                    with ZipFile(BytesIO(content)) as archive:
                        if "word/document.xml" not in archive.namelist():
                            raise ValueError("The selected file is not a valid DOCX report.")
                prefix = "karnataka-valuation-upload"
            artifact = None
            if task_code:
                suffix = Path(file_name).suffix.lower()
                artifact_type = "kvb_xlsx" if institution == "kvb" else "valocity_docx" if suffix == ".docx" else "valocity_pdf"
                artifact = report_service.register_artifact(
                    task_code, session, content=content, filename=file_name,
                    artifact_type=artifact_type, source="uploaded",
                )
                stored_name = artifact["artifactId"]
                download = artifact["download"]
            else:
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                stored_name = f"practice-report-{session['user_id']}-{prefix}-{secrets.token_hex(16)}-{file_name}"
                (OUTPUT_DIR / stored_name).write_bytes(content)
                download = f"/downloads/{stored_name}"
            self.send_json({
                "ok": True,
                "fileName": file_name,
                "savedName": stored_name,
                "size": len(content),
                "download": download,
                "registered": bool(artifact),
                "task": artifact.get("task") if artifact else None,
            }, 201)
        except (AuthError, report_service.ReportDataError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (BadZipFile, InvalidFileException):
            self.send_json({"ok": False, "error": "The selected file could not be read as the required report format."}, 400)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The completed valuation report could not be attached. Please try again.")

    def handle_retrospective_report_upload(self, *, progress=False):
        """Attach an offline-completed valuation or assessment report."""
        try:
            session = auth_routes.require_full_session(self)
            auth_routes.verify_csrf(self)
            _require_writable_session(session, "Read-only monitor accounts cannot attach completed reports.")
            if session.get("role") not in {"father", "employee"}:
                raise report_service.ReportDataError("Your account cannot attach completed valuation reports.", 403, "forbidden")
            task_code = task_code_from(self)
            practice = self.headers.get("X-Practice-Mode") == "1"
            if not task_code and not practice:
                task_type = "Progress or Completion" if progress else "valuation"
                raise ValueError(f"Open an active {task_type} task before attaching a completed report.")
            note = unquote(str(self.headers.get("X-Work-Note", ""))).strip()
            if not note:
                raise ValueError("Add the work note that explains the completed report.")
            mode = str(self.headers.get("X-Retrospective-Mode", "plain")).strip()
            if mode not in {"offline", "template", "plain"}:
                raise ValueError("Select a valid offline preparation method.")
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > 25 * 1024 * 1024:
                raise ValueError("Select a DOCX or PDF report up to 25 MB.")
            content = self.read_body(size)
            file_name = safe_upload_name(self.headers.get("X-File-Name"), {".docx", ".pdf"}, "completed-valuation-report.pdf")
            suffix = Path(file_name).suffix.lower()
            if suffix == ".pdf" and not content.startswith(b"%PDF-"):
                raise ValueError("The selected file is not a valid PDF report.")
            if suffix == ".docx":
                if len(content) < 4 or content[:2] != b"PK":
                    raise ValueError("The selected file is not a valid DOCX report.")
                with ZipFile(BytesIO(content)) as archive:
                    if "word/document.xml" not in archive.namelist():
                        raise ValueError("The selected file is not a valid DOCX report.")
            if practice:
                expected_types = {"progress", "completion"} if progress else {"valuation-general", "valuation-agricultural"}
                if self.headers.get("X-Report-Type") not in expected_types or self.headers.get("X-Upload-Type") not in {"template", "retrospective"}:
                    raise ValueError("Select a valid Practice report and upload type.")
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                stored = OUTPUT_DIR / f"practice-report-{session['user_id']}-{secrets.token_hex(16)}-{file_name.replace(' ', '_')}"
                stored.write_bytes(content)
                self.send_json({"ok": True, "fileName": file_name, "download": f"/downloads/{stored.name}", "registered": False, "task": None}, 201)
                return
            group = "valuation"
            if progress:
                group = workflow_service.get_task(task_code)["reportGroup"]
                if group not in {"progress", "completion"}:
                    raise ValueError("Open an active Progress or Completion task before attaching a report.")
            artifact = report_service.register_artifact(
                task_code,
                session,
                content=content,
                filename=file_name,
                artifact_type=f"{group}_{suffix[1:]}",
                source="uploaded",
                payload={"retrospective": True, "mode": "offline", "preparationSource": self.headers.get("X-Upload-Type") or "retrospective"},
                work_note=note,
            )
            self.send_json({
                "ok": True,
                "fileName": artifact["filename"],
                "download": artifact["download"],
                "registered": True,
                "task": artifact["task"],
            }, 201)
        except (AuthError, report_service.ReportDataError, workflow_service.WorkflowError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (BadZipFile, ValueError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The completed report could not be attached. Please try again.")

    def handle_institution_valuation_removal(self, institution):
        """Remove only a validated institution-upload artifact from the local output store."""
        try:
            session = auth_routes.require_full_session(self)
            auth_routes.verify_csrf(self)
            _require_writable_session(session, "Read-only monitor accounts cannot remove report attachments.")
            task_code = task_code_from(self)
            if task_code:
                task = report_service.remove_latest_artifact(task_code, session)
                self.send_json({"ok": True, "task": task})
                return
            stored_name = Path(unquote(str(self.headers.get("X-Stored-Name", "")))).name
            prefix = "kvb-valuation-upload-" if institution == "kvb" else "karnataka-valuation-upload-"
            allowed_suffixes = {".xlsx"} if institution == "kvb" else {".docx", ".pdf"}
            if stored_name.startswith(prefix):
                # Clear an expired local reference without deleting unowned bytes.
                self.send_json({"ok": True, "expired": True})
                return
            if not stored_name.startswith(f"practice-report-{session['user_id']}-{prefix}"):
                self.send_json({"ok": False, "error": "The Practice attachment is unavailable."}, 404)
                return
            if Path(stored_name).suffix.lower() not in allowed_suffixes:
                raise ValueError("The completed report attachment reference is invalid.")
            stored_path = OUTPUT_DIR / stored_name
            if stored_path.exists():
                if not stored_path.is_file():
                    raise ValueError("The completed report attachment could not be removed.")
                stored_path.unlink()
            self.send_json({"ok": True})
        except (AuthError, report_service.ReportDataError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The completed valuation report attachment could not be removed. Please try again.")

    def handle_progress_generation(self, request_path):
        try:
            session = auth_routes.require_full_session(self)
            size = int(self.headers.get("Content-Length", "0"))
            if size > 60 * 1024 * 1024:
                raise ValueError("Upload is too large. Please reduce the photograph file sizes.")
            payload = json.loads(self.read_body(size))
            if not isinstance(payload, dict):
                raise ValueError("The progress/completion report data is missing.")
            task_code = task_code_from(self, payload)
            if request_path.endswith("/template"):
                auth_routes.verify_csrf(self)
                _require_writable_session(session, "Read-only monitor accounts cannot download report templates.")
                report_type = payload.get("requestedReportType")
                practice = self.headers.get("X-Practice-Mode") == "1"
                if (not task_code and not practice) or report_type not in {"progress", "completion"}:
                    raise ValueError("Open an active Progress or Completion task to download its template.")
                if task_code:
                    task = report_service.require_report_key(task_code, session, report_type)
                    payload["institution"] = {
                        "code": task["institution_code_snapshot"],
                        "name": task["institution_name_snapshot"],
                        "branch": task["branch"],
                    }
                content = generate_progress_template(payload, report_type)
                if task_code:
                    workflow_service.record_template_download(task_code, session, linked_report_inputs=payload)
                filename = f"{report_type.title()}_Offline_Template.docx"
                self.send_file(Path(filename), data=content, headers=[("Content-Disposition", f'attachment; filename="{filename}"')])
                return
            is_preview = request_path.endswith("/preview")
            if task_code:
                auth_routes.verify_csrf(self)
                report_service.validate_linked_assessment(task_code, payload, session, readonly_preview=is_preview)
                payload = report_service.hydrate_media(task_code, payload, session, readonly_preview=is_preview)
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            requested_format = "pdf" if (is_preview or payload.get("format") == "pdf") else "docx"
            complete_and_email = False
            work_note = ""
            if not is_preview:
                _require_writable_session(session, "Read-only monitor accounts cannot generate or complete reports.")
                complete_and_email, work_note = _require_complete_and_email_preflight(
                    task_code,
                    payload,
                    session,
                    practice_error="Open an assigned progress or completion task to complete and email its report.",
                )
            readonly_preview = bool(is_preview and session.get("read_only"))
            generation_id = str(time.time_ns())
            preview_id = generation_id if is_preview else str(payload.get("preview_id") or "")
            preview_input = report_service.preview_input_fingerprint(task_code, session) if task_code and is_preview and not readonly_preview else None
            if preview_id and not re.fullmatch(r"\d+", preview_id):
                raise ValueError("Invalid preview identifier")
            if task_code and not is_preview:
                report_service.require_current_preview(task_code, session, preview_id)
            prefix = (
                f"practice-report-{session['user_id']}-progress-completion-monitor"
                if readonly_preview
                else ("progress-completion-preview" if is_preview else "progress-completion-report")
            )
            docx_path = OUTPUT_DIR / f"{prefix}-{generation_id}.docx"
            generated = generate_progress_report(payload, docx_path)
            if is_preview:
                pdf_path = docx_path.with_suffix(".pdf")
                convert_document_to_pdf(docx_path, pdf_path, timeout=90)
                if readonly_preview and docx_path.exists():
                    docx_path.unlink()
                if not pdf_path.exists():
                    raise RuntimeError("Progress report preview conversion did not produce a PDF.")
                artifact = None
                if task_code and not readonly_preview:
                    artifact = report_service.register_artifact(
                        task_code, session, content=pdf_path.read_bytes(), filename=pdf_path.name,
                        artifact_type="preview_pdf", source="generated", payload=payload, current=False,
                        preview_token=preview_id, preview_input=preview_input,
                    )
                self.send_json({"ok": True, "preview": artifact["download"] if artifact else f"/previews/{pdf_path.name}?v={generation_id}", "preview_id": preview_id, "reportType": generated.report_type})
                return
            docx_artifact = None
            if task_code:
                docx_artifact = report_service.register_artifact(
                    task_code, session, content=generated.content, filename=generated.file_name,
                    artifact_type="completion_docx" if generated.report_type == "completion" else "progress_docx",
                    source="generated", payload=payload, summary=generated.summary,
                )
            if requested_format == "pdf":
                pdf_path = docx_path.with_suffix(".pdf")
                convert_document_to_pdf(docx_path, pdf_path, timeout=90)
                if not pdf_path.exists():
                    raise RuntimeError("Progress report PDF conversion did not produce a PDF.")
                pdf_bytes = pdf_path.read_bytes()
                pdf_filename = f"{Path(generated.file_name).stem}.pdf"
                pdf_artifact = None
                if task_code:
                    pdf_artifact = report_service.register_artifact(
                        task_code, session, content=pdf_bytes, filename=pdf_filename,
                        artifact_type="preview_pdf", source="generated", payload=payload, current=False,
                    )
                if complete_and_email:
                    self.send_json(_complete_and_email_report(task_code, session, work_note, docx_artifact, pdf_filename, pdf_bytes))
                    return
                self.send_json({
                    "ok": True,
                    "download": f'{pdf_artifact["download"]}?download=1' if pdf_artifact else f"/downloads/{pdf_path.name}",
                    "filename": pdf_filename,
                    "reportType": generated.report_type,
                    "summary": generated.summary,
                    "registered": bool(docx_artifact),
                    "task": docx_artifact.get("task") if docx_artifact else None,
                })
                return
            if complete_and_email:
                self.send_json(_complete_and_email_report(task_code, session, work_note, docx_artifact, generated.file_name, generated.content))
                return
            self.send_json({
                "ok": True,
                "download": docx_artifact["download"] if docx_artifact else f"/downloads/{docx_path.name}",
                "filename": generated.file_name,
                "reportType": generated.report_type,
                "summary": generated.summary,
                "registered": bool(docx_artifact),
                "task": docx_artifact.get("task") if docx_artifact else None,
            })
        except (AuthError, report_service.ReportDataError, workflow_service.WorkflowError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The progress or completion report could not be prepared. Please try again.")

    def handle_table_export(self):
        try:
            session = auth_routes.require_full_session(self)
            _require_writable_session(session, "Read-only monitor accounts cannot export Excel workbooks.")
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > 5 * 1024 * 1024:
                raise ValueError("The export request is empty or too large.")
            payload = json.loads(self.read_body(size))
            exported = generate_table_export(payload)
            self.send_file(
                Path(exported.file_name),
                data=exported.content,
                headers=[("Content-Disposition", f'attachment; filename="{exported.file_name}"')],
            )
        except (AuthError, report_service.ReportDataError) as exc:
            self.send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_internal_error(exc, "The Excel export could not be created. Please try again.")
