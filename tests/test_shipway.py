import pytest

from labelbot.shipway import ShipwayClient, ShipwayError, _dig, normalise_order


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.headers = {"Content-Type": "application/json"}
        self.text = str(payload)

    def json(self):
        if isinstance(self._payload, Exception):
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Stands in for requests.Session; records calls and replays canned pages."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []
        self.auth = None
        self.headers = {}

    def get(self, url, params=None, timeout=None, **kwargs):
        self.calls.append(("GET", url, params))
        return self.pages.pop(0) if self.pages else FakeResponse({"message": []})

    def post(self, url, json=None, timeout=None, **kwargs):
        self.calls.append(("POST", url, json))
        return self.pages.pop(0) if self.pages else FakeResponse({"message": []})


# --- normalisation --------------------------------------------------------

def test_normalise_flat_record():
    order = normalise_order(
        {
            "order_id": "1234",
            "awb": "567890",
            "carrier": "Delhivery",
            "shipping_url": "https://x.test/a.pdf",
            "status": "Ready To Ship",
            "products": [{"product": "Hoodie", "quantity": 2}],
        }
    )
    assert order.order_id == "1234"
    assert order.awb == "567890"
    assert "Hoodie x2" in order.items
    assert order.caption_line() == "#1234 | AWB 567890 | Delhivery | Hoodie x2"


def test_normalise_reads_nested_awb_response():
    order = normalise_order(
        {
            "order_number": "A-9",
            "awb_response": {
                "awb_number": "111",
                "courier_name": "Bluedart",
                "shipping_url": "https://x.test/b.pdf",
            },
        }
    )
    assert (order.order_id, order.awb, order.carrier) == ("A-9", "111", "Bluedart")


def test_normalise_skips_orders_without_a_label():
    assert normalise_order({"order_id": "1", "status": "Pending"}) is None
    assert normalise_order({"shipping_url": "https://x.test/c.pdf"}) is None


def test_item_summary_caps_at_three_products():
    order = normalise_order(
        {
            "order_id": "1",
            "shipping_url": "https://x.test/a.pdf",
            "items": [{"name": f"P{i}", "qty": 1} for i in range(5)],
        }
    )
    assert "+2 more" in order.items


@pytest.mark.parametrize(
    "payload",
    [
        [{"order_id": "1"}],
        {"message": [{"order_id": "1"}]},
        {"data": [{"order_id": "1"}]},
        {"response": {"orders": [{"order_id": "1"}]}},
        {"order_id": "1"},
    ],
)
def test_dig_finds_records_in_common_wrappers(payload):
    assert _dig(payload) == [{"order_id": "1"}]


def test_dig_returns_empty_for_unrecognised_shapes():
    assert _dig({"status": "ok"}) == []
    assert _dig("nope") == []


# --- fetching -------------------------------------------------------------

def _order(i):
    return {
        "order_id": str(i),
        "awb": f"AWB{i}",
        "carrier": "Delhivery",
        "shipping_url": f"https://x.test/{i}.pdf",
    }


def test_fetch_orders_passes_status_and_date_window(config):
    session = FakeSession([FakeResponse({"message": [_order(1)]})])
    orders = ShipwayClient(config, session=session).fetch_orders()

    assert [o.order_id for o in orders] == ["1"]
    _method, url, params = session.calls[0]
    assert url.endswith("/getorders")
    assert params["status"] == "Ready To Ship"
    assert params["from_date"] and params["to_date"]


def test_fetch_orders_stops_on_a_short_page(config):
    session = FakeSession([FakeResponse({"message": [_order(1), _order(2)]})])
    orders = ShipwayClient(config, session=session).fetch_orders()
    assert len(orders) == 2
    assert len(session.calls) == 1  # short page ends pagination


def test_fetch_orders_does_not_loop_when_paging_is_ignored(config):
    """An endpoint that returns page 1 forever must not spin to max_pages."""
    import dataclasses

    cfg = dataclasses.replace(config, page_size=2)
    page = [_order(1), _order(2)]
    session = FakeSession([FakeResponse({"message": page}) for _ in range(10)])
    orders = ShipwayClient(cfg, session=session).fetch_orders()

    assert [o.order_id for o in orders] == ["1", "2"]
    assert len(session.calls) == 2  # second page yields nothing new, then stops


