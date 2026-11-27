"""Módulo F — eventos estruturais via pesquisa de texto completo da SEC (8-K e anexos, ex.: EX-99.1).

- buyback_announced: programa de recompra de ações NOVO ou aumentado ("authorized a new share repurchase
  program", ...). Menções a programas já existentes (comuns nos comunicados de resultados) não contam.
- spinoff_announced: a empresa-mãe anuncia a separação de uma unidade (spin-off) — o Form 10 é entregue pela nova
  empresa, ainda sem ticker, por isso o sinal é na empresa-mãe cotada.
Mudanças em índices (S&P, Russell): fora — os anúncios da S&P DJI não estão na SEC e não há API gratuita.

A pesquisa de texto só dá a data de entrega (sem hora): public_time = 22:00 UTC desse dia → entrada na sessão
seguinte (sem look-ahead).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

QUERIES = {
    "buyback": ('"authorized a new share repurchase program" OR "approved a new share repurchase program" OR '
                '"authorized a new stock repurchase program" OR "approved a new stock repurchase program" OR '
                '"increase to its share repurchase" OR "increased its share repurchase authorization" OR '
                '"new share repurchase authorization" OR "authorized a share repurchase program" OR '
                '"approved a share repurchase program" OR "authorized the repurchase of up to" OR '
                '"approved the repurchase of up to" OR "authorized a stock repurchase program"'),
    "spinoff": ('"intends to separate" OR "plan to spin off" OR "plans to spin off" OR "tax-free spin-off" OR '
                '"announced its intention to spin off"'),
}
EVENT = {"buyback": ("buyback_announced", 40.0, 0.3, 20), "spinoff": ("spinoff_announced", 45.0, 0.3, 60)}


def tickers_from_names(names: list[str]) -> list[str]:
    out = []
    for n in names:
        m = re.search(r"\(([A-Z][A-Z0-9.\-, ]{0,40})\)\s+\(CIK", n)
        if m:
            out += [t.strip() for t in m.group(1).split(",") if t.strip()]
    return out


def structural_events(hits_by_kind: dict[str, list[dict]], meta: dict[str, dict]) -> pl.DataFrame:
    rows, seen = [], set()
    for kind, hits in hits_by_kind.items():
        for h in hits:
            for t in tickers_from_names(h.get("display_names") or []):
                key = (kind, h.get("adsh"), t)
                if key in seen or not (meta.get(t) or {}).get("cap_bucket"):
                    continue
                seen.add(key)
                rows.append({"kind": kind, "ticker": t, "adsh": h.get("adsh"), "file_date": h.get("file_date"),
                             "form": h.get("form"), "file_type": h.get("file_type"), "doc": h.get("doc")})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


class StructuralModule(StrategyModule):
    name = "structural"
    source = "sec"

    def __init__(self, sec=None, params=None, ticker_meta=None, today: date | None = None) -> None:
        super().__init__(params, ticker_meta)
        self.sec, self._today = sec, today

    def fetch(self) -> dict:
        if self.sec is None:
            raise RuntimeError("SEC EDGAR não configurado (SEC_USER_AGENT em falta)")
        today = self._today or date.today()
        start = today - timedelta(days=int(self.params.get("lookback_days", 3)))
        kinds = self.params.get("kinds") or list(QUERIES)
        return {k: self.sec.full_text(QUERIES[k], "8-K", start, today) for k in kinds if k in QUERIES}

    def detect(self, raw) -> pl.DataFrame:
        return structural_events(raw, self.ticker_meta)

    def run(self) -> list[Signal]:
        return self.to_signals(self.detect(self.fetch()))

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for r in events.iter_rows(named=True):
            event_type, base, conf, horizon = EVENT[r["kind"]]
            small = self.is_small_mid(r["ticker"])
            d = datetime.fromisoformat(str(r["file_date"])[:10]).replace(hour=22, tzinfo=timezone.utc)
            acc = (r["adsh"] or "").replace("-", "")
            cik = (self.meta(r["ticker"]).get("cik") or "").lstrip("0")
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{r['adsh']}-index.htm" if cik and acc else \
                "https://efts.sec.gov/LATEST/search-index"
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type=r["kind"], event_type=event_type,
                direction=Direction.BULL, strength=min(100.0, base + (10 if small else 0)), confidence=conf,
                expected_horizon=horizon, event_time=d, public_time=d, source="sec:fulltext", evidence=[url],
                meta={"form": r["form"], "file_type": r["file_type"], "dedup_key": r["adsh"]},
            ))
        return out
