"""Backtest diário da estratégia Tendência com/sem filtro de mercado (SPY) e tendência diária da ação.

Aproximações (dados diários, não há barras de 4h no histórico):
- candidatas no fecho do dia s-1 (regras de trend_follow.candidates, sem o filtro de capitalização: só há a
  capitalização ATUAL de 1/4 dos tickers — usar isso seria olhar para o futuro); top 40 por subida × volume relativo.
- entrada no FECHO do dia s (≈ verificação das 15:05 NY) se a ação continua acima da MM5 → o SPY do dia já é conhecido,
  sem olhar para o futuro.
- saída: stop móvel 10% do máximo; break-even quando o máximo toca +5%; trailing de lucro (50% do ganho ou 1× variação
  diária média 1,5–3% abaixo do máximo). O stop de cada dia usa só a informação até ao dia anterior; se a abertura já
  está abaixo do stop, sai na abertura (gap).
- conta: $100 000, margem $5 000 a 2x (exposição $10 000) por trade, máx. 20 posições abertas; custo 0,2% ida e volta.
"""
import sys
from collections import defaultdict

import numpy as np
import polars as pl

D = sys.argv[1]
CAPITAL, MARGIN, LEV, MAXPOS, COST = 100_000, 5_000, 2, 20, 0.002

px = pl.read_parquet(f"{D}/daily.parquet").filter(pl.col("close") > 0).sort("ticker", "date")
spy = px.filter(pl.col("ticker") == "SPY").sort("date")
st = px.filter(pl.col("ticker") != "SPY")

by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
f = st.with_columns(
    n=by(pl.int_range(pl.len())) + 1,
    ma5=by(pl.col("close").rolling_mean(5)),
    low10=by(pl.col("low").rolling_min(10, min_samples=5)),
    adv20=by((pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=5)),
    vol20=by(pl.col("volume").shift(1).rolling_mean(20, min_samples=5)),
    ma20=by(pl.col("close").rolling_mean(20)),
    ma20p=by(pl.col("close").rolling_mean(20).shift(5)),
    ma50=by(pl.col("close").rolling_mean(50)),
).with_columns(run10=pl.col("close") / pl.col("low10") - 1, rvol=pl.col("volume") / pl.col("vol20"))
cand = f.filter((pl.col("n") >= 5) & (pl.col("close") >= 5) & (pl.col("adv20") >= 20e6) & (pl.col("run10") >= 0.10)
                & (pl.col("close") > pl.col("ma5")))
cand = cand.with_columns(
    score=pl.col("run10") * pl.col("rvol").fill_null(1.0).clip(0.5, 5.0),
    stock_ok=pl.col("ma20").is_null() | ((pl.col("close") > pl.col("ma20")) & (pl.col("ma20") > pl.col("ma20p").fill_null(0))
                                         & (pl.col("ma50").is_null() | (pl.col("close") > pl.col("ma50")))),
    not_down=~((pl.col("close") < pl.col("ma20")) & (pl.col("ma20") < pl.col("ma20p")) & (pl.col("close") < pl.col("ma50")).fill_null(False)),
)

# SPY regime no dia de ENTRADA (fecho do dia; tendência com o fecho do dia como provisório)
s = spy.with_columns(day=pl.col("close") / pl.col("close").shift(1) - 1, m20=pl.col("close").rolling_mean(20),
                     m20p=pl.col("close").rolling_mean(20).shift(5), m50=pl.col("close").rolling_mean(50))
s = s.with_columns(trend=pl.when((pl.col("close") > pl.col("m20")) & (pl.col("m20") > pl.col("m20p")) & (pl.col("close") > pl.col("m50"))).then(pl.lit("ALTA"))
                   .when((pl.col("close") < pl.col("m20")) & (pl.col("m20") < pl.col("m20p")) & (pl.col("close") < pl.col("m50"))).then(pl.lit("BAIXA"))
                   .otherwise(pl.lit("LATERAL")))
days = s["date"].to_list()
nxt = {d: days[i + 1] for i, d in enumerate(days[:-1])}
spy_day = dict(zip(s["date"], s["day"]))
spy_trend = dict(zip(s["date"], s["trend"]))

