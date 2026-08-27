"""Environment-driven configuration.

Everything that might need changing without a code edit lives here: the run
time, the Shipway status that marks a batch, the endpoint path. Secrets are
read from the environment and never echoed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Telegram hard limits, from core.telegram.org/bots/api.
TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_MESSAGE_LIMIT = 4096
TELEGRAM_UPLOAD_LIMIT_BYTES = 50 * 1024 * 1024


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or nonsensical."""


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool = False) -> bool:
    """Parse a boolean env var.

    GitHub Actions passes an empty string for ``inputs.*`` on a scheduled run,
    which must read as "not set" so the schedule uses the default rather than
    inheriting the dispatch default.
    """
    raw = _env(name)
    if raw == "":
        return default
    return raw.lower() in {"1", "true", "yes", "y", "on"}


def _int(name: str, default: int) -> int:
    raw = _env(name)
    if raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class Config:
    # --- secrets -----------------------------------------------------------
    shipway_email: str
    shipway_license_key: str
    telegram_bot_token: str
    telegram_chat_id: str
    owner_chat_id: str

    # --- Shipway read path -------------------------------------------------
    # Base URL, path and method are confirmed against apidocs.shipway.com:
    # "GET Orders using diff parameter" -> GET https://app.shipway.com/api/getorders
    # The query parameters it accepts are NOT documented in the indexed copy of
    # the docs, so `--probe` is still how you confirm the filter arguments.
    # All three stay overridable from Actions variables.
    shipway_base_url: str = "https://app.shipway.com/api"
    shipway_orders_path: str = "/getorders"
    shipway_orders_method: str = "GET"

    # Which orders count as today's batch.
    status_filter: str = ""
    lookback_days: int = 1
    page_size: int = 100
    max_pages: int = 50

    # --- behaviour ---------------------------------------------------------
    dry_run: bool = True
    notify_empty: bool = False
    timeout: int = 60
    state_path: str = "state/sent.json"

    @property
    def api_host(self) -> str:
        return urlsplit(self.shipway_base_url).netloc.lower()

    @property
    def orders_url(self) -> str:
        return f"{self.shipway_base_url.rstrip('/')}/{self.shipway_orders_path.lstrip('/')}"

    @classmethod
    def from_env(cls) -> "Config":
        missing = [
            name
            for name in (
                "SHIPWAY_EMAIL",
                "SHIPWAY_LICENSE_KEY",
                "TELEGRAM_BOT_TOKEN",
                "TELEGRAM_CHAT_ID",
            )
            if not _env(name)
        ]
        if missing:
            raise ConfigError(
                "Missing required secrets: "
                + ", ".join(missing)
                + ". Set them under Settings -> Secrets and variables -> Actions."
            )

        method = _env("SHIPWAY_ORDERS_METHOD", "GET").upper()
        if method not in {"GET", "POST"}:
            raise ConfigError(f"SHIPWAY_ORDERS_METHOD must be GET or POST, got {method!r}")

        return cls(
            shipway_email=_env("SHIPWAY_EMAIL"),
            shipway_license_key=_env("SHIPWAY_LICENSE_KEY"),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
            owner_chat_id=_env("OWNER_CHAT_ID"),
            shipway_base_url=_env("SHIPWAY_BASE_URL", "https://app.shipway.com/api"),
            shipway_orders_path=_env("SHIPWAY_ORDERS_PATH", "/getorders"),
            shipway_orders_method=method,
            status_filter=_env("SHIPWAY_STATUS_FILTER"),
            lookback_days=_int("LOOKBACK_DAYS", 1),
            page_size=_int("PAGE_SIZE", 100),
            max_pages=_int("MAX_PAGES", 50),
            dry_run=_flag("DRY_RUN", default=False),
            notify_empty=_flag("NOTIFY_EMPTY", default=False),
            timeout=_int("HTTP_TIMEOUT", 60),
            state_path=_env("STATE_PATH", "state/sent.json"),
        )
