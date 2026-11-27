"""Afinamento das estratégias com hipóteses PRÉ-REGISTADAS e validação treino / teste.

Regras para evitar sobreajuste (escritas antes de ver resultados, 2026-11-27):
1. As hipóteses e os limiares estão fixados em HYPOTHESES (vindos da literatura, não dos dados).
2. Treino = entradas antes de 2025-01-01; teste = 2025-01-01 em diante. O teste só é usado para confirmar.
3. Medida negociável: retorno coberto a 20 sessões (vs SPY se liquidez L, vs IWM se M/S), líquido de custos.
   Medida de conteúdo do sinal: diferença trade a trade para um aleatório da mesma liquidez, no mesmo dia.
4. Passa no treino: diferença vs aleatório com t ≥ 2,8 (≈ correção de Bonferroni para ~20 hipóteses) e
   retorno coberto médio > 0. Confirma no teste: n ≥ 30, retorno coberto médio > 0 e diferença vs aleatório > 0.
5. Só as que passam treino E teste vão para o paper trading.
"""

from __future__ import annotations

import json
import math
from datetime import date

import polars as pl

from radar.backtest import engine

SPLIT = date(2025, 1, 1)
H = 20                                       # horizonte das hipóteses pré-registadas
HORIZONS_SEARCH = (1, 2, 3, 5, 10, 20, 40, 60)  # tempo de detenção em sessões (procura alargada)
MIN_T_TRAIN = 2.8

