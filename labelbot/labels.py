"""Download label PDFs and merge them into one file.

The supplier wants a single PDF per day, the way Shipway's own bulk print
produces it, so the job fetches each label and concatenates them rather than
handing Telegram a pile of URLs.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests
from pypdf import PdfReader, PdfWriter

from .shipway import Order
from .util import redact_url, retry

log = logging.getLogger("labelbot.labels")

PDF_MAGIC = b"%PDF"
MAX_LABEL_BYTES = 20 * 1024 * 1024  # a label is ~100 KB; anything near this is wrong


class LabelError(RuntimeError):
    """A single label could not be turned into pages."""


@dataclass
class MergeResult:
    pdf: bytes
    included: list[Order]
    failures: list[tuple[Order, str]]

    @property
    def page_count(self) -> int:
        if not self.pdf:
            return 0
        return len(PdfReader(io.BytesIO(self.pdf)).pages)


def download_label(
    session: requests.Session,
    order: Order,
    timeout: int,
    auth: tuple[str, str] | None = None,
    auth_host: str = "",
) -> bytes:
    """Fetch one label PDF, or raise :class:`LabelError`.

    Documented label URLs live on the Shipway host itself
    (``app.shipway.com/shipping_labels/<hash>_thermal.pdf``), so credentials
    are attached when -- and only when -- the URL is on that same host. A
    label served from a courier CDN never sees the licence key.
    """
    same_host = bool(auth) and urlsplit(order.label_url).netloc.lower() == auth_host

    def call() -> requests.Response:
        resp = session.get(
            order.label_url, timeout=timeout, auth=auth if same_host else None
        )
        if resp.status_code == 429 or resp.status_code >= 500:
            raise LabelError(f"HTTP {resp.status_code}")
        return resp

    try:
        resp = retry(call, describe=f"label for order {order.order_id}")
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller as a failure row
        raise LabelError(str(exc)) from exc

    if not resp.ok:
        raise LabelError(f"HTTP {resp.status_code} from {redact_url(order.label_url)}")

    content = resp.content
    if len(content) > MAX_LABEL_BYTES:
        raise LabelError(f"label is {len(content)} bytes, refusing to merge")
    if not content.startswith(PDF_MAGIC):
        ctype = resp.headers.get("Content-Type", "unknown")
        raise LabelError(f"response was not a PDF (Content-Type: {ctype})")
    return content


def merge_labels(
    session: requests.Session,
    orders: list[Order],
    timeout: int,
    auth: tuple[str, str] | None = None,
    auth_host: str = "",
) -> MergeResult:
    """Download every label and concatenate them into one PDF.

    A label that cannot be fetched or parsed is reported as a failure and left
    out of the ledger, so the next run retries it instead of silently dropping
    the order.
    """
    writer = PdfWriter()
    included: list[Order] = []
    failures: list[tuple[Order, str]] = []

    for order in orders:
        try:
            raw = download_label(session, order, timeout, auth=auth, auth_host=auth_host)
            reader = PdfReader(io.BytesIO(raw))
            if reader.is_encrypted:
                # An empty user password is common for generated labels.
                try:
                    reader.decrypt("")
                except Exception as exc:  # noqa: BLE001
                    raise LabelError(f"label is encrypted: {exc}") from exc
            if not reader.pages:
                raise LabelError("label PDF has no pages")
            start_page = len(writer.pages)
            for page in reader.pages:
                writer.add_page(page)
            writer.add_outline_item(order.caption_line()[:120], start_page)
        except LabelError as exc:
            log.error("Order %s: %s", order.order_id, exc)
            failures.append((order, str(exc)))
        except Exception as exc:  # noqa: BLE001 - a malformed PDF must not kill the batch
            log.error("Order %s: unreadable label (%s)", order.order_id, exc)
            failures.append((order, f"unreadable PDF: {exc}"))
        else:
            included.append(order)

    if not included:
        return MergeResult(pdf=b"", included=[], failures=failures)

    buffer = io.BytesIO()
    writer.write(buffer)
    return MergeResult(pdf=buffer.getvalue(), included=included, failures=failures)
