"""Prediction markets — APIs públicas (sem chave) da Kalshi e da Polymarket.

Ambas devolvem a variação a 24h, por isso não é preciso guardar histórico para o sinal:
- Kalshi:     last_price_dollars vs previous_price_dollars (preço de há 24h), volume_24h_fp.
- Polymarket: outcomePrices (probabilidade do "Yes"), oneDayPriceChange, volume24hr (Gamma API).
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import polars as pl

from radar.sources.base import HttpSource

QUOTE_SCHEMA = {"platform": pl.Utf8, "market_id": pl.Utf8, "title": pl.Utf8, "prob": pl.Float64,
                "prob_24h_ago": pl.Float64, "volume_24h": pl.Float64, "url": pl.Utf8}


def _f(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_kalshi_markets(markets: list[dict]) -> list[dict]:
    out = []
    for m in markets:
        last, prev = _f(m.get("last_price_dollars")), _f(m.get("previous_price_dollars"))
        if last is None:
            continue
        out.append({"platform": "kalshi", "market_id": m.get("ticker"), "title": m.get("title") or "",
                    "prob": last, "prob_24h_ago": prev, "volume_24h": _f(m.get("volume_24h_fp")) or 0.0,
                    "url": f"https://kalshi.com/markets/{(m.get('event_ticker') or m.get('ticker') or '').lower()}"})
    return out


def parse_polymarket_markets(markets: list[dict]) -> list[dict]:
    out = []
    for m in markets:
        try:
            outcomes = json.loads(m.get("outcomes") or "[]")
            prices = [float(p) for p in json.loads(m.get("outcomePrices") or "[]")]
        except (ValueError, TypeError):
            continue
        if not prices or "Yes" not in outcomes or m.get("closed"):
            continue
        p = prices[outcomes.index("Yes")]
        chg = _f(m.get("oneDayPriceChange"))
        out.append({"platform": "polymarket", "market_id": str(m.get("id")), "title": m.get("question") or "",
                    "prob": p, "prob_24h_ago": (p - chg) if chg is not None else None,
                    "volume_24h": _f(m.get("volume24hr")) or 0.0,
                    "url": f"https://polymarket.com/market/{m.get('slug', '')}"})
    return out


class KalshiSource(HttpSource):
    name = "kalshi"

    def __init__(self, base_url: str = "https://api.elections.kalshi.com/trade-api/v2", per_minute: float = 60,
                 cache_dir: Path | None = None, client: httpx.Client | None = None) -> None:
        super().__init__(base_url, {"Accept": "application/json", "User-Agent": "radar-eventos/0.1"}, per_minute,
                         cache_dir, client=client)

    def series_markets(self, series: str) -> pl.DataFrame:
        data = self.get_json("/markets", {"series_ticker": series, "status": "open", "limit": 200}, ttl=0)
        rows = parse_kalshi_markets(data.get("markets") or [])
        return pl.DataFrame(rows, schema=QUOTE_SCHEMA) if rows else pl.DataFrame(schema=QUOTE_SCHEMA)


class PolymarketSource(HttpSource):
    name = "polymarket"

    def __init__(self, base_url: str = "https://gamma-api.polymarket.com", per_minute: float = 60,
                 cache_dir: Path | None = None, client: httpx.Client | None = None) -> None:
        super().__init__(base_url, {"Accept": "application/json", "User-Agent": "radar-eventos/0.1"}, per_minute,
                         cache_dir, client=client)

    def search_markets(self, query: str) -> pl.DataFrame:
        data = self.get_json("/public-search", {"q": query, "limit_per_type": 10, "events_status": "active"}, ttl=0)
        markets = [m for ev in (data.get("events") or []) for m in (ev.get("markets") or [])]
        rows = parse_polymarket_markets(markets)
        return pl.DataFrame(rows, schema=QUOTE_SCHEMA) if rows else pl.DataFrame(schema=QUOTE_SCHEMA)