# séries por ticker (numpy) para a simulação
arr = {}
for (t,), g in st.group_by(["ticker"]):
    g = g.sort("date")
    arr[t] = (g["date"].to_list(), g["open"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy(), g["close"].to_numpy())
idx = {t: {d: i for i, d in enumerate(v[0])} for t, v in arr.items()}

# lista armada por sessão: top 40 por score no fecho de s-1 (variantes com/sem tendência da ação)
def armed_lists(need_stock_trend: bool):
    c = cand.filter(pl.col("not_down"))
    if need_stock_trend:
        c = c.filter(pl.col("stock_ok"))
    c = c.sort("score", descending=True).group_by("date", maintain_order=True).head(40)
    out = defaultdict(list)
    for d, t, sc in c.select("date", "ticker", "score").iter_rows():
        if d in nxt:
            out[nxt[d]].append((sc, t))
    return out


def exit_trade(t, i0, entry):
    dts, o, h, lo, c = arr[t]
    best, stop = entry, entry * 0.90
    for i in range(i0 + 1, len(c)):
        if lo[i] <= stop:
            return i, min(o[i], stop) if o[i] < stop else stop
        best = max(best, h[i])
        stop = max(stop, best * 0.90)
        if best >= entry * 1.05:
            w = c[max(1, i - 13):i + 1]
            pv = c[max(0, i - 14):i]
            dmv = np.mean(np.abs(w / pv - 1)) if len(w) == len(pv) and len(w) > 5 else 0.0225
            dd = min(0.03, max(0.015, dmv))
            stop = max(stop, entry, entry + 0.5 * (best - entry), best * (1 - dd))
            stop = min(stop, c[i] * 0.995) if stop > c[i] * 0.995 else stop
    return len(c) - 1, c[-1]


def run(name, stock_trend, mkt_trend, mkt_day):
    armed = armed_lists(stock_trend)
    open_until, trades, busy = [], [], {}
    for d in days:
        lst = armed.get(d)
        if not lst:
            continue
        if mkt_trend and spy_trend.get(d) != "ALTA":
            continue
        if mkt_day is not None and (spy_day.get(d) is None or spy_day[d] < mkt_day):
            continue
        open_until = [x for x in open_until if x > d]
        for sc, t in sorted(lst, reverse=True):
            if len(open_until) >= MAXPOS:
                break
            if busy.get(t) and busy[t] > d:
                continue
            i0 = idx[t].get(d)
            if i0 is None:
                continue
            dts, o, h, lo, c = arr[t]
            if i0 < 5 or c[i0] <= np.mean(c[i0 - 4:i0 + 1]):
                continue
            entry = c[i0]
            ie, xp = exit_trade(t, i0, entry)
            ret = xp / entry - 1 - COST
            trades.append({"var": name, "ticker": t, "entry_date": d, "exit_date": dts[ie], "days": ie - i0,
                           "ret": ret, "pnl": MARGIN * LEV * ret, "open": ie == len(c) - 1})
            busy[t] = dts[ie]
            open_until.append(dts[ie])
    return trades


VARS = [("A. Antes (sem filtros novos)", False, False, None),
        ("B. Só tendência da ação", True, False, None),
        ("C. Só mercado (SPY ALTA + ≥ +0,5%)", False, True, 0.005),
        ("D. NOVO: ação + mercado", True, True, 0.005),
        ("E. Ação + SPY em ALTA (sem +0,5%)", True, True, None),
        ("F. Ação + SPY ≥ +0,5% (sem tendência)", True, False, 0.005)]
allt = []
for v in VARS:
    allt += run(*v)
tr = pl.DataFrame(allt)
tr.write_parquet(f"{D}/trades.parquet")

def mdd(pnls):
    eq = np.cumsum(pnls); peak = np.maximum.accumulate(np.concatenate([[0], eq]))[1:]
    return float((eq - peak).min()) if len(eq) else 0.0

rows = []
for name, *_ in VARS:
    t = tr.filter(pl.col("var") == name).sort("exit_date")
    if t.is_empty():
        continue
    win, loss = t.filter(pl.col("pnl") > 0)["pnl"].sum(), -t.filter(pl.col("pnl") <= 0)["pnl"].sum()
    rows.append({"variante": name, "trades": t.height, "acerto": t.filter(pl.col("ret") > 0).height / t.height,
                 "ret_medio": t["ret"].mean(), "ret_mediano": t["ret"].median(), "pnl_total": t["pnl"].sum(),
                 "pnl_por_trade": t["pnl"].mean(), "profit_factor": win / loss if loss else None,
                 "max_drawdown": mdd(t["pnl"].to_numpy()), "dias_medios": t["days"].mean()})
res = pl.DataFrame(rows)
res.write_parquet(f"{D}/summary.parquet")
yr = tr.with_columns(ano=pl.col("exit_date").dt.year()).group_by("var", "ano").agg(
    trades=pl.len(), pnl=pl.col("pnl").sum(), acerto=(pl.col("ret") > 0).mean()).sort("var", "ano")
yr.write_parquet(f"{D}/by_year.parquet")
spy_bh = (s["close"][-1] / s.filter(pl.col("date") >= tr["entry_date"].min())["close"][0] - 1)
pl.Config.set_tbl_cols(20); pl.Config.set_tbl_width_chars(250); pl.Config.set_fmt_str_lengths(45); pl.Config.set_tbl_rows(60)
print(res.with_columns(pl.col(pl.Float64).round(3)))
print(yr.pivot("ano", index="var", values="pnl").with_columns(pl.col(pl.Float64).round(0)))
print("período", tr["entry_date"].min(), "→", s["date"][-1], "SPY comprado e mantido:", round(spy_bh, 3),
      "≈ $", round(CAPITAL * spy_bh))
print("dias com SPY ALTA:", (s["trend"] == "ALTA").mean(), " SPY ≥ +0,5%:", (s["day"] >= 0.005).mean(),
      " ambos:", ((s["trend"] == "ALTA") & (s["day"] >= 0.005)).mean())
