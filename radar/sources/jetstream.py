"""Bluesky Jetstream — firehose pública de TODOS os posts do Bluesky (grátis, sem conta, sem chave).

Liga por WebSocket a wss://jetstream*.bsky.network/subscribe?wantedCollections=app.bsky.feed.post e conta, hora a
hora, os posts em inglês (ou sem língua indicada) que mencionam cada palavra-chave de social_keywords.yaml.
Cobertura total (não é amostra): ~30 posts/s ≈ 2,5 M/dia.

Exatamente-uma-vez: uma hora só é gravada quando chega o 1.º evento da hora seguinte; o cursor guardado é o início
da hora ainda aberta. Depois de um reinício (ou de uma ligação perdida) a Jetstream repete os eventos desde esse
cursor (guarda ~24 h+), por isso a hora aberta é recontada do zero e nunca a dobrar. Se o radar arrancar sem cursor,
a 1.ª hora fica incompleta e não é gravada (não criar uma falsa queda).

Correspondência por palavra-chave (sem distinguir maiúsculas, frase inteira):
- `match` em social_keywords.yaml: lista de frases alternativas (ex.: [hoka, "#hoka"]);
- sem `match`: a `query` (separada por " OR ") como frase + cada `tags` como #tag.
"""

from __future__ import annotations

import json
import re
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from radar.core.logging import get_logger
from radar.sources.social import COUNT_SCHEMA, UA

log = get_logger("source.jetstream")

HOSTS = ["jetstream2.us-east.bsky.network", "jetstream1.us-east.bsky.network",
         "jetstream1.us-west.bsky.network", "jetstream2.us-west.bsky.network"]
HOUR_US = 3_600_000_000


def _term(t: str) -> re.Pattern:
    """Frase inteira (palavras seguidas, espaço ou hífen entre elas), sem distinguir maiúsculas; #tag e $CASHTAG
    só casam com o próprio prefixo."""
    t = t.strip()
    body = r"[\s\-]+".join(re.escape(w) for w in t.split())
    if t[:1] in "#$":
        return re.compile(body + r"(?!\w)", re.I)
    return re.compile(r"(?<![\w#@$])" + body + r"(?!\w)", re.I)


class KeywordMatcher:
    def __init__(self, keywords: list[dict]):
        self.rules: list[tuple[str, list[re.Pattern]]] = []
        for k in keywords:
            alts = k.get("match")
            if isinstance(alts, str):
                alts = [alts]
            if not alts:
                q = k.get("query") or k["keyword"]
                alts = [a.strip().strip('"') for a in re.split(r"\s+OR\s+", q) if a.strip()]
                alts += ["#" + t.lstrip("#") for t in k.get("tags") or []]
            self.rules.append((k["keyword"], [_term(a) for a in alts]))

    @property
    def keywords(self) -> list[str]:
        return [k for k, _ in self.rules]

    def match(self, text: str) -> list[str]:
        if not text:
            return []
        return [kw for kw, pats in self.rules if any(p.search(text) for p in pats)]


