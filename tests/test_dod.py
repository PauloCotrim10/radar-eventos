"""Dia 2 — módulo C em tempo quase real: anúncios de contratos do DoD."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from radar.sources.dod import build_name_index, load_aliases, match_company, normalize_name, parse_awards, parse_rss
from radar.strategies.contracts import ContractsModule, dod_contract_rows, dod_rows_from_awards, poll_dod

RSS = """<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>
<item><title>
Contracts for Nov. 25, 2026
</title><link>https://www.war.gov/News/Contracts/Contract/Article/1/contracts-for-nov-25-2026/</link>
<pubDate>Wed, 25 Nov 2026 22:11:40 GMT</pubDate></item>
<item><title>Some other news</title><link>https://www.war.gov/x</link><pubDate>Wed, 25 Nov 2026 20:00:00 GMT</pubDate></item>
</channel></rss>"""

PAGE = """<p>Official websites use .gov</p>
<p style="text-align: center;"><strong>NAVY</strong></p>
<p>Northrop Grumman Systems Corp., Melbourne, Florida, is awarded a $1,130,397,498 cost-plus-incentive-fee
modification (P00018) to exercise options for E-130J test articles.&nbsp;</p>
<p>Acme Widgets Inc.,* Dayton, Ohio, was awarded a $40,000,000 firm-fixed-price contract for widgets.</p>
<p style="text-align: center;"><strong>ARMY</strong></p>
<p>Greenfield International Corp.,* Woodbridge, Virginia (W912QR-27-D-A002); Crico Enterprise LLC,* Louisville,
Kentucky (W912QR-27-D-A001); and Yenrub Consulting Group LLC,* McDonough, Georgia, will compete for each order of
the $20,000,000 firm-fixed-price contract for janitorial services.</p>
<p>CORRECTION: The contract for Tenova Inc.,* Coraopolis, Pennsylvania, was announced on Nov. 20, 2026.</p>
<p>Private Shipyard LLC, Mobile, Alabama, was awarded a $9,000,000 contract for repairs.</p>"""

PUB = datetime(2026, 11, 25, 22, 11, 40, tzinfo=timezone.utc)


def test_parse_rss_and_awards():
    arts = parse_rss(RSS)
    assert len(arts) == 1 and arts[0]["published"] == PUB
    aw = parse_awards(PAGE)
    assert [a["company"] for a in aw] == ["Northrop Grumman Systems Corp.", "Acme Widgets Inc.", "Private Shipyard LLC"]
    assert aw[0]["amount"] == 1_130_397_498 and aw[0]["branch"] == "Navy" and aw[2]["branch"] == "Army"


def test_company_matching_aliases_and_names():
    aliases = load_aliases("dod_aliases.yaml")
    idx = build_name_index({"ACME": "Acme Widgets, Inc.", "AW1": "Acme Widgets Holdings", "NOC": "Northrop Grumman Corp"})
    assert normalize_name("Acme Widgets, Inc.") == "ACME WIDGETS"
    assert "ACME WIDGETS" not in idx  # dois tickers com o mesmo nome normalizado → ambíguo, fora
    assert match_company("Northrop Grumman Systems Corp.", aliases, idx) == "NOC"
    assert match_company("Electric Boat Corp.", aliases, idx) == "GD"
    assert match_company("Sikorsky Aircraft Corp.", aliases, idx) == "LMT"
    assert match_company("Deloitte Consulting LLP", aliases, idx) is None  # alias vazio = privada
    assert match_company("Totally Unknown LLC", aliases, idx) is None


class FakeDod:
    def __init__(self):
        self.pages = 0

    def recent_articles(self):
        return parse_rss(RSS)

    def article_awards(self, url):
        self.pages += 1
        return parse_awards(PAGE)


def test_poll_dod_and_contracts_signal(store, monkeypatch):
    import radar.strategies.contracts as c
    monkeypatch.setattr(c, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: PUB + timedelta(hours=1))}))
    aliases = load_aliases("dod_aliases.yaml")
    idx = build_name_index({"ACME": "Acme Widgets Inc"})
    dod = FakeDod()
    r = poll_dod(store, dod, aliases, idx)
    assert r == {"articles": 1, "awards": 3, "mapped": 2, "blocked": 0}
    assert poll_dod(store, dod, aliases, idx)["articles"] == 0 and dod.pages == 1  # artigo já lido
    rows = dod_contract_rows(store, today=date(2026, 11, 26))
    assert sorted(rows["Ticker"].to_list()) == ["ACME", "NOC"]
    meta = {"ACME": {"market_cap": 500e6, "cap_bucket": "small"}, "NOC": {"market_cap": 80e9, "cap_bucket": "large"}}
    mod = ContractsModule(None, {"min_amount": 7.5e6, "min_materiality": 0.01}, meta, extra_loader=lambda: rows)
    sigs = mod.run()
    assert len(sigs) == 2  # ACME 8% do market cap; NOC 1,4%
    acme = next(s for s in sigs if s.ticker == "ACME")
    assert acme.sub_type == "dod" and acme.source == "dod:contracts" and acme.event_type == "material_contract"
    assert acme.public_time == PUB and acme.evidence[0].startswith("https://www.war.gov/")


def test_dod_rows_skip_unmapped():
    rows = dod_rows_from_awards(parse_awards(PAGE), PUB, "u", load_aliases("dod_aliases.yaml"), {})
    assert [r["Ticker"] for r in rows] == ["NOC"] and rows[0]["Source"] == "dod:contracts"



def test_poll_dod_skips_blocked_articles(store):
    from datetime import datetime, timezone

    from radar.sources.base import SourceError

    class Blocked:
        def recent_articles(self):
            return [{"title": "Contracts for Dec. 1", "url": "https://x/a1", "published": datetime.now(timezone.utc)}]

        def article_awards(self, url):
            raise SourceError("dod", 403, url)
    r = poll_dod(store, Blocked(), [], {})
    assert r["blocked"] == 1 and r["articles"] == 0
