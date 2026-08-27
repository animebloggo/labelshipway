"""End-to-end tests for the orchestration in send_labels.run()."""

import dataclasses
import json

import pytest

import send_labels
from conftest import make_pdf
from labelbot.labels import MergeResult
from labelbot.ledger import Ledger
from labelbot.shipway import Order


def order(i):
    return Order(str(i), f"AWB{i}", "Delhivery", f"https://x.test/{i}.pdf", "RTS", "Hoodie x1", {})


class FakeResponse:
    def __init__(self, content):
        self.content = content
        self.status_code = 200
        self.ok = True
        self.headers = {"Content-Type": "application/pdf"}


class FakeLabelSession:
    def get(self, url, timeout=None, stream=False, **kwargs):
        return FakeResponse(make_pdf(1))


class FakeTelegram:
    """Records what would hit the Bot API."""

    instances = []

    def __init__(self, token, timeout=60, session=None):
        self.documents = []
        self.messages = []
        FakeTelegram.instances.append(self)

    def send_document(self, chat_id, filename, content, caption=""):
        self.documents.append({"chat_id": chat_id, "filename": filename, "content": content, "caption": caption})
        return {"message_id": 1}

    def send_message(self, chat_id, text):
        self.messages.append({"chat_id": chat_id, "text": text})
        return {"message_id": 2}


@pytest.fixture
def wired(monkeypatch):
    """Wire run() to fakes; ``wired(orders)`` sets what Shipway returns."""
    FakeTelegram.instances = []
    monkeypatch.setattr(send_labels, "TelegramClient", FakeTelegram)
    monkeypatch.setattr(send_labels.requests, "Session", FakeLabelSession)

    def setup(orders):
        class FakeShipway:
            def __init__(self, config, session=None):
                pass

            def fetch_orders(self):
                return list(orders)

        monkeypatch.setattr(send_labels, "ShipwayClient", FakeShipway)
        return FakeTelegram

    return setup


def test_happy_path_sends_one_merged_pdf_and_records_the_ledger(config, wired):
    wired([order(1), order(2), order(3)])

    assert send_labels.run(config) == 0

    telegram = FakeTelegram.instances[0]
    assert len(telegram.documents) == 1, "the supplier gets exactly one PDF"
    doc = telegram.documents[0]
    assert doc["chat_id"] == config.telegram_chat_id
    assert doc["filename"].startswith("labels_") and doc["filename"].endswith(".pdf")
    assert doc["content"].startswith(b"%PDF")
    assert "3 order(s), 3 page(s)" in doc["caption"]
    assert "#1 | AWB AWB1 | Delhivery" in doc["caption"]

    saved = json.loads(open(config.state_path).read())
    assert sorted(saved["sent"]) == ["1", "2", "3"]


def test_rerun_sends_nothing_and_creates_no_duplicate(config, wired):
    wired([order(1), order(2)])
    assert send_labels.run(config) == 0
    assert len(FakeTelegram.instances[0].documents) == 1

    # Second run, same orders still in Shipway.
    assert send_labels.run(config) == 0
    assert FakeTelegram.instances[1].documents == []


def test_empty_batch_is_a_success(config, wired):
    wired([])
    assert send_labels.run(config) == 0
    assert FakeTelegram.instances[0].documents == []
    assert FakeTelegram.instances[0].messages == []


def test_empty_batch_can_post_a_note_when_asked(config, wired):
    wired([])
    assert send_labels.run(dataclasses.replace(config, notify_empty=True)) == 0
    assert "No new labels" in FakeTelegram.instances[0].messages[0]["text"]


def test_dry_run_sends_nothing_and_writes_no_ledger(config, wired, caplog):
    wired([order(1), order(2)])
    cfg = dataclasses.replace(config, dry_run=True)

    with caplog.at_level("INFO"):
        assert send_labels.run(cfg) == 0

    assert FakeTelegram.instances[0].documents == []
    assert not Ledger(cfg.state_path).entries
    logged = caplog.text
    assert "DRY RUN" in logged
    assert "https://x.test/1.pdf" not in logged, "full label URLs must never be logged"
    assert "https://x.test/<redacted>" in logged


def test_failed_labels_are_not_recorded_and_the_owner_is_told(config, wired, monkeypatch):
    wired([order(1), order(2)])

    real_merge = send_labels.merge_labels

    def merge_with_one_failure(session, orders, timeout, **kwargs):
        result = real_merge(session, [orders[0]], timeout, **kwargs)
        result.failures.append((orders[1], "HTTP 403"))
        return result

    monkeypatch.setattr(send_labels, "merge_labels", merge_with_one_failure)
    assert send_labels.run(config) == 0

    telegram = FakeTelegram.instances[0]
    assert len(telegram.documents) == 1
    alert = telegram.messages[-1]
    assert alert["chat_id"] == config.owner_chat_id
    assert "2: HTTP 403" in alert["text"]

    # Order 2 stays out of the ledger so tomorrow's run retries it.
    assert sorted(Ledger(config.state_path).entries) == ["1"]


def test_total_label_failure_raises_rather_than_sending_an_empty_pdf(config, wired, monkeypatch):
    wired([order(1)])

    def merge_nothing(session, orders, timeout, **kwargs):
        return MergeResult(pdf=b"", included=[], failures=[(orders[0], "HTTP 500")])

    monkeypatch.setattr(send_labels, "merge_labels", merge_nothing)
    with pytest.raises(RuntimeError, match="failed to download"):
        send_labels.run(config)
    assert not Ledger(config.state_path).entries


def test_large_batch_moves_the_manifest_into_its_own_message(config, wired):
    wired([order(i) for i in range(1, 61)])
    assert send_labels.run(config) == 0

    telegram = FakeTelegram.instances[0]
    caption = telegram.documents[0]["caption"]
    assert len(caption) <= 1024
    assert "full list below" in caption
    manifest = telegram.messages[0]
    assert manifest["chat_id"] == config.telegram_chat_id
    assert "60. #60" in manifest["text"]


def test_caption_never_exceeds_the_telegram_limit():
    orders = [order(i) for i in range(1, 200)]
    caption, truncated = send_labels.build_caption("2026-08-27", orders, pages=199)
    assert len(caption) <= 1024
    assert truncated is True


def test_small_batch_fits_the_caption_and_needs_no_manifest():
    orders = [order(i) for i in range(1, 4)]
    caption, truncated = send_labels.build_caption("2026-08-27", orders, pages=3)
    assert truncated is False
    assert "#3 | AWB AWB3" in caption


def test_label_downloads_do_not_reuse_the_shipway_authenticated_session(config, wired, monkeypatch):
    """Shipway Basic auth must never be sent to whatever host serves the PDF."""
    seen = {}

    def fake_merge(session, orders, timeout, **kwargs):
        seen["session_auth"] = getattr(session, "auth", None)
        seen["scoped_auth_host"] = kwargs.get("auth_host")
        return MergeResult(pdf=make_pdf(1), included=list(orders), failures=[])

    monkeypatch.setattr(send_labels, "merge_labels", fake_merge)
    wired([order(1)])
    assert send_labels.run(config) == 0
    assert seen["session_auth"] is None, "label session must not carry Shipway auth"
    assert seen["scoped_auth_host"] == "app.shipway.com", (
        "auth is passed per-URL and host-scoped instead"
    )
