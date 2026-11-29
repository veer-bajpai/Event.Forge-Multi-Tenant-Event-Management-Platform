"""Outgoing email. Uses SMTP when SMTP_HOST is set (any free SMTP: Gmail app password, Brevo, Mailtrap),
otherwise logs the message so local development needs no mail server."""
import logging
import smtplib
from email.message import EmailMessage

from .config import settings

log = logging.getLogger("eventforge.mail")
outbox: list[dict] = []  # last messages, handy in tests and the demo


def send(to: str, subject: str, text: str) -> None:
    outbox.append({"to": to, "subject": subject, "text": text})
    del outbox[:-200]
    if not settings.smtp_host:
        log.info("EMAIL to=%s subject=%r\n%s", to, subject, text)
        return
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = settings.mail_from, to, subject
    msg.set_content(text)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
            s.starttls()
            if settings.smtp_user:
                s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)
    except Exception:  # never let email break a request; it runs in a background task
        log.exception("Failed to send email to %s", to)


def ticket_email(to: str, code: str, title: str) -> None:
    link = f"{settings.public_base_url}/ticket.html?code={code}"
    send(to, f"Your ticket for {title}",
         f"You're in!\n\nEvent: {title}\nTicket code: {code}\n\nShow this QR at the door: {link}\n")