# Cada regra: strat (chave de group_key), direction, e opcionalmente event_types, liq (L/M/S), meta [(campo, op, valor)].
HYPOTHESES: list[dict] = [
    # ---- insiders (Lakonishok & Lee 2001; Cohen, Malloy & Pomorski 2012; Seyhun)
    {"id": "ins_all", "strat": "insiders", "direction": "bull", "why": "base"},
    {"id": "ins_ceo_cfo", "strat": "insiders", "direction": "bull", "meta": [("ceo_cfo", "==", True)],
     "why": "compras do CEO/CFO têm mais informação"},
    {"id": "ins_cluster3", "strat": "insiders", "direction": "bull", "meta": [("n_insiders", ">=", 3)],
     "why": "3+ insiders a comprar em 30 dias"},
    {"id": "ins_big", "strat": "insiders", "direction": "bull", "meta": [("total_value", ">=", 250_000)],
     "why": "compras grandes (≥ $250k)"},
    {"id": "ins_dip", "strat": "insiders", "direction": "bull", "meta": [("dip_60d", "<=", -0.20)],
     "why": "compra depois de queda ≥ 20% em 60 dias (contrarian)"},
    {"id": "ins_ceo_big", "strat": "insiders", "direction": "bull",
     "meta": [("ceo_cfo", "==", True), ("total_value", ">=", 100_000)], "why": "CEO/CFO e ≥ $100k"},
    {"id": "ins_liquid", "strat": "insiders", "direction": "bull", "liq": ["L", "M"],
     "why": "só ações com liquidez ≥ $10M/dia"},
    # ---- 13D / 13G (Brav et al. 2008: ativistas; 13G é passivo)
    {"id": "d13_all", "strat": "money_flow:sched_13dg", "direction": "bull", "why": "base"},
    {"id": "d13_activist", "strat": "money_flow:sched_13dg", "direction": "bull",
     "event_types": ["activist_stake", "new_13d_small_mid"], "why": "13D original (ativista), sem emendas"},
    {"id": "d13_activist_sm", "strat": "money_flow:sched_13dg", "direction": "bull",
     "event_types": ["activist_stake", "new_13d_small_mid"], "liq": ["S", "M"], "why": "13D original em small/mid"},
    {"id": "d13_13g", "strat": "money_flow:sched_13dg", "direction": "bull", "event_types": ["stake_13g"],
     "why": "13G original (passivo)"},
    # ---- Congresso
    {"id": "cg_bull_cluster", "strat": "congress", "direction": "bull", "event_types": ["congress_cluster"],
     "why": "vários membros a comprar"},
    {"id": "cg_bull_big", "strat": "congress", "direction": "bull", "meta": [("amount_min", ">=", 100_000)],
     "why": "compras ≥ $100k"},
    {"id": "cg_bear_cluster", "strat": "congress", "direction": "bear", "event_types": ["congress_cluster"],
     "why": "vários membros a vender"},
    # ---- acumulação / distribuição por volume
    {"id": "acc_bull_liquid", "strat": "money_flow:volume_accumulation", "direction": "bull", "liq": ["L", "M"],
     "why": "acumulação só em ações líquidas"},
    {"id": "acc_bear_liquid", "strat": "money_flow:volume_accumulation", "direction": "bear", "liq": ["L", "M"],
     "why": "distribuição só em ações líquidas"},
    # ---- 8-K
    {"id": "k8_bear_severe", "strat": "sec_8k", "direction": "bear",
     "event_types": ["non_reliance_restatement", "delisting_notice", "bankruptcy"], "why": "8-K graves"},
    {"id": "k8_bull_large", "strat": "sec_8k", "direction": "bull", "event_types": ["material_agreement"],
     "liq": ["L"], "why": "contrato material em empresa grande (nas pequenas é muitas vezes financiamento)"},
    # ---- confluência
    {"id": "ins_confluence", "strat": "insiders", "direction": "bull", "confluence": True,
     "why": "insiders + outra estratégia no mesmo sentido nos 30 dias anteriores"},
    {"id": "d13_confluence", "strat": "money_flow:sched_13dg", "direction": "bull", "confluence": True,
     "why": "13D/13G + outra estratégia no mesmo sentido"},
    # ---- PEAD por reação (Bernard & Thomas 1989; Brandt et al. 2008: deriva depois da reação ao anúncio)
    # registadas em 2026-11-27, antes de correr o backtest destes sinais
    {"id": "pead_up", "strat": "earnings_pead", "direction": "bull", "why": "reação ≥ +4% com volume ≥ 2× → deriva a subir"},
    {"id": "pead_down", "strat": "earnings_pead", "direction": "bear", "why": "reação ≤ −4% com volume ≥ 2× → deriva a descer"},
    {"id": "pead_up_liquid", "strat": "earnings_pead", "direction": "bull", "liq": ["L", "M"],
     "why": "deriva a subir só em ações com ≥ $10M/dia"},
    {"id": "pead_up_big", "strat": "earnings_pead", "direction": "bull", "meta": [("abs_abn", ">=", 0.08)],
     "why": "reação muito forte (≥ +8% vs SPY)"},
    {"id": "pead_down_big", "strat": "earnings_pead", "direction": "bear", "meta": [("abs_abn", ">=", 0.08)],
     "why": "reação muito forte a descer (≤ −8% vs SPY)"},
    # ---- 13F (Cohen, Polk & Silli 2010: "best ideas"; fundos com alpha passado persistem pouco — teste honesto)
    {"id": "f13f_top", "strat": "money_flow:f13f_top", "direction": "bull",
     "why": "compra com convicção de fundo com peso ≥ 1,5 no ranking point-in-time"},
    {"id": "f13f_consensus", "strat": "money_flow:f13f_consensus", "direction": "bull",
     "why": "3+ fundos com compra com convicção no mesmo ticker e trimestre"},
    {"id": "f13f_top_sm", "strat": "money_flow:f13f_top", "direction": "bull", "liq": ["S", "M"],
     "why": "melhores fundos em small/mid (menos cobertas por analistas)"},
]

OPS = {"==": lambda c, v: c == v, ">=": lambda c, v: c >= v, "<=": lambda c, v: c <= v, ">": lambda c, v: c > v,
       "<": lambda c, v: c < v}


def rule_expr(rule: dict) -> pl.Expr:
    """Expressão polars de uma regra (sobre colunas strat, direction, event_type, liq, meta, confluence)."""
    e = (pl.col("strat") == rule["strat"]) & (pl.col("direction") == rule["direction"])
    if rule.get("event_types"):
        e &= pl.col("event_type").is_in(rule["event_types"])
    if rule.get("liq"):
        e &= pl.col("liq").is_in(rule["liq"])
    if rule.get("confluence") is not None:
        e &= pl.col("confluence") == rule["confluence"]
    for field, op, val in rule.get("meta") or []:
        raw = pl.col("meta").str.json_path_match(f"$.{field}")
        col = (raw == "true") if isinstance(val, bool) else raw.cast(pl.Float64, strict=False)
        e &= OPS[op](col, val).fill_null(False)
    return e


