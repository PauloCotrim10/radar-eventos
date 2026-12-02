"""Revisão diária das POSIÇÕES ABERTAS na eToro DEMO, com uma convicção de 0 a 100 (pedido do utilizador, 2026-12-02).

Para cada posição aberta: estratégia que a abriu, preço de entrada e atual, stop (o stop móvel atual da eToro),
alvo de referência, resultado e convicção. SÓ conta DEMO (virtual).

Convicção abaixo de `close_below` (decisão do utilizador 2026-12-02, substitui o fecho automático): em vez de fechar,
APERTA o stop móvel para 2%–5% do preço atual — uma "segunda oportunidade" para o sinal reverter, com pouco a perder.
A distância é 1,5 × a variação diária média dos últimos 14 dias, limitada a [2%, 5%]; o stop só se aproxima do
preço, nunca se afasta. O fecho automático (auto_close) continua disponível na configuração, desligado.

Convicção = soma de 4 componentes (no sentido da posição; para um short tudo é invertido):
  tendência diária   0–35  fecho > MM20 (12) · MM20 a subir (8) · fecho > MM50 (8) · MM50 a subir (7)
  gatilho de 4h      0–25  fecho de 4h > MM11 (15) · MM11 a subir (10)   — o gatilho de entrada das estratégias
  folga até ao stop  0–25  (preço − stop) / distância inicial do stop: 0 R → 0, ≥ 2 R → 25
  impulso 5 dias     0–15  ≥ +5% → 15 · > 0 → 8 · ≤ 0 → 0
Sem dados para um componente → metade dos pontos (neutro).

Alvo de referência: as estratégias usam stop MÓVEL sem alvo fixo; mostra-se 3 R (3 × a distância do stop:
+30% com stop de 10%). No short de gaps o alvo é o fecho da véspera (o gap fechado).
Não foi validado em backtest: é uma regra de gestão pedida pelo utilizador e fica registada para avaliação.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import polars as pl

from radar.trading import diag

LABEL = "Gestão de posições (DEMO)"
STOP_PCT = {"RSI semanal": 0.10, "Tendência": 0.10, "Tendência 24/7": 0.10, "Consolidação + ORB": 0.10,
            "Short de gaps": 0.15}
DEFAULT_STOP = 0.10
TARGET_R = 3.0

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS position_review (
    position_id VARCHAR PRIMARY KEY, ticker VARCHAR, strategy VARCHAR, direction VARCHAR, instrument_id BIGINT,
    opened_at TIMESTAMPTZ, entry DOUBLE, price DOUBLE, stop DOUBLE, target DOUBLE, margin DOUBLE, leverage INTEGER,
    pnl DOUBLE, pnl_pct DOUBLE, conviction INTEGER, c_trend INTEGER, c_4h INTEGER, c_cushion INTEGER, c_mom INTEGER,
    why VARCHAR, low_days INTEGER, last_eval DATE, action VARCHAR, updated_at TIMESTAMPTZ
);
ALTER TABLE position_review ADD COLUMN IF NOT EXISTS tight_pct DOUBLE;          -- stop apertado a x% do preço
ALTER TABLE position_review ADD COLUMN IF NOT EXISTS tightened_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS position_closes (
    position_id VARCHAR PRIMARY KEY, ticker VARCHAR, strategy VARCHAR, closed_at TIMESTAMPTZ, conviction INTEGER,
    pnl DOUBLE, pnl_pct DOUBLE, why VARCHAR
);
"""

