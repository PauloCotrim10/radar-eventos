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
        self.sec = self._build_sec()
        self.bus = EventBus()
        self.bus.subscribe(self._on_signals)
        self.modules = self._build_modules()

    def _build_sec(self):
        if not self.s.get("sources.sec_edgar.enabled", True):
            return None
        from radar.sources.base import SourceError
        from radar.sources.sec_edgar import SecEdgarSource
        try:
            return SecEdgarSource(self.s.secrets.sec_user_agent, self.s.get("sources.sec_edgar.max_requests_per_second", 8),
                                  self.s.cache_dir)
        except SourceError as exc:
            log.warning("sec_disabled", reason=str(exc))
            return None

    def _build_modules(self) -> dict[str, StrategyModule]:
        cfg = self.s.get("strategies", {})
        mods: dict[str, StrategyModule] = {}
        if cfg.get("insiders", {}).get("enabled"):
            from radar.strategies.sec_realtime import sec_insider_rows
            extra = (lambda: sec_insider_rows(self.store)) if (self.sec and cfg["insiders"].get("sec_realtime", True)) else None
            mods["insiders"] = InsidersModule(self.quiver, cfg["insiders"], self.meta,
                                              price_lookup=lambda t, d: trailing_return(self.store, t, d, 60),
                                              extra_loader=extra)
        if cfg.get("prediction", {}).get("enabled"):
            from radar.core.prices import last_return
            from radar.sources.prediction import KalshiSource, PolymarketSource
            from radar.strategies.prediction import PredictionModule
            kalshi = KalshiSource(cache_dir=self.s.cache_dir) if self.s.get("sources.kalshi.enabled") else None
            poly = PolymarketSource(cache_dir=self.s.cache_dir) if self.s.get("sources.polymarket.enabled") else None
            mods["prediction"] = PredictionModule(cfg["prediction"], self.meta, kalshi=kalshi, polymarket=poly,
                                                  ret_lookup=lambda t: last_return(self.store, t))
        if cfg.get("watchlist", {}).get("enabled"):
            from radar.strategies.watchlist import NotesModule
            mods["watchlist"] = NotesModule(cfg["watchlist"], self.meta)
        if cfg.get("structural", {}).get("enabled") and self.sec is not None:
            from radar.strategies.structural import StructuralModule
            mods["structural"] = StructuralModule(self.sec, cfg["structural"], self.meta)
        if cfg.get("altdata", {}).get("enabled"):
            from radar.strategies.altdata import AltDataModule
            mods["altdata"] = AltDataModule(self.store, cfg["altdata"], self.meta, quiver=self.quiver)
        if cfg.get("social", {}).get("enabled"):
            from radar.strategies.social import SocialModule
            mods["social"] = SocialModule(self.store, cfg["social"], self.meta)
        if cfg.get("sec_8k", {}).get("enabled") and self.sec is not None:
            from radar.strategies.sec_realtime import EightKModule
            mods["sec_8k"] = EightKModule(self.sec, cfg["sec_8k"], self.meta)
        self.finnhub = None
        if self.s.secrets.finnhub_api_key and self.s.get("sources.finnhub.enabled", True):
            from radar.sources.finnhub import FinnhubSource
            self.finnhub = FinnhubSource(self.s.secrets.finnhub_api_key,
                                         self.s.get("sources.finnhub.max_requests_per_minute", 50), self.s.cache_dir)
        if cfg.get("contracts", {}).get("enabled"):
            from radar.strategies.contracts import dod_contract_rows
            extra = (lambda: dod_contract_rows(self.store)) if self.s.get("sources.dod_contracts.enabled") else None
            mods["contracts"] = ContractsModule(self.quiver, cfg["contracts"], self.meta, extra_loader=extra,
                                                revenue_lookup=self._revenue if self.finnhub else None)
        if cfg.get("earnings_pead", {}).get("enabled"):
            if self.finnhub is None:
                log.warning("earnings_disabled", reason="FINNHUB_API_KEY em falta no .env")
            else:
                from radar.strategies.earnings import EarningsModule, prices_window_loader
                mods["earnings_pead"] = EarningsModule(self.finnhub, cfg["earnings_pead"], self.meta,
                                                       prices_loader=prices_window_loader(self.store))
        if cfg.get("congress", {}).get("enabled"):
            mods["congress"] = CongressModule(self.quiver, cfg["congress"], self.meta)
        if cfg.get("money_flow", {}).get("enabled"):
            from radar.sources.finra import FinraSource
            from radar.strategies.money_flow import MoneyFlowModule, prices_loader_from_store
            mods["money_flow"] = MoneyFlowModule(
                self.s.get("money_flow", {}), self.meta, prices_loader=prices_loader_from_store(self.store),
                quiver=self.quiver, finra=FinraSource(self.s.cache_dir), sec=self.sec, massive=self.massive)
            from radar.strategies.fund_alpha import load_weights
            mods["money_flow"].fund_weights = load_weights(self.store)
            mods["money_flow"].store = self.store
        return mods

    def run_altdata(self) -> dict:
        """Módulo D: grava o ranking da App Store e as patentes do dia e corre a deteção."""
        mod = self.modules.get("altdata")
        if mod is None:
            return {}
        res = mod.collect()
        self.store.record_health("altdata:collect", ok=bool(res), rows=sum(res.values()) if res else 0,
                                 error=None if res else "nada recolhido")
        res["signals"] = self.run_module("altdata")
        return res

    # ------------------------------------------------------------------ resumos e dashboard (Dia 4)
    def report(self, kind: str, send: bool = True) -> str:
        """kind: pre (13:30 Lisboa), post (21:30 Lisboa) ou weekly (domingo)."""
        from radar import reports as rp
        try:
            if kind == "pre":
                text = rp.pre_open(self)
            elif kind == "post":
                now = datetime.now(timezone.utc)
                day = now.astimezone(ZoneInfo("America/New_York")).date()
                s = rp.signals_frame(self.store, now - timedelta(hours=48), now)
                al = self.store.query("SELECT DISTINCT ticker FROM alerts WHERE kind = 'signal' AND sent_at >= ?",
                                      [now - timedelta(hours=24)])
                tickers = sorted((set(s["ticker"].to_list()) if not s.is_empty() else set())
                                 | set(al["ticker"].drop_nulls().to_list()))
                text = rp.post_close(self, now, rp.intraday_closes(self, ["SPY"] + tickers, day))
            elif kind == "weekly":
                text = rp.weekly(self)
            else:
                raise ValueError(kind)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"report:{kind}", ok=False, error=str(exc))
            log.error("report_failed", kind=kind, error=str(exc)[:300])
            return ""
        self.store.record_health(f"report:{kind}", ok=True, rows=1)
        if send:
            self.send_system(text)
        return text

    def recalibrate_live(self) -> dict:
        """Domingo: ajusta os pesos com o desempenho ao vivo dos sinais (calibration_live.yaml) e recarrega o score."""
        from radar.backtest.calibrate import live_adjustments, write_live_yaml
        from radar.core.config import ROOT
        from radar.core.scoring import ScoringConfig
        from radar.reports import live_performance
        try:
            rows = live_adjustments(live_performance(self.store, days=180))
            write_live_yaml(rows, ROOT / (self.s.get("scoring.calibration_live_file") or "calibration_live.yaml"))
            self.scoring = ScoringConfig.from_settings(self.s.raw)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("report:recalibrate", ok=False, error=str(exc))
            log.error("recalibrate_failed", error=str(exc)[:300])
            return {}
        changed = {r["key"]: r["adjust"] for r in rows if r["adjust"] != 1.0}
        log.info("recalibrate_live", strategies=len(rows), adjusted=changed)
        return changed

    def gonogo(self, final: bool = False) -> list[dict]:
        """Avaliação go / no-go (critérios da especificação); semanal e final ao dia ~34."""
        from radar import gonogo as gg
        try:
            rows = gg.run(self, final=final)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("report:gonogo", ok=False, error=str(exc))
            log.error("gonogo_failed", error=str(exc)[:300])
            return []
        self.send_system(gg.telegram_text(rows, datetime.now(timezone.utc), final))
        return rows

    def export_dashboard(self) -> dict:
        from radar.reports import export_dashboard
        try:
            return export_dashboard(self)
        except Exception as exc:  # noqa: BLE001
            log.error("dashboard_export_failed", error=str(exc)[:300])
            return {}

    # ------------------------------------------------------------------ shadow (política técnica + eventos, SEM ordens)
    def shadow_run(self) -> dict:
        """Modo shadow da política oficial com filtro de estado: repete a carteira desde o início e grava as
        intenções de ordem para a próxima abertura. Nada é enviado à corretora (radar/trading/shadow.py)."""
        c = self.s.get("technical.shadow", {}) or {}
        if not c.get("enabled"):
            return {}
        from datetime import date as _date

        from radar.trading import shadow
        try:
            res = shadow.run(self.store, self.s.data_dir, _date.fromisoformat(str(c.get("start", "2026-11-30"))),
                             contact=self.s.secrets.wikimedia_contact)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("shadow:run", ok=False, error=str(exc))
            log.error("shadow_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("shadow:run", ok=True, rows=len(res.get("intents") or []))
        if c.get("telegram", True) and res.get("status") == "ok":
            self.send_system(shadow.telegram_text(res))
        return res

    # ------------------------------------------------------------------ RSI semanal < 20 (pedido do utilizador)
    def rsi_weekly_scan(self) -> dict:
        """Semanal: ações líquidas com RSI(14) semanal < 24 ficam ARMADAS 8 semanas (entrada pela MM11 de 4h,
        reforço pela MM20 de 8h — radar/trading/rsi_long.py). Alerta no Telegram."""
        from datetime import date as _date, timedelta as _td

        from radar.technical import rsi_weekly as rw
        from radar.trading import rsi_long
        try:
            since = _date.today() - _td(days=3 * 365)
            cs = self.store.query("SELECT ticker, name FROM tickers WHERE type IN ('CS', 'ADRC')")
            cs = cs.filter(~pl.col("ticker").is_in(sorted(self.assets_247())))   # símbolos 24/7 têm scan próprio
            names = dict(zip(cs["ticker"], cs["name"]))
            d = self.store.query("SELECT ticker, date, open, high, low, close, volume FROM prices_daily WHERE date >= ? "
                                 "AND ticker IN (SELECT unnest(?))", [since, sorted(set(cs["ticker"]) | {"SPY"})])
            days = sorted(d.filter(pl.col("ticker") == "SPY")["date"].to_list())
            c = rw.scan(d, days, set(cs["ticker"]), threshold=rsi_long.ARM_RSI)
            c = c.join(rw.corporate_action_flag(d), on="ticker", how="left").with_columns(pl.col("suspect").fill_null(False))
            week_end = c["week_end"].max() if not c.is_empty() else None
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("rsi_weekly:scan", ok=False, error=str(exc))
            log.error("rsi_weekly_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("rsi_weekly:scan", ok=True, rows=c.height)
        txt = rw.telegram_text(c, names, week_end or "última semana", threshold=rsi_long.ARM_RSI)
        armed = []
        if self.rsi_long_cfg().get("enabled") and not c.is_empty():
            from radar.trading.etoro_util import tradable
            ok = {t for t, w in tradable(self._rsi_client(), c["ticker"].to_list()).items() if "long" in w}
            gone = sorted(set(c["ticker"]) - ok)
            c = c.filter(pl.col("ticker").is_in(list(ok)))
            if gone:
                txt += f"\nFora da eToro (não negociáveis, passa ao próximo): {', '.join(gone)}."
            armed = rsi_long.arm(self.store, c, set(c.filter(pl.col("suspect"))["ticker"])) if not c.is_empty() else []
            if armed:
                txt += f"\n➡️ {len(armed)} armadas na conta eToro DEMO (entrada automática pela MM11 de 4h)."
        self.send_system(txt)
        try:   # diagnóstico: as ações líquidas com RSI semanal < 35 e o motivo de estarem (ou não) armadas
            from radar.trading import diag
            from radar.trading.etoro_util import tradable
            near = rw.scan(d, days, set(cs["ticker"]), threshold=35).join(
                rw.corporate_action_flag(d), on="ticker", how="left").with_columns(pl.col("suspect").fill_null(False))
            ok_near = {t for t, w in tradable(self._rsi_client(), near["ticker"].to_list()).items() if "long" in w}
            armed_t = {a["ticker"] for a in armed} | set(rsi_long.armed_now(self.store, _date.today())["ticker"].to_list()
                                                         if not rsi_long.armed_now(self.store, _date.today()).is_empty() else [])
            near = near.with_columns(armed=pl.col("ticker").is_in(list(armed_t)), tradable=pl.col("ticker").is_in(list(ok_near)),
                                     nome=pl.col("ticker").replace_strict(names, default=""))
            near = near.with_columns(reason=diag.first_fail([
                (pl.col("rsi_w") < rsi_long.ARM_RSI, f"RSI semanal ≥ {rsi_long.ARM_RSI:g}"),
                (~pl.col("suspect"), "possível cisão (RSI falseado)"),
                (pl.col("tradable"), "não existe / sem long na eToro"),
                (pl.col("armed"), "não armada"),
            ], "armada — à espera do cruzamento da MM11 de 4h"))
            diag.save_rank(self.store, "rsi_semanal", near.sort("rsi_w"), ["nome", "rsi_w", "close", "adv20", "week_end"])
        except Exception as exc:  # noqa: BLE001
            log.warning("rsi_debug_failed", error=str(exc)[:200])
        return {"candidates": c.select("ticker", "rsi_w", "close", "suspect").to_dicts(), "armed": armed}

    def rsi_long_cfg(self) -> dict:
        return self.s.get("rsi_weekly_long", {}) or {}

    def assets_247(self) -> set[str]:
        """Símbolos eToro 24/7 (cripto, metais, energia, índices) — decisão do utilizador 2026-11-30."""
        return {str(x).upper() for x in (self.rsi_long_cfg().get("assets_247") or [])}

    def rsi247_scan(self, notify: bool = True) -> dict:
        """Semanal (domingo, depois de a semana da eToro fechar às 22:00 UTC): RSI(14) semanal dos ativos 24/7 com as
        velas da eToro; < 24 → armados 8 semanas (mesmas regras de entrada/reforço/stop das ações)."""
        if not self.rsi_long_cfg().get("enabled") or not self.assets_247():
            return {}
        from radar.trading import rsi_long
        try:
            last, armed = rsi_long.scan_247(self.store, self._rsi_client(), sorted(self.assets_247()))
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("rsi_weekly:scan_247", ok=False, error=str(exc))
            log.error("rsi247_scan_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("rsi_weekly:scan_247", ok=True, rows=last.height)
        try:
            from radar.trading import diag
            at = {a["ticker"] for a in armed}
            dbg = last.with_columns(armed=pl.col("ticker").is_in(list(at)) | (pl.col("rsi_w") < rsi_long.ARM_RSI))
            dbg = dbg.with_columns(reason=pl.when(pl.col("rsi_w") < rsi_long.ARM_RSI).then(pl.lit("armado (RSI < 24)"))
                                   .otherwise(pl.format("RSI semanal {} ≥ 24 — regra de queda não se aplica; ver tendência 24/7",
                                                        pl.col("rsi_w").round(1))))
            diag.save_rank(self.store, "rsi_247", dbg.sort("rsi_w"), ["rsi_w", "close", "week_end"])
        except Exception as exc:  # noqa: BLE001
            log.warning("rsi247_debug_failed", error=str(exc)[:200])
        if notify and not last.is_empty():
            low = last.head(5)
            txt = (f"🌐 <b>RSI semanal — ativos 24/7</b> (cripto, metais, energia, índices; DEMO / VIRTUAL, não é "
                   f"aconselhamento)\nMais baixos: " + ", ".join(f"{r['ticker']} {r['rsi_w']:.1f}" for r in low.iter_rows(named=True)))
            txt += (f"\n➡️ {len(armed)} armado(s) &lt; {rsi_long.ARM_RSI:g}: " + ", ".join(a["ticker"] for a in armed)
                    if armed else f"\nNenhum abaixo de {rsi_long.ARM_RSI:g}.")
            self.send_system(txt)
        return {"weekly": last.to_dicts(), "armed": armed}

    def _rsi_client(self):
        """Cliente eToro DEMO persistente (guarda os IDs dos instrumentos entre verificações)."""
        if getattr(self, "_etoro_demo", None) is None:
            from radar.sources.etoro import EtoroDemo
            self._etoro_demo = EtoroDemo(self.s.secrets.etoro_api_key, self.s.secrets.etoro_user_key)
        return self._etoro_demo

    def rsi_long_step(self, step: str, only: str | None = None) -> None:
        """Verificação (entradas MM11 4h / reforços MM20 8h) ou reconciliação na conta eToro DEMO.
        only: "stock" (ações, horário alargado 4:00–20:00 NY) | "247" (cripto/metais/índices, velas eToro) | None."""
        if not self.rsi_long_cfg().get("enabled"):
            return
        if step == "check" and not self._entries_ok("rsi_long"):
            return
        from radar.trading import rsi_long
        try:
            c = self._rsi_client()
            if step == "check":
                from datetime import date as _date, timedelta as _td

                from radar.sources.massive import MassiveSource
                m = MassiveSource(self.s.secrets.massive_api_key)
                today = _date.today()
                rsi_long.check(self.store, c, lambda t: rsi_long.fetch_hourly(m, t, today - _td(days=45), today),
                               notify=self.send_system, assets_247=self.assets_247(),
                               bars247_fn=lambda t: rsi_long.bars_247(c, t), only=only,
                               market=self.market_regime(m, "rsi_long"))
            elif step == "reconcile":
                rsi_long.reconcile(self.store, c, notify=self.send_system)
                rsi_long.breakeven(self.store, c, notify=self.send_system)
            self.store.record_health(f"rsi_long:{step}" + (f":{only}" if only else ""), ok=True)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"rsi_long:{step}" + (f":{only}" if only else ""), ok=False, error=str(exc))
            log.error("rsi_long_failed", step=step, error=str(exc)[:300])

    # ------------------------------------------------------------------ regime do mercado (SPY) — 2026-12-02
    def market_regime(self, m=None, strategy: str | None = None):
        """Regime do SPY agora (tendência diária + variação do dia) para filtrar as entradas em ações; None = desligado.
        Fechos diários da base (sessões anteriores a hoje em NY) + preço atual da Massive (snapshot; fallback: 1 h)."""
        cfg = self.s.get("market_regime", {}) or {}
        if not cfg.get("enabled", True):
            return None
        if strategy and not (cfg.get("strategies") or {}).get(strategy, True):
            return None                                   # estratégia isenta (config market_regime.strategies)
        from datetime import datetime as _dt, timedelta as _td
        from zoneinfo import ZoneInfo

        from radar.trading import market_regime as mr
        today = _dt.now(ZoneInfo("America/New_York")).date()
        closes = self.store.query("SELECT close FROM prices_daily WHERE ticker = 'SPY' AND date < ? AND date >= ? "
                                  "ORDER BY date", [today, today - _td(days=130)])["close"].to_list()
        price = None
        try:
            if m is None:
                from radar.sources.massive import MassiveSource
                m = MassiveSource(self.s.secrets.massive_api_key)
            js = (m.get_json("/v2/snapshot/locale/us/markets/stocks/tickers/SPY", {}, ttl=0) or {}).get("ticker") or {}
            price = ((js.get("lastTrade") or {}).get("p") or (js.get("min") or {}).get("c")
                     or (js.get("day") or {}).get("c") or None)
            prev = (js.get("prevDay") or {}).get("c")
            if prev and (not closes or abs(closes[-1] / prev - 1) > 0.0005):
                closes = closes + [float(prev)]          # a base ainda não tem o fecho de ontem
        except Exception as exc:  # noqa: BLE001
            log.info("market_snapshot_unavailable", error=str(exc)[:150])
        if not price:
            try:
                from radar.trading.rsi_long import fetch_hourly
                h = fetch_hourly(m, "SPY", today - _td(days=3), today)
                price = float(h["close"][-1]) if h is not None and not h.is_empty() else None
            except Exception:  # noqa: BLE001
                price = None
        reg = mr.evaluate(closes, price, cfg)
        from radar.paper.brokers import nyse_open
        if not nyse_open(_dt.now(ZoneInfo("UTC"))):
            reg.closed = True                            # sem sessão nos EUA → bypass da regra (decisão do utilizador)
        log.info("market_regime", trend=reg.trend, day=reg.day, price=price)
        return reg

    # ------------------------------------------------------------------ seguimento de tendência (4h, risco 1%, DEMO)
    def tf_cfg(self) -> dict:
        return self.s.get("trend_follow", {}) or {}

    def _apply_risk_cfg(self) -> dict:
        """Risco, reserva de caixa e limite por grupo vindos do config (2026-12-02); devolve o mapa ticker → setor."""
        from radar.trading import exposure, trend_follow as tf
        cfg = self.tf_cfg()
        tf.RISK_PCT = float(cfg.get("risk_pct", 0.005))
        tf.CASH_RESERVE = float(cfg.get("cash_reserve", 0.30))
        exposure.MAX_PER_GROUP = int((self.s.get("exposure", {}) or {}).get("max_per_group", 3))
        try:
            sec = self.store.query("SELECT ticker, sector FROM tickers WHERE sector IS NOT NULL")
            return dict(zip(sec["ticker"], sec["sector"]))
        except Exception:  # noqa: BLE001
            return {}

    def tf_arm(self) -> dict:
        """Depois do fecho: as 40 ações líquidas em maior impulso (sem tendência em BAIXA) ficam em vigilância."""
        if not self.tf_cfg().get("enabled") or not self.tf_cfg().get("stocks", True):
            return {}                         # 2026-12-03: Tendência em AÇÕES pausada (perdeu no backtest)
        from datetime import date as _date, timedelta as _td

        from radar.trading import trend_follow as tf
        from radar.trading.etoro_util import tradable
        from radar.trading.rsi_long import next_session
        try:
            cs = self.store.query("SELECT ticker, name FROM tickers WHERE type IN ('CS', 'ADRC')")
            tf.REQUIRE_STOCK_TREND = bool(self.tf_cfg().get("require_stock_trend", True))
            d = self.store.query("SELECT ticker, date, open, high, low, close, volume FROM prices_daily WHERE date >= ? "
                                 "AND ticker IN (SELECT unnest(?))", [_date.today() - _td(days=110), sorted(cs["ticker"])])
            try:
                trends = self.store.query("SELECT ticker, trend FROM trend_state")
            except Exception:  # noqa: BLE001
                trends = None
            capt = self.store.query("SELECT ticker, market_cap FROM tickers WHERE market_cap IS NOT NULL")
            cand = tf.candidates(d, trends, caps=dict(zip(capt["ticker"], capt["market_cap"])))
            if not cand.is_empty():
                ok = {t for t, w in tradable(self._rsi_client(), cand["ticker"].to_list()).items() if "long" in w}
                cand = cand.filter(pl.col("ticker").is_in(list(ok)))
            session = next_session(d["date"].max())
            tf.arm(self.store, cand, session)
            from radar.trading import diag
            dbg = tf.debug_rank(d, set(cand["ticker"]), trends, caps=dict(zip(capt["ticker"], capt["market_cap"])))
            diag.save_rank(self.store, "tendencia", dbg, ["close", "run10", "rvol", "adv20", "cap", "sessions", "trend"])
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("tf:arm", ok=False, error=str(exc))
            log.error("tf_arm_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("tf:arm", ok=True, rows=cand.height)
        if not cand.is_empty():
            names = dict(zip(cs["ticker"], cs["name"]))
            lines = [f"🚀 <b>Seguimento de tendência</b> — {cand.height} em vigilância para {session} (eToro DEMO; entra quando "
                     "a barra de 4h fecha acima da MM11 a subir; risco 1%, 2x, stop móvel 10%)"]
            for r in cand.head(15).iter_rows(named=True):
                lines.append(f"• {r['ticker']} {names.get(r['ticker'], '')[:26]} — {r['run10']:+.0%} desde o mínimo de "
                             f"10 sessões, volume {r['rvol'] or 0:.1f}× [{r['trend'] or '?'}]")
            self.send_system("\n".join(lines))
        return {"armed": cand.height}

    def tf_step(self, step: str) -> None:
        if not self.tf_cfg().get("enabled"):
            return
        from radar.trading import trend_follow as tf
        if step == "check" and not self.tf_cfg().get("stocks", True):
            return                            # 2026-12-03: entradas em ações pausadas; 24/7 e reconciliação continuam
        if step in ("check", "check_247") and not self._entries_ok("tendencia"):
            return
        try:
            c = self._rsi_client()
            if step == "check":
                from datetime import date as _date, timedelta as _td

                from radar.sources.massive import MassiveSource
                from radar.trading.rsi_long import fetch_hourly
                m = MassiveSource(self.s.secrets.massive_api_key)
                today = _date.today()

                def gainers():
                    js = m.get_json("/v2/snapshot/locale/us/markets/stocks/gainers", {}, ttl=0) or {}
                    return [x["ticker"] for x in js.get("tickers") or []
                            if (x.get("todaysChangePerc") or 0) >= tf.GAINER_MIN
                            and ((x.get("day") or {}).get("c") or (x.get("lastTrade") or {}).get("p") or 0) >= tf.MIN_PRICE]
                sectors = self._apply_risk_cfg()
                tf.check(self.store, c, lambda t: fetch_hourly(m, t, today - _td(days=20), today), gainers_fn=gainers,
                         notify=self.send_system, market=self.market_regime(m, "trend_follow"), sectors=sectors)
            elif step == "check_247":
                from radar.trading.rsi_long import bars_247
                from radar.trading.conviction import _closes
                sectors = self._apply_risk_cfg()
                tf.check_247(self.store, c, sorted(self.assets_247()), lambda t: bars_247(c, t), notify=self.send_system,
                             sectors=sectors,
                             daily_fn=lambda t: _closes(c, c.instrument_id(t), "OneDay", 80),
                             market=self.market_regime(strategy="trend_follow"))
            else:
                tf.reconcile(self.store, c, notify=self.send_system)
            self.store.record_health(f"tf:{step}", ok=True)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"tf:{step}", ok=False, error=str(exc))
            log.error("tf_failed", step=step, error=str(exc)[:300])

    # ------------------------------------------------------------------ disjuntores e kill switch (2026-12-03)
    def risk_cfg(self) -> dict:
        return self.s.get("risk_guard", {}) or {}

    def _entries_ok(self, strategy: str) -> bool:
        """False → a estratégia não abre posições novas (disjuntor de drawdown/perda ou kill switch)."""
        if not self.risk_cfg().get("enabled", True):
            return True
        from radar.trading import diag, risk_guard
        ok, why = risk_guard.entries_allowed(self.store, self.s.data_dir)
        if not ok:
            diag.log_check(self.store, strategy, "RISCO", "entradas paradas", why)
        return ok

    def _trading_error(self, job: str, exc: Exception) -> None:
        """Aviso no Telegram quando um passo de trading falha (no máximo um por job a cada 6 h)."""
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        last = getattr(self, "_err_sent", {})
        now = _dt.now(_tz.utc)
        if now - last.get(job, now - _td(hours=7)) < _td(hours=6):
            return
        last[job] = now
        self._err_sent = last
        try:
            self.send_system(f"⚠️ <b>Radar</b>: <code>{job}</code> falhou — {type(exc).__name__}: {str(exc)[:200]}")
        except Exception:  # noqa: BLE001
            pass

    def demo_report(self, send: bool = True) -> str:
        """Relatório semanal demo vs backtest da fase 0b, com o portão de 4–8 semanas e 30 trades."""
        from datetime import date as _date

        from radar.trading import demo_report as dr
        try:
            start = _date.fromisoformat(str(self.risk_cfg().get("start", "2026-12-03")))
            txt = dr.run(self.store, self.s.data_dir, start, notify=self.send_system if send else None)
            self.store.record_health("demo:report", ok=True)
            return txt
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("demo:report", ok=False, error=str(exc))
            log.error("demo_report_failed", error=str(exc)[:300])
            self._trading_error("demo:report", exc)
            return f"erro: {exc}"

    def risk_step(self) -> None:
        if not self.risk_cfg().get("enabled", True):
            return
        from radar.trading import risk_guard
        try:
            from datetime import date as _date, datetime as _dt, timezone as _tz

            from radar.trading import gold as gd
            start = _dt.combine(_date.fromisoformat(str(self.risk_cfg().get("start", risk_guard.DEFAULTS["start"]))),
                                _dt.min.time(), _tz.utc)
            gold_ids: set[str] = set()

            def gold_pnl(positions):     # 2026-12-07: "Ouro fora dos disjuntores"
                total, ids = gd.excluded_pnl(self.store, positions, start)
                gold_ids.update(ids)
                return total

            st = risk_guard.step(self.store, self._rsi_client(), self.s.data_dir, self.risk_cfg(), notify=self.send_system,
                                 excluded_pnl=gold_pnl if self.gold_cfg().get("enabled") else None,
                                 exclude_ids=gold_ids)
            self.store.record_health("risk:step", ok=True)
            log.info("risk_guard", allow=st.allow, why=st.why)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("risk:step", ok=False, error=str(exc))
            log.error("risk_failed", error=str(exc)[:300])
            self._trading_error("risk:step", exc)

    # ------------------------------------------------------------------ bússola SPY (fase 0b, aprovada 2026-12-03)
    def _spy_closes_before_today(self, days: int) -> list[float]:
        """Fechos diários do SPY até à sessão ANTERIOR (a bússola é lida no fecho de ontem, como no backtest)."""
        from datetime import datetime as _dt, timedelta as _td
        from zoneinfo import ZoneInfo
        today = _dt.now(ZoneInfo("America/New_York")).date()
        d = self.store.query("SELECT date, close FROM prices_daily WHERE ticker = 'SPY' AND date < ? AND date >= ? "
                             "ORDER BY date", [today, today - _td(days=days)])
        closes = d["close"].to_list()
        try:                                  # a base ainda sem o fecho de ontem → fecho anterior da Massive
            from radar.sources.massive import MassiveSource
            js = (MassiveSource(self.s.secrets.massive_api_key).get_json(
                "/v2/snapshot/locale/us/markets/stocks/tickers/SPY", {}, ttl=0) or {}).get("ticker") or {}
            prev = (js.get("prevDay") or {}).get("c")     # as tarefas da bússola só correm durante a sessão
            if prev and (not closes or abs(closes[-1] / float(prev) - 1) > 0.0005):
                closes = closes + [float(prev)]
        except Exception as exc:  # noqa: BLE001
            log.info("compass_snapshot_unavailable", error=str(exc)[:150])
        return closes

    def div_cfg(self) -> dict:
        return self.s.get("divergence_rsi", {}) or {}

    def div_step(self, step: str) -> None:
        """Divergência de RSI 1h, só long, só com o SPY em ALTA (R1: > MM20 a subir e > MM50)."""
        if not self.div_cfg().get("enabled"):
            return
        if step == "check" and not self._entries_ok("divergencia"):
            return
        from radar.trading import divergence as dv
        try:
            cfg = self.div_cfg()
            dv.RISK_PCT = float(cfg.get("risk_pct", dv.RISK_PCT))
            dv.MAX_GROSS = float(cfg.get("max_gross", dv.MAX_GROSS))
            c = self._rsi_client()
            if step == "check":
                from datetime import date as _date, timedelta as _td

                from radar.sources.massive import MassiveSource
                from radar.trading import market_regime as mr
                from radar.trading.rsi_long import fetch_hourly
                m = MassiveSource(self.s.secrets.massive_api_key)
                today = _date.today()
                trend = mr.daily_trend(self._spy_closes_before_today(130))[0]
                dv.check(self.store, c, lambda t: fetch_hourly(m, t, today - _td(days=60), today), trend,
                         notify=self.send_system, universe=[str(x).upper() for x in cfg.get("universe") or dv.UNIVERSE])
            else:
                dv.manage(self.store, c, notify=self.send_system)
            self.store.record_health(f"div:{step}", ok=True)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"div:{step}", ok=False, error=str(exc))
            log.error("div_failed", step=step, error=str(exc)[:300])
            self._trading_error(f"div:{step}", exc)

    def mom_cfg(self) -> dict:
        return self.s.get("momentum_stocks", {}) or {}

    def mom_step(self, step: str) -> None:
        """Momentum de ações top 20, abre só com o SPY em ALTA (R2: > MM200 e MM50 > MM200); BAIXA fecha tudo."""
        if not self.mom_cfg().get("enabled"):
            return
        from radar.trading import momentum as mo
        try:
            cfg = self.mom_cfg()
            mo.CAPITAL_PCT = float(cfg.get("capital_pct", mo.CAPITAL_PCT))
            mo.TOP_N = int(cfg.get("top_n", mo.TOP_N))
            c = self._rsi_client()
            if step == "rebalance":
                from datetime import datetime as _dt
                from zoneinfo import ZoneInfo
                regime = mo.trend_r2(self._spy_closes_before_today(320))
                if regime == "ALTA" and not self._entries_ok("momentum"):
                    regime = "LATERAL"            # disjuntor: mantém o que tem, não abre nem rebalanceia
                today = _dt.now(ZoneInfo("America/New_York")).date()
                mo.step(self.store, c, regime, lambda: mo.rank(mo.load_stats(self.store, today)), notify=self.send_system)
            else:
                mo.reconcile(self.store, c, notify=self.send_system)
            self.store.record_health(f"mom:{step}", ok=True)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"mom:{step}", ok=False, error=str(exc))
            log.error("mom_failed", step=step, error=str(exc)[:300])
            self._trading_error(f"mom:{step}", exc)

    def gold_cfg(self) -> dict:
        return self.s.get("gold_zones", {}) or {}

    def gold_step(self, step: str) -> dict | None:
        """Ouro: zonas de suporte + RSI 1h + ciclo + ADR, só long em ALTA (pedido 2026-12-07). check / manage / refresh."""
        if not self.gold_cfg().get("enabled"):
            return None
        if step == "check":       # fora dos disjuntores (2026-12-07) — só o kill switch o pára
            from radar.trading import diag, risk_guard
            kill = risk_guard.kill_status(self.s.data_dir)
            if kill:
                diag.log_check(self.store, "ouro", "RISCO", "entradas paradas", f"KILL SWITCH ligado ({kill})")
                return None
        from datetime import date as _date, timedelta as _td

        from radar.sources.massive import MassiveSource
        from radar.trading import gold as gd
        from radar.trading.rsi_long import fetch_hourly
        try:
            gd.EXPO_MULT = float(self.gold_cfg().get("exposure_x", gd.EXPO_MULT))
            c = self._rsi_client()
            today = _date.today()
            m = MassiveSource(self.s.secrets.massive_api_key)
            hourly = lambda t: fetch_hourly(m, t, today - _td(days=gd.HISTORY_DAYS), today)  # noqa: E731
            if step == "check":
                res = gd.check(self.store, c, hourly, notify=self.send_system)
            elif step == "manage":
                res = gd.manage(self.store, c, notify=self.send_system)
            else:
                res = gd.refresh(self.store, hourly, c)
            self.store.record_health(f"gold:{step}", ok=True)
            return res
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"gold:{step}", ok=False, error=str(exc))
            log.error("gold_failed", step=step, error=str(exc)[:300])
            if step != "refresh":
                self._trading_error(f"gold:{step}", exc)
            return None

    def intra_cfg(self) -> dict:
        return self.s.get("intraday_etfs", {}) or {}

    def intra_step(self, step: str) -> dict | int | None:
        """Carteira intradiária de ETFs (9 regras, pedido 2026-12-07 "Paper-trade portfolio"). step | refresh."""
        if not self.intra_cfg().get("enabled"):
            return None
        from datetime import date as _date, timedelta as _td

        from radar.sources.massive import MassiveSource
        from radar.trading import intraday as it
        try:
            it.EXPO_X = float(self.intra_cfg().get("exposure_x", it.EXPO_X))
            c = self._rsi_client()
            m = MassiveSource(self.s.secrets.massive_api_key)

            def hist(t, a, b):
                rows, url = [], f"/v2/aggs/ticker/{t}/range/5/minute/{a}/{b}"
                params: dict | None = {"limit": 50000, "adjusted": "true", "sort": "asc"}
                while url:
                    js = m.get_json(url, params, ttl=3600 * 12) or {}
                    rows += js.get("results") or []
                    url, params = js.get("next_url"), None
                import polars as _pl
                if not rows:
                    return _pl.DataFrame()
                return _pl.DataFrame(rows).select(
                    ts=_pl.from_epoch(_pl.col("t"), time_unit="ms").dt.replace_time_zone("UTC"),
                    open=_pl.col("o").cast(_pl.Float64), high=_pl.col("h").cast(_pl.Float64),
                    low=_pl.col("l").cast(_pl.Float64), close=_pl.col("c").cast(_pl.Float64),
                    volume=_pl.col("v").cast(_pl.Float64))

            def closes(t, session: _date):
                df = self.store.query("SELECT close FROM (SELECT date, close FROM prices_daily WHERE ticker = ? "
                                      "AND date < ? ORDER BY date DESC LIMIT 60) ORDER BY date", [t, session])
                return df["close"].to_list() if df.height else []

            if step == "step":
                res = it.step(self.store, c, hist, closes, entries_ok=self._entries_ok(it.STRATEGY),
                              notify=self.send_system)
            else:
                res = it.refresh(self.store, c, hist, closes)
            self.store.record_health(f"intra:{step}", ok=True)
            return res
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"intra:{step}", ok=False, error=str(exc))
            log.error("intra_failed", step=step, error=str(exc)[:300])
            if step != "refresh":
                self._trading_error(f"intra:{step}", exc)
            return None

    def smc_cfg(self) -> dict:
        return self.s.get("smc_bennett", {}) or {}

    def smc_step(self) -> dict | None:
        """SMC do Justin Bennett (pedido 2026-12-16): analisa, entra/sai e atualiza o separador 🧱 SMC."""
        if not self.smc_cfg().get("enabled"):
            return None
        from radar.trading import smc
        try:
            smc.RISK_PCT = float(self.smc_cfg().get("risk_pct", smc.RISK_PCT))
            smc.MAX_EXPO_X = float(self.smc_cfg().get("max_expo_x", smc.MAX_EXPO_X))
            res = smc.step(self.store, self._rsi_client(), entries_ok=self._entries_ok(smc.STRATEGY),
                           notify=self.send_system)
            self.store.record_health("smc:step", ok=True)
            return res
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("smc:step", ok=False, error=str(exc))
            log.error("smc_failed", error=str(exc)[:300])
            self._trading_error("smc:step", exc)
            return None

    def pipeline_step(self) -> dict:
        """Tickers na calha da fase 0b (Divergência RSI 1h + Momentum ações) com convicção 0–100 → dashboard."""
        from datetime import date as _date, timedelta as _td

        from radar.sources.massive import MassiveSource
        from radar.trading import divergence as dv
        from radar.trading import pipeline as pp
        from radar.trading.rsi_long import fetch_hourly
        try:
            m = MassiveSource(self.s.secrets.massive_api_key)
            today = _date.today()
            res = pp.refresh(self.store, lambda t: fetch_hourly(m, t, today - _td(days=60), today),
                             self._spy_closes_before_today(320), today,
                             universe=[str(x).upper() for x in self.div_cfg().get("universe") or dv.UNIVERSE])
            self.store.record_health("pipeline:refresh", ok=True, rows=res["div"] + res["mom"])
            return res
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("pipeline:refresh", ok=False, error=str(exc))
            log.error("pipeline_failed", error=str(exc)[:300])
            return {}

    # ------------------------------------------------------------------ revisão diária das posições abertas (DEMO)
    def positions_cfg(self) -> dict:
        return self.s.get("positions_review", {}) or {}

    def positions_breakeven(self) -> list[str]:
        """Regra permanente (2026-12-02): qualquer posição +5% a favor → stop para break-even."""
        if not self.positions_cfg().get("enabled"):
            return []
        from radar.trading import conviction as cv
        try:
            cfg = self.positions_cfg()
            cv.EXEMPT = set(cfg.get("exempt", sorted(cv.EXEMPT)) or [])
            trail = {"enabled": bool(cfg.get("profit_trail", True)), "lock": cfg.get("trail_lock", 0.5),
                     "trail_min": cfg.get("trail_min", 0.015), "trail_max": cfg.get("trail_max", 0.03)}
            moved = cv.profit_lock_all(self.store, self._rsi_client(), at=float(cfg.get("lock_at_pnl", 0.10)),
                                       lock=float(cfg.get("lock_share", 0.5)), notify=self.send_system)  # 2026-12-10
            moved += cv.breakeven_all(self.store, self._rsi_client(), trigger=float(cfg.get("breakeven_at", 0.04)),
                                      notify=self.send_system, trail=trail)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("positions:breakeven", ok=False, error=str(exc))
            log.error("positions_breakeven_failed", error=str(exc)[:300])
            return []
        self.store.record_health("positions:breakeven", ok=True, rows=len(moved))
        return moved

    def positions_review(self, count_day: bool = True) -> dict:
        """Convicção 0–100 de cada posição aberta; fecha as de convicção baixa persistente (decisão 2026-12-02).
        count_day=False: só atualiza o separador (não conta dias nem fecha)."""
        cfg = self.positions_cfg()
        if not cfg.get("enabled"):
            return {}
        from radar.trading import conviction as cv
        try:
            cv.EXEMPT = set(cfg.get("exempt", sorted(cv.EXEMPT)) or [])
            df = cv.review(self.store, self._rsi_client(), notify=self.send_system,
                           close_below=int(cfg.get("close_below", 30)), confirm_days=int(cfg.get("confirm_days", 2)),
                           min_age_days=int(cfg.get("min_age_days", 3)), auto_close=bool(cfg.get("auto_close", False)),
                           count_day=count_day, tighten=bool(cfg.get("tighten", True)),
                           tight_min=float(cfg.get("tight_min", 0.02)), tight_max=float(cfg.get("tight_max", 0.05)))
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("positions:review", ok=False, error=str(exc))
            log.error("positions_review_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("positions:review", ok=True, rows=df.height)
        if count_day and not df.is_empty():
            # resumo diário do separador "Posições abertas" (pedido do utilizador 2026-12-02): TODAS as posições,
            # com convicção e direção, da maior para a menor convicção
            d = df.sort("conviction", descending=True)
            lo = int(cfg.get("close_below", 30))
            lines = [f"📌 <b>Posições abertas eToro DEMO</b> — {d.height} · convicção média {d['conviction'].mean():.0f}/100 · "
                     f"resultado aberto ${d['pnl'].sum():+,.0f}"]
            for r in d.iter_rows(named=True):
                icon = "🟢" if r["conviction"] >= 60 else "🟡" if r["conviction"] >= lo else "🔴"
                way = "LONG" if r["direction"] == "long" else "SHORT"
                extra = " · stop apertado" if r.get("tight_pct") else ""
                lines.append(f"{icon} {r['ticker']} {way} — {r['conviction']}/100 · ${r['pnl']:+,.0f} · {r['strategy']}{extra}")
            lines.append(f"🔴 &lt; {lo}: stop móvel apertado para 2–5% do preço (2.ª oportunidade).")
            self.send_system("\n".join(lines))
        return {"positions": df.height}

    # ------------------------------------------------------------------ consolidação + ORB (trailing 10%, DEMO)
    def consol_cfg(self) -> dict:
        return self.s.get("consol_orb", {}) or {}

    def consol_arm(self) -> dict:
        """Depois do fecho: ações líquidas em consolidação média e curta ficam armadas para a sessão seguinte."""
        if not self.consol_cfg().get("enabled"):
            return {}
        from datetime import date as _date, timedelta as _td

        from radar.trading import consol_orb as co
        from radar.trading.rsi_long import next_session
        try:
            cs = self.store.query("SELECT ticker, name FROM tickers WHERE type IN ('CS', 'ADRC')")
            d = self.store.query("SELECT ticker, date, open, high, low, close, volume FROM prices_daily WHERE date >= ? "
                                 "AND ticker IN (SELECT unnest(?))", [_date.today() - _td(days=420), sorted(cs["ticker"])])
            cand = co.candidates(d)
            from radar.technical import trend as tr
            liq = (d.sort("date").group_by("ticker").tail(20).group_by("ticker")
                   .agg(px=pl.col("close").last(), adv=(pl.col("close") * pl.col("volume")).mean())
                   .filter((pl.col("px") >= 5) & (pl.col("adv") >= 5e6))["ticker"])
            trends = tr.latest(d.filter(pl.col("ticker").is_in(liq)))   # tendência das ações líquidas (camada de swing)
            self.store.execute("CREATE TABLE IF NOT EXISTS trend_state (ticker VARCHAR PRIMARY KEY, date DATE, trend VARCHAR, "
                               "scale VARCHAR, state_m VARCHAR, state_l VARCHAR, z_m DOUBLE, z_l DOUBLE)")
            self.store.upsert_df("trend_state", trends)
            cand = cand.join(trends.select("ticker", "trend"), on="ticker", how="left")
            if not cand.is_empty():   # só tickers que existem e se podem abrir na eToro ("move on")
                from radar.trading.etoro_util import tradable
                ok = set(tradable(self._rsi_client(), cand["ticker"].to_list()))
                cand = cand.filter(pl.col("ticker").is_in(list(ok)))
            session = next_session(cand["date"].max()) if not cand.is_empty() else None
            armed = co.arm(self.store, cand, session, skip_pinned=bool(self.consol_cfg().get("skip_pinned"))) \
                if session else cand
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("consol:arm", ok=False, error=str(exc))
            log.error("consol_arm_failed", error=str(exc)[:300])
            return {}
        try:
            from radar.trading import diag
            dbg = co.debug_rank(d, set(armed["ticker"]) if not armed.is_empty() else set(), trends)
            diag.save_rank(self.store, "consolidacao", dbg,
                           ["close", "range20", "range60", "range120", "adv20", "trend", "pinned", "likely_deal"])
        except Exception as exc:  # noqa: BLE001
            log.warning("consol_debug_failed", error=str(exc)[:200])
        self.store.record_health("consol:arm", ok=True, rows=armed.height)
        if not armed.is_empty():
            names = dict(zip(cs["ticker"], cs["name"]))
            lines = [f"📦 <b>Consolidação contraída</b> — {armed.height} armadas para {session} (eToro DEMO; direção pelo "
                     "ORB de 5 min, só a favor da tendência; 2x (ou 1x), stop móvel 10%)"]
            for r in armed.head(20).iter_rows(named=True):
                lines.append(f"• {r['ticker']} {names.get(r['ticker'], '')[:28]} [{r.get('trend') or '?'}] — faixa 20s {r['range20']:.1%}, "
                             f"60s {r['range60']:.1%}" + (" ⚠️ salto e depois preso: OPA provável" if r.get("likely_deal")
                                                           else " ⚠️ preso (possível OPA)" if r["pinned"] else ""))
            self.send_system("\n".join(lines))
        return {"armed": armed.height}

    def consol_step(self, step: str) -> None:
        if not self.consol_cfg().get("enabled"):
            return
        if step == "check" and not self._entries_ok("consolidacao"):
            return
        from radar.trading import consol_orb as co
        try:
            c = self._rsi_client()
            if step == "check":
                from radar.sources.massive import MassiveSource
                from radar.trading.intraday_bars import bars5
                m = MassiveSource(self.s.secrets.massive_api_key)
                co.check(self.store, c, lambda t, d: bars5(m, t, d), notify=self.send_system,
                         skip_pinned=bool(self.consol_cfg().get("skip_pinned")), market=self.market_regime(m, "consol_orb"),
                         sectors=self._apply_risk_cfg())
            else:
                co.reconcile(self.store, c, notify=self.send_system)
            self.store.record_health(f"consol:{step}", ok=True)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"consol:{step}", ok=False, error=str(exc))
            log.error("consol_failed", step=step, error=str(exc)[:300])

    # ------------------------------------------------------------------ paper trading (Alpaca, SÓ paper)
    def paper_cfg(self) -> dict:
        return self.s.get("paper_trading.short_fade", {}) or {}

    @property
    def paper_broker(self):
        """Corretora de simulação (eToro DEMO ou Alpaca PAPER), ou None se faltarem chaves / estratégia desligada."""
        if getattr(self, "_broker", None) is None and self.paper_cfg().get("enabled"):
            from radar.paper.brokers import AlpacaBroker, EtoroBroker
            from radar.sources.base import SourceError
            sec, which = self.s.secrets, self.paper_cfg().get("broker", "etoro")
            try:
                if which == "etoro":
                    from radar.sources.etoro import EtoroDemo
                    self._broker = EtoroBroker(EtoroDemo(sec.etoro_api_key, sec.etoro_user_key))
                elif which == "alpaca":
                    from radar.sources.alpaca import AlpacaPaper
                    self._broker = AlpacaBroker(AlpacaPaper(sec.alpaca_api_key, sec.alpaca_secret))
                else:
                    raise SourceError("paper", "CONFIG", f"corretora desconhecida: {which}")
            except SourceError as exc:
                log.warning("paper_disabled", reason=str(exc))
                self._broker = False
        return self._broker or None

    def _paper(self, step: str, fn):
        if self.paper_broker is None:
            return []
        try:
            out = fn()
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"paper:{step}", ok=False, error=str(exc))
            log.error("paper_failed", step=step, error=str(exc)[:300])
            return []
        self.store.record_health(f"paper:{step}", ok=True, rows=len(out) if hasattr(out, "__len__") else 0)
        return out

    def paper_watchlist(self):
        from radar.paper import short_fade as sf
        stocks = {t for t, m in self.meta.items() if m.get("cap_bucket")}  # ações com market cap (CS/ADRC)
        return self._paper("watchlist", lambda: sf.build_watchlist(self.store, stocks, self.paper_cfg()))

    def paper_enter(self):
        if not self._entries_ok("short_fade"):
            return []
        from radar.paper import short_fade as sf
        done = self._paper("enter", lambda: sf.enter(self.store, self.paper_broker, self.paper_cfg(),
                                                      market=self.market_regime(strategy="short_fade")))
        if done:
            self.send_system(f"<b>📄 Paper ({self.paper_broker.name} demo) — short de gaps: entradas</b> (simulação)\n"
                             + "\n".join(f"• {r['ticker']}: short ${r['amount']:,.0f} @ ~${r['ref_price']:.2f} "
                                         f"(gap {r['gap'] * 100:+.0f}%), stop ${r['stop_price']}, saída a {r['exit_due']}"
                                         for r in done))
        return done

    def paper_exit(self):
        from radar.paper import short_fade as sf
        return self._paper("exit", lambda: sf.exit_due(self.store, self.paper_broker))

    def paper_reconcile(self):
        from radar.paper import short_fade as sf
        upd = self._paper("reconcile", lambda: sf.reconcile(self.store, self.paper_broker))
        if any(r.get("status") in ("closed", "stopped") for r in upd or []):
            self.send_system(sf.summary(self.store))
        return upd

    # ------------------------------------------------------------------ social (módulo A)
    def social_sources(self) -> dict:
        """Fontes sociais ativas: as gratuitas por config; as outras só se houver credenciais no .env."""
        from radar.sources import social as so
        c, sec = self.s.get("sources.social", {}) or {}, self.s.secrets
        on = lambda k: (c.get(k) or {}).get("enabled", False)  # noqa: E731
        out = {}
        if on("wikipedia"):
            out["wikipedia"] = so.WikipediaSource(cache_dir=self.s.cache_dir,
                                                  contact=sec.wikimedia_contact or (c.get("wikipedia") or {}).get("contact", ""))
        if on("hackernews"):
            out["hackernews"] = so.HackerNewsSource()
        if on("mastodon"):
            mc = c.get("mastodon") or {}
            inst = mc.get("instances") or [mc.get("instance", "https://mastodon.social")]
            out["mastodon"] = so.MultiMastodonSource(inst) if len(inst) > 1 else so.MastodonSource(inst[0])
        if on("gnews"):
            out["gnews"] = so.GoogleNewsSource()
        if on("gdelt"):
            out["gdelt"] = so.GdeltSource(cache_dir=self.s.cache_dir)
        if on("bluesky") and sec.bsky_handle and sec.bsky_app_password and not on("bluesky_firehose"):
            out["bluesky"] = so.BlueskySource(sec.bsky_handle, sec.bsky_app_password)
        if on("youtube") and sec.youtube_api_key:
            out["youtube"] = so.YouTubeSource(sec.youtube_api_key, cache_dir=self.s.cache_dir)
        if on("x") and sec.x_bearer_token:
            xc = c.get("x") or {}
            out["x"] = so.XSource(sec.x_bearer_token, guard=self.spend_guard("x", xc),
                                  price_per_request=xc.get("price_per_request"))
        if on("tiktok") and sec.apify_token:
            tc = c.get("tiktok") or {}
            src = so.ApifyTikTokSource(sec.apify_token, actor=tc.get("actor", "clockworks~tiktok-scraper"),
                                       price_per_result=float(tc.get("price_per_result", 0.004)),
                                       start_cost=float(tc.get("start_cost", 0.01)),
                                       results_per_tag=int(tc.get("results_per_tag", 30)))
            src.guard = self.spend_guard("tiktok", tc, external=src.month_usage_usd)
            mod = self.modules.get("social")
            src.runs_per_day = max(1, sum(1 for k in (mod.keywords if mod else []) if k.get("tags")))
            out["tiktok"] = src
        if on("instagram") and sec.ig_access_token and sec.ig_user_id:
            out["instagram"] = so.InstagramSource(sec.ig_access_token, sec.ig_user_id)
        return out

    def spend_guard(self, source: str, cfg: dict, external=None):
        """Teto mensal (USD) de uma fonte paga; sem `monthly_cap_usd` na config o teto é 0 (nada é pedido)."""
        from radar.core.budget import SpendGuard
        return SpendGuard(self.store, source, float(cfg.get("monthly_cap_usd", 0)), notify=self.send_system,
                          external=external)

    def start_firehose(self):
        """Bluesky Jetstream (grátis, sem conta): thread contínua com contagens horárias de todos os posts."""
        c = (self.s.get("sources.social", {}) or {}).get("bluesky_firehose") or {}
        mod = self.modules.get("social")
        if not c.get("enabled") or mod is None:
            return None
        from radar.sources.jetstream import JetstreamCollector
        self.firehose = JetstreamCollector(self.store, mod.keywords, self.s.data_dir / "jetstream_cursor.json",
                                           langs=tuple(c.get("langs", ["en"])))
        self.firehose.start()
        return self.firehose

    def collect_social(self, only: list[str] | None = None) -> dict:
        """Recolhe contagens das fontes sociais e corre o módulo A (deteção de crescimento exponencial)."""
        mod = self.modules.get("social")
        if mod is None:
            return {}
        from radar.strategies.social import collect
        try:
            res = collect(self.store, self.social_sources(), mod.keywords,
                          history_days=int(self.s.get("strategies.social.lookback_days", 60)),
                          only=set(only) if only else None)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("social:collect", ok=False, error=str(exc))
            log.error("social_collect_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("social:collect", ok=True, rows=sum(v for k, v in res.items() if not k.endswith(("_errors", "_budget_stop"))))
        res["signals"] = self.run_module("social")
        return res

    def _revenue(self, ticker: str) -> float | None:
        """Receita anual (Finnhub, cache 30 dias) para a materialidade dos contratos; None se falhar."""
        try:
            return self.finnhub.annual_revenue(ticker)
        except Exception as exc:  # noqa: BLE001
            log.warning("revenue_failed", ticker=ticker, error=str(exc)[:120])
            return None

    # ------------------------------------------------------------------ SEC em tempo quase real
    def poll_sec_form4(self) -> int:
        """Form 4 novos na SEC → raw_events; se houver compras novas, corre logo o módulo B."""
        if self.sec is None or "insiders" not in self.modules:
            return 0
        from radar.strategies.sec_realtime import poll_form4
        ciks = {str(m["cik"]).zfill(10) for m in self.meta.values() if m.get("cik")}
        try:
            res = poll_form4(self.store, self.sec, ciks, int(self.s.get("sources.sec_edgar.form4_feed_count", 100)))
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("sec:form4", ok=False, error=str(exc))
            log.error("form4_poll_failed", error=str(exc)[:300])
            return 0
        self.store.record_health("sec:form4", ok=True, rows=res["feed"])  # saúde = o feed responde
        if res["purchases"]:
            self.run_module("insiders")
        return res["purchases"]

    def poll_dod(self) -> int:
        """Anúncios de contratos do DoD → raw_events; se houver contratos mapeados, corre o módulo C."""
        if "contracts" not in self.modules or not self.s.get("sources.dod_contracts.enabled"):
            return 0
        from pathlib import Path

        from radar.sources.dod import DodSource, build_name_index, load_aliases
        from radar.strategies.contracts import poll_dod
        if not hasattr(self, "_dod"):
            root = Path(__file__).resolve().parents[1]
            self._dod = DodSource(self.s.cache_dir)
            self._dod_aliases = load_aliases(root / self.s.get("sources.dod_contracts.aliases_file", "dod_aliases.yaml"))
            names = self.store.query("SELECT ticker, name FROM tickers WHERE active AND type IN ('CS', 'ADRC') "
                                     "AND name IS NOT NULL")
            self._dod_names = build_name_index(dict(zip(names["ticker"], names["name"])))
        try:
            res = poll_dod(self.store, self._dod, self._dod_aliases, self._dod_names)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("dod:contracts", ok=False, error=str(exc))
            log.error("dod_poll_failed", error=str(exc)[:300])
            return 0
        self.store.record_health("dod:contracts", ok=True, rows=res["awards"])
        if res.get("blocked"):   # site recusa acesso automático: um aviso por dia, sem repetir de hora a hora
            today = datetime.now(timezone.utc).date()
            if getattr(self, "_dod_blocked_day", None) != today:
                self._dod_blocked_day = today
                self.send_system(f"ℹ️ <b>Contratos do DoD</b>: o war.gov está a recusar (403) o acesso automático às páginas "
                                 f"dos contratos ({res['blocked']} artigo(s) por ler). O radar continua a tentar a cada "
                                 "30 min, sem alertas repetidos; os sinais de contratos do DoD ficam parados até o site "
                                 "voltar a permitir.")
        if res["mapped"]:
            self.run_module("contracts")
        return res["mapped"]

    # ------------------------------------------------------------------ 13F: ranking de fundos por alpha
    def _fund_cfg(self) -> dict:
        return self.s.get("money_flow.sub_signals.f13f.fund_ranking", {}) or {}

    def f13f_backfill(self, max_pages: int | None = None) -> dict:
        """Uma dose do histórico de 13F (Quiver, por dia de entrega) → f13f_buys."""
        from radar.strategies.fund_alpha import backfill_step, stock_tickers_from_store
        cfg = self._fund_cfg()
        if not cfg.get("enabled"):
            return {}
        start = date.fromisoformat(str(cfg.get("history_start", "2021-11-01")))
        try:
            res = backfill_step(self.store, self.quiver, start, stock_tickers_from_store(self.store),
                                max_pages=int(max_pages or cfg.get("pages_per_run", 120)),
                                min_increase=float(cfg.get("min_increase", 0.5)),
                                min_value=float(cfg.get("min_value", 100_000)))
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("money_flow:f13f_history", ok=False, error=str(exc))
            log.error("f13f_backfill_failed", error=str(exc)[:300])
            return {}
        self.store.record_health("money_flow:f13f_history", ok=True, rows=res["buys"])
        return res

    def f13f_rank(self) -> int:
        """Recalcula o ranking de fundos (fund_alpha) e atualiza os pesos usados pelo sinal f13f."""
        from radar.strategies.fund_alpha import compute_ranking, load_weights
        cfg = self._fund_cfg()
        if not cfg.get("enabled"):
            return 0
        kw = {k: cfg[k] for k in ("min_buys", "min_periods", "prior_buys", "alpha_scale", "weight_min", "weight_max")
              if k in cfg}
        try:
            rk = compute_ranking(self.store, benchmark=cfg.get("benchmark", "SPY"),
                                 horizons=tuple(cfg.get("horizons", [60, 90])), **kw)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health("money_flow:fund_ranking", ok=False, error=str(exc))
            log.error("fund_ranking_failed", error=str(exc)[:300])
            return 0
        self.store.record_health("money_flow:fund_ranking", ok=True, rows=rk.height)
        if "money_flow" in self.modules:
            self.modules["money_flow"].fund_weights = load_weights(self.store)
        return rk.height

    def run_money_flow(self, sub: str) -> int:
        """Corre um sub-sinal do módulo J (com saúde própria: money_flow:<sub>)."""
        mod = self.modules.get("money_flow")
        if mod is None or not mod.enabled(sub):
            return 0
        if sub == "sched_13d_13g" and mod.sec is None:
            return 0  # sem SEC_USER_AGENT válido no .env: sub-sinal parado (avisado no arranque)
        try:
            signals = mod.run_sub(sub)
        except Exception as exc:  # noqa: BLE001
            self.store.record_health(f"money_flow:{sub}", ok=False, error=str(exc))
            return 0
        self.store.record_health(f"money_flow:{sub}", ok=True, rows=len(signals))
        self.bus.publish(signals)
        return len(signals)

    # ------------------------------------------------------------------ execução
    def run_module(self, name: str) -> int:
        if name == "money_flow":
            return sum(self.run_money_flow(sub) for sub in self.modules["money_flow"].SUBS)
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
        """Aviso de fontes com falhas — cada fonte no máximo uma vez a cada 24 h (antes: de hora a hora)."""
        problems = []
        stale_h = float(self.s.get("alerts.source_stale_hours", 36))
        now = datetime.now(timezone.utc)
        sent = getattr(self, "_health_sent", None)
        if sent is None:
            sent = self._health_sent = {}
        for r in self.store.query("SELECT * FROM source_health").iter_rows(named=True):
            if r["source"] in sent and now - sent[r["source"]] < timedelta(hours=24):
                continue
            if (r["consecutive_failures"] or 0) >= 3:
                problems.append(f"❌ {r['source']}: {r['consecutive_failures']} falhas seguidas — {r['last_error']}")
                sent[r["source"]] = now
            elif r["last_nonempty"] and not r["source"].startswith(("money_flow:", "sec:", "dod:", "social", "paper:", "report:", "job:",
                                                                         "structural", "altdata", "watchlist")) and (now - r["last_nonempty"]).total_seconds() > stale_h * 3600:
                problems.append(f"⚠️ {r['source']}: sem dados há mais de {stale_h:.0f}h")
                sent[r["source"]] = now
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

    def money_flow_summary(self, hours: int = 24, n: int = 5) -> str:
        """Secção "Money flow" do resumo pré-abertura: 13D/13G, acumulações, short interest, rotação setorial."""
        from radar.alerts.formatting import money
        now = datetime.now(timezone.utc)
        sigs = self.store.load_signals(since=now - timedelta(hours=hours), until=now, strategy="money_flow")
        recent_si = self.store.load_signals(since=now - timedelta(days=16), until=now, strategy="money_flow")
        by = lambda sub, pool=sigs: [s for s in pool if s.sub_type == sub]  # noqa: E731

        def latest(sub: str) -> list[Signal]:  # sub-sinais diários: só a sessão mais recente (cobre fins de semana)
            pool = by(sub, [s for s in recent_si if s.public_time >= now - timedelta(days=4)])
            last = max((s.event_time.date() for s in pool), default=None)
            return [s for s in pool if s.event_time.date() == last]
        lines = ["<b>💰 Money flow</b>"]
        d13 = by("sched_13d") + by("sched_13g")
        lines.append(f"<b>13D/13G novos ({hours}h):</b> " + (", ".join(
            f"{s.ticker} ({s.meta.get('form')}, {s.meta.get('filer') or '?'})" for s in d13[:n]) or "nenhum"))
        acc = sorted(latest("volume_accumulation"), key=lambda s: s.meta.get("acc_score", 0), reverse=True)
        bull = [s for s in acc if s.direction.value == "bull"][:n]
        bear = [s for s in reversed(acc) if s.direction.value == "bear"][:n]
        lines.append("<b>Maiores acumulações:</b> " + (", ".join(
            f"{s.ticker} {s.meta.get('acc_score'):+.0f} (vol {s.meta.get('vol_x')}x)" for s in bull) or "nenhuma"))
        lines.append("<b>Maiores distribuições:</b> " + (", ".join(
            f"{s.ticker} {s.meta.get('acc_score'):+.0f}" for s in bear) or "nenhuma"))
        si = sorted(by("short_interest", recent_si), key=lambda s: abs(s.meta.get("change_pct") or 0), reverse=True)[:n]
        lines.append("<b>Short interest:</b> " + (", ".join(
            f"{s.ticker} {s.meta.get('change_pct'):+.0f}% (dtc {s.meta.get('days_to_cover')})" for s in si) or "sem mudanças fortes"))
        etf = sorted(latest("etf_flows"), key=lambda s: s.meta.get("flow_pct", 0), reverse=True)
        if etf:
            lines.append("<b>Rotação setorial (ETFs):</b> " + ", ".join(
                f"{s.ticker} {s.meta.get('flow_pct', 0) * 100:+.1f}% ({money(s.meta.get('flow_usd'))})" for s in etf[:6]))
        f13 = sorted(by("f13f"), key=lambda s: abs(s.meta.get("buyers", 0) - s.meta.get("sellers", 0)), reverse=True)
        if f13:
            lines.append("<b>13F:</b> " + ", ".join(
                f"{s.ticker} {s.meta.get('buyers')}↑/{s.meta.get('sellers')}↓" for s in f13[:n]))
        return "\n".join(lines)

    def refresh_prices_recent(self) -> int:
        """Preços diários dos últimos 10 dias até à ÚLTIMA SESSÃO FECHADA em NY (inclui hoje depois das 16:15 NY).
        Bug corrigido 2026-12-02: ia só até ontem (date.today() − 1) e o job das 23:15 nunca trazia o dia que acabara de
        fechar → preços sempre 1 dia atrasados, lista do Short de gaps velha (0 trades) e candidatas de há 2 dias."""
        from radar.core.prices import backfill_prices, last_closed_session
        end = last_closed_session()
        n = backfill_prices(self.store, self.massive, end - timedelta(days=10), end)
        last = self.store.one("SELECT max(date) FROM prices_daily")[0]
        if last is not None and last < end:
            log.warning("prices_behind", last=str(last), expected=str(end))
            self.store.record_health("prices:daily", ok=False, error=f"último dia {last}, esperado {end}")
        else:
            self.store.record_health("prices:daily", ok=True, rows=n)
        return n
