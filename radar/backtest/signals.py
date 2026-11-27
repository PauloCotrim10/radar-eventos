"""Histórico de sinais por estratégia, gerado com a MESMA lógica dos módulos do radar (detect/to_signals).

Cada função devolve um DataFrame de sinais: sid, ticker, strategy, sub_type, event_type, direction, strength,
confidence, public_time. Sem look-ahead: os módulos já usam só informação pública até public_time.
"""

from __future__ import annotations

import bisect
from datetime import date, timedelta

import polars as pl

from radar.core.signal import Signal

SIG_SCHEMA = {"sid": pl.Utf8, "ticker": pl.Utf8, "strategy": pl.Utf8, "sub_type": pl.Utf8, "event_type": pl.Utf8,
              "direction": pl.Utf8, "strength": pl.Float64, "confidence": pl.Float64,
              "public_time": pl.Datetime("us", "UTC"), "meta": pl.Utf8}


def to_df(signals: list[Signal]) -> pl.DataFrame:
    import json
    rows = [{"sid": s.signal_id, "ticker": s.ticker, "strategy": s.strategy, "sub_type": s.sub_type,
             "event_type": s.event_type, "direction": s.direction.value, "strength": s.strength,
             "confidence": s.confidence, "public_time": s.public_time,
             "meta": json.dumps({k: v for k, v in s.meta.items() if not isinstance(v, (list, dict))}, default=str)}
            for s in signals]
    if not rows:
        return pl.DataFrame(schema=SIG_SCHEMA)
    return pl.DataFrame(rows, schema=SIG_SCHEMA).unique("sid", keep="first", maintain_order=True)


class TrailingReturn:
    """Retorno de ~`days` dias antes de `on` (só fechos anteriores), rápido para muitos pedidos."""

    def __init__(self, px: pl.DataFrame) -> None:
        self.by: dict[str, tuple[list[date], list[float]]] = {}
        for (t,), g in px.select("ticker", "date", "close").group_by(["ticker"]):
            g = g.sort("date")
            self.by[t] = (g["date"].to_list(), g["close"].to_list())

    def __call__(self, ticker: str, on: date, days: int = 60) -> float | None:
        d = self.by.get(ticker)
        if not d:
            return None
        dates, closes = d
        hi = bisect.bisect_left(dates, on) - 1
        lo = bisect.bisect_left(dates, on - timedelta(days=days))
        if hi < 0 or lo > hi:
            return None
        return closes[hi] / closes[lo] - 1


def insiders(raw: pl.DataFrame, meta: dict, params: dict, trailing: TrailingReturn | None = None) -> pl.DataFrame:
    from radar.strategies.insiders import InsidersModule
    mod = InsidersModule(None, params, meta, price_lookup=trailing)
    return to_df(mod.run_on(raw))


def contracts(raw: pl.DataFrame, meta: dict, params: dict) -> pl.DataFrame:
    from radar.strategies.contracts import ContractsModule
    return to_df(ContractsModule(None, params, meta).run_on(raw))


def congress(raw: pl.DataFrame, meta: dict, params: dict) -> pl.DataFrame:
    from radar.strategies.congress import CongressModule
    return to_df(CongressModule(None, params, meta).run_on(raw))


def eightk(df8k: pl.DataFrame, meta: dict) -> pl.DataFrame:
    from radar.strategies.sec_realtime import EightKModule, eightk_events
    mod = EightKModule(None, {}, meta)
    return to_df(mod.to_signals(eightk_events(df8k, mod.cik_to_ticker)))


def sched_13dg(index_df: pl.DataFrame, meta: dict, params: dict) -> pl.DataFrame:
    from radar.sources.sec_edgar import pair_filings
    from radar.strategies.money_flow import MoneyFlowModule, sched_13dg_events
    mod = MoneyFlowModule({"sub_signals": {"sched_13d_13g": params}}, meta)
    paired = pair_filings(index_df, set(mod.cik_to_ticker))
    return to_df(mod.sched_signals(sched_13dg_events(paired, mod.cik_to_ticker)))