# (tabela, estratégia, sentido) — de onde vem cada posição
_SOURCES = [
    ("rsi_trades", "SELECT position_id, ticker, 'RSI semanal' AS strategy, 'long' AS direction, "
                   "NULL::DOUBLE AS prev_close FROM rsi_trades WHERE position_id IS NOT NULL"),
    ("tf_trades", "SELECT position_id, ticker, CASE WHEN origin = '24/7' THEN 'Tendência 24/7' ELSE 'Tendência' END "
                  "AS strategy, 'long' AS direction, NULL::DOUBLE AS prev_close FROM tf_trades WHERE position_id IS NOT NULL"),
    ("consol_trades", "SELECT position_id, ticker, 'Consolidação + ORB' AS strategy, direction, "
                      "NULL::DOUBLE AS prev_close FROM consol_trades WHERE position_id IS NOT NULL"),
    ("paper_trades", "SELECT position_id, ticker, 'Short de gaps' AS strategy, 'short' AS direction, "
                     "prev_close FROM paper_trades WHERE position_id IS NOT NULL"),
]


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def origin_map(store) -> dict[str, dict]:
    """position_id → {ticker, strategy, direction, prev_close, table}."""
    out: dict[str, dict] = {}
    for table, sql in _SOURCES:
        try:
            df = store.query(sql)
        except Exception:  # noqa: BLE001 — tabela ainda não criada
            continue
        for r in df.iter_rows(named=True):
            out[str(r["position_id"])] = {**r, "table": table}
    return out


# ------------------------------------------------------------------------------------------ pontuação (pura)
def _ma(closes: list[float], n: int, back: int = 0) -> float | None:
    seg = closes[: len(closes) - back] if back else closes
    return sum(seg[-n:]) / n if len(seg) >= n else None


def score(direction: str, entry: float, price: float, stop: float | None, stop_pct: float,
          daily: list[float] | None, h4: list[float] | None) -> dict:
    """Componentes e total (0–100). daily / h4: fechos por ordem cronológica (o último pode estar em curso)."""
    s = 1 if direction == "long" else -1
    weak: list[str] = []

    def above(a, b):
        return a is not None and b is not None and s * (a - b) > 0

    # tendência diária (35)
    if daily and len(daily) >= 20:
        c = daily[-1]
        m20, m20p, m50, m50p = _ma(daily, 20), _ma(daily, 20, 5), _ma(daily, 50), _ma(daily, 50, 5)
        parts = [(above(c, m20), 12, "abaixo da MM20 diária" if s > 0 else "acima da MM20 diária"),
                 (above(m20, m20p), 8, "MM20 diária contra"),
                 (above(c, m50) if m50 else None, 8, "do lado errado da MM50"),
                 (above(m50, m50p) if m50p else None, 7, "MM50 diária contra")]
        trend = 0
        for ok, pts, why in parts:
            if ok is None:
                trend += pts // 2
            elif ok:
                trend += pts
            else:
                weak.append(why)
    else:
        trend = 17
    # gatilho de 4h (25)
    if h4 and len(h4) >= 12:
        c4, m11, m11p = h4[-1], _ma(h4, 11), _ma(h4, 11, 1)
        g = (15 if above(c4, m11) else 0) + (10 if above(m11, m11p) else 0)
        if not above(c4, m11):
            weak.append("4h do lado errado da MM11")
        elif not above(m11, m11p):
            weak.append("MM11 de 4h contra")
    else:
        g = 12
    # folga até ao stop (25)
    risk = entry * stop_pct
    st = stop if stop else entry * (1 - s * stop_pct)
    r = s * (price - st) / risk if risk > 0 else 1.0
    cushion = int(round(max(0.0, min(r, 2.0)) / 2.0 * 25))
    if r < 0.5:
        weak.append(f"a {max(r, 0):.1f} R do stop")
    # impulso 5 dias (15)
    if daily and len(daily) >= 6:
        m = s * (daily[-1] / daily[-6] - 1)
        mom = 15 if m >= 0.05 else 8 if m > 0 else 0
        if m <= 0:
            weak.append(f"5 dias {m:+.1%} contra")
    else:
        mom = 7
    total = int(max(0, min(100, trend + g + cushion + mom)))
    return {"conviction": total, "c_trend": int(trend), "c_4h": int(g), "c_cushion": cushion, "c_mom": int(mom),
            "why": "; ".join(weak) if weak else "tudo a favor"}


