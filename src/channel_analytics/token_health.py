"""Checagem de saúde/expiração de tokens OAuth em modo Testing (sem ler nem expor segredos)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import ChannelConfig

TESTING_TOKEN_TTL_DAYS = 7
DEFAULT_WARN_BEFORE_DAYS = 2


def check_channel_token(
    channel: ChannelConfig,
    as_of_date: date | None = None,
    ttl_days: int = TESTING_TOKEN_TTL_DAYS,
    warn_before_days: int = DEFAULT_WARN_BEFORE_DAYS,
) -> dict[str, Any]:
    """Avalia risco de expiração do token OAuth usando apenas mtime do arquivo (nunca lê o conteúdo)."""
    today = as_of_date or date.today()
    reauth_cmd = f"python -m channel_analytics.cli auth-channel --channel {channel.alias} --port 8089"
    token_path: Path = channel.token_file

    if not token_path.exists():
        return {
            "channel_alias": channel.alias,
            "name": channel.name,
            "status": "missing",
            "alert": True,
            "token_updated_at": None,
            "estimated_expires_at": None,
            "days_remaining": 0,
            "reauth_command": reauth_cmd,
            "message": f"Token ausente para `{channel.alias}`.",
        }

    mtime_dt = datetime.fromtimestamp(token_path.stat().st_mtime, tz=timezone.utc)
    updated_date = mtime_dt.date()
    expires_date = updated_date + timedelta(days=int(ttl_days))
    days_remaining = (expires_date - today).days

    if days_remaining <= 0:
        status = "expired"
        alert = True
        message = f"Token de `{channel.alias}` possivelmente expirado (idade >= {ttl_days}d em modo Testing)."
    elif days_remaining <= warn_before_days:
        status = "expiring_soon"
        alert = True
        message = f"Token de `{channel.alias}` expira em ~{days_remaining} dia(s) (modo Testing)."
    else:
        status = "ok"
        alert = False
        message = f"Token de `{channel.alias}` saudável (~{days_remaining} dia(s) até expiração estimada)."

    return {
        "channel_alias": channel.alias,
        "name": channel.name,
        "status": status,
        "alert": alert,
        "token_updated_at": updated_date.isoformat(),
        "estimated_expires_at": expires_date.isoformat(),
        "days_remaining": days_remaining,
        "reauth_command": reauth_cmd,
        "message": message,
    }


def check_all_tokens(
    channels: list[ChannelConfig] | tuple[ChannelConfig, ...],
    as_of_date: date | None = None,
    ttl_days: int = TESTING_TOKEN_TTL_DAYS,
    warn_before_days: int = DEFAULT_WARN_BEFORE_DAYS,
) -> list[dict[str, Any]]:
    return [
        check_channel_token(ch, as_of_date=as_of_date, ttl_days=ttl_days, warn_before_days=warn_before_days)
        for ch in channels
    ]
