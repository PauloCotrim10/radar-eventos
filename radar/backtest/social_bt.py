"""Backtest do detetor social (crescimento exponencial da atenção) com o histórico de visualizações da Wikipedia.

  python -m radar.backtest.social_bt            (usa o snapshot do backtest; não precisa da base)

1. Dicionário automático: para cada empresa do universo (com market cap) procura o artigo da Wikipedia pelo nome
   (pesquisa da API) e aceita-o só se o título partilhar a 1.ª palavra significativa do nome. Junta as marcas de
   social_keywords.yaml (campo wiki). Fica em cache (<dados>/backtest/history/wiki_map.parquet).
2. Visualizações diárias desde 2015-07-01 (1 pedido por artigo; cache wiki_views.parquet, retomável).
3. Detetor: o MESMO critério de radar.strategies.social.exponential_growth (janela 7 dias vs base 28, declive do
   ln, R², duplicação ≤ 7 dias, rácio ≥ 3, z ≥ 3, volume ≥ 500/dia), calculado dia a dia de forma vetorizada.
   Um evento por empresa a cada 30 dias. As visualizações do dia d saem depois da meia-noite UTC → sinal público
   em d+1 12:00 UTC → entrada no fecho de d+1 (sem look-ahead).
4. Avaliação com o motor do backtest (custos, liquidez point-in-time, aleatório comparável), treino ≤ 2024 / teste 2025+.
"""

from __future__ import annotations

import json
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import polars as pl

from radar.backtest import data, engine, tuning
from radar.core.logging import get_logger
from radar.strategies.social import DEFAULTS

log = get_logger("backtest.social")
SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|holdings?|group|the|class [a-z]|"
                    r"common stock|ordinary shares|n\.?v\.?|s\.?a\.?|ag|se|lp|llc|trust|bancorp|financial|technologies|"
                    r"therapeutics|pharmaceuticals|international|industries)\b\.?", re.I)


def clean_name(name: str) -> str:
    n = re.sub(r"[,.&()]", " ", SUFFIX.sub(" ", name or ""))
    return re.sub(r"\s+", " ", n).strip()


def first_word(name: str) -> str:
    w = [x for x in clean_name(name).lower().split() if len(x) > 1]
    return w[0] if w else ""


class Wiki:
    def __init__(self, contact: str, per_second: float = 2.0) -> None:
        if not contact:
            raise SystemExit("WIKIMEDIA_CONTACT em falta no .env (a política da Wikimedia exige contacto)")
        self.c = httpx.Client(timeout=60, follow_redirects=True,
                              headers={"User-Agent": f"radar-eventos-backtest/0.1 ({contact})"})
        self.gap, self._t = 1.0 / per_second, 0.0

    def get(self, url: str, params: dict | None = None) -> dict | None:
        for attempt in range(4):
            wait = self._t + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._t = time.monotonic()
            r = self.c.get(url, params=params)
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503) and attempt < 3:
                time.sleep(float(r.headers.get("retry-after") or 5 * (attempt + 1)))
                continue
            r.raise_for_status()
            return r.json()
        return None

    def find_article(self, company: str) -> str | None:
        q = clean_name(company)
        js = self.get("https://en.wikipedia.org/w/api.php", {"action": "query", "list": "search", "srsearch": f"{q} company",
                                                            "srlimit": 3, "format": "json"}) or {}
        fw = first_word(company)
        for h in (js.get("query") or {}).get("search") or []:
            title = h.get("title", "")
            if fw and fw in title.lower() and "list of" not in title.lower():
                return title.replace(" ", "_")
        return None

    def views(self, article: str, start: date, end: date) -> list[dict]:
        js = self.get(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
                      f"{quote(article, safe='')}/daily/{start:%Y%m%d}/{end:%Y%m%d}") or {}
        return [{"article": article, "day": datetime.strptime(i["timestamp"][:8], "%Y%m%d").date(), "views": float(i["views"])}
                for i in js.get("items") or []]


