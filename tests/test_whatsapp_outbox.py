"""Transactional assignment alerts, privacy, retries and signed opt-out."""

import hmac
import json
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from fastapi import Request

from backend.app.auth import security
from backend.app.auth.database import connection
from backend.app.business_time import tenant_today
from backend.app.web import handler
from backend.app.whatsapp import config, contacts, outbox, provider, webhook
from backend.app.workflow import service


def run(database):
    @contextmanager
    def transactional_connection(*_args, **_kwargs):
        yield database

    suffix = uuid.uuid4().hex[:8]
    users = []
    for index, role in enumerate(("father", "employee", "employee")):
        user = {"user_id": uuid.uuid4(), "display_name": f"WhatsApp fixture {index}", "role": role, "login_id": f"wa{suffix}{index}"}
        database.execute(
            "INSERT INTO auth.users (id,user_id,display_name,role,status,password_hash) "
            "VALUES (%s,%s,%s,%s,'active','fixture-only')",
            (user["user_id"], user["login_id"], user["display_name"], role),
        )
        users.append(user)
    ceo, employee, other = users
    numbers = {employee["user_id"]: "+12025550142", other["user_id"]: "+12025550143"}
    for user, number in numbers.items():
        database.execute(
            "INSERT INTO app.whatsapp_contacts(user_id,phone_key,phone_encrypted,revision,opted_in_at,consent_version) "
            "VALUES(%s,%s,%s,%s,NOW(),%s)",
            (user, contacts._digest("number", number), security.encrypt_secret(number), uuid.uuid4(), config.CONSENT_VERSION),
        )

    def queue():
        return database.execute(
            "SELECT id, recipient_id, status, attempt_count FROM app.whatsapp_outbox WHERE task_id=%s ORDER BY id",
            (task_id,),
        ).fetchall()

    calls = []

    def capture(number, values, reference):
        calls.append((number, values, reference))
        return "mock-test-" + uuid.uuid4().hex

    assert outbox._message({
        "report_key": "valuation-general", "report_group": "valuation",
        "customer_name": "A", "institution_name_snapshot": "Bank", "branch": "Branch",
        "assigned_date": tenant_today(), "due_date": tenant_today(),
    })[-1] == "•••"

    with patch.object(config, "MODE", "mock"), patch.object(service, "connection", transactional_connection), \
            patch.object(outbox, "connection", transactional_connection), patch.object(webhook, "connection", transactional_connection), \
            patch.object(provider, "send_assignment", side_effect=capture) as send:
        # Self-created/self-assigned task never generates a WhatsApp alert.
        self_task = service.create_task({
            "institutionCode": "CANARA", "branch": "Self Branch", "customerName": "Self Applicant " + suffix,
            "propertyBrief": "Self plot " + suffix, "reportKey": "valuation-general",
            "assignee": employee["login_id"], "initialNote": "Self assigned",
            "priority": "Normal", "assignedDate": tenant_today().isoformat(), "dueDate": tenant_today().isoformat(),
        }, employee)
        assert outbox.dispatch(reminder_slot="2026-12-15:midday") == 0 and not calls
        service.cancel(self_task["id"], {"version": self_task["version"], "reason": "Created by Mistake", "note": "Cleanup"}, ceo)

        # CEO assigns task to employee -> not queued immediately; sent on midday sweep and repeated afternoon until acknowledged.
        task = service.create_task({
            "institutionCode": "CANARA", "branch": "Fixture Branch", "customerName": "Synthetic Applicant " + suffix,
            "propertyBrief": "Private fixture address " + suffix, "reportKey": "valuation-general",
            "assignee": employee["login_id"], "initialNote": "Test assignment",
            "priority": "Normal", "assignedDate": tenant_today().isoformat(), "dueDate": tenant_today().isoformat(),
        }, ceo)
        task_id = uuid.UUID(task["internalId"])
        assert len(queue()) == 0 and not calls and task["requiresTransferAck"] is False

        # Midday check sends once; calling again in the same midday slot does not duplicate.
        assert outbox.dispatch(reminder_slot="2026-12-15:midday") == 1
        assert outbox.dispatch(reminder_slot="2026-12-15:midday") == 0
        # Afternoon check repeats while still unacknowledged.
        assert outbox.dispatch(reminder_slot="2026-12-15:afternoon") == 1
        assert len(calls) == 2

        # CEO setting estimated fee on the employee's behalf still leaves the employee unacknowledged until employee acts.
        task = service.update_payment(task["id"], {"version": task["version"], "estimated": 5000}, ceo)
        assert outbox.dispatch(reminder_slot="2026-12-16:midday") == 1

        # Once the assigned employee updates payment (acknowledges), alerts stop.
        task = service.update_payment(task["id"], {"version": task["version"], "agreed": 4500}, employee)
        assert outbox.dispatch(reminder_slot="2026-12-16:afternoon") == 0

        # Transferring to another employee mandates a post-transfer work note before acknowledgment.
        task = service.assign(task["id"], {"version": task["version"], "assignee": other["login_id"], "note": "Transferred"}, ceo)
        assert task["requiresTransferAck"] is True
        calls.clear()
        send.side_effect = provider.DeliveryError("retry")
        assert outbox.dispatch(reminder_slot="2026-12-17:midday") == 1
        assert outbox.dispatch(reminder_slot="2026-12-17:midday", include_scheduled=False) == 0
        current = next(item for item in queue() if item["status"] == "queued")
        database.execute("UPDATE app.whatsapp_outbox SET next_attempt_at=NOW() WHERE id=%s", (current["id"],))
        send.side_effect = capture
        assert outbox.dispatch(reminder_slot="2026-12-17:midday", include_scheduled=False) == 1
        number, body, reference = calls[0]
        assert number == numbers[other["user_id"]] and reference == str(current["id"])
        assert body[-1] == "S•••" and "Fixture Branch" in body[1] and len(body) == 5
        assert not any("Applicant" in value or "Private fixture address" in value or suffix in value for value in body)
        assert outbox.task_reference(reference, employee["user_id"]) is None
        assert outbox.task_reference(reference, other["user_id"]) == task["id"]
        alert_path = f"/alerts/assignment/{reference}"
        request = Request({"type": "http", "method": "GET", "path": alert_path, "query_string": b"", "headers": []})
        with patch.object(handler.auth_routes, "require_full_session", return_value=other):
            response = handler.Handler(request).dispatch()
            assert response.headers["location"] == f"/tasks/detail?id={quote(task['id'], safe='')}"
        with patch.object(handler.auth_routes, "require_full_session", return_value=employee):
            assert handler.Handler(request).dispatch().status_code == 404

        # Transfer still repeats at afternoon until new assignee adds an acknowledgement work note.
        assert outbox.dispatch(reminder_slot="2026-12-17:afternoon") == 1
        task = service.add_note(task["id"], {"version": task["version"], "note": "Acknowledged transfer."}, other)
        assert task["requiresTransferAck"] is False
        assert outbox.dispatch(reminder_slot="2026-12-18:midday") == 0

        # Transfer back to employee leaves a queued pending row that STOP webhook must cancel immediately.
        task = service.assign(task["id"], {"version": task["version"], "assignee": employee["login_id"], "note": "Transferred back"}, ceo)
        outbox.queue_unacknowledged_reminders(database, reminder_slot="2026-12-18:afternoon")
        pending = next(item for item in queue() if item["status"] == "queued")

        event = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "123456"},
            "messages": [{"from": numbers[employee["user_id"]][1:], "type": "text", "text": {"body": "STOP"}}],
        }}]}]}
        raw = json.dumps(event).encode()

        class Callback:
            def __init__(self, signature):
                self.headers = {"Content-Length": str(len(raw)), "X-Hub-Signature-256": signature}
                self.status = None

            def read_body(self, _length):
                return raw

            def send_error(self, status):
                self.status = status

            def send_json(self, _body):
                self.status = 200

        with patch.multiple(config, MODE="live", APP_SECRET="local-test-secret", SENDER_ID="123456"), \
                patch.object(provider, "send_opt_out_confirmation") as ack:
            ack.side_effect = [provider.DeliveryError("failed"), "wamid.stop-ack"]
            bad = Callback("sha256=incorrect")
            webhook.receive_callback(bad)
            assert bad.status == 403 and any(item["status"] == "queued" for item in queue())
            valid = Callback("sha256=" + hmac.digest(b"local-test-secret", raw, "sha256").hex())
            webhook.receive_callback(valid)
            assert valid.status == 200
            assert ack.call_count == 1 and ack.call_args[0][0] == numbers[employee["user_id"]]
            # Replaying the exact STOP event after opt-out completes must stay idempotent without duplicate replies.
            webhook.receive_callback(valid)
            assert valid.status == 200 and ack.call_count == 1
            message = event["entry"][0]["changes"][0]["value"]["messages"][0]
            for reply in ("Hi", "Subscribe"):
                message["text"]["body"] = reply
                raw = json.dumps(event).encode()
                callback = Callback("sha256=" + hmac.digest(b"local-test-secret", raw, "sha256").hex())
                webhook.receive_callback(callback)
                assert callback.status == 200
                contact = database.execute(
                    "SELECT opted_in_at FROM app.whatsapp_contacts WHERE user_id=%s",
                    (employee["user_id"],),
                ).fetchone()
                assert contact["opted_in_at"] is None
            assert ack.call_count == 1
        assert next(item for item in queue() if item["id"] == pending["id"])["status"] == "cancelled"
        assert outbox.dispatch() == 0

        # Confirm send_opt_out_confirmation posts a plain text reply with re-enable guidance when live credentials exist.
        with patch.multiple(config, MODE="live", ACCESS_TOKEN="test-token", SENDER_ID="123456", GRAPH_VERSION="v25.0"), \
                patch.object(provider, "_post_message", return_value="wamid.ack") as post:
            assert provider.send_opt_out_confirmation("+919849000001") == "wamid.ack"
            sent_payload = post.call_args[0][0]
            assert sent_payload["type"] == "text"
            assert sent_payload["to"] == "919849000001"
            assert "My Account" in sent_payload["text"]["body"] and "turned off" in sent_payload["text"]["body"]

        # Confirm migration 024 grants every least-privilege column/table needed by scheduled WA dispatch.
        grant_sql = (
            Path(__file__).resolve().parent.parent
            / "backend" / "app" / "persistence" / "migrations" / "024_whatsapp_worker_grants.sql"
        ).read_text(encoding="utf-8")
        for required in (
            "valux_whatsapp_worker",
            "read_only",
            "task_code",
            "opted_out_at",
            "INSERT (id, activity_id, task_id, recipient_id, contact_revision, reminder_slot)",
            "app.task_payments",
            "app.task_activities",
            "app.report_drafts",
        ):
            assert required in grant_sql, f"Missing worker grant clause: {required}"


if __name__ == "__main__":
    with connection() as database:
        try:
            run(database)
            print("PASS: WhatsApp assignment queue, non-blocking provider retry, masked payload, opaque link, reassignment, signed STOP, and explicit re-subscription")
        finally:
            database.rollback()
