"""Tells a person when files land in "Needs review": Slack and/or email.

One message per polling pass that sent anything to review, never one per file.
A failed notification is logged and never stops processing.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

import requests

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewItem:
    file_name: str
    link: str
    reason: str


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    username: str
    password: str
    sender: str
    recipients: tuple[str, ...]


class Notifier:
    def __init__(
        self,
        slack_webhook_url: str | None = None,
        smtp: SmtpSettings | None = None,
        sheet_url: str | None = None,
    ) -> None:
        self.slack_webhook_url = slack_webhook_url
        self.smtp = smtp
        self.sheet_url = sheet_url

    @property
    def channels(self) -> list[str]:
        channels = []
        if self.slack_webhook_url:
            channels.append("Slack")
        if self.smtp:
            channels.append(f"email to {', '.join(self.smtp.recipients)}")
        return channels

    def notify_review(self, items: list[ReviewItem]) -> None:
        if not items or not self.channels:
            return
        if self.slack_webhook_url:
            try:
                self._send_slack(items)
            except Exception as exc:
                log.warning("Could not send the Slack notification: %s", exc)
        if self.smtp:
            try:
                self._send_email(items)
            except Exception as exc:
                log.warning("Could not send the email notification: %s", exc)

    @staticmethod
    def _title(items: list[ReviewItem]) -> str:
        noun = "document needs" if len(items) == 1 else "documents need"
        return f"{len(items)} {noun} review"

    def _send_slack(self, items: list[ReviewItem]) -> None:
        lines = [f"*{self._title(items)}*"]
        lines += [f"• <{i.link}|{_slack_escape(i.file_name)}>: {_slack_escape(i.reason)}" for i in items]
        if self.sheet_url:
            lines.append(f"<{self.sheet_url}|Open the Log tab>")
        response = requests.post(self.slack_webhook_url, json={"text": "\n".join(lines)}, timeout=15)
        response.raise_for_status()

    def _send_email(self, items: list[ReviewItem]) -> None:
        smtp = self.smtp
        assert smtp is not None
        message = EmailMessage()
        message["Subject"] = f"[Document intake] {self._title(items)}"
        message["From"] = smtp.sender
        message["To"] = ", ".join(smtp.recipients)
        body = [f"{self._title(items)}:", ""]
        for item in items:
            body += [f"- {item.file_name}", f"  Reason: {item.reason}", f"  File: {item.link}", ""]
        if self.sheet_url:
            body.append(f"Log tab: {self.sheet_url}")
        message.set_content("\n".join(body))

        context = ssl.create_default_context()
        if smtp.port == 465:
            with smtplib.SMTP_SSL(smtp.host, smtp.port, context=context, timeout=30) as server:
                server.login(smtp.username, smtp.password)
                server.send_message(message)
        else:
            with smtplib.SMTP(smtp.host, smtp.port, timeout=30) as server:
                server.starttls(context=context)
                server.login(smtp.username, smtp.password)
                server.send_message(message)


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
