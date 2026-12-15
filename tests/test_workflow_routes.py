"""Regression tests for workflow page context assembly (including draft & estimation reference)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
import json
import uuid

import psycopg
from psycopg.rows import dict_row

from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.reference import service as reference_service
from backend.app.reports import service as report_service
from backend.app.workflow import routes as workflow_routes, service as workflow_service

database = psycopg.connect(DATABASE_URL, row_factory=dict_row)
orig_routes_conn = workflow_routes.connection
orig_service_conn = workflow_service.connection
orig_report_conn = report_service.connection
orig_ref_conn = reference_service.connection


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
def fake_connection(*, autocommit=False):
    yield _RollbackSafeConnection(database)


workflow_routes.connection = fake_connection
workflow_service.connection = fake_connection
report_service.connection = fake_connection
reference_service.connection = fake_connection

stored_keys: list[str] = []
try:
    suffix = uuid.uuid4().hex[:8]
    ceo_id = uuid.uuid4()
    database.execute(
        """INSERT INTO auth.users
               (id, user_id, display_name, email, email_verified_at, role, status, password_hash, must_change_password)
           VALUES (%s, %s, %s, %s, NOW(), 'father', 'active', 'test', FALSE)""",
        (ceo_id, f"route-ceo-{suffix}", f"Route CEO {suffix}", f"route-ceo-{suffix}@valux.test"),
    )
    ceo_session = {
        "user_id": ceo_id,
        "display_name": f"Route CEO {suffix}",
        "role": "father",
        "login_id": f"route-ceo-{suffix}",
    }
    today = tenant_today()

    # Create and complete an estimation so we can also exercise referenceEstimationId branch.
    est = workflow_service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": f"Branch-{suffix}",
            "customerName": f"Est Ref {suffix}",
            "propertyBrief": f"Plot {suffix}",
            "reportKey": "estimation",
            "priority": "Normal",
            "assignee": ceo_session["display_name"],
            "assignedDate": today.isoformat(),
            "dueDate": (today + timedelta(days=2)).isoformat(),
            "initialNote": "Created for reference test.",
            "allowDuplicate": True,
        },
        ceo_session,
    )
    est_payload = {
        "components": [{"id": "c1", "name": "House", "sheets": [{"id": "s1", "key": "gf", "label": "GF"}]}],
    }
    report_service.save_draft(
        est["id"],
        {"reportKey": "estimation", "schemaVersion": "3", "revision": 0, "payload": est_payload},
        ceo_session,
    )
    est = report_service.register_artifact(
        est["id"],
        ceo_session,
        content=b"xlsx-bytes",
        filename="est.xlsx",
        artifact_type="estimation_xlsx",
        source="generated",
        payload=est_payload,
        summary={
            "components": [{"id": "c1", "label": "House", "source": "component", "estimatedCost": 250000}],
            "totalEstimatedCost": 250000,
        },
    )["task"]
    est = workflow_service.complete(est["id"], {"version": est["version"], "note": "Completed."}, ceo_session)
    est = workflow_service.update_payment(est["id"], {"version": est["version"], "estimated": 875}, ceo_session)
    snap_id = est["estimationSummary"]["snapshotId"]

    # Case 1: Agricultural valuation task WITHOUT saved draft or reference -> load_valuation_draft=True must not raise UnboundLocalError.
    val_plain = workflow_service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": f"Branch-{suffix}",
            "customerName": f"Val Plain {suffix}",
            "propertyBrief": f"House {suffix}",
            "reportKey": "valuation-agricultural",
            "priority": "Normal",
            "assignee": ceo_session["display_name"],
            "assignedDate": today.isoformat(),
            "dueDate": (today + timedelta(days=3)).isoformat(),
            "initialNote": "Plain valuation task.",
            "allowDuplicate": True,
        },
        ceo_session,
    )
    script_plain = workflow_routes.page_context_script(
        ceo_session, f"/valuation/agricultural?task={val_plain['id']}", load_valuation_draft=True
    ).decode("utf-8")
    payload_plain = json.loads(
        script_plain.removeprefix("<script>window.__VALUX_BUSINESS_CONTEXT__=").removesuffix(";</script>").replace("\\u003c", "<")
    )
    assert payload_plain["task"]["id"] == val_plain["id"]
    assert payload_plain["reportDraft"] == {"taskCode": val_plain["id"], "draft": None}

    # Case 2: General valuation task WITH saved draft + referenceEstimationSnapshotId -> both branches succeed cleanly.
    val_ref = workflow_service.create_task(
        {
            "institutionCode": "CANARA",
            "branch": f"Branch-{suffix}",
            "customerName": f"Val Ref {suffix}",
            "propertyBrief": f"House Ref {suffix}",
            "reportKey": "valuation-general",
            "priority": "Normal",
            "assignee": ceo_session["display_name"],
            "assignedDate": today.isoformat(),
            "dueDate": (today + timedelta(days=3)).isoformat(),
            "initialNote": "Valuation with reference.",
            "referenceEstimationId": est["id"],
            "referenceEstimationSnapshotId": snap_id,
            "allowDuplicate": True,
        },
        ceo_session,
    )
    saved_draft = {"values": {"property.description": "Referenced property"}, "photos": [], "map": None, "preparationMethod": "online"}
    report_service.save_draft(
        val_ref["id"],
        {"reportKey": "valuation-general", "schemaVersion": "3", "revision": 0, "payload": saved_draft},
        ceo_session,
    )
    script_ref = workflow_routes.page_context_script(
        ceo_session, f"/valuation/general?task={val_ref['id']}", load_valuation_draft=True
    ).decode("utf-8")
    payload_ref = json.loads(
        script_ref.removeprefix("<script>window.__VALUX_BUSINESS_CONTEXT__=").removesuffix(";</script>").replace("\\u003c", "<")
    )
    assert payload_ref["task"]["id"] == val_ref["id"]
    assert payload_ref["reportDraft"]["draft"]["payload"]["values"]["property.description"] == "Referenced property"
    assert payload_ref["referenceEstimate"]["taskCode"] == est["id"]
    assert payload_ref["referenceEstimate"]["snapshotId"] == snap_id

    employee_session = {
        "user_id": uuid.uuid4(),
        "display_name": f"Route Employee {suffix}",
        "role": "employee",
        "login_id": f"route-employee-{suffix}",
    }
    for page, items in (
        (f"/tasks/detail?id={est['id']}", lambda ctx: [ctx["task"]]),
        ("/", lambda ctx: ctx["dashboardPage"]["items"]),
    ):
        for session, expected in ((ceo_session, est["payment"]), (employee_session, None)):
            script = workflow_routes.page_context_script(session, page).decode("utf-8")
            context = json.loads(script.removeprefix("<script>window.__VALUX_BUSINESS_CONTEXT__=").removesuffix(";</script>"))
            task = next(task for task in items(context) if task["id"] == est["id"])
            assert task["payment"] == expected
            if session["role"] == "employee":
                assert context["summary"]["paymentFollowUp"] == 0

    stored_keys = [
        row["storage_key"]
        for row in database.execute("SELECT storage_key FROM app.stored_files WHERE created_by_user_id = %s", (ceo_id,)).fetchall()
    ]
    print("PASS: workflow page_context_script handles drafts and estimation references without scoping errors")
finally:
    database.rollback()
    database.close()
    workflow_routes.connection = orig_routes_conn
    workflow_service.connection = orig_service_conn
    report_service.connection = orig_report_conn
    reference_service.connection = orig_ref_conn
    report_service._delete_physical(stored_keys)
