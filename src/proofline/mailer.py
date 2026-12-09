"""Invitation emails. SMTP when the deployment has a mail server it can reach;
otherwise the app hands the inviter a ready-made email to send themselves.

The message is plain text and says only who invited whom, to which organization,
with which role, and where to sign in: nothing secret travels by email, since
joining still needs the identity provider to vouch for the address.
"""

from __future__ import annotations

import asyncio
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from proofline.config import Settings


class MailError(Exception):
    """The mail server refused or could not be reached; the message says why."""


@dataclass(frozen=True)
class Invite:
    to: str
    org: str
    role: str
    inviter: str
    sign_in_url: str

    @property
    def subject(self) -> str:
        return f"{self.inviter} invited you to {self.org} on Proofline"

    @property
    def body(self) -> str:
        what = (
            "start test runs and approve or reject the bug reports they produce"
            if self.role == "reviewer"
            else "follow the test runs and read their reports"
        )
        return (
            f"Hello,\n\n"
            f"{self.inviter} invited you to join {self.org} on Proofline as a {self.role}, "
            f"so you can {what}.\n\n"
            f"Proofline's agents test your team's applications and only file the bugs a "
            f"person approves.\n\n"
            f"To accept, sign in with this email address ({self.to}):\n"
            f"{self.sign_in_url}\n\n"
            f"If you did not expect this, you can ignore this email.\n"
        )

    @property
    def mailto(self) -> str:
        return f"mailto:{quote(self.to)}?subject={quote(self.subject)}&body={quote(self.body)}"


def configured(settings: Settings) -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


def _send(settings: Settings, invite: Invite) -> None:
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = invite.to
    message["Subject"] = invite.subject
    message.set_content(invite.body)
    assert settings.smtp_host is not None
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_username and settings.smtp_password:
            smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        smtp.send_message(message)


def _send_text(settings: Settings, to: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    assert settings.smtp_host is not None
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_username and settings.smtp_password:
            smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        smtp.send_message(message)


async def send_text(settings: Settings, to: str, subject: str, body: str) -> None:
    try:
        await asyncio.to_thread(_send_text, settings, to, subject, body)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(f"{type(exc).__name__}: {exc}"[:200]) from exc


async def send_invite(settings: Settings, invite: Invite) -> None:
    try:
        await asyncio.to_thread(_send, settings, invite)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(f"{type(exc).__name__}: {exc}"[:200]) from exc
