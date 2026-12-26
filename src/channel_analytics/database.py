"""Engine SQLAlchemy 2.x (PostgreSQL em produção via DATABASE_URL, SQLite em dev/testes)."""

from __future__ import annotations

import json
import os
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import DEFAULT_DB_PATH
from .db import now_iso
from .models import Base, Policy

DEFAULT_POLICIES = [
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
    ("mcp_max_rows", 50, "Limite máximo de linhas retornadas por qualquer ferramenta MCP."),
    ("mcp_timeout_sec", 5.0, "Tempo máximo (segundos) de execução para consultas MCP."),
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


def get_database_url(override_url: str | None = None) -> str:
    if override_url:
        return override_url
    env_url = os.environ.get("DATABASE_URL")
    if env_url:
        return env_url
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"


def make_engine(database_url: str | None = None) -> Engine:
    url = get_database_url(database_url)
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.close()
    return engine


def seed_policies(session: Session) -> None:
    ts = now_iso()
    for key, val, desc in DEFAULT_POLICIES:
        if session.get(Policy, key) is None:
            session.add(
                Policy(
                    key=key,
                    value_json=json.dumps(val, ensure_ascii=False),
                    description=desc,
                    updated_at=ts,
                )
            )
    session.commit()


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with SessionLocal() as session:
        seed_policies(session)


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def db_dependency(factory: sessionmaker[Session]):
    def _get_db() -> Generator[Session, None, None]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    return _get_db


def sqlite_path_from_url(url: str) -> Path | None:
    if not url.startswith("sqlite:///"):
        return None
    return Path(url.removeprefix("sqlite:///"))
