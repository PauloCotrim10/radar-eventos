"""RSI SEMANAL < 20 → long (pedido do utilizador, 2026-11-29, prioridade alta).

Regra do utilizador: sempre que o RSI(14) semanal de um ticker estiver abaixo de 20, abrir uma posição long, com
"folga" de 10% para baixo (stop a −10% do preço de entrada) e alavancagem 2x. CONTA DEMO / VIRTUAL.

Definições (fixadas antes de testar):
- RSI de Wilder, 14 períodos, sobre fechos SEMANAIS de semanas COMPLETAS (último dia de negociação da semana);
- o sinal nasce no fecho da semana; a entrada é na abertura da sessão seguinte (nunca no fecho já passado);
- stop = entrada × 0,90; com 2x, um stop custa ~20% da margem dessa posição (+ custos);
- universo: ações ordinárias com preço ≥ $5 e volume médio ≥ $10M/dia (20 sessões anteriores) — o mínimo para a eToro
  ter o instrumento e a ordem não mexer no preço;
- saída (a definir com o utilizador; usada no backtest): RSI semanal volta a ≥ 50, ou stop, ou 26 semanas.
"""

from __future__ import annotations

from datetime import date

import polars as pl

RSI_N, RSI_MAX, STOP_PCT, LEVERAGE = 14, 20.0, 0.10, 2.0
EXIT_RSI, MAX_WEEKS = 50.0, 26
MIN_PRICE, MIN_ADV = 5.0, 10e6


def weekly_closes(daily: pl.DataFrame, trading_days: list[date]) -> pl.DataFrame:
    """Último fecho de cada semana COMPLETA por ticker (semana completa = já tem o último dia útil dessa semana)."""
    cal = pl.DataFrame({"date": trading_days}).with_columns(wk=pl.col("date").dt.truncate("1w"))
    wend = cal.group_by("wk").agg(week_end=pl.col("date").max())
    d = daily.with_columns(wk=pl.col("date").dt.truncate("1w")).join(wend, on="wk")
    w = d.sort("ticker", "date").group_by("ticker", "wk", "week_end", maintain_order=True).agg(
        close=pl.col("close").last(), last_bar=pl.col("date").max(), low=pl.col("low").min())
    return w.filter(pl.col("last_bar") == pl.col("week_end")).drop("last_bar").sort("ticker", "week_end")


def add_rsi(w: pl.DataFrame, n: int = RSI_N) -> pl.DataFrame:
    by = lambda e: e.over("ticker", order_by="week_end")  # noqa: E731
    d = by(pl.col("close").diff())
    up, dn = pl.when(d > 0).then(d).otherwise(0.0), pl.when(d < 0).then(-d).otherwise(0.0)
    w = w.with_columns(_u=by(up.ewm_mean(alpha=1 / n, adjust=False, min_samples=n)),
                       _d=by(dn.ewm_mean(alpha=1 / n, adjust=False, min_samples=n)))
    return w.with_columns(rsi_w=pl.when(pl.col("_d") == 0).then(100.0)
                          .otherwise(100 - 100 / (1 + pl.col("_u") / pl.col("_d")))).drop("_u", "_d")


def liquidity(daily: pl.DataFrame) -> pl.DataFrame:
    return daily.sort("ticker", "date").with_columns(
        adv20=(pl.col("close") * pl.col("volume")).shift(1).rolling_mean(20).over("ticker"))


def scan(daily: pl.DataFrame, trading_days: list[date], common: set[str] | None = None,
         threshold: float = RSI_MAX) -> pl.DataFrame:
    """Tickers com RSI semanal < 20 na última semana completa, líquidos; ordenados do mais baixo para o mais alto."""
    w = add_rsi(weekly_closes(daily, trading_days))
    last = w["week_end"].max()
    liq = liquidity(daily).filter(pl.col("date") == last).select("ticker", "adv20")
    c = w.filter((pl.col("week_end") == last) & (pl.col("rsi_w") < threshold)).join(liq, on="ticker")
    c = c.filter((pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= MIN_ADV))
    if common is not None:
        c = c.filter(pl.col("ticker").is_in(list(common)))
    prev = w.with_columns(rsi_prev=pl.col("rsi_w").shift(1).over("ticker", order_by="week_end")).select(
        "ticker", "week_end", "rsi_prev")
    c = c.join(prev, on=["ticker", "week_end"], how="left")
    return c.with_columns(stop=pl.col("close") * (1 - STOP_PCT)).sort("rsi_w")


def corporate_action_flag(daily: pl.DataFrame, weeks: int = 26, drop: float = -0.35) -> pl.DataFrame:
    """Tickers com uma queda de um dia ≤ −35% nas últimas `weeks` semanas: possível cisão/distribuição que a Massive
    não ajusta (só ajusta desdobramentos) → o RSI pode estar falseado (ex.: CTVA após a cisão da Vylor, out/2026)."""
    last = daily["date"].max()
    r = daily.sort("ticker", "date").with_columns(r=pl.col("close") / pl.col("close").shift(1).over("ticker") - 1)
    r = r.filter(pl.col("date") > last - __import__("datetime").timedelta(weeks=weeks))
    return r.group_by("ticker").agg(worst_day=pl.col("r").min()).with_columns(suspect=pl.col("worst_day") <= drop)


