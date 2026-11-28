"""Fontes sociais pagas (X, TikTok/Apify) e teto de gastos mensal — HTTP simulado, nada sai da máquina."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from radar.sources.base import SourceError
from radar.core.budget import BudgetExceeded, SpendGuard, days_left_in_month, summary
from radar.sources.social import ApifyTikTokSource, XSource
from radar.strategies.social import collect

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def guard(store, src, cap, notes=None, external=None, now=NOW):
    return SpendGuard(store, src, cap, notify=(notes.append if notes is not None else None),
                      external=external, clock=lambda: now)


# ------------------------------------------------------------------------------------------ teto de gastos
def test_guard_cap_and_alerts_once(store):
    notes: list[str] = []
    g = guard(store, "x", 0.02, notes)
    g.check(0.005); g.record(0.005)
    g.check(0.005); g.record(0.005)
    g.check(0.005); g.record(0.005)          # 0.015 → 75%
    assert notes == []
    g.check(0.005); g.record(0.005)          # 0.020 → 100% (aviso dos 80% uma vez)
    assert len(notes) == 1 and "100%" in notes[0]
    with pytest.raises(BudgetExceeded):
        g.check(0.005)
    with pytest.raises(BudgetExceeded):
        g.check(0.005)
    assert len(notes) == 2 and "teto mensal" in notes[1]   # aviso de teto só uma vez por mês
    # mês seguinte: gasto volta a zero
    g2 = guard(store, "x", 0.02, notes, now=datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc))
    assert g2.spent() == 0 and g2.remaining() == pytest.approx(0.02)
    assert summary(store, {"x": 0.02}, now=NOW)[0]["spent_usd"] == pytest.approx(0.02)


def test_guard_zero_cap_blocks_and_external_usage(store):
    with pytest.raises(BudgetExceeded):
        guard(store, "tiktok", 0).check(0.001)
    g = guard(store, "tiktok", 25, external=lambda: 24.99)  # o Apify diz que já se gastou quase tudo
    with pytest.raises(BudgetExceeded):
        g.check(0.05)
    assert days_left_in_month(NOW) == 3
    assert guard(store, "tiktok", 25).daily_allowance() == pytest.approx(25 / 3)


# ------------------------------------------------------------------------------------------ X
def x_client(calls):
    def h(req: httpx.Request):
        calls.append(req)
        assert req.url.host == "api.x.com" and req.headers["authorization"] == "Bearer XBEARER12345"
        assert "-is:retweet" in req.url.params["query"]
        return httpx.Response(200, json={"data": [
            {"start": "2026-11-28T10:00:00.000Z", "end": "2026-11-28T11:00:00.000Z", "tweet_count": 7},
            {"start": "2026-11-28T11:00:00.000Z", "end": "2026-11-28T12:00:00.000Z", "tweet_count": 9}]})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_x_counts_charged_and_stopped_at_cap(store):
    calls: list = []
    notes: list[str] = []
    x = XSource("XBEARER12345", per_minute=6000, client=x_client(calls), guard=guard(store, "x", 0.01, notes))
    kws = [{"keyword": "hoka", "query": "hoka shoes"}, {"keyword": "celsius"}, {"keyword": "olipop"}]
    res = collect(store, {"x": x}, kws, now=NOW, only={"x"})
    assert len(calls) == 2 and res["x_budget_stop"] == 1     # 3.º pedido já não sai: teto $0.01
    assert res["x"] == 4 and any("teto" in n for n in notes)
    rows = store.query("SELECT keyword, sum(count) AS n FROM social_counts WHERE source='x' GROUP BY 1 ORDER BY 1")
    assert rows.rows() == [("celsius", 16.0), ("hoka", 16.0)]
    assert store.one("SELECT sum(cost_usd) FROM api_spend WHERE source='x' AND kind='call'")[0] == pytest.approx(0.01)


def test_x_failed_request_still_counts(store):
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"title": "bad"})))
    x = XSource("XBEARER12345", per_minute=6000, client=c, guard=guard(store, "x", 25))
    with pytest.raises(SourceError):
        x.hourly("hoka", "hoka")
    assert store.one("SELECT count(*) FROM api_spend WHERE kind='call'")[0] == 1


# ------------------------------------------------------------------------------------------ TikTok (Apify)
def apify_client(seen, usage=1.0):
    def h(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer APIFYTOKEN123" and "token" not in req.url.params
        if req.url.path == "/v2/users/me/limits":
            return httpx.Response(200, json={"data": {"current": {"monthlyUsageUsd": usage}}})
        assert req.method == "POST" and req.url.path == "/v2/acts/clockworks~tiktok-scraper/run-sync-get-dataset-items"
        body = json.loads(req.content)
        seen.append((dict(req.url.params), body))
        assert body["shouldDownloadVideos"] is False and body["oldestPostDateUnified"] == "2"
        return httpx.Response(201, json=[
            {"id": "1", "createTimeISO": "2026-11-28T10:15:00.000Z", "authorMeta": {"name": "ana"}},
            {"id": "2", "createTimeISO": "2026-11-28T10:40:00.000Z", "authorMeta": {"name": "ana"}},
            {"id": "2", "createTimeISO": "2026-11-28T10:40:00.000Z", "authorMeta": {"name": "ana"}},  # repetido
            {"id": "3", "createTime": 1764327600, "authorMeta": {"name": "rui"}},                   # 11:00 UTC
            {"errorCode": "FILTER_NO_PASS", "input": "#nada"}])
    return httpx.Client(transport=httpx.MockTransport(h))


def test_tiktok_apify_run_counts_and_cost(store):
    seen: list = []
    src = ApifyTikTokSource("APIFYTOKEN123", client=apify_client(seen), results_per_tag=30)
    src.guard = guard(store, "tiktok", 25, external=src.month_usage_usd)
    src.runs_per_day = 25
    df = src.hourly("hoka", ["#hoka", "hokarunning"])
    params, body = seen[0]
    assert body["hashtags"] == ["hoka", "hokarunning"]
    # mesada: $25/3 dias/25 corridas ≈ $0.333 → cabe 30 por hashtag (0.01 + 60 × 0.004 = $0.25)
    assert body["resultsPerPage"] == 30 and float(params["maxTotalChargeUsd"]) == pytest.approx(0.25)
    got = {r["ts"].hour: (r["count"], r["authors"]) for r in df.iter_rows(named=True)}
    assert got == {10: (2.0, 1.0), 11: (1.0, 1.0)}
    cost = store.one("SELECT cost_usd FROM api_spend WHERE source='tiktok' AND kind='call'")[0]
    assert cost == pytest.approx(0.01 + 4 * 0.004)   # itens válidos (repetido conta: o Apify cobra-o)


def test_tiktok_shrinks_to_daily_allowance_and_respects_apify_usage(store):
    seen: list = []
    src = ApifyTikTokSource("APIFYTOKEN123", client=apify_client(seen, usage=24.0), results_per_tag=30)
    src.guard = guard(store, "tiktok", 25, external=src.month_usage_usd)   # resta $1 → $0.333/dia
    src.runs_per_day = 25                                                 # → $0.0133 por corrida
    with pytest.raises(SourceError) as e:
        src.hourly("hoka", ["hoka"])
    assert getattr(e.value, "status", None) == "BUDGET" and not seen       # nem 1 vídeo cabe: não corre
    src.runs_per_day = 1                                                  # $0.333 → 30 cabem
    src.hourly("hoka", ["hoka"])
    assert seen[0][1]["resultsPerPage"] == 30
