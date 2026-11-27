"""Módulo H — watchlist do setor (machine vision, segurança, ótica industrial) e notas manuais.

Notas manuais (notes.yaml, editável a qualquer momento; o radar relê-o a cada 15 min):
  - {ticker: CGNX, direction: bull, strength: 60, date: 2026-11-27, horizon: 20, text: "..."}
Cada nota vira um sinal da estratégia "watchlist" (peso próprio em config.yaml). Uma nota expira ao fim de `horizon`
dias. ⚠️ Só informação pública ou observação geral de mercado — nunca informação confidencial do empregador ou de
clientes (o ficheiro diz isto no topo).
A watchlist em si (config.yaml → watchlist) aparece no resumo pré-abertura e no dashboard.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule

log = get_logger("watchlist")


def load_notes(path: Path | str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("notes") or []


def watchlist_tickers(cfg: dict) -> dict[str, list[str]]:
    """config.yaml → watchlist: {grupo: {tickers: [...]}} → {grupo: [tickers]}."""
    return {g: [str(t).upper() for t in (v or {}).get("tickers") or []] for g, v in (cfg or {}).items()}


class NotesModule(StrategyModule):
    name = "watchlist"
    source = "notes"

    def __init__(self, params=None, ticker_meta=None, notes: list[dict] | None = None, today: date | None = None):
        super().__init__(params, ticker_meta)
        root = Path(__file__).resolve().parents[2]
        self.path = root / self.params.get("notes_file", "notes.yaml")
        self._notes, self._today = notes, today

    def fetch(self) -> list[dict]:
        return self._notes if self._notes is not None else load_notes(self.path)

    def detect(self, raw: list[dict]) -> list[dict]:
        today = self._today or date.today()
        out = []
        for n in raw or []:
            try:
                d = date.fromisoformat(str(n["date"]))
                if (today - d).days > int(n.get("horizon", 20)) or d > today:
                    continue  # expirada ou datada no futuro
                direction = str(n.get("direction", "bull")).lower()
                if direction not in ("bull", "bear", "neutral"):
                    raise ValueError(f"direção inválida: {direction}")
                out.append({**n, "ticker": str(n["ticker"]).upper(), "direction": direction, "day": d})
            except (KeyError, ValueError) as exc:
                log.warning("note_invalid", note=str(n)[:120], error=str(exc)[:120])
        return out

    def run(self) -> list[Signal]:
        return self.to_signals(self.detect(self.fetch()))

    def to_signals(self, notes: list[dict]) -> list[Signal]:
        out = []
        for n in notes:
            t = datetime.combine(n["day"], datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=12)
            key = hashlib.sha1(f"{n['ticker']}|{n['day']}|{n.get('text', '')}".encode()).hexdigest()[:12]
            out.append(Signal(
                ticker=n["ticker"], strategy=self.name, sub_type="note", event_type="manual_note",
                direction=Direction(n["direction"]), strength=float(max(0, min(100, n.get("strength", 50)))),
                confidence=0.3, expected_horizon=int(n.get("horizon", 20)), event_time=t, public_time=t,
                source="notes", meta={"text": str(n.get("text", ""))[:300], "dedup_key": key}))
        return out
