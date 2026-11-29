"""Primeiros plugins técnicos (Fase B do handoff) — determinísticos, versionados, parâmetros fixados ANTES do teste.

Cada plugin recebe o DataFrame de features (radar/technical/features.py) e devolve sinais no formato SIGNAL_COLS:
o sinal nasce no FECHO de `date`; a entrada é na ABERTURA da sessão seguinte (backtest e execução iguais).

Regras de saída comuns, avaliadas no fecho de cada dia (saída na abertura seguinte), mais o stop intradiário:
- stop: preço de invalidação (obrigatório: a política dimensiona pelo risco até ao stop);
- target: venda a esse preço se a máxima o tocar (opcional);
- exit_below / exit_above: nome de uma coluna de features (ex.: "sma20"); sai se o fecho cruzar;
- max_hold: sessões máximas.

Só posições longas (política: short_selling_enabled=false). Parâmetros pré-registados em PARAMS — mudar um valor
é uma nova versão (e uma nova tentativa no registo de experiências).
"""

from __future__ import annotations

import polars as pl

SIGNAL_COLS = ["ticker", "date", "strategy_id", "version", "family", "score", "stop", "target", "exit_below",
               "exit_above", "max_hold"]

PARAMS: dict[str, dict] = {
    "TA007_HIGH_20D": {"trend": "sma50", "stop_atr": 2.0, "exit_below": "sma20", "max_hold": 40},
    "TA012_VCP": {"contract_1": 0.6, "contract_2": 0.6, "vol_ratio": 0.9, "stop_atr": 1.5, "exit_below": "sma50",
                  "max_hold": 60},
    "TA027_EMA21_BOUNCE": {"touch": 0.005, "stop_atr": 0.5, "exit_below": "sma50", "target_r": 2.0, "max_hold": 20,
                           "cooldown": 5},
    "TA029_10W_MA_BOUNCE": {"touch": 0.01, "stop_atr": 0.5, "max_hold": 130},
    "TA046_RSI2_REVERSAL": {"rsi_max": 10.0, "stop_atr": 3.0, "exit_above": "sma5", "max_hold": 10},
    "TA065_WYCKOFF_SPRING": {"range_max": 0.25, "stop_atr": 0.25, "max_hold": 20},
    "TA082_FIB_618_BOUNCE": {"min_impulse": 0.15, "zone": 0.05, "max_age": 40, "stop_fib": 0.786, "max_hold": 30},
    "TA086_CROSS_SECTIONAL_MOMENTUM": {"top": 10, "stop_atr": 3.0, "max_hold": 23},
}
VERSION = {k: "0.1.0" for k in PARAMS}
FAMILY = {"TA007_HIGH_20D": "MomentumBreakout", "TA012_VCP": "MomentumBreakout", "TA027_EMA21_BOUNCE": "TrendPullback",
          "TA029_10W_MA_BOUNCE": "TrendPullback", "TA046_RSI2_REVERSAL": "MeanReversion",
          "TA065_WYCKOFF_SPRING": "StructurePriceAction", "TA082_FIB_618_BOUNCE": "ElliottFibonacci",
          "TA086_CROSS_SECTIONAL_MOMENTUM": "QuantFactors"}
RESEARCH_ONLY = {"TA082_FIB_618_BOUNCE"}   # Elliott/Fibonacci: só investigação até definição robusta (handoff)


def _out(df: pl.DataFrame, sid: str, score: pl.Expr, stop: pl.Expr, target: pl.Expr | None = None,
         exit_below: str | None = None, exit_above: str | None = None, max_hold: int = 20) -> pl.DataFrame:
    return df.select(
        "ticker", "date", strategy_id=pl.lit(sid), version=pl.lit(VERSION[sid]), family=pl.lit(FAMILY[sid]),
        score=score.cast(pl.Float64), stop=stop.cast(pl.Float64),
        target=(target if target is not None else pl.lit(None)).cast(pl.Float64),
        exit_below=pl.lit(exit_below, pl.Utf8), exit_above=pl.lit(exit_above, pl.Utf8),
        max_hold=pl.lit(max_hold, pl.Int32),
    ).filter(pl.col("stop").is_finite() & (pl.col("stop") > 0))   # sem stop válido não há sinal


