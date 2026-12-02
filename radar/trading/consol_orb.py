"""Consolidação contraída → direção pelo ORB → posição com stop móvel de 10% (conta eToro DEMO).

DEMO / VIRTUAL — NÃO É DINHEIRO REAL. Pedido do utilizador (2026-11-29), casos como DV e BOW: "ação em consolidação
grande bem contraída; entrar após confirmação da direção; usar o ORB para a direção exata; abrir nesse sentido com
stop alargado; pequenas posições e swing alargado; trailing stop de 10% para iniciar os testes".

1. ARMAR (dias úteis 19:50 NY, depois dos preços do dia): ações ordinárias líquidas (preço ≥ $5, volume médio 20
   sessões ≥ $5M) com faixa de 20 sessões ≤ 5%, faixa de 60 ≤ 15% e a contrair (faixa 20 ≤ 0,6 × faixa 60, ou presa)
   → armadas para a sessão seguinte (`consol_armed`).
   "Preso" (faixa de 60 sessões < 6%): padrão típico de OPA pendente (preço colado ao valor da oferta) — INCLUÍDO com
   aviso (decisão final do utilizador, 2026-11-29; `consol_orb.skip_pinned: true` em config exclui-os).
2. DIREÇÃO (dias úteis, A CADA MINUTO das 9:36 às 15:55 NY — "fica atento ao ORB; assim que sair desse range marca a
   trend; entra assim que passar"): faixa de abertura = 1.ª barra de 5 min (Massive, guardada na sessão); cotação eToro
   acima da máxima → LONG; abaixo da mínima → SHORT (só o 1.º rompimento do dia conta).
3. POSIÇÃO: CFD 2x (se a eToro não permitir 2x nesse sentido → 1x; ver radar/trading/etoro_util.py), stop MÓVEL
   (trailing) a 10% do preço de entrada (a eToro arrasta-o), risco 0,5% do capital (margem 2,5% a 2x, 5% a 1x).
   Tickers que não existem na eToro não são armados nem tentados ("move on").
4. TENDÊNCIA (radar/technical/trend.py): só entra a favor dela — long não entra com tendência em BAIXA, short não
   entra com tendência em ALTA; LATERAL aceita os dois sentidos. Sem limite de posições — só a caixa. Uma posição por ticker de cada vez. Sai só pelo stop móvel.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.technical.trend import allows as trend_allows
from radar.trading import diag, exposure
from radar.trading.etoro_util import margin_from_cash, tradable

log = get_logger("trading.consol_orb")
NY = ZoneInfo("America/New_York")
LEVERAGE, TRAIL_PCT, RISK_PCT, CASH_BUFFER = 2, 0.10, 0.005, 0.02
MIN_PRICE, MIN_ADV, PINNED_RANGE = 5.0, 5e6, 0.06
MAX_RANGE20, MAX_RANGE60, CONTRACTION, DEAL_JUMP = 0.05, 0.15, 0.6, 0.25
ENTRY_FROM, ENTRY_UNTIL = time(9, 36), time(15, 55)
_SESSION_CACHE: dict = {}          # (tipo, sessão) → faixas de abertura e elegibilidade já obtidas nesse dia
LABEL = "eToro DEMO / VIRTUAL"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS consol_armed (
    session DATE, ticker VARCHAR, close DOUBLE, range60 DOUBLE, range20 DOUBLE, adv20 DOUBLE, pinned BOOLEAN,
    created_at TIMESTAMPTZ, PRIMARY KEY (session, ticker)
);
ALTER TABLE consol_armed ADD COLUMN IF NOT EXISTS trend VARCHAR;   -- ALTA | BAIXA | LATERAL (radar/technical/trend.py)
CREATE TABLE IF NOT EXISTS consol_trades (
    trade_id VARCHAR PRIMARY KEY,      -- ticker|sessão
    ticker VARCHAR, session DATE, direction VARCHAR, orh DOUBLE, orl DOUBLE, pinned BOOLEAN,
    status VARCHAR,                    -- submitted | open | stopped | rejected
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, ref_price DOUBLE, stop_price DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, exit_date DATE, note VARCHAR,
    updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE consol_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ 1. armar
def candidates(daily: pl.DataFrame) -> pl.DataFrame:
    """Última sessão: consolidação GRANDE e BEM CONTRAÍDA, líquida (medidas absolutas, pré-registadas):
    faixa das 20 sessões ≤ 5%, faixa das 60 ≤ 15%, e a contrair (faixa 20 ≤ 0,6 × faixa 60) — ou presa (faixa 60 < 6%).
    `pinned` = faixa 60 < 6%; `likely_deal` = presa depois de um salto (faixa 120 > 25%): assinatura de OPA anunciada."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = daily.with_columns(
        adv20=by((pl.col("close") * pl.col("volume")).shift(1).rolling_mean(20)),
        range20=by(pl.col("high").rolling_max(20)) / by(pl.col("low").rolling_min(20)) - 1,
        range60=by(pl.col("high").rolling_max(60)) / by(pl.col("low").rolling_min(60)) - 1,
        range120=by(pl.col("high").rolling_max(120)) / by(pl.col("low").rolling_min(120)) - 1)
    last = f["date"].max()
    c = f.filter((pl.col("date") == last) & (pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= MIN_ADV)
                 & (pl.col("range20") <= MAX_RANGE20) & (pl.col("range60") <= MAX_RANGE60)
                 & ((pl.col("range20") <= CONTRACTION * pl.col("range60")) | (pl.col("range60") < PINNED_RANGE)))
    c = c.with_columns(pinned=pl.col("range60") < PINNED_RANGE)
    c = c.with_columns(likely_deal=pl.col("pinned") & (pl.col("range120").fill_null(0) > DEAL_JUMP))
    return c.select("ticker", "date", "close", "range20", "range60", "range120", "adv20", "pinned", "likely_deal").sort("range20")


