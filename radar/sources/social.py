"""Fontes do módulo A (social arbitrage): contagens de menções de palavras-chave ao longo do tempo.

Todas devolvem linhas (keyword, ts, granularity, count[, authors]) para a tabela `social_counts`.

Gratuitas e oficiais (ligadas por defeito):
- WikipediaSource  — visualizações diárias de artigos (Wikimedia REST; histórico desde 2015)
- HackerNewsSource — nº de histórias/comentários por período (Algolia; qualquer intervalo, histórico)
- MastodonSource   — publicações com uma hashtag (timeline pública do servidor; incremental)
- GdeltSource      — volume de notícias (GDELT DOC 2.0; limite de 1 pedido / 5 s por IP)
Precisam de credenciais (desligadas até haver chave no .env):
- BlueskySource    — pesquisa de posts (BSKY_HANDLE + BSKY_APP_PASSWORD; a pesquisa pública passou a exigir login)
- YouTubeSource    — vídeos publicados (YOUTUBE_API_KEY; 100 unidades de quota por pesquisa, 10 000/dia)
- XSource          — contagens horárias de posts, 7 dias, num só pedido (X_BEARER_TOKEN; API paga — só com aprovação)
- InstagramSource  — media recente por hashtag (Graph API: IG_ACCESS_TOKEN + IG_USER_ID de uma conta Business;
                     máx. 30 hashtags diferentes por 7 dias)
Sem API possível: Facebook (sem pesquisa pública de posts desde o fim do CrowdTangle); TikTok só via fornecedor
pago (ex.: Apify), a ligar só com aprovação.

Chaves sempre em cabeçalhos (YouTube: X-goog-api-key; Graph/X: Authorization), nunca no URL.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import polars as pl

from radar.sources.base import HttpSource, SourceError

UA = "radar-eventos/0.1 (research; non-commercial)"  # só ASCII: os cabeçalhos HTTP não aceitam acentos
COUNT_SCHEMA = {"source": pl.Utf8, "keyword": pl.Utf8, "ts": pl.Datetime("us", "UTC"), "granularity": pl.Utf8,
                "count": pl.Float64, "authors": pl.Float64}


def counts_df(rows: list[dict]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(schema=COUNT_SCHEMA)
    for r in rows:
        r.setdefault("authors", None)
    return pl.DataFrame(rows, schema=COUNT_SCHEMA)


def hour_floor(t: datetime) -> datetime:
    return t.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


# =============================================================================== Wikipedia
class WikipediaSource(HttpSource):
    name = "wikipedia"

    def __init__(self, per_minute: float = 30, cache_dir: Path | None = None, client: httpx.Client | None = None,
                 contact: str = ""):
        # A política da Wikimedia pede um User-Agent com contacto (URL ou email); sem ele os pedidos são limitados
        # (429). O contacto vem de config (sources.social.wikipedia.contact) e só se o utilizador o autorizar.
        ua = f"radar-eventos/0.1 ({contact})" if contact else UA
        super().__init__("https://wikimedia.org/api/rest_v1", {"User-Agent": ua, "Accept": "application/json"},
                         per_minute, cache_dir, client=client, max_retries=1)
        self._titles: dict[str, str] = {}

    def canonical_title(self, title: str, lang: str = "en") -> str:
        """Resolve redirecionamentos (as visualizações contam no artigo final, não no redirect)."""
        if title in self._titles:
            return self._titles[title]
        js = self.get_json(f"https://{lang}.wikipedia.org/w/api.php",
                           {"action": "query", "titles": title.replace("_", " "), "redirects": 1, "format": "json"},
                           ttl=30 * 86400)
        pages = (js.get("query") or {}).get("pages") or {}
        page = next(iter(pages.values()), {})
        out = (page.get("title") or title).replace(" ", "_") if "missing" not in page else title
        self._titles[title] = out
        return out

    def daily_views(self, keyword: str, article: str, start: date, end: date, lang: str = "en") -> pl.DataFrame:
        art = quote(self.canonical_title(article, lang), safe="")
        try:
            js = self.get_json(f"/metrics/pageviews/per-article/{lang}.wikipedia/all-access/user/{art}/daily/"
                               f"{start:%Y%m%d}/{end:%Y%m%d}", ttl=6 * 3600)
        except SourceError as exc:
            if exc.status == 404:
                return counts_df([])
            raise
        rows = [{"source": self.name, "keyword": keyword, "granularity": "day", "count": float(it["views"]),
                 "ts": datetime.strptime(it["timestamp"][:8], "%Y%m%d").replace(tzinfo=timezone.utc)}
                for it in js.get("items") or []]
        return counts_df(rows)


# =============================================================================== Hacker News (Algolia)
class HackerNewsSource(HttpSource):
    name = "hackernews"

    def __init__(self, per_minute: float = 600, cache_dir: Path | None = None, client: httpx.Client | None = None):
        # Algolia: até 10 000 pedidos/hora por IP
        super().__init__("https://hn.algolia.com/api/v1", {"User-Agent": UA}, per_minute, cache_dir, client=client)

    def count(self, query: str, start: datetime, end: datetime) -> int:
        js = self.get_json("/search_by_date", {
            "query": query, "hitsPerPage": 0,
            "numericFilters": f"created_at_i>={int(start.timestamp())},created_at_i<{int(end.timestamp())}"}, ttl=0)
        return int(js.get("nbHits") or 0)

    def daily(self, keyword: str, query: str, days: list[date]) -> pl.DataFrame:
        rows = [{"source": self.name, "keyword": keyword, "granularity": "day", "ts": _utc(d),
                 "count": float(self.count(query, _utc(d), _utc(d) + timedelta(days=1)))} for d in days]
        return counts_df(rows)


# =============================================================================== Mastodon
class MastodonSource(HttpSource):
    name = "mastodon"

    def __init__(self, instance: str = "https://mastodon.social", per_minute: float = 60,
                 cache_dir: Path | None = None, client: httpx.Client | None = None):
        super().__init__(instance, {"User-Agent": UA}, per_minute, cache_dir, client=client)

    def tag_posts(self, tag: str, since: datetime, max_pages: int = 10) -> list[dict]:
        """Publicações com #tag desde `since` (paginação para trás até passar `since`)."""
        out, params = [], {"limit": 40}
        for _ in range(max_pages):
            page = self.get_json(f"/api/v1/timelines/tag/{quote(tag.lstrip('#'), safe='')}", params, ttl=0) or []
            if not page:
                break
            for p in page:
                t = datetime.fromisoformat(p["created_at"].replace("Z", "+00:00"))
                if t < since:
                    return out
                out.append({"t": t, "author": (p.get("account") or {}).get("acct"), "uri": p.get("uri") or p.get("url")})
            params = {"limit": 40, "max_id": page[-1]["id"]}
        return out

    def hourly(self, keyword: str, tag: str, since: datetime) -> pl.DataFrame:
        posts = self.tag_posts(tag, since)
        if not posts:
            return counts_df([])
        df = pl.DataFrame(posts).with_columns(ts=pl.col("t").dt.truncate("1h"))
        g = df.group_by("ts").agg(count=pl.len().cast(pl.Float64), authors=pl.col("author").n_unique().cast(pl.Float64))
        return g.with_columns(source=pl.lit(self.name), keyword=pl.lit(keyword), granularity=pl.lit("hour")).select(
            list(COUNT_SCHEMA)).cast(COUNT_SCHEMA)


