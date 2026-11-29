"""Backtest técnico — dois níveis:

1. `trade_outcomes`: cada sinal simulado sozinho (entrada na abertura seguinte, stop intradiário pelo pior caso,
   alvo, saídas por regra no fecho → abertura seguinte, prazo máximo). Dá a expectância em R e o t por estratégia,
   sem efeitos de capacidade.
2. `simulate_portfolio`: a carteira com a política de risco (config/trading_policy.yaml): 0,25% de risco por trade,
   5% por posição, 50% de exposição bruta, 10 posições, tetos por família, travões de perda diária e de drawdown,
   sem alavancagem, sem shorts, sem reforço em perda. Custos: pb por lado + taxa fixa por ordem, com multiplicador
   para testes de stress (×1, ×1,5, ×2).

Regras de execução (protocolo do handoff, secção 3): um sinal do fecho de D nunca é executado no fecho de D; entra
na abertura de D+1. Se a abertura já estiver abaixo do stop, não entra. Se no mesmo dia a barra tocar stop e alvo,
conta o stop (pior caso). Ação que deixa de cotar (delistagem) sai ao último fecho conhecido.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import polars as pl

from radar.technical.policy import Policy

EXIT_COLS = ["sma5", "sma20", "sma50", "ema21"]


@dataclass
class Costs:
    bps_per_side: float = 5.0      # spread + slippage em ações do S&P 500
    fee_per_order: float = 1.0     # comissão fixa por ordem (eToro: $1 em ações dos EUA; configurável)
    mult: float = 1.0              # stress: 1, 1.5, 2

    def slip(self) -> float:
        return self.bps_per_side * self.mult / 1e4

    def fee(self) -> float:
        return self.fee_per_order * self.mult


# ================================================================================ 1. resultado de cada sinal
def _arrays(f: pl.DataFrame) -> dict[str, dict]:
    out = {}
    for t, g in f.sort("date").partition_by("ticker", as_dict=True).items():
        g = g.sort("date")
        out[t[0]] = {"date": g["date"].to_list(), **{c: g[c].to_numpy() for c in ["open", "high", "low", "close", *EXIT_COLS]}}
    return out


def trade_outcomes(f: pl.DataFrame, signals: pl.DataFrame, costs: Costs = Costs()) -> pl.DataFrame:
    """Uma linha por sinal: entrada, saída, motivo, retorno líquido e múltiplo de R (risco = entrada − stop)."""
    arr = _arrays(f)
    idx = {t: {d: i for i, d in enumerate(a["date"])} for t, a in arr.items()}
    rows = []
    for s in signals.iter_rows(named=True):
        a = arr.get(s["ticker"])
        if a is None:
            continue
        i = idx[s["ticker"]].get(s["date"])
        if i is None or i + 1 >= len(a["date"]):
            continue
        res = _walk(a, i + 1, s, costs)
        if res:
            rows.append({**{k: s[k] for k in ("ticker", "date", "strategy_id", "family", "score")}, **res})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def _walk(a: dict, j: int, s: dict, costs: Costs) -> dict | None:
    stop, target = s["stop"], s["target"]
    entry_raw = a["open"][j]
    if not (entry_raw > stop) or not math.isfinite(entry_raw):
        return None
    entry = entry_raw * (1 + costs.slip())
    risk = entry - stop
    eb, ea, mh = s["exit_below"], s["exit_above"], int(s["max_hold"])
    n = len(a["date"])
    k, reason, px = j, "end_of_data", a["close"][n - 1]
    while k < n:
        lo, hi, op = a["low"][k], a["high"][k], a["open"][k]
        if lo <= stop:
            px, reason = (min(op, stop) if k > j else stop), "stop"
            break
        if target is not None and target == target and hi >= target:
            px, reason = (max(op, target) if k > j else target), "target"
            break
        c = a["close"][k]
        held = k - j + 1
        rule = ((eb and c < a[eb][k]) or (ea and c > a[ea][k]) or held >= mh)
        if rule and k + 1 < n:
            px, reason, k = a["open"][k + 1], ("time" if held >= mh else "rule"), k + 1
            break
        k += 1
    exit_px = px * (1 - costs.slip())
    return {"entry_date": a["date"][j], "exit_date": a["date"][min(k, n - 1)], "entry": entry, "exit": exit_px,
            "ret": exit_px / entry - 1, "r": (exit_px - entry) / risk, "reason": reason,
            "stop_pct": risk / entry, "bars": min(k, n - 1) - j + 1}


def random_control(f: pl.DataFrame, signals: pl.DataFrame, seed: int, draws: int = 1) -> pl.DataFrame:
    """Controlo aleatório emparelhado: mesmo dia, mesma regra de saída e mesma distância relativa do stop/alvo,
    mas um ticker sorteado entre os membros do universo nesse dia."""
    rng = random.Random(seed)
    uni = f.filter(pl.col("in_universe")).group_by("date").agg(pl.col("ticker"), pl.col("close"))
    pool = {r["date"]: (r["ticker"], r["close"]) for r in uni.iter_rows(named=True)}
    closes = dict(zip(zip(f["ticker"], f["date"]), f["close"]))
    out = []
    for s in signals.iter_rows(named=True):
        c0 = closes.get((s["ticker"], s["date"]))
        if not c0 or s["date"] not in pool:
            continue
        tks, cls = pool[s["date"]]
        for _ in range(draws):
            i = rng.randrange(len(tks))
            k = cls[i] / c0
            out.append({**s, "ticker": tks[i], "stop": s["stop"] * k,
                        "target": None if s["target"] is None else s["target"] * k})
    return pl.DataFrame(out, schema=signals.schema) if out else signals.clear()


# ================================================================================ 2. carteira com a política
@dataclass
class Position:
    ticker: str
    strategy_id: str
    family: str
    shares: int
    entry: float
    stop: float
    target: float | None
    exit_below: str | None
    exit_above: str | None
    max_hold: int
    entry_date: date
    held: int = 0
    exit_next_open: str | None = None
    last_close: float = 0.0


@dataclass
class Book:
    equity0: float
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[dict] = field(default_factory=list)
    curve: list[dict] = field(default_factory=list)


def simulate_portfolio(f: pl.DataFrame, signals: pl.DataFrame, policy: Policy, costs: Costs = Costs(),
                       start: date | None = None, end: date | None = None, close_at_end: bool = True,
                       book_out: list | None = None) -> tuple[pl.DataFrame, pl.DataFrame]:
    """close_at_end=False (modo shadow): as posições ainda abertas ficam no livro (devolvido em book_out[0])."""
    r = policy.risk
    book = Book(equity0=float(policy.raw["initial_equity_usd"]), cash=float(policy.raw["initial_equity_usd"]))
    cols = ["ticker", "open", "high", "low", "close", *EXIT_COLS]
    ff = f.filter((pl.col("date") >= start) if start else pl.lit(True)).filter((pl.col("date") <= end) if end else pl.lit(True))
    days = sorted(ff["date"].unique().to_list())
    by_day = {d[0]: g for d, g in ff.select("date", *cols).partition_by("date", as_dict=True,
                                                                         include_key=False).items()}
    sig = signals.with_columns(prio=pl.col("score").rank("average").over("date", "strategy_id")
                               / pl.len().over("date", "strategy_id"))
    sig_by_day = {d[0]: g.sort("prio", descending=True) for d, g in sig.partition_by("date", as_dict=True).items()}
    peak, prev_eq, prev_day = book.equity0, book.equity0, None
    blocked_days = 0
    for d in days:
        bars = {row[0]: row for row in by_day[d].iter_rows()}
        bi = {c: i for i, c in enumerate(cols)}
        # --- saídas marcadas no fecho anterior (abertura de hoje); delistadas saem ao último fecho
        for t in list(book.positions):
            p = book.positions[t]
            b = bars.get(t)
            if b is None:
                _close(book, p, p.last_close, d, "delisted", costs)
            elif p.exit_next_open:
                _close(book, p, b[bi["open"]], d, p.exit_next_open, costs)
        # --- entradas na abertura de hoje (sinais do fecho anterior)
        equity = prev_eq
        dd = 1 - equity / peak
        mult = policy.risk_multiplier(dd)
        daily_loss_hit = prev_day is not None and prev_day < -r["daily_loss_limit_pct"] / 100
        if mult is None or daily_loss_hit:   # travões: sem entradas hoje (as saídas continuam)
            blocked_days += 1
        else:
            cand = sig_by_day.get(_prev(days, d))
            if cand is not None:
                _enter(book, cand, bars, bi, d, equity, mult, policy, costs)
        # --- stops / alvos intradiários e regras no fecho
        for t in list(book.positions):
            p = book.positions[t]
            b = bars.get(t)
            if b is None:
                continue
            op, hi, lo, cl = b[bi["open"]], b[bi["high"]], b[bi["low"]], b[bi["close"]]
            same_day = p.entry_date == d
            if lo <= p.stop:
                _close(book, p, p.stop if same_day else min(op, p.stop), d, "stop", costs)
                continue
            if p.target is not None and hi >= p.target:
                _close(book, p, p.target if same_day else max(op, p.target), d, "target", costs)
                continue
            p.held += 1
            p.last_close = cl
            if p.held >= p.max_hold:
                p.exit_next_open = "time"
            elif (p.exit_below and cl < (b[bi[p.exit_below]] or -1)) or (p.exit_above and cl > (b[bi[p.exit_above]] or 1e18)):
                p.exit_next_open = "rule"
        eq = book.cash + sum(p.shares * p.last_close for p in book.positions.values())
        gross = sum(p.shares * p.last_close for p in book.positions.values())
        book.curve.append({"date": d, "equity": eq, "gross": gross / eq, "positions": len(book.positions)})
        prev_day = eq / prev_eq - 1
        prev_eq, peak = eq, max(peak, eq)
    if close_at_end:
        for p in list(book.positions.values()):   # fecho contabilístico no fim
            _close(book, p, p.last_close, days[-1], "end_of_data", costs)
    if book_out is not None:
        book_out.append(book)
    curve = pl.DataFrame(book.curve)
    return pl.DataFrame(book.trades) if book.trades else pl.DataFrame(), curve.with_columns(
        blocked_days=pl.lit(blocked_days))


def _prev(days: list[date], d: date) -> date | None:
    i = days.index(d)
    return days[i - 1] if i else None


def _enter(book: Book, cand: pl.DataFrame, bars: dict, bi: dict, d: date, equity: float, mult: float,
           policy: Policy, costs: Costs) -> None:
    r = policy.risk
    gross = lambda: sum(p.shares * p.entry for p in book.positions.values())  # noqa: E731
    fam_gross = {}
    for p in book.positions.values():
        a = policy.alloc_family(p.family)
        fam_gross[a] = fam_gross.get(a, 0) + p.shares * p.entry
    for s in cand.iter_rows(named=True):
        if len(book.positions) >= r["max_concurrent_positions"]:
            break
        t = s["ticker"]
        if t in book.positions or t not in bars:          # sem reforço / sem duas estratégias no mesmo ticker
            continue
        op = bars[t][bi["open"]]
        if not (op and op > s["stop"]):
            continue
        fill = op * (1 + costs.slip())
        n = policy.size(equity, fill, s["stop"], mult)
        val = n * fill
        fam = policy.alloc_family(s["family"])
        if n <= 0 or gross() + val > r["max_gross_exposure_pct"] / 100 * equity:
            continue
        if fam_gross.get(fam, 0) + val > policy.family_gross_cap(fam) * equity:
            continue
        if val + costs.fee() > book.cash:
            continue
        book.cash -= val + costs.fee()
        fam_gross[fam] = fam_gross.get(fam, 0) + val
        book.positions[t] = Position(t, s["strategy_id"], s["family"], n, fill, s["stop"], s["target"],
                                     s["exit_below"], s["exit_above"], int(s["max_hold"]), d, last_close=op)


def _close(book: Book, p: Position, px: float, d: date, reason: str, costs: Costs) -> None:
    fill = px * (1 - costs.slip())
    book.cash += p.shares * fill - costs.fee()
    pnl = p.shares * (fill - p.entry) - 2 * costs.fee()
    book.trades.append({"ticker": p.ticker, "strategy_id": p.strategy_id, "family": p.family,
                        "entry_date": p.entry_date, "exit_date": d, "shares": p.shares, "entry": p.entry,
                        "exit": fill, "stop": p.stop, "pnl": pnl, "ret": fill / p.entry - 1,
                        "r": (fill - p.entry) / (p.entry - p.stop), "reason": reason})
    del book.positions[p.ticker]


# ================================================================================ métricas
def curve_metrics(curve: pl.DataFrame, equity0: float) -> dict:
    if curve.is_empty():
        return {}
    eq = curve["equity"].to_numpy()
    r = np.diff(np.concatenate([[equity0], eq])) / np.concatenate([[equity0], eq[:-1]])
    years = max(1e-9, len(eq) / 252)
    peak = np.maximum.accumulate(np.concatenate([[equity0], eq]))
    dd = 1 - np.concatenate([[equity0], eq]) / peak
    vol = r.std(ddof=1) * math.sqrt(252) if len(r) > 1 else float("nan")
    down = r[r < 0].std(ddof=1) * math.sqrt(252) if (r < 0).sum() > 1 else float("nan")
    cagr = (eq[-1] / equity0) ** (1 / years) - 1
    return {"total_return": eq[-1] / equity0 - 1, "cagr": cagr, "vol": vol,
            "sharpe": (r.mean() * 252) / vol if vol else float("nan"),
            "sortino": (r.mean() * 252) / down if down else float("nan"),
            "max_dd": float(dd.max()), "calmar": cagr / dd.max() if dd.max() > 0 else float("nan"),
            "avg_gross": float(curve["gross"].mean()), "avg_positions": float(curve["positions"].mean()),
            "days": len(eq), "worst_day": float(r.min()) if len(r) else float("nan")}


def trade_metrics(t: pl.DataFrame) -> dict:
    if t.is_empty():
        return {"trades": 0}
    r = t["r"].to_numpy()
    wins, losses = r[r > 0], r[r <= 0]
    se = r.std(ddof=1) / math.sqrt(len(r)) if len(r) > 1 else float("nan")
    out = {"trades": len(r), "mean_r": float(r.mean()), "t": float(r.mean() / se) if se else float("nan"),
           "win_rate": float((r > 0).mean()), "avg_win_r": float(wins.mean()) if len(wins) else 0.0,
           "avg_loss_r": float(losses.mean()) if len(losses) else 0.0,
           "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf"),
           "avg_bars": float(t["bars"].mean()) if "bars" in t.columns else None}
    if "ret" in t.columns:
        out["mean_ret"] = float(t["ret"].mean())
    return out


def bootstrap_ci(x: np.ndarray, n: int = 2000, seed: int = 7, block: int = 5) -> tuple[float, float]:
    """IC 95% da média por bootstrap em blocos (dependência serial)."""
    if len(x) < 2 * block:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    nb = math.ceil(len(x) / block)
    starts = rng.integers(0, len(x) - block + 1, size=(n, nb))
    means = np.array([np.concatenate([x[s:s + block] for s in row])[:len(x)].mean() for row in starts])
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def deflated_sharpe(sr: float, n_obs: int, trials: int, skew: float = 0.0, kurt: float = 3.0,
                    sr_var: float | None = None) -> float:
    """Deflated Sharpe Ratio (Bailey & López de Prado, 2014): probabilidade de o Sharpe verdadeiro > 0 depois de
    descontar o máximo esperado de `trials` tentativas. sr em unidades por período (não anualizado)."""
    from statistics import NormalDist
    nd = NormalDist()
    if trials < 1 or n_obs < 3:
        return float("nan")
    v = sr_var if sr_var is not None else 1 / n_obs
    g = 0.5772156649
    sr0 = math.sqrt(v) * ((1 - g) * nd.inv_cdf(1 - 1 / max(trials, 2)) + g * nd.inv_cdf(1 - 1 / (max(trials, 2) * math.e)))
    den = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr ** 2))
    return nd.cdf((sr - sr0) * math.sqrt(n_obs - 1) / den)