def debug_rank(daily: pl.DataFrame, armed: set[str], trends: pl.DataFrame | None = None, top: int = 80) -> pl.DataFrame:
    """As `top` ações líquidas mais contraídas (faixa de 20 sessões) com o motivo de estarem ou não armadas."""
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = daily.with_columns(
        adv20=by((pl.col("close") * pl.col("volume")).shift(1).rolling_mean(20)),
        range20=by(pl.col("high").rolling_max(20)) / by(pl.col("low").rolling_min(20)) - 1,
        range60=by(pl.col("high").rolling_max(60)) / by(pl.col("low").rolling_min(60)) - 1,
        range120=by(pl.col("high").rolling_max(120)) / by(pl.col("low").rolling_min(120)) - 1)
    last = f["date"].max()
    c = f.filter((pl.col("date") == last) & (pl.col("close") >= MIN_PRICE) & (pl.col("adv20") >= MIN_ADV)
                 & pl.col("range20").is_not_null()).sort("range20").head(top)
    if trends is not None and not trends.is_empty():
        c = c.join(trends.select("ticker", "trend"), on="ticker", how="left")
    else:
        c = c.with_columns(trend=pl.lit(None, pl.Utf8))
    pinned = pl.col("range60") < PINNED_RANGE
    c = c.with_columns(pinned=pinned, likely_deal=pinned & (pl.col("range120").fill_null(0) > DEAL_JUMP),
                       armed=pl.col("ticker").is_in(list(armed)))
    reason = diag.first_fail([
        (pl.col("range20") <= MAX_RANGE20, f"faixa 20 sessões > {MAX_RANGE20:.0%}"),
        (pl.col("range60") <= MAX_RANGE60, f"faixa 60 sessões > {MAX_RANGE60:.0%}"),
        ((pl.col("range20") <= CONTRACTION * pl.col("range60")) | pinned, "não está a contrair (faixa 20 > 0,6 × faixa 60)"),
        (pl.col("armed"), "fora da eToro ou presa excluída"),
    ], "armada")
    c = c.with_columns(reason=pl.when(pl.col("armed") & pl.col("likely_deal")).then(pl.lit("armada ⚠️ OPA provável"))
                       .when(pl.col("armed") & pl.col("pinned")).then(pl.lit("armada ⚠️ presa"))
                       .otherwise(reason))
    return c.select("ticker", "armed", "reason", "close", "range20", "range60", "range120", "adv20", "trend",
                    "pinned", "likely_deal")


def arm(store, cand: pl.DataFrame, session: date, skip_pinned: bool = False) -> pl.DataFrame:
    ensure(store)
    c = cand.filter(~pl.col("pinned")) if skip_pinned else cand
    if c.is_empty():
        return c
    if "trend" not in c.columns:
        c = c.with_columns(trend=pl.lit(None, pl.Utf8))
    rows = c.select("ticker", "close", "range60", "range20", "adv20", "pinned", "trend").with_columns(
        session=pl.lit(session), created_at=pl.lit(datetime.now(timezone.utc)))
    store.execute("DELETE FROM consol_armed WHERE session = ?", [session])   # a lista da sessão é substituída por inteiro
    store.upsert_df("consol_armed", rows)
    return c


