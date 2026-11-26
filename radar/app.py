"""Orquestração: fontes → módulos → bus → armazenamento + scoring + alertas."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.alerts.formatting import format_alert
from radar.alerts.telegram import TelegramNotifier
from radar.core.bus import EventBus
from radar.core.config import Settings
from radar.core.logging import get_logger
from radar.core.prices import last_close, trailing_return
from radar.core.scoring import ScoringConfig, TickerScore, score_ticker
from radar.core.signal import Signal
from radar.core.store import Store
from radar.core.universe import ticker_meta
from radar.sources.massive import MassiveSource
from radar.sources.quiver import QuiverSource
from radar.strategies.base import StrategyModule
from radar.strategies.congress import CongressModule
from radar.strategies.contracts import ContractsModule
from radar.strategies.insiders import InsidersModule

log = get_logger("app")
LISBON = ZoneInfo("Europe/Lisbon")


class Radar:
    def __init__(self, s: Settings, store: Store | None = None, notifier: TelegramNotifier | None = None,
                 quiver: QuiverSource | None = None, massive: MassiveSource | None = None) -> None:
        self.s = s
        self.store = store or Store(s.db_path)
        self.notifier = notifier or TelegramNotifier(s.secrets.telegram_bot_token, s.secrets.telegram_chat_id,
                                                     s.log_dir / "telegram_outbox.txt")
        self.quiver = quiver or QuiverSource(s.secrets.quiver_api_key, s.get("sources.quiver.base_url"),
                                             s.get("sources.quiver.max_requests_per_minute", 30), s.cache_dir)
        self.massive = massive or MassiveSource(s.secrets.massive_api_key, s.get("sources.massive.base_url"),
                                                s.get("sources.massive.max_requests_per_minute", 300), s.cache_dir)
        self.scoring = ScoringConfig.from_settings(s.raw)
        self.meta = ticker_meta(self.store)
        self.bus = EventBus()
        self.bus.subscribe(self._on_signals)
        self.modules = self._build_modules()

    def _build_modules(self) -> dict[str, StrategyModule]:
        cfg = self.s.get("strategies", {})
        mods: dict[str, StrategyModule] = {}
        if cfg.get("insiders", {}).get("enabled"):
            mods["insiders"] = InsidersModule(self.quiver, cfg["insiders"], self.meta,
                                              price_lookup=lambda t, d: trailing_return(self.store, t, d, 60))
        if cfg.get("contracts", {}).get("enabled"):
            mods["contracts"] = ContractsModule(self.quiver, cfg["contracts"], self.meta)
        if cfg.get("congress", {}).get("enabled"):
            mods["congress"] = CongressModule(self.quiver, cfg["congress"], self.meta)
        return mods

    # ------------------------------------------------------------------ execução
    def run_module(self, name: str) -> int:
        mod = self.modules[name]
        try:
            signals = mod.run()
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"{mod.source}:{name}", ok=False, error=str(exc))
            log.error("module_failed", module=name, error=str(exc)[:300])
            return 0
        self.store.record_health(f"{mod.source}:{name}", ok=True, rows=len(signals))
        self.bus.publish(signals)
        return len(signals)

    def run_all(self) -> dict[str, int]:
        return {name: self.run_module(name) for name in self.modules}

    # ------------------------------------------------------------------ bus
    def _on_signals(self, signals: list[Signal]) -> None:
        new_ids = set(self.store.save_signals(signals))
        new = [s for s in signals if s.signal_id in new_ids]
        log.info("signals_saved", received=len(signals), new=len(new))
        if not new:
            return
        max_age = timedelta(hours=float(self.s.get("alerts.max_signal_age_hours", 48)))
        now = datetime.now(timezone.utc)
        fresh = [s for s in new if now - s.public_time <= max_age]
        for ticker in sorted({s.ticker for s in fresh}):
            ts, sigs = self.score(ticker, now)
            self.save_score(ts, now)
            self.maybe_alert(ts, sigs, [s for s in fresh if s.ticker == ticker])

    def rescore_recent(self, hours: float | None = None, digest: bool = False) -> int:
        """Pontua (e alerta, se for caso) os tickers com sinais públicos nas últimas `hours` horas.

        Com `digest=True` os alertas saem numa única mensagem-resumo (útil na primeira carga).
        """
        now = datetime.now(timezone.utc)
        hours = hours or float(self.s.get("alerts.max_signal_age_hours", 48))
        fresh = self.store.load_signals(since=now - timedelta(hours=hours), until=now)
        self._digest = [] if digest else None
        try:
            for ticker in sorted({s.ticker for s in fresh}):
                ts, sigs = self.score(ticker, now)
                self.save_score(ts, now)
                self.maybe_alert(ts, sigs, [s for s in fresh if s.ticker == ticker])
            if digest and self._digest:
                self._digest.sort(key=lambda x: x[0], reverse=True)
                head = f"<b>📋 Radar — resumo de sinais (últimas {hours:.0f}h)</b>\n"
                self.notifier.send(head + "\n\n".join(t for _, t in self._digest)
                                   + "\n\n<i>Só sinais — sem ordens reais.</i>")
        finally:
            self._digest = None
        return len({s.ticker for s in fresh})

    def score(self, ticker: str, now: datetime | None = None) -> tuple[TickerScore, list[Signal]]:
        now = now or datetime.now(timezone.utc)
        sigs = self.store.load_signals(since=now - timedelta(days=90), until=now, ticker=ticker)
        liquid = self.meta.get(ticker, {}).get("liquid")
        return score_ticker(ticker, sigs, self.scoring, now, liquid if liquid is not None else True), sigs

    def save_score(self, ts: TickerScore, now: datetime) -> None:
        self.store.upsert_df("scores", pl.DataFrame([{
            "ticker": ts.ticker, "computed_at": now, "score": ts.score, "direction": ts.direction.value,
            "n_strategies": ts.n_strategies, "components": json.dumps(ts.components)}]))

    # ------------------------------------------------------------------ alertas
    def alerts_sent_today(self) -> int:
        start = datetime.now(LISBON).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        return self.store.query("SELECT count(*) FROM alerts WHERE sent_at >= ? AND kind <> 'system'",
                                [start]).item()

    def recently_alerted(self, ticker: str, hours: int = 24) -> float | None:
        r = self.store.query("SELECT max(score) FROM alerts WHERE ticker = ? AND sent_at >= ?",
                             [ticker, datetime.now(timezone.utc) - timedelta(hours=hours)]).item()
        return r

    def maybe_alert(self, ts: TickerScore, sigs: list[Signal], new: list[Signal]) -> bool:
        threshold = float(self.s.get("scoring.alert_threshold", 70))
        hp = set(self.s.get("alerts.high_priority_events", []))
        hp_min = float(self.s.get("alerts.high_priority_min_strength", 75))
        high = any(s.event_type in hp and s.strength >= hp_min for s in new) or ts.priority_combo
        if ts.score < threshold and not high:
            return False
        meta = self.meta.get(ts.ticker)
        if not meta or not meta.get("liquid") or not meta.get("cap_bucket"):
            return False  # fora do universo negociável (fundos, OTC, ilíquidos, sem market cap)
        prev = self.recently_alerted(ts.ticker)
        if prev is not None and ts.score < prev + 10:
            return False
        if self.alerts_sent_today() >= int(self.s.get("alerts.max_per_day", 10)) and not ts.priority_combo:
            log.info("alert_suppressed_daily_cap", ticker=ts.ticker, score=ts.score)
            return False
        text = format_alert(ts, sigs, meta, last_close(self.store, ts.ticker),
                            header="ALERTA PRIORITÁRIO" if (high or ts.priority_combo) else "ALERTA")
        if getattr(self, "_digest", None) is not None:
            short = "\n".join(l for l in text.split("\n")[:5] if l) + "\n" + next(
                (l for l in text.split("\n") if l.startswith("• ")), "")
            self._digest.append((ts.score, short))
            self._log_alert(ts.ticker, "signal", ts.score, text, [s.signal_id for s in sigs], self.notifier.live)
            return True
        delivered = self.notifier.send(text)
        self._log_alert(ts.ticker, "signal", ts.score, text, [s.signal_id for s in sigs], delivered)
        return True

    def _log_alert(self, ticker, kind, score, text, ids, delivered) -> None:
        self.store.upsert_df("alerts", pl.DataFrame([{
            "alert_id": uuid.uuid4().hex[:16], "ticker": ticker, "sent_at": datetime.now(timezone.utc),
            "channel": "telegram" if self.notifier.live else "outbox", "kind": kind, "score": score,
            "text": text, "signal_ids": json.dumps(ids), "delivered": delivered}],
            schema_overrides={"score": pl.Float64}))

    def send_system(self, text: str) -> bool:
        ok = self.notifier.send(text)
        self._log_alert(None, "system", None, text, [], ok)
        return ok

    # ------------------------------------------------------------------ saúde
    def health_check(self) -> list[str]:
        problems = []
        stale_h = float(self.s.get("alerts.source_stale_hours", 36))
        now = datetime.now(timezone.utc)
        for r in self.store.query("SELECT * FROM source_health").iter_rows(named=True):
            if (r["consecutive_failures"] or 0) >= 3:
                problems.append(f"❌ {r['source']}: {r['consecutive_failures']} falhas seguidas — {r['last_error']}")
            elif r["last_nonempty"] and (now - r["last_nonempty"]).total_seconds() > stale_h * 3600:
                problems.append(f"⚠️ {r['source']}: sem dados há mais de {stale_h:.0f}h")
        if problems:
            self.send_system("<b>Saúde das fontes</b>\n" + "\n".join(problems))
        return problems

    def top(self, n: int = 10, days: int = 7) -> list[TickerScore]:
        now = datetime.now(timezone.utc)
        sigs = self.store.load_signals(since=now - timedelta(days=days + 90), until=now)
        by: dict[str, list[Signal]] = {}
        for s in sigs:
            by.setdefault(s.ticker, []).append(s)
        scores = [score_ticker(t, v, self.scoring, now, self.meta.get(t, {}).get("liquid", True)) for t, v in by.items()]
        return sorted(scores, key=lambda x: x.score, reverse=True)[:n]

    def refresh_prices_recent(self) -> int:
        from radar.core.prices import backfill_prices
        return backfill_prices(self.store, self.massive, date.today() - timedelta(days=10))
