"""Antes/depois do filtro do SPY: Short de gaps e RSI semanal (dados diários, nov/2021–nov/2026).

Short de gaps (config atual): abertura ≥ +10% face ao fecho anterior, volume da véspera ≥ 3× média 20, preço ≥ $5,
ADV ≥ $2M; até 5 por dia (maiores gaps); short na ABERTURA, stop móvel +15% acima do mínimo, recompra no fecho da
5.ª sessão. $5 000 por short (5% de $100 000), 1x, custo 0,3% + empréstimo 50%/ano.
  Filtro: às 9:31 só se conhece a ABERTURA do SPY → usa o gap de abertura do SPY (abertura/fecho anterior ≤ −0,5%)
  e a tendência do SPY até à véspera (BAIXA). É uma aproximação do "SPY no dia" do radar.

RSI semanal (aproximação): RSI(14) semanal < 24 no fecho da semana → armado na semana seguinte; entrada no FECHO do
1.º dia dessa semana (até 3 semanas) em que o fecho > MM5 diária a subir (≈ cruzamento da MM11 de 4h); 1 perna,
$5 000 de margem a 2x; saída: stop móvel 10%, break-even a +5%, trailing de lucro (regras atuais).
  Filtro: SPY ≥ +0,5% no dia da entrada (fecho) [+ SPY em tendência de ALTA na variante completa].
"""
import sys

import numpy as np
import polars as pl

D = sys.argv[1]
px = pl.read_parquet(f"{D}/daily.parquet").filter(pl.col("close") > 0).sort("ticker", "date")
spy = px.filter(pl.col("ticker") == "SPY").sort("date").with_columns(
    day=pl.col("close") / pl.col("close").shift(1) - 1, opengap=pl.col("open") / pl.col("close").shift(1) - 1,
    m20=pl.col("close").rolling_mean(20), m20p=pl.col("close").rolling_mean(20).shift(5), m50=pl.col("close").rolling_mean(50))
spy = spy.with_columns(trend=pl.when((pl.col("close") > pl.col("m20")) & (pl.col("m20") > pl.col("m20p")) & (pl.col("close") > pl.col("m50"))).then(pl.lit("ALTA"))
                       .when((pl.col("close") < pl.col("m20")) & (pl.col("m20") < pl.col("m20p")) & (pl.col("close") < pl.col("m50"))).then(pl.lit("BAIXA"))
                       .otherwise(pl.lit("LATERAL")))
