"""CLI completo (somente leitura na API do YouTube) do Channel Analytics."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from .auth import create_user, login, verify_session_token
from .collector import auth_channel_readonly, collect_channel
from .config import DEFAULT_DB_PATH, DEFAULT_REPORTS_DIR, load_config
from .daily_job import run_daily_collection
from .database import get_database_url
from .db import (
    add_prediction,
    close_ab_test,
    connect,
    create_ab_test,
    delete_ab_test,
    delete_prediction,
    delete_video_classification,
    evaluate_prediction,
    get_policies,
    list_ab_tests,
    list_audit_log,
    list_predictions,
    set_policy,
    set_video_classification,
    upsert_channel,
)
from .demo import seed_demo_data
from .mcp_server import ReadOnlyMCPServer, serve_stdio
from .reporter import generate_channel_report, write_channel_report
from .reporting import sync_channel_reach
from .token_health import check_all_tokens


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Channel Analytics (multi-canal, somente leitura)")
    parser.add_argument("--config", type=str, default=None, help="Caminho do channels JSON")
    parser.add_argument("--db", type=str, default=str(DEFAULT_DB_PATH), help="Caminho do SQLite local")
    sub = parser.add_subparsers(dest="command", required=True)

    # Coleta & OAuth read-only
    p_collect = sub.add_parser("collect", help="Coleta snapshot diário via YouTube Data/Analytics API")
    p_collect.add_argument("--channel", type=str, default=None, help="Alias do canal (padrão: todos)")
    p_collect.add_argument("--days", type=int, default=30, help="Janela da Analytics API em dias")

    p_auth = sub.add_parser("auth-channel", help="Executa OAuth somente leitura para um canal")
    p_auth.add_argument("--channel", required=True)
    p_auth.add_argument("--port", type=int, default=8089)

    # Classificação CRUD
    p_cls = sub.add_parser("classify", help="Classifica manualmente o formato de um vídeo")
    p_cls.add_argument("--channel", required=True)
    p_cls.add_argument("--video", required=True)
    p_cls.add_argument("--format", required=True, dest="format_label")
    p_cls.add_argument("--packaging", default="")
    p_cls.add_argument("--note", default="")

    p_uncls = sub.add_parser("unclassify", help="Remove classificação manual de um vídeo")
    p_uncls.add_argument("--video", required=True)

    # Previsões CRUD
    p_pred = sub.add_parser("predict", help="Registra previsão/regra para estudo recursivo")
    p_pred.add_argument("--channel", required=True)
    p_pred.add_argument("--video", default=None)
    p_pred.add_argument("--metric", required=True)
    p_pred.add_argument("--target", type=float, required=True)
    p_pred.add_argument("--hypothesis", required=True)
    p_pred.add_argument("--rule", required=True)

    p_preds = sub.add_parser("list-predictions", help="Lista previsões registradas")
    p_preds.add_argument("--channel", default=None)

    p_eval = sub.add_parser("evaluate", help="Fecha previsão com resultado real e ajuste de regra")
    p_eval.add_argument("--id", type=int, required=True)
    p_eval.add_argument("--actual", type=float, required=True)
    p_eval.add_argument("--note", required=True)
    p_eval.add_argument("--adjustment", required=True)

    p_del_pred = sub.add_parser("delete-prediction", help="Remove uma previsão")
    p_del_pred.add_argument("--id", type=int, required=True)

    # A/B Tests CRUD
    p_ab_new = sub.add_parser("ab-create", help="Cria teste A/B entre dois vídeos")
    p_ab_new.add_argument("--channel", required=True)
    p_ab_new.add_argument("--name", required=True)
    p_ab_new.add_argument("--dimension", required=True, help="formato|horario|titulo|thumbnail|duracao")
    p_ab_new.add_argument("--a-label", required=True)
    p_ab_new.add_argument("--a-video", required=True)
    p_ab_new.add_argument("--b-label", required=True)
    p_ab_new.add_argument("--b-video", required=True)
    p_ab_new.add_argument("--hypothesis", required=True)

    p_ab_list = sub.add_parser("ab-list", help="Lista testes A/B")
    p_ab_list.add_argument("--channel", default=None)

    p_ab_close = sub.add_parser("ab-close", help="Fecha um teste A/B")
    p_ab_close.add_argument("--id", type=int, required=True)
    p_ab_close.add_argument("--winner", required=True)
    p_ab_close.add_argument("--conclusion", required=True)

    p_ab_del = sub.add_parser("ab-delete", help="Remove um teste A/B")
    p_ab_del.add_argument("--id", type=int, required=True)

    # Policies & Audit
    sub.add_parser("policy-list", help="Lista políticas ativas")
    p_pol_set = sub.add_parser("policy-set", help="Atualiza política operacional")
    p_pol_set.add_argument("--key", required=True)
    p_pol_set.add_argument("--value-json", required=True)
    p_pol_set.add_argument("--description", required=True)

    p_audit = sub.add_parser("audit-list", help="Lista logs de auditoria")
    p_audit.add_argument("--limit", type=int, default=30)

    # Login / RBAC
    p_uadd = sub.add_parser("user-add", help="Cria ou atualiza usuário local")
    p_uadd.add_argument("--username", required=True)
    p_uadd.add_argument("--role", default="viewer", choices=["admin", "viewer"])
    p_uadd.add_argument("--password", default=None, help="Depreciado: prefira --password-stdin ou prompt interativo")
    p_uadd.add_argument("--password-stdin", action="store_true", help="Lê a senha da stdin")

    p_login = sub.add_parser("login", help="Autentica usuário local e gera token de sessão HMAC")
    p_login.add_argument("--username", required=True)
    p_login.add_argument("--password", default=None, help="Depreciado: prefira --password-stdin ou prompt interativo")
    p_login.add_argument("--password-stdin", action="store_true", help="Lê a senha da stdin")

    p_whoami = sub.add_parser("whoami", help="Valida um token de sessão local")
    p_whoami.add_argument("--token", required=True)

    # Relatório / Status / Demo
    p_rep = sub.add_parser("report", help="Gera relatório Markdown curto por canal")
    p_rep.add_argument("--channel", default=None)
    p_rep.add_argument("--all", action="store_true")
    p_rep.add_argument("--out-dir", default=str(DEFAULT_REPORTS_DIR))
    p_rep.add_argument("--stdout", action="store_true")

    sub.add_parser("sync-channels", help="Sincroniza canais do config para o banco local (inclui planejados)")
    sub.add_parser("status", help="Mostra canais cadastrados e estado do banco local")
    sub.add_parser("seed-demo", help="Popula banco fake para demonstração/portfólio")

    # MCP somente leitura
    p_mcp = sub.add_parser("mcp-serve", help="Inicia servidor MCP somente leitura via stdio")
    p_mcp.add_argument("--actor", default="mcp_stdio")

    p_mcp_call = sub.add_parser("mcp-call", help="Executa localmente uma ferramenta MCP (para inspeção)")
    p_mcp_call.add_argument("--tool", required=True)
    p_mcp_call.add_argument("--args-json", default="{}")

    # Job diário e alerta de expiração OAuth
    p_daily = sub.add_parser("daily-run", help="Coleta diária multi-canal -> PostgreSQL 16 + relatórios + alertas OAuth")
    p_daily.add_argument("--database-url", default=None, help="URL SQLAlchemy (padrão: DATABASE_URL env)")
    p_daily.add_argument("--days", type=int, default=30)
    p_daily.add_argument("--warn-before-days", type=int, default=2)
    p_daily.add_argument("--out-dir", default=str(DEFAULT_REPORTS_DIR))

    p_tok = sub.add_parser("token-alerts", help="Verifica risco de expiração dos tokens OAuth (modo Testing)")
    p_tok.add_argument("--warn-before-days", type=int, default=2)

    p_reach = sub.add_parser("reporting-sync", help="Cria/baixa job channel_reach_basic_a1 (CTR/impressões) no PostgreSQL")
    p_reach.add_argument("--database-url", default=None)
    p_reach.add_argument("--channel", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    conn = connect(args.db)

    try:
        if args.command == "sync-channels":
            for ch in cfg.channels:
                upsert_channel(
                    conn,
                    alias=ch.alias,
                    name=ch.name,
                    handle=ch.handle,
                    niche=ch.niche,
                    tz_name=ch.timezone,
                    status=ch.status,
                )
            conn.commit()
            print(f"[OK] {len(cfg.channels)} canais sincronizados no banco.")
            return 0

        if args.command == "collect":
            targets = [cfg.get_channel(args.channel)] if args.channel else list(cfg.channels)
            errors = 0
            for ch in targets:
                if ch.status == "planned" and not ch.token_file.exists():
                    print(f"[SKIP] {ch.alias}: canal planejado (sem token ainda).")
                    continue
                try:
                    res = collect_channel(
                        conn,
                        ch,
                        days_back=args.days,
                        lag_days_threshold=cfg.lag_days_threshold,
                    )
                    print(
                        f"[OK] {ch.alias}: {res['videos_total']} vídeos | "
                        f"{res['analytics_rows']} linhas Analytics | lag={res['lag_counts']}"
                    )
                except Exception as exc:
                    errors += 1
                    print(f"[ERRO] {ch.alias}: {exc}", file=sys.stderr)
            return 1 if errors else 0

        if args.command == "auth-channel":
            ch = cfg.get_channel(args.channel)
            tok = auth_channel_readonly(ch, port=args.port)
            print(f"[OK] Token somente leitura salvo em: {tok}")
            return 0

        if args.command == "classify":
            cfg.get_channel(args.channel)
            set_video_classification(conn, args.channel, args.video, args.format_label, args.packaging, args.note)
            conn.commit()
            print(f"[OK] {args.channel}/{args.video} -> formato `{args.format_label}`")
            return 0

        if args.command == "unclassify":
            ok = delete_video_classification(conn, args.video)
            conn.commit()
            print(f"[OK] Removido={ok}")
            return 0

        if args.command == "predict":
            cfg.get_channel(args.channel)
            pid = add_prediction(
                conn, args.channel, args.metric, args.target, args.hypothesis, args.rule, video_id=args.video
            )
            conn.commit()
            print(f"[OK] Previsão #{pid} registrada para {args.channel}.")
            return 0

        if args.command == "list-predictions":
            print(json.dumps(list_predictions(conn, args.channel), ensure_ascii=False, indent=2))
            return 0

        if args.command == "evaluate":
            evaluate_prediction(conn, args.id, args.actual, args.note, args.adjustment)
            conn.commit()
            print(f"[OK] Previsão #{args.id} fechada com valor real {args.actual}.")
            return 0

        if args.command == "delete-prediction":
            ok = delete_prediction(conn, args.id)
            conn.commit()
            print(f"[OK] Removido={ok}")
            return 0

        if args.command == "ab-create":
            cfg.get_channel(args.channel)
            tid = create_ab_test(
                conn,
                args.channel,
                args.name,
                args.dimension,
                args.a_label,
                args.a_video,
                args.b_label,
                args.b_video,
                args.hypothesis,
            )
            conn.commit()
            print(f"[OK] Teste A/B #{tid} criado para {args.channel}.")
            return 0

        if args.command == "ab-list":
            print(json.dumps(list_ab_tests(conn, args.channel), ensure_ascii=False, indent=2))
            return 0

        if args.command == "ab-close":
            close_ab_test(conn, args.id, args.winner, args.conclusion)
            conn.commit()
            print(f"[OK] Teste A/B #{args.id} fechado (vencedor: {args.winner}).")
            return 0

        if args.command == "ab-delete":
            ok = delete_ab_test(conn, args.id)
            conn.commit()
            print(f"[OK] Removido={ok}")
            return 0

        if args.command == "policy-list":
            print(json.dumps(get_policies(conn), ensure_ascii=False, indent=2))
            return 0

        if args.command == "policy-set":
            set_policy(conn, args.key, json.loads(args.value_json), args.description)
            conn.commit()
            print(f"[OK] Política `{args.key}` atualizada.")
            return 0

        if args.command == "audit-list":
            print(json.dumps(list_audit_log(conn, args.limit), ensure_ascii=False, indent=2))
            return 0

        if args.command == "user-add":
            if args.password_stdin:
                pw = sys.stdin.readline().rstrip("\r\n")
            elif args.password is not None:
                print("[AVISO] --password expõe a senha no histórico/processos; prefira --password-stdin ou prompt.", file=sys.stderr)
                pw = args.password
            else:
                pw = getpass.getpass("Senha: ")
            create_user(conn, args.username, pw, args.role)
            conn.commit()
            print(f"[OK] Usuário `{args.username}` salvo (role={args.role}).")
            return 0

        if args.command == "login":
            if args.password_stdin:
                pw = sys.stdin.readline().rstrip("\r\n")
            elif args.password is not None:
                print("[AVISO] --password expõe a senha no histórico/processos; prefira --password-stdin ou prompt.", file=sys.stderr)
                pw = args.password
            else:
                pw = getpass.getpass("Senha: ")
            tok = login(conn, args.username, pw)
            if not tok:
                print("[ERRO] Credenciais inválidas.", file=sys.stderr)
                return 1
            print(tok)
            return 0

        if args.command == "whoami":
            payload = verify_session_token(args.token)
            if not payload:
                print("[ERRO] Token inválido ou expirado.", file=sys.stderr)
                return 1
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        if args.command == "report":
            targets = [cfg.get_channel(args.channel)] if args.channel else list(cfg.channels)
            for ch in targets:
                if args.stdout:
                    print(generate_channel_report(conn, ch, cfg.lag_days_threshold, cfg.min_sample_views))
                else:
                    path = write_channel_report(conn, ch, args.out_dir, cfg.lag_days_threshold, cfg.min_sample_views)
                    print(f"[OK] Relatório salvo em: {path}")
            return 0

        if args.command == "status":
            print(f"DB: {Path(args.db).resolve()}")
            for ch in cfg.channels:
                v_cnt = conn.execute(
                    "SELECT COUNT(*) FROM videos WHERE channel_alias = ?", (ch.alias,)
                ).fetchone()[0]
                d_cnt = conn.execute(
                    "SELECT COUNT(DISTINCT snapshot_date) FROM video_data_snapshots WHERE channel_alias = ?",
                    (ch.alias,),
                ).fetchone()[0]
                tok_ok = "OK" if ch.token_file.exists() else "AUSENTE"
                print(
                    f"- {ch.alias} ({ch.handle}) | status={ch.status} | token={tok_ok} | videos={v_cnt} | dias={d_cnt}"
                )
            return 0

        if args.command == "seed-demo":
            seed_demo_data(conn, cfg)
            print(f"[OK] Dados demo gravados em: {Path(args.db).resolve()}")
            return 0

        if args.command == "mcp-serve":
            return serve_stdio(conn, cfg, actor=args.actor)

        if args.command == "mcp-call":
            srv = ReadOnlyMCPServer(conn, cfg, actor="cli_mcp_call")
            res = srv.call_tool(args.tool, json.loads(args.args_json))
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1

        if args.command == "daily-run":
            db_url = get_database_url(args.database_url)
            summary = run_daily_collection(
                cfg=cfg,
                database_url=db_url,
                sqlite_db_path=args.db,
                reports_dir=args.out_dir,
                days_back=args.days,
                warn_before_days=args.warn_before_days,
            )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            has_err = any(r["status"] == "error" for r in summary["results"])
            return 1 if has_err else 0

        if args.command == "token-alerts":
            checks = check_all_tokens(cfg.channels, warn_before_days=args.warn_before_days)
            print(json.dumps(checks, ensure_ascii=False, indent=2))
            return 2 if any(c["alert"] for c in checks) else 0

        if args.command == "reporting-sync":
            from .database import make_engine, session_factory

            db_url = get_database_url(args.database_url)
            engine = make_engine(db_url)
            SL = session_factory(engine)
            targets = [cfg.get_channel(args.channel)] if args.channel else list(cfg.channels)
            out = []
            errors = 0
            with SL() as db:
                for ch in targets:
                    try:
                        out.append(sync_channel_reach(db, ch))
                    except Exception as exc:
                        errors += 1
                        out.append({"channel_alias": ch.alias, "status": "error", "error": f"{type(exc).__name__}: {exc}"})
            engine.dispose()
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 1 if errors else 0
    finally:
        conn.close()

    return 1


if __name__ == "__main__":
    sys.exit(main())
