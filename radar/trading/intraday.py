"""Carteira intradiária de ETFs (9 regras) — tudo fechado até às 15:55 NY — conta eToro DEMO / VIRTUAL.

Pedido do utilizador (2026-12-07): objetivo de 1%/dia; depois da pesquisa honesta escolheu "Paper-trade portfolio".

PESQUISA (barras de 5 min da Massive, 9:30–16:00 NY, dez/2021–dez/2026, 32 ETFs, 832 combinações; sinal no fecho da
barra e entrada na abertura da seguinte; custo 0,02% ida-e-volta):
  Escolher a melhor regra por ETF só com 2022–2024 deu uma carteira com Sharpe 2,7–3,0 nesse período que caiu para
  0,8–1,0 em 2025–2026 (sobreajuste). As 9 regras abaixo passaram nos DOIS períodos (Sharpe ≥ 0,5 em cada) — mas esta
  escolha já usou 2025–2026, por isso o verdadeiro teste fora da amostra é este paper trading.
  Expectativa honesta: Sharpe ~1 → a 10x ≈ +0,05–0,1%/dia, drawdown −15–20%; NÃO é 1%/dia.

REGRAS (todas a favor da tendência diária: fecho > MM50 e MM20 > MM50 → só long; o inverso → só short; senão nada):
  ORB(m, R)       faixa dos primeiros m minutos; rompimento no sentido da tendência até às 12:00 → entra; stop no outro
                  lado da faixa; alvo R × faixa ("eod" = sem alvo); 1 trade por dia.
  NOISE(k, saída) zona de ruído = média dos 14 dias anteriores do |preço / abertura − 1| à mesma hora × k, à volta de
                  max/min(abertura, fecho de ontem). Às 10:00, 10:30 … 15:30: fecho fora da zona no sentido da tendência
                  → entra; volta a entrar na zona (ou cruza a VWAP, saída "vwap") → sai; pode reentrar.
TAMANHO: exposição de cada regra = EXPO_X × peso × capital (pesos de risco igual pelo desvio diário de cada regra);
  alavancagem 20x quando permitida (só define a margem). Saída obrigatória às 15:55 NY.
Sinais calculados com as velas de 5 min da PRÓPRIA eToro (sem atraso); histórico (zona de ruído, fecho de ontem) da
Massive e tendência das cotações diárias guardadas.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.trading import diag
from radar.trading.etoro_util import MIN_ORDER
from radar.trading.rsi_long import account, quote_ok

log = get_logger("trading.intraday")
NY = ZoneInfo("America/New_York")
LABEL = "eToro DEMO / VIRTUAL"
STRATEGY = "Intradiário ETFs"
EXPO_X = 10.0                       # config intraday_etfs.exposure_x
MAX_LEV, CASH_BUFFER = 20, 0.98
NOISE_DAYS, BARS = 14, 78
OPEN_T, ORB_UNTIL, FLAT_T = time(9, 30), time(12, 0), time(15, 55)
CHECKPOINTS = [5 + 6 * i for i in range(12)]          # barras 9:55 … 15:25 → fecho às 10:00 … 15:30
NOISE_STOP_MULT, NOISE_STOP_MIN = 2.5, 0.02            # stop de catástrofe nas regras NOISE (o backtest não tinha stop)

# (ticker, família, parâmetros, peso) — pesos = risco igual pelo desvio diário de cada regra (2022–2026)
RULES = [
    ("SPY", "NOISE", {"k": 1.5, "exit": "bound"}, 0.211),
    ("DBA", "ORB", {"mins": 15, "tgt": None}, 0.171),
    ("QQQ", "NOISE", {"k": 1.5, "exit": "bound"}, 0.150),
    ("GLD", "ORB", {"mins": 30, "tgt": None}, 0.117),
    ("XLK", "NOISE", {"k": 1.2, "exit": "vwap"}, 0.116),
    ("SMH", "NOISE", {"k": 0.8, "exit": "vwap"}, 0.074),
    ("GDX", "ORB", {"mins": 30, "tgt": 1.0}, 0.058),
    ("SLV", "ORB", {"mins": 30, "tgt": None}, 0.057),
    ("UNG", "ORB", {"mins": 30, "tgt": 1.0}, 0.045),
]
# resultados por regra na pesquisa (intraday_multi.py): retorno médio por dia sem alavancagem e Sharpe anual
BACKTEST = [
    {"regra": "DBA ORB 15 min, sem alvo", "trades_22_24": 151, "dia_22_24": 0.00042, "sharpe_22_24": 1.81, "trades_25_26": 89, "dia_25_26": 0.00103, "sharpe_25_26": 5.39},
    {"regra": "GDX ORB 30 min, alvo 1R", "trades_22_24": 297, "dia_22_24": 0.00048, "sharpe_22_24": 1.19, "trades_25_26": 208, "dia_25_26": 0.00054, "sharpe_25_26": 1.20},
    {"regra": "UNG ORB 30 min, alvo 1R", "trades_22_24": 360, "dia_22_24": 0.00068, "sharpe_22_24": 1.15, "trades_25_26": 255, "dia_25_26": 0.00065, "sharpe_25_26": 1.41},
    {"regra": "XLK NOISE k=1,2, saída VWAP", "trades_22_24": 146, "dia_22_24": 0.00023, "sharpe_22_24": 1.13, "trades_25_26": 101, "dia_25_26": 0.00023, "sharpe_25_26": 1.05},
    {"regra": "QQQ NOISE k=1,5", "trades_22_24": 121, "dia_22_24": 0.00016, "sharpe_22_24": 0.96, "trades_25_26": 72, "dia_25_26": 0.00018, "sharpe_25_26": 1.21},
    {"regra": "GLD ORB 30 min, sem alvo", "trades_22_24": 338, "dia_22_24": 0.00016, "sharpe_22_24": 0.93, "trades_25_26": 285, "dia_25_26": 0.00020, "sharpe_25_26": 0.77},
    {"regra": "SMH NOISE k=0,8, saída VWAP", "trades_22_24": 208, "dia_22_24": 0.00025, "sharpe_22_24": 0.76, "trades_25_26": 135, "dia_25_26": 0.00032, "sharpe_25_26": 0.97},
    {"regra": "SPY NOISE k=1,5", "trades_22_24": 127, "dia_22_24": 0.00008, "sharpe_22_24": 0.69, "trades_25_26": 77, "dia_25_26": 0.00009, "sharpe_25_26": 0.85},
    {"regra": "SLV ORB 30 min, sem alvo", "trades_22_24": 315, "dia_22_24": 0.00026, "sharpe_22_24": 0.68, "trades_25_26": 265, "dia_25_26": 0.00032, "sharpe_25_26": 0.65},
    {"regra": "Carteira (pesos acima), 1x", "trades_22_24": None, "dia_22_24": None, "sharpe_22_24": None, "trades_25_26": None, "dia_25_26": 0.00026, "sharpe_25_26": 2.30},
]
BACKTEST_NOTE = ("A linha da carteira (Sharpe 2,3; a 10x ≈ +0,24%/dia, DD −18%) usa todo o período e regras escolhidas "
                 "também com 2025–2026 → otimista. Escolhendo só com 2022–2024, a carteira deu Sharpe ~1 em 2025–2026.")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS intra_trades (
    trade_id VARCHAR PRIMARY KEY, session DATE, ticker VARCHAR, rule VARCHAR, side VARCHAR, status VARCHAR,
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, exposure DOUBLE, ref_price DOUBLE, stop_price DOUBLE,
    target_price DOUBLE, entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, opened_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ, exit_price DOUBLE, note VARCHAR, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS intra_state (
    ticker VARCHAR PRIMARY KEY, rule VARCHAR, peso DOUBLE, tendencia VARCHAR, preco DOUBLE, nivel_cima DOUBLE,
    nivel_baixo DOUBLE, estado VARCHAR, ordem INTEGER, updated_at TIMESTAMPTZ
)
"""


