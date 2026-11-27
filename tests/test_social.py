"""Módulo A — social arbitrage: deteção de crescimento exponencial, fontes e módulo."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import polars as pl

from radar.core.signal import Direction
from radar.sources.social import COUNT_SCHEMA, WikipediaSource, XSource, counts_df
from radar.strategies.social import SocialModule, collect, daily_series, exponential_growth, social_events

NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
FLAT = [100.0] * 35
EXPO = [100.0] * 28 + [100 * 1.5 ** i for i in range(1, 8)]      # +50%/dia nos últimos 7 dias (duplica em ~1,7 dias)
SPIKE = [100.0] * 34 + [2000.0]                                     # um só dia: notícia, não tendência
NOISY = [100.0 + (15 if i % 2 else -15) for i in range(35)]


def test_exponential_growth_detects_only_sustained_growth():
    g = exponential_growth(EXPO, min_volume=10)
    assert g["triggered"] and g["doubling_days"] < 2 and g["r2"] > 0.95 and g["ratio"] > 5
    for series in (FLAT, NOISY, SPIKE):
        assert not exponential_growth(series, min_volume=10)["triggered"]
    assert not exponential_growth(EXPO, min_volume=10_000)["triggered"]  # volume mínimo
    assert exponential_growth(EXPO[:10])["reason"] == "histórico curto"


def _counts(series: dict[tuple[str, str], list[float]], authors: dict | None = None) -> pl.DataFrame:
    rows = []
    for (src, kw), vals in series.items():
        for i, v in enumerate(vals):
            ts = NOW.replace(hour=0) - timedelta(days=len(vals) - i)
            a = (authors or {}).get((src, kw))
            rows.append({"source": src, "keyword": kw, "ts": ts, "granularity": "day", "count": v,
                         "authors": None if a is None else v * a})
    return counts_df(rows)


def test_daily_series_sums_hours_and_fills_gaps():
    rows = [{"source": "mastodon", "keyword": "Hoka", "ts": datetime(2026, 11, 20, h, tzinfo=timezone.utc),
             "granularity": "hour", "count": 2.0} for h in (1, 5)]
    rows.append({"source": "mastodon", "keyword": "Hoka", "ts": datetime(2026, 11, 22, 3, tzinfo=timezone.utc),
                 "granularity": "hour", "count": 7.0})
    rows.append({"source": "mastodon", "keyword": "Hoka", "ts": datetime(2026, 11, 27, 3, tzinfo=timezone.utc),
                 "granularity": "hour", "count": 99.0})  # hoje ainda não acabou → fora
    s = daily_series(counts_df(rows), NOW)
    assert s[("mastodon", "Hoka")] == [4.0, 0.0, 7.0, 0.0, 0.0, 0.0, 0.0]


KW = [{"keyword": "Hoka", "ticker": "deck", "type": "brand"},
      {"keyword": "$PUMP", "ticker": "PUMP", "type": "cashtag"},
      {"keyword": "Recall X", "ticker": "XYZ", "type": "brand", "direction": "bear"}]
META = {"DECK": {"cap_bucket": "mid"}, "PUMP": {"cap_bucket": "micro"}, "XYZ": {"cap_bucket": "large"}}


def test_social_events_cross_source_bots_and_signals():
    counts = _counts({("wikipedia", "Hoka"): [x * 10 for x in EXPO], ("mastodon", "Hoka"): EXPO,
                      ("hackernews", "Hoka"): FLAT, ("mastodon", "$PUMP"): EXPO, ("wikipedia", "Recall X"): [x * 10 for x in EXPO]},
                     authors={("mastodon", "$PUMP"): 0.05, ("mastodon", "Hoka"): 0.9})
    ev = social_events(counts, KW, NOW)
    r = {x["keyword"]: x for x in ev.iter_rows(named=True)}
    assert r["Hoka"]["n_sources"] == 2 and r["Hoka"]["sources"] == ["mastodon", "wikipedia"]
    assert r["$PUMP"]["bot_like"]
    mod = SocialModule(None, {}, META, keywords=KW, now=NOW)
    sigs = {s.ticker: s for s in mod.to_signals(ev)}
    assert sigs["DECK"].direction == Direction.BULL and sigs["DECK"].event_type == "social_trend"
    assert sigs["DECK"].meta["n_sources"] == 2 and sigs["DECK"].confidence == 0.35
    assert sigs["PUMP"].direction == Direction.NEUTRAL and sigs["PUMP"].event_type == "social_pump_risk"
    assert sigs["XYZ"].direction == Direction.BEAR
    assert sigs["DECK"].public_time == NOW and sigs["DECK"].event_time < NOW


class FakeWiki:
    def daily_views(self, kw, article, start, end):
        days = (end - start).days + 1
        return counts_df([{"source": "wikipedia", "keyword": kw, "granularity": "day", "count": float(100 + i),
                           "ts": datetime(start.year, start.month, start.day, tzinfo=timezone.utc) + timedelta(days=i)}
                          for i in range(days)])


class BrokenSource:
    def hourly(self, *a, **k):
        raise RuntimeError("API em baixo")


def test_collect_writes_counts_and_isolates_failures(store):
    kw = [{"keyword": "Hoka", "ticker": "DECK", "wiki": "Hoka", "tags": ["hoka"]}]
    res = collect(store, {"wikipedia": FakeWiki(), "mastodon": BrokenSource()}, kw, now=NOW, history_days=30)
    assert res["wikipedia"] == 30 and res["mastodon"] == 0 and res["mastodon_errors"] == 1
    again = collect(store, {"wikipedia": FakeWiki()}, kw, now=NOW, history_days=30)
    assert again["wikipedia"] == 30  # upsert: as mesmas linhas, sem duplicar
    assert store.one("SELECT count(*) FROM social_counts")[0] == 30


def _mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_wikipedia_and_x_parsers_keep_keys_out_of_url():
    seen = []

    def wiki(req: httpx.Request):
        seen.append(req)
        if "w/api.php" in str(req.url):
            return httpx.Response(200, json={"query": {"pages": {"1": {"title": "Hoka (company)"}}}})
        return httpx.Response(200, json={"items": [{"timestamp": "2026112600", "views": 1234}]})
    w = WikipediaSource(client=_mock(wiki))
    df = w.daily_views("Hoka", "Hoka", NOW.date() - timedelta(days=1), NOW.date())
    assert df["count"].to_list() == [1234.0] and "Hoka_%28company%29" in str(seen[-1].url)  # redirect resolvido

    def x(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"data": [{"start": "2026-11-27T10:00:00.000Z", "end": "x", "tweet_count": 42}]})
    xs = XSource("SEGREDO-123456", client=_mock(x))
    d = xs.hourly("Hoka", "Hoka shoes")
    assert d["count"].to_list() == [42.0] and d.schema == pl.Schema(COUNT_SCHEMA)
    assert "SEGREDO" not in str(seen[-1].url) and seen[-1].headers["Authorization"] == "Bearer SEGREDO-123456"


def test_repo_keywords_file_is_valid():
    from radar.strategies.social import load_keywords
    kws = load_keywords("social_keywords.yaml")
    assert len(kws) >= 20 and len({k["keyword"] for k in kws}) == len(kws)
    assert all(k.get("ticker") and k.get("type") in ("brand", "product", "cashtag") for k in kws)
