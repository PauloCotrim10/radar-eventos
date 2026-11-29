"""Modo SHADOW — a "política oficial com estado" a correr ao vivo SEM ordens (DEMO / VIRTUAL — NÃO É DINHEIRO REAL).

Todos os dias úteis, depois dos preços do dia:
1. Reconstrói o estado de cada membro do S&P 500 (radar/technical/state.py) e gera os sinais técnicos filtrados por
   estado e regime + os eventos do radar ao vivo (13F top/consenso, PEAD) com espera pelo estado certo.
2. Repete a carteira desde `start` com o MESMO motor do backtest (radar/technical/backtest.py::simulate_portfolio)
   e a política de risco (config/trading_policy.yaml) → posições abertas, trades fechados, curva de capital.
   Determinístico: correr duas vezes dá o mesmo livro; um dia falhado é recuperado no dia seguinte.
3. Calcula as INTENÇÕES de ordem para a próxima abertura (o que a conta Demo faria) e grava-as com um ID único
   (idempotente). NADA é enviado à eToro: este módulo nem importa o cliente da corretora.

Confirmação limpa (os dados de teste do backtest já foram usados): só os resultados daqui para a frente contam.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from radar.core.logging import get_logger
from radar.technical import backtest as bt
from radar.technical import events as evm
from radar.technical import plugins as pg
from radar.technical import universe as un
from radar.technical.features import add_features, pivots, weekly_bars
from radar.technical.policy import Policy, load as load_policy
from radar.technical.state import add_state, filter_by_state, with_prev_state

log = get_logger("trading.shadow")
LABEL = "DEMO / VIRTUAL — NÃO É DINHEIRO REAL · SHADOW: nenhuma ordem enviada"
WARMUP_DAYS = 430          # ~300 sessões para SMA200 + estado longo
EVENT_SUBTYPES = ["f13f_top", "f13f_consensus"]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS shadow_intents (
    intent_id VARCHAR PRIMARY KEY,   -- hash(data do sinal, ticker, estratégia, política) → idempotente
    created_at TIMESTAMPTZ,
    signal_date DATE,
    for_open DATE,                   -- sessão em cuja abertura a ordem seria executada
    ticker VARCHAR, strategy_id VARCHAR, family VARCHAR, side VARCHAR,
    qty INTEGER, ref_price DOUBLE, stop DOUBLE, target DOUBLE, risk_usd DOUBLE, notional DOUBLE,
    policy_hash VARCHAR, mode VARCHAR, sent BOOLEAN
);
CREATE TABLE IF NOT EXISTS shadow_trades (
    ticker VARCHAR, strategy_id VARCHAR, family VARCHAR, entry_date DATE, exit_date DATE, shares INTEGER,
    entry DOUBLE, exit DOUBLE, stop DOUBLE, pnl DOUBLE, ret DOUBLE, r DOUBLE, reason VARCHAR, status VARCHAR,
    PRIMARY KEY (ticker, entry_date)  -- sem reforço: 1 posição por ticker de cada vez
);
CREATE TABLE IF NOT EXISTS shadow_curve (date DATE PRIMARY KEY, equity DOUBLE, gross DOUBLE, positions INTEGER);
"""


def ensure_tables(store) -> None:
    store.execute(SCHEMA_SQL)


def intent_id(signal_date: date, ticker: str, strategy_id: str, policy_hash: str) -> str:
    return hashlib.sha256(f"{signal_date}|{ticker}|{strategy_id}|{policy_hash}".encode()).hexdigest()[:16]


def build_signals(f: pl.DataFrame, weekly: pl.DataFrame, reg: pl.DataFrame, live_events: pl.DataFrame,
                  days: list[date]) -> pl.DataFrame:
    tech = pg.ta099_regime_filter(filter_by_state(pg.generate(f, weekly), f), reg)
    frames = [tech]
    if not live_events.is_empty():
        ev = evm.events_from_df(live_events, days)
        if not ev.is_empty():
            es = evm.generate(f, ev)
            frames.append(es.filter(pl.col("strategy_id").str.ends_with("+STATE")))
    return pl.concat(frames, how="vertical_relaxed").sort("date", "strategy_id", "ticker")


