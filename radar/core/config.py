"""Configuração: config.yaml (parâmetros) + .env (segredos).

Os segredos nunca são incluídos em repr/logs: `Secrets.__repr__` mostra só se estão preenchidos.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Secrets:
    quiver_api_key: str = ""
    massive_api_key: str = ""
    alpaca_api_key: str = ""
    alpaca_secret: str = ""
    etoro_api_key: str = ""        # eToro Public API Key
    etoro_user_key: str = ""       # eToro User Key criada para o ambiente DEMO (nunca Real)
    wikimedia_contact: str = ""    # contacto no User-Agent dos pedidos à Wikimedia (política deles); não é segredo
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    finnhub_api_key: str = ""
    sec_user_agent: str = ""
    youtube_api_key: str = ""
    x_bearer_token: str = ""       # X API (paga) — só com aprovação e teto de gastos
    apify_token: str = ""          # Apify (TikTok, pago) — teto em sources.social.tiktok.monthly_cap_usd
    bsky_handle: str = ""          # Bluesky: conta + app password (a pesquisa passou a exigir login)
    bsky_app_password: str = ""
    ig_access_token: str = ""      # Instagram Graph API (conta Business/Creator)
    ig_user_id: str = ""

    def __repr__(self) -> str:  # nunca mostrar valores
        state = {f.name: bool(getattr(self, f.name)) for f in fields(self)}
        return f"Secrets({state})"

    def all_values(self) -> list[str]:
        return [v for v in (getattr(self, f.name) for f in fields(self)) if v and len(v) >= 8]


@dataclass(frozen=True)
class Settings:
    raw: dict[str, Any]
    secrets: Secrets = field(repr=True)
    data_dir: Path = ROOT / "data"

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def db_path(self) -> Path:
        return self.data_dir / "radar.duckdb"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


def load_settings(config_path: Path | None = None, env_path: Path | None = None) -> Settings:
    load_dotenv(env_path or ROOT / ".env", override=False)
    raw = yaml.safe_load((config_path or ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    secrets = Secrets(**{f.name: os.getenv(f.name.upper(), "").strip() for f in fields(Secrets)})
    data_dir = Path(os.getenv("RADAR_DATA_DIR") or raw.get("general", {}).get("data_dir") or ROOT / "data")
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    for d in (data_dir, data_dir / "cache", data_dir / "logs"):
        d.mkdir(parents=True, exist_ok=True)
    return Settings(raw=raw, secrets=secrets, data_dir=data_dir)


@lru_cache(maxsize=1)
def settings() -> Settings:
    return load_settings()
