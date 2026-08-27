import json

import pytest

from labelbot.ledger import Ledger
from labelbot.shipway import Order


def order(i):
    return Order(str(i), f"AWB{i}", "Delhivery", f"https://x.test/{i}.pdf", "RTS", "", {})


def test_missing_file_starts_empty(tmp_path):
    ledger = Ledger(tmp_path / "sent.json")
    assert ledger.entries == {}


def test_record_and_save_round_trips(tmp_path):
    path = tmp_path / "state" / "sent.json"
    ledger = Ledger(path)
    ledger.record([order(1), order(2)], batch_id="2026-08-27")
    ledger.save()

    data = json.loads(path.read_text())
    assert sorted(data["sent"]) == ["1", "2"]
    assert data["sent"]["1"]["awb"] == "AWB1"
    assert data["sent"]["1"]["batch"] == "2026-08-27"
    assert Ledger(path).entries.keys() == {"1", "2"}


def test_label_urls_are_never_written_to_the_ledger(tmp_path):
    path = tmp_path / "sent.json"
    ledger = Ledger(path)
    ledger.record([order(1)], batch_id="2026-08-27")
    ledger.save()
    assert "https://" not in path.read_text()


def test_unsent_filters_out_already_sent_orders(tmp_path):
    ledger = Ledger(tmp_path / "sent.json")
    ledger.record([order(1)], batch_id="2026-08-27")
    assert [o.order_id for o in ledger.unsent([order(1), order(2)])] == ["2"]


def test_corrupt_ledger_refuses_to_run(tmp_path):
    path = tmp_path / "sent.json"
    path.write_text("{ not json")
    with pytest.raises(RuntimeError, match="would resend"):
        Ledger(path)


def test_wrong_ledger_schema_refuses_to_run(tmp_path):
    path = tmp_path / "sent.json"
    path.write_text('{"sent": ["1", "2"]}')
    with pytest.raises(RuntimeError, match="keyed by order id"):
        Ledger(path)
