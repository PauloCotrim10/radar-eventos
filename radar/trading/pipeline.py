"""Tickers "na calha" das famílias da fase 0b (Divergência RSI 1h e Momentum ações), com convicção 0 a 100.

Pedido do utilizador (2026-12-03): separador no dashboard com os tickers mais perto de entrar, ordenados por
convicção. NÃO é um sinal novo nem muda as regras de entrada (divergence.py / momentum.py) — só mostra quão perto
cada ticker está de as cumprir, e a bússola SPY que as autoriza ("trend is your friend").

Divergência RSI 1h (20 ETFs, barras de 1h da sessão de NY):
  sinal confirmado agora → 100. Senão:
  • fundo anterior com RSI < 30 nos últimos 40 barras (25): 25 se < 30, a descer até 0 com RSI 45;
  • preço perto/abaixo desse fundo (20): 20 se o mínimo atual ≤ fundo, 0 a 3% acima;
  • RSI atual acima do RSI desse fundo com o preço perto dele — divergência a formar (15, na proporção do ponto anterior);
  • RSI de 1h baixo agora (30): 30 com RSI ≤ 30, 0 com RSI ≥ 60;
  • bússola R1 (10): ALTA 10, LATERAL 5, BAIXA 0.
Momentum ações (12-1 meses, mesmos filtros de momentum.rank):
  • posição no ranking (50): 50 × (1 − (posição − 1) / 40) — 1.º = 50, 20.º = 26, 40.º = 1;
  • tendência própria (20): fecho > MM50 (10) e MM50 > MM200 (10);
  • último mês a favor (10): retorno das 21 sessões ≥ 0 → 10, a cair até 0 com −10%;
  • bússola R2 (20): ALTA 20, LATERAL 10, BAIXA 0.
  Top 20 = entra no próximo rebalanceamento (se a bússola estiver em ALTA e existir na eToro).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import polars as pl

from radar.core.logging import get_logger
from radar.trading import divergence as dv
from radar.trading import momentum as mo

log = get_logger("trading.pipeline")
SHOW_MOM = 40

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pipe_div (
    ticker VARCHAR, conviction INTEGER, estado VARCHAR, price DOUBLE, rsi_now DOUBLE, pivot_low DOUBLE,
    pivot_rsi DOUBLE, dist_pivot DOUBLE, c_pivot INTEGER, c_near INTEGER, c_div INTEGER, c_rsi INTEGER,
    c_compass INTEGER, aberta BOOLEAN, detalhe VARCHAR, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS pipe_mom (
    ticker VARCHAR, conviction INTEGER, estado VARCHAR, rank INTEGER, mom DOUBLE, ret_1m DOUBLE, close DOUBLE,
    ma50 DOUBLE, ma200 DOUBLE, adv20 DOUBLE, c_rank INTEGER, c_trend INTEGER, c_month INTEGER, c_compass INTEGER,
    aberta BOOLEAN, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS pipe_compass (
    regra VARCHAR, familia VARCHAR, estado VARCHAR, descricao VARCHAR, updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _lin(x: float, full: float, zero: float, pts: float) -> int:
    """pts quando x está em `full`, 0 em `zero`, linear entre os dois (qualquer sentido)."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return 0
    f = (x - zero) / (full - zero)
    return int(round(pts * min(1.0, max(0.0, f))))


COMPASS_PTS = {"ALTA": 1.0, "LATERAL": 0.5}


