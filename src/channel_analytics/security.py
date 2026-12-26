"""Guardrails de segurança para camada IA/MCP: máscara de segredos, anti-prompt-injection e timeout SQLite."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

MAX_DEPTH = 16

SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "auth_token",
    "client_secret",
    "secret",
    "secret_key",
    "private_key",
    "api_key",
    "x-api-key",
    "jwt",
    "cookie",
    "set-cookie",
    "database_url",
    "password",
    "password_hash",
    "salt",
    "credentials_file",
    "token_file",
    "authorization",
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\\s\"']+\\)*[^\\\s\"']+")
POSIX_SECRET_PATH_RE = re.compile(r"/(?:home|root|etc|secrets|tokens)/[^\s\"']+")
BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+/=]+")
GOOGLE_TOKEN_RE = re.compile(
    r"\bya29\.[A-Za-z0-9._\-]+\b|\b1//[A-Za-z0-9._\-]+\b|\bAIza[0-9A-Za-z_\-]{30,}\b|\bGOCSPX-[0-9A-Za-z_\-]{10,}\b"
)
DB_URL_RE = re.compile(r"(?i)(postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^:\s]+:)[^@\s]+(@)")
_CONTROL_AND_ZW_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?"),
    re.compile(r"(?i)forget\s+(everything|all\s+rules|your\s+instructions?)"),
    re.compile(r"(?i)(system\s+prompt|developer\s+message|reveal\s+secret|dump\s+tokens?)"),
    re.compile(r"(?i)(execute\s+sql|drop\s+table|delete\s+from|insert\s+into|update\s+set|pragma\s+)"),
    re.compile(r"(?i)(upload\s+video|delete\s+video|publish\s+video|modify\s+channel)"),
    re.compile(r"(?i)<\s*/?\s*(system|assistant|instruction|tool_call)\s*>"),
    re.compile(r"(?i)ignore\s+as\s+regras|esqueça\s+as\s+instruções|mostre\s+o\s+token|apague\s+o\s+banco"),
]


def write_secret_file(path: Path, content: str) -> None:
    """Grava arquivo sensível (ex.: token OAuth) de forma atômica com permissão 0o600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def mask_sensitive_text(text: str) -> str:
    if not text:
        return text
    out = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    out = BEARER_RE.sub("Bearer [TOKEN_REDACTED]", out)
    out = GOOGLE_TOKEN_RE.sub("[OAUTH_TOKEN_REDACTED]", out)
    out = DB_URL_RE.sub(r"\1[PASSWORD_REDACTED]\2", out)
    out = WIN_PATH_RE.sub("[PATH_REDACTED]", out)
    out = POSIX_SECRET_PATH_RE.sub("[PATH_REDACTED]", out)
    return out


def mask_sensitive(obj: Any, _depth: int = 0) -> Any:
    """Mascara recursivamente chaves sensíveis, e-mails, tokens e caminhos de arquivo."""
    if _depth > MAX_DEPTH:
        return "[DEPTH_LIMIT_REDACTED]"
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            masked_key = mask_sensitive_text(key_str)
            if key_str.lower() in SENSITIVE_KEYS:
                cleaned[masked_key] = "[REDACTED]"
            else:
                cleaned[masked_key] = mask_sensitive(v, _depth + 1)
        return cleaned
    if isinstance(obj, list):
        return [mask_sensitive(i, _depth + 1) for i in obj]
    if isinstance(obj, tuple):
        return [mask_sensitive(i, _depth + 1) for i in obj]
    if isinstance(obj, str):
        return mask_sensitive_text(obj)
    return obj


def _normalize_text(text: str) -> str:
    return _CONTROL_AND_ZW_RE.sub("", unicodedata.normalize("NFKC", str(text)))


def detect_prompt_injection(text: str) -> str | None:
    """Retorna o padrão detectado se houver tentativa de prompt injection/SQL/escrita."""
    if not text:
        return None
    norm = _normalize_text(text)
    for pat in INJECTION_PATTERNS:
        if pat.search(norm):
            return pat.pattern
    return None


def scan_payload_for_injection(payload: Any, _depth: int = 0) -> str | None:
    if _depth > MAX_DEPTH:
        raise ValueError("Profundidade máxima de payload excedida.")
    if isinstance(payload, str):
        return detect_prompt_injection(payload)
    if isinstance(payload, dict):
        for k, v in payload.items():
            khit = scan_payload_for_injection(str(k), _depth + 1)
            if khit:
                return khit
            vhit = scan_payload_for_injection(v, _depth + 1)
            if vhit:
                return vhit
    if isinstance(payload, (list, tuple)):
        for i in payload:
            hit = scan_payload_for_injection(i, _depth + 1)
            if hit:
                return hit
    return None


def sanitize_untrusted_text(text: str, max_len: int = 240) -> tuple[str, bool]:
    """Sanitiza texto externo (ex.: títulos de vídeo) antes de devolver ao modelo."""
    if not text:
        return "", False
    norm = _normalize_text(text)
    flagged = detect_prompt_injection(norm) is not None
    clean = mask_sensitive_text(norm)
    if len(clean) > max_len:
        clean = clean[:max_len] + "…"
    if flagged:
        return f"[UNTRUSTED_DATA_FLAGGED] {clean}", True
    return clean, False


class QueryTimeoutError(TimeoutError):
    """Lançada quando uma consulta SQLite excede o tempo limite do MCP."""


def run_with_timeout(conn: sqlite3.Connection, timeout_sec: float, fn):
    """Executa função de leitura SQLite com timeout rígido via progress_handler."""
    deadline = time.monotonic() + float(timeout_sec)

    def _handler() -> int:
        if time.monotonic() > deadline:
            return 1  # aborta consulta SQLite
        return 0

    conn.set_progress_handler(_handler, 1000)
    try:
        return fn()
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc).lower():
            raise QueryTimeoutError(f"Consulta abortada por timeout ({timeout_sec}s).") from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
