"""Corretoras para paper trading, com a mesma interface — SÓ simulação (eToro DEMO, Alpaca PAPER).

Interface usada por radar/paper/short_fade.py:
  market_open(now)            → bool
  equity()                    → capital (USD) para dimensionar as posições
  prices(symbols, today)      → {símbolo: preço de referência agora (≈ abertura às 9:31)}
  shortable(symbols)          → símbolos que se podem vender a descoberto
  open_short(sym, amount, ref_price, stop_price, tag) → {"entry_id", "stop_id", "qty", "position_id"}
  entry_status(trade)         → {"state": "filled"|"pending"|"rejected", "price", "position_id"}
  exit_check(trade)           → {"stopped": bool, "price"}  (stop disparou?)
  close(trade)                → {"exit_id", "ref_price"}
  exit_status(trade)          → {"state": "filled"|"pending", "price"}
"""

from __future__ import annotations

import math
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
# feriados da NYSE (bolsa fechada) — atualizar todos os anos
NYSE_HOLIDAYS = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
                 date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
                 date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
                 date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24)}


def nyse_open(now: datetime) -> bool:
    t = now.astimezone(NY)
    return t.weekday() < 5 and t.date() not in NYSE_HOLIDAYS and time(9, 30) <= t.time() < time(16, 0)


def us_extended_open(now: datetime) -> bool:
    """Pré-mercado + sessão + pós-mercado das ações dos EUA (4:00–20:00 NY, dias úteis sem feriado)."""
    t = now.astimezone(NY)
    return t.weekday() < 5 and t.date() not in NYSE_HOLIDAYS and time(4, 0) <= t.time() < time(20, 0)


# =============================================================================== eToro (demo)
class EtoroBroker:
    name = "etoro"

    def __init__(self, client) -> None:
        self.c = client

    def market_open(self, now: datetime) -> bool:
        return nyse_open(now)

    def equity(self) -> float:
        p = self.c.portfolio()
        invested = sum(float(x.get("amount") or 0) for x in p.get("positions") or [])
        return float(p.get("credit") or 0) + invested + float(p.get("unrealizedPnL") or 0)

    def cash(self) -> float:
        """Caixa disponível — base do tamanho das entradas (decisão do utilizador 2026-12-02)."""
        return float(self.c.portfolio().get("credit") or 0)

    def prices(self, symbols: list[str], today: date) -> dict[str, float]:
        ids = {s: self.c.instrument_id(s) for s in symbols}
        rates = self.c.rates([i for i in ids.values() if i])
        out = {}
        for s, i in ids.items():
            r = rates.get(i) or {}
            px = r.get("lastExecution") or r.get("bid")
            if px and str(r.get("date", ""))[:10] == today.isoformat():  # cotação de hoje (mercado a funcionar)
                out[s] = float(px)
        return out

    def shortable(self, symbols: list[str]) -> set[str]:
        el = self.c.eligibility(symbols)
        ok = set()
        for s, e in el.items():
            if not e.get("allowOpenPosition"):
                continue
            for lc in e.get("leverageConfigs") or []:
                if str(lc.get("direction", "")).lower() == "short" and str(lc.get("settlementType", "")).lower() == "cfd" \
                        and 1 in (lc.get("leverageValues") or []):
                    ok.add(s)
        return ok

    def open_short(self, symbol: str, amount: float, ref_price: float, stop_price: float, tag: str) -> dict:
        iid = self.c.instrument_id(symbol)
        res = self.c.open_short(iid, amount, stop_price, request_id=tag, trailing=True) or {}   # stop MÓVEL
        return {"entry_id": str(res.get("orderId")), "stop_id": None, "qty": int(math.floor(amount / ref_price)),
                "position_id": None, "instrument_id": iid}

    def entry_status(self, trade: dict) -> dict:
        o = self.c.order_lookup(trade["entry_order_id"]) or {}
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            od = ex.get("openingData") or {}
            return {"state": "filled", "price": float(od.get("avgPrice") or 0) or None,
                    "position_id": str(ex.get("positionId")), "qty": od.get("units")}
        if sid in (4, 7, 8, 10):
            return {"state": "rejected", "note": (o.get("status") or {}).get("errorMessage")}
        return {"state": "pending"}

    def _open_positions(self) -> dict[str, dict]:
        return {str(p.get("positionID")): p for p in (self.c.portfolio().get("positions") or [])}

    def exit_check(self, trade: dict) -> dict:
        """Se a posição desapareceu da carteira sem a termos fechado, foi o stop (preço ≈ nível do stop)."""
        if not trade.get("position_id"):
            return {"stopped": False}
        if trade["position_id"] in self._open_positions():
            return {"stopped": False}
        return {"stopped": True, "price": trade.get("stop_price"), "note": "preço de saída ≈ nível do stop"}

    def close(self, trade: dict) -> dict:
        iid = self.c.instrument_id(trade["ticker"])
        r = self.c.rates([iid]).get(iid) or {}
        px = r.get("lastExecution") or r.get("ask")  # recompra de um short: referência = último preço / ask
        px = float(px) if px else None
        res = self.c.close_position(int(trade["position_id"]), iid) or {}
        oid = (res.get("orderForClose") or {}).get("orderID")
        return {"exit_id": str(oid) if oid else None, "ref_price": px}

    def exit_status(self, trade: dict) -> dict:
        if trade.get("position_id") and trade["position_id"] in self._open_positions():
            return {"state": "pending"}
        return {"state": "filled", "price": trade.get("exit_ref_price"), "note": "preço de saída = cotação no fecho"}