class MultiMastodonSource:
    """Várias instâncias Mastodon: junta as timelines de hashtag e remove repetidos (o mesmo post federado aparece
    em várias instâncias com o mesmo `uri`). Autores contam pelo acct completo."""
    name = "mastodon"

    def __init__(self, instances: list[str], **kw):
        self.sources = [MastodonSource(i, **kw) for i in instances]

    def hourly(self, keyword: str, tag: str, since: datetime) -> pl.DataFrame:
        posts, seen = [], set()
        for src in self.sources:
            try:
                got = src.tag_posts(tag, since)
            except Exception:  # noqa: BLE001 — uma instância em baixo não pára as outras
                continue
            host = src.base_url.split("//", 1)[-1]
            for p in got:
                key = p.get("uri") or (p["t"], p.get("author"))
                if key in seen:
                    continue
                seen.add(key)
                a = p.get("author") or ""
                posts.append({"t": p["t"], "author": a if "@" in a else f"{a}@{host}"})
        if not posts:
            return counts_df([])
        df = pl.DataFrame(posts).with_columns(ts=pl.col("t").dt.truncate("1h"))
        g = df.group_by("ts").agg(count=pl.len().cast(pl.Float64), authors=pl.col("author").n_unique().cast(pl.Float64))
        return g.with_columns(source=pl.lit(self.name), keyword=pl.lit(keyword), granularity=pl.lit("hour")).select(
            list(COUNT_SCHEMA)).cast(COUNT_SCHEMA)


