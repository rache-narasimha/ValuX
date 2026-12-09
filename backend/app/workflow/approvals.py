"""Durable employee requests, CEO decisions, and single-use report exceptions."""

import uuid
from hashlib import sha256

from psycopg.types.json import Jsonb

from ..business_time import tenant_today
from . import report_locks, service


LABELS = {
    "reopen": "Reopen completed assignment",
    "revaluation": "Early revaluation",
    "estimation": "Early repeat estimate",
    "progress": "Early Progress report",
}


def approved(database, actor, kind, scope, *, lock=False):
    if not actor or actor.get("read_only"):
        return None
    suffix = " FOR UPDATE" if lock else ""
    return database.execute(
        "SELECT id, source_task_id FROM app.workflow_approvals WHERE requester_id = %s AND kind = %s "
        "AND scope_key = %s AND status = 'approved' AND used_at IS NULL" + suffix,
        (actor["id"], kind, scope),
    ).fetchone()


def consume(database, grant, actor, task_code):
    if grant:
        database.execute("UPDATE app.workflow_approvals SET used_at = NOW(), result_task_id = (SELECT id FROM app.tasks WHERE task_code = %s) WHERE id = %s", (task_code, grant["id"]))
        service._activity(database, grant["source_task_id"], actor, "note",
                          f"CEO exception used to create {task_code}.", {"approvalId": str(grant["id"])})


def continuation(database, actor, request_id, kind, grant, source_id, estimate_identity):
    """Bind the saved form to its request even if the time restriction has expired."""
    row = database.execute("""
        SELECT id, source_task_id, scope_key, status, used_at FROM app.workflow_approvals
        WHERE id::text=%s AND requester_id=%s AND kind=%s FOR UPDATE
        """, (request_id, actor["id"], kind)).fetchone()
    if not row or row["status"] != "approved" or row["used_at"]:
        raise service.WorkflowError("This request is no longer available. Open My Requests for its current status.", 409)
    if kind == "estimation":
        matches = row["scope_key"] == f"{row['source_task_id']}:{report_locks.estimate_scope(*estimate_identity)}"
    else:
        matches = row["source_task_id"] == source_id
    if not matches or (grant and grant["id"] != row["id"]):
        raise service.WorkflowError("The assignment no longer matches this approval.", 409)
    return row


def describe(database, actor, kind, row, restriction):
    """Present a timed restriction without exposing its internal scope key."""
    detail = {key: value for key, value in restriction.items() if key != "scope"}
    detail.update(kind=kind, sourceTask=service._task_reference(row))
    scope = restriction.get("scope")
    if scope and actor:
        if actor["role"] == "father" and not actor.get("read_only"):
            detail["challenge"] = sha256(f"{kind}:{row['id']}:{scope}".encode()).hexdigest()
        elif actor["role"] == "employee":
            detail["pending"] = database.execute(
                "SELECT 1 FROM app.workflow_approvals WHERE requester_id = %s AND kind = %s "
                "AND scope_key = %s AND status = 'pending'",
                (actor["id"], kind, scope),
            ).fetchone() is not None
    return detail


def require_exception(database, actor, kind, row, restriction, payload):
    """Require a grant or a CEO work note for the restriction still in effect."""
    scope = restriction.get("scope")
    grant = approved(database, actor, kind, scope, lock=True) if scope and actor["role"] == "employee" else None
    if grant:
        return grant, None
    detail = describe(database, actor, kind, row, restriction)
    override = payload.get("lockOverride")
    if (detail.get("challenge") and isinstance(override, dict)
            and override.get("challenge") == detail["challenge"] and service._text(override.get("note"))):
        return None, {**detail, "note": service._text(override["note"])}
    raise service.WorkflowError(restriction["message"], 409, restriction["code"], detail)


