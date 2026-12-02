"""Paper trading do candidato "short de gaps após pico de volume" (ver reports/short_fade_*.md).

Regra (igual à do backtest, preço ≥ $5, stop +30%, detenção 5 sessões):
  véspera:  volume ≥ 3× a média de 20 sessões, fecho ≥ $5, liquidez 20d ≥ $2M/dia  → lista de vigilância
  9:31 NY:  gap = preço atual / fecho anterior − 1 ≥ +10%, ação que a corretora deixa vender a descoberto
            → short de 5% do capital (até 5 por dia, os de maior gap) com stop a +30%
  saída:    15:45 NY da 5.ª sessão depois da entrada (Alpaca: ordem ao fecho; eToro: fecho a mercado)
Corretora: eToro DEMO ou Alpaca PAPER (radar/paper/brokers.py). Nenhuma ordem real.
Não validado fora da amostra: o objetivo é medir ao vivo, não ganhar dinheiro.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.logging import get_logger

log = get_logger("paper.short_fade")
STRATEGY = "short_fade"
DEFAULTS = {"min_gap": 0.10, "min_vol_x": 3.0, "min_price": 5.0, "min_adv": 2e6, "max_per_day": 5,
            "position_pct": 0.05, "stop_pct": 0.15, "hold_sessions": 5}   # stop 15% MÓVEL (decisão 2026-11-29)

TRADE_SCHEMA = {"trade_id": pl.Utf8, "strategy": pl.Utf8, "broker": pl.Utf8, "ticker": pl.Utf8, "side": pl.Utf8,
                "qty": pl.Int64, "amount": pl.Float64, "entry_date": pl.Date, "ref_price": pl.Float64,
                "prev_close": pl.Float64, "gap": pl.Float64, "entry_order_id": pl.Utf8, "position_id": pl.Utf8,
                "entry_fill": pl.Float64, "stop_order_id": pl.Utf8, "stop_price": pl.Float64, "exit_due": pl.Date,
                "exit_order_id": pl.Utf8, "exit_ref_price": pl.Float64, "exit_fill": pl.Float64, "exit_date": pl.Date,
                "status": pl.Utf8, "pnl": pl.Float64, "ret": pl.Float64, "note": pl.Utf8,
                "updated_at": pl.Datetime("us", "UTC")}


def previous_session(d: date) -> date:
    """Sessão da NYSE imediatamente anterior a d (dias úteis, sem feriados da bolsa)."""
    from radar.paper.brokers import NYSE_HOLIDAYS
    out = d - timedelta(days=1)
    while out.weekday() >= 5 or out in NYSE_HOLIDAYS:
        out -= timedelta(days=1)
    return out


def add_sessions(d: date, n: int) -> date:
    """d + n dias úteis (feriados: a saída fica para o dia útil seguinte em que o mercado abre)."""
    out = d
    while n > 0:
        out += timedelta(days=1)
        if out.weekday() < 5:
            n -= 1
    return out


# =============================================================================== funções puras
def watchlist_from_prices(prices: pl.DataFrame, stocks: set[str] | None, p: dict) -> pl.DataFrame:
    """prices: ticker, date, close, volume (≥ 21 sessões por ticker). Devolve a lista para a sessão seguinte."""
    if prices.is_empty():
        return pl.DataFrame()
    x = prices.sort("ticker", "date").with_columns(
        avg_vol=pl.col("volume").rolling_mean(20, min_samples=15).shift(1).over("ticker"),
        adv20=(pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=15).shift(1).over("ticker"),
    ).with_columns(vol_x=pl.col("volume") / pl.col("avg_vol"))
    last = x.group_by("ticker").agg(pl.all().sort_by("date").last())
    last_day = x["date"].max()
    w = last.filter((pl.col("date") == last_day) & (pl.col("vol_x") >= p["min_vol_x"]) & (pl.col("close") >= p["min_price"])
                    & (pl.col("adv20") >= p["min_adv"]))
    if stocks is not None:
        w = w.filter(pl.col("ticker").is_in(list(stocks)))
    return w.select("ticker", pl.col("date").alias("signal_date"), pl.col("close").alias("prev_close"), "vol_x", "adv20")


def select_entries(watch: pl.DataFrame, prices: dict[str, float], p: dict) -> pl.DataFrame:
    """Gap com o preço atual (≈ abertura às 9:31) face ao fecho anterior; os maiores primeiro."""
    rows = []
    for r in watch.iter_rows(named=True):
        px = prices.get(r["ticker"])
        if not px:
            continue
        gap = px / r["prev_close"] - 1
        if gap >= p["min_gap"]:
            rows.append({**r, "ref_price": float(px), "gap": gap})
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows).sort("gap", descending=True).head(int(p["max_per_day"]))


def short_qty(equity: float, price: float, pct: float) -> int:
    return int(math.floor(equity * pct / price)) if price > 0 else 0


def _pnl(r: dict) -> None:
    """Short: ganho = (entrada − saída) × qty; retorno = (entrada − saída) / entrada."""
    if r.get("entry_fill") and r.get("exit_fill"):
        qty = r.get("qty") or (r.get("amount") or 0) / r["entry_fill"]
        r["pnl"] = (r["entry_fill"] - r["exit_fill"]) * qty
        r["ret"] = (r["entry_fill"] - r["exit_fill"]) / r["entry_fill"]


# =============================================================================== com efeitos (corretora + base)
def build_watchlist(store, stocks: set[str] | None, params: dict | None = None) -> pl.DataFrame:
    p = {**DEFAULTS, **(params or {})}
    prices = store.query("SELECT ticker, date, close, volume FROM prices_daily "
                         "WHERE date >= (SELECT max(date) FROM prices_daily) - INTERVAL 40 DAY")
    w = watchlist_from_prices(prices, stocks, p)
    store.execute("DELETE FROM paper_watchlist WHERE strategy = ?", [STRATEGY])
    if not w.is_empty():
        store.upsert_df("paper_watchlist", w.with_columns(strategy=pl.lit(STRATEGY)))
    log.info("short_fade_watchlist", n=w.height)
    return w


def _save(store, rows: list[dict]) -> None:
    if rows:
        now = datetime.now(timezone.utc)
        store.upsert_df("paper_trades", pl.DataFrame([{**{k: None for k in TRADE_SCHEMA}, **{k: v for k, v in r.items()
                                                       if k in TRADE_SCHEMA}, "updated_at": now} for r in rows],
                                                     schema=TRADE_SCHEMA))


def _ny_today(now: datetime) -> date:
    from radar.paper.brokers import NY
    return now.astimezone(NY).date()


def enter(store, broker, params: dict | None = None, now: datetime | None = None, market=None) -> list[dict]:
    """Corre às 9:31 de NY: escolhe os gaps da lista e abre os shorts (com stop) na corretora de simulação.
    market: Regime do SPY — só abre shorts com o SPY ≤ −0,5% (regra do utilizador 2026-12-02)."""
    p = {**DEFAULTS, **(params or {})}
    now = now or datetime.now(timezone.utc)
    if not broker.market_open(now):
        log.info("short_fade_market_closed")
        return []
    if market is not None:
        mok, mwhy = market.allows("short")
        if not mok:
            log.info("short_fade_market_blocked", why=mwhy)
            return []
    today = _ny_today(now)
    watch = store.query("SELECT * FROM paper_watchlist WHERE strategy = ?", [STRATEGY])
    if not watch.is_empty():
        expected = previous_session(today)
        sig_day = watch["signal_date"].max()
        if sig_day != expected:
            # lista feita sobre uma sessão antiga (ex.: a atualização de preços falhou): o gap seria medido contra
            # um fecho velho → não entra
            log.warning("short_fade_stale_watchlist", signal_date=str(sig_day), expected=str(expected))
            return []
    held = set(store.query("SELECT ticker FROM paper_trades WHERE strategy = ? AND status IN ('open', 'closing')",
                           [STRATEGY])["ticker"].to_list())
    if not watch.is_empty():
        watch = watch.filter(~pl.col("ticker").is_in(list(held)))
    if watch.is_empty():
        return []
    picks = select_entries(watch, broker.prices(watch["ticker"].to_list(), today), p)
    if picks.is_empty():
        return []
    ok = broker.shortable(picks["ticker"].to_list())
    # % de entrada sobre a CAIXA disponível (decisão do utilizador 2026-12-02), não sobre o capital total
    avail = broker.cash() if hasattr(broker, "cash") else broker.equity()
    done = []
    for r in picks.iter_rows(named=True):
        t = r["ticker"]
        if t not in ok:
            log.info("short_fade_skip_not_shortable", ticker=t)
            continue
        amount = avail * p["position_pct"]
        if amount < r["ref_price"]:
            continue
        tid = f"sf-{today.isoformat()}-{t}"
        stop_px = round(r["ref_price"] * (1 + p["stop_pct"]), 2)
        try:
            o = broker.open_short(t, amount, r["ref_price"], stop_px, tid)
        except Exception as exc:  # noqa: BLE001 — uma ordem recusada não pára as outras
            log.error("short_fade_open_failed", ticker=t, error=str(exc)[:200])
            continue
        done.append({"trade_id": tid, "strategy": STRATEGY, "broker": broker.name, "ticker": t, "side": "short",
                     "qty": o.get("qty"), "amount": round(amount, 2), "entry_date": today, "ref_price": r["ref_price"],
                     "prev_close": r["prev_close"], "gap": r["gap"], "entry_order_id": o.get("entry_id"),
                     "position_id": o.get("position_id"), "stop_order_id": o.get("stop_id"), "stop_price": stop_px,
                     "exit_due": add_sessions(today, int(p["hold_sessions"])), "status": "open"})
    _save(store, done)
    log.info("short_fade_entries", n=len(done), picks=picks.height)
    return done


def exit_due(store, broker, now: datetime | None = None) -> list[dict]:
    """Corre às 15:45 de NY: fecha as posições cuja saída é hoje (ou está atrasada)."""
    now = now or datetime.now(timezone.utc)
    if not broker.market_open(now):
        return []
    today = _ny_today(now)
    due = store.query("SELECT * FROM paper_trades WHERE strategy = ? AND status = 'open' AND exit_due <= ?",
                      [STRATEGY, today])
    out = []
    for r in due.iter_rows(named=True):
        try:
            chk = broker.exit_check(r)
            if chk.get("stopped"):
                row = {**r, "status": "stopped", "exit_fill": chk.get("price"), "exit_date": today, "note": chk.get("note")}
                _pnl(row)
                out.append(row)
                continue
            c = broker.close(r)
            out.append({**r, "status": "closing", "exit_order_id": c.get("exit_id"), "exit_ref_price": c.get("ref_price")})
        except Exception as exc:  # noqa: BLE001
            log.error("short_fade_exit_failed", ticker=r["ticker"], error=str(exc)[:200])
    _save(store, out)
    return out


def reconcile(store, broker, today: date | None = None) -> list[dict]:
    """Depois do fecho: preços de execução, stops disparados e P&L."""
    rows = store.query("SELECT * FROM paper_trades WHERE strategy = ? AND status IN ('open', 'closing')", [STRATEGY])
    today = today or date.today()
    out = []
    for r in rows.iter_rows(named=True):
        upd = dict(r)
        try:
            if r["entry_fill"] is None:
                e = broker.entry_status(r)
                if e["state"] == "filled":
                    upd["entry_fill"] = e.get("price")
                    upd["position_id"] = e.get("position_id") or r["position_id"]
                    if e.get("qty"):
                        upd["qty"] = int(e["qty"]) if float(e["qty"]).is_integer() else r["qty"]
                elif e["state"] == "rejected":
                    upd["status"], upd["note"] = "not_filled", e.get("note")
            if upd["status"] == "open" and upd.get("entry_fill"):
                chk = broker.exit_check(upd)
                if chk.get("stopped"):
                    upd.update(status="stopped", exit_fill=chk.get("price"), exit_date=today, note=chk.get("note"))
            elif upd["status"] == "closing":
                x = broker.exit_status(upd)
                if x["state"] == "filled":
                    upd.update(status="closed", exit_fill=x.get("price"), exit_date=today,
                               note=x.get("note") or upd.get("note"))
        except Exception as exc:  # noqa: BLE001
            log.error("short_fade_reconcile_failed", ticker=r["ticker"], error=str(exc)[:200])
            continue
        _pnl(upd)
        if upd != r:
            out.append(upd)
    _save(store, out)
    return out


def summary(store) -> str:
    t = store.query("SELECT * FROM paper_trades WHERE strategy = ?", [STRATEGY])
    if t.is_empty():
        return "<b>📄 Paper — short de gaps</b>: sem operações ainda."
    closed = t.filter(pl.col("status").is_in(["closed", "stopped"]) & pl.col("pnl").is_not_null())
    opened = t.filter(pl.col("status").is_in(["open", "closing"]))
    L = ["<b>📄 Paper — short de gaps</b> (só simulação)",
         f"Abertas: {opened.height} | fechadas: {closed.height} | stops: {int((t['status'] == 'stopped').sum())}"]
    if closed.height:
        L.append(f"P&L total: ${closed['pnl'].sum():,.0f} | retorno médio por trade: {closed['ret'].mean() * 100:+.2f}% | "
                 f"acerto: {(closed['ret'] > 0).mean() * 100:.0f}%")
    for r in opened.sort("entry_date").iter_rows(named=True):
        L.append(f"• {r['ticker']} short ${r['amount'] or 0:,.0f} desde {r['entry_date']} (gap {r['gap'] * 100:+.0f}%, "
                 f"stop ${r['stop_price']}, sai {r['exit_due']})")
    return "\n".join(L)