def ensure(store) -> None:
    for stmt in SCHEMA_SQL.split(";"):
        if stmt.strip():
            store.execute(stmt)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE intra_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


def rule_name(fam: str, p: dict) -> str:
    if fam == "ORB":
        return f"ORB {p['mins']} min, " + (f"alvo {p['tgt']:g}R" if p["tgt"] else "sem alvo")
    return f"NOISE k={p['k']:g}" + (", saída VWAP" if p["exit"] == "vwap" else "")


# ------------------------------------------------------------------------------------------ análise (pura)
def rth_sessions(bars: list[dict] | pl.DataFrame) -> dict[date, dict[str, np.ndarray]]:
    """Barras de 5 min (ts = início, qualquer fuso) → {dia: o,h,l,c,v} da sessão 9:30–15:55 NY, por ordem."""
    df = bars if isinstance(bars, pl.DataFrame) else pl.DataFrame(bars)
    if df.is_empty():
        return {}
    df = (df.with_columns(ts=pl.col("ts").dt.convert_time_zone(str(NY)))
          .with_columns(d=pl.col("ts").dt.date(), t=pl.col("ts").dt.time())
          .filter((pl.col("t") >= OPEN_T) & (pl.col("t") < time(16, 0))).sort("ts"))
    out = {}
    for (d,), g in df.partition_by("d", as_dict=True, maintain_order=True).items():
        out[d] = {k: g[c].to_numpy().astype(float) for k, c in
                  (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))}
        out[d]["t"] = g["t"].to_list()
    return out


