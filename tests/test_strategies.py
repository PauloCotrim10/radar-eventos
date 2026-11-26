from datetime import timedelta

import polars as pl

from radar.core.signal import Direction
from radar.strategies.congress import CongressModule
from radar.strategies.contracts import ContractsModule
from radar.strategies.insiders import InsidersModule

from conftest import FakeQuiver, insider_row, iso


def test_insider_cluster_detected(days):
    rows = [
        insider_row("SMOL", "Alice CEO", days(5), days(3), title="CEO"),
        insider_row("SMOL", "Bob Dir", days(4), days(2), shares=20_000),
        insider_row("SMOL", "Carl", days(4), days(2), code="S", ad="D"),  # venda: ignorada
        insider_row("SMOL", "Dan", days(4), days(2), code="A"),           # prémio: ignorado
        insider_row("SMOL", "Eve", days(4), days(2), code="M"),           # exercício de opções: ignorado
    ]
    mod = InsidersModule(FakeQuiver(insiders=rows), ticker_meta={"SMOL": {"cap_bucket": "small"}})
    sigs = mod.run()
    last = max(sigs, key=lambda s: s.public_time)
    assert last.event_type == "insider_cluster"
    assert last.meta["n_insiders"] == 2 and last.meta["ceo_cfo"]
    assert last.meta["total_value"] == 300_000
    assert last.direction == Direction.BULL and last.strength >= 70


def test_insider_no_lookahead(days):
    """A compra entregue depois não pode contar para o cluster do dia anterior."""
    rows = [insider_row("ABC", "A", days(10), days(8), shares=10_000),
            insider_row("ABC", "B", days(9), days(1), shares=10_000)]
    sigs = InsidersModule(FakeQuiver(insiders=rows)).run()
    first = min(sigs, key=lambda s: s.public_time)
    assert first.meta["n_insiders"] == 1
    assert first.public_time.date() == days(8).date()


def test_small_single_buy_ignored(days):
    rows = [insider_row("ABC", "A", days(3), days(2), shares=100, price=10.0)]
    assert InsidersModule(FakeQuiver(insiders=rows)).run() == []


def test_insider_dip_bonus(days):
    rows = [insider_row("ABC", "A", days(3), days(2), shares=10_000)]
    plain = InsidersModule(FakeQuiver(insiders=rows)).run()[0]
    dip = InsidersModule(FakeQuiver(insiders=rows), price_lookup=lambda t, d: -0.30).run()[0]
    assert dip.strength == plain.strength + 10


def contract(ticker, amount, day, action):
    return {"Ticker": ticker, "Date": day.strftime("%Y-%m-%d"), "Description": "X", "Agency": "DoD",
            "Amount": amount, "action_date": action.strftime("%Y-%m-%d")}


def test_material_contract(days):
    rows = [contract("DEFN", 40e6, days(1), days(3)), contract("DEFN", 20e6, days(1), days(2)),
            contract("BIG", 50e6, days(1), days(2)), contract("DEFN", -5e6, days(1), days(2))]
    meta = {"DEFN": {"market_cap": 800e6, "cap_bucket": "small"}, "BIG": {"market_cap": 500e9, "cap_bucket": "large"}}
    sigs = ContractsModule(FakeQuiver(contracts=rows), ticker_meta=meta).run()
    assert [s.ticker for s in sigs] == ["DEFN"]  # BIG é imaterial
    s = sigs[0]
    assert s.meta["total"] == 60_000_000 and abs(s.meta["materiality"] - 0.075) < 1e-9
    assert s.event_type == "material_contract" and s.meta["materiality_basis"] == "market_cap"
    assert s.public_time.date() == days(1).date() and s.event_time.date() == days(3).date()


def test_contract_below_min_amount(days):
    rows = [contract("TINY", 5e6, days(1), days(2))]
    assert ContractsModule(FakeQuiver(contracts=rows), ticker_meta={"TINY": {"market_cap": 50e6}}).run() == []


def test_contract_strength_curve():
    f = ContractsModule.strength_for
    assert f(0.01, "large") == 40 and f(0.05, "large") == 70 and f(0.2, "large") == 90 and f(0.2, "small") == 100


def cong(rep, ticker, tx, report, kind="Purchase", amount=15001.0):
    return {"Representative": rep, "ReportDate": report.strftime("%Y-%m-%d"),
            "TransactionDate": tx.strftime("%Y-%m-%d"), "Ticker": ticker, "Transaction": kind,
            "Amount": str(amount), "TickerType": "ST"}


def test_congress_uses_report_date_and_clusters(days):
    rows = [cong("A", "XYZ", days(40), days(5)), cong("B", "XYZ", days(30), days(2), amount=100001.0),
            cong("B", "XYZ", days(30), days(2), amount=100001.0),  # duplicado
            cong("C", "QQQ", days(20), days(1), kind="Sale (Full)")]
    sigs = CongressModule(FakeQuiver(congress=rows)).run()
    xyz = max((s for s in sigs if s.ticker == "XYZ"), key=lambda s: s.public_time)
    assert xyz.public_time.date() == days(2).date() and xyz.event_type == "congress_cluster"
    assert xyz.meta["n_members"] == 2
    bear = [s for s in sigs if s.ticker == "QQQ"][0]
    assert bear.direction == Direction.BEAR
