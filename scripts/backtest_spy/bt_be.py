"""Break-even a 4% vs 5% (e referências): ganhos, perdas e ganhos perdidos por fechar cedo demais.

Mesmas entradas para todas as variantes (Tendência, modelo atual: ação + SPY em ALTA e ≥ +0,5%; e o conjunto
sem filtro, para ter mais amostra). Só muda a saída. Por trade, $10 000 de exposição (margem $5 000 a 2x).

"Ganho perdido por fecho precoce" = em cada trade fechado com lucro ou a zero pelo break-even / trailing, quanto
mais o preço subiu nas 20 sessões seguintes acima do preço de saída (o máximo), em $ — só o que um stop de 10% a
partir desse máximo ainda teria apanhado (mínimo entre o máximo seguinte e o ponto em que um trail de 10% teria
saído). E "saídas a zero que depois subiram ≥ 10%".
"""
import sys

import numpy as np
import polars as pl

D = sys.argv[1]
src = open(sys.argv[2], encoding="utf-8").read().split("VARS = [")[0]
g = {}
exec(compile(src, "bt_tf", "exec"), g)
arr, run = g["arr"], g["run"]
EXPO = 10_000


def make_exit(be: float | None, trail: bool):
    def ex(t, i0, entry):
        dts, o, h, lo, c = arr[t]
        best, stop = entry, entry * 0.90
        for i in range(i0 + 1, len(c)):
            if lo[i] <= stop:
                return i, (o[i] if o[i] < stop else stop)
            best = max(best, h[i])
            stop = max(stop, best * 0.90)
            if be is not None and best >= entry * (1 + be):
                stop = max(stop, entry)
                if trail:
                    w = c[max(1, i - 13):i + 1]; pv = c[max(0, i - 14):i]
                    dmv = np.mean(np.abs(w / pv - 1)) if len(w) == len(pv) and len(w) > 5 else 0.0225
                    dd = min(0.03, max(0.015, dmv))
                    stop = max(stop, entry + 0.5 * (best - entry), best * (1 - dd))
                    stop = min(stop, c[i] * 0.995)
        return len(c) - 1, c[-1]
    return ex


# entradas: corre o modelo uma vez para obter a lista (com a saída atual), depois reaplica cada saída
entries = {}
for name, flags in [("modelo atual (ação + SPY)", (True, True, 0.005)), ("sem filtro (mais amostra)", (False, False, None))]:
    g["exit_trade"] = make_exit(0.05, True)
    entries[name] = [(t["ticker"], t["entry_date"]) for t in run(name, *flags)]

VARIANTS = [("só stop móvel 10% (sem break-even)", None, False),
            ("BE 5% só (sem trailing curto)", 0.05, False),
            ("BE 4% só (sem trailing curto)", 0.04, False),
            ("BE 5% + trailing de lucro (ATUAL)", 0.05, True),
            ("BE 4% + trailing de lucro (PEDIDO)", 0.04, True),
            ("BE 3% + trailing de lucro", 0.03, True),
            ("BE 6% + trailing de lucro", 0.06, True)]
rows = []
for ename, ents in entries.items():
    for vname, be, trail in VARIANTS:
        ex = make_exit(be, trail)
        pnl, lost, zero_then_up, n_be = [], 0.0, 0, 0
        for t, d in ents:
            dts, o, h, lo, c = arr[t]
            i0 = g["idx"][t][d]
            entry = c[i0]
            ie, xp = ex(t, i0, entry)
            r = xp / entry - 1 - 0.002
            pnl.append(EXPO * r)
            if be is not None and xp >= entry * 0.999 and ie < len(c) - 1:      # saiu a zero ou com lucro (stop puxado)
                n_be += 1 if xp <= entry * 1.005 else 0
                j = min(len(c), ie + 21)
                if ie + 1 < j:
                    # o que um trail de 10% a partir dali ainda teria dado: máximo seguinte até ao 1.º fecho 10% abaixo
                    peak, got = xp, xp
                    for k in range(ie + 1, j):
                        peak = max(peak, h[k])
                        if lo[k] <= peak * 0.90:
                            got = peak * 0.90; break
                        got = max(got, c[k])
                    if got > xp:
                        lost += EXPO * (got / xp - 1)
                    if xp <= entry * 1.005 and h[ie + 1:j].max() >= xp * 1.10:
                        zero_then_up += 1
        p = np.array(pnl)
        rows.append({"entradas": ename, "saída": vname, "trades": len(p),
                     "ganhos_$": round(float(p[p > 0].sum())), "perdas_$": round(float(p[p <= 0].sum())),
                     "resultado_$": round(float(p.sum())), "acerto": round(float((p > 0).mean()), 3),
                     "maior_ganho_$": round(float(p.max())), "saídas_a_zero": n_be,
                     "a_zero_e_depois_+10%": zero_then_up, "ganho_perdido_por_fechar_cedo_$": round(lost)})
r = pl.DataFrame(rows)
r.write_parquet(f"{D}/be_exits.parquet")
pl.Config.set_tbl_rows(30); pl.Config.set_tbl_width_chars(260); pl.Config.set_fmt_str_lengths(40); pl.Config.set_tbl_cols(20)
print(r)
