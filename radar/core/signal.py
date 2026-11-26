"""Esquema unificado de sinal."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class Direction(str, Enum):
    BULL = "bull"
    BEAR = "bear"
    NEUTRAL = "neutral"

    @property
    def sign(self) -> int:
        return {"bull": 1, "bear": -1, "neutral": 0}[self.value]


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Signal(BaseModel):
    """Um sinal ligado a um ticker.

    - `event_time`: quando o evento aconteceu (ex.: data da compra do insider).
    - `public_time`: quando a informação ficou pública (ex.: data do Form 4). O backtest usa SEMPRE esta.
    - `detected_at`: quando o radar o detetou.
    """

    signal_id: str = ""
    ticker: str
    strategy: str
    sub_type: str | None = None
    event_type: str
    direction: Direction
    strength: float = Field(ge=0, le=100)
    confidence: float = Field(ge=0, le=1)
    expected_horizon: int = Field(ge=1, description="dias")
    event_time: datetime
    public_time: datetime
    detected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: str
    evidence: list[str] = Field(default_factory=list)
    raw_payload_ref: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ticker")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("event_time", "public_time", "detected_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        return _utc(v)

    @model_validator(mode="after")
    def _id(self) -> "Signal":
        if self.public_time < self.event_time:
            # a informação não pode ser pública antes do evento; corrigimos para evitar look-ahead
            self.public_time = self.event_time
        if not self.signal_id:
            self.signal_id = self.make_id(self.strategy, self.sub_type, self.event_type, self.ticker,
                                          self.event_time, self.meta.get("dedup_key"))
        return self

    @staticmethod
    def make_id(strategy: str, sub_type: str | None, event_type: str, ticker: str,
                event_time: datetime, dedup_key: Any = None) -> str:
        """ID determinístico: o mesmo evento vindo de fontes diferentes dá o mesmo ID (deduplicação)."""
        basis = json.dumps([strategy, sub_type, event_type, ticker.upper(),
                            _utc(event_time).date().isoformat(), dedup_key], default=str)
        return hashlib.sha1(basis.encode()).hexdigest()[:16]

    @property
    def signed_strength(self) -> float:
        return self.direction.sign * self.strength * self.confidence