# ------------------------------------------------------------------------------------------ divergência (pura)
def div_score(bars: pl.DataFrame, r1: str) -> dict | None:
    """Convicção 0–100 de um ETF a partir das barras de 1h já completas (session_bars)."""
    n = bars.height
    if n < dv.RSI_N + 2 * dv.K + 5:
        return None
    lo, c = bars["low"].to_numpy().astype(float), bars["close"].to_numpy().astype(float)
    r = dv.rsi(c)
    comp = int(round(10 * COMPASS_PTS.get(r1, 0.0)))
    sig = dv.last_signal(bars)
    rnow = float(r[-1])
    base = {"price": float(c[-1]), "rsi_now": rnow, "c_compass": comp}
    if sig:
        return base | {"conviction": 100, "estado": "SINAL", "pivot_low": sig["low_prev"], "pivot_rsi": sig["rsi_prev"],
                       "dist_pivot": sig["low"] / sig["low_prev"] - 1, "c_pivot": 25, "c_near": 20, "c_div": 15,
                       "c_rsi": 30, "detalhe": f"divergência confirmada: fundo {sig['low']:.2f} < {sig['low_prev']:.2f} "
                                               f"com RSI {sig['rsi_now']:.0f} > {sig['rsi_prev']:.0f}"}
    piv = [j for j in range(dv.K, n - dv.K) if lo[j] == lo[j - dv.K:j + dv.K + 1].min() and n - 1 - j <= dv.MAX_GAP
           and not math.isnan(r[j])]
    if piv:
        p = min(piv, key=lambda j: r[j])               # o fundo com o RSI mais baixo é a referência da divergência
        prsi, plow = float(r[p]), float(lo[p])
        cur_low = float(lo[max(p + 1, n - 1 - dv.K):].min()) if p < n - 1 else float(lo[-1])
        dist = cur_low / plow - 1
        c_piv = _lin(prsi, dv.RSI_LVL, 45.0, 25)
        c_near = 20 if dist <= 0 else _lin(dist, 0.0, 0.03, 20)
        c_div = int(round(15 * c_near / 20)) if (rnow > prsi and prsi < 45) else 0   # só conta perto do fundo
    else:
        prsi = plow = dist = None
        c_piv = c_near = c_div = 0
    c_rsi = _lin(rnow, dv.RSI_LVL, 60.0, 30)
    conv = min(99, c_piv + c_near + c_div + c_rsi + comp)
    falta = []
    if c_piv < 25:
        falta.append("sem fundo de 1h nas últimas 40 barras" if prsi is None
                     else f"fundo com RSI {prsi:.0f} (precisa < 30)")
    if c_near < 20 and dist is not None:
        falta.append(f"preço {dist:+.1%} acima do fundo")
    if not c_div and prsi is not None:
        falta.append("sem divergência (precisa do preço perto do fundo com RSI mais alto)" if c_near < 10
                     else "RSI ainda abaixo do RSI do fundo")
    if comp < 10:
        falta.append(f"bússola R1 {r1}: sem entradas")
    estado = "a formar" if conv >= 60 else ("em vigilância" if conv >= 35 else "longe")
    return base | {"conviction": conv, "estado": estado, "pivot_low": plow, "pivot_rsi": prsi, "dist_pivot": dist,
                   "c_pivot": c_piv, "c_near": c_near, "c_div": c_div, "c_rsi": c_rsi,
                   "detalhe": "; ".join(x for x in falta if x) or "tudo alinhado — falta a confirmação do fundo (3 barras)"}


# ------------------------------------------------------------------------------------------ momentum (pura)
def mom_scores(ranked: pl.DataFrame, mas: pl.DataFrame, r2: str, show: int = SHOW_MOM) -> pl.DataFrame:
    """ranked: saída de momentum.rank; mas: ticker, ma50, ma200 (por ticker)."""
    if ranked.is_empty():
        return pl.DataFrame()
    n = ranked.height
    comp = int(round(20 * COMPASS_PTS.get(r2, 0.0)))
    t = (ranked.head(show).with_row_index("rank", offset=1)
         .join(mas, on="ticker", how="left")
         .with_columns(ret_1m=pl.col("close") / pl.col("c_skip") - 1))
    t = t.with_columns(
        c_rank=(50 * (1 - (pl.col("rank") - 1) / min(n, show))).round().cast(pl.Int32),
        c_trend=((pl.col("close") > pl.col("ma50")).cast(pl.Int32) * 10
                 + (pl.col("ma50") > pl.col("ma200")).cast(pl.Int32) * 10).fill_null(0),
        c_month=(10 * ((pl.col("ret_1m") + 0.10) / 0.10).clip(0, 1)).round().cast(pl.Int32).fill_null(0),
        c_compass=pl.lit(comp, pl.Int32))
    return t.with_columns(
        conviction=(pl.col("c_rank") + pl.col("c_trend") + pl.col("c_month") + pl.col("c_compass")).cast(pl.Int32),
        estado=pl.when(pl.col("rank") <= mo.TOP_N).then(pl.lit(f"top {mo.TOP_N} — entra no rebalanceamento"))
        .otherwise(pl.lit("reserva")),
    ).select("ticker", "conviction", "estado", pl.col("rank").cast(pl.Int32), "mom", "ret_1m", "close", "ma50",
             "ma200", "adv20", "c_rank", "c_trend", "c_month", "c_compass").sort("conviction", descending=True)