def accumulation(prices: pl.DataFrame, cap_bucket: dict[str, str | None], window: int = 20, min_score: float = 50,
                 volume_multiple: float = 2.0, min_adv: float = 2e6) -> pl.DataFrame:
    """Versão diária (rolante) de money_flow.accumulation_metrics/score/events, para todo o histórico.

    prices: ticker, date, high, low, close, volume, vwap. Liquidez point-in-time (adv20 antes do dia) em vez
    do universo atual.
    """
    from radar.strategies.money_flow import accumulation_score
    w = window
    p = prices.sort("ticker", "date").with_columns(
        ret=pl.col("close").pct_change().over("ticker"),
        avg_vol=pl.col("volume").rolling_mean(w).shift(1).over("ticker"),
        adv20=(pl.col("close") * pl.col("volume")).rolling_mean(w).shift(1).over("ticker"),
        rng=pl.col("high") - pl.col("low"),
    ).with_columns(
        vol_x=pl.col("volume") / pl.col("avg_vol"),
        mfv=pl.when(pl.col("rng") > 0).then(((pl.col("close") - pl.col("low")) - (pl.col("high") - pl.col("close")))
                                            / pl.col("rng")).otherwise(0.0) * pl.col("volume"),
        obv_step=pl.when(pl.col("ret") > 0).then(pl.col("volume")).when(pl.col("ret") < 0).then(-pl.col("volume"))
        .otherwise(0.0),
    ).with_columns(
        big_up=((pl.col("vol_x") >= 2) & (pl.col("ret") >= 0)).cast(pl.Int32).fill_null(0),
        big_dn=((pl.col("vol_x") >= 2) & (pl.col("ret") < 0)).cast(pl.Int32).fill_null(0),
    )
    # a janela do original tem w+1 linhas (inclui o dia anterior ao 1.º da janela); aproximamos com w+1
    n = w + 1
    p = p.with_columns(
        cmf=pl.col("mfv").rolling_sum(n).over("ticker") / pl.col("volume").rolling_sum(n).over("ticker"),
        obv_slope=pl.col("obv_step").rolling_sum(n).over("ticker") / pl.col("volume").rolling_sum(n).over("ticker"),
        acc_days=pl.col("big_up").rolling_sum(n).over("ticker"),
        dist_days=pl.col("big_dn").rolling_sum(n).over("ticker"),
        ret_window=pl.col("close") / pl.col("close").shift(w).over("ticker") - 1,
        close_vs_vwap=pl.col("close") / pl.col("vwap") - 1,
        ret_1d=pl.col("ret"),
    ).filter(pl.col("vol_x") >= volume_multiple)  # só dias candidatos (gatilho) — poupa memória
    p = accumulation_score(p.drop_nulls(["cmf", "obv_slope", "ret_window"]))
    ev = p.filter((pl.col("adv20") >= min_adv) & (pl.col("close") >= 2) & (pl.col("acc_score").abs() >= min_score)
                  & (((pl.col("acc_score") > 0) & (pl.col("ret_1d") >= 0)) | ((pl.col("acc_score") < 0) & (pl.col("ret_1d") < 0))))
    small = [t for t, c in cap_bucket.items() if c in ("micro", "small", "mid")]
    return ev.select(
        sid=pl.concat_str([pl.lit("acc:"), pl.col("ticker"), pl.lit(":"), pl.col("date").cast(pl.Utf8)]),
        ticker="ticker", strategy=pl.lit("money_flow"), sub_type=pl.lit("volume_accumulation"),
        event_type=pl.when(pl.col("acc_score") > 0).then(pl.lit("accumulation")).otherwise(pl.lit("distribution")),
        direction=pl.when(pl.col("acc_score") > 0).then(pl.lit("bull")).otherwise(pl.lit("bear")),
        strength=(pl.col("acc_score").abs() + pl.when(pl.col("ticker").is_in(small)).then(10.0).otherwise(0.0)).clip(0, 100),
        confidence=pl.lit(0.35),
        public_time=pl.col("date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC") + pl.duration(hours=21),
        meta=pl.format('{{"acc_score": {}, "vol_x": {}}}', pl.col("acc_score").round(1), pl.col("vol_x").round(2)),
    ).cast(SIG_SCHEMA)


