"""Regras comuns de negociabilidade na eToro DEMO (decisões do utilizador, 2026-11-29):

- "Todos os tickers que não existem no eToro: move on, passa ao próximo — existe sempre outro trade."
  Existe = a pesquisa de instrumentos encontra o símbolo exato (a elegibilidade sozinha devolve uma resposta genérica
  mesmo para símbolos inexistentes, ex.: BOW, IQMX) E permite abrir posição.
- "Sempre que não permitir 2x, usa 1x." Por sentido: CFD 2x → CFD 1x → (só long) ação real 1x.
  O risco por posição fica igual: a margem ajusta-se à alavancagem (margem = risco / (alavancagem × stop)).
"""

from __future__ import annotations

PREFERRED_LEVERAGE = 2


def choose(configs: list[dict], direction: str, preferred: int = PREFERRED_LEVERAGE) -> tuple[int, str] | None:
    """(alavancagem, settlementType) para um sentido, ou None se a eToro não o permitir."""
    cfd = [set(c.get("leverageValues") or []) for c in configs
           if str(c.get("direction", "")).lower() == direction and str(c.get("settlementType", "")).lower() == "cfd"]
    if any(preferred in v for v in cfd):
        return preferred, "cfd"
    if any(1 in v for v in cfd):
        return 1, "cfd"
    if direction == "long" and any(str(c.get("direction", "")).lower() == "long"
                                   and str(c.get("settlementType", "")).lower() == "real"
                                   and 1 in (c.get("leverageValues") or []) for c in configs):
        return 1, "real"
    return None


def tradable(client, symbols: list[str], preferred: int = PREFERRED_LEVERAGE) -> dict[str, dict[str, tuple[int, str]]]:
    """{ticker: {"long": (alav., settlement), "short": (...)}} só para tickers que EXISTEM e se podem abrir."""
    exists = [s for s in dict.fromkeys(symbols) if client.instrument_id(s)]
    out: dict[str, dict[str, tuple[int, str]]] = {}
    for i in range(0, len(exists), 100):
        for s, e in client.eligibility(exists[i:i + 100]).items():
            if not e.get("allowOpenPosition"):
                continue
            ways = {d: c for d in ("long", "short") if (c := choose(e.get("leverageConfigs") or [], d, preferred))}
            if ways:
                out[s] = ways
    return out


def margin_for(equity: float, risk_pct: float, leverage: int, stop_pct: float) -> float:
    """Margem tal que a perda no stop = risk_pct × capital (2x → metade da margem de 1x, mesma exposição)."""
    return round(equity * risk_pct / (leverage * stop_pct), 2)


MIN_ORDER = 25.0      # abaixo disto a eToro recusa / não vale a ordem


def margin_from_cash(cash: float, risk_pct: float, leverage: int, stop_pct: float) -> float:
    """Decisão do utilizador (2026-12-02): a % de entrada é sempre sobre a CAIXA DISPONÍVEL, não sobre o capital
    total — assim há sempre espaço para novas posições (cada vez menores à medida que a caixa é usada).
    Devolve 0 se a margem ficar abaixo do mínimo de ordem."""
    amt = margin_for(max(float(cash), 0.0), risk_pct, leverage, stop_pct)
    return amt if MIN_ORDER <= amt <= cash else 0.0