def test_fetch_orders_ignores_unlabelled_orders(config):
    session = FakeSession(
        [FakeResponse({"message": [_order(1), {"order_id": "2", "status": "Pending"}]})]
    )
    orders = ShipwayClient(config, session=session).fetch_orders()
    assert [o.order_id for o in orders] == ["1"]


def test_bad_credentials_produce_an_actionable_error(config):
    session = FakeSession([FakeResponse({"error": "unauthorised"}, status_code=401)])
    with pytest.raises(ShipwayError, match="License Key"):
        ShipwayClient(config, session=session).fetch_orders()


def test_wrong_path_points_at_the_probe_command(config):
    session = FakeSession([FakeResponse({}, status_code=404)])
    with pytest.raises(ShipwayError, match="--probe"):
        ShipwayClient(config, session=session).fetch_orders()


def test_non_json_response_is_reported_clearly(config):
    session = FakeSession([FakeResponse(ValueError())])
    with pytest.raises(ShipwayError, match="did not return JSON"):
        ShipwayClient(config, session=session).fetch_orders()


def test_probe_refuses_write_capable_paths(config):
    session = FakeSession([])
    results = ShipwayClient(config, session=session).probe(
        candidates=["/pushOrderData", "/getOrders"]
    )
    assert [r["path"] for r in results] == ["/getOrders"]


# --- shapes verified against apidocs.shipway.com --------------------------

def test_documented_push_response_shape_normalises():
    """The awb_response example from the docs, verbatim (note "AWB" in caps)."""
    order = normalise_order(
        {
            "order_id": "OD-10004-SS",
            "success": True,
            "message": "Order has been added successfully.",
            "awb_response": {
                "success": True,
                "message": "AWB No. assigned Successfully",
                "AWB": "1333110020164",
                "carrier_id": "3411",
                "shipping_url": "https://app.shipway.com/shipping_labels/a3359e03_thermal.pdf",
            },
        }
    )
    assert order is not None
    assert order.order_id == "OD-10004-SS"
    assert order.awb == "1333110020164", "uppercase AWB key must still be found"
    assert order.carrier == "3411"
    assert order.label_url.endswith("_thermal.pdf")


def test_default_orders_path_matches_the_documented_endpoint(config):
    assert config.orders_url == "https://app.shipway.com/api/getorders"
    assert config.api_host == "app.shipway.com"


def test_probe_refuses_the_booking_endpoint(config):
    """/v2orders books a shipment and contains none of the banned words."""
    results = ShipwayClient(config, session=FakeSession([])).probe(
        candidates=["/v2orders", "/getorders"]
    )
    assert [r["path"] for r in results] == ["/getorders"]


def test_default_probe_candidates_exclude_any_write_endpoint(config):
    session = FakeSession([])
    client = ShipwayClient(config, session=session)
    client.probe()
    assert all("v2orders" not in url for _m, url, _p in session.calls)
    assert session.calls, "probe should have tried at least one path"


def test_probe_reports_the_account_status_strings(config):
    """The probe has to answer "what do I set SHIPWAY_STATUS_FILTER to?"."""
    records = [
        {"order_id": "1", "status": "Ready To Ship", "shipping_url": "https://app.shipway.com/a.pdf"},
        {"order_id": "2", "status": "Delivered", "shipping_url": "https://app.shipway.com/b.pdf"},
        {"order_id": "3", "status": "Ready To Ship"},
    ]
    session = FakeSession([FakeResponse({"message": records})])
    entry = ShipwayClient(config, session=session).probe(candidates=["/getorders"])[0]

    assert entry["records_found"] == 3
    assert entry["records_with_a_label"] == 2
    assert entry["statuses_seen"] == ["Delivered", "Ready To Ship"]
    assert entry["sample_label_host"] == "https://app.shipway.com/<redacted>"
    assert "a.pdf" not in str(entry), "probe output must not leak label paths"
