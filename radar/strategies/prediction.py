"""Módulo G — prediction markets (Kalshi, Polymarket).

Sinal quando a probabilidade de um mercado mapeado em `prediction_markets.yaml` muda ≥ `min_change`
(10 pontos) em 24h e um ticker exposto ainda não reagiu no último fecho (retorno no sentido esperado
< `reaction_threshold`). Direção = sinal da variação × sinal da exposição.

Os dados das duas plataformas são públicos; o atraso é o do poll (15 min).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import polars as pl
import yaml

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

log = get_logger("prediction")


def load_mapping(path: Path | str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("markets") or []


def select_markets(quotes: pl.DataFrame, entry: dict) -> pl.DataFrame:
    """Mercados de uma entrada do mapa (filtro opcional pelo título) + metadados da entrada."""
    if quotes.is_empty():
        return quotes
    rx = entry.get("title_regex")
    if rx:
        quotes = quotes.filter(pl.col("title").map_elements(lambda t: bool(re.search(rx, t or "")),
                                                            return_dtype=pl.Boolean))
    return quotes.with_columns(entry_id=pl.lit(entry.get("id")), entry_name=pl.lit(entry.get("name")),
                               exposures=pl.lit(json.dumps(entry.get("exposures") or [])))


def prediction_events(markets: pl.DataFrame, ret_lookup: Callable[[str], float | None], min_change: float = 0.10,
                      min_volume: dict[str, float] | None = None, reaction_threshold: float = 0.01) -> pl.DataFrame:
    """Uma linha por (mercado com salto, ticker exposto que ainda não reagiu)."""
    if markets.is_empty():
        return pl.DataFrame()
    min_volume = min_volume or {}
    rows = []
    for m in markets.iter_rows(named=True):
        if m["prob_24h_ago"] is None or m["prob"] is None:
            continue
        delta = m["prob"] - m["prob_24h_ago"]
        if abs(delta) < min_change or m["volume_24h"] < float(min_volume.get(m["platform"], 0)):
            continue
        for ex in json.loads(m["exposures"]):
            t, sign = str(ex["ticker"]).upper(), int(ex.get("sign", 1))
            expected = sign * (1 if delta > 0 else -1)
            ret = ret_lookup(t)
            if ret is None:
                continue  # sem preço não dá para saber se já reagiu
            if expected * ret >= reaction_threshold:
                continue  # já reagiu no sentido esperado
            rows.append({**{k: m[k] for k in ("platform", "market_id", "title", "prob", "prob_24h_ago",
                                               "volume_24h", "url", "entry_id", "entry_name")},
                         "delta": delta, "ticker": t, "expected": expected, "ret_1d": ret})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


class PredictionModule(StrategyModule):
    name = "prediction"
    source = "kalshi+polymarket"

    def __init__(self, params=None, ticker_meta=None, *, kalshi=None, polymarket=None, mapping=None,
                 ret_lookup: Callable[[str], float | None] | None = None, now=None) -> None:
        super().__init__(params, ticker_meta)
        self.kalshi, self.polymarket = kalshi, polymarket
        root = Path(__file__).resolve().parents[2]  # pasta do projeto
        self.mapping = mapping if mapping is not None else load_mapping(root / self.params.get(
            "mapping_file", "prediction_markets.yaml"))
        self.ret_lookup = ret_lookup or (lambda t: None)
        self._now = now

    def fetch(self) -> pl.DataFrame:
        cache: dict[tuple, pl.DataFrame] = {}
        frames = []
        for e in self.mapping:
            key = (e.get("platform"), e.get("series") or e.get("search"))
            try:
                if key not in cache:
                    if e.get("platform") == "kalshi" and self.kalshi is not None:
                        cache[key] = self.kalshi.series_markets(e["series"])
                    elif e.get("platform") == "polymarket" and self.polymarket is not None:
                        cache[key] = self.polymarket.search_markets(e["search"])
                    else:
                        cache[key] = pl.DataFrame()
            except Exception as exc:  # noqa: BLE001 — um mercado com erro não pára os outros
                log.warning("prediction_fetch_failed", entry=e.get("id"), error=str(exc)[:200])
                cache[key] = pl.DataFrame()
            sel = select_markets(cache[key], e)
            if not sel.is_empty():
                frames.append(sel)
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        p = self.params
        return prediction_events(raw, self.ret_lookup, float(p.get("min_change", 0.10)),
                                 p.get("min_volume_24h") or {"kalshi": 500, "polymarket": 10_000},
                                 float(p.get("reaction_threshold", 0.01)))

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        now = self._now or datetime.now(timezone.utc)
        out = []
        for r in events.iter_rows(named=True):
            strength = round(min(100.0, 30 + 200 * abs(r["delta"])), 1)  # 10 pontos → 50; 25 pontos → 80
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type=r["platform"], event_type="prediction_jump",
                direction=Direction.BULL if r["expected"] > 0 else Direction.BEAR, strength=strength,
                confidence=0.3, expected_horizon=5, event_time=now, public_time=now, source=f"{r['platform']}:markets",
                evidence=[r["url"]],
                meta={"market": r["title"], "entry": r["entry_id"], "entry_name": r["entry_name"],
                      "prob": round(r["prob"], 3), "prob_24h_ago": round(r["prob_24h_ago"], 3),
                      "delta_pts": round(r["delta"] * 100, 1), "volume_24h": round(r["volume_24h"]),
                      "ret_1d": round(r["ret_1d"], 4),
                      "dedup_key": f"{r['platform']}:{r['market_id']}:{'up' if r['delta'] > 0 else 'down'}"},
            ))
        return out