def next_intents(book: bt.Book, f: pl.DataFrame, sig: pl.DataFrame, last: date, policy: Policy,
                 costs: bt.Costs, next_session: date) -> list[dict]:
    """O que o livro faria na próxima abertura com os sinais do fecho de `last` (preço de referência = fecho)."""
    cand = sig.filter(pl.col("date") == last)
    if cand.is_empty():
        return []
    cand = cand.with_columns(prio=pl.col("score").rank("average").over("strategy_id")
                             / pl.len().over("strategy_id")).sort("prio", descending=True)
    cols = ["ticker", "open", "high", "low", "close", *bt.EXIT_COLS]
    bars = {r[0]: r for r in f.filter(pl.col("date") == last).select(cols).with_columns(
        open=pl.col("close")).iter_rows()}           # referência: o fecho de hoje faz de abertura estimada
    bi = {c: i for i, c in enumerate(cols)}
    equity = book.cash + sum(p.shares * p.last_close for p in book.positions.values())
    peak = max([c["equity"] for c in book.curve] + [book.equity0])
    mult = policy.risk_multiplier(1 - equity / peak)
    if mult is None:
        return []
    trial = bt.Book(book.equity0, book.cash, dict(book.positions))
    before = set(trial.positions)
    bt._enter(trial, cand, bars, bi, next_session, equity, mult, policy, costs)
    out = []
    for t in set(trial.positions) - before:
        p = trial.positions[t]
        out.append({"ticker": t, "strategy_id": p.strategy_id, "family": p.family, "side": "buy", "qty": p.shares,
                    "ref_price": p.entry, "stop": p.stop, "target": p.target,
                    "risk_usd": p.shares * (p.entry - p.stop), "notional": p.shares * p.entry})
    return out