# =============================================================================== detetor vetorizado
def detect_daily(views: pl.DataFrame, p: dict | None = None, min_volume: float = 500) -> pl.DataFrame:
    """views: article, day, views (dias em falta = 0). Uma linha por (artigo, dia) em que o detetor dispara,
    com o mesmo critério de exponential_growth (ver radar/strategies/social.py)."""
    p = {**DEFAULTS, **(p or {})}
    w, b = int(p["window_days"]), int(p["baseline_days"])
    sxx = sum((i - (w - 1) / 2) ** 2 for i in range(w))
    v = views.sort("article", "day").with_columns(
        i=pl.int_range(pl.len()).over("article").cast(pl.Float64),
        ly=(pl.col("views") + 1).log(),
    )
    g = "article"
    v = v.with_columns(
        sy=pl.col("ly").rolling_sum(w).over(g), sy2=(pl.col("ly") ** 2).rolling_sum(w).over(g),
        siy=(pl.col("i") * pl.col("ly")).rolling_sum(w).over(g),
        last3=pl.col("views").rolling_mean(3).over(g),
        base_med=pl.col("views").rolling_median(b).shift(w).over(g),
        base_mu=pl.col("ly").rolling_mean(b).shift(w).over(g),
        base_sd=pl.col("ly").rolling_std(b).shift(w).over(g),
    ).with_columns(ibar=pl.col("i") - (w - 1) / 2)
    v = v.with_columns(slope=(pl.col("siy") - pl.col("ibar") * pl.col("sy")) / sxx,
                       ss_tot=pl.col("sy2") - pl.col("sy") ** 2 / w)
    v = v.with_columns(r2=pl.when(pl.col("ss_tot") > 0).then(pl.col("slope") ** 2 * sxx / pl.col("ss_tot")).otherwise(0.0),
                       ratio=pl.col("last3") / pl.max_horizontal(pl.col("base_med"), pl.lit(1.0)),
                       z=((pl.col("last3") + 1).log() - pl.col("base_mu")) / pl.max_horizontal(pl.col("base_sd"), pl.lit(0.1)))
    v = v.with_columns(doubling=pl.when(pl.col("slope") > 0).then(math.log(2) / pl.col("slope")).otherwise(float("inf")))
    return v.filter((pl.col("doubling") <= p["max_doubling_days"]) & (pl.col("r2") >= p["min_r2"])
                    & (pl.col("ratio") >= p["min_ratio"]) & (pl.col("z") >= p["min_z"]) & (pl.col("last3") >= min_volume)
                    & pl.col("base_med").is_not_null())


def cooldown(ev: pl.DataFrame, days: int = 30) -> pl.DataFrame:
    """Um evento por ticker a cada `days` dias (o 1.º disparo de cada surto)."""
    keep, last = [], {}
    for r in ev.sort("day").iter_rows(named=True):
        prev = last.get(r["ticker"])
        if prev is None or (r["day"] - prev).days >= days:
            keep.append(r)
            last[r["ticker"]] = r["day"]
    return pl.DataFrame(keep) if keep else ev.head(0)


def fill_days(v: pl.DataFrame) -> pl.DataFrame:
    """Completa dias em falta com 0 entre o 1.º e o último dia de cada artigo (o detetor conta dias seguidos)."""
    rng = v.group_by("article").agg(lo=pl.col("day").min(), hi=pl.col("day").max())
    full = rng.with_columns(day=pl.date_ranges("lo", "hi")).explode("day").select("article", "day")
    return full.join(v, on=["article", "day"], how="left").with_columns(pl.col("views").fill_null(0.0))


