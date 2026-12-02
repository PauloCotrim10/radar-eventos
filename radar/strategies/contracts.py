"""Módulo C — contratos públicos materiais.

Materialidade = soma dos contratos do dia / receita anual. Enquanto não houver receita (Finnhub, Dia 2),
usa-se o market cap como proxy (marcado em `meta.materiality_basis`). Valores ≤ 0 (de-obrigações) são ignorados.
`public_time` = `Date` da Quiver (dia de publicação); `event_time` = `action_date`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, parse_dt, to_utc

log = get_logger("contracts")
QUIVER_SOURCE = "quiver:govcontracts"


class ContractsModule(StrategyModule):
    name = "contracts"
    source = "quiver"

    def __init__(self, quiver=None, params=None, ticker_meta=None, revenue_lookup=None, extra_loader=None) -> None:
        super().__init__(params, ticker_meta)
        self.quiver = quiver
        self.revenue_lookup = revenue_lookup
        self.extra_loader = extra_loader  # callable() -> contratos do DoD no formato Quiver (mesmo dia)
        p = self.params
        self.min_amount = float(p.get("min_amount", 7_500_000))
        self.min_materiality = float(p.get("min_materiality", 0.01))

    def fetch(self) -> pl.DataFrame:
        frames = [f for f in (self.quiver.gov_contracts() if self.quiver else pl.DataFrame(),
                              self.extra_loader() if self.extra_loader else pl.DataFrame()) if not f.is_empty()]
        if not frames:
            return pl.DataFrame()
        return pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        if raw.is_empty():
            return pl.DataFrame()
        df = parse_dt(parse_dt(raw, "Date", "public_time"), "action_date", "event_time")
        if "Source" not in df.columns:
            df = df.with_columns(pl.lit(None, pl.Utf8).alias("Source"))
        if "Url" not in df.columns:
            df = df.with_columns(pl.lit(None, pl.Utf8).alias("Url"))
        df = (df.with_columns(pl.col("Ticker").str.to_uppercase().alias("ticker"),
                              pl.col("Amount").cast(pl.Float64, strict=False).alias("amount"),
                              pl.col("Source").fill_null(QUIVER_SOURCE).alias("src"))
                .filter(pl.col("ticker").is_not_null() & (pl.col("amount") > 0)))
        agg = (df.group_by(["ticker", "public_time", "src"])
                 .agg(pl.col("Url").drop_nulls().first().alias("url"),
                      pl.col("amount").sum().alias("total"), pl.len().alias("n_awards"),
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
                public_time=to_utc(ev["public_time"]), source=ev["src"],
                sub_type="dod" if ev["src"].startswith("dod") else None,
                evidence=([ev["url"]] if ev.get("url") else [])
                + [f"https://www.usaspending.gov/search/?hash=&recipient={t}",
                   f"https://www.quiverquant.com/governmentcontracts/{t}"],
                meta={"total": round(ev["total"]), "n_awards": ev["n_awards"], "largest": round(ev["largest"]),
                      "materiality": round(ev["materiality"], 4), "materiality_basis": ev["materiality_basis"],
                      "agencies": ev["agencies"][:4], "description": (ev["top_description"] or "")[:200],
                      "dedup_key": str(ev["public_time"].date())},
            ))
        return out


# =============================================================================== DoD (tempo quase real)
def dod_rows_from_awards(awards: list[dict], published: datetime, url: str, aliases, name_index) -> list[dict]:
    """Contratos de um artigo do DoD → linhas no formato Quiver govcontractsall (só os mapeados a ticker)."""
    from radar.sources.dod import match_company
    pub = published.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    rows = []
    for a in awards:
        t = match_company(a["company"], aliases, name_index)
        if not t:
            continue
        rows.append({"Ticker": t, "Date": pub, "action_date": pub, "Amount": a["amount"],
                     "Agency": f"DoD {a['branch'] or ''}".strip(), "Description": a["text"][:300],
                     "Company": a["company"], "Source": "dod:contracts", "Url": url})
    return rows


def poll_dod(store, dod, aliases, name_index, max_age_days: int = 5) -> dict:
    """Lê os artigos novos do RSS de contratos do DoD e guarda os contratos mapeados em raw_events."""
    arts = dod.recent_articles()
    keys = [a["url"] for a in arts]
    known = set(store.query("SELECT event_key FROM raw_events WHERE source = 'dod' AND dataset = 'contracts' "
                            "AND event_key IN (SELECT unnest(?))", [keys])["event_key"].to_list()) if keys else set()
    now = datetime.now(timezone.utc)
    out, n_awards, n_mapped, blocked = [], 0, 0, 0
    for a in arts:
        if a["url"] in known or not a["published"] or now - a["published"] > timedelta(days=max_age_days):
            continue
        try:
            awards = dod.article_awards(a["url"])
        except Exception as exc:  # noqa: BLE001
            # 2026-12-02: o war.gov passou a recusar (403) as páginas dos artigos a clientes automáticos; o RSS só
            # traz títulos. Não se contorna o bloqueio: o artigo fica por ler (tenta de novo no próximo ciclo).
            if str(getattr(exc, "status", "")) in ("401", "403"):
                blocked += 1
                continue
            raise
        rows = dod_rows_from_awards(awards, a["published"], a["url"], aliases, name_index)
        n_awards += len(awards)
        n_mapped += len(rows)
        out.append({"source": "dod", "dataset": "contracts", "event_key": a["url"], "ticker": None,
                    "event_date": a["published"].date(), "public_date": a["published"].date(),
                    "payload": json.dumps(rows), "ingested_at": now})
    if out:
        store.upsert_df("raw_events", pl.DataFrame(out, schema={
            "source": pl.Utf8, "dataset": pl.Utf8, "event_key": pl.Utf8, "ticker": pl.Utf8, "event_date": pl.Date,
            "public_date": pl.Date, "payload": pl.Utf8, "ingested_at": pl.Datetime("us", "UTC")}))
    log.info("dod_poll", articles=len(out), awards=n_awards, mapped=n_mapped, blocked=blocked)
    return {"articles": len(out), "awards": n_awards, "mapped": n_mapped, "blocked": blocked}


def dod_contract_rows(store, days: int = 10, today: date | None = None) -> pl.DataFrame:
    since = (today or date.today()) - timedelta(days=days)
    payloads = store.query("SELECT payload FROM raw_events WHERE source = 'dod' AND dataset = 'contracts' "
                           "AND public_date >= ? AND payload <> '[]'", [since])["payload"].to_list()
    rows = [x for p in payloads for x in json.loads(p)]
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()
