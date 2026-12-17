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


@st.cache_data(ttl=60)   # 2026-12-03: era 300 s; a exportação passou a ser de 5 em 5 min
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

sh_trades, sh_curve, sh_intents = load("shadow_trades"), load("shadow_curve"), load("shadow_intents")
c_armed, c_trades, r_armed, r_trades = load("consol_armed"), load("consol_trades"), load("rsi_armed"), load("rsi_trades")
trends = load("trend_state")
tf_armed, tf_trades = load("tf_armed"), load("tf_trades")
s_rank, s_checks = load("strategy_rank"), load("strategy_checks")
p_review, p_closes = load("position_review"), load("position_closes")
pipe_div, pipe_mom, pipe_comp = load("pipe_div"), load("pipe_mom"), load("pipe_compass")
g_state, g_levels, g_bars, g_trades = load("gold_state"), load("gold_levels"), load("gold_bars"), load("gold_trades")
i_state, i_trades = load("intra_state"), load("intra_trades")
smc_state, smc_trades = load("smc_state"), load("smc_trades")

tabs = st.tabs(["Visão geral", "Ranking", "Sinais", "Ticker", "Desempenho ao vivo", "Paper trading", "Social", "Saúde",
                "Shadow (técnico)", "Consolidação, RSI e tendência", "🔥 Rank global", "🛠 Debug estratégias", "📌 Posições abertas",
                "🧭 Fase 0b — na calha", "🥇 Ouro", "⚡ Intradiário", "🧱 SMC"])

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
        _s = settings()
        _pc = _s.get("paper_trading.short_fade", {}) or {}
        _broker = _pc.get("broker", "etoro")
        _keys = (bool(_s.secrets.etoro_api_key and _s.secrets.etoro_user_key) if _broker == "etoro"
                 else bool(_s.secrets.alpaca_api_key and _s.secrets.alpaca_secret))
        if not _pc.get("enabled"):
            st.info("Paper trading desligado em config.yaml (paper_trading.short_fade.enabled).")
        elif not _keys:
            st.warning(f"Faltam as chaves {'DEMO do eToro' if _broker == 'etoro' else 'PAPER da Alpaca'} no .env.")
        else:
            st.info(f"Ligado à conta {'eToro DEMO' if _broker == 'etoro' else 'Alpaca PAPER'} (virtual). Ainda sem "
                    "operações: as entradas são às 9:31 de Nova Iorque, nos dias úteis, quando uma ação da lista de "
                    "vigilância abre com subida ≥ 10%.")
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

# ------------------------------------------------------------------------------------------ shadow
with tabs[8]:
    st.error("DEMO / VIRTUAL — NÃO É DINHEIRO REAL · modo SHADOW: nenhuma ordem é enviada à corretora")
    st.subheader("Política oficial com filtro de estado (técnico + eventos)")
    try:
        import yaml
        pol = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "trading_policy.yaml").read_text(encoding="utf-8"))
        r = pol["risk"]
        st.caption(f"Política v{pol['version']} · modo {pol['execution']['mode']} · ordens Demo "
                   f"{'LIGADAS' if pol['execution']['demo_order_writes'] else 'desligadas'} · risco {r['risk_per_trade_pct']}%/trade · "
                   f"máx. {r['max_position_pct']}%/posição · {r['max_gross_exposure_pct']}% bruto · {r['max_concurrent_positions']} posições · "
                   f"DD {r['drawdown_warning_pct']}/{r['drawdown_reduction_pct']}/{r['drawdown_halt_pct']}% · sem shorts nem alavancagem")
    except Exception:  # noqa: BLE001
        pass
    if sh_curve.is_empty():
        st.info("Ainda sem dados: o shadow começa a 30/11/2026 e corre nos dias úteis às 19:45 de Nova Iorque.")
    else:
        eq0 = 88450.0
        last = sh_curve.sort("date").row(-1, named=True)
        cl = sh_trades.filter(pl.col("status") == "closed") if not sh_trades.is_empty() else sh_trades
        op = sh_trades.filter(pl.col("status") == "open") if not sh_trades.is_empty() else sh_trades
        c = st.columns(5)
        c[0].metric("Capital virtual", f"${last['equity']:,.0f}", pct(last["equity"] / eq0 - 1))
        c[1].metric("Exposição", f"{last['gross'] * 100:.0f}%")
        c[2].metric("Abertas", op.height)
        c[3].metric("Fechadas", cl.height)
        c[4].metric("R médio (fechadas)", f"{cl['r'].mean():+.2f}" if not cl.is_empty() else "—")
        spy = prices.filter(pl.col("ticker") == "SPY").filter(pl.col("date") >= sh_curve["date"].min()).sort("date")
        curve = sh_curve.sort("date").with_columns(shadow=pl.col("equity") / eq0 - 1)
        if spy.height > 1:
            curve = curve.join(spy.select("date", (pl.col("close") / spy["close"][0] - 1).alias("SPY (preço)")), on="date", how="left")
        long = curve.select("date", "shadow", *[x for x in ["SPY (preço)"] if x in curve.columns]).unpivot(index="date")
        st.altair_chart(alt.Chart(long.to_pandas()).mark_line().encode(
            x=alt.X("date:T", title=None), y=alt.Y("value:Q", title="retorno", axis=alt.Axis(format="%")),
            color=alt.Color("variable:N", title=None)), use_container_width=True)
        if not op.is_empty():
            st.markdown("**Posições abertas (virtuais)**")
            st.dataframe(op.select("ticker", "strategy_id", "entry_date", "shares", "entry", "stop", "pnl", "r"),
                         use_container_width=True, hide_index=True)
        if not cl.is_empty():
            st.markdown("**Trades fechados**")
            st.dataframe(cl.sort("exit_date", descending=True).select(
                "ticker", "strategy_id", "entry_date", "exit_date", "shares", "entry", "exit", "pnl", "r", "reason"),
                use_container_width=True, hide_index=True)
    if not sh_intents.is_empty():
        st.markdown("**Intenções de ordem (NÃO enviadas)**")
        st.dataframe(sh_intents.sort("created_at", descending=True).select(
            "for_open", "ticker", "strategy_id", "side", "qty", "ref_price", "stop", "risk_usd", "notional", "sent"),
            use_container_width=True, hide_index=True)