# =============================================================================== principal
def main() -> int:
    from radar.core.config import settings
    from radar.core.logging import setup_logging
    from radar.strategies.social import load_keywords
    s = settings()
    setup_logging(s.secrets.all_values(), s.log_dir / "backtest.log")
    root = s.data_dir / "backtest"
    snap, hist = root / "snapshot", root / "history"
    hist.mkdir(parents=True, exist_ok=True)
    wiki = Wiki(s.secrets.wikimedia_contact)
    tk = data.load_tickers(snap)
    meta = data.meta_from_tickers(tk)
    comp = tk.filter(pl.col("cap_bucket").is_not_null() & pl.col("active") & pl.col("type").is_in(["CS", "ADRC"])
                     & pl.col("name").is_not_null()).select("ticker", "name")

    # 1. dicionário
    mp_f = hist / "wiki_map.parquet"
    mp = pl.read_parquet(mp_f) if mp_f.exists() else pl.DataFrame(schema={"ticker": pl.Utf8, "name": pl.Utf8, "article": pl.Utf8})
    todo = comp.filter(~pl.col("ticker").is_in(mp["ticker"].to_list()))
    rows = []
    for i, r in enumerate(todo.iter_rows(named=True), 1):
        try:
            rows.append({"ticker": r["ticker"], "name": r["name"], "article": wiki.find_article(r["name"])})
        except Exception as exc:  # noqa: BLE001
            log.warning("wiki_search_failed", ticker=r["ticker"], error=str(exc)[:120])
        if i % 200 == 0 or i == todo.height:
            mp = pl.concat([mp, pl.DataFrame(rows, schema=mp.schema)]) if rows else mp
            mp.write_parquet(mp_f)
            rows = []
            log.info("wiki_map_progress", done=i, of=todo.height, found=int(mp["article"].is_not_null().sum()))
    brands = [{"ticker": str(k["ticker"]).upper(), "name": k["keyword"], "article": k["wiki"]}
              for k in load_keywords(Path(__file__).resolve().parents[2] / "social_keywords.yaml") if k.get("wiki")]
    amap = pl.concat([mp.drop_nulls("article"), pl.DataFrame(brands, schema=mp.schema)]).unique(["ticker", "article"])
    log.info("wiki_map", companies=comp.height, mapped=int(mp["article"].is_not_null().sum()), brands=len(brands))

    # 2. visualizações
    vf = hist / "wiki_views.parquet"
    views = pl.read_parquet(vf) if vf.exists() else pl.DataFrame(schema={"article": pl.Utf8, "day": pl.Date, "views": pl.Float64})
    arts = [a for a in amap["article"].unique().to_list() if a not in set(views["article"].unique().to_list())]
    buf = []
    end = date.today() - timedelta(days=1)
    for i, a in enumerate(arts, 1):
        try:
            buf += wiki.views(a, date(2015, 7, 1), end)
        except Exception as exc:  # noqa: BLE001
            log.warning("wiki_views_failed", article=a, error=str(exc)[:120])
        if i % 200 == 0 or i == len(arts):
            if buf:
                views = pl.concat([views, pl.DataFrame(buf, schema=views.schema)])
                views.write_parquet(vf)
            buf = []
            log.info("wiki_views_progress", done=i, of=len(arts), rows=views.height)

    # 3. deteção
    trig = detect_daily(fill_days(views.filter(pl.col("day") >= date(2021, 6, 1))))
    ev = trig.join(amap.select("ticker", "article"), on="article").select("ticker", "article", "day", "ratio", "doubling", "r2", "z", "last3")
    ev = cooldown(ev, 30)
    sigs = ev.with_columns(
        sid=pl.concat_str([pl.lit("wiki:"), pl.col("ticker"), pl.lit(":"), pl.col("day").cast(pl.Utf8)]),
        strategy=pl.lit("social"), sub_type=pl.lit("wikipedia"), event_type=pl.lit("social_trend"), direction=pl.lit("bull"),
        strength=(10 + (pl.col("ratio").log(2) * 10).clip(0, 40) + 20 * pl.col("r2")).clip(0, 100), confidence=pl.lit(0.25),
        public_time=(pl.col("day") + pl.duration(days=1)).cast(pl.Datetime("us")).dt.replace_time_zone("UTC") + pl.duration(hours=12),
    )
    log.info("wiki_events", triggers=trig.height, events=sigs.height)

    # 4. avaliação
    splits = pl.read_parquet(hist / "massive_splits.parquet") if (hist / "massive_splits.parquet").exists() else None
    px = engine.prepare_prices(data.load_prices(snap), splits)
    cap = {t: m.get("cap_bucket") for t, m in meta.items()}
    evr = engine.event_returns(sigs, px, cap, horizons=(1, 5, 20, 60))
    stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
    paired = tuning.paired_trades(evr, px, stocks, horizons=(1, 5, 20, 60))
    out = []
    for part, d in (("treino ≤ 2024", paired.filter(pl.col("entry_date") < tuning.SPLIT)),
                    ("teste 2025+", paired.filter(pl.col("entry_date") >= tuning.SPLIT)), ("total", paired)):
        row = {"part": part, "n": d.height}
        for h in (1, 5, 20, 60):
            for col, nm in ((f"abn_spy_{h}", "spy"), (f"abn_hedge_{h}", "hedge"), (f"diff_{h}", "edge")):
                st = tuning._stats(d[col]) if col in d.columns else {}
                row[f"{nm}_{h}"], row[f"{nm}_t_{h}"] = st.get("mean"), st.get("t")
        out.append(row)
    by_liq = paired.group_by("liq").agg(n=pl.len(), edge_20=pl.col("diff_20").mean(), spy_20=pl.col("abn_spy_20").mean())
    md = report(out, by_liq, comp.height, int(mp["article"].is_not_null().sum()), len(brands), views, trig.height, sigs.height)
    rep = root / "reports" / f"social_wiki_{date.today().isoformat()}.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text(md, encoding="utf-8")
    (root / "reports" / f"social_wiki_{date.today().isoformat()}.json").write_text(
        json.dumps({"rows": out, "by_liq": by_liq.to_dicts()}, default=str, indent=1), encoding="utf-8")
    print(md)
    return 0