def trend_of(closes: list[float]) -> int:
    """+1 ALTA / −1 BAIXA / 0 lateral, com fechos diários até ONTEM (igual ao backtest)."""
    if len(closes) < 50:
        return 0
    c = np.asarray(closes, float)
    m20, m50 = c[-20:].mean(), c[-50:].mean()
    return 1 if c[-1] > m50 and m20 > m50 else -1 if c[-1] < m50 and m20 < m50 else 0


def noise_profile(hist: dict[date, dict], before: date) -> np.ndarray | None:
    """Média de |c / abertura − 1| barra a barra nas últimas 14 sessões completas antes de `before`."""
    full = [d for d in sorted(hist) if d < before and len(hist[d]["c"]) == BARS]
    if len(full) < NOISE_DAYS:
        return None
    return np.mean([np.abs(hist[d]["c"] / hist[d]["o"][0] - 1) for d in full[-NOISE_DAYS:]], axis=0)


def noise_bounds(o0: float, prev_close: float, noise: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray]:
    return max(o0, prev_close) * (1 + k * noise), min(o0, prev_close) * (1 - k * noise)


def vwap(s: dict) -> np.ndarray:
    tp = (s["h"] + s["l"] + s["c"]) / 3
    return np.cumsum(tp * s["v"]) / np.maximum(np.cumsum(s["v"]), 1e-9)


def noise_signal(s: dict, j: int, up: np.ndarray, dn: np.ndarray, trend: int) -> int:
    """Entrada no fecho da barra j: +1/−1 se sai da zona no sentido da tendência, senão 0."""
    c = s["c"][j]
    sig = 1 if c > up[j] else -1 if c < dn[j] else 0
    return sig if sig == trend else 0


def noise_exit(s: dict, j: int, pos: int, up: np.ndarray, dn: np.ndarray, mode: str) -> bool:
    c, vw = s["c"][j], vwap(s)[j]
    if pos > 0:
        return c < (max(up[j], vw) if mode == "vwap" else up[j])
    return c > (min(dn[j], vw) if mode == "vwap" else dn[j])


def orb_range(s: dict, mins: int) -> tuple[float, float] | None:
    n = mins // 5
    if len(s["c"]) < n:
        return None
    hi, lo = float(s["h"][:n].max()), float(s["l"][:n].min())
    return (hi, lo) if hi > lo else None


def orb_levels(entry: float, side: int, hi: float, lo: float, tgt: float | None) -> tuple[float, float | None]:
    rng = hi - lo
    return entry - side * rng, (entry + side * tgt * rng if tgt else None)


def size(eq: float, cash: float, weight: float, levs: list[int]) -> tuple[float, int, float]:
    """(margem, alavancagem, exposição): exposição = EXPO_X × peso × capital; maior alavancagem permitida ≤ 20x."""
    allowed = [lv for lv in levs if lv <= MAX_LEV]
    if eq <= 0 or cash <= 0 or not allowed:
        return 0.0, 0, 0.0
    lev = max(allowed)
    expo = EXPO_X * weight * eq
    m = round(min(expo / lev, CASH_BUFFER * cash), 2)
    return (m, lev, m * lev) if m >= MIN_ORDER else (0.0, 0, 0.0)


# ------------------------------------------------------------------------------------------ contexto do dia
_CTX: dict[str, dict] = {}


def build_context(ticker: str, session: date, hist_fn, closes_fn) -> dict:
    """Uma vez por dia: tendência (fechos diários), fecho de ontem e zona de ruído (5 min da Massive)."""
    key = f"{ticker}|{session}"
    if key in _CTX:
        return _CTX[key]
    hist = rth_sessions(hist_fn(ticker, session - timedelta(days=35), session - timedelta(days=1)))
    full = [d for d in sorted(hist) if d < session and len(hist[d]["c"]) == BARS]
    ctx = {"trend": trend_of(closes_fn(ticker, session)), "noise": noise_profile(hist, session),
           "prev_close": float(hist[full[-1]]["c"][-1]) if full else None}
    if ctx["prev_close"] is not None:
        _CTX[key] = ctx
    return ctx


