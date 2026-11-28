"""Sends alerts to Telegram and/or email, depending on which secrets are set."""
from __future__ import annotations

import html
import logging
import os
import smtplib
from email.mime.text import MIMEText

import requests

from .models import Job

log = logging.getLogger(__name__)
TELEGRAM_LIMIT = 4000   # Telegram's hard limit is 4096 characters per message


def format_job(job: Job, score: dict | None = None) -> str:
    e = html.escape
    title = f'<a href="{e(job.url, quote=True)}">{e(job.title)}</a>' if job.url else e(job.title)
    sector = f" <i>[{e(job.sector)}]</i>" if job.sector else ""
    lines = [f"<b>{e(job.company)}</b>{sector} — {title}"]
    meta = " · ".join(x for x in (job.location, job.posted) if x)
    if meta:
        lines.append(f"📍 {e(meta)}")
    if score:
        lines.append(f"⭐ fit {score.get('fit', '?')}/5 — {e(str(score.get('reason', '')))}")
    return "\n".join(lines)


def chunk_messages(header: str, blocks: list[str], limit: int = TELEGRAM_LIMIT) -> list[str]:
    messages, current = [], header
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) > limit and current:
            messages.append(current)
            current = block[:limit]
        else:
            current = candidate[:limit]
    if current:
        messages.append(current)
    return messages


class Notifier:
    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")
        self.smtp_user = os.getenv("EMAIL_ADDRESS", "")
        self.smtp_pass = os.getenv("EMAIL_APP_PASSWORD", "")
        self.email_to = os.getenv("EMAIL_TO", "") or self.smtp_user

    @property
    def channels(self) -> list[str]:
        ch = []
        if self.tg_token and self.tg_chat:
            ch.append("telegram")
        if self.smtp_user and self.smtp_pass:
            ch.append("email")
        return ch

    def send(self, header: str, blocks: list[str]):
        messages = chunk_messages(header, blocks)
        if self.dry_run or not self.channels:
            if not self.dry_run:
                log.warning("No notification channel configured; printing instead.")
            for m in messages:
                print("-" * 60 + "\n" + m)
            return
        if "telegram" in self.channels:
            for m in messages:
                self._telegram(m)
        if "email" in self.channels:
            self._email(header, "<br><br>".join(blocks).replace("\n", "<br>"))

    def _telegram(self, text: str):
        resp = requests.post(
            f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
            json={"chat_id": self.tg_chat, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"Telegram error {resp.status_code}: {resp.text[:200]}")

    def _email(self, subject: str, body_html: str):
        msg = MIMEText(body_html, "html", "utf-8")
        msg["Subject"] = subject.replace("<b>", "").replace("</b>", "")
        msg["From"] = self.smtp_user
        msg["To"] = self.email_to
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(self.smtp_user, self.smtp_pass)
            s.send_message(msg)
