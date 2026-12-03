"""Relatório DEMO vs BACKTEST da fase 0b (prompt #2, secção 6: "pelo menos 4–8 semanas e 30 trades na conta demo,
depois um relatório demo contra backtest. Só passa para a conta real com aprovação escrita e capital reduzido").

Semanal (domingo) no Telegram + Excel em <dados>/reports/demo_vs_backtest.xlsx (o radar nunca passa sozinho à conta
real: o relatório só diz se o PORTÃO de validação já foi atingido).
Resultado de cada trade fechado: preço de saída registado; se a eToro o fechou pelo stop sem preço registado, conta-se
a saída no stop (aproximação, assinalada).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

# Referências do backtest walk-forward (fora da amostra dez/2024–nov/2026, Fase0b_Bussola_SPY.xlsx)
BACKTEST = {
    "Divergência RSI 1h": {"trades_mes": 3.0, "acerto": 0.46, "exp_R": 0.71, "cagr": 0.33, "max_dd": -0.095},
    "Momentum ações": {"trades_mes": None, "acerto": None, "exp_R": None, "cagr": 0.50, "max_dd": -0.46},
}
GATE_WEEKS, GATE_TRADES = 4, 30


def _q(store, sql: str) -> pl.DataFrame:
    try:
        return store.query(sql)
    except Exception:  # noqa: BLE001 — tabela ainda não criada
        return pl.DataFrame()


def trades(store) -> pl.DataFrame:
    """Trades das famílias da fase 0b, com o resultado (fração e R) dos fechados."""
    div = _q(store, "SELECT 'Divergência RSI 1h' AS familia, ticker, status, opened_at, exit_date, "
                    "coalesce(entry_fill, ref_price) AS entry, stop_price, exit_price, note FROM div_trades "
                    "WHERE status IN ('open', 'closed')")
    mom = _q(store, "SELECT 'Momentum ações' AS familia, ticker, status, updated_at AS opened_at, exit_date, "
                    "coalesce(entry_fill, ref_price) AS entry, stop_price, exit_price, note FROM mom_trades "
                    "WHERE status IN ('open', 'closed')")
    parts = [x.with_columns(pl.col("opened_at").cast(pl.Datetime("us", "UTC")), pl.col("exit_date").cast(pl.Date))
             for x in (div, mom) if not x.is_empty()]
    if not parts:
        return pl.DataFrame(schema={"familia": pl.Utf8, "ticker": pl.Utf8, "status": pl.Utf8, "ret": pl.Float64,
                                    "R": pl.Float64, "approx": pl.Boolean})
    t = pl.concat(parts, how="vertical_relaxed")
    approx = pl.col("exit_price").is_null() & (pl.col("status") == "closed")
    exit_px = pl.when(approx).then(pl.col("stop_price")).otherwise(pl.col("exit_price"))
    return t.with_columns(approx=approx, exit_px=exit_px).with_columns(
        ret=pl.when(pl.col("status") == "closed").then(pl.col("exit_px") / pl.col("entry") - 1),
        R=pl.when((pl.col("status") == "closed") & (pl.col("familia") == "Divergência RSI 1h"))
        .then((pl.col("exit_px") - pl.col("entry")) / (pl.col("entry") - pl.col("stop_price"))))


def summary(t: pl.DataFrame) -> pl.DataFrame:
    if t.is_empty():
        return pl.DataFrame()
    return t.group_by("familia").agg(
        abertos=(pl.col("status") == "open").sum(), fechados=(pl.col("status") == "closed").sum(),
        acerto=(pl.col("ret") > 0).sum() / (pl.col("status") == "closed").sum().clip(1, None),
        ret_medio=pl.col("ret").mean(), exp_R=pl.col("R").mean(), aproximados=pl.col("approx").sum()).sort("familia")


def equity_stats(store, start: date) -> dict:
    e = _q(store, f"SELECT ts, equity FROM equity_log WHERE ts >= '{start}' ORDER BY ts")
    spy = _q(store, f"SELECT date, close FROM prices_daily WHERE ticker = 'SPY' AND date >= '{start}' ORDER BY date")
    out = {"dias": 0, "ret": None, "max_dd": None, "spy": None}
    if not e.is_empty():
        v = e["equity"]
        out.update(ret=float(v[-1] / v[0] - 1), max_dd=float((v / v.cum_max() - 1).min()),
                   dias=(e["ts"][-1] - e["ts"][0]).days)
    if spy.height >= 2:
        out["spy"] = float(spy["close"][-1] / spy["close"][0] - 1)
    return out


def gate(weeks: float, closed: int) -> tuple[bool, str]:
    ok = weeks >= GATE_WEEKS and closed >= GATE_TRADES
    return ok, (f"{weeks:.1f} de {GATE_WEEKS}–8 semanas, {closed} de {GATE_TRADES} trades fechados"
                + (" — PORTÃO ATINGIDO: relatório final demo vs backtest; passar à conta real só com aprovação ESCRITA"
                   if ok else " — continuar em demo"))


def text(s: pl.DataFrame, eq: dict, start: date) -> str:
    closed = int(s["fechados"].sum()) if not s.is_empty() else 0
    ok, g = gate(eq["dias"] / 7, closed)
    lines = [f"🧪 <b>Demo vs backtest — fase 0b</b> (desde {start:%d/%m/%Y}, eToro DEMO)"]
    if eq["ret"] is not None:
        spy = f" · SPY {eq['spy']:+.1%}" if eq["spy"] is not None else ""
        lines.append(f"Capital {eq['ret']:+.1%} em {eq['dias']} dias · pior queda {eq['max_dd']:.1%}{spy}")
    for r in s.iter_rows(named=True) if not s.is_empty() else []:
        b = BACKTEST.get(r["familia"], {})
        ref = (f" (backtest: acerto {b['acerto']:.0%}, {b['exp_R']:+.2f}R)" if b.get("exp_R") is not None else
               f" (backtest: {b.get('cagr', 0):.0%}/ano, queda máx. {b.get('max_dd', 0):.0%})")
        res = ("sem trades fechados" if not r["fechados"] else
               f"acerto {r['acerto']:.0%}, média {r['ret_medio']:+.1%}"
               + (f", {r['exp_R']:+.2f}R" if r["exp_R"] is not None else "")
               + (f" ({r['aproximados']} saídas estimadas no stop)" if r["aproximados"] else ""))
        lines.append(f"• {r['familia']}: {r['abertos']} abertos, {r['fechados']} fechados — {res}{ref}")
    lines.append(("✅ " if ok else "⏳ ") + g)
    return "\n".join(lines)


def run(store, data_dir: Path, start: date, notify=None) -> str:
    t = trades(store)
    s = summary(t)
    eq = equity_stats(store, start)
    txt = text(s, eq, start)
    out = Path(data_dir) / "reports"
    out.mkdir(parents=True, exist_ok=True)
    try:
        s.write_excel(out / "demo_vs_backtest.xlsx", worksheet="Resumo") if not s.is_empty() else None
        if not t.is_empty():
            t.drop("opened_at").write_csv(out / "demo_trades.csv")
    except Exception:  # noqa: BLE001 — xlsxwriter pode não estar instalado; o texto segue na mesma
        pass
    if notify:
        notify(txt)
    return txt
