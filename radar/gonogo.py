"""Decisão "go / no-go" por estratégia (especificação, secção 7), automática.

Critérios (todos obrigatórios para GO):
  1. ≥ 30 trades: backtest recente (últimos 12 meses) + ao vivo (sinais do radar ou paper trading);
  2. retorno acima do IWM depois de custos (média a 20 sessões > 0 no backtest recente E ao vivo, se houver ≥ 10);
     + proteção acrescentada: no backtest recente essa média tem de ter t ≥ 2 (senão +0,02% passaria por acaso);
  3. drawdown máximo < 15% (carteira mensal equiponderada do backtest recente; no paper, P&L acumulado);
  4. ao vivo coerente com o backtest: mesmo sinal, ou diferença < 2 erros-padrão.
Ao vivo = sinais publicados pelo radar (mesma regra de entrada do backtest, radar/reports.live_performance) e, para o
short de gaps, as operações paper (paper_trades). "GO" quer dizer "pode passar a dinheiro real" — decisão final é do
utilizador; o radar nunca envia ordens reais.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from radar.core.logging import get_logger

log = get_logger("gonogo")
H = 20
MIN_TRADES, MAX_DD, MIN_LIVE = 30, 0.15, 10
MIN_T = 2.0  # proteção acrescentada à especificação: média do backtest recente tem de ser distinguível de zero


def _stats(x: pl.Series) -> dict:
    x = x.drop_nulls()
    n = x.len()
    if n == 0:
        return {"n": 0, "mean": None, "se": None, "t": None}
    sd = x.std() if n > 1 else None
    se = float(sd / math.sqrt(n)) if sd else None
    return {"n": n, "mean": float(x.mean()), "se": se, "t": (float(x.mean()) / se) if se else None}


def _cohort_dd(df: pl.DataFrame, col: str) -> float | None:
    d = df.filter(pl.col(col).is_not_null())
    if d.is_empty():
        return None
    m = (d.group_by(pl.col("entry_date").dt.truncate("1mo").alias("m")).agg(r=pl.col(col).mean()).sort("m")
         .with_columns(eq=(1 + pl.col("r")).cum_prod()))
    return float((1 - m["eq"] / m["eq"].cum_max()).max())


def evaluate_signal_strategies(backtest: pl.DataFrame, live: pl.DataFrame, now: datetime) -> list[dict]:
    """backtest: paired_trades (strat, direction, entry_date, abn_iwm_20); live: live_performance (idem)."""
    out = []
    since = (now - timedelta(days=365)).date()
    bt = backtest.filter(pl.col("entry_date") >= since) if not backtest.is_empty() else backtest
    keys = set()
    for df in (bt, live):
        if not df.is_empty():
            keys |= set(zip(df["strat"], df["direction"]))
    for strat, d in sorted(keys):
        b = bt.filter((pl.col("strat") == strat) & (pl.col("direction") == d)) if not bt.is_empty() else bt
        lv = live.filter((pl.col("strat") == strat) & (pl.col("direction") == d)) if not live.is_empty() else live
        col = f"abn_iwm_{H}"
        sb = _stats(b[col]) if col in b.columns else {"n": 0, "mean": None, "se": None}
        sl = _stats(lv[col]) if col in lv.columns else {"n": 0, "mean": None, "se": None}
        out.append(decide(f"{strat}:{d}", sb, sl, _cohort_dd(b, col) if col in b.columns else None))
    return out


def evaluate_paper(trades: pl.DataFrame, bt_mean: float | None, bt_se: float | None, name: str = "paper:short_fade") -> dict:
    t = trades.filter(pl.col("ret").is_not_null()).sort("exit_date") if not trades.is_empty() else trades
    sl = _stats(t["ret"]) if not t.is_empty() else {"n": 0, "mean": None, "se": None}
    dd = None
    if not t.is_empty():
        eq = (1 + t["ret"] * 0.05).cum_prod()  # 5% do capital por posição (como no paper)
        dd = float((1 - eq / eq.cum_max()).max())
    return decide(name, {"n": 0, "mean": bt_mean, "se": bt_se}, sl, dd, live_is_paper=True)


def decide(key: str, bt: dict, live: dict, dd: float | None, live_is_paper: bool = False) -> dict:
    why = []
    n = (bt.get("n") or 0) + (live.get("n") or 0)
    if n < MIN_TRADES:
        why.append(f"só {n} trades (< {MIN_TRADES})")
    if bt.get("mean") is not None and bt["mean"] <= 0:
        why.append("backtest recente não bate o IWM")
    elif bt.get("t") is not None and (bt.get("n") or 0) >= MIN_TRADES and bt["t"] < MIN_T:
        why.append(f"backtest recente indistinguível de zero (t {bt['t']:.1f} < {MIN_T})")
    if (live.get("n") or 0) >= MIN_LIVE and live["mean"] <= 0:
        why.append("ao vivo não bate o IWM")
    if (live.get("n") or 0) < MIN_LIVE:
        why.append(f"ao vivo ainda com {live.get('n') or 0} trades (< {MIN_LIVE})")
    if dd is None:
        why.append("drawdown por medir")
    elif dd >= MAX_DD:
        why.append(f"drawdown {dd:.0%} ≥ {MAX_DD:.0%}")
    coherent = None
    if (live.get("n") or 0) >= MIN_LIVE and bt.get("mean") is not None:
        se = math.hypot(bt.get("se") or 0, live.get("se") or 0)
        coherent = (live["mean"] * bt["mean"] > 0) or (se > 0 and abs(live["mean"] - bt["mean"]) < 2 * se)
        if not coherent:
            why.append("ao vivo incoerente com o backtest")
    return {"key": key, "go": not why, "reasons": why, "trades": n, "bt_mean": bt.get("mean"), "bt_n": bt.get("n"),
            "live_mean": live.get("mean"), "live_n": live.get("n"), "max_dd": dd, "coherent": coherent,
            "live_is_paper": live_is_paper}


def report_md(rows: list[dict], now: datetime, final: bool = False) -> str:
    def pct(x):
        return "—" if x is None else f"{x * 100:+.2f}%"
    title = "Decisão final go / no-go (dia ~34)" if final else "Estado go / no-go"
    L = [f"# {title} — {now.date()}", "",
         "Critérios: ≥ 30 trades (backtest recente 12 meses + ao vivo/paper); retorno a 20 sessões acima do IWM depois de "
         "custos no backtest recente (com t ≥ 2) e ao vivo (≥ 10 trades); drawdown < 15%; ao vivo coerente com o backtest. "
         "GO = pode ser considerada para dinheiro real — a decisão é tua; o radar não envia ordens reais.", "",
         "| Estratégia | Decisão | Trades | Backtest 12m vs IWM | Ao vivo vs IWM (n) | Max DD | Porquê não |", "|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: (not x["go"], x["key"])):
        dd = "—" if r["max_dd"] is None else f"{r['max_dd'] * 100:.0f}%"
        L.append(f"| {r['key']} | {'✅ GO' if r['go'] else '❌ no-go'} | {r['trades']:,} | {pct(r['bt_mean'])} | "
                 f"{pct(r['live_mean'])} ({r['live_n'] or 0}) | {dd} | {'; '.join(r['reasons'])} |")
    gos = [r["key"] for r in rows if r["go"]]
    L += ["", f"**GO:** {', '.join(gos) if gos else 'nenhuma'}."]
    return "\n".join(L) + "\n"


def telegram_text(rows: list[dict], now: datetime, final: bool = False) -> str:
    gos = [r for r in rows if r["go"]]
    live_ready = [r for r in rows if (r["live_n"] or 0) >= MIN_LIVE]
    head = "🏁 <b>Decisão final go / no-go</b>" if final else "🧭 <b>Go / no-go — estado</b>"
    L = [f"{head} ({now:%d/%m})",
         f"Estratégias avaliadas: {len(rows)} · com ≥ {MIN_LIVE} trades ao vivo: {len(live_ready)} · GO: {len(gos)}"]
    for r in gos:
        L.append(f"✅ {r['key']}: {r['trades']} trades, ao vivo {r['live_mean'] * 100:+.2f}% vs IWM")
    if not gos:
        L.append("Nenhuma estratégia cumpre todos os critérios ainda.")
    L.append("<i>GO não é ordem nem recomendação: a decisão de usar dinheiro real é tua.</i>")
    return "\n".join(L)


def run(radar, final: bool = False, now: datetime | None = None) -> list[dict]:
    from radar.reports import live_performance, strat_key
    now = now or datetime.now(timezone.utc)
    root = radar.s.data_dir / "backtest"
    bt = pl.read_parquet(root / "paired_trades.parquet", columns=["strat", "direction", "entry_date", "abn_iwm_20"]) \
        if (root / "paired_trades.parquet").exists() else pl.DataFrame()
    live = live_performance(radar.store, days=120, now=now)
    live = strat_key(live) if not live.is_empty() and "strat" not in live.columns else live
    rows = evaluate_signal_strategies(bt, live, now)
    paper = radar.store.query("SELECT * FROM paper_trades WHERE strategy = 'short_fade'")
    # referência do backtest do short de gaps (reports/short_fade_2026-11-27.md): stop +30%, 5 sessões, empréstimo 50%
    rows.append(evaluate_paper(paper, 0.0385, 0.008))
    md = report_md(rows, now, final)
    out = Path(__file__).resolve().parents[1] / "reports" / f"gonogo_{'final_' if final else ''}{now.date()}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(md, encoding="utf-8")
    (radar.s.data_dir / "gonogo_latest.json").write_text(json.dumps(rows, default=str, indent=1), encoding="utf-8")
    log.info("gonogo", final=final, strategies=len(rows), go=sum(r["go"] for r in rows))
    return rows
