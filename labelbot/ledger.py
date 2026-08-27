"""The dedup ledger: which orders have already been sent.

GitHub Actions runners are stateless, so this file is committed back to the
repo after each run. Keyed by order id for O(1) lookups and clean merges.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from pathlib import Path

from .shipway import Order

log = logging.getLogger("labelbot.ledger")


class Ledger:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.entries: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            log.info("No ledger at %s; starting empty", self.path)
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError:
            # Refusing to start empty matters: an unreadable ledger read as
            # "nothing sent" would resend every label in the window.
            raise RuntimeError(
                f"{self.path} is not valid JSON. Fix or restore it before running -- "
                "treating it as empty would resend labels."
            ) from None
        entries = data.get("sent", {})
        if not isinstance(entries, dict):
            raise RuntimeError(f"{self.path}: 'sent' must be an object keyed by order id")
        self.entries = entries

    def __contains__(self, order_id: str) -> bool:
        return order_id in self.entries

    def unsent(self, orders: list[Order]) -> list[Order]:
        fresh = [o for o in orders if o.order_id not in self.entries]
        skipped = len(orders) - len(fresh)
        if skipped:
            log.info("Skipping %d order(s) already in the ledger", skipped)
        return fresh

    def record(self, orders: list[Order], batch_id: str) -> None:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for order in orders:
            # The label URL is deliberately not stored: it is an
            # unauthenticated link to a customer's address and this file is
            # committed to git.
            self.entries[order.order_id] = {
                "awb": order.awb,
                "carrier": order.carrier,
                "sent_at": now,
                "batch": batch_id,
            }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"sent": dict(sorted(self.entries.items()))}
        self.path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        log.info("Ledger saved: %d order(s) total", len(self.entries))
