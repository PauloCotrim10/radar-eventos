"""Resumos diários e semanal (Telegram, português, horas de Lisboa) e desempenho AO VIVO dos sinais.

- pré-abertura (13:30 Lisboa): melhores sinais das últimas 24h, top 10 tickers, eventos do dia, money flow, paper.
- pós-fecho (21:30 Lisboa): como se comportaram hoje os tickers com sinais/alertas recentes, posições paper.
- semanal (domingo 18:00): desempenho ao vivo por estratégia (retorno anormal vs SPY a 1/5/20 sessões, com custos,
  mesma regra de entrada do backtest), sinais da semana, paper trading, saúde das fontes.
O desempenho ao vivo usa o motor do backtest (radar/backtest/engine.py): o que se mede ao vivo é comparável ao backtest.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

import polars as pl

from radar.alerts.formatting import DIR_PT, EVENT_PT, STRATEGY_PT
from radar.core.logging import get_logger

log = get_logger("reports")
LISBON = ZoneInfo("Europe/Lisbon")
FOOT = "\n<i>Só sinais e paper trading — sem ordens reais. Não é aconselhamento de investimento.</i>"


def _pct(x, nd=1):
    return "n/d" if x is None else f"{x * 100:+.{nd}f}%"


# =============================================================================== desempenho ao vivo
def signals_frame(store, since: datetime, until: datetime | None = None) -> pl.DataFrame:
    sql, params = "SELECT * FROM signals WHERE public_time >= ?", [since]
    if until:
        sql += " AND public_time <= ?"
        params.append(until)
    return store.query(sql, params)


def strat_key(df: pl.DataFrame) -> pl.DataFrame:
    """Chave por estratégia igual à do backtest/calibração (13D e 13G juntos em sched_13dg)."""
    sub = pl.col("sub_type").str.replace(r"^sched_13[dg]$", "sched_13dg")
    return df.with_columns(strat=pl.when(pl.col("strategy") == "money_flow").then(
        pl.concat_str([pl.lit("money_flow:"), sub])).otherwise(pl.col("strategy")))


def live_performance(store, days: int = 120, now: datetime | None = None, horizons=(1, 5, 20)) -> pl.DataFrame:
    """Retorno de cada sinal desde que ficou público (entrada no fecho da 1.ª sessão de NY depois), vs SPY/IWM,
    líquido de custos — a mesma regra do backtest. Sinais com horizonte por acabar ficam com nulos."""
    from radar.backtest import engine
    now = now or datetime.now(timezone.utc)
    sigs = signals_frame(store, now - timedelta(days=days), now)
    if sigs.is_empty():
        return pl.DataFrame()
    sigs = strat_key(sigs.filter(pl.col("direction").is_in(["bull", "bear"])))
    tickers = sorted(set(sigs["ticker"].to_list()) | {"SPY", "IWM"})
    px = store.query("SELECT ticker, date, close, volume FROM prices_daily WHERE date >= ? AND ticker IN (SELECT unnest(?))",
                     [(now - timedelta(days=days + 60)).date(), tickers])
    if px.is_empty():
        return pl.DataFrame()
    meta = store.query("SELECT ticker, cap_bucket FROM tickers")
    cap = dict(zip(meta["ticker"], meta["cap_bucket"]))
    ev = engine.event_returns(sigs.select("signal_id", "ticker", "strategy", "strat", "sub_type", "event_type",
                                          "direction", "strength", "confidence", "public_time"),
                              engine.prepare_prices(px), cap, horizons=horizons)
    return ev


def perf_by_strategy(ev: pl.DataFrame, horizons=(1, 5, 20)) -> pl.DataFrame:
    if ev.is_empty():
        return pl.DataFrame()
    aggs = [pl.len().alias("n")]
    for h in horizons:
        c = f"abn_spy_{h}"
        if c in ev.columns:
            aggs += [pl.col(c).count().alias(f"n_{h}"), pl.col(c).mean().alias(f"mean_{h}"),
                     (pl.col(c) > 0).mean().alias(f"hit_{h}")]
    return ev.group_by("strat", "direction").agg(aggs).sort("n", descending=True)


# =============================================================================== pré-abertura
def top_signals(store, meta: dict, now: datetime, hours: int = 24, n: int = 8) -> list[str]:
    s = signals_frame(store, now - timedelta(hours=hours), now)
    if s.is_empty():
        return ["<b>Sinais das últimas 24h:</b> nenhum"]
    s = s.filter(pl.col("direction") != "neutral").with_columns(w=pl.col("strength") * pl.col("confidence"))
    s = s.filter(pl.col("ticker").map_elements(lambda t: bool((meta.get(t) or {}).get("cap_bucket")), return_dtype=pl.Boolean))
    by_strat = s.group_by("strategy").len().sort("len", descending=True)
    L = [f"<b>Sinais das últimas {hours}h:</b> {s.height} (" + ", ".join(
        f"{STRATEGY_PT.get(r['strategy'], r['strategy'])} {r['len']}" for r in by_strat.iter_rows(named=True)) + ")"]
    for r in s.sort("w", descending=True).unique("ticker", keep="first", maintain_order=True).head(n).iter_rows(named=True):
        L.append(f"• <b>{escape(r['ticker'])}</b> {DIR_PT[r['direction']]} — {EVENT_PT.get(r['event_type'], r['event_type'])} "
                 f"({STRATEGY_PT.get(r['strategy'], r['strategy'])}, força {r['strength']:.0f})")
    return L


def top_tickers(radar, n: int = 10) -> list[str]:
    L = [f"<b>Top {n} tickers (score composto):</b>"]
    for i, ts in enumerate(radar.top(n), 1):
        m = radar.meta.get(ts.ticker, {})
        L.append(f"{i}. <b>{escape(ts.ticker)}</b> {ts.score:.0f} {DIR_PT[ts.direction.value]} · "
                 + ", ".join(STRATEGY_PT.get(k, k) for k in ts.components) + f" · {m.get('cap_bucket') or '-'}")
    return L


def events_today(store, now: datetime) -> list[str]:
    """Eventos recentes com data: resultados (8-K 2.02) e outros 8-K materiais, contratos DoD, saltos em
    prediction markets, tendências sociais."""
    s = signals_frame(store, now - timedelta(hours=18), now)
    L = ["<b>Eventos (últimas 18h):</b>"]
    if s.is_empty():
        return L + ["nenhum"]
    pick = s.filter(pl.col("strategy").is_in(["sec_8k", "prediction", "social", "earnings_pead"])
                    | ((pl.col("strategy") == "contracts") & (pl.col("sub_type") == "dod")))
    if pick.is_empty():
        return L + ["nenhum"]
    for (st,), g in pick.group_by(["strategy"]):
        tick = ", ".join(sorted(set(g["ticker"].to_list()))[:12])
        L.append(f"• {STRATEGY_PT.get(st, st)}: {g.height} — {escape(tick)}")
    return L


def watchlist_section(radar, now: datetime) -> list[str]:
    """Watchlist do setor (config.yaml → watchlist): variação do último fecho e sinais dos últimos 7 dias."""
    from radar.strategies.watchlist import watchlist_tickers
    groups = watchlist_tickers(radar.s.get("watchlist", {}) if hasattr(radar, "s") and hasattr(radar.s, "get") else {})
    L = []
    for g, tickers in groups.items():
        if not tickers:
            continue
        px = radar.store.query(
            "SELECT ticker, date, close FROM prices_daily WHERE ticker IN (SELECT unnest(?)) AND date >= ? ORDER BY date",
            [tickers, (now - timedelta(days=10)).date()])
        s = signals_frame(radar.store, now - timedelta(days=7), now)
        s = s.filter(pl.col("ticker").is_in(tickers)) if not s.is_empty() else s
        parts = []
        for t in tickers:
            c = px.filter(pl.col("ticker") == t)["close"]
            chg = f"{(c[-1] / c[-2] - 1) * 100:+.1f}%" if c.len() >= 2 else "n/d"
            n = s.filter(pl.col("ticker") == t).height if not s.is_empty() else 0
            parts.append(f"{t} {chg}" + (f" ({n} sinais)" if n else ""))
        L.append(f"<b>Watchlist {escape(g.replace('_', ' '))}:</b> " + ", ".join(parts))
    return L


def pre_open(radar, now: datetime | None = None) -> str:
    from radar.paper import short_fade as sf
    now = now or datetime.now(timezone.utc)
    L = [f"<b>☀️ Radar — pré-abertura {now.astimezone(LISBON):%d/%m}</b>", ""]
    L += top_signals(radar.store, radar.meta, now) + [""]
    L += top_tickers(radar) + [""]
    L += events_today(radar.store, now) + [""]
    try:
        L.append(radar.money_flow_summary())
    except Exception as exc:  # noqa: BLE001
        log.warning("report_money_flow_failed", error=str(exc)[:200])
    L += [""] + watchlist_section(radar, now)
    L += ["", sf.summary(radar.store)]
    w = radar.store.query("SELECT ticker FROM paper_watchlist WHERE strategy = 'short_fade'")
    if not w.is_empty():
        L.append(f"Lista de hoje (gap ≥ +10% na abertura → short): {', '.join(w['ticker'].to_list()[:20])}")
    return "\n".join(L) + FOOT


# =============================================================================== pós-fecho
def post_close(radar, now: datetime | None = None, intraday: dict | None = None) -> str:
    """Desempenho do dia dos tickers com sinais nas últimas 48h e com alertas hoje. `intraday` = {ticker: (prev, close)}
    (fecho de hoje, pedido à Massive) — sem ele usa os preços já gravados."""
    from radar.paper import short_fade as sf
    now = now or datetime.now(timezone.utc)
    s = signals_frame(radar.store, now - timedelta(hours=48), now)
    L = [f"<b>🌙 Radar — fecho {now.astimezone(LISBON):%d/%m}</b>", ""]
    if not s.is_empty():
        s = strat_key(s.filter(pl.col("direction") != "neutral"))
        rows = []
        for (t, d, st), _ in s.group_by(["ticker", "direction", "strat"]):
            pr = (intraday or {}).get(t)
            if pr and pr[0]:
                rows.append({"ticker": t, "direction": d, "strat": st, "ret": pr[1] / pr[0] - 1})
        if rows:
            df = pl.DataFrame(rows).with_columns(
                signed=pl.when(pl.col("direction") == "bull").then(pl.col("ret")).otherwise(-pl.col("ret")))
            spy = (intraday or {}).get("SPY")
            spy_ret = (spy[1] / spy[0] - 1) if spy and spy[0] else None
            L.append(f"<b>Hoje, tickers com sinais (48h):</b> {df.height} · SPY {_pct(spy_ret)}")
            for r in df.group_by("strat").agg(n=pl.len(), m=pl.col("signed").mean(),
                                               hit=(pl.col("signed") > 0).mean()).sort("n", descending=True).iter_rows(named=True):
                L.append(f"• {STRATEGY_PT.get(r['strat'], r['strat'])}: {r['n']} · média no sentido do sinal {_pct(r['m'])} · "
                         f"acerto {r['hit'] * 100:.0f}%")
            best = df.sort("signed", descending=True)
            L.append("Melhores: " + ", ".join(f"{r['ticker']} {_pct(r['signed'])}" for r in best.head(3).iter_rows(named=True)))
            L.append("Piores: " + ", ".join(f"{r['ticker']} {_pct(r['signed'])}" for r in best.tail(3).iter_rows(named=True)))
    al = radar.store.query("SELECT ticker, score FROM alerts WHERE kind = 'signal' AND sent_at >= ?",
                           [now - timedelta(hours=24)])
    if not al.is_empty():
        parts = []
        for r in al.unique("ticker").iter_rows(named=True):
            pr = (intraday or {}).get(r["ticker"])
            parts.append(f"{r['ticker']} ({_pct(pr[1] / pr[0] - 1) if pr and pr[0] else 'n/d'})")
        L += ["", "<b>Alertas das últimas 24h:</b> " + ", ".join(parts)]
    L += ["", sf.summary(radar.store)]
    return "\n".join(L) + FOOT


def intraday_closes(radar, tickers: list[str], day) -> dict:
    """{ticker: (fecho anterior, fecho de hoje)} via barras diárias da Massive (Starter: 15 min de atraso)."""
    out = {}
    for t in tickers[:60]:
        try:
            bars = radar.massive.daily_bars(t, day - timedelta(days=7), day)
        except Exception:  # noqa: BLE001
            continue
        if bars.height >= 2 and bars["date"][-1] == day:
            out[t] = (float(bars["close"][-2]), float(bars["close"][-1]))
    return out


# =============================================================================== semanal
def weekly(radar, now: datetime | None = None) -> str:
    from radar.paper import short_fade as sf
    now = now or datetime.now(timezone.utc)
    L = [f"<b>📊 Radar — relatório semanal {now.astimezone(LISBON):%d/%m}</b>", ""]
    s = signals_frame(radar.store, now - timedelta(days=7), now)
    if not s.is_empty():
        c = strat_key(s).group_by("strat").len().sort("len", descending=True)
        L.append("<b>Sinais da semana:</b> " + ", ".join(f"{STRATEGY_PT.get(r['strat'], r['strat'])} {r['len']}"
                                                       for r in c.iter_rows(named=True)))
    ev = live_performance(radar.store, days=120, now=now)
    p = perf_by_strategy(ev)
    if not p.is_empty():
        L += ["", "<b>Desempenho ao vivo (120 dias; retorno anormal vs SPY, com custos):</b>",
              "estratégia · n · 1 sessão · 5 · 20 (acerto a 5)"]
        for r in p.iter_rows(named=True):
            L.append(f"• {STRATEGY_PT.get(r['strat'], r['strat'])} {r['direction']} · {r['n']} · {_pct(r.get('mean_1'), 2)} · "
                     f"{_pct(r.get('mean_5'), 2)} · {_pct(r.get('mean_20'), 2)} ({(r.get('hit_5') or 0) * 100:.0f}%)")
    alerts = radar.store.query("SELECT count(*) AS n FROM alerts WHERE kind = 'signal' AND sent_at >= ?",
                               [now - timedelta(days=7)]).item()
    L += ["", f"<b>Alertas enviados:</b> {alerts}", "", sf.summary(radar.store)]
    bad = radar.store.query("SELECT source, consecutive_failures, last_error FROM source_health WHERE consecutive_failures >= 3")
    if not bad.is_empty():
        L += ["", "<b>Fontes com falhas:</b> " + ", ".join(f"{r['source']} ({r['consecutive_failures']})"
                                                         for r in bad.iter_rows(named=True))]
    return "\n".join(L) + FOOT


# =============================================================================== export para o dashboard
def export_dashboard(radar, out_dir=None, now: datetime | None = None) -> dict:
    """Parquets para o dashboard Streamlit (que não pode abrir a base enquanto o radar corre)."""
    import json
    now = now or datetime.now(timezone.utc)
    out = out_dir or (radar.s.data_dir / "dashboard")
    out.mkdir(parents=True, exist_ok=True)
    st = radar.store
    tables = {
        "signals": st.query("SELECT * FROM signals WHERE public_time >= ?", [now - timedelta(days=120)]),
        "alerts": st.query("SELECT alert_id, ticker, sent_at, kind, score, delivered FROM alerts WHERE sent_at >= ?",
                           [now - timedelta(days=60)]),
        "paper_trades": st.query("SELECT * FROM paper_trades"),
        "paper_watchlist": st.query("SELECT * FROM paper_watchlist"),
        "source_health": st.query("SELECT * FROM source_health"),
        "social_counts": st.query("SELECT * FROM social_counts WHERE ts >= ?", [now - timedelta(days=60)]),
        "tickers": st.query("SELECT ticker, name, cap_bucket, sector, market_cap, liquid, last_price, "
                            "avg_dollar_volume_20d FROM tickers WHERE cap_bucket IS NOT NULL OR type = 'ETF'"),
    }
    for name in ("shadow_trades", "shadow_curve", "shadow_intents", "consol_armed", "consol_trades",
                 "rsi_armed", "rsi_trades", "trend_state", "tf_armed", "tf_trades", "strategy_rank",
                 "strategy_checks", "position_review", "position_closes", "pipe_div", "pipe_mom", "pipe_compass",
                 "gold_state", "gold_levels", "gold_bars", "gold_trades",
                 "intra_state", "intra_trades", "smc_state", "smc_trades"):   # modo shadow (tabelas criadas no 1.º run)
        try:
            tables[name] = st.query(f"SELECT * FROM {name}")
        except Exception:  # noqa: BLE001
            pass
    sig_t = set(tables["signals"]["ticker"].to_list()) | set(tables["paper_trades"]["ticker"].to_list()) | {"SPY", "IWM"}
    tables["prices"] = st.query("SELECT ticker, date, open, high, low, close, volume FROM prices_daily WHERE date >= ? "
                                "AND ticker IN (SELECT unnest(?))", [(now - timedelta(days=200)).date(), sorted(sig_t)])
    top = radar.top(50)
    tables["ranking"] = pl.DataFrame([{"ticker": t.ticker, "score": t.score, "direction": t.direction.value,
                                       "n_strategies": t.n_strategies, "components": json.dumps(t.components),
                                       "priority": t.priority_combo} for t in top]) if top else pl.DataFrame()
    try:
        ev = live_performance(st, days=120, now=now)
        tables["performance"] = ev.drop([c for c in ev.columns if ev.schema[c] == pl.Object]) if not ev.is_empty() else ev
    except Exception as exc:  # noqa: BLE001
        log.warning("export_performance_failed", error=str(exc)[:200])
    n = {}
    for name, df in tables.items():
        if df is None:
            continue
        tmp = out / f"{name}.parquet.tmp"
        df.write_parquet(tmp)
        tmp.replace(out / f"{name}.parquet")
        n[name] = df.height
    (out / "exported.json").write_text(json.dumps({"at": now.isoformat(), "rows": n}), encoding="utf-8")
    log.info("dashboard_export", **n)
    return n
