"""Dia 2 — SEC em tempo quase real: Form 4 (módulo B) e 8-K materiais (módulo sec_8k)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import polars as pl

from radar.core.signal import Direction
from radar.sources.sec_edgar import parse_current_atom, parse_form4
from radar.strategies.insiders import InsidersModule
from radar.strategies.sec_realtime import (
    EightKModule, eightk_events, form4_candidates, poll_form4, sec_insider_rows,
)

FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <schemaVersion>X0609</schemaVersion>
  <documentType>4</documentType>
  <issuer><issuerCik>0001111111</issuerCik><issuerName>Acme Inc</issuerName>
    <issuerTradingSymbol>acme</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>0002222222</rptOwnerCik><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>1</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner><isOther>0</isOther><officerTitle>Chief Executive Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <aff10b5One>0</aff10b5One>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-24</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>10000</value><footnoteId id="F1"/></transactionShares>
        <transactionPricePerShare><value>12.5</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts><sharesOwnedFollowingTransaction><value>50000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-24</value></transactionDate>
      <transactionCoding><transactionCode>F</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>500</value></transactionShares>
        <transactionPricePerShare><value>12.0</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>"""

FILED = datetime(2026, 11, 25, 21, 5, 38, tzinfo=timezone.utc)

FEED = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>4 - DOE JANE (0002222222) (Reporting)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/2222222/000110465926000001/0001104659-26-000001-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-11-25</summary><updated>2026-11-25T16:05:38-05:00</updated></entry>
<entry><title>4 - Acme Inc (0001111111) (Issuer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1111111/000110465926000001/0001104659-26-000001-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-11-25</summary><updated>2026-11-25T16:05:38-05:00</updated></entry>
<entry><title>485BXT - Some ETF Trust (0001111111) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1111111/000139834426000002/0001398344-26-000002-index.htm"/>
<summary type="html">x</summary><updated>2026-11-25T16:05:01-05:00</updated></entry>
<entry><title>8-K - Acme Inc (0001111111) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1111111/000110465926000003/0001104659-26-000003-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-11-25 &lt;br&gt;Item 1.01: Entry into a Material Definitive Agreement
&lt;br&gt;Item 4.02: Non-Reliance on Previously Issued Financial Statements
&lt;br&gt;Item 9.01: Financial Statements and Exhibits</summary><updated>2026-11-25T16:30:00-05:00</updated></entry>
<entry><title>8-K - Nobody Corp (0009999999) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/9999999/000110465926000004/0001104659-26-000004-index.htm"/>
<summary type="html">&lt;br&gt;Item 1.03: Bankruptcy or Receivership</summary><updated>2026-11-25T16:31:00-05:00</updated></entry>
</feed>"""

META = {"ACME": {"cik": "0001111111", "cap_bucket": "small", "liquid": True, "market_cap": 1e9}}


def test_parse_form4_to_quiver_format():
    rows = parse_form4(FORM4, FILED)
    assert len(rows) == 2
    p = rows[0]
    assert p["Ticker"] == "ACME" and p["Name"] == "DOE JANE" and p["TransactionCode"] == "P"
    assert p["Shares"] == 10000 and p["PricePerShare"] == 12.5 and p["AcquiredDisposedCode"] == "A"
    assert p["Date"] == "2026-11-24T00:00:00.000" and p["fileDate"] == "2026-11-25T21:05:38.000"
    assert p["officerTitle"] == "Chief Executive Officer" and p["isOfficer"] and not p["is10b5One"]
    assert p["directOrIndirectOwnership"] == "D"
    assert rows[1]["TransactionCode"] == "F"


def test_feed_items_and_form4_candidates():
    feed = parse_current_atom(FEED)
    eight = feed.filter(pl.col("form") == "8-K")
    assert eight["items"].to_list()[0] == ["1.01", "4.02", "9.01"]
    cand = form4_candidates(feed, {"0001111111"}, known=set())
    assert cand.height == 1 and cand["role"][0] == "Issuer"  # 485BXT e a linha "Reporting" ficam de fora
    assert form4_candidates(feed, {"0001111111"}, known={"0001104659-26-000001"}).is_empty()


class FakeSec:
    def __init__(self):
        self.reads = 0

    def current_feed(self, form, count=100):
        return parse_current_atom(FEED)

    def form4_rows(self, href, filed):
        self.reads += 1
        return parse_form4(FORM4, filed)


def test_poll_form4_stores_purchases_once(store):
    sec = FakeSec()
    r = poll_form4(store, sec, {"0001111111"})
    assert r["read"] == 1 and r["purchases"] == 1
    r2 = poll_form4(store, sec, {"0001111111"})
    assert r2["read"] == 0 and sec.reads == 1  # a mesma entrega não volta a ser pedida
    rows = sec_insider_rows(store, days=10, today=date(2026, 11, 26))
    assert rows.height == 1 and rows["Ticker"][0] == "ACME"
    payload = store.one("SELECT payload FROM raw_events WHERE dataset = 'form4'")[0]
    assert json.loads(payload)[0]["TransactionCode"] == "P"  # só compras são guardadas


class QuiverDup:
    def insiders(self):
        row = parse_form4(FORM4, FILED)[0]
        row = {k: v for k, v in row.items() if k != "is10b5One"}
        row["Name"] = "Doe Jane"                   # mesma compra, nome com outra capitalização
        row["fileDate"] = "2026-11-25T21:20:00.000"  # Quiver chega 15 min depois
        return pl.DataFrame([row], infer_schema_length=None)


def test_insiders_merges_sec_and_quiver_without_double_counting():
    sec_rows = pl.DataFrame(parse_form4(FORM4, FILED), infer_schema_length=None)
    mod = InsidersModule(QuiverDup(), {"min_value_single": 50_000}, META, extra_loader=lambda: sec_rows)
    buys = mod.purchases(mod.fetch())
    assert buys.height == 1 and buys["fileDate"][0] == "2026-11-25T21:05:38.000"  # fica a da SEC (mais cedo)
    sigs = mod.run()
    assert len(sigs) == 1 and sigs[0].event_type == "insider_buy" and sigs[0].meta["n_insiders"] == 1
    only_quiver = InsidersModule(QuiverDup(), {"min_value_single": 50_000}, META).run()
    assert only_quiver[0].signal_id == sigs[0].signal_id  # mesmo evento → mesmo ID (dedup no armazenamento)


def test_insiders_ignores_10b5_1_purchases():
    rows = parse_form4(FORM4.replace("<aff10b5One>0</aff10b5One>", "<aff10b5One>1</aff10b5One>"), FILED)
    mod = InsidersModule(None, {}, META, extra_loader=lambda: pl.DataFrame(rows, infer_schema_length=None))
    assert mod.purchases(mod.fetch()).is_empty()


def test_eightk_signals():
    feed = parse_current_atom(FEED)
    ev = eightk_events(feed, {"0001111111": "ACME"})
    assert sorted(ev["item"].to_list()) == ["1.01", "4.02"]  # 9.01 ignorado; Nobody Corp fora do universo
    mod = EightKModule(None, {}, META)
    sigs = {s.meta["item"]: s for s in mod.to_signals(ev)}
    assert sigs["4.02"].direction == Direction.BEAR and sigs["4.02"].event_type == "non_reliance_restatement"
    assert sigs["4.02"].strength == 90  # 75 + 15 (small cap)
    assert sigs["1.01"].direction == Direction.BULL and sigs["1.01"].sub_type == "item_1.01"
    assert sigs["1.01"].public_time == datetime(2026, 11, 25, 21, 30, tzinfo=timezone.utc)
    assert sigs["1.01"].signal_id != sigs["4.02"].signal_id
