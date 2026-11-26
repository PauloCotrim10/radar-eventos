import logging
from datetime import datetime, timedelta, timezone

import httpx
import respx

from radar.alerts.telegram import TelegramNotifier
from radar.app import Radar
from radar.core.logging import redact, setup_logging
from radar.sources.massive import MassiveSource
from radar.sources.quiver import QuiverSource

from conftest import FakeQuiver, insider_row

KEY = "TESTKEY_abcdefgh12345"


@respx.mock
def test_quiver_key_in_header_not_url_and_cached(tmp_path):
    route = respx.get("https://api.quiverquant.com/beta/live/insiders").mock(
        return_value=httpx.Response(200, json=[{"Ticker": "A"}]))
    q = QuiverSource(KEY, per_minute=0, cache_dir=tmp_path)
    assert q.insiders().height == 1
    assert q.insiders().height == 1  # segundo pedido vem da cache
    assert route.call_count == 1
    req = route.calls[0].request
    assert req.headers["Authorization"] == f"Bearer {KEY}" and KEY not in str(req.url)


@respx.mock
def test_retry_on_429(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    route = respx.get("https://api.massive.com/v3/reference/tickers/CGNX").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"results": {"ticker": "CGNX"}})])
    m = MassiveSource(KEY, per_minute=0, cache_dir=None)
    assert m.ticker_details("CGNX")["ticker"] == "CGNX" and route.call_count == 2


@respx.mock
def test_grouped_daily_parsing(tmp_path):
    from datetime import date
    respx.get(url__startswith="https://api.massive.com/v2/aggs/grouped").mock(return_value=httpx.Response(
        200, json={"results": [{"T": "AAA", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 1000, "vw": 1.4, "n": 10}]}))
    df = MassiveSource(KEY, per_minute=0, cache_dir=tmp_path).grouped_daily(date(2025, 1, 2))
    assert df.columns[:2] == ["ticker", "date"] and df["close"][0] == 1.5


def test_redaction():
    setup_logging([KEY])
    assert KEY not in redact(f"erro com {KEY} no texto")


def test_dry_run_outbox(tmp_path):
    n = TelegramNotifier("", "", tmp_path / "outbox.txt")
    assert n.send("olá") is False and "olá" in (tmp_path / "outbox.txt").read_text(encoding="utf-8")


@respx.mock
def test_telegram_token_not_logged(tmp_path, caplog):
    setup_logging([KEY])
    respx.post(url__startswith="https://api.telegram.org/").mock(return_value=httpx.Response(400, text="bad"))
    with caplog.at_level(logging.DEBUG):
        TelegramNotifier(KEY, "1", tmp_path / "o.txt").send("x")
    assert KEY not in caplog.text


def test_end_to_end_alert(settings, store):
    # os alertas só saem para sinais recentes (relativamente ao relógio real), por isso usamos datas de agora
    real_now = datetime.now(timezone.utc)
    rows = [insider_row("SMOL", "Alice", real_now - timedelta(days=3), real_now - timedelta(hours=6), title="CEO"),
            insider_row("SMOL", "Bob", real_now - timedelta(days=2), real_now - timedelta(hours=5), shares=50_000)]
    store.execute("INSERT INTO tickers (ticker, type, active, liquid, cap_bucket, market_cap) "
                  "VALUES ('SMOL', 'CS', true, true, 'small', 500e6), ('FUND', 'FUND', true, NULL, NULL, NULL)")
    rows += [insider_row("FUND", "X", real_now - timedelta(days=2), real_now - timedelta(hours=5), shares=90_000),
             insider_row("FUND", "Y", real_now - timedelta(days=2), real_now - timedelta(hours=5), shares=90_000)]
    notifier = TelegramNotifier("", "", settings.log_dir / "outbox.txt")
    radar = Radar(settings, store=store, notifier=notifier, quiver=FakeQuiver(insiders=rows), massive=object())
    radar.modules = {"insiders": radar.modules["insiders"]}
    assert radar.run_module("insiders") >= 1
    text = (settings.log_dir / "outbox.txt").read_text(encoding="utf-8")
    assert "SMOL" in text and "Cluster de compras de insiders" in text
    assert "FUND" not in text  # fora do universo negociável: não alerta
    assert store.query("SELECT count(*) FROM alerts").item() == 1
    radar.run_module("insiders")  # repetir não gera novo alerta (sinal já conhecido)
    assert store.query("SELECT count(*) FROM alerts").item() == 1