def earnings_reaction(df8k: pl.DataFrame, px: pl.DataFrame, min_abn: float = 0.04, min_vol_x: float = 2.0,
                      benchmark: str = "SPY") -> pl.DataFrame:
    """PEAD por reação (sem estimativas): 8-K com Item 2.02 (resultados) + reação forte no 1.º dia.

    Sessão de reação = 1.ª sessão em que o 8-K já era público (mesma regra de entrada do motor). Reação =
    retorno do dia vs fecho anterior menos o SPY (abn) e volume em dólares / média dos 20 dias anteriores (vol_x).
    Sinal se |abn| ≥ min_abn e vol_x ≥ min_vol_x, na direção da reação. public_time = fecho do dia de reação
    (21:00 UTC), por isso a entrada é na sessão SEGUINTE: testa a deriva, não a própria reação (sem look-ahead).
    px: engine.prepare_prices().
    """
    from radar.backtest import engine
    if df8k.is_empty() or "items" not in df8k.columns:
        return pl.DataFrame(schema=SIG_SCHEMA)
    ev = (df8k.filter(pl.col("items").list.contains("2.02") & pl.col("ticker").is_not_null() & pl.col("updated").is_not_null())
          .select("ticker", "accession",
                  public_time=pl.col("updated").str.to_datetime(time_zone="UTC", strict=False))
          .drop_nulls("public_time").unique("accession"))
    if ev.is_empty():
        return pl.DataFrame(schema=SIG_SCHEMA)
    ev = engine.entry_min_date(ev)
    day = px.select("ticker", pl.col("date").alias("r_date"), "idx", "close", "volume", "adv20")
    ev = ev.sort("min_date").join_asof(day.sort("r_date"), left_on="min_date", right_on="r_date", by="ticker",
                                       strategy="forward", tolerance="7d", check_sortedness=False)
    ev = ev.filter(pl.col("close").is_not_null() & (pl.col("idx") >= 1) & (pl.col("adv20") > 0))
    prev = px.select("ticker", (pl.col("idx") + 1).alias("idx"), pl.col("close").alias("prev_close"))
    ev = ev.join(prev, on=["ticker", "idx"], how="inner")
    b = px.filter(pl.col("ticker") == benchmark).sort("date").select(
        pl.col("date").alias("r_date"), (pl.col("close") / pl.col("close").shift(1) - 1).alias("b_ret"))
    ev = ev.join(b, on="r_date", how="inner").with_columns(
        ret=pl.col("close") / pl.col("prev_close") - 1,
        vol_x=pl.col("close") * pl.col("volume") / pl.col("adv20"),
    ).with_columns(abn=pl.col("ret") - pl.col("b_ret"))
    ev = ev.filter((pl.col("abn").abs() >= min_abn) & (pl.col("vol_x") >= min_vol_x))
    up = pl.col("abn") > 0
    return ev.select(
        sid=pl.concat_str([pl.lit("pead:"), pl.col("accession")]), ticker="ticker", strategy=pl.lit("earnings_pead"),
        sub_type=pl.lit("reaction"),
        event_type=pl.when(up).then(pl.lit("earnings_surprise_up")).otherwise(pl.lit("earnings_surprise_down")),
        direction=pl.when(up).then(pl.lit("bull")).otherwise(pl.lit("bear")),
        strength=(40 + (pl.col("abn").abs() * 400).clip(0, 40)),
        confidence=pl.lit(0.4),
        public_time=pl.col("r_date").cast(pl.Datetime("us")).dt.replace_time_zone("UTC") + pl.duration(hours=21),
        meta=pl.format('{{"abn": {}, "abs_abn": {}, "vol_x": {}, "ret": {}}}', pl.col("abn").round(4),
                       pl.col("abn").abs().round(4), pl.col("vol_x").round(2), pl.col("ret").round(4)),
    ).cast(SIG_SCHEMA)


