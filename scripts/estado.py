"""Estado do radar num relance — só lê ficheiros exportados (nunca abre a base DuckDB, bloqueada pelo radar 24/7).

Uso: python scripts/estado.py   (ou o atalho "2 - Estado do Radar.bat")
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")  # consola do Windows

import polars as pl  # noqa: E402

from radar.core.config import settings  # noqa: E402

NOW = datetime.now(timezone.utc)


def age(ts) -> str:
    if ts is None:
        return "nunca"
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    m = (NOW - ts).total_seconds() / 60
    return f"há {m:.0f} min" if m < 120 else f"há {m / 60:.1f} h" if m < 48 * 60 else f"há {m / 1440:.1f} dias"


def read(d: Path, name: str) -> pl.DataFrame:
    p = d / f"{name}.parquet"
    return pl.read_parquet(p) if p.exists() else pl.DataFrame()


def title(t: str) -> None:
    print(f"\n=== {t} " + "=" * max(0, 60 - len(t)))


def main() -> None:
    s = settings()
    data, dash = s.data_dir, s.data_dir / "dashboard"
    pl.Config.set_tbl_hide_dataframe_shape(True)
    pl.Config.set_tbl_formatting("ASCII_MARKDOWN")
    pl.Config.set_tbl_rows(20)
    pl.Config.set_fmt_str_lengths(60)

    title("RADAR")
    hb = data / "heartbeat.json"
    if hb.exists():
        h = json.loads(hb.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(h["at"])
        ok = (NOW - at).total_seconds() < 15 * 60
        print(("🟢 a correr" if ok else "🔴 PARADO (sem sinal de vida)") + f" — último sinal {age(at)}, {h.get('jobs')} tarefas")
    else:
        print("🔴 sem heartbeat — o radar nunca arrancou nesta pasta de dados")
    ex = dash / "exported.json"
    if ex.exists():
        print("dados do dashboard exportados", age(json.loads(ex.read_text(encoding="utf-8"))["at"]))

    title("PAPER TRADING (short de gaps)")
    tr = read(dash, "paper_trades")
    if tr.is_empty():
        print("ainda sem operações")
    else:
        closed = tr.filter(pl.col("status").is_in(["closed", "stopped"]))
        print(f"abertas: {tr.filter(pl.col('status').is_in(['open', 'closing'])).height} | fechadas: {closed.height}"
              + (f" | retorno médio {closed['ret'].mean():+.2%} | P&L ${closed['pnl'].sum():,.0f}" if closed.height else ""))
        print(tr.sort("entry_date", descending=True).select("entry_date", "ticker", "status", "gap", "entry_fill",
                                                            "exit_fill", "ret").head(10))
    w = read(dash, "paper_watchlist")
    if not w.is_empty():
        print(f"lista para a próxima abertura ({w['signal_date'].max()}): " + ", ".join(w["ticker"].to_list()))

    title("GO / NO-GO")
    gg = data / "gonogo_latest.json"
    if gg.exists():
        rows = json.loads(gg.read_text(encoding="utf-8"))
        print(f"(atualizado {age(datetime.fromtimestamp(gg.stat().st_mtime, tz=timezone.utc))}; decisão final 2026-12-29)")
        for r in sorted(rows, key=lambda r: (not r["go"], r["key"])):
            mark = "✅ GO   " if r["go"] else "❌ no-go"
            why = "" if r["go"] else " — " + "; ".join(r.get("reasons") or [])[:90]
            print(f"{mark} {r['key']:<28} trades {r.get('trades', 0):>5}{why}")

    title("TOP DO RANKING")
    rk = read(dash, "ranking")
    if not rk.is_empty():
        print(rk.sort("score", descending=True).select("ticker", "score", "direction", "n_strategies").head(10))

    title("ÚLTIMOS ALERTAS")
    al = read(dash, "alerts")
    if not al.is_empty():
        print(al.sort("sent_at", descending=True).select("sent_at", "ticker", "kind", "score", "delivered").head(8))

    title("SOCIAL (últimas 24 h, por fonte)")
    sc = read(dash, "social_counts")
    if not sc.is_empty():
        recent = sc.filter(pl.col("ts") >= pl.lit(NOW).dt.offset_by("-1d"))
        top = recent.group_by("source").agg(pl.col("count").sum().alias("menções"), pl.len().alias("linhas"))
        print(top.sort("source") if not top.is_empty() else "sem contagens nas últimas 24 h (fontes diárias gravam o dia anterior)")

    title("FONTES COM PROBLEMAS")
    sh = read(dash, "source_health")
    if not sh.is_empty():
        bad = sh.filter(pl.col("consecutive_failures") > 0)
        print("nenhuma" if bad.is_empty() else bad.select("source", "consecutive_failures", "last_success",
                                                          pl.col("last_error").str.slice(0, 60)))
    print()


if __name__ == "__main__":
    main()
