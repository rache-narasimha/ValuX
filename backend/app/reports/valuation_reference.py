"""Read issued estimation snapshots as optional valuation references.

This does not create a Progress/Completion link or acquire its lifecycle lock.
"""

import uuid

from ..estimation.presentation import component_labels
from ..workflow.service import WorkflowError, period_timestamps
from . import service


def _iso(value):
    return value.isoformat() if value is not None else None


def estimation_references(
    session,
    *,
    search="",
    offset=0,
    limit=20,
    institution="",
    status="",
    period="",
    period_reference="",
):
    limit = max(1, min(int(limit or 20), 50))
    offset = max(0, min(int(offset or 0), 100000))
    search = str(search or "").strip()[:160]
    institution = str(institution or "").strip().upper()
    status = str(status or "").strip()
    if status and status not in {"Completed", "Closed"}:
        raise WorkflowError("Select a valid estimation status filter.")
    conditions = [
        "t.report_group = 'estimation'",
        "t.status IN ('Completed', 'Closed')",
        "a.stale_at IS NULL",
    ]
    params = []
    if search:
        conditions.append("CONCAT_WS(' ', t.task_code, t.customer_name, t.property_brief, t.institution_name_snapshot, t.institution_code_snapshot, t.branch) ILIKE %s")
        params.append(f"%{search}%")
    if institution:
        conditions.append("t.institution_code_snapshot = %s")
        params.append(institution)
    if status:
        conditions.append("t.status = %s")
        params.append(status)
    window = period_timestamps(period, period_reference)
    if window:
        conditions.append("COALESCE(t.closed_at, t.completed_at, t.report_generated_at) >= %s AND COALESCE(t.closed_at, t.completed_at, t.report_generated_at) < %s")
        params.extend(window)
    where = " AND ".join(conditions)
    base_from = """
        FROM app.tasks t
        JOIN app.task_artifacts a ON a.id = CASE WHEN t.status = 'Closed' THEN t.final_artifact_id ELSE t.latest_artifact_id END
        JOIN app.stored_files sf ON sf.id = a.stored_file_id AND sf.removed_at IS NULL
        JOIN app.estimation_snapshots s ON s.estimation_task_id = t.id AND s.source_revision_id = a.report_revision_id
    """
    with service.connection() as database:
        total = database.execute(f"SELECT COUNT(*) AS count {base_from} WHERE {where}", tuple(params)).fetchone()["count"]
        rows = database.execute(
            f"""SELECT t.task_code, t.customer_name, t.property_brief, t.institution_type_snapshot,
                       t.institution_code_snapshot, t.institution_name_snapshot, t.branch, t.status,
                       t.assigned_date, t.completed_at, t.closed_at, t.report_generated_at,
                       s.id AS snapshot_id, s.snapshot_number
                {base_from}
                WHERE {where}
                ORDER BY COALESCE(t.closed_at, t.completed_at, t.report_generated_at) DESC NULLS LAST,
                         t.assigned_date DESC, t.task_code DESC
                LIMIT %s OFFSET %s""",
            (*params, limit, offset),
        ).fetchall()
    return {
        "total": total,
        "items": [
            {
                "id": r["task_code"],
                "taskCode": r["task_code"],
                "customerName": r["customer_name"],
                "propertyBrief": r["property_brief"],
                "institutionType": r["institution_type_snapshot"],
                "institutionCode": r["institution_code_snapshot"],
                "institutionName": r["institution_name_snapshot"],
                "branch": r["branch"],
                "status": r["status"],
                "assignedDate": _iso(r["assigned_date"]),
                "completedAt": _iso(r["completed_at"]),
                "closedAt": _iso(r["closed_at"]),
                "reportGeneratedAt": _iso(r["report_generated_at"]),
                "snapshotId": str(r["snapshot_id"]),
                "snapshotNumber": r["snapshot_number"],
            }
            for r in rows
        ],
        "hasMore": offset + limit < total,
        "nextOffset": offset + limit,
    }


def estimation_reference(task_code, snapshot_id, session):
    try:
        snapshot_id = uuid.UUID(str(snapshot_id))
    except ValueError:
        raise service.ReportDataError("Select an issued estimation snapshot.") from None
    with service.connection() as database:
        record = database.execute(
            """SELECT s.*,t.task_code,t.customer_name,t.institution_name_snapshot,t.branch,
                      r.payload AS revision_payload
               FROM app.estimation_snapshots s
               JOIN app.tasks t ON t.id=s.estimation_task_id
               JOIN app.report_revisions r ON r.id=s.source_revision_id
               WHERE t.task_code=%s AND s.id=%s AND t.report_group='estimation'""",
            (task_code, snapshot_id),
        ).fetchone()
        if not record:
            raise service.ReportDataError("Estimation snapshot not found.", 404, "not_found")
        # Pinned snapshots remain readable after an estimate is reopened. Only
        # issued revisions can be adopted, including from the retained history.
        issued = database.execute(
            """SELECT 1 FROM app.task_artifacts a
               WHERE a.task_id=%s AND a.report_revision_id=%s
                 AND a.artifact_type IN ('estimation_xlsx','estimation_docx','estimation_pdf')""",
            (record["estimation_task_id"], record["source_revision_id"]),
        ).fetchone()
        if not issued:
            raise service.ReportDataError("This estimation revision has no issued report.")
        items = database.execute(
            "SELECT * FROM app.estimation_snapshot_items WHERE snapshot_id=%s ORDER BY display_order,item_key",
            (snapshot_id,),
        ).fetchall()
    revision = record["revision_payload"] or {}
    source = revision.get("draft") or revision.get("form") or {}
    source = source.get("state") or source
    configurations = {r["id"]: r for r in component_labels(source)}
    components = []
    for item in items:
        source_id = (item["details"] or {}).get("sourceId") or item["item_key"]
        config = configurations.get(source_id) or {}
        sheet = config.get("sheet") or {}
        components.append({"id": source_id, "label": item["label"],
                           "estimatedCost": float(item["estimated_cost"]), "source": item["source_type"],
                           "floorCount": max(1, len(sheet.get("typicalFloorKeys") or [])),
                           "hasBuildingConfiguration": bool(config.get("sheet")),
                           "componentName": (config.get("component") or {}).get("name") or item["label"]})
    return {"taskCode": record["task_code"], "snapshotId": str(snapshot_id),
            "revisionId": str(record["source_revision_id"]), "snapshotNumber": record["snapshot_number"],
            "propertyType": record["property_type"],
            "customerName": record["customer_name"], "components": components}
