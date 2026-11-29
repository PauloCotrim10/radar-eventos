"""Camada event-driven FORA do S&P 500: `python -m radar.technical.run_events_broad`.

Universo point-in-time (decisão do utilizador, 2026-11-29): ações ordinárias (type CS) que NÃO são membros do
S&P 500 nessa data, preço ≥ $5 e volume médio em dólares das 20 sessões ANTERIORES ≥ $2M. Por escalão de liquidez
(a mesma classificação do backtest do radar, radar/backtest/engine.py::liquidity_bucket):
L ≥ $50M/dia, M $10–50M, S $2–10M — custos por lado 5 / 10 / 20 pb (+ $1 por ordem).

Eventos, variantes (`event` / `+TRIG`), saídas, política de risco, divisão e teste selado: iguais a run_events.py.
Controlo aleatório: mesmo dia, mesmo escalão, ticker sorteado entre os elegíveis com algum evento no histórico
(limite de memória: só carregamos os ~7 000 tickers com eventos; documentado no relatório).
"""

from __future__ import annotations

import argparse
import gc
import random
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from radar.backtest.engine import liquidity_bucket
from radar.core.config import settings
from radar.technical import backtest as bt
from radar.technical import events as evm
from radar.technical import universe as un
from radar.technical.policy import Policy, load as load_policy
from radar.technical.run import BENCH, SPLITS, dividends, fmt, membership, total_return_index
from radar.technical.state import add_state

ROOT = Path(__file__).resolve().parents[2]
BUCKET_BPS = {"L": 5.0, "M": 10.0, "S": 20.0}


def sb_all(sig: pl.DataFrame, b: str) -> pl.DataFrame:
    return sig.filter(pl.col("bucket") == b).drop("bucket")