def f13f_signals(buys: pl.DataFrame, px: pl.DataFrame, top_weight: float = 1.5, min_consensus: int = 3,
                 ranking_kw: dict | None = None, benchmark: str = "SPY") -> pl.DataFrame:
    """Sinais históricos de 13F a partir de f13f_buys (compras com convicção), sem look-ahead.

    - Ranking de fundos point-in-time: recalculado no início de cada trimestre (as_of) com
      fund_alpha.fund_ranking, que só usa compras cujo horizonte de 90 dias já terminou em as_of.
    - f13f_top: compra com convicção de um fundo com peso ≥ top_weight no ranking mais recente com as_of ≤ filed.
    - f13f_consensus: ≥ min_consensus fundos com compra com convicção no mesmo ticker e trimestre reportado;
      sinal na data da entrega do N-ésimo fundo.
    - O 1.º trimestre de cada fundo no histórico é ignorado (o Quiver marca tudo como posição nova).
    public_time = data da entrega (só data → entrada na sessão seguinte).
    """
    from radar.strategies.fund_alpha import buy_alphas, fund_ranking
    if buys.is_empty():
        return pl.DataFrame(schema=SIG_SCHEMA)
    b = (buys.sort("filed").unique(["fund", "ticker", "period"], keep="first")
         .filter(pl.col("period") > pl.col("period").min().over("fund")))
    if b.is_empty():
        return pl.DataFrame(schema=SIG_SCHEMA)
    alphas = buy_alphas(buys, px.select("ticker", "date", "close"), benchmark, (60, 90))
    start, end = b["filed"].min(), b["filed"].max()
    quarters, q = [], date(start.year, 3 * ((start.month - 1) // 3) + 1, 1)
    while q <= end:
        quarters.append(q)
        q = date(q.year + (q.month + 2) // 12, (q.month + 2) % 12 + 1, 1)
    frames = []
    for q in quarters:
        rk = fund_ranking(alphas, q, **(ranking_kw or {})) if not alphas.is_empty() else pl.DataFrame()
        if not rk.is_empty():
            frames.append(rk.select("fund", "weight").with_columns(as_of=pl.lit(q)))
    out = []
    if frames:
        w = pl.concat(frames).sort("as_of")
        top = (b.sort("filed").join_asof(w.rename({"as_of": "w_as_of"}), left_on="filed", right_on="w_as_of",
                                         by="fund", strategy="backward", check_sortedness=False)
               .filter(pl.col("weight") >= top_weight))
        if not top.is_empty():
            out.append(top.select(
                sid=pl.concat_str([pl.lit("f13ftop:"), pl.col("fund"), pl.lit(":"), pl.col("ticker"), pl.lit(":"),
                                   pl.col("period").cast(pl.Utf8)]),
                ticker="ticker", strategy=pl.lit("money_flow"), sub_type=pl.lit("f13f_top"),
                event_type=pl.lit("top_fund_buy"), direction=pl.lit("bull"),
                strength=(40 + (pl.col("weight") - top_weight) / 0.5 * 20).clip(40, 80), confidence=pl.lit(0.35),
                public_time=pl.col("filed").cast(pl.Datetime("us")).dt.replace_time_zone("UTC"),
                meta=pl.format('{{"weight": {}, "new_position": {}, "value": {}}}', pl.col("weight").round(3),
                               pl.when(pl.col("new_position")).then(pl.lit("true")).otherwise(pl.lit("false")),
                               pl.col("value").round(0)),
            ))
    cons = (b.sort("filed").with_columns(k=pl.col("fund").cum_count().over("ticker", "period"))
            .filter(pl.col("k") == min_consensus))
    if not cons.is_empty():
        out.append(cons.select(
            sid=pl.concat_str([pl.lit("f13fcons:"), pl.col("ticker"), pl.lit(":"), pl.col("period").cast(pl.Utf8)]),
            ticker="ticker", strategy=pl.lit("money_flow"), sub_type=pl.lit("f13f_consensus"),
            event_type=pl.lit("funds_consensus_buy"), direction=pl.lit("bull"), strength=pl.lit(55.0),
            confidence=pl.lit(0.3), public_time=pl.col("filed").cast(pl.Datetime("us")).dt.replace_time_zone("UTC"),
            meta=pl.format('{{"n_funds": {}}}', pl.col("k")),
        ))
    return pl.concat([o.cast(SIG_SCHEMA) for o in out]) if out else pl.DataFrame(schema=SIG_SCHEMA)
