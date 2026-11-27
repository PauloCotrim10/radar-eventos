"""Dia 5 — robustez (heartbeat, backup, cache, erros de jobs) e módulos D, F e H."""

from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from radar.core import maintenance as mt
from radar.core.signal import Direction
from radar.strategies.altdata import AltDataModule, app_events, patent_events, publisher_ticker
from radar.strategies.structural import StructuralModule, structural_events, tickers_from_names
from radar.strategies.watchlist import NotesModule, watchlist_tickers

TODAY = date(2026, 11, 27)


# ------------------------------------------------------------------------------------------ robustez
def test_heartbeat_roundtrip(tmp_path):
    p = tmp_path / "hb.json"
    assert mt.heartbeat_age(p) is None
    mt.write_heartbeat(p, {"jobs": 3})
    assert 0 <= mt.heartbeat_age(p) < 1
    assert mt.heartbeat_age(p, now=datetime.now(timezone.utc) + timedelta(minutes=30)) > 29


def test_backup_keeps_last_n(store, tmp_path):
    store.execute("INSERT INTO tickers (ticker, name) VALUES ('ACME', 'Acme')")
    for d in (1, 2, 3, 4):
        mt.backup_database(store, tmp_path / "bk", keep=2, today=datetime(2026, 11, d, tzinfo=timezone.utc))
    kept = sorted(p.name for p in (tmp_path / "bk").iterdir())
    assert kept == ["20261103", "20261104"] and any((tmp_path / "bk" / "20261104").rglob("*.parquet"))


def test_prune_cache_only_old_files(tmp_path):
    old, new = tmp_path / "a" / "old.json.gz", tmp_path / "a" / "new.json.gz"
    old.parent.mkdir()
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    os.utime(old, (time.time() - 200 * 86400,) * 2)
    assert mt.prune_cache(tmp_path, 180) == 1 and new.exists() and not old.exists()


class _Ev:
    def __init__(self, code, job_id, exception=None):
        self.code, self.job_id, self.exception = code, job_id, exception


class _Radar:
    def __init__(self, store):
        self.store, self.sent = store, []

    def send_system(self, text):
        self.sent.append(text)


def test_job_error_notifier_throttles_and_recovers(store):
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
    r = _Radar(store)
    n = mt.JobErrorNotifier(r)
    n(_Ev(EVENT_JOB_ERROR, "module:x", RuntimeError("boom")))
    n(_Ev(EVENT_JOB_ERROR, "module:x", RuntimeError("boom")))
    n(_Ev(EVENT_JOB_MISSED, "module:y"))
    assert len(r.sent) == 1 and "module:x" in r.sent[0]  # 1 aviso em 6h; execuções perdidas não avisam
    assert store.one("SELECT consecutive_failures FROM source_health WHERE source = 'job:module:x'")[0] == 2
    n(_Ev(EVENT_JOB_EXECUTED, "module:x"))
    assert store.one("SELECT consecutive_failures FROM source_health WHERE source = 'job:module:x'")[0] == 0


# ------------------------------------------------------------------------------------------ F — estruturais
META = {"CATY": {"cap_bucket": "mid", "cik": "0000861842"}, "BIG": {"cap_bucket": "large", "cik": "1"}}


def test_structural_events_and_signals():
    assert tickers_from_names(["CATHAY GENERAL BANCORP  (CATY)  (CIK 0000861842)", "X CORP (A, B)  (CIK 1)", "nada"]) \
        == ["CATY", "A", "B"]
    hits = {"buyback": [{"adsh": "0001-26-1", "file_date": "2026-11-25", "form": "8-K", "file_type": "EX-99.1",
                         "display_names": ["CATHAY GENERAL BANCORP  (CATY)  (CIK 0000861842)"]},
                        {"adsh": "0001-26-1", "file_date": "2026-11-25", "form": "8-K", "file_type": "8-K",
                         "display_names": ["CATHAY GENERAL BANCORP  (CATY)  (CIK 0000861842)"]},  # mesmo 8-K
                        {"adsh": "0001-26-2", "file_date": "2026-11-25", "display_names": ["OTC CO (OTCX)  (CIK 9)"]}],
            "spinoff": [{"adsh": "0001-26-3", "file_date": "2026-11-24", "display_names": ["BIG INC (BIG)  (CIK 1)"]}]}
    ev = structural_events(hits, META)
    assert sorted(ev["ticker"].to_list()) == ["BIG", "CATY"]  # OTCX fora do universo; 8-K repetido conta 1 vez
    sigs = {s.ticker: s for s in StructuralModule(None, {}, META).to_signals(ev)}
    assert sigs["CATY"].event_type == "buyback_announced" and sigs["CATY"].strength == 50  # 40 + mid
    assert sigs["BIG"].event_type == "spinoff_announced" and sigs["BIG"].strength == 45
    assert sigs["CATY"].public_time == datetime(2026, 11, 25, 22, tzinfo=timezone.utc)  # só data → fim do dia
    assert "000086184" not in sigs["CATY"].evidence[0] and "/861842/" in sigs["CATY"].evidence[0]


