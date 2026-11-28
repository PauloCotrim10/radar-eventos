"""Fontes sociais gratuitas novas: firehose do Bluesky (Jetstream), Mastodon multi-instância, Google News RSS."""

from __future__ import annotations

from datetime import date, datetime, timezone

import httpx

from radar.sources.jetstream import HOUR_US, JetstreamCollector, KeywordMatcher
from radar.sources.social import GoogleNewsSource, MastodonSource, MultiMastodonSource

KW = [{"keyword": "Hoka", "match": ["hoka", "#hoka"]},
      {"keyword": "Celsius", "match": ["celsius energy", "$CELH"]},
      {"keyword": "Roblox", "tags": ["roblox"]}]          # sem match: keyword + #tag
H0 = int(datetime(2026, 11, 28, 10, tzinfo=timezone.utc).timestamp() * 1_000_000)


def post(t_us, text, did="did:plc:a", langs=("en",)):
    return {"kind": "commit", "did": did, "time_us": t_us, "commit": {
        "operation": "create", "collection": "app.bsky.feed.post",
        "record": {"text": text, **({"langs": list(langs)} if langs is not None else {})}}}


def test_matcher_phrases_and_ambiguity():
    m = KeywordMatcher(KW)
    assert m.match("new HOKA Clifton") == ["Hoka"]
    assert m.match("it is 30 celsius") == []
    assert m.match("Celsius-energy can") == ["Celsius"]
    assert m.match("buying $CELH today") == ["Celsius"]
    assert m.match("#roblox and Roblox") == ["Roblox"]
    assert m.match("robloxian") == [] and m.match("") == []


def test_firehose_hourly_counts_cursor_and_partial(store, tmp_path):
    c = JetstreamCollector(store, KW, tmp_path / "cur.json")
    c.reset(None)                                             # arranque sem cursor → 1.ª hora parcial
    c.handle(post(H0 + 1000, "hoka"))
    assert c.handle(post(H0 + HOUR_US + 1, "Hoka run", did="did:a")) == 0   # hora parcial não é gravada
    assert c.load_cursor() == H0 + HOUR_US
    c.handle(post(H0 + HOUR_US + 2, "#hoka love", did="did:b"))
    c.handle(post(H0 + HOUR_US + 3, "hoka again", did="did:b"))
    c.handle(post(H0 + HOUR_US + 4, "hoka em português", langs=("pt",)))   # outra língua: ignorado
    c.handle(post(H0 + HOUR_US + 5, "hoka sem língua", did="did:c", langs=None))
    c.handle({"kind": "identity", "time_us": H0 + HOUR_US + 6})
    assert c.handle(post(H0 + 2 * HOUR_US + 1, "nada")) == 3  # fecha a hora 11:00 → 3 palavras (zeros incluídos)
    rows = {r["keyword"]: (r["count"], r["authors"]) for r in store.query(
        "SELECT * FROM social_counts WHERE source='bluesky'").iter_rows(named=True)}
    assert rows == {"Hoka": (4.0, 3.0), "Celsius": (0.0, 0.0), "Roblox": (0.0, 0.0)}
    assert c.load_cursor() == H0 + 2 * HOUR_US

    # reinício: recomeça no cursor e reconta a hora aberta do zero (nada a dobrar)
    c2 = JetstreamCollector(store, KW, tmp_path / "cur.json")
    c2.reset(c2.load_cursor())
    c2.handle(post(H0 + 2 * HOUR_US + 1, "Roblox"))
    c2.handle(post(H0 + 3 * HOUR_US + 1, "x"))
    got = store.query("SELECT count FROM social_counts WHERE keyword='Roblox' ORDER BY ts")["count"].to_list()
    assert got == [0.0, 1.0]

    # cursor já fora da retenção (1.º evento 20 min depois): hora marcada como parcial
    c3 = JetstreamCollector(store, KW, tmp_path / "cur.json")
    c3.reset(H0 + 5 * HOUR_US)
    c3.handle(post(H0 + 5 * HOUR_US + 20 * 60_000_000, "hoka"))
    assert c3.partial and c3.handle(post(H0 + 6 * HOUR_US, "x")) == 0


def masto(posts):
    def h(req):
        if "max_id" in req.url.params:
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=posts)
    return httpx.Client(transport=httpx.MockTransport(h))


def test_multi_mastodon_dedupes_federated_posts():
    a = [{"id": "1", "created_at": "2026-11-28T10:05:00Z", "uri": "https://x/1", "account": {"acct": "ana"}},
         {"id": "2", "created_at": "2026-11-28T10:10:00Z", "uri": "https://x/2", "account": {"acct": "rui@other"}}]
    b = [{"id": "9", "created_at": "2026-11-28T10:10:00Z", "uri": "https://x/2", "account": {"acct": "rui@other"}},
         {"id": "8", "created_at": "2026-11-28T10:20:00Z", "uri": "https://y/8", "account": {"acct": "ana"}}]
    mm = MultiMastodonSource.__new__(MultiMastodonSource)
    mm.sources = [MastodonSource("https://one.social", per_minute=6000, client=masto(a)),
                  MastodonSource("https://two.social", per_minute=6000, client=masto(b))]
    df = mm.hourly("Hoka", "hoka", datetime(2026, 11, 28, 9, tzinfo=timezone.utc))
    r = df.row(0, named=True)
    assert r["count"] == 3.0 and r["authors"] == 3.0      # ana@one ≠ ana@two; post 2 contado 1×


def test_google_news_daily_counts():
    rss = b"""<?xml version="1.0"?><rss><channel>
      <item><title>a</title><pubDate>Fri, 27 Nov 2026 10:00:00 GMT</pubDate></item>
      <item><title>b</title><pubDate>Fri, 27 Nov 2026 23:30:00 GMT</pubDate></item>
      <item><title>c</title><pubDate>Thu, 26 Nov 2026 08:00:00 GMT</pubDate></item>
      <item><title>hoje</title><pubDate>Sat, 28 Nov 2026 08:00:00 GMT</pubDate></item></channel></rss>"""
    seen = []

    def h(req):
        seen.append(req.url.params["q"])
        return httpx.Response(200, content=rss)
    g = GoogleNewsSource(per_minute=6000, client=httpx.Client(transport=httpx.MockTransport(h)))
    df = g.daily("Hoka", '"Hoka" shoes', days=7, today=date(2026, 11, 28))
    got = {r["ts"].date(): r["count"] for r in df.iter_rows(named=True)}
    assert seen == ['"Hoka" shoes when:7d'] and got[date(2026, 11, 27)] == 2 and got[date(2026, 11, 26)] == 1
    assert date(2026, 11, 28) not in got and len(got) == 6   # dia de hoje incompleto fica de fora
