import pytest

from labelbot.util import chunked, first_present, redact_url, retry, truncate


def test_redact_url_keeps_host_and_drops_path():
    url = "https://labels.shipway.com/pdf/ABC123?token=secret&name=Priya"
    assert redact_url(url) == "https://labels.shipway.com/<redacted>"
    assert "secret" not in redact_url(url)
    assert "Priya" not in redact_url(url)


@pytest.mark.parametrize("value", ["", "not-a-url"])
def test_redact_url_handles_junk(value):
    assert "<" in redact_url(value)


def test_truncate_marks_the_cut():
    assert truncate("abcdef", 10) == "abcdef"
    assert truncate("abcdef", 5) == "ab..."


def test_chunked_splits_evenly_and_remainder():
    assert [list(c) for c in chunked([1, 2, 3, 4, 5], 2)] == [[1, 2], [3, 4], [5]]
    with pytest.raises(ValueError):
        list(chunked([1], 0))


def test_first_present_skips_empty_values():
    record = {"a": "", "b": None, "c": [], "d": "found", "e": "later"}
    assert first_present(record, ("a", "b", "c", "d", "e")) == "found"
    assert first_present(record, ("a", "b")) is None


def test_retry_succeeds_after_transient_failures():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("boom")
        return "ok"

    assert retry(flaky, base_delay=0, sleep=lambda _s: None) == "ok"
    assert calls["n"] == 3


def test_retry_reraises_after_exhausting_attempts():
    def always_fails():
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError, match="nope"):
        retry(always_fails, attempts=2, base_delay=0, sleep=lambda _s: None)


def test_retry_respects_retry_on_predicate():
    calls = {"n": 0}

    def fatal():
        calls["n"] += 1
        raise ValueError("do not retry")

    with pytest.raises(ValueError):
        retry(fatal, base_delay=0, retry_on=lambda _e: False, sleep=lambda _s: None)
    assert calls["n"] == 1