def _stats(x: pl.Series) -> dict:
    x = x.drop_nulls()
    n = x.len()
    if n < 2:
        return {"n": n, "mean": x.mean() if n else None, "t": None, "hit": None}
    sd = x.std()
    return {"n": n, "mean": x.mean(), "t": (x.mean() / sd * math.sqrt(n)) if sd else None, "hit": (x > 0).mean()}


def evaluate_rule(ev: pl.DataFrame, rule: dict) -> dict:
    """ev: trades com abn_hedge_h, diff_h (sinal − aleatório da mesma liquidez), entry_date. h = rule['h'] (20)."""
    h = int(rule.get("h", H))
    d = ev.filter(rule_expr(rule) & (pl.col("strength") >= (rule.get("min_strength") or 0)))
    out = {"id": rule["id"], "why": rule["why"], "rule": {k: v for k, v in rule.items() if k not in ("id", "why")}}
    for name, part in (("train", d.filter(pl.col("entry_date") < SPLIT)), ("test", d.filter(pl.col("entry_date") >= SPLIT))):
        out[name] = {"hedge": _stats(part[f"abn_hedge_{h}"]), "edge": _stats(part[f"diff_{h}"]),
                     "spy": _stats(part[f"abn_spy_{h}"])}
    tr, te = out["train"], out["test"]
    out["pass_train"] = bool((tr["edge"]["t"] or 0) >= MIN_T_TRAIN and (tr["hedge"]["mean"] or 0) > 0)
    out["pass_test"] = bool((te["hedge"]["n"] or 0) >= 30 and (te["hedge"]["mean"] or 0) > 0 and (te["edge"]["mean"] or 0) > 0)
    out["approved"] = out["pass_train"] and out["pass_test"]
    return out


def paired_trades(ev: pl.DataFrame, px: pl.DataFrame, allowed: set[str], seed: int = 7,
                  horizons: tuple[int, ...] = HORIZONS_SEARCH, n_draws: int = 1) -> pl.DataFrame:
    """Junta a cada trade o retorno de um aleatório da mesma liquidez, no mesmo dia e direção (diff_h, por h).

    n_draws > 1: média de vários sorteios (sementes seed, seed+1, ...) — reduz o ruído da base de comparação.
    """
    hs = tuple(h for h in horizons if f"abn_spy_{h}" in ev.columns)
    base = ev.select("sid", "entry_date", "direction", "public_time", "liq", "ticker", "strategy")
    draws = []
    for k in range(max(1, n_draws)):
        rnd = engine.event_returns(engine.random_like(base, px, seed=seed + k, allowed=allowed, match="liq"), px,
                                   horizons=hs)
        draws.append(rnd.select("sid", *[pl.col(f"abn_spy_{h}").alias(f"_r_{h}") for h in hs]).unique("sid"))
    r = pl.concat(draws).group_by("sid").agg([pl.col(f"_r_{h}").mean() for h in hs])
    out = ev.join(r, on="sid", how="left")
    return out.with_columns([(pl.col(f"abn_spy_{h}") - pl.col(f"_r_{h}")).alias(f"diff_{h}") for h in hs]).drop(
        [f"_r_{h}" for h in hs])


def pct(x, nd=2):
    return "—" if x is None else f"{x * 100:+.{nd}f}%"