def run(store, data_dir: Path, start: date, contact: str = "", now: datetime | None = None,
        policy: Policy | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    policy = policy or load_policy()
    mode = policy.raw["execution"]["mode"]
    if mode not in ("shadow", "read_only", "demo"):
        raise RuntimeError(f"modo de execução inválido: {mode}")
    ensure_tables(store)
    tdir = data_dir / "technical"
    tdir.mkdir(parents=True, exist_ok=True)
    mp = tdir / "sp500_membership.parquet"
    if not mp.exists() or (now.timestamp() - mp.stat().st_mtime) > 7 * 86400:      # atualizar 1×/semana
        cur, ch = un.fetch(contact)
        un.build_membership(cur, ch, date(2021, 11, 29), now.date()).write_parquet(mp)
    since = start - timedelta(days=WARMUP_DAYS)
    tick_all = set(store.query("SELECT DISTINCT ticker FROM prices_daily WHERE date >= ?", [since])["ticker"])
    mem = un.alias_to_prices(pl.read_parquet(mp), tick_all)
    tickers = sorted(set(mem["ticker"]) | {"SPY"})
    px = store.query("SELECT ticker, date, open, high, low, close, volume FROM prices_daily WHERE date >= ? "
                     "AND ticker IN (SELECT unnest(?))", [since, tickers])
    days = sorted(px.filter(pl.col("ticker") == "SPY")["date"].to_list())
    if not days or days[-1] < start:
        return {"status": "waiting", "start": str(start), "last_prices": str(days[-1]) if days else None}
    f = un.membership_mask(mem, pivots(add_features(px))).with_columns(pl.col("in_universe").fill_null(False))
    f = with_prev_state(add_state(f))
    live = store.query("SELECT ticker, strategy, sub_type, direction, strength, public_time FROM signals "
                       "WHERE public_time >= ? AND strategy = 'money_flow' AND sub_type IN (SELECT unnest(?))",
                       [datetime.combine(start - timedelta(days=40), datetime.min.time(), tzinfo=timezone.utc),
                        EVENT_SUBTYPES])
    sig = build_signals(f, weekly_bars(px, days), pg.regime(px.filter(pl.col("ticker") == "SPY")), live, days)
    costs = bt.Costs()
    sig_live = sig.filter(pl.col("date") >= _prev_day(days, start))   # entradas só a partir de `start`
    book_out: list = []
    trades, curve = bt.simulate_portfolio(f, sig_live, policy, costs, start, days[-1], close_at_end=False,
                                          book_out=book_out)
    book = book_out[0]
    last = days[-1]
    nxt = _next_session(last)
    intents = next_intents(book, f, sig, last, policy, costs, nxt)
    ph = policy.hash
    rows = [{"intent_id": intent_id(last, i["ticker"], i["strategy_id"], ph), "created_at": now, "signal_date": last,
             "for_open": nxt, **i, "policy_hash": ph, "mode": mode, "sent": False} for i in intents]
    if rows:
        store.upsert_df("shadow_intents", pl.DataFrame(rows))
    open_rows = [{"ticker": p.ticker, "strategy_id": p.strategy_id, "family": p.family, "entry_date": p.entry_date,
                  "exit_date": None, "shares": p.shares, "entry": p.entry, "exit": None, "stop": p.stop,
                  "pnl": p.shares * (p.last_close - p.entry), "ret": p.last_close / p.entry - 1,
                  "r": (p.last_close - p.entry) / (p.entry - p.stop), "reason": "aberta", "status": "open"}
                 for p in book.positions.values()]
    closed = trades.with_columns(status=pl.lit("closed")) if not trades.is_empty() else pl.DataFrame()
    allt = pl.concat([x for x in (closed, pl.DataFrame(open_rows)) if not x.is_empty()], how="diagonal_relaxed") \
        if (open_rows or not closed.is_empty()) else pl.DataFrame()
    with store._lock:
        store.execute("DELETE FROM shadow_trades")
        store.execute("DELETE FROM shadow_curve")
    if not allt.is_empty():
        store.upsert_df("shadow_trades", allt.select(
            "ticker", "strategy_id", "family", "entry_date", "exit_date", "shares", "entry", "exit", "stop", "pnl",
            "ret", "r", "reason", "status"))
    if not curve.is_empty():
        store.upsert_df("shadow_curve", curve.select("date", "equity", "gross", "positions"))
    eq = curve["equity"][-1] if not curve.is_empty() else book.equity0
    res = {"status": "ok", "last_prices": str(last), "equity": round(eq, 2),
           "return": eq / book.equity0 - 1, "open": len(book.positions), "closed": 0 if trades.is_empty() else trades.height,
           "intents": rows, "signals_today": sig.filter(pl.col("date") == last).height}
    log.info("shadow_run", **{k: v for k, v in res.items() if k != "intents"}, n_intents=len(rows))
    return res


def _prev_day(days: list[date], d: date) -> date:
    before = [x for x in days if x < d]
    return before[-1] if before else d


def _next_session(d: date) -> date:
    from radar.paper.brokers import NYSE_HOLIDAYS
    n = d + timedelta(days=1)
    while n.weekday() >= 5 or n in NYSE_HOLIDAYS:
        n += timedelta(days=1)
    return n


def telegram_text(res: dict, spy_ret: float | None = None) -> str:
    if res.get("status") != "ok":
        return f"🕶️ <b>Shadow</b> à espera (início {res.get('start')}; últimos preços {res.get('last_prices')})."
    lines = [f"🕶️ <b>SHADOW</b> — {LABEL}",
             f"Capital virtual: ${res['equity']:,.0f} ({res['return']:+.2%} desde o início) · "
             f"{res['open']} abertas · {res['closed']} fechadas"]
    if res["intents"]:
        lines.append(f"Intenções para a abertura de {res['intents'][0]['for_open']} (não enviadas):")
        for i in res["intents"][:10]:
            lines.append(f"• {i['ticker']} {i['qty']} @ ~${i['ref_price']:.2f}, stop ${i['stop']:.2f} "
                         f"(risco ${i['risk_usd']:.0f}) — {i['strategy_id']}")
    else:
        lines.append("Sem intenções para a próxima abertura (paciência: nenhum ticker no estado certo).")
    return "\n".join(lines)
