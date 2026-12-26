"""Carregamento e validação do cadastro local de canais."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LOCAL_CONFIG = PROJECT_ROOT / "config" / "channels.local.json"
DEFAULT_EXAMPLE_CONFIG = PROJECT_ROOT / "config" / "channels.example.json"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "analytics.db"
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "reports"


@dataclass(frozen=True)
class ChannelConfig:
    alias: str
    name: str
    handle: str
    niche: str
    token_file: Path
    credentials_file: Path | None = None
    timezone: str = "America/Sao_Paulo"
    status: str = "active"
    default_formats: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class AppConfig:
    timezone: str
    lag_days_threshold: int
    min_sample_views: int
    channels: tuple[ChannelConfig, ...]

    def get_channel(self, alias: str) -> ChannelConfig:
        for ch in self.channels:
            if ch.alias == alias:
                return ch
        available = ", ".join(c.alias for c in self.channels)
        raise KeyError(f"Canal '{alias}' não encontrado. Disponíveis: {available}")


def _resolve_path(raw: str | None, base_dir: Path) -> Path | None:
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_config(config_path: str | Path | None = None) -> AppConfig:
    if config_path is not None:
        path = Path(config_path)
    elif DEFAULT_LOCAL_CONFIG.exists():
        path = DEFAULT_LOCAL_CONFIG
    else:
        path = DEFAULT_EXAMPLE_CONFIG

    if not path.exists():
        raise FileNotFoundError(f"Arquivo de configuração não encontrado: {path}")

    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    base_dir = path.parent.parent
    global_tz = raw.get("timezone", "America/Sao_Paulo")
    lag_days = int(raw.get("lag_days_threshold", 3))
    min_sample = int(raw.get("min_sample_views", 3000))

    channels: list[ChannelConfig] = []
    for item in raw.get("channels", []):
        token_path = _resolve_path(item.get("token_file"), base_dir)
        if token_path is None:
            raise ValueError(f"Canal '{item.get('alias')}' sem token_file.")
        channels.append(
            ChannelConfig(
                alias=item["alias"],
                name=item.get("name", item["alias"]),
                handle=item.get("handle", ""),
                niche=item.get("niche", ""),
                token_file=token_path,
                credentials_file=_resolve_path(item.get("credentials_file"), base_dir),
                timezone=item.get("timezone", global_tz),
                status=item.get("status", "active"),
                default_formats=tuple(item.get("default_formats", [])),
            )
        )

    return AppConfig(
        timezone=global_tz,
        lag_days_threshold=lag_days,
        min_sample_views=min_sample,
        channels=tuple(channels),
    )
