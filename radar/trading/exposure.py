"""Limite de posições por GRUPO correlacionado (2026-12-02).

As posições abertas eram quase a mesma aposta: tudo long a 2x, com 8 índices (SPX500, NSDQ100, DJ30, GER40, UK100,
FRA40, EUSTX50, JPN225) e 8 criptomoedas que sobem e descem juntos. Regra: no máximo `max_per_group` (3) posições
abertas por grupo, contando TODAS as estratégias. Ações: grupo = setor (tabela tickers); sem setor conhecido → sem
limite. Ativos 24/7: grupos fixos abaixo. Só trava ENTRADAS novas; não fecha posições já abertas.
"""

from __future__ import annotations

from collections import Counter

GROUPS_247 = {
    "cripto": ["BTC", "ETH", "SOL", "XRP", "ADA", "BNB", "DOGE", "LTC"],
    "metais": ["GOLD", "SILVER", "PLATINUM"],
    "energia": ["OIL", "NATGAS"],
    "índices": ["SPX500", "NSDQ100", "DJ30", "GER40", "UK100", "FRA40", "EUSTX50", "JPN225", "HKG50", "AUS200",
                "CHINA50"],
}
_BY_SYMBOL = {s: g for g, syms in GROUPS_247.items() for s in syms}
MAX_PER_GROUP = 3

_OPEN_SQL = [
    "SELECT ticker FROM tf_trades WHERE status IN ('submitted', 'open')",
    "SELECT ticker FROM rsi_trades WHERE status IN ('submitted', 'open', 'closing')",
    "SELECT ticker FROM consol_trades WHERE status IN ('submitted', 'open')",
]


def group_of(ticker: str, sectors: dict | None = None) -> str | None:
    if ticker in _BY_SYMBOL:
        return _BY_SYMBOL[ticker]
    sec = (sectors or {}).get(ticker)
    return f"setor: {sec}" if sec else None


def open_groups(store, sectors: dict | None = None) -> Counter:
    """Quantas posições abertas há em cada grupo (todas as estratégias da eToro DEMO; uma por ticker)."""
    tickers: set[str] = set()
    for sql in _OPEN_SQL:
        try:
            tickers |= set(store.query(sql)["ticker"].to_list())
        except Exception:  # noqa: BLE001 — tabela ainda não criada
            continue
    return Counter(g for g in (group_of(t, sectors) for t in tickers) if g)


def allows(ticker: str, counts: Counter, sectors: dict | None = None, limit: int | None = None) -> tuple[bool, str]:
    g = group_of(ticker, sectors)
    lim = MAX_PER_GROUP if limit is None else limit
    if g is None or lim <= 0:
        return True, ""
    if counts.get(g, 0) >= lim:
        return False, f"já há {counts[g]} posições no grupo {g} (máximo {lim}): risco concentrado"
    return True, g