class JetstreamCollector:
    """Consome a Jetstream numa thread e grava contagens horárias em social_counts (source='bluesky')."""

    source = "bluesky"

    def __init__(self, store, keywords: list[dict], state_path: Path, langs: tuple[str, ...] = ("en",),
                 hosts: list[str] | None = None):
        self.store, self.matcher, self.state_path = store, KeywordMatcher(keywords), Path(state_path)
        self.langs, self.hosts = set(langs), hosts or HOSTS
        self.hour_us: int | None = None         # início da hora aberta (µs)
        self.partial = False                    # hora aberta começou a meio (sem cursor)
        self.counts: dict[str, int] = defaultdict(int)
        self.authors: dict[str, set] = defaultdict(set)
        self.seen = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ estado
    def load_cursor(self) -> int | None:
        try:
            return int(json.loads(self.state_path.read_text(encoding="utf-8"))["cursor"])
        except Exception:  # noqa: BLE001 — sem ficheiro / corrompido → começar ao vivo
            return None

    def save_cursor(self, cursor: int) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"cursor": cursor}), encoding="utf-8")
        tmp.replace(self.state_path)

    def reset(self, cursor: int | None) -> None:
        """Novo arranque/ligação: a hora aberta será recontada desde o cursor (ou fica parcial sem cursor)."""
        self.counts.clear()
        self.authors.clear()
        self.hour_us = cursor - cursor % HOUR_US if cursor else None
        self.partial = cursor is None
        self._resume_from = cursor  # se o 1.º evento vier muito depois do cursor, a Jetstream já não o tinha

    # ------------------------------------------------------------------ eventos (puro, testável)
    def handle(self, ev: dict) -> int:
        """Processa um evento da Jetstream; devolve linhas gravadas (quando fecha uma hora)."""
        t = ev.get("time_us")
        if not t:
            return 0
        written = 0
        h = t - t % HOUR_US
        if getattr(self, "_resume_from", None):
            if t - self._resume_from > 5 * 60_000_000 and h == self.hour_us:
                self.partial = True  # buraco no início da hora retomada: não gravar como hora completa
            self._resume_from = None
        if self.hour_us is None:
            self.hour_us = h
        elif h > self.hour_us:
            written = self.flush()
            self.hour_us, self.partial = h, False
            self.counts.clear()
            self.authors.clear()
            self.save_cursor(h)
        c = ev.get("commit") or {}
        if ev.get("kind") != "commit" or c.get("operation") != "create" or c.get("collection") != "app.bsky.feed.post":
            return written
        rec = c.get("record") or {}
        langs = rec.get("langs")
        if self.langs and langs and not (self.langs & set(langs)):
            return written
        self.seen += 1
        for kw in self.matcher.match(rec.get("text") or ""):
            self.counts[kw] += 1
            self.authors[kw].add(ev.get("did"))
        return written

    def flush(self) -> int:
        """Grava a hora aberta (todas as palavras-chave, zeros incluídos: 0 é informação, não falta de dados)."""
        if self.hour_us is None or self.partial:
            if self.partial:
                log.info("jetstream_skip_partial_hour", hour=self._ts(self.hour_us).isoformat() if self.hour_us else None)
            return 0
        ts = self._ts(self.hour_us)
        rows = [{"source": self.source, "keyword": kw, "ts": ts, "granularity": "hour",
                 "count": float(self.counts.get(kw, 0)), "authors": float(len(self.authors.get(kw, ())))}
                for kw in self.matcher.keywords]
        n = self.store.upsert_df("social_counts", pl.DataFrame(rows, schema=COUNT_SCHEMA))
        self.store.record_health("social:bluesky_firehose", ok=True, rows=n)
        log.info("jetstream_hour", hour=ts.isoformat(), posts=self.seen, matched=sum(self.counts.values()))
        self.seen = 0
        return n

    @staticmethod
    def _ts(us: int) -> datetime:
        return datetime.fromtimestamp(us / 1e6, tz=timezone.utc)

    # ------------------------------------------------------------------ ligação
    def url(self, host: str, cursor: int | None) -> str:
        u = f"wss://{host}/subscribe?wantedCollections=app.bsky.feed.post"
        return u + (f"&cursor={cursor}" if cursor else "")

    def run_forever(self) -> None:
        from websockets.sync.client import connect
        backoff, i = 5, 0
        while not self._stop.is_set():
            cursor = self.load_cursor()
            self.reset(cursor)
            host = self.hosts[i % len(self.hosts)]
            try:
                with connect(self.url(host, cursor), open_timeout=30, user_agent_header=UA,
                             max_size=2 ** 22) as ws:
                    log.info("jetstream_connected", host=host, resume=bool(cursor))
                    backoff = 5
                    while not self._stop.is_set():
                        self.handle(json.loads(ws.recv(timeout=120)))
            except Exception as exc:  # noqa: BLE001 — ligar de novo noutro servidor
                self.store.record_health("social:bluesky_firehose", ok=False, error=str(exc)[:200])
                log.warning("jetstream_disconnected", host=host, error=str(exc)[:200], retry_s=backoff)
                i += 1
                self._stop.wait(backoff)
                backoff = min(300, backoff * 2)

    def start(self) -> threading.Thread:
        self._thread = threading.Thread(target=self.run_forever, name="jetstream", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()
