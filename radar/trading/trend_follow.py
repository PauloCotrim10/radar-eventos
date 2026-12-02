"""Seguimento de tendência (momentum) com médias móveis no gráfico de 4h — conta eToro DEMO.

Pedido do utilizador (2026-12-01): "o mercado subiu e não abriste nada; BE +18% num dia e +26% desde 25/11, ANT +30%:
com médias móveis teria dado para acompanhar a trend. Revê os pontos de entrada; a favor da trend podes aumentar o
risco; estamos em paper trading — arriscar para validação é agora."

Nenhuma das outras estratégias apanha isto (RSI < 24 compra quedas, a consolidação compra faixas paradas, o short de
gaps vende subidas). Esta entra em movimentos JÁ em curso:

1. CANDIDATAS (depois do fecho, 19:55 NY, e no arranque) — ações ordinárias líquidas (preço ≥ $5, volume ≥ $20M/dia,
   capitalização ≥ $2 mil milhões), com pelo menos 5 sessões (entram IPOs recentes, como a ANT), em impulso: fecho ≥ +10% acima do mínimo das últimas
   10 sessões, fecho acima da média de 5 sessões, e a camada de tendência diária NÃO em BAIXA. As 40 mais fortes
   (subida desde o mínimo × volume relativo) → `tf_armed`.
   Durante a sessão juntam-se as maiores subidas do dia (Massive gainers, ≥ +8%), se a Massive as der.
2. ENTRADA (dias úteis às 9:35, 10:35, 12:05, 13:35, 15:05 NY): a última barra de 4h COMPLETA fecha acima da MM11 de
   4h, a MM11 está a subir (vs 2 barras antes) e, se existir, o fecho está acima da MM20 de 4h → LONG imediatamente.
   (Barras de 1 h da Massive com pré/pós-mercado, ancoradas às 4:00 NY — as mesmas do RSI semanal.)
3. POSIÇÃO: risco **1%** do capital (o dobro das outras — a favor da tendência), 2x se a eToro permitir (senão 1x),
   stop MÓVEL 10%. Margem = 1% / (alav. × 10%) → 5% do capital a 2x. Uma posição por ticker; sem limite de posições
   além da caixa. Sai só pelo stop móvel (deixa correr a tendência).
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.technical.trend import allows as trend_allows
from radar.trading import diag, exposure
from radar.trading.etoro_util import margin_from_cash, tradable
from radar.trading.rsi_long import quote_ok, resample

log = get_logger("trading.trend_follow")
NY = ZoneInfo("America/New_York")
RISK_PCT, TRAIL_PCT = 0.005, 0.10   # 2026-12-02: risco 1% → 0,5% até a Tendência mostrar resultados ao vivo
CASH_RESERVE = 0.30                # 2026-12-02: a Tendência não usa os últimos 30% do capital (reserva para RSI e Short de gaps)
MIN_PRICE, MIN_ADV, MIN_SESSIONS, MIN_RUN, TOP_N, GAINER_MIN = 5.0, 20e6, 5, 0.10, 40, 8.0
MIN_CAP = 2e9                 # capitalização ≥ $2 mil milhões: empresas reais (BE, ANT), não micro caps em "pump"
MA_FAST, MA_SLOW = 11, 20
REQUIRE_STOCK_TREND = True    # 2026-12-02: só ações com tendência DIÁRIA de alta (config trend_follow.require_stock_trend)
CHECK_TIMES = [time(9, 35), time(10, 35), time(12, 5), time(13, 35), time(15, 5)]
LABEL = "eToro DEMO / VIRTUAL"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tf_armed (
    session DATE, ticker VARCHAR, close DOUBLE, run10 DOUBLE, rvol DOUBLE, adv20 DOUBLE, sessions INTEGER,
    trend VARCHAR, score DOUBLE, created_at TIMESTAMPTZ, PRIMARY KEY (session, ticker)
);
CREATE TABLE IF NOT EXISTS tf_trades (
    trade_id VARCHAR PRIMARY KEY, ticker VARCHAR, session DATE, origin VARCHAR, status VARCHAR,
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, ref_price DOUBLE, stop_price DOUBLE, ma11 DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, exit_date DATE, note VARCHAR, updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def usable_cash(cash: float, equity: float, reserve: float | None = None) -> float:
    """Caixa que a Tendência pode usar: a caixa livre menos a reserva (CASH_RESERVE × capital) — 2026-12-02."""
    r = CASH_RESERVE if reserve is None else reserve
    return max(0.0, float(cash) - r * float(equity))


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE tf_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ 1. candidatas
def candidates(daily: pl.DataFrame, trends: pl.DataFrame | None = None, caps: dict | None = None) -> pl.DataFrame:
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = daily.sort("ticker", "date").with_columns(
        n=by(pl.int_range(pl.len())) + 1,
        ma5=by(pl.col("close").rolling_mean(5)),
        low10=by(pl.col("low").rolling_min(10, min_samples=5)),
        adv20=by((pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=5)),
        vol20=by(pl.col("volume").shift(1).rolling_mean(20, min_samples=5)),
        **_daily_trend_cols(by))
    last = f.sort("date").group_by("ticker").last()
    c = last.with_columns(run10=pl.col("close") / pl.col("low10") - 1, rvol=pl.col("volume") / pl.col("vol20")).filter(
        (pl.col("n") >= MIN_SESSIONS) & (pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= MIN_ADV)
        & (pl.col("run10") >= MIN_RUN) & (pl.col("close") > pl.col("ma5")))
    if REQUIRE_STOCK_TREND:
        c = c.filter(_daily_ok())                                        # tendência DIÁRIA da própria ação
    if caps is not None:
        c = c.filter(pl.col("ticker").replace_strict(caps, default=0.0, return_dtype=pl.Float64) >= MIN_CAP)
    if trends is not None and not trends.is_empty():
        c = c.join(trends.select("ticker", "trend"), on="ticker", how="left")
    else:
        c = c.with_columns(trend=pl.lit(None, pl.Utf8))
    c = c.filter(pl.col("trend").fill_null("LATERAL") != "BAIXA")       # "trend is your friend"
    c = c.with_columns(score=pl.col("run10") * pl.col("rvol").fill_null(1.0).clip(0.5, 5.0))
    return c.sort("score", descending=True).head(TOP_N).select(
        "ticker", "date", "close", "run10", "rvol", "adv20", pl.col("n").alias("sessions"), "trend", "score")


def _daily_trend_cols(by) -> dict:
    return {"ma20d": by(pl.col("close").rolling_mean(20)),
            "ma20d_p": by(pl.col("close").rolling_mean(20).shift(5)),
            "ma50d": by(pl.col("close").rolling_mean(50))}


def _daily_ok() -> pl.Expr:
    """"Trend is your friend" na escala DIÁRIA da própria ação (2026-12-02): fecho > MM20, MM20 a subir (vs 5 sessões)
    e fecho > MM50. Sem histórico para a MM20 (IPOs recentes, como a ANT) não bloqueia; sem MM50 só exige a MM20."""
    m20 = (pl.col("close") > pl.col("ma20d")) & (pl.col("ma20d") > pl.col("ma20d_p").fill_null(pl.col("ma20d") - 1))
    return pl.col("ma20d").is_null() | (m20 & (pl.col("ma50d").is_null() | (pl.col("close") > pl.col("ma50d"))))


def debug_rank(daily: pl.DataFrame, armed: set[str], trends: pl.DataFrame | None = None, caps: dict | None = None,
               top: int = 80) -> pl.DataFrame:
    """As `top` ações com maior subida desde o mínimo de 10 sessões, com o motivo de estarem ou não em vigilância."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = daily.sort("ticker", "date").with_columns(
        n=by(pl.int_range(pl.len())) + 1, ma5=by(pl.col("close").rolling_mean(5)),
        low10=by(pl.col("low").rolling_min(10, min_samples=5)),
        adv20=by((pl.col("close") * pl.col("volume")).rolling_mean(20, min_samples=5)),
        vol20=by(pl.col("volume").shift(1).rolling_mean(20, min_samples=5)), **_daily_trend_cols(by))
    c = f.sort("date").group_by("ticker").last().with_columns(
        run10=pl.col("close") / pl.col("low10") - 1, rvol=pl.col("volume") / pl.col("vol20"))
    c = c.filter((pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= 5e6) & pl.col("run10").is_not_null())
    c = c.sort("run10", descending=True).head(top)
    cap = pl.col("ticker").replace_strict(caps or {}, default=None, return_dtype=pl.Float64)
    c = c.with_columns(cap=cap)
    if trends is not None and not trends.is_empty():
        c = c.join(trends.select("ticker", "trend"), on="ticker", how="left")
    else:
        c = c.with_columns(trend=pl.lit(None, pl.Utf8))
    c = c.with_columns(armed=pl.col("ticker").is_in(list(armed)))
    reason = diag.first_fail([
        (pl.col("n") >= MIN_SESSIONS, f"menos de {MIN_SESSIONS} sessões"),
        (pl.col("adv20") >= MIN_ADV, "volume < $20M/dia"),
        (pl.col("cap").fill_null(0) >= MIN_CAP, "capitalização < $2 mil M (ou desconhecida)"),
        (pl.col("run10") >= MIN_RUN, "subida < 10% desde o mínimo de 10 sessões"),
        (pl.col("close") > pl.col("ma5"), "fecho abaixo da MM5"),
        (_daily_ok() | pl.lit(not REQUIRE_STOCK_TREND), "ação sem tendência diária de alta (MM20 a subir, > MM20 e MM50)"),
        (pl.col("trend").fill_null("LATERAL") != "BAIXA", "tendência diária em BAIXA"),
        (pl.col("armed"), f"fora do top {TOP_N} ou fora da eToro"),
    ], "em vigilância")
    return c.with_columns(reason=reason).select("ticker", "armed", "reason", "close", "run10", "rvol", "adv20", "cap",
                                                pl.col("n").alias("sessions"), "trend")


