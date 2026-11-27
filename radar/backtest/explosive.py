"""Estudo das subidas explosivas (≥ +30% num dia): o que as antecede e se dá para as negociar.

  python -m radar.backtest.explosive          (usa o snapshot e o histórico do backtest; não precisa da base)

Parte 1 — precursores. Para cada dia explosivo (fecho/fecho anterior ≥ +30%, ação comum, preço real anterior ≥ $1,
liquidez 20d ≥ $1M) e para uma amostra de dias normais do mesmo universo, marca o que já era público ANTES da
abertura desse dia (9:30 de NY): insiders, 13D/13G, Congresso, contratos, acumulação de volume, PEAD, 8-K por Item
(últimos 30 dias e "noite anterior"), e o padrão de preço/volume da véspera. Daí: lift = P(sinal | explosivo) /
P(sinal | normal) e P(explosivo | sinal) — a probabilidade que pode entrar na decisão de entrada.
Também mede que fração das subidas tem um 8-K publicado NO PRÓPRIO DIA (antes da abertura ou durante a sessão).

Parte 2 — teste negociável, regras fixadas antes de correr: comprar na ABERTURA (preço conhecido nessa hora) quando
(a) houve 8-K antes da abertura, (b) a abertura sobe ≥ 10% / ≥ 20% face ao fecho anterior, ou (a)+(b); sair no fecho
do próprio dia (horas) ou 1, 2, 3, 5 sessões depois. Custos de ida e volta pela liquidez (L/M/S 10/20/40 pb) +
50 pb de slippage extra na abertura em ações que abrem com gap. Treino ≤ 2024, teste 2025+.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

from radar.backtest import data, engine

EXPLOSIVE = 0.30
SPLIT = date(2025, 1, 1)
NY = "America/New_York"
ITEMS = ("1.01", "1.02", "2.01", "2.02", "3.01", "3.02", "5.02", "7.01", "8.01")
HOLDS = (0, 1, 2, 3, 5)  # 0 = fecho do próprio dia (detenção de horas)


# =============================================================================== painel diário
def stock_days(prices: pl.DataFrame, splits: pl.DataFrame | None, stocks: set[str], min_adv: float = 1e6,
               min_price: float = 1.0) -> pl.DataFrame:
    """Uma linha por ação/dia com o que se sabia na véspera e o que aconteceu no dia e depois."""
    p = prices.filter(pl.col("ticker").is_in(list(stocks))).select(
        "ticker", pl.col("date").cast(pl.Date), "open", "high", "close", "volume").drop_nulls(["open", "close"])
    p = engine.unadjusted_factor(p.filter((pl.col("close") > 0) & (pl.col("open") > 0)), splits)
    p = p.sort("ticker", "date").with_columns(
        prev_date=pl.col("date").shift(1).over("ticker"),
        prev_close=pl.col("close").shift(1).over("ticker"),
        prev_raw=(pl.col("close") * pl.col("raw_factor")).shift(1).over("ticker"),
        avg_vol=pl.col("volume").rolling_mean(20, min_samples=10).shift(1).over("ticker"),
        adv20=(pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=10).shift(1).over("ticker"),
        vol_x_prev=(pl.col("volume") / pl.col("volume").rolling_mean(20, min_samples=10).shift(1)).shift(1).over("ticker"),
        ret5_prev=(pl.col("close").shift(1) / pl.col("close").shift(6) - 1).over("ticker"),
        ret20_prev=(pl.col("close").shift(1) / pl.col("close").shift(21) - 1).over("ticker"),
        dd252_prev=(pl.col("close").shift(1) / pl.col("close").shift(1).rolling_max(252, min_samples=60) - 1).over("ticker"),
        **{f"close_f{k}": pl.col("close").shift(-k).over("ticker") for k in HOLDS if k > 0},
    )
    p = p.with_columns(ret=pl.col("close") / pl.col("prev_close") - 1, gap=pl.col("open") / pl.col("prev_close") - 1,
                       liq=engine.liquidity_bucket(pl.col("adv20")))
    # retornos absurdos (> +1000% ou −100%) = erro de dados / ticker reutilizado
    return p.filter((pl.col("adv20") >= min_adv) & (pl.col("prev_raw") >= min_price) & pl.col("ret").is_between(-0.95, 10))


# =============================================================================== precursores
def ny_open_utc(d: pl.Expr) -> pl.Expr:
    """9:30 de NY do dia d, em UTC."""
    return (d.cast(pl.Datetime("us")) + pl.duration(hours=9, minutes=30)).dt.replace_time_zone(NY).dt.convert_time_zone("UTC")


def ny_close_utc(d: pl.Expr) -> pl.Expr:
    return (d.cast(pl.Datetime("us")) + pl.duration(hours=16)).dt.replace_time_zone(NY).dt.convert_time_zone("UTC")


def last_before(days: pl.DataFrame, events: pl.DataFrame, name: str, at: str = "open_utc") -> pl.DataFrame:
    """Para cada (ticker, dia), a hora do último evento público estritamente antes de `at` → coluna `{name}_t`."""
    e = events.select("ticker", pl.col("t").alias(f"{name}_t")).drop_nulls().sort(f"{name}_t")
    return days.sort(at).join_asof(e, left_on=at, right_on=f"{name}_t", by="ticker", strategy="backward",
                                   allow_exact_matches=False, check_sortedness=False)


def add_precursors(days: pl.DataFrame, sigs: pl.DataFrame, k8: pl.DataFrame) -> pl.DataFrame:
    """Flags booleanas: sinal público nos N dias antes da abertura; 8-K na noite anterior / no próprio dia."""
    d = days.with_columns(open_utc=ny_open_utc(pl.col("date")), close_utc=ny_close_utc(pl.col("date")),
                          prev_close_utc=ny_close_utc(pl.col("prev_date")))  # fecho da SESSÃO anterior
    groups = {
        "insiders": sigs.filter((pl.col("strategy") == "insiders") & (pl.col("direction") == "bull")),
        "ins_cluster": sigs.filter(pl.col("event_type") == "insider_cluster"),
        "d13": sigs.filter(pl.col("sub_type") == "sched_13d"),
        "g13": sigs.filter(pl.col("sub_type") == "sched_13g"),
        "congress_buy": sigs.filter((pl.col("strategy") == "congress") & (pl.col("direction") == "bull")),
        "contracts": sigs.filter(pl.col("strategy") == "contracts"),
        "accumulation": sigs.filter((pl.col("sub_type") == "volume_accumulation") & (pl.col("direction") == "bull")),
        "pead_up": sigs.filter((pl.col("strategy") == "earnings_pead") & (pl.col("direction") == "bull")),
    }
    windows = {"insiders": 30, "ins_cluster": 30, "d13": 30, "g13": 30, "congress_buy": 30, "contracts": 30,
               "accumulation": 5, "pead_up": 10}
    for name, g in groups.items():
        if g.is_empty():
            d = d.with_columns(pl.lit(False).alias(name))
            continue
        d = last_before(d, g.select("ticker", pl.col("public_time").alias("t")), name)
        d = d.with_columns((pl.col(f"{name}_t").is_not_null()
                            & (pl.col("open_utc") - pl.col(f"{name}_t") <= pl.duration(days=windows[name]))).alias(name)
                           ).drop(f"{name}_t")
    # 8-K: hora de aceitação (UTC)
    k = k8.filter(pl.col("ticker").is_not_null()).with_columns(
        t=pl.col("updated").str.to_datetime(time_zone="UTC", strict=False)).drop_nulls("t")
    for it in ("any",) + ITEMS:
        sub = k if it == "any" else k.filter(pl.col("items").list.contains(it))
        tag = "k8" if it == "any" else f"k8_{it.replace('.', '_')}"
        # 30 dias antes da abertura
        d = last_before(d, sub.select("ticker", "t"), tag)
        d = d.with_columns(
            (pl.col(f"{tag}_t").is_not_null() & (pl.col("open_utc") - pl.col(f"{tag}_t") <= pl.duration(days=30))).alias(f"{tag}_30d"),
            (pl.col(f"{tag}_t").is_not_null() & (pl.col(f"{tag}_t") > pl.col("prev_close_utc"))
             ).alias(f"{tag}_premarket")).drop(f"{tag}_t")
    # 8-K durante a sessão (9:30–16:00): só serve para negociar intradiário, não é precursor
    intraday = k.select("ticker", "t")
    d = last_before(d, intraday, "k8_day", at="close_utc")
    d = d.with_columns((pl.col("k8_day_t").is_not_null() & (pl.col("k8_day_t") >= pl.col("open_utc"))).alias("k8_intraday")
                       ).drop("k8_day_t")
    return d.with_columns(
        volume_spike_prev=(pl.col("vol_x_prev") >= 3).fill_null(False),
        run_up_5d=(pl.col("ret5_prev") >= 0.20).fill_null(False),
        crashed_52w=(pl.col("dd252_prev") <= -0.70).fill_null(False),
        sub_5usd=(pl.col("prev_raw") < 5),
        liq_S=(pl.col("liq") == "S"),
    )


FEATURES = ["insiders", "ins_cluster", "d13", "g13", "congress_buy", "contracts", "accumulation", "pead_up",
            "k8_30d", "k8_premarket"] + [f"k8_{i.replace('.', '_')}_premarket" for i in ITEMS] + \
           [f"k8_{i.replace('.', '_')}_30d" for i in ("1.01", "3.02", "8.01")] + \
           ["volume_spike_prev", "run_up_5d", "crashed_52w", "sub_5usd", "liq_S"]


def lift_table(expl: pl.DataFrame, ctrl: pl.DataFrame, n_normal_total: int) -> pl.DataFrame:
    """Lift e P(explosivo | sinal), corrigindo a amostragem dos dias normais."""
    rows = []
    scale = n_normal_total / max(ctrl.height, 1)
    for f in FEATURES:
        if f not in expl.columns:
            continue
        a = int(expl[f].sum())
        b = int(ctrl[f].sum())
        pe, pc = a / max(expl.height, 1), b / max(ctrl.height, 1)
        p_expl = a / (a + b * scale) if (a + b) else None
        rows.append({"feature": f, "explosive_with": a, "pct_explosive": pe, "pct_normal": pc,
                     "lift": (pe / pc) if pc else None, "p_explosive_given": p_expl})
    return pl.DataFrame(rows).sort("lift", descending=True, nulls_last=True)


# =============================================================================== teste negociável
RULES = {
    "8K_premarket": pl.col("k8_premarket"),
    "gap10": pl.col("gap") >= 0.10,
    "gap20": pl.col("gap") >= 0.20,
    "8K_premarket_gap10": pl.col("k8_premarket") & (pl.col("gap") >= 0.10),
    "8K_premarket_gap20": pl.col("k8_premarket") & (pl.col("gap") >= 0.20),
    "8K_1.01_premarket_gap10": pl.col("k8_1_01_premarket") & (pl.col("gap") >= 0.10),
    "8K_8.01_premarket_gap10": pl.col("k8_8_01_premarket") & (pl.col("gap") >= 0.10),
    "8K_2.02_premarket_gap10": pl.col("k8_2_02_premarket") & (pl.col("gap") >= 0.10),
    "insiders30_gap10": pl.col("insiders") & (pl.col("gap") >= 0.10),
    "volspike_gap10": pl.col("volume_spike_prev") & (pl.col("gap") >= 0.10),
}


def open_entry_returns(d: pl.DataFrame) -> pl.DataFrame:
    """Compra na abertura; saída no fecho do dia (h=0) ou h sessões depois; líquido de custos."""
    cost = pl.col("liq").replace_strict(engine.LIQ_COST_BPS, return_dtype=pl.Float64) / 1e4 \
        + pl.when(pl.col("gap").abs() >= 0.05).then(0.005).otherwise(0.0)
    out = d.with_columns(entry=pl.col("open"), _cost=cost)
    cols = {"r_0": pl.col("close") / pl.col("entry") - 1 - pl.col("_cost")}
    for k in HOLDS:
        if k > 0:
            cols[f"r_{k}"] = pl.col(f"close_f{k}") / pl.col("entry") - 1 - pl.col("_cost")
    return out.with_columns(**{k: v.clip(-0.95, 10) for k, v in cols.items()})


def rule_stats(d: pl.DataFrame) -> list[dict]:
    rows = []
    for name, e in RULES.items():
        sub = d.filter(e.fill_null(False))
        for part, x in (("treino", sub.filter(pl.col("date") < SPLIT)), ("teste", sub.filter(pl.col("date") >= SPLIT))):
            row = {"rule": name, "part": part, "n": x.height}
            for k in HOLDS:
                c = x[f"r_{k}"].drop_nulls()
                n = c.len()
                sd = c.std() if n > 1 else None
                row[f"mean_{k}"] = c.mean() if n else None
                row[f"t_{k}"] = (c.mean() / sd * math.sqrt(n)) if sd else None
                row[f"hit_{k}"] = (c > 0).mean() if n else None
                row[f"median_{k}"] = c.median() if n else None
            row["p_up30_day"] = (x["ret"] >= EXPLOSIVE).mean() if x.height else None
            rows.append(row)
    return rows


# =============================================================================== relatório
def pct(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.{nd}f}%"


def report(lifts: pl.DataFrame, n_expl: int, n_days: int, same_day: dict, rules: list[dict], by_year: pl.DataFrame,
           generated: str) -> str:
    L = [f"# Subidas explosivas (≥ +30% num dia) — {generated}", "",
         f"Universo: ações comuns, preço real na véspera ≥ $1, liquidez 20d ≥ $1M/dia. {n_days:,} dias-ação; "
         f"**{n_expl:,} dias explosivos** ({n_expl / max(n_days, 1) * 100:.3f}% — cerca de 1 em {n_days // max(n_expl, 1):,}).", "",
         "## Catalisador no próprio dia", "",
         f"(8-K medidos nas {same_day['n_covered']:,} subidas de empresas com histórico de 8-K.)", "",
         f"- 8-K publicado na noite anterior / antes da abertura: **{same_day['premarket'] * 100:.0f}%** das subidas "
         f"(vs {same_day['premarket_normal'] * 100:.1f}% dos dias normais).",
         f"- 8-K publicado durante a sessão: {same_day['intraday'] * 100:.0f}% (vs {same_day['intraday_normal'] * 100:.1f}%).",
         f"- Abertura já ≥ +10% face ao fecho anterior: {same_day['gap10'] * 100:.0f}% das subidas "
         f"(o resto da subida acontece durante a sessão).", "",
         "## O que já era público ANTES da abertura (precursores)", "",
         "Lift = quantas vezes o sinal é mais frequente antes de um dia explosivo do que num dia normal. "
         "P(explosivo | sinal) = probabilidade de o dia ser explosivo quando o sinal está presente "
         f"(base: {n_expl / max(n_days, 1) * 100:.3f}%).", "",
         "| Sinal antes da abertura | % dos explosivos | % dos dias normais | Lift | P(explosivo \\| sinal) |",
         "|---|---|---|---|---|"]
    for r in lifts.iter_rows(named=True):
        L.append(f"| {r['feature']} | {r['pct_explosive'] * 100:.1f}% | {r['pct_normal'] * 100:.2f}% | "
                 f"{(r['lift'] or 0):.1f}× | {(r['p_explosive_given'] or 0) * 100:.2f}% |")
    L += ["", "## Teste negociável: compra na abertura, saída no fecho do dia (0) ou 1–5 sessões depois", "",
          "Líquido de custos (10/20/40 pb pela liquidez + 50 pb de slippage em aberturas com gap ≥ 5%). Regras fixadas "
          "antes de correr. Treino ≤ 2024; teste 2025+. Com ~10 regras × 5 detenções, um t abaixo de ~2,8 pode ser acaso.", "",
          "| Regra | Período | n | Dia (horas) | 1 sessão | 2 | 3 | 5 | Hit (dia) | Dias ≥ +30% |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rules:
        cells = " | ".join(f"{pct(r[f'mean_{k}'])} (t {r[f't_{k}'] or 0:.1f})" for k in HOLDS)
        L.append(f"| {r['rule']} | {r['part']} | {r['n']:,} | {cells} | {(r['hit_0'] or 0) * 100:.0f}% | "
                 f"{(r['p_up30_day'] or 0) * 100:.1f}% |")
    L += ["", "## Dias explosivos por ano", "", "| Ano | Dias explosivos | Dias-ação | % |", "|---|---|---|---|"]
    for r in by_year.iter_rows(named=True):
        L.append(f"| {r['ano']} | {r['expl']:,} | {r['n']:,} | {r['expl'] / r['n'] * 100:.3f}% |")
    L += ["", "## Leitura", "",
          "- Os precursores com lift alto continuam a ter P(explosivo | sinal) baixa em termos absolutos: são raros os "
          "dias explosivos. Servem como fator de prioridade, não como certeza.",
          "- A maior parte das subidas é causada por notícias do próprio dia; antecipá-las antes da abertura não é possível "
          "com estes dados — o que é possível é reagir depressa (8-K em 2 min, abertura).",
          "- Média diária de +3%: nenhum resultado aqui se aproxima disso de forma sustentada; ver valores acima."]
    return "\n".join(L) + "\n"


def main() -> int:
    from radar.core.config import settings
    from radar.core.logging import get_logger, setup_logging
    s = settings()
    setup_logging(s.secrets.all_values(), s.log_dir / "backtest.log")
    log = get_logger("explosive")
    root = s.data_dir / "backtest"
    snap, hist = root / "snapshot", root / "history"
    meta = data.meta_from_tickers(data.load_tickers(snap))
    stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
    splits = pl.read_parquet(hist / "massive_splits.parquet") if (hist / "massive_splits.parquet").exists() else None
    prices = pl.read_parquet(snap / "prices_daily.parquet", columns=["ticker", "date", "open", "high", "close", "volume"])
    days = stock_days(prices, splits, stocks)
    del prices
    log.info("explosive_days", days=days.height, explosive=int((days["ret"] >= EXPLOSIVE).sum()))
    sigs = pl.read_parquet(root / "signals.parquet")
    k8 = pl.read_parquet(hist / "sec_8k.parquet")
    normal_n = int((days["ret"] < EXPLOSIVE).sum())
    ctrl_keys = days.filter(pl.col("ret") < EXPLOSIVE).sample(min(400_000, normal_n), seed=11).select("ticker", "date") \
        .with_columns(in_ctrl=pl.lit(True))
    # dias com 8-K antes da abertura: cada 8-K → 1.ª sessão da ação cuja abertura é depois da aceitação
    kt = k8.filter(pl.col("ticker").is_not_null()).with_columns(
        t=pl.col("updated").str.to_datetime(time_zone="UTC", strict=False)).drop_nulls("t").select("ticker", "t").sort("t")
    sess = days.select("ticker", "date", "prev_date").with_columns(open_utc=ny_open_utc(pl.col("date")),
                                                                   prev_close_utc=ny_close_utc(pl.col("prev_date")))
    pre = (kt.join_asof(sess.sort("open_utc"), left_on="t", right_on="open_utc", by="ticker", strategy="forward",
                        check_sortedness=False)
           .filter(pl.col("date").is_not_null() & (pl.col("t") > pl.col("prev_close_utc"))).select("ticker", "date").unique())
    keys = pl.concat([days.filter((pl.col("ret") >= EXPLOSIVE) | (pl.col("gap") >= 0.10)).select("ticker", "date"),
                      ctrl_keys.select("ticker", "date"), pre]).unique()
    panel = add_precursors(days.join(keys, on=["ticker", "date"], how="inner"), sigs, k8) \
        .join(ctrl_keys, on=["ticker", "date"], how="left").with_columns(pl.col("in_ctrl").fill_null(False))
    log.info("explosive_panel", rows=panel.height)
    e = panel.filter(pl.col("ret") >= EXPLOSIVE)
    c = panel.filter(pl.col("in_ctrl"))
    expl = e
    lifts = lift_table(e, c, normal_n)
    # o histórico de 8-K só cobre empresas com market cap atual: medir os 8-K dentro dessas empresas
    covered = k8["ticker"].drop_nulls().unique().to_list()
    ec, cc = e.filter(pl.col("ticker").is_in(covered)), c.filter(pl.col("ticker").is_in(covered))
    normal_cov = int(days.filter(pl.col("ticker").is_in(covered) & (pl.col("ret") < EXPLOSIVE)).height)
    lifts_cov = lift_table(ec, cc, normal_cov)
    same_day = {"premarket": ec["k8_premarket"].mean(), "premarket_normal": cc["k8_premarket"].mean(),
                "intraday": ec["k8_intraday"].mean(), "intraday_normal": cc["k8_intraday"].mean(),
                "gap10": (e["gap"] >= 0.10).mean(), "n_covered": ec.height}
    # teste negociável: o painel tem TODOS os dias com gap ≥ 10% e TODOS os dias com 8-K antes da abertura
    rules = rule_stats(open_entry_returns(panel.filter(pl.col("k8_premarket") | (pl.col("gap") >= 0.10))))
    by_year = days.group_by(pl.col("date").dt.year().alias("ano")).agg(
        n=pl.len(), expl=(pl.col("ret") >= EXPLOSIVE).sum()).sort("ano")
    today = datetime.now(timezone.utc).date().isoformat()
    md = report(lifts, expl.height, days.height, same_day, rules, by_year, today)
    md += "\n## Só empresas com histórico de 8-K (market cap atual) — " + f"{ec.height:,} dias explosivos\n\n" \
          "| Sinal antes da abertura | % dos explosivos | % dos dias normais | Lift | P(explosivo \\| sinal) |\n|---|---|---|---|---|\n"
    md += "\n".join(f"| {r['feature']} | {r['pct_explosive'] * 100:.1f}% | {r['pct_normal'] * 100:.2f}% | "
                    f"{(r['lift'] or 0):.1f}× | {(r['p_explosive_given'] or 0) * 100:.2f}% |"
                    for r in lifts_cov.iter_rows(named=True)) + "\n"
    out = root / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"explosive_{today}.md").write_text(md, encoding="utf-8")
    (out / f"explosive_{today}.json").write_text(json.dumps({"lifts": lifts.to_dicts(), "rules": rules,
                                                             "same_day": same_day}, default=str, indent=1), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
