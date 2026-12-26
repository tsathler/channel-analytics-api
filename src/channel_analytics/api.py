"""API FastAPI do Channel Analytics (PostgreSQL/SQLite via SQLAlchemy, login/RBAC, MCP somente leitura)."""

from __future__ import annotations

import hmac
import json
import os
import sqlite3
import time
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import hash_password, issue_session_token, verify_session_token
from .collector import detect_lag_status
from .config import AppConfig, ChannelConfig, load_config
from .dashboard import build_dashboard_payload, render_dashboard_html
from .database import db_dependency, get_database_url, init_db, make_engine, session_factory
from .db import now_iso
from .mcp_server import ALLOWED_TOOLS, TOOL_DEFINITIONS
from .models import (
    ABTest,
    AuditLog,
    Channel,
    ChannelDailySnapshot,
    Policy,
    Prediction,
    ReportingJob,
    User,
    Video,
    VideoAnalyticsSnapshot,
    VideoClassification,
    VideoDataSnapshot,
    VideoReachDaily,
)
from .reporter import _summarize_by_key, classify_root_cause
from .schemas import (
    ABTestCloseIn,
    ABTestIn,
    ChannelIn,
    ChannelOut,
    ChannelUpdate,
    ClassificationIn,
    LoginRequest,
    MCPCallRequest,
    PolicyUpdateIn,
    PredictionEvaluateIn,
    PredictionIn,
    TokenResponse,
    UserOut,
    VideoIn,
)
from .security import mask_sensitive, sanitize_untrusted_text, scan_payload_for_injection