def today_bars(client, iid: int, session: date, now: datetime) -> dict | None:
    """Velas de 5 min da eToro de hoje (só as já fechadas)."""
    rows = client.candles(iid, "FiveMinutes", 100)
    done = [{"ts": datetime.fromisoformat(r["fromDate"].replace("Z", "+00:00")), "open": r["open"], "high": r["high"],
             "low": r["low"], "close": r["close"], "volume": float(r.get("volume") or 0)} for r in rows]
    done = [r for r in done if r["ts"] + timedelta(minutes=5) <= now]
    return rth_sessions(done).get(session)


# ------------------------------------------------------------------------------------------ eToro
def _levs(client, ticker: str, side: str) -> list[int]:
    e = client.eligibility([ticker]).get(ticker) or {}
    if not e.get("allowOpenPosition"):
        return []
    return sorted({int(v) for c in e.get("leverageConfigs") or []
                   if str(c.get("direction", "")).lower() == side and str(c.get("settlementType", "")).lower() == "cfd"
                   for v in c.get("leverageValues") or []})


_CAP_RE = re.compile(r"MaxLeverage setting \[(\d+)\]")


def lev_cap(store, ticker: str) -> int | None:
    """Alavancagem máxima que a conta eToro aceita neste ativo, aprendida da última recusa 'exceeds User MaxLeverage
    setting [N]' (definição da conta, não da elegibilidade). None = sem limite conhecido."""
    r = store.one("SELECT note FROM intra_trades WHERE ticker = ? AND status = 'rejected' AND note LIKE '%MaxLeverage%' "
                  "ORDER BY updated_at DESC LIMIT 1", [ticker])
    m = _CAP_RE.search(r[0] or "") if r else None
    return int(m.group(1)) if m else None


def _open(store, client, *, ticker, rule, side, price, stop, target, weight, session, now, why, notify) -> None:
    n = store.one("SELECT count(*) FROM intra_trades WHERE ticker = ? AND session = ?", [ticker, session])[0]
    tid = f"intra|{ticker}|{session:%Y%m%d}|{n + 1}"
    sd = "long" if side > 0 else "short"
    iid = client.instrument_id(ticker)
    eq, cash = account(client)
    cap = lev_cap(store, ticker)
    levs = [lv for lv in _levs(client, ticker, sd) if cap is None or lv <= cap]
    margin, lev, expo = size(eq, cash, weight, levs)
    row = {"trade_id": tid, "session": session, "ticker": ticker, "rule": rule, "side": sd, "instrument_id": iid,
           "ref_price": price, "stop_price": round(stop, 4), "target_price": round(target, 4) if target else None,
           "updated_at": datetime.now(timezone.utc)}
    if not margin:
        store.upsert_df("intra_trades", pl.DataFrame([row | {"status": "skipped", "note": "sem caixa / sem CFD"}]))
        diag.log_check(store, STRATEGY, ticker, "bloqueada", f"{why}; sem caixa ou sem CFD na eToro")
        return
    try:
        res = client.open_position(iid, sd, margin, lev, round(stop, 4), request_id=tid, trailing=False,
                                   settlement="cfd") or {}
    except Exception as exc:  # noqa: BLE001
        store.upsert_df("intra_trades", pl.DataFrame([row | {"status": "rejected", "note": str(exc)[:200]}]))
        diag.log_check(store, STRATEGY, ticker, "recusada", str(exc)[:200])
        return
    oid = res.get("orderId")
    store.upsert_df("intra_trades", pl.DataFrame([row | {
        "status": "submitted", "amount": margin, "leverage": lev, "exposure": expo,
        "entry_order_id": str(oid) if oid else None, "opened_at": now}]))
    diag.log_check(store, STRATEGY, ticker, "ENTROU", f"{sd} ~{price:.2f}, stop {stop:.2f} — {why}")
    if notify:
        tg = f", alvo {target:.2f}" if target else ""
        notify(f"⚡ <b>{LABEL}</b> — {sd.upper()} {ticker} ({STRATEGY}: {rule}; {why}) exposição ${expo:,.0f} "
               f"({lev}x, margem ${margin:,.0f}) @ ~{price:.2f}, stop {stop:.2f}{tg}; fecha até às 15:55.")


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


