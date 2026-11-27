"""Módulo J — money flow / smart money.

Todos os sinais têm strategy="money_flow" e um sub_type:
  sched_13d / sched_13g   SEC EDGAR (gatilho quase em tempo real)
  f13f                    Quiver 13F changes (confirmação; até 45 dias de atraso)
  off_exchange            FINRA Reg SHO short volume (secundário, ambíguo)
  volume_accumulation     preços/volume (Massive): volume anormal, OBV, CMF, VWAP
  short_interest          FINRA quinzenal (public_time = liquidação + atraso de publicação)
  etf_flows               variação de ações em circulação dos ETFs setoriais (contexto)
Block trades: indisponíveis no plano Massive Starter (sem trades individuais).
Fluxo de opções: desligado (dados pagos; só com aprovação).

Cada detetor é uma função pura sobre DataFrames (testável); o módulo trata das fontes.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Callable

import polars as pl

from radar.core.logging import get_logger
from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, to_utc

log = get_logger("money_flow")
STRATEGY = "money_flow"


# =============================================================================== 4. acumulação pelo volume
def accumulation_metrics(prices: pl.DataFrame, window: int = 20) -> pl.DataFrame:
    """Métricas por ticker no último dia disponível de cada um.

    prices: ticker, date, open, high, low, close, volume, vwap (vários dias por ticker, ≥ window+1).
    Devolve: vol_x (volume do dia / média `window` dias anteriores), ret_1d, cmf (Chaikin Money Flow),
    obv_slope (variação do OBV em `window` dias / volume total do período), acc_days / dist_days (dias com
    volume ≥ 2× e fecho a subir / a descer), close_vs_vwap, ret_window, dollar_volume médio.
    """
    if prices.is_empty():
        return pl.DataFrame()
    p = prices.sort(["ticker", "date"]).with_columns(
        ret=pl.col("close").pct_change().over("ticker"),
        avg_vol=pl.col("volume").rolling_mean(window).shift(1).over("ticker"),
        rng=(pl.col("high") - pl.col("low")),
    )
    p = p.with_columns(
        vol_x=pl.col("volume") / pl.col("avg_vol"),
        mfv=pl.when(pl.col("rng") > 0)
              .then(((pl.col("close") - pl.col("low")) - (pl.col("high") - pl.col("close"))) / pl.col("rng"))
              .otherwise(0.0) * pl.col("volume"),
        obv_step=pl.when(pl.col("ret") > 0).then(pl.col("volume"))
                   .when(pl.col("ret") < 0).then(-pl.col("volume")).otherwise(0.0),
    )
    p = p.with_columns(
        big_up=((pl.col("vol_x") >= 2) & (pl.col("ret") >= 0)).cast(pl.Int32),
        big_dn=((pl.col("vol_x") >= 2) & (pl.col("ret") < 0)).cast(pl.Int32),
        row=pl.int_range(pl.len()).over("ticker", order_by="date"),
        n=pl.len().over("ticker"),
    )
    w = p.filter(pl.col("row") >= pl.col("n") - window)
    agg = w.group_by("ticker").agg(
        date=pl.col("date").last(),
        close=pl.col("close").last(),
        vwap=pl.col("vwap").last(),
        vol_x=pl.col("vol_x").last(),
        ret_1d=pl.col("ret").last(),
        cmf=pl.col("mfv").sum() / pl.col("volume").sum(),
        obv_slope=pl.col("obv_step").sum() / pl.col("volume").sum(),
        acc_days=pl.col("big_up").sum(),
        dist_days=pl.col("big_dn").sum(),
        ret_window=pl.col("close").last() / pl.col("close").first() - 1,
        dollar_volume=(pl.col("close") * pl.col("volume")).mean(),
        sessions=pl.len(),
    )
    return agg.filter(pl.col("sessions") >= window).with_columns(
        close_vs_vwap=pl.col("close") / pl.col("vwap") - 1,
    )


def accumulation_score(m: pl.DataFrame) -> pl.DataFrame:
    """Score de acumulação 0–100 (positivo) / distribuição (negativo), explicável:

    40% CMF (±0,25 → ±40) + 30% inclinação do OBV (±0,5 → ±30) + 10 por dia de acumulação líquido (máx. ±20)
    + 10 se o preço subiu na janela sem cair abaixo do VWAP (ou −10 no caso simétrico).
    """
    if m.is_empty():
        return m
    clip = lambda e, lo, hi: pl.when(e < lo).then(lo).when(e > hi).then(hi).otherwise(e)  # noqa: E731
    return m.with_columns(
        acc_score=(
            clip(pl.col("cmf") / 0.25, -1, 1) * 40
            + clip(pl.col("obv_slope") / 0.5, -1, 1) * 30
            + clip((pl.col("acc_days") - pl.col("dist_days")) * 10, -20, 20)
            + pl.when((pl.col("ret_window") > 0) & (pl.col("close_vs_vwap") >= 0)).then(10)
                .when((pl.col("ret_window") < 0) & (pl.col("close_vs_vwap") < 0)).then(-10).otherwise(0)
        ).round(1)
    )


def accumulation_events(scored: pl.DataFrame, meta: dict[str, dict], min_score: float = 50,
                        require_today_volume: float = 2.0) -> pl.DataFrame:
    """Evento = acumulação (ou distribuição) forte E volume anormal no último dia (gatilho)."""
    if scored.is_empty():
        return scored
    ok = [t for t in scored["ticker"].to_list() if meta.get(t, {}).get("liquid") and meta.get(t, {}).get("cap_bucket")]
    return scored.filter(pl.col("ticker").is_in(ok) & (pl.col("acc_score").abs() >= min_score)
                         & (pl.col("vol_x") >= require_today_volume)
                         & (((pl.col("acc_score") > 0) & (pl.col("ret_1d") >= 0))
                            | ((pl.col("acc_score") < 0) & (pl.col("ret_1d") < 0))))


# =============================================================================== 1. 13D / 13G
def sched_13dg_events(paired: pl.DataFrame, cik_to_ticker: dict[str, str]) -> pl.DataFrame:
    if paired.is_empty():
        return paired
    return paired.with_columns(
        ticker=pl.col("subject_cik").replace_strict(cik_to_ticker, default=None),
        is_13d=pl.col("form").str.contains("13D"),
        is_amend=pl.col("form").str.ends_with("/A"),
    ).filter(pl.col("ticker").is_not_null())


# =============================================================================== 2. 13F
def f13f_events(changes: pl.DataFrame, meta: dict[str, dict], min_funds: int = 3,
                fund_weights: dict[str, float] | None = None, top_weight: float = 1.5) -> pl.DataFrame:
    """Agrega as alterações de 13F por ticker e dia de entrega: compradores vs vendedores e valor líquido.

    Com `fund_weights` (ranking por alpha histórico, ver fund_alpha.py) cada fundo conta com o seu peso:
    net_weighted = Σ pesos dos compradores − Σ pesos dos vendedores, e o limiar `min_funds` aplica-se a esse
    valor. Sem pesos todos valem 1 (net_weighted = net_funds). `top_funds` = fundos com peso ≥ `top_weight`.
    """
    if changes.is_empty():
        return changes
    weights = fund_weights or {}
    df = changes.with_columns(
        ticker=pl.col("Ticker").str.to_uppercase(),
        day=pl.col("Date").str.slice(0, 10).str.to_date(strict=False),
        chg=pl.col("Change").cast(pl.Float64, strict=False),
        new_pos=(pl.col("Change_Pct").is_null() & (pl.col("Change").cast(pl.Float64, strict=False) > 0)),
        w=pl.col("Fund").replace_strict(weights, default=1.0, return_dtype=pl.Float64),
    ).filter(pl.col("ticker").is_not_null() & pl.col("day").is_not_null())
    sign = pl.when(pl.col("chg") > 0).then(1.0).when(pl.col("chg") < 0).then(-1.0).otherwise(0.0)
    agg = df.group_by(["ticker", "day"]).agg(
        buyers=(pl.col("chg") > 0).sum(), sellers=(pl.col("chg") < 0).sum(),
        new_positions=pl.col("new_pos").sum(), net_value=pl.col("chg").sum(),
        net_weighted=(sign * pl.col("w")).sum(),
        top_funds=pl.col("Fund").filter((pl.col("w") >= top_weight) & (pl.col("chg") != 0)).unique().sort(),
        period=pl.col("ReportPeriod").max(), funds=pl.col("Fund").head(5),
    ).with_columns(net_funds=pl.col("buyers") - pl.col("sellers"))
    rows = []
    for r in agg.iter_rows(named=True):
        mc = meta.get(r["ticker"], {}).get("market_cap")
        if not mc or abs(r["net_weighted"]) < min_funds:
            continue
        rows.append({**r, "net_weighted": round(r["net_weighted"], 3), "net_pct_cap": r["net_value"] / mc})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


# =============================================================================== 3. off-exchange (FINRA short volume)
def short_volume_events(sv: pl.DataFrame, meta: dict[str, dict], z: float = 2.5, lookback: int = 60) -> pl.DataFrame:
    """z-score do rácio de short volume do último dia face aos `lookback` dias anteriores do próprio ticker."""
    if sv.is_empty():
        return sv
    s = sv.sort(["ticker", "date"]).with_columns(
        mu=pl.col("short_ratio").rolling_mean(lookback, min_samples=20).shift(1).over("ticker"),
        sd=pl.col("short_ratio").rolling_std(lookback, min_samples=20).shift(1).over("ticker"),
    ).with_columns(z=(pl.col("short_ratio") - pl.col("mu")) / pl.col("sd"))
    last = s.group_by("ticker").agg(pl.all().sort_by("date").last())
    ok = [t for t in last["ticker"].to_list() if meta.get(t, {}).get("liquid") and meta.get(t, {}).get("cap_bucket")]
    return last.filter(pl.col("ticker").is_in(ok) & (pl.col("z").abs() >= z))


# =============================================================================== 5. short interest
def short_interest_events(si: pl.DataFrame, meta: dict[str, dict], change_pct: float = 25.0,
                          min_dtc: float = 2.0) -> pl.DataFrame:
    if si.is_empty():
        return si
    df = si.with_columns(
        ticker=pl.col("symbolCode"), chg=pl.col("changePercent").cast(pl.Float64, strict=False),
        dtc=pl.col("daysToCoverQuantity").cast(pl.Float64, strict=False),
    )
    ok = [t for t in df["ticker"].to_list() if meta.get(t, {}).get("liquid") and meta.get(t, {}).get("cap_bucket")]
    return df.filter(pl.col("ticker").is_in(ok) & (pl.col("chg").abs() >= change_pct) & (pl.col("dtc") >= min_dtc))


# =============================================================================== 6. ETF flows
def etf_flow_events(shares: pl.DataFrame, min_pct: float = 0.02, max_pct: float = 0.5) -> pl.DataFrame:
    """shares: ticker, date, shares, close. Fluxo = variação de ações em circulação entre a 1.ª e a última data.

    Variações > max_pct (50%) num mês são desdobramentos/erros de dados, não fluxos: ignoradas.
    """
    if shares.is_empty():
        return shares
    g = shares.sort(["ticker", "date"]).group_by("ticker").agg(
        start=pl.col("date").first(), end=pl.col("date").last(),
        s0=pl.col("shares").first(), s1=pl.col("shares").last(), close=pl.col("close").last(),
    ).with_columns(flow_pct=pl.col("s1") / pl.col("s0") - 1,
                   flow_usd=(pl.col("s1") - pl.col("s0")) * pl.col("close"))
    return g.filter((pl.col("flow_pct").abs() >= min_pct) & (pl.col("flow_pct").abs() <= max_pct))


# =============================================================================== módulo
class MoneyFlowModule(StrategyModule):
    name = STRATEGY
    source = "multi"

    def __init__(self, params: dict | None = None, ticker_meta: dict | None = None, *,
                 prices_loader: Callable[[int], pl.DataFrame] | None = None, quiver=None, finra=None,
                 sec=None, massive=None) -> None:
        super().__init__(params, ticker_meta)
        self.subs: dict[str, dict] = (self.params.get("sub_signals") or {})
        self.prices_loader, self.quiver, self.finra, self.sec, self.massive = prices_loader, quiver, finra, sec, massive
        self.cik_to_ticker = {str(m.get("cik") or "").zfill(10): t for t, m in (ticker_meta or {}).items() if m.get("cik")}
        self.fund_weights: dict[str, float] = {}  # ranking 13F por alpha (fund_alpha.py); vazio = todos valem 1

    def enabled(self, sub: str) -> bool:
        return bool(self.subs.get(sub, {}).get("enabled", False))

    def sub_weight(self, sub: str) -> float:
        return float(self.subs.get(sub, {}).get("weight", 1.0))

    def cap_bonus(self, t: str) -> float:
        return 10.0 if self.meta(t).get("cap_bucket") in ("micro", "small", "mid") else 0.0

    # interface StrategyModule: run() corre todos os sub-sinais ativos
    def fetch(self) -> pl.DataFrame:  # não usado: cada sub-sinal tem a sua fonte
        return pl.DataFrame()

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        return raw

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        return []

    SUBS = ("sched_13d_13g", "f13f", "f13f_conviction", "off_exchange", "volume_accumulation", "short_interest",
            "etf_flows")
    store = None  # definido pela app (f13f_conviction lê f13f_buys)

    # ---------------------------------------------------------------- 2b. 13F validado no backtest
    def _run_f13f_conviction(self) -> list[Signal]:
        """Consenso de fundos (≥ 3) e compras dos fundos mais bem classificados — os sinais de 13F que o backtest
        mostrou baterem ações ao acaso da mesma liquidez (reports/tuning_*.md)."""
        from radar.strategies.fund_alpha import live_conviction_signals
        if self.store is None:
            raise RuntimeError("f13f_conviction precisa da base (store)")
        cfg = self.subs.get("f13f_conviction", {})
        return live_conviction_signals(self.store, self.fund_weights, lookback_days=int(cfg.get("lookback_days", 7)),
                                       top_weight=float(cfg.get("top_weight", 1.5)),
                                       min_consensus=int(cfg.get("min_consensus", 3)))

    def run(self) -> list[Signal]:
        """Corre todos os sub-sinais ativos; uma falha num não impede os outros."""
        out: list[Signal] = []
        for sub in self.SUBS:
            if self.enabled(sub):
                try:
                    out += self.run_sub(sub)
                except Exception:  # noqa: BLE001 — já registado em run_sub
                    continue
        return out

    def run_sub(self, sub: str) -> list[Signal]:
        fn = getattr(self, f"_run_{sub}")
        try:
            sigs = fn()
        except Exception as exc:  # noqa: BLE001
            log.error("money_flow_sub_failed", sub=sub, error=str(exc)[:300])
            raise
        w = self.sub_weight(sub)
        for s in sigs:
            s.strength = round(min(100.0, s.strength * w), 2)
            s.meta["sub_weight"] = w
        log.info("money_flow_sub", sub=sub, signals=len(sigs))
        return sigs

    # ---------------------------------------------------------------- 4. volume
    def _run_volume_accumulation(self) -> list[Signal]:
        cfg = self.subs.get("volume_accumulation", {})
        window = int(cfg.get("avg_window_days", 20))
        prices = self.prices_loader(window * 3) if self.prices_loader else pl.DataFrame()
        scored = accumulation_score(accumulation_metrics(prices, window))
        ev = accumulation_events(scored, self.ticker_meta, float(cfg.get("min_score", 50)),
                                 float(cfg.get("volume_multiple", 2.0)))
        return self.volume_signals(ev)

    def volume_signals(self, ev: pl.DataFrame) -> list[Signal]:
        out = []
        for r in ev.iter_rows(named=True):
            bull = r["acc_score"] > 0
            strength = min(100.0, abs(r["acc_score"]) + self.cap_bonus(r["ticker"]))
            t = to_utc(r["date"]).replace(hour=21)  # fecho de NY ≈ 21:00 UTC
            out.append(Signal(
                ticker=r["ticker"], strategy=STRATEGY, sub_type="volume_accumulation",
                event_type="accumulation" if bull else "distribution",
                direction=Direction.BULL if bull else Direction.BEAR, strength=strength,
                confidence=0.35, expected_horizon=10, event_time=t, public_time=t, source="massive:aggs",
                evidence=[f"https://www.tradingview.com/symbols/{r['ticker']}/"],
                meta={"acc_score": r["acc_score"], "cmf": round(r["cmf"], 3), "obv_slope": round(r["obv_slope"], 3),
                      "vol_x": round(r["vol_x"], 2), "acc_days": r["acc_days"], "dist_days": r["dist_days"],
                      "ret_window": round(r["ret_window"], 4), "dedup_key": str(r["date"])},
            ))
        return out

    # ---------------------------------------------------------------- 1. 13D/13G
    def _run_sched_13d_13g(self) -> list[Signal]:
        if self.sec is None:
            raise RuntimeError("SEC EDGAR não configurado (SEC_USER_AGENT em falta)")
        from radar.sources.sec_edgar import pair_filings
        raw = self.sec.current_13dg()
        days = int(self.subs.get("sched_13d_13g", {}).get("index_days", 3))
        today = date.today()
        idx = [self.sec.daily_index(today - timedelta(days=i)) for i in range(1, days + 1)]
        idx = pl.concat([d for d in idx if not d.is_empty()], how="diagonal") if any(not d.is_empty() for d in idx) else pl.DataFrame()
        ciks = set(self.cik_to_ticker)
        paired = pl.concat([x for x in (pair_filings(raw, ciks), pair_filings(idx, ciks)) if not x.is_empty()],
                           how="diagonal") if (not raw.is_empty() or not idx.is_empty()) else pl.DataFrame()
        return self.sched_signals(sched_13dg_events(paired, self.cik_to_ticker))

    def sched_signals(self, ev: pl.DataFrame) -> list[Signal]:
        from radar.sources.sec_edgar import utc_from_filed
        cfg = self.subs.get("sched_13d_13g", {})
        f13g = float(cfg.get("weight_13g_factor", 0.4))
        out = []
        for r in ev.iter_rows(named=True):
            t = r["ticker"]
            base = 70.0 if r["is_13d"] else 70.0 * f13g
            if r["is_amend"]:
                base *= 0.5
            small_mid = self.meta(t).get("cap_bucket") in ("micro", "small", "mid")
            strength = min(100.0, base + (10 if small_mid else 0))
            if r["is_13d"] and not r["is_amend"]:
                event_type = "new_13d_small_mid" if small_mid else "activist_stake"
            else:
                event_type = "stake_13g" if not r["is_13d"] else "stake_amendment"
            ts = utc_from_filed(str(r["filed"]))
            out.append(Signal(
                ticker=t, strategy=STRATEGY, sub_type="sched_13d" if r["is_13d"] else "sched_13g",
                event_type=event_type, direction=Direction.BULL, strength=strength,
                confidence=0.6 if r["is_13d"] and not r["is_amend"] else 0.35, expected_horizon=60,
                event_time=ts, public_time=ts, source="sec:edgar", evidence=[r["url"]],
                meta={"form": r["form"], "filer": r["filer"], "dedup_key": f"{r['form']}:{r['filer']}"},
            ))
        return out

    # ---------------------------------------------------------------- 2. 13F
    def _run_f13f(self) -> list[Signal]:
        cfg = self.subs.get("f13f", {})
        weights = self.fund_weights if cfg.get("fund_ranking", {}).get("enabled") else None
        ev = f13f_events(self.quiver.sec13f_changes(), self.ticker_meta, int(cfg.get("min_net_funds", 3)), weights,
                         float(cfg.get("fund_ranking", {}).get("top_weight", 1.5)))
        out = []
        for r in ev.iter_rows(named=True):
            bull = r["net_weighted"] > 0
            s = 20 + 10 * min(4, abs(r["net_weighted"])) + min(20, abs(r["net_pct_cap"]) * 2000) + self.cap_bonus(r["ticker"])
            t = to_utc(r["day"]).replace(hour=22)
            out.append(Signal(
                ticker=r["ticker"], strategy=STRATEGY, sub_type="f13f",
                event_type="funds_buying" if bull else "funds_selling",
                direction=Direction.BULL if bull else Direction.BEAR, strength=min(100.0, s), confidence=0.3,
                expected_horizon=60, event_time=t, public_time=t, source="quiver:13f",
                evidence=[f"https://www.quiverquant.com/sec13f/"],
                meta={"buyers": r["buyers"], "sellers": r["sellers"], "new_positions": r["new_positions"],
                      "net_weighted": r["net_weighted"], "top_funds": r["top_funds"], "fund_weighted": bool(weights),
                      "net_value": round(r["net_value"]), "period": r["period"], "funds": r["funds"],
                      "dedup_key": str(r["day"])},
            ))
        return out

    # ---------------------------------------------------------------- 3. off-exchange
    def _run_off_exchange(self) -> list[Signal]:
        cfg = self.subs.get("off_exchange", {})
        lb = int(cfg.get("lookback_days", 60))
        end = date.today() - timedelta(days=1)
        sv = self.finra.short_volume_range(end - timedelta(days=int(lb * 1.5)), end)
        ev = short_volume_events(sv, self.ticker_meta, float(cfg.get("zscore_threshold", 2.5)), lb)
        out = []
        for r in ev.iter_rows(named=True):
            # leitura "DPI": short volume alto fora de bolsa = market makers a vender para servir compradores
            bull = r["z"] > 0
            t = to_utc(r["date"]).replace(hour=23)
            out.append(Signal(
                ticker=r["ticker"], strategy=STRATEGY, sub_type="off_exchange",
                event_type="short_volume_spike" if bull else "short_volume_drop",
                direction=Direction.BULL if bull else Direction.BEAR,
                strength=min(100.0, 20 + 8 * abs(r["z"])), confidence=0.2, expected_horizon=5,
                event_time=t, public_time=t, source="finra:regsho",
                evidence=["https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data"],
                meta={"short_ratio": round(r["short_ratio"], 3), "z": round(r["z"], 2), "ambiguous": True,
                      "dedup_key": str(r["date"])},
            ))
        return out

    # ---------------------------------------------------------------- 5. short interest
    def _run_short_interest(self) -> list[Signal]:
        from radar.sources.finra import PUBLICATION_LAG_DAYS
        cfg = self.subs.get("short_interest", {})
        settle, si = self.finra.latest_short_interest()
        if settle is None:
            return []
        ev = short_interest_events(si, self.ticker_meta, float(cfg.get("change_threshold_pct", 0.25)) * 100,
                                   float(cfg.get("min_days_to_cover", 2.0)))
        public = datetime(settle.year, settle.month, settle.day, 22, tzinfo=timezone.utc) + timedelta(days=PUBLICATION_LAG_DAYS)
        public = min(public, datetime.now(timezone.utc))
        squeeze_dtc = float(cfg.get("squeeze_min_days_to_cover", 5))
        out = []
        for r in ev.iter_rows(named=True):
            up = r["chg"] > 0
            out.append(Signal(
                ticker=r["ticker"], strategy=STRATEGY, sub_type="short_interest",
                event_type=("short_build_high_dtc" if r["dtc"] >= squeeze_dtc else "short_build") if up else "short_cover",
                direction=Direction.BEAR if up else Direction.BULL,
                strength=min(100.0, 20 + min(40, abs(r["chg"]) / 2) + min(20, r["dtc"] * 2)), confidence=0.3,
                expected_horizon=20, event_time=datetime(settle.year, settle.month, settle.day, 21, tzinfo=timezone.utc),
                public_time=public, source="finra:short_interest",
                evidence=[f"https://www.finra.org/finra-data/browse-catalog/equity-short-interest/data"],
                meta={"change_pct": r["chg"], "days_to_cover": r["dtc"], "settlement": str(settle),
                      "short_qty": r.get("currentShortPositionQuantity"), "dedup_key": str(settle)},
            ))
        return out

    # ---------------------------------------------------------------- 6. ETF flows
    def _run_etf_flows(self) -> list[Signal]:
        cfg = self.subs.get("etf_flows", {})
        etfs = cfg.get("etfs", [])
        days = int(cfg.get("lookback_days", 20))
        end = date.today() - timedelta(days=1)
        while end.weekday() >= 5:
            end -= timedelta(days=1)
        start = end - timedelta(days=days)
        while start.weekday() >= 5:
            start -= timedelta(days=1)
        rows = []
        for etf in etfs:
            for d in (start, end):
                res = self.massive.get_json(f"/v3/reference/tickers/{etf}", {"date": d.isoformat()}, ttl=None).get("results", {})
                sh = res.get("share_class_shares_outstanding") or res.get("weighted_shares_outstanding")
                bars = self.massive.daily_bars(etf, d - timedelta(days=5), d)
                if sh and not bars.is_empty():
                    rows.append({"ticker": etf, "date": d, "shares": float(sh), "close": float(bars["close"][-1])})
        ev = etf_flow_events(pl.DataFrame(rows) if rows else pl.DataFrame(), float(cfg.get("min_flow_pct", 0.02)))
        out = []
        t = to_utc(end).replace(hour=22)
        for r in ev.iter_rows(named=True):
            inflow = r["flow_pct"] > 0
            out.append(Signal(
                ticker=r["ticker"], strategy=STRATEGY, sub_type="etf_flows",
                event_type="etf_inflow" if inflow else "etf_outflow",
                direction=Direction.BULL if inflow else Direction.BEAR,
                strength=min(100.0, 20 + abs(r["flow_pct"]) * 400), confidence=0.25, expected_horizon=20,
                event_time=t, public_time=t, source="massive:shares_outstanding",
                meta={"flow_pct": round(r["flow_pct"], 4), "flow_usd": round(r["flow_usd"]),
                      "from": str(r["start"]), "to": str(r["end"]), "dedup_key": str(end)},
            ))
        return out


def prices_loader_from_store(store) -> Callable[[int], pl.DataFrame]:
    def load(days: int) -> pl.DataFrame:
        return store.query(
            "SELECT ticker, date, open, high, low, close, volume, vwap FROM prices_daily "
            "WHERE date >= (SELECT max(date) FROM prices_daily) - ?::INTEGER", [int(days * 1.6)])
    return load


def accumulation_ranking(prices: pl.DataFrame, meta: dict[str, dict], window: int = 20) -> pl.DataFrame:
    """Ranking de acumulação para o universo negociável (líquido e com market cap)."""
    scored = accumulation_score(accumulation_metrics(prices, window))
    if scored.is_empty():
        return scored
    m = pl.DataFrame([{"ticker": t, "cap_bucket": v.get("cap_bucket"), "market_cap": v.get("market_cap"),
                       "sector": v.get("sector"), "liquid": v.get("liquid")} for t, v in meta.items()],
                     schema_overrides={"market_cap": pl.Float64})
    return (scored.join(m, on="ticker", how="inner")
            .filter(pl.col("liquid") & pl.col("cap_bucket").is_not_null())
            .sort("acc_score", descending=True))