def lean_features(px: pl.DataFrame) -> pl.DataFrame:
    """Só o que a camada de eventos e o simulador precisam (float32 para caber em memória)."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    prev = by(pl.col("close").shift(1))
    tr = pl.max_horizontal(pl.col("high") - pl.col("low"), (pl.col("high") - prev).abs(), (pl.col("low") - prev).abs())
    f = px.sort("ticker", "date").with_columns(
        atr14=by(tr.ewm_mean(alpha=1 / 14, adjust=False, min_samples=14)),
        sma5=by(pl.col("close").rolling_mean(5)), sma20=by(pl.col("close").rolling_mean(20)),
        sma50=by(pl.col("close").rolling_mean(50)),
        ema21=by(pl.col("close").ewm_mean(span=21, adjust=False, min_samples=21)),
        adv20=by((pl.col("close") * pl.col("volume")).shift(1).rolling_mean(20)),
    )
    return f.with_columns(pl.col(pl.Float64).cast(pl.Float32))


def random_control_bucket(f: pl.DataFrame, signals: pl.DataFrame, seed: int) -> pl.DataFrame:
    rng = random.Random(seed)
    el = f.filter(pl.col("in_universe")).select("date", "bucket", "ticker", "close")
    pool = {(r["date"], r["bucket"]): (r["ticker"], r["close"]) for r in
            el.group_by("date", "bucket").agg("ticker", "close").iter_rows(named=True)}
    info = {(t, d): (b, c) for t, d, b, c in el.select("ticker", "date", "bucket", "close").iter_rows()}
    out = []
    for s in signals.iter_rows(named=True):
        x = info.get((s["ticker"], s["date"]))
        if not x or (s["date"], x[0]) not in pool:
            continue
        tks, cls = pool[(s["date"], x[0])]
        i = rng.randrange(len(tks))
        k = cls[i] / x[1]
        out.append({**s, "ticker": tks[i], "stop": s["stop"] * k})
    return pl.DataFrame(out, schema=signals.schema) if out else signals.clear()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--unseal-test", action="store_true")
    ap.add_argument("--only", nargs="*", help="só estas estratégias (ex.: candidato congelado)")
    ap.add_argument("--bucket", nargs="*", default=["L", "M", "S"])
    ap.add_argument("--cost-x", type=float, nargs="*", default=[1.0])
    a = ap.parse_args()
    s = settings()
    policy = load_policy()
    tdir, snap = s.data_dir / "technical", s.data_dir / "backtest" / "snapshot"
    days_all = pl.scan_parquet(snap / "prices_daily.parquet").filter(pl.col("ticker") == "SPY").select("date").collect()
    days = sorted(days_all["date"].to_list())
    start, today = date(2021, 11, 29), days[-1]
    events = evm.load_events(s.data_dir / "backtest" / "signals.parquet", days)
    cs = set(pl.read_parquet(snap / "tickers.parquet").filter(pl.col("type") == "CS")["ticker"])
    tickers = sorted((set(events["ticker"]) & cs) | set(BENCH))
    px = (pl.scan_parquet(snap / "prices_daily.parquet").filter(pl.col("ticker").is_in(tickers))
          .select("ticker", "date", "open", "high", "low", "close", "volume").collect())
    f = add_state(lean_features(px)).with_columns(pl.col(pl.Float64).cast(pl.Float32))
    del px
    gc.collect()
    mem = un.alias_to_prices(membership(tdir, s.secrets.wikimedia_contact, False, start, today), set(tickers))
    sp = f.select("ticker", "date").join(mem.select("ticker", "start_date", "end_date"), on="ticker", how="inner").filter(
        (pl.col("date") >= pl.col("start_date")) & (pl.col("end_date").is_null() | (pl.col("date") < pl.col("end_date"))))
    f = f.join(sp.select("ticker", "date").with_columns(sp500=pl.lit(True)), on=["ticker", "date"], how="left")
    f = f.with_columns(bucket=liquidity_bucket(pl.col("adv20")),
                       in_universe=(pl.col("sp500").is_null() & (pl.col("close") >= 5) & (pl.col("adv20") >= 2e6)
                                    & pl.col("ticker").is_in(list(cs))).fill_null(False)).drop("sp500")

    sig = evm.generate(f.with_columns(pl.col("high")), events.filter(pl.col("ticker").is_in(list(cs))))
    sig = sig.join(f.select("ticker", "date", "bucket"), on=["ticker", "date"])
    if a.only:
        sig = sig.filter(pl.col("strategy_id").is_in(a.only))
    splits = {k: v for k, v in SPLITS.items() if k != "test" or a.unseal_test}

    per, port = [], []
    solo = Policy({**policy.raw, "allocation": {k: (100 if k == "event_driven" else 0) for k in policy.raw["allocation"]}})
    from radar.sources.massive import MassiveSource
    bpx = pl.scan_parquet(snap / "prices_daily.parquet").filter(pl.col("ticker").is_in(BENCH)).select(
        "ticker", "date", "close").collect()
    trx = total_return_index(bpx, dividends(MassiveSource(s.secrets.massive_api_key), BENCH, tdir))
    for b in a.bucket:
        sb = sig.filter(pl.col("bucket") == b).drop("bucket")
        if sb.is_empty():
            continue
        costs = bt.Costs(bps_per_side=BUCKET_BPS[b])
        if a.only:   # candidato congelado: carteira de cada variante com custos ×1 e ×2
            for sid in a.only:
                for split, (d0, d1) in splits.items():
                    for cx in a.cost_x:
                        tr_, cv = bt.simulate_portfolio(f, sb_all(sig, b).filter(pl.col("strategy_id") == sid), solo,
                                                        bt.Costs(bps_per_side=BUCKET_BPS[b], mult=cx), d0, d1)
                        cm, tm = bt.curve_metrics(cv, solo.raw["initial_equity_usd"]), bt.trade_metrics(tr_)
                        bm = {}
                        for t in BENCH:
                            x = trx.filter((pl.col("ticker") == t) & pl.col("date").is_between(cv["date"].min(), cv["date"].max()))
                            bm[t] = x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")
                        port.append({"bucket": b, "set": f"{sid} custos×{cx}", "split": split, **cm,
                                     **{f"tr_{k}": v for k, v in tm.items()}, "spy": bm["SPY"], "qqq": bm["QQQ"]})
        out = bt.trade_outcomes(f, sb, costs)
        ctrl = bt.trade_outcomes(f, pl.concat([random_control_bucket(f, sb, 300 + i) for i in range(2)]), costs)
        for sid in sorted(sb["strategy_id"].unique()):
            for split, (d0, d1) in splits.items():
                o = out.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
                c = ctrl.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
                m, mc = bt.trade_metrics(o), bt.trade_metrics(c)
                t_vs = float("nan")
                if m.get("trades", 0) > 1 and mc.get("trades", 0) > 1:
                    se = np.sqrt(o["r"].var() / o.height + c["r"].var() / c.height)
                    t_vs = (m["mean_r"] - mc["mean_r"]) / se if se else float("nan")
                per.append({"bucket": b, "strategy_id": sid, "split": split, **m,
                            "ctrl_mean_r": mc.get("mean_r"), "t_vs_random": t_vs})
        if a.only:
            del out, ctrl
            gc.collect()
            continue
        for variant, cond in (("eventos", ~pl.col("strategy_id").str.contains("+", literal=True)),
                              ("eventos+gatilho", pl.col("strategy_id").str.ends_with("+TRIG")),
                              ("eventos+ESTADO", pl.col("strategy_id").str.ends_with("+STATE"))):
            for split, (d0, d1) in splits.items():
                trades, curve = bt.simulate_portfolio(f, sb.filter(cond), solo, costs, d0, d1)
                cm, tm = bt.curve_metrics(curve, solo.raw["initial_equity_usd"]), bt.trade_metrics(trades)
                bm = {}
                for t in BENCH:
                    x = trx.filter((pl.col("ticker") == t) & pl.col("date").is_between(curve["date"].min(), curve["date"].max()))
                    bm[t] = x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")
                port.append({"bucket": b, "set": variant, "split": split, **cm,
                             **{f"tr_{k}": v for k, v in tm.items()}, "spy": bm["SPY"], "qqq": bm["QQQ"]})
        # candidatos PÓS-HOC (escolhidos depois de ver a validação → sujeitos a viés de seleção):
        # t ≥ 2 no treino E na validação, e R médio > controlo nos dois
        ok = []
        for sid in sorted(sb["strategy_id"].unique()):
            rows = {r["split"]: r for r in per if r["bucket"] == b and r["strategy_id"] == sid}
            if all(k in rows and (rows[k].get("t") or 0) >= 2 and (rows[k].get("t_vs_random") or 0) > 0
                   for k in ("train", "validation")):
                ok.append(sid)
        for sid in ok:
            for split, (d0, d1) in splits.items():
                trades, curve = bt.simulate_portfolio(f, sb.filter(pl.col("strategy_id") == sid), solo, costs, d0, d1)
                cm, tm = bt.curve_metrics(curve, solo.raw["initial_equity_usd"]), bt.trade_metrics(trades)
                bm = {}
                for t in BENCH:
                    x = trx.filter((pl.col("ticker") == t) & pl.col("date").is_between(curve["date"].min(), curve["date"].max()))
                    bm[t] = x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")
                port.append({"bucket": b, "set": f"{sid} (pós-hoc)", "split": split, **cm,
                             **{f"tr_{k}": v for k, v in tm.items()}, "spy": bm["SPY"], "qqq": bm["QQQ"]})
        del out, ctrl
        gc.collect()

    exp_p = tdir / "experiments.parquet"
    import json
    from datetime import datetime, timezone
    exp = pl.DataFrame([{"run_at": datetime.now(timezone.utc), "config_hash": "events_broad_v0.1.0",
                         "config": json.dumps({"universe": "non_sp500_cs_price5_adv2m", "events": list(evm.EVENTS),
                                               "params": evm.PARAMS}), "trials": 3 * len(evm.EVENTS) * 3}])
    (pl.concat([pl.read_parquet(exp_p), exp], how="vertical_relaxed") if exp_p.exists() else exp).write_parquet(exp_p)
    n_trials = int(pl.read_parquet(exp_p)["trials"].sum())
    report(pl.DataFrame(per), pl.DataFrame(port), n_trials, sig, a.unseal_test)


def report(per: pl.DataFrame, port: pl.DataFrame, n_trials: int, sig: pl.DataFrame, unsealed: bool) -> None:
    L = [f"# Eventos fora do S&P 500, com ESTADO ({date.today()})", "",
         "⚠️ Teste já usado → só treino e validação.", "",
         "**Só investigação; conta DEMO / VIRTUAL; nada aqui é promessa de retorno.**", "",
         "- universo: ações ordinárias fora do S&P 500 na data, preço ≥ $5, volume médio 20 sessões anteriores ≥ $2M",
         "- escalões L ≥ $50M/dia, M $10–50M, S $2–10M · custos por lado 5 / 10 / 20 pb + $1/ordem",
         f"- sinais: {sig.height} · tentativas registadas até hoje: {n_trials}"
         + ("" if unsealed else " · **teste selado**"),
         "- controlo: mesmo dia e escalão, ticker sorteado entre os elegíveis com algum evento no histórico", "",
         "## 1. Sinal a sinal", "",
         "| escalão | sinal | período | trades | R médio | t | acerto | R controlo | t vs controlo |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in per.sort("bucket", "strategy_id", "split").iter_rows(named=True):
        L.append(f"| {r['bucket']} | {r['strategy_id']} | {r['split']} | {r.get('trades', 0)} | {fmt(r.get('mean_r'), nd=3)} | "
                 f"{fmt(r.get('t'), nd=1)} | {fmt(r.get('win_rate'), True, 0)} | {fmt(r.get('ctrl_mean_r'), nd=3)} | "
                 f"{fmt(r.get('t_vs_random'), nd=1)} |")
    L += ["", "## 2. Carteira com a política de risco (100% do orçamento em event-driven, investigação)", "",
          "| escalão | conjunto | período | retorno | Sharpe | DD máx | trades | R médio | exposição | S&P500 TR | Nasdaq100 TR |",
          "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in port.iter_rows(named=True):
        L.append(f"| {r['bucket']} | {r['set']} | {r['split']} | {fmt(r.get('total_return'), True)} | {fmt(r.get('sharpe'))} | "
                 f"{fmt(r.get('max_dd'), True)} | {r.get('tr_trades', 0)} | {fmt(r.get('tr_mean_r'), nd=3)} | "
                 f"{fmt(r.get('avg_gross'), True, 0)} | {fmt(r.get('spy'), True)} | {fmt(r.get('qqq'), True)} |")
    p = ROOT / "reports" / (f"events_broad_TEST_{date.today()}.md" if unsealed else f"events_broad_{date.today()}.md")
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(p)


if __name__ == "__main__":
    main()