# =============================================================================== Google News (RSS)
class GoogleNewsSource(HttpSource):
    """Google News RSS (grátis, sem chave): artigos dos últimos dias para uma consulta → contagem diária.
    O feed traz no máx. ~100 artigos: para marcas muito faladas a contagem satura (é um mínimo)."""
    name = "gnews"

    def __init__(self, per_minute: float = 6, cache_dir: Path | None = None, client: httpx.Client | None = None):
        super().__init__("https://news.google.com/rss", {"User-Agent": UA}, per_minute, cache_dir, client=client,
                         max_retries=1)

    def daily(self, keyword: str, query: str, days: int = 7, today: date | None = None) -> pl.DataFrame:
        from email.utils import parsedate_to_datetime
        from xml.etree import ElementTree as ET
        self.limiter.wait()
        r = self.client.get(f"{self.base_url}/search", params={"q": f"{query} when:{days}d", "hl": "en-US",
                                                                "gl": "US", "ceid": "US:en"})
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, r.text[:200])
        today = today or datetime.now(timezone.utc).date()
        per: dict[date, int] = {today - timedelta(days=i): 0 for i in range(1, days)}  # só dias completos
        for it in ET.fromstring(r.content).iter("item"):
            pd = it.findtext("pubDate")
            if not pd:
                continue
            d = parsedate_to_datetime(pd).astimezone(timezone.utc).date()
            if d in per:
                per[d] += 1
        return counts_df([{"source": self.name, "keyword": keyword, "granularity": "day", "ts": _utc(d),
                           "count": float(n)} for d, n in per.items()])


