"""Integração somente leitura com YouTube Reporting API (`channel_reach_basic_a1`) para CTR e impressões."""

from __future__ import annotations

import csv
import io
import math
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from .config import ChannelConfig
from .db import now_iso
from .models import ReportingJob, VideoReachDaily
from .security import write_secret_file

REACH_REPORT_TYPE = "channel_reach_basic_a1"
MAX_REPORT_BYTES = 20 * 1024 * 1024
MAX_CSV_ROWS = 200_000


def _validate_download_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "youtubereporting.googleapis.com" or host.endswith(".googleapis.com")
    ):
        raise ValueError("downloadUrl inválido ou fora do domínio trusted *.googleapis.com.")
    return url


def build_reporting_service(channel: ChannelConfig):
    """Cria cliente `youtubereporting` v1 usando o token OAuth somente leitura existente."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    if not channel.token_file.exists():
        raise FileNotFoundError(
            f"Token OAuth não encontrado para '{channel.alias}'."
        )

    creds = Credentials.from_authorized_user_file(str(channel.token_file))
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        write_secret_file(channel.token_file, creds.to_json())

    return build("youtubereporting", "v1", credentials=creds)


def ensure_reach_job(reporting_service: Any, job_name: str) -> dict[str, Any]:
    """Retorna o job `channel_reach_basic_a1` existente ou cria um novo."""
    resp = reporting_service.jobs().list().execute()
    for job in resp.get("jobs", []):
        if job.get("reportTypeId") == REACH_REPORT_TYPE:
            return {"job_id": job["id"], "created": False, "raw": job}

    created = (
        reporting_service.jobs()
        .create(body={"reportTypeId": REACH_REPORT_TYPE, "name": job_name})
        .execute()
    )
    return {"job_id": created["id"], "created": True, "raw": created}


def parse_reach_csv(csv_text: str, channel_alias: str, source_report_id: str = "") -> list[dict[str, Any]]:
    """Converte CSV `channel_reach_basic_a1` em linhas estruturadas (sem estimar valores ausentes)."""
    reader = csv.DictReader(io.StringIO(csv_text))
    rows: list[dict[str, Any]] = []
    ts = now_iso()
    for idx, raw in enumerate(reader):
        if idx >= MAX_CSV_ROWS:
            raise ValueError(f"CSV excede o limite de {MAX_CSV_ROWS} linhas.")
        raw_date = (raw.get("date") or "").strip()
        video_id = (raw.get("video_id") or "").strip()
        imp_str = (raw.get("video_thumbnail_impressions") or "").strip()
        ctr_str = (raw.get("video_thumbnail_impressions_ctr") or "").strip()
        if not raw_date or not video_id or imp_str == "" or ctr_str == "":
            continue
        imp_val = float(imp_str)
        ctr_val = float(ctr_str)
        if not (math.isfinite(imp_val) and math.isfinite(ctr_val)) or imp_val < 0 or ctr_val < 0 or ctr_val > 1:
            continue
        # YYYYMMDD -> YYYY-MM-DD
        norm_date = (
            f"{raw_date[0:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
            if len(raw_date) == 8 and raw_date.isdigit()
            else raw_date
        )
        rows.append(
            {
                "report_date": norm_date,
                "channel_alias": channel_alias,
                "video_id": video_id,
                "impressions": int(imp_val),
                "ctr": ctr_val,
                "source_report_id": source_report_id,
                "collected_at": ts,
            }
        )
    return rows


def sync_channel_reach(
    db: Session,
    channel: ChannelConfig,
    reporting_service: Any | None = None,
    max_reports: int = 10,
) -> dict[str, Any]:
    """Garante o job `channel_reach_basic_a1`, baixa CSVs disponíveis e grava no PostgreSQL."""
    svc = reporting_service or build_reporting_service(channel)
    job_info = ensure_reach_job(svc, job_name=f"channel-analytics-{channel.alias}-reach")
    job_id = job_info["job_id"]
    ts = now_iso()

    reports_resp = svc.jobs().reports().list(jobId=job_id).execute()
    reports = reports_resp.get("reports", [])

    if not reports:
        db.merge(
            ReportingJob(
                channel_alias=channel.alias,
                report_type_id=REACH_REPORT_TYPE,
                job_id=job_id,
                status="pending_48h",
                created_at=ts,
                last_report_at=None,
                updated_at=ts,
            )
        )
        db.commit()
        return {
            "channel_alias": channel.alias,
            "job_id": job_id,
            "job_created": job_info["created"],
            "status": "pending_48h",
            "reports_found": 0,
            "rows_upserted": 0,
            "message": "Primeiro relatório ainda não disponível (YouTube Reporting API leva até 48h após criar o job).",
        }

    # Baixa os CSVs mais recentes (somente leitura)
    reports_sorted = sorted(reports, key=lambda r: r.get("startTime", ""), reverse=True)[:max_reports]
    total_rows = 0
    latest_start = reports_sorted[0].get("startTime")

    for rep in reports_sorted:
        dl_url = rep.get("downloadUrl")
        rep_id = rep.get("id", "")
        if not dl_url:
            continue
        req = svc.media().download(resourceName=" ")
        req.uri = _validate_download_url(dl_url)
        data_bytes = req.execute()
        if isinstance(data_bytes, (bytes, bytearray)) and len(data_bytes) > MAX_REPORT_BYTES:
            raise ValueError(f"Relatório CSV excede o limite de {MAX_REPORT_BYTES} bytes.")
        csv_text = data_bytes.decode("utf-8", errors="replace") if isinstance(data_bytes, (bytes, bytearray)) else str(data_bytes)
        if len(csv_text.encode("utf-8")) > MAX_REPORT_BYTES:
            raise ValueError(f"Relatório CSV excede o limite de {MAX_REPORT_BYTES} bytes.")
        parsed = parse_reach_csv(csv_text, channel_alias=channel.alias, source_report_id=rep_id)
        for row in parsed:
            db.merge(VideoReachDaily(**row))
        total_rows += len(parsed)

    db.merge(
        ReportingJob(
            channel_alias=channel.alias,
            report_type_id=REACH_REPORT_TYPE,
            job_id=job_id,
            status="active",
            created_at=ts,
            last_report_at=latest_start,
            updated_at=ts,
        )
    )
    db.commit()
    return {
        "channel_alias": channel.alias,
        "job_id": job_id,
        "job_created": job_info["created"],
        "status": "active",
        "reports_found": len(reports),
        "rows_upserted": total_rows,
        "latest_report_start": latest_start,
    }