# ------------------------------------------------------------------------------------------ consolidação e RSI
with tabs[9]:
    st.error("eToro DEMO / VIRTUAL — NÃO É DINHEIRO REAL")
    st.subheader("Consolidação contraída → direção pelo ORB (stop móvel 10%)")
    st.caption("Armadas depois do fecho para a sessão seguinte: faixa de 20 sessões ≤ 5%, de 60 ≤ 15% e a contrair. "
               "Durante a sessão, a cada minuto: rompe a máxima da 1.ª barra de 5 min → LONG; a mínima → SHORT — só a "
               "favor da tendência (trend: ALTA só long, BAIXA só short, LATERAL os dois). "
               "⚠️ = preço preso (faixa de 60 sessões < 6%), padrão típico de OPA pendente.")
    if c_armed.is_empty():
        st.info("Ainda sem ações armadas (a lista é feita às 19:50 de NY nos dias úteis e a cada arranque do radar).")
    else:
        last = c_armed["session"].max()
        a = c_armed.filter(pl.col("session") == last).sort("range20").with_columns(
            nome=pl.col("ticker").replace_strict(names, default=""),
            aviso=pl.when(pl.col("pinned")).then(pl.lit("⚠️ preso (possível OPA)")).otherwise(pl.lit("")))
        tr = c_trades.filter(pl.col("session") == last).select("ticker", "direction", "status") if not c_trades.is_empty() \
            else pl.DataFrame(schema={"ticker": pl.Utf8, "direction": pl.Utf8, "status": pl.Utf8})
        a = a.join(tr, on="ticker", how="left").with_columns(
            estado=pl.when(pl.col("status").is_null()).then(pl.lit("à espera do rompimento"))
            .otherwise(pl.col("direction").str.to_uppercase() + " · " + pl.col("status")))
        c = st.columns(3)
        c[0].metric("Armadas para " + str(last), a.height)
        c[1].metric("Presas (possível OPA)", int(a["pinned"].sum()))
        c[2].metric("Já entraram", a.filter(pl.col("status").is_not_null()).height)
        if "trend" not in a.columns:
            a = a.with_columns(trend=pl.lit(None, pl.Utf8))
        st.dataframe(a.select("ticker", "nome", "trend", "close", "range20", "range60", "adv20", "aviso", "estado"),
                     use_container_width=True, hide_index=True,
                     column_config={"range20": st.column_config.NumberColumn("faixa 20s", format="percent"),
                                    "range60": st.column_config.NumberColumn("faixa 60s", format="percent"),
                                    "adv20": st.column_config.NumberColumn("volume/dia ($)", format="compact"),
                                    "close": st.column_config.NumberColumn("fecho", format="$%.2f")})
    if not c_trades.is_empty():
        st.markdown("**Posições da consolidação + ORB**")
        st.dataframe(c_trades.sort("session", descending=True).select(
            "session", "ticker", "direction", "status", "orh", "orl", "ref_price", "stop_price", "amount", "entry_fill", "note"),
            use_container_width=True, hide_index=True)

    st.subheader("🚀 Seguimento de tendência (4h acima da MM11 a subir · risco 1% · stop móvel 10%)")
    if tf_armed.is_empty():
        st.info("Ainda sem lista (feita às 19:55 de NY nos dias úteis e a cada arranque).")
    else:
        last_tf = tf_armed["session"].max()
        ta = tf_armed.filter(pl.col("session") == last_tf).sort("score", descending=True).with_columns(
            nome=pl.col("ticker").replace_strict(names, default=""))
        st.caption(f"{ta.height} em vigilância para {last_tf}: impulso ≥ +10% desde o mínimo de 10 sessões, capitalização "
                   "≥ $2 mil M, tendência diária não em baixa. Entradas às 9:35, 10:35, 12:05, 13:35 e 15:05 de NY.")
        st.dataframe(ta.select("ticker", "nome", "trend", "close", "run10", "rvol", "sessions"), use_container_width=True,
                     hide_index=True, column_config={"run10": st.column_config.NumberColumn("subida 10s", format="percent"),
                                                     "rvol": st.column_config.NumberColumn("volume ×", format="%.1f")})
    if not tf_trades.is_empty():
        st.markdown("**Posições de seguimento de tendência**")
        st.dataframe(tf_trades.sort("session", descending=True).select(
            "session", "ticker", "origin", "status", "leverage", "amount", "ref_price", "stop_price", "entry_fill", "note"),
            use_container_width=True, hide_index=True)

    st.subheader("RSI semanal < 24 → long em 2 pernas (MM11 4h / MM20 8h)")
    st.caption("Ações dos EUA também no pré/pós-mercado (4:00–20:00 NY). Família 24/7: cripto, metais, energia e índices "
               "com as velas da eToro, verificados de 4 em 4 h todos os dias.")

    def _fam(df: pl.DataFrame) -> pl.DataFrame:
        col = pl.col("asset_class") if "asset_class" in df.columns else pl.lit(None, pl.Utf8)
        return df.with_columns(familia=pl.when(col == "247").then(pl.lit("24/7")).otherwise(pl.lit("ações")))
    if r_armed.is_empty():
        st.info("Ainda sem ações armadas.")
    else:
        today = datetime.now(timezone.utc).date()
        ra = _fam(r_armed.filter(pl.col("expires") >= today).sort("arm_week").group_by("ticker").last().sort("rsi_w")
                  ).with_columns(nome=pl.col("ticker").replace_strict(names, default=""))
        st.dataframe(ra.select("familia", "ticker", "nome", "rsi_w", "close", "arm_week", "expires"), use_container_width=True,
                     hide_index=True, column_config={"rsi_w": st.column_config.NumberColumn("RSI semanal", format="%.1f")})
    if not r_trades.is_empty():
        st.markdown("**Pernas abertas / fechadas**")
        st.dataframe(_fam(r_trades).sort("entry_date", descending=True).select(
            "familia", "ticker", "leg", "trigger", "status", "entry_date", "ref_price", "entry_fill", "stop_price", "amount", "ret", "note"),
            use_container_width=True, hide_index=True)