def arm(store, cand: pl.DataFrame, session: date) -> pl.DataFrame:
    ensure(store)
    store.execute("DELETE FROM tf_armed WHERE session = ?", [session])
    if cand.is_empty():
        return cand
    store.upsert_df("tf_armed", cand.drop("date").with_columns(
        session=pl.lit(session), created_at=pl.lit(datetime.now(timezone.utc))))
    return cand


# ------------------------------------------------------------------------------------------ 2. gatilho de 4h
def trigger_4h(hourly: pl.DataFrame, now: datetime) -> tuple[bool, float | None, float | None]:
    """(sinal, último fecho de 4h completo, MM11) — fecho > MM11, MM11 a subir e fecho > MM20 (se existir)."""
    b = resample(hourly, 4)
    b = b.filter(pl.col("end").dt.convert_time_zone("UTC") <= now.astimezone(timezone.utc))
    if b.height < MA_FAST + 2:
        return False, None, None
    b = b.with_columns(ma11=pl.col("close").rolling_mean(MA_FAST), ma20=pl.col("close").rolling_mean(MA_SLOW))
    last, prev2 = b.row(-1, named=True), b.row(-3, named=True)
    ok = (last["close"] > last["ma11"] and prev2["ma11"] is not None and last["ma11"] > prev2["ma11"]
          and (last["ma20"] is None or last["close"] > last["ma20"]))
    return bool(ok), float(last["close"]), float(last["ma11"])


