"""Motor do event study.

Para cada sinal (ticker, direção, public_time):
- entrada no FECHO da 1.ª sessão de NY em que o sinal já era público: se public_time é depois das 15:30 de NY
  (ou só tem data, 00:00 UTC), entra na sessão seguinte;
- universo point-in-time: volume médio 20 sessões antes da entrada ≥ $2M e preço ≥ $2 (sem look-ahead);
- saída no fecho da sessão entrada + h (h = 1, 5, 20, 60). Ações deslistadas antes de h saem no último preço
  (sem survivorship bias); sinais cujo horizonte ainda não acabou ficam sem retorno;
- filtros de preço com o preço REAL do dia (desfaz splits posteriores): ≥ $2; vendas a descoberto só ≥ $5;
- retorno com sinal (bull = comprado, bear = vendido), menos custos de ida e volta pela liquidez no momento
  da entrada (L/M/S: 10/20/40 pb) e, nas vendas, empréstimo de ações (1%/3%/10% ao ano × h/252);
- retorno anormal vs SPY e vs IWM no mesmo período, e "hedge" (vs SPY se L, vs IWM se M/S).
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta

import polars as pl

HORIZONS = (1, 5, 20, 60)
BENCHMARKS = ("SPY", "IWM")
NY = "America/New_York"


# =============================================================================== preparação
def unadjusted_factor(prices: pl.DataFrame, splits: pl.DataFrame) -> pl.DataFrame:
    """Fator para passar o preço ajustado a preço REAL desse dia: Π (split_to/split_from) dos splits posteriores.

    Ex.: reverse split 1:10 (from 10, to 1) depois do dia d → preço real em d = ajustado × 0,1.
    """
    if splits is None or splits.is_empty():
        return prices.with_columns(raw_factor=pl.lit(1.0))
    s = (splits.with_columns(r=pl.col("split_to") / pl.col("split_from"),
                             key=pl.col("execution_date") - pl.duration(days=1))  # split em vigor no próprio dia
         .sort("ticker", "execution_date", descending=[False, True])
         .with_columns(cum=pl.col("r").cum_prod().over("ticker"))  # produto deste split e de todos os seguintes
         .select("ticker", "key", "cum").sort("key"))
    out = prices.sort("date").join_asof(s, left_on="date", right_on="key", by="ticker", strategy="forward",
                                        check_sortedness=False)
    return out.with_columns(raw_factor=pl.col("cum").fill_null(1.0)).drop("key", "cum")


def prepare_prices(prices: pl.DataFrame, splits: pl.DataFrame | None = None) -> pl.DataFrame:
    """ticker, date, close, volume → + idx (nº da sessão do ticker), adv20 (antes do dia), last_idx/last_date,
    raw_close (preço real do dia, desfazendo os splits posteriores — para filtros de preço sem look-ahead)."""
    p = prices.select("ticker", pl.col("date").cast(pl.Date), pl.col("close").cast(pl.Float64),
                      pl.col("volume").cast(pl.Float64)).drop_nulls(["close"]).filter(pl.col("close") > 0)
    p = unadjusted_factor(p, splits).with_columns(raw_close=pl.col("close") * pl.col("raw_factor")).drop("raw_factor")
    p = p.sort("ticker", "date").with_columns(
        idx=pl.int_range(pl.len()).over("ticker"),
        adv20=(pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=10).shift(1).over("ticker"),
    )
    return p.with_columns(last_idx=pl.col("idx").max().over("ticker"), last_date=pl.col("date").max().over("ticker"),
                          last_close=pl.col("close").last().over("ticker"))


def entry_min_date(signals: pl.DataFrame, cutoff_hour: float = 15.5) -> pl.DataFrame:
    """Primeira data de sessão possível para a entrada (ver docstring do módulo)."""
    pt = pl.col("public_time")
    ny = pt.dt.convert_time_zone(NY)
    date_only = (pt.dt.hour() == 0) & (pt.dt.minute() == 0) & (pt.dt.second() == 0)
    late = (ny.dt.hour() + ny.dt.minute() / 60) >= cutoff_hour
    return signals.with_columns(
        min_date=pl.when(date_only).then(pt.dt.date() + pl.duration(days=1))
        .when(late).then(ny.dt.date() + pl.duration(days=1)).otherwise(ny.dt.date()))


# =============================================================================== retornos
def event_returns(signals: pl.DataFrame, px: pl.DataFrame, cap_bucket: dict[str, str | None] | None = None,
                  horizons: tuple[int, ...] = HORIZONS, min_adv: float = 2e6, min_price: float = 2.0,
                  benchmarks: tuple[str, ...] = BENCHMARKS, min_short_price: float = 5.0) -> pl.DataFrame:
    """signals: ticker, direction ('bull'/'bear'), public_time (UTC) + colunas livres. px: prepare_prices()."""
    if signals.is_empty():
        return pl.DataFrame()
    cap_bucket = cap_bucket or {}
    data_end = px["date"].max()
    s = entry_min_date(signals.filter(pl.col("direction").is_in(["bull", "bear"])))
    raw = pl.col("raw_close") if "raw_close" in px.columns else pl.col("close")
    entry = px.select("ticker", pl.col("date").alias("entry_date"), pl.col("idx").alias("entry_idx"),
                      pl.col("close").alias("entry_close"), raw.alias("entry_raw"), "adv20", "last_idx", "last_date",
                      "last_close")
    s = s.sort("min_date").join_asof(entry.sort("entry_date"), left_on="min_date", right_on="entry_date", by="ticker",
                                     strategy="forward", tolerance="7d", check_sortedness=False)
    # filtros com o preço REAL do dia (o ajustado a reverse splits faz passar ações de cêntimos)
    s = s.filter(pl.col("entry_close").is_not_null() & (pl.col("adv20") >= min_adv) & (pl.col("entry_raw") >= min_price)
                 & ((pl.col("direction") == "bull") | (pl.col("entry_raw") >= min_short_price)))
    s = s.with_columns(
        sign=pl.when(pl.col("direction") == "bull").then(1.0).otherwise(-1.0),
        cap=pl.col("ticker").replace_strict(cap_bucket, default=None, return_dtype=pl.Utf8),
        liq=liquidity_bucket(pl.col("adv20")),
    ).with_columns(cost=pl.col("liq").replace_strict(LIQ_COST_BPS, return_dtype=pl.Float64) / 1e4)
    delisted = pl.col("last_date") < (data_end - timedelta(days=7))
    ex = px.select("ticker", "idx", pl.col("date").alias("x_date"), pl.col("close").alias("x_close"))
    bench = {b: px.filter(pl.col("ticker") == b).select("date", "close").sort("date") for b in benchmarks}
    for h in horizons:
        s = s.with_columns(_tgt=pl.col("entry_idx") + h).join(ex, left_on=["ticker", "_tgt"], right_on=["ticker", "idx"],
                                                               how="left")
        use_last = pl.col("x_close").is_null() & delisted & (pl.col("last_idx") > pl.col("entry_idx"))
        s = s.with_columns(
            pl.when(use_last).then(pl.col("last_date")).otherwise(pl.col("x_date")).alias(f"exit_date_{h}"),
            pl.when(use_last).then(pl.col("last_close")).otherwise(pl.col("x_close")).alias("_xc"),
        ).with_columns(((pl.col("_xc") / pl.col("entry_close") - 1).clip(-0.95, 5.0)).alias(f"ret_{h}"))
        # custos: ida e volta + empréstimo de ações nas vendas a descoberto (anual, pela liquidez) × h/252
        borrow = pl.when(pl.col("sign") < 0).then(
            pl.col("liq").replace_strict(BORROW_ANNUAL, return_dtype=pl.Float64) * h / 252).otherwise(0.0)
        s = s.with_columns((pl.col("cost") + borrow).alias("_cost_h"))
        s = s.with_columns((pl.col("sign") * pl.col(f"ret_{h}") - pl.col("_cost_h")).alias(f"net_{h}"))
        for b, bdf in bench.items():
            if bdf.is_empty():
                continue
            s = s.sort("entry_date").join_asof(bdf.rename({"date": "_bd0", "close": "_b0"}), left_on="entry_date",
                                               right_on="_bd0", strategy="backward")
            s = (s.with_columns(_xk=pl.col(f"exit_date_{h}").fill_null(pl.col("entry_date"))).sort("_xk")
                 .join_asof(bdf.rename({"date": "_bd1", "close": "_b1"}), left_on="_xk", right_on="_bd1",
                            strategy="backward"))
            s = s.with_columns(
                (pl.col("sign") * (pl.col(f"ret_{h}") - (pl.col("_b1") / pl.col("_b0") - 1)) - pl.col("_cost_h"))
                .alias(f"abn_{b.lower()}_{h}")).drop("_bd0", "_b0", "_bd1", "_b1", "_xk")
        if f"abn_spy_{h}" in s.columns and f"abn_iwm_{h}" in s.columns:
            # posição coberta negociável: vs SPY nas mais líquidas (L), vs IWM nas restantes
            s = s.with_columns(pl.when(pl.col("liq") == "L").then(pl.col(f"abn_spy_{h}"))
                               .otherwise(pl.col(f"abn_iwm_{h}")).alias(f"abn_hedge_{h}"))
        s = s.drop("_tgt", "x_date", "x_close", "_xc", "_cost_h")
    return s.sort("entry_date")


LIQ_COST_BPS = {"L": 10.0, "M": 20.0, "S": 40.0}  # ida e volta, pela liquidez no momento da entrada
BORROW_ANNUAL = {"L": 0.01, "M": 0.03, "S": 0.10}  # custo de empréstimo anual nas vendas a descoberto (estimativa)


def liquidity_bucket(adv: pl.Expr) -> pl.Expr:
    """Classe de dimensão point-in-time pelo volume médio em dólares (20 sessões antes da entrada).

    L ≥ $50M/dia (≈ large caps), M $10–50M (≈ mid), S $2–10M (≈ small). Ao contrário do market cap atual, não
    exclui as empresas que entretanto faliram ou foram deslistadas (sem look-ahead).
    """
    return pl.when(adv >= 50e6).then(pl.lit("L")).when(adv >= 10e6).then(pl.lit("M")).otherwise(pl.lit("S"))


# =============================================================================== métricas
def summarize(ev: pl.DataFrame, by: list[str], h: int = 20, col: str = "abn_spy") -> pl.DataFrame:
    c = f"{col}_{h}"
    if ev.is_empty() or c not in ev.columns:
        return pl.DataFrame()
    d = ev.filter(pl.col(c).is_not_null())
    g = d.group_by(by).agg(
        n=pl.len(), mean=pl.col(c).mean(), median=pl.col(c).median(), std=pl.col(c).std(),
        hit=(pl.col(c) > 0).mean(),
        **({f"mean_iwm": pl.col(f"abn_iwm_{h}").mean()} if f"abn_iwm_{h}" in d.columns else {}),
        mean_net=pl.col(f"net_{h}").mean(),
    )
    return g.with_columns(
        t=pl.col("mean") / pl.col("std") * pl.col("n").cast(pl.Float64).sqrt(),
        sharpe=pl.col("mean") / pl.col("std") * math.sqrt(252 / h),
    ).sort(by)


def cohort_curve(ev: pl.DataFrame, h: int = 20, col: str = "abn_spy") -> dict:
    """Carteira simplificada: cada mês um cabaz equiponderado dos sinais desse mês, com o retorno a h dias.

    Devolve max drawdown, Sharpe mensal anualizado e nº de meses. Aproximação adequada para h ≈ 20 sessões.
    """
    c = f"{col}_{h}"
    d = ev.filter(pl.col(c).is_not_null())
    if d.is_empty():
        return {"max_dd": None, "sharpe_m": None, "months": 0}
    m = (d.group_by(pl.col("entry_date").dt.truncate("1mo").alias("m")).agg(r=pl.col(c).mean()).sort("m")
         .with_columns(eq=(1 + pl.col("r")).cum_prod()).with_columns(dd=1 - pl.col("eq") / pl.col("eq").cum_max()))
    r = m["r"]
    sd = r.std()
    sh = float(r.mean() / sd * math.sqrt(12)) if m.height > 2 and sd else None
    return {"max_dd": float(m["dd"].max()), "sharpe_m": sh, "months": m.height, "total": float(m["eq"][-1] - 1)}


# =============================================================================== sinais aleatórios
def random_like(ev: pl.DataFrame, px: pl.DataFrame, seed: int = 7, min_adv: float = 2e6,
                min_price: float = 2.0, exclude: tuple[str, ...] = BENCHMARKS, allowed: set[str] | None = None,
                match: dict[str, str | None] | str | None = None) -> pl.DataFrame:
    """Para cada sinal, um ticker aleatório do universo líquido NA MESMA data de entrada e com a mesma direção.

    `allowed`: só estes tickers (ex.: ações comuns — sem ETFs alavancados/inversos, que decaem e enviesam a base).
    `match`: "liq" → mesma classe de liquidez point-in-time (L/M/S, coluna `liq` do sinal); ou um dict
    ticker → classe de market cap. Controla a deriva por dimensão (small caps vs SPY).
    Mantém as restantes colunas do sinal (ex.: `sid`, para comparar trade a trade).
    """
    if ev.is_empty():
        return pl.DataFrame()
    price = pl.col("raw_close") if "raw_close" in px.columns else pl.col("close")
    elig = px.filter((pl.col("adv20") >= min_adv) & (price >= min_price) & ~pl.col("ticker").is_in(list(exclude)))
    if allowed is not None:
        elig = elig.filter(pl.col("ticker").is_in(list(allowed)))
    if match == "liq":
        elig = elig.with_columns(_b=liquidity_bucket(pl.col("adv20")))
        sig_bucket = lambda r: r.get("liq")  # noqa: E731
    elif isinstance(match, dict):
        elig = elig.with_columns(_b=pl.col("ticker").replace_strict(match, default="?", return_dtype=pl.Utf8).fill_null("?"))
        sig_bucket = lambda r: match.get(r.get("ticker")) or "?"  # noqa: E731
    else:
        elig = elig.with_columns(_b=pl.lit("*"))
        sig_bucket = lambda r: "*"  # noqa: E731
    elig = elig.group_by("date", "_b").agg(pl.col("ticker"))
    pool = {(d, b): ts for d, b, ts in elig.select("date", "_b", "ticker").iter_rows()}
    rng = random.Random(seed)
    rows = []
    for r in ev.iter_rows(named=True):
        cands = pool.get((r["entry_date"], sig_bucket(r)))
        if cands:
            rows.append({**{k: v for k, v in r.items() if k != "ticker"}, "ticker": cands[rng.randrange(len(cands))]})
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows, infer_schema_length=None).drop([c for c in ("entry_date", "liq") if c in rows[0]])


def edge_t(a: pl.Series, b: pl.Series) -> float | None:
    """t de Welch para a diferença de médias (sinal − aleatório)."""
    a, b = a.drop_nulls(), b.drop_nulls()
    if a.len() < 2 or b.len() < 2:
        return None
    se = math.sqrt((a.var() or 0) / a.len() + (b.var() or 0) / b.len())
    return float((a.mean() - b.mean()) / se) if se else None


# =============================================================================== walk-forward
def walk_forward(ev: pl.DataFrame, h: int = 20, col: str = "abn_spy", thresholds=(0, 40, 50, 60, 70, 80),
                 min_train: int = 30) -> tuple[pl.DataFrame, list[dict]]:
    """Escolhe o limiar mínimo de strength com dados até ao ano anterior (só trades já fechados) e aplica-o ao ano.

    Critério no treino: estatística t do retorno anormal (média/desvio × √n), com pelo menos `min_train` trades.
    Devolve os trades fora da amostra (out-of-sample) e o limiar escolhido por ano.
    """
    c = f"{col}_{h}"
    d = ev.filter(pl.col(c).is_not_null())
    if d.is_empty():
        return pl.DataFrame(), []
    years = sorted(d["entry_date"].dt.year().unique().to_list())
    oos, chosen = [], []
    for y in years[1:]:
        start = date(y, 1, 1)
        train = d.filter(pl.col(f"exit_date_{h}") < start)
        best, best_t = None, -1e9
        for th in thresholds:
            x = train.filter(pl.col("strength") >= th)[c]
            if x.len() < min_train or not x.std():
                continue
            t = x.mean() / x.std() * math.sqrt(x.len())
            if t > best_t:
                best, best_t = th, t
        if best is None:
            continue
        test = d.filter((pl.col("entry_date").dt.year() == y) & (pl.col("strength") >= best))
        chosen.append({"year": y, "threshold": best, "train_t": round(best_t, 2), "test_n": test.height})
        oos.append(test)
    return (pl.concat(oos) if oos else pl.DataFrame()), chosen


# =============================================================================== confluência
def add_confluence(ev: pl.DataFrame, all_signals: pl.DataFrame, window_days: int = 30) -> pl.DataFrame:
    """confluence = existe sinal de OUTRA estratégia, mesmo ticker e direção, público nos `window_days` antes."""
    if ev.is_empty():
        return ev
    o = all_signals.select("ticker", "direction", pl.col("strategy").alias("o_strategy"),
                           pl.col("public_time").alias("o_time"))
    j = (ev.select("sid", "ticker", "direction", "strategy", "public_time")
         .join(o, on=["ticker", "direction"], how="inner")
         .filter((pl.col("o_strategy") != pl.col("strategy")) & (pl.col("o_time") <= pl.col("public_time"))
                 & (pl.col("o_time") >= pl.col("public_time") - pl.duration(days=window_days)))
         .group_by("sid").agg(confluence_with=pl.col("o_strategy").unique().sort()))
    return ev.join(j, on="sid", how="left").with_columns(confluence=pl.col("confluence_with").is_not_null())


# =============================================================================== aprovação
def approve(full: dict, oos: dict | None, edge_vs_random: float | None, curve: dict, min_n: int = 30,
            min_t: float = 2.0, max_dd: float = 0.15) -> tuple[bool, list[str]]:
    """Critérios (h = 20 sessões, retornos anormais líquidos de custos):
    n ≥ 30; média > 0 vs SPY e vs IWM; t ≥ 2; fora da amostra (walk-forward) média > 0 com n ≥ 30;
    melhor que sinais aleatórios; max drawdown da carteira mensal < 15%.
    """
    why = []
    if (full.get("n") or 0) < min_n:
        why.append(f"n={full.get('n')} < {min_n}")
    if not full.get("mean") or full["mean"] <= 0:
        why.append("média vs SPY ≤ 0")
    if full.get("mean_iwm") is None or full["mean_iwm"] <= 0:
        why.append("média vs IWM ≤ 0")
    if (full.get("t") or 0) < min_t:
        why.append(f"t={full.get('t') or 0:.1f} < {min_t}")
    if not oos or (oos.get("n") or 0) < min_n:
        why.append("walk-forward sem trades suficientes")
    elif oos["mean"] <= 0:
        why.append("fora da amostra ≤ 0")
    if edge_vs_random is None or edge_vs_random <= 0:
        why.append("não bate sinais aleatórios")
    if curve.get("max_dd") is None or curve["max_dd"] >= max_dd:
        why.append(f"drawdown {curve.get('max_dd') or 0:.0%} ≥ {max_dd:.0%}")
    return (not why), why
