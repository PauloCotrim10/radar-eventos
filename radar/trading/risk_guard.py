"""Disjuntores de risco e kill switch da conta eToro DEMO (fase final do prompt #2, secção 4 e 6; 2026-12-03).

- Drawdown desde o máximo do capital (desde `start`): ≥ 10% → PARA as entradas novas (todas as estratégias);
  ≥ 15% → corta o risco a metade: fecha as posições em perda, da pior para a melhor, até libertar metade da margem
  investida (uma vez por episódio) e continua sem entradas. Volta a abrir quando o drawdown recupera para < 5%.
- Perda no dia ≥ 3% (face ao primeiro registo do dia, hora de NY) → sem entradas até ao dia seguinte.
- Perda na semana ≥ 6% (face ao primeiro registo da semana) → sem entradas até segunda-feira.
- Kill switch manual: ficheiro KILL_SWITCH na pasta de dados (`python -m radar killswitch on|off|status`) →
  nenhuma entrada nova; com `--close-all` também fecha tudo. Funciona com a tarefa a correr (não usa a base).
Os fechos por stop/alvo/tempo e as reconciliações continuam sempre — só as ENTRADAS são bloqueadas.
2026-12-07 (decisão do utilizador: "Ouro fora dos disjuntores"): o resultado das posições do Ouro zonas (exposição 5×
o capital) é retirado do capital medido aqui (`excluded_pnl`) e essas posições nunca entram no corte a metade
(`exclude_ids`); o Ouro também não é parado pelos disjuntores — só pelo kill switch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger

log = get_logger("trading.risk_guard")
NY = ZoneInfo("America/New_York")
LABEL = "Disjuntores (DEMO)"
DEFAULTS = {"enabled": True, "start": "2026-12-03", "dd_pause": 0.10, "dd_cut": 0.15, "dd_resume": 0.05,
            "daily_loss": 0.03, "weekly_loss": 0.06}
KILL_FILE = "KILL_SWITCH"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS equity_log (ts TIMESTAMPTZ PRIMARY KEY, equity DOUBLE, cash DOUBLE, positions INTEGER);
CREATE TABLE IF NOT EXISTS risk_state (key VARCHAR PRIMARY KEY, value VARCHAR, updated_at TIMESTAMPTZ);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _get(store, key: str) -> str | None:
    r = store.one("SELECT value FROM risk_state WHERE key = ?", [key])
    return r[0] if r else None


def _set(store, key: str, value: str | None) -> None:
    store.execute("DELETE FROM risk_state WHERE key = ?", [key])
    if value is not None:
        store.execute("INSERT INTO risk_state VALUES (?, ?, ?)", [key, value, datetime.now(timezone.utc)])


# ------------------------------------------------------------------------------------------ kill switch (ficheiro)
def kill_path(data_dir: Path) -> Path:
    return Path(data_dir) / KILL_FILE


def kill_on(data_dir: Path, close_all: bool = False, why: str = "manual") -> Path:
    p = kill_path(data_dir)
    p.write_text(f"{datetime.now(timezone.utc).isoformat()} {why}{' close_all' if close_all else ''}\n", encoding="utf-8")
    return p


def kill_off(data_dir: Path) -> bool:
    p = kill_path(data_dir)
    if p.exists():
        p.unlink()
        return True
    return False


def kill_status(data_dir: Path) -> str | None:
    p = kill_path(data_dir)
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


# ------------------------------------------------------------------------------------------ avaliação (pura)
@dataclass
class Status:
    allow: bool
    why: str
    dd: float = 0.0
    day: float = 0.0
    week: float = 0.0
    cut: bool = False


def evaluate(log_df: pl.DataFrame, now: datetime, cfg: dict | None = None, paused_dd: bool = False) -> Status:
    """log_df: ts (UTC), equity — registos desde `start`. paused_dd: o disjuntor de drawdown já estava ligado."""
    c = {**DEFAULTS, **(cfg or {})}
    if log_df.is_empty():
        return Status(True, "sem histórico de capital")
    eq = log_df.sort("ts")
    cur = float(eq["equity"][-1])
    peak = float(eq["equity"].max())
    dd = cur / peak - 1 if peak > 0 else 0.0
    nny = now.astimezone(NY)
    loc = eq.with_columns(d=pl.col("ts").dt.convert_time_zone(str(NY)).dt.date())
    d0 = loc.filter(pl.col("d") == nny.date())
    w0 = loc.filter(pl.col("d") >= nny.date() - timedelta(days=nny.weekday()))
    day = cur / float(d0["equity"][0]) - 1 if d0.height else 0.0
    week = cur / float(w0["equity"][0]) - 1 if w0.height else 0.0
    base = dict(dd=dd, day=day, week=week)
    if dd <= -c["dd_cut"]:
        return Status(False, f"drawdown {dd:.1%} ≥ {c['dd_cut']:.0%}: risco cortado a metade e sem entradas", cut=True, **base)
    if dd <= -c["dd_pause"] or (paused_dd and dd <= -c["dd_resume"]):
        return Status(False, f"drawdown {dd:.1%} (pausa a {c['dd_pause']:.0%}; retoma abaixo de {c['dd_resume']:.0%})", **base)
    if day <= -c["daily_loss"]:
        return Status(False, f"perda de {day:.1%} hoje (limite diário {c['daily_loss']:.0%})", **base)
    if week <= -c["weekly_loss"]:
        return Status(False, f"perda de {week:.1%} esta semana (limite semanal {c['weekly_loss']:.0%})", **base)
    return Status(True, f"ok (drawdown {dd:.1%}, dia {day:+.1%}, semana {week:+.1%})", **base)


def to_cut(positions: list[dict]) -> list[dict]:
    """Posições em perda, da pior para a melhor, até somarem metade da margem investida."""
    total = sum(float(p.get("amount") or 0) for p in positions)
    losers = sorted([p for p in positions if float((p.get("unrealizedPnL") or {}).get("pnL") or 0) < 0],
                    key=lambda p: float((p.get("unrealizedPnL") or {}).get("pnL") or 0))
    out, freed = [], 0.0
    for p in losers:
        if freed >= total / 2:
            break
        out.append(p)
        freed += float(p.get("amount") or 0)
    return out


# ------------------------------------------------------------------------------------------ passo (a cada 15 min)
def step(store, client, data_dir: Path, cfg: dict | None = None, now: datetime | None = None, notify=None,
         excluded_pnl=None, exclude_ids: set[str] | None = None) -> Status:
    """excluded_pnl(positions) → resultado acumulado (realizado + aberto) das estratégias fora dos disjuntores."""
    now = now or datetime.now(timezone.utc)
    c = {**DEFAULTS, **(cfg or {})}
    ensure(store)
    p = client.portfolio()
    allpos = p.get("positions") or []
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in allpos) + float(p.get("unrealizedPnL") or 0)
    if excluded_pnl is not None:
        eq -= float(excluded_pnl(allpos) or 0)          # capital medido SEM o Ouro
    pos = [x for x in allpos if str(x.get("positionID")) not in (exclude_ids or set())]
    store.execute("INSERT INTO equity_log VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING", [now, eq, cash, len(pos)])
    start = datetime.combine(date.fromisoformat(str(c["start"])), datetime.min.time(), timezone.utc)
    hist = store.query("SELECT ts, equity FROM equity_log WHERE ts >= ? ORDER BY ts", [start])
    was = _get(store, "state") or "ok"
    st = evaluate(hist, now, c, paused_dd=was in ("dd", "cut"))
    kill = kill_status(data_dir)
    if kill:
        st = Status(False, f"KILL SWITCH ligado ({kill})", st.dd, st.day, st.week)
        if "close_all" in kill and _get(store, "kill_closed") != kill:
            n = 0
            for x in allpos:                            # o kill switch fecha TUDO, Ouro incluído
                try:
                    client.close_position(int(x["positionID"]), int(x["instrumentID"]))
                    n += 1
                except Exception as exc:  # noqa: BLE001
                    log.warning("kill_close_failed", pid=x.get("positionID"), error=str(exc)[:150])
            _set(store, "kill_closed", kill)
            if notify:
                notify(f"🛑 <b>{LABEL}</b> — KILL SWITCH com fecho total: {n} de {len(allpos)} posições fechadas.")
    new = "kill" if kill else ("cut" if st.cut else ("dd" if "drawdown" in st.why and not st.allow else
                                                     ("pause" if not st.allow else "ok")))
    if st.cut and _get(store, "cut_done") != "1" and not kill:
        cut = to_cut(pos)
        n = 0
        for x in cut:
            try:
                client.close_position(int(x["positionID"]), int(x["instrumentID"]))
                n += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("cut_close_failed", pid=x.get("positionID"), error=str(exc)[:150])
        _set(store, "cut_done", "1")
        if notify:
            notify(f"✂️ <b>{LABEL}</b> — drawdown {st.dd:.1%}: risco cortado a metade ({n} posições em perda fechadas).")
    if new == "ok":
        _set(store, "cut_done", None)
    if new != was:
        _set(store, "state", new)
        if notify:
            icon = "✅" if new == "ok" else "⛔"
            notify(f"{icon} <b>{LABEL}</b> — {'entradas RETOMADAS' if new == 'ok' else 'entradas PARADAS'}: {st.why}. "
                   f"Capital ${eq:,.0f}.")
    _set(store, "allow", "1" if st.allow else "0")
    _set(store, "why", st.why)
    return st


def entries_allowed(store, data_dir: Path) -> tuple[bool, str]:
    """Consultado antes de cada passo de ENTRADA. O kill switch vale de imediato; o resto vem do último passo."""
    kill = kill_status(data_dir)
    if kill:
        return False, f"KILL SWITCH ligado ({kill})"
    try:
        ensure(store)
        allow, why = _get(store, "allow"), _get(store, "why")
    except Exception:  # noqa: BLE001
        return True, "disjuntores sem estado"
    return (allow != "0"), (why or "sem estado")
