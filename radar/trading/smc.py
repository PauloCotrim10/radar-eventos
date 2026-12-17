"""SMC (método do Justin Bennett, como o utilizador o descreveu) — conta eToro DEMO / VIRTUAL.

Pedido do utilizador (2026-12-16): "estudar e adquirir o método que o Justin Bennett usa … usa nos nossos trades; o
objetivo do paper trade é usares todos os métodos, para poderes fazer um report mais tarde com os métodos usados e qual
tem os melhores resultados". Método nas palavras dele: "esperar uma change of character, esperar o pullback e depois
entrar na direção correta em força".

REGRAS (paráfrase própria; ver research/bennett/regras_smc.md):
  1. Estrutura de 1 h: topos/fundos de pivô (2 velas de cada lado). CHoCH altista = fecho de 1 h acima do último topo
     quando a quebra anterior tinha sido para baixo (mudança de carácter); o inverso para o CHoCH baixista.
  2. Perna = do fundo antes da quebra até ao extremo depois dela. Pullback = o preço volta à zona 62–79% da perna
     (desconto nos longs, prémio nos shorts). O setup morre se fechar para lá do início da perna ou passadas 40 h.
  3. Entrada "em força": vela de 15 min na direção certa com corpo ≥ 1,5 × a amplitude média das 20 anteriores e fecho
     além da máxima (long) / mínima (short) da vela anterior → entra logo a seguir.
  4. Stop além do extremo do pullback (+0,02%); alvo 3R; sai ao fim de 5 dias se nada disparou.
TAMANHO: perda no stop = RISK_PCT do capital; exposição limitada a MAX_EXPO_X × capital; alavancagem máx. 20x (e o
  limite da conta eToro). Velas de 15 min e 1 h da PRÓPRIA eToro.

TESTE HONESTO (antes de ligar, 2026-12-16): ETFs 5 min 2022–26 e EURUSD (Dukascopy) 2022–26 — sem vantagem robusta;
  esta variante deu ≈ +0,02 a +0,07R por trade em 2025–26 no EURUSD (ruído). Ligado em paper a pedido do utilizador,
  para comparar com os outros métodos ao vivo.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.trading import diag
from radar.trading.etoro_util import MIN_ORDER
from radar.trading.intraday import _CAP_RE
from radar.trading.rsi_long import account, quote_ok

log = get_logger("trading.smc")
LABEL = "eToro DEMO / VIRTUAL"
STRATEGY = "SMC Bennett"
FX = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "GOLD"]                       # mercados do Bennett (24/5)
STOCKS = ["SPY", "QQQ", "IWM", "GLD", "SLV", "XLK", "SMH", "XLE", "TLT",
          "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA"]          # só com a bolsa de NY aberta
UNIVERSE = FX + STOCKS
K, OTE, DISP_K, TTL_H, MAX_HOLD = 2, (0.62, 0.79), 1.5, 40, timedelta(days=5)
STOP_PAD, TARGET_R = 0.0002, 3.0
RISK_PCT, MAX_EXPO_X, MAX_LEV, CASH_BUFFER = 0.005, 2.0, 20, 0.98

FASES = {3: "SINAL — entrada em força", 2: "no pullback — à espera de vela forte", 1: "CHoCH feito — à espera do pullback",
         0: "sem setup"}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS smc_trades (
    trade_id VARCHAR PRIMARY KEY, ticker VARCHAR, side VARCHAR, status VARCHAR, instrument_id BIGINT, amount DOUBLE,
    leverage INTEGER, exposure DOUBLE, ref_price DOUBLE, stop_price DOUBLE, target_price DOUBLE, entry_order_id VARCHAR,
    position_id VARCHAR, entry_fill DOUBLE, opened_at TIMESTAMPTZ, closed_at TIMESTAMPTZ, exit_price DOUBLE,
    note VARCHAR, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS smc_state (
    ticker VARCHAR, side VARCHAR, fase VARCHAR, nivel INTEGER, preco DOUBLE, zona_de DOUBLE, zona_ate DOUBLE,
    extremo_perna DOUBLE, inicio_perna DOUBLE, stop_previsto DOUBLE, dist_zona DOUBLE, posicao_aberta BOOLEAN,
    updated_at TIMESTAMPTZ, PRIMARY KEY (ticker, side)
)
"""


