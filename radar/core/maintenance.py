"""Robustez do radar 24/7: heartbeat, backup da base, limpeza da cache, avisos de jobs que falham.

- heartbeat: <dados>/heartbeat.json a cada 5 min (lido pelo vigilante externo scripts/watchdog.py).
- backup: EXPORT DATABASE em parquet para <dados>/backups/AAAAMMDD (consistente mesmo com o radar a escrever,
  porque corre dentro do próprio processo); guarda os últimos N.
- cache: apaga respostas HTTP em cache com mais de N dias (o histórico importante já está na base).
- jobs: um job que rebenta sem apanhar o erro fica registado em source_health (job:<id>) e gera um aviso no
  Telegram — no máximo um por job a cada 6 horas.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radar.core.logging import get_logger

log = get_logger("maintenance")


def write_heartbeat(path: Path, extra: dict | None = None) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "pid": os.getpid(), **(extra or {})}),
                   encoding="utf-8")
    tmp.replace(path)


def heartbeat_age(path: Path, now: datetime | None = None) -> float | None:
    """Minutos desde o último heartbeat (None se não existir/ilegível)."""
    try:
        at = datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError):
        return None
    return ((now or datetime.now(timezone.utc)) - at).total_seconds() / 60


def backup_database(store, backups_dir: Path, keep: int = 3, today: datetime | None = None) -> Path:
    day = (today or datetime.now(timezone.utc)).strftime("%Y%m%d")
    target = backups_dir / day
    if target.exists():
        shutil.rmtree(target)
    backups_dir.mkdir(parents=True, exist_ok=True)
    store.execute(f"EXPORT DATABASE '{target.as_posix()}' (FORMAT PARQUET)")
    olds = sorted([p for p in backups_dir.iterdir() if p.is_dir()], key=lambda p: p.name)
    for p in olds[:-keep] if keep > 0 else []:
        shutil.rmtree(p, ignore_errors=True)
    size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    log.info("backup_done", path=str(target), mb=round(size / 1e6), kept=min(len(olds), keep))
    return target


def prune_cache(cache_dir: Path, max_age_days: int = 180, now: float | None = None) -> int:
    cutoff = (now or time.time()) - max_age_days * 86400
    n = 0
    for f in cache_dir.rglob("*.json.gz"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            continue
    log.info("cache_pruned", files=n, max_age_days=max_age_days)
    return n


class JobErrorNotifier:
    """Listener do APScheduler: regista e avisa erros e execuções perdidas, com limite de avisos."""

    def __init__(self, radar, cooldown_hours: float = 6) -> None:
        self.radar, self.cooldown = radar, timedelta(hours=cooldown_hours)
        self._last: dict[str, datetime] = {}
        self._failed: set[str] = set()

    def __call__(self, event) -> None:
        from apscheduler.events import EVENT_JOB_EXECUTED
        job_id = getattr(event, "job_id", "?")
        if event.code == EVENT_JOB_EXECUTED:  # voltou a correr bem → limpa o estado de falha
            if job_id in self._failed:
                self._failed.discard(job_id)
                try:
                    self.radar.store.record_health(f"job:{job_id}", ok=True)
                except Exception:  # noqa: BLE001
                    pass
            return
        self._failed.add(job_id)
        exc = getattr(event, "exception", None)
        missed = exc is None
        msg = "execução perdida (radar ocupado ou PC suspenso)" if missed else f"{type(exc).__name__}: {str(exc)[:200]}"
        try:
            self.radar.store.record_health(f"job:{job_id}", ok=False, error=msg)
        except Exception:  # noqa: BLE001
            pass
        log.error("job_failed", job=job_id, error=msg)
        now = datetime.now(timezone.utc)
        if missed or now - self._last.get(job_id, datetime.min.replace(tzinfo=timezone.utc)) < self.cooldown:
            return
        self._last[job_id] = now
        try:
            self.radar.send_system(f"⚠️ <b>Radar</b>: o job <code>{job_id}</code> falhou — {msg}")
        except Exception:  # noqa: BLE001
            pass



# ------------------------------------------------------------------------------------------ dashboard sempre ligado
def dashboard_up(port: int = 8501) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/_stcore/health", timeout=3) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def ensure_dashboard(root: Path, log_dir: Path, port: int = 8501, python: str | None = None) -> bool:
    """Arranca o dashboard (Streamlit, sem janela, separado deste processo) se http://localhost:8501 não responder.
    Chamado pelo radar a cada 5 min e pelo vigilante: o atalho / o link do browser funcionam sempre, mesmo depois
    de reiniciar o PC ou o radar. Devolve True se teve de o arrancar."""
    import subprocess
    import sys
    if dashboard_up(port):
        return False
    log_dir.mkdir(parents=True, exist_ok=True)
    cmd = [python or sys.executable, "-m", "streamlit", "run", str(Path(root) / "dashboard" / "app.py"),
           "--server.headless", "true", "--server.port", str(port), "--server.address", "localhost",
           "--browser.gatherUsageStats", "false"]
    out, err = open(log_dir / "dashboard.out.log", "ab"), open(log_dir / "dashboard.err.log", "ab")
    detached, new_group, breakaway = 0x08, 0x200, 0x01000000
    for flags in (detached | new_group | breakaway, detached | new_group):   # sai do "job" da tarefa agendada se der
        try:
            subprocess.Popen(cmd, cwd=str(root), stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
            log.info("dashboard_started", port=port)
            return True
        except OSError:
            continue
    log.error("dashboard_start_failed")
    return False
