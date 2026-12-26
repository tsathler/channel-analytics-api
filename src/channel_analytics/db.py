"""Banco SQLite local com histórico diário, CRUD completo, A/B tests, políticas, auth e auditoria."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    alias TEXT PRIMARY KEY,
    youtube_channel_id TEXT,
    name TEXT NOT NULL,
    handle TEXT NOT NULL,
    niche TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    timezone TEXT DEFAULT 'America/Sao_Paulo',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
    video_id TEXT PRIMARY KEY,
    channel_alias TEXT NOT NULL,
    title TEXT NOT NULL,
    description_len INTEGER DEFAULT 0,
    thumbnail_url TEXT DEFAULT '',
    published_at_utc TEXT NOT NULL,
    published_date_local TEXT NOT NULL,
    published_hour_local INTEGER NOT NULL,
    published_slot TEXT NOT NULL,
    duration_sec INTEGER NOT NULL,
    is_short INTEGER NOT NULL DEFAULT 0,
    privacy_status TEXT NOT NULL DEFAULT 'public',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (channel_alias) REFERENCES channels(alias)
);

CREATE TABLE IF NOT EXISTS channel_daily_snapshots (
    snapshot_date TEXT NOT NULL,
    channel_alias TEXT NOT NULL,
    source TEXT NOT NULL,
    window_start TEXT,
    window_end TEXT,
    views INTEGER,
    subscribers INTEGER,
    video_count INTEGER,
    estimated_minutes_watched REAL,
    avg_view_duration_sec REAL,
    subscribers_gained INTEGER,
    subscribers_lost INTEGER,
    likes INTEGER,
    comments INTEGER,
    shares INTEGER,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, channel_alias, source)
);

CREATE TABLE IF NOT EXISTS video_data_snapshots (
    snapshot_date TEXT NOT NULL,
    video_id TEXT NOT NULL,
    channel_alias TEXT NOT NULL,
    views INTEGER NOT NULL,
    likes INTEGER NOT NULL,
    comments INTEGER NOT NULL,
    privacy_status TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, video_id)
);

CREATE TABLE IF NOT EXISTS video_analytics_snapshots (
    snapshot_date TEXT NOT NULL,
    video_id TEXT NOT NULL,
    channel_alias TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    views INTEGER NOT NULL,
    estimated_minutes_watched REAL NOT NULL,
    avg_view_duration_sec REAL NOT NULL,
    avg_view_percentage REAL NOT NULL,
    subscribers_gained INTEGER NOT NULL,
    subscribers_lost INTEGER NOT NULL,
    likes INTEGER NOT NULL,
    comments INTEGER NOT NULL,
    shares INTEGER NOT NULL,
    impressions INTEGER,
    ctr REAL,
    lag_status TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, video_id, window_start, window_end)
);

CREATE TABLE IF NOT EXISTS video_classifications (
    video_id TEXT PRIMARY KEY,
    channel_alias TEXT NOT NULL,
    format_label TEXT NOT NULL,
    packaging_tag TEXT DEFAULT '',
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (video_id) REFERENCES videos(video_id)
);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_alias TEXT NOT NULL,
    video_id TEXT,
    created_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    target_value REAL NOT NULL,
    hypothesis TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    actual_value REAL,
    outcome_note TEXT,
    rule_adjustment TEXT,
    evaluated_date TEXT
);

CREATE TABLE IF NOT EXISTS ab_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_alias TEXT NOT NULL,
    name TEXT NOT NULL,
    dimension TEXT NOT NULL,
    variant_a_label TEXT NOT NULL,
    variant_a_video_id TEXT NOT NULL,
    variant_b_label TEXT NOT NULL,
    variant_b_video_id TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    winner TEXT,
    conclusion TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policies (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    description TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    params_sanitized TEXT NOT NULL,
    row_count INTEGER DEFAULT 0,
    duration_ms REAL DEFAULT 0.0,
    blocked INTEGER NOT NULL DEFAULT 0,
    reason TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_alias);
CREATE INDEX IF NOT EXISTS idx_data_snap_channel_date ON video_data_snapshots(channel_alias, snapshot_date);
CREATE INDEX IF NOT EXISTS idx_analytics_snap_channel_date ON video_analytics_snapshots(channel_alias, snapshot_date);
CREATE INDEX IF NOT EXISTS idx_predictions_channel ON predictions(channel_alias, status);
CREATE INDEX IF NOT EXISTS idx_ab_tests_channel ON ab_tests(channel_alias);
CREATE INDEX IF NOT EXISTS idx_audit_log_ts ON audit_log(timestamp);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(channels)").fetchall()}
    if "status" not in cols:
        conn.execute("ALTER TABLE channels ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")


def _seed_default_policies(conn: sqlite3.Connection) -> None:
    defaults = [
        (
            "readonly_mode",
            True,
            "Ferramenta opera estritamente em modo somente leitura (sem upload, edição ou publicação).",
        ),
        (
            "lag_days_threshold",
            3,
            "Janela em dias para classificar atraso de consolidação da YouTube Analytics API como lag_total.",
        ),
        (
            "min_sample_views",
            3000,
            "Mínimo de views consolidadas no Analytics para considerar uma leitura como desempenho_real.",
        ),
        (
            "mcp_max_rows",
            50,
            "Limite máximo de linhas retornadas por qualquer ferramenta MCP.",
        ),
        (
            "mcp_timeout_sec",
            5.0,
            "Tempo máximo (segundos) de execução para consultas MCP no SQLite.",
        ),
        (
            "ctr_policy",
            "api_null_never_estimate",
            "CTR e impressões indisponíveis na Analytics API v2 padrão devem ficar NULL e nunca ser estimados.",
        ),
        (
            "data_boundary",
            "internal_only_portfolio_uses_fake",
            "Dados reais permanecem internos/gitignored; portfólio usa exclusivamente banco demo/fake.",
        ),
    ]
    for key, val, desc in defaults:
        conn.execute(
            """
            INSERT OR IGNORE INTO policies (key, value_json, description, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (key, json.dumps(val, ensure_ascii=False), desc, now_iso()),
        )


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA)
    _ensure_migrations(conn)
    _seed_default_policies(conn)
    conn.commit()
    return conn


