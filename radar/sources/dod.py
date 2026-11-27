"""Anúncios diários de contratos do Departamento de Defesa (war.gov, ex-defense.gov), contratos ≥ $7,5M.

Publicados por volta das 17:00 de Washington. O RSS lista os artigos "Contracts for <data>"; cada parágrafo de um
artigo é um contrato: "<Empresa>, <Cidade>, <Estado>, is/was awarded a $<valor> <tipo> ...".
Parágrafos com vários adjudicatários ("will compete for each order") são ignorados: o valor é um teto partilhado.

A USAspending não é usada em tempo real: os contratos do DoD só lá aparecem com 90 dias de atraso, e os das
restantes agências já chegam pela Quiver.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from radar.sources.base import DiskCache, RateLimiter, SourceError

RSS_URL = "https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=400&Site=945&max=10"
P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)
AWARD_RE = re.compile(r"^(?P<company>[^,]+?),\*?\s.*?\b(?:is|was|has been|have been|were|are)\s+(?:being\s+)?awarded\b"
                      r".*?\$(?P<amount>[\d,]+(?:\.\d+)?)", re.S)
BRANCHES = {"ARMY", "NAVY", "AIR FORCE", "SPACE FORCE", "MARINE CORPS", "DEFENSE LOGISTICS AGENCY",
            "MISSILE DEFENSE AGENCY", "DEFENSE HEALTH AGENCY", "DEFENSE INFORMATION SYSTEMS AGENCY",
            "U.S. SPECIAL OPERATIONS COMMAND", "WASHINGTON HEADQUARTERS SERVICES", "DEFENSE THREAT REDUCTION AGENCY",
            "U.S. TRANSPORTATION COMMAND", "DEFENSE ADVANCED RESEARCH PROJECTS AGENCY"}


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s))).replace("\xa0", " ").strip()


def parse_rss(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text.strip())
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        if not link or "contracts for" not in title.lower():
            continue
        out.append({"title": title, "url": link,
                    "published": parsedate_to_datetime(pub).astimezone(timezone.utc) if pub else None})
    return out


def parse_awards(page_html: str) -> list[dict]:
    """Um dict por contrato com um só adjudicatário: company, amount, branch, text."""
    branch, out = None, []
    for raw in P_RE.findall(page_html):
        text = _clean(raw)
        if not text:
            continue
        if text.upper() in BRANCHES:
            branch = text.title()
            continue
        if text.upper().startswith("CORRECTION") or "will compete" in text.lower():
            continue
        m = AWARD_RE.match(text)
        if not m:
            continue
        head = text[:m.start("amount")]
        if head.count(";") >= 1 and " and " in head:  # lista de várias empresas antes do valor
            continue
        out.append({"company": m["company"].strip().rstrip("*").strip(),
                    "amount": float(m["amount"].replace(",", "")), "branch": branch, "text": text[:600]})
    return out


SUFFIXES = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LLC", "LP", "LTD", "LIMITED", "PLC",
            "HOLDINGS", "HOLDING", "GROUP", "THE", "NV", "SA", "AG", "CLASS", "A", "COMMON", "STOCK", "NEW", "DEL"}


def normalize_name(name: str) -> str:
    words = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("&", " AND ")).split()
    return " ".join(w for w in words if w not in SUFFIXES)


def build_name_index(names: dict[str, str]) -> dict[str, str]:
    """{ticker: nome} → {nome normalizado: ticker}; nomes ambíguos (vários tickers) ficam de fora."""
    idx: dict[str, set[str]] = {}
    for t, n in names.items():
        k = normalize_name(n)
        if k:
            idx.setdefault(k, set()).add(t)
    return {k: next(iter(v)) for k, v in idx.items() if len(v) == 1}


def match_company(company: str, aliases: list[tuple[re.Pattern, str]], name_index: dict[str, str]) -> str | None:
    for rx, ticker in aliases:
        if rx.search(company):
            return ticker or None  # alias vazio = empresa privada/estrangeira conhecida: não procurar mais
    return name_index.get(normalize_name(company))


def load_aliases(path: Path | str) -> list[tuple[re.Pattern, str]]:
    import yaml
    p = Path(path)
    if not p.exists():
        return []
    raw = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("aliases") or {}
    return [(re.compile(k, re.I), str(v or "").upper()) for k, v in raw.items()]


class DodSource:
    name = "dod"

    def __init__(self, cache_dir: Path | None = None, per_minute: float = 20, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=60, follow_redirects=True,
                                             headers={"User-Agent": "Mozilla/5.0 (compatible; radar-eventos)"})
        self.limiter = RateLimiter(per_minute)
        self.cache = DiskCache(cache_dir / self.name) if cache_dir else None

    def _get(self, url: str) -> str:
        self.limiter.wait()
        r = self.client.get(url)
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, url)
        return r.text

    def recent_articles(self) -> list[dict]:
        return parse_rss(self._get(RSS_URL))

    def article_awards(self, url: str) -> list[dict]:
        hit = self.cache.get(url, None) if self.cache else None
        page = hit if hit is not None else self._get(url)
        if self.cache and hit is None:
            self.cache.set(url, page)
        return parse_awards(page)
