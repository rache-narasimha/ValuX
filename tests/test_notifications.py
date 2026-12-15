"""Notification recipients, transactional delivery and per-user read isolation."""

import uuid
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from backend.app.auth.config import DATABASE_URL
from backend.app.business_time import tenant_today
from backend.app.workflow import notifications, payment_activity, service


database = psycopg.connect(DATABASE_URL, row_factory=dict_row)
original = service.connection
original_notifications = notifications.connection


@contextmanager
def shared_connection(*_args, **_kwargs):
    yield database


service.connection = notifications.connection = shared_connection
suffix = uuid.uuid4().hex[:10]
users = []
try:
    for index, role in enumerate(("father", "father", "employee", "employee")):
        user = {"user_id": uuid.uuid4(), "display_name": f"Notification QA {suffix} {index}", "role": role, "login_id": f"nq{suffix}{index}"}
        database.execute("INSERT INTO auth.users (id,user_id,display_name,role,status,password_hash) VALUES (%s,%s,%s,%s,'active','test-only')", (user["user_id"], user["login_id"], user["display_name"], role))
        users.append(user)
    ceo, other_ceo, employee, other_employee = users
    payload = {"institutionCode": "CANARA", "branch": "Notification QA", "customerName": "Notification " + suffix,
               "propertyBrief": "Unique notification test " + suffix, "reportKey": "valuation-general", "assignee": "",
               "priority": "Normal", "assignedDate": tenant_today().isoformat(), "dueDate": tenant_today().isoformat()}
    task = service.create_task(payload, ceo)
    internal = uuid.UUID(task["internalId"])
    def recipients(event):
        return {row["recipient_user_id"] for row in database.execute("SELECT recipient_user_id FROM app.notifications WHERE task_id=%s AND event_type=%s", (internal, event))}
    active = {row["id"] for row in database.execute("SELECT id FROM auth.users WHERE status='active' AND id<>%s", (ceo["user_id"],))}
    assert recipients("unassigned") == active
    task = service.assign(task["id"], {"version": task["version"], "assignee": employee["login_id"], "note": "Assigned"}, ceo)
    assert recipients("assigned") == {employee["user_id"]}
    task = service.put_on_hold(task["id"], {"version": task["version"], "reason": "Awaiting Documents", "note": "Pending"}, employee)
    assert {ceo["user_id"], other_ceo["user_id"]} <= recipients("hold")
    count = database.execute("SELECT COUNT(*) AS n FROM app.notifications WHERE task_id=%s", (internal,)).fetchone()["n"]
    task = service.put_on_hold(task["id"], {"version": task["version"], "reason": "Awaiting Review", "note": "Reason changed"}, employee)
    assert database.execute("SELECT COUNT(*) AS n FROM app.notifications WHERE task_id=%s", (internal,)).fetchone()["n"] == count
    payment = {"version": task["version"], "estimated": 1000, "received": 0}
    task = service.update_payment(task["id"], payment, ceo)
    assert {other_ceo["user_id"], employee["user_id"]} <= recipients("payment")
    assert other_employee["user_id"] not in recipients("payment")
    count = database.execute("SELECT COUNT(*) AS n FROM app.notifications WHERE task_id=%s", (internal,)).fetchone()["n"]
    task = service.update_payment(task["id"], {**payment, "version": task["version"]}, ceo)
    assert database.execute("SELECT COUNT(*) AS n FROM app.notifications WHERE task_id=%s", (internal,)).fetchone()["n"] == count
    for event in ("completed", "closed"):
        service._activity(database, internal, service._actor(employee), "status", "QA " + event, notification=event)
        assert employee["user_id"] not in recipients(event) and ceo["user_id"] in recipients(event)
    database.execute("UPDATE app.tasks SET status = 'Completed', hold_reason = NULL, completed_at = NOW() - INTERVAL '10 days' WHERE id = %s", (internal,))
    service.request_reopen(task["id"], {"version": task["version"], "note": "Need CEO reopen"}, employee)
    req_recipients = recipients("reopen_request")
    assert {ceo["user_id"], other_ceo["user_id"]} <= req_recipients
    assert employee["user_id"] not in req_recipients and other_employee["user_id"] not in req_recipients
    response = notifications.list_for(employee, {})
    assert response["unread"] > 0 and len(response["items"]) <= 20
    target = response["items"][0]["id"]
    before = response["unread"]
    notifications.mark_read(other_employee, {"id": target})
    assert notifications.list_for(employee, {})["unread"] == before
    notifications.mark_read(employee, {"id": target})
    assert notifications.list_for(employee, {})["unread"] == before - 1
    shown = [item["id"] for item in response["items"][1:3]]
    assert len(shown) == 2
    notifications.mark_read(other_employee, {"ids": shown})
    assert notifications.list_for(employee, {})["unread"] == before - 1
    notifications.mark_read(employee, {"ids": shown})
    notifications.mark_read(employee, {"ids": shown})
    remaining = notifications.list_for(employee, {})
    assert remaining["unread"] == before - 1 - len(shown)
    assert all(item["read"] == (item["id"] in {target, *shown}) for item in remaining["items"])
    notifications.mark_read(employee, {"all": True})
    assert notifications.list_for(employee, {})["unread"] == 0

    # Legacy employee notifications must be projected against the current assignee.
    database.execute("UPDATE app.tasks SET status='In Progress', completed_at=NULL WHERE id=%s", (internal,))
    task = service.get_task(task["id"])
    task = service.update_payment(task["id"], {
        **payment, "version": task["version"], "received": 250, "note": "Fee discussed: 250 received.",
    }, ceo)
    service._activity(database, internal, service._actor(ceo), "status",
                      payment_activity.SETTLED_CLOSURE, notification="closed")
    legacy_message = "Payment updated: Pending; outstanding ₹123.00."
    legacy_note = "Client expects to settle the ₹123 balance on Wednesday."
    for event, message in (("payment", legacy_message), ("note", legacy_note)):
        database.execute(
            "INSERT INTO app.task_activities (id,task_id,event_type,actor_user_id,actor_name_snapshot,message,created_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,NOW()-INTERVAL '1 day')",
            (uuid.uuid4(), internal, event, ceo["user_id"], ceo["display_name"], message),
        )
    own_view = notifications.list_for(employee, {})
    assert own_view["unread"] == 2
    assert any(item["event"] == "payment" and "750.00" in item["message"] for item in own_view["items"])
    assert any(item["event"] == "closed" and "payment settlement" in item["message"] for item in own_view["items"])

    task = service.assign(task["id"], {"version": task["version"], "assignee": other_employee["login_id"], "note": "Transferred"}, ceo)
    former_view = notifications.list_for(employee, {})
    assert former_view["unread"] == 1
    assert all(item["event"] != "payment" for item in former_view["items"])
    assert any(item["event"] == "closed" and item["message"] == "Request closed." for item in former_view["items"])
    assert any(item["event"] == "assigned" for item in former_view["items"])
    assert any(item["event"] == "payment" and "750.00" in item["message"] for item in notifications.list_for(other_ceo, {})["items"])

    history = service.get_task(task["id"], session=employee)["activity"]
    assert all(item["type"] != "payment" and not (item["details"] or {}).get("paymentNote") for item in history)
    assert not any("Fee discussed" in item["text"] or "CEO updated estimated fee" in item["text"] for item in history)
    assert not any(item["text"] == legacy_note for item in history)
    assert any(item["text"] == "Request closed." for item in history)
    assert any(item["text"] == "Assigned" for item in history)
    for viewer in (other_employee, ceo, {**other_ceo, "read_only": True}):
        history = service.get_task(task["id"], session=viewer)["activity"]
        assert any(item["type"] == "payment" and "750.00" in item["text"] for item in history)
        assert any(item["text"] == "Fee discussed: 250 received." for item in history)
        assert any(item["text"] == legacy_note for item in history)

    # Header assignment attention matches unacknowledged assignments/transfers cleanly and excludes Monitor / self-created tasks.
    assert notifications.list_for(other_employee, {})["unacknowledgedAssignments"]["count"] >= 1
    assert notifications.list_for(other_employee, {})["unacknowledgedAssignments"]["taskCode"] == task["id"]
    assert notifications.list_for({**other_ceo, "read_only": True}, {})["unacknowledgedAssignments"]["count"] == 0
    assert service.get_task(task["id"], session=other_employee)["requiresAssigneeAck"] is True
    assert service.get_task(task["id"], session=ceo)["requiresAssigneeAck"] is False
    assert service.get_task(task["id"], session={**other_ceo, "read_only": True})["requiresAssigneeAck"] is False
    listed_for_emp = service.list_tasks({"assignedToMe": "1", "status": "In Progress", "limit": 50}, other_employee)["items"]
    assert next(item for item in listed_for_emp if item["id"] == task["id"])["requiresAssigneeAck"] is True
    service.add_note(task["id"], {"version": task["version"], "note": "Acknowledged transfer."}, other_employee)
    assert service.get_task(task["id"], session=other_employee)["requiresAssigneeAck"] is False
    assert all(
        item["task_code"] != task["id"]
        for item in notifications.unacknowledged_assignments(database, recipient_id=other_employee["user_id"])
    )
    self_created = service.create_task({
        "institutionCode": "CANARA", "branch": "Self Header", "customerName": "Self Att",
        "propertyBrief": "Plot", "reportKey": "valuation-general",
        "assignee": employee["login_id"], "initialNote": "Self assigned", "priority": "Normal",
        "assignedDate": tenant_today().isoformat(), "dueDate": tenant_today().isoformat(),
    }, employee)
    assert all(
        item["task_code"] != self_created["id"]
        for item in notifications.unacknowledged_assignments(database, recipient_id=employee["user_id"])
    )

    # A failed transaction must roll back notification and task history together.
    database.execute("SAVEPOINT notification_rollback")
    service._activity(database, internal, service._actor(employee), "status", "Rolled back", notification="completed")
    database.execute("ROLLBACK TO SAVEPOINT notification_rollback")
    assert not database.execute("SELECT 1 FROM app.task_activities WHERE task_id=%s AND message='Rolled back'", (internal,)).fetchone()
    print("PASS: notification recipients, self exclusion, no-op suppression, read isolation and transactional rollback")
finally:
    database.rollback()
    database.close()
    service.connection = original
    notifications.connection = original_notifications