MAS_SQL = """
SELECT ticker, avg(CASE WHEN rn <= 50 THEN close END) AS ma50,
       CASE WHEN count(*) >= 200 THEN avg(close) END AS ma200
FROM (SELECT ticker, close, row_number() OVER (PARTITION BY ticker ORDER BY date DESC) AS rn
      FROM prices_daily WHERE date < ? AND date >= ? AND ticker IN (SELECT unnest(?)))
WHERE rn <= 200 GROUP BY ticker
"""


# ------------------------------------------------------------------------------------------ passo (de hora a hora)
def refresh(store, hourly_fn, spy_closes: list[float], today: date, now: datetime | None = None,
            universe: list[str] | None = None) -> dict:
    """Recalcula as três tabelas. hourly_fn(ticker) → barras de 1h (fetch_hourly); spy_closes até à sessão anterior."""
    from radar.trading import market_regime as mr
    now = now or datetime.now(timezone.utc)
    ensure(store)
    dv.ensure(store)
    mo.ensure(store)
    r1 = mr.daily_trend(spy_closes)[0]
    r2 = mo.trend_r2(spy_closes)
    open_div = set(store.query("SELECT ticker FROM div_trades WHERE status IN ('submitted', 'open')")["ticker"])
    open_mom = set(store.query("SELECT ticker FROM mom_trades WHERE status IN ('submitted', 'open')")["ticker"])

    rows = []
    for t in universe or dv.UNIVERSE:
        try:
            s = div_score(dv.session_bars(hourly_fn(t), now), r1)
        except Exception as exc:  # noqa: BLE001 — um ETF sem dados não pára os outros
            log.warning("pipeline_div_failed", ticker=t, error=str(exc)[:150])
            continue
        if s:
            rows.append({"ticker": t, **s, "aberta": t in open_div, "updated_at": now})
    div = pl.DataFrame(rows) if rows else pl.DataFrame()

    ranked = mo.rank(mo.load_stats(store, today))
    top = ranked.head(SHOW_MOM)["ticker"].to_list() if not ranked.is_empty() else []
    mas = (store.query(MAS_SQL, [today, today - timedelta(days=320), top]) if top
           else pl.DataFrame(schema={"ticker": pl.Utf8, "ma50": pl.Float64, "ma200": pl.Float64}))
    mom = mom_scores(ranked, mas, r2)
    if not mom.is_empty():
        mom = mom.with_columns(aberta=pl.col("ticker").is_in(list(open_mom)), updated_at=pl.lit(now))

    comp = pl.DataFrame([
        {"regra": "R1", "familia": dv.STRATEGY, "estado": r1,
         "descricao": "SPY > MM20 a subir (vs 5 sessões) e > MM50 → ALTA abre longs", "updated_at": now},
        {"regra": "R2", "familia": mo.STRATEGY, "estado": r2,
         "descricao": "SPY > MM200 e MM50 > MM200 → ALTA (re)abre; LATERAL mantém; BAIXA fecha tudo", "updated_at": now}])

    cols = {"pipe_div": div, "pipe_mom": mom, "pipe_compass": comp}
    for name, df in cols.items():
        store.execute(f"DELETE FROM {name}")
        if not df.is_empty():
            want = store.query(f"SELECT * FROM {name} LIMIT 0").columns
            df = df.select([pl.col(c) if c in df.columns else pl.lit(None).alias(c) for c in want])
            _insert(store, name, df)
    log.info("pipeline_refresh", div=div.height, mom=mom.height, r1=r1, r2=r2)
    return {"div": div.height, "mom": mom.height, "r1": r1, "r2": r2}


def _insert(store, name: str, df: pl.DataFrame) -> None:
    ph = ", ".join("?" * df.width)
    for row in df.iter_rows():
        store.execute(f"INSERT INTO {name} VALUES ({ph})", [None if isinstance(v, float) and np.isnan(v) else v
                                                          for v in row])
