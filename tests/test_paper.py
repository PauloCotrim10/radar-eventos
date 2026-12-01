"""Paper trading do short de gaps (eToro DEMO e Alpaca PAPER simulados — nenhum pedido sai da máquina)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import httpx
import polars as pl
import pytest

from radar.paper import short_fade as sf
from radar.paper.brokers import AlpacaBroker, EtoroBroker, nyse_open
from radar.sources.alpaca import AlpacaPaper
from radar.sources.base import SourceError
from radar.sources.etoro import EtoroDemo

TODAY = date(2026, 11, 30)  # segunda-feira
OPEN_NOW = datetime(2026, 11, 30, 14, 31, tzinfo=timezone.utc)   # 9:31 NY (EST)
CLOSE_NOW = datetime(2026, 12, 7, 20, 45, tzinfo=timezone.utc)  # 15:45 NY da 5.ª sessão


# ------------------------------------------------------------------------------------------ segurança
def test_clients_refuse_real_trading():
    with pytest.raises(SourceError):
        AlpacaPaper("k", "s", base_url="https://api.alpaca.markets")
    with pytest.raises(SourceError):
        AlpacaPaper("", "")
    with pytest.raises(SourceError):
        EtoroDemo("", "")
    e = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={}))))
    with pytest.raises(SourceError):
        e._req("POST", "/api/v2/trading/execution/orders", e.trade_limiter, json={})  # sem /demo/ → recusado


def test_market_hours_and_holidays():
    assert nyse_open(OPEN_NOW)
    assert not nyse_open(datetime(2026, 11, 26, 15, 0, tzinfo=timezone.utc))  # Thanksgiving
    assert not nyse_open(datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc))  # sábado
    assert not nyse_open(datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc))  # 9:00 NY


# ------------------------------------------------------------------------------------------ funções puras
def _prices(ticker, closes, vols, start=date(2026, 10, 1)):
    days, d = [], start
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return [{"ticker": ticker, "date": dd, "close": c, "volume": v} for dd, c, v in zip(days, closes, vols)]


def test_watchlist_and_entry_selection():
    rows = _prices("SPIKE", [10.0] * 25, [1e6] * 24 + [5e6]) + _prices("CALM", [10.0] * 25, [1e6] * 25) \
        + _prices("CHEAP", [3.0] * 25, [1e6] * 24 + [9e6])
    w = sf.watchlist_from_prices(pl.DataFrame(rows), None, sf.DEFAULTS)
    assert w["ticker"].to_list() == ["SPIKE"] and w["prev_close"][0] == 10.0
    e = sf.select_entries(w, {"SPIKE": 11.5}, sf.DEFAULTS)
    assert e.height == 1 and abs(e["gap"][0] - 0.15) < 1e-9
    assert sf.select_entries(w, {"SPIKE": 10.5}, sf.DEFAULTS).is_empty()  # gap só +5%
    assert sf.add_sessions(date(2026, 11, 27), 5) == date(2026, 12, 4)


def _watch(store, signal_date=date(2026, 11, 27)):  # sexta antes da segunda TODAY (26/11 é feriado)
    store.upsert_df("paper_watchlist", pl.DataFrame([{"strategy": "short_fade", "ticker": "SPIKE",
                                                      "signal_date": signal_date, "prev_close": 10.0,
                                                      "vol_x": 5.0, "adv20": 1e7}]))


def test_stale_watchlist_blocks_entries(store):
    assert sf.previous_session(date(2026, 11, 30)) == date(2026, 11, 27)
    assert sf.previous_session(date(2026, 11, 27)) == date(2026, 11, 25)  # salta o Thanksgiving
    _watch(store, signal_date=date(2026, 11, 25))  # lista de quarta: velha para segunda
    a = FakeAlpaca()
    assert sf.enter(store, AlpacaBroker(a), now=OPEN_NOW) == [] and not a.orders


# ------------------------------------------------------------------------------------------ eToro DEMO (HTTP simulado)
class EtoroSim:
    """Simula a eToro Public API (demo) ao nível HTTP."""

    def __init__(self, shortable=True):
        self.calls, self.positions, self.shortable = [], {}, shortable
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        p = req.url.path
        assert req.headers["x-api-key"] == "APIKEY12345" and req.headers["x-user-key"] == "USERKEY12345"
        assert req.headers["x-request-id"]
        if p == "/api/v1/market-data/search":
            return httpx.Response(200, json={"items": [{"internalSymbolFull": "SPIKE", "instrumentId": 777}]})
        if p == "/api/v1/market-data/instruments/rates":
            return httpx.Response(200, json={"rates": [{"instrumentID": 777, "lastExecution": 12.0, "bid": 11.99,
                                                        "date": f"{TODAY}T14:31:00Z"}]})
        if p == "/api/v2/trading/info/demo/eligibility":
            lc = [{"settlementType": "cfd", "direction": "short" if self.shortable else "long", "leverageValues": [1, 2]}]
            return httpx.Response(200, json={"eligibilities": [{"symbol": "SPIKE", "allowOpenPosition": True,
                                                                  "leverageConfigs": lc}]})
        if p == "/api/v1/trading/info/demo/pnl":
            pos = [{"positionID": int(k), "amount": v, "isBuy": False} for k, v in self.positions.items()]
            return httpx.Response(200, json={"clientPortfolio": {"credit": 99_000, "positions": pos, "unrealizedPnL": 0}})
        if p == "/api/v2/trading/execution/demo/orders":
            body = json.loads(req.content)
            assert body["transaction"] == "sellShort" and body["settlementType"] == "cfd" and body["leverage"] == 1
            assert body["stopLossRate"] > 12.0 and body["stopLossType"] == "trailing"  # stop MÓVEL acima do preço
            self.last_order = body
            return httpx.Response(200, json={"orderId": 5551, "referenceId": req.headers["x-request-id"]})
        if p == "/api/v2/trading/info/demo/orders:lookup":
            self.positions["9001"] = self.last_order["amount"]
            return httpx.Response(200, json={"status": {"id": 3, "name": "Filled"}, "positionExecutions": [
                {"positionId": 9001, "openingData": {"avgPrice": 12.0, "units": 412.5}}]})
        if p.startswith("/api/v1/trading/execution/demo/market-close-orders/positions/"):
            assert json.loads(req.content) == {"InstrumentID": 777, "UnitsToDeduct": None}
            self.positions.pop(p.rsplit("/", 1)[1], None)
            return httpx.Response(200, json={"orderForClose": {"orderID": 6661}})
        return httpx.Response(404, json={"error": p})


def test_etoro_demo_full_cycle(store):
    _watch(store)
    sim = EtoroSim()
    broker = EtoroBroker(EtoroDemo("APIKEY12345", "USERKEY12345", client=sim.client))
    done = sf.enter(store, broker, now=OPEN_NOW)
    assert len(done) == 1 and done[0]["broker"] == "etoro" and done[0]["amount"] == pytest.approx(99_000 * 0.05)
    assert sim.last_order["stopLossRate"] == pytest.approx(13.8) and sim.last_order["instrumentId"] == 777
    assert all("/trading/" not in str(c.url) or "/demo/" in str(c.url) for c in sim.calls)  # só demo
    sf.reconcile(store, broker, today=TODAY)
    t = store.query("SELECT * FROM paper_trades").row(0, named=True)
    assert t["entry_fill"] == 12.0 and t["position_id"] == "9001" and t["status"] == "open"
    out = sf.exit_due(store, broker, now=CLOSE_NOW)
    assert out[0]["status"] == "closing" and out[0]["exit_ref_price"] == 12.0
    sf.reconcile(store, broker, today=CLOSE_NOW.date())
    t = store.query("SELECT * FROM paper_trades").row(0, named=True)
    assert t["status"] == "closed" and t["ret"] == 0.0  # preço igual na simulação


def test_etoro_skips_not_shortable_and_detects_stop(store):
    _watch(store)
    broker = EtoroBroker(EtoroDemo("APIKEY12345", "USERKEY12345", client=EtoroSim(shortable=False).client))
    assert sf.enter(store, broker, now=OPEN_NOW) == []
    sim = EtoroSim()
    broker = EtoroBroker(EtoroDemo("APIKEY12345", "USERKEY12345", client=sim.client))
    sf.enter(store, broker, now=OPEN_NOW)
    sf.reconcile(store, broker, today=TODAY)       # entrada executada → posição 9001
    sim.positions.clear()                           # o stop fechou a posição no eToro
    sf.reconcile(store, broker, today=TODAY)
    t = store.query("SELECT * FROM paper_trades").row(0, named=True)
    assert t["status"] == "stopped" and t["exit_fill"] == pytest.approx(13.8) and t["ret"] == pytest.approx(-0.15)


# ------------------------------------------------------------------------------------------ Alpaca PAPER
class FakeAlpaca:
    def __init__(self, etb=True, open_=True):
        self.orders, self.cancelled, self._open, self.etb = {}, [], open_, etb

    def clock(self):
        return {"is_open": self._open}

    def account(self):
        return {"equity": "100000"}

    def asset(self, s):
        return {"tradable": True, "shortable": True, "easy_to_borrow": self.etb}

    def snapshots(self, syms):
        return {s: {"dailyBar": {"t": f"{TODAY}T13:30:00Z", "o": 12.0}} for s in syms}

    def submit(self, symbol, qty, side, type_="market", tif="day", stop_price=None, client_order_id=None):
        oid = f"o{len(self.orders) + 1}"
        self.orders[oid] = {"id": oid, "symbol": symbol, "qty": qty, "side": side, "type": type_, "tif": tif,
                            "stop_price": stop_price, "status": "new"}
        return self.orders[oid]

    def order(self, oid):
        return self.orders[oid]

    def cancel(self, oid):
        self.cancelled.append(oid)
        self.orders[oid]["status"] = "canceled"


def test_alpaca_paper_full_cycle(store):
    _watch(store)
    a = FakeAlpaca()
    broker = AlpacaBroker(a)
    assert sf.enter(store, AlpacaBroker(FakeAlpaca(etb=False)), now=OPEN_NOW) == []
    done = sf.enter(store, broker, now=OPEN_NOW)
    assert len(done) == 1 and a.orders["o1"]["qty"] == 416 and a.orders["o2"]["stop_price"] == 13.8
    assert sf.enter(store, broker, now=OPEN_NOW) == []  # posição já aberta: não repete
    a.orders["o1"].update(status="filled", filled_avg_price="12.0")
    sf.reconcile(store, broker, today=TODAY)
    out = sf.exit_due(store, broker, now=CLOSE_NOW)
    assert out[0]["status"] == "closing" and a.cancelled == ["o2"]
    moc = a.orders[out[0]["exit_order_id"]]
    assert moc["tif"] == "cls"
    moc.update(status="filled", filled_avg_price="10.8")
    sf.reconcile(store, broker, today=CLOSE_NOW.date())
    t = store.query("SELECT * FROM paper_trades").row(0, named=True)
    assert t["status"] == "closed" and t["pnl"] == pytest.approx((12.0 - 10.8) * 416) and t["ret"] == pytest.approx(0.10)
    assert "fechadas: 1" in sf.summary(store)


def test_request_id_is_always_a_guid():
    """Regressão de 30/11/2026: a eToro rejeita x-request-id que não seja GUID (422 RequestIdNotValidGuid)."""
    import uuid

    from radar.sources.etoro import as_guid
    seen = []

    def h(req):
        seen.append(req.headers["x-request-id"])
        return httpx.Response(200, json={"orderId": 1})
    c = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(h)))
    c.open_position(5, "long", 100, 2, 9.0, request_id="PAG|2026-11-30", trailing=True)
    c.open_position(5, "long", 100, 2, 9.0, request_id="PAG|2026-11-30", trailing=True)
    uuid.UUID(seen[0])                                           # é um GUID válido
    assert seen[0] == seen[1] == as_guid("PAG|2026-11-30")       # o mesmo ID dá sempre o mesmo GUID (idempotência)
    g = str(uuid.uuid4())
    assert as_guid(g) == g
