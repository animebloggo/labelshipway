"""Telegram Bot API client -- send only, no listener.

v1 posts a document and occasional text; nothing here polls for updates, which
is what keeps the job a once-daily cron with no always-on process.
"""

from __future__ import annotations

import logging

import requests

from .config import (
    TELEGRAM_CAPTION_LIMIT,
    TELEGRAM_MESSAGE_LIMIT,
    TELEGRAM_UPLOAD_LIMIT_BYTES,
)
from .util import retry, truncate

log = logging.getLogger("labelbot.telegram")

API_ROOT = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Telegram refused a send."""


class TelegramClient:
    def __init__(self, token: str, timeout: int = 60, session: requests.Session | None = None):
        self._token = token
        self.timeout = timeout
        self.session = session or requests.Session()

    def _url(self, method: str) -> str:
        return f"{API_ROOT}/bot{self._token}/{method}"

    def _post(self, method: str, *, data: dict, files: dict | None = None) -> dict:
        def call() -> requests.Response:
            resp = self.session.post(
                self._url(method), data=data, files=files, timeout=self.timeout
            )
            if resp.status_code == 429 or resp.status_code >= 500:
                raise TelegramError(f"{method}: HTTP {resp.status_code}")
            return resp

        # A multipart body is a one-shot stream, so a retry would resend an
        # exhausted file handle. Uploads get a single attempt; text does not.
        resp = call() if files else retry(call, describe=f"Telegram {method}")

        try:
            payload = resp.json()
        except ValueError as exc:
            raise TelegramError(f"{method}: non-JSON response (HTTP {resp.status_code})") from exc
        if not payload.get("ok"):
            raise TelegramError(
                f"{method} failed: {payload.get('description', 'unknown error')} "
                f"(HTTP {resp.status_code})"
            )
        return payload["result"]

    def send_message(self, chat_id: str, text: str) -> dict | None:
        """Send text, split across messages if it exceeds Telegram's limit."""
        if not chat_id or not text.strip():
            return None
        result = None
        for start in range(0, len(text), TELEGRAM_MESSAGE_LIMIT):
            chunk = text[start : start + TELEGRAM_MESSAGE_LIMIT]
            result = self._post(
                "sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": "true",
                },
            )
        return result

    def send_document(
        self, chat_id: str, filename: str, content: bytes, caption: str = ""
    ) -> dict:
        """Upload one file. Raises if it exceeds the bot upload limit."""
        if len(content) > TELEGRAM_UPLOAD_LIMIT_BYTES:
            raise TelegramError(
                f"{filename} is {len(content) / 1_048_576:.1f} MB, over Telegram's "
                f"{TELEGRAM_UPLOAD_LIMIT_BYTES // 1_048_576} MB upload limit. "
                "Lower PAGE_SIZE or split the batch."
            )
        return self._post(
            "sendDocument",
            data={
                "chat_id": chat_id,
                "caption": truncate(caption, TELEGRAM_CAPTION_LIMIT),
            },
            files={"document": (filename, content, "application/pdf")},
        )
