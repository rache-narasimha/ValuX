"""Durable per-recipient notifications, written with their task activity."""

import uuid

from ..auth.database import connection
from ..auth.models import AuthError
from .payment_activity import public_closure_message


def record(database, task_id, activity_id, actor_id, event, *, recipient_id=None):
    task = database.execute("SELECT assignee_user_id FROM app.tasks WHERE id = %s", (task_id,)).fetchone()
    assignee = task["assignee_user_id"]
    recipients = database.execute(
        "SELECT id FROM auth.users WHERE status = 'active' AND id <> %s AND "
        "(id = %s OR %s = 'unassigned' OR (%s IN ('assigned', 'ceo_edit') AND id = %s) OR "
        "(%s IN ('hold', 'reopen_request') AND role = 'father') OR "
        "(%s = 'employee_cancelled' AND role = 'father' AND NOT read_only) OR "
        "(%s IN ('payment', 'completed', 'closed') AND (role = 'father' OR id = %s)))",
        (actor_id, recipient_id, event, event, assignee, event, event, event, assignee),
    ).fetchall()
    for recipient in recipients:
        database.execute(
            "INSERT INTO app.notifications (id, recipient_user_id, task_id, activity_id, event_type) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (recipient_user_id, activity_id) DO NOTHING",
            (uuid.uuid4(), recipient["id"], task_id, activity_id, event),
        )
    if event == "approval_decision":
        database.execute(
            """
            INSERT INTO app.notifications (id, recipient_user_id, task_id, activity_id, event_type, read_at)
            VALUES (%s, %s, %s, %s, %s, NOW()) ON CONFLICT (recipient_user_id, activity_id) DO NOTHING
            """, (uuid.uuid4(), actor_id, task_id, activity_id, event),
        )


UNACKNOWLEDGED_TASK_CONDITION_SQL = """(
            (
                latest_assign.event_type = 'assignment'
                AND LEFT(latest_assign.message, 22) = 'Task transferred from '
                AND NOT EXISTS (
                    SELECT 1
                    FROM app.task_activities ack
                    WHERE ack.task_id = t.id
                      AND ack.actor_user_id = t.assignee_user_id
                      AND ack.event_type IN ('note', 'report')
                      AND ack.seq > latest_assign.seq
                )
            )
            OR (
                NOT (latest_assign.event_type = 'assignment' AND LEFT(latest_assign.message, 22) = 'Task transferred from ')
                AND (
                    (p.estimated_fee IS NULL AND p.agreed_fee IS NULL)
                    OR (
                        NOT EXISTS (
                            SELECT 1
                            FROM app.task_activities ack
                            WHERE ack.task_id = t.id
                              AND ack.actor_user_id = t.assignee_user_id
                              AND ack.event_type IN ('payment', 'note', 'hold', 'report')
                              AND ack.seq > latest_assign.seq
                        )
                        AND NOT EXISTS (
                            SELECT 1
                            FROM app.report_drafts rd
                            WHERE rd.task_id = t.id
                              AND rd.updated_by_user_id = t.assignee_user_id
                              AND rd.updated_at >= latest_assign.created_at
                        )
                    )
                )
            )
        )"""


def unacknowledged_assignments(database, *, recipient_id=None, active_opted_in_only: bool = False):
    """Return In Progress assignments/transfers awaiting assignee acknowledgement."""
    conditions = [
        "t.status = 'In Progress'",
        "t.assignee_user_id IS NOT NULL",
        "u.status = 'active'",
        "NOT COALESCE(u.read_only, FALSE)",
        "latest_assign.actor_user_id IS DISTINCT FROM t.assignee_user_id",
        UNACKNOWLEDGED_TASK_CONDITION_SQL,
    ]
    params: list = []
    if recipient_id is not None:
        conditions.append("t.assignee_user_id = %s")
        params.append(recipient_id)
    contact_join = "JOIN" if active_opted_in_only else "LEFT JOIN"
    if active_opted_in_only:
        conditions.append("c.opted_in_at IS NOT NULL")
        conditions.append("(c.opted_out_at IS NULL OR c.opted_in_at > c.opted_out_at)")
    where_clause = " AND ".join(conditions)
    return database.execute(
        f"""
        SELECT t.id AS task_id,
               t.task_code,
               t.customer_name,
               latest_assign.id AS activity_id,
               t.assignee_user_id AS recipient_id,
               c.revision AS contact_revision
        FROM app.tasks t
        JOIN auth.users u ON u.id = t.assignee_user_id
        {contact_join} app.whatsapp_contacts c ON c.user_id = t.assignee_user_id
        LEFT JOIN app.task_payments p ON p.task_id = t.id
        JOIN LATERAL (
            SELECT a.id, a.seq, a.event_type, a.actor_user_id, a.message, a.created_at
            FROM app.task_activities a
            WHERE a.task_id = t.id
              AND a.event_type IN ('created', 'assignment')
            ORDER BY a.seq DESC
            LIMIT 1
        ) latest_assign ON TRUE
        WHERE {where_clause}
        ORDER BY latest_assign.seq DESC, t.id ASC
        """,
        tuple(params),
    ).fetchall()