# ------------------------------------------------------------------------------------------ rank global
with tabs[10]:
    import importlib
    from radar import global_rank as gr
    gr = importlib.reload(gr)  # o Streamlit guarda módulos antigos em memória; recarrega para apanhar alterações
    st.subheader("🔥 Rank global — ações sob vigilância em várias camadas ao mesmo tempo")
    st.caption("Junta todas as camadas do radar por ação: eventos (insiders, Congresso, 13F, 13D/G, 8-K, contratos, "
               "fluxos, social…), RSI semanal < 24, consolidação contraída, short de gaps e posições DEMO abertas. "
               "Ordena pelo nº de camadas diferentes e depois pelos pontos (+ alta, − baixa). "
               "⚠️ É uma ordenação para vigilância, NÃO um sinal validado nem aconselhamento.")
    days = st.slider("Sinais de eventos dos últimos N dias", 3, 60, 14, key="gr_days")
    lay = gr.layers(signals, ranking, r_armed, c_armed, watch,
                    gr.open_positions_from(r_trades, c_trades, paper), now=now, days=days, trends=trends,
                    tf_armed=tf_armed)
    g = gr.rank(lay, names, top=100)
    if g.is_empty():
        st.info("Sem ações sob vigilância.")
    else:
        c = st.columns(4)
        c[0].metric("Ações sob vigilância", lay["ticker"].n_unique())
        c[1].metric("Com ≥ 3 camadas", g.filter(pl.col("camadas") >= 3).height)
        c[2].metric("Com ≥ 4 camadas", g.filter(pl.col("camadas") >= 4).height)
        c[3].metric("Camadas técnicas/DEMO", lay.filter(~pl.col("layer").str.starts_with("eventos")
                                                        & (pl.col("layer") != "ranking de eventos"))["ticker"].n_unique())
        min_c = st.radio("Mínimo de camadas", [1, 2, 3, 4], index=1, horizontal=True, key="gr_min")
        view = g.filter(pl.col("camadas") >= min_c)
        st.dataframe(view.select("rank", "ticker", "nome", "camadas", "pontos", "direcao", "quais"),
                     use_container_width=True, hide_index=True, height=520,
                     column_config={"pontos": st.column_config.NumberColumn("pontos", format="%+.1f"),
                                    "camadas": st.column_config.ProgressColumn("camadas", min_value=0, max_value=6, format="%d"),
                                    "quais": st.column_config.TextColumn("camadas ativas", width="large")})
        pick = st.selectbox("Ver o detalhe de", view["ticker"].to_list(), key="gr_pick")
        if pick:
            det = lay.filter(pl.col("ticker") == pick).sort("points", descending=True)
            st.dataframe(det.select("layer", "points", "detail"), use_container_width=True, hide_index=True,
                         column_config={"points": st.column_config.NumberColumn("pontos", format="%+.1f")})