def check(store, client, hourly_fn, gainers_fn=None, now: datetime | None = None, notify=None,
          market=None, sectors: dict | None = None) -> list[dict]:
    """market: Regime do SPY (radar.trading.market_regime) — sem mercado em ALTA e dia positivo, não abre longs."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    if market is not None:
        mok, mwhy = market.allows("long")
        if not mok:
            diag.log_check(store, "tendencia", "SPY", "mercado bloqueia", mwhy)
            log.info("tf_market_blocked", why=mwhy)
            return []
    session = now.astimezone(NY).date()
    last_s = store.one("SELECT max(session) FROM tf_armed")[0]
    armed = store.query("SELECT ticker, trend FROM tf_armed WHERE session = ?", [last_s]) if last_s else \
        pl.DataFrame(schema={"ticker": pl.Utf8, "trend": pl.Utf8})
    names = {t: "lista" for t in armed["ticker"].to_list()}
    trends = dict(zip(armed["ticker"], armed["trend"]))
    if gainers_fn is not None:
        try:
            for t in gainers_fn():
                names.setdefault(t, "maiores subidas do dia")
        except Exception as exc:  # noqa: BLE001
            log.info("tf_gainers_unavailable", error=str(exc)[:120])
    busy = set(store.query("SELECT ticker FROM tf_trades WHERE status IN ('submitted', 'open') OR session = ?",
                           [session])["ticker"])
    todo = [t for t in names if t not in busy]
    if not todo:
        return []
    ways = tradable(client, todo)                                   # inexistentes na eToro → passa ao próximo
    p = client.portfolio()
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) + float(p.get("unrealizedPnL") or 0)
    cash = usable_cash(cash, eq)                                    # reserva para as outras estratégias
    groups = exposure.open_groups(store, sectors)
    out = []
    for t in todo:
        if "long" not in ways.get(t, {}):
            diag.log_check(store, "tendencia", t, "fora", "não existe / sem long na eToro")
            continue
        if not trend_allows(trends.get(t), "long"):
            diag.log_check(store, "tendencia", t, "bloqueada", f"tendência diária {trends.get(t)}")
            continue
        gok, gname = exposure.allows(t, groups, sectors)
        if not gok:
            diag.log_check(store, "tendencia", t, "bloqueada", gname)
            continue
        ok, c4, ma11 = trigger_4h(hourly_fn(t), now)
        if not ok:
            diag.log_check(store, "tendencia", t, "à espera",
                           "sem barras de 4h suficientes" if c4 is None else
                           f"4h: fecho ${c4:.2f} vs MM11 ${ma11:.2f} — {'abaixo da MM11' if c4 <= ma11 else 'MM11 não está a subir / abaixo da MM20'}")
            continue
        lev, settle = ways[t]["long"]
        amount = margin_from_cash(cash, RISK_PCT, lev, TRAIL_PCT)          # % sobre a caixa disponível
        if not amount:
            log.info("tf_no_cash", ticker=t)
            diag.log_check(store, "tendencia", t, "bloqueada", "caixa disponível abaixo do mínimo de ordem")
            break
        iid = client.instrument_id(t)
        q = client.rates([iid]).get(iid) or {}
        px = quote_ok(q, now)                                       # cotação recente e spread ≤ 0,5%
        if not px:
            diag.log_check(store, "tendencia", t, "à espera", "cotação da eToro velha ou spread > 0,5%")
            continue
        stop = round(px * (1 - TRAIL_PCT), 4)
        tid = f"tf|{t}|{session}"
        try:
            res = client.open_position(iid, "long", amount, lev, stop, request_id=tid, trailing=True,
                                       settlement=settle) or {}
        except Exception as exc:  # noqa: BLE001 — uma ordem recusada não pára as outras
            log.warning("tf_order_failed", ticker=t, error=str(exc)[:200])
            store.upsert_df("tf_trades", pl.DataFrame([{"trade_id": tid, "ticker": t, "session": session,
                                                        "origin": names[t], "status": "rejected",
                                                        "note": str(exc)[:200], "updated_at": datetime.now(timezone.utc)}]))
            diag.log_check(store, "tendencia", t, "recusada", str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — LONG {t} (tendência) recusado pela eToro: {str(exc)[:150]}")
            continue
        diag.log_check(store, "tendencia", t, "ENTROU", f"long a ~${px:.2f}, {lev}x, stop móvel 10% ({names[t]})"
                       + (f"; {market.describe()}" if market is not None else ""))
        oid = res.get("orderId")
        store.upsert_df("tf_trades", pl.DataFrame([{
            "trade_id": tid, "ticker": t, "session": session, "origin": names[t], "status": "submitted",
            "instrument_id": iid, "amount": amount, "leverage": lev, "ref_price": px, "stop_price": stop, "ma11": ma11,
            "entry_order_id": str(oid) if oid else None, "updated_at": datetime.now(timezone.utc)}]))
        cash -= amount
        if gname:
            groups[gname] += 1
        out.append({"ticker": t, "amount": amount, "ref_price": px, "stop": stop, "lev": lev})
        if notify:
            notify(f"🚀 <b>{LABEL}</b> — LONG {t} (tendência: 4h acima da MM11 ${ma11:.2f} e a subir; {names[t]}), "
                   f"{lev}x{' (ação real)' if settle == 'real' else ''}: margem ${amount:,.0f} (exposição "
                   f"${amount * lev:,.0f}) @ ~${px:.2f}, stop MÓVEL 10% (início ${stop:.2f}; risco ≈ {RISK_PCT:.1%} da caixa).")
    return out


def reconcile(store, client, notify=None) -> None:
    ensure(store)
    for r in store.query("SELECT * FROM tf_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID")
            continue
        o = client.order_lookup(r["entry_order_id"]) or {}
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            od = ex.get("openingData") or {}
            _upd(store, r["trade_id"], status="open", position_id=str(ex.get("positionId")),
                 entry_fill=float(od.get("avgPrice") or 0) or r["ref_price"])
        elif sid in (4, 7, 8, 10):
            note = (o.get("status") or {}).get("errorMessage") or "rejeitada"
            _upd(store, r["trade_id"], status="rejected", note=note)
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — ordem LONG {r['ticker']} (tendência) rejeitada: {note}")
    positions = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM tf_trades WHERE status = 'open'").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in positions:
            _upd(store, r["trade_id"], status="stopped", exit_date=date.today(), note="saída pelo stop móvel")
            if notify:
                notify(f"⚪ <b>{LABEL}</b> — {r['ticker']} (tendência) fechada pelo stop móvel de 10%.")


# ------------------------------------------------------------------------------------------ 4. ativos 24/7 (velas eToro)
def trigger_bars(b4: pl.DataFrame, b8: pl.DataFrame, now: datetime) -> tuple[bool, str]:
    """Ativos 24/7: vela de 4h completa acima da MM11 a subir E vela de 8h acima da MM20 a subir (tendência maior)."""
    nu = now.astimezone(timezone.utc)
    b4 = b4.filter(pl.col("end") <= nu).with_columns(ma=pl.col("close").rolling_mean(MA_FAST)).drop_nulls("ma")
    b8 = b8.filter(pl.col("end") <= nu).with_columns(ma=pl.col("close").rolling_mean(MA_SLOW)).drop_nulls("ma")
    if b4.height < 3 or b8.height < 3:
        return False, "velas insuficientes"
    l4, p4, l8, p8 = b4.row(-1, named=True), b4.row(-3, named=True), b8.row(-1, named=True), b8.row(-3, named=True)
    txt = f"4h {l4['close']:.2f} vs MM11 {l4['ma']:.2f}; 8h {l8['close']:.2f} vs MM20 {l8['ma']:.2f}"
    if not (l4["close"] > l4["ma"] and l4["ma"] > p4["ma"]):
        return False, txt + " — 4h abaixo da MM11 ou MM11 a descer"
    if not (l8["close"] > l8["ma"] and l8["ma"] > p8["ma"]):
        return False, txt + " — tendência de 8h não confirma (abaixo da MM20 ou a descer)"
    return True, txt


def daily_trend_ok(closes: list[float] | None) -> tuple[bool, str]:
    """"Trend is your friend" na escala DIÁRIA (2026-12-02: a 1.ª ronda 24/7 comprou ressaltos de 4h/8h dentro de
    quedas diárias — prata de $67 para $43, BTC de $87k para $60k). Exige fecho > MM20 a subir (5 dias) e > MM50."""
    if not closes or len(closes) < 50:
        return True, "sem histórico diário suficiente (filtro ignorado)"
    c = closes[-1]
    m20, m20p, m50 = sum(closes[-20:]) / 20, sum(closes[-25:-5]) / 20, sum(closes[-50:]) / 50
    txt = f"diário {c:.2f} vs MM20 {m20:.2f} / MM50 {m50:.2f}"
    if c <= m20 or m20 <= m20p:
        return False, txt + " — abaixo da MM20 diária ou MM20 a descer"
    if c <= m50:
        return False, txt + " — abaixo da MM50 diária"
    return True, txt


def check_247(store, client, symbols: list[str], bars_fn, now: datetime | None = None, notify=None,
              daily_fn=None, market=None, sectors: dict | None = None) -> list[dict]:
    """Ouro, prata, cripto, índices… (decisão do utilizador 2026-12-01): mesma regra de tendência, 24 h por dia.
    daily_fn(t) → fechos diários: só entra se a tendência DIÁRIA também for de alta (daily_trend_ok)."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if market is not None:                                   # regra do SPY também nos 24/7 (2026-12-02)
        mok, mwhy = market.allows("long")
        if not mok:
            diag.log_check(store, "tendencia_247", "SPY", "mercado bloqueia", mwhy)
            return []
    day = now.astimezone(timezone.utc).date()
    busy = set(store.query("SELECT ticker FROM tf_trades WHERE status IN ('submitted', 'open')")["ticker"])
    ways = tradable(client, [s for s in symbols if s not in busy])
    p = client.portfolio()
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) + float(p.get("unrealizedPnL") or 0)
    cash = usable_cash(cash, eq)                                    # reserva para as outras estratégias
    groups = exposure.open_groups(store, sectors)
    out = []
    for t in symbols:
        if t in busy:
            diag.log_check(store, "tendencia_247", t, "em posição", "já tem posição aberta")
            continue
        if "long" not in ways.get(t, {}):
            diag.log_check(store, "tendencia_247", t, "fora", "não existe / sem long na eToro")
            continue
        gok, gname = exposure.allows(t, groups)
        if not gok:
            diag.log_check(store, "tendencia_247", t, "bloqueada", gname)
            continue
        bars = bars_fn(t)
        if not bars:
            diag.log_check(store, "tendencia_247", t, "à espera", "sem velas da eToro")
            continue
        ok, why = trigger_bars(bars[0], bars[1], now)
        if not ok:
            diag.log_check(store, "tendencia_247", t, "à espera", why)
            continue
        if daily_fn is not None:
            dok, dwhy = daily_trend_ok(daily_fn(t))
            if not dok:
                diag.log_check(store, "tendencia_247", t, "à espera", f"{why}; tendência diária contra: {dwhy}")
                continue
            why = f"{why}; {dwhy}"
        lev, settle = ways[t]["long"]
        amount = margin_from_cash(cash, RISK_PCT, lev, TRAIL_PCT)          # % sobre a caixa disponível
        if not amount:
            diag.log_check(store, "tendencia_247", t, "bloqueada", "caixa disponível abaixo do mínimo de ordem")
            break
        iid = client.instrument_id(t)
        px = quote_ok(client.rates([iid]).get(iid) or {}, now)
        if not px:
            diag.log_check(store, "tendencia_247", t, "à espera", "cotação velha ou spread > 0,5% (mercado fechado?)")
            continue
        stop = round(px * (1 - TRAIL_PCT), 4)
        tid = f"tf|{t}|{day}"
        try:
            res = client.open_position(iid, "long", amount, lev, stop, request_id=tid, trailing=True,
                                       settlement=settle) or {}
        except Exception as exc:  # noqa: BLE001
            diag.log_check(store, "tendencia_247", t, "recusada", str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — LONG {t} (tendência 24/7) recusado pela eToro: {str(exc)[:150]}")
            continue
        store.upsert_df("tf_trades", pl.DataFrame([{
            "trade_id": tid, "ticker": t, "session": day, "origin": "24/7", "status": "submitted", "instrument_id": iid,
            "amount": amount, "leverage": lev, "ref_price": px, "stop_price": stop,
            "entry_order_id": str(res.get("orderId")) if res.get("orderId") else None,
            "updated_at": datetime.now(timezone.utc)}]))
        cash -= amount
        if gname:
            groups[gname] += 1
        diag.log_check(store, "tendencia_247", t, "ENTROU", f"long a ~{px:.2f}, {lev}x, stop móvel 10% — {why}")
        out.append({"ticker": t, "amount": amount, "ref_price": px})
        if notify:
            notify(f"🚀 <b>{LABEL}</b> — LONG {t} (tendência 24/7: {why}), {lev}x: margem ${amount:,.0f} "
                   f"(exposição ${amount * lev:,.0f}) @ ~{px:.2f}, stop MÓVEL 10% (risco ≈ {RISK_PCT:.1%} da caixa).")
    return out
