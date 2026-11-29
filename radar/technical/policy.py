"""Política de trading (config/trading_policy.yaml): leitura, validação e dimensionamento de posições.

O MESMO código dimensiona as posições no backtest e nas intenções de ordem Demo — o que se testa é o que se executa.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "config" / "trading_policy.yaml"


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    raw: dict

    @property
    def risk(self) -> dict:
        return self.raw["risk"]

    @property
    def hash(self) -> str:
        return hashlib.sha256(json.dumps(self.raw, sort_keys=True, default=str).encode()).hexdigest()[:12]

    def alloc_family(self, tech_family: str) -> str:
        return self.raw["family_map"].get(tech_family, "event_driven")

    def family_gross_cap(self, alloc_family: str) -> float:
        """Teto de exposição bruta da família = % de alocação × exposição bruta máxima."""
        return self.raw["allocation"].get(alloc_family, 0) / 100 * self.risk["max_gross_exposure_pct"] / 100

    def size(self, equity: float, entry: float, stop: float, risk_mult: float = 1.0) -> int:
        """Ações a comprar: risco até ao stop = risk_per_trade_pct × equity, limitado a max_position_pct.
        0 se o stop não estiver abaixo da entrada (posição longa)."""
        if not (entry > 0 and 0 < stop < entry):
            return 0
        risk_usd = equity * self.risk["risk_per_trade_pct"] / 100 * risk_mult
        by_risk = risk_usd / (entry - stop)
        by_cap = equity * self.risk["max_position_pct"] / 100 / entry
        return max(0, math.floor(min(by_risk, by_cap)))

    def risk_multiplier(self, drawdown: float) -> float | None:
        """Regras de drawdown (do pico): None = sem entradas novas; 0,5 = risco a metade."""
        r = self.risk
        if drawdown >= r["drawdown_halt_pct"] / 100:
            return None
        if drawdown >= r["drawdown_reduction_pct"] / 100:
            return 0.5
        return 1.0


def load(path: Path | str = DEFAULT) -> Policy:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    ex, r = raw.get("execution") or {}, raw.get("risk") or {}
    if raw.get("environment") != "demo":
        raise PolicyError("environment tem de ser exatamente 'demo'")
    if ex.get("real_trading_allowed") is not False or ex.get("agent_portfolio_allowed") is not False:
        raise PolicyError("real_trading_allowed e agent_portfolio_allowed têm de ser false")
    if ex.get("mode") not in ("read_only", "shadow", "demo"):
        raise PolicyError(f"execution.mode inválido: {ex.get('mode')!r}")
    if r.get("leverage_enabled"):
        raise PolicyError("alavancagem não suportada")
    if abs(sum(raw["allocation"].values()) - 100) > 1e-6:
        raise PolicyError("allocation tem de somar 100")
    return Policy(raw)
