"""Quiver Quantitative API — plano Trader.

Endpoints confirmados no smoke test (2026-11-26): /live/insiders, /live/congresstrading, /live/govcontractsall,
/live/lobbying, /live/sec13fchanges, /live/offexchange, /live/allpatents, /bulk/congresstrading,
/historical/{govcontractsall,congresstrading,lobbying,offexchange}/{ticker}.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import polars as pl

from radar.sources.base import HttpSource

LIVE_TTL = 15 * 60
HIST_TTL = 24 * 3600


class QuiverSource(HttpSource):
    name = "quiver"

    def __init__(self, api_key: str, base_url: str = "https://api.quiverquant.com/beta", per_minute: float = 30,
                 cache_dir: Path | None = None, client: httpx.Client | None = None) -> None:
        super().__init__(base_url, {"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                         per_minute, cache_dir, timeout=120, client=client)

    def _df(self, path: str, ttl: float | None, params: dict | None = None) -> pl.DataFrame:
        data = self.get_json(path, params, ttl=ttl)
        if not isinstance(data, list) or not data:
            return pl.DataFrame()
        return pl.DataFrame(data, infer_schema_length=None)

    def insiders(self) -> pl.DataFrame:
        return self._df("/live/insiders", LIVE_TTL)

    def gov_contracts(self) -> pl.DataFrame:
        return self._df("/live/govcontractsall", LIVE_TTL)

    def gov_contracts_history(self, ticker: str) -> pl.DataFrame:
        return self._df(f"/historical/govcontractsall/{ticker}", HIST_TTL)

    def congress(self) -> pl.DataFrame:
        return self._df("/live/congresstrading", LIVE_TTL)

    def congress_bulk(self) -> pl.DataFrame:
        return self._df("/bulk/congresstrading", HIST_TTL)

    def lobbying(self) -> pl.DataFrame:
        return self._df("/live/lobbying", LIVE_TTL)

    def sec13f_changes(self) -> pl.DataFrame:
        return self._df("/live/sec13fchanges", LIVE_TTL)

    SEC13F_PAGE_SIZE = 10_000

    def sec13f_changes_day(self, day, page: int = 1) -> pl.DataFrame:
        """Alterações de 13F entregues num dia (histórico desde ~nov/2021), páginas de 10 000 linhas.

        Sem cache em disco: um trimestre são centenas de páginas; o que interessa fica em `f13f_buys`.
        """
        return self._df("/live/sec13fchanges", 0, {"date": f"{day:%Y%m%d}", "page": page})

    def patents(self) -> pl.DataFrame:
        """Patentes recentes (~1 mês): Date, Ticker, PatentNumber, Title, IPC, Claims, Abstract."""
        return self._df("/live/allpatents", HIST_TTL / 2)

    def off_exchange(self) -> pl.DataFrame:
        return self._df("/live/offexchange", LIVE_TTL)

    def off_exchange_history(self, ticker: str) -> pl.DataFrame:
        return self._df(f"/historical/offexchange/{ticker}", HIST_TTL)
