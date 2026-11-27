"""Logs estruturados (structlog) com remoção automática de segredos."""

from __future__ import annotations

import logging
import sys

import structlog

_SECRETS: list[str] = []


def _redact_processor(_, __, event_dict):
    if not _SECRETS:
        return event_dict
    for k, v in list(event_dict.items()):
        if isinstance(v, str):
            for s in _SECRETS:
                if s in v:
                    v = v.replace(s, "***")
            event_dict[k] = v
    return event_dict


def redact(text: str) -> str:
    for s in _SECRETS:
        text = text.replace(s, "***")
    return text


def setup_logging(secrets: list[str], log_file=None, level: int = logging.INFO) -> None:
    import warnings
    warnings.filterwarnings("ignore", message="Arrow output on a DB-API result")
    _SECRETS[:] = sorted(set(secrets), key=len, reverse=True)
    # sob pythonw.exe (tarefa agendada, sem consola) sys.stdout é None: só ficheiro
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)] if sys.stdout else []
    if log_file:
        from logging.handlers import RotatingFileHandler
        # 10 MB × 5 ficheiros; noutro processo com o ficheiro aberto (Windows) a rotação falha e tenta-se depois
        handlers.append(RotatingFileHandler(log_file, maxBytes=10_000_000, backupCount=5, encoding="utf-8", delay=True))
    logging.basicConfig(level=level, format="%(message)s", handlers=handlers, force=True)
    # httpx regista URLs completos ao nível INFO; as chaves vão em cabeçalhos, mas silenciamos na mesma
    logging.getLogger("httpx").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_processor,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "radar"):
    return structlog.get_logger(name)
