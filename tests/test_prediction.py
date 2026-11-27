"""Dia 2 — módulo G (prediction markets)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import polars as pl

from radar.core.signal import Direction
from radar.sources.prediction import QUOTE_SCHEMA, parse_kalshi_markets, parse_polymarket_markets
from radar.strategies.prediction import PredictionModule, load_mapping, prediction_events, select_markets

NOW = datetime(2026, 11, 27, 15, tzinfo=timezone.utc)


def test_parsers():
    k = parse_kalshi_markets([{"ticker": "KXRECSSNBER-27", "event_ticker": "KXRECSSNBER-27",
                               "title": "Will there be a recession in 2027?", "last_price_dollars": "0.3500",
                               "previous_price_dollars": "0.2200", "volume_24h_fp": "1200.00"},
                              {"ticker": "X", "title": "sem preço"}])
    assert len(k) == 1 and k[0]["prob"] == 0.35 and k[0]["prob_24h_ago"] == 0.22 and k[0]["volume_24h"] == 1200
    p = parse_polymarket_markets([{"id": 7, "slug": "fed-cut", "question": "Fed decrease rates by 25 bps?",
                                   "outcomes": '["Yes", "No"]', "outcomePrices": '["0.62", "0.38"]',
                                   "oneDayPriceChange": 0.15, "volume24hr": 50000},
                                  {"id": 8, "question": "fechado", "outcomes": '["Yes","No"]',
                                   "outcomePrices": '["1","0"]', "closed": True}])
    assert len(p) == 1 and p[0]["prob"] == 0.62 and abs(p[0]["prob_24h_ago"] - 0.47) < 1e-9


def _quotes(rows):
    return pl.DataFrame(rows, schema=QUOTE_SCHEMA)


ENTRY = {"id": "fed_cut", "name": "Fed corta", "platform": "polymarket", "search": "Fed decision",
         "title_regex": "(?i)fed.*(decrease|cut)",
         "exposures": [{"ticker": "IWM", "sign": 1}, {"ticker": "XHB", "sign": 1}, {"ticker": "KRE", "sign": 1},
                       {"ticker": "XLU", "sign": -1}]}


def test_select_and_events_only_unreacted_tickers():
    q = _quotes([
        {"platform": "polymarket", "market_id": "1", "title": "Fed decrease rates by 25 bps?", "prob": 0.62,
         "prob_24h_ago": 0.47, "volume_24h": 50_000, "url": "u1"},
        {"platform": "polymarket", "market_id": "2", "title": "Fed increase rates?", "prob": 0.05,
         "prob_24h_ago": 0.30, "volume_24h": 50_000, "url": "u2"},          # não bate no regex
        {"platform": "polymarket", "market_id": "3", "title": "Fed cut in March?", "prob": 0.40,
         "prob_24h_ago": 0.35, "volume_24h": 50_000, "url": "u3"},          # só 5 pontos
    ])
    m = select_markets(q, ENTRY)
    assert m["market_id"].to_list() == ["1", "3"]
    rets = {"IWM": 0.02, "XHB": 0.001, "KRE": None, "XLU": 0.004}  # IWM já subiu 2%; KRE sem preço
    ev = prediction_events(m, rets.get, min_change=0.10, min_volume={"polymarket": 10_000})
    got = {r["ticker"]: r for r in ev.iter_rows(named=True)}
    assert set(got) == {"XHB", "XLU"}
    assert got["XHB"]["expected"] == 1 and got["XLU"]["expected"] == -1  # XLU exposto ao contrário
    assert prediction_events(m, rets.get, min_volume={"polymarket": 100_000}).is_empty()  # pouco volume


class FakePoly:
    def __init__(self):
        self.calls = 0

    def search_markets(self, query):
        self.calls += 1
        return _quotes([{"platform": "polymarket", "market_id": "1", "title": "Fed decrease rates by 25 bps?",
                         "prob": 0.70, "prob_24h_ago": 0.45, "volume_24h": 80_000, "url": "https://x/fed"}])


def test_module_signals_and_shared_requests():
    hike = {**ENTRY, "id": "fed_hike", "title_regex": "(?i)increase"}
    poly = FakePoly()
    mod = PredictionModule({}, {}, polymarket=poly, mapping=[ENTRY, hike], ret_lookup=lambda t: 0.0, now=NOW)
    sigs = mod.run()
    assert poly.calls == 1  # a mesma pesquisa serve as duas entradas
    by = {s.ticker: s for s in sigs}
    assert set(by) == {"IWM", "XHB", "KRE", "XLU"}
    assert by["IWM"].direction == Direction.BULL and by["XLU"].direction == Direction.BEAR
    assert by["IWM"].event_type == "prediction_jump" and by["IWM"].strength == 80  # 30 + 200 × 0,25
    assert by["IWM"].meta["delta_pts"] == 25.0 and by["IWM"].evidence == ["https://x/fed"]


def test_repo_mapping_is_valid():
    mapping = load_mapping("prediction_markets.yaml")
    assert mapping and all(e["platform"] in ("kalshi", "polymarket") for e in mapping)
    for e in mapping:
        assert e.get("series") if e["platform"] == "kalshi" else (e.get("search") and e.get("title_regex"))
        assert all(int(x["sign"]) in (1, -1) for x in e["exposures"])
    assert json.dumps(mapping)  # serializável (vai para meta)
    shutdown = next(e for e in mapping if e["id"] == "us_shutdown")
    titles = ["Will there be a government shutdown by January 30?", "Will there be no government shutdown by 2027?",
              "Will there be exactly 2 government shutdowns by December 31, 2027?", "NASA shutdown by December 12?"]
    q = pl.DataFrame({"title": titles})
    assert select_markets(q, shutdown)["title"].to_list() == titles[:1]
