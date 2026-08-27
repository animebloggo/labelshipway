import pytest

from conftest import make_pdf
from labelbot.labels import LabelError, download_label, merge_labels
from labelbot.shipway import Order


class FakeResponse:
    def __init__(self, content=b"", status_code=200, content_type="application/pdf"):
        self.content = content
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.headers = {"Content-Type": content_type}


class FakeSession:
    def __init__(self, by_url):
        self.by_url = by_url
        self.requested = []

    def get(self, url, timeout=None, stream=False, **kwargs):
        self.requested.append(url)
        result = self.by_url[url]
        if isinstance(result, Exception):
            raise result
        return result


def order(i, url=None):
    return Order(
        order_id=str(i),
        awb=f"AWB{i}",
        carrier="Delhivery",
        label_url=url or f"https://x.test/{i}.pdf",
        status="Ready To Ship",
        items="Hoodie x1",
        raw={},
    )


def test_download_rejects_non_pdf_content():
    session = FakeSession({"https://x.test/1.pdf": FakeResponse(b"<html>login</html>", content_type="text/html")})
    with pytest.raises(LabelError, match="not a PDF"):
        download_label(session, order(1), timeout=5)


def test_download_rejects_error_responses():
    session = FakeSession({"https://x.test/1.pdf": FakeResponse(b"", status_code=403)})
    with pytest.raises(LabelError, match="403"):
        download_label(session, order(1), timeout=5)


def test_merge_concatenates_pages_in_order():
    session = FakeSession(
        {
            "https://x.test/1.pdf": FakeResponse(make_pdf(1)),
            "https://x.test/2.pdf": FakeResponse(make_pdf(2)),
        }
    )
    result = merge_labels(session, [order(1), order(2)], timeout=5)

    assert [o.order_id for o in result.included] == ["1", "2"]
    assert result.failures == []
    assert result.page_count == 3
    assert result.pdf.startswith(b"%PDF")


def test_a_bad_label_is_reported_but_does_not_sink_the_batch():
    session = FakeSession(
        {
            "https://x.test/1.pdf": FakeResponse(make_pdf(1)),
            "https://x.test/2.pdf": FakeResponse(b"not a pdf", content_type="text/plain"),
            "https://x.test/3.pdf": FakeResponse(make_pdf(1)),
        }
    )
    result = merge_labels(session, [order(1), order(2), order(3)], timeout=5)

    assert [o.order_id for o in result.included] == ["1", "3"]
    assert [o.order_id for o, _why in result.failures] == ["2"]
    assert result.page_count == 2


def test_corrupt_pdf_is_caught_as_a_failure():
    session = FakeSession({"https://x.test/1.pdf": FakeResponse(b"%PDF-1.4 truncated")})
    result = merge_labels(session, [order(1)], timeout=5)
    assert result.included == []
    assert len(result.failures) == 1


def test_every_label_failing_yields_an_empty_result():
    session = FakeSession({"https://x.test/1.pdf": FakeResponse(b"", status_code=500)})
    result = merge_labels(session, [order(1)], timeout=5)
    assert result.pdf == b""
    assert result.page_count == 0
    assert len(result.failures) == 1


# --- credential scoping ---------------------------------------------------

class AuthRecordingSession:
    def __init__(self, content):
        self.content = content
        self.seen = []

    def get(self, url, timeout=None, auth=None, **kwargs):
        self.seen.append((url, auth))
        return FakeResponse(self.content)


AUTH = ("ops@example.com", "licence-key")


def test_auth_is_sent_for_labels_on_the_shipway_host():
    """Documented labels live at app.shipway.com/shipping_labels/...pdf."""
    url = "https://app.shipway.com/shipping_labels/a3359e03_thermal.pdf"
    session = AuthRecordingSession(make_pdf(1))
    download_label(session, order(1, url), timeout=5, auth=AUTH, auth_host="app.shipway.com")
    assert session.seen == [(url, AUTH)]


def test_auth_is_withheld_from_any_other_host():
    url = "https://cdn.some-courier.example/labels/abc.pdf"
    session = AuthRecordingSession(make_pdf(1))
    download_label(session, order(1, url), timeout=5, auth=AUTH, auth_host="app.shipway.com")
    assert session.seen == [(url, None)]


def test_auth_is_withheld_from_a_lookalike_subdomain():
    url = "https://app.shipway.com.evil.example/labels/abc.pdf"
    session = AuthRecordingSession(make_pdf(1))
    download_label(session, order(1, url), timeout=5, auth=AUTH, auth_host="app.shipway.com")
    assert session.seen == [(url, None)]
