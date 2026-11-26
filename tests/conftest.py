from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.core.config import load_settings  # noqa: E402
from radar.core.store import Store  # noqa: E402

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000")


class FakeQuiver:
    """MockSource: devolve dados sintéticos no formato real da Quiver."""

    name = "quiver"

    def __init__(self, insiders=None, contracts=None, congress=None) -> None:
        self._ins, self._con, self._cg = insiders or [], contracts or [], congress or []

    def insiders(self):
        return pl.DataFrame(self._ins, infer_schema_length=None) if self._ins else pl.DataFrame()

    def gov_contracts(self):
        return pl.DataFrame(self._con, infer_schema_length=None) if self._con else pl.DataFrame()

    def congress(self):
        return pl.DataFrame(self._cg, infer_schema_length=None) if self._cg else pl.DataFrame()


def insider_row(ticker, name, tx: datetime, filed: datetime, code="P", ad="A", shares=10_000, price=10.0,
                title=None):
    return {"Ticker": ticker, "Date": iso(tx), "Name": name, "AcquiredDisposedCode": ad, "TransactionCode": code,
            "Shares": float(shares), "PricePerShare": price, "SharesOwnedFollowing": 1e5, "fileDate": iso(filed),
            "officerTitle": title, "isDirector": title is None, "isOfficer": title is not None,
            "isTenPercentOwner": False, "isOther": False, "directOrIndirectOwnership": "D", "uploaded": iso(filed)}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.duckdb")
    yield s
    s.close()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(k, "")
    monkeypatch.setenv("RADAR_DATA_DIR", str(tmp_path / "data"))
    return load_settings(env_path=tmp_path / "none.env")


@pytest.fixture
def now():
    return NOW


@pytest.fixture
def days():
    return lambda n: NOW - timedelta(days=n)
