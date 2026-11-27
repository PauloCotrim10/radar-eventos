"""Módulo D — dados alternativos gratuitos: rankings da App Store (Apple RSS) e patentes (Quiver).

(A Wikipedia e o GDELT entram pelo módulo social; Google Trends fica de fora: não tem API oficial.)

App Store: top 100 grátis e pagas dos EUA, uma vez por dia → tabela appstore_ranks. Sinal "app_breakout" quando uma
app de uma editora cotada (app_publishers.yaml) entra no top 10 (sem lá ter estado nos 14 dias anteriores) ou sobe
≥ 30 lugares face à sua mediana dos 7 dias anteriores (ou entra no top 50 vinda de fora do top 100).
Patentes: cada patente fica guardada (raw_events, quiver/patents) → sinal "patent_surge" quando os últimos 30 dias
têm ≥ 10 patentes e ≥ 3× a média mensal dos 180 dias anteriores (precisa de histórico acumulado: ~3 meses).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import polars as pl
import yaml

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

log = get_logger("altdata")
APPLE = "https://rss.marketingtools.apple.com/api/v2/us/apps/{chart}/100/apps.json"
RANK_SCHEMA = {"day": pl.Date, "chart": pl.Utf8, "rank": pl.Int32, "app_id": pl.Utf8, "name": pl.Utf8, "artist": pl.Utf8}


# =============================================================================== App Store
def fetch_charts(client: httpx.Client | None = None, charts=("top-free", "top-paid"), day: date | None = None) -> pl.DataFrame:
    c = client or httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "radar-eventos/0.1"})
    day = day or date.today()
    rows = []
    for ch in charts:
        r = c.get(APPLE.format(chart=ch))
        r.raise_for_status()
        for i, a in enumerate((r.json().get("feed") or {}).get("results") or [], 1):
            rows.append({"day": day, "chart": ch, "rank": i, "app_id": str(a.get("id")), "name": a.get("name"),
                         "artist": a.get("artistName")})
    return pl.DataFrame(rows, schema=RANK_SCHEMA) if rows else pl.DataFrame(schema=RANK_SCHEMA)


def load_publishers(path: Path | str) -> list[tuple[re.Pattern, str]]:
    p = Path(path)
    if not p.exists():
        return []
    raw = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("publishers") or {}
    return [(re.compile(k, re.I), str(v).upper()) for k, v in raw.items() if v]


def publisher_ticker(artist: str | None, pubs: list[tuple[re.Pattern, str]]) -> str | None:
    for rx, t in pubs:
        if artist and rx.search(artist):
            return t
    return None


def app_events(ranks: pl.DataFrame, pubs, today: date, jump: int = 30) -> pl.DataFrame:
    if ranks.is_empty():
        return pl.DataFrame()
    cur = ranks.filter(pl.col("day") == today)
    hist = ranks.filter((pl.col("day") < today) & (pl.col("day") >= today - timedelta(days=14)))
    if hist["day"].n_unique() < 3:
        return pl.DataFrame()  # sem histórico do ranking não se sabe o que é "subir" (evita falsos sinais no arranque)
    rows = []
    for r in cur.iter_rows(named=True):
        t = publisher_ticker(r["artist"], pubs)
        if not t:
            continue
        h = hist.filter((pl.col("app_id") == r["app_id"]) & (pl.col("chart") == r["chart"]))
        week = h.filter(pl.col("day") >= today - timedelta(days=7))
        med = float(week["rank"].median()) if week.height else 101.0  # fora do top 100 = 101
        was_top10 = h.height > 0 and int(h["rank"].min()) <= 10
        why = None
        if r["rank"] <= 10 and not was_top10:
            why = "entrou no top 10"
        elif med - r["rank"] >= jump and (week.height or r["rank"] <= 50):
            why = f"subiu {med - r['rank']:.0f} lugares"
        if why:
            rows.append({**r, "ticker": t, "median_7d": med, "why": why})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


# =============================================================================== patentes
def patent_events(patents: pl.DataFrame, today: date, min_recent: int = 10, ratio: float = 3.0) -> pl.DataFrame:
    """patents: ticker, date (data da patente). Ritmo dos últimos 30 dias vs média mensal dos 180 anteriores."""
    if patents.is_empty():
        return pl.DataFrame()
    p = patents.with_columns(pl.col("date").cast(pl.Date))
    first = p["date"].min()
    if (today - first).days < 90:
        return pl.DataFrame()  # sem histórico suficiente para uma base
    recent = p.filter(pl.col("date") > today - timedelta(days=30)).group_by("ticker").len("recent")
    base = p.filter((pl.col("date") <= today - timedelta(days=30)) & (pl.col("date") > today - timedelta(days=210))) \
        .group_by("ticker").len("base_n")
    months = min(6.0, max(1.0, ((today - timedelta(days=30)) - first).days / 30))
    j = recent.join(base, on="ticker", how="left").with_columns(base_month=pl.col("base_n").fill_null(0) / months)
    return j.filter((pl.col("recent") >= min_recent) & (pl.col("recent") >= ratio * pl.col("base_month").clip(1, None)))


# =============================================================================== módulo
class AltDataModule(StrategyModule):
    name = "altdata"
    source = "altdata"

    def __init__(self, store=None, params=None, ticker_meta=None, quiver=None, client=None, today: date | None = None):
        super().__init__(params, ticker_meta)
        self.store, self.quiver, self.client, self._today = store, quiver, client, today
        root = Path(__file__).resolve().parents[2]
        self.pubs = load_publishers(root / self.params.get("publishers_file", "app_publishers.yaml"))

    def today(self) -> date:
        return self._today or datetime.now(timezone.utc).date()

    def collect(self) -> dict:
        """Grava o ranking de hoje e as patentes novas (uma vez por dia)."""
        res = {}
        try:
            ranks = fetch_charts(self.client, day=self.today())
            res["apps"] = self.store.upsert_df("appstore_ranks", ranks)
        except Exception as exc:  # noqa: BLE001
            log.warning("appstore_failed", error=str(exc)[:200])
        if self.quiver is not None:
            try:
                pat = self.quiver.patents()
                if not pat.is_empty():
                    now = datetime.now(timezone.utc)
                    rows = pat.select(
                        source=pl.lit("quiver"), dataset=pl.lit("patents"), event_key=pl.col("PatentNumber").cast(pl.Utf8),
                        ticker=pl.col("Ticker"), event_date=pl.col("Date").str.slice(0, 10).str.to_date(strict=False),
                        public_date=pl.col("Date").str.slice(0, 10).str.to_date(strict=False),
                        payload=pl.col("Title"), ingested_at=pl.lit(now)).drop_nulls(["event_key", "ticker"])
                    res["patents"] = self.store.upsert_df("raw_events", rows.unique("event_key"))
            except Exception as exc:  # noqa: BLE001
                log.warning("patents_failed", error=str(exc)[:200])
        return res

    def fetch(self) -> dict:
        t = self.today()
        return {"ranks": self.store.query("SELECT * FROM appstore_ranks WHERE day >= ?", [t - timedelta(days=20)]),
                "patents": self.store.query("SELECT ticker, event_date AS date FROM raw_events WHERE source = 'quiver' "
                                            "AND dataset = 'patents' AND event_date >= ?", [t - timedelta(days=240)])}

    def detect(self, raw: dict) -> dict:
        return {"apps": app_events(raw["ranks"], self.pubs, self.today()),
                "patents": patent_events(raw["patents"], self.today())}

    def run(self) -> list[Signal]:
        return self.to_signals(self.detect(self.fetch()))

    def to_signals(self, events: dict) -> list[Signal]:
        t = datetime.combine(self.today(), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=12)
        out = []
        for r in events["apps"].iter_rows(named=True) if not events["apps"].is_empty() else []:
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type="appstore", event_type="app_breakout",
                direction=Direction.BULL, strength=50.0 if r["rank"] <= 10 else 40.0, confidence=0.25,
                expected_horizon=20, event_time=t, public_time=t, source="apple:rss",
                evidence=[f"https://apps.apple.com/us/app/id{r['app_id']}"],
                meta={"app": r["name"], "publisher": r["artist"], "chart": r["chart"], "rank": r["rank"],
                      "median_7d": r["median_7d"], "why": r["why"], "dedup_key": f"{r['app_id']}:{r['chart']}"}))
        for r in events["patents"].iter_rows(named=True) if not events["patents"].is_empty() else []:
            if not self.meta(r["ticker"]).get("cap_bucket"):
                continue
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, sub_type="patents", event_type="patent_surge",
                direction=Direction.BULL, strength=30.0, confidence=0.15, expected_horizon=60, event_time=t,
                public_time=t, source="quiver:patents", evidence=[f"https://www.quiverquant.com/patents/{r['ticker']}"],
                meta={"recent_30d": r["recent"], "base_month": round(r["base_month"], 1), "dedup_key": str(self.today())}))
        return out
