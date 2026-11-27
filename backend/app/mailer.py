"""Sending e-mail over SMTP (settings SMTP_*)."""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .config import get_settings


class MailError(RuntimeError):
    pass


def configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and (s.smtp_from or s.smtp_user))


def send(to: str, subject: str, body: str, *, reply_to: str | None = None, sender_name: str | None = None,
         attachments: list[tuple[str, bytes, str]] = ()) -> str:
    """Send a plain-text e-mail; attachments are (filename, content, mime type). Returns the Message-ID."""
    s = get_settings()
    if not configured():
        raise MailError("E-mail is not configured (SMTP_HOST, SMTP_FROM) / l'envoi d'e-mails n'est pas configuré")
    sender = s.smtp_from or s.smtp_user
    if sender_name and "<" not in sender:
        sender = formataddr((sender_name, sender))
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1].strip("> ") or None)
    msg.set_content(body)
    for name, content, mime in attachments:
        main, sub = mime.split("/", 1)
        msg.add_attachment(content, maintype=main, subtype=sub, filename=name)
    try:
        if s.smtp_security == "ssl":
            server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
        with server:
            if s.smtp_security == "starttls":
                server.starttls(context=ssl.create_default_context())
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_password)
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(f"Sending failed / échec de l'envoi: {e}") from e
    return msg["Message-ID"]