def _get_channel_metrics_dict(
    db: Session,
    alias: str,
    lag_days_threshold: int,
    min_sample_views: int,
    include_private: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    data_ch = db.execute(
        select(ChannelDailySnapshot)
        .where(ChannelDailySnapshot.channel_alias == alias, ChannelDailySnapshot.source == "data_api")
        .order_by(desc(ChannelDailySnapshot.snapshot_date))
        .limit(1)
    ).scalar_one_or_none()

    ana_ch = db.execute(
        select(ChannelDailySnapshot)
        .where(ChannelDailySnapshot.channel_alias == alias, ChannelDailySnapshot.source == "analytics_api")
        .order_by(desc(ChannelDailySnapshot.snapshot_date))
        .limit(1)
    ).scalar_one_or_none()

    if not data_ch:
        return {
            "channel_alias": alias,
            "has_snapshots": False,
            "data_channel": None,
            "analytics_channel": None,
            "ctr_status": "indisponivel_via_api_v2_padrao",
            "videos": [],
        }

    as_of = date.fromisoformat(data_ch.snapshot_date)
    q = select(Video).where(Video.channel_alias == alias)
    if not include_private:
        q = q.where(Video.privacy_status == "public")
    videos_orm = db.execute(q).scalars().all()

    data_snaps = {
        s.video_id: s
        for s in db.execute(
            select(VideoDataSnapshot).where(
                VideoDataSnapshot.channel_alias == alias,
                VideoDataSnapshot.snapshot_date == data_ch.snapshot_date,
            )
        ).scalars().all()
    }
    ana_snaps = {}
    if ana_ch:
        ana_snaps = {
            s.video_id: s
            for s in db.execute(
                select(VideoAnalyticsSnapshot).where(
                    VideoAnalyticsSnapshot.channel_alias == alias,
                    VideoAnalyticsSnapshot.snapshot_date == ana_ch.snapshot_date,
                )
            ).scalars().all()
        }
    cls_map = {
        c.video_id: c
        for c in db.execute(
            select(VideoClassification).where(VideoClassification.channel_alias == alias)
        ).scalars().all()
    }
    reach_rows = db.execute(
        select(VideoReachDaily)
        .where(VideoReachDaily.channel_alias == alias)
        .order_by(desc(VideoReachDaily.report_date))
    ).scalars().all()
    reach_map: dict[str, VideoReachDaily] = {}
    for rr in reach_rows:
        if rr.video_id not in reach_map:
            reach_map[rr.video_id] = rr
    rjob = db.get(ReportingJob, (alias, "channel_reach_basic_a1"))
    if reach_map:
        ctr_status = "reporting_api_ativo"
    elif rjob and rjob.status == "pending_48h":
        ctr_status = "pendente_48h_reporting_api"
    else:
        ctr_status = "indisponivel_via_api_v2_padrao"

    videos_out: list[dict[str, Any]] = []
    for v in videos_orm:
        ds = data_snaps.get(v.video_id)
        if not ds:
            continue
        ans = ana_snaps.get(v.video_id)
        cls = cls_map.get(v.video_id)
        data_views = int(ds.views)
        ana_views = int(ans.views) if ans else 0
        lag_status = (
            ans.lag_status
            if ans
            else detect_lag_status(data_views, 0, v.published_at_utc, as_of, lag_days_threshold)
        )
        root_cause = classify_root_cause(data_views, ana_views, lag_status, min_sample_views)
        subs_gained = int(ans.subscribers_gained) if ans else None
        subs_per_1k = (
            round(subs_gained / ana_views * 1000.0, 2)
            if (
                ans
                and ana_views > 0
                and subs_gained is not None
                and not (lag_status in ("lag_total", "lag_parcial") and subs_gained == 0)
            )
            else None
        )
        reach = reach_map.get(v.video_id)
        videos_out.append(
            {
                "video_id": v.video_id,
                "title": v.title,
                "published_date_local": v.published_date_local,
                "published_hour_local": v.published_hour_local,
                "published_slot": v.published_slot,
                "duration_sec": v.duration_sec,
                "is_short": bool(v.is_short),
                "privacy_status": v.privacy_status,
                "format_label": cls.format_label if cls else "nao_classificado",
                "packaging_tag": cls.packaging_tag if cls else "",
                "data_views": data_views,
                "data_likes": int(ds.likes),
                "data_comments": int(ds.comments),
                "ana_views": ana_views if ans else None,
                "avg_view_duration_sec": float(ans.avg_view_duration_sec) if ans else None,
                "avg_view_percentage": float(ans.avg_view_percentage) if ans else None,
                "subscribers_gained": subs_gained,
                "subscribers_lost": int(ans.subscribers_lost) if ans else None,
                "subs_per_1k": subs_per_1k,
                "shares": int(ans.shares) if ans else None,
                "ctr": float(reach.ctr) if reach else (ans.ctr if ans else None),
                "impressions": int(reach.impressions) if reach else (ans.impressions if ans else None),
                "lag_status": lag_status,
                "root_cause": root_cause,
            }
        )

    videos_out.sort(key=lambda x: x["data_views"], reverse=True)
    return {
        "channel_alias": alias,
        "has_snapshots": True,
        "data_channel": {
            "snapshot_date": data_ch.snapshot_date,
            "views": data_ch.views,
            "subscribers": data_ch.subscribers,
            "video_count": data_ch.video_count,
        },
        "analytics_channel": (
            {
                "snapshot_date": ana_ch.snapshot_date,
                "window_start": ana_ch.window_start,
                "window_end": ana_ch.window_end,
                "views": ana_ch.views,
                "estimated_minutes_watched": ana_ch.estimated_minutes_watched,
                "avg_view_duration_sec": ana_ch.avg_view_duration_sec,
                "subscribers_gained": ana_ch.subscribers_gained,
                "subscribers_lost": ana_ch.subscribers_lost,
                "likes": ana_ch.likes,
                "comments": ana_ch.comments,
                "shares": ana_ch.shares,
            }
            if ana_ch
            else None
        ),
        "ctr_status": ctr_status,
        "videos": videos_out[: max(1, min(limit, 50))],
    }


def _record_audit(
    db: Session,
    actor: str,
    action: str,
    params: dict[str, Any],
    row_count: int = 0,
    duration_ms: float = 0.0,
    blocked: bool = False,
    reason: str = "",
) -> None:
    db.add(
        AuditLog(
            timestamp=now_iso(),
            actor=actor,
            action=action,
            params_sanitized=json.dumps(mask_sensitive(params), ensure_ascii=False),
            row_count=row_count,
            duration_ms=duration_ms,
            blocked=1 if blocked else 0,
            reason=reason,
        )
    )
    db.commit()


def create_app(
    database_url: str | None = None,
    config_path: str | None = None,
    signing_secret: bytes | None = None,
    auto_init_db: bool = True,
) -> FastAPI:
    cfg: AppConfig = load_config(config_path)
    resolved_url = get_database_url(database_url)
    engine = make_engine(resolved_url)
    if auto_init_db:
        init_db(engine)
    SessionLocal = session_factory(engine)
    get_db = db_dependency(SessionLocal)

    app = FastAPI(
        title="Channel Analytics API",
        version="2.0.0",
        description="API interna multi-canal e somente leitura (YouTube Data API + Analytics API) com login/RBAC, CRUD e MCP somente leitura.",
    )
    app.state.engine = engine
    app.state.session_factory = SessionLocal
    app.state.config = cfg

    _dummy_salt = "00" * 16
    _login_failures: dict[str, list[float]] = defaultdict(list)
    _LOGIN_MAX_FAILS = 10
    _LOGIN_WINDOW_SEC = 60.0

    def _current_user(
        authorization: str | None = Header(default=None),
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token bearer obrigatório.")
        token = authorization.split(" ", 1)[1].strip()
        payload = verify_session_token(token, secret_key=signing_secret)
        if not payload:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido ou expirado.")
        user = db.get(User, str(payload.get("sub", "")).strip().lower())
        if not user or not user.active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Usuário inativo ou removido.")
        return {"sub": user.username, "role": user.role, "exp": payload.get("exp")}

    def _require_admin(user: dict[str, Any] = Depends(_current_user)) -> dict[str, Any]:
        if user.get("role") != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permissão admin obrigatória.")
        return user

    frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    assets_dir = frontend_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard_page():
        index_file = frontend_dist / "index.html"
        if index_file.is_file():
            return FileResponse(str(index_file))
        return render_dashboard_html()

    @app.get("/dashboard/data")
    def dashboard_data(
        authorization: str | None = Header(default=None),
        db: Session = Depends(get_db),
    ):
        allow_public = os.environ.get("ALLOW_PUBLIC_DASHBOARD", "").strip().lower() in ("1", "true", "yes")
        if not allow_public:
            _current_user(authorization=authorization, db=db)
        return build_dashboard_payload(db, _get_channel_metrics_dict, cfg.lag_days_threshold, cfg.min_sample_views, cfg=cfg)

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "readonly_youtube": True,
            "database_backend": "postgresql" if resolved_url.startswith("postgres") else "sqlite",
        }

    # ---------- Auth ----------
    @app.post("/auth/login", response_model=TokenResponse)
    def auth_login(body: LoginRequest, db: Session = Depends(get_db)):
        uname = body.username.strip().lower()
        now_m = time.monotonic()
        recent = [ts for ts in _login_failures.get(uname, []) if now_m - ts < _LOGIN_WINDOW_SEC]
        _login_failures[uname] = recent
        if len(recent) >= _LOGIN_MAX_FAILS:
            _record_audit(db, f"anon:{uname}", "auth_login", {"username": uname}, 0, 0.0, True, "rate_limited")
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Muitas tentativas. Aguarde.")

        user = db.get(User, uname)
        if not user or not user.active:
            try:
                hash_password(body.password, salt_hex=_dummy_salt)
            except ValueError:
                pass
            _login_failures[uname].append(now_m)
            _record_audit(db, f"anon:{uname}", "auth_login", {"username": uname}, 0, 0.0, True, "invalid_credentials")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciais inválidas.")
        try:
            candidate_hash, _ = hash_password(body.password, salt_hex=user.salt)
        except ValueError:
            _login_failures[uname].append(now_m)
            _record_audit(db, f"anon:{uname}", "auth_login", {"username": uname}, 0, 0.0, True, "invalid_credentials")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciais inválidas.")
        if not hmac.compare_digest(candidate_hash, user.password_hash):
            _login_failures[uname].append(now_m)
            _record_audit(db, f"anon:{uname}", "auth_login", {"username": uname}, 0, 0.0, True, "invalid_credentials")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciais inválidas.")
        _login_failures.pop(uname, None)
        _record_audit(db, f"api:{user.username}", "auth_login", {"username": user.username}, 1, 0.0, False, "")
        tok = issue_session_token(user.username, user.role, secret_key=signing_secret)
        return TokenResponse(access_token=tok, username=user.username, role=user.role)

    @app.get("/auth/me", response_model=UserOut)
    def auth_me(user: dict[str, Any] = Depends(_current_user)):
        return UserOut(username=user["sub"], role=user["role"])

    # ---------- Channels CRUD ----------
    @app.get("/channels", response_model=list[ChannelOut])
    def list_channels(
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        return db.execute(select(Channel).order_by(Channel.alias)).scalars().all()

    @app.post("/channels", response_model=ChannelOut, status_code=status.HTTP_201_CREATED)
    def create_channel(
        body: ChannelIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        if db.get(Channel, body.alias):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Canal '{body.alias}' já existe.")
        ch = Channel(
            alias=body.alias,
            youtube_channel_id=body.youtube_channel_id,
            name=body.name,
            handle=body.handle,
            niche=body.niche,
            status=body.status,
            timezone=body.timezone,
            updated_at=now_iso(),
        )
        db.add(ch)
        db.commit()
        db.refresh(ch)
        return ch

    @app.put("/channels/{alias}", response_model=ChannelOut)
    def update_channel(
        alias: str,
        body: ChannelUpdate,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        ch = db.get(Channel, alias)
        if not ch:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Canal não encontrado.")
        for field in ("name", "handle", "niche", "status", "timezone"):
            val = getattr(body, field)
            if val is not None:
                setattr(ch, field, val)
        ch.updated_at = now_iso()
        db.commit()
        db.refresh(ch)
        return ch

    @app.delete("/channels/{alias}")
    def delete_channel(
        alias: str,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        ch = db.get(Channel, alias)
        if not ch:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Canal não encontrado.")
        try:
            db.delete(ch)
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Canal possui vídeos vinculados e não pode ser removido diretamente.",
            )
        return {"deleted": True, "alias": alias}

    # ---------- Videos & Classifications CRUD ----------
    @app.get("/channels/{alias}/videos")
    def list_videos(
        alias: str,
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        rows = db.execute(select(Video).where(Video.channel_alias == alias)).scalars().all()
        cls_map = {
            c.video_id: c
            for c in db.execute(
                select(VideoClassification).where(VideoClassification.channel_alias == alias)
            ).scalars().all()
        }
        return [
            {
                "video_id": v.video_id,
                "title": v.title,
                "published_date_local": v.published_date_local,
                "published_slot": v.published_slot,
                "duration_sec": v.duration_sec,
                "privacy_status": v.privacy_status,
                "format_label": cls_map[v.video_id].format_label if v.video_id in cls_map else "nao_classificado",
            }
            for v in rows
        ]

    @app.post("/channels/{alias}/videos", status_code=status.HTTP_201_CREATED)
    def upsert_video_endpoint(
        alias: str,
        body: VideoIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        if not db.get(Channel, alias):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Canal não encontrado.")
        existing = db.get(Video, body.video_id)
        if existing:
            existing.title = body.title
            existing.privacy_status = body.privacy_status
            existing.duration_sec = body.duration_sec
            existing.updated_at = now_iso()
        else:
            db.add(
                Video(
                    video_id=body.video_id,
                    channel_alias=alias,
                    title=body.title,
                    description_len=body.description_len,
                    thumbnail_url=body.thumbnail_url,
                    published_at_utc=body.published_at_utc,
                    published_date_local=body.published_date_local,
                    published_hour_local=body.published_hour_local,
                    published_slot=body.published_slot,
                    duration_sec=body.duration_sec,
                    is_short=1 if body.is_short else 0,
                    privacy_status=body.privacy_status,
                    updated_at=now_iso(),
                )
            )
        db.commit()
        return {"ok": True, "video_id": body.video_id}

    @app.put("/videos/{video_id}/classification")
    def put_classification(
        video_id: str,
        body: ClassificationIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        video = db.get(Video, video_id)
        if not video:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vídeo não encontrado.")
        cls = db.get(VideoClassification, video_id)
        if cls:
            cls.channel_alias = video.channel_alias
            cls.format_label = body.format_label
            cls.packaging_tag = body.packaging_tag
            cls.note = body.note
            cls.updated_at = now_iso()
        else:
            db.add(
                VideoClassification(
                    video_id=video_id,
                    channel_alias=video.channel_alias,
                    format_label=body.format_label,
                    packaging_tag=body.packaging_tag,
                    note=body.note,
                    updated_at=now_iso(),
                )
            )
        db.commit()
        return {"ok": True, "video_id": video_id, "channel_alias": video.channel_alias, "format_label": body.format_label}

    @app.delete("/videos/{video_id}/classification")
    def del_classification(
        video_id: str,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        cls = db.get(VideoClassification, video_id)
        if not cls:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Classificação não encontrada.")
        db.delete(cls)
        db.commit()
        return {"deleted": True, "video_id": video_id}

    # ---------- Metrics & Decision Report ----------
    @app.get("/channels/{alias}/metrics")
    def channel_metrics(
        alias: str,
        include_private: bool = False,
        limit: int = Query(default=20, ge=1, le=50),
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        return _get_channel_metrics_dict(
            db, alias, cfg.lag_days_threshold, cfg.min_sample_views, include_private=include_private, limit=limit
        )

    @app.get("/channels/{alias}/report")
    def channel_report(
        alias: str,
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        metrics = _get_channel_metrics_dict(db, alias, cfg.lag_days_threshold, cfg.min_sample_views)
        videos = metrics["videos"]
        fmts = _summarize_by_key(videos, "format_label") if videos else []
        slots = _summarize_by_key(videos, "published_slot") if videos else []
        lag_count = sum(1 for v in videos if v["lag_status"] in ("lag_total", "lag_parcial"))
        if videos:
            safe_top_title, _ = sanitize_untrusted_text(videos[0]["title"])
            readings = [
                f"Desempenho real: '{safe_top_title}' lidera com {videos[0]['data_views']} views Data API.",
                f"Lag/maturação: {lag_count} de {len(videos)} vídeos públicos ainda pendentes no Analytics API.",
                f"Amostra/horário: faixa '{slots[0]['label']}' lidera mediana; confirmar após fechar lag.",
            ]
        else:
            readings = []
        return {
            "channel_alias": alias,
            "has_snapshots": metrics["has_snapshots"],
            "ctr_status": metrics["ctr_status"],
            "lag_pending_videos": lag_count,
            "by_format": fmts,
            "by_slot": slots,
            "readings": readings,
        }

    # ---------- A/B Tests CRUD ----------
    @app.get("/ab-tests")
    def list_ab_tests_ep(
        channel_alias: str | None = None,
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        q = select(ABTest).order_by(desc(ABTest.id))
        if channel_alias:
            q = q.where(ABTest.channel_alias == channel_alias)
        return [
            {
                "id": t.id,
                "channel_alias": t.channel_alias,
                "name": t.name,
                "dimension": t.dimension,
                "variant_a_label": t.variant_a_label,
                "variant_a_video_id": t.variant_a_video_id,
                "variant_b_label": t.variant_b_label,
                "variant_b_video_id": t.variant_b_video_id,
                "hypothesis": t.hypothesis,
                "status": t.status,
                "winner": t.winner,
                "conclusion": t.conclusion,
            }
            for t in db.execute(q).scalars().all()
        ]

    @app.post("/ab-tests", status_code=status.HTTP_201_CREATED)
    def create_ab_test_ep(
        body: ABTestIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        if not db.get(Channel, body.channel_alias):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Canal não encontrado.")
        ts = now_iso()
        t = ABTest(
            channel_alias=body.channel_alias,
            name=body.name,
            dimension=body.dimension,
            variant_a_label=body.variant_a_label,
            variant_a_video_id=body.variant_a_video_id,
            variant_b_label=body.variant_b_label,
            variant_b_video_id=body.variant_b_video_id,
            hypothesis=body.hypothesis,
            status="open",
            created_at=ts,
            updated_at=ts,
        )
        db.add(t)
        db.commit()
        db.refresh(t)
        return {"id": t.id, "status": t.status}

    @app.post("/ab-tests/{test_id}/close")
    def close_ab_test_ep(
        test_id: int,
        body: ABTestCloseIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        t = db.get(ABTest, test_id)
        if not t:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Teste A/B não encontrado.")
        t.status = "closed"
        t.winner = body.winner
        t.conclusion = body.conclusion
        t.updated_at = now_iso()
        db.commit()
        return {"id": t.id, "status": t.status, "winner": t.winner}

    @app.delete("/ab-tests/{test_id}")
    def delete_ab_test_ep(
        test_id: int,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        t = db.get(ABTest, test_id)
        if not t:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Teste A/B não encontrado.")
        db.delete(t)
        db.commit()
        return {"deleted": True, "id": test_id}

    @app.get("/ab-tests/{test_id}/compare")
    def compare_ab_test_ep(
        test_id: int,
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        t = db.get(ABTest, test_id)
        if not t:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Teste A/B não encontrado.")
        metrics = _get_channel_metrics_dict(
            db, t.channel_alias, cfg.lag_days_threshold, cfg.min_sample_views, include_private=True
        )
        by_id = {v["video_id"]: v for v in metrics["videos"]}
        va = by_id.get(t.variant_a_video_id)
        vb = by_id.get(t.variant_b_video_id)
        can_decide = bool(va and vb and va["root_cause"] == "desempenho_real" and vb["root_cause"] == "desempenho_real")
        verdict = "inconclusivo_lag_ou_amostra"
        if can_decide:
            if va["data_views"] > vb["data_views"]:
                verdict = f"variante_a_lider_alcance ({t.variant_a_label})"
            elif vb["data_views"] > va["data_views"]:
                verdict = f"variante_b_lider_alcance ({t.variant_b_label})"
            else:
                verdict = "empate_alcance"
        return {
            "test_id": t.id,
            "name": t.name,
            "dimension": t.dimension,
            "variant_a": va,
            "variant_b": vb,
            "can_decide_conclusively": can_decide,
            "verdict": verdict,
        }

    # ---------- Predictions CRUD ----------
    @app.get("/predictions")
    def list_predictions_ep(
        channel_alias: str | None = None,
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        q = select(Prediction).order_by(desc(Prediction.id))
        if channel_alias:
            q = q.where(Prediction.channel_alias == channel_alias)
        return [
            {
                "id": p.id,
                "channel_alias": p.channel_alias,
                "video_id": p.video_id,
                "metric": p.metric,
                "target_value": p.target_value,
                "actual_value": p.actual_value,
                "status": p.status,
                "hypothesis": p.hypothesis,
                "rule_text": p.rule_text,
                "rule_adjustment": p.rule_adjustment,
            }
            for p in db.execute(q).scalars().all()
        ]

    @app.post("/predictions", status_code=status.HTTP_201_CREATED)
    def create_prediction_ep(
        body: PredictionIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        p = Prediction(
            channel_alias=body.channel_alias,
            video_id=body.video_id,
            created_date=date.today().isoformat(),
            metric=body.metric,
            target_value=body.target_value,
            hypothesis=body.hypothesis,
            rule_text=body.rule_text,
            status="open",
        )
        db.add(p)
        db.commit()
        db.refresh(p)
        return {"id": p.id, "status": p.status}

    @app.post("/predictions/{pred_id}/evaluate")
    def evaluate_prediction_ep(
        pred_id: int,
        body: PredictionEvaluateIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        p = db.get(Prediction, pred_id)
        if not p:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Previsão não encontrada.")
        p.actual_value = body.actual_value
        p.outcome_note = body.outcome_note
        p.rule_adjustment = body.rule_adjustment
        p.status = "closed"
        p.evaluated_date = date.today().isoformat()
        db.commit()
        return {"id": p.id, "status": p.status, "actual_value": p.actual_value}

    @app.delete("/predictions/{pred_id}")
    def delete_prediction_ep(
        pred_id: int,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        p = db.get(Prediction, pred_id)
        if not p:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Previsão não encontrada.")
        db.delete(p)
        db.commit()
        return {"deleted": True, "id": pred_id}

    # ---------- Policies & Audit ----------
    @app.get("/policies")
    def get_policies_ep(
        db: Session = Depends(get_db),
        _user: dict[str, Any] = Depends(_current_user),
    ):
        rows = db.execute(select(Policy).order_by(Policy.key)).scalars().all()
        return {
            r.key: {"value": json.loads(r.value_json), "description": r.description, "updated_at": r.updated_at}
            for r in rows
        }

    @app.put("/policies/{key}")
    def set_policy_ep(
        key: str,
        body: PolicyUpdateIn,
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        pol = db.get(Policy, key)
        if pol:
            pol.value_json = json.dumps(body.value, ensure_ascii=False)
            pol.description = body.description
            pol.updated_at = now_iso()
        else:
            db.add(
                Policy(
                    key=key,
                    value_json=json.dumps(body.value, ensure_ascii=False),
                    description=body.description,
                    updated_at=now_iso(),
                )
            )
        db.commit()
        return {"key": key, "value": body.value}

    @app.get("/audit-log")
    def audit_log_ep(
        limit: int = Query(default=30, ge=1, le=50),
        db: Session = Depends(get_db),
        _admin: dict[str, Any] = Depends(_require_admin),
    ):
        rows = db.execute(select(AuditLog).order_by(desc(AuditLog.id)).limit(limit)).scalars().all()
        return [
            {
                "id": r.id,
                "timestamp": r.timestamp,
                "actor": r.actor,
                "action": r.action,
                "params_sanitized": r.params_sanitized,
                "row_count": r.row_count,
                "duration_ms": r.duration_ms,
                "blocked": bool(r.blocked),
                "reason": r.reason,
            }
            for r in rows
        ]

    # ---------- MCP Read-Only over HTTP ----------
    @app.get("/mcp/tools")
    def mcp_tools(_user: dict[str, Any] = Depends(_current_user)):
        return {"tools": TOOL_DEFINITIONS}

    @app.post("/mcp/call")
    def mcp_call(
        body: MCPCallRequest,
        db: Session = Depends(get_db),
        user: dict[str, Any] = Depends(_current_user),
    ):
        start = time.monotonic()
        actor = f"api:{user['sub']}"
        if body.tool not in ALLOWED_TOOLS:
            _record_audit(
                db, actor, f"mcp:{body.tool}", body.arguments, 0, (time.monotonic() - start) * 1000, True, "tool_not_allowed"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Ferramenta '{body.tool}' não permitida (MCP somente leitura).",
            )
        try:
            inj_hit = scan_payload_for_injection(body.arguments)
        except ValueError:
            _record_audit(
                db,
                actor,
                f"mcp:{body.tool}",
                body.arguments,
                0,
                (time.monotonic() - start) * 1000,
                True,
                "payload_depth_exceeded",
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payload excede a profundidade máxima permitida.",
            )
        if inj_hit:
            _record_audit(
                db,
                actor,
                f"mcp:{body.tool}",
                body.arguments,
                0,
                (time.monotonic() - start) * 1000,
                True,
                "prompt_injection_detected",
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Entrada bloqueada pela política anti-prompt-injection.",
            )

        pol_row = db.get(Policy, "mcp_max_rows")
        max_rows = 50
        if pol_row:
            try:
                max_rows = max(1, min(int(json.loads(pol_row.value_json)), 50))
            except Exception:
                max_rows = 50

        def _parse_limit(raw_val: Any, cap: int) -> int:
            try:
                val = int(raw_val)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Parâmetro 'limit' deve ser um número inteiro.",
                )
            return max(1, min(val, cap))

        try:
            if body.tool == "list_channels":
                limit = _parse_limit(body.arguments.get("limit", 20), max_rows)
                rows = db.execute(select(Channel).order_by(Channel.alias).limit(limit)).scalars().all()
                snap_aliases = {
                    r for r in db.execute(select(ChannelDailySnapshot.channel_alias).distinct()).scalars().all()
                }
                items = [
                    {
                        "alias": c.alias,
                        "name": c.name,
                        "handle": c.handle,
                        "niche": c.niche,
                        "status": c.status,
                        "has_snapshots": c.alias in snap_aliases,
                    }
                    for c in rows
                ]
                data, rc = {"channels": items}, len(items)
            elif body.tool == "get_channel_metrics":
                alias = str(body.arguments.get("channel_alias", "")).strip()
                limit = _parse_limit(body.arguments.get("limit", 20), max_rows)
                inc_priv = bool(body.arguments.get("include_private", False))
                raw = _get_channel_metrics_dict(
                    db, alias, cfg.lag_days_threshold, cfg.min_sample_views, include_private=inc_priv, limit=limit
                )
                for v in raw["videos"]:
                    safe_title, flagged = sanitize_untrusted_text(v["title"])
                    v["title"] = safe_title
                    v["untrusted_title_flagged"] = flagged
                data, rc = raw, len(raw["videos"])
            elif body.tool == "compare_ab_test":
                try:
                    test_id = int(body.arguments["test_id"])
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Parâmetro 'test_id' inteiro obrigatório.",
                    )
                res = compare_ab_test_ep(test_id, db=db, _user=user)
                safe_name, name_flagged = sanitize_untrusted_text(str(res.get("name", "")))
                res["name"] = safe_name
                res["untrusted_name_flagged"] = name_flagged
                for vkey in ("variant_a", "variant_b"):
                    vobj = res.get(vkey)
                    if isinstance(vobj, dict) and "title" in vobj:
                        stitle, sflag = sanitize_untrusted_text(str(vobj["title"]))
                        vobj["title"] = stitle
                        vobj["untrusted_title_flagged"] = sflag
                data, rc = res, 2
            elif body.tool == "suggest_next_test":
                alias = str(body.arguments.get("channel_alias", "")).strip()
                rep = channel_report(alias, db=db, _user=user)
                data, rc = rep, 1
            else:  # get_policy
                pols = get_policies_ep(db=db, _user=user)
                key = body.arguments.get("key")
                if key:
                    if key not in pols:
                        raise HTTPException(status_code=404, detail=f"Política '{key}' não encontrada.")
                    data, rc = {"policy": {key: pols[key]}}, 1
                else:
                    data, rc = {"policies": pols}, len(pols)
        except HTTPException as exc:
            _record_audit(
                db,
                actor,
                f"mcp:{body.tool}",
                body.arguments,
                0,
                (time.monotonic() - start) * 1000,
                False,
                f"http_{exc.status_code}",
            )
            raise

        masked = mask_sensitive(data)
        _record_audit(db, actor, f"mcp:{body.tool}", body.arguments, rc, (time.monotonic() - start) * 1000, False, "")
        return {"ok": True, "data": masked, "row_count": rc, "max_rows": max_rows}

    return app


def get_default_app() -> FastAPI:
    return create_app()
