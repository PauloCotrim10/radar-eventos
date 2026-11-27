"""Score composto por ticker (0–100) com bónus de confluência.

Regras (explicáveis de propósito, para o backtest poder recalibrar cada peça):
1. Cada sinal contribui `direção × strength × confidence × decaimento(idade)`; o decaimento é exponencial
   com meia-vida `signal_half_life_days`, e o sinal deixa de contar depois de `expected_horizon` dias.
2. Por estratégia fica a contribuição mais forte (os sinais de uma estratégia sobrepõem-se) × peso da estratégia.
3. Direção dominante = sinal da soma. Base = maior contribuição entre as estratégias que concordam.
4. Confluência: +X% por cada estratégia extra a concordar, mais bónus de pares específicos
   (ex.: money_flow+insiders).
5. Estratégias em sentido contrário retiram metade da sua força. Baixa liquidez multiplica pela penalização.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from radar.core.signal import Direction, Signal


@dataclass
class TickerScore:
    ticker: str
    score: float
    direction: Direction
    n_strategies: int
    components: dict[str, float] = field(default_factory=dict)
    signal_ids: list[str] = field(default_factory=list)
    priority_combo: bool = False


@dataclass
class ScoringConfig:
    strategy_weights: dict[str, float]
    half_life_days: float = 5.0
    confluence_bonus: float = 0.15
    pair_bonus: dict[frozenset, float] = field(default_factory=dict)
    low_liquidity_penalty: float = 0.5
    priority_combos: list[list[tuple[str, str]]] = field(default_factory=list)
    signal_weights: dict[str, float] = field(default_factory=dict)  # "estratégia:direção" → multiplicador (calibration.yaml)

    @classmethod
    def from_settings(cls, raw: dict[str, Any]) -> "ScoringConfig":
        from pathlib import Path

        import yaml

        from radar.core.config import ROOT
        def load(name: str) -> dict:
            f = ROOT / name
            return (yaml.safe_load(Path(f).read_text(encoding="utf-8")) or {}) if Path(f).exists() else {}
        cal = load(raw.get("scoring", {}).get("calibration_file") or "calibration.yaml")
        live = load(raw.get("scoring", {}).get("calibration_live_file") or "calibration_live.yaml")
        sw = {str(k): float(v) for k, v in (cal.get("signal_weights") or {}).items()}
        for k, adj in (live.get("live_adjust") or {}).items():  # ajuste ao vivo (dias 8+) multiplica o do backtest
            sw[str(k)] = round(sw.get(str(k), 1.0) * float(adj), 3)
        cfg = cls._from_raw(raw)
        cfg.signal_weights = sw
        return cfg

    @classmethod
    def _from_raw(cls, raw: dict[str, Any]) -> "ScoringConfig":
        sc = raw.get("scoring", {})
        weights = {k: float(v.get("weight", 1.0)) for k, v in raw.get("strategies", {}).items()
                   if v.get("enabled", True)}
        pairs = {frozenset(k.split("+")): float(v) for k, v in (sc.get("confluence_pairs_bonus") or {}).items()}
        combos = []
        for combo in sc.get("priority_combos") or []:
            combos.append([tuple(item.split(":", 1)) if ":" in item else (item, "") for item in combo])
        return cls(
            strategy_weights=weights,
            half_life_days=float(sc.get("signal_half_life_days", 5)),
            confluence_bonus=float(sc.get("confluence_bonus_per_extra_strategy", 0.15)),
            pair_bonus=pairs,
            low_liquidity_penalty=float(sc.get("low_liquidity_penalty", 0.5)),
            priority_combos=combos,
        )


def decay(age_days: float, half_life: float, horizon: int) -> float:
    if age_days < 0 or age_days > horizon:
        return 0.0
    return math.exp(-math.log(2) * age_days / half_life)


def calibration_key(sig: Signal) -> str:
    """Chave da calibração: estratégia (no money flow, o sub-sinal; 13D e 13G juntos) + direção."""
    strat = sig.strategy
    if strat == "money_flow" and sig.sub_type:
        strat = "money_flow:" + ("sched_13dg" if sig.sub_type in ("sched_13d", "sched_13g") else sig.sub_type)
    return f"{strat}:{sig.direction.value}"


def _matches(sig: Signal, strategy: str, tag: str) -> bool:
    return sig.strategy == strategy and (not tag or tag in (sig.sub_type, sig.event_type))


def score_ticker(ticker: str, signals: list[Signal], cfg: ScoringConfig, now: datetime | None = None,
                 liquid: bool | None = True) -> TickerScore:
    now = now or datetime.now(timezone.utc)
    per_strategy: dict[str, float] = defaultdict(float)
    used: list[Signal] = []
    for s in signals:
        if s.public_time > now:  # nunca usar informação ainda não pública
            continue
        w = cfg.strategy_weights.get(s.strategy)
        if w is None:
            continue
        d = decay((now - s.public_time).total_seconds() / 86400, cfg.half_life_days, s.expected_horizon)
        if d == 0:
            continue
        # dentro de uma estratégia os sinais sobrepõem-se (cada Form 4 novo traz o cluster todo):
        # fica o mais forte, não a soma, para não contar o mesmo evento várias vezes
        v = s.signed_strength * d * cfg.signal_weights.get(calibration_key(s), 1.0)
        if abs(v) > abs(per_strategy[s.strategy]):
            per_strategy[s.strategy] = v
        used.append(s)

    comps = {k: max(-100.0, min(100.0, v)) * cfg.strategy_weights[k] for k, v in per_strategy.items()}
    total = sum(comps.values())
    if not comps or abs(total) < 1e-9:
        return TickerScore(ticker, 0.0, Direction.NEUTRAL, 0, comps, [s.signal_id for s in used])

    sign = 1 if total > 0 else -1
    agree = {k: abs(v) for k, v in comps.items() if v * sign > 0}
    oppose = sum(abs(v) for k, v in comps.items() if v * sign < 0)
    base = max(agree.values())
    mult = 1 + cfg.confluence_bonus * (len(agree) - 1)
    keys = set(agree)
    for pair, bonus in cfg.pair_bonus.items():
        if pair <= keys:
            mult += bonus
    score = base * mult - 0.5 * oppose
    if liquid is False:
        score *= cfg.low_liquidity_penalty
    score = max(0.0, min(100.0, score))

    agreeing_sigs = [s for s in used if s.strategy in agree]
    priority = any(all(any(_matches(s, st, tag) for s in agreeing_sigs) for st, tag in combo)
                   for combo in cfg.priority_combos if combo)

    return TickerScore(ticker, round(score, 2), Direction.BULL if sign > 0 else Direction.BEAR, len(agree),
                       {k: round(v, 2) for k, v in comps.items()}, [s.signal_id for s in used], priority)


def score_all(signals: list[Signal], cfg: ScoringConfig, now: datetime | None = None,
              liquidity: dict[str, bool] | None = None) -> list[TickerScore]:
    by_ticker: dict[str, list[Signal]] = defaultdict(list)
    for s in signals:
        by_ticker[s.ticker].append(s)
    liquidity = liquidity or {}
    out = [score_ticker(t, sigs, cfg, now, liquidity.get(t, True)) for t, sigs in by_ticker.items()]
    return sorted(out, key=lambda x: x.score, reverse=True)
