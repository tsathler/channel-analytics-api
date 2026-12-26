"""Job diário multi-canal: coleta, histórico PostgreSQL 16, relatório curto, isolamento de falhas e alerta OAuth."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import sessionmaker

from .collector import collect_channel
from .config import AppConfig, ChannelConfig, DEFAULT_DB_PATH, DEFAULT_REPORTS_DIR
from .database import make_engine, seed_policies
from .db import connect, now_iso
from .models import (
    AuditLog,
    Channel,
    ChannelDailySnapshot,
    Video,
    VideoAnalyticsSnapshot,
    VideoClassification,
    VideoDataSnapshot,
)
from .reporter import write_channel_report
from .reporting import sync_channel_reach
from .security import mask_sensitive, mask_sensitive_text
from .token_health import check_all_tokens


def _sync_channel_to_postgres(
    sq_conn: sqlite3.Connection,
    pg_session_factory: sessionmaker,
    channel_alias: str,
) -> None:
    """Sincroniza os snapshots e metadados do canal do SQLite de coleta para o PostgreSQL 16."""
    with pg_session_factory() as db:
        seed_policies(db)
        for r in sq_conn.execute("SELECT * FROM channels WHERE alias = ?", (channel_alias,)).fetchall():
            db.merge(Channel(**dict(r)))
        db.flush()
        for r in sq_conn.execute("SELECT * FROM videos WHERE channel_alias = ?", (channel_alias,)).fetchall():
            db.merge(Video(**dict(r)))
        db.flush()
        for r in sq_conn.execute(
            "SELECT * FROM channel_daily_snapshots WHERE channel_alias = ?", (channel_alias,)
        ).fetchall():
            db.merge(ChannelDailySnapshot(**dict(r)))
        for r in sq_conn.execute(
            "SELECT * FROM video_data_snapshots WHERE channel_alias = ?", (channel_alias,)
        ).fetchall():
            db.merge(VideoDataSnapshot(**dict(r)))
        for r in sq_conn.execute(
            "SELECT * FROM video_analytics_snapshots WHERE channel_alias = ?", (channel_alias,)
        ).fetchall():
            db.merge(VideoAnalyticsSnapshot(**dict(r)))
        for r in sq_conn.execute(
            "SELECT * FROM video_classifications WHERE channel_alias = ?", (channel_alias,)
        ).fetchall():
            db.merge(VideoClassification(**dict(r)))
        db.commit()


def _log_pg_audit(
    pg_session_factory: sessionmaker,
    actor: str,
    action: str,
    params: dict[str, Any],
    row_count: int = 0,
    duration_ms: float = 0.0,
    blocked: bool = False,
    reason: str = "",
) -> None:
    with pg_session_factory() as db:
        db.add(
            AuditLog(
                timestamp=now_iso(),
                actor=actor,
                action=action,
                params_sanitized=json.dumps(mask_sensitive(params), ensure_ascii=False),
                row_count=row_count,
                duration_ms=duration_ms,
                blocked=1 if blocked else 0,
                reason=mask_sensitive_text(reason)[:120],
            )
        )
        db.commit()


def run_daily_collection(
    cfg: AppConfig,
    database_url: str,
    sqlite_db_path: str | Path = DEFAULT_DB_PATH,
    reports_dir: str | Path = DEFAULT_REPORTS_DIR,
    days_back: int = 30,
    warn_before_days: int = 2,
    as_of_date: date | None = None,
    collector_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Executa coleta diária isolando falhas por canal, grava no PostgreSQL 16, gera relatórios e alertas OAuth."""
    today = as_of_date or date.today()
    engine = make_engine(database_url)
    pg_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    sq_conn = connect(sqlite_db_path)
    run_collector = collector_fn or collect_channel

    results: list[dict[str, Any]] = []
    try:
        for ch in cfg.channels:
            if ch.status not in ("active", "needs_reauth"):
                results.append({"channel_alias": ch.alias, "status": "skipped", "reason": f"status={ch.status}"})
                continue

            start = time.monotonic()
            try:
                res = run_collector(
                    sq_conn,
                    ch,
                    days_back=days_back,
                    lag_days_threshold=cfg.lag_days_threshold,
                    snapshot_date=today,
                )
                _sync_channel_to_postgres(sq_conn, pg_factory, ch.alias)
                reach_status = "skipped"
                if collector_fn is None:
                    try:
                        with pg_factory() as db:
                            r_res = sync_channel_reach(db, ch)
                            reach_status = r_res["status"]
                    except Exception as r_exc:
                        reach_status = f"error:{type(r_exc).__name__}"
                report_path = write_channel_report(
                    sq_conn, ch, reports_dir, cfg.lag_days_threshold, cfg.min_sample_views
                )
                duration_ms = (time.monotonic() - start) * 1000.0
                _log_pg_audit(
                    pg_factory,
                    actor="daily_job",
                    action="daily_collect",
                    params={"channel_alias": ch.alias, "snapshot_date": today.isoformat(), "reach_status": reach_status},
                    row_count=int(res.get("videos_total", 0)),
                    duration_ms=duration_ms,
                    blocked=False,
                    reason="",
                )
                results.append(
                    {
                        "channel_alias": ch.alias,
                        "name": ch.name,
                        "status": "ok",
                        "videos_total": res.get("videos_total", 0),
                        "analytics_rows": res.get("analytics_rows", 0),
                        "lag_counts": res.get("lag_counts", {}),
                        "reach_status": reach_status,
                        "report_path": str(report_path),
                    }
                )
            except Exception as exc:
                duration_ms = (time.monotonic() - start) * 1000.0
                err_msg = mask_sensitive_text(f"{type(exc).__name__}: {exc}")
                _log_pg_audit(
                    pg_factory,
                    actor="daily_job",
                    action="daily_collect_error",
                    params={"channel_alias": ch.alias, "snapshot_date": today.isoformat()},
                    row_count=0,
                    duration_ms=duration_ms,
                    blocked=False,
                    reason=err_msg,
                )
                results.append(
                    {
                        "channel_alias": ch.alias,
                        "name": ch.name,
                        "status": "error",
                        "error": err_msg,
                    }
                )

        token_checks = check_all_tokens(cfg.channels, as_of_date=today, warn_before_days=warn_before_days)
        alerts = [t for t in token_checks if t["alert"]]
        for al in alerts:
            _log_pg_audit(
                pg_factory,
                actor="daily_job",
                action="token_expiry_alert",
                params={
                    "channel_alias": al["channel_alias"],
                    "status": al["status"],
                    "estimated_expires_at": al["estimated_expires_at"],
                },
                row_count=1,
                duration_ms=0.0,
                blocked=False,
                reason=al["status"],
            )

        summary_path = _write_daily_summary(reports_dir, today, results, token_checks)
        return {
            "date": today.isoformat(),
            "results": results,
            "token_checks": token_checks,
            "alerts": alerts,
            "summary_path": str(summary_path),
        }
    finally:
        sq_conn.close()
        engine.dispose()


