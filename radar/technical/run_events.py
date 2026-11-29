"""Corrida de investigação da camada event-driven: `python -m radar.technical.run_events`.

Mesmo universo (S&P 500 point-in-time), mesmas regras de execução, custos, controlo aleatório e divisão
treino/validação da corrida técnica; o teste (dez/2025 →) continua selado.
Relatório: reports/events_<data>.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl

from radar.core.config import settings
from radar.technical import backtest as bt
from radar.technical import events as evm
from radar.technical import plugins as pg
from radar.technical import universe as un
from radar.technical.features import add_features, pivots
from radar.technical.policy import Policy, load as load_policy
from radar.technical.run import BENCH, SPLITS, dividends, fmt, membership, total_return_index
from radar.technical.state import add_state, filter_by_state, with_prev_state

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--unseal-test", action="store_true")
    ap.add_argument("--draws", type=int, default=3)
    a = ap.parse_args()
    s = settings()
    policy = load_policy()
    tdir, snap = s.data_dir / "technical", s.data_dir / "backtest" / "snapshot"
    tdir.mkdir(parents=True, exist_ok=True)
    px_all = pl.scan_parquet(snap / "prices_daily.parquet").select("ticker", "date", "open", "high", "low", "close", "volume")
    start, today = date(2021, 11, 29), px_all.select(pl.col("date").max()).collect().item()
    mem = un.alias_to_prices(membership(tdir, s.secrets.wikimedia_contact, False, start, today),
                             set(px_all.select("ticker").unique().collect()["ticker"]))
    px = px_all.filter(pl.col("ticker").is_in(sorted(set(mem["ticker"]) | set(BENCH)))).collect()
    days = sorted(px.filter(pl.col("ticker") == "SPY")["date"].to_list())
    f = un.membership_mask(mem, pivots(add_features(px))).with_columns(pl.col("in_universe").fill_null(False))

    f = with_prev_state(add_state(f))
    events = evm.load_events(s.data_dir / "backtest" / "signals.parquet", days)
    sig = evm.generate(f, events)
    reg = pg.regime(px.filter(pl.col("ticker") == "SPY"))

    from radar.sources.massive import MassiveSource
    tr = total_return_index(px.filter(pl.col("ticker").is_in(BENCH)),
                            dividends(MassiveSource(s.secrets.massive_api_key), BENCH, tdir))
    splits = {k: v for k, v in SPLITS.items() if k != "test" or a.unseal_test}

    # ---- sinal a sinal
    out = bt.trade_outcomes(f, sig)
    ctrl = bt.trade_outcomes(f, pl.concat([bt.random_control(f, sig, seed=200 + i) for i in range(a.draws)]))
    per = []
    for sid in sorted(sig["strategy_id"].unique()):
        for split, (d0, d1) in splits.items():
            o = out.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
            c = ctrl.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
            m, mc = bt.trade_metrics(o), bt.trade_metrics(c)
            t_vs = float("nan")
            if m.get("trades", 0) > 1 and mc.get("trades", 0) > 1:
                se = np.sqrt(o["r"].var() / o.height + c["r"].var() / c.height)
                t_vs = (m["mean_r"] - mc["mean_r"]) / se if se else float("nan")
            ci = bt.bootstrap_ci(o.sort("date")["r"].to_numpy()) if o.height > 20 else (float("nan"),) * 2
            per.append({"strategy_id": sid, "split": split, **m, "ctrl_mean_r": mc.get("mean_r"), "t_vs_random": t_vs,
                        "ci_lo": ci[0], "ci_hi": ci[1]})
    per_df = pl.DataFrame(per)

    # ---- carteira: (1) só eventos com a política mas 100% do orçamento na família event_driven (investigação);
    #                (2) política oficial (event_driven 20%) junto com os sinais técnicos
    solo = Policy({**policy.raw, "allocation": {k: (100 if k == "event_driven" else 0) for k in policy.raw["allocation"]}})
    tech = pg.ta099_regime_filter(pg.generate(f, _weekly(px, days)), reg)
    port, curves = [], {}
    sets = {"eventos (só event-driven)": (sig.filter(~pl.col("strategy_id").str.contains("+", literal=True)), solo),
            "eventos+gatilho (só event-driven)": (sig.filter(pl.col("strategy_id").str.ends_with("+TRIG")), solo),
            "eventos+ESTADO (só event-driven)": (sig.filter(pl.col("strategy_id").str.ends_with("+STATE")), solo),
            "consenso13F+gatilho (só)": (sig.filter(pl.col("strategy_id") == "EV_F13F_CONSENSUS+TRIG"), solo),
            "política oficial: técnico+regime + eventos+gatilho": (
                pl.concat([tech, sig.filter(pl.col("strategy_id").str.ends_with("+TRIG"))]), policy),
            "política oficial com ESTADO: técnico+estado+regime + eventos+estado": (
                pl.concat([pg.ta099_regime_filter(filter_by_state(pg.generate(f, _weekly(px, days)), f), reg),
                           sig.filter(pl.col("strategy_id").str.ends_with("+STATE"))]), policy)}
    for label, (ss, pol) in sets.items():
        for split, (d0, d1) in splits.items():
            for mult in (1.0, 2.0):
                trades, curve = bt.simulate_portfolio(f, ss, pol, bt.Costs(mult=mult), d0, d1)
                cm, tm = bt.curve_metrics(curve, pol.raw["initial_equity_usd"]), bt.trade_metrics(trades)
                b = {}
                for t in BENCH:
                    x = tr.filter((pl.col("ticker") == t) & pl.col("date").is_between(curve["date"].min(), curve["date"].max()))
                    b[t] = x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")
                port.append({"set": label, "split": split, "cost_x": mult, **cm, **{f"tr_{k}": v for k, v in tm.items()},
                             "spy": b["SPY"], "qqq": b["QQQ"]})
                if mult == 1.0:
                    curves[(label, split)] = curve

    cfg = {"events": list(evm.EVENTS), "params": evm.PARAMS, "version": evm.VERSION, "policy": policy.hash,
           "splits": {k: [str(x) for x in v] for k, v in splits.items()}}
    cfg_hash = hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:12]
    exp_p = tdir / "experiments.parquet"
    exp = pl.DataFrame([{"run_at": datetime.now(timezone.utc), "config_hash": cfg_hash, "config": json.dumps(cfg, default=str),
                         "trials": 3 * len(evm.EVENTS) + 2}])
    (pl.concat([pl.read_parquet(exp_p), exp], how="vertical_relaxed") if exp_p.exists() else exp).write_parquet(exp_p)
    n_trials = int(pl.read_parquet(exp_p)["trials"].sum())
    out.write_parquet(tdir / "event_outcomes.parquet")
    report(per_df, pl.DataFrame(port), curves, cfg_hash, n_trials, events, sig, a.unseal_test)


def _weekly(px, days):
    from radar.technical.features import weekly_bars
    return weekly_bars(px, days)


def report(per, port, curves, cfg_hash, n_trials, events, sig, unsealed) -> None:
    L = [f"# Camada event-driven com ESTADO ({date.today()})", "",
         "`+STATE` = esperar até 20 sessões que o ticker esteja em ALTA curta ou média, sem BAIXA longa.",
         "⚠️ Teste já usado → só treino e validação.", "",
         "**Só investigação; conta DEMO / VIRTUAL; nada aqui é promessa de retorno.**", "",
         f"- config `{cfg_hash}` · eventos no S&P 500: {events.height} → sinais {sig.height} · tentativas registadas: {n_trials}",
         "- variantes pré-registadas: `event` (abertura seguinte) e `+TRIG` (fecho > SMA50 e > máx. 5 sessões, até 10 sessões)",
         "- saídas: stop 2×ATR, fecho < SMA50, máx. 40 sessões · custos 5 pb/lado + $1/ordem"
         + ("" if unsealed else " · **teste selado**"), "",
         "## 1. Sinal a sinal (R = múltiplos do risco até ao stop)", "",
         "| sinal | período | trades | R médio | IC 95% | t | acerto | R controlo | t vs controlo |",
         "|---|---|---:|---:|---|---:|---:|---:|---:|"]
    for r in per.sort("strategy_id", "split").iter_rows(named=True):
        L.append(f"| {r['strategy_id']} | {r['split']} | {r.get('trades', 0)} | {fmt(r.get('mean_r'), nd=3)} | "
                 f"[{fmt(r.get('ci_lo'), nd=3)}, {fmt(r.get('ci_hi'), nd=3)}] | {fmt(r.get('t'), nd=1)} | "
                 f"{fmt(r.get('win_rate'), True, 0)} | {fmt(r.get('ctrl_mean_r'), nd=3)} | {fmt(r.get('t_vs_random'), nd=1)} |")
    L += ["", "## 2. Carteira com a política de risco", "",
          "| conjunto | período | custos | retorno | Sharpe | DD máx | trades | R médio | exposição média | S&P500 TR | Nasdaq100 TR |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in port.iter_rows(named=True):
        L.append(f"| {r['set']} | {r['split']} | ×{r['cost_x']} | {fmt(r.get('total_return'), True)} | {fmt(r.get('sharpe'))} | "
                 f"{fmt(r.get('max_dd'), True)} | {r.get('tr_trades', 0)} | {fmt(r.get('tr_mean_r'), nd=3)} | "
                 f"{fmt(r.get('avg_gross'), True, 0)} | {fmt(r.get('spy'), True)} | {fmt(r.get('qqq'), True)} |")
    L += ["", "## 3. Deflated Sharpe (custos ×1)", "", "| conjunto | período | Sharpe anual | DSR |", "|---|---|---:|---:|"]
    for (label, split), c in curves.items():
        rr = c["equity"].pct_change().drop_nulls().to_numpy()
        if len(rr) < 30 or rr.std() == 0:
            continue
        z = (rr - rr.mean()) / rr.std()
        dsr = bt.deflated_sharpe(rr.mean() / rr.std(), len(rr), n_trials, float((z ** 3).mean()), float((z ** 4).mean()))
        L.append(f"| {label} | {split} | {fmt(rr.mean() / rr.std() * np.sqrt(252))} | {fmt(dsr, True, 0)} |")
    p = ROOT / "reports" / f"events_{date.today()}.md"
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(p)


if __name__ == "__main__":
    main()
