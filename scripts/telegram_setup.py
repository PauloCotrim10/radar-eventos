"""Descobre o TELEGRAM_CHAT_ID a partir da última mensagem enviada ao bot e grava-o no .env.

Uso: python scripts/telegram_setup.py   (antes, manda uma mensagem qualquer ao teu bot)
Nunca imprime o token.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"


def main() -> int:
    load_dotenv(ENV)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN vazio no .env")
        return 1
    base = f"https://api.telegram.org/bot{token}"
    me = httpx.get(f"{base}/getMe", timeout=20).json()
    if not me.get("ok"):
        print("Token inválido (getMe falhou).")
        return 1
    print(f"Bot: @{me['result'].get('username')}")
    upd = httpx.get(f"{base}/getUpdates", timeout=20).json().get("result", [])
    chats = {}
    for u in upd:
        msg = u.get("message") or u.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private":
            chats[chat["id"]] = chat.get("first_name") or chat.get("username") or "?"
    if not chats:
        print("Sem mensagens privadas. Abre o bot no Telegram, carrega em Start e manda 'olá'; depois repete.")
        return 2
    chat_id, name = list(chats.items())[-1]
    text = ENV.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^TELEGRAM_CHAT_ID=.*$", f"TELEGRAM_CHAT_ID={chat_id}", text)
    ENV.write_text(text, encoding="utf-8")
    print(f"Chat encontrado: {name} → TELEGRAM_CHAT_ID gravado no .env")
    r = httpx.post(f"{base}/sendMessage", timeout=20, json={
        "chat_id": chat_id, "parse_mode": "HTML",
        "text": "✅ <b>Radar de Eventos</b>: alerta de teste. Ligação ao Telegram a funcionar."})
    print("Mensagem de teste enviada." if r.status_code == 200 else f"Envio falhou: HTTP {r.status_code}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