def ensure(store) -> None:
    for stmt in SCHEMA_SQL.split(";"):
        if stmt.strip():
            store.execute(stmt)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE smc_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ análise (pura)
def to_bars(rows: list[dict], minutes: int, now: datetime) -> dict[str, np.ndarray]:
    """Velas da eToro → arrays o,h,l,c e fim (datetime) — só as já fechadas."""
    out = {"o": [], "h": [], "l": [], "c": [], "end": []}
    for r in rows:
        end = datetime.fromisoformat(r["fromDate"].replace("Z", "+00:00")) + timedelta(minutes=minutes)
        if end <= now:
            for k, f in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close")):
                out[k].append(float(r[f]))
            out["end"].append(end)
    return {k: (np.array(v, dtype=float) if k != "end" else v) for k, v in out.items()}


def mirror(b: dict) -> dict:
    """Série espelhada (preço × −1, máxima ↔ mínima): o short corre como um long."""
    return {"o": -b["o"], "c": -b["c"], "h": -b["l"], "l": -b["h"], "end": b["end"]}


def scan(H: dict, T: dict, k: int = K, ote=OTE, disp_k: float = DISP_K, ttl: int = TTL_H) -> dict:
    """Lado long. Reproduz a máquina de estados sobre todo o histórico e devolve o estado na última vela de 15 min:
    nivel 0 sem setup · 1 CHoCH à espera do pullback · 2 no pullback · 3 sinal nesta vela (com entrada/stop)."""
    Hh, Hl, Hc, He = H["h"], H["l"], H["c"], H["end"]
    To, Th, Tl, Tc, Te = T["o"], T["h"], T["l"], T["c"], T["end"]
    rng = Th - Tl
    last_sh = last_sl = None                    # [nível, índice, partido?]
    last_break, setup, sig, jh = 0, None, None, 0
    for jt in range(len(Tc)):
        start = Te[jt] - timedelta(minutes=15)
        while jh < len(Hc) and He[jh] <= start:  # barras de 1 h já fechadas antes desta vela de 15 min
            j = jh - k
            if j >= k:
                if Hh[j] == Hh[j - k:jh + 1].max():
                    last_sh = [float(Hh[j]), j, False]
                if Hl[j] == Hl[j - k:jh + 1].min():
                    last_sl = [float(Hl[j]), j, False]
            if setup and (Hc[jh] < setup["leg_lo"] or jh - setup["jh"] > ttl):
                setup = None
            if last_sh and not last_sh[2] and Hc[jh] > last_sh[0]:
                last_sh[2] = True
                was, last_break = last_break, 1
                if was == -1:                    # CHoCH: quebra contra a estrutura anterior
                    j0 = last_sl[1] if last_sl else max(0, jh - 20)
                    setup = {"jh": jh, "leg_lo": float(Hl[j0:jh + 1].min()), "leg_hi": float(Hh[jh]), "armed": False,
                             "pb_lo": np.inf}
                else:
                    setup = None
            if last_sl and not last_sl[2] and Hc[jh] < last_sl[0]:
                last_sl[2], last_break, setup = True, -1, None
            jh += 1
        if not setup:
            continue
        if setup["armed"]:
            if Tl[jt] <= setup["leg_lo"] or Tc[jt] < setup["leg_lo"]:
                setup = None
                continue
            setup["pb_lo"] = min(setup["pb_lo"], float(Tl[jt]))
            if jt >= 20 and Tc[jt] - To[jt] > disp_k * rng[jt - 20:jt].mean() and Tc[jt] > Th[jt - 1]:
                entry = float(Tc[jt])
                stop = setup["pb_lo"] - STOP_PAD * abs(entry)
                sig = {"jt": jt, "end": Te[jt], "entry": entry, "stop": stop, "target": entry + TARGET_R * (entry - stop),
                       "leg_lo": setup["leg_lo"], "leg_hi": setup["leg_hi"]}
                setup = None
            continue
        span = setup["leg_hi"] - setup["leg_lo"]
        top, bot = setup["leg_hi"] - ote[0] * span, setup["leg_hi"] - ote[1] * span
        if span > 0 and Tl[jt] <= top:
            if Tc[jt] < setup["leg_lo"]:
                setup = None
            else:
                setup["armed"], setup["pb_lo"] = True, float(Tl[jt])
        elif Th[jt] > setup["leg_hi"]:
            setup["leg_hi"] = float(Th[jt])
    last = len(Tc) - 1
    px = float(Tc[last]) if last >= 0 else None
    if sig and sig["jt"] == last:
        return {"nivel": 3, "preco": px, **sig}
    if not setup:
        return {"nivel": 0, "preco": px}
    span = setup["leg_hi"] - setup["leg_lo"]
    top, bot = setup["leg_hi"] - ote[0] * span, setup["leg_hi"] - ote[1] * span
    return {"nivel": 2 if setup["armed"] else 1, "preco": px, "zona_de": bot, "zona_ate": top,
            "leg_hi": setup["leg_hi"], "leg_lo": setup["leg_lo"],
            "stop": (setup["pb_lo"] if setup["armed"] else bot) - STOP_PAD * abs(px or 0),
            "dist": (px - top) / abs(px) if px else None}