# ------------------------------------------------------------------------------------------ 2. direção pelo ORB
def opening_range(bars5: pl.DataFrame, session: date) -> tuple[float, float] | None:
    """bars5: ts (NY), high, low — devolve (máxima, mínima) da barra das 9:30 dessa sessão."""
    b = bars5.filter((pl.col("ts").dt.date() == session) & (pl.col("ts").dt.time() == time(9, 30)))
    return (float(b["high"][0]), float(b["low"][0])) if b.height else None


def direction(price: float, orh: float, orl: float) -> str | None:
    if price > orh:
        return "long"
    if price < orl:
        return "short"
    return None


def allowed(client, symbols: list[str]) -> dict[str, set[str]]:
    """{ticker: {"long", "short"}} com CFD 2x permitido."""
    out: dict[str, set[str]] = {}
    for s, e in client.eligibility(symbols).items():
        if not e.get("allowOpenPosition"):
            continue
        for lc in e.get("leverageConfigs") or []:
            if str(lc.get("settlementType", "")).lower() == "cfd" and LEVERAGE in (lc.get("leverageValues") or []):
                out.setdefault(s, set()).add(str(lc.get("direction", "")).lower())
    return out


def check(store, client, bars5_fn, now: datetime | None = None, notify=None, skip_pinned: bool = False,
          market=None, sectors: dict | None = None) -> list[dict]:
    """Uma verificação: para cada ticker armado para hoje e sem posição, procura o 1.º rompimento da faixa de abertura."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    ny = now.astimezone(NY)
    if not nyse_open(now) or not (ENTRY_FROM <= ny.time() <= ENTRY_UNTIL):
        return []
    session = ny.date()
    armed = store.query("SELECT * FROM consol_armed WHERE session = ?" + (" AND NOT pinned" if skip_pinned else ""),
                        [session])
    if armed.is_empty():
        return []
    busy = set(store.query("SELECT ticker FROM consol_trades WHERE status IN ('submitted', 'open') "
                           "OR session = ?", [session])["ticker"])
    armed = armed.filter(~pl.col("ticker").is_in(list(busy)))
    if armed.is_empty():
        return []
    ok = _SESSION_CACHE.setdefault(("elig", session), {})
    missing = [t for t in armed["ticker"].to_list() if t not in ok]
    if missing:
        el = tradable(client, missing)
        for t in missing:
            ok[t] = el.get(t, {})            # {} = não existe / não negociável → passa ao próximo
    ranges = _SESSION_CACHE.setdefault(("orb", session), {})
    todo = []
    for a in armed.iter_rows(named=True):
        t = a["ticker"]
        if not ok.get(t):
            diag.log_check(store, "consolidacao", t, "fora", "não existe / não negociável na eToro")
            continue
        if t not in ranges:
            orng = opening_range(bars5_fn(t, session), session)
            if not orng:
                diag.log_check(store, "consolidacao", t, "à espera", "1.ª barra de 5 min ainda indisponível")
                continue                    # a 1.ª barra de 5 min ainda não está disponível
            ranges[t] = orng
        iid = client.instrument_id(t)
        if iid:
            todo.append((a, t, iid))
    if not todo:
        return []
    quotes = client.rates([iid for _, _, iid in todo])          # um só pedido para todas as cotações
    p = client.portfolio()
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) + float(p.get("unrealizedPnL") or 0)
    groups = exposure.open_groups(store, sectors)                  # máx. 3 posições por grupo (2026-12-02)
    out = []
    for a, t, iid in todo:
        orng = ranges[t]
        q = quotes.get(iid) or {}
        px = q.get("lastExecution") or q.get("ask")
        if not px or str(q.get("date", ""))[:10] != session.isoformat():
            diag.log_check(store, "consolidacao", t, "à espera", "sem cotação de hoje na eToro")
            continue
        d = direction(float(px), *orng)
        if d is None:
            diag.log_check(store, "consolidacao", t, "à espera",
                           f"dentro da faixa de abertura ${orng[1]:.2f}–${orng[0]:.2f} (preço ${float(px):.2f})")
            continue
        if d not in ok[t]:
            diag.log_check(store, "consolidacao", t, "bloqueada", f"rompeu para {d}, mas a eToro não permite {d}")
            continue
        if not trend_allows(a.get("trend"), d):      # "trend is your friend": rompimento contra a tendência não entra
            diag.log_check(store, "consolidacao", t, "bloqueada", f"rompeu para {d} contra a tendência {a.get('trend')}")
            continue
        if market is not None:                       # e a favor do MERCADO (SPY) — 2026-12-02
            mok, mwhy = market.allows(d)
            if not mok:
                diag.log_check(store, "consolidacao", t, "bloqueada", f"rompeu para {d}, mas o mercado não acompanha: {mwhy}")
                continue
        gok, gname = exposure.allows(t, groups, sectors)
        if not gok:
            diag.log_check(store, "consolidacao", t, "bloqueada", gname)
            continue
        lev, settle = ok[t][d]
        amount = margin_from_cash(cash, RISK_PCT, lev, TRAIL_PCT)          # % sobre a caixa disponível
        if not amount:
            log.info("consol_no_cash", ticker=t)
            diag.log_check(store, "consolidacao", t, "bloqueada", "caixa disponível abaixo do mínimo de ordem")
            continue
        fill_ref = float((q.get("ask") or px) if d == "long" else (q.get("bid") or px))
        stop = round(fill_ref * (1 - TRAIL_PCT) if d == "long" else fill_ref * (1 + TRAIL_PCT), 4)
        tid = f"{t}|{session}"
        try:
            res = client.open_position(iid, d, amount, lev, stop, request_id=tid, trailing=True, settlement=settle) or {}
        except Exception as exc:  # noqa: BLE001 — regista e passa à seguinte (incidente de 30/11: um erro parava tudo)
            log.warning("consol_order_failed", ticker=t, error=str(exc)[:200])
            store.upsert_df("consol_trades", pl.DataFrame([{"trade_id": tid, "ticker": t, "session": session,
                                                            "direction": d, "status": "rejected", "note": str(exc)[:200],
                                                            "updated_at": datetime.now(timezone.utc)}]))
            diag.log_check(store, "consolidacao", t, "recusada", str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — {d.upper()} {t} recusado pela eToro: {str(exc)[:150]}")
            continue
        diag.log_check(store, "consolidacao", t, "ENTROU", f"{d} a ~${fill_ref:.2f}, {lev}x, stop móvel 10%")
        oid = res.get("orderId")
        store.upsert_df("consol_trades", pl.DataFrame([{
            "trade_id": tid, "ticker": t, "session": session, "direction": d, "orh": orng[0], "orl": orng[1],
            "pinned": bool(a["pinned"]), "status": "submitted", "instrument_id": iid, "amount": amount,
            "leverage": lev, "ref_price": fill_ref, "stop_price": stop,
            "entry_order_id": str(oid) if oid else None, "updated_at": datetime.now(timezone.utc)}]))
        cash -= amount
        if gname:
            groups[gname] += 1
        out.append({"ticker": t, "direction": d, "amount": amount, "ref_price": fill_ref, "stop": stop})
        if notify:
            warn = "\n⚠️ preço preso há 60 sessões (faixa < 6%) — possível OPA pendente" if a["pinned"] else ""
            notify(f"{'🟢' if d == 'long' else '🔻'} <b>{LABEL}</b> — {d.upper()} {t} (consolidação + ORB: rompeu "
                   f"{'acima' if d == 'long' else 'abaixo'} de ${orng[0] if d == 'long' else orng[1]:.2f} às "
                   f"{ny:%H:%M} NY), {lev}x{' (ação real)' if settle == 'real' else ''}: margem ${amount:,.0f} "
                   f"(exposição ${amount * lev:,.0f}) @ ~${fill_ref:.2f}, "
                   f"stop móvel 10% (início ${stop:.2f}).{warn}")
    return out


def reconcile(store, client, notify=None) -> None:
    ensure(store)
    for r in store.query("SELECT * FROM consol_trades WHERE status = 'submitted'").iter_rows(named=True):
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
                notify(f"⚠️ <b>{LABEL}</b> — ordem {r['direction'].upper()} {r['ticker']} rejeitada: {note}")
    positions = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM consol_trades WHERE status = 'open'").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in positions:
            _upd(store, r["trade_id"], status="stopped", exit_date=date.today(), note="saída pelo stop móvel")
            if notify:
                notify(f"⚪ <b>{LABEL}</b> — {r['ticker']} ({r['direction']}) fechada pelo stop móvel de 10%.")