def uptrend() -> pl.Expr:
    return (pl.col("close") > pl.col("sma50")) & (pl.col("sma50") > pl.col("sma200"))


def ta007_high_20d(f: pl.DataFrame, p=PARAMS["TA007_HIGH_20D"]) -> pl.DataFrame:
    s = f.filter((pl.col("close") > pl.col("prior_high20")) & (pl.col("close") > pl.col(p["trend"])))
    return _out(s, "TA007_HIGH_20D", pl.col("rvol"), pl.col("close") - p["stop_atr"] * pl.col("atr14"),
                exit_below=p["exit_below"], max_hold=p["max_hold"])


def ta012_vcp(f: pl.DataFrame, p=PARAMS["TA012_VCP"]) -> pl.DataFrame:
    """Proxy operacional de VCP: 3 janelas sucessivas (30→20→10 barras) com amplitude a contrair, volume recente
    abaixo da média, tendência de alta, e fecho acima da máxima das 20 barras anteriores (pivô)."""
    s = f.filter(uptrend() & (pl.col("range30") < p["contract_1"] * pl.col("range60"))
                 & (pl.col("range10") < p["contract_2"] * pl.col("range30"))
                 & (pl.col("vol20") < p["vol_ratio"] * pl.col("vol50"))
                 & (pl.col("close") > pl.col("prior_high20")))
    return _out(s, "TA012_VCP", pl.col("rvol"), pl.col("close") - p["stop_atr"] * pl.col("atr14"),
                exit_below=p["exit_below"], max_hold=p["max_hold"])


def ta027_ema21_bounce(f: pl.DataFrame, p=PARAMS["TA027_EMA21_BOUNCE"]) -> pl.DataFrame:
    hit = (uptrend() & (pl.col("ema21") > pl.col("ema21_prev")) & (pl.col("low") <= pl.col("ema21") * (1 + p["touch"]))
           & (pl.col("close") > pl.col("ema21")) & (pl.col("close") > pl.col("open")))
    f = f.with_columns(_hit=hit.fill_null(False))
    # cooldown: não repetir se houve sinal nas N sessões anteriores
    f = f.with_columns(_recent=pl.col("_hit").cast(pl.Int32).shift(1).rolling_sum(p["cooldown"], min_samples=1)
                       .over("ticker", order_by="date").fill_null(0))
    s = f.filter(pl.col("_hit") & (pl.col("_recent") == 0))
    stop = pl.col("low") - p["stop_atr"] * pl.col("atr14")
    return _out(s, "TA027_EMA21_BOUNCE", -(pl.col("close") / pl.col("ema21") - 1), stop,
                target=pl.col("close") + p["target_r"] * (pl.col("close") - stop),
                exit_below=p["exit_below"], max_hold=p["max_hold"])


def ta029_10w_ma_bounce(f: pl.DataFrame, weekly: pl.DataFrame, p=PARAMS["TA029_10W_MA_BOUNCE"]) -> pl.DataFrame:
    """Semana completa: mínima testa a SMA de 10 semanas e o fecho semanal recupera acima; SMA10 a subir e acima
    da SMA40. O sinal nasce no fecho do último dia da semana (week_end)."""
    w = weekly.filter((pl.col("low") <= pl.col("sma10w") * (1 + p["touch"])) & (pl.col("close") > pl.col("sma10w"))
                      & (pl.col("sma10w") > pl.col("sma10w_prev")) & (pl.col("sma10w") > pl.col("sma40w")))
    s = w.select("ticker", pl.col("week_end").alias("date"), wlow=pl.col("low"), sma10w=pl.col("sma10w")).join(
        f.select("ticker", "date", "atr14", "close"), on=["ticker", "date"])
    return _out(s, "TA029_10W_MA_BOUNCE", -(pl.col("close") / pl.col("sma10w") - 1),
                pl.col("wlow") - p["stop_atr"] * pl.col("atr14"), exit_below="sma50", max_hold=p["max_hold"])


