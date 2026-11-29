"""Corrida de investigação técnica (Fases A–C): `python -m radar.technical.run [--refresh-universe]`.

Usa o snapshot de preços do backtest (C:/RadarData/backtest/snapshot, criado com o radar parado) e nunca abre a
base DuckDB. Grava tudo em <data_dir>/technical/ e um relatório em reports/technical_<data>.md.

Divisão cronológica (protocolo 60/20/20): treino até 2024-11-29, validação até 2025-11-28, teste depois.
O TESTE só é lido depois de os parâmetros estarem congelados (PARAMS em plugins.py, versão 0.1.0) — esta corrida
mostra treino e validação; o teste fica selado até a decisão de passar a shadow (flag --unseal-test).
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
from radar.core.logging import get_logger
from radar.technical import backtest as bt
from radar.technical import plugins as pg
from radar.technical import universe as un
from radar.technical.features import FEATURE_VERSION, add_features, pivots, weekly_bars
from radar.technical.policy import load as load_policy
from radar.technical.state import STATE_VERSION, add_state, filter_by_state, with_prev_state

log = get_logger("technical.run")
ROOT = Path(__file__).resolve().parents[2]
SPLITS = {"train": (date(2021, 11, 29), date(2024, 11, 29)), "validation": (date(2024, 12, 2), date(2025, 11, 28)),
          "test": (date(2025, 12, 1), date(2030, 1, 1))}
BENCH = ["SPY", "QQQ"]


def membership(tdir: Path, contact: str, refresh: bool, start: date, today: date) -> pl.DataFrame:
    p = tdir / "sp500_membership.parquet"
    if p.exists() and not refresh:
        return pl.read_parquet(p)
    cur, ch = un.fetch(contact)
    ch.write_parquet(tdir / "sp500_changes.parquet")
    m = un.build_membership(cur, ch, start, today)
    m.write_parquet(p)
    return m


def total_return_index(prices: pl.DataFrame, divs: pl.DataFrame) -> pl.DataFrame:
    """Índice de retorno total: dividendos reinvestidos na data ex."""
    p = prices.sort("ticker", "date").join(divs, left_on=["ticker", "date"], right_on=["ticker", "ex_date"], how="left")
    p = p.with_columns(pl.col("cash").fill_null(0.0))
    p = p.with_columns(gr=((pl.col("close") + pl.col("cash")) / pl.col("close").shift(1).over("ticker")).fill_null(1.0))
    return p.with_columns(tr=pl.col("gr").cum_prod().over("ticker")).select("ticker", "date", "close", "tr")


def dividends(massive, tickers: list[str], cache: Path) -> pl.DataFrame:
    p = cache / "bench_dividends.parquet"
    if p.exists():
        return pl.read_parquet(p)
    rows = []
    for t in tickers:
        js = massive.get_json("/v3/reference/dividends", {"ticker": t, "limit": 1000, "ex_dividend_date.gte": "2021-01-01"},
                              ttl=0) or {}
        rows += [{"ticker": t, "ex_date": date.fromisoformat(r["ex_dividend_date"]), "cash": float(r["cash_amount"])}
                 for r in js.get("results") or []]
    df = pl.DataFrame(rows, schema={"ticker": pl.Utf8, "ex_date": pl.Date, "cash": pl.Float64})
    df.write_parquet(p)
    return df


def fmt(x, pct=False, nd=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x:+.{nd}%}" if pct else f"{x:.{nd}f}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh-universe", action="store_true")
    ap.add_argument("--unseal-test", action="store_true", help="mostra o período de teste (só com parâmetros congelados)")
    ap.add_argument("--draws", type=int, default=3)
    a = ap.parse_args()

    s = settings()
    policy = load_policy()
    tdir = s.data_dir / "technical"
    tdir.mkdir(parents=True, exist_ok=True)
    snap = s.data_dir / "backtest" / "snapshot"
    snap_meta = json.loads((snap / "snapshot.json").read_text(encoding="utf-8")) if (snap / "snapshot.json").exists() else {}

    px_all = pl.scan_parquet(snap / "prices_daily.parquet").select("ticker", "date", "open", "high", "low", "close", "volume")
    start, today = date(2021, 11, 29), px_all.select(pl.col("date").max()).collect().item()
    mem = membership(tdir, s.secrets.wikimedia_contact, a.refresh_universe, start, today)
    price_tk = set(px_all.select("ticker").unique().collect()["ticker"])
    mem = un.alias_to_prices(mem, price_tk)
    tickers = sorted(set(mem["ticker"]) | set(BENCH))
    px = px_all.filter(pl.col("ticker").is_in(tickers)).collect()
    trading_days = sorted(px.filter(pl.col("ticker") == "SPY")["date"].to_list())

    f = pivots(add_features(px))
    f = un.membership_mask(mem, f)
    f = f.with_columns(pl.col("in_universe").fill_null(False))
    f = with_prev_state(add_state(f))   # estado de mercado por escala, ANTES das estratégias
    weekly = weekly_bars(px, trading_days)
    reg = pg.regime(px.filter(pl.col("ticker") == "SPY"))

    sig = pg.generate(f, weekly)
    sig_reg = pg.ta099_regime_filter(sig, reg)
    sig_state = filter_by_state(sig, f)
    sig_state_reg = pg.ta099_regime_filter(sig_state, reg)
    log.info("technical_signals", n=sig.height, regime_filtered=sig_reg.height)

    from radar.sources.massive import MassiveSource
    divs = dividends(MassiveSource(s.secrets.massive_api_key), BENCH, tdir)
    tr = total_return_index(px.filter(pl.col("ticker").is_in(BENCH)), divs)

    splits = {k: v for k, v in SPLITS.items() if k != "test" or a.unseal_test}
    cfg = {"params": pg.PARAMS, "versions": pg.VERSION, "features": FEATURE_VERSION, "state": STATE_VERSION, "policy_hash": policy.hash,
           "splits": {k: [str(x) for x in v] for k, v in splits.items()}, "costs": bt.Costs().__dict__,
           "universe": "sp500_wikipedia_pit", "snapshot": snap_meta.get("created_at") or str(today)}
    cfg_hash = hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:12]

    # ---------------------------------------------------------------- 1. cada estratégia, sinal a sinal
    per = []
    sig_all = pl.concat([sig, sig_state])
    outcomes = bt.trade_outcomes(f, sig_all)
    ctrl = pl.concat([bt.random_control(f, sig_all, seed=100 + i) for i in range(a.draws)])
    ctrl_out = bt.trade_outcomes(f, ctrl)
    for sid in sorted(sig_all["strategy_id"].unique()):
        for split, (d0, d1) in splits.items():
            o = outcomes.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
            c = ctrl_out.filter((pl.col("strategy_id") == sid) & pl.col("date").is_between(d0, d1))
            m, mc = bt.trade_metrics(o), bt.trade_metrics(c)
            diff_t = float("nan")
            if m.get("trades", 0) > 1 and mc.get("trades", 0) > 1:
                se = np.sqrt(o["r"].var() / o.height + c["r"].var() / c.height)
                diff_t = (m["mean_r"] - mc["mean_r"]) / se if se else float("nan")
            per.append({"strategy_id": sid, "split": split, **m, "ctrl_mean_r": mc.get("mean_r"),
                        "t_vs_random": diff_t, "research_only": sid in pg.RESEARCH_ONLY})
    per_df = pl.DataFrame(per)
    outcomes.write_parquet(tdir / "trade_outcomes.parquet")

    # ---------------------------------------------------------------- 2. carteira com a política
    port = []
    curves = {}
    for label, ss in (("todas", sig), ("todas+regime(TA099)", sig_reg), ("todas+ESTADO", sig_state),
                      ("todas+ESTADO+regime", sig_state_reg)):
        for split, (d0, d1) in splits.items():
            for mult in (1.0, 1.5, 2.0):
                trades, curve = bt.simulate_portfolio(f, ss, policy, bt.Costs(mult=mult), d0, d1)
                cm, tm = bt.curve_metrics(curve, policy.raw["initial_equity_usd"]), bt.trade_metrics(trades)
                b = {}
                for t in BENCH:
                    x = tr.filter((pl.col("ticker") == t) & pl.col("date").is_between(curve["date"].min(), curve["date"].max()))
                    b[t] = x["tr"][-1] / x["tr"][0] - 1 if x.height > 1 else float("nan")
                port.append({"set": label, "split": split, "cost_x": mult, **cm, **{f"trades_{k}": v for k, v in tm.items()},
                             "spy_tr": b["SPY"], "qqq_tr": b["QQQ"], "blocked_days": curve["blocked_days"][0]})
                if mult == 1.0:
                    curves[(label, split)] = curve
    port_df = pl.DataFrame(port)

    # registo de experiências (todas as tentativas ficam, incluindo as que falham)
    exp_p = tdir / "experiments.parquet"
    exp = pl.DataFrame([{"run_at": datetime.now(timezone.utc), "config_hash": cfg_hash, "config": json.dumps(cfg, default=str),
                         "trials": 2 * len(pg.PARAMS) + 2}])
    (pl.concat([pl.read_parquet(exp_p), exp], how="vertical_relaxed") if exp_p.exists() else exp).write_parquet(exp_p)
    n_trials = pl.read_parquet(exp_p)["trials"].sum()

    write_report(per_df, port_df, curves, cfg, cfg_hash, int(n_trials), mem, sig, a.unseal_test, policy)


def write_report(per: pl.DataFrame, port: pl.DataFrame, curves: dict, cfg: dict, cfg_hash: str, n_trials: int,
                 mem: pl.DataFrame, sig: pl.DataFrame, unsealed: bool, policy) -> None:
    L = [f"# Technical Radar — estratégias com e sem filtro de ESTADO ({date.today()})", "",
         "`+STATE` = só quando o ticker está no estado/escala exigido pela estratégia (radar/technical/state.py).",
         "⚠️ O período de teste já foi usado em 2026-11-29 → esta versão só tem treino e validação; confirmação só com dados novos (shadow).", "",
         "**Só investigação. Nenhum resultado aqui é uma promessa de retorno. Conta DEMO / VIRTUAL.**", "",
         f"- config hash `{cfg_hash}` · política `{policy.hash}` · features `{cfg['features']}` · snapshot {cfg['snapshot']}",
         f"- universo: S&P 500 point-in-time (Wikipedia), {mem['ticker'].n_unique()} tickers no período",
         f"- sinais gerados: {sig.height} · tentativas registadas até hoje: {n_trials}",
         f"- divisão: treino {cfg['splits']['train']}, validação {cfg['splits']['validation']}"
         + ("" if unsealed else " · **teste selado** (só se abre com parâmetros congelados)"),
         "- custos: 5 pb por lado + $1 por ordem (×1 / ×1,5 / ×2 no stress)", "",
         "## 1. Estratégias, sinal a sinal (sem limites de carteira)", "",
         "R = ganho em múltiplos do risco até ao stop. Controlo = mesmo dia e regras, ticker sorteado no S&P 500.", "",
         "| estratégia | período | trades | R médio | t | acerto | PF | R controlo | t vs controlo |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in per.sort("strategy_id", "split").iter_rows(named=True):
        L.append(f"| {r['strategy_id']}{' 🔬' if r['research_only'] else ''} | {r['split']} | {r.get('trades', 0)} | "
                 f"{fmt(r.get('mean_r'), nd=3)} | {fmt(r.get('t'), nd=1)} | {fmt(r.get('win_rate'), True, 0)} | "
                 f"{fmt(r.get('profit_factor'))} | {fmt(r.get('ctrl_mean_r'), nd=3)} | {fmt(r.get('t_vs_random'), nd=1)} |")
    L += ["", "🔬 = research_only (Elliott/Fibonacci, regra do handoff).", "",
          "## 2. Carteira com a política (0,25% risco/trade, 5%/posição, 50% bruto, 10 posições, travões)", "",
          "| conjunto | período | custos | retorno | CAGR | Sharpe | DD máx | trades | R médio | S&P500 TR | Nasdaq100 TR | dias travados |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in port.iter_rows(named=True):
        L.append(f"| {r['set']} | {r['split']} | ×{r['cost_x']} | {fmt(r.get('total_return'), True)} | {fmt(r.get('cagr'), True)} | "
                 f"{fmt(r.get('sharpe'))} | {fmt(r.get('max_dd'), True)} | {r.get('trades_trades', 0)} | "
                 f"{fmt(r.get('trades_mean_r'), nd=3)} | {fmt(r.get('spy_tr'), True)} | {fmt(r.get('qqq_tr'), True)} | {r['blocked_days']} |")
    # Deflated Sharpe para a carteira na validação
    L += ["", "## 3. Correção para tentativas múltiplas (Deflated Sharpe, custos ×1)", "",
          f"Probabilidade de o Sharpe verdadeiro ser > 0 depois de descontar {n_trials} tentativas registadas.", "",
          "| conjunto | período | Sharpe anual | DSR |", "|---|---|---:|---:|"]
    for (label, split), c in curves.items():
        rr = c["equity"].pct_change().drop_nulls().to_numpy()
        if len(rr) < 30 or rr.std() == 0:
            continue
        sr = rr.mean() / rr.std()
        z = (rr - rr.mean()) / rr.std()
        dsr = bt.deflated_sharpe(sr, len(rr), n_trials, skew=float((z ** 3).mean()), kurt=float((z ** 4).mean()))
        L.append(f"| {label} | {split} | {fmt(sr * np.sqrt(252))} | {fmt(dsr, True, 0)} |")
    out = ROOT / "reports" / f"technical_{date.today()}.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
