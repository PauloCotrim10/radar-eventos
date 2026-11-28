"""Módulo A — social arbitrage: crescimento EXPONENCIAL do volume de menções de marcas/produtos ligados a tickers.

Deteção (função pura `exponential_growth`, sobre contagens diárias de uma palavra-chave numa fonte):
- janela recente W (7 dias) vs base B (28 dias antes da janela);
- crescimento = declive da regressão de ln(contagem+1) no tempo, R² do ajuste e tempo de duplicação (ln 2 / declive);
- rácio = média dos últimos 3 dias / mediana da base; z = (ln média recente − média ln base) / desvio ln base;
- aceleração = declive dos últimos 4 dias > declive dos 4 anteriores;
- gatilho: duplicação ≤ `max_doubling_days`, R² ≥ `min_r2`, rácio ≥ `min_ratio`, z ≥ `min_z` e volume mínimo.
Confirmação entre fontes: quantas fontes disparam para a mesma palavra-chave nos últimos 2 dias (+força e confiança).
Bots/pump: nas fontes com autores (Mastodon, Bluesky), autores únicos / publicações < 0,3 → `bot_like`; palavras-chave
do tipo "cashtag" ($XYZ) em micro/small caps não dão sinal direcional (risco de pump), só aviso neutro.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import yaml

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

log = get_logger("social")

DEFAULTS = {"window_days": 7, "baseline_days": 28, "max_doubling_days": 7.0, "min_r2": 0.6, "min_ratio": 3.0,
            "min_z": 3.0, "min_volume": {"wikipedia": 500, "hackernews": 3, "mastodon": 5, "bluesky": 20, "gdelt": 10,
                                         "youtube": 5, "x": 200, "instagram": 20, "default": 10}}


def _ols(y: list[float]) -> tuple[float, float]:
    """Declive e R² de y contra 0..n-1."""
    n = len(y)
    if n < 3:
        return 0.0, 0.0
    xm, ym = (n - 1) / 2, sum(y) / n
    sxx = sum((i - xm) ** 2 for i in range(n))
    sxy = sum((i - xm) * (v - ym) for i, v in enumerate(y))
    slope = sxy / sxx if sxx else 0.0
    ss_tot = sum((v - ym) ** 2 for v in y)
    ss_res = sum((v - (ym + slope * (i - xm))) ** 2 for i, v in enumerate(y))
    return slope, (1 - ss_res / ss_tot) if ss_tot else 0.0


def exponential_growth(counts: list[float], params: dict | None = None, min_volume: float = 10) -> dict:
    """counts: contagens diárias em ordem cronológica, a última = último dia completo."""
    p = {**DEFAULTS, **(params or {})}
    w, b = int(p["window_days"]), int(p["baseline_days"])
    if len(counts) < w + 7:
        return {"triggered": False, "reason": "histórico curto"}
    recent = counts[-w:]
    base = counts[-(w + b):-w] or counts[:-w]
    ly = [math.log(c + 1) for c in recent]
    slope, r2 = _ols(ly)
    s1, _ = _ols(ly[-4:])
    s0, _ = _ols(ly[-8:-4]) if w >= 8 else _ols(ly[:4])
    last3 = sum(recent[-3:]) / 3
    med = statistics.median(base) if base else 0.0
    ratio = last3 / max(med, 1.0)
    lb = [math.log(c + 1) for c in base]
    mu = sum(lb) / len(lb) if lb else 0.0
    sd = math.sqrt(sum((v - mu) ** 2 for v in lb) / (len(lb) - 1)) if len(lb) > 1 else 0.0
    z = (math.log(last3 + 1) - mu) / max(sd, 0.1)
    doubling = math.log(2) / slope if slope > 0 else math.inf
    ok = (doubling <= p["max_doubling_days"] and r2 >= p["min_r2"] and ratio >= p["min_ratio"] and z >= p["min_z"]
          and last3 >= min_volume)
    return {"triggered": ok, "slope": slope, "r2": r2, "doubling_days": doubling, "ratio": ratio, "z": z,
            "last3": last3, "baseline_median": med, "accelerating": s1 > s0}


def growth_score(g: dict) -> float:
    """0–100: rácio (até 40), qualidade do ajuste (até 20), rapidez (até 20), aceleração (10), base 10."""
    s = 10 + min(40.0, 10 * math.log2(max(g["ratio"], 1.0))) + 20 * max(0.0, min(1.0, g["r2"]))
    s += 20 * max(0.0, min(1.0, (7 - min(g["doubling_days"], 7)) / 6 + 1 / 6)) if g["doubling_days"] < math.inf else 0
    s += 10 if g.get("accelerating") else 0
    return round(min(100.0, s), 1)


def daily_series(counts: pl.DataFrame, end_day: datetime) -> dict[tuple[str, str], list[float]]:
    """social_counts → {(source, keyword): [contagem diária]} até ao dia ANTERIOR a end_day (só dias completos).

    Contagens horárias são somadas por dia; dias sem dados contam 0 dentro do intervalo observado da fonte.
    """
    if counts.is_empty():
        return {}
    d = counts.with_columns(day=pl.col("ts").dt.date()).filter(pl.col("day") < end_day.date())
    g = d.group_by("source", "keyword", "day").agg(pl.col("count").sum()).sort("day")
    out = {}
    for (src, kw), sub in g.group_by(["source", "keyword"]):
        first, last = sub["day"].min(), end_day.date() - timedelta(days=1)
        vals = dict(zip(sub["day"].to_list(), sub["count"].to_list()))
        n = (last - first).days + 1
        out[(src, kw)] = [float(vals.get(first + timedelta(days=i), 0.0)) for i in range(n)]
    return out


def load_keywords(path: Path | str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("keywords") or []


def social_events(counts: pl.DataFrame, keywords: list[dict], now: datetime, params: dict | None = None,
                  bot_ratio: float = 0.3) -> pl.DataFrame:
    p = {**DEFAULTS, **(params or {})}
    series = daily_series(counts, now)
    kw_by_name = {k["keyword"]: k for k in keywords}
    authors = (counts.filter(pl.col("authors").is_not_null() & (pl.col("ts") >= now - timedelta(days=3)))
               .group_by("source", "keyword").agg(a=pl.col("authors").sum(), c=pl.col("count").sum())) \
        if not counts.is_empty() else pl.DataFrame()
    bot = {(r["source"], r["keyword"]): (r["a"] / r["c"] if r["c"] else 1.0) for r in authors.iter_rows(named=True)} \
        if not authors.is_empty() else {}
    hits: dict[str, list[dict]] = {}
    for (src, kw), vals in series.items():
        if kw not in kw_by_name:
            continue
        mv = p["min_volume"].get(src, p["min_volume"]["default"]) if isinstance(p["min_volume"], dict) else p["min_volume"]
        g = exponential_growth(vals, p, mv)
        if g["triggered"]:
            ar = bot.get((src, kw))
            hits.setdefault(kw, []).append({"source": src, **g, "score": growth_score(g),
                                            "bot_like": ar is not None and ar < bot_ratio})
    rows = []
    for kw, hs in hits.items():
        k = kw_by_name[kw]
        clean = [h for h in hs if not h["bot_like"]] or hs
        best = max(clean, key=lambda h: h["score"])
        rows.append({"keyword": kw, "ticker": str(k["ticker"]).upper(), "kind": k.get("type", "brand"),
                     "direction": k.get("direction", "bull"), "sources": sorted(h["source"] for h in hs),
                     "n_sources": len({h["source"] for h in clean}), "bot_like": all(h["bot_like"] for h in hs),
                     "score": best["score"], "ratio": best["ratio"], "doubling_days": best["doubling_days"],
                     "r2": best["r2"], "z": best["z"], "best_source": best["source"], "last3": best["last3"]})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def collect(store, sources: dict, keywords: list[dict], now: datetime | None = None, history_days: int = 60,
            only: set[str] | None = None) -> dict[str, int]:
    """Recolhe contagens de todas as fontes ativas para todas as palavras-chave e grava em social_counts.

    sources: {"wikipedia": WikipediaSource, "hackernews": ..., "mastodon": ..., ...} (só as ativas).
    Por palavra-chave (social_keywords.yaml): wiki (artigo), query (texto de pesquisa; por defeito a própria
    palavra-chave), tags (hashtags para Mastodon/Instagram), news (consulta GDELT).
    Uma fonte com erro não pára as outras. Devolve linhas gravadas por fonte.
    """
    now = now or datetime.now(timezone.utc)
    today = now.date()
    res: dict[str, int] = {}
    have = store.query("SELECT source, keyword, max(ts) AS last FROM social_counts GROUP BY ALL")
    last = {(r["source"], r["keyword"]): r["last"] for r in have.iter_rows(named=True)}
    for name, src in sources.items():
        if only and name not in only:
            continue
        frames, errors = [], 0
        for k in keywords:
            kw, query = k["keyword"], k.get("query") or k["keyword"]
            prev = last.get((name, kw))
            try:
                if name == "wikipedia" and k.get("wiki"):
                    frames.append(src.daily_views(kw, k["wiki"], today - timedelta(days=history_days), today - timedelta(days=1)))
                elif name == "hackernews":
                    start = (prev.date() - timedelta(days=1)) if prev else today - timedelta(days=history_days)
                    days = [start + timedelta(days=i) for i in range((today - start).days + 1)]
                    frames.append(src.daily(kw, query, days))
                elif name == "gdelt" and (k.get("news") or k.get("query")):
                    if prev is None or prev.date() < today - timedelta(days=1):
                        frames.append(src.daily(kw, k.get("news") or query, "3months" if prev is None else "1week"))
                elif name in ("mastodon", "instagram") and k.get("tags"):
                    since = max(prev or now - timedelta(days=2), now - timedelta(days=2))
                    for tag in k["tags"]:
                        frames.append(src.hourly(kw, tag, since))
                elif name == "bluesky":
                    since = max(prev or now - timedelta(days=1), now - timedelta(days=1))
                    frames.append(src.hourly(kw, query, since))
                elif name == "gnews" and (k.get("news") or k.get("query")):
                    if prev is None or prev.date() < today - timedelta(days=1):
                        frames.append(src.daily(kw, k.get("news") or query, days=7, today=today))
                elif name == "x":
                    frames.append(src.hourly(kw, query))
                elif name == "tiktok" and k.get("tags"):
                    frames.append(src.hourly(kw, k["tags"], days=2))
                elif name == "youtube":
                    start = (prev.date() + timedelta(days=1)) if prev else today - timedelta(days=14)
                    for i in range((today - start).days):
                        frames.append(src.daily_count(kw, query, start + timedelta(days=i)))
            except Exception as exc:  # noqa: BLE001 — uma palavra-chave/fonte com erro não pára as outras
                if getattr(exc, "status", None) == "BUDGET":  # teto de gastos: parar esta fonte paga já
                    res[f"{name}_budget_stop"] = 1
                    log.warning("social_budget_stop", source=name, keyword=kw)
                    break
                errors += 1
                log.warning("social_collect_failed", source=name, keyword=kw, error=str(exc)[:160])
        frames = [f for f in frames if not f.is_empty()]
        if frames:
            df = pl.concat(frames).group_by("source", "keyword", "ts", "granularity").agg(
                pl.col("count").sum(), pl.col("authors").sum())
            res[name] = store.upsert_df("social_counts", df)
        else:
            res[name] = 0
        if errors:
            res[f"{name}_errors"] = errors
    log.info("social_collect", **{k: v for k, v in res.items()})
    return res


class SocialModule(StrategyModule):
    name = "social"
    source = "social"

    def __init__(self, store=None, params=None, ticker_meta=None, keywords: list[dict] | None = None, now=None):
        super().__init__(params, ticker_meta)
        self.store = store
        root = Path(__file__).resolve().parents[2]
        self.keywords = keywords if keywords is not None else load_keywords(root / self.params.get(
            "keywords_file", "social_keywords.yaml"))
        self._now = now

    def now(self) -> datetime:
        return self._now or datetime.now(timezone.utc)

    def fetch(self) -> pl.DataFrame:
        since = self.now() - timedelta(days=int(self.params.get("lookback_days", 60)))
        return self.store.query("SELECT * FROM social_counts WHERE ts >= ?", [since])

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        return social_events(raw, self.keywords, self.now(), self.params.get("detector"))

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        now = self.now()
        day_close = now.replace(hour=0, minute=0, second=0, microsecond=0)  # o último dia completo acabou à meia-noite
        out = []
        for r in events.iter_rows(named=True):
            small = self.meta(r["ticker"]).get("cap_bucket") in ("micro", "small")
            pump = r["kind"] == "cashtag" and small
            direction = Direction.NEUTRAL if (pump or r["bot_like"]) else (
                Direction.BEAR if r["direction"] == "bear" else Direction.BULL)
            strength = min(100.0, r["score"] + 10 * (r["n_sources"] - 1))
            conf = 0.15 if direction == Direction.NEUTRAL else min(0.6, 0.25 + 0.1 * (r["n_sources"] - 1))
            event_type = "social_pump_risk" if pump else ("social_bot_activity" if r["bot_like"] else "social_trend")
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type=r["best_source"], event_type=event_type,
                direction=direction, strength=round(strength, 1), confidence=round(conf, 2), expected_horizon=30,
                event_time=day_close, public_time=now, source="social:" + "+".join(r["sources"]),
                evidence=[f"https://trends.google.com/trends/explore?q={r['keyword'].replace(' ', '%20')}"],
                meta={"keyword": r["keyword"], "sources": r["sources"], "n_sources": r["n_sources"],
                      "ratio": round(r["ratio"], 2), "doubling_days": round(r["doubling_days"], 2),
                      "r2": round(r["r2"], 3), "z": round(r["z"], 2), "last3": round(r["last3"], 1),
                      "pump_risk": pump, "bot_like": r["bot_like"], "dedup_key": f"{r['keyword']}:{day_close.date()}"},
            ))
        return out
