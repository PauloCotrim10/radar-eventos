"""Investigação do TA001 ORB_5M: `python -m radar.technical.run_orb [--n 100]`.

Amostra: as N ações do S&P 500 com maior volume em dólares nas 60 sessões ANTES de 2024-01-02 (escolha
point-in-time, sem olhar para o futuro). Período: 2024-01-02 → 2025-11-28 (treino até 2024-11-29, validação depois).
O período de teste (dez/2025 →) já foi usado no projeto → fica de fora; confirmação só com dados novos (shadow).
"""

from __future__ import annotations

import argparse
import gc
import json
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from radar.core.config import settings
from radar.technical import backtest as bt
from radar.technical import intraday as iv
from radar.technical import universe as un
from radar.technical.policy import Policy, load as load_policy
from radar.technical.run import BENCH, dividends, fmt, membership, total_return_index
from radar.technical.state import add_state

ROOT = Path(__file__).resolve().parents[2]
START, END = date(2024, 1, 2), date(2025, 11, 28)
SPLITS = {"train": (START, date(2024, 11, 29)), "validation": (date(2024, 12, 2), END)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    a = ap.parse_args()
    s = settings()
    policy = load_policy()
    tdir, snap = s.data_dir / "technical", s.data_dir / "backtest" / "snapshot"
    px_all = pl.scan_parquet(snap / "prices_daily.parquet").select("ticker", "date", "open", "high", "low", "close", "volume")
    mem = un.alias_to_prices(membership(tdir, s.secrets.wikimedia_contact, False, date(2021, 11, 29), END),
                             set(px_all.select("ticker").unique().collect()["ticker"]))
    members0 = set(un.members_on(mem, START))
    adv = (px_all.filter(pl.col("ticker").is_in(list(members0)) & pl.col("date").is_between(date(2023, 10, 1), date(2023, 12, 29)))
           .group_by("ticker").agg(dv=(pl.col("close") * pl.col("volume")).mean()).collect().sort("dv", descending=True))
    sample = adv.head(a.n)["ticker"].to_list()

    daily = px_all.filter(pl.col("ticker").is_in(sample + ["SPY"]) & (pl.col("date") >= date(2022, 6, 1))).collect()
    st = iv.prev_session_state(add_state(daily))
    mem_mask = un.membership_mask(mem, daily.select("ticker", "date"))

    from radar.sources.massive import MassiveSource
    massive = MassiveSource(s.secrets.massive_api_key, cache_dir=None)
    slip = bt.Costs().slip()
    all_tr = []
    for i, t in enumerate(sample):
        bars = iv.fetch_5m(massive, t, START, END, tdir / "intraday")
        all_tr += iv.orb_trades(bars, t, slip)
        del bars
        if i % 20 == 0:
            gc.collect()
            print(f"{i + 1}/{len(sample)} {t}", flush=True)
    tr = pl.DataFrame(all_tr)
    # só dias em que o ticker é membro do S&P 500
    tr = tr.join(mem_mask.filter(pl.col("in_universe")).select("ticker", "date"), on=["ticker", "date"], how="semi")
    tr = tr.join(st, on=["ticker", "date"], how="left")
    spy_days = sorted(daily.filter(pl.col("ticker") == "SPY")["date"].to_list())
    variants = {"TA001_ORB_5M": tr, "TA001_ORB_5M+STATE": tr.filter(iv.STATE_OK.fill_null(False))}

    per, port = [], []
    trx = total_return_index(px_all.filter(pl.col("ticker").is_in(BENCH)).select("ticker", "date", "close").collect(),
                             dividends(massive, BENCH, tdir))
    for name, v in variants.items():
        for split, (d0, d1) in SPLITS.items():
            o = v.filter(pl.col("date").is_between(d0, d1))
            m = bt.trade_metrics(o)
            ci = bt.bootstrap_ci(o.sort("date", "entry_tm")["r"].to_numpy()) if o.height > 20 else (float("nan"),) * 2
            by_reason = o.group_by("reason").len().sort("reason").rows() if not o.is_empty() else []
            per.append({"strategy_id": name, "split": split, **m, "ci_lo": ci[0], "ci_hi": ci[1],
                        "reasons": ", ".join(f"{k} {n}" for k, n in by_reason)})
            for cx in (1.0, 2.0):
                oo = o.with_columns(exit=pl.col("exit") * (1 - (cx - 1) * slip), entry=pl.col("entry") * (1 + (cx - 1) * slip))
                sdays = [d for d in spy_days if d0 <= d <= d1]
                curve = iv.simulate_day_portfolio(oo, policy.raw["initial_equity_usd"], policy, fee=1.0 * cx, days=sdays)
                if curve.is_empty():
                    continue
                cm = bt.curve_metrics(curve.with_columns(gross=pl.lit(0.0)), policy.raw["initial_equity_usd"])
                x = trx.filter((pl.col("ticker") == "SPY") & pl.col("date").is_between(d0, d1)).sort("date")
                port.append({"strategy_id": name, "split": split, "cost_x": cx, **cm, "trades": int(curve["trades"].sum()),
                             "spy": x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")})
    tr.write_parquet(tdir / "orb_trades.parquet")
    exp_p = tdir / "experiments.parquet"
    exp = pl.DataFrame([{"run_at": datetime.now(timezone.utc), "config_hash": "orb_5m_v0.1.0",
                         "config": json.dumps({"params": {k: str(v) for k, v in iv.PARAMS.items()}, "n": a.n}), "trials": 2}])
    (pl.concat([pl.read_parquet(exp_p), exp], how="vertical_relaxed") if exp_p.exists() else exp).write_parquet(exp_p)
    report(pl.DataFrame(per), pl.DataFrame(port), sample, int(pl.read_parquet(exp_p)["trials"].sum()))


def report(per: pl.DataFrame, port: pl.DataFrame, sample: list[str], n_trials: int) -> None:
    L = [f"# TA001 ORB_5M — intradiário ({date.today()})", "",
         "**Só investigação; conta DEMO / VIRTUAL; nada aqui é promessa de retorno.**", "",
         f"- amostra: {len(sample)} ações do S&P 500 mais líquidas antes de 2024-01-02 (point-in-time); barras de 5 min (Massive)",
         "- regras pré-registadas: OR = 1.ª barra de 5 min; RVOL ≥ 1,5× (média de 20 sessões da 1.ª barra); fecho > ORH até às 11:00; "
         "entrada na barra seguinte; stop ORL; alvo 2R; saída às 15:55",
         "- `+STATE`: no fecho da véspera, ALTA média ou CONSOLIDAÇÃO curta, sem BAIXA longa",
         f"- custos 5 pb/lado + $1/ordem (×2 no stress) · tentativas registadas no projeto: {n_trials}",
         "- ⚠️ só treino (2024-01 → 2024-11) e validação (2024-12 → 2025-11): o período de teste já foi usado.", "",
         "## 1. Trade a trade", "",
         "| variante | período | trades | R médio | IC 95% | t | acerto | PF | saídas |", "|---|---|---:|---:|---|---:|---:|---:|---|"]
    for r in per.iter_rows(named=True):
        L.append(f"| {r['strategy_id']} | {r['split']} | {r.get('trades', 0)} | {fmt(r.get('mean_r'), nd=3)} | "
                 f"[{fmt(r.get('ci_lo'), nd=3)}, {fmt(r.get('ci_hi'), nd=3)}] | {fmt(r.get('t'), nd=1)} | "
                 f"{fmt(r.get('win_rate'), True, 0)} | {fmt(r.get('profit_factor'))} | {r['reasons']} |")
    L += ["", "## 2. Carteira intradiária com a política (0,25% risco/trade, 5%/posição, 50% bruto, 10 em simultâneo)", "",
          "| variante | período | custos | retorno | Sharpe | DD máx | trades | S&P500 TR |", "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in port.iter_rows(named=True):
        L.append(f"| {r['strategy_id']} | {r['split']} | ×{r['cost_x']} | {fmt(r.get('total_return'), True)} | "
                 f"{fmt(r.get('sharpe'))} | {fmt(r.get('max_dd'), True)} | {r['trades']} | {fmt(r.get('spy'), True)} |")
    p = ROOT / "reports" / f"orb_{date.today()}.md"
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(p)


if __name__ == "__main__":
    main()
