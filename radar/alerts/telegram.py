"""Envio para o Telegram. Sem token configurado, escreve num ficheiro `outbox` (modo de ensaio).

O URL da API do Telegram contém o token, por isso nunca é registado; erros passam por `redact()`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx

from radar.core.logging import get_logger, redact

log = get_logger("telegram")
MAX_LEN = 4000


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, outbox: Path, client: httpx.Client | None = None) -> None:
        self.token, self.chat_id, self.outbox = token, chat_id, outbox
        self.client = client or httpx.Client(timeout=20)

    @property
    def live(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str) -> bool:
        chunks = [text[i:i + MAX_LEN] for i in range(0, len(text), MAX_LEN)] or [""]
        if not self.live:
            self.outbox.parent.mkdir(parents=True, exist_ok=True)
            with self.outbox.open("a", encoding="utf-8") as f:
                f.write(f"\n----- {datetime.now(timezone.utc).isoformat()} -----\n{text}\n")
            log.info("telegram_dry_run", chars=len(text), outbox=str(self.outbox))
            return False
        ok = True
        for chunk in chunks:
            try:
                r = self.client.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                     json={"chat_id": self.chat_id, "text": chunk, "parse_mode": "HTML",
                                           "disable_web_page_preview": True})
                if r.status_code != 200:
                    ok = False
                    log.error("telegram_failed", status=r.status_code, body=redact(r.text[:200]))
            except httpx.HTTPError as exc:
                ok = False
                log.error("telegram_error", error=redact(str(exc)))
        return ok
