#!/usr/bin/env python3
"""Daily job: pull today's Shipway labels, merge them, post them to Telegram.

Read-only against Shipway (Shape A) -- it never books a shipment, so a re-run
can duplicate neither an AWB nor a charge. The dedup ledger additionally stops
a re-run from posting the same label twice.

Usage:
    python send_labels.py            # send (respects DRY_RUN)
    python send_labels.py --dry-run  # log what would be sent, touch nothing
    python send_labels.py --probe    # read-only endpoint discovery, no sending
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import logging
import sys
import traceback

import requests

from labelbot.config import IST, TELEGRAM_CAPTION_LIMIT, Config, ConfigError
from labelbot.labels import merge_labels
from labelbot.ledger import Ledger
from labelbot.shipway import Order, ShipwayClient
from labelbot.telegram import TelegramClient
from labelbot.util import redact_url, truncate

log = logging.getLogger("labelbot")


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def build_caption(batch_date: str, orders: list[Order], pages: int) -> tuple[str, bool]:
    """Header the supplier can act on without opening the PDF.

    Returns the caption and whether the order list had to be cut short, in
    which case the caller sends the full manifest as a separate message.
    """
    header = f"Shipping labels - {batch_date}\n{len(orders)} order(s), {pages} page(s)\n"
    lines: list[str] = []
    truncated = False
    for order in orders:
        line = order.caption_line()
        if len(header) + len("\n".join(lines + [line])) > TELEGRAM_CAPTION_LIMIT - 40:
            lines.append(f"...and {len(orders) - len(lines)} more (full list below)")
            truncated = True
            break
        lines.append(line)
    return truncate(header + "\n".join(lines), TELEGRAM_CAPTION_LIMIT), truncated


def build_manifest(batch_date: str, orders: list[Order]) -> str:
    body = "\n".join(f"{i}. {o.caption_line()}" for i, o in enumerate(orders, 1))
    return f"Manifest for {batch_date} ({len(orders)} orders)\n{body}"


def run(config: Config) -> int:
    # Two sessions on purpose: ShipwayClient puts Basic auth on its session,
    # and label URLs can point at a CDN or courier host. Downloading them on
    # the same session would hand the Shipway licence key to a third party;
    # merge_labels re-attaches it only for URLs on the Shipway host itself.
    shipway = ShipwayClient(config)
    label_session = requests.Session()
    telegram = TelegramClient(config.telegram_bot_token, timeout=config.timeout)

    batch_date = dt.datetime.now(IST).date().isoformat()
    ledger = Ledger(config.state_path)

    orders = shipway.fetch_orders()
    pending = ledger.unsent(orders)

    if not pending:
        log.info("Nothing to send for %s (%d fetched, all already sent)", batch_date, len(orders))
        if config.notify_empty and not config.dry_run:
            telegram.send_message(
                config.telegram_chat_id, f"No new labels for {batch_date}."
            )
        return 0

    if config.dry_run:
        log.info("DRY RUN: would send %d label(s) for %s", len(pending), batch_date)
        for order in pending:
            log.info("  %s  [label at %s]", order.caption_line(), redact_url(order.label_url))
        log.info("DRY RUN: no PDF downloaded, no Telegram send, no ledger write.")
        return 0

    merged = merge_labels(
        label_session,
        pending,
        config.timeout,
        auth=(config.shipway_email, config.shipway_license_key),
        auth_host=config.api_host,
    )

    if not merged.included:
        raise RuntimeError(
            f"All {len(pending)} label(s) failed to download for {batch_date}. "
            "Nothing was sent and the ledger is unchanged."
        )

    filename = f"labels_{batch_date}.pdf"
    pages = merged.page_count
    caption, manifest_truncated = build_caption(batch_date, merged.included, pages)
    telegram.send_document(config.telegram_chat_id, filename, merged.pdf, caption)
    log.info(
        "Sent %s: %d order(s), %d page(s), %.1f KB",
        filename,
        len(merged.included),
        pages,
        len(merged.pdf) / 1024,
    )

    if manifest_truncated:
        # The caption could not hold every order, so the group also gets the
        # full list as text.
        telegram.send_message(
            config.telegram_chat_id, build_manifest(batch_date, merged.included)
        )

    # Only orders whose pages are actually in the delivered PDF get recorded,
    # so a failed label is retried tomorrow rather than lost.
    ledger.record(merged.included, batch_date)
    ledger.save()

    if merged.failures:
        detail = "\n".join(f"- {o.order_id}: {why}" for o, why in merged.failures)
        log.warning("%d label(s) failed:\n%s", len(merged.failures), detail)
        telegram.send_message(
            config.owner_chat_id,
            f"{len(merged.failures)} label(s) could not be fetched for {batch_date} "
            f"and were NOT sent (they will be retried next run):\n{detail}",
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="log only; send nothing")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="read-only: try candidate Shipway order-fetch paths and print their shape",
    )
    args = parser.parse_args(argv)

    _setup_logging()

    try:
        config = Config.from_env()
    except ConfigError as exc:
        log.error("%s", exc)
        return 2

    if args.dry_run:
        config = dataclasses.replace(config, dry_run=True)

    if args.probe:
        results = ShipwayClient(config).probe()
        print(json.dumps(results, indent=2, default=str))
        return 0

    try:
        return run(config)
    except Exception as exc:  # noqa: BLE001 - last line of defence; alert then exit non-zero
        summary = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        log.error("Run failed: %s", summary)
        log.debug("%s", traceback.format_exc())
        if config.owner_chat_id and not config.dry_run:
            try:
                TelegramClient(config.telegram_bot_token, timeout=config.timeout).send_message(
                    config.owner_chat_id,
                    f"Label job FAILED on {dt.datetime.now(IST):%Y-%m-%d %H:%M IST}\n"
                    f"{summary}\n\nNo labels were sent. Re-run from the Actions tab "
                    f"once fixed.",
                )
            except Exception:  # noqa: BLE001 - alerting must not mask the real failure
                log.exception("Could not deliver the failure alert to Telegram")
        else:
            log.warning("OWNER_CHAT_ID not set -- no failure alert was sent.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
