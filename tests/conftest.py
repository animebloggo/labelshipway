import io
import sys
from pathlib import Path

import pytest
from pypdf import PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from labelbot.config import Config  # noqa: E402
from labelbot import util  # noqa: E402


@pytest.fixture(autouse=True)
def no_backoff_sleep(monkeypatch):
    """Keep retry backoff from making the suite take seconds per failure test."""
    monkeypatch.setattr(util.time, "sleep", lambda _s: None)


@pytest.fixture
def config(tmp_path):
    return Config(
        shipway_email="ops@example.com",
        shipway_license_key="key",
        telegram_bot_token="token",
        telegram_chat_id="-1001",
        owner_chat_id="42",
        status_filter="Ready To Ship",
        state_path=str(tmp_path / "sent.json"),
        dry_run=False,
        timeout=5,
    )


def make_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=288, height=432)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def pdf_bytes():
    return make_pdf
