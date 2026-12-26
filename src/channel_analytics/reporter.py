"""Gerador de relatório curto por canal: decisão pronta, causa raiz, 3 leituras e auditoria rígida."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from statistics import median
from typing import Any

from .collector import detect_lag_status
from .config import ChannelConfig


def _fmt_int(value: int | float | None) -> str:
    if value is None:
        return "—"
    return f"{int(round(value)):,}".replace(",", ".")


def _fmt_float(value: float | None, digits: int = 1, suffix: str = "") -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}".replace(".", ",") + suffix


def classify_root_cause(
    data_views: int,
    analytics_views: int,
    lag_status: str,
    min_sample_views: int,
) -> str:
    """Separa lag de API, amostra pequena e desempenho real."""
    if data_views <= 0:
        return "sem_views"
    if lag_status == "lag_total":
        return "lag"
    if lag_status == "lag_parcial" and analytics_views < min_sample_views:
        return "lag+amostra_pequena"
    if lag_status == "lag_parcial":
        return "lag_parcial"
    if analytics_views < min_sample_views:
        return "amostra_pequena"
    return "desempenho_real"


def _load_latest_channel_state(
    conn: sqlite3.Connection,
    channel_alias: str,
    lag_days_threshold: int,
    min_sample_views: int,
) -> dict[str, Any]:
    ch_row = conn.execute("SELECT * FROM channels WHERE alias = ?", (channel_alias,)).fetchone()
    data_ch = conn.execute(
        """
        SELECT * FROM channel_daily_snapshots
        WHERE channel_alias = ? AND source = 'data_api'
        ORDER BY snapshot_date DESC LIMIT 1
        """,
        (channel_alias,),
    ).fetchone()
    ana_ch = conn.execute(
        """
        SELECT * FROM channel_daily_snapshots
        WHERE channel_alias = ? AND source = 'analytics_api'
        ORDER BY snapshot_date DESC LIMIT 1
        """,
        (channel_alias,),
    ).fetchone()

    latest_data_date = data_ch["snapshot_date"] if data_ch else None
    latest_ana_date = ana_ch["snapshot_date"] if ana_ch else None

    if not latest_data_date:
        return {
            "channel": dict(ch_row) if ch_row else None,
            "data_channel": None,
            "analytics_channel": None,
            "videos": [],
            "predictions": [],
        }

    as_of = date.fromisoformat(latest_data_date)

    rows = conn.execute(
        """
        SELECT
            v.video_id,
            v.title,
            v.published_at_utc,
            v.published_date_local,
            v.published_hour_local,
            v.published_slot,
            v.duration_sec,
            v.is_short,
            v.privacy_status,
            d.views AS data_views,
            d.likes AS data_likes,
            d.comments AS data_comments,
            c.format_label,
            c.packaging_tag,
            c.note AS format_note
        FROM videos v
        JOIN video_data_snapshots d
          ON d.video_id = v.video_id AND d.snapshot_date = ?
        LEFT JOIN video_classifications c
          ON c.video_id = v.video_id
        WHERE v.channel_alias = ?
        ORDER BY d.views DESC
        """,
        (latest_data_date, channel_alias),
    ).fetchall()

    ana_map: dict[str, sqlite3.Row] = {}
    if latest_ana_date:
        ana_rows = conn.execute(
            """
            SELECT * FROM video_analytics_snapshots
            WHERE channel_alias = ? AND snapshot_date = ?
            """,
            (channel_alias, latest_ana_date),
        ).fetchall()
        for r in ana_rows:
            ana_map[r["video_id"]] = r

    videos: list[dict[str, Any]] = []
    for r in rows:
        vid = r["video_id"]
        ana = ana_map.get(vid)
        data_views = int(r["data_views"])
        ana_views = int(ana["views"]) if ana else 0
        lag_status = (
            ana["lag_status"]
            if ana
            else detect_lag_status(data_views, 0, r["published_at_utc"], as_of, lag_days_threshold)
        )
        root_cause = classify_root_cause(data_views, ana_views, lag_status, min_sample_views)
        subs_gained = int(ana["subscribers_gained"]) if ana else None
        subs_lost = int(ana["subscribers_lost"]) if ana else None
        # Não reportar 0 inscritos quando o vídeo está em lag (evita confundir atraso da API com zero conversão)
        subs_per_1k = (
            (subs_gained / ana_views * 1000.0)
            if (ana and ana_views > 0 and subs_gained is not None and lag_status == "consolidado")
            else None
        )
        like_rate = (int(r["data_likes"]) / data_views * 100.0) if data_views > 0 else None

        videos.append(
            {
                "video_id": vid,
                "title": r["title"],
                "published_at_utc": r["published_at_utc"],
                "published_date_local": r["published_date_local"],
                "published_hour_local": int(r["published_hour_local"]),
                "published_slot": r["published_slot"],
                "duration_sec": int(r["duration_sec"]),
                "is_short": bool(r["is_short"]),
                "privacy_status": r["privacy_status"],
                "format_label": r["format_label"] or "nao_classificado",
                "packaging_tag": r["packaging_tag"] or "",
                "data_views": data_views,
                "data_likes": int(r["data_likes"]),
                "data_comments": int(r["data_comments"]),
                "like_rate_pct": like_rate,
                "ana_views": ana_views if ana else None,
                "avg_view_duration_sec": float(ana["avg_view_duration_sec"]) if ana else None,
                "avg_view_percentage": float(ana["avg_view_percentage"]) if ana else None,
                "subscribers_gained": subs_gained,
                "subscribers_lost": subs_lost,
                "subs_per_1k": subs_per_1k,
                "shares": int(ana["shares"]) if ana else None,
                "ctr": ana["ctr"] if ana else None,
                "impressions": ana["impressions"] if ana else None,
                "lag_status": lag_status,
                "root_cause": root_cause,
            }
        )

    preds = [
        dict(p)
        for p in conn.execute(
            "SELECT * FROM predictions WHERE channel_alias = ? ORDER BY id DESC LIMIT 10",
            (channel_alias,),
        ).fetchall()
    ]

    return {
        "channel": dict(ch_row) if ch_row else None,
        "data_channel": dict(data_ch) if data_ch else None,
        "analytics_channel": dict(ana_ch) if ana_ch else None,
        "videos": videos,
        "predictions": preds,
    }


def _summarize_by_key(videos: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in videos:
        groups[str(v[key])].append(v)

    summaries: list[dict[str, Any]] = []
    for label, items in groups.items():
        data_views_list = [i["data_views"] for i in items]
        cons = [i for i in items if i["root_cause"] == "desempenho_real"]
        ret_vals = [i["avg_view_percentage"] for i in cons if i["avg_view_percentage"] is not None]
        subs_vals = [i["subs_per_1k"] for i in cons if i["subs_per_1k"] is not None]
        summaries.append(
            {
                "label": label,
                "count": len(items),
                "consolidated_count": len(cons),
                "total_data_views": sum(data_views_list),
                "median_data_views": median(data_views_list) if data_views_list else 0.0,
                "avg_retention_pct": (sum(ret_vals) / len(ret_vals)) if ret_vals else None,
                "avg_subs_per_1k": (sum(subs_vals) / len(subs_vals)) if subs_vals else None,
            }
        )
    summaries.sort(key=lambda s: s["median_data_views"], reverse=True)
    return summaries


def audit_numbers(state: dict[str, Any]) -> list[str]:
    """Juiz rígido: garante coerência entre soma dos vídeos e snapshot do canal."""
    warnings: list[str] = []
    ana_ch = state.get("analytics_channel")
    public_videos = [v for v in state["videos"] if v["privacy_status"] == "public"]
    data_ch = state.get("data_channel")

    if data_ch and public_videos:
        sum_data = sum(v["data_views"] for v in public_videos)
        ch_views = int(data_ch["views"] or 0)
        if sum_data > 0 and ch_views > 0 and abs(sum_data - ch_views) / max(sum_data, ch_views) > 0.15:
            warnings.append(
                f"Soma de views dos vídeos públicos ({_fmt_int(sum_data)}) difere em >15% do contador total do canal ({_fmt_int(ch_views)}) — comum em picos recentes ou vídeos privados/removidos."
            )

    if ana_ch:
        sum_ana = sum((v["ana_views"] or 0) for v in state["videos"])
        ch_ana_views = int(ana_ch["views"] or 0)
        if ch_ana_views > 0 and sum_ana > 0 and abs(sum_ana - ch_ana_views) > max(50, int(0.05 * ch_ana_views)):
            warnings.append(
                f"Soma de views Analytics por vídeo ({_fmt_int(sum_ana)}) difere do total agregado do canal ({_fmt_int(ch_ana_views)})."
            )

    missing_ctr = sum(1 for v in public_videos if v["ctr"] is None)
    if public_videos and missing_ctr == len(public_videos):
        warnings.append("CTR/impressões indisponíveis via YouTube Analytics API v2 padrão — mantidos como NULL (não estimados).")
    return warnings


def _build_decisions(
    public_videos: list[dict[str, Any]],
    fmt_summaries: list[dict[str, Any]],
    slot_summaries: list[dict[str, Any]],
    lag_count: int,
) -> tuple[list[str], list[str], list[str], list[str]]:
    repeat: list[str] = []
    cut: list[str] = []
    next_tests: list[str] = []
    three_readings: list[str] = []

    if not public_videos:
        return (
            ["Sem vídeos públicos suficientes no banco."],
            ["Nada para cortar ainda."],
            ["Executar coleta após publicação de vídeos públicos."],
            ["Leitura única: ausência de vídeos públicos impede comparação."],
        )

    real_fmts = [f for f in fmt_summaries if f["label"] != "nao_classificado" and f["consolidated_count"] > 0]
    unclassified = sum(1 for v in public_videos if v["format_label"] == "nao_classificado")

    if real_fmts:
        best_ret = max(
            (f for f in real_fmts if f["avg_retention_pct"] is not None),
            key=lambda x: x["avg_retention_pct"],
            default=None,
        )
        best_subs = max(
            (f for f in real_fmts if f["avg_subs_per_1k"] is not None),
            key=lambda x: x["avg_subs_per_1k"],
            default=None,
        )
        if best_ret:
            repeat.append(
                f"Formato `{best_ret['label']}` — maior retenção consolidada média ({_fmt_float(best_ret['avg_retention_pct'], 1, '%')}, n={best_ret['consolidated_count']})."
            )
        if best_subs and (not best_ret or best_subs["label"] != best_ret["label"]):
            repeat.append(
                f"Formato `{best_subs['label']}` — maior conversão consolidada ({_fmt_float(best_subs['avg_subs_per_1k'], 2)} inscritos/1k views)."
            )
        if len(real_fmts) >= 2:
            worst = min(real_fmts, key=lambda x: x["median_data_views"])
            cut.append(
                f"Pausar ou encurtar `{worst['label']}` (mediana {_fmt_int(worst['median_data_views'])} views Data API; retenção {_fmt_float(worst['avg_retention_pct'], 1, '%')}) até validar gancho mais curto."
            )
        else:
            cut.append(
                f"Nenhum formato para cortar com segurança ainda — apenas `{real_fmts[0]['label']}` está consolidado; aguardar fechamento do lag dos demais formatos."
            )
    else:
        top_v = public_videos[0]
        from .security import sanitize_untrusted_text

        safe_top, _ = sanitize_untrusted_text(top_v["title"])
        safe_top = safe_top.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
        repeat.append(
            f"Vídeo líder em tempo real: \"{safe_top}\" ({_fmt_int(top_v['data_views'])} views Data API; formato `{top_v['format_label']}`)."
        )
        if unclassified == len(public_videos):
            cut.append("Nada a cortar com segurança ainda: nenhum vídeo foi classificado por formato.")
        else:
            cut.append("Aguardar consolidação do Analytics antes de cortar formato.")

    if slot_summaries:
        best_slot = slot_summaries[0]
        next_tests.append(
            f"Testar publicação no horário `{best_slot['label']}` (mediana {_fmt_int(best_slot['median_data_views'])} views Data API, n={best_slot['count']}) contra o segundo melhor horário mantendo formato fixo."
        )
    if unclassified > 0:
        next_tests.append(
            f"Classificar manualmente os {unclassified} vídeo(s) ainda como `nao_classificado` para destravar comparação limpa por formato."
        )
    if lag_count > 0:
        next_tests.append(
            f"Re-coletar em 48–72h para fechar os {lag_count} vídeo(s) públicos em `lag_total`/`lag_parcial` antes de decidir cortes definitivos."
        )

    # Três leituras possíveis (sempre explícitas quando houver incerteza/lag)
    from .security import sanitize_untrusted_text

    top_v = public_videos[0]
    safe_top_r, _ = sanitize_untrusted_text(top_v["title"])
    safe_top_r = safe_top_r.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
    three_readings.append(
        f"**Leitura 1 (desempenho real):** `{top_v['format_label']}` / \"{safe_top_r}\" está puxando alcance acima do resto ({_fmt_int(top_v['data_views'])} views) e merece repetição."
    )
    three_readings.append(
        f"**Leitura 2 (lag / maturação):** {lag_count} de {len(public_videos)} vídeos públicos ainda não consolidaram no Analytics; diferenças de inscritos/1k e retenção podem inverter quando o lag fechar."
    )
    three_readings.append(
        f"**Leitura 3 (amostra / horário):** com {len(public_videos)} vídeos públicos, o horário (`{slot_summaries[0]['label'] if slot_summaries else '—'}`) ou um tema sazonal pode explicar parte do pico melhor do que o formato isolado."
    )

    return repeat, cut, next_tests, three_readings


def generate_channel_report(
    conn: sqlite3.Connection,
    channel: ChannelConfig,
    lag_days_threshold: int = 3,
    min_sample_views: int = 3000,
) -> str:
    state = _load_latest_channel_state(conn, channel.alias, lag_days_threshold, min_sample_views)
    data_ch = state["data_channel"]
    ana_ch = state["analytics_channel"]
    all_videos = state["videos"]
    public_videos = [v for v in all_videos if v["privacy_status"] == "public"]
    private_videos = [v for v in all_videos if v["privacy_status"] != "public"]

    if not data_ch:
        return f"# Relatório — {channel.name} ({channel.handle})\n\nSem snapshots coletados ainda. Rode `collect --channel {channel.alias}`.\n"

    lag_count = sum(1 for v in public_videos if v["lag_status"] in ("lag_total", "lag_parcial"))
    fmt_summaries = _summarize_by_key(public_videos, "format_label")
    slot_summaries = _summarize_by_key(public_videos, "published_slot")
    repeat, cut, next_tests, three_readings = _build_decisions(
        public_videos, fmt_summaries, slot_summaries, lag_count
    )
    warnings = audit_numbers(state)

    lines: list[str] = [
        f"# Relatório interno — {channel.name} ({channel.handle})",
        "",
        f"- **Snapshot Data API (tempo real):** `{data_ch['snapshot_date']}` — {_fmt_int(data_ch['views'])} views totais | {_fmt_int(data_ch['subscribers'])} inscritos | {_fmt_int(data_ch['video_count'])} vídeos públicos",
    ]
    if ana_ch:
        ana_views = int(ana_ch["views"] or 0)
        ana_subs = int(ana_ch["subscribers_gained"] or 0)
        agg_subs_1k = (ana_subs / ana_views * 1000.0) if ana_views > 0 else None
        all_lag = len(public_videos) > 0 and lag_count == len(public_videos)
        if all_lag and ana_subs == 0:
            subs_txt = "`pendente de consolidação` (todos os vídeos públicos em lag)"
        else:
            subs_txt = f"+{_fmt_int(ana_subs)} inscritos consolidados ({_fmt_float(agg_subs_1k, 2)}/1k views)"
            if lag_count > 0:
                subs_txt += f" — **inscritos ganhos hoje:** `pendente de consolidação` ({lag_count} vídeo(s) em lag)"
        lines.append(
            f"- **Snapshot Analytics API (consolidado `{ana_ch['window_start']}` → `{ana_ch['window_end']}`):** {_fmt_int(ana_views)} views | {_fmt_float(ana_ch['avg_view_duration_sec'], 1, ' s')} retenção média | {subs_txt}."
        )
    else:
        lines.append("- **Snapshot Analytics API:** indisponível neste checkout.")

    lines += [
        f"- **CTR / Impressões:** `indisponível via API v2 padrão` (mantido `NULL`, nunca estimado).",
        f"- **Cobertura:** {len(public_videos)} públicos ({lag_count} com lag) | {len(private_videos)} privados/não listados fora da decisão.",
        "",
        "## Decisão rápida",
        "",
        "### O que repetir",
    ]
    lines += [f"- {item}" for item in repeat]
    lines += ["", "### O que cortar / pausar"]
    lines += [f"- {item}" for item in cut]
    lines += ["", "### Próximo teste"]
    lines += [f"- {item}" for item in next_tests]

    lines += ["", "## Três leituras possíveis"]
    lines += [f"- {item}" for item in three_readings]

    lines += [
        "",
        "## Números por vídeo público (Data API vs Analytics API)",
        "",
        "| Vídeo | Formato | Data / Horário | Dur. | Views (Data) | Views (Ana.) | Retenção | Insc./1k | Status / Causa |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    from .security import sanitize_untrusted_text

    for v in public_videos:
        ret = (
            f"{_fmt_float(v['avg_view_duration_sec'], 0, 's')} ({_fmt_float(v['avg_view_percentage'], 1, '%')})"
            if v["avg_view_percentage"] is not None
            else "—"
        )
        safe_v_title, _ = sanitize_untrusted_text(v["title"])
        safe_v_title = safe_v_title.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;").replace("[", "\\[").replace("]", "\\]")
        lines.append(
            f"| {safe_v_title} (`{v['video_id']}`) | `{v['format_label']}` | {v['published_date_local']} {v['published_hour_local']:02d}h (`{v['published_slot']}`) | {v['duration_sec']}s | {_fmt_int(v['data_views'])} | {_fmt_int(v['ana_views'])} | {ret} | {_fmt_float(v['subs_per_1k'], 2)} | `{v['lag_status']}` / `{v['root_cause']}` |"
        )

    lines += [
        "",
        "## Comparação por formato",
        "",
        "| Formato | Vídeos | Consolidados | Views totais (Data) | Mediana (Data) | Retenção média | Insc./1k médio |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for f in fmt_summaries:
        lines.append(
            f"| `{f['label']}` | {f['count']} | {f['consolidated_count']} | {_fmt_int(f['total_data_views'])} | {_fmt_int(f['median_data_views'])} | {_fmt_float(f['avg_retention_pct'], 1, '%')} | {_fmt_float(f['avg_subs_per_1k'], 2)} |"
        )

    lines += [
        "",
        "## Comparação por horário",
        "",
        "| Faixa | Vídeos | Views totais (Data) | Mediana (Data) |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for s in slot_summaries:
        lines.append(
            f"| `{s['label']}` | {s['count']} | {_fmt_int(s['total_data_views'])} | {_fmt_int(s['median_data_views'])} |"
        )

    lines += ["", "## Estudo recursivo (previsões e regras)"]
    if not state["predictions"]:
        lines.append("- Nenhuma previsão registrada ainda. Use `cli predict` antes do próximo teste.")
    else:
        for p in state["predictions"]:
            if p["status"] == "open":
                lines.append(
                    f"- **[ABERTA #{p['id']}]** {p['created_date']} — meta `{p['metric']} = {p['target_value']}` | hipótese: {p['hypothesis']} | regra: {p['rule_text']}"
                )
            else:
                lines.append(
                    f"- **[FECHADA #{p['id']}]** {p['evaluated_date']} — meta `{p['metric']} = {p['target_value']}` vs real `{p['actual_value']}` | ajuste: {p['rule_adjustment']}"
                )

    if warnings:
        lines += ["", "## Checagem do juiz rígido"]
        lines += [f"- {w}" for w in warnings]

    return "\n".join(lines) + "\n"


def write_channel_report(
    conn: sqlite3.Connection,
    channel: ChannelConfig,
    out_dir: str | Path,
    lag_days_threshold: int = 3,
    min_sample_views: int = 3000,
) -> Path:
    report_md = generate_channel_report(conn, channel, lag_days_threshold, min_sample_views)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    today_str = datetime.now().date().isoformat()
    out_path = target_dir / f"{channel.alias}_{today_str}.md"
    out_path.write_text(report_md, encoding="utf-8")
    return out_path