def tight_distance(daily: list[float] | None, lo: float = 0.02, hi: float = 0.05) -> float:
    """1,5 × a variação diária média (14 dias), limitada a [lo, hi]; sem histórico → meio do intervalo."""
    if not daily or len(daily) < 15:
        return round((lo + hi) / 2, 4)
    moves = [abs(daily[i] / daily[i - 1] - 1) for i in range(len(daily) - 14, len(daily))]
    return round(min(hi, max(lo, 1.5 * sum(moves) / len(moves))), 4)


def tightened_stop(direction: str, price: float, stop: float | None, dist: float) -> float | None:
    """Novo stop a `dist` do preço, só se ficar MAIS perto do que o atual (nunca afasta o stop)."""
    new = price * (1 - dist) if direction == "long" else price * (1 + dist)
    if stop and (new <= stop * 1.001 if direction == "long" else new >= stop * 0.999):
        return None
    return round(new, 6)


BE_TRIGGER = 0.05   # regra permanente do utilizador (2026-12-02): +5% no preço a favor → stop para break-even


_BEST: dict[str, float] = {}   # position_id → melhor preço a favor já visto desde a entrada (máximo long / mínimo short)


def best_since_open(client, pid: str, iid: int, s: int, opened: str | None, price: float,
                    now: datetime) -> float:
    """Melhor preço a favor desde a abertura: máximos (long) / mínimos (short) das velas de 1h + preço atual.
    1.ª vez por posição: lê o histórico desde a entrada; depois só as últimas 3 velas (picos entre verificações)."""
    hours = 3
    if pid not in _BEST:
        try:
            age_h = (now - datetime.fromisoformat(str(opened).replace("Z", "+00:00"))).total_seconds() / 3600
            hours = int(min(1000, max(3, age_h + 2)))
        except (TypeError, ValueError):
            hours = 200
    try:
        rows = client.candles(iid, "OneHour", hours)
    except Exception:  # noqa: BLE001
        rows = []
    start = str(opened or "")[:13]                              # só velas a partir da hora de entrada
    vals = [float(r["high" if s > 0 else "low"]) for r in rows
            if r.get("high") is not None and str(r.get("fromDate", ""))[:13] >= start]
    cands = vals + [price] + ([_BEST[pid]] if pid in _BEST else [])
    _BEST[pid] = max(cands) if s > 0 else min(cands)
    return _BEST[pid]