# =============================================================================== GDELT
class GdeltSource(HttpSource):
    name = "gdelt"

    def __init__(self, per_minute: float = 2, cache_dir: Path | None = None, client: httpx.Client | None = None):
        super().__init__("https://api.gdeltproject.org/api/v2/doc", {"User-Agent": UA}, per_minute, cache_dir,
                         client=client, max_retries=1)

    def daily(self, keyword: str, query: str, timespan: str = "3months") -> pl.DataFrame:
        js = self.get_json("/doc", {"query": query, "mode": "timelinevolraw", "format": "json", "timespan": timespan},
                           ttl=6 * 3600)
        series = ((js or {}).get("timeline") or [{}])[0].get("data") or []
        rows = []
        for p in series:
            t = datetime.strptime(str(p["date"])[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
            rows.append({"source": self.name, "keyword": keyword, "granularity": "day", "ts": t, "count": float(p["value"])})
        df = counts_df(rows)
        return df.group_by("source", "keyword", "ts", "granularity").agg(pl.col("count").sum(), pl.col("authors").first()) \
            .select(list(COUNT_SCHEMA)) if not df.is_empty() else df


# =============================================================================== com credenciais
class BlueskySource(HttpSource):
    name = "bluesky"

    def __init__(self, handle: str, app_password: str, per_minute: float = 60, cache_dir: Path | None = None,
                 client: httpx.Client | None = None):
        super().__init__("https://bsky.social/xrpc", {"User-Agent": UA}, per_minute, cache_dir, client=client)
        self.handle, self._pw, self._jwt = handle, app_password, None

    def _auth(self) -> None:
        if self._jwt:
            return
        r = self.client.post(f"{self.base_url}/com.atproto.server.createSession",
                             json={"identifier": self.handle, "password": self._pw})
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, "login falhou")
        self._jwt = r.json()["accessJwt"]
        self.client.headers["Authorization"] = f"Bearer {self._jwt}"

    def hourly(self, keyword: str, query: str, since: datetime, max_pages: int = 5) -> pl.DataFrame:
        self._auth()
        posts, cursor = [], None
        for _ in range(max_pages):
            params = {"q": query, "since": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 100, "sort": "latest"}
            if cursor:
                params["cursor"] = cursor
            js = self.get_json("/app.bsky.feed.searchPosts", params, ttl=0)
            for p in js.get("posts") or []:
                posts.append({"t": datetime.fromisoformat(p["indexedAt"].replace("Z", "+00:00")),
                              "author": (p.get("author") or {}).get("did")})
            cursor = js.get("cursor")
            if not cursor:
                break
        if not posts:
            return counts_df([])
        df = pl.DataFrame(posts).with_columns(ts=pl.col("t").dt.truncate("1h"))
        g = df.group_by("ts").agg(count=pl.len().cast(pl.Float64), authors=pl.col("author").n_unique().cast(pl.Float64))
        return g.with_columns(source=pl.lit(self.name), keyword=pl.lit(keyword), granularity=pl.lit("hour")).select(
            list(COUNT_SCHEMA)).cast(COUNT_SCHEMA)


class YouTubeSource(HttpSource):
    name = "youtube"

    def __init__(self, api_key: str, per_minute: float = 30, cache_dir: Path | None = None,
                 client: httpx.Client | None = None):
        super().__init__("https://www.googleapis.com/youtube/v3", {"X-goog-api-key": api_key, "User-Agent": UA},
                         per_minute, cache_dir, client=client)

    def daily_count(self, keyword: str, query: str, day: date) -> pl.DataFrame:
        """Estimativa do nº de vídeos publicados no dia (pageInfo.totalResults; 100 unidades de quota)."""
        js = self.get_json("/search", {"part": "id", "q": query, "type": "video", "maxResults": 1,
                                       "publishedAfter": _utc(day).isoformat().replace("+00:00", "Z"),
                                       "publishedBefore": (_utc(day) + timedelta(days=1)).isoformat().replace("+00:00", "Z")},
                           ttl=7 * 86400 if day < date.today() else 0)
        n = float(((js or {}).get("pageInfo") or {}).get("totalResults") or 0)
        return counts_df([{"source": self.name, "keyword": keyword, "granularity": "day", "ts": _utc(day), "count": n}])


class XSource(HttpSource):
    """X API v2 — /2/tweets/counts/recent: contagens horárias dos últimos 7 dias num só pedido. Paga."""
    name = "x"

    PRICE_PER_REQUEST = 0.005  # docs.x.com/x-api/getting-started/pricing — "Counts: Recent", por pedido (nov/2026)

    def __init__(self, bearer: str, per_minute: float = 10, cache_dir: Path | None = None,
                 client: httpx.Client | None = None, guard=None, price_per_request: float | None = None):
        # max_retries=1: cada nova tentativa pode ser cobrada
        super().__init__("https://api.x.com/2", {"Authorization": f"Bearer {bearer}", "User-Agent": UA},
                         per_minute, cache_dir, max_retries=1, client=client)
        self.guard = guard
        self.price = self.PRICE_PER_REQUEST if price_per_request is None else float(price_per_request)

    def hourly(self, keyword: str, query: str) -> pl.DataFrame:
        q = f"({query}) -is:retweet lang:en"
        if len(q) > 512:  # limite de pay-per-use
            raise SourceError(self.name, "QUERY", f"consulta com {len(q)} caracteres (máx. 512)")
        if self.guard is not None:
            self.guard.check(self.price)
        try:
            js = self.get_json("/tweets/counts/recent", {"query": q, "granularity": "hour"}, ttl=0)
        finally:  # um pedido que chegou ao X conta como gasto mesmo se a resposta falhar
            if self.guard is not None:
                self.guard.record(self.price, 1, keyword)
        rows = [{"source": self.name, "keyword": keyword, "granularity": "hour", "count": float(d["tweet_count"]),
                 "ts": datetime.fromisoformat(d["start"].replace("Z", "+00:00"))} for d in (js or {}).get("data") or []]
        return counts_df(rows)


class InstagramSource(HttpSource):
    """Instagram Graph API (conta Business/Creator): hashtag → media recente (últimas 24h). Máx. 30 hashtags / 7 dias."""
    name = "instagram"

    def __init__(self, access_token: str, ig_user_id: str, per_minute: float = 20, cache_dir: Path | None = None,
                 client: httpx.Client | None = None):
        super().__init__("https://graph.facebook.com/v21.0", {"Authorization": f"Bearer {access_token}", "User-Agent": UA},
                         per_minute, cache_dir, client=client)
        self.user = ig_user_id

    def hashtag_id(self, tag: str) -> str | None:
        js = self.get_json("/ig_hashtag_search", {"user_id": self.user, "q": tag.lstrip("#")}, ttl=30 * 86400)
        data = (js or {}).get("data") or []
        return data[0]["id"] if data else None

    def hourly(self, keyword: str, tag: str, since: datetime, max_pages: int = 4) -> pl.DataFrame:
        hid = self.hashtag_id(tag)
        if not hid:
            return counts_df([])
        url, params, posts = f"/{hid}/recent_media", {"user_id": self.user, "fields": "timestamp", "limit": 50}, []
        for _ in range(max_pages):
            js = self.get_json(url, params, ttl=0) or {}
            for m in js.get("data") or []:
                t = datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))
                if t >= since:
                    posts.append({"t": t})
            url = ((js.get("paging") or {}).get("next"))
            params = None
            if not url:
                break
        if not posts:
            return counts_df([])
        g = pl.DataFrame(posts).with_columns(ts=pl.col("t").dt.truncate("1h")).group_by("ts").agg(
            count=pl.len().cast(pl.Float64))
        return g.with_columns(source=pl.lit(self.name), keyword=pl.lit(keyword), granularity=pl.lit("hour"),
                              authors=pl.lit(None, pl.Float64)).select(list(COUNT_SCHEMA)).cast(COUNT_SCHEMA)


