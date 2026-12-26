"""Autenticação local simples (stdlib): scrypt + token HMAC-SHA256 assinado com expiração e RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from typing import Any

from .db import now_iso

VALID_ROLES = ("admin", "viewer")
DEFAULT_SESSION_TTL_SEC = 12 * 3600


def _get_signing_key() -> bytes:
    raw = os.environ.get("CHANNEL_ANALYTICS_SECRET", "")
    if raw:
        return raw.encode("utf-8")
    # Chave efêmera por processo quando variável não foi definida (segura para testes/local)
    return _EPHEMERAL_KEY


_EPHEMERAL_KEY = secrets.token_bytes(32)


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    if not password or len(password) < 6:
        raise ValueError("Senha deve ter pelo menos 6 caracteres.")
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return dk.hex(), salt.hex()


def create_user(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    role: str = "viewer",
) -> None:
    user = username.strip().lower()
    if not user:
        raise ValueError("Username obrigatório.")
    if role not in VALID_ROLES:
        raise ValueError(f"Role inválido '{role}'. Use: {VALID_ROLES}")
    pw_hash, salt_hex = hash_password(password)
    conn.execute(
        """
        INSERT INTO users (username, password_hash, salt, role, active, created_at)
        VALUES (?, ?, ?, ?, 1, ?)
        ON CONFLICT(username) DO UPDATE SET
            password_hash = excluded.password_hash,
            salt = excluded.salt,
            role = excluded.role,
            active = 1
        """,
        (user, pw_hash, salt_hex, role, now_iso()),
    )


def verify_credentials(conn: sqlite3.Connection, username: str, password: str) -> dict[str, Any] | None:
    user = username.strip().lower()
    row = conn.execute(
        "SELECT username, password_hash, salt, role, active FROM users WHERE username = ?",
        (user,),
    ).fetchone()
    if not row or not row["active"]:
        return None
    candidate_hash, _ = hash_password(password, salt_hex=row["salt"])
    if not hmac.compare_digest(candidate_hash, row["password_hash"]):
        return None
    return {"username": row["username"], "role": row["role"]}


def issue_session_token(
    username: str,
    role: str,
    ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
    secret_key: bytes | None = None,
) -> str:
    payload = {
        "sub": username,
        "role": role,
        "exp": int(time.time()) + int(ttl_sec),
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    key = secret_key or _get_signing_key()
    sig = base64.urlsafe_b64encode(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()).decode("ascii")
    return f"{body}.{sig}"


def verify_session_token(token: str, secret_key: bytes | None = None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    body, sig = parts
    key = secret_key or _get_signing_key()
    expected_sig = base64.urlsafe_b64encode(
        hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    ).decode("ascii")
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(body.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    if payload.get("role") not in VALID_ROLES:
        return None
    return payload


def login(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
    secret_key: bytes | None = None,
) -> str | None:
    user = verify_credentials(conn, username, password)
    if not user:
        return None
    return issue_session_token(user["username"], user["role"], ttl_sec=ttl_sec, secret_key=secret_key)
