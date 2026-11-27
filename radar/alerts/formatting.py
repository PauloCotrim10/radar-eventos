"""Texto dos alertas (português, horas em Europe/Lisbon, HTML do Telegram)."""

from __future__ import annotations

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from radar.core.scoring import TickerScore
from radar.core.signal import Signal

LISBON = ZoneInfo("Europe/Lisbon")

STRATEGY_PT = {
    "insiders": "Insiders", "contracts": "Contratos públicos", "congress": "Congresso",
    "money_flow": "Money flow", "earnings_pead": "Resultados", "prediction": "Prediction markets",
    "structural": "Eventos estruturais", "altdata": "Dados alternativos", "watchlist": "Watchlist",
    "social": "Social",
}
EVENT_PT = {
    "insider_cluster": "Cluster de compras de insiders", "insider_buy": "Compra de insider",
    "material_contract": "Contrato material", "contract": "Contrato público",
    "congress_cluster": "Vários congressistas", "congress_trade": "Trade de congressista",
    "buyback_announced": "Novo programa de recompra", "spinoff_announced": "Spin-off anunciado",
    "app_breakout": "App a subir na App Store", "patent_surge": "Pico de patentes", "manual_note": "Nota manual",
    "social_trend": "Tendência social exponencial", "prediction_jump": "Salto em prediction market",
    "earnings_surprise": "Surpresa nos resultados",
}
DIR_PT = {"bull": "🟢 ALTA", "bear": "🔴 BAIXA", "neutral": "⚪ NEUTRO"}


def lisbon(dt: datetime) -> str:
    return dt.astimezone(LISBON).strftime("%d/%m %H:%M")


def money(v: float | None) -> str:
    if v is None:
        return "n/d"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(v) >= div:
            return f"${v / div:.1f}{suf}"
    return f"${v:.0f}"


def describe(sig: Signal) -> str:
    m = sig.meta
    if sig.strategy == "insiders":
        who = ", ".join(m.get("titles") or []) or f"{m.get('n_insiders')} insider(s)"
        return f"{m.get('n_insiders')} insider(s), {money(m.get('total_value'))} — {escape(who)}"
    if sig.strategy == "contracts":
        basis = "da receita" if m.get("materiality_basis") == "revenue" else "do market cap"
        return (f"{money(m.get('total'))} ({m.get('materiality', 0) * 100:.1f}% {basis}) — "
                f"{escape(', '.join(m.get('agencies') or [])[:80])}")
    if sig.strategy == "congress":
        return f"{m.get('n_members')} membro(s), ≥{money(m.get('amount_min'))} — {escape(', '.join(m.get('members') or [])[:80])}"
    return escape(str({k: v for k, v in m.items() if k != 'dedup_key'})[:150])


def format_alert(ts: TickerScore, signals: list[Signal], meta: dict, price: tuple | None,
                 header: str = "ALERTA") -> str:
    strategies = sorted({s.strategy for s in signals})
    horizon = max((s.expected_horizon for s in signals), default=0)
    conf = max((s.confidence for s in signals), default=0)
    lines = [
        f"<b>🚨 {header}: {escape(ts.ticker)}</b> {DIR_PT[ts.direction.value]}",
        f"Score <b>{ts.score:.0f}</b>/100 · confiança {conf:.2f} · horizonte {horizon}d",
        f"Estratégias: {', '.join(STRATEGY_PT.get(s, s) for s in strategies)}"
        + (" · ⭐ combinação prioritária" if ts.priority_combo else ""),
    ]
    liq = meta.get("avg_dollar_volume_20d")
    px = f"{price[1]:.2f} (fecho {price[0].strftime('%d/%m')})" if price else "n/d"
    lines.append(f"Preço {px} · volume médio {money(liq)}/dia · {meta.get('cap_bucket') or 'cap n/d'}"
                 + ("" if meta.get("liquid", True) else " · ⚠️ pouco líquido"))
    lines.append("")
    for s in sorted(signals, key=lambda x: x.public_time, reverse=True)[:5]:
        lines.append(f"• <b>{EVENT_PT.get(s.event_type, s.event_type)}</b> ({lisbon(s.public_time)}): {describe(s)}")
        if s.evidence:
            lines.append(f"  <a href=\"{escape(s.evidence[0])}\">evidência</a>")
    lines.append("\n<i>Só sinal — sem ordens reais.</i>")
    return "\n".join(lines)
