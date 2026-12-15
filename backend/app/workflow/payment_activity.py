"""Keep payment-specific history private while preserving task history."""

from collections import defaultdict

PAYMENT_FIELDS = {"estimated fee", "agreed fee", "amount received", "payment due date"}
SETTLED_CLOSURE = "Request closed after payment settlement."


def public_closure_message(message):
    if message == SETTLED_CLOSURE:
        return "Request closed."
    return message


def visible_activities(activities):
    """Project a task history for a viewer who cannot see its payments."""
    by_transaction = defaultdict(list)
    for activity in activities:
        by_transaction[activity["author"], activity["createdAt"]].append(activity)
    # The old payment and closure handlers recorded their optional note in the
    # same transaction as a single financial event, without a details marker.
    legacy_payment_notes = set()
    for events in by_transaction.values():
        if len(events) != 2:
            continue
        financial = [event for event in events if event["type"] == "payment" or event["text"] == SETTLED_CLOSURE]
        plain_notes = [event["id"] for event in events if event["type"] == "note" and not event.get("details")]
        if len(financial) == len(plain_notes) == 1:
            legacy_payment_notes.update(plain_notes)

    visible = []
    for activity in activities:
        details = activity.get("details") or {}
        changed_fields = details.get("changedFields") or []
        if (
            activity["type"] == "payment"
            or details.get("paymentNote")
            or (details.get("automatic") and PAYMENT_FIELDS.intersection(changed_fields))
            or activity["id"] in legacy_payment_notes
            or (activity["type"] == "note" and activity["text"] == "Payment settled and request closed.")
        ):
            continue
        if activity["type"] == "status" and activity["text"] == SETTLED_CLOSURE:
            activity = {**activity, "text": public_closure_message(activity["text"])}
        visible.append(activity)
    return visible