def request(database, row, actor, kind, payload):
    if actor["role"] != "employee":
        raise service.WorkflowError("Only employees can submit these requests.", 403, "forbidden")
    reason = service._required(payload.get("reason") or payload.get("note"), "Enter a reason for this approval request.")
    assignment = None
    if kind == "reopen":
        if row["assignee_user_id"] != actor["id"]:
            raise service.WorkflowError("Only the assigned employee can request reopening.", 403, "forbidden")
        if row["status"] != "Completed":
            raise service.WorkflowError("Only a completed assignment can be submitted for reopening.", 409, "invalid_transition")
        deadline = service._employee_reopen_deadline(row)
        if deadline and tenant_today() <= deadline:
            raise service.WorkflowError("You can reopen this task directly within 3 working days.", 409, "reopen_still_allowed")
        scope = f"{row['id']}:{row['completed_at']}"
    elif kind == "revaluation":
        if row["report_group"] not in {"valuation", "revaluation"} or row["status"] not in {"Completed", "Closed"}:
            raise service.WorkflowError("Select a Completed or Closed valuation.")
        restriction = report_locks.valuation_lock(database, row["id"])
        if not restriction:
            raise service.WorkflowError("This valuation is already eligible for revaluation.", 409, "approval_not_needed")
        scope = restriction["scope"]
    elif kind == "progress":
        assigned = service._date(payload.get("assignedDate"), "Select a valid assigned date.")
        if (row["report_group"] != "estimation" or row["status"] not in {"Completed", "Closed"}
                or not row.get("report_generated_at") or not row.get("latest_artifact_id")):
            raise service.WorkflowError("Select a finalized estimation report.")
        restriction = report_locks.progress_lock(database, row, assigned)
        if not restriction:
            raise service.WorkflowError("This estimate is already eligible for Progress.", 409, "approval_not_needed")
        if restriction["code"] == "estimation_locked":
            raise service.WorkflowError(restriction["message"], 409, restriction["code"])
        if database.execute(
            "SELECT 1 FROM app.tasks WHERE linked_estimation_task_id = %s AND report_group = 'progress' "
            "AND assigned_date = %s AND status <> 'Cancelled'",
            (row["id"], assigned),
        ).fetchone():
            raise service.WorkflowError("A Progress task already exists for this estimation and assigned date.", 409, "duplicate")
        scope = restriction["scope"]
        assignment = {"assignedDate": assigned.isoformat()}
    elif kind == "estimation":
        code = service._required(payload.get("institutionCode"), "Select an institution.")
        branch = service._required(payload.get("branch"), "Enter the branch.")
        customer = service._required(payload.get("customerName"), "Enter the applicant.")
        brief = service._required(payload.get("propertyBrief"), "Enter the property and scope.")
        recent = report_locks.recent_estimate(database, code, branch, customer, brief)
        if not recent or recent[0]["id"] != row["id"]:
            raise service.WorkflowError("The matching estimate changed. Check eligibility again.", 409, "approval_not_needed")
        scope = f"{row['id']}:{report_locks.estimate_scope(code, branch, customer, brief)}"
        assignment = {"institutionCode": code.upper(), "branch": branch, "customerName": customer, "propertyBrief": brief}
    else:
        raise service.WorkflowError("Select a valid approval request.")

    draft = None
    if kind != "reopen":
        saved = {key: payload[key] for key in ("assignedDate", "dueDate", "priority", "assignee", "initialNote")
                 if isinstance(payload.get(key), str)}
        draft = {**saved, **(assignment or {})}
    request_id = uuid.uuid4()
    inserted = database.execute(
        """
        INSERT INTO app.workflow_approvals (id, source_task_id, requester_id, kind, scope_key, reason, assignment_draft)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (requester_id, kind, scope_key)
        WHERE status IN ('pending', 'approved') AND used_at IS NULL
        DO NOTHING RETURNING id
        """,
        (request_id, row["id"], actor["id"], kind, scope, reason, Jsonb(draft) if draft is not None else None),
    ).fetchone()
    if not inserted:
        raise service.WorkflowError("There is already a pending request or an unused approval for this action.", 409, "request_exists")
    message = f"Reopen requested from CEO (K. Sivaprasad): {reason}" if kind == "reopen" else f"{LABELS[kind]} requested: {reason}"
    service._activity(database, row["id"], actor, "note", message,
                      {"approvalId": str(request_id), "requestType": kind, "assignment": assignment},
                      notification="reopen_request" if kind == "reopen" else None)
    return str(request_id)


