"""Servidor MCP somente leitura (JSON-RPC 2.0 via stdio) com guardrails rígidos.

Ferramentas expostas (somente leitura, sem SQL livre, sem escrita/publicação):
- list_channels
- get_channel_metrics
- compare_ab_test
- suggest_next_test
- get_policy
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from typing import Any

from .config import AppConfig
from .db import (
    get_ab_test,
    get_policies,
    list_channels_db,
    log_audit,
)
from .reporter import _load_latest_channel_state, _summarize_by_key
from .security import (
    QueryTimeoutError,
    mask_sensitive,
    run_with_timeout,
    sanitize_untrusted_text,
    scan_payload_for_injection,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "channel-analytics-mcp", "version": "1.0.0"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_channels",
        "description": "Lista os canais cadastrados (somente leitura, dados sensíveis mascarados).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_channel_metrics",
        "description": "Retorna métricas do canal e por vídeo separando Data API (tempo real) e Analytics API (consolidado com lag). CTR é sempre NULL quando indisponível na API.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_alias": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "include_private": {"type": "boolean", "default": False},
            },
            "required": ["channel_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "compare_ab_test",
        "description": "Compara variante A vs B de um teste A/B salvo no banco, separando lag, amostra pequena e desempenho real.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "test_id": {"type": "integer", "minimum": 1},
            },
            "required": ["test_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "suggest_next_test",
        "description": "Sugere o próximo teste prático para o canal com base nos snapshots mais recentes, três leituras possíveis e lag pendente.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_alias": {"type": "string"},
            },
            "required": ["channel_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_policy",
        "description": "Retorna as políticas operacionais e limites de segurança do Channel Analytics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
]

ALLOWED_TOOLS = {t["name"] for t in TOOL_DEFINITIONS}


class ReadOnlyMCPServer:
    """Executor determinístico das 5 ferramentas MCP somente leitura."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        cfg: AppConfig,
        actor: str = "mcp_client",
    ) -> None:
        self.conn = conn
        self.cfg = cfg
        self.actor = actor

    def _limits(self) -> tuple[int, float]:
        policies = get_policies(self.conn)
        max_rows = int((policies.get("mcp_max_rows") or {}).get("value", 50))
        timeout_sec = float((policies.get("mcp_timeout_sec") or {}).get("value", 5.0))
        return max(1, min(max_rows, 50)), max(0.5, min(timeout_sec, 30.0))

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if arguments is not None and not isinstance(arguments, dict):
            return {"ok": False, "blocked": True, "error": "Argumentos MCP devem ser um objeto JSON."}
        args = dict(arguments or {})
        start = time.monotonic()
        sanitized_args = json.dumps(mask_sensitive(args), ensure_ascii=False)

        # 1. Allowlist estrita (sem escrita, sem SQL livre, sem upload)
        if name not in ALLOWED_TOOLS:
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=0,
                duration_ms=duration_ms,
                blocked=True,
                reason="tool_not_allowed",
            )
            self.conn.commit()
            return {
                "ok": False,
                "blocked": True,
                "error": f"Ferramenta '{name}' não permitida (MCP estritamente somente leitura).",
            }

        # 2. Detecção de prompt injection / tentativas de SQL ou escrita nos argumentos
        try:
            injection_hit = scan_payload_for_injection(args)
        except ValueError:
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=0,
                duration_ms=duration_ms,
                blocked=True,
                reason="payload_depth_exceeded",
            )
            self.conn.commit()
            return {"ok": False, "blocked": True, "error": "Payload excede a profundidade máxima permitida."}
        if injection_hit:
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=0,
                duration_ms=duration_ms,
                blocked=True,
                reason="prompt_injection_detected",
            )
            self.conn.commit()
            return {
                "ok": False,
                "blocked": True,
                "error": "Entrada bloqueada pela política anti-prompt-injection.",
            }

        max_rows, timeout_sec = self._limits()

        try:
            payload, row_count = run_with_timeout(
                self.conn,
                timeout_sec,
                lambda: self._dispatch(name, args, max_rows),
            )
            masked = mask_sensitive(payload)
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=row_count,
                duration_ms=duration_ms,
                blocked=False,
                reason="",
            )
            self.conn.commit()
            return {"ok": True, "data": masked, "row_count": row_count, "max_rows": max_rows}
        except QueryTimeoutError as exc:
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=0,
                duration_ms=duration_ms,
                blocked=True,
                reason="query_timeout",
            )
            self.conn.commit()
            return {"ok": False, "blocked": True, "error": str(exc)}
        except (KeyError, ValueError, TypeError) as exc:
            duration_ms = (time.monotonic() - start) * 1000.0
            log_audit(
                self.conn,
                self.actor,
                f"mcp:{name}",
                sanitized_args,
                row_count=0,
                duration_ms=duration_ms,
                blocked=False,
                reason=f"invalid_request:{type(exc).__name__}",
            )
            self.conn.commit()
            return {"ok": False, "error": str(exc)}

    def _dispatch(self, name: str, args: dict[str, Any], max_rows: int) -> tuple[dict[str, Any], int]:
        if name == "list_channels":
            limit = max(1, min(int(args.get("limit", 20)), max_rows))
            db_channels = {c["alias"]: c for c in list_channels_db(self.conn, limit=limit)}
            snap_aliases = {
                r["channel_alias"]
                for r in self.conn.execute(
                    "SELECT DISTINCT channel_alias FROM channel_daily_snapshots"
                ).fetchall()
            }
            items: list[dict[str, Any]] = []
            for ch in self.cfg.channels[:limit]:
                row = db_channels.get(ch.alias)
                items.append(
                    {
                        "alias": ch.alias,
                        "name": ch.name,
                        "handle": ch.handle,
                        "niche": ch.niche,
                        "status": (row or {}).get("status", ch.status),
                        "has_snapshots": ch.alias in snap_aliases,
                    }
                )
            return {"channels": items}, len(items)

        if name == "get_channel_metrics":
            alias = str(args.get("channel_alias", "")).strip()
            if not alias:
                raise ValueError("channel_alias obrigatório.")
            if alias not in {ch.alias for ch in self.cfg.channels}:
                raise KeyError(f"Canal '{alias}' não autorizado ou fora da configuração ativa.")
            limit = max(1, min(int(args.get("limit", 20)), max_rows))
            include_private = bool(args.get("include_private", False))
            state = _load_latest_channel_state(
                self.conn, alias, self.cfg.lag_days_threshold, self.cfg.min_sample_views
            )
            if not state["data_channel"]:
                return {"channel_alias": alias, "has_snapshots": False, "videos": []}, 0

            videos_src = (
                state["videos"]
                if include_private
                else [v for v in state["videos"] if v["privacy_status"] == "public"]
            )
            videos_out: list[dict[str, Any]] = []
            flagged_count = 0
            for v in videos_src[:limit]:
                safe_title, flagged = sanitize_untrusted_text(v["title"])
                if flagged:
                    flagged_count += 1
                videos_out.append(
                    {
                        "video_id": v["video_id"],
                        "title": safe_title,
                        "untrusted_title_flagged": flagged,
                        "format_label": v["format_label"],
                        "published_date_local": v["published_date_local"],
                        "published_slot": v["published_slot"],
                        "duration_sec": v["duration_sec"],
                        "privacy_status": v["privacy_status"],
                        "data_api_views": v["data_views"],
                        "analytics_api_views": v["ana_views"],
                        "avg_view_duration_sec": v["avg_view_duration_sec"],
                        "avg_view_percentage": v["avg_view_percentage"],
                        "subs_per_1k": round(v["subs_per_1k"], 2) if v["subs_per_1k"] is not None else None,
                        "ctr": v["ctr"],
                        "impressions": v["impressions"],
                        "lag_status": v["lag_status"],
                        "root_cause": v["root_cause"],
                    }
                )
            return {
                "channel_alias": alias,
                "data_channel": state["data_channel"],
                "analytics_channel": state["analytics_channel"],
                "ctr_status": "indisponivel_via_api_v2_padrao",
                "flagged_untrusted_titles": flagged_count,
                "videos": videos_out,
            }, len(videos_out)

        if name == "compare_ab_test":
            test_id = int(args["test_id"])
            test = get_ab_test(self.conn, test_id)
            if not test:
                raise KeyError(f"Teste A/B #{test_id} não encontrado.")
            if test["channel_alias"] not in {ch.alias for ch in self.cfg.channels}:
                raise KeyError(f"Canal '{test['channel_alias']}' não autorizado ou fora da configuração ativa.")
            state = _load_latest_channel_state(
                self.conn, test["channel_alias"], self.cfg.lag_days_threshold, self.cfg.min_sample_views
            )
            by_id = {v["video_id"]: v for v in state["videos"]}
            va = by_id.get(test["variant_a_video_id"])
            vb = by_id.get(test["variant_b_video_id"])

            def _pack(label: str, vid: str, v: dict[str, Any] | None) -> dict[str, Any]:
                if not v:
                    return {"label": label, "video_id": vid, "found": False}
                safe_title, flagged = sanitize_untrusted_text(v["title"])
                return {
                    "label": label,
                    "video_id": vid,
                    "found": True,
                    "title": safe_title,
                    "untrusted_title_flagged": flagged,
                    "data_api_views": v["data_views"],
                    "analytics_api_views": v["ana_views"],
                    "avg_view_percentage": v["avg_view_percentage"],
                    "subs_per_1k": round(v["subs_per_1k"], 2) if v["subs_per_1k"] is not None else None,
                    "lag_status": v["lag_status"],
                    "root_cause": v["root_cause"],
                }

            pa = _pack(test["variant_a_label"], test["variant_a_video_id"], va)
            pb = _pack(test["variant_b_label"], test["variant_b_video_id"], vb)
            can_decide = bool(
                va and vb and va["root_cause"] == "desempenho_real" and vb["root_cause"] == "desempenho_real"
            )
            verdict = "inconclusivo_lag_ou_amostra"
            if can_decide:
                if va["data_views"] > vb["data_views"]:
                    verdict = f"variante_a_lider_alcance ({test['variant_a_label']})"
                elif vb["data_views"] > va["data_views"]:
                    verdict = f"variante_b_lider_alcance ({test['variant_b_label']})"
                else:
                    verdict = "empate_alcance"
            return {
                "test_id": test_id,
                "channel_alias": test["channel_alias"],
                "name": test["name"],
                "dimension": test["dimension"],
                "hypothesis": sanitize_untrusted_text(test["hypothesis"])[0],
                "status": test["status"],
                "variant_a": pa,
                "variant_b": pb,
                "can_decide_conclusively": can_decide,
                "verdict": verdict,
            }, 2

        if name == "suggest_next_test":
            alias = str(args.get("channel_alias", "")).strip()
            if alias not in {ch.alias for ch in self.cfg.channels}:
                raise KeyError(f"Canal '{alias}' não autorizado ou fora da configuração ativa.")
            state = _load_latest_channel_state(
                self.conn, alias, self.cfg.lag_days_threshold, self.cfg.min_sample_views
            )
            public_videos = [v for v in state["videos"] if v["privacy_status"] == "public"]
            if not public_videos:
                return {
                    "channel_alias": alias,
                    "recommendation": "coletar_dados_apos_publicar",
                    "reason": "Sem vídeos públicos coletados.",
                    "readings": [],
                }, 0
            fmts = _summarize_by_key(public_videos, "format_label")
            slots = _summarize_by_key(public_videos, "published_slot")
            lag_count = sum(1 for v in public_videos if v["lag_status"] in ("lag_total", "lag_parcial"))
            unclassified = sum(1 for v in public_videos if v["format_label"] == "nao_classificado")
            top = public_videos[0]
            top_title, _ = sanitize_untrusted_text(top["title"])
            return {
                "channel_alias": alias,
                "public_videos": len(public_videos),
                "lag_pending_videos": lag_count,
                "unclassified_videos": unclassified,
                "best_slot": slots[0]["label"] if slots else None,
                "top_format_by_median_views": fmts[0]["label"] if fmts else None,
                "recommendation": (
                    f"Testar `{fmts[0]['label']}` em `{slots[0]['label']}` mantendo duração fixa e re-coletar em 48-72h."
                    if (fmts and slots)
                    else "Classificar vídeos e re-coletar."
                ),
                "readings": [
                    f"Desempenho real: '{top_title}' lidera com {top['data_views']} views Data API.",
                    f"Lag/maturação: {lag_count} vídeo(s) ainda pendentes no Analytics API.",
                    f"Amostra/horário: n={len(public_videos)} vídeos; horário pode explicar parte da variância.",
                ],
            }, 1

        if name == "get_policy":
            policies = get_policies(self.conn)
            key = args.get("key")
            if key:
                if key not in policies:
                    raise KeyError(f"Política '{key}' não encontrada.")
                return {"policy": {key: policies[key]}}, 1
            return {"policies": policies}, len(policies)

        raise KeyError(f"Ferramenta desconhecida: {name}")

    def handle_jsonrpc(self, req: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(req, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Requisição deve ser objeto JSON."}}
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "params deve ser objeto JSON."}}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "serverInfo": SERVER_INFO,
                    "capabilities": {"tools": {}},
                },
            }
        if method == "notifications/initialized":
            return None
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
        if method == "tools/call":
            t_name = str(params.get("name", ""))
            t_args = params.get("arguments")
            if t_args is None:
                t_args = {}
            if not isinstance(t_args, dict):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "arguments deve ser objeto JSON."}}
            res = self.call_tool(t_name, t_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": not res.get("ok", False),
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Método não suportado: {method}"},
        }


def serve_stdio(conn: sqlite3.Connection, cfg: AppConfig, actor: str = "mcp_stdio") -> int:
    server = ReadOnlyMCPServer(conn, cfg, actor=actor)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido"}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = server.handle_jsonrpc(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