def list_for(session, options):
    try:
        offset = max(0, min(10000, int(options.get("offset", 0))))
    except (ValueError, TypeError) as error:
        raise AuthError("Invalid notification page.") from error
    visible = "n.recipient_user_id = %s AND n.event_type <> 'approval_decision'"
    viewer_id = session["user_id"]
    params = (viewer_id,)
    employee = session["role"] == "employee"
    if employee:
        visible += " AND (n.event_type <> 'payment' OR t.assignee_user_id = %s)"
        params += (viewer_id,)
    if session["role"] == "father" and not session.get("read_only"):
        visible += """
            AND NOT (n.event_type = 'reopen_request' AND a.details ? 'approvalId')
            AND NOT (n.event_type = 'hold' AND a.message = 'Task placed on hold: Awaiting Review.')
        """
    sources = """
        FROM app.notifications n
        JOIN app.tasks t ON t.id = n.task_id JOIN app.task_activities a ON a.id = n.activity_id
    """
    with connection() as database:
        unread = database.execute(
            f"SELECT COUNT(*) AS count {sources} WHERE {visible} AND n.read_at IS NULL",
            params,
        ).fetchone()["count"]
        rows = database.execute(
            "SELECT n.id, n.read_at, n.created_at, n.event_type, t.task_code, t.customer_name, t.report_key, t.assignee_user_id, "
            f"a.message, a.actor_name_snapshot {sources} "
            f"WHERE {visible} ORDER BY n.created_at DESC, n.id DESC LIMIT 21 OFFSET %s",
            (*params, offset),
        ).fetchall()
        pending_assignments = (
            unacknowledged_assignments(database, recipient_id=viewer_id)
            if offset == 0 and not session.get("read_only")
            else []
        )
    response = {"unread": unread, "hasMore": len(rows) > 20, "items": [
        {"id": str(row["id"]), "read": bool(row["read_at"]), "createdAt": row["created_at"].isoformat(),
         "taskCode": row["task_code"], "customer": row["customer_name"], "reportKey": row["report_key"],
         "message": public_closure_message(row["message"])
         if employee and str(row["assignee_user_id"]) != str(viewer_id) and row["event_type"] == "closed"
         else row["message"],
         "actor": row["actor_name_snapshot"], "event": row["event_type"]}
        for row in rows[:20]
    ]}
    if offset == 0:
        first_pending = pending_assignments[0] if pending_assignments else None
        response["unacknowledgedAssignments"] = {
            "count": len(pending_assignments),
            "taskCode": first_pending["task_code"] if first_pending else "",
            "customer": first_pending["customer_name"] if first_pending else "",
        }
    return response


def mark_read(session, payload):
    identifiers = payload.get("ids")
    if identifiers is not None:
        if not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 100:
            raise AuthError("Select between 1 and 100 notifications to mark as read.")
        try:
            identifiers = [uuid.UUID(str(value)) for value in identifiers]
        except (ValueError, TypeError) as error:
            raise AuthError("Invalid notification.") from error
        with connection() as database:
            database.execute(
                "UPDATE app.notifications SET read_at = NOW() "
                "WHERE recipient_user_id = %s AND read_at IS NULL AND id = ANY(%s::uuid[])",
                (session["user_id"], identifiers),
            )
        return

    identifier = payload.get("id")
    if identifier is not None:
        try:
            identifier = uuid.UUID(str(identifier))
        except (ValueError, TypeError) as error:
            raise AuthError("Invalid notification.") from error
    elif payload.get("all") is not True:
        raise AuthError("Select a notification to mark as read.")
    with connection() as database:
        database.execute(
            "UPDATE app.notifications SET read_at = NOW() WHERE recipient_user_id = %s AND read_at IS NULL "
            "AND (%s::uuid IS NULL OR id = %s)", (session["user_id"], identifier, identifier),
        )
