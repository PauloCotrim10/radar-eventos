"""Cliente HTTP base: rate limit, retries com backoff e cache em disco.

- Chaves sempre em cabeçalhos (nunca no URL), por isso os URLs podem ir para logs e para a chave de cache.
- Cache: um ficheiro .json.gz por pedido (URL + parâmetros), com TTL por pedido. As respostas de APIs pagas
  ficam guardadas para não gastar quota a repetir pedidos.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from radar.core.logging import get_logger, redact


class RateLimiter:
    def __init__(self, per_minute: float) -> None:
        self.interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        if not self.interval:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self.interval
        if delay > 0:
            time.sleep(delay)


class DiskCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        h = hashlib.sha1(key.encode()).hexdigest()
        return self.root / h[:2] / f"{h}.json.gz"

    def get(self, key: str, ttl_seconds: float | None) -> Any | None:
        p = self._path(key)
        if not p.exists():
            return None
        if ttl_seconds is not None and time.time() - p.stat().st_mtime > ttl_seconds:
            return None
        try:
            with gzip.open(p, "rt", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def set(self, key: str, value: Any) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(value, f)
        tmp.replace(p)


class SourceError(RuntimeError):
    def __init__(self, source: str, status: int | str, message: str) -> None:
        super().__init__(f"{source}: {status} {message}")
        self.source, self.status = source, status


class HttpSource:
    name = "http"
    retry_statuses = {429, 500, 502, 503, 504}

    def __init__(self, base_url: str, headers: dict[str, str], per_minute: float, cache_dir: Path | None,
                 timeout: float = 60.0, max_retries: int = 4, client: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(headers=headers, timeout=timeout, follow_redirects=True)
        if client is not None:
            self.client.headers.update(headers)
        self.limiter = RateLimiter(per_minute)
        self.cache = DiskCache(cache_dir / self.name) if cache_dir else None
        self.max_retries = max_retries
        self.log = get_logger(f"source.{self.name}")

    def get_json(self, path_or_url: str, params: dict | None = None, ttl: float | None = 0) -> Any:
        """GET com cache. `ttl` em segundos: None = nunca expira; 0 = não usar cache."""
        url = path_or_url if path_or_url.startswith("http") else f"{self.base_url}{path_or_url}"
        key = url + "?" + json.dumps(params or {}, sort_keys=True)
        if self.cache and ttl != 0:
            hit = self.cache.get(key, ttl)
            if hit is not None:
                return hit
        data = self._fetch(url, params)
        if self.cache and ttl != 0:
            self.cache.set(key, data)
        return data

    def _fetch(self, url: str, params: dict | None) -> Any:
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            try:
                resp = self.client.get(url, params=params)
            except httpx.TransportError as exc:
                last = exc
                self.log.warning("transport_error", url=url, attempt=attempt, error=redact(str(exc)))
                time.sleep(min(60, 2 ** attempt))
                continue
            if resp.status_code in self.retry_statuses and attempt < self.max_retries:
                wait = float(resp.headers.get("retry-after") or min(60, 2 ** (attempt + 1)))
                self.log.warning("retry", url=url, status=resp.status_code, wait=wait)
                time.sleep(wait)
                continue
            if resp.status_code >= 400:
                raise SourceError(self.name, resp.status_code, redact(resp.text[:200]))
            try:
                return resp.json()
            except ValueError as exc:
                raise SourceError(self.name, resp.status_code, "resposta não é JSON") from exc
        raise SourceError(self.name, "ERR", redact(str(last)))

    def close(self) -> None:
        self.client.close()
