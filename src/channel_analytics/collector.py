"""Coletor somente leitura: YouTube Data API v3 (tempo real) + Analytics API v2 (consolidado)."""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import ChannelConfig
from .db import (
    upsert_channel,
    upsert_channel_daily_snapshot,
    upsert_video,
    upsert_video_analytics_snapshot,
    upsert_video_data_snapshot,
)

ISO_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")

# Escopos estritamente SOMENTE LEITURA para novos OAuth feitos pelo Channel Analytics
READONLY_SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


def auth_channel_readonly(channel: ChannelConfig, port: int = 8089) -> Path:
    """Executa OAuth 2.0 somente leitura para um canal cadastrado e salva o token localmente."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not channel.credentials_file or not channel.credentials_file.exists():
        raise FileNotFoundError(
            f"Arquivo de credenciais não encontrado para '{channel.alias}': {channel.credentials_file}"
        )

    channel.token_file.parent.mkdir(parents=True, exist_ok=True)
    flow = InstalledAppFlow.from_client_secrets_file(
        str(channel.credentials_file),
        READONLY_SCOPES,
        redirect_uri=f"http://localhost:{port}/",
    )
    creds = flow.run_local_server(
        port=port,
        prompt="consent",
        access_type="offline",
        open_browser=False,
    )
    tmp = channel.token_file.with_name(channel.token_file.name + ".tmp")
    tmp.write_text(creds.to_json(), encoding="utf-8")
    os.replace(tmp, channel.token_file)
    return channel.token_file


def _get_tz(tz_name: str):
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name in ("America/Sao_Paulo", "Brazil/East"):
            return timezone(timedelta(hours=-3), name="BRT")
        return timezone.utc


def parse_iso_duration(duration: str) -> int:
    match = ISO_DURATION_RE.match(duration or "")
    if not match:
        return 0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def classify_publish_slot(hour_local: int) -> str:
    if 5 <= hour_local < 11:
        return "manha_05_10"
    if 11 <= hour_local < 15:
        return "meio_dia_11_14"
    if 15 <= hour_local < 20:
        return "tarde_15_19"
    return "noite_20_04"


def detect_lag_status(
    data_views: int,
    analytics_views: int,
    published_at_utc: str,
    as_of_date: date,
    lag_days_threshold: int = 3,
) -> str:
    """Classifica o atraso da Analytics API comparando com a Data API e a idade do vídeo."""
    pub_date = datetime.fromisoformat(published_at_utc.replace("Z", "+00:00")).date()
    age_days = (as_of_date - pub_date).days

    if data_views <= 0:
        return "sem_views"
    if analytics_views <= 0:
        return "lag_total" if age_days <= lag_days_threshold else "analytics_sem_linha"
    ratio = analytics_views / data_views
    if ratio < 0.85:
        return "lag_parcial"
    return "consolidado"


def build_readonly_services(channel: ChannelConfig):
    """Carrega token OAuth existente (somente leitura; não abre login nem altera credenciais)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    if not channel.token_file.exists():
        raise FileNotFoundError(
            f"Token OAuth não encontrado para '{channel.alias}': {channel.token_file}"
        )

    creds = Credentials.from_authorized_user_file(str(channel.token_file))
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        tmp = channel.token_file.with_name(channel.token_file.name + ".tmp")
        tmp.write_text(creds.to_json(), encoding="utf-8")
        os.replace(tmp, channel.token_file)

    yt_data = build("youtube", "v3", credentials=creds)
    yt_analytics = build("youtubeAnalytics", "v2", credentials=creds)
    return yt_data, yt_analytics


def _pick_thumbnail_url(snippet: dict[str, Any]) -> str:
    thumbs = snippet.get("thumbnails") or {}
    for key in ("maxres", "high", "medium", "default"):
        url = (thumbs.get(key) or {}).get("url")
        if url:
            return url
    return ""


