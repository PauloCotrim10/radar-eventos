"""Módulo C — contratos públicos materiais.

Materialidade = soma dos contratos do dia / receita anual. Enquanto não houver receita (Finnhub, Dia 2),
usa-se o market cap como proxy (marcado em `meta.materiality_basis`). Valores ≤ 0 (de-obrigações) são ignorados.
`public_time` = `Date` da Quiver (dia de publicação); `event_time` = `action_date`.
"""

from __future__ import annotations

import polars as pl

from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, parse_dt, to_utc


class ContractsModule(StrategyModule):
    name = "contracts"
    source = "quiver"

    def __init__(self, quiver=None, params=None, ticker_meta=None, revenue_lookup=None) -> None:
        super().__init__(params, ticker_meta)
        self.quiver = quiver
        self.revenue_lookup = revenue_lookup
        p = self.params
        self.min_amount = float(p.get("min_amount", 7_500_000))
        self.min_materiality = float(p.get("min_materiality", 0.01))

    def fetch(self) -> pl.DataFrame:
        return self.quiver.gov_contracts()

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        if raw.is_empty():
            return pl.DataFrame()
        df = parse_dt(parse_dt(raw, "Date", "public_time"), "action_date", "event_time")
        df = (df.with_columns(pl.col("Ticker").str.to_uppercase().alias("ticker"),
                              pl.col("Amount").cast(pl.Float64, strict=False).alias("amount"))
                .filter(pl.col("ticker").is_not_null() & (pl.col("amount") > 0)))
        agg = (df.group_by(["ticker", "public_time"])
                 .agg(pl.col("amount").sum().alias("total"), pl.len().alias("n_awards"),
                      pl.col("event_time").min().alias("event_time"),
                      pl.col("Agency").unique().alias("agencies"),
                      pl.col("Description").sort_by("amount", descending=True).first().alias("top_description"),
                      pl.col("amount").max().alias("largest"))
                 .filter(pl.col("total") >= self.min_amount))
        rows = []
        for r in agg.iter_rows(named=True):
            m = self.meta(r["ticker"])
            revenue = self.revenue_lookup(r["ticker"]) if self.revenue_lookup else None
            basis, denom = ("revenue", revenue) if revenue else ("market_cap", m.get("market_cap"))
            if not denom:
                continue
            mat = r["total"] / denom
            if mat < self.min_materiality:
                continue
            rows.append({**r, "materiality": mat, "materiality_basis": basis, "cap_bucket": m.get("cap_bucket")})
        return pl.DataFrame(rows) if rows else pl.DataFrame()

    @staticmethod
    def strength_for(materiality: float, cap_bucket: str | None) -> float:
        # 1% → 40, 5% → 70, ≥10% → 90; +10 em small/micro caps
        if materiality >= 0.10:
            s = 90.0
        elif materiality >= 0.05:
            s = 70 + (materiality - 0.05) / 0.05 * 20
        else:
            s = 40 + (materiality - 0.01) / 0.04 * 30
        if cap_bucket in ("micro", "small"):
            s += 10
        return max(0.0, min(100.0, s))

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for ev in events.iter_rows(named=True):
            t = ev["ticker"]
            conf = 0.6 if ev["materiality_basis"] == "revenue" else 0.45
            event_type = "material_contract" if ev["materiality"] >= 0.05 else "contract"
            out.append(Signal(
                ticker=t, strategy=self.name, event_type=event_type, direction=Direction.BULL,
                strength=self.strength_for(ev["materiality"], ev["cap_bucket"]), confidence=conf,
                expected_horizon=20, event_time=to_utc(ev["event_time"] or ev["public_time"]),
                public_time=to_utc(ev["public_time"]), source="quiver:govcontracts",
                evidence=[f"https://www.usaspending.gov/search/?hash=&recipient={t}",
                          f"https://www.quiverquant.com/governmentcontracts/{t}"],
                meta={"total": round(ev["total"]), "n_awards": ev["n_awards"], "largest": round(ev["largest"]),
                      "materiality": round(ev["materiality"], 4), "materiality_basis": ev["materiality_basis"],
                      "agencies": ev["agencies"][:4], "description": (ev["top_description"] or "")[:200],
                      "dedup_key": str(ev["public_time"].date())},
            ))
        return out
