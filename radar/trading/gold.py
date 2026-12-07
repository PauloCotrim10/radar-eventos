"""Ouro — tendência + zonas de suporte + RSI 1h + ciclo + ADR — só LONG — conta eToro DEMO / VIRTUAL.

Pedido do utilizador (2026-12-07): "analisa apenas o ouro, associa o uptrend ou downtrend ao RSI, ciclo, ADR, moving
average e zonas de suporte … chega a uma regra com 75% ou mais de acerto … implementa e começa a fazer paper trading".

Pesquisa (GLD 1h, sessão de NY, dez/2021–dez/2026; 3 600 combinações; escolha em 2022–2024, medida em 2025–2026;
custos 0,04%/trade + 0,01%/noite; stop e alvo na mesma barra contam como stop):
  regra abaixo → 79 trades, 78% de acerto, +0,33% por trade, drawdown −3,7%, no máximo 3 perdas seguidas.
  Fora da amostra (2025–dez/2026): 33 trades, 76% de acerto (limite inferior de 95%: 59%), fator de lucro 2,5.
  Ano a ano: 2023 61%, 2024 92%, 2025 75%, 2026 77% — NÃO é "sempre": em 2023 falhou o objetivo dos 75%.
  Ganhos pequenos (o alvo é a resistência seguinte, o stop 1 ADR): ≈ +0,2R por trade, ~16 trades por ano.
  Robusto nos vizinhos: RSI ≤ 35–45, ciclo ≤ 20–35, stop 0,75–1,5 ADR dão 73–81% de acerto.
  Shorts (o espelho em tendência de BAIXA): nenhuma variante passou → em BAIXA não há trades.

REGRA (barra de 1h da sessão de NY já fechada; entrada a mercado logo a seguir):
1. TENDÊNCIA (diária, dias já fechados): fecho > MM50 e MM20 > MM50 → ALTA. Só entra em ALTA.
2. ZONA DE SUPORTE: pivots de fundo diários (3/3, últimos 120 dias) e de 1h (5/5, últimas 300 barras), já confirmados;
   o mínimo da barra tocou um suporte (± 0,25 ADR) e o fecho ficou acima dele.
3. RSI14 de 1h ≤ 40.
4. CICLO: estocástico de 56 barras de 1h (~8 sessões) ≤ 25 — preço no quarto de baixo do ciclo curto.
5. ADR = amplitude diária média de 14 dias. Stop = 1 ADR abaixo da entrada. Alvo = a resistência seguinte (pivot de
   topo) pelo menos 0,3 ADR acima; sem resistência → +1 ADR. Saída por tempo: 35 barras de 1h (5 sessões).
Sinal calculado no GLD (dados da Massive, como no backtest) e executado no GOLD da eToro com as mesmas distâncias em %.
Uma posição de cada vez.

TAMANHO (decisão do utilizador 2026-12-07: "avança com o ouro a 5x o capital"): exposição = 5 × o capital em cada
trade. No backtest (79 trades): +27%/ano, drawdown −18%, pior trade −11% do capital; Monte Carlo: drawdown p95 −34%.
Com o ADR atual (~1,7%) um stop custa ≈ 8–9% do capital — mais do que a média do backtest (stop médio 1,15%).
ALAVANCAGEM ("5x como mínimo, 10x base e 20x se tiveres mais de 80% de certeza"): com a exposição fixa, a alavancagem
decide a margem (5x → 100% do capital, 10x → 50%, 20x → 25%). A "certeza" é o acerto histórico do grupo do sinal, pela
única característica que previu o acerto antes E depois de 2025 — a distância ao alvo:
  alvo < 0,5 ADR → 85% (39 trades; 83% em 2022–24, 88% em 2025–26) → 20x
  alvo 0,5–1 ADR → 75% (20 trades) → 10x
  alvo ≥ 1 ADR   → 70% (20 trades; 70% nos dois períodos) → 5x
Se a caixa não chegar para a margem, sobe a alavancagem (até 20x); se nem a 20x chegar, reduz a exposição.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.trading import diag
from radar.trading.etoro_util import MIN_ORDER
from radar.trading.rsi_long import account, quote_ok

log = get_logger("trading.gold")
NY = ZoneInfo("America/New_York")
LABEL = "eToro DEMO / VIRTUAL"
STRATEGY = "Ouro zonas"
SIGNAL_TICKER, TRADE_SYMBOL = "GLD", "GOLD"

RSI_N, RSI_MAX, STO_N, STO_MAX = 14, 40.0, 56, 25.0
ADR_N, ZONE_W, STOP_ADR, MIN_TGT_ADR, FALLBACK_TGT_ADR = 14, 0.25, 1.0, 0.3, 1.0
DPIV_K, DPIV_DAYS, HPIV_K, HPIV_BARS = 3, 120, 5, 300
MAX_SESSIONS = 5                                   # 35 barras de 1h da sessão
EXPO_MULT = 5.0                                    # exposição = 5 × o capital (config gold_zones.exposure_x)
MAX_LEV, CASH_BUFFER = 20, 0.98
# (alvo em ADR abaixo de …, certeza histórica, alavancagem)
LEV_TIERS = [(0.5, 0.85, 20), (1.0, 0.75, 10), (float("inf"), 0.70, 5)]
DATA_DELAY = timedelta(minutes=16)
SESSION_HOURS = range(9, 16)
CHECK_TIMES = [time(9, 35)] + [time(h, 17) for h in range(10, 16)]
HISTORY_DAYS = 220                                 # 1h da Massive: MM50 + pivots de 120 dias

BACKTEST = [   # resultados da pesquisa (gold_research.py / gold_check.py, 2026-12-07) — mostrados no dashboard
    {"período": "Total dez/2021–dez/2026", "trades": 79, "acerto": 0.78, "média_trade": 0.0033, "drawdown": -0.037, "nota": "máx. 3 perdas seguidas"},
    {"período": "Escolha (2022–2024)", "trades": 46, "acerto": 0.80, "média_trade": 0.0022, "drawdown": None, "nota": "fator de lucro 2,3"},
    {"período": "Fora da amostra (2025–dez/2026)", "trades": 33, "acerto": 0.76, "média_trade": 0.0049, "drawdown": None, "nota": "fator de lucro 2,5; limite inferior 95% do acerto: 59%"},
    {"período": "2023 (pior ano)", "trades": 18, "acerto": 0.61, "média_trade": -0.0011, "drawdown": None, "nota": "abaixo dos 75%"},
    {"período": "2024", "trades": 25, "acerto": 0.92, "média_trade": 0.0042, "drawdown": None, "nota": ""},
    {"período": "2025", "trades": 20, "acerto": 0.75, "média_trade": 0.0029, "drawdown": None, "nota": ""},
    {"período": "2026 (até 2/12)", "trades": 13, "acerto": 0.77, "média_trade": 0.0073, "drawdown": None, "nota": ""},
]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS gold_trades (
    trade_id VARCHAR PRIMARY KEY, signal_ts TIMESTAMPTZ, status VARCHAR, instrument_id BIGINT, amount DOUBLE,
    leverage INTEGER, exposure DOUBLE, ref_price DOUBLE, stop_price DOUBLE, target_price DOUBLE, stop_pct DOUBLE,
    target_pct DOUBLE, certainty DOUBLE, rsi DOUBLE, cycle DOUBLE, adr_pct DOUBLE, zone_gld DOUBLE, entry_order_id VARCHAR,
    position_id VARCHAR, entry_fill DOUBLE, opened_at TIMESTAMPTZ, exit_date DATE, exit_price DOUBLE, note VARCHAR,
    updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS gold_state (
    k VARCHAR PRIMARY KEY, v VARCHAR, n DOUBLE, ok BOOLEAN, ordem INTEGER, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS gold_levels (
    tipo VARCHAR, nome VARCHAR, gld DOUBLE, ouro DOUBLE, dist_pct DOUBLE, dist_adr DOUBLE, origem VARCHAR,
    updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS gold_bars (
    ts TIMESTAMPTZ, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    for stmt in SCHEMA_SQL.split(";"):
        if stmt.strip():
            store.execute(stmt)
    store.execute("ALTER TABLE gold_trades ADD COLUMN IF NOT EXISTS certainty DOUBLE")   # 2026-12-07 (alavancagem)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE gold_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ análise (pura)
def rsi(c: np.ndarray, n: int = RSI_N) -> np.ndarray:
    """RSI de Wilder em média exponencial desde a 1.ª barra — igual ao gold_research.py."""
    d = np.diff(c, prepend=c[0])
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au = pl.Series(up).ewm_mean(alpha=1 / n, adjust=False).to_numpy()
    ad = pl.Series(dn).ewm_mean(alpha=1 / n, adjust=False).to_numpy()
    return 100 - 100 / (1 + au / np.where(ad == 0, 1e-12, ad))


def session_bars(hourly: pl.DataFrame, now: datetime) -> pl.DataFrame:
    """Barras de 1h da sessão de NY (início 9:00–15:00) já completas e publicadas até `now`."""
    if hourly is None or hourly.is_empty():
        return pl.DataFrame()
    cut = now.astimezone(timezone.utc) - DATA_DELAY - timedelta(hours=1)
    return (hourly.with_columns(ts=pl.col("ts").dt.convert_time_zone(str(NY)))
            .filter(pl.col("ts").dt.hour().is_in(list(SESSION_HOURS)) & (pl.col("ts").dt.convert_time_zone("UTC") <= cut))
            .sort("ts"))


def _pivots(x: np.ndarray, k: int, low: bool) -> list[int]:
    return [i for i in range(k, len(x) - k) if x[i] == (x[i - k:i + k + 1].min() if low else x[i - k:i + k + 1].max())]


def analyze(bars: pl.DataFrame) -> dict | None:
    """Estado da regra na ÚLTIMA barra completa de `bars` (sessão de NY, 1h, GLD)."""
    if bars is None or bars.height < STO_N + RSI_N + 10:
        return None
    ts = bars["ts"].to_list()
    O, H, L, C = (bars[c].to_numpy().astype(float) for c in ("open", "high", "low", "close"))
    days = [t.date() for t in ts]
    b = len(C) - 1
    dd = (bars.with_columns(d=pl.col("ts").dt.date()).group_by("d", maintain_order=True)
          .agg(pl.col("high").max(), pl.col("low").min(), pl.col("close").last()))
    dd = dd.filter(pl.col("d") < days[b])                     # só dias já fechados antes do dia da barra
    if dd.height < 55:
        return None
    dc, dh, dl, dds = dd["close"].to_numpy(), dd["high"].to_numpy(), dd["low"].to_numpy(), dd["d"].to_list()
    k = len(dc) - 1
    mm20, mm50 = dc[-20:].mean(), dc[-50:].mean()
    mm200 = dc[-200:].mean() if len(dc) >= 200 else None
    trend = "ALTA" if dc[k] > mm50 and mm20 > mm50 else ("BAIXA" if dc[k] < mm50 and mm20 < mm50 else "LATERAL")
    adr = float((dh[-ADR_N:] - dl[-ADR_N:]).mean())
    r = rsi(C)
    lo56, hi56 = L[-STO_N:].min(), H[-STO_N:].max()
    sto = float((C[b] - lo56) / (hi56 - lo56) * 100) if hi56 > lo56 else 50.0
    today_mask = np.array([d == days[b] for d in days])
    used = float((H[today_mask].max() - L[today_mask].min()) / adr) if adr else None
    # pivots confirmados
    dlo = [(dds[i], float(dl[i]), "diário") for i in _pivots(dl, DPIV_K, True) if i + DPIV_K <= k and i + DPIV_K >= k - DPIV_DAYS]
    dhi = [(dds[i], float(dh[i]), "diário") for i in _pivots(dh, DPIV_K, False) if i + DPIV_K <= k and i + DPIV_K >= k - DPIV_DAYS]
    hlo = [(ts[i], float(L[i]), "1h") for i in _pivots(L, HPIV_K, True) if i + HPIV_K <= b and i + HPIV_K >= b - HPIV_BARS]
    hhi = [(ts[i], float(H[i]), "1h") for i in _pivots(H, HPIV_K, False) if i + HPIV_K <= b and i + HPIV_K >= b - HPIV_BARS]
    sup, res = dlo + hlo, dhi + hhi
    z = np.array([v for _, v, _ in sup])
    touched = [float(v) for v in z if L[b] <= v + ZONE_W * adr and C[b] >= v - ZONE_W * adr and v <= C[b]]
    above = sorted(v for _, v, _ in res if v >= C[b] + MIN_TGT_ADR * adr)
    target = above[0] if above else C[b] + FALLBACK_TGT_ADR * adr
    conds = {"tendência ALTA (MM20 > MM50 e fecho > MM50)": trend == "ALTA",
             f"toca uma zona de suporte (± {ZONE_W} ADR) e fecha acima": bool(touched),
             f"RSI 1h ≤ {RSI_MAX:.0f}": bool(r[b] <= RSI_MAX),
             f"ciclo (estocástico {STO_N} barras) ≤ {STO_MAX:.0f}": sto <= STO_MAX}
    return {"bar_ts": ts[b], "close": float(C[b]), "open": float(O[b]), "high": float(H[b]), "low": float(L[b]),
            "trend": trend, "mm20": float(mm20), "mm50": float(mm50), "mm200": float(mm200) if mm200 else None,
            "last_daily_close": float(dc[k]), "adr": adr, "adr_pct": adr / C[b], "adr_used": used,
            "rsi": float(r[b]), "cycle": sto, "zone": max(touched) if touched else None,
            "supports": sup, "resistances": res, "target": float(target),
            "target_is_level": bool(above), "target_adr": float((target - C[b]) / adr),
            "certainty": certainty(float((target - C[b]) / adr))[0], "lev_plan": certainty(float((target - C[b]) / adr))[1],
            "stop": float(C[b] - STOP_ADR * adr), "conds": conds,
            "signal": all(conds.values()), "daily": dd, "bars": bars}


def fib_levels(daily: pl.DataFrame, trend: str, look: int = 60) -> dict:
    """Retração/extensão de Fibonacci do último movimento (60 sessões). Só informativo — não entra na regra."""
    d = daily.tail(look)
    h, l = d["high"].to_numpy(), d["low"].to_numpy()
    ih, il = int(h.argmax()), int(l.argmin())
    hi, lo = float(h[ih]), float(l[il])
    rng = hi - lo
    up = trend != "BAIXA" if ih == il else il < ih           # fundo antes do topo → movimento de subida
    out = {"swing": ("subida" if up else "descida"), "de": lo if up else hi, "até": hi if up else lo}
    for f in (0.236, 0.382, 0.5, 0.618, 0.786):
        out[f"ret {f * 100:.1f}%"] = hi - f * rng if up else lo + f * rng
    for f in (1.272, 1.618):
        out[f"ext {f * 100:.1f}%"] = lo + f * rng if up else hi - f * rng
    return out


def liquidity(levels: list[tuple], adr: float, tol: float = 0.15) -> list[tuple[float, int]]:
    """Zonas de liquidez: ≥ 2 pivots iguais (± tol·ADR) — onde se acumulam stops. Devolve (nível médio, n.º de toques)."""
    v = sorted(x for _, x, _ in levels)
    out, grp = [], []
    for x in v:
        if grp and x - grp[0] > tol * adr:
            if len(grp) >= 2:
                out.append((float(np.mean(grp)), len(grp)))
            grp = []
        grp.append(x)
    if len(grp) >= 2:
        out.append((float(np.mean(grp)), len(grp)))
    return out


def certainty(target_adr: float) -> tuple[float, int]:
    """(acerto histórico do grupo, alavancagem) pela distância ao alvo em ADR."""
    for lim, p, lev in LEV_TIERS:
        if target_adr < lim:
            return p, lev
    return LEV_TIERS[-1][1], LEV_TIERS[-1][2]


def size(eq: float, cash: float, stop_pct: float, want_lev: int, levs: list[int]) -> tuple[float, int, float]:
    """(margem, alavancagem, exposição). Exposição = EXPO_MULT × capital; a alavancagem da certeza (5/10/20x) define a
    margem. Sem caixa para essa margem → alavancagem seguinte permitida (até 20x); nem a 20x → reduz a exposição."""
    if stop_pct <= 0 or eq <= 0 or cash <= 0:
        return 0.0, 0, 0.0
    allowed = sorted(lv for lv in levs if 5 <= lv <= MAX_LEV)
    if not allowed:
        return 0.0, 0, 0.0
    expo, room = EXPO_MULT * eq, CASH_BUFFER * cash
    for lev in [lv for lv in allowed if lv >= want_lev] or [allowed[-1]]:
        if expo / lev <= room:
            m = round(expo / lev, 2)
            return (m, lev, m * lev) if m >= MIN_ORDER else (0.0, 0, 0.0)
    lev = allowed[-1]
    m = round(room, 2)
    return (m, lev, m * lev) if m >= MIN_ORDER else (0.0, 0, 0.0)


def excluded_pnl(store, positions: list[dict], since: datetime) -> tuple[float, set[str]]:
    """Resultado do Ouro desde `since` (aberto pela eToro + fechado estimado pela exposição) e os IDs das posições.
    Para os disjuntores: o Ouro fica de fora (decisão do utilizador 2026-12-07)."""
    ensure(store)
    rows = store.query("SELECT * FROM gold_trades WHERE position_id IS NOT NULL AND opened_at >= ?", [since])
    ids = {str(r) for r in rows["position_id"].to_list()} if rows.height else set()
    live = {str(p.get("positionID")): p for p in positions}
    total = 0.0
    for r in rows.iter_rows(named=True):
        pid = str(r["position_id"])
        if pid in live:
            total += float((live[pid].get("unrealizedPnL") or {}).get("pnL") or 0)
        elif r["status"] == "closed":
            entry = r["entry_fill"] or r["ref_price"]
            exit_ = r["exit_price"] or r["stop_price"]          # fechada na eToro sem preço → stop
            if entry and exit_ and r["exposure"]:
                total += float(r["exposure"]) * (float(exit_) / float(entry) - 1)
    return total, ids


def sessions_between(d0: date, d1: date) -> int:
    return int(np.busday_count(d0, d1)) if d1 > d0 else 0


# ------------------------------------------------------------------------------------------ eToro
def _levs(client) -> list[int]:
    e = client.eligibility([TRADE_SYMBOL]).get(TRADE_SYMBOL) or {}
    if not e.get("allowOpenPosition"):
        return []
    return sorted({int(v) for c in e.get("leverageConfigs") or []
                   if str(c.get("direction", "")).lower() == "long" and str(c.get("settlementType", "")).lower() == "cfd"
                   for v in c.get("leverageValues") or []})


def check(store, client, hourly_fn, now: datetime | None = None, notify=None) -> dict | None:
    """Abre um long no GOLD quando a regra dá sinal na última barra de 1h do GLD. Uma posição de cada vez."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return None
    if store.one("SELECT 1 FROM gold_trades WHERE status IN ('submitted', 'open')"):
        return None
    a = analyze(session_bars(hourly_fn(SIGNAL_TICKER), now))
    if a is None:
        diag.log_check(store, "ouro", TRADE_SYMBOL, "sem dados", "barras de 1h do GLD insuficientes")
        return None
    missing = [k for k, ok in a["conds"].items() if not ok]
    if missing:
        diag.log_check(store, "ouro", TRADE_SYMBOL, "sem sinal", "falta: " + "; ".join(missing))
        return None
    tid = f"gold|{a['bar_ts']:%Y%m%d%H%M}"
    if store.one("SELECT 1 FROM gold_trades WHERE trade_id = ?", [tid]):
        return None
    iid = client.instrument_id(TRADE_SYMBOL)
    px = quote_ok(client.rates([iid]).get(iid) or {}, now)
    why = (f"ouro em ALTA, tocou o suporte {a['zone']:.2f} (GLD) com RSI 1h {a['rsi']:.0f} e ciclo {a['cycle']:.0f} "
           f"(barra das {a['bar_ts']:%d/%m %H:%M} NY)")
    if not px:
        diag.log_check(store, "ouro", TRADE_SYMBOL, "à espera", f"{why}; cotação velha ou spread > 0,5%")
        return None
    stop_pct = STOP_ADR * a["adr_pct"]
    target_pct = a["target"] / a["close"] - 1
    stop, target = round(px * (1 - stop_pct), 2), round(px * (1 + target_pct), 2)
    eq, cash = account(client)
    margin, lev, expo = size(eq, cash, stop_pct, a["lev_plan"], _levs(client))
    row = {"trade_id": tid, "signal_ts": a["bar_ts"], "instrument_id": iid, "ref_price": px, "stop_price": stop,
           "target_price": target, "stop_pct": stop_pct, "target_pct": target_pct, "rsi": a["rsi"], "cycle": a["cycle"],
           "adr_pct": a["adr_pct"], "zone_gld": a["zone"], "certainty": a["certainty"], "updated_at": datetime.now(timezone.utc)}
    if not margin:
        store.upsert_df("gold_trades", pl.DataFrame([row | {"status": "skipped", "note": "sem caixa / sem CFD long"}]))
        diag.log_check(store, "ouro", TRADE_SYMBOL, "bloqueada", f"{why}; sem caixa ou sem CFD long na eToro")
        return None
    try:
        res = client.open_position(iid, "long", margin, lev, stop, request_id=tid, trailing=False, settlement="cfd") or {}
    except Exception as exc:  # noqa: BLE001
        store.upsert_df("gold_trades", pl.DataFrame([row | {"status": "rejected", "note": str(exc)[:200]}]))
        diag.log_check(store, "ouro", TRADE_SYMBOL, "recusada", str(exc)[:200])
        if notify:
            notify(f"⚠️ <b>{LABEL}</b> — LONG GOLD ({STRATEGY}) recusado pela eToro: {str(exc)[:150]}")
        return None
    oid = res.get("orderId")
    store.upsert_df("gold_trades", pl.DataFrame([row | {
        "status": "submitted", "amount": margin, "leverage": lev, "exposure": expo,
        "entry_order_id": str(oid) if oid else None, "opened_at": now}]))
    diag.log_check(store, "ouro", TRADE_SYMBOL, "ENTROU", f"long ~{px:.2f}, {lev}x, stop {stop:.2f}, alvo {target:.2f} — {why}")
    if notify:
        notify(f"🥇 <b>{LABEL}</b> — LONG GOLD ({STRATEGY}: {why}), {lev}x: margem ${margin:,.0f} (exposição ${expo:,.0f}) "
               f"@ ~{px:.2f}, stop {stop:.2f} (−{stop_pct:.2%}), alvo {target:.2f} (+{target_pct:.2%}), "
               f"saída ao fim de {MAX_SESSIONS} sessões. Certeza histórica {a['certainty']:.0%} → {lev}x; "
               f"risco ≈ {expo * stop_pct / eq:.1%} do capital.")
    return {"amount": margin, "lev": lev, "ref_price": px, "stop": stop, "target": target}


