"""Small shared helpers: logging hygiene, retries, chunking."""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, Iterable, Iterator, Sequence, TypeVar
from urllib.parse import urlsplit

log = logging.getLogger("labelbot")

T = TypeVar("T")


def redact_url(url: str) -> str:
    """Render a URL safe for logs.

    Label URLs are unauthenticated links to customer addresses and phone
    numbers (see README, "Security"). Never let a full one reach a log line
    or an Actions transcript -- keep only the host so failures stay
    debuggable.
    """
    if not url:
        return "<empty>"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable-url>"
    if not parts.netloc:
        return "<relative-url>"
    return f"{parts.scheme}://{parts.netloc}/<redacted>"


def chunked(items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    """Yield consecutive slices of at most ``size`` items."""
    if size < 1:
        raise ValueError("size must be >= 1")
    for start in range(0, len(items), size):
        yield items[start : start + size]


def truncate(text: str, limit: int, marker: str = "...") -> str:
    """Cut ``text`` to ``limit`` characters, keeping it obvious that it was cut."""
    if len(text) <= limit:
        return text
    if limit <= len(marker):
        return text[:limit]
    return text[: limit - len(marker)] + marker


def retry(
    func: Callable[[], T],
    *,
    attempts: int = 4,
    base_delay: float = 2.0,
    retry_on: Callable[[Exception], bool] = lambda _exc: True,
    describe: str = "request",
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Call ``func`` with exponential backoff (2s, 4s, 8s ...) plus jitter.

    Re-raises the last exception once ``attempts`` is exhausted, so a caller
    that wants to give up entirely just lets it propagate.
    """
    # Resolved at call time rather than bound as a default, so tests can
    # patch time.sleep and the suite does not actually wait out the backoff.
    sleep = sleep or time.sleep
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - deliberately broad, re-raised below
            last = exc
            if attempt == attempts or not retry_on(exc):
                raise
            delay = base_delay * (2 ** (attempt - 1))
            delay += random.uniform(0, delay * 0.1)
            log.warning(
                "%s failed (attempt %d/%d): %s -- retrying in %.1fs",
                describe,
                attempt,
                attempts,
                exc,
                delay,
            )
            sleep(delay)
    assert last is not None  # unreachable; loop either returns or raises
    raise last


_EMPTY = (None, "", [], {})


def first_present(mapping: dict, keys: Iterable[str]) -> object | None:
    """Return the first non-empty value among ``keys``, ignoring case.

    Field lookups go through candidate key lists rather than one hard-coded
    name, because the documented Shipway payloads are inconsistent about
    casing -- the push response returns ``AWB`` in caps while order fields are
    lower-case.
    """
    lowered = {str(k).lower(): v for k, v in mapping.items()}
    for key in keys:
        value = mapping.get(key)
        if value in _EMPTY:
            value = lowered.get(key.lower())
        if value not in _EMPTY:
            return value
    return None