def create(payload, session):
    actor = service._actor(session)
    service._require_writable_actor(actor)
    task_code = service._required(payload.get("taskId"), "Select a source assignment.")
    with service.connection() as database:
        row = service._task_row(database, task_code, lock=True)
        return request(database, row, actor, payload.get("kind"), payload)


def decide(task_code, payload, session):
    actor = service._actor(session)
    service._require_writable_actor(actor)
    if actor["role"] != "father":
        raise service.WorkflowError("Only a writable CEO can decide an approval request.", 403, "forbidden")
    comment = service._required(payload.get("comment"), "Enter a decision comment.")
    decision = payload.get("decision")
    if decision not in ("approved", "rejected"):
        raise service.WorkflowError("Select Approve or Reject.")
    try:
        request_id = uuid.UUID(str(payload.get("approvalId")))
    except (ValueError, TypeError) as error:
        raise service.WorkflowError("Select a valid approval request.") from error

    def action(database, row, actor, values):
        approval = database.execute(
            "SELECT * FROM app.workflow_approvals WHERE id = %s AND source_task_id = %s FOR UPDATE",
            (request_id, row["id"]),
        ).fetchone()
        if not approval or approval["status"] != "pending":
            raise service.WorkflowError("This request is no longer pending.", 409, "request_resolved")
        if decision == "approved" and approval["kind"] == "reopen":
            if (row["status"] != "Completed" or row["assignee_user_id"] != approval["requester_id"]
                    or approval["scope_key"] != f"{row['id']}:{row['completed_at']}"):
                raise service.WorkflowError("This assignment changed. Review its current state before deciding.", 409, "request_stale")
            service._perform_reopen(database, row, actor, comment)

        database.execute(
            "UPDATE app.workflow_approvals SET status = %s, decision_comment = %s, decided_by = %s, decided_at = NOW(), "
            "used_at = CASE WHEN kind = 'reopen' AND %s = 'approved' THEN NOW() ELSE NULL END WHERE id = %s",
            (decision, comment, actor["id"], decision, request_id),
        )
        service._activity(database, row["id"], actor, "note",
                          f"{LABELS[approval['kind']]} {decision}: {comment}", {"approvalId": str(request_id)},
                          notification="approval_decision", recipient_id=approval["requester_id"])

    return service._mutate(task_code, payload, session, action)


