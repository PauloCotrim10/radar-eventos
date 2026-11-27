"""SEC EDGAR — Schedule 13D/13G (e outros formulários) pelos índices diários e pelo feed "current".

Regras da SEC: User-Agent identificado (nome + email) e no máximo 10 pedidos/segundo.
Desde dez/2024 os formulários chamam-se "SCHEDULE 13D", "SCHEDULE 13G" (e /A); os antigos "SC 13D"/"SC 13G"
continuam a aparecer no histórico. Cada entrega aparece duas vezes: para a empresa-alvo (Subject) e para quem
entrega (Filed by).
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import polars as pl

from radar.sources.base import HttpSource, SourceError

FORMS_13DG = ("SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A",
              "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A")
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
TITLE_RE = re.compile(r"^(?P<form>.+?) - (?P<name>.+) \((?P<cik>\d{10})\) \((?P<role>[^)]+)\)$")


def normalize_form(form: str) -> str:
    f = form.strip().upper().replace("SC 13", "SCHEDULE 13")
    return f


def parse_form_index(text: str, forms: tuple[str, ...] = FORMS_13DG) -> pl.DataFrame:
    """Lê um form.YYYYMMDD.idx (largura fixa) e devolve form, company, cik, date_filed, filename."""
    rows = []
    started = False
    for line in text.splitlines():
        if line.startswith("-----"):
            started = True
            continue
        if not started or not line.strip():
            continue
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) < 5:
            continue
        form, cik, dfiled, fname = parts[0], parts[-3], parts[-2], parts[-1]
        company = " ".join(parts[1:-3])
        if form.upper() not in forms:
            continue
        rows.append({"form": normalize_form(form), "company": company, "cik": cik.zfill(10),
                     "date_filed": dfiled, "filename": fname})
    if not rows:
        return pl.DataFrame(schema={"form": pl.Utf8, "company": pl.Utf8, "cik": pl.Utf8, "date_filed": pl.Utf8,
                                    "filename": pl.Utf8})
    return pl.DataFrame(rows)


def parse_current_atom(xml_text: str) -> pl.DataFrame:
    """Feed 'getcurrent' (Atom): uma linha por entrada, com papel (Subject / Filed by) e hora exata."""
    root = ET.fromstring(xml_text)
    rows = []
    for e in root.findall("a:entry", ATOM_NS):
        title = (e.findtext("a:title", default="", namespaces=ATOM_NS) or "").strip()
        m = TITLE_RE.match(title)
        if not m:
            continue
        link = e.find("a:link", ATOM_NS)
        href = link.get("href") if link is not None else ""
        acc = re.search(r"(\d{10}-\d{2}-\d{6})", href or "")
        summary = e.findtext("a:summary", default="", namespaces=ATOM_NS) or ""
        rows.append({"form": normalize_form(m["form"]), "company": m["name"], "cik": m["cik"],
                     "role": m["role"], "updated": e.findtext("a:updated", default="", namespaces=ATOM_NS),
                     "accession": acc.group(1) if acc else href, "href": href,
                     "items": ITEM_RE.findall(summary)})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


ITEM_RE = re.compile(r"Item (\d+\.\d+)")


def _x(el, path: str) -> str | None:
    """Texto de `path/value` (formato dos Form 4) ou de `path` diretamente."""
    if el is None:
        return None
    v = el.findtext(f"{path}/value")
    if v is None:
        v = el.findtext(path)
    v = (v or "").strip()
    return v or None


def _flag(v: str | None) -> bool:
    return (v or "").strip().lower() in ("1", "true")


def parse_form4(xml_text: str, filed_utc: datetime) -> list[dict]:
    """Form 4 (ownershipDocument) → uma linha por transação não derivada, no formato da Quiver /live/insiders.

    Assim o módulo B usa a mesma deteção de clusters e a deduplicação entre SEC e Quiver é natural
    (mesmo ticker, nome, data, ações e preço). Acrescenta `is10b5One` (plano 10b5-1 declarado no formulário).
    """
    root = ET.fromstring(xml_text.strip())
    if (root.findtext("documentType") or "").strip() not in ("4", "4/A"):
        return []
    ticker = (root.findtext("issuer/issuerTradingSymbol") or "").strip().upper()
    owner = root.find("reportingOwner")
    rel = owner.find("reportingOwnerRelationship") if owner is not None else None
    name = (owner.findtext("reportingOwnerId/rptOwnerName") or "").strip() if owner is not None else ""
    plan = _flag(root.findtext("aff10b5One"))
    filed = filed_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")
    rows = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        tx_date = _x(t, "transactionDate")
        shares, price = _x(t, "transactionAmounts/transactionShares"), _x(t, "transactionAmounts/transactionPricePerShare")
        try:
            shares_f = float(shares) if shares else None
            price_f = float(price) if price else None
        except ValueError:
            continue
        rows.append({
            "Ticker": ticker or None, "Date": f"{tx_date[:10]}T00:00:00.000" if tx_date else None, "Name": name,
            "AcquiredDisposedCode": _x(t, "transactionAmounts/transactionAcquiredDisposedCode"),
            "TransactionCode": (t.findtext("transactionCoding/transactionCode") or "").strip() or None,
            "Shares": shares_f, "PricePerShare": price_f,
            "SharesOwnedFollowing": float(_x(t, "postTransactionAmounts/sharesOwnedFollowingTransaction") or 0),
            "fileDate": filed, "officerTitle": (rel.findtext("officerTitle") or "").strip() or None if rel is not None else None,
            "isDirector": _flag(rel.findtext("isDirector")) if rel is not None else False,
            "isOfficer": _flag(rel.findtext("isOfficer")) if rel is not None else False,
            "isTenPercentOwner": _flag(rel.findtext("isTenPercentOwner")) if rel is not None else False,
            "isOther": _flag(rel.findtext("isOther")) if rel is not None else False,
            "directOrIndirectOwnership": _x(t, "ownershipNature/directOrIndirectOwnership"),
            "uploaded": filed, "is10b5One": plan,
        })
    return rows


def pair_filings(df: pl.DataFrame, universe_ciks: set[str]) -> pl.DataFrame:
    """Junta as duas linhas de cada entrega: alvo (CIK no universo) e quem entrega.

    Funciona com o índice diário (chave `filename`) e com o feed atom (chave `accession` + `role`).
    """
    if df.is_empty():
        return df
    key = "accession" if "accession" in df.columns else "filename"
    out = []
    for (k,), g in df.group_by([key]):
        recs = g.to_dicts()
        if "role" in g.columns:
            subj = [r for r in recs if r["role"].lower().startswith("subject")]
            filer = [r for r in recs if not r["role"].lower().startswith("subject")]
        else:
            subj = [r for r in recs if r["cik"] in universe_ciks]
            filer = [r for r in recs if r["cik"] not in universe_ciks] or [r for r in recs if r not in subj[:1]]
        if not subj or subj[0]["cik"] not in universe_ciks:
            continue
        s = subj[0]
        out.append({"key": k, "form": s["form"], "subject_cik": s["cik"], "subject": s["company"],
                    "filer": filer[0]["company"] if filer else None,
                    "filed": s.get("updated") or s.get("date_filed"),
                    "url": s.get("href") or f"https://www.sec.gov/Archives/{s.get('filename', '')}"})
    return pl.DataFrame(out, infer_schema_length=None) if out else pl.DataFrame()


class SecEdgarSource(HttpSource):
    name = "sec_edgar"

    def __init__(self, user_agent: str, per_second: float = 8, cache_dir: Path | None = None,
                 client: httpx.Client | None = None) -> None:
        if not user_agent or "@" not in user_agent:
            raise SourceError("sec_edgar", "CONFIG", "SEC_USER_AGENT em falta no .env (formato: 'Nome email@x.com')")
        super().__init__("https://www.sec.gov", {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
                         per_second * 60, cache_dir, client=client)

    def _text(self, url: str, params: dict | None = None) -> str:
        """GET de texto com repetições (429/5xx e erros de rede), como no HttpSource.get_json."""
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            try:
                r = self.client.get(url, params=params)
            except httpx.TransportError as exc:
                last = exc
                time.sleep(min(60, 2 ** attempt))
                continue
            if r.status_code in self.retry_statuses and attempt < self.max_retries:
                time.sleep(float(r.headers.get("retry-after") or min(60, 2 ** (attempt + 1))))
                continue
            if r.status_code >= 400:
                raise SourceError(self.name, r.status_code, r.text[:120])
            return r.text
        raise SourceError(self.name, "ERR", str(last)[:120])

    def daily_index(self, day: date) -> pl.DataFrame:
        q = (day.month - 1) // 3 + 1
        url = f"{self.base_url}/Archives/edgar/daily-index/{day.year}/QTR{q}/form.{day:%Y%m%d}.idx"
        key = url
        if self.cache and day < date.today():
            hit = self.cache.get(key, None)
            if hit is not None:
                return parse_form_index(hit)
        try:
            text = self._text(url)
        except SourceError as exc:
            if exc.status in (403, 404):  # fim de semana/feriado ou ainda não publicado
                return parse_form_index("")
            raise
        if self.cache and day < date.today():
            self.cache.set(key, text)
        return parse_form_index(text)

    def current_feed(self, form: str, count: int = 100) -> pl.DataFrame:
        """Feed "getcurrent" de um tipo de formulário (o filtro da SEC é por prefixo: confirmar `form`)."""
        xml_text = self._text(f"{self.base_url}/cgi-bin/browse-edgar",
                              {"action": "getcurrent", "type": form, "owner": "include", "count": count,
                               "output": "atom"})
        return parse_current_atom(xml_text)

    def form4_rows(self, href: str, filed_utc: datetime) -> list[dict]:
        """Lê o índice JSON da entrega e o XML do Form 4 (2 pedidos)."""
        base = href.rsplit("/", 1)[0]
        self.limiter.wait()
        r = self.client.get(base + "/index.json")
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, base)
        names = [i["name"] for i in r.json().get("directory", {}).get("item", [])]
        xmls = [n for n in names if n.lower().endswith(".xml")]
        if not xmls:
            return []
        return parse_form4(self._text(f"{base}/{xmls[0]}"), filed_utc)

    def full_text(self, query: str, forms: str, start: date, end: date, max_pages: int = 5) -> list[dict]:
        """Pesquisa de texto completo do EDGAR (efts.sec.gov). Uma linha por documento encontrado:
        adsh, form, file_date (só data), display_names, ciks, items, file_type."""
        import json as _json
        out, frm = [], 0
        for _ in range(max_pages):
            txt = self._text("https://efts.sec.gov/LATEST/search-index",
                             {"q": query, "forms": forms, "dateRange": "custom", "startdt": start.isoformat(),
                              "enddt": end.isoformat(), "from": frm})
            hits = (_json.loads(txt).get("hits") or {}).get("hits") or []
            for h in hits:
                src = h.get("_source") or {}
                out.append({"adsh": src.get("adsh"), "form": src.get("form"), "file_date": src.get("file_date"),
                            "display_names": src.get("display_names") or [], "ciks": src.get("ciks") or [],
                            "items": src.get("items") or [], "file_type": src.get("file_type"), "doc": h.get("_id")})
            if len(hits) < 100:
                break
            frm += 100
        return out

    def current_13dg(self, count: int = 100) -> pl.DataFrame:
        frames = []
        for form in ("SCHEDULE 13D", "SCHEDULE 13G"):
            xml_text = self._text(f"{self.base_url}/cgi-bin/browse-edgar",
                                  {"action": "getcurrent", "type": form, "owner": "include",
                                   "count": count, "output": "atom"})
            df = parse_current_atom(xml_text)
            if not df.is_empty():
                frames.append(df)
        return pl.concat(frames, how="diagonal") if frames else pl.DataFrame()


def utc_from_filed(value: str) -> datetime:
    """'2026-11-24T16:05:12-05:00' (atom) ou '20261124' / '2026-11-24' (índice) → UTC.

    Para datas sem hora assume 22:00 UTC (fim do dia de mercado em NY): evita usar a entrega antes de pública.
    """
    v = value.strip()
    if "T" in v:
        return datetime.fromisoformat(v).astimezone(timezone.utc)
    d = datetime.strptime(v.replace("-", ""), "%Y%m%d")
    return d.replace(hour=22, tzinfo=timezone.utc)
