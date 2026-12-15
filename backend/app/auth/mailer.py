"""Email delivery for verification, password recovery, and workflow alerts."""

from email.message import EmailMessage
from functools import lru_cache
import html
from pathlib import Path
import re
import smtplib
import ssl
import time

from .config import (
    APP_BASE_URL,
    EMAIL_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USERNAME,
    SMTP_USE_TLS,
)

VALUX_LOGO_PATH = Path(__file__).resolve().parents[3] / "frontend" / "assets" / "images" / "valux-monogram.png"
VALUX_LOGO_CID = "valux-logo@valuxtech.com"
URL_PATTERN = re.compile(r"(https?://[^\s<>\"]+)")


@lru_cache(maxsize=1)
def _valux_logo_bytes() -> bytes:
    try:
        return VALUX_LOGO_PATH.read_bytes()
    except OSError:
        return b""


def _linkify_escaped(text: str) -> str:
    escaped = html.escape(text)
    return URL_PATTERN.sub(
        lambda m: f'<a href="{m.group(1)}" style="color:#a64112;text-decoration:underline;">{m.group(1)}</a>',
        escaped,
    )


def render_valux_html(
    body: str,
    *,
    include_logo: bool = True,
    body_html: str | None = None,
) -> str:
    """Render plain-text or structured ValuX email copy into HTML with a branded signature."""
    base_url = APP_BASE_URL.strip().rstrip("/") or "https://valuxtech.com"
    logo_cell = (
        f'<td style="padding-right:12px;vertical-align:middle;">'
        f'<img src="cid:{VALUX_LOGO_CID}" alt="ValuX" width="38" height="38" '
        f'style="display:block;border-radius:8px;background:#ffffff;border:1px solid #dce4ed;padding:3px;" />'
        f"</td>"
        if include_logo
        else ""
    )
    inner_html = (
        body_html
        if body_html is not None
        else f'<div style="white-space:pre-wrap;font-size:14px;line-height:1.62;color:#101f32;">{_linkify_escaped(body)}</div>'
    )
    container_max_width = "760px" if body_html is not None else "640px"
    return (
        '<!doctype html><html><body style="margin:0;padding:24px;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        'color:#101f32;background:#ffffff;">'
        f'<div style="max-width:{container_max_width};">'
        f"{inner_html}"
        '<table style="margin-top:24px;padding-top:16px;border-top:1px solid #dce4ed;border-collapse:collapse;"><tr>'
        f"{logo_cell}"
        '<td style="vertical-align:middle;font-size:13px;line-height:1.45;color:#44556a;">'
        '<strong style="display:block;color:#101f32;">Valu<span style="color:#a64112;">X</span></strong>'
        '<span>Digital Operating System for Property Valuation &amp; Lending</span> · '
        f'<a href="{html.escape(base_url)}" style="color:#a64112;text-decoration:none;">{html.escape(base_url)}</a>'
        "</td></tr></table></div></body></html>"
    )


def _normalize_recipients(addresses: list[str] | tuple[str, ...] | None) -> list[str]:
    if not addresses:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in addresses:
        item = raw.strip()
        if not item:
            continue
        lowered = item.lower()
        if lowered not in seen:
            seen.add(lowered)
            cleaned.append(item)
    return cleaned


def build_message(
    recipient: str,
    subject: str,
    body: str,
    *,
    cc: list[str] | tuple[str, ...] | None = None,
    html_body: str | None = None,
    attachments: list[tuple[str, bytes, str]] | tuple[tuple[str, bytes, str], ...] | None = None,
) -> EmailMessage:
    """Build a plain-text + branded HTML EmailMessage with inline ValuX logo."""
    message = EmailMessage()
    message["From"] = EMAIL_FROM
    message["To"] = recipient
    cc_list = _normalize_recipients(cc)
    if cc_list:
        message["Cc"] = ", ".join(cc_list)
    message["Subject"] = subject
    message.set_content(body)
    logo_bytes = _valux_logo_bytes()
    message.add_alternative(
        render_valux_html(body, include_logo=bool(logo_bytes), body_html=html_body),
        subtype="html",
    )
    if logo_bytes:
        message.get_payload()[1].add_related(
            logo_bytes,
            maintype="image",
            subtype="png",
            cid=f"<{VALUX_LOGO_CID}>",
            filename="valux-monogram.png",
            disposition="inline",
        )
    for attachment_name, data, mime_type in attachments or ():
        maintype, _, subtype = (mime_type or "application/octet-stream").partition("/")
        message.add_attachment(
            data,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=attachment_name,
        )
    return message


