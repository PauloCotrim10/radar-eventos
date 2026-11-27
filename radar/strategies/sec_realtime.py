"""SEC EDGAR em tempo quase real: Form 4 (alimenta o módulo B) e 8-K materiais (módulo sec_8k).

Form 4: o feed "getcurrent" lista cada entrega duas vezes (Reporting / Issuer). Só lemos as entregas cujo
emissor (Issuer) está no universo; cada uma custa 2 pedidos (índice JSON + XML). As entregas já lidas ficam em
`raw_events` (source='sec', dataset='form4') com as compras "P" em formato Quiver, para não repetir pedidos.
A Quiver continua a ser a camada completa (~15 min de atraso); a SEC é a camada rápida.

8-K: os Items vêm no próprio feed (sem pedidos extra). Só Items com leitura direcional clara geram sinal;
2.02 (resultados) fica para o módulo de resultados, 7.01/8.01/9.01/5.07 são ruído.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

log = get_logger("sec_realtime")


# =============================================================================== Form 4
def form4_candidates(feed: pl.DataFrame, universe_ciks: set[str], known: set[str]) -> pl.DataFrame:
    """Entregas de Form 4 (não emendas) de emissores do universo que ainda não foram lidas."""
    if feed.is_empty():
        return feed
    return (feed.filter((pl.col("form") == "4") & (pl.col("role").str.to_lowercase() == "issuer")
                        & pl.col("cik").is_in(list(universe_ciks)) & ~pl.col("accession").is_in(list(known)))
            .unique("accession", keep="first", maintain_order=True))


def poll_form4(store, sec, universe_ciks: set[str], count: int = 100, max_filings: int = 60) -> dict:
    """Lê os Form 4 novos e guarda-os em raw_events. Devolve {'feed', 'read', 'purchases'}."""
    feed = sec.current_feed("4", count)
    if feed.is_empty():
        return {"feed": 0, "read": 0, "purchases": 0}
    accs = feed["accession"].unique().to_list()
    known = set(store.query("SELECT event_key FROM raw_events WHERE source = 'sec' AND dataset = 'form4' "
                            "AND event_key IN (SELECT unnest(?))", [accs])["event_key"].to_list())
    todo = form4_candidates(feed, universe_ciks, known).head(max_filings)
    new_buys, rows = 0, []
    for r in todo.iter_rows(named=True):
        filed = datetime.fromisoformat(r["updated"]).astimezone(timezone.utc)
        try:
            tx = sec.form4_rows(r["href"], filed)
        except Exception as exc:  # noqa: BLE001 — uma entrega com problemas não pára as outras
            log.warning("form4_failed", accession=r["accession"], error=str(exc)[:200])
            continue
        buys = [t for t in tx if t["TransactionCode"] == "P" and t["AcquiredDisposedCode"] == "A"]
        new_buys += len(buys)
        rows.append({"source": "sec", "dataset": "form4", "event_key": r["accession"],
                     "ticker": (tx[0]["Ticker"] if tx else None), "event_date": filed.date(),
                     "public_date": filed.date(), "payload": json.dumps(buys),
                     "ingested_at": datetime.now(timezone.utc)})
    if rows:
        store.upsert_df("raw_events", pl.DataFrame(rows, schema={
            "source": pl.Utf8, "dataset": pl.Utf8, "event_key": pl.Utf8, "ticker": pl.Utf8, "event_date": pl.Date,
            "public_date": pl.Date, "payload": pl.Utf8, "ingested_at": pl.Datetime("us", "UTC")}))
    log.info("form4_poll", feed=feed.height, read=len(rows), purchases=new_buys)
    return {"feed": feed.height, "read": len(rows), "purchases": new_buys}


def sec_insider_rows(store, days: int = 45, today: date | None = None) -> pl.DataFrame:
    """Compras de insiders vindas da SEC nos últimos `days` dias, no formato Quiver (para o módulo B)."""
    since = (today or date.today()) - timedelta(days=days)
    payloads = store.query("SELECT payload FROM raw_events WHERE source = 'sec' AND dataset = 'form4' "
                           "AND public_date >= ? AND payload <> '[]'", [since])["payload"].to_list()
    rows = [x for p in payloads for x in json.loads(p)]
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()


# =============================================================================== 8-K
# item → (event_type, direção, strength base, confiança, horizonte em dias)
ITEMS_8K: dict[str, tuple[str, Direction, float, float, int]] = {
    "1.01": ("material_agreement", Direction.BULL, 35, 0.25, 20),
    "1.02": ("agreement_terminated", Direction.BEAR, 35, 0.25, 20),
    "1.03": ("bankruptcy", Direction.BEAR, 90, 0.8, 60),
    "1.05": ("cybersecurity_incident", Direction.BEAR, 50, 0.4, 10),
    "2.01": ("acquisition_completed", Direction.BULL, 25, 0.2, 20),
    "2.05": ("restructuring_costs", Direction.BEAR, 30, 0.25, 20),
    "2.06": ("impairment", Direction.BEAR, 45, 0.35, 20),
    "3.01": ("delisting_notice", Direction.BEAR, 65, 0.5, 20),
    "4.01": ("auditor_change", Direction.BEAR, 35, 0.3, 20),
    "4.02": ("non_reliance_restatement", Direction.BEAR, 75, 0.6, 20),
    "5.01": ("change_in_control", Direction.BULL, 40, 0.3, 20),
}


def eightk_events(feed: pl.DataFrame, cik_to_ticker: dict[str, str], items: dict | None = None) -> pl.DataFrame:
    """Uma linha por (8-K, Item material) de empresas do universo."""
    items = items or ITEMS_8K
    if feed.is_empty() or "items" not in feed.columns:
        return pl.DataFrame()
    rows = []
    for r in feed.filter(pl.col("form").is_in(["8-K", "8-K/A"])).unique("accession", keep="first").iter_rows(named=True):
        t = cik_to_ticker.get(r["cik"])
        if not t:
            continue
        for it in r["items"] or []:
            if it in items:
                rows.append({"ticker": t, "item": it, "accession": r["accession"], "form": r["form"],
                             "company": r["company"], "updated": r["updated"], "href": r["href"],
                             "all_items": list(r["items"])})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


class EightKModule(StrategyModule):
    """Módulo sec_8k: 8-K materiais em tempo quase real (feed SEC)."""

    name = "sec_8k"
    source = "sec"

    def __init__(self, sec=None, params=None, ticker_meta=None) -> None:
        super().__init__(params, ticker_meta)
        self.sec = sec
        self.cik_to_ticker = {str(m.get("cik") or "").zfill(10): t for t, m in (ticker_meta or {}).items()
                              if m.get("cik") and m.get("cap_bucket")}

    def fetch(self) -> pl.DataFrame:
        if self.sec is None:
            raise RuntimeError("SEC EDGAR não configurado (SEC_USER_AGENT em falta)")
        return self.sec.current_feed("8-K", int(self.params.get("feed_count", 100)))

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        return eightk_events(raw, self.cik_to_ticker)

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for r in events.iter_rows(named=True):
            event_type, direction, base, conf, horizon = ITEMS_8K[r["item"]]
            small_mid = self.is_small_mid(r["ticker"])
            amend = r["form"].endswith("/A")
            strength = min(100.0, (base + (15 if small_mid else 0)) * (0.5 if amend else 1.0))
            ts = datetime.fromisoformat(r["updated"]).astimezone(timezone.utc)
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type=f"item_{r['item']}", event_type=event_type,
                direction=direction, strength=strength, confidence=conf, expected_horizon=horizon,
                event_time=ts, public_time=ts, source="sec:8k", evidence=[r["href"]],
                meta={"item": r["item"], "items": r["all_items"], "form": r["form"], "company": r["company"],
                      "dedup_key": r["accession"]},
            ))
        return out
