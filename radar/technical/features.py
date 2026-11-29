"""Indicadores técnicos vetorizados (polars), por ticker e por ordem de data.

Regras de causalidade:
- Tudo o que tem nome `prior_*` usa só barras ANTERIORES à barra atual (shift(1) antes da janela).
- Os outros indicadores usam a barra atual completa → só podem gerar sinais no FECHO dessa barra; a execução é
  sempre na abertura da barra seguinte (radar/technical/backtest.py).
- Médias semanais só com semanas completas (`weekly_bars`).

Preços: ajustados a desdobramentos (Massive); dividendos não ajustados (os indicadores de preço não precisam).
"""

from __future__ import annotations

from datetime import date

import polars as pl

FEATURE_VERSION = "features-v1"


def _by(e: pl.Expr) -> pl.Expr:
    return e.over("ticker", order_by="date")


def ema(col: str, n: int) -> pl.Expr:
    return _by(pl.col(col).ewm_mean(span=n, adjust=False, min_samples=n))


def wilder(e: pl.Expr, n: int) -> pl.Expr:
    return e.ewm_mean(alpha=1 / n, adjust=False, min_samples=n)


def add_features(df: pl.DataFrame) -> pl.DataFrame:
    """df: ticker, date, open, high, low, close, volume (ordenado ou não)."""
    df = df.sort("ticker", "date")
    prev_close = _by(pl.col("close").shift(1))
    tr = pl.max_horizontal(pl.col("high") - pl.col("low"), (pl.col("high") - prev_close).abs(),
                           (pl.col("low") - prev_close).abs())
    df = df.with_columns(
        prev_close=prev_close, tr=tr,
        sma5=_by(pl.col("close").rolling_mean(5)), sma20=_by(pl.col("close").rolling_mean(20)),
        sma50=_by(pl.col("close").rolling_mean(50)), sma200=_by(pl.col("close").rolling_mean(200)),
        ema21=ema("close", 21),
        vol20=_by(pl.col("volume").rolling_mean(20)), vol50=_by(pl.col("volume").rolling_mean(50)),
        prior_high20=_by(pl.col("high").shift(1).rolling_max(20)),
        prior_low10=_by(pl.col("low").shift(1).rolling_min(10)),
        prior_low40=_by(pl.col("low").shift(1).rolling_min(40)),
        prior_high40=_by(pl.col("high").shift(1).rolling_max(40)),
        ret_1=_by(pl.col("close") / pl.col("close").shift(1) - 1),
        mom_12_1=_by(pl.col("close").shift(21) / pl.col("close").shift(252) - 1),
    )
    d = pl.col("close") - pl.col("prev_close")
    up, dn = pl.when(d > 0).then(d).otherwise(0.0), pl.when(d < 0).then(-d).otherwise(0.0)
    df = df.with_columns(
        atr14=_by(wilder(pl.col("tr"), 14)),
        _up2=_by(wilder(up, 2)), _dn2=_by(wilder(dn, 2)),
        ema21_prev=_by(pl.col("ema21").shift(5)),
        range10=_by(pl.col("high").rolling_max(10) - pl.col("low").rolling_min(10)),
        range30=_by(pl.col("high").shift(10).rolling_max(20) - pl.col("low").shift(10).rolling_min(20)),
        range60=_by(pl.col("high").shift(30).rolling_max(30) - pl.col("low").shift(30).rolling_min(30)),
        rvol=pl.col("volume") / _by(pl.col("volume").shift(1).rolling_mean(20)),
    )
    df = df.with_columns(
        rsi2=pl.when(pl.col("_dn2") == 0).then(100.0).otherwise(100 - 100 / (1 + pl.col("_up2") / pl.col("_dn2"))),
    ).drop("_up2", "_dn2")
    return df


def weekly_bars(daily: pl.DataFrame, trading_days: list[date]) -> pl.DataFrame:
    """Barras semanais (semana ISO) só para semanas COMPLETAS, com `week_end` = último dia útil da semana.

    Uma semana conta como completa quando o seu último dia de negociação (pelo calendário) já tem barra; a semana
    corrente, ainda a decorrer, fica de fora — nenhum indicador semanal vê uma semana por acabar.
    """
    cal = pl.DataFrame({"date": trading_days}).with_columns(wk=pl.col("date").dt.truncate("1w"))
    last = cal.group_by("wk").agg(week_end=pl.col("date").max())
    d = daily.with_columns(wk=pl.col("date").dt.truncate("1w")).join(last, on="wk")
    w = (d.sort("ticker", "date").group_by("ticker", "wk", "week_end", maintain_order=True)
         .agg(pl.col("open").first(), pl.col("high").max(), pl.col("low").min(), pl.col("close").last(),
              pl.col("volume").sum(), last_bar=pl.col("date").max()))
    w = w.filter(pl.col("last_bar") == pl.col("week_end")).drop("last_bar", "wk").sort("ticker", "week_end")
    return w.with_columns(
        sma10w=pl.col("close").rolling_mean(10).over("ticker", order_by="week_end"),
        sma40w=pl.col("close").rolling_mean(40).over("ticker", order_by="week_end"),
        sma10w_prev=pl.col("close").rolling_mean(10).shift(2).over("ticker", order_by="week_end"),
    )


def pivots(df: pl.DataFrame, k: int = 5) -> pl.DataFrame:
    """Pivôs causais: o mínimo/máximo da barra t-k é pivô se for o extremo de [t-2k, t]; só se sabe em t.
    Colunas: piv_low / piv_high (preço do pivô, conhecido na barra t) e piv_low_date / piv_high_date."""
    w = 2 * k + 1
    lo_k, hi_k = _by(pl.col("low").shift(k)), _by(pl.col("high").shift(k))
    return df.with_columns(
        piv_low=pl.when(lo_k == _by(pl.col("low").rolling_min(w))).then(lo_k),
        piv_high=pl.when(hi_k == _by(pl.col("high").rolling_max(w))).then(hi_k),
        piv_low_date=pl.when(lo_k == _by(pl.col("low").rolling_min(w))).then(_by(pl.col("date").shift(k))),
        piv_high_date=pl.when(hi_k == _by(pl.col("high").rolling_max(w))).then(_by(pl.col("date").shift(k))),
    )
