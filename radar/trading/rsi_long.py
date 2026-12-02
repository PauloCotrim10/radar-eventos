"""RSI semanal baixo → long em 2 pernas na conta eToro DEMO (decisões do utilizador, 2026-11-29).

DEMO / VIRTUAL — NÃO É DINHEIRO REAL. Só usa o cliente `EtoroDemo` (recusa qualquer caminho sem /demo/).

Objetivo do utilizador: muitas posições pequenas que apanhem movimentos muito grandes (semanas, meses, anos).

1. ARMAR (scan semanal, sexta 23:50 / sábado 10:00 Lisboa): ações líquidas com RSI(14) semanal < 24 numa semana
   completa ficam armadas durante ARM_WEEKS semanas (`rsi_armed`). Suspeitas de cisão (queda de um dia ≤ −35%)
   não são armadas.
2. ENTRADA (perna 1): o fecho de uma barra de 4h cruza para CIMA da média simples de 11 barras de 4h (MM11).
3. DOBRAR (perna 2, uma vez por setup, só com a perna 1 aberta): o fecho de uma barra de 8h cruza para CIMA da MM20
   de 8h → segunda posição do mesmo tamanho.
   Barras de 4h/8h feitas a partir de barras de 1 hora da Massive com pré e pós-mercado, ancoradas às 4:00 de NY
   (4h: 4–8, 8–12, 12–16, 16–20; 8h: 4–12, 12–20). Só barras COMPLETAS contam.
4. Cada perna: long CFD 2x (se a eToro não permitir 2x → 1x, CFD ou ação real; radar/trading/etoro_util.py), stop
   −10% do seu preço de entrada (stopLossRate na eToro), risco 0,5% do capital (margem 2,5% a 2x, 5% a 1x).
   Tickers que não existem na eToro não são armados nem tentados ("move on"). Sem limite de posições — só a caixa disponível (crédito da conta Demo) limita.
   Stop MÓVEL de 10% (trailing na eToro; decisão 2026-11-29). Break-even: com +10% desde a entrada da perna o stop
   passa a partir do preço de entrada e continua móvel (PATCH /api/v2/trading/demo/positions/{id}).
   Sem saída por tempo nem por RSI: as posições correm até ao stop (decisão: apanhar movimentos de meses/anos).
5. Verificações (decisão do utilizador 2026-11-30: a eToro negoceia fora de horas → usar pré/pós-mercado):
   ações dos EUA logo depois de cada barra de 4h fechar — 8:05, 12:05, 16:05 e 20:05 NY — e às 9:35 (abertura);
   ordens das 4:00 às 20:00 NY, só com cotação eToro FRESCA (≤ MAX_QUOTE_AGE_S) e spread ≤ 0,5%.
   Reconciliação de hora a hora, todos os dias; Telegram em cada abertura, rejeição e stop.

ATIVOS 24/7 (decisão do utilizador 2026-11-30): cripto, ouro/prata/platina, petróleo/gás e índices (CFD da eToro).
   Mesma regra (RSI semanal < 24 arma 8 semanas; MM11 4h entra; MM20 8h dobra; 2x; stop móvel 10%; 0,5% por perna),
   mas TUDO com as velas da própria eToro (o preço a que se negoceia): semanas da eToro (domingo 22:00 UTC → domingo),
   barras de 4h às 0/4/8/12/16/20 UTC e de 8h às 0/8/16 UTC (24 h por dia, sem âncora às 4:00 NY).
   Verificação de 4 em 4 h (:05 UTC), todos os dias; mercados fechados (fim de semana dos índices/metais) ficam de fora
   pela cotação velha. asset_class = '247' em rsi_armed / rsi_trades (família à parte no painel).
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import NYSE_HOLIDAYS, us_extended_open
from radar.trading import diag
from radar.trading.etoro_util import margin_from_cash, tradable

log = get_logger("trading.rsi_long")
NY = ZoneInfo("America/New_York")
LEVERAGE, STOP_PCT, RISK_PCT = 2, 0.10, 0.005
ARM_RSI, ARM_WEEKS = 24.0, 8
MA4, MA8, CROSS_LOOKBACK = 11, 20, 2      # cruzamento numa das 2 últimas barras completas (cobre o intervalo entre checks)
CASH_BUFFER = 0.02                        # deixar 2% do capital em caixa
BE_TRIGGER = 0.04                         # +4% no preço → stop para a entrada (regra geral do utilizador 2026-12-02; era 5%)
LABEL = "eToro DEMO / VIRTUAL"
MAX_QUOTE_AGE_S = 300                     # cotação da eToro mais velha do que isto → sem entrada (mercado fechado)
MAX_SPREAD = 0.005                        # spread > 0,5% → sem entrada (política: max_spread_pct)
STOCK, A247 = "stock", "247"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rsi_armed (
    ticker VARCHAR, arm_week DATE, rsi_w DOUBLE, close DOUBLE, expires DATE, created_at TIMESTAMPTZ,
    PRIMARY KEY (ticker, arm_week)
);
CREATE TABLE IF NOT EXISTS rsi_trades (
    trade_id VARCHAR PRIMARY KEY,      -- hash(ticker, semana do sinal[, perna])
    ticker VARCHAR, signal_week DATE, rsi_w DOUBLE, signal_close DOUBLE, for_open DATE,
    status VARCHAR,                    -- submitted | open | stopped | closing | closed | rejected | skipped
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, ref_price DOUBLE, stop_price DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, entry_date DATE,
    exit_order_id VARCHAR, exit_ref_price DOUBLE, exit_date DATE, pnl DOUBLE, ret DOUBLE,
    note VARCHAR, updated_at TIMESTAMPTZ
);
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS leg INTEGER;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS setup_id VARCHAR;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS trigger VARCHAR;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS be_moved_at TIMESTAMPTZ;   -- stop passado para break-even
ALTER TABLE rsi_armed ADD COLUMN IF NOT EXISTS asset_class VARCHAR;          -- 'stock' (NULL = antigo) | '247'
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS asset_class VARCHAR;
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def setup_id(ticker: str, arm_week: date) -> str:
    return hashlib.sha256(f"rsi_long|{ticker}|{arm_week}".encode()).hexdigest()[:16]


def leg_id(setup: str, leg: int) -> str:
    return f"{setup}-{leg}"


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    sets = ", ".join(f"{k} = ?" for k in kw)
    store.execute(f"UPDATE rsi_trades SET {sets} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ 1. armar
def arm(store, weekly: pl.DataFrame, suspects: set[str], asset_class: str = STOCK) -> list[dict]:
    """weekly: ticker, week_end, rsi_w, close (última semana completa e anteriores). Arma RSI < 24."""
    ensure(store)
    last = weekly["week_end"].max()
    c = weekly.filter((pl.col("week_end") == last) & (pl.col("rsi_w") < ARM_RSI) & ~pl.col("ticker").is_in(list(suspects)))
    rows = [{"ticker": r["ticker"], "arm_week": r["week_end"], "rsi_w": float(r["rsi_w"]), "close": float(r["close"]),
             "expires": r["week_end"] + timedelta(weeks=ARM_WEEKS), "created_at": datetime.now(timezone.utc),
             "asset_class": asset_class}
            for r in c.iter_rows(named=True)]
    if rows:
        store.upsert_df("rsi_armed", pl.DataFrame(rows))
    return rows


def armed_now(store, today: date) -> pl.DataFrame:
    """Setup mais recente de cada ticker ainda dentro do prazo."""
    ensure(store)
    a = store.query("SELECT * FROM rsi_armed WHERE expires >= ?", [today])
    if a.is_empty():
        return a
    return a.sort("arm_week").group_by("ticker").last()


# ------------------------------------------------------------------------------------------ 2. barras 4h / 8h
def resample(hourly: pl.DataFrame, hours: int) -> pl.DataFrame:
    """hourly: ts (America/New_York), open, high, low, close, volume — barras de 1 h com horário alargado.
    Barras de `hours` horas ancoradas às 4:00 NY dentro de cada dia (4h: 4/8/12/16; 8h: 4/12)."""
    h = hourly.with_columns(d=pl.col("ts").dt.date(), hr=pl.col("ts").dt.hour()).filter(
        (pl.col("hr") >= 4) & (pl.col("hr") < 20))
    h = h.with_columns(slot=((pl.col("hr") - 4) // hours))
    b = h.sort("ts").group_by("d", "slot", maintain_order=True).agg(
        pl.col("open").first(), pl.col("high").max(), pl.col("low").min(), pl.col("close").last(),
        pl.col("volume").sum())
    return b.with_columns(
        start=pl.col("d").cast(pl.Datetime("us")).dt.replace_time_zone(str(NY)) + pl.duration(hours=4)
        + pl.duration(hours=pl.col("slot") * hours)).with_columns(
        end=pl.col("start") + pl.duration(hours=hours)).sort("start").drop("slot")


def crossed_up(bars: pl.DataFrame, n: int, now: datetime, lookback: int = CROSS_LOOKBACK) -> tuple[bool, float | None]:
    """Fecho de uma das `lookback` últimas barras COMPLETAS (end ≤ now) cruzou para cima da SMA(n); e o último fecho
    completo continua acima. Devolve (sinal, último fecho)."""
    now_utc = now.astimezone(timezone.utc)
    b = bars.filter(pl.col("end").dt.convert_time_zone("UTC") <= now_utc).with_columns(ma=pl.col("close").rolling_mean(n))
    b = b.with_columns(above=pl.col("close") > pl.col("ma"))
    b = b.drop_nulls("ma")
    if b.height < lookback + 1:
        return False, None
    ab = b["above"].to_list()
    last = ab[-1]
    cross = any(ab[-i] and not ab[-i - 1] for i in range(1, lookback + 1))
    return bool(last and cross), float(b["close"][-1])


def fetch_hourly(massive, ticker: str, start: date, end: date) -> pl.DataFrame:
    rows, url = [], f"/v2/aggs/ticker/{ticker}/range/1/hour/{start}/{end}"
    params: dict | None = {"limit": 50000, "adjusted": "true", "sort": "asc"}
    while url:
        js = massive.get_json(url, params, ttl=0) or {}
        rows += js.get("results") or []
        url, params = js.get("next_url"), None
    if not rows:
        return pl.DataFrame(schema={"ts": pl.Datetime("ms", str(NY)), "open": pl.Float64, "high": pl.Float64,
                                    "low": pl.Float64, "close": pl.Float64, "volume": pl.Float64})
    return pl.DataFrame(rows).select(
        ts=pl.from_epoch(pl.col("t"), time_unit="ms").dt.replace_time_zone("UTC").dt.convert_time_zone(str(NY)),
        open=pl.col("o").cast(pl.Float64), high=pl.col("h").cast(pl.Float64), low=pl.col("l").cast(pl.Float64),
        close=pl.col("c").cast(pl.Float64), volume=pl.col("v").cast(pl.Float64))


# ------------------------------------------------------------------------------------------ 2b. ativos 24/7 (velas eToro)
def candles_df(rows: list[dict], hours: int) -> pl.DataFrame:
    """Velas da eToro → start/end (UTC), open, high, low, close."""
    schema = {"start": pl.Datetime("us", "UTC"), "end": pl.Datetime("us", "UTC"), "open": pl.Float64,
              "high": pl.Float64, "low": pl.Float64, "close": pl.Float64}
    if not rows:
        return pl.DataFrame(schema=schema)
    df = pl.DataFrame([{"start": str(r["fromDate"])[:19], "open": r.get("open"), "high": r.get("high"),
                        "low": r.get("low"), "close": r.get("close")} for r in rows])
    df = df.with_columns(start=pl.col("start").str.to_datetime("%Y-%m-%dT%H:%M:%S", time_unit="us")
                         .dt.replace_time_zone("UTC"),
                         **{c: pl.col(c).cast(pl.Float64) for c in ("open", "high", "low", "close")})
    df = df.unique("start", keep="last").sort("start").with_columns(end=pl.col("start") + pl.duration(hours=hours))
    return df.select(list(schema))


def to_8h(b4: pl.DataFrame) -> pl.DataFrame:
    """Barras de 8h (0/8/16 UTC) a partir das de 4h; end = início + 8h (só conta quando já passou)."""
    if b4.is_empty():
        return b4
    g = b4.with_columns(s8=pl.col("start").dt.truncate("8h")).group_by("s8", maintain_order=True).agg(
        pl.col("open").first(), pl.col("high").max(), pl.col("low").min(), pl.col("close").last())
    return g.rename({"s8": "start"}).with_columns(end=pl.col("start") + pl.duration(hours=8)).sort("start").select(
        "start", "end", "open", "high", "low", "close")


def bars_247(client, symbol: str, count: int = 240) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    """(barras 4h, barras 8h) de um ativo 24/7 com as velas da eToro (~40 dias)."""
    iid = client.instrument_id(symbol)
    if not iid:
        return None
    b4 = candles_df(client.candles(iid, "FourHours", count), 4)
    return b4, to_8h(b4)


def weekly_247(client, symbols: list[str], now: datetime, count: int = 260) -> pl.DataFrame:
    """ticker, week_end, close, rsi_w — só semanas eToro COMPLETAS (fim ≤ agora); RSI de Wilder 14."""
    from radar.technical.rsi_weekly import add_rsi
    frames = []
    for sym in symbols:
        iid = client.instrument_id(sym)
        if not iid:
            continue
        w = candles_df(client.candles(iid, "OneWeek", count), 24 * 7)
        w = w.filter(pl.col("end") <= now.astimezone(timezone.utc))
        if w.height:
            frames.append(w.select(ticker=pl.lit(sym), week_end=pl.col("end").dt.date(), close="close"))
    if not frames:
        return pl.DataFrame(schema={"ticker": pl.Utf8, "week_end": pl.Date, "close": pl.Float64, "rsi_w": pl.Float64})
    return add_rsi(pl.concat(frames).sort("ticker", "week_end"))


def scan_247(store, client, symbols: list[str], now: datetime | None = None) -> tuple[pl.DataFrame, list[dict]]:
    """Última semana completa de cada ativo 24/7 (todos, para o resumo) e os que ficaram armados (RSI < 24)."""
    now = now or datetime.now(timezone.utc)
    w = weekly_247(client, symbols, now)
    if w.is_empty():
        return w, []
    last = w.drop_nulls("rsi_w").sort("week_end").group_by("ticker").last().sort("rsi_w")
    ok = {t for t, ways in tradable(client, last["ticker"].to_list()).items() if "long" in ways}
    c = last.filter((pl.col("rsi_w") < ARM_RSI) & pl.col("ticker").is_in(list(ok)))
    rows: list[dict] = []
    for _, g in c.group_by("week_end"):          # arm() usa a semana mais recente de cada grupo
        rows += arm(store, g, set(), asset_class=A247)
    return last, rows


def quote_ok(q: dict, now: datetime, max_age_s: float = MAX_QUOTE_AGE_S, max_spread: float = MAX_SPREAD) -> float | None:
    """Preço de compra (ask) se a cotação da eToro é fresca e o spread aceitável; senão None (mercado fechado)."""
    px = q.get("ask") or q.get("lastExecution")
    ts = str(q.get("date") or "")
    if not px or len(ts) < 19:
        return None
    try:
        t = datetime.fromisoformat(ts[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if abs((now.astimezone(timezone.utc) - t).total_seconds()) > max_age_s:
        return None
    bid, ask = q.get("bid"), q.get("ask")
    if bid and ask and float(ask) > 0 and (float(ask) - float(bid)) / float(ask) > max_spread:
        return None
    return float(px)


# ------------------------------------------------------------------------------------------ 3. eToro
def long_allowed(client, symbols: list[str]) -> set[str]:
    ok = set()
    for s, e in client.eligibility(symbols).items():
        if not e.get("allowOpenPosition"):
            continue
        for lc in e.get("leverageConfigs") or []:
            if str(lc.get("direction", "")).lower() == "long" and str(lc.get("settlementType", "")).lower() == "cfd" \
                    and LEVERAGE in (lc.get("leverageValues") or []):
                ok.add(s)
    return ok


def account(client) -> tuple[float, float]:
    """(capital total, caixa disponível) da conta Demo."""
    p = client.portfolio()
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) + float(p.get("unrealizedPnL") or 0)
    return eq, cash


def _open_leg(store, client, *, ticker, setup, leg, arm_row, eq, cash, today, trigger, notify,
              lev: int = LEVERAGE, settle: str = "cfd", now: datetime | None = None,
              asset_class: str = STOCK) -> dict | None:
    tid = leg_id(setup, leg)
    if store.one("SELECT 1 FROM rsi_trades WHERE trade_id = ?", [tid]):
        return None
    amount = margin_from_cash(cash, RISK_PCT, lev, STOP_PCT)        # perda no stop = 0,5% da caixa disponível
    if not amount:
        log.info("rsi_long_no_cash", ticker=ticker, leg=leg, cash=cash)
        return {"skip": "cash"}
    iid = client.instrument_id(ticker)
    q = (client.rates([iid]).get(iid) or {}) if iid else {}
    px = quote_ok(q, now or datetime.now(timezone.utc)) if iid else None
    if not px:
        return None                                                   # cotação velha / spread largo: tenta na próxima
    stop = round(px * (1 - STOP_PCT), 4)
    res = client.open_position(iid, "long", amount, lev, stop, request_id=tid, settlement=settle, trailing=True) or {}
    oid = res.get("orderId")
    store.upsert_df("rsi_trades", pl.DataFrame([{
        "trade_id": tid, "setup_id": setup, "leg": leg, "trigger": trigger, "ticker": ticker,
        "signal_week": arm_row["arm_week"], "rsi_w": float(arm_row["rsi_w"]), "signal_close": float(arm_row["close"]),
        "for_open": today, "status": "submitted", "instrument_id": iid, "amount": amount, "leverage": lev,
        "ref_price": px, "stop_price": stop, "entry_order_id": str(oid) if oid else None, "entry_date": today,
        "updated_at": datetime.now(timezone.utc), "asset_class": asset_class}]))
    if notify:
        notify(f"🟢 <b>{LABEL}</b> — LONG {ticker}{' (24/7)' if asset_class == A247 else ''} perna {leg} ({trigger}), {lev}x{' (ação real)' if settle == 'real' else ''}: "
               f"margem ${amount:,.0f} (exposição ${amount * lev:,.0f}) @ ~${px:.2f}, stop MÓVEL 10% (início ${stop:.2f}; perda máx. ≈ "
               f"${amount * lev * STOP_PCT:,.0f}). RSI semanal {arm_row['rsi_w']:.1f} (semana {arm_row['arm_week']}).")
    return {"ticker": ticker, "leg": leg, "amount": amount, "ref_price": px, "stop": stop, "order_id": oid}


def _is247(row: dict, assets_247: set[str]) -> bool:
    return row.get("asset_class") == A247 or row["ticker"] in assets_247


def check(store, client, bars_fn, now: datetime | None = None, notify=None, *, assets_247=None,
          bars247_fn=None, only: str | None = None, market=None) -> list[dict]:
    """Uma verificação: entradas (MM11 4h) e reforços (MM20 8h) para os tickers armados.
    bars_fn(ticker) → barras de 1 hora (últimas semanas) de uma ação; bars247_fn(símbolo) → (barras 4h, barras 8h)
    de um ativo 24/7. only: None (tudo) | "stock" | "247". Ações só das 4:00 às 20:00 NY; 24/7 a qualquer hora
    (a cotação fresca decide)."""
    now = now or datetime.now(timezone.utc)
    assets_247 = set(assets_247 or ())
    ensure(store)
    do_stock = only in (None, STOCK) and us_extended_open(now)
    do_247 = only in (None, A247) and bars247_fn is not None
    if not (do_stock or do_247):
        return []
    today = now.astimezone(NY).date()
    armed = armed_now(store, today)
    legs = store.query("SELECT setup_id, leg, status, ticker FROM rsi_trades")
    active = set(legs.filter(pl.col("status").is_in(["submitted", "open", "closing"]))["setup_id"].to_list())
    leg1_open = set(legs.filter((pl.col("leg") == 1) & pl.col("status").is_in(["submitted", "open"]))["setup_id"].to_list())
    done_legs = {(r[0], r[1]) for r in legs.select("setup_id", "leg").rows()}
    # setups de semanas antigas com a perna 1 ainda aberta continuam a poder dobrar
    if not legs.is_empty():
        old = store.query("SELECT t.ticker, t.signal_week AS arm_week, t.rsi_w, t.signal_close AS close, t.asset_class "
                          "FROM rsi_trades t WHERE t.leg = 1 AND t.status IN ('submitted', 'open')")
        if not old.is_empty():
            cols = ["ticker", "arm_week", "rsi_w", "close", "asset_class"]
            armed = pl.concat([armed.select(cols) if not armed.is_empty() else old.clear(), old],
                              how="vertical_relaxed").unique(["ticker", "arm_week"])
    if armed.is_empty():
        return []
    keep = [do_247 if _is247(r, assets_247) else do_stock
            for r in armed.select("ticker", "asset_class").iter_rows(named=True)]
    armed = armed.filter(pl.Series(keep, dtype=pl.Boolean))
    if armed.is_empty():
        return []
    eq, cash = account(client)
    ways = tradable(client, sorted(set(armed["ticker"])))
    allowed = {t: w["long"] for t, w in ways.items() if "long" in w}
    out = []
    for a in armed.sort("rsi_w").iter_rows(named=True):
        t = a["ticker"]
        if t not in allowed:
            continue
        sid = setup_id(t, a["arm_week"])
        want1 = (sid, 1) not in done_legs and sid not in active
        want2 = sid in leg1_open and (sid, 2) not in done_legs
        if not (want1 or want2):
            continue
        cls = A247 if _is247(a, assets_247) else STOCK
        if market is not None:                         # todas as entradas: só com o SPY a favor — 2026-12-02
            mok, mwhy = market.allows("long")
            if not mok:
                diag.log_check(store, "rsi", t, "mercado bloqueia", mwhy)
                continue
        if cls == A247:
            bb = bars247_fn(t)
            if not bb or bb[0].is_empty():
                continue
            b4, b8 = bb
        else:
            hourly = bars_fn(t)
            if hourly is None or hourly.is_empty():
                continue
            b4, b8 = resample(hourly, 4), resample(hourly, 8)
        if want1:
            sig, _ = crossed_up(b4, MA4, now)
            if sig:
                r = _open_leg(store, client, ticker=t, setup=sid, leg=1, arm_row=a, eq=eq, cash=cash, today=today,
                              trigger="MM11 4h", notify=notify, lev=allowed[t][0], settle=allowed[t][1], now=now,
                              asset_class=cls)
                if r and "skip" not in r:
                    cash -= r["amount"]
                    out.append(r)
        if want2:
            sig, _ = crossed_up(b8, MA8, now)
            if sig:
                r = _open_leg(store, client, ticker=t, setup=sid, leg=2, arm_row=a, eq=eq, cash=cash, today=today,
                              trigger="MM20 8h", notify=notify, lev=allowed[t][0], settle=allowed[t][1], now=now,
                              asset_class=cls)
                if r and "skip" not in r:
                    cash -= r["amount"]
                    out.append(r)
    return out


def reconcile(store, client, notify=None) -> None:
    ensure(store)
    for r in store.query("SELECT * FROM rsi_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID na resposta")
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
                notify(f"⚠️ <b>{LABEL}</b> — ordem LONG {r['ticker']} perna {r.get('leg') or 1} rejeitada: {note}")
    positions = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM rsi_trades WHERE status IN ('open', 'closing')").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in positions:
            stopped = r["status"] == "open"
            px = r["stop_price"] if stopped else (r["exit_ref_price"] or r["stop_price"])
            ret = (px / r["entry_fill"] - 1) * (r.get("leverage") or LEVERAGE) if r["entry_fill"] else None
            _upd(store, r["trade_id"], status="stopped" if stopped else "closed", exit_date=date.today(),
                 exit_ref_price=px, ret=ret, pnl=(r["amount"] or 0) * ret if ret is not None else None)
            if notify:
                notify(f"{'🔴' if stopped else '⚪'} <b>{LABEL}</b> — {r['ticker']} perna {r.get('leg') or 1} "
                       f"{'stop executado' if stopped else 'fechada'} @ ~${px:.2f}"
                       + (f" ({ret:+.1%} sobre a margem)" if ret is not None else ""))


def breakeven(store, client, now: datetime | None = None, notify=None) -> list[str]:
    """Pernas abertas com preço ≥ entrada × 1,10 e stop ainda abaixo da entrada → stop para a entrada."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    legs = store.query("SELECT * FROM rsi_trades WHERE status = 'open' AND be_moved_at IS NULL "
                       "AND position_id IS NOT NULL AND entry_fill IS NOT NULL")
    if not us_extended_open(now) and not legs.is_empty():      # ações só com o mercado (alargado) aberto; 24/7 sempre
        legs = legs.filter(pl.col("asset_class") == A247)
    if legs.is_empty():
        return []
    ids = sorted({int(i) for i in legs["instrument_id"].to_list() if i})
    q = client.rates(ids) if ids else {}
    out = []
    for r in legs.iter_rows(named=True):
        px = (q.get(r["instrument_id"]) or {}).get("bid") or (q.get(r["instrument_id"]) or {}).get("lastExecution")
        if not px or float(px) < r["entry_fill"] * (1 + BE_TRIGGER):
            continue
        be = round(float(r["entry_fill"]), 4)
        try:
            client.update_stop(r["position_id"], be, request_id=f"{r['trade_id']}-be", trailing=True)
        except Exception as exc:  # noqa: BLE001 — tenta outra vez na hora seguinte
            log.warning("rsi_long_be_failed", ticker=r["ticker"], error=str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — não consegui mover o stop de {r['ticker']} para break-even: {str(exc)[:120]}")
            continue
        _upd(store, r["trade_id"], stop_price=be, be_moved_at=now, note="stop em break-even")
        out.append(r["ticker"])
        if notify:
            notify(f"🛡️ <b>{LABEL}</b> — {r['ticker']} perna {r.get('leg') or 1} subiu {float(px) / r['entry_fill'] - 1:+.1%} "
                   f"(${float(px):.2f}): stop movido para break-even ${be:.2f}.")
    return out


def next_session(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5 or n in NYSE_HOLIDAYS:
        n += timedelta(days=1)
    return n


CHECK_TIMES = [time(8, 5), time(9, 35), time(12, 5), time(16, 5), time(20, 5)]   # NY — ações (após cada barra de 4h)
CHECK_HOURS_247_UTC = (0, 4, 8, 12, 16, 20)                                          # ativos 24/7, ao minuto 5