def manage(store, client, now: datetime | None = None, notify=None) -> list[str]:
    """Reconcilia a ordem e fecha no alvo ou ao fim de 5 sessões (o stop está na própria eToro)."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    for r in store.query("SELECT * FROM gold_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID")
            continue
        try:
            o = client.order_lookup(r["entry_order_id"]) or {}
        except Exception:  # noqa: BLE001 — logo a seguir à abertura a eToro pode ainda não a conhecer
            continue
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            od = ex.get("openingData") or {}
            _upd(store, r["trade_id"], status="open", position_id=str(ex.get("positionId")),
                 entry_fill=float(od.get("avgPrice") or 0) or r["ref_price"])
        elif sid in (4, 7, 8, 10):
            note = (o.get("status") or {}).get("errorMessage") or "rejeitada"
            _upd(store, r["trade_id"], status="rejected", note=note)
    live = {str(p.get("positionID")): p for p in (client.portfolio().get("positions") or [])}
    closed, today = [], now.astimezone(NY).date()
    for r in store.query("SELECT * FROM gold_trades WHERE status = 'open'").iter_rows(named=True):
        pid = r["position_id"]
        if pid and pid not in live:
            _upd(store, r["trade_id"], status="closed", exit_date=today, note="fechada na eToro (stop ou à mão)")
            if notify:
                notify(f"⚪ <b>{LABEL}</b> — GOLD ({STRATEGY}) fechada na eToro (stop).")
            continue
        if not pid:
            continue
        q = client.rates([int(r["instrument_id"])]).get(int(r["instrument_id"])) or {}
        bid = float(q.get("bid") or 0)
        opened = r["opened_at"].astimezone(NY).date() if r["opened_at"] else today
        held = sessions_between(opened, today)
        why = None
        if bid and r["target_price"] and bid >= r["target_price"]:
            why = f"alvo {r['target_price']:.2f} atingido"
        elif held >= MAX_SESSIONS and now.astimezone(NY).time() >= time(15, 55):
            why = f"{held} sessões em posição (máximo {MAX_SESSIONS})"
        if not why:
            continue
        try:
            client.close_position(int(pid), int(r["instrument_id"]))
        except Exception as exc:  # noqa: BLE001
            diag.log_check(store, "ouro", TRADE_SYMBOL, "fecho falhou", str(exc)[:200])
            continue
        entry = r["entry_fill"] or r["ref_price"]
        _upd(store, r["trade_id"], status="closed", exit_date=today, exit_price=bid or None, note=why)
        diag.log_check(store, "ouro", TRADE_SYMBOL, "SAIU", why)
        closed.append(r["trade_id"])
        if notify:
            res = f" ({bid / entry - 1:+.2%} no ativo)" if bid and entry else ""
            notify(f"🏁 <b>{LABEL}</b> — GOLD ({STRATEGY}) fechada: {why}{res}.")
    return closed


# ------------------------------------------------------------------------------------------ separador do dashboard
def _gold_ratio(client, a: dict) -> tuple[float | None, list[dict]]:
    """GOLD/GLD: fecho da vela de 1h da eToro à mesma hora que a última barra do GLD (senão a última vela)."""
    try:
        iid = client.instrument_id(TRADE_SYMBOL)
        rows = client.candles(iid, "OneHour", 200)
    except Exception:  # noqa: BLE001
        return None, []
    want = a["bar_ts"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    same = [r for r in rows if str(r.get("fromDate", ""))[:16] == want]
    ref = same[0] if same else (rows[-1] if rows else None)
    return (float(ref["close"]) / a["close"] if ref and a["close"] else None), rows


def refresh(store, hourly_fn, client=None, now: datetime | None = None) -> dict:
    """Escreve gold_state / gold_levels / gold_bars para o separador 🥇 Ouro."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    a = analyze(session_bars(hourly_fn(SIGNAL_TICKER), now))
    if a is None:
        return {"ok": False}
    ratio, candles = _gold_ratio(client, a) if client is not None else (None, [])
    g = (lambda v: v * ratio if (ratio and v is not None) else None)
    px = a["close"]
    st = [("Preço GLD (última barra 1h)", f"{px:.2f} às {a['bar_ts']:%d/%m %H:%M} NY", px, None),
          ("Preço GOLD equivalente", f"{g(px):.2f}" if ratio else "?", g(px), None),
          ("Tendência diária", f"{a['trend']} — fecho {a['last_daily_close']:.2f}, MM20 {a['mm20']:.2f}, MM50 {a['mm50']:.2f}"
           + (f", MM200 {a['mm200']:.2f}" if a["mm200"] else ""), None, a["trend"] == "ALTA"),
          ("RSI 1h", f"{a['rsi']:.1f} (entra com ≤ {RSI_MAX:.0f})", a["rsi"], a["rsi"] <= RSI_MAX),
          ("Ciclo (estocástico 56 barras)", f"{a['cycle']:.0f} (entra com ≤ {STO_MAX:.0f})", a["cycle"], a["cycle"] <= STO_MAX),
          ("Zona de suporte tocada", f"{a['zone']:.2f} GLD" + (f" / {g(a['zone']):.2f} GOLD" if ratio else "") if a["zone"] else "nenhuma nesta barra",
           a["zone"], a["zone"] is not None),
          ("ADR 14 dias", f"{a['adr']:.2f} GLD ({a['adr_pct']:.2%})" + (f" ≈ {g(a['adr']):.1f} GOLD" if ratio else ""), a["adr_pct"], None),
          ("ADR já usado hoje", f"{a['adr_used']:.0%}" if a["adr_used"] is not None else "?", a["adr_used"], None),
          ("SINAL", "SIM — condições todas cumpridas" if a["signal"] else
           "não — falta: " + "; ".join(k for k, ok in a["conds"].items() if not ok), None, a["signal"]),
          ("Se entrasse agora: stop", f"{a['stop']:.2f} GLD" + (f" / {g(a['stop']):.2f} GOLD" if ratio else "")
           + f" (−{STOP_ADR * a['adr_pct']:.2%}, 1 ADR)", a["stop"], None),
          ("Se entrasse agora: alvo", f"{a['target']:.2f} GLD" + (f" / {g(a['target']):.2f} GOLD" if ratio else "")
           + f" (+{a['target'] / px - 1:.2%}, " + ("resistência seguinte)" if a["target_is_level"] else "+1 ADR, sem resistência)"),
           a["target"], None),
          ("Certeza estimada → alavancagem", f"{a['certainty']:.0%} (alvo a {a['target_adr']:.2f} ADR) → {a['lev_plan']}x"
           + f" — exposição {EXPO_MULT:.0f}× o capital, margem {EXPO_MULT / a['lev_plan']:.0%} do capital; "
           + f"um stop custaria ≈ {EXPO_MULT * STOP_ADR * a['adr_pct']:.1%} do capital", a["certainty"], None),
          ("Relação GOLD/GLD", f"{ratio:.3f}" if ratio else "?", ratio, None)]
    ts = datetime.now(timezone.utc)
    store.execute("DELETE FROM gold_state")
    for i, (k, v, n, ok) in enumerate(st):
        store.execute("INSERT INTO gold_state VALUES (?, ?, ?, ?, ?, ?)", [k, v, float(n) if n is not None else None, ok, i, ts])
    lv = []
    adr = a["adr"]

    def add(tipo, nome, v, origem):
        lv.append({"tipo": tipo, "nome": nome, "gld": float(v), "ouro": g(float(v)), "dist_pct": float(v) / px - 1,
                   "dist_adr": (float(v) - px) / adr, "origem": origem, "updated_at": ts})

    for when, v, src in a["supports"]:
        if v <= px * 1.002 and (px - v) <= 4 * adr:
            add("suporte", f"fundo {src} {when:%d/%m}" if hasattr(when, "strftime") else f"fundo {src}", v, src)
    for when, v, src in a["resistances"]:
        if v >= px * 0.998 and (v - px) <= 4 * adr:
            add("resistência", f"topo {src} {when:%d/%m}" if hasattr(when, "strftime") else f"topo {src}", v, src)
    fb = fib_levels(a["daily"], a["trend"])
    for nm, v in fb.items():
        if isinstance(v, float) and nm not in ("de", "até"):
            add("fibonacci", f"{nm} ({fb['swing']} {fb['de']:.2f}→{fb['até']:.2f})", v, "diário 60 sessões")
    for v, n in liquidity(a["resistances"], adr):
        if px <= v <= px + 6 * adr:
            add("liquidez", f"topos iguais ×{n} — stops de vendedores acima", v, "pivots")
    for v, n in liquidity(a["supports"], adr):
        if px - 6 * adr <= v <= px:
            add("liquidez", f"fundos iguais ×{n} — stops de compradores abaixo", v, "pivots")
    d = a["daily"]
    add("referência", "máximo de ontem", d["high"][-1], "diário")
    add("referência", "mínimo de ontem", d["low"][-1], "diário")
    wk = d.tail(5)
    add("referência", "máximo 5 sessões", wk["high"].max(), "diário")
    add("referência", "mínimo 5 sessões", wk["low"].min(), "diário")
    add("referência", "MM20 diária", a["mm20"], "diário")
    add("referência", "MM50 diária", a["mm50"], "diário")
    if a["mm200"]:
        add("referência", "MM200 diária", a["mm200"], "diário")
    seen, uniq = set(), []
    for x in lv:                                   # topos/fundos iguais adjacentes aparecem uma só vez
        key = (x["tipo"], round(x["gld"], 2))
        if key not in seen:
            seen.add(key)
            uniq.append(x)
    lv = uniq
    store.execute("DELETE FROM gold_levels")
    for x in lv:
        store.execute("INSERT INTO gold_levels VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      [x["tipo"], x["nome"], x["gld"], x["ouro"], x["dist_pct"], x["dist_adr"], x["origem"], ts])
    store.execute("DELETE FROM gold_bars")
    for r in candles[-160:]:
        store.execute("INSERT INTO gold_bars VALUES (?, ?, ?, ?, ?, ?)",
                      [datetime.fromisoformat(str(r["fromDate"]).replace("Z", "+00:00")), float(r["open"]), float(r["high"]),
                       float(r["low"]), float(r["close"]), ts])
    log.info("gold_refresh", signal=a["signal"], trend=a["trend"], rsi=round(a["rsi"], 1), cycle=round(a["cycle"]),
             levels=len(lv), ratio=ratio)
    return {"ok": True, "signal": a["signal"], "trend": a["trend"], "levels": len(lv), "ratio": ratio}