# ---------- Channels CRUD ----------

def upsert_channel(
    conn: sqlite3.Connection,
    alias: str,
    name: str,
    handle: str,
    niche: str = "",
    tz_name: str = "America/Sao_Paulo",
    youtube_channel_id: str | None = None,
    status: str = "active",
) -> None:
    conn.execute(
        """
        INSERT INTO channels (alias, youtube_channel_id, name, handle, niche, status, timezone, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(alias) DO UPDATE SET
            youtube_channel_id = COALESCE(excluded.youtube_channel_id, channels.youtube_channel_id),
            name = excluded.name,
            handle = excluded.handle,
            niche = excluded.niche,
            status = excluded.status,
            timezone = excluded.timezone,
            updated_at = excluded.updated_at
        """,
        (alias, youtube_channel_id, name, handle, niche, status, tz_name, now_iso()),
    )


def list_channels_db(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT alias, youtube_channel_id, name, handle, niche, status, timezone, updated_at "
        "FROM channels ORDER BY alias LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def delete_channel_db(conn: sqlite3.Connection, alias: str) -> bool:
    cur = conn.execute("DELETE FROM channels WHERE alias = ?", (alias,))
    return cur.rowcount > 0


# ---------- Videos & Snapshots ----------

def upsert_video(conn: sqlite3.Connection, video: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO videos (
            video_id, channel_alias, title, description_len, thumbnail_url,
            published_at_utc, published_date_local, published_hour_local,
            published_slot, duration_sec, is_short, privacy_status, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            title = excluded.title,
            description_len = excluded.description_len,
            thumbnail_url = excluded.thumbnail_url,
            published_at_utc = excluded.published_at_utc,
            published_date_local = excluded.published_date_local,
            published_hour_local = excluded.published_hour_local,
            published_slot = excluded.published_slot,
            duration_sec = excluded.duration_sec,
            is_short = excluded.is_short,
            privacy_status = excluded.privacy_status,
            updated_at = excluded.updated_at
        """,
        (
            video["video_id"],
            video["channel_alias"],
            video["title"],
            video.get("description_len", 0),
            video.get("thumbnail_url", ""),
            video["published_at_utc"],
            video["published_date_local"],
            video["published_hour_local"],
            video["published_slot"],
            video["duration_sec"],
            1 if video.get("is_short") else 0,
            video.get("privacy_status", "public"),
            now_iso(),
        ),
    )


def upsert_channel_daily_snapshot(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO channel_daily_snapshots (
            snapshot_date, channel_alias, source, window_start, window_end,
            views, subscribers, video_count, estimated_minutes_watched,
            avg_view_duration_sec, subscribers_gained, subscribers_lost,
            likes, comments, shares, collected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(snapshot_date, channel_alias, source) DO UPDATE SET
            window_start = excluded.window_start,
            window_end = excluded.window_end,
            views = excluded.views,
            subscribers = excluded.subscribers,
            video_count = excluded.video_count,
            estimated_minutes_watched = excluded.estimated_minutes_watched,
            avg_view_duration_sec = excluded.avg_view_duration_sec,
            subscribers_gained = excluded.subscribers_gained,
            subscribers_lost = excluded.subscribers_lost,
            likes = excluded.likes,
            comments = excluded.comments,
            shares = excluded.shares,
            collected_at = excluded.collected_at
        """,
        (
            row["snapshot_date"],
            row["channel_alias"],
            row["source"],
            row.get("window_start"),
            row.get("window_end"),
            row.get("views"),
            row.get("subscribers"),
            row.get("video_count"),
            row.get("estimated_minutes_watched"),
            row.get("avg_view_duration_sec"),
            row.get("subscribers_gained"),
            row.get("subscribers_lost"),
            row.get("likes"),
            row.get("comments"),
            row.get("shares"),
            now_iso(),
        ),
    )


def upsert_video_data_snapshot(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO video_data_snapshots (
            snapshot_date, video_id, channel_alias, views, likes, comments, privacy_status, collected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(snapshot_date, video_id) DO UPDATE SET
            views = excluded.views,
            likes = excluded.likes,
            comments = excluded.comments,
            privacy_status = excluded.privacy_status,
            collected_at = excluded.collected_at
        """,
        (
            row["snapshot_date"],
            row["video_id"],
            row["channel_alias"],
            int(row["views"]),
            int(row["likes"]),
            int(row["comments"]),
            row["privacy_status"],
            now_iso(),
        ),
    )


def upsert_video_analytics_snapshot(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO video_analytics_snapshots (
            snapshot_date, video_id, channel_alias, window_start, window_end,
            views, estimated_minutes_watched, avg_view_duration_sec,
            avg_view_percentage, subscribers_gained, subscribers_lost,
            likes, comments, shares, impressions, ctr, lag_status, collected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(snapshot_date, video_id, window_start, window_end) DO UPDATE SET
            views = excluded.views,
            estimated_minutes_watched = excluded.estimated_minutes_watched,
            avg_view_duration_sec = excluded.avg_view_duration_sec,
            avg_view_percentage = excluded.avg_view_percentage,
            subscribers_gained = excluded.subscribers_gained,
            subscribers_lost = excluded.subscribers_lost,
            likes = excluded.likes,
            comments = excluded.comments,
            shares = excluded.shares,
            impressions = excluded.impressions,
            ctr = excluded.ctr,
            lag_status = excluded.lag_status,
            collected_at = excluded.collected_at
        """,
        (
            row["snapshot_date"],
            row["video_id"],
            row["channel_alias"],
            row["window_start"],
            row["window_end"],
            int(row["views"]),
            float(row["estimated_minutes_watched"]),
            float(row["avg_view_duration_sec"]),
            float(row["avg_view_percentage"]),
            int(row["subscribers_gained"]),
            int(row["subscribers_lost"]),
            int(row["likes"]),
            int(row["comments"]),
            int(row["shares"]),
            row.get("impressions"),
            row.get("ctr"),
            row["lag_status"],
            now_iso(),
        ),
    )


# ---------- Classifications CRUD ----------

def set_video_classification(
    conn: sqlite3.Connection,
    channel_alias: str,
    video_id: str,
    format_label: str,
    packaging_tag: str = "",
    note: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO video_classifications (video_id, channel_alias, format_label, packaging_tag, note, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            format_label = excluded.format_label,
            packaging_tag = excluded.packaging_tag,
            note = excluded.note,
            updated_at = excluded.updated_at
        """,
        (video_id, channel_alias, format_label.strip(), packaging_tag.strip(), note.strip(), now_iso()),
    )


def delete_video_classification(conn: sqlite3.Connection, video_id: str) -> bool:
    cur = conn.execute("DELETE FROM video_classifications WHERE video_id = ?", (video_id,))
    return cur.rowcount > 0


# ---------- Predictions CRUD ----------

def add_prediction(
    conn: sqlite3.Connection,
    channel_alias: str,
    metric: str,
    target_value: float,
    hypothesis: str,
    rule_text: str,
    video_id: str | None = None,
    created_date: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO predictions (channel_alias, video_id, created_date, metric, target_value, hypothesis, rule_text, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
        """,
        (
            channel_alias,
            video_id,
            created_date or datetime.now().date().isoformat(),
            metric.strip(),
            float(target_value),
            hypothesis.strip(),
            rule_text.strip(),
        ),
    )
    return int(cur.lastrowid)


def list_predictions(conn: sqlite3.Connection, channel_alias: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if channel_alias:
        rows = conn.execute(
            "SELECT * FROM predictions WHERE channel_alias = ? ORDER BY id DESC LIMIT ?",
            (channel_alias, int(limit)),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM predictions ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def evaluate_prediction(
    conn: sqlite3.Connection,
    prediction_id: int,
    actual_value: float,
    outcome_note: str,
    rule_adjustment: str,
    status: str = "closed",
    evaluated_date: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE predictions
        SET actual_value = ?, outcome_note = ?, rule_adjustment = ?, status = ?, evaluated_date = ?
        WHERE id = ?
        """,
        (
            float(actual_value),
            outcome_note.strip(),
            rule_adjustment.strip(),
            status,
            evaluated_date or datetime.now().date().isoformat(),
            prediction_id,
        ),
    )


def delete_prediction(conn: sqlite3.Connection, prediction_id: int) -> bool:
    cur = conn.execute("DELETE FROM predictions WHERE id = ?", (prediction_id,))
    return cur.rowcount > 0


# ---------- A/B Tests CRUD ----------

def create_ab_test(
    conn: sqlite3.Connection,
    channel_alias: str,
    name: str,
    dimension: str,
    variant_a_label: str,
    variant_a_video_id: str,
    variant_b_label: str,
    variant_b_video_id: str,
    hypothesis: str,
) -> int:
    ts = now_iso()
    cur = conn.execute(
        """
        INSERT INTO ab_tests (
            channel_alias, name, dimension,
            variant_a_label, variant_a_video_id,
            variant_b_label, variant_b_video_id,
            hypothesis, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
        """,
        (
            channel_alias,
            name.strip(),
            dimension.strip(),
            variant_a_label.strip(),
            variant_a_video_id.strip(),
            variant_b_label.strip(),
            variant_b_video_id.strip(),
            hypothesis.strip(),
            ts,
            ts,
        ),
    )
    return int(cur.lastrowid)


def get_ab_test(conn: sqlite3.Connection, test_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM ab_tests WHERE id = ?", (int(test_id),)).fetchone()
    return dict(row) if row else None


def list_ab_tests(conn: sqlite3.Connection, channel_alias: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if channel_alias:
        rows = conn.execute(
            "SELECT * FROM ab_tests WHERE channel_alias = ? ORDER BY id DESC LIMIT ?",
            (channel_alias, int(limit)),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM ab_tests ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]


def close_ab_test(conn: sqlite3.Connection, test_id: int, winner: str, conclusion: str) -> None:
    conn.execute(
        """
        UPDATE ab_tests SET status = 'closed', winner = ?, conclusion = ?, updated_at = ?
        WHERE id = ?
        """,
        (winner.strip(), conclusion.strip(), now_iso(), int(test_id)),
    )


def delete_ab_test(conn: sqlite3.Connection, test_id: int) -> bool:
    cur = conn.execute("DELETE FROM ab_tests WHERE id = ?", (int(test_id),))
    return cur.rowcount > 0


# ---------- Policies CRUD ----------

def get_policies(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT key, value_json, description, updated_at FROM policies ORDER BY key").fetchall()
    result: dict[str, Any] = {}
    for r in rows:
        result[r["key"]] = {
            "value": json.loads(r["value_json"]),
            "description": r["description"],
            "updated_at": r["updated_at"],
        }
    return result


def set_policy(conn: sqlite3.Connection, key: str, value: Any, description: str) -> None:
    conn.execute(
        """
        INSERT INTO policies (key, value_json, description, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            description = excluded.description,
            updated_at = excluded.updated_at
        """,
        (key.strip(), json.dumps(value, ensure_ascii=False), description.strip(), now_iso()),
    )


# ---------- Audit Log ----------

def log_audit(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    params_sanitized: str,
    row_count: int = 0,
    duration_ms: float = 0.0,
    blocked: bool = False,
    reason: str = "",
) -> int:
    cur = conn.execute(
        """
        INSERT INTO audit_log (timestamp, actor, action, params_sanitized, row_count, duration_ms, blocked, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now_iso(), actor, action, params_sanitized, int(row_count), float(duration_ms), 1 if blocked else 0, reason),
    )
    return int(cur.lastrowid)


def list_audit_log(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(r) for r in rows]
