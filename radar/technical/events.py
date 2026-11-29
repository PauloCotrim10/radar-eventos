"""Camada event-driven (20% da alocação): eventos do radar + gatilho técnico de entrada.

Eventos (sinais históricos do backtest do radar, <data_dir>/backtest/signals.parquet, só bull — política long-only):
- EV_F13F_CONSENSUS — 3+ fundos com compra com convicção no mesmo ticker/trimestre (único que confirmou no teste
  de 27/11 contra o aleatório: +0,34%, t 2,2);
- EV_F13F_TOP — compra de convicção de um fundo do topo do ranking point-in-time;
- EV_PEAD_UP — reação forte ao 8-K de resultados (2.02) → deriva a subir.

Cada evento é testado em duas variantes PRÉ-REGISTADAS (sem afinar):
- "event": entra na abertura seguinte ao dia em que o evento é público;
- "event+trigger": espera até `window` sessões por confirmação técnica — fecho acima da SMA50 e acima da máxima das
  5 sessões anteriores — e entra na abertura seguinte a essa confirmação. Sem confirmação no prazo → não entra.
Saídas iguais nas duas: stop = referência − 2×ATR14, fecho abaixo da SMA50 → sai, prazo máximo 40 sessões.

Dia público: o 1.º dia de negociação cujo fecho (16:00 NY ≈ 21:00 UTC) é posterior a `public_time`.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import polars as pl

from radar.technical.plugins import SIGNAL_COLS

EVENTS = {
    "EV_F13F_CONSENSUS": (pl.col("strategy") == "money_flow") & (pl.col("sub_type") == "f13f_consensus"),
    "EV_F13F_TOP": (pl.col("strategy") == "money_flow") & (pl.col("sub_type") == "f13f_top"),
    "EV_PEAD_UP": (pl.col("strategy") == "earnings_pead"),
}
PARAMS = {"window": 10, "breakout_lookback": 5, "stop_atr": 2.0, "exit_below": "sma50", "max_hold": 40,
          "dedup_days": 30}
VERSION = "0.1.0"


def public_day(events: pl.DataFrame, trading_days: list) -> pl.DataFrame:
    """Junta `date` = 1.º dia de negociação cujo fecho (21:00 UTC) é depois de public_time."""
    cal = pl.DataFrame({"date": trading_days}).sort("date").with_columns(
        close_ts=pl.col("date").cast(pl.Datetime("us", "UTC")) + pl.duration(hours=21))
    ev = events.with_columns(pl.col("public_time").dt.cast_time_unit("us").dt.replace_time_zone("UTC")
                             if events["public_time"].dtype.time_zone is None else
                             pl.col("public_time").dt.cast_time_unit("us")).sort("public_time")
    return ev.join_asof(cal, left_on="public_time", right_on="close_ts", strategy="forward").drop("close_ts")


def load_events(path, trading_days: list) -> pl.DataFrame:
    return events_from_df(pl.read_parquet(path), trading_days)


def events_from_df(s: pl.DataFrame, trading_days: list) -> pl.DataFrame:
    """Sinais do radar (histórico do backtest ou tabela `signals` ao vivo) → eventos com dia público."""
    s = s.filter(pl.col("direction") == "bull")
    frames = []
    for eid, cond in EVENTS.items():
        e = s.filter(cond).select("ticker", "public_time", "strength").with_columns(event_id=pl.lit(eid))
        frames.append(e)
    ev = public_day(pl.concat(frames), trading_days).drop_nulls("date")
    # o mesmo evento repetido para o mesmo ticker (p.ex. vários fundos) → 1 por ticker a cada dedup_days
    ev = ev.sort("event_id", "ticker", "date")
    ev = ev.with_columns(prev=pl.col("date").shift(1).over("event_id", "ticker"))
    ev = ev.filter(pl.col("prev").is_null() | ((pl.col("date") - pl.col("prev")).dt.total_days() > PARAMS["dedup_days"]))
    return ev.drop("prev")


def _signals(rows: pl.DataFrame, sid: str, p=PARAMS) -> pl.DataFrame:
    return rows.select(
        "ticker", "date", strategy_id=pl.lit(sid), version=pl.lit(VERSION), family=pl.lit("Event"),
        score=pl.col("strength").cast(pl.Float64), stop=(pl.col("close") - p["stop_atr"] * pl.col("atr14")),
        target=pl.lit(None, pl.Float64), exit_below=pl.lit(p["exit_below"]), exit_above=pl.lit(None, pl.Utf8),
        max_hold=pl.lit(p["max_hold"], pl.Int32),
    ).filter(pl.col("stop").is_finite() & (pl.col("stop") > 0)).select(SIGNAL_COLS)


def generate(f: pl.DataFrame, events: pl.DataFrame, p=PARAMS) -> pl.DataFrame:
    """Sinais das duas variantes para cada evento, só em membros do universo no dia do evento."""
    f = f.with_columns(prior_high5=pl.col("high").shift(1).rolling_max(p["breakout_lookback"])
                       .over("ticker", order_by="date"))
    base = f.select("ticker", "date", "close", "atr14", "sma50", "prior_high5", "in_universe")
    ev = events.join(base, on=["ticker", "date"]).filter(pl.col("in_universe"))
    out = []
    for eid in EVENTS:
        e = ev.filter(pl.col("event_id") == eid)
        if e.is_empty():
            continue
        out.append(_signals(e, eid))
        # gatilho: 1.º dia em [date, date + window sessões] com fecho > SMA50 e > máxima das 5 sessões anteriores
        days = f.select("ticker", "date").sort("ticker", "date").with_columns(
            k=pl.int_range(pl.len()).over("ticker"))
        e2 = e.select("ticker", ev_date="date", strength="strength").join(
            days.rename({"date": "ev_date", "k": "k0"}), on=["ticker", "ev_date"])
        cand = e2.join(days, on="ticker").filter((pl.col("k") >= pl.col("k0")) & (pl.col("k") <= pl.col("k0") + p["window"]))
        cand = cand.join(base, on=["ticker", "date"]).filter(
            (pl.col("close") > pl.col("sma50")) & (pl.col("close") > pl.col("prior_high5")))
        first = cand.sort("date").group_by("ticker", "ev_date").first()
        out.append(_signals(first, eid + "+TRIG"))
        # +STATE (paciência): esperar até EVENT_WAIT sessões que o ticker esteja no estado certo
        if "state_s" in f.columns:
            from radar.technical.state import EVENT_STATE, EVENT_WAIT
            st = f.select("ticker", "date", "state_s", "state_m", "state_l")
            c2 = e2.join(days, on="ticker").filter((pl.col("k") >= pl.col("k0")) & (pl.col("k") <= pl.col("k0") + EVENT_WAIT))
            c2 = c2.join(st, on=["ticker", "date"]).filter(EVENT_STATE.fill_null(False)).join(base, on=["ticker", "date"])
            out.append(_signals(c2.sort("date").group_by("ticker", "ev_date").first(), eid + "+STATE"))
    return pl.concat(out).sort("date", "strategy_id", "ticker")


def live_candidates(signals_df: pl.DataFrame, now: datetime, lookback_days: int = 14) -> pl.DataFrame:
    """Eventos recentes do radar ao vivo (tabela signals) que ainda podem disparar o gatilho (janela aberta)."""
    since = now - timedelta(days=lookback_days)
    s = signals_df.filter((pl.col("public_time") >= since) & (pl.col("direction") == "bull"))
    return s.filter(pl.any_horizontal(*EVENTS.values()))
