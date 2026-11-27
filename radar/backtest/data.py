"""Dados do backtest: snapshot da base em parquet e histórico de cada fonte (guardado em parquet).

Histórico (pedidos feitos uma vez; refazer com refresh=True):
- Quiver insiders e contratos: /live/...?page=N (20 000 linhas por página, da mais recente para trás)
- Quiver Congresso: /bulk/congresstrading (tudo num pedido; colunas convertidas para o formato do /live)
- SEC 8-K: data.sec.gov/submissions/CIK##########.json (Items + hora de aceitação), uma empresa por pedido
- SEC 13D/13G: índices diários form.YYYYMMDD.idx (só data, sem hora → entrada na sessão seguinte)
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

from radar.core.logging import get_logger

log = get_logger("backtest.data")


# =============================================================================== snapshot
def snapshot(store, out_dir: Path) -> dict:
    """Exporta prices_daily e tickers para parquet (corre com a tarefa parada; demora segundos)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    for table in ("prices_daily", "tickers", "f13f_buys"):  # f13f_buys: compras com convicção (ranking 13F)
        p = (out_dir / f"{table}.parquet").as_posix()
        store.execute(f"COPY {table} TO '{p}' (FORMAT PARQUET)")
        res[table] = store.one(f"SELECT count(*) FROM {table}")[0]
    (out_dir / "snapshot.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(), **res}))
    return res


def load_tickers(snap: Path) -> pl.DataFrame:
    return pl.read_parquet(snap / "tickers.parquet")


def load_prices(snap: Path, tickers: list[str] | None = None, start: date | None = None) -> pl.DataFrame:
    lf = pl.scan_parquet(snap / "prices_daily.parquet").select("ticker", "date", "close", "volume")
    if tickers is not None:
        lf = lf.filter(pl.col("ticker").is_in(tickers))
    if start is not None:
        lf = lf.filter(pl.col("date") >= start)
    return lf.collect()


def meta_from_tickers(tk: pl.DataFrame) -> dict[str, dict]:
    return {r["ticker"]: r for r in tk.select("ticker", "liquid", "cap_bucket", "market_cap", "sector", "cik", "name",
                                                "type", "active").iter_rows(named=True)}


# =============================================================================== cache em parquet
def _cached(path: Path, refresh: bool, fn) -> pl.DataFrame:
    if path.exists() and not refresh:
        return pl.read_parquet(path)
    df = fn()
    path.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(path)
    return df


def _pages(quiver, path: str, max_pages: int, label: str) -> pl.DataFrame:
    frames = []
    for page in range(1, max_pages + 1):
        data = quiver.get_json(path, {"page": page}, ttl=0)
        if not isinstance(data, list) or not data:
            break
        frames.append(pl.DataFrame(data, infer_schema_length=None))
        if page % 10 == 0:
            log.info("history_pages", source=label, pages=page)
    if not frames:
        return pl.DataFrame()
    return pl.concat(frames, how="diagonal_relaxed").unique(maintain_order=True)


def quiver_insiders(quiver, cache: Path, refresh: bool = False, max_pages: int = 90) -> pl.DataFrame:
    return _cached(cache / "quiver_insiders.parquet", refresh, lambda: _pages(quiver, "/live/insiders", max_pages, "insiders"))


def quiver_contracts(quiver, cache: Path, refresh: bool = False, max_pages: int = 60) -> pl.DataFrame:
    return _cached(cache / "quiver_contracts.parquet", refresh,
                   lambda: _pages(quiver, "/live/govcontractsall", max_pages, "contracts"))


def congress_bulk_to_live(df: pl.DataFrame) -> pl.DataFrame:
    """Colunas do /bulk/congresstrading → formato do /live/congresstrading usado pelo módulo I."""
    ren = {"Filed": "ReportDate", "Traded": "TransactionDate", "Name": "Representative", "Trade_Size_USD": "Amount"}
    df = df.rename({k: v for k, v in ren.items() if k in df.columns and v not in df.columns})
    return df.with_columns(pl.col("Amount").cast(pl.Float64, strict=False)) if "Amount" in df.columns else df


def quiver_congress(quiver, cache: Path, refresh: bool = False) -> pl.DataFrame:
    def get():
        data = quiver.get_json("/bulk/congresstrading", None, ttl=0)
        return pl.DataFrame(data, infer_schema_length=None) if data else pl.DataFrame()
    return congress_bulk_to_live(_cached(cache / "quiver_congress.parquet", refresh, get))


# =============================================================================== Massive: splits
def massive_splits(massive, cache: Path, refresh: bool = False, since: str = "2021-01-01") -> pl.DataFrame:
    """Todos os splits desde `since` (ticker, execution_date, split_from, split_to), paginado (1000 por página)."""
    def get():
        rows, url = [], "/v3/reference/splits"
        params: dict | None = {"execution_date.gte": since, "limit": 1000, "order": "asc", "sort": "execution_date"}
        while url:
            d = massive.get_json(url, params, ttl=0)
            rows += d.get("results") or []
            url, params = d.get("next_url"), None
        if not rows:
            return pl.DataFrame(schema={"ticker": pl.Utf8, "execution_date": pl.Date, "split_from": pl.Float64,
                                        "split_to": pl.Float64})
        return pl.DataFrame(rows, infer_schema_length=None).select(
            "ticker", pl.col("execution_date").str.to_date(), pl.col("split_from").cast(pl.Float64),
            pl.col("split_to").cast(pl.Float64)).filter((pl.col("split_from") > 0) & (pl.col("split_to") > 0))
    return _cached(cache / "massive_splits.parquet", refresh, get)


# =============================================================================== SEC
def parse_submissions(js: dict, ticker: str) -> list[dict]:
    """Filings 8-K recentes de uma empresa (submissions JSON) → linhas no formato do feed atom (form, items...)."""
    rec = (js.get("filings") or {}).get("recent") or {}
    forms = rec.get("form") or []
    out = []
    cik = str(js.get("cik", "")).zfill(10)
    for i, form in enumerate(forms):
        if form not in ("8-K", "8-K/A"):
            continue
        acc = rec["accessionNumber"][i]
        items = [x.strip() for x in (rec.get("items") or [""] * len(forms))[i].split(",") if x.strip()]
        accepted = rec.get("acceptanceDateTime", [None] * len(forms))[i]
        out.append({"form": form, "cik": cik, "company": js.get("name"), "role": "Filer",
                    "updated": accepted, "accession": acc, "items": items, "ticker": ticker,
                    "href": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"})
    return out


def sec_8k(sec, cik_to_ticker: dict[str, str], cache: Path, refresh: bool = False, since: date = date(2021, 11, 1)) -> pl.DataFrame:
    def get():
        rows = []
        for i, (cik, t) in enumerate(sorted(cik_to_ticker.items()), 1):
            try:
                # sem cache em disco (~3 000 JSON grandes): o resultado fica no parquet
                js = sec.get_json(f"https://data.sec.gov/submissions/CIK{cik}.json", None, ttl=0)
            except Exception as exc:  # noqa: BLE001
                log.warning("submissions_failed", cik=cik, error=str(exc)[:120])
                continue
            rows += parse_submissions(js, t)
            if i % 500 == 0:
                log.info("history_8k", done=i, of=len(cik_to_ticker), rows=len(rows))
        df = pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()
        if df.is_empty():
            return df
        # acceptanceDateTime "2026-11-25T16:30:12.000Z" (UTC)
        return df.filter(pl.col("updated").str.slice(0, 10) >= since.isoformat()).with_columns(
            pl.col("updated").str.replace("Z$", "+00:00").str.replace(r"\.000\+", "+"))
    return _cached(cache / "sec_8k.parquet", refresh, get)


def sec_13dg_index(sec, start: date, end: date, cache: Path, refresh: bool = False) -> pl.DataFrame:
    from radar.core.prices import weekdays
    def get():
        frames = []
        for i, d in enumerate(weekdays(start, end), 1):
            df = sec.daily_index(d)
            if not df.is_empty():
                frames.append(df)
            if i % 200 == 0:
                log.info("history_13dg", done=i, last=str(d))
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()
    return _cached(cache / "sec_13dg_index.parquet", refresh, get)