def ta046_rsi2(f: pl.DataFrame, p=PARAMS["TA046_RSI2_REVERSAL"]) -> pl.DataFrame:
    s = f.filter((pl.col("close") > pl.col("sma200")) & (pl.col("rsi2") < p["rsi_max"]))
    return _out(s, "TA046_RSI2_REVERSAL", -pl.col("rsi2"), pl.col("close") - p["stop_atr"] * pl.col("atr14"),
                exit_above=p["exit_above"], max_hold=p["max_hold"])


def ta065_wyckoff_spring(f: pl.DataFrame, p=PARAMS["TA065_WYCKOFF_SPRING"]) -> pl.DataFrame:
    """Barra t-1 varre o suporte da faixa (mínimo das 40 barras anteriores a ela) e fecha dentro da faixa; a barra t
    confirma (fecho acima da máxima da barra de spring). Faixa estreita: (máx-mín)/mín ≤ range_max."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = f.with_columns(
        sp_low=by(pl.col("low").shift(1)), sp_high=by(pl.col("high").shift(1)), sp_close=by(pl.col("close").shift(1)),
        sup=by(pl.col("prior_low40").shift(1)), res=by(pl.col("prior_high40").shift(1)),
    )
    s = f.filter((pl.col("sp_low") < pl.col("sup")) & (pl.col("sp_close") > pl.col("sup"))
                 & ((pl.col("res") - pl.col("sup")) / pl.col("sup") <= p["range_max"])
                 & (pl.col("close") > pl.col("sp_high")))
    return _out(s, "TA065_WYCKOFF_SPRING", pl.col("rvol"), pl.col("sp_low") - p["stop_atr"] * pl.col("atr14"),
                target=pl.col("res"), max_hold=p["max_hold"])


def ta082_fib_618(f: pl.DataFrame, p=PARAMS["TA082_FIB_618_BOUNCE"]) -> pl.DataFrame:
    """Impulso confirmado: último pivô baixo L antes do último pivô alto H (ambos causais, k=5), subida ≥ min_impulse.
    Sinal quando a mínima entra na zona 61,8% ± zone, o fecho fica acima dela e a vela é de alta; sem quebrar L."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = f.with_columns(H=by(pl.col("piv_high").forward_fill()), Hd=by(pl.col("piv_high_date").forward_fill()),
                       L=by(pl.col("piv_low").forward_fill()), Ld=by(pl.col("piv_low_date").forward_fill()))
    f = f.with_columns(fib=pl.col("H") - 0.618 * (pl.col("H") - pl.col("L")),
                       age=(pl.col("date") - pl.col("Hd")).dt.total_days())
    zone = p["zone"] * (pl.col("H") - pl.col("L"))
    s = f.filter((pl.col("Ld") < pl.col("Hd")) & (pl.col("H") / pl.col("L") - 1 >= p["min_impulse"])
                 & (pl.col("age") <= p["max_age"] * 1.5) & (pl.col("low") <= pl.col("fib") + zone)
                 & (pl.col("low") >= pl.col("fib") - zone) & (pl.col("close") > pl.col("fib"))
                 & (pl.col("close") > pl.col("open")) & (pl.col("low") > pl.col("L")))
    stop = pl.col("H") - p["stop_fib"] * (pl.col("H") - pl.col("L"))
    return _out(s, "TA082_FIB_618_BOUNCE", pl.col("H") / pl.col("L") - 1, stop, target=pl.col("H"),
                max_hold=p["max_hold"])


