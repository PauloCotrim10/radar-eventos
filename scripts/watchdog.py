"""Vigilante externo do radar 24/7 (corre de 15 em 15 min numa tarefa agendada separada).

Se o heartbeat (<dados>/heartbeat.json, escrito pelo radar a cada 5 min) tiver mais de 20 minutos:
  1. tenta arrancar a tarefa RadarEventos;
  2. avisa no Telegram (no máximo uma vez por hora; estado em <dados>/watchdog_state.json).
Quando o radar volta, avisa que recuperou. Não abre a base de dados.

Instalação (só com autorização do utilizador):
  powershell -ExecutionPolicy Bypass -File scripts\\install_watchdog.ps1
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.alerts.telegram import TelegramNotifier  # noqa: E402
from radar.core.config import settings  # noqa: E402
from radar.core.maintenance import ensure_dashboard, heartbeat_age  # noqa: E402

STALE_MIN = 20


def main() -> int:
    s = settings()
    hb, state_f = s.data_dir / "heartbeat.json", s.data_dir / "watchdog_state.json"
    try:
        state = json.loads(state_f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    tg = TelegramNotifier(s.secrets.telegram_bot_token, s.secrets.telegram_chat_id, s.log_dir / "telegram_outbox.txt")
    age = heartbeat_age(hb)
    now = datetime.now(timezone.utc)
    if age is not None and age <= STALE_MIN:
        if state.get("down_since"):
            tg.send(f"🟢 <b>Radar</b> recuperou (estava em baixo desde {state['down_since'][:16]} UTC).")
        state = {}
    else:
        state.setdefault("down_since", now.isoformat())
        subprocess.run(["powershell", "-NoProfile", "-Command", "Start-ScheduledTask -TaskName RadarEventos"],
                       capture_output=True, timeout=60, check=False)
        last = state.get("last_alert")
        if not last or now - datetime.fromisoformat(last) > timedelta(hours=1):
            tg.send(f"🔴 <b>Radar parado</b>: sem heartbeat há {'?' if age is None else f'{age:.0f}'} min. "
                    "Tentei reiniciar a tarefa RadarEventos. O PC está ligado e sem suspensão?")
            state["last_alert"] = now.isoformat()
    state_f.write_text(json.dumps(state), encoding="utf-8")
    try:   # o dashboard também fica sempre ligado (http://localhost:8501)
        ensure_dashboard(Path(__file__).resolve().parents[1], s.log_dir)
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
