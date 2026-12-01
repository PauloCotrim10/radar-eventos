"""Rank global de vigilância — junta, por ação, TODAS as camadas do radar (pedido do utilizador, 2026-11-29).

Não é um sinal de trading nem foi validado: é uma ordenação para pôr à frente as ações onde mais camadas
INDEPENDENTES apontam ao mesmo tempo. Cada camada conta uma vez (confluência), com pontos com sinal (+ alta, − baixa):

  camada                        de onde vem                                   pontos
  ─────────────────────────────────────────────────────────────────────────────────────────────
  eventos: <família>            sinais do radar nos últimos `days` dias        ±10 por família (insiders, Congresso,
                                (tabela signals)                               13F/13D/G, 8-K, contratos, social…)
  ranking de eventos            score do ranking do radar (confluência)        + score / 10 (até +10), no sentido dele
                                — só desempate: NÃO conta como camada (vem dos mesmos sinais de eventos)
  RSI semanal < 24              armadas (rsi_armed, ainda no prazo)            +15 (+5 se RSI < 20)
  consolidação contraída        armadas para a próxima sessão (consol_armed)   +12 (só +4 se presa: possível OPA)
  short de gaps                 lista de vigilância (paper_watchlist)          −8 (procura uma queda)
  posição DEMO aberta           rsi_trades / consol_trades / paper_trades      +5 no sentido da posição
  tendência (swing)             trend_state (radar/technical/trend.py)         +10 ALTA / −10 BAIXA (só para ações
                                                                               que já estão noutra camada)

Ordenação: nº de camadas (desc) e depois |pontos| (desc). Direção: sinal da soma dos pontos.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import polars as pl

FAMILY_PT = {"insiders": "insiders", "congress": "Congresso", "sec_8k": "8-K", "contracts": "contratos",
             "structural": "estrutural", "social": "social", "earnings_pead": "resultados (PEAD)",
             "prediction": "mercados de previsão", "watchlist": "watchlist", "altdata": "dados alternativos"}
# subtipos do mesmo documento contam como UMA camada (13F trimestral; 13D/13G)
MF_PT = {"f13f": "13F", "f13f_top": "13F", "f13f_consensus": "13F", "f13f_conviction": "13F",
         "sched_13d": "13D/13G", "sched_13g": "13D/13G", "volume_accumulation": "acumulação de volume",
         "off_exchange": "fora de bolsa", "short_interest": "short interest", "etf_flows": "fluxos de ETF"}
OUT_COLS = {"ticker": pl.Utf8, "layer": pl.Utf8, "points": pl.Float64, "detail": pl.Utf8}


def _family(strategy: str, sub_type: str | None) -> str:
    if strategy == "money_flow":
        return "eventos: " + MF_PT.get(sub_type or "", sub_type or "fluxo de dinheiro")
    return "eventos: " + FAMILY_PT.get(strategy, strategy)


def layers(signals: pl.DataFrame | None = None, ranking: pl.DataFrame | None = None,
           rsi_armed: pl.DataFrame | None = None, consol_armed: pl.DataFrame | None = None,
           watchlist: pl.DataFrame | None = None, open_positions: pl.DataFrame | None = None,
           now: datetime | None = None, days: int = 14, trends: pl.DataFrame | None = None,
           tf_armed: pl.DataFrame | None = None) -> pl.DataFrame:
    """Uma linha por (ticker, camada) com os pontos e um detalhe legível."""
    now = now or datetime.now(timezone.utc)
    rows: list[dict] = []
    if signals is not None and not signals.is_empty():
        s = signals.filter((pl.col("public_time") >= now - timedelta(days=days)) & pl.col("ticker").is_not_null()
                           & pl.col("direction").is_in(["bull", "bear"]))
        s = s.with_columns(fam=pl.struct("strategy", "sub_type").map_elements(
            lambda x: _family(x["strategy"], x["sub_type"]), return_dtype=pl.Utf8))
        for r in s.group_by("ticker", "fam").agg(
                bull=(pl.col("direction") == "bull").sum(), bear=(pl.col("direction") == "bear").sum()).iter_rows(named=True):
            sign = 1 if r["bull"] >= r["bear"] else -1
            n = r["bull"] + r["bear"]
            rows.append({"ticker": r["ticker"], "layer": r["fam"], "points": 10.0 * sign,
                         "detail": f"{n} sinal(is) {'alta' if sign > 0 else 'baixa'} em {days} dias"})
    if ranking is not None and not ranking.is_empty():
        for r in ranking.iter_rows(named=True):
            sign = -1 if r.get("direction") == "bear" else 1
            rows.append({"ticker": r["ticker"], "layer": "ranking de eventos", "points": sign * min(10.0, r["score"] / 10),
                         "detail": f"score {r['score']:.0f} ({r.get('n_strategies', 1)} estratégia(s))"})
    if rsi_armed is not None and not rsi_armed.is_empty():
        today = now.date()
        a = rsi_armed.filter(pl.col("expires") >= today).sort("arm_week").group_by("ticker").last()
        for r in a.iter_rows(named=True):
            rows.append({"ticker": r["ticker"], "layer": "RSI semanal < 24", "points": 15.0 + (5.0 if r["rsi_w"] < 20 else 0.0),
                         "detail": f"RSI semanal {r['rsi_w']:.1f} (armada até {r['expires']})"})
    if consol_armed is not None and not consol_armed.is_empty():
        last = consol_armed["session"].max()
        for r in consol_armed.filter(pl.col("session") == last).iter_rows(named=True):
            rows.append({"ticker": r["ticker"], "layer": "consolidação contraída", "points": 4.0 if r["pinned"] else 12.0,
                         "detail": f"faixa 20s {r['range20']:.1%}, 60s {r['range60']:.1%}"
                                   + (" — ⚠️ presa (possível OPA)" if r["pinned"] else "") + f" · sessão {last}"})
    if watchlist is not None and not watchlist.is_empty():
        last = watchlist["signal_date"].max()
        for r in watchlist.filter(pl.col("signal_date") == last).iter_rows(named=True):
            rows.append({"ticker": r["ticker"], "layer": "short de gaps", "points": -8.0,
                         "detail": f"volume {r['vol_x']:.1f}× a média; short se abrir ≥ +10%"})
    if open_positions is not None and not open_positions.is_empty():
        for r in open_positions.iter_rows(named=True):
            sign = -1 if r["direction"] == "short" else 1
            rows.append({"ticker": r["ticker"], "layer": "posição DEMO aberta", "points": 5.0 * sign,
                         "detail": f"{r['direction']} · {r['strategy']}"})
    if tf_armed is not None and not tf_armed.is_empty():
        last = tf_armed["session"].max()
        for r in tf_armed.filter(pl.col("session") == last).iter_rows(named=True):
            rows.append({"ticker": r["ticker"], "layer": "impulso (seguimento de tendência)", "points": 12.0,
                         "detail": f"{r['run10']:+.0%} desde o mínimo de 10 sessões, volume {r['rvol'] or 0:.1f}×"})
    if trends is not None and not trends.is_empty() and rows:
        present = {r["ticker"] for r in rows}
        for r in trends.filter(pl.col("ticker").is_in(list(present)) & pl.col("trend").is_in(["ALTA", "BAIXA"])).iter_rows(named=True):
            sc = {"l": "longa", "m": "média"}.get(r.get("scale"), "")
            rows.append({"ticker": r["ticker"], "layer": "tendência", "points": 10.0 if r["trend"] == "ALTA" else -10.0,
                         "detail": f"{r['trend'].lower()} (escala {sc})"})
    return pl.DataFrame(rows, schema=OUT_COLS) if rows else pl.DataFrame(schema=OUT_COLS)


def rank(layer_rows: pl.DataFrame, names: dict | None = None, top: int = 50) -> pl.DataFrame:
    """Uma linha por ticker: nº de camadas, pontos, direção e a lista das camadas (confluência primeiro)."""
    if layer_rows.is_empty():
        return pl.DataFrame()
    g = layer_rows.group_by("ticker").agg(
        camadas=pl.col("layer").filter(pl.col("layer") != "ranking de eventos").n_unique(), pontos=pl.col("points").sum(),
        quais=pl.col("layer").unique().sort().str.join(" · "),
        detalhe=(pl.col("layer") + ": " + pl.col("detail")).str.join("\n"))
    g = g.with_columns(direcao=pl.when(pl.col("pontos") > 0).then(pl.lit("alta"))
                       .when(pl.col("pontos") < 0).then(pl.lit("baixa")).otherwise(pl.lit("misto")))
    if names:
        g = g.with_columns(nome=pl.col("ticker").replace_strict(names, default=""))
    g = g.filter(pl.col("camadas") > 0)
    g = g.with_columns(_abs=pl.col("pontos").abs()).sort(["camadas", "_abs"], descending=True).drop("_abs")
    return g.head(top).with_row_index("rank", offset=1)


def open_positions_from(rsi_trades: pl.DataFrame | None, consol_trades: pl.DataFrame | None,
                        paper_trades: pl.DataFrame | None) -> pl.DataFrame:
    frames = []
    live = ["submitted", "open", "closing"]
    if rsi_trades is not None and not rsi_trades.is_empty():
        frames.append(rsi_trades.filter(pl.col("status").is_in(live)).select(
            "ticker", direction=pl.lit("long"), strategy=pl.lit("RSI semanal")))
    if consol_trades is not None and not consol_trades.is_empty():
        frames.append(consol_trades.filter(pl.col("status").is_in(live)).select(
            "ticker", "direction", strategy=pl.lit("consolidação + ORB")))
    if paper_trades is not None and not paper_trades.is_empty():
        frames.append(paper_trades.filter(pl.col("status").is_in(live)).select(
            "ticker", direction=pl.lit("short"), strategy=pl.lit("short de gaps")))
    frames = [f for f in frames if not f.is_empty()]
    return pl.concat(frames) if frames else pl.DataFrame(schema={"ticker": pl.Utf8, "direction": pl.Utf8, "strategy": pl.Utf8})