def reconcile(store, client) -> dict[str, dict]:
    """Ordens submetidas → abertas/recusadas; posições que já não existem → fechadas (stop). Devolve as posições.
    Uma posição confirmada nesta mesma chamada não é dada como fechada (a carteira da eToro pode ainda não a mostrar)."""
    fresh: set[str] = set()
    for r in store.query("SELECT * FROM intra_trades WHERE status = 'submitted'").iter_rows(named=True):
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
    live = {str(p.get("positionID")): p for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM intra_trades WHERE status = 'open'").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in live and r["position_id"] not in fresh:
            _upd(store, r["trade_id"], status="closed", closed_at=datetime.now(timezone.utc),
                 exit_price=r["stop_price"], note="fechada na eToro (stop)")
    return live


def step(store, client, hist_fn, closes_fn, now: datetime | None = None, entries_ok: bool = True,
         notify=None) -> dict:
    """Corre a cada minuto na sessão: reconcilia, sai (alvo / zona / 15:55) e entra (ORB e NOISE)."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return {"open": False}
    t, session = now.astimezone(NY).time(), now.astimezone(NY).date()
    reconcile(store, client)
    ids = {tk: client.instrument_id(tk) for tk, *_ in RULES}
    quotes = client.rates([i for i in ids.values() if i])
    opened = store.query("SELECT * FROM intra_trades WHERE status = 'open'")
    active = set(store.query("SELECT ticker FROM intra_trades WHERE status IN ('open', 'submitted')")["ticker"].to_list())
    out = {"entries": 0, "exits": 0}
    # fecho obrigatório às 15:55 (sessão completa: igual ao backtest, que sai na abertura da barra das 15:55)
    if t >= FLAT_T:
        for r in opened.iter_rows(named=True):
            q = quotes.get(int(r["instrument_id"])) or {}
            px = float((q.get("bid") if r["side"] == "long" else q.get("ask")) or 0) or None
            out["exits"] += _close(store, client, r, "fim da sessão (15:55)", px, notify)
        return out
    # minuto de verificação das regras NOISE: logo depois do fecho das barras 10:00, 10:30 … 15:30
    mins_open = (t.hour * 60 + t.minute) - (9 * 60 + 30)
    chk_j = next((j for j in CHECKPOINTS if (j + 1) * 5 <= mins_open < (j + 1) * 5 + 3), None)
    for tk, fam, p, w in RULES:
        iid = ids.get(tk)
        if not iid:
            continue
        ctx = build_context(tk, session, hist_fn, closes_fn)
        mine = [r for r in opened.iter_rows(named=True) if r["ticker"] == tk]
        q = quotes.get(iid) or {}
        bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
        rule = rule_name(fam, p)
        if fam == "ORB":
            for r in mine:                                   # alvo
                tg = r["target_price"]
                if tg and ((r["side"] == "long" and bid >= tg) or (r["side"] == "short" and 0 < ask <= tg)):
                    out["exits"] += _close(store, client, r, f"alvo {tg:.2f}", bid if r["side"] == "long" else ask, notify)
            # uma entrada por dia; uma recusa por alavancagem acima do limite da conta pode ser repetida (já com o limite)
            done = store.one("SELECT 1 FROM intra_trades WHERE ticker = ? AND session = ? AND NOT (status = 'rejected' "
                             "AND note LIKE '%MaxLeverage%') UNION ALL SELECT 1 FROM intra_trades WHERE ticker = ? AND "
                             "session = ? AND status = 'rejected' HAVING count(*) >= 3", [tk, session, tk, session])
            if done or not entries_ok or ctx["trend"] == 0 or t >= ORB_UNTIL or mins_open < p["mins"]:
                continue
            if "orb" not in ctx:                             # faixa de abertura: uma vez por dia
                s = today_bars(client, iid, session, now)
                if s and s["t"] and s["t"][0] == OPEN_T and len(s["c"]) >= p["mins"] // 5:
                    ctx["orb"] = orb_range(s, p["mins"])
            rg = ctx.get("orb")
            if not rg or not quote_ok(q, now):
                continue
            hi, lo = rg
            side = ctx["trend"]
            px = ask if side > 0 else bid
            if (side > 0 and px > hi) or (side < 0 and 0 < px < lo):
                stop, target = orb_levels(px, side, hi, lo, p["tgt"])
                _open(store, client, ticker=tk, rule=rule, side=side, price=px, stop=stop, target=target, weight=w,
                      session=session, now=now, notify=notify,
                      why=f"rompeu a faixa {lo:.2f}–{hi:.2f} a favor da tendência")
                out["entries"] += 1
            continue
        # NOISE
        if chk_j is None or ctx["noise"] is None or ctx["prev_close"] is None or ctx.get("chk") == chk_j:
            continue
        s = today_bars(client, iid, session, now)
        if not s or len(s["c"]) <= chk_j or s["t"][0] != OPEN_T:
            continue
        ctx["chk"] = chk_j                                   # cada fecho de meia hora avaliado uma só vez
        up, dn = noise_bounds(float(s["o"][0]), ctx["prev_close"], ctx["noise"], p["k"])
        for r in mine:
            pos = 1 if r["side"] == "long" else -1
            if noise_exit(s, chk_j, pos, up, dn, p["exit"]):
                out["exits"] += _close(store, client, r, "voltou à zona de ruído" + (" / VWAP" if p["exit"] == "vwap" else ""),
                                       bid if pos > 0 else ask, notify)
                active.discard(tk)
        if tk in active or not entries_ok:
            continue
        sig = noise_signal(s, chk_j, up, dn, ctx["trend"])
        if sig and quote_ok(q, now):
            px = ask if sig > 0 else bid
            stop_pct = max(NOISE_STOP_MIN, NOISE_STOP_MULT * p["k"] * float(ctx["noise"][-1]))
            _open(store, client, ticker=tk, rule=rule, side=sig, price=px, stop=px * (1 - sig * stop_pct), target=None,
                  weight=w, session=session, now=now, notify=notify,
                  why=f"fecho {s['c'][chk_j]:.2f} fora da zona de ruído ({dn[chk_j]:.2f}–{up[chk_j]:.2f})")
            out["entries"] += 1
    return out


# ------------------------------------------------------------------------------------------ separador do dashboard
def refresh(store, client, hist_fn, closes_fn, now: datetime | None = None) -> int:
    """Estado de cada regra hoje (tendência, níveis, preço, posição) → intra_state."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    session = now.astimezone(NY).date()
    ids = {tk: client.instrument_id(tk) for tk, *_ in RULES}
    quotes = client.rates([i for i in ids.values() if i])
    rows = []
    for n, (tk, fam, p, w) in enumerate(RULES):
        ctx = build_context(tk, session, hist_fn, closes_fn)
        q = quotes.get(ids.get(tk) or -1) or {}
        px = float(q.get("bid") or 0) or None
        hi = lo = None
        estado = {1: "só LONG (tendência de ALTA)", -1: "só SHORT (tendência de BAIXA)", 0: "lateral — sem trades hoje"}[ctx["trend"]]
        s = today_bars(client, ids[tk], session, now) if ids.get(tk) and nyse_open(now) else None
        if s and s["t"] and s["t"][0] == OPEN_T:
            if fam == "ORB" and (rg := orb_range(s, p["mins"])) and len(s["c"]) >= p["mins"] // 5:
                hi, lo = rg
            elif fam == "NOISE" and ctx["noise"] is not None and ctx["prev_close"]:
                up, dn = noise_bounds(float(s["o"][0]), ctx["prev_close"], ctx["noise"], p["k"])
                j = len(s["c"]) - 1
                hi, lo = float(up[j]), float(dn[j])
        pos = store.query("SELECT side, entry_fill, ref_price FROM intra_trades WHERE ticker = ? AND status = 'open'", [tk])
        if pos.height:
            r = pos.row(0, named=True)
            e = r["entry_fill"] or r["ref_price"]
            sgn = 1 if r["side"] == "long" else -1
            estado = f"EM POSIÇÃO {r['side'].upper()} desde {e:.2f}" + (f" ({sgn * (px / e - 1):+.2%})" if px and e else "")
        elif store.one("SELECT 1 FROM intra_trades WHERE ticker = ? AND session = ? AND status = 'closed'", [tk, session]):
            estado += " · já negociou hoje"
        rows.append({"ticker": tk, "rule": rule_name(fam, p), "peso": w, "tendencia": {1: "ALTA", -1: "BAIXA", 0: "LATERAL"}[ctx["trend"]],
                     "preco": px, "nivel_cima": hi, "nivel_baixo": lo, "estado": estado, "ordem": n,
                     "updated_at": datetime.now(timezone.utc)})
    store.upsert_df("intra_state", pl.DataFrame(rows))
    return len(rows)

