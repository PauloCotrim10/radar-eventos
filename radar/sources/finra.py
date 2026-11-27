"""FINRA — dados públicos, sem chave.

- Reg SHO short sale volume diário (ficheiro por dia, todas as ações): cdn.finra.org/equity/regsho/daily/
- Consolidated short interest quinzenal (API pública): api.finra.org ... consolidatedShortInterest
  Datas de liquidação ~dia 15 e fim do mês; publicação ~7–8 dias úteis depois (→ public_time conservador).
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from pathlib import Path

import httpx
import polars as pl

from radar.sources.base import HttpSource, SourceError

SI_URL = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
SI_FIELDS = ["symbolCode", "settlementDate", "currentShortPositionQuantity", "previousShortPositionQuantity",
             "changePercent", "daysToCoverQuantity", "averageDailyVolumeQuantity"]
PUBLICATION_LAG_DAYS = 12  # calendário; conservador face aos ~8 dias úteis reais


def parse_regsho(text: str) -> pl.DataFrame:
    # linhas de dados começam por YYYYMMDD|; o trailer (contagem de registos) não tem separador
    lines = [l for l in text.splitlines() if l.startswith("Date|") or (l[:8].isdigit() and l[8:9] == "|")]
    if len(lines) <= 1:
        return pl.DataFrame()
    df = pl.read_csv(io.StringIO("\n".join(lines)), separator="|", infer_schema_length=0)
    return df.select(
        pl.col("Date").str.to_date("%Y%m%d").alias("date"),
        pl.col("Symbol").alias("ticker"),
        pl.col("ShortVolume").cast(pl.Float64).alias("short_volume"),
        pl.col("TotalVolume").cast(pl.Float64).alias("total_volume"),
    ).with_columns((pl.col("short_volume") / pl.col("total_volume")).alias("short_ratio"))


def settlement_candidates(today: date, n: int = 6) -> list[date]:
    """Dias 15 e último dia de cada mês (recuando para o dia útil anterior), do mais recente para o mais antigo."""
    out: list[date] = []
    y, m = today.year, today.month
    while len(out) < n * 2:
        first_next = date(y + (m == 12), (m % 12) + 1, 1)
        for d in (first_next - timedelta(days=1), date(y, m, 15)):
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            if d <= today:
                out.append(d)
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return sorted(set(out), reverse=True)[:n]


class FinraSource(HttpSource):
    name = "finra"

    def __init__(self, cache_dir: Path | None = None, per_minute: float = 60,
                 client: httpx.Client | None = None) -> None:
        super().__init__("https://cdn.finra.org", {"User-Agent": "radar-eventos/0.1", "Accept": "application/json"},
                         per_minute, cache_dir, client=client)

    def short_volume(self, day: date) -> pl.DataFrame:
        url = f"{self.base_url}/equity/regsho/daily/CNMSshvol{day:%Y%m%d}.txt"
        if self.cache and day < date.today():
            hit = self.cache.get(url, None)
            if hit is not None:
                return parse_regsho(hit)
        self.limiter.wait()
        r = self.client.get(url)
        if r.status_code in (403, 404):
            return pl.DataFrame()
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, r.text[:120])
        if self.cache and day < date.today():
            self.cache.set(url, r.text)
        return parse_regsho(r.text)

    def short_volume_range(self, start: date, end: date) -> pl.DataFrame:
        frames = []
        d = start
        while d <= end:
            if d.weekday() < 5:
                df = self.short_volume(d)
                if not df.is_empty():
                    frames.append(df)
            d += timedelta(days=1)
        return pl.concat(frames) if frames else pl.DataFrame()

    def short_interest(self, settlement: date) -> pl.DataFrame:
        key = f"{SI_URL}?{settlement}"
        if self.cache:
            hit = self.cache.get(key, None if settlement < date.today() - timedelta(days=20) else 6 * 3600)
            if hit is not None:
                return pl.DataFrame(hit, infer_schema_length=None) if hit else pl.DataFrame()
        rows: list[dict] = []
        offset = 0
        while True:
            self.limiter.wait()
            r = self.client.post(SI_URL, json={
                "limit": 5000, "offset": offset, "fields": SI_FIELDS,
                "compareFilters": [{"compareType": "equal", "fieldName": "settlementDate",
                                    "fieldValue": settlement.isoformat()}]})
            if r.status_code == 204 or not r.text.strip():
                break
            if r.status_code >= 400:
                raise SourceError(self.name, r.status_code, r.text[:120])
            batch = r.json()
            rows.extend(batch)
            if len(batch) < 5000:
                break
            offset += 5000
        if self.cache and rows:
            self.cache.set(key, rows)
        return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()

    def latest_short_interest(self, today: date | None = None) -> tuple[date | None, pl.DataFrame]:
        for d in settlement_candidates(today or date.today()):
            df = self.short_interest(d)
            if not df.is_empty():
                return d, df
        return None, pl.DataFrame()
