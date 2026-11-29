"""Universo S&P 500 point-in-time (membros em cada data), reconstruído a partir de duas páginas da Wikipedia:

- "List of S&P 500 companies" (tabela `constituents`: membros atuais);
- "Historical components of the S&P 500" (tabela `changes`: entradas/saídas com data efetiva).

Começa nos membros de hoje e anda para trás no tempo, desfazendo cada alteração: antes da data efetiva, quem
entrou ainda não estava e quem saiu ainda estava. Resultado: intervalos [start, end) por ticker.

⚠️ Fonte gratuita, não licenciada (documentado em docs/TECHNICAL_RADAR_RECONNAISSANCE.md). A tabela de alterações é
completa para 2021–2026 (o nosso período de preços). Tickers que mudaram de nome usam o ticker atual: os preços da
Massive também estão guardados com o ticker atual (verificado: META tem histórico desde 2021).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from html import unescape
from html.parser import HTMLParser

import httpx
import polars as pl

from radar.core.logging import get_logger

log = get_logger("technical.universe")

PAGES = {"constituents": "List_of_S%26P_500_companies", "changes": "Historical_components_of_the_S%26P_500"}
MEMBERSHIP_SCHEMA = {"universe": pl.Utf8, "ticker": pl.Utf8, "start_date": pl.Date, "end_date": pl.Date,
                     "source": pl.Utf8}


class _Table(HTMLParser):
    """Extrai as linhas (texto das células) da <table id=...>; trata rowspan/colspan."""

    def __init__(self, table_id: str):
        super().__init__()
        self.tid, self.depth, self.rows = table_id, 0, []
        self._row: list | None = None
        self._cell: list | None = None
        self._span = (1, 1)
        self._pending: dict[int, list] = {}   # coluna → [texto, linhas restantes]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            if self.depth or a.get("id") == self.tid:
                self.depth += 1
        elif self.depth == 1 and tag == "tr":
            self._row = []
        elif self.depth == 1 and tag in ("td", "th") and self._row is not None:
            self._cell = []
            self._span = (int(a.get("rowspan", 1) or 1), int(a.get("colspan", 1) or 1))
        elif self.depth == 1 and tag in ("sup", "style") and self._cell is not None:
            self._cell.append("\x00")       # notas de rodapé [1] não contam

    def handle_endtag(self, tag):
        if tag == "table" and self.depth:
            self.depth -= 1
        elif self.depth == 1 and tag in ("sup", "style") and self._cell is not None:
            self._cell.append("\x01")
        elif self.depth == 1 and tag in ("td", "th") and self._cell is not None and self._row is not None:
            txt = re.sub(r"\x00.*?\x01", "", "".join(self._cell), flags=re.S)
            txt = re.sub(r"\s+", " ", unescape(txt)).strip()
            rs, cs = self._span
            for _ in range(cs):
                self._fill()
                col = len(self._row)
                self._row.append(txt)
                if rs > 1:
                    self._pending[col] = [txt, rs - 1]
            self._cell = None
        elif self.depth == 1 and tag == "tr" and self._row is not None:
            self._fill()
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def _fill(self):
        while len(self._row) in self._pending:
            col = len(self._row)
            txt, left = self._pending[col]
            self._row.append(txt)
            if left <= 1:
                del self._pending[col]
            else:
                self._pending[col][1] = left - 1

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_table(html: str, table_id: str) -> list[list[str]]:
    p = _Table(table_id)
    p.feed(html)
    return p.rows


def _date(s: str) -> date | None:
    for fmt in ("%B %d, %Y", "%Y-%m-%d", "%b %d, %Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    return None


def norm_ticker(t: str) -> str:
    return t.strip().upper().replace(".", "")   # BRK.B → BRKB (como a Massive guarda? ver alias abaixo)


def parse_constituents(html: str) -> list[str]:
    rows = parse_table(html, "constituents")
    head = rows[0]
    i = next(k for k, h in enumerate(head) if h.lower().startswith("symbol"))
    return sorted({r[i].strip() for r in rows[1:] if len(r) > i and r[i].strip()})


def parse_changes(html: str) -> pl.DataFrame:
    """(date, added, removed, reason) — uma linha por alteração (entrada e/ou saída)."""
    out = []
    for r in parse_table(html, "changes"):
        if len(r) < 5:
            continue
        d = _date(r[0])
        if d is None:   # cabeçalhos
            continue
        out.append({"date": d, "added": r[1].strip() or None, "removed": r[3].strip() or None,
                    "reason": r[5] if len(r) > 5 else ""})
    return pl.DataFrame(out, schema={"date": pl.Date, "added": pl.Utf8, "removed": pl.Utf8, "reason": pl.Utf8})


def build_membership(current: list[str], changes: pl.DataFrame, start: date, today: date,
                     universe: str = "sp500") -> pl.DataFrame:
    """Intervalos [start_date, end_date) de cada membro entre `start` e `today` (end_date nulo = ainda membro)."""
    members = set(current)
    since: dict[str, date] = {t: today for t in members}   # data desde a qual (a andar para trás) está dentro
    rows = []
    ch = changes.filter(pl.col("date") > start).sort("date", descending=True)
    end_of: dict[str, date | None] = {t: None for t in members}
    for c in ch.iter_rows(named=True):
        d, add, rem = c["date"], c["added"], c["removed"]
        if add and add in members:          # antes de d ainda não era membro → intervalo [d, fim)
            rows.append({"ticker": add, "start_date": d, "end_date": end_of.pop(add, None)})
            members.discard(add)
            since.pop(add, None)
        if rem and rem not in members:      # antes de d era membro → saiu em d
            members.add(rem)
            end_of[rem] = d
            since[rem] = d
    for t in members:                       # membros desde antes de `start`
        rows.append({"ticker": t, "start_date": start, "end_date": end_of.get(t)})
    df = pl.DataFrame(rows, schema={"ticker": pl.Utf8, "start_date": pl.Date, "end_date": pl.Date})
    return df.with_columns(universe=pl.lit(universe), source=pl.lit("wikipedia")).select(list(MEMBERSHIP_SCHEMA))


def members_on(membership: pl.DataFrame, d: date) -> list[str]:
    m = membership.filter((pl.col("start_date") <= d) & (pl.col("end_date").is_null() | (pl.col("end_date") > d)))
    return sorted(m["ticker"].to_list())


def membership_mask(membership: pl.DataFrame, prices: pl.DataFrame) -> pl.DataFrame:
    """Junta a `prices` (ticker, date, …) a coluna booleana `in_universe` (membro nessa data)."""
    j = prices.join(membership.select("ticker", "start_date", "end_date"), on="ticker", how="left")
    j = j.with_columns(in_universe=(pl.col("start_date").is_not_null() & (pl.col("date") >= pl.col("start_date"))
                                    & (pl.col("end_date").is_null() | (pl.col("date") < pl.col("end_date")))))
    return j.group_by(["ticker", "date"], maintain_order=True).agg(pl.col("in_universe").any()).join(
        prices, on=["ticker", "date"], how="right").select(*prices.columns, "in_universe")


def fetch(contact: str = "", client: httpx.Client | None = None) -> tuple[list[str], pl.DataFrame]:
    c = client or httpx.Client(timeout=60, headers={"User-Agent": f"radar-eventos/0.1 (research; {contact})"})
    html = {}
    for k, page in PAGES.items():
        r = c.get(f"https://en.wikipedia.org/api/rest_v1/page/html/{page}")
        r.raise_for_status()
        html[k] = r.text
    cur, ch = parse_constituents(html["constituents"]), parse_changes(html["changes"])
    log.info("sp500_fetched", constituents=len(cur), changes=ch.height)
    return cur, ch


def alias_to_prices(membership: pl.DataFrame, price_tickers: set[str]) -> pl.DataFrame:
    """A Wikipedia escreve BRK.B; a Massive guarda BRK.B ou BRKB conforme a fonte — escolher o que existe."""
    def pick(t: str) -> str:
        for cand in (t, t.replace(".", ""), t.replace(".", "-"), t.replace("-", ".")):
            if cand in price_tickers:
                return cand
        return t
    return membership.with_columns(pl.col("ticker").map_elements(pick, return_dtype=pl.Utf8))