def analyze(H: dict, T: dict) -> dict[str, dict]:
    """{"long": estado, "short": estado} — o short com os preços já devolvidos ao sinal normal."""
    out = {"long": scan(H, T)}
    s = scan(mirror(H), mirror(T))
    for key in ("preco", "entry", "stop", "target", "leg_hi", "leg_lo"):
        if s.get(key) is not None:
            s[key] = -s[key]
    if "zona_de" in s:                           # zona no espelho → [de, até] crescente; dist > 0 = ainda falta chegar
        s["zona_de"], s["zona_ate"] = -s["zona_ate"], -s["zona_de"]
    out["short"] = s
    return out


def size(eq: float, cash: float, entry: float, stop: float, levs: list[int]) -> tuple[float, int, float]:
    """(margem, alavancagem, exposição): perda no stop = RISK_PCT × capital, exposição ≤ MAX_EXPO_X × capital."""
    allowed = [lv for lv in levs if lv <= MAX_LEV]
    dist = abs(entry - stop) / entry if entry else 0
    if eq <= 0 or cash <= 0 or not allowed or dist <= 0:
        return 0.0, 0, 0.0
    lev = max(allowed)
    expo = min(RISK_PCT * eq / dist, MAX_EXPO_X * eq)
    m = round(min(expo / lev, CASH_BUFFER * cash), 2)
    return (m, lev, m * lev) if m >= MIN_ORDER else (0.0, 0, 0.0)


# ------------------------------------------------------------------------------------------ eToro
def _levs(client, ticker: str, side: str) -> list[int]:
    e = client.eligibility([ticker]).get(ticker) or {}
    if not e.get("allowOpenPosition"):
        return []
    return sorted({int(v) for c in e.get("leverageConfigs") or []
                   if str(c.get("direction", "")).lower() == side and str(c.get("settlementType", "")).lower() == "cfd"
                   for v in c.get("leverageValues") or []})


def lev_cap(store, ticker: str) -> int | None:
    """Limite de alavancagem da conta eToro neste ativo, aprendido de recusas 'MaxLeverage setting [N]' (SMC ou intradiário)."""
    caps = []
    for tbl in ("smc_trades", "intra_trades"):
        try:
            r = store.one(f"SELECT note FROM {tbl} WHERE ticker = ? AND status = 'rejected' AND note LIKE '%MaxLeverage%' "
                          "ORDER BY updated_at DESC LIMIT 1", [ticker])
        except Exception:  # noqa: BLE001
            r = None
        m = _CAP_RE.search(r[0] or "") if r else None
        if m:
            caps.append(int(m.group(1)))
    return min(caps) if caps else None


def market_open(ticker: str, now: datetime) -> bool:
    if ticker in FX:
        return now.weekday() < 5 or (now.weekday() == 6 and now.hour >= 22)
    return nyse_open(now)


_H_CACHE: dict[str, tuple[datetime, dict]] = {}