# =============================================================================== Alpaca (paper)
class AlpacaBroker:
    name = "alpaca"

    def __init__(self, client) -> None:
        self.c = client

    def market_open(self, now: datetime) -> bool:
        return bool(self.c.clock().get("is_open"))

    def equity(self) -> float:
        return float(self.c.account().get("equity") or 0)

    def cash(self) -> float:
        a = self.c.account()
        return float(a.get("cash") or a.get("equity") or 0)

    def prices(self, symbols: list[str], today: date) -> dict[str, float]:
        out = {}
        for s, v in (self.c.snapshots(symbols) or {}).items():
            bar, trade = v.get("dailyBar") or {}, v.get("latestTrade") or {}
            px = bar.get("o") if str(bar.get("t", ""))[:10] == today.isoformat() and bar.get("o") else trade.get("p")
            if px:
                out[s] = float(px)
        return out

    def shortable(self, symbols: list[str]) -> set[str]:
        ok = set()
        for s in symbols:
            a = self.c.asset(s)
            if a.get("tradable") and a.get("shortable") and a.get("easy_to_borrow"):
                ok.add(s)
        return ok

    def open_short(self, symbol: str, amount: float, ref_price: float, stop_price: float, tag: str) -> dict:
        qty = int(math.floor(amount / ref_price))
        e = self.c.submit(symbol, qty, "sell", "market", "day", client_order_id=tag)
        st = self.c.submit(symbol, qty, "buy", "stop", "gtc", stop_price=stop_price, client_order_id=tag + "-stop")
        return {"entry_id": e.get("id"), "stop_id": st.get("id"), "qty": qty, "position_id": None}

    def entry_status(self, trade: dict) -> dict:
        o = self.c.order(trade["entry_order_id"])
        if o.get("status") == "filled":
            return {"state": "filled", "price": float(o["filled_avg_price"])}
        if o.get("status") in ("canceled", "expired", "rejected"):
            if trade.get("stop_order_id"):
                try:
                    self.c.cancel(trade["stop_order_id"])
                except Exception:  # noqa: BLE001
                    pass
            return {"state": "rejected", "note": o.get("status")}
        return {"state": "pending"}

    def exit_check(self, trade: dict) -> dict:
        if not trade.get("stop_order_id"):
            return {"stopped": False}
        st = self.c.order(trade["stop_order_id"])
        if st.get("status") == "filled":
            return {"stopped": True, "price": float(st.get("filled_avg_price") or 0)}
        return {"stopped": False}

    def close(self, trade: dict) -> dict:
        st = self.c.order(trade["stop_order_id"]) if trade.get("stop_order_id") else {}
        if st.get("status") in ("new", "accepted", "held", "pending_new"):
            self.c.cancel(trade["stop_order_id"])
        ex = self.c.submit(trade["ticker"], trade["qty"], "buy", "market", "cls", client_order_id=trade["trade_id"] + "-exit")
        return {"exit_id": ex.get("id"), "ref_price": None}

    def exit_status(self, trade: dict) -> dict:
        x = self.c.order(trade["exit_order_id"])
        if x.get("status") == "filled":
            return {"state": "filled", "price": float(x["filled_avg_price"])}
        return {"state": "pending"}