spy = spy.with_columns(trend_prev=pl.col("trend").shift(1))
S = {r["date"]: r for r in spy.iter_rows(named=True)}
st = px.filter(pl.col("ticker") != "SPY")
arr = {}
for (t,), g in st.group_by(["ticker"]):
    g = g.sort("date")
    arr[t] = (g["date"].to_list(), g["open"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy(), g["close"].to_numpy())
idx = {t: {d: i for i, d in enumerate(v[0])} for t, v in arr.items()}


def mdd(p):
    eq = np.cumsum(p)
    return float((eq - np.maximum.accumulate(np.concatenate([[0], eq]))[1:]).min()) if len(p) else 0.0


def summary(name, var, tr):
    if not tr:
        return {"estratégia": name, "variante": var, "trades": 0}
    t = pl.DataFrame(tr).sort("exit_date")
    p = t["pnl"].to_numpy()
    w, l_ = p[p > 0].sum(), -p[p <= 0].sum()
    return {"estratégia": name, "variante": var, "trades": t.height, "acerto": round(float((t["ret"] > 0).mean()), 3),
            "ret_medio": round(float(t["ret"].mean()), 4), "pnl_total_$": round(float(p.sum())),
            "$_por_trade": round(float(p.mean()), 1), "profit_factor": round(float(w / l_), 2) if l_ else None,
            "max_dd_$": round(mdd(p))}


# ------------------------------------------------------------------ short de gaps
f = st.with_columns(prev_close=pl.col("close").shift(1).over("ticker", order_by="date"),
                    prev_vol=pl.col("volume").shift(1).over("ticker", order_by="date"),
                    vol20=pl.col("volume").shift(2).rolling_mean(20, min_samples=10).over("ticker", order_by="date"),
                    adv=(pl.col("close") * pl.col("volume")).shift(1).rolling_mean(20, min_samples=10).over("ticker", order_by="date"))
g = f.with_columns(gap=pl.col("open") / pl.col("prev_close") - 1, volx=pl.col("prev_vol") / pl.col("vol20")).filter(
    (pl.col("gap") >= 0.10) & (pl.col("volx") >= 3) & (pl.col("open") >= 5) & (pl.col("adv") >= 2e6))
g = g.sort("gap", descending=True).group_by("date", maintain_order=True).head(5)


def short_trade(t, d):
    dts, o, h, lo, c = arr[t]
    i0 = idx[t][d]
    e = o[i0]; best = e; stop = e * 1.15
    last = min(i0 + 4, len(c) - 1)
    for i in range(i0, last + 1):
        if i > i0 and o[i] >= stop:
            return i, o[i]
        if h[i] >= stop:
            return i, stop
        best = min(best, lo[i]); stop = min(stop, best * 1.15)
    return last, c[last]


def run_sf(flt):
    out, busy = [], {}
    for d, t in g.select("date", "ticker").iter_rows():
        s = S.get(d)
        if flt and (s is None or s["opengap"] is None or s["opengap"] > -0.005 or (flt == 2 and s["trend_prev"] != "BAIXA")):
            continue
        if busy.get(t) and busy[t] >= d:
            continue
        ie, xp = short_trade(t, d)
        dts, o = arr[t][0], arr[t][1]
        e = o[idx[t][d]]
        hold = ie - idx[t][d] + 1
        ret = (e - xp) / e - 0.003 - 0.5 * hold / 252
        out.append({"exit_date": dts[ie], "ret": ret, "pnl": 5000 * ret})
        busy[t] = dts[ie]
    return out


# ------------------------------------------------------------------ RSI semanal
wk = st.with_columns(wk=pl.col("date").dt.truncate("1w")).group_by("ticker", "wk").agg(
    close=pl.col("close").last(), last_day=pl.col("date").max(), adv=(pl.col("close") * pl.col("volume")).mean()).sort("ticker", "wk")
dlt = pl.col("close").diff().over("ticker", order_by="wk")
wk = wk.with_columns(up=dlt.clip(lower_bound=0), dn=(-dlt).clip(lower_bound=0)).with_columns(
    au=pl.col("up").ewm_mean(alpha=1 / 14, adjust=False).over("ticker", order_by="wk"),
    ad=pl.col("dn").ewm_mean(alpha=1 / 14, adjust=False).over("ticker", order_by="wk"),
    nw=pl.int_range(pl.len()).over("ticker", order_by="wk"))
wk = wk.with_columns(rsi=100 - 100 / (1 + pl.col("au") / pl.col("ad")))
sig = wk.filter((pl.col("rsi") < 24) & (pl.col("nw") >= 20) & (pl.col("close") >= 5) & (pl.col("adv") >= 20e6))


def long_exit(t, i0, entry):
    dts, o, h, lo, c = arr[t]
    best, stop = entry, entry * 0.90
    for i in range(i0 + 1, len(c)):
        if lo[i] <= stop:
            return i, (o[i] if o[i] < stop else stop)
        best = max(best, h[i]); stop = max(stop, best * 0.90)
        if best >= entry * 1.05:
            w = c[max(1, i - 13):i + 1]; pv = c[max(0, i - 14):i]
            dmv = np.mean(np.abs(w / pv - 1)) if len(w) == len(pv) and len(w) > 5 else 0.0225
            dd = min(0.03, max(0.015, dmv))
            stop = max(stop, entry, entry + 0.5 * (best - entry), best * (1 - dd)); stop = min(stop, c[i] * 0.995)
    return len(c) - 1, c[-1]


def run_rsi(flt):
    out, busy = [], {}
    for t, last_day in sig.select("ticker", "last_day").iter_rows():
        dts, o, h, lo, c = arr[t]
        j = idx[t][last_day]
        for i in range(j + 1, min(j + 16, len(c))):
            if busy.get(t) and busy[t] >= dts[i]:
                break
            ma5, ma5p = c[i - 4:i + 1].mean(), c[i - 5:i].mean()
            if not (c[i] > ma5 and ma5 > ma5p):
                continue
            s = S.get(dts[i])
            if flt and (s is None or s["day"] is None or s["day"] < 0.005 or (flt == 2 and s["trend"] != "ALTA")):
                continue
            ie, xp = long_exit(t, i, c[i])
            ret = xp / c[i] - 1 - 0.002
            out.append({"exit_date": dts[ie], "ret": ret, "pnl": 10000 * ret})
            busy[t] = dts[ie]
            break
    return out


rows = [summary("Short de gaps", "Antes (sem filtro)", run_sf(0)),
        summary("Short de gaps", "Depois: SPY abre ≤ −0,5%", run_sf(1)),
        summary("Short de gaps", "Depois: SPY ≤ −0,5% + SPY em BAIXA", run_sf(2)),
        summary("RSI semanal < 24", "Antes (sem filtro)", run_rsi(0)),
        summary("RSI semanal < 24", "Depois: SPY ≥ +0,5%", run_rsi(1)),
        summary("RSI semanal < 24", "Depois: SPY ≥ +0,5% + SPY em ALTA", run_rsi(2))]
r = pl.DataFrame(rows)
r.write_parquet(f"{D}/others.parquet")
pl.Config.set_tbl_width_chars(220); pl.Config.set_fmt_str_lengths(40)
print(r)
print("dias SPY abre ≤ −0,5%:", round(float((spy["opengap"] <= -0.005).mean()), 3), " SPY ≤ −0,5% (fecho):",
      round(float((spy["day"] <= -0.005).mean()), 3), " entre ±0,5%:", round(float(spy["day"].abs().lt(0.005).mean()), 3))
