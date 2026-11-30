"""Receive public website enquiries and send them to the matching business inbox."""

import json
import logging
import os
import smtplib
import ssl
from collections import deque
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from threading import BoundedSemaphore, Lock
from time import monotonic
from unicodedata import category

PREFIX = "/api/website-enquiries/"
SITES = {
    "sln": (
        "support.sln@valuxtech.com",
        "SLN website enquiry",
        {
            "Property valuation or revaluation",
            "Construction estimate",
            "Progress inspection",
            "Completion report",
            "Other civil engineering enquiry",
            "I’m not sure yet",
        },
    ),
    "valux": (
        "support@valuxtech.com",
        "ValuX website enquiry",
        {"Valuation firm", "Lender", "Other"},
    ),
}
WINDOW_SECONDS = 300
MAX_SITE_ATTEMPTS = 20
MAX_PEER_ATTEMPTS = 6
MAX_REQUEST_BYTES = 8192
LOGGER = logging.getLogger(__name__)
recent_attempts = {site: deque() for site in SITES}
attempt_lock = Lock()
delivery_slots = BoundedSemaphore(2)


def reserve_attempt(site, peer):
    now = monotonic()
    with attempt_lock:
        attempts = recent_attempts[site]
        while attempts and attempts[0][0] <= now - WINDOW_SECONDS:
            attempts.popleft()
        if len(attempts) >= MAX_SITE_ATTEMPTS:
            return False
        if sum(address == peer for _, address in attempts) >= MAX_PEER_ATTEMPTS:
            return False
        attempts.append((now, peer))
    return True


def read_enquiry(data, site):
    limits = {"name": 100, "email": 200, "topic": 80, "message": 500}
    optional_fields = {"message"}
    if site == "sln":
        limits["locality"] = 120
    elif site == "valux":
        limits["organisation"] = 120
        optional_fields.add("organisation")
    if not isinstance(data, dict) or set(data) - limits.keys():
        raise ValueError("Unexpected fields.")
    fields = {}
    for key, limit in limits.items():
        value = data.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("Invalid field length.")
        allowed_whitespace = "\r\n\t" if key == "message" else ""
        if any(category(char) in {"Cc", "Cs"} and char not in allowed_whitespace for char in value):
            raise ValueError("Invalid characters.")
        fields[key] = value.strip()
        if key not in optional_fields and not fields[key]:
            raise ValueError("Missing required field.")
    address = Address(addr_spec=fields["email"])
    if address.addr_spec != fields["email"] or "." not in address.domain:
        raise ValueError("Invalid email address.")
    if fields["topic"] not in SITES[site][2]:
        raise ValueError("Invalid enquiry type.")
    return fields


def send_enquiry(site, fields):
    host = os.environ.get("WEBSITE_ENQUIRY_SMTP_HOST", "")
    sender = os.environ.get("WEBSITE_ENQUIRY_FROM", "")
    use_tls = os.environ.get("WEBSITE_ENQUIRY_SMTP_TLS", "true").lower() == "true"
    username = os.environ.get("WEBSITE_ENQUIRY_SMTP_USERNAME", "")
    password = os.environ.get("WEBSITE_ENQUIRY_SMTP_PASSWORD", "")
    if not host or not sender or bool(username) != bool(password):
        raise ValueError("Incomplete website mail configuration.")
    if not use_tls and (host != "mailpit" or username):
        raise ValueError("Website email requires TLS outside local Mailpit.")
    port = int(os.environ.get("WEBSITE_ENQUIRY_SMTP_PORT", "587"))

    recipient, subject, _ = SITES[site]
    lines = [
        "Public website enquiry",
        "",
        f"Name: {fields['name']}",
        f"Contact email (provided by visitor): {fields['email']}",
    ]
    if site == "sln":
        lines.extend([f"Service: {fields['topic']}", f"Property locality: {fields['locality']}"])
    else:
        if fields["organisation"]:
            lines.append(f"Organisation: {fields['organisation']}")
        lines.append(f"Organisation type: {fields['topic']}")
    if fields["message"]:
        lines.extend(["", "Visitor’s message", fields["message"]])

    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content("\n".join(lines))
    # A shared public endpoint never uses the app's account-recovery SMTP credentials.
    with smtplib.SMTP(host, port, timeout=6) as smtp:
        if use_tls:
            smtp.starttls(context=ssl.create_default_context())
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def handle_post(handler, path):
    if not path.startswith(PREFIX) or (site := path.removeprefix(PREFIX)) not in SITES:
        return False
    origins = {origin.strip() for origin in os.environ.get("WEBSITE_ENQUIRY_ORIGINS", "").split(",") if origin.strip()}
    if handler.headers.get("Origin") not in origins or handler.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        handler.send_json({"ok": False, "error": "Open the website directly to send an enquiry."}, 403)
        return True
    content_type = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        handler.send_json({"ok": False, "error": "Use the enquiry form on the website."}, 415)
        return True

    try:
        size = int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        size = 0
    if size > MAX_REQUEST_BYTES:
        handler.send_json({"ok": False, "error": "Please shorten your enquiry."}, 413)
        return True
    try:
        if size <= 0:
            raise ValueError("Empty request.")
        fields = read_enquiry(json.loads(handler.read_body(size).decode("utf-8")), site)
    except (ValueError, HeaderParseError, RecursionError):
        handler.send_json({"ok": False, "error": "Check your contact email, enquiry type and other fields."}, 400)
        return True

    if not delivery_slots.acquire(blocking=False):
        handler.send_json({"ok": False, "error": "We’re busy right now. Try again shortly or email us directly."}, 503)
        return True
    try:
        if not reserve_attempt(site, handler.client_address[0]):
            handler.send_json(
                {"ok": False, "error": "Please wait a few minutes or email us directly."},
                429,
                [("Retry-After", str(WINDOW_SECONDS))],
            )
            return True
        try:
            send_enquiry(site, fields)
        except (OSError, ValueError) as error:
            LOGGER.warning("Website enquiry delivery failed for %s (%s)", site, type(error).__name__)
            handler.send_json({"ok": False, "error": "We couldn’t send your enquiry. Try again or email us directly."}, 503)
            return True
        handler.send_json({"ok": True})
    finally:
        delivery_slots.release()
    return True
