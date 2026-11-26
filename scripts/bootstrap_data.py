"""Carga inicial: universo (Massive) + 5 anos de preços diários + liquidez + detalhes dos líquidos.

Uso: python scripts/bootstrap_data.py [--skip-details]
Pode ser interrompido e retomado: só pede os dias que ainda faltam (e tudo fica em cache).
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.core.config import settings  # noqa: E402
from radar.core.logging import get_logger, setup_logging  # noqa: E402
from radar.core.prices import backfill_prices  # noqa: E402
from radar.core.store import Store  # noqa: E402
from radar.core.universe import refresh_details, refresh_liquidity, refresh_reference  # noqa: E402
from radar.sources.massive import MassiveSource  # noqa: E402


def main() -> None:
    s = settings()
    setup_logging(s.secrets.all_values(), s.log_dir / "bootstrap.log")
    log = get_logger("bootstrap")
    store = Store(s.db_path)
    m = MassiveSource(s.secrets.massive_api_key, s.get("sources.massive.base_url"),
                      s.get("sources.massive.max_requests_per_minute", 300), s.cache_dir)
    refresh_reference(store, m)
    start = date.fromisoformat(str(s.get("sources.massive.history_start", "2021-11-29")))
    backfill_prices(store, m, start)
    refresh_liquidity(store, s.get("universe.min_avg_dollar_volume"), s.get("universe.min_price"))
    if "--skip-details" not in sys.argv:
        n = refresh_details(store, m, s.get("universe.market_cap_buckets"))
        log.info("details_done", tickers=n)
    summary = store.query("""SELECT count(*) total, count(*) FILTER (WHERE active) active,
                             count(*) FILTER (WHERE liquid) liquid,
                             count(*) FILTER (WHERE cap_bucket IS NOT NULL) with_cap FROM tickers""")
    log.info("bootstrap_done", **summary.row(0, named=True),
             price_rows=store.query("SELECT count(*) FROM prices_daily").item())
    store.close()


if __name__ == "__main__":
    main()