SMTP_RETRY_DELAYS = (2.0, 5.0)


def _is_transient_smtp_error(error: Exception) -> bool:
    if isinstance(error, (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused)):
        return False
    if isinstance(error, smtplib.SMTPResponseException):
        return 400 <= error.smtp_code < 500
    return isinstance(error, (TimeoutError, smtplib.SMTPServerDisconnected, OSError))


def send_email(
    recipient: str,
    subject: str,
    body: str,
    *,
    cc: list[str] | tuple[str, ...] | None = None,
    html_body: str | None = None,
    attachments: list[tuple[str, bytes, str]] | tuple[tuple[str, bytes, str], ...] | None = None,
) -> None:
    message = build_message(
        recipient,
        subject,
        body,
        cc=cc,
        html_body=html_body,
        attachments=attachments,
    )
    attempts = len(SMTP_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
                if SMTP_USE_TLS:
                    smtp.starttls(context=ssl.create_default_context())
                if SMTP_USERNAME:
                    smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
                smtp.send_message(message)
            return
        except Exception as error:
            if attempt >= len(SMTP_RETRY_DELAYS) or not _is_transient_smtp_error(error):
                raise
            time.sleep(SMTP_RETRY_DELAYS[attempt])


def send_verification(recipient: str, display_name: str, token: str) -> None:
    link = f"{APP_BASE_URL}/auth#verify-email={token}"
    send_email(
        recipient,
        "Verify your ValuX recovery email",
        f"Hello {display_name},\n\n"
        "Verify this recovery email to finish activating your ValuX account:\n"
        f"{link}\n\n"
        "This single-use link expires in 24 hours. If you did not request it, "
        "contact the account operator.",
    )


def send_password_reset(recipient: str, display_name: str, token: str) -> None:
    link = f"{APP_BASE_URL}/auth#reset-password={token}"
    send_email(
        recipient,
        "Reset your ValuX password",
        f"Hello {display_name},\n\n"
        "A password reset was requested for your ValuX account:\n"
        f"{link}\n\n"
        "This single-use link expires in 30 minutes. Your authenticator is still "
        "required at the next login. If you did not request this, ignore this message.",
    )


def send_password_changed(recipient: str, display_name: str) -> None:
    send_email(
        recipient, "Your ValuX password was changed",
        f"Hello {display_name},\n\nYour ValuX password was changed. Other signed-in sessions "
        "have been signed out. If you did not make this change, contact your account operator immediately.",
    )


def send_activation_invite(
    recipient: str,
    user_id: str,
    display_name: str,
    role: str,
    temporary_password: str,
    *,
    recovery_reset: bool = False,
) -> None:
    """Deliver initial or assisted-recovery one-time setup credentials by email."""
    role_label = "CEO" if role == "father" else "Employee"
    subject = (
        "Your ValuX Account Recovery Credentials & Setup Instructions"
        if recovery_reset
        else "Your ValuX Account Credentials & Setup Instructions"
    )
    intro = (
        f"An account recovery reset has been completed for your ValuX {role_label} account."
        if recovery_reset
        else f"Your ValuX {role_label} account has been provisioned."
    )
    login_url = f"{APP_BASE_URL.rstrip('/')}/auth"
    send_email(
        recipient,
        subject,
        f"Hello {display_name},\n\n"
        f"{intro}\n\n"
        "Sign-in details:\n"
        f"- Login URL: {login_url}\n"
        f"- User ID  : {user_id}\n"
        f"- Temporary Password (expires in 7 days): {temporary_password}\n\n"
        "Setup steps:\n"
        "1. Replace the one-time password with your permanent password.\n"
        "2. Set up your TOTP authenticator and save your recovery codes.\n"
        f"3. Confirm {recipient} on the email step (or switch to a different address if you prefer).\n",
    )