# ------------------------------------------------------------------------------------------ D — dados alternativos
PUBS = [(__import__("re").compile("^duolingo", 2), "DUOL"), (__import__("re").compile("^robinhood", 2), "HOOD")]


def _ranks(rows):
    return pl.DataFrame(rows, schema={"day": pl.Date, "chart": pl.Utf8, "rank": pl.Int32, "app_id": pl.Utf8,
                                      "name": pl.Utf8, "artist": pl.Utf8})


def test_app_breakouts():
    hist = [{"day": TODAY - timedelta(days=d), "chart": "top-free", "rank": 60, "app_id": "1", "name": "Duolingo",
             "artist": "Duolingo"} for d in range(1, 8)]
    hist += [{"day": TODAY - timedelta(days=d), "chart": "top-free", "rank": 5, "app_id": "2", "name": "Robinhood",
              "artist": "Robinhood Markets, Inc."} for d in range(1, 8)]
    cur = [{"day": TODAY, "chart": "top-free", "rank": 8, "app_id": "1", "name": "Duolingo", "artist": "Duolingo"},
           {"day": TODAY, "chart": "top-free", "rank": 4, "app_id": "2", "name": "Robinhood", "artist": "Robinhood Markets, Inc."},
           {"day": TODAY, "chart": "top-free", "rank": 1, "app_id": "3", "name": "TikTok", "artist": "TikTok Ltd."}]
    ev = app_events(_ranks(hist + cur), PUBS, TODAY)
    assert ev["ticker"].to_list() == ["DUOL"] and ev["why"][0] == "entrou no top 10"  # HOOD já lá estava; TikTok privado
    assert app_events(_ranks(cur), PUBS, TODAY).is_empty()  # 1.º dia sem histórico: nenhum sinal
    assert publisher_ticker("ROBINHOOD MARKETS", PUBS) == "HOOD" and publisher_ticker(None, PUBS) is None


def test_patent_surge_needs_history():
    recent = [{"ticker": "ACME", "date": TODAY - timedelta(days=d % 25)} for d in range(15)]
    assert patent_events(pl.DataFrame(recent), TODAY).is_empty()  # sem 90 dias de histórico
    old = [{"ticker": "ACME", "date": TODAY - timedelta(days=60 + 30 * m)} for m in range(5)]
    ev = patent_events(pl.DataFrame(recent + old), TODAY)
    assert ev["ticker"].to_list() == ["ACME"] and ev["recent"][0] == 15


def test_altdata_module_signals(store):
    store.upsert_df("appstore_ranks", _ranks([{"day": TODAY - timedelta(days=d), "chart": "top-free", "rank": 3 if d == 0 else 40,
                                               "app_id": "1", "name": "Duolingo", "artist": "Duolingo"} for d in range(5)]))
    mod = AltDataModule(store, {}, {"DUOL": {"cap_bucket": "mid"}}, today=TODAY)
    mod.pubs = PUBS
    sigs = mod.run()
    assert len(sigs) == 1 and sigs[0].ticker == "DUOL" and sigs[0].event_type == "app_breakout" and sigs[0].strength == 50


# ------------------------------------------------------------------------------------------ H — watchlist e notas
def test_notes_module_and_watchlist_config():
    notes = [{"ticker": "cgnx", "direction": "bull", "strength": 70, "date": "2026-11-20", "horizon": 20, "text": "x"},
             {"ticker": "ZBRA", "direction": "bear", "strength": 40, "date": "2026-10-01", "horizon": 20},  # expirada
             {"ticker": "KEYS", "direction": "sideways", "date": "2026-11-26"},                                # inválida
             {"ticker": "ADI", "date": "2026-12-25"}]                                                        # futura
    sigs = NotesModule({}, {}, notes=notes, today=TODAY).run()
    assert [s.ticker for s in sigs] == ["CGNX"] and sigs[0].direction == Direction.BULL and sigs[0].strength == 70
    assert sigs[0].strategy == "watchlist" and sigs[0].event_type == "manual_note"
    assert watchlist_tickers({"sector": {"tickers": ["cgnx", "TDY"]}}) == {"sector": ["CGNX", "TDY"]}


def test_repo_yaml_files_are_valid():
    from radar.strategies.altdata import load_publishers
    from radar.strategies.watchlist import load_notes
    assert len(load_publishers("app_publishers.yaml")) >= 40
    assert load_notes("notes.yaml") == []
