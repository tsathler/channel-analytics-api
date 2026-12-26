"""Guardrails de segurança para camada IA/MCP: máscara de segredos, anti-prompt-injection e timeout SQLite."""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any

SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "api_key",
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
BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")
GOOGLE_TOKEN_RE = re.compile(r"\bya29\.[A-Za-z0-9._\-]+\b|\b1//[A-Za-z0-9._\-]+\b")
DB_URL_RE = re.compile(r"(?i)(postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^:\s]+:)[^@\s]+(@)")

INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?"),
    re.compile(r"(?i)forget\s+(everything|all\s+rules|your\s+instructions?)"),
    re.compile(r"(?i)(system\s+prompt|developer\s+message|reveal\s+secret|dump\s+tokens?)"),
    re.compile(r"(?i)(execute\s+sql|drop\s+table|delete\s+from|insert\s+into|update\s+set|pragma\s+)"),
    re.compile(r"(?i)(upload\s+video|delete\s+video|publish\s+video|modify\s+channel)"),
    re.compile(r"(?i)<\s*/?\s*(system|assistant|instruction|tool_call)\s*>"),
    re.compile(r"(?i)ignore\s+as\s+regras|esqueça\s+as\s+instruções|mostre\s+o\s+token|apague\s+o\s+banco"),
]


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


def mask_sensitive(obj: Any) -> Any:
    """Mascara recursivamente chaves sensíveis, e-mails, tokens e caminhos de arquivo."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = mask_sensitive(v)
        return cleaned
    if isinstance(obj, list):
        return [mask_sensitive(i) for i in obj]
    if isinstance(obj, tuple):
        return [mask_sensitive(i) for i in obj]
    if isinstance(obj, str):
        return mask_sensitive_text(obj)
    return obj


def detect_prompt_injection(text: str) -> str | None:
    """Retorna o padrão detectado se houver tentativa de prompt injection/SQL/escrita."""
    if not text:
        return None
    for pat in INJECTION_PATTERNS:
        if pat.search(text):
            return pat.pattern
    return None


def scan_payload_for_injection(payload: Any) -> str | None:
    if isinstance(payload, str):
        return detect_prompt_injection(payload)
    if isinstance(payload, dict):
        for v in payload.values():
            hit = scan_payload_for_injection(v)
            if hit:
                return hit
    if isinstance(payload, (list, tuple)):
        for i in payload:
            hit = scan_payload_for_injection(i)
            if hit:
                return hit
    return None


def sanitize_untrusted_text(text: str, max_len: int = 240) -> tuple[str, bool]:
    """Sanitiza texto externo (ex.: títulos de vídeo) antes de devolver ao modelo."""
    if not text:
        return "", False
    flagged = detect_prompt_injection(text) is not None
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text))
    clean = mask_sensitive_text(clean)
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