# ------------------------------------------------------------------------------------------ debug das estratégias
with tabs[11]:
    st.subheader("🛠 Debug — o que está na calha em cada estratégia, armado ou não, e porquê")
    st.caption("Ranking feito na última lista (fecho / arranque do radar) com o motivo de cada ticker estar armado ou de "
               "ter ficado de fora (a 1.ª condição que falhou), e a ÚLTIMA decisão de cada verificação durante a sessão. "
               "Use isto para me dizer o que corrigir. eToro DEMO / VIRTUAL.")
    import json as _json

    def _rank(strategy):
        if s_rank.is_empty():
            return pl.DataFrame()
        r = s_rank.filter(pl.col("strategy") == strategy).sort("rank")
        if r.is_empty():
            return r
        m = pl.DataFrame([_json.loads(x) for x in r["metrics"].to_list()])
        out = pl.concat([r.select("rank", "ticker", "armed", "reason"), m], how="horizontal")
        if not s_checks.is_empty():
            ch = s_checks.filter(pl.col("strategy") == strategy).select(
                "ticker", pl.col("decision").alias("última decisão"), pl.col("reason").alias("detalhe"),
                pl.col("ts").dt.convert_time_zone("Europe/Lisbon").dt.strftime("%d/%m %H:%M").alias("quando (Lisboa)"))
            out = out.join(ch, on="ticker", how="left")
        return out

    def _checks(strategy):
        if s_checks.is_empty():
            return pl.DataFrame()
        return s_checks.filter(pl.col("strategy") == strategy).sort("ts", descending=True).select(
            "ticker", pl.col("decision").alias("decisão"), pl.col("reason").alias("detalhe"),
            pl.col("ts").dt.convert_time_zone("Europe/Lisbon").dt.strftime("%d/%m %H:%M").alias("quando (Lisboa)"))

    def _show(df, upd_strategy=None, pct_cols=()):
        if df.is_empty():
            st.info("Sem dados ainda (aparecem depois da próxima lista / verificação).")
            return
        if upd_strategy and not s_rank.is_empty():
            u = s_rank.filter(pl.col("strategy") == upd_strategy)["updated_at"].max()
            if u is not None:
                st.caption(f"Lista de {u.astimezone():%d/%m %H:%M} · {df.filter(pl.col('armed')).height if 'armed' in df.columns else 0} armado(s)")
        only = st.toggle("Só armados", key=f"only_{upd_strategy}_{id(df)}") if "armed" in df.columns else False
        view = df.filter(pl.col("armed")) if only else df
        cfg = {c: st.column_config.NumberColumn(c, format="percent") for c in pct_cols if c in view.columns}
        st.dataframe(view, use_container_width=True, hide_index=True, height=560, column_config=cfg)

    sub = st.tabs(["🚀 Tendência (ações)", "🌐 Tendência 24/7", "📦 Consolidação + ORB", "📉 RSI semanal (ações)",
                   "🌐 RSI semanal 24/7", "🔻 Short de gaps"])
    with sub[0]:
        st.caption("Top 80 por subida desde o mínimo de 10 sessões. Entra quando a vela de 4h fecha acima da MM11 a subir.")
        _show(_rank("tendencia"), "tendencia", ("run10",))
    with sub[1]:
        st.caption("Ouro, prata, cripto, índices… Entra quando a vela de 4h fecha acima da MM11 a subir E a de 8h está "
                   "acima da MM20 a subir. Verificado de 4 em 4 h, todos os dias.")
        _show(_checks("tendencia_247"))
    with sub[2]:
        st.caption("As 80 ações líquidas mais contraídas. Entra no 1.º rompimento da faixa de 5 min a favor da tendência.")
        _show(_rank("consolidacao"), "consolidacao", ("range20", "range60", "range120"))
    with sub[3]:
        st.caption("Ações líquidas com RSI semanal < 35. Arma abaixo de 24; entra no cruzamento da MM11 de 4h.")
        _show(_rank("rsi_semanal"), "rsi_semanal")
    with sub[4]:
        _show(_rank("rsi_247"), "rsi_247")
    with sub[5]:
        st.caption("Lista da véspera (volume ≥ 3× a média). Short às 9:31 NY se abrir ≥ +10%, stop móvel 15%.")
        if watch.is_empty():
            st.info("Sem lista.")
        else:
            st.dataframe(watch.sort("vol_x", descending=True), use_container_width=True, hide_index=True)


# ------------------------------------------------------------------------------------------ posições abertas
with tabs[12]:
    st.subheader("📌 Posições abertas na eToro DEMO — convicção 0 a 100")
    st.caption("Revista todos os dias às 16:20 NY (e atualizada de 4 em 4 h). Convicção = tendência diária (35) + gatilho "
               "de 4h (25) + folga até ao stop (25) + impulso de 5 dias (15). Abaixo de 30 o stop móvel é APERTADO para "
               "2–5% do preço atual (2.ª oportunidade para o sinal reverter; nunca se afasta). Stop = stop móvel atual "
               "na eToro; alvo = "
               "referência de 3 R (o fecho da véspera no short de gaps). Conta virtual — não é aconselhamento.")
    if p_review.is_empty():
        st.info("Ainda sem revisão (corre 12 min depois de o radar arrancar).")
    else:
        u = p_review["updated_at"].max()
        c = st.columns(4)
        c[0].metric("Posições", p_review.height)
        c[1].metric("Convicção média", f"{p_review['conviction'].mean():.0f}/100")
        c[2].metric("Resultado aberto", f"${p_review['pnl'].sum():+,.0f}")
        c[3].metric("Stop apertado (< 30)", p_review.filter(pl.col("conviction") < 30).height)
        if u is not None:
            st.caption(f"Atualizado às {u.astimezone():%d/%m %H:%M}")
        view = p_review.sort("conviction").select(
            "ticker", "strategy", "direction", "conviction", "action", "entry", "price", "stop", "target", "pnl",
            "pnl_pct", "margin", "leverage", "c_trend", "c_4h", "c_cushion", "c_mom", "why", "opened_at",
            *[c for c in ("tight_pct", "tightened_at") if c in p_review.columns])
        st.dataframe(view, use_container_width=True, hide_index=True, height=600, column_config={
            "ticker": "Ativo", "strategy": "Estratégia", "direction": "Sentido",
            "conviction": st.column_config.ProgressColumn("Convicção", min_value=0, max_value=100, format="%d"),
            "action": "Ação", "entry": "Entrada", "price": "Preço", "stop": "Stop (móvel)", "target": "Alvo (ref.)",
            "pnl": st.column_config.NumberColumn("Resultado $", format="%.2f"),
            "pnl_pct": st.column_config.NumberColumn("Resultado % margem", format="percent"),
            "margin": st.column_config.NumberColumn("Margem $", format="%.0f"), "leverage": "Alav.",
            "c_trend": "Tendência /35", "c_4h": "4h /25", "c_cushion": "Folga /25", "c_mom": "Impulso /15",
            "why": "O que pesa contra", "opened_at": "Aberta em",
            "tight_pct": st.column_config.NumberColumn("Stop apertado a", format="percent"),
            "tightened_at": "Apertado em"})
    if not p_closes.is_empty():
        st.markdown("**Fechadas por convicção baixa**")
        st.dataframe(p_closes.sort("closed_at", descending=True), use_container_width=True, hide_index=True)