def _write_daily_summary(
    reports_dir: str | Path,
    today: date,
    results: list[dict[str, Any]],
    token_checks: list[dict[str, Any]],
) -> Path:
    target_dir = Path(reports_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"daily_summary_{today.isoformat()}.md"

    lines = [
        f"# Resumo diário — Channel Analytics ({today.isoformat()})",
        "",
        "## Coleta por canal (PostgreSQL 16)",
        "",
        "| Canal | Status | Vídeos | Linhas Ana. | Lag | Relatório |",
        "| :--- | :---: | :---: | :---: | :--- | :--- |",
    ]
    for r in results:
        if r["status"] == "ok":
            lag_str = ", ".join(f"{k}={v}" for k, v in r.get("lag_counts", {}).items() if v)
            lines.append(
                f"| `{r['channel_alias']}` | OK | {r['videos_total']} | {r['analytics_rows']} | {lag_str} | `{Path(r['report_path']).name}` |"
            )
        elif r["status"] == "error":
            lines.append(f"| `{r['channel_alias']}` | ERRO | — | — | `{r['error']}` | — |")
        else:
            lines.append(f"| `{r['channel_alias']}` | SKIP | — | — | `{r.get('reason', '')}` | — |")

    lines += [
        "",
        "## Saúde / Expiração de tokens OAuth (somente leitura)",
        "",
        "| Canal | Status | Atualizado em | Expira em (est.) | Dias restantes | Comando de reautenticação |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for t in token_checks:
        flag = "ALERTA" if t["alert"] else "OK"
        lines.append(
            f"| `{t['channel_alias']}` | {flag} (`{t['status']}`) | {t['token_updated_at'] or '—'} | {t['estimated_expires_at'] or '—'} | {t['days_remaining']} | `{t['reauth_command']}` |"
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