def collect_channel(
    conn: sqlite3.Connection,
    channel: ChannelConfig,
    days_back: int = 30,
    lag_days_threshold: int = 3,
    snapshot_date: date | None = None,
    services: tuple[Any, Any] | None = None,
) -> dict[str, Any]:
    """Coleta snapshots diários do canal e de todos os seus vídeos (Data API + Analytics API)."""
    today = snapshot_date or date.today()
    snap_date = today.isoformat()
    window_end = today.isoformat()
    window_start = (today - timedelta(days=days_back)).isoformat()
    local_tz = _get_tz(channel.timezone)

    yt_data, yt_analytics = services or build_readonly_services(channel)

    ch_res = yt_data.channels().list(
        part="snippet,contentDetails,statistics",
        mine=True,
    ).execute()
    items = ch_res.get("items", [])
    if not items:
        raise RuntimeError(f"Nenhum canal retornado pela API para '{channel.alias}'.")

    ch_item = items[0]
    ch_stats = ch_item.get("statistics", {})
    ch_id = ch_item["id"]
    uploads_id = ch_item["contentDetails"]["relatedPlaylists"]["uploads"]

    upsert_channel(
        conn,
        alias=channel.alias,
        name=channel.name,
        handle=channel.handle or ch_item["snippet"].get("customUrl", ""),
        niche=channel.niche,
        tz_name=channel.timezone,
        youtube_channel_id=ch_id,
    )

    upsert_channel_daily_snapshot(
        conn,
        {
            "snapshot_date": snap_date,
            "channel_alias": channel.alias,
            "source": "data_api",
            "window_start": None,
            "window_end": None,
            "views": int(ch_stats.get("viewCount", 0)),
            "subscribers": int(ch_stats.get("subscriberCount", 0)),
            "video_count": int(ch_stats.get("videoCount", 0)),
        },
    )

    # 1. Lista todos os vídeos do canal
    video_ids: list[str] = []
    page_token: str | None = None
    while True:
        pl = yt_data.playlistItems().list(
            part="contentDetails",
            playlistId=uploads_id,
            maxResults=50,
            pageToken=page_token,
        ).execute()
        for it in pl.get("items", []):
            video_ids.append(it["contentDetails"]["videoId"])
        page_token = pl.get("nextPageToken")
        if not page_token:
            break

    videos_by_id: dict[str, dict[str, Any]] = {}
    for i in range(0, len(video_ids), 50):
        vr = yt_data.videos().list(
            part="snippet,contentDetails,statistics,status",
            id=",".join(video_ids[i : i + 50]),
        ).execute()
        for v in vr.get("items", []):
            vid = v["id"]
            snippet = v["snippet"]
            pub_utc = snippet["publishedAt"]
            pub_local = datetime.fromisoformat(pub_utc.replace("Z", "+00:00")).astimezone(local_tz)
            duration_sec = parse_iso_duration(v["contentDetails"]["duration"])
            privacy = v.get("status", {}).get("privacyStatus", "public")
            stats = v.get("statistics", {})
            data_views = int(stats.get("viewCount", 0))
            data_likes = int(stats.get("likeCount", 0))
            data_comments = int(stats.get("commentCount", 0))

            meta = {
                "video_id": vid,
                "channel_alias": channel.alias,
                "title": snippet["title"],
                "description_len": len(snippet.get("description") or ""),
                "thumbnail_url": _pick_thumbnail_url(snippet),
                "published_at_utc": pub_utc,
                "published_date_local": pub_local.date().isoformat(),
                "published_hour_local": pub_local.hour,
                "published_slot": classify_publish_slot(pub_local.hour),
                "duration_sec": duration_sec,
                "is_short": 0 < duration_sec <= 65,
                "privacy_status": privacy,
                "data_views": data_views,
            }
            upsert_video(conn, meta)
            upsert_video_data_snapshot(
                conn,
                {
                    "snapshot_date": snap_date,
                    "video_id": vid,
                    "channel_alias": channel.alias,
                    "views": data_views,
                    "likes": data_likes,
                    "comments": data_comments,
                    "privacy_status": privacy,
                },
            )
            videos_by_id[vid] = meta

    # 2. Analytics agregado do canal (janela consolidada)
    ch_metrics = (
        "views,estimatedMinutesWatched,averageViewDuration,"
        "subscribersGained,subscribersLost,likes,comments,shares"
    )
    ch_ana = yt_analytics.reports().query(
        ids="channel==MINE",
        startDate=window_start,
        endDate=window_end,
        metrics=ch_metrics,
    ).execute()
    ch_headers = [c["name"] for c in ch_ana.get("columnHeaders", [])]
    ch_rows = ch_ana.get("rows", [])
    if ch_rows:
        adata = dict(zip(ch_headers, ch_rows[0]))
        upsert_channel_daily_snapshot(
            conn,
            {
                "snapshot_date": snap_date,
                "channel_alias": channel.alias,
                "source": "analytics_api",
                "window_start": window_start,
                "window_end": window_end,
                "views": int(adata.get("views", 0)),
                "estimated_minutes_watched": float(adata.get("estimatedMinutesWatched", 0)),
                "avg_view_duration_sec": float(adata.get("averageViewDuration", 0)),
                "subscribers_gained": int(adata.get("subscribersGained", 0)),
                "subscribers_lost": int(adata.get("subscribersLost", 0)),
                "likes": int(adata.get("likes", 0)),
                "comments": int(adata.get("comments", 0)),
                "shares": int(adata.get("shares", 0)),
            },
        )

    # 3. Analytics por vídeo (CTR/impressões não são expostos pela Analytics API v2 padrão -> NULL explícito)
    v_metrics = (
        "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
        "subscribersGained,subscribersLost,likes,comments,shares"
    )
    v_ana = yt_analytics.reports().query(
        ids="channel==MINE",
        startDate=window_start,
        endDate=window_end,
        dimensions="video",
        metrics=v_metrics,
        sort="-views",
        maxResults=200,
    ).execute()
    v_headers = [c["name"] for c in v_ana.get("columnHeaders", [])]
    ana_by_id: dict[str, dict[str, Any]] = {}
    for row in v_ana.get("rows", []):
        rec = dict(zip(v_headers, row))
        ana_by_id[rec["video"]] = rec

    lag_counts = {"consolidado": 0, "lag_parcial": 0, "lag_total": 0, "analytics_sem_linha": 0, "sem_views": 0}
    for vid, meta in videos_by_id.items():
        rec = ana_by_id.get(vid)
        ana_views = int(rec.get("views", 0)) if rec else 0
        lag_status = detect_lag_status(
            data_views=meta["data_views"],
            analytics_views=ana_views,
            published_at_utc=meta["published_at_utc"],
            as_of_date=today,
            lag_days_threshold=lag_days_threshold,
        )
        lag_counts[lag_status] = lag_counts.get(lag_status, 0) + 1
        if rec:
            upsert_video_analytics_snapshot(
                conn,
                {
                    "snapshot_date": snap_date,
                    "video_id": vid,
                    "channel_alias": channel.alias,
                    "window_start": window_start,
                    "window_end": window_end,
                    "views": ana_views,
                    "estimated_minutes_watched": float(rec.get("estimatedMinutesWatched", 0)),
                    "avg_view_duration_sec": float(rec.get("averageViewDuration", 0)),
                    "avg_view_percentage": float(rec.get("averageViewPercentage", 0)),
                    "subscribers_gained": int(rec.get("subscribersGained", 0)),
                    "subscribers_lost": int(rec.get("subscribersLost", 0)),
                    "likes": int(rec.get("likes", 0)),
                    "comments": int(rec.get("comments", 0)),
                    "shares": int(rec.get("shares", 0)),
                    "impressions": None,  # Indisponível via YouTube Analytics API v2 padrão
                    "ctr": None,          # Nunca estimar/inventar
                    "lag_status": lag_status,
                },
            )

    conn.commit()
    return {
        "channel_alias": channel.alias,
        "snapshot_date": snap_date,
        "window_start": window_start,
        "window_end": window_end,
        "videos_total": len(videos_by_id),
        "analytics_rows": len(ana_by_id),
        "lag_counts": lag_counts,
    }