def telegram_text(c: pl.DataFrame, names: dict, week_end, threshold: float = RSI_MAX) -> str:
    head = f"📉 <b>RSI semanal &lt; {threshold:g}</b> — semana até {week_end} (DEMO / VIRTUAL, não é aconselhamento)"
    if c.is_empty():
        return head + f"\nNenhum ticker líquido abaixo de {threshold:g} esta semana."
    lines = [head]
    for r in c.head(25).iter_rows(named=True):
        warn = " ⚠️ possível cisão/evento corporativo (RSI pode estar falseado)" if r.get("suspect") else ""
        lines.append(f"• <b>{r['ticker']}</b> {names.get(r['ticker'], '')[:30]} — RSI {r['rsi_w']:.1f}, "
                     f"fecho ${r['close']:.2f}{warn}")
    lines.append("Armadas 8 semanas: entrada quando a barra de 4h fecha acima da MM11; dobra quando a barra de 8h "
                 "fecha acima da MM20. 2x, stop −10% por perna, 0,5% de risco por perna.")
    return "\n".join(lines)


def backtest_signals(daily: pl.DataFrame, trading_days: list[date], common: set[str] | None = None) -> pl.DataFrame:
    """Sinais históricos: semana em que o RSI semanal CRUZA para baixo de 20 (não repetir enquanto fica abaixo)."""
    w = add_rsi(weekly_closes(daily, trading_days))
    w = w.with_columns(prev=pl.col("rsi_w").shift(1).over("ticker", order_by="week_end"))
    s = w.filter((pl.col("rsi_w") < RSI_MAX) & (pl.col("prev") >= RSI_MAX))
    liq = liquidity(daily).select("ticker", "date", "adv20")
    s = s.join(liq, left_on=["ticker", "week_end"], right_on=["ticker", "date"])
    s = s.filter((pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= MIN_ADV))
    if common is not None:
        s = s.filter(pl.col("ticker").is_in(list(common)))
    return s.select("ticker", pl.col("week_end").alias("date"), "close", "rsi_w").sort("date", "ticker"), w


def simulate(daily: pl.DataFrame, sig: pl.DataFrame, w: pl.DataFrame, slip: float = 5e-4) -> pl.DataFrame:
    """Cada sinal sozinho: entra na abertura seguinte; stop −10% intradiário (pior caso); sai na abertura seguinte
    ao fecho semanal com RSI ≥ 50, ou ao fim de 26 semanas. Retorno da posição sem alavancagem e com 2x
    (2x = 2 × retorno − custo de financiamento overnight estimado em 6%/ano sobre a parte emprestada)."""
    import bisect
    by_t = {t[0]: g.sort("date") for t, g in daily.partition_by("ticker", as_dict=True).items()}
    wk = {t[0]: g.sort("week_end") for t, g in w.partition_by("ticker", as_dict=True).items()}
    out = []
    for s in sig.iter_rows(named=True):
        g = by_t.get(s["ticker"])
        if g is None:
            continue
        ds = g["date"].to_list()
        i = bisect.bisect_right(ds, s["date"])
        if i >= len(ds):
            continue
        o, h, lo, c = (g[x].to_list() for x in ("open", "high", "low", "close"))
        entry = o[i] * (1 + slip)
        stop = entry * (1 - STOP_PCT)
        ww = wk[s["ticker"]]
        exit_weeks = [d for d, r in zip(ww["week_end"].to_list(), ww["rsi_w"].to_list()) if d > s["date"] and r is not None and r >= EXIT_RSI]
        exit_after = exit_weeks[0] if exit_weeks else None
        k, px, why = i, None, None
        weeks = 0
        last_week = None
        while k < len(ds):
            if lo[k] <= stop:
                px, why = (min(o[k], stop) if k > i else stop), "stop"
                break
            wk_id = ds[k].isocalendar()[:2]
            if wk_id != last_week:
                weeks += 1
                last_week = wk_id
            if exit_after is not None and ds[k] == exit_after and k + 1 < len(ds):
                k += 1
                px, why = o[k], "rsi≥50"
                break
            if weeks > MAX_WEEKS and k + 1 < len(ds):
                k += 1
                px, why = o[k], "26 semanas"
                break
            k += 1
        if px is None:
            k, px, why = len(ds) - 1, c[-1], "aberta"
        ex = px * (1 - slip)
        r1 = ex / entry - 1
        days = (ds[k] - ds[i]).days
        out.append({"ticker": s["ticker"], "signal_week": s["date"], "rsi_w": s["rsi_w"], "entry_date": ds[i],
                    "exit_date": ds[k], "entry": entry, "exit": ex, "reason": why, "ret_1x": r1,
                    "ret_2x": LEVERAGE * r1 - (LEVERAGE - 1) * 0.06 * days / 365, "days": days})
    return pl.DataFrame(out) if out else pl.DataFrame()
