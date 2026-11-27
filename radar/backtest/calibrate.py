"""Calibração dos pesos do score por estratégia E direção, a partir do backtest (paired_trades.parquet).

  python -m radar.backtest.calibrate      → escreve calibration.yaml na pasta do projeto (lido pelo scoring)

Regra (fixa, transparente, propositadamente conservadora):
- medida: diferença trade a trade para uma ação ao acaso da mesma liquidez, a 20 sessões (diff_20);
- multiplicador = 1 + 0,1 × t (t limitado a ±5) → entre 0,5 e 1,5;
- se treino (≤ 2024) e teste (2025+) tiverem sinais opostos, o efeito é reduzido a metade;
- n < 100 → multiplicador 1 (sem dados suficientes).
Os t estão inflacionados (muitos sinais no mesmo dia não são independentes): por isso o efeito é pequeno.
"""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

import polars as pl
import yaml

SPLIT = date(2025, 1, 1)


def multiplier(n: int, t: float | None, train_mean: float | None, test_mean: float | None) -> float:
    if n < 100 or t is None or math.isnan(t):
        return 1.0
    m = 1 + 0.1 * max(-5.0, min(5.0, t))
    if train_mean is not None and test_mean is not None and train_mean * test_mean < 0:
        m = 1 + (m - 1) / 2
    return round(max(0.5, min(1.5, m)), 2)


def calibrate(paired: pl.DataFrame, col: str = "diff_20") -> list[dict]:
    def st(x: pl.Series):
        x = x.drop_nulls()
        n = x.len()
        sd = x.std() if n > 1 else None
        return n, (x.mean() if n else None), (x.mean() / sd * math.sqrt(n) if sd else None)
    rows = []
    for (strat, d), g in paired.group_by(["strat", "direction"]):
        n, mean, t = st(g[col])
        _, tr, _ = st(g.filter(pl.col("entry_date") < SPLIT)[col])
        _, te, _ = st(g.filter(pl.col("entry_date") >= SPLIT)[col])
        rows.append({"key": f"{strat}:{d}", "n": n, "edge_20": mean, "t": t, "train": tr, "test": te,
                     "multiplier": multiplier(n, t, tr, te)})
    return sorted(rows, key=lambda r: r["key"])


def live_adjustments(live: pl.DataFrame, min_n: int = 30, col: str = "abn_iwm_20") -> list[dict]:
    """Ajuste ao vivo (dias 8+): 1 + 0,05 × t (t limitado a ±4 → ×0,8–1,2), só com ≥ min_n sinais fechados."""
    rows = []
    if live.is_empty() or col not in live.columns:
        return rows
    for (strat, d), g in live.group_by(["strat", "direction"]):
        x = g[col].drop_nulls()
        n = x.len()
        sd = x.std() if n > 1 else None
        t = (x.mean() / sd * math.sqrt(n)) if sd else None
        adj = 1.0 if n < min_n or t is None else round(1 + 0.05 * max(-4.0, min(4.0, t)), 2)
        rows.append({"key": f"{strat}:{d}", "n": n, "mean": x.mean() if n else None, "t": t, "adjust": adj})
    return sorted(rows, key=lambda r: r["key"])


def write_live_yaml(rows: list[dict], path: Path) -> None:
    head = ("# Gerado todos os domingos pelo radar (ajuste ao vivo dos pesos) — NÃO editar à mão.\n"
            f"# {date.today()}: ajuste = 1 + 0,05 × t do retorno ao vivo vs IWM a 20 sessões (±4 → ×0,8–1,2), só com\n"
            "# ≥ 30 sinais fechados; multiplica o calibration.yaml (backtest).\n")
    body = {"live_adjust": {r["key"]: r["adjust"] for r in rows},
            "evidence": {r["key"]: {"n": r["n"], "mean": None if r["mean"] is None else round(r["mean"], 5),
                                    "t": None if r["t"] is None else round(r["t"], 2)} for r in rows}}
    path.write_text(head + yaml.safe_dump(body, sort_keys=True, allow_unicode=True), encoding="utf-8")


def write_yaml(rows: list[dict], path: Path) -> None:
    head = ("# Gerado por `python -m radar.backtest.calibrate` — NÃO editar à mão (volta a gerar depois de cada backtest).\n"
            f"# {date.today()}: multiplicador por estratégia:direção = 1 + 0,1 × t (±5), metade se treino/teste discordam,\n"
            "# 1 se n < 100. Medida: retorno a 20 sessões vs ação ao acaso da mesma liquidez (backtest 2022–2026).\n")
    body = {"signal_weights": {r["key"]: r["multiplier"] for r in rows},
            "evidence": {r["key"]: {"n": r["n"], "edge_20": None if r["edge_20"] is None else round(r["edge_20"], 5),
                                    "t": None if r["t"] is None else round(r["t"], 2),
                                    "train": None if r["train"] is None else round(r["train"], 5),
                                    "test": None if r["test"] is None else round(r["test"], 5)} for r in rows}}
    path.write_text(head + yaml.safe_dump(body, sort_keys=True, allow_unicode=True), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    import argparse

    from radar.core.config import ROOT, settings
    ap = argparse.ArgumentParser(prog="radar.backtest.calibrate")
    ap.add_argument("--draws", type=int, default=0,
                    help="recalcula a base aleatória com a média de N sorteios (mais estável); 0 = usa paired_trades")
    args = ap.parse_args(argv)
    s = settings()
    root = s.data_dir / "backtest"
    if args.draws:
        from radar.backtest import data, engine, tuning
        from radar.backtest.run import group_key
        meta = data.meta_from_tickers(data.load_tickers(root / "snapshot"))
        hist = root / "history"
        splits = pl.read_parquet(hist / "massive_splits.parquet") if (hist / "massive_splits.parquet").exists() else None
        px = engine.prepare_prices(data.load_prices(root / "snapshot"), splits)
        sigs = pl.read_parquet(root / "signals.parquet")
        ev = engine.event_returns(sigs.with_columns(group_key()), px, {t: m.get("cap_bucket") for t, m in meta.items()},
                                  horizons=(20,))
        stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
        paired = tuning.paired_trades(ev, px, stocks, horizons=(20,), n_draws=args.draws)
        paired.select("sid", "strat", "direction", "entry_date", "diff_20").write_parquet(root / f"paired_draws{args.draws}.parquet")
    else:
        paired = pl.read_parquet(root / "paired_trades.parquet")
    rows = calibrate(paired)
    write_yaml(rows, ROOT / "calibration.yaml")
    for r in rows:
        print(f"{r['key']:40} n={r['n']:>6} edge={(r['edge_20'] or 0) * 100:+.2f}% t={r['t'] or 0:+.1f} → ×{r['multiplier']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
