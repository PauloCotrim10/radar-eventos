"""Smoke test às APIs pagas (Quiver e Massive).

Faz um punhado de pedidos pequenos a cada API para confirmar que a chave funciona e descobrir
os limites reais do plano: endpoints incluídos (200 vs 401/403), profundidade do histórico,
atraso dos dados e cabeçalhos de rate limit.

Regras: as chaves vão sempre em cabeçalhos (nunca no URL) e qualquer texto impresso passa por
`redact()`, para que nenhuma chave apareça no terminal, nos logs ou no relatório.

Uso:  python scripts/smoke_test.py
Saída: tabela no terminal + data/smoke_test_report.json
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

QUIVER_KEY = os.getenv("QUIVER_API_KEY", "").strip()
MASSIVE_KEY = os.getenv("MASSIVE_API_KEY", "").strip()
SECRETS = [s for s in (QUIVER_KEY, MASSIVE_KEY) if s]

QUIVER_BASE = "https://api.quiverquant.com/beta"
MASSIVE_BASES = ["https://api.massive.com", "https://api.polygon.io"]

RATE_HEADER_HINTS = ("ratelimit", "rate-limit", "x-ratelimit", "retry-after", "x-request")


def redact(text: str) -> str:
    for s in SECRETS:
        text = text.replace(s, "***")
    return text


def rate_headers(resp: httpx.Response) -> dict[str, str]:
    return {k: v for k, v in resp.headers.items() if any(h in k.lower() for h in RATE_HEADER_HINTS)}


def probe(client: httpx.Client, label: str, url: str, params: dict | None = None) -> dict:
    t0 = time.perf_counter()
    try:
        resp = client.get(url, params=params)
    except httpx.HTTPError as exc:
        return {"label": label, "status": "ERR", "error": redact(f"{type(exc).__name__}: {exc}")}
    ms = round((time.perf_counter() - t0) * 1000)
    out: dict = {"label": label, "status": resp.status_code, "ms": ms, "rate_headers": rate_headers(resp)}
    try:
        body = resp.json()
    except ValueError:
        out["body_preview"] = redact(resp.text[:200])
        return out
    out["_body"] = body
    if resp.status_code >= 400:
        out["body_preview"] = redact(json.dumps(body)[:300])
    return out


# ----------------------------------------------------------------------------- Quiver

QUIVER_ENDPOINTS = [
    ("insiders (live)", "/live/insiders"),
    ("congresso (live)", "/live/congresstrading"),
    ("contratos gov (live)", "/live/govcontractsall"),
    ("lobbying (live)", "/live/lobbying"),
    ("13F (live)", "/live/sec13f"),
    ("13F alterações (live)", "/live/sec13fchanges"),
    ("off-exchange (live)", "/live/offexchange"),
    ("off-exchange hist. AAPL", "/historical/offexchange/AAPL"),
    ("13F hist. AAPL", "/historical/sec13f/AAPL"),
    ("13F alterações hist. AAPL", "/historical/sec13fchanges/AAPL"),
    ("top shareholders AAPL", "/historical/topshareholders/AAPL"),
    ("hedge funds (live)", "/live/hedgefunds"),
    ("patentes (live)", "/live/allpatents"),
    ("congresso (bulk)", "/bulk/congresstrading"),
    ("insiders hist. AAPL", "/historical/insiders/AAPL"),
    ("contratos hist. LMT", "/historical/govcontractsall/LMT"),
    ("congresso hist. NVDA", "/historical/congresstrading/NVDA"),
    ("lobbying hist. AAPL", "/historical/lobbying/AAPL"),
]

DATE_FIELDS = ("Date", "date", "TransactionDate", "ReportDate", "Filed", "fileDate", "Traded", "Disclosed")


def summarize_rows(body) -> dict:
    rows = body if isinstance(body, list) else body.get("data") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return {}
    info: dict = {"rows": len(rows)}
    if rows and isinstance(rows[0], dict):
        info["columns"] = list(rows[0].keys())[:20]
        for f in DATE_FIELDS:
            vals = [str(r.get(f))[:10] for r in rows if r.get(f)]
            if vals:
                info["date_field"] = f
                info["date_min"], info["date_max"] = min(vals), max(vals)
                break
    return info


def test_quiver() -> list[dict]:
    if not QUIVER_KEY:
        return [{"label": "Quiver", "status": "SKIP", "error": "QUIVER_API_KEY vazio no .env"}]
    headers = {"Authorization": f"Bearer {QUIVER_KEY}", "Accept": "application/json"}
    results = []
    with httpx.Client(headers=headers, timeout=60) as c:
        for label, path in QUIVER_ENDPOINTS:
            r = probe(c, label, QUIVER_BASE + path)
            body = r.pop("_body", None)
            if r["status"] == 200 and body is not None:
                r.update(summarize_rows(body))
            results.append(r)
            time.sleep(0.5)  # gentil enquanto não conhecemos o limite
    return results


# ----------------------------------------------------------------------------- Massive

def test_massive() -> list[dict]:
    if not MASSIVE_KEY:
        return [{"label": "Massive", "status": "SKIP", "error": "MASSIVE_API_KEY vazio no .env"}]
    headers = {"Authorization": f"Bearer {MASSIVE_KEY}"}
    results: list[dict] = []
    today = date.today()
    with httpx.Client(headers=headers, timeout=60) as c:
        base = MASSIVE_BASES[0]
        r = probe(c, "tickers ativos", f"{base}/v3/reference/tickers", {"market": "stocks", "active": "true", "limit": 1})
        if r["status"] == "ERR":
            base = MASSIVE_BASES[1]
            r = probe(c, "tickers ativos (polygon.io)", f"{base}/v3/reference/tickers", {"market": "stocks", "active": "true", "limit": 1})
        r.pop("_body", None)
        r["base_url"] = base
        results.append(r)

        r = probe(c, "tickers deslistados", f"{base}/v3/reference/tickers", {"market": "stocks", "active": "false", "limit": 3})
        body = r.pop("_body", None)
        if r["status"] == 200 and body:
            r["exemplos"] = [x.get("ticker") for x in body.get("results", [])]
        results.append(r)

        # Profundidade do histórico diário: pedir desde 2000 e ver a primeira barra devolvida
        r = probe(c, "histórico diário SPY desde 2000",
                  f"{base}/v2/aggs/ticker/SPY/range/1/day/2000-01-01/{today}",
                  {"adjusted": "true", "sort": "asc", "limit": 50000})
        body = r.pop("_body", None)
        if r["status"] == 200 and body and body.get("results"):
            bars = body["results"]
            first = datetime.fromtimestamp(bars[0]["t"] / 1000, tz=timezone.utc).date()
            last = datetime.fromtimestamp(bars[-1]["t"] / 1000, tz=timezone.utc).date()
            r.update({"barras": len(bars), "primeira": str(first), "ultima": str(last),
                      "anos_historico": round((last - first).days / 365.25, 1)})
        results.append(r)

        # Atraso: última barra de minuto disponível vs agora
        start = today - timedelta(days=5)
        r = probe(c, "minuto SPY (atraso)", f"{base}/v2/aggs/ticker/SPY/range/1/minute/{start}/{today}",
                  {"adjusted": "true", "sort": "desc", "limit": 1})
        body = r.pop("_body", None)
        if r["status"] == 200 and body and body.get("results"):
            ts = datetime.fromtimestamp(body["results"][0]["t"] / 1000, tz=timezone.utc)
            r["ultima_barra_utc"] = ts.isoformat()
            r["minutos_atras"] = round((datetime.now(timezone.utc) - ts).total_seconds() / 60)
        results.append(r)

        for label, path, params in [
            ("snapshot SPY", "/v2/snapshot/locale/us/markets/stocks/tickers/SPY", None),
            ("último trade SPY", "/v2/last/trade/SPY", None),
            ("trades tick SPY (block trades?)", "/v3/trades/SPY", {"limit": 1}),
            ("quotes NBBO SPY", "/v3/quotes/SPY", {"limit": 1}),
            ("financials AAPL", "/vX/reference/financials", {"ticker": "AAPL", "limit": 1}),
            ("dividendos AAPL", "/v3/reference/dividends", {"ticker": "AAPL", "limit": 1}),
            ("detalhes ticker CGNX", "/v3/reference/tickers/CGNX", None),
            ("grouped daily (mercado todo)", f"/v2/aggs/grouped/locale/us/market/stocks/{today - timedelta(days=7)}", None),
        ]:
            r = probe(c, label, base + path, params)
            r.pop("_body", None)
            results.append(r)

        # Rate limit: 15 pedidos seguidos e contar 429
        codes = []
        for _ in range(15):
            resp = c.get(f"{base}/v3/reference/tickers/AAPL")
            codes.append(resp.status_code)
        results.append({"label": "burst 15 pedidos", "status": "OK" if 429 not in codes else "429",
                        "codigos": {str(k): codes.count(k) for k in set(codes)}})
    return results


# ----------------------------------------------------------------------------- main

def print_table(title: str, rows: list[dict]) -> None:
    print(f"\n=== {title} ===")
    for r in rows:
        extra = {k: v for k, v in r.items() if k not in ("label", "status", "ms", "rate_headers", "columns")}
        ms = f"{r['ms']}ms" if "ms" in r else ""
        print(f"  [{r['status']}] {r['label']:<32} {ms:>7}  {redact(json.dumps(extra, ensure_ascii=False))[:180]}")
    hdrs = next((r["rate_headers"] for r in rows if r.get("rate_headers")), None)
    if hdrs:
        print(f"  cabeçalhos de rate limit: {redact(json.dumps(hdrs))}")


def main() -> int:
    report = {"run_at_utc": datetime.now(timezone.utc).isoformat(),
              "quiver": test_quiver(), "massive": test_massive()}
    print_table("QUIVER", report["quiver"])
    print_table("MASSIVE", report["massive"])
    out_dir = Path(os.getenv("RADAR_DATA_DIR") or ROOT / "data")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "smoke_test_report.json"
    out.write_text(redact(json.dumps(report, indent=2, ensure_ascii=False, default=str)), encoding="utf-8")
    print(f"\nRelatório: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