def report(rows, by_liq, n_comp, n_mapped, n_brands, views, n_trig, n_ev) -> str:
    def pct(x):
        return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.2f}%"
    L = [f"# Backtest social — crescimento exponencial das visualizações da Wikipedia ({date.today()})", "",
         f"Dicionário: {n_mapped:,} de {n_comp:,} empresas com artigo encontrado + {n_brands} marcas. "
         f"Visualizações: {views['article'].n_unique():,} artigos, {views.height:,} dias-artigo. Disparos do detetor: "
         f"{n_trig:,}; eventos (1 por empresa a cada 30 dias, desde 2022): **{n_ev:,}**.", "",
         "Detetor igual ao do radar (sem afinar). Sinal = compra no fecho do dia a seguir ao último dia contado. "
         "Retornos líquidos de custos; \"vs aleatório\" = diferença para uma ação ao acaso da mesma liquidez no mesmo dia.", "",
         "| Período | n | 1 sessão vs aleat. (t) | 5 | 20 | 60 | 20 vs SPY | 20 coberto |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['part']} | {r['n']:,} | " + " | ".join(f"{pct(r.get(f'edge_{h}'))} ({r.get(f'edge_t_{h}') or 0:.1f})"
                                                           for h in (1, 5, 20, 60))
                 + f" | {pct(r.get('spy_20'))} | {pct(r.get('hedge_20'))} |")
    L += ["", "Por liquidez (20 sessões): " + "; ".join(f"{r['liq']} n={r['n']} vs aleat. {pct(r['edge_20'])}, vs SPY {pct(r['spy_20'])}"
                                                     for r in by_liq.sort("liq").iter_rows(named=True)), "",
          "Leitura: um pico de atenção na Wikipedia muitas vezes É a notícia (resultados, escândalos, aquisições), por isso a "
          "direção do efeito não é óbvia; este teste só mede a hipótese 'bull' do módulo social."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