def report_md(results: list[dict], generated: str) -> str:
    L = [f"# Afinamento das estratégias — {generated}", "",
         "Hipóteses fixadas **antes** de ver resultados (ver `radar/backtest/tuning.py`). Treino: entradas até "
         "31/12/2024; teste: 2025-01-01 → hoje. Horizonte 20 sessões, líquido de custos (10/20/40 pb pela "
         "liquidez no momento da entrada).", "",
         "- **Coberto** = retorno do sinal menos o índice da mesma dimensão (SPY se ≥ $50M/dia, senão IWM): é o "
         "que uma posição coberta ganharia.",
         "- **vs aleatório** = diferença trade a trade para uma ação ao acaso da mesma liquidez, no mesmo dia: "
         "mede o conteúdo do sinal.",
         f"- Passa no treino: vs aleatório com t ≥ {MIN_T_TRAIN} e coberto > 0. Confirma no teste: n ≥ 30, "
         "coberto > 0 e vs aleatório > 0.", "",
         "| Hipótese | Porquê | Treino n | Treino coberto | Treino vs aleat. (t) | Teste n | Teste coberto | "
         "Teste vs aleat. (t) | Resultado |", "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        tr, te = r["train"], r["test"]
        res = "✅ aprovada" if r["approved"] else ("⚠️ só treino" if r["pass_train"] else "❌")
        L.append(f"| `{r['id']}` | {r['why']} | {tr['hedge']['n']:,} | {pct(tr['hedge']['mean'])} | "
                 f"{pct(tr['edge']['mean'])} ({tr['edge']['t'] or 0:.1f}) | {te['hedge']['n']:,} | "
                 f"{pct(te['hedge']['mean'])} | {pct(te['edge']['mean'])} ({te['edge']['t'] or 0:.1f}) | {res} |")
    ap = [r["id"] for r in results if r["approved"]]
    L += ["", f"**Aprovadas para paper trading:** {', '.join(f'`{a}`' for a in ap) if ap else 'nenhuma'}.", ""]
    return "\n".join(L) + "\n"


def run_tuning(ev: pl.DataFrame, px: pl.DataFrame, allowed: set[str]) -> list[dict]:
    paired = paired_trades(ev, px, allowed)
    return [evaluate_rule(paired, h) for h in HYPOTHESES]


def approved_rules(results: list[dict]) -> list[dict]:
    return [{"id": r["id"], **r["rule"]} for r in results if r["approved"]]


def dumps(results: list[dict]) -> str:
    return json.dumps(results, default=str, indent=1)


# =============================================================================== procura alargada + carteira
# Espaço de procura FIXO (declarado antes de correr): base × liquidez × strength mínima × filtros de meta.
LIQ_SETS = {"all": None, "L": ["L"], "M": ["M"], "S": ["S"], "LM": ["L", "M"], "MS": ["M", "S"]}
STRENGTH_MIN = (0, 50, 70)
META_FILTERS = {
    "insiders": [[], [("ceo_cfo", "==", True)], [("n_insiders", ">=", 2)], [("n_insiders", ">=", 3)],
                 [("total_value", ">=", 250_000)], [("dip_60d", "<=", -0.20)]],
    "congress": [[], [("n_members", ">=", 2)], [("amount_min", ">=", 100_000)]],
    "earnings_pead": [[], [("abs_abn", ">=", 0.08)], [("vol_x", ">=", 4)]],
    "money_flow:f13f_top": [[], [("new_position", "==", True)]],
}
EVENT_SETS = {
    "money_flow:sched_13dg": [None, ["activist_stake", "new_13d_small_mid"], ["stake_13g"]],
    "sec_8k": [None, ["material_agreement"], ["non_reliance_restatement", "delisting_notice", "bankruptcy"],
               ["agreement_terminated", "restructuring_costs", "impairment"]],
}
BASES = [("insiders", "bull"), ("congress", "bull"), ("congress", "bear"), ("money_flow:sched_13dg", "bull"),
         ("money_flow:volume_accumulation", "bull"), ("money_flow:volume_accumulation", "bear"),
         ("sec_8k", "bull"), ("sec_8k", "bear"), ("contracts", "bull"),
         ("earnings_pead", "bull"), ("earnings_pead", "bear"),
         ("money_flow:f13f_top", "bull"), ("money_flow:f13f_consensus", "bull")]


def search_space(horizons: tuple[int, ...] = HORIZONS_SEARCH) -> list[dict]:
    rules = []
    for strat, d in BASES:
        for liq_name, liq in LIQ_SETS.items():
            for smin in STRENGTH_MIN:
                for meta in META_FILTERS.get(strat, [[]]):
                    for evs in EVENT_SETS.get(strat, [None]):
                        for h in horizons:
                            rid = (f"{strat}|{d}|h={h}|liq={liq_name}|s>={smin}|"
                                   + ",".join(f"{f}{o}{v}" for f, o, v in meta) + (f"|ev={'+'.join(evs)}" if evs else ""))
                            rules.append({"id": rid, "strat": strat, "direction": d, "h": h, "liq": liq,
                                          "min_strength": smin, "meta": meta, "event_types": evs, "why": "procura"})
    return rules


def search(paired: pl.DataFrame, top_k: int = 10, min_n_train: int = 100) -> tuple[list[dict], int]:
    """Avalia todo o espaço no TREINO; escolhe as top_k por t do retorno coberto (n ≥ min_n_train, coberto e
    vs aleatório > 0). O teste é calculado mas NÃO entra na escolha. Devolve (escolhidas, nº de variantes testadas).
    Para não escolher 8 horizontes da mesma regra, fica só o melhor horizonte de cada regra.
    """
    space = [r for r in search_space() if f"abn_hedge_{r['h']}" in paired.columns]
    train = paired.filter(pl.col("entry_date") < SPLIT)
    best: dict[str, tuple[float, dict]] = {}
    for r in space:
        x = train.filter(rule_expr(r) & (pl.col("strength") >= r["min_strength"]))
        h, dd = _stats(x[f"abn_hedge_{r['h']}"]), _stats(x[f"diff_{r['h']}"])
        if h["n"] >= min_n_train and (h["mean"] or 0) > 0 and (dd["mean"] or 0) > 0 and h["t"]:
            key = r["id"].replace(f"|h={r['h']}|", "|")
            if key not in best or h["t"] > best[key][0]:
                best[key] = (h["t"], r)
    ranked = sorted(best.values(), key=lambda z: -z[0])
    return [evaluate_rule(paired, r) for _, r in ranked[:top_k]], len(space)


def portfolio(trades: pl.DataFrame, px: pl.DataFrame, start: date | None = None, end: date | None = None,
              h: int = H) -> dict:
    """Carteira simplificada em retorno ABSOLUTO com detenção fixa de h sessões.

    O calendário de sessões (do SPY) é dividido em blocos de h sessões; em cada bloco, o capital todo vai em
    partes iguais para os trades que entram nesse bloco (retorno líquido a h sessões; bear = vendido); blocos
    sem trades = caixa a 0%. Compara com o SPY comprado e mantido nos mesmos blocos. Aproximação: assume que
    cada trade sai no fim do seu bloco.
    """
    col = f"net_{h}"
    spy = px.filter(pl.col("ticker") == "SPY").select("date", "close").sort("date")
    if start:
        spy = spy.filter(pl.col("date") >= start)
    if end:
        spy = spy.filter(pl.col("date") < end)
    t = trades.filter(pl.col(col).is_not_null()) if col in trades.columns else trades.head(0)
    if start:
        t = t.filter(pl.col("entry_date") >= start)
    if end:
        t = t.filter(pl.col("entry_date") < end)
    if spy.height < h + 1:
        return {"months": 0}
    t = t.unique(["ticker", "entry_date", "direction"])  # o mesmo trade vindo de 2 regras conta uma vez
    sess = spy.with_columns(block=(pl.int_range(pl.len()) // h).cast(pl.Int64))
    blocks = sess.group_by("block").agg(d0=pl.col("date").first(), c0=pl.col("close").first(),
                                       c1=pl.col("close").last()).sort("block")
    # retorno do SPY no bloco b: fecho do último dia do bloco anterior → fecho do último dia do bloco b
    blocks = blocks.with_columns(sr=(pl.col("c1") / pl.col("c1").shift(1) - 1).fill_null(pl.col("c1") / pl.col("c0") - 1))
    tb = t.join(sess.select(pl.col("date").alias("entry_date"), "block"), on="entry_date", how="inner")
    m = tb.group_by("block").agg(r=pl.col(col).mean(), n=pl.len())
    j = blocks.join(m, on="block", how="left").with_columns(pl.col("r").fill_null(0.0), pl.col("n").fill_null(0)).sort("block")
    j = j.with_columns(eq=(1 + pl.col("r")).cum_prod(), spy_eq=(1 + pl.col("sr")).cum_prod())
    j = j.with_columns(dd=1 - pl.col("eq") / pl.col("eq").cum_max())
    tot, spy_tot = float(j["eq"][-1] - 1), float(j["spy_eq"][-1] - 1)
    years = max(spy.height / 252, 1 / 252)
    return {"months": round(spy.height / 21, 1), "blocks": j.height, "h": h, "trades": int(j["n"].sum()),
            "total": tot, "spy_total": spy_tot, "cagr": (1 + tot) ** (1 / years) - 1,
            "spy_cagr": (1 + spy_tot) ** (1 / years) - 1, "max_dd": float(j["dd"].max()),
            "ratio_vs_spy": (tot / spy_tot) if spy_tot > 0 else None,
            "from": str(spy["date"][0]), "to": str(spy["date"][-1])}