# ------------------------------------------------------------------------------------------ fase 0b — na calha
with tabs[13]:
    st.subheader("🧭 Fase 0b — tickers na calha, por convicção 0 a 100")
    st.caption("As duas estratégias novas (aprovadas a 03/12/2026, eToro DEMO): Divergência RSI 1h (20 ETFs, só long, "
               "bússola R1) e Momentum ações 12-1 meses (top 20, bússola R2). A convicção mede quão perto cada ticker "
               "está de cumprir as regras de entrada — NÃO é um sinal novo. Atualizado de hora a hora durante a "
               "sessão de NY. Conta virtual — não é aconselhamento.")
    if pipe_comp.is_empty():
        st.info("Ainda sem cálculo (corre 4 min depois de o radar arrancar e de hora a hora às :20 NY).")
    else:
        icon = {"ALTA": "🟢", "LATERAL": "🟡", "BAIXA": "🔴"}
        cc = st.columns(len(pipe_comp))
        for col, r in zip(cc, pipe_comp.iter_rows(named=True)):
            col.metric(f"Bússola {r['regra']} — {r['familia']}", f"{icon.get(r['estado'], '⚪')} {r['estado']}")
            col.caption(r["descricao"])
        u = pipe_comp["updated_at"].max()
        if u is not None:
            st.caption(f"Calculado às {u.astimezone():%d/%m %H:%M}")
    st.markdown("#### 📉 Divergência RSI 1h")
    st.caption("100 = sinal confirmado agora. Senão: fundo anterior com RSI < 30 (25) + preço perto/abaixo desse fundo "
               "(20) + RSI atual acima do RSI do fundo, a divergência a formar (15) + RSI de 1h baixo agora (30) + "
               "bússola R1 (10: ALTA 10, LATERAL 5). Só entra com R1 em ALTA.")
    if pipe_div.is_empty():
        st.info("Sem dados de 1h ainda.")
    else:
        st.dataframe(pipe_div.sort("conviction", descending=True).select(
            "ticker", "conviction", "estado", "aberta", "price", "rsi_now", "pivot_low", "pivot_rsi", "dist_pivot",
            "c_pivot", "c_near", "c_div", "c_rsi", "c_compass", "detalhe"),
            use_container_width=True, hide_index=True, column_config={
                "ticker": "ETF", "conviction": st.column_config.ProgressColumn("Convicção", min_value=0, max_value=100,
                                                                              format="%d"),
                "estado": "Estado", "aberta": "Já aberta", "price": "Preço", "rsi_now": st.column_config.NumberColumn(
                    "RSI 1h", format="%.0f"), "pivot_low": "Fundo ref.", "pivot_rsi": st.column_config.NumberColumn(
                    "RSI do fundo", format="%.0f"), "dist_pivot": st.column_config.NumberColumn("Mín. vs fundo",
                                                                                                format="percent"),
                "c_pivot": "Fundo RSI<30 /25", "c_near": "Perto do fundo /20", "c_div": "Divergência /15",
                "c_rsi": "RSI baixo /30", "c_compass": "Bússola /10", "detalhe": "O que falta"})
    st.markdown("#### 🚀 Momentum ações (12-1 meses)")
    st.caption("Posição no ranking de momentum, entre as 40 mostradas (50: 1.º = 50, 20.º = 26) + tendência própria: fecho > MM50 e "
               "MM50 > MM200 (20) + último mês a favor (10) + bússola R2 (20: ALTA 20, LATERAL 10). O top 20 entra "
               "no próximo rebalanceamento (de 21 em 21 sessões, 9:40 NY) se R2 estiver em ALTA e existir na eToro.")
    if pipe_mom.is_empty():
        st.info("Sem ranking ainda (precisa dos preços diários de 1 ano).")
    else:
        st.dataframe(pipe_mom.sort("conviction", descending=True).with_columns(
            nome=pl.col("ticker").replace_strict(names, default="")).select(
            "ticker", "nome", "conviction", "estado", "rank", "aberta", "mom", "ret_1m", "close", "ma50", "ma200",
            "c_rank", "c_trend", "c_month", "c_compass"),
            use_container_width=True, hide_index=True, height=600, column_config={
                "ticker": "Ação", "nome": "Nome", "conviction": st.column_config.ProgressColumn(
                    "Convicção", min_value=0, max_value=100, format="%d"),
                "estado": "Estado", "rank": "Posição", "aberta": "Já aberta",
                "mom": st.column_config.NumberColumn("Momentum 12-1", format="percent"),
                "ret_1m": st.column_config.NumberColumn("Último mês", format="percent"), "close": "Fecho",
                "ma50": st.column_config.NumberColumn("MM50", format="%.2f"),
                "ma200": st.column_config.NumberColumn("MM200", format="%.2f"),
                "c_rank": "Ranking /50", "c_trend": "Tendência /20", "c_month": "Mês /10", "c_compass": "Bússola /20"})


