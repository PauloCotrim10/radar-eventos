"""TA001 ORB_5M — rompimento da faixa de abertura de 5 minutos (intradiário, só compras).

Dados: barras de 5 minutos da Massive (`/v2/aggs/ticker/{t}/range/5/minute`), só a sessão regular (9:30–16:00 NY),
guardadas em <data_dir>/technical/intraday/{ticker}.parquet.

Regras PRÉ-REGISTADAS (versão 0.1.0, não otimizadas):
- faixa de abertura (OR) = a 1.ª barra de 5 min (9:30–9:35): máxima ORH, mínima ORL;
- RVOL: volume dessa barra ≥ RVOL_MIN × média do volume da 1.ª barra nas 20 sessões ANTERIORES (sazonal por hora);
- sinal: 1.ª barra de 5 min, entre 9:35 e 11:00, que FECHA acima de ORH;
- entrada: abertura da barra seguinte (nunca na barra do sinal) + custos;
- stop: ORL (invalidação da faixa); sem entrada se o risco (entrada − ORL) for < 0,1% do preço (ruído);
- alvo: entrada + 2R; senão, saída no fecho da barra das 15:55 (nada fica de um dia para o outro);
- stop e alvo na mesma barra → conta o stop (pior caso).
Filtro de ESTADO (+STATE, radar/technical/state.py, no fecho da sessão ANTERIOR): ALTA média ou CONSOLIDAÇÃO curta,
e nunca BAIXA longa.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from pathlib import Path

import polars as pl

from radar.core.logging import get_logger

log = get_logger("technical.intraday")
NY = "America/New_York"
PARAMS = {"rvol_min": 1.5, "rvol_lookback": 20, "last_entry": time(11, 0), "target_r": 2.0, "min_risk_pct": 0.001,
          "exit_bar": time(15, 55)}
VERSION = "0.1.0"


def fetch_5m(massive, ticker: str, start: date, end: date, out_dir: Path) -> pl.DataFrame:
    p = out_dir / f"{ticker}.parquet"
    if p.exists():
        return pl.read_parquet(p)
    rows, url = [], f"/v2/aggs/ticker/{ticker}/range/5/minute/{start}/{end}"
    params: dict | None = {"limit": 50000, "adjusted": "true", "sort": "asc"}
    while url:
        js = massive.get_json(url, params, ttl=0) or {}
        rows += js.get("results") or []
        url, params = js.get("next_url"), None
    if not rows:
        df = pl.DataFrame(schema={"ts": pl.Datetime("ms", NY), "open": pl.Float64, "high": pl.Float64,
                                  "low": pl.Float64, "close": pl.Float64, "volume": pl.Float64})
    else:
        df = pl.DataFrame(rows).select(
            ts=pl.from_epoch(pl.col("t"), time_unit="ms").dt.replace_time_zone("UTC").dt.convert_time_zone(NY),
            open=pl.col("o").cast(pl.Float64), high=pl.col("h").cast(pl.Float64), low=pl.col("l").cast(pl.Float64),
            close=pl.col("c").cast(pl.Float64), volume=pl.col("v").cast(pl.Float64))
        tm = pl.col("ts").dt.time()
        df = df.filter((tm >= time(9, 30)) & (tm < time(16, 0)))
    out_dir.mkdir(parents=True, exist_ok=True)
    df.write_parquet(p)
    return df


def orb_trades(bars: pl.DataFrame, ticker: str, slip: float, p: dict = PARAMS) -> list[dict]:
    """Simula o ORB_5M num ticker (todas as sessões); devolve um dict por trade (com o dia do sinal)."""
    if bars.is_empty():
        return []
    b = bars.with_columns(d=pl.col("ts").dt.date(), tm=pl.col("ts").dt.time()).sort("ts")
    first = b.filter(pl.col("tm") == time(9, 30)).select("d", orh="high", orl="low", or_vol="volume").sort("d")
    first = first.with_columns(or_avg=pl.col("or_vol").shift(1).rolling_mean(p["rvol_lookback"]))
    first = first.filter(pl.col("or_vol") >= p["rvol_min"] * pl.col("or_avg"))
    out = []
    by_day = {k[0]: g for k, g in b.partition_by("d", as_dict=True).items()}
    for r in first.iter_rows(named=True):
        g = by_day.get(r["d"])
        if g is None:
            continue
        rows = g.select("tm", "open", "high", "low", "close").rows()
        sig_i = next((i for i, (tm, o, h, lo, c) in enumerate(rows)
                      if time(9, 35) <= tm < p["last_entry"] and c > r["orh"]), None)
        if sig_i is None or sig_i + 1 >= len(rows):
            continue
        entry = rows[sig_i + 1][1] * (1 + slip)
        stop = r["orl"]
        risk = entry - stop
        if risk <= 0 or risk / entry < p["min_risk_pct"]:
            continue
        target = entry + p["target_r"] * risk
        px, reason, exit_tm = None, None, None
        for tm, o, h, lo, c in rows[sig_i + 1:]:
            if lo <= stop:
                px, reason, exit_tm = min(o, stop) if tm != rows[sig_i + 1][0] else stop, "stop", tm
                break
            if h >= target:
                px, reason, exit_tm = max(o, target) if tm != rows[sig_i + 1][0] else target, "target", tm
                break
            if tm >= p["exit_bar"]:
                px, reason, exit_tm = c, "close", tm
                break
        if px is None:                       # sessão curta (véspera de feriado): sai no último fecho
            px, reason, exit_tm = rows[-1][4], "close", rows[-1][0]
        ex = px * (1 - slip)
        out.append({"ticker": ticker, "date": r["d"], "entry_tm": rows[sig_i + 1][0], "exit_tm": exit_tm,
                    "entry": entry, "stop": stop, "exit": ex, "ret": ex / entry - 1, "r": (ex - entry) / risk,
                    "reason": reason, "rvol": r["or_vol"] / r["or_avg"]})
    return out


def prev_session_state(daily_state: pl.DataFrame) -> pl.DataFrame:
    """Estado no fecho da sessão ANTERIOR, indexado pelo dia de negociação (sem olhar para o próprio dia)."""
    s = daily_state.sort("ticker", "date").select(
        "ticker", "date",
        p_s=pl.col("state_s").shift(1).over("ticker"), p_m=pl.col("state_m").shift(1).over("ticker"),
        p_l=pl.col("state_l").shift(1).over("ticker"))
    return s


STATE_OK = ((pl.col("p_m") == "UP") | (pl.col("p_s") == "RANGE")) & (pl.col("p_l").fill_null("NA") != "DOWN")


def simulate_day_portfolio(trades: pl.DataFrame, equity0: float, policy, fee: float = 1.0,
                           days: list | None = None) -> pl.DataFrame:
    """Carteira intradiária com a política: por ordem de hora de entrada, 0,25% de risco/trade, 5%/posição,
    50% bruto e 10 posições em simultâneo; tudo fecha no mesmo dia. Travões de DD e perda diária como no diário."""
    r = policy.risk
    eq, peak, prev_day_ret, rows = equity0, equity0, 0.0, []
    for d, g in trades.sort("date", "entry_tm").group_by("date", maintain_order=True):
        mult = policy.risk_multiplier(1 - eq / peak)
        pnl, n, open_ = 0.0, 0, []
        if mult is not None and prev_day_ret >= -r["daily_loss_limit_pct"] / 100:
            for t in g.iter_rows(named=True):
                open_ = [x for x in open_ if x[0] > t["entry_tm"]]   # posições ainda abertas a essa hora
                if len(open_) >= r["max_concurrent_positions"]:
                    continue
                q = policy.size(eq, t["entry"], t["stop"], mult)
                val = q * t["entry"]
                if q <= 0 or sum(x[1] for x in open_) + val > r["max_gross_exposure_pct"] / 100 * eq:
                    continue
                open_.append((t["exit_tm"], val))
                pnl += q * (t["exit"] - t["entry"]) - 2 * fee
                n += 1
        prev_day_ret = pnl / eq
        eq += pnl
        peak = max(peak, eq)
        rows.append({"date": d[0], "equity": eq, "trades": n, "gross": 0.0, "positions": n})
    if not rows:
        return pl.DataFrame()
    out = pl.DataFrame(rows)
    if days:   # todos os dias de negociação (sem trades = capital igual) → métricas anualizadas corretas
        out = pl.DataFrame({"date": sorted(days)}).join(out, on="date", how="left").with_columns(
            pl.col("equity").forward_fill().fill_null(equity0), pl.col("trades").fill_null(0),
            pl.col("positions").fill_null(0), pl.col("gross").fill_null(0.0))
    return out