def bars_for(client, iid: int, ticker: str, now: datetime) -> tuple[dict, dict]:
    hour = now.replace(minute=0, second=0, microsecond=0)
    hit = _H_CACHE.get(ticker)
    if not hit or hit[0] != hour:
        hit = (hour, to_bars(client.candles(iid, "OneHour", 1000), 60, now))
        _H_CACHE[ticker] = hit
    return hit[1], to_bars(client.candles(iid, "FifteenMinutes", 1000), 15, now)


def _open(store, client, *, ticker, iid, side, sig, q, now, notify) -> bool:
    tid = f"smc|{ticker}|{side}|{sig['end']:%Y%m%d%H%M}"
    if store.one("SELECT 1 FROM smc_trades WHERE trade_id = ?", [tid]):
        return False
    px = float((q.get("ask") if side == "long" else q.get("bid")) or 0)
    sgn = 1 if side == "long" else -1
    stop = sig["stop"]
    if not px or sgn * (px - stop) <= 0:
        diag.log_check(store, STRATEGY, ticker, "ignorado", f"{side}: preço {px} já para lá do stop {stop:.5g}")
        return False
    target = px + sgn * TARGET_R * abs(px - stop)
    eq, cash = account(client)
    cap = lev_cap(store, ticker)
    levs = [lv for lv in _levs(client, ticker, side) if cap is None or lv <= cap]
    margin, lev, expo = size(eq, cash, px, stop, levs)
    row = {"trade_id": tid, "ticker": ticker, "side": side, "instrument_id": iid, "ref_price": px,
           "stop_price": round(stop, 5), "target_price": round(target, 5), "updated_at": datetime.now(timezone.utc)}
    why = (f"CHoCH 1h, pullback à zona 62–79% da perna {min(sig['leg_lo'], sig['leg_hi']):.5g}–"
           f"{max(sig['leg_lo'], sig['leg_hi']):.5g}, vela forte de 15 min")
    if not margin:
        store.upsert_df("smc_trades", pl.DataFrame([row | {"status": "skipped", "note": "sem caixa / sem CFD"}]))
        diag.log_check(store, STRATEGY, ticker, "bloqueada", f"{why}; sem caixa ou sem CFD na eToro")
        return False
    try:
        res = client.open_position(iid, side, margin, lev, round(stop, 5), request_id=tid, trailing=False,
                                   settlement="cfd") or {}
    except Exception as exc:  # noqa: BLE001
        store.upsert_df("smc_trades", pl.DataFrame([row | {"status": "rejected", "note": str(exc)[:200]}]))
        diag.log_check(store, STRATEGY, ticker, "recusada", str(exc)[:200])
        return False
    oid = res.get("orderId")
    store.upsert_df("smc_trades", pl.DataFrame([row | {
        "status": "submitted", "amount": margin, "leverage": lev, "exposure": expo,
        "entry_order_id": str(oid) if oid else None, "opened_at": now}]))
    diag.log_check(store, STRATEGY, ticker, "ENTROU", f"{side} ~{px:.5g}, stop {stop:.5g}, alvo {target:.5g} — {why}")
    if notify:
        notify(f"🧱 <b>{LABEL}</b> — {side.upper()} {ticker} ({STRATEGY}: {why}) exposição ${expo:,.0f} "
               f"({lev}x, margem ${margin:,.0f}) @ ~{px:.5g}, stop {stop:.5g}, alvo {target:.5g} (3R).")
    return True


def _close(store, client, r: dict, why: str, px: float | None, notify) -> bool:
    try:
        client.close_position(int(r["position_id"]), int(r["instrument_id"]))
    except Exception as exc:  # noqa: BLE001
        diag.log_check(store, STRATEGY, r["ticker"], "fecho falhou", str(exc)[:200])
        return False
    _upd(store, r["trade_id"], status="closed", closed_at=datetime.now(timezone.utc), exit_price=px, note=why)
    diag.log_check(store, STRATEGY, r["ticker"], "SAIU", why)
    if notify:
        e = r["entry_fill"] or r["ref_price"]
        sgn = 1 if r["side"] == "long" else -1
        res = f" ({sgn * (px / e - 1):+.2%} no ativo)" if px and e else ""
        notify(f"🏁 <b>{LABEL}</b> — {r['ticker']} ({STRATEGY}) fechada: {why}{res}.")
    return True