# ------------------------------------------------------------------------------------------ ouro (pedido 2026-12-07)
with tabs[14]:
    from radar.trading import gold as _gd
    st.subheader("🥇 Ouro — zonas de suporte + RSI 1h + ciclo + ADR (só long em tendência de ALTA)")
    st.caption("Regra (eToro DEMO, GOLD): tendência diária em ALTA (fecho > MM50 e MM20 > MM50) · o preço toca uma zona de "
               "suporte (fundo diário dos últimos 120 dias ou de 1h das últimas 300 barras, ± 0,25 ADR) e fecha acima · "
               "RSI 1h ≤ 40 · ciclo (estocástico de 56 barras de 1h) ≤ 25. Stop 1 ADR abaixo; alvo na resistência "
               "seguinte (≥ 0,3 ADR; senão +1 ADR); saída ao fim de 5 sessões. Sinal no GLD (sessão de NY), ordem no "
               "GOLD com as mesmas distâncias em %. Exposição = 5 × o capital em cada trade (backtest: +27%/ano, "
               "queda máx. −18%). Alavancagem pela certeza histórica (distância ao alvo): alvo < 0,5 ADR → 85% → 20x "
               "(margem 25% do capital); 0,5–1 ADR → 75% → 10x (50%); ≥ 1 ADR → 70% → 5x (100%). Em BAIXA não há trades (nenhum short "
               "passou no backtest). Fibonacci e liquidez são só para leitura — não entram na regra.")
    if g_state.is_empty():
        st.info("Ainda sem cálculo (corre 3 min depois de o radar arrancar e de hora a hora às :21 NY).")
    else:
        stt = {r["k"]: r for r in g_state.sort("ordem").iter_rows(named=True)}
        sig = stt.get("SINAL", {})
        c = st.columns(4)
        c[0].metric("Tendência diária", (stt.get("Tendência diária", {}).get("v") or "?").split(" —")[0])
        c[1].metric("RSI 1h", f"{(stt.get('RSI 1h', {}).get('n') or 0):.1f}", help="entra com ≤ 40")
        c[2].metric("Ciclo", f"{(stt.get('Ciclo (estocástico 56 barras)', {}).get('n') or 0):.0f}", help="entra com ≤ 25")
        c[3].metric("Sinal agora", "🟢 SIM" if sig.get("ok") else "⚪ não")
        st.markdown("**Condições** (✅ cumprida · ❌ por cumprir · — informação)")
        st.dataframe(g_state.sort("ordem").select(
            pl.when(pl.col("ok").is_null()).then(pl.lit("—")).when(pl.col("ok")).then(pl.lit("✅"))
            .otherwise(pl.lit("❌")).alias(" "),
            pl.col("k").alias("Indicador"), pl.col("v").alias("Valor")), hide_index=True, use_container_width=True)
        u = g_state["updated_at"].max()
        if u is not None:
            st.caption(f"Calculado às {u.astimezone():%d/%m %H:%M} (Lisboa). Barras da Massive com ~15 min de atraso.")

    st.markdown("#### 📍 Posição do Ouro (estratégia)")
    if g_trades.is_empty():
        st.info("Ainda nenhum trade desta estratégia.")
    else:
        st.dataframe(g_trades.sort("signal_ts", descending=True).select(
            "status", "signal_ts", "opened_at", "leverage", "amount", "exposure", "ref_price", "entry_fill", "stop_price",
            "target_price", "stop_pct", "target_pct", "certainty", "rsi", "cycle", "exit_date", "exit_price", "note"),
            hide_index=True, use_container_width=True, column_config={
                "signal_ts": st.column_config.DatetimeColumn("Sinal (NY)", format="DD/MM HH:mm"),
                "opened_at": st.column_config.DatetimeColumn("Aberta", format="DD/MM HH:mm"),
                "amount": st.column_config.NumberColumn("Margem $", format="%.0f"),
                "exposure": st.column_config.NumberColumn("Exposição $", format="%.0f"), "leverage": "Alav.",
                "ref_price": st.column_config.NumberColumn("Preço ref.", format="%.2f"),
                "entry_fill": st.column_config.NumberColumn("Entrada", format="%.2f"),
                "stop_price": st.column_config.NumberColumn("Stop", format="%.2f"),
                "target_price": st.column_config.NumberColumn("Alvo", format="%.2f"),
                "stop_pct": st.column_config.NumberColumn("Stop %", format="percent"),
                "target_pct": st.column_config.NumberColumn("Alvo %", format="percent"),
                "rsi": st.column_config.NumberColumn("RSI", format="%.0f"),
                "cycle": st.column_config.NumberColumn("Ciclo", format="%.0f"),
                "certainty": st.column_config.NumberColumn("Certeza", format="percent"),
                "exit_price": st.column_config.NumberColumn("Saída", format="%.2f")})

    st.markdown("#### 🕯 GOLD 1h (eToro) com zonas, alvos, stops, Fibonacci e liquidez")
    if g_bars.is_empty():
        st.info("Sem velas ainda.")
    else:
        bars = g_bars.sort("ts").to_pandas()
        lo_, hi_ = float(bars["low"].min()), float(bars["high"].max())
        pad = (hi_ - lo_) * 0.15
        base = alt.Chart(bars).encode(x=alt.X("ts:T", title=None))
        wick = base.mark_rule(color="#888").encode(y=alt.Y("low:Q", scale=alt.Scale(domain=[lo_ - pad, hi_ + pad]), title="GOLD"),
                                                   y2="high:Q")
        body = base.mark_bar(size=4).encode(y="open:Q", y2="close:Q", color=alt.condition(
            "datum.close >= datum.open", alt.value("#1a9850"), alt.value("#d73027")))
        layers = [wick, body]
        show = st.multiselect("Níveis no gráfico", ["suporte", "resistência", "fibonacci", "liquidez", "referência", "trade"],
                              default=["suporte", "resistência", "liquidez", "trade"], key="gold_lv")
        lv = g_levels.filter(pl.col("ouro").is_not_null() & pl.col("ouro").is_between(lo_ - pad, hi_ + pad)
                             & pl.col("tipo").is_in(show))
        open_t = g_trades.filter(pl.col("status").is_in(["submitted", "open"])) if not g_trades.is_empty() else g_trades
        if "trade" in show and not open_t.is_empty():
            t = open_t.row(0, named=True)
            extra = [("trade", "entrada", t["entry_fill"] or t["ref_price"]), ("trade", "stop", t["stop_price"]),
                     ("trade", "alvo", t["target_price"])]
            lv = pl.concat([lv.select("tipo", "nome", "ouro"),
                            pl.DataFrame(extra, schema=["tipo", "nome", "ouro"], orient="row")], how="vertical_relaxed")
        if not lv.is_empty():
            cs = alt.Scale(domain=["suporte", "resistência", "fibonacci", "liquidez", "referência", "trade"],
                           range=["#1a9850", "#d73027", "#e6a817", "#7b3294", "#8c8c8c", "#2166ac"])
            rules = alt.Chart(lv.select("tipo", "nome", "ouro").to_pandas()).mark_rule(strokeDash=[4, 3]).encode(
                y="ouro:Q", color=alt.Color("tipo:N", scale=cs, title=None), tooltip=["tipo", "nome", alt.Tooltip("ouro:Q", format=".2f")])
            layers.append(rules)
        st.altair_chart(alt.layer(*layers).properties(height=460), use_container_width=True)

    st.markdown("#### 📏 Níveis (GLD e GOLD)")
    if g_levels.is_empty():
        st.info("Sem níveis ainda.")
    else:
        order = {"resistência": 0, "liquidez": 1, "fibonacci": 2, "referência": 3, "suporte": 4}
        st.dataframe(g_levels.with_columns(o=pl.col("tipo").replace_strict(order, default=9))
                     .sort("gld", descending=True).select("tipo", "nome", "ouro", "gld", "dist_pct", "dist_adr", "origem"),
                     hide_index=True, use_container_width=True, height=520, column_config={
                         "ouro": st.column_config.NumberColumn("GOLD", format="%.2f"),
                         "gld": st.column_config.NumberColumn("GLD", format="%.2f"),
                         "dist_pct": st.column_config.NumberColumn("Distância", format="percent"),
                         "dist_adr": st.column_config.NumberColumn("Distância (ADR)", format="%.2f")})
        st.caption("Suporte/resistência = fundos/topos confirmados (diário 3/3 e 1h 5/5) até 4 ADR do preço. Liquidez = "
                   "≥ 2 topos ou fundos iguais (± 0,15 ADR): é aí que se acumulam stops. Fibonacci do maior movimento das "
                   "últimas 60 sessões. GOLD = GLD × relação GOLD/GLD da mesma hora.")

    st.markdown("#### 🧪 Backtest da regra (GLD 1h, dez/2021–dez/2026)")
    st.dataframe(pl.DataFrame(_gd.BACKTEST), hide_index=True, use_container_width=True, column_config={
        "acerto": st.column_config.NumberColumn("Acerto", format="percent"),
        "média_trade": st.column_config.NumberColumn("Média por trade", format="percent"),
        "drawdown": st.column_config.NumberColumn("Drawdown", format="percent")})
    st.caption("Escolhida entre 3 600 combinações com 2022–2024 e medida em 2025–2026. Ganhos pequenos e frequentes (alvo "
               "na resistência seguinte, stop 1 ADR): ≈ +0,2R por trade, ~16 trades por ano. Em 2023 acertou só 61%. "
               "O backtest só via a sessão de NY; o GOLD negoceia ~23 h, por isso o stop pode ser tocado de noite — risco "
               "que o backtest não mediu. Conta virtual — não é aconselhamento.")


