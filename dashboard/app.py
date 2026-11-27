"""Dashboard do Radar de Eventos (Streamlit). Lê os parquets que o radar exporta a cada 15 min
(<RADAR_DATA_DIR>/dashboard) — nunca abre a base DuckDB, que está bloqueada pelo radar 24/7.

  & "$env:USERPROFILE\\.venvs\\radar-eventos\\Scripts\\python.exe" -m streamlit run dashboard\\app.py
Só sinais e paper trading — sem ordens reais.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import altair as alt
import polars as pl
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from radar.alerts.formatting import STRATEGY_PT  # noqa: E402
from radar.core.config import settings  # noqa: E402

st.set_page_config(page_title="Radar de Eventos", page_icon="📡", layout="wide")
DIR = settings().data_dir / "dashboard"
COLORS = alt.Scale(domain=["bull", "bear", "neutral"], range=["#1a9850", "#d73027", "#8c8c8c"])


@st.cache_data(ttl=300)
def load(name: str) -> pl.DataFrame:
    p = DIR / f"{name}.parquet"
    return pl.read_parquet(p) if p.exists() else pl.DataFrame()


def pct(x, nd=2):
    return "—" if x is None else f"{x * 100:+.{nd}f}%"


def strat_label(s: str) -> str:
    base, _, sub = s.partition(":")
    return STRATEGY_PT.get(base, base) + (f" · {sub}" if sub else "")


exported = json.loads((DIR / "exported.json").read_text()) if (DIR / "exported.json").exists() else {}
st.title("📡 Radar de Eventos")
if not exported:
    st.warning(f"Ainda não há dados exportados em {DIR}. O radar exporta a cada 15 min "
               "(ou corre `python -m radar export-dashboard` com a tarefa parada).")
    st.stop()
st.caption(f"Dados exportados às {datetime.fromisoformat(exported['at']).astimezone():%d/%m %H:%M} · "
           "só sinais e paper trading — sem ordens reais · não é aconselhamento de investimento")

signals, ranking, prices, perf = load("signals"), load("ranking"), load("prices"), load("performance")
paper, watch, health, social, alerts, tickers = (load("paper_trades"), load("paper_watchlist"), load("source_health"),
                                                 load("social_counts"), load("alerts"), load("tickers"))
names = dict(zip(tickers["ticker"], tickers["name"])) if not tickers.is_empty() else {}
now = datetime.now(timezone.utc)

tabs = st.tabs(["Visão geral", "Ranking", "Sinais", "Ticker", "Desempenho ao vivo", "Paper trading", "Social", "Saúde"])

# ------------------------------------------------------------------------------------------ visão geral
with tabs[0]:
    s24 = signals.filter(pl.col("public_time") >= now - timedelta(hours=24)) if not signals.is_empty() else signals
    c = st.columns(5)
    c[0].metric("Sinais 24h", s24.height)
    c[1].metric("Sinais 7 dias", signals.filter(pl.col("public_time") >= now - timedelta(days=7)).height if not signals.is_empty() else 0)
    c[2].metric("Alertas 7 dias", alerts.filter((pl.col("kind") == "signal") & (pl.col("sent_at") >= now - timedelta(days=7))).height
                if not alerts.is_empty() else 0)
    closed = paper.filter(pl.col("status").is_in(["closed", "stopped"])) if not paper.is_empty() else paper
    c[3].metric("Paper: P&L fechado", f"${closed['pnl'].sum():,.0f}" if not closed.is_empty() else "—")
    bad = health.filter(pl.col("consecutive_failures") >= 3) if not health.is_empty() else health
    c[4].metric("Fontes com falhas", bad.height)
    if not s24.is_empty():
        by = s24.group_by("strategy", "direction").len().with_columns(
            estrategia=pl.col("strategy").map_elements(strat_label, return_dtype=pl.Utf8))
        st.altair_chart(alt.Chart(by.to_pandas()).mark_bar().encode(
            x=alt.X("len:Q", title="sinais (24h)"), y=alt.Y("estrategia:N", title=None, sort="-x"),
            color=alt.Color("direction:N", scale=COLORS, title="direção")), use_container_width=True)

# ------------------------------------------------------------------------------------------ ranking
with tabs[1]:
    st.subheader("Top 50 — score composto")
    if ranking.is_empty():
        st.info("Sem ranking ainda.")
    else:
        r = ranking.with_columns(nome=pl.col("ticker").replace_strict(names, default=None),
                                 estrategias=pl.col("components").map_elements(
                                     lambda s: ", ".join(strat_label(k) for k in json.loads(s)), return_dtype=pl.Utf8))
        st.dataframe(r.select("ticker", "nome", "score", "direction", "n_strategies", "estrategias", "priority"),
                     use_container_width=True, hide_index=True,
                     column_config={"score": st.column_config.ProgressColumn("score", min_value=0, max_value=100, format="%.0f")})

# ------------------------------------------------------------------------------------------ sinais
with tabs[2]:
    if signals.is_empty():
        st.info("Sem sinais.")
    else:
        f = st.columns(4)
        days = f[0].slider("Últimos dias", 1, 120, 7)
        strats = f[1].multiselect("Estratégias", sorted(signals["strategy"].unique().to_list()), format_func=strat_label)
        dirs = f[2].multiselect("Direção", ["bull", "bear", "neutral"])
        q = f[3].text_input("Ticker").strip().upper()
        d = signals.filter(pl.col("public_time") >= now - timedelta(days=days))
        if strats:
            d = d.filter(pl.col("strategy").is_in(strats))
        if dirs:
            d = d.filter(pl.col("direction").is_in(dirs))
        if q:
            d = d.filter(pl.col("ticker") == q)
        d = d.with_columns(evidencia=pl.col("evidence").str.json_path_match("$[0]"),
                           publico=pl.col("public_time").dt.convert_time_zone("Europe/Lisbon"))
        st.caption(f"{d.height} sinais")
        st.dataframe(d.sort("public_time", descending=True).select(
            "publico", "ticker", "strategy", "sub_type", "event_type", "direction", "strength", "confidence",
            "expected_horizon", "evidencia", "meta"), use_container_width=True, hide_index=True,
            column_config={"evidencia": st.column_config.LinkColumn("evidência", display_text="abrir"),
                           "publico": st.column_config.DatetimeColumn("público (Lisboa)", format="DD/MM HH:mm")})

# ------------------------------------------------------------------------------------------ ticker
with tabs[3]:
    opts = sorted(set(signals["ticker"].to_list())) if not signals.is_empty() else []
    t = st.selectbox("Ticker", opts, index=opts.index("SPY") if "SPY" in opts else 0) if opts else None
    if t:
        st.subheader(f"{t} — {names.get(t) or ''}")
        p = prices.filter(pl.col("ticker") == t).sort("date")
        sg = signals.filter(pl.col("ticker") == t).with_columns(date=pl.col("public_time").dt.date())
        if p.is_empty():
            st.info("Sem preços exportados para este ticker.")
        else:
            line = alt.Chart(p.to_pandas()).mark_line().encode(x=alt.X("date:T", title=None),
                                                               y=alt.Y("close:Q", title="fecho", scale=alt.Scale(zero=False)))
            pts = sg.join(p.select("date", "close"), on="date", how="left").drop_nulls("close")
            marks = alt.Chart(pts.to_pandas()).mark_point(size=120, filled=True).encode(
                x="date:T", y="close:Q", color=alt.Color("direction:N", scale=COLORS, title="sinal"),
                shape="strategy:N", tooltip=["strategy", "event_type", "direction", "strength", "public_time"])
            st.altair_chart(line + marks, use_container_width=True)
        st.dataframe(sg.sort("public_time", descending=True).with_columns(
            evidencia=pl.col("evidence").str.json_path_match("$[0]")).select(
            "public_time", "strategy", "event_type", "direction", "strength", "evidencia", "meta"),
            use_container_width=True, hide_index=True,
            column_config={"evidencia": st.column_config.LinkColumn("evidência", display_text="abrir")})

# ------------------------------------------------------------------------------------------ desempenho
with tabs[4]:
    st.subheader("Desempenho ao vivo dos sinais (120 dias)")
    st.caption("Retorno anormal vs SPY, líquido de custos, entrada no fecho da 1.ª sessão de NY depois de o sinal ser "
               "público — a mesma regra do backtest. Horizontes ainda por acabar não contam.")
    if perf.is_empty():
        st.info("Sem dados de desempenho ainda.")
    else:
        h = st.radio("Horizonte (sessões)", [1, 5, 20], index=1, horizontal=True)
        col = f"abn_spy_{h}"
        g = perf.filter(pl.col(col).is_not_null()).group_by("strat", "direction").agg(
            n=pl.len(), media=pl.col(col).mean(), mediana=pl.col(col).median(), acerto=(pl.col(col) > 0).mean()
        ).with_columns(estrategia=pl.col("strat").map_elements(strat_label, return_dtype=pl.Utf8)).sort("n", descending=True)
        st.altair_chart(alt.Chart(g.to_pandas()).mark_bar().encode(
            x=alt.X("media:Q", title=f"média vs SPY a {h} sessões", axis=alt.Axis(format="%")),
            y=alt.Y("estrategia:N", title=None, sort="-x"), color=alt.Color("direction:N", scale=COLORS),
            tooltip=["estrategia", "direction", "n", alt.Tooltip("media:Q", format="+.2%"),
                     alt.Tooltip("acerto:Q", format=".0%")]), use_container_width=True)
        st.dataframe(g.select("estrategia", "direction", "n", "media", "mediana", "acerto"), use_container_width=True,
                     hide_index=True, column_config={k: st.column_config.NumberColumn(k, format="percent")
                                                     for k in ("media", "mediana", "acerto")})

# ------------------------------------------------------------------------------------------ paper
with tabs[5]:
    st.subheader("Paper trading — short de gaps após pico de volume (simulação)")
    if paper.is_empty():
        st.info("Ainda sem operações. Precisa das chaves DEMO do eToro (ou PAPER da Alpaca) no .env.")
    else:
        cl = paper.filter(pl.col("pnl").is_not_null()).sort("exit_date")
        c = st.columns(4)
        c[0].metric("Abertas", paper.filter(pl.col("status").is_in(["open", "closing"])).height)
        c[1].metric("Fechadas", cl.height)
        c[2].metric("P&L", f"${cl['pnl'].sum():,.0f}" if not cl.is_empty() else "—")
        c[3].metric("Acerto", f"{(cl['ret'] > 0).mean() * 100:.0f}%" if not cl.is_empty() else "—")
        if not cl.is_empty():
            eq = cl.with_columns(acumulado=pl.col("pnl").cum_sum())
            st.altair_chart(alt.Chart(eq.to_pandas()).mark_line(point=True).encode(
                x=alt.X("exit_date:T", title=None), y=alt.Y("acumulado:Q", title="P&L acumulado (USD)")),
                use_container_width=True)
        st.dataframe(paper.sort("entry_date", descending=True).select(
            "ticker", "broker", "status", "entry_date", "gap", "amount", "entry_fill", "stop_price", "exit_due",
            "exit_fill", "pnl", "ret", "note"), use_container_width=True, hide_index=True)
    if not watch.is_empty():
        st.caption("Lista de vigilância para a próxima abertura: " + ", ".join(watch["ticker"].to_list()))

# ------------------------------------------------------------------------------------------ social
with tabs[6]:
    if social.is_empty():
        st.info("Sem contagens sociais ainda.")
    else:
        kw = st.selectbox("Palavra-chave", sorted(social["keyword"].unique().to_list()))
        d = social.filter(pl.col("keyword") == kw).with_columns(dia=pl.col("ts").dt.date()).group_by("source", "dia").agg(
            pl.col("count").sum()).sort("dia")
        st.altair_chart(alt.Chart(d.to_pandas()).mark_line(point=True).encode(
            x=alt.X("dia:T", title=None), y=alt.Y("count:Q", title="menções / visualizações", scale=alt.Scale(type="symlog")),
            color="source:N"), use_container_width=True)

# ------------------------------------------------------------------------------------------ saúde
with tabs[7]:
    if not health.is_empty():
        st.dataframe(health.sort("consecutive_failures", descending=True), use_container_width=True, hide_index=True)
