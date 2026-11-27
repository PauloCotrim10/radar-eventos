"""Alpaca — SÓ conta paper (https://paper-api.alpaca.markets). Nenhuma ordem real.

O cliente recusa qualquer base URL que não seja a de paper trading. Chaves nos cabeçalhos
(APCA-API-KEY-ID / APCA-API-SECRET-KEY), nunca no URL nem nos logs.
Dados de mercado: feed IEX (grátis, tempo real só da IEX; o preço pode diferir ligeiramente do consolidado).
"""

from __future__ import annotations

import time

import httpx

from radar.core.logging import get_logger, redact
from radar.sources.base import RateLimiter, SourceError

PAPER_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
log = get_logger("source.alpaca")


class AlpacaPaper:
    name = "alpaca"

    def __init__(self, key_id: str, secret: str, base_url: str = PAPER_URL, per_minute: float = 150,
                 client: httpx.Client | None = None) -> None:
        if base_url.rstrip("/") != PAPER_URL:
            raise SourceError(self.name, "CONFIG", "só é permitida a conta PAPER da Alpaca (paper-api.alpaca.markets)")
        if not key_id or not secret:
            raise SourceError(self.name, "CONFIG", "ALPACA_API_KEY / ALPACA_SECRET em falta no .env")
        self.client = client or httpx.Client(timeout=30)
        self.client.headers.update({"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret,
                                    "Accept": "application/json"})
        self.limiter = RateLimiter(per_minute)

    def _req(self, method: str, url: str, **kw):
        for attempt in range(4):
            self.limiter.wait()
            try:
                r = self.client.request(method, url, **kw)
            except httpx.TransportError as exc:
                log.warning("transport_error", url=url, error=redact(str(exc)))
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** (attempt + 1))
                continue
            if r.status_code >= 400:
                raise SourceError(self.name, r.status_code, redact(r.text[:200]))
            return r.json() if r.content else None
        raise SourceError(self.name, "ERR", url)

    # ------------------------------------------------------------------ conta e mercado
    def account(self) -> dict:
        return self._req("GET", f"{PAPER_URL}/v2/account")

    def clock(self) -> dict:
        return self._req("GET", f"{PAPER_URL}/v2/clock")

    def asset(self, symbol: str) -> dict:
        return self._req("GET", f"{PAPER_URL}/v2/assets/{symbol}")

    def positions(self) -> list[dict]:
        return self._req("GET", f"{PAPER_URL}/v2/positions") or []

    def open_orders(self) -> list[dict]:
        return self._req("GET", f"{PAPER_URL}/v2/orders", params={"status": "open", "limit": 500}) or []

    def order(self, order_id: str) -> dict:
        return self._req("GET", f"{PAPER_URL}/v2/orders/{order_id}")

    def snapshots(self, symbols: list[str]) -> dict:
        """Último preço e barra diária (IEX) de vários símbolos: {sym: {"latestTrade": {...}, "dailyBar": {...}}}."""
        out = {}
        for i in range(0, len(symbols), 100):
            chunk = symbols[i:i + 100]
            out.update(self._req("GET", f"{DATA_URL}/v2/stocks/snapshots",
                                 params={"symbols": ",".join(chunk), "feed": "iex"}) or {})
        return out

    # ------------------------------------------------------------------ ordens (paper)
    def submit(self, symbol: str, qty: int, side: str, type_: str = "market", tif: str = "day",
               stop_price: float | None = None, client_order_id: str | None = None) -> dict:
        body = {"symbol": symbol, "qty": str(int(qty)), "side": side, "type": type_, "time_in_force": tif}
        if stop_price is not None:
            body["stop_price"] = f"{stop_price:.2f}"
        if client_order_id:
            body["client_order_id"] = client_order_id[:48]
        return self._req("POST", f"{PAPER_URL}/v2/orders", json=body)

    def cancel(self, order_id: str) -> None:
        self._req("DELETE", f"{PAPER_URL}/v2/orders/{order_id}")