# ------------------------------------------------------------------------------------------ intradiário (pedido 2026-12-07)
with tabs[15]:
    from radar.trading import intraday as _it
    st.subheader("⚡ Intradiário ETFs — 9 regras, só a favor da tendência, tudo fechado às 15:55 NY")
    st.caption("ORB: faixa dos primeiros 15/30 min; rompimento no sentido da tendência diária até às 12:00 → entra; stop no "
               "outro lado da faixa; alvo 1R ou fecho. NOISE: zona de ruído (média de 14 dias do movimento desde a "
               "abertura à mesma hora × k); às 10:00, 10:30 … 15:30, fecho fora da zona no sentido da tendência → entra; "
               "volta à zona (ou cruza a VWAP) → sai; stop de catástrofe 2,5× a zona. Exposição de cada regra = "
               f"{_it.EXPO_X:g} × peso × capital (configurável). Sinais com as velas de 5 min da própria eToro.")
    if i_state.is_empty():
        st.info("Ainda sem cálculo (corre 4 min depois de o radar arrancar e a cada 15 min na sessão de NY).")
    else:
        st.dataframe(i_state.sort("ordem").drop("ordem"), hide_index=True, use_container_width=True, column_config={
            "ticker": "ETF", "rule": "Regra", "peso": st.column_config.NumberColumn("Peso", format="percent"),
            "tendencia": "Tendência", "preco": st.column_config.NumberColumn("Preço", format="%.2f"),
            "nivel_cima": st.column_config.NumberColumn("Nível de cima (faixa/zona)", format="%.2f"),
            "nivel_baixo": st.column_config.NumberColumn("Nível de baixo", format="%.2f"),
            "estado": "Estado", "updated_at": st.column_config.DatetimeColumn("Atualizado", format="HH:mm")})
    st.markdown("**Trades**")
    if i_trades.is_empty():
        st.info("Ainda sem trades.")
    else:
        t = i_trades.sort("opened_at", descending=True, nulls_last=True).with_columns(
            res=pl.when(pl.col("side") == "long").then(1.0).otherwise(-1.0)
            * (pl.col("exit_price") / pl.coalesce("entry_fill", "ref_price") - 1))
        st.dataframe(t.select("session", "ticker", "rule", "side", "status", "exposure", "leverage", "entry_fill",
                              "ref_price", "stop_price", "target_price", "exit_price", "res", "note"),
                     hide_index=True, use_container_width=True, column_config={
                         "session": "Dia", "side": "Sentido", "exposure": st.column_config.NumberColumn("Exposição", format="$%.0f"),
                         "res": st.column_config.NumberColumn("Resultado no ativo", format="percent"), "note": "Nota"})
    st.markdown("**Backtest (barras de 5 min, dez/2021–dez/2026, sem alavancagem)**")
    st.dataframe(pl.DataFrame(_it.BACKTEST), hide_index=True, use_container_width=True, column_config={
        "dia_22_24": st.column_config.NumberColumn("Por dia 2022–24", format="percent"),
        "dia_25_26": st.column_config.NumberColumn("Por dia 2025–26", format="percent")})
    st.caption(_it.BACKTEST_NOTE + " Objetivo do utilizador: 1%/dia — esta carteira NÃO lá chega; é o melhor que passou "
               "no teste honesto. O teste verdadeiro é este paper trading. Conta virtual — não é aconselhamento.")


