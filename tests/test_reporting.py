"""Testes pytest para YouTube Reporting API (`channel_reach_basic_a1`), CSV parsing e estado pendente 48h."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from channel_analytics.config import ChannelConfig
from channel_analytics.database import init_db, make_engine, session_factory
from channel_analytics.models import ReportingJob, VideoReachDaily
from channel_analytics.reporting import parse_reach_csv, sync_channel_reach
from sqlalchemy import select


def test_parse_reach_csv_handles_yyyymmdd_and_skips_missing():
    sample = (
        "date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
        "20261224,UC123,vid_1,12000,0.064\n"
        "20261225,UC123,vid_2,,0.051\n"
        "20261225,UC123,vid_3,5000,\n"
    )
    rows = parse_reach_csv(sample, channel_alias="canal_demo_a", source_report_id="rep_1")
    assert len(rows) == 1
    assert rows[0]["report_date"] == "2026-12-24"
    assert rows[0]["video_id"] == "vid_1"
    assert rows[0]["impressions"] == 12000
    assert rows[0]["ctr"] == 0.064


class _FakeReq:
    def __init__(self, payload):
        self._payload = payload
        self.uri = ""

    def execute(self):
        return self._payload


class _FakeReportingService:
    def __init__(self, existing_jobs, reports, csv_bytes=b""):
        self._jobs = existing_jobs
        self._reports = reports
        self._csv_bytes = csv_bytes

    def jobs(self):
        return self

    def reports(self):
        return self

    def media(self):
        return self

    def list(self, **kwargs):
        if "jobId" in kwargs:
            return _FakeReq({"reports": self._reports})
        return _FakeReq({"jobs": self._jobs})

    def create(self, body):
        return _FakeReq({"id": "job_new_123", "reportTypeId": body["reportTypeId"], "name": body["name"]})

    def download(self, resourceName):
        return _FakeReq(self._csv_bytes)


def test_sync_channel_reach_pending_48h_and_active(tmp_path: Path):
    engine = make_engine(f"sqlite:///{(tmp_path / 'reach.db').as_posix()}")
    init_db(engine)
    SL = session_factory(engine)
    ch = ChannelConfig("canal_demo_a", "canal_demo_a", "@canal_demo_a", "n", tmp_path / "tok.json")

    with SL() as db:
        # 1. Job criado agora, sem CSV -> pending_48h (sem estimar CTR)
        r1 = sync_channel_reach(db, ch, reporting_service=_FakeReportingService([], []))
        assert r1["status"] == "pending_48h"
        assert r1["rows_upserted"] == 0
        job = db.get(ReportingJob, ("canal_demo_a", "channel_reach_basic_a1"))
        assert job is not None and job.status == "pending_48h"

        # 2. CSV disponível -> active e grava VideoReachDaily
        csv_data = (
            "date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
            "20261224,UC123,lt_w5FrTHRs,45000,0.082\n"
        ).encode("utf-8")
        r2 = sync_channel_reach(
            db,
            ch,
            reporting_service=_FakeReportingService(
                [{"id": "job_new_123", "reportTypeId": "channel_reach_basic_a1"}],
                [{"id": "rep_1", "startTime": "2026-12-24T00:00:00Z", "downloadUrl": "https://youtubereporting.googleapis.com/v1/media/rep_1"}],
                csv_bytes=csv_data,
            ),
        )
        assert r2["status"] == "active"
        assert r2["rows_upserted"] == 1
        saved = db.execute(select(VideoReachDaily)).scalars().all()
        assert len(saved) == 1
        assert saved[0].impressions == 45000
        assert abs(saved[0].ctr - 0.082) < 1e-9