def reconcile(store, client) -> None:
    fresh: set[str] = set()
    for r in store.query("SELECT * FROM smc_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID")
            continue
        try:
            o = client.order_lookup(r["entry_order_id"]) or {}
        except Exception:  # noqa: BLE001
            continue
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            fresh.add(str(ex.get("positionId")))
            _upd(store, r["trade_id"], status="open", position_id=str(ex.get("positionId")),
                 entry_fill=float((ex.get("openingData") or {}).get("avgPrice") or 0) or r["ref_price"])
        elif sid in (4, 7, 8, 10):
            _upd(store, r["trade_id"], status="rejected", note=(o.get("status") or {}).get("errorMessage") or "rejeitada")
    live = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM smc_trades WHERE status = 'open'").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in live and r["position_id"] not in fresh:
            _upd(store, r["trade_id"], status="closed", closed_at=datetime.now(timezone.utc),
                 exit_price=r["stop_price"], note="fechada na eToro (stop)")


def step(store, client, now: datetime | None = None, entries_ok: bool = True, notify=None) -> dict:
    """De 15 em 15 min (1 min depois do fecho da vela): reconcilia, sai (alvo / 5 dias), analisa e entra."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    reconcile(store, client)
    ids = {tk: client.instrument_id(tk) for tk in UNIVERSE}
    quotes = client.rates([i for i in ids.values() if i])
    out = {"entries": 0, "exits": 0, "scanned": 0}
    for r in store.query("SELECT * FROM smc_trades WHERE status = 'open'").iter_rows(named=True):
        q = quotes.get(int(r["instrument_id"])) or {}
        bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
        tg, lng = r["target_price"], r["side"] == "long"
        if not quote_ok(q, now):
            continue
        if tg and ((lng and bid >= tg) or (not lng and 0 < ask <= tg)):
            out["exits"] += _close(store, client, r, f"alvo 3R {tg:.5g}", bid if lng else ask, notify)
        elif r["opened_at"] and now - r["opened_at"] >= MAX_HOLD:
            out["exits"] += _close(store, client, r, "5 dias sem stop nem alvo", bid if lng else ask, notify)
    rows = []
    for tk in UNIVERSE:
        iid = ids.get(tk)
        if not iid:
            continue
        try:
            H, T = bars_for(client, iid, tk, now)
        except Exception as exc:  # noqa: BLE001
            log.warning("smc_candles_failed", ticker=tk, error=str(exc)[:200])
            continue
        if len(T["c"]) < 30 or len(H["c"]) < 30:
            continue
        out["scanned"] += 1
        st = analyze(H, T)
        q = quotes.get(iid) or {}
        for side, s in st.items():
            pos = store.one("SELECT 1 FROM smc_trades WHERE ticker = ? AND side = ? AND status IN ('open', 'submitted')",
                            [tk, side]) is not None
            if s["nivel"] == 3 and not pos and entries_ok and market_open(tk, now) and quote_ok(q, now) \
                    and now - s["end"] <= timedelta(minutes=14):
                pos = _open(store, client, ticker=tk, iid=iid, side=side, sig=s, q=q, now=now, notify=notify) or pos
                out["entries"] += int(pos)
            elif s["nivel"] == 3 and not pos:
                diag.log_check(store, STRATEGY, tk, "sinal sem entrada",
                               "mercado fechado / cotação velha / disjuntor" if entries_ok else "disjuntor ativo")
            rows.append({"ticker": tk, "side": side, "fase": FASES[s["nivel"]], "nivel": s["nivel"], "preco": s.get("preco"),
                         "zona_de": s.get("zona_de"), "zona_ate": s.get("zona_ate"),
                         "extremo_perna": s.get("leg_hi"), "inicio_perna": s.get("leg_lo"),
                         "stop_previsto": s.get("stop"), "dist_zona": s.get("dist"), "posicao_aberta": pos,
                         "updated_at": datetime.now(timezone.utc)})
    if rows:
        store.upsert_df("smc_state", pl.DataFrame(rows))
    return out