# ------------------------------------------------------------------------------------------ SMC (Justin Bennett)
with tabs[16]:
    st.subheader("🧱 SMC — CHoCH, pullback e entrada em força (método do Justin Bennett)")
    st.caption("Passos: 1) mudança de carácter na estrutura de 1 h (quebra contra a tendência anterior) → 2) esperar o pullback à "
               "zona 62–79% da perna → 3) entrar quando aparece uma vela forte de 15 min na direção certa. Stop além do "
               "pullback, alvo 3R, máximo 5 dias. Forex e ouro 24/5; ações e ETFs só com a bolsa de NY aberta. "
               "Atualiza de 15 em 15 min. Conta virtual — não é aconselhamento.")
    if smc_state.is_empty():
        st.info("Ainda sem cálculo (corre 5 min depois de o radar arrancar e a cada 15 min).")
    else:
        near = (smc_state.filter((pl.col("nivel") >= 1) | pl.col("posicao_aberta"))
                .with_columns(direcao=pl.col("side").str.to_uppercase(), ad=pl.col("dist_zona").abs())
                .sort(["posicao_aberta", "nivel", "ad"], descending=[True, True, False], nulls_last=True))
        a, b, c = st.columns(3)
        a.metric("Prontos a entrar (no pullback)", near.filter(pl.col("nivel") >= 2).height)
        b.metric("À espera do pullback", near.filter(pl.col("nivel") == 1).height)
        c.metric("Posições abertas", near.filter(pl.col("posicao_aberta")).height)
        st.markdown("**Na calha — mais perto de abrir primeiro**")
        st.dataframe(near.select("posicao_aberta", "ticker", "direcao", "fase", "preco", "zona_de", "zona_ate",
                                 "dist_zona", "stop_previsto", "extremo_perna", "updated_at"),
                     hide_index=True, use_container_width=True, column_config={
                         "posicao_aberta": st.column_config.CheckboxColumn("Posição aberta", disabled=True),
                         "ticker": "Ativo", "direcao": "Procuro", "fase": "Fase",
                         "preco": st.column_config.NumberColumn("Preço", format="%.5g"),
                         "zona_de": st.column_config.NumberColumn("Zona de", format="%.5g"),
                         "zona_ate": st.column_config.NumberColumn("Zona até", format="%.5g"),
                         "dist_zona": st.column_config.NumberColumn("Falta até à zona", format="percent",
                                                                     help="≤ 0 = já está ou passou pela zona"),
                         "stop_previsto": st.column_config.NumberColumn("Stop previsto", format="%.5g"),
                         "extremo_perna": st.column_config.NumberColumn("Extremo da perna", format="%.5g"),
                         "updated_at": st.column_config.DatetimeColumn("Atualizado", format="HH:mm")})
        st.caption(f"Sem setup agora: {', '.join(sorted(set(smc_state['ticker']) - set(near['ticker'])))}")
    st.markdown("**Trades**")
    if smc_trades.is_empty():
        st.info("Ainda sem trades.")
    else:
        t = smc_trades.sort("opened_at", descending=True, nulls_last=True).with_columns(
            res=pl.when(pl.col("side") == "long").then(1.0).otherwise(-1.0)
            * (pl.col("exit_price") / pl.coalesce("entry_fill", "ref_price") - 1))
        st.dataframe(t.select("opened_at", "ticker", "side", "status", "exposure", "leverage", "entry_fill", "ref_price",
                              "stop_price", "target_price", "exit_price", "res", "note"),
                     hide_index=True, use_container_width=True, column_config={
                         "opened_at": st.column_config.DatetimeColumn("Aberta", format="DD/MM HH:mm"), "side": "Sentido",
                         "exposure": st.column_config.NumberColumn("Exposição", format="$%.0f"),
                         "res": st.column_config.NumberColumn("Resultado no ativo", format="percent"), "note": "Nota"})
    st.caption("Teste honesto antes de ligar (ETFs e EURUSD 2022–26): sem vantagem robusta — o paper trading serve para "
               "comparar com os outros métodos ao vivo.")
