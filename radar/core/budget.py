"""Teto de gastos mensal para fontes pagas (X API, Apify/TikTok).

Cada pedido pago é registado em `api_spend` com o custo estimado (ou real, quando a fonte o diz). Antes de cada
pedido pergunta-se ao guarda se ainda cabe no teto do mês civil (UTC). Ao chegar a 80% e a 100% avisa uma vez
por mês (Telegram via callback); a 100% os pedidos param até ao mês seguinte.

Os tetos no painel de cada fornecedor (X: "Spending limit"; Apify: "Monthly usage limit") devem ser postos ao mesmo
valor — este guarda é a 2.ª barreira, não a única.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable
from datetime import datetime, timezone

from radar.core.logging import get_logger
from radar.sources.base import SourceError

log = get_logger(__name__)


class BudgetExceeded(SourceError):
    """O pedido ultrapassaria o teto mensal da fonte."""


def month_start(now: datetime) -> datetime:
    n = now.astimezone(timezone.utc)
    return datetime(n.year, n.month, 1, tzinfo=timezone.utc)


def days_left_in_month(now: datetime) -> int:
    n = now.astimezone(timezone.utc)
    return monthrange(n.year, n.month)[1] - n.day + 1


class SpendGuard:
    def __init__(self, store, source: str, cap_usd: float, notify: Callable[[str], object] | None = None,
                 external: Callable[[], float | None] | None = None, clock: Callable[[], datetime] | None = None):
        self.store, self.source, self.cap = store, source, float(cap_usd)
        self.notify, self.external = notify, external
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ leitura
    def spent(self) -> float:
        """Gasto do mês: o maior entre o registo local e o que o fornecedor reporta (quando há)."""
        start = month_start(self.clock())
        local = self.store.one("SELECT coalesce(sum(cost_usd), 0) FROM api_spend WHERE source = ? AND ts >= ? "
                               "AND kind = 'call'", [self.source, start])[0]
        ext = None
        if self.external is not None:
            try:
                ext = self.external()
            except Exception as exc:  # noqa: BLE001 — sem leitura externa fica o registo local
                log.warning("budget_external_failed", source=self.source, error=str(exc)[:160])
        return max(float(local), float(ext or 0.0))

    def remaining(self) -> float:
        return max(0.0, self.cap - self.spent())

    def daily_allowance(self) -> float:
        """O que resta do mês repartido pelos dias que faltam (para não gastar tudo no início do mês)."""
        return self.remaining() / days_left_in_month(self.clock())

    # ------------------------------------------------------------------ controlo
    def check(self, est_cost: float) -> None:
        """Levanta BudgetExceeded se o pedido não couber no teto; avisa a 80% / 100%."""
        spent = self.spent()
        if self.cap <= 0 or spent + est_cost > self.cap + 1e-9:
            self._alert_once("cap", f"⛔ {self.source}: teto mensal de ${self.cap:.2f} atingido "
                                    f"(gasto ≈ ${spent:.2f}). Pedidos parados até ao próximo mês.")
            raise BudgetExceeded(self.source, "BUDGET", f"teto mensal ${self.cap:.2f} (gasto ${spent:.2f})")

    def record(self, cost_usd: float, units: float = 1, note: str = "") -> None:
        self._insert("call", cost_usd, units, note)
        spent = self.spent()
        if spent >= 0.8 * self.cap:
            self._alert_once("warn80", f"⚠️ {self.source}: {spent / self.cap:.0%} do teto mensal "
                                       f"(${spent:.2f} de ${self.cap:.2f}).")

    # ------------------------------------------------------------------ interno
    def _insert(self, kind: str, cost: float, units: float, note: str) -> None:
        self.store.execute("INSERT INTO api_spend VALUES (?, ?, ?, ?, ?, ?)",
                           [self.source, self.clock(), kind, float(cost), float(units), note[:200]])

    def _alert_once(self, kind: str, text: str) -> None:
        done = self.store.one("SELECT count(*) FROM api_spend WHERE source = ? AND kind = ? AND ts >= ?",
                              [self.source, kind, month_start(self.clock())])[0]
        if done:
            return
        self._insert(kind, 0.0, 0, text)
        log.warning("budget_alert", source=self.source, kind=kind)
        if self.notify is not None:
            try:
                self.notify(text)
            except Exception as exc:  # noqa: BLE001
                log.warning("budget_notify_failed", error=str(exc)[:160])


def summary(store, caps: dict[str, float], now: datetime | None = None) -> list[dict]:
    """Gasto do mês por fonte paga (para relatórios/dashboard)."""
    start = month_start(now or datetime.now(timezone.utc))
    out = []
    for src, cap in caps.items():
        r = store.one("SELECT coalesce(sum(cost_usd), 0), coalesce(sum(units), 0) FROM api_spend "
                      "WHERE source = ? AND ts >= ? AND kind = 'call'", [src, start])
        out.append({"source": src, "spent_usd": round(float(r[0]), 4), "units": float(r[1]), "cap_usd": cap})
    return out
