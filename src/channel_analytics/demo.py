"""Gerador de dados fake (SQLite e PostgreSQL 16) e relatório comparativo para portfólio."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import sessionmaker

from .api import _get_channel_metrics_dict
from .collector import collect_channel
from .config import AppConfig, load_config
from .database import init_db, make_engine
from .db import add_prediction, now_iso, set_video_classification
from .models import (
    ABTest,
    Channel,
    ChannelDailySnapshot,
    Prediction,
    ReportingJob,
    Video,
    VideoAnalyticsSnapshot,
    VideoClassification,
    VideoDataSnapshot,
    VideoReachDaily,
)


class _FakeReq:
    def __init__(self, payload: dict):
        self._payload = payload

    def execute(self) -> dict:
        return self._payload


class _FakeYouTubeData:
    def __init__(self, channel_payload: dict, playlist_ids: list[str], videos_payload: list[dict]):
        self._channel_payload = channel_payload
        self._playlist_ids = playlist_ids
        self._videos_payload = videos_payload

    def channels(self):
        return self

    def playlistItems(self):
        return self

    def videos(self):
        return self

    def list(self, **kwargs):
        if "mine" in kwargs:
            return _FakeReq({"items": [self._channel_payload]})
        if "playlistId" in kwargs:
            return _FakeReq({"items": [{"contentDetails": {"videoId": vid}} for vid in self._playlist_ids]})
        return _FakeReq({"items": self._videos_payload})


class _FakeYouTubeAnalytics:
    def __init__(self, agg_row: dict, video_rows: list[dict]):
        self._agg_row = agg_row
        self._video_rows = video_rows

    def reports(self):
        return self

    def query(self, **kwargs):
        if kwargs.get("dimensions") == "video":
            headers = [
                {"name": "video"},
                {"name": "views"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "averageViewPercentage"},
                {"name": "subscribersGained"},
                {"name": "subscribersLost"},
                {"name": "likes"},
                {"name": "comments"},
                {"name": "shares"},
            ]
            rows = [[r[h["name"]] for h in headers] for r in self._video_rows]
            return _FakeReq({"columnHeaders": headers, "rows": rows})
        headers = [
            {"name": "views"},
            {"name": "estimatedMinutesWatched"},
            {"name": "averageViewDuration"},
            {"name": "subscribersGained"},
            {"name": "subscribersLost"},
            {"name": "likes"},
            {"name": "comments"},
            {"name": "shares"},
        ]
        return _FakeReq({"columnHeaders": headers, "rows": [[self._agg_row[h["name"]] for h in headers]]})


def seed_demo_data(conn: sqlite3.Connection, cfg: AppConfig, today: date | None = None) -> None:
    """Popula o banco SQLite informado com canais e vídeos fictícios para portfólio/testes."""
    ref = today or date.today()
    for idx, ch in enumerate(cfg.channels):
        v1_date = (ref - timedelta(days=5)).isoformat() + "T12:00:00Z"
        v2_date = (ref - timedelta(days=3)).isoformat() + "T21:00:00Z"
        v3_date = (ref - timedelta(days=1)).isoformat() + "T12:30:00Z"
        vids = [
            {
                "id": f"demo_{idx}_1",
                "snippet": {"title": "Teste A ou B em 35s (DEMO)", "publishedAt": v1_date, "description": "demo", "thumbnails": {}},
                "contentDetails": {"duration": "PT35S"},
                "status": {"privacyStatus": "public"},
                "statistics": {"viewCount": "28400", "likeCount": "690", "commentCount": "14"},
            },
            {
                "id": f"demo_{idx}_2",
                "snippet": {"title": "Historia ficticia parte 1 (DEMO)", "publishedAt": v2_date, "description": "demo", "thumbnails": {}},
                "contentDetails": {"duration": "PT58S"},
                "status": {"privacyStatus": "public"},
                "statistics": {"viewCount": "14200", "likeCount": "410", "commentCount": "5"},
            },
            {
                "id": f"demo_{idx}_3",
                "snippet": {"title": "Video recente em lag (DEMO)", "publishedAt": v3_date, "description": "demo", "thumbnails": {}},
                "contentDetails": {"duration": "PT33S"},
                "status": {"privacyStatus": "public"},
                "statistics": {"viewCount": "9600", "likeCount": "220", "commentCount": "8"},
            },
        ]
        ch_payload = {
            "id": f"UC_DEMO_{idx}",
            "snippet": {"title": ch.name, "customUrl": ch.handle},
            "contentDetails": {"relatedPlaylists": {"uploads": f"UU_DEMO_{idx}"}},
            "statistics": {"viewCount": "52200", "subscriberCount": "310", "videoCount": "3"},
        }
        ana_rows = [
            {
                "video": f"demo_{idx}_1",
                "views": 28100,
                "estimatedMinutesWatched": 9100,
                "averageViewDuration": 33,
                "averageViewPercentage": 94.2,
                "subscribersGained": 52,
                "subscribersLost": 1,
                "likes": 680,
                "comments": 13,
                "shares": 9,
            },
            {
                "video": f"demo_{idx}_2",
                "views": 13900,
                "estimatedMinutesWatched": 6800,
                "averageViewDuration": 49,
                "averageViewPercentage": 84.5,
                "subscribersGained": 44,
                "subscribersLost": 0,
                "likes": 402,
                "comments": 5,
                "shares": 4,
            },
        ]
        agg_row = {
            "views": 42000,
            "estimatedMinutesWatched": 15900,
            "averageViewDuration": 38.0,
            "subscribersGained": 96,
            "subscribersLost": 1,
            "likes": 1082,
            "comments": 18,
            "shares": 13,
        }
        collect_channel(
            conn,
            ch,
            snapshot_date=ref,
            lag_days_threshold=cfg.lag_days_threshold,
            services=(_FakeYouTubeData(ch_payload, [v["id"] for v in vids], vids), _FakeYouTubeAnalytics(agg_row, ana_rows)),
        )
        set_video_classification(conn, ch.alias, f"demo_{idx}_1", "explicacao_curta", "demo")
        set_video_classification(conn, ch.alias, f"demo_{idx}_2", "historia_curta", "demo")
        set_video_classification(conn, ch.alias, f"demo_{idx}_3", "comparacao_desafio", "demo")
        add_prediction(
            conn,
            ch.alias,
            "views_48h",
            15000,
            "Comparacao curta pela manha supera historia em alcance (DEMO)",
            "Repetir comparacao A ou B em 31-36s as 09h (DEMO)",
            video_id=f"demo_{idx}_3",
            created_date=ref.isoformat(),
        )
    conn.commit()


def seed_demo_postgres(
    database_url: str,
    report_out_path: str | Path = "reports/demo_comparative_report.md",
    today: date | None = None,
) -> Path:
    """Popula PostgreSQL 16 (ou SQLite via URL) com 3 canais fictícios + CTR/impressões marcados `demo_fake`."""
    ref = today or date.today()
    ref_str = ref.isoformat()
    win_start = (ref - timedelta(days=30)).isoformat()
    ts = now_iso()

    engine = make_engine(database_url)
    init_db(engine)
    SL = sessionmaker(bind=engine)

    fake_channels: list[dict[str, Any]] = [
        {
            "alias": "canal_demo_a",
            "name": "Lab Curto Demo",
            "handle": "@labcurtodemo",
            "niche": "Curiosidades curtas (DEMO)",
            "status": "active",
            "subs": 420,
            "total_views": 124500,
            "videos": [
                ("da_01", "Erro comum em 32s (DEMO)", 32, 9, "manha_05_10", 5, "explicacao_curta", 48200, 1290, 21, 47800, 31.0, 96.8, 88, 1, "consolidado", 310000, 0.084),
                ("da_02", "Opcao A ou B? (DEMO)", 35, 9, "manha_05_10", 1, "comparacao_desafio", 52100, 940, 34, None, None, None, None, None, "lag_total", None, None),
                ("da_03", "Historia curta em 59s (DEMO)", 59, 18, "tarde_15_19", 3, "historia_curta", 24200, 680, 9, 11400, 49.0, 83.1, 35, 0, "lag_parcial", 98000, 0.071),
            ],
        },
        {
            "alias": "canal_demo_b",
            "name": "Ensaio Longo Demo",
            "handle": "@ensaiolongodemo",
            "niche": "Videoensaios narrativos (DEMO)",
            "status": "active",
            "subs": 185,
            "total_views": 19800,
            "videos": [
                ("db_01", "Como um sistema quebra (DEMO)", 540, 12, "meio_dia_11_14", 6, "videoensaio_longo", 11200, 320, 18, 10950, 215.0, 39.8, 41, 1, "consolidado", 162000, 0.056),
                ("db_02", "Origem do mito (DEMO)", 610, 17, "tarde_15_19", 4, "videoensaio_longo", 8600, 210, 11, 5200, 198.0, 32.5, 19, 0, "lag_parcial", 89000, 0.049),
            ],
        },
        {
            "alias": "canal_demo_c",
            "name": "Narrativa Demo",
            "handle": "@narrativademo",
            "niche": "Narrativas e experimentos (DEMO)",
            "status": "active",
            "subs": 64,
            "total_views": 6400,
            "videos": [
                ("dc_01", "Cenario ficticio em 10 min (DEMO)", 605, 9, "manha_05_10", 5, "narrativa_longa", 4100, 130, 8, 3920, 260.0, 43.0, 14, 0, "consolidado", 52000, 0.068),
                ("dc_02", "Estudo narrativo parte 2 (DEMO)", 630, 18, "tarde_15_19", 1, "narrativa_longa", 2300, 62, 4, None, None, None, None, None, "lag_total", None, None),
            ],
        },
    ]

    with SL() as db:
        for ch in fake_channels:
            db.merge(
                Channel(
                    alias=ch["alias"],
                    youtube_channel_id=f"UC_FAKE_{ch['alias']}",
                    name=ch["name"],
                    handle=ch["handle"],
                    niche=ch["niche"],
                    status=ch["status"],
                    timezone="America/Sao_Paulo",
                    updated_at=ts,
                )
            )
            db.flush()
            db.merge(
                ChannelDailySnapshot(
                    snapshot_date=ref_str,
                    channel_alias=ch["alias"],
                    source="data_api",
                    views=ch["total_views"],
                    subscribers=ch["subs"],
                    video_count=len(ch["videos"]),
                    collected_at=ts,
                )
            )
            ana_views_sum = sum(v[10] for v in ch["videos"] if v[10] is not None)
            ana_subs_sum = sum(v[13] for v in ch["videos"] if v[13] is not None)
            ana_dur_vals = [v[11] for v in ch["videos"] if v[11] is not None]
            db.merge(
                ChannelDailySnapshot(
                    snapshot_date=ref_str,
                    channel_alias=ch["alias"],
                    source="analytics_api",
                    window_start=win_start,
                    window_end=ref_str,
                    views=ana_views_sum,
                    estimated_minutes_watched=round(ana_views_sum * (sum(ana_dur_vals) / len(ana_dur_vals)) / 60.0, 1),
                    avg_view_duration_sec=round(sum(ana_dur_vals) / len(ana_dur_vals), 1),
                    subscribers_gained=ana_subs_sum,
                    subscribers_lost=1,
                    likes=sum(v[8] for v in ch["videos"]),
                    comments=sum(v[9] for v in ch["videos"]),
                    shares=12,
                    collected_at=ts,
                )
            )
            db.merge(
                ReportingJob(
                    channel_alias=ch["alias"],
                    report_type_id="channel_reach_basic_a1",
                    job_id=f"demo-job-{ch['alias']}",
                    status="active",
                    created_at=ts,
                    last_report_at=ts,
                    updated_at=ts,
                )
            )
            for (
                vid, title, dur, hour, slot, age_days, fmt,
                d_views, d_likes, d_com, a_views, a_dur, a_pct, a_subs, a_lost,
                lag, imp, ctr,
            ) in ch["videos"]:
                pub_dt = (ref - timedelta(days=age_days)).isoformat()
                db.merge(
                    Video(
                        video_id=vid,
                        channel_alias=ch["alias"],
                        title=title,
                        description_len=120,
                        thumbnail_url="",
                        published_at_utc=f"{pub_dt}T{(hour + 3) % 24:02d}:00:00Z",
                        published_date_local=pub_dt,
                        published_hour_local=hour,
                        published_slot=slot,
                        duration_sec=dur,
                        is_short=1 if dur <= 65 else 0,
                        privacy_status="public",
                        updated_at=ts,
                    )
                )
                db.flush()
                db.merge(
                    VideoDataSnapshot(
                        snapshot_date=ref_str,
                        video_id=vid,
                        channel_alias=ch["alias"],
                        views=d_views,
                        likes=d_likes,
                        comments=d_com,
                        privacy_status="public",
                        collected_at=ts,
                    )
                )
                db.merge(
                    VideoClassification(
                        video_id=vid,
                        channel_alias=ch["alias"],
                        format_label=fmt,
                        packaging_tag="demo_fake",
                        note="Classificacao ficticia de portfolio",
                        updated_at=ts,
                    )
                )
                if a_views is not None:
                    db.merge(
                        VideoAnalyticsSnapshot(
                            snapshot_date=ref_str,
                            video_id=vid,
                            channel_alias=ch["alias"],
                            window_start=win_start,
                            window_end=ref_str,
                            views=a_views,
                            estimated_minutes_watched=round(a_views * a_dur / 60.0, 1),
                            avg_view_duration_sec=a_dur,
                            avg_view_percentage=a_pct,
                            subscribers_gained=a_subs,
                            subscribers_lost=a_lost,
                            likes=d_likes,
                            comments=d_com,
                            shares=5,
                            impressions=imp,
                            ctr=ctr,
                            lag_status=lag,
                            collected_at=ts,
                        )
                    )
                if imp is not None and ctr is not None:
                    db.merge(
                        VideoReachDaily(
                            report_date=(ref - timedelta(days=2)).isoformat(),
                            channel_alias=ch["alias"],
                            video_id=vid,
                            impressions=imp,
                            ctr=ctr,
                            source_report_id="demo_fake",
                            collected_at=ts,
                        )
                    )
        db.commit()

        # Gera relatório comparativo demo em Markdown
        lines = [
            f"# Relatório comparativo DEMO — Channel Analytics ({ref_str})",
            "",
            "> **AVISO:** Todos os números, canais, impressões e CTR abaixo são **dados fictícios (`demo_fake`)** gerados exclusivamente para demonstração de portfólio.",
            "",
            "| Canal | Views (Data API) | Inscritos atuais | Views (Ana.) | Insc./1k (Ana.) | Impressões (`demo_fake`) | CTR médio (`demo_fake`) | Vídeos em lag |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for ch in fake_channels:
            m = _get_channel_metrics_dict(db, ch["alias"], lag_days_threshold=3, min_sample_views=3000)
            imps = [v["impressions"] for v in m["videos"] if v["impressions"] is not None]
            ctrs = [v["ctr"] for v in m["videos"] if v["ctr"] is not None]
            lag_cnt = sum(1 for v in m["videos"] if v["lag_status"] in ("lag_total", "lag_parcial"))
            ana_v = m["analytics_channel"]["views"]
            ana_s = m["analytics_channel"]["subscribers_gained"]
            subs_1k = f"{ana_s / ana_v * 1000.0:.2f}" if ana_v > 0 else "—"
            ctr_str = f"{(sum(ctrs) / len(ctrs) * 100):.2f}%" if ctrs else "pendente"
            lines.append(
                f"| **{ch['name']}** (`{ch['handle']}`) | {ch['total_views']:,} | {ch['subs']} | {ana_v:,} | {subs_1k} | {sum(imps):,} | {ctr_str} | {lag_cnt}/{len(m['videos'])} |"
            )

        lines += [
            "",
            "## Decisão resumida (dados fictícios)",
            "- **Lab Curto Demo:** repetir `explicacao_curta` (`32s`, `09h`, retenção `96,8%`, CTR `demo_fake` `8,40%`); aguardar fechamento do lag de `da_02`.",
            "- **Ensaio Longo Demo:** manter `videoensaio_longo` (`~9 min`, `3,72` insc./1k); testar gancho inicial em `db_02` (`32,5%` vs `39,8%`).",
            "- **Narrativa Demo:** repetir premissa `narrativa_longa` (`43,0%` retenção, CTR `demo_fake` `6,80%`); coletar mais volume antes de cortar formato.",
        ]

        out = Path(report_out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    engine.dispose()
    return out
