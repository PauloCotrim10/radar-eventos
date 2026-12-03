"""eToro Public API — SÓ ambiente DEMO (carteira virtual). Nenhuma ordem real.

Documentação: https://api-portal.etoro.com (lida em 2026-11-27).
- Autenticação: cabeçalhos x-api-key (Public API Key), x-user-key (User Key de ambiente **Demo**) e x-request-id
  (UUID por pedido, também usado como referência idempotente nas ordens). As chaves Demo e Real são diferentes.
- Todos os caminhos de negociação usados aqui têm o segmento `/demo/`; o cliente recusa caminhos sem ele.
- Short de ações = CFD (`transaction: "sellShort"`, `settlementType: "cfd"`), com `stopLossRate` obrigatório.
- Limites: ~20 pedidos/min nas ordens, 60/min em carteira e consultas, 120/min em dados de mercado.
"""

from __future__ import annotations

import time
import uuid

import httpx

from radar.core.logging import get_logger, redact
from radar.sources.base import RateLimiter, SourceError

BASE = "https://public-api.etoro.com"
_NS = uuid.UUID("5d0a4f7e-3c1b-4f2a-9b6e-7a1d2c3e4f50")   # espaço de nomes fixo do radar


def as_guid(request_id: str) -> str:
    """A eToro exige um GUID em x-request-id (erro 422 RequestIdNotValidGuid em 30/11/2026). Um ID que já é GUID passa
    tal e qual; qualquer outro (ex.: "PAG|2026-11-30") vira um GUID determinístico (uuid5) — o mesmo ID dá sempre o
    mesmo GUID, mantendo a proteção contra ordens duplicadas."""
    try:
        return str(uuid.UUID(str(request_id)))
    except ValueError:
        return str(uuid.uuid5(_NS, str(request_id)))
log = get_logger("source.etoro")