def ta086_xs_momentum(f: pl.DataFrame, p=PARAMS["TA086_CROSS_SECTIONAL_MOMENTUM"]) -> pl.DataFrame:
    """Último dia útil de cada mês: membros do universo nessa data ordenados pelo retorno 12-1 meses; os `top`
    primeiros entram (a política limita a 10 posições). Mantém até ao rebalanceamento seguinte (max_hold ~1 mês)."""
    f = f.filter(pl.col("in_universe") & pl.col("mom_12_1").is_not_null())
    eom = f.group_by(pl.col("date").dt.truncate("1mo").alias("m")).agg(pl.col("date").max().alias("date"))
    s = f.join(eom.select("date"), on="date").with_columns(
        rk=pl.col("mom_12_1").rank("ordinal", descending=True).over("date")).filter(pl.col("rk") <= p["top"])
    return _out(s, "TA086_CROSS_SECTIONAL_MOMENTUM", pl.col("mom_12_1"),
                pl.col("close") - p["stop_atr"] * pl.col("atr14"), max_hold=p["max_hold"])


def regime(spy: pl.DataFrame) -> pl.DataFrame:
    """TA099 — regime de mercado (desfasado 1 dia: usa o fecho de ontem) a partir do SPY:
    tendência = fecho > SMA200; volatilidade = vol. realizada 20d acima da mediana de 252d."""
    s = spy.sort("date").with_columns(r=pl.col("close").pct_change())
    s = s.with_columns(sma200=pl.col("close").rolling_mean(200), rv=pl.col("r").rolling_std(20))
    s = s.with_columns(rv_med=pl.col("rv").rolling_median(252))
    s = s.with_columns(bull=(pl.col("close") > pl.col("sma200")).shift(1),
                       high_vol=(pl.col("rv") > pl.col("rv_med")).shift(1))
    return s.select("date", "bull", "high_vol")


# Mapa pré-registado (não otimizado): famílias permitidas por regime
REGIME_FAMILIES = {
    (True, False): {"MomentumBreakout", "TrendPullback", "QuantFactors", "StructurePriceAction", "ElliottFibonacci",
                    "MeanReversion"},
    (True, True): {"MeanReversion", "TrendPullback", "StructurePriceAction", "QuantFactors"},
    (False, False): {"MeanReversion"},
    (False, True): set(),          # baixa + volatilidade alta → só caixa
}


def ta099_regime_filter(signals: pl.DataFrame, reg: pl.DataFrame) -> pl.DataFrame:
    s = signals.join(reg, on="date", how="left")
    allowed = [(b, h, fam) for (b, h), fams in REGIME_FAMILIES.items() for fam in fams]
    ok = pl.DataFrame(allowed, schema={"bull": pl.Boolean, "high_vol": pl.Boolean, "family": pl.Utf8}, orient="row")
    return s.join(ok, on=["bull", "high_vol", "family"], how="semi").select(signals.columns)


DAILY = {"TA007_HIGH_20D": ta007_high_20d, "TA012_VCP": ta012_vcp, "TA027_EMA21_BOUNCE": ta027_ema21_bounce,
         "TA046_RSI2_REVERSAL": ta046_rsi2, "TA065_WYCKOFF_SPRING": ta065_wyckoff_spring,
         "TA082_FIB_618_BOUNCE": ta082_fib_618, "TA086_CROSS_SECTIONAL_MOMENTUM": ta086_xs_momentum}


def generate(f: pl.DataFrame, weekly: pl.DataFrame, only: list[str] | None = None) -> pl.DataFrame:
    """Todos os sinais dos plugins diários + semanal, só em dias em que o ticker é membro do universo."""
    frames = []
    for sid, fn in DAILY.items():
        if only and sid not in only:
            continue
        frames.append(fn(f))
    if not only or "TA029_10W_MA_BOUNCE" in only:
        frames.append(ta029_10w_ma_bounce(f, weekly))
    s = pl.concat(frames, how="vertical_relaxed")
    uni = f.filter(pl.col("in_universe")).select("ticker", "date")
    return s.join(uni, on=["ticker", "date"], how="semi").sort("date", "strategy_id", "ticker")
