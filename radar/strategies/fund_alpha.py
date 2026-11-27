"""Ranking de fundos 13F pelo alpha histórico das suas compras (sub-sinal f13f do módulo J).

Ideia: um fundo cujas compras "com convicção" (posições novas ou reforços grandes) bateram o SPY nos 60/90 dias
seguintes à entrega pública do 13F tem mais peso no sinal f13f; um fundo que historicamente perde para o SPY
tem menos.

Sem look-ahead:
- entrada no primeiro fecho DEPOIS do dia da entrega (o 13F pode ter sido entregue depois do fecho);
- só entram no ranking compras cujo horizonte de 90 dias já terminou à data `as_of`;
- o alpha médio é encolhido para 0 conforme o nº de compras (n / (n + prior)), para fundos com pouco
  histórico não terem pesos extremos.

Fonte: Quiver /live/sec13fchanges?date=AAAAMMDD (histórico desde ~nov/2021, tickers já mapeados).
As funções puras (conviction_buys, buy_alphas, fund_ranking) são testáveis sem rede; os pesos entram no
sinal em money_flow.f13f_events.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.logging import get_logger

log = get_logger("fund_alpha")

BUY_SCHEMA = {"fund": pl.Utf8, "ticker": pl.Utf8, "filed": pl.Date, "period": pl.Date, "value": pl.Float64,
              "change_pct": pl.Float64, "new_position": pl.Boolean}


def _num(df: pl.DataFrame, col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Float64, strict=False) if col in df.columns else pl.lit(None, pl.Float64)


# =============================================================================== compras com convicção
def conviction_buys(changes: pl.DataFrame, stock_tickers: set[str] | None = None, min_increase: float = 0.5,
                    min_value: float = 100_000) -> pl.DataFrame:
    """Linhas Quiver de 13F changes → compras com convicção.

    Compra com convicção = posição nova (Change_Pct nulo, ou ações detidas == ações compradas) ou reforço de
    pelo menos `min_increase` (50%) nas ações, com valor ≥ `min_value` USD. `stock_tickers` limita a ações
    (exclui ETFs, obrigações, opções), incluindo deslistadas para não haver viés de sobrevivência.
    """
    if changes.is_empty() or "Fund" not in changes.columns:
        return pl.DataFrame(schema=BUY_SCHEMA)
    df = changes.with_columns(
        fund=pl.col("Fund").cast(pl.Utf8),
        ticker=pl.col("Ticker").cast(pl.Utf8).str.to_uppercase(),
        filed=pl.col("Date").cast(pl.Utf8).str.slice(0, 10).str.to_date(strict=False),
        period=pl.col("ReportPeriod").cast(pl.Utf8).str.slice(0, 10).str.to_date(strict=False),
        value=_num(changes, "Change"),
        change_pct=_num(changes, "Change_Pct"),
        shares=_num(changes, "Change_Share"),
        held=_num(changes, "Held"),
    ).with_columns(
        new_position=(pl.col("value") > 0) & (
            pl.col("change_pct").is_null() | ((pl.col("held") > 0) & (pl.col("held") == pl.col("shares")))),
    )
    df = df.filter(
        pl.col("fund").is_not_null() & pl.col("ticker").is_not_null() & pl.col("filed").is_not_null()
        & pl.col("period").is_not_null() & (pl.col("value") >= min_value)
        & (pl.col("new_position") | (pl.col("change_pct") >= min_increase))
    )
    if stock_tickers is not None:
        df = df.filter(pl.col("ticker").is_in(list(stock_tickers)))
    return (df.select(list(BUY_SCHEMA)).cast(BUY_SCHEMA)
            .unique(["fund", "ticker", "filed", "period"], keep="first", maintain_order=True))


# =============================================================================== alpha de cada compra
def buy_alphas(buys: pl.DataFrame, prices: pl.DataFrame, benchmark: str = "SPY",
               horizons: tuple[int, ...] = (60, 90), clip: tuple[float, float] = (-1.0, 3.0),
               drop_first_period: bool = True) -> pl.DataFrame:
    """Retorno de cada compra a `horizons` dias de calendário desde o 1.º fecho depois da entrega, menos o SPY.

    prices: ticker, date, close (inclui o benchmark). Amendments: conta só a 1.ª entrega de cada
    (fundo, ticker, trimestre). Compras cujo horizonte ainda não acabou ficam com alpha nulo.
    `drop_first_period`: ignora o 1.º trimestre de cada fundo no histórico — sem trimestre anterior o Quiver
    marca todas as posições como novas.
    Devolve buys + entry_date, alpha_{h}, end_{h} (data em que o horizonte acaba).
    """
    if buys.is_empty() or prices.is_empty():
        return pl.DataFrame()
    b = buys.sort("filed").unique(["fund", "ticker", "period"], keep="first")
    if drop_first_period:  # 1.º trimestre de cada fundo no histórico: tudo parece "posição nova" (sem base)
        b = b.filter(pl.col("period") > pl.col("period").min().over("fund"))
    b = b.with_columns(entry_target=pl.col("filed") + pl.duration(days=1))
    px = prices.select("ticker", pl.col("date").cast(pl.Date), pl.col("close").cast(pl.Float64)) \
        .drop_nulls().filter(pl.col("close") > 0).sort("ticker", "date")
    last_day = px["date"].max()
    bench = px.filter(pl.col("ticker") == benchmark).select("date", bench_close="close")
    if bench.is_empty():
        raise ValueError(f"sem preços do benchmark {benchmark} em prices_daily")

    entry = px.rename({"date": "entry_date", "close": "entry_close"})
    out = b.sort("entry_target").join_asof(entry.sort("entry_date"), left_on="entry_target", right_on="entry_date",
                                           by="ticker", strategy="forward", tolerance="10d", check_sortedness=False)
    out = out.filter(pl.col("entry_close").is_not_null())
    out = out.sort("entry_date").join_asof(bench.rename({"date": "b_entry_date", "bench_close": "bench_entry"}),
                                           left_on="entry_date", right_on="b_entry_date", strategy="backward")
    for h in horizons:
        out = out.with_columns((pl.col("entry_date") + pl.duration(days=h)).alias(f"end_{h}")).sort(f"end_{h}")
        ex = px.rename({"date": f"exit_date_{h}", "close": f"exit_{h}"})
        out = out.join_asof(ex.sort(f"exit_date_{h}"), left_on=f"end_{h}", right_on=f"exit_date_{h}", by="ticker",
                            strategy="backward", check_sortedness=False)
        bx = bench.rename({"date": f"b_exit_date_{h}", "bench_close": f"bexit_{h}"})
        out = out.join_asof(bx.sort(f"b_exit_date_{h}"), left_on=f"end_{h}", right_on=f"b_exit_date_{h}",
                            strategy="backward")
        complete = (pl.col(f"end_{h}") <= last_day) & (pl.col(f"exit_date_{h}") > pl.col("entry_date"))
        raw = (pl.col(f"exit_{h}") / pl.col("entry_close") - 1).clip(*clip)
        out = out.with_columns(
            pl.when(complete).then(raw - (pl.col(f"bexit_{h}") / pl.col("bench_entry") - 1)).otherwise(None)
            .alias(f"alpha_{h}"))
    keep = list(buys.columns) + ["entry_date"] + [c for h in horizons for c in (f"alpha_{h}", f"end_{h}")]
    return out.select([c for c in keep if c in out.columns]).sort("fund", "filed", "ticker")


# =============================================================================== ranking
def fund_ranking(alphas: pl.DataFrame, as_of: date, horizon: int = 90, min_buys: int = 10, min_periods: int = 3,
                 prior_buys: float = 20, alpha_scale: float = 0.05, weight_min: float = 0.5,
                 weight_max: float = 2.0) -> pl.DataFrame:
    """Ranking dos fundos pelo alpha médio a `horizon` dias, só com compras cujo horizonte terminou até `as_of`.

    shrunk_alpha = alpha médio × n / (n + prior_buys)       (encolhe fundos com pouco histórico para 0)
    weight       = 1 + shrunk_alpha / alpha_scale, limitado a [weight_min, weight_max]
                   (com alpha_scale = 5%: +5% de alpha → peso 2; −2,5% → 0,5)
    Fundos com menos de `min_buys` compras ou `min_periods` trimestres ficam com peso neutro (1).
    """
    a = f"alpha_{horizon}"
    if alphas.is_empty() or a not in alphas.columns:
        return pl.DataFrame()
    df = alphas.filter(pl.col(a).is_not_null() & (pl.col(f"end_{horizon}") <= as_of))
    if df.is_empty():
        return pl.DataFrame()
    other = [c for c in alphas.columns if c.startswith("alpha_") and c != a]
    g = df.group_by("fund").agg(
        n_buys=pl.len(), n_periods=pl.col("period").n_unique(),
        **{c: pl.col(c).mean() for c in other}, **{a: pl.col(a).mean()},
        hit_90=(pl.col(a) > 0).mean(),
    )
    eligible = (pl.col("n_buys") >= min_buys) & (pl.col("n_periods") >= min_periods)
    g = g.with_columns(shrunk_alpha=pl.when(eligible).then(pl.col(a) * pl.col("n_buys") / (pl.col("n_buys") + prior_buys))
                       .otherwise(0.0))
    g = g.with_columns(weight=(1 + pl.col("shrunk_alpha") / alpha_scale).clip(weight_min, weight_max).round(3),
                       as_of=pl.lit(as_of))
    g = g.sort(["shrunk_alpha", "n_buys"], descending=[True, True])
    return g.with_columns(rank=pl.int_range(1, pl.len() + 1).cast(pl.Int32))


def weights_from_ranking(ranking: pl.DataFrame) -> dict[str, float]:
    if ranking.is_empty():
        return {}
    return {r["fund"]: float(r["weight"]) for r in ranking.select("fund", "weight").iter_rows(named=True)}


# =============================================================================== backfill (rede + base)
def backfill_step(store, quiver, start: date, stock_tickers: set[str], max_pages: int = 120,
                  min_increase: float = 0.5, min_value: float = 100_000, today: date | None = None,
                  settle_days: int = 2) -> dict:
    """Descarrega dias ainda não processados (do mais antigo para o mais recente) até gastar `max_pages`.

    Um dia só fica marcado como feito quando todas as páginas foram lidas e tem mais de `settle_days` dias
    (as entregas do próprio dia ainda podem chegar). Um dia começado é sempre acabado (mesmo que passe o limite).
    """
    today = today or date.today()
    end = today - timedelta(days=settle_days)
    done = set(store.query("SELECT day FROM f13f_days")["day"].to_list()) if start <= end else set()
    todo = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    todo = [d for d in todo if d not in done]
    pages_used, days_done, buys_total = 0, 0, 0
    size = getattr(quiver, "SEC13F_PAGE_SIZE", 10_000)

    def fetch_day(day: date) -> tuple[int, int, pl.DataFrame]:
        nonlocal pages_used
        frames, page, rows = [], 0, 0
        while True:
            page += 1
            df = quiver.sec13f_changes_day(day, page)
            pages_used += 1
            rows += df.height
            if not df.is_empty():
                frames.append(df)
            if df.height < size or page >= 200:
                break
        raw = pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()
        buys = conviction_buys(raw, stock_tickers, min_increase, min_value)
        if not buys.is_empty():
            store.upsert_df("f13f_buys", buys)
        return page, rows, buys

    for day in todo:
        if pages_used >= max_pages:
            break
        page, rows, buys = fetch_day(day)
        store.upsert_df("f13f_days", pl.DataFrame([{
            "day": day, "pages": page, "rows": rows, "buys": buys.height, "done_at": datetime.now(timezone.utc)}],
            schema={"day": pl.Date, "pages": pl.Int32, "rows": pl.Int32, "buys": pl.Int32,
                    "done_at": pl.Datetime("us", "UTC")}))
        days_done += 1
        buys_total += buys.height
    remaining = len(todo) - days_done
    recent = 0
    if remaining == 0 and pages_used < max_pages:
        # histórico em dia: lê também os últimos dias (ainda abertos) sem os dar por feitos — os sinais ao vivo
        # ficam a minutos da Quiver em vez de esperar `settle_days`; a escrita é idempotente
        for i in range(settle_days, -1, -1):
            _, _, buys = fetch_day(today - timedelta(days=i))
            recent += buys.height
    log.info("f13f_backfill_step", days=days_done, pages=pages_used, buys=buys_total, remaining_days=remaining,
             recent_buys=recent, last=str(todo[days_done - 1]) if days_done else None)
    return {"days": days_done, "pages": pages_used, "buys": buys_total + recent, "remaining_days": remaining}


# =============================================================================== sinais ao vivo (validados no backtest)
def live_conviction_signals(store, weights: dict[str, float], today: date | None = None, lookback_days: int = 7,
                            top_weight: float = 1.5, min_consensus: int = 3) -> list:
    """Os mesmos sinais que o backtest validou (radar/backtest/signals.f13f_signals), sobre f13f_buys:
    - f13f_top: compra com convicção de um fundo com peso ≥ top_weight no ranking atual;
    - f13f_consensus: o N-ésimo fundo com convicção no mesmo ticker e trimestre (sinal na data dessa entrega).
    Ignora o 1.º trimestre de cada fundo no histórico. public_time = data da entrega (só data → sessão seguinte).
    """
    from radar.core.signal import Direction, Signal
    today = today or date.today()
    since = today - timedelta(days=lookback_days)
    b = store.query("""
        WITH first AS (SELECT fund, min(period) AS p0 FROM f13f_buys GROUP BY fund),
             keys AS (SELECT DISTINCT ticker, period FROM f13f_buys WHERE filed >= ?),
             dedup AS (SELECT b.fund, b.ticker, b.period, min(b.filed) AS filed,
                              any_value(b.new_position) AS new_position, max(b.value) AS value
                       FROM f13f_buys b JOIN keys k ON b.ticker = k.ticker AND b.period = k.period
                       GROUP BY b.fund, b.ticker, b.period)
        SELECT d.* FROM dedup d JOIN first f ON d.fund = f.fund WHERE d.period > f.p0""", [since])
    out = []
    if b.is_empty():
        return out
    def ts(d):
        return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    recent = b.filter(pl.col("filed") >= since)
    for r in recent.iter_rows(named=True):
        w = weights.get(r["fund"])
        if w is not None and w >= top_weight:
            out.append(Signal(
                ticker=r["ticker"], strategy="money_flow", sub_type="f13f_top", event_type="top_fund_buy",
                direction=Direction.BULL, strength=float(min(80, max(40, 40 + (w - top_weight) / 0.5 * 20))),
                confidence=0.35, expected_horizon=60, event_time=ts(r["filed"]), public_time=ts(r["filed"]),
                source="quiver:13f", evidence=["https://www.quiverquant.com/sec13f/"],
                meta={"fund": r["fund"], "weight": round(w, 3), "new_position": r["new_position"],
                      "value": round(r["value"] or 0), "period": str(r["period"]), "dedup_key": f"{r['fund']}:{r['period']}"}))
    cons = (b.sort("filed").with_columns(k=pl.col("fund").cum_count().over("ticker", "period"))
            .filter((pl.col("k") == min_consensus) & (pl.col("filed") >= since)))
    for r in cons.iter_rows(named=True):
        funds = b.filter((pl.col("ticker") == r["ticker"]) & (pl.col("period") == r["period"]))["fund"].to_list()[:6]
        out.append(Signal(
            ticker=r["ticker"], strategy="money_flow", sub_type="f13f_consensus", event_type="funds_consensus_buy",
            direction=Direction.BULL, strength=55.0, confidence=0.3, expected_horizon=60, event_time=ts(r["filed"]),
            public_time=ts(r["filed"]), source="quiver:13f", evidence=["https://www.quiverquant.com/sec13f/"],
            meta={"n_funds": min_consensus, "funds": funds, "period": str(r["period"]), "dedup_key": str(r["period"])}))
    return out


def stock_tickers_from_store(store) -> set[str]:
    return set(store.query("SELECT ticker FROM tickers WHERE type IN ('CS', 'ADRC')")["ticker"].to_list())


def compute_ranking(store, as_of: date | None = None, benchmark: str = "SPY", horizons=(60, 90),
                    **ranking_kw) -> pl.DataFrame:
    """Lê f13f_buys + preços, calcula o alpha de cada compra e grava o ranking em fund_alpha."""
    as_of = as_of or date.today()
    buys = store.query("SELECT * FROM f13f_buys")
    if buys.is_empty():
        return pl.DataFrame()
    prices = store.query(
        "SELECT ticker, date, close FROM prices_daily WHERE ticker = ? "
        "OR ticker IN (SELECT DISTINCT ticker FROM f13f_buys)", [benchmark])
    alphas = buy_alphas(buys, prices, benchmark, tuple(horizons))
    rk = fund_ranking(alphas, as_of, horizon=max(horizons), **ranking_kw)
    if rk.is_empty():
        return rk
    cols = ["fund", "as_of", "n_buys", "n_periods", "alpha_60", "alpha_90", "hit_90", "shrunk_alpha", "weight", "rank"]
    rk = rk.with_columns([pl.lit(None, pl.Float64).alias(c) for c in cols if c not in rk.columns]).select(cols)
    store.execute("DELETE FROM fund_alpha")
    store.upsert_df("fund_alpha", rk)
    log.info("fund_ranking", funds=rk.height, weighted=int((rk["weight"] != 1).sum()), as_of=str(as_of))
    return rk


def load_weights(store) -> dict[str, float]:
    return weights_from_ranking(store.query("SELECT fund, weight FROM fund_alpha"))