class EtoroDemo:
    name = "etoro"

    def __init__(self, api_key: str, user_key: str, client: httpx.Client | None = None) -> None:
        if not api_key or not user_key:
            raise SourceError(self.name, "CONFIG", "ETORO_API_KEY / ETORO_USER_KEY (chave DEMO) em falta no .env")
        self.client = client or httpx.Client(timeout=30)
        self.client.headers.update({"x-api-key": api_key, "x-user-key": user_key, "Accept": "application/json"})
        self.trade_limiter = RateLimiter(18)   # ordens: 20/min
        self.info_limiter = RateLimiter(55)    # carteira/consultas: 60/min
        self.data_limiter = RateLimiter(110)   # dados de mercado: 120/min
        self._ids: dict[str, int] = {}

    def _req(self, method: str, path: str, limiter: RateLimiter, request_id: str | None = None, **kw):
        if "/trading/" in path and "/demo/" not in path:
            raise SourceError(self.name, "CONFIG", "só são permitidos endpoints DEMO do eToro")
        rid = as_guid(request_id) if request_id else str(uuid.uuid4())
        for attempt in range(4):
            limiter.wait()
            headers = {"x-request-id": rid}
            try:
                r = self.client.request(method, BASE + path, headers=headers, **kw)
            except httpx.TransportError as exc:
                log.warning("transport_error", path=path, error=redact(str(exc)))
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(float(r.headers.get("retry-after") or 2 ** (attempt + 1)))
                continue
            if r.status_code >= 400:
                raise SourceError(self.name, r.status_code, redact(r.text[:300]))
            return r.json() if r.content else None
        raise SourceError(self.name, "ERR", path)

    # ------------------------------------------------------------------ instrumentos e dados
    def instrument_id(self, symbol: str) -> int | None:
        if symbol in self._ids:
            return self._ids[symbol]
        js = self._req("GET", "/api/v1/market-data/search", self.data_limiter, params={"internalSymbolFull": symbol}) or {}
        for it in js.get("items") or []:
            if str(it.get("internalSymbolFull", "")).upper() == symbol.upper():
                self._ids[symbol] = int(it["instrumentId"])
                return self._ids[symbol]
        return None

    def symbol(self, instrument_id: int) -> str | None:
        """Símbolo eToro (ex.: 18 → GOLD) — para posições abertas fora do radar (manuais / testes)."""
        iid = int(instrument_id)
        for s, i in self._ids.items():
            if i == iid:
                return s
        js = self._req("GET", "/api/v1/market-data/instruments", self.data_limiter,
                       params={"instrumentIds": str(iid)}) or {}
        for it in js.get("instrumentDisplayDatas") or []:
            if int(it.get("instrumentID", -1)) == iid and it.get("symbolFull"):
                self._ids[str(it["symbolFull"])] = iid
                return str(it["symbolFull"])
        return None

    def rates(self, instrument_ids: list[int]) -> dict[int, dict]:
        out = {}
        for i in range(0, len(instrument_ids), 100):
            chunk = instrument_ids[i:i + 100]
            js = self._req("GET", "/api/v1/market-data/instruments/rates", self.data_limiter,
                           params={"instrumentIds": ",".join(str(x) for x in chunk)}) or {}
            for r in js.get("rates") or []:
                out[int(r["instrumentID"])] = r
        return out

    def candles(self, instrument_id: int, interval: str, count: int, direction: str = "asc") -> list[dict]:
        """Velas históricas da eToro (preço a que a eToro negoceia): interval OneHour | FourHours | OneDay | OneWeek…
        Cada vela: fromDate (UTC, início), open, high, low, close. A última pode estar ainda a decorrer."""
        js = self._req("GET", f"/api/v1/market-data/instruments/{int(instrument_id)}/history/candles/{direction}/"
                       f"{interval}/{int(count)}", self.data_limiter) or {}
        out: list[dict] = []
        for blk in js.get("candles") or []:
            out += blk.get("candles") or []
        return out

    def eligibility(self, symbols: list[str]) -> dict[str, dict]:
        js = self._req("POST", "/api/v2/trading/info/demo/eligibility", self.trade_limiter,
                       json={"symbols": symbols[:100], "currency": "USD"}) or {}
        return {str(e.get("symbol", "")).upper(): e for e in js.get("eligibilities") or []}

    # ------------------------------------------------------------------ carteira demo
    def portfolio(self) -> dict:
        return (self._req("GET", "/api/v1/trading/info/demo/pnl", self.info_limiter) or {}).get("clientPortfolio") or {}

    def order_lookup(self, order_id: int | str) -> dict:
        return self._req("GET", "/api/v2/trading/info/demo/orders:lookup", self.info_limiter, params={"orderId": order_id})

    # ------------------------------------------------------------------ ordens demo
    def open_short(self, instrument_id: int, amount_usd: float, stop_rate: float, request_id: str,
                   trailing: bool = False) -> dict:
        body = {"action": "open", "transaction": "sellShort", "instrumentId": instrument_id, "settlementType": "cfd",
                "orderType": "mkt", "leverage": 1, "amount": round(amount_usd, 2), "orderCurrency": "usd",
                "stopLossRate": round(stop_rate, 4), "stopLossType": "trailing" if trailing else "fixed"}
        return self._req("POST", "/api/v2/trading/execution/demo/orders", self.trade_limiter, request_id=request_id, json=body)

    def open_long(self, instrument_id: int, amount_usd: float, leverage: int, stop_rate: float, request_id: str) -> dict:
        """Long em CFD com alavancagem (docs: transaction "buy"; leverage > 1 exige stopLossRate).
        `amount_usd` é a MARGEM investida; a exposição é amount × leverage."""
        if leverage < 1 or not stop_rate or stop_rate <= 0:
            raise SourceError("etoro", "ORDER", "long alavancado exige leverage ≥ 1 e stopLossRate")
        body = {"action": "open", "transaction": "buy", "instrumentId": instrument_id, "settlementType": "cfd",
                "orderType": "mkt", "leverage": int(leverage), "amount": round(amount_usd, 2), "orderCurrency": "usd",
                "stopLossRate": round(stop_rate, 4), "stopLossType": "fixed"}
        return self._req("POST", "/api/v2/trading/execution/demo/orders", self.trade_limiter, request_id=request_id, json=body)

    def open_position(self, instrument_id: int, direction: str, amount_usd: float, leverage: int, stop_rate: float,
                      request_id: str, trailing: bool = False, settlement: str = "cfd") -> dict:
        """Long ("buy") ou short ("sellShort") em CFD com stop fixo ou móvel (stopLossType "trailing": a eToro move o
        stop mantendo a distância inicial). `amount_usd` é a margem; exposição = amount × leverage."""
        if direction not in ("long", "short") or leverage < 1 or not stop_rate or stop_rate <= 0:
            raise SourceError("etoro", "ORDER", "direção/alavancagem/stop inválidos")
        body = {"action": "open", "transaction": "buy" if direction == "long" else "sellShort",
                "instrumentId": instrument_id, "settlementType": settlement, "orderType": "mkt", "leverage": int(leverage),
                "amount": round(amount_usd, 2), "orderCurrency": "usd", "stopLossRate": round(stop_rate, 4),
                "stopLossType": "trailing" if trailing else "fixed"}
        return self._req("POST", "/api/v2/trading/execution/demo/orders", self.trade_limiter, request_id=request_id, json=body)

    def update_stop(self, position_id: int | str, stop_rate: float, request_id: str | None = None,
                    trailing: bool = False) -> dict:
        """Muda o stop de uma posição aberta (docs: PATCH /api/v2/trading/demo/positions/{id}; resposta 202 assíncrona)."""
        if not stop_rate or stop_rate <= 0:
            raise SourceError("etoro", "ORDER", "stopLossRate inválido")
        return self._req("PATCH", f"/api/v2/trading/demo/positions/{int(position_id)}", self.info_limiter,
                         request_id=request_id, json={"stopLossRate": round(stop_rate, 4),
                                                      "stopLossType": "trailing" if trailing else "fixed"})

    def close_position(self, position_id: int, instrument_id: int) -> dict:
        return self._req("POST", f"/api/v1/trading/execution/demo/market-close-orders/positions/{position_id}",
                         self.trade_limiter, json={"InstrumentID": instrument_id, "UnitsToDeduct": None})