def list_for(session, options):
    actor = service._actor(session)
    if actor["read_only"]:
        return {"items": [], "pending": 0, "hasMore": False}
    ceo = actor["role"] == "father"
    offset = service._bounded_integer(options.get("offset"), 0, 0, 10000, "Use a valid approval page offset.")
    task_code = service._text(options.get("task"))
    try:
        selected = uuid.UUID(str(options.get("selected")))
    except (ValueError, TypeError):
        selected = None
    ready = "(r.status = 'approved' AND r.used_at IS NULL AND r.kind <> 'reopen' AND (r.kind <> 'progress' OR t.completion_blocked_at IS NULL))"
    unseen = "(r.status <> 'pending' AND r.decision_seen_at IS NULL AND (r.used_at IS NULL OR r.kind = 'reopen'))"
    clauses = []
    params = []
    group = options.get("group")
    request_id = options.get("request")
    if ceo:
        if not task_code and not request_id:
            clauses.append("r.status <> 'pending'" if group == "reviewed" else "r.status = 'pending'")
    else:
        clauses.append("r.requester_id = %s")
        params.append(actor["id"])
    if task_code:
        clauses.append("t.task_code = %s")
        params.append(task_code)
    if not ceo:
        if group == "attention":
            clauses.append(f"({ready} OR {unseen})")
        elif group == "ready":
            clauses.append(ready)
        elif group == "waiting":
            clauses.append("r.status = 'pending'")
        elif group == "history":
            clauses.append(f"(r.status <> 'pending' AND NOT {ready})")
    if request_id:
        clauses.append("r.id::text = %s")
        params.append(request_id)
    where = " WHERE " + " AND ".join(clauses)
    with service.connection(autocommit=True) as database:
        ready_count = new_count = 0
        if ceo:
            pending = database.execute(
                """
                SELECT (SELECT count(*) FROM app.workflow_approvals WHERE status = 'pending')
                     + (SELECT count(*) FROM app.tasks WHERE status = 'On Hold' AND hold_reason = 'Awaiting Review') AS total
                """
            ).fetchone()["total"]
        else:
            counts = database.execute(f"""
                SELECT count(*) FILTER (WHERE {ready}) AS ready,
                       count(*) FILTER (WHERE {unseen} AND NOT {ready}) AS new
                FROM app.workflow_approvals r JOIN app.tasks t ON t.id=r.source_task_id
                WHERE r.requester_id=%s""", (actor["id"],)).fetchone()
            ready_count, new_count = counts["ready"], counts["new"]
            pending = ready_count + new_count

        select = """
            SELECT r.id, r.kind, r.reason, r.status, r.created_at, r.decision_comment, r.used_at,
                   COALESCE(r.decided_at,r.created_at) AS changed_at, r.decision_seen_at,
                   (SELECT task_code FROM app.tasks WHERE id=r.result_task_id) AS result_code,
                   (r.kind='progress' AND t.completion_blocked_at IS NOT NULL) AS blocked,
                   requester.display_name AS requester, t.task_code, t.customer_name,
                   COALESCE(r.assignment_draft, (SELECT a.details -> 'assignment' FROM app.task_activities a
                    WHERE a.task_id = t.id AND a.details ->> 'approvalId' = r.id::text
                      AND a.details ? 'assignment' LIMIT 1)) AS assignment
            FROM app.workflow_approvals r JOIN app.tasks t ON t.id = r.source_task_id
            JOIN auth.users requester ON requester.id = r.requester_id
        """
        if ceo and not task_code and not request_id and group != "reviewed":
            select += where + """
            UNION ALL
            SELECT t.id, 'review', 'Awaiting CEO review', 'pending', t.updated_at, NULL, NULL, t.updated_at, NULL, NULL, FALSE,
                   t.assignee_name_snapshot, t.task_code, t.customer_name, NULL
            FROM app.tasks t WHERE t.status = 'On Hold' AND t.hold_reason = 'Awaiting Review'
            """
            where = ""

        order = "changed_at DESC, id DESC"
        if task_code:
            order = "(r.id = %s) DESC NULLS LAST, (r.status = 'pending') DESC, r.created_at DESC, r.id DESC"
            params.append(selected)
        rows = database.execute(select + where + " ORDER BY " + order + " LIMIT 21 OFFSET %s",
                                (*params, offset)).fetchall()
    return {
        "pending": pending, "ready": ready_count, "new": new_count, "hasMore": len(rows) > 20,
        "items": [{
            "id": str(row["id"]), "kind": row["kind"], "label": LABELS.get(row["kind"], "Awaiting CEO review"),
            "reason": row["reason"], "status": row["status"], "createdAt": row["created_at"].isoformat(),
            "changedAt": row["changed_at"].isoformat(), "seen": bool(row["decision_seen_at"]),
            "resultTask": row["result_code"], "blocked": row["blocked"], "comment": row["decision_comment"], "used": bool(row["used_at"]),
            "requester": row["requester"], "taskId": row["task_code"], "customer": row["customer_name"],
            "assignment": row["assignment"],
        } for row in rows[:20]],
    }



def mark_decision_seen(session, payload):
    actor = service._actor(session)
    if actor["role"] != "employee" or actor["read_only"]:
        raise service.WorkflowError("Only the requester can acknowledge a decision.", 403, "forbidden")
    with service.connection() as database:
        database.execute("""
            UPDATE app.workflow_approvals SET decision_seen_at=NOW()
            WHERE id::text=%s AND requester_id=%s AND status <> 'pending' AND decision_seen_at IS NULL
            """, (service._text(payload.get("id")), actor["id"]))