def breakeven_all(store, client, trigger: float = BE_TRIGGER, now: datetime | None = None, notify=None) -> list[str]:
    """REGRA PERMANENTE: TODAS as posições abertas (qualquer estratégia) que TOCARAM +5% a favor desde a entrada
    (máximo/mínimo das velas de 1h, não só o preço do momento — um pico entre verificações também conta) e com o
    stop ainda do lado da perda → stop (móvel) para o preço de entrada. Nunca afasta um stop já acima da entrada."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    origin = origin_map(store)
    out = []
    pos = client.portfolio().get("positions") or []
    live = {str(p.get("positionID")) for p in pos}
    for k in [k for k in _BEST if k not in live]:
        _BEST.pop(k, None)
    for p in pos:
        pid, iid = str(p.get("positionID")), int(p.get("instrumentID"))
        s = 1 if p.get("isBuy") else -1
        entry = float(p.get("openRate") or 0)
        price = float((p.get("unrealizedPnL") or {}).get("closeRate") or 0)
        stop = float(p.get("stopLossRate") or 0) or None
        if entry <= 0 or price <= 0:
            continue
        if stop and s * (stop - entry) >= 0:                   # já em break-even ou melhor
            continue
        best = best_since_open(client, pid, iid, s, p.get("openDateTime"), price, now)
        if s * (best / entry - 1) < trigger:
            continue
        if s * (price - entry) <= 0:                           # voltou à entrada/perda: stop na entrada seria
            diag.log_check(store, "posicoes", (origin.get(pid) or {}).get("ticker") or f"#{iid}", "break-even pendente",
                           f"tocou {s * (best / entry - 1):+.1%} mas o preço ({price}) já está na entrada")
            continue                                           # recusado; tenta na próxima verificação
        ticker = (origin.get(pid) or {}).get("ticker") or f"#{iid}"
        try:
            client.update_stop(int(pid), round(entry, 6), request_id=f"be|{pid}", trailing=True)
        except Exception as exc:  # noqa: BLE001 — tenta outra vez na hora seguinte
            diag.log_check(store, "posicoes", ticker, "break-even falhou", str(exc)[:200])
            continue
        o = origin.get(pid) or {}
        if o.get("table") in ("rsi_trades", "tf_trades", "consol_trades"):
            try:
                store.execute(f"UPDATE {o['table']} SET stop_price = ?, updated_at = ? WHERE position_id = ?",
                              [entry, now, pid])
            except Exception:  # noqa: BLE001 — registo auxiliar; o stop na eToro já foi movido
                pass
        diag.log_check(store, "posicoes", ticker, "BREAK-EVEN",
                       f"tocou {s * (best / entry - 1):+.1%} (agora {s * (price / entry - 1):+.1%}): stop {stop} → {entry}")
        out.append(ticker)
        if notify:
            notify(f"🛡️ <b>{LABEL}</b> — {ticker} {'LONG' if s > 0 else 'SHORT'} chegou a {s * (best / entry - 1):+.1%} "
                   f"a favor (agora {s * (price / entry - 1):+.1%}): stop movido para break-even ({entry:g}). "
                   "Já não pode dar perda.")
    return out


def target_for(strategy: str, direction: str, entry: float, prev_close: float | None) -> float:
    if strategy == "Short de gaps" and prev_close:
        return float(prev_close)
    sp = STOP_PCT.get(strategy, DEFAULT_STOP)
    return round(entry * (1 + (TARGET_R * sp if direction == "long" else -TARGET_R * sp)), 4)


# ------------------------------------------------------------------------------------------ revisão diária
def _closes(client, iid: int, interval: str, count: int) -> list[float]:
    try:
        rows = client.candles(iid, interval, count)
    except Exception:  # noqa: BLE001
        return []
    rows = sorted(rows, key=lambda r: str(r.get("fromDate")))
    return [float(r["close"]) for r in rows if r.get("close") is not None]


def review(store, client, now: datetime | None = None, notify=None, *, close_below: int = 30, confirm_days: int = 2,
           min_age_days: int = 3, auto_close: bool = False, count_day: bool = True, tighten: bool = True,
           tight_min: float = 0.02, tight_max: float = 0.05) -> pl.DataFrame:
    """Revê todas as posições abertas; convicção < close_below → aperta o stop (tighten) e, só se auto_close,
    fecha as de convicção baixa persistente. count_day=False (atualizações de 4 em 4 h) não conta dias nem fecha."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    ensure(store)
    origin = origin_map(store)
    prev = {r["position_id"]: r for r in store.query("SELECT * FROM position_review").iter_rows(named=True)}
    pos = client.portfolio().get("positions") or []
    rows, closed = [], []
    for p in pos:
        pid = str(p.get("positionID"))
        iid = int(p.get("instrumentID"))
        o = origin.get(pid) or {}
        direction = o.get("direction") or ("long" if p.get("isBuy") else "short")
        strategy = o.get("strategy") or "manual / teste"
        ticker = o.get("ticker") or f"#{iid}"
        u = p.get("unrealizedPnL") or {}
        entry = float(p.get("openRate") or 0)
        price = float(u.get("closeRate") or entry)
        stop = float(p.get("stopLossRate") or 0) or None
        margin = float(p.get("amount") or 0)
        pnl = float(u.get("pnL") or 0)
        sp = STOP_PCT.get(strategy, DEFAULT_STOP)
        daily = _closes(client, iid, "OneDay", 80)
        sc = score(direction, entry, price, stop, sp, daily, _closes(client, iid, "FourHours", 40))
        old = prev.get(pid) or {}
        low = int(old.get("low_days") or 0)
        if count_day and old.get("last_eval") != today:
            low = low + 1 if sc["conviction"] < close_below else 0
        elif not count_day and sc["conviction"] >= close_below:
            low = 0
        opened = p.get("openDateTime")
        opened_at = datetime.fromisoformat(str(opened).replace("Z", "+00:00")) if opened else None
        age = (now - opened_at).days if opened_at else 0
        action = "manter"
        tight_pct, tightened_at = old.get("tight_pct"), old.get("tightened_at")
        if sc["conviction"] < close_below:
            action = f"vigiar ({low}/{confirm_days} dias abaixo de {close_below})"
            if tighten:
                dist = tight_distance(daily, tight_min, tight_max)
                new = tightened_stop(direction, price, stop, dist)
                if new is None:
                    action = f"stop já apertado ({abs(price / stop - 1):.1%} do preço) — 2.ª oportunidade" if stop else action
                else:
                    try:
                        client.update_stop(int(pid), new, request_id=f"tight|{pid}|{now:%Y%m%d%H}", trailing=True)
                        action = f"stop APERTADO a {dist:.1%} do preço (2.ª oportunidade)"
                        diag.log_check(store, "posicoes", ticker, "STOP APERTADO",
                                       f"convicção {sc['conviction']}: stop {stop} → {new:.4f} ({dist:.1%}); {sc['why']}")
                        if notify:
                            notify(f"🪢 <b>{LABEL}</b> — {ticker} ({strategy}) com convicção {sc['conviction']}/100 "
                                   f"({sc['why']}). Stop móvel apertado de {stop} para {new:.4f} ({dist:.1%} do preço): "
                                   "2.ª oportunidade para o sinal reverter.")
                        stop, tight_pct, tightened_at = new, dist, now
                    except Exception as exc:  # noqa: BLE001
                        action = f"aperto do stop recusado: {str(exc)[:120]}"
        if auto_close and count_day and low >= confirm_days and age >= min_age_days:
            try:
                client.close_position(int(pid), iid)
                action = "FECHADA (convicção baixa)"
                closed.append({"position_id": pid, "ticker": ticker, "strategy": strategy, "closed_at": now,
                               "conviction": sc["conviction"], "pnl": pnl, "pnl_pct": pnl / margin if margin else None,
                               "why": sc["why"]})
                if o.get("table"):
                    store.execute(f"UPDATE {o['table']} SET status = 'closed', note = ?, updated_at = ? "
                                  "WHERE position_id = ?", [f"fechada por convicção baixa ({sc['conviction']})", now, pid])
                diag.log_check(store, "posicoes", ticker, "FECHADA", f"convicção {sc['conviction']}: {sc['why']}")
                if notify:
                    notify(f"✂️ <b>{LABEL}</b> — fechei {ticker} ({strategy}) por convicção baixa "
                           f"{sc['conviction']}/100 há {low} dias ({sc['why']}). Resultado ${pnl:+,.2f}. "
                           "Caixa libertada para operações de maior convicção.")
            except Exception as exc:  # noqa: BLE001
                action = f"fecho recusado: {str(exc)[:120]}"
        rows.append({"position_id": pid, "ticker": ticker, "strategy": strategy, "direction": direction,
                     "instrument_id": iid, "opened_at": opened_at, "entry": entry, "price": price, "stop": stop,
                     "target": target_for(strategy, direction, entry, o.get("prev_close")), "margin": margin,
                     "leverage": int(p.get("leverage") or 1), "pnl": pnl, "pnl_pct": pnl / margin if margin else None,
                     **sc, "low_days": low, "last_eval": today if count_day else old.get("last_eval"),
                     "action": action, "tight_pct": tight_pct, "tightened_at": tightened_at, "updated_at": now})
    store.execute("DELETE FROM position_review")
    if rows:
        keep = [r for r in rows if not r["action"].startswith("FECHADA")]
        if keep:
            store.upsert_df("position_review", pl.DataFrame(keep, infer_schema_length=None))
    if closed:
        store.upsert_df("position_closes", pl.DataFrame(closed, infer_schema_length=None))
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()