class ApifyTikTokSource:
    """TikTok via Apify (actor clockworks~tiktok-scraper, pago por resultado/evento) — vídeos recentes por hashtag.

    Uma corrida síncrona por palavra-chave (todas as suas hashtags), só vídeos dos últimos `days` dias, sem
    descarregar vídeos. Cada corrida leva `maxTotalChargeUsd` (teto do próprio Apify) e passa pelo SpendGuard.
    O nº de vídeos por hashtag é limitado (`results_per_tag`): quando a contagem bate no limite é um mínimo,
    não o total — o detetor vê crescimento a partir de bases pequenas, não volume absoluto de hashtags enormes.
    """
    name = "tiktok"
    BASE = "https://api.apify.com/v2"

    def __init__(self, token: str, actor: str = "clockworks~tiktok-scraper", guard=None,
                 price_per_result: float = 0.004, start_cost: float = 0.01, results_per_tag: int = 30,
                 client: httpx.Client | None = None, timeout_s: int = 240):
        if not token:
            raise SourceError(self.name, "AUTH", "falta APIFY_TOKEN")
        self.actor, self.guard = actor, guard
        self.price, self.start_cost, self.per_tag, self.timeout_s = price_per_result, start_cost, results_per_tag, timeout_s
        self.client = client or httpx.Client(timeout=timeout_s + 60)
        self.client.headers.update({"Authorization": f"Bearer {token}", "User-Agent": UA})

    def month_usage_usd(self) -> float | None:
        """Gasto do ciclo mensal reportado pelo Apify (GET /users/me/limits → current.monthlyUsageUsd)."""
        r = self.client.get(f"{self.BASE}/users/me/limits")
        if r.status_code >= 400:
            raise SourceError(self.name, r.status_code, r.text[:200])
        return ((r.json().get("data") or {}).get("current") or {}).get("monthlyUsageUsd")

    def run_cap(self, n_tags: int) -> tuple[int, float]:
        """(vídeos por hashtag, teto em USD desta corrida), sem passar a mesada diária do guarda."""
        per_tag, cost = self.per_tag, self.start_cost + self.per_tag * n_tags * self.price
        if self.guard is not None:
            allow = self.guard.daily_allowance() / max(1, getattr(self, "runs_per_day", 1))
            if cost > allow:
                per_tag = int((allow - self.start_cost) / max(1e-9, n_tags * self.price))
                cost = self.start_cost + per_tag * n_tags * self.price
        return per_tag, round(cost, 4)

    def hourly(self, keyword: str, tags: list[str], days: int = 2) -> pl.DataFrame:
        tags = [t.lstrip("#") for t in tags if t]
        if not tags:
            return counts_df([])
        per_tag, cap = self.run_cap(len(tags))
        if per_tag < 1:
            raise SourceError(self.name, "BUDGET", "mesada diária esgotada")
        if self.guard is not None:
            self.guard.check(cap)
        body = {"hashtags": tags, "resultsPerPage": per_tag, "oldestPostDateUnified": str(days),
                "shouldDownloadVideos": False, "shouldDownloadCovers": False, "shouldDownloadSubtitles": False,
                "shouldDownloadSlideshowImages": False, "proxyCountryCode": "None"}
        params = {"maxTotalChargeUsd": cap, "maxItems": per_tag * len(tags), "timeout": self.timeout_s}
        items: list = []
        try:
            r = self.client.post(f"{self.BASE}/acts/{self.actor}/run-sync-get-dataset-items", params=params, json=body)
            if r.status_code >= 400:
                raise SourceError(self.name, r.status_code, r.text[:200])
            items = r.json() or []
        finally:  # o teto da corrida conta como gasto (estimativa por cima); ajusta-se pelos itens se vierem
            if self.guard is not None:
                got = [i for i in items if isinstance(i, dict) and not i.get("errorCode")]
                cost = min(cap, self.start_cost + len(got) * self.price) if items else cap
                self.guard.record(cost, len(got), keyword)
        posts = []
        for it in items:
            if not isinstance(it, dict) or it.get("errorCode"):
                continue
            t = it.get("createTimeISO")
            ts = (datetime.fromisoformat(t.replace("Z", "+00:00")) if t else
                  datetime.fromtimestamp(int(it["createTime"]), tz=timezone.utc) if it.get("createTime") else None)
            if ts is not None:
                posts.append({"id": str(it.get("id") or ""), "t": ts,
                              "author": ((it.get("authorMeta") or {}).get("name") or "")})
        if not posts:
            return counts_df([])
        g =(pl.DataFrame(posts).unique("id").with_columns(ts=pl.col("t").dt.truncate("1h"))
             .group_by("ts").agg(count=pl.len().cast(pl.Float64), authors=pl.col("author").n_unique().cast(pl.Float64)))
        return g.with_columns(source=pl.lit(self.name), keyword=pl.lit(keyword),
                              granularity=pl.lit("hour")).select(list(COUNT_SCHEMA)).cast(COUNT_SCHEMA)
