"""Read-only Shipway client.

Shape A only: this module never books a shipment. It fetches orders that
already exist in the Shipway account and reads the label URL off them, so the
whole job is idempotent and safe to re-run.

The response shape could not be verified against apidocs.shipway.com (the host
is unreachable from the build environment), so field extraction goes through
candidate key lists and `normalise_order` is the single place to correct once
`--probe` shows the real payload.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Iterable

import requests
from requests.auth import HTTPBasicAuth

from .config import IST, Config
from .util import first_present, redact_url, retry

log = logging.getLogger("labelbot.shipway")

# Candidate field names, most specific first.
_ORDER_ID_KEYS = ("order_id", "order_number", "orderid", "unique_order_id", "id")
_AWB_KEYS = ("AWB", "awb", "awb_number", "awbno", "waybill", "tracking_number", "shipment_id")
_CARRIER_KEYS = ("carrier", "carrier_name", "courier", "courier_name", "shipper", "carrier_id")
_LABEL_KEYS = ("shipping_url", "label_url", "shipping_label", "label", "awb_label_url")
_STATUS_KEYS = ("status", "order_status", "shipment_status", "current_status")
_ITEMS_KEYS = ("products", "items", "order_items", "product_details")
_LIST_KEYS = ("message", "data", "orders", "result", "results", "response", "records")


class ShipwayError(RuntimeError):
    """A Shipway request failed in a way the run cannot recover from."""


@dataclass(frozen=True)
class Order:
    """One shippable order with a printable label."""

    order_id: str
    awb: str
    carrier: str
    label_url: str
    status: str
    items: str
    raw: dict = None  # type: ignore[assignment]

    def caption_line(self) -> str:
        bits = [f"#{self.order_id}"]
        if self.awb:
            bits.append(f"AWB {self.awb}")
        if self.carrier:
            bits.append(self.carrier)
        if self.items:
            bits.append(self.items)
        return " | ".join(bits)


def _dig(payload: Any) -> list[dict]:
    """Find the list of order dicts inside an arbitrarily wrapped response."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in _LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = _dig(value)
            if nested:
                return nested
    # Some endpoints return a bare single order.
    if any(key in payload for key in _ORDER_ID_KEYS):
        return [payload]
    return []


def _summarise_items(value: Any) -> str:
    """Render an order's contents compactly enough for a Telegram caption."""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for entry in value[:3]:
        if isinstance(entry, str):
            parts.append(entry.strip())
            continue
        if not isinstance(entry, dict):
            continue
        name = first_present(entry, ("product", "name", "product_name", "title", "sku"))
        qty = first_present(entry, ("quantity", "qty", "product_quantity"))
        if name:
            parts.append(f"{name} x{qty}" if qty else str(name))
    summary = ", ".join(str(p) for p in parts if p)
    if isinstance(value, list) and len(value) > 3:
        summary += f", +{len(value) - 3} more"
    return summary


def normalise_order(record: dict) -> Order | None:
    """Map one raw Shipway record onto :class:`Order`.

    Returns ``None`` when the record has no label to send -- an order that is
    not yet labelled is simply not part of today's batch, not an error.
    """
    label = first_present(record, _LABEL_KEYS)
    if isinstance(label, dict):  # e.g. nested awb_response
        label = first_present(label, _LABEL_KEYS)
    order_id = first_present(record, _ORDER_ID_KEYS)

    # A push-style response nests the shipment fields under awb_response.
    nested = record.get("awb_response")
    if isinstance(nested, dict):
        label = label or first_present(nested, _LABEL_KEYS)
        awb = first_present(nested, _AWB_KEYS) or first_present(record, _AWB_KEYS)
        carrier = first_present(nested, _CARRIER_KEYS) or first_present(record, _CARRIER_KEYS)
    else:
        awb = first_present(record, _AWB_KEYS)
        carrier = first_present(record, _CARRIER_KEYS)

    if not order_id or not label:
        return None

    return Order(
        order_id=str(order_id),
        awb=str(awb or ""),
        carrier=str(carrier or ""),
        label_url=str(label),
        status=str(first_present(record, _STATUS_KEYS) or ""),
        items=_summarise_items(first_present(record, _ITEMS_KEYS)),
        raw=record,
    )


