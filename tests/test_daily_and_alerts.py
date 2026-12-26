"""Testes pytest para coleta diária com isolamento de falhas e alertas de expiração OAuth."""

from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from channel_analytics.config import AppConfig, ChannelConfig
from channel_analytics.daily_job import run_daily_collection
from channel_analytics.database import init_db, make_engine
from channel_analytics.db import connect, upsert_channel
from channel_analytics.models import AuditLog
from channel_analytics.token_health import check_all_tokens
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker


def _touch_days_ago(path: Path, days_ago: int, ref_date: date) -> None:
    path.write_text('{"refresh_token":"DO_NOT_LEAK_SECRET"}', encoding="utf-8")
    target = datetime(ref_date.year, ref_date.month, ref_date.day, 12, 0, tzinfo=timezone.utc) - timedelta(days=days_ago)
    os.utime(path, (target.timestamp(), target.timestamp()))


def test_token_health_states_and_no_secret_leak(tmp_path: Path):
    ref = date(2026, 12, 26)
    t_ok = tmp_path / "ok.json"
    t_soon = tmp_path / "soon.json"
    t_exp = tmp_path / "exp.json"
    t_miss = tmp_path / "missing.json"

    _touch_days_ago(t_ok, 1, ref)
    _touch_days_ago(t_soon, 6, ref)
    _touch_days_ago(t_exp, 8, ref)

    channels = [
        ChannelConfig("c_ok", "OK", "@ok", "n", t_ok),
        ChannelConfig("c_soon", "Soon", "@soon", "n", t_soon),
        ChannelConfig("c_exp", "Exp", "@exp", "n", t_exp),
        ChannelConfig("c_miss", "Miss", "@miss", "n", t_miss),
    ]
    checks = {c["channel_alias"]: c for c in check_all_tokens(channels, as_of_date=ref, warn_before_days=2)}

    assert checks["c_ok"]["status"] == "ok" and checks["c_ok"]["alert"] is False
    assert checks["c_soon"]["status"] == "expiring_soon" and checks["c_soon"]["alert"] is True
    assert checks["c_soon"]["days_remaining"] == 1
    assert checks["c_exp"]["status"] == "expired" and checks["c_exp"]["alert"] is True
    assert checks["c_miss"]["status"] == "missing" and checks["c_miss"]["alert"] is True
    for c in checks.values():
        assert "auth-channel --channel" in c["reauth_command"]
        assert "DO_NOT_LEAK_SECRET" not in str(c)


def test_daily_job_isolates_failure_and_logs_alert(tmp_path: Path):
    ref = date(2026, 12, 26)
    t_fail = tmp_path / "fail.json"
    t_good = tmp_path / "good.json"
    _touch_days_ago(t_fail, 6, ref)  # deve disparar alerta expiring_soon
    _touch_days_ago(t_good, 0, ref)

    cfg = AppConfig(
        timezone="America/Sao_Paulo",
        lag_days_threshold=3,
        min_sample_views=3000,
        channels=(
            ChannelConfig("ch_fail", "Fail", "@fail", "n", t_fail, status="active"),
            ChannelConfig("ch_good", "Good", "@good", "n", t_good, status="active"),
        ),
    )

    sq_path = tmp_path / "stage.db"
    target_url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'target.db').as_posix()}"
    engine = make_engine(target_url)
    init_db(engine)

    def fake_collector(sq_conn, ch, **kwargs):
        if ch.alias == "ch_fail":
            raise RuntimeError("invalid_grant: token expirado")
        upsert_channel(sq_conn, ch.alias, ch.name, ch.handle, ch.niche, ch.timezone, status="active")
        sq_conn.commit()
        return {"videos_total": 3, "analytics_rows": 2, "lag_counts": {"consolidado": 2, "lag_total": 1}}

    summary = run_daily_collection(
        cfg=cfg,
        database_url=target_url,
        sqlite_db_path=sq_path,
        reports_dir=tmp_path / "reports",
        as_of_date=ref,
        collector_fn=fake_collector,
    )

    by_alias = {r["channel_alias"]: r for r in summary["results"]}
    assert by_alias["ch_fail"]["status"] == "error"
    assert by_alias["ch_good"]["status"] == "ok"
    assert len(summary["alerts"]) == 1
    assert summary["alerts"][0]["channel_alias"] == "ch_fail"
    assert Path(summary["summary_path"]).exists()

    summary_md = Path(summary["summary_path"]).read_text(encoding="utf-8")
    assert "ALERTA" in summary_md
    assert "auth-channel --channel ch_fail" in summary_md

    SL = sessionmaker(bind=engine)
    with SL() as db:
        actions = {a.action for a in db.execute(select(AuditLog)).scalars().all()}
        assert "daily_collect_error" in actions
        assert "daily_collect" in actions
        assert "token_expiry_alert" in actions