class ShipwayClient:
    def __init__(self, config: Config, session: requests.Session | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.session.auth = HTTPBasicAuth(config.shipway_email, config.shipway_license_key)
        self.session.headers.update(
            {"Accept": "application/json", "User-Agent": "labelshipway/1.0"}
        )

    # -- internals ---------------------------------------------------------
    def _request(self, url: str, params: dict) -> requests.Response:
        def call() -> requests.Response:
            if self.config.shipway_orders_method == "POST":
                resp = self.session.post(url, json=params, timeout=self.config.timeout)
            else:
                resp = self.session.get(url, params=params, timeout=self.config.timeout)
            # 4xx other than 429 will not fix themselves; fail fast.
            if resp.status_code == 429 or resp.status_code >= 500:
                raise ShipwayError(f"Shipway returned HTTP {resp.status_code}")
            return resp

        resp = retry(call, describe=f"Shipway {self.config.shipway_orders_method} {url}")
        if resp.status_code == 401:
            raise ShipwayError(
                "Shipway rejected the credentials (401). Check SHIPWAY_EMAIL and "
                "SHIPWAY_LICENSE_KEY -- the password is the License Key from "
                "Profile -> Manage Profile, not the account password."
            )
        if resp.status_code == 404:
            raise ShipwayError(
                f"Shipway returned 404 for {url}. The order-fetch path is a guess; "
                "run `python send_labels.py --probe` and set SHIPWAY_ORDERS_PATH "
                "to whatever answers."
            )
        if not resp.ok:
            raise ShipwayError(f"Shipway returned HTTP {resp.status_code}: {resp.text[:200]}")
        return resp

    def _window(self) -> tuple[str, str]:
        """Inclusive date window in IST, as YYYY-MM-DD."""
        today = dt.datetime.now(IST).date()
        start = today - dt.timedelta(days=max(self.config.lookback_days - 1, 0))
        return start.isoformat(), today.isoformat()

    # -- public ------------------------------------------------------------
    def fetch_orders(self) -> list[Order]:
        """Return every labelled order in the current batch window."""
        start, end = self._window()
        collected: list[Order] = []
        seen_ids: set[str] = set()

        for page in range(1, self.config.max_pages + 1):
            params: dict[str, Any] = {
                "page": page,
                "per_page": self.config.page_size,
                "from_date": start,
                "to_date": end,
            }
            if self.config.status_filter:
                params["status"] = self.config.status_filter

            resp = self._request(self.config.orders_url, params)
            try:
                payload = resp.json()
            except ValueError as exc:
                raise ShipwayError(
                    "Shipway did not return JSON. The configured path may not be the "
                    "order-fetch endpoint; run --probe to confirm."
                ) from exc

            records = _dig(payload)
            log.info("Shipway page %d: %d record(s)", page, len(records))
            if not records:
                break

            new_on_page = 0
            for record in records:
                order = normalise_order(record)
                if order is None:
                    continue
                if order.order_id in seen_ids:
                    continue
                seen_ids.add(order.order_id)
                collected.append(order)
                new_on_page += 1

            # An endpoint that ignores `page` would otherwise loop forever.
            if new_on_page == 0 or len(records) < self.config.page_size:
                break

        log.info("Shipway: %d labelled order(s) in window %s..%s", len(collected), start, end)
        return collected

    def probe(self, candidates: Iterable[str] | None = None) -> list[dict]:
        """Try read-only GETs against likely order-fetch paths.

        Only GET, and only against paths that cannot book a shipment -- the
        point is to discover the read endpoint without touching live data.
        """
        # Curated from apidocs.shipway.com. Deliberately excludes /v2orders --
        # that is the "Push order with label generation" endpoint, i.e. the one
        # that books a shipment and costs money.
        paths = list(
            candidates
            or (
                self.config.shipway_orders_path,
                "/getorders",
                "/tracking",
                "/ndr",
            )
        )
        forbidden = (
            "push",
            "create",
            "book",
            "cancel",
            "update",
            "delete",
            "generate",
            # Named explicitly: the booking endpoint contains none of the
            # words above, so a word filter alone would happily probe it.
            "v2orders",
        )
        results: list[dict] = []
        for path in paths:
            if any(word in path.lower() for word in forbidden):
                log.warning("Skipping %s: probing write-capable paths is not safe", path)
                continue
            url = f"{self.config.shipway_base_url.rstrip('/')}/{path.lstrip('/')}"
            entry: dict[str, Any] = {"path": path}
            try:
                resp = self.session.get(url, timeout=self.config.timeout)
                entry["status"] = resp.status_code
                entry["content_type"] = resp.headers.get("Content-Type", "")
                try:
                    payload = resp.json()
                except ValueError:
                    entry["shape"] = f"non-JSON, {len(resp.content)} bytes"
                else:
                    entry["top_level_keys"] = (
                        sorted(payload)[:20] if isinstance(payload, dict) else f"list[{len(payload)}]"
                    )
                    records = _dig(payload)
                    entry["records_found"] = len(records)
                    if records:
                        entry["record_keys"] = sorted(records[0])[:40]
                        usable = [o for o in map(normalise_order, records) if o]
                        entry["records_with_a_label"] = len(usable)
                        # The statuses this account actually uses -- this is
                        # what SHIPWAY_STATUS_FILTER has to be set to, and it
                        # cannot be guessed from the docs.
                        entry["statuses_seen"] = sorted(
                            {
                                str(first_present(r, _STATUS_KEYS) or "(none)")
                                for r in records
                            }
                        )[:25]
                        if usable:
                            entry["sample_label_host"] = redact_url(usable[0].label_url)
            except requests.RequestException as exc:
                entry["error"] = str(exc)
            results.append(entry)
        return results
