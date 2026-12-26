"""Dashboard de decisão (tela única, gráficos SVG inline, zero CDN, sem login novo, sem segredos)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi.responses import HTMLResponse
from sqlalchemy import asc, select
from sqlalchemy.orm import Session

from .config import AppConfig
from .models import Channel, ChannelDailySnapshot
from .reporter import _summarize_by_key
from .security import mask_sensitive, sanitize_untrusted_text
from .token_health import check_all_tokens


def build_dashboard_payload(
    db: Session,
    get_metrics_fn,
    lag_days_threshold: int,
    min_sample_views: int,
    cfg: AppConfig | None = None,
) -> dict[str, Any]:
    channels = db.execute(select(Channel).order_by(Channel.alias)).scalars().all()
    items: list[dict[str, Any]] = []
    retention_by_format: list[dict[str, Any]] = []
    conversion_by_video: list[dict[str, Any]] = []
    timeseries: list[dict[str, Any]] = []

    for ch in channels:
        m = get_metrics_fn(db, ch.alias, lag_days_threshold, min_sample_views, include_private=False, limit=50)
        videos = m["videos"]
        data_ch = m.get("data_channel") or {}
        ana_ch = m.get("analytics_channel") or {}
        lag_count = sum(1 for v in videos if v["lag_status"] in ("lag_total", "lag_parcial"))
        all_lag = len(videos) > 0 and lag_count == len(videos)

        ana_views = ana_ch.get("views")
        ana_subs = ana_ch.get("subscribers_gained")
        if all_lag and not ana_subs:
            conv_label = "pendente de consolidação"
            subs_1k = None
        elif ana_views and ana_views > 0 and ana_subs is not None:
            subs_1k = round(ana_subs / ana_views * 1000.0, 2)
            conv_label = f"{subs_1k:.2f}/1k"
        else:
            subs_1k = None
            conv_label = "—"

        ctrs = [v["ctr"] for v in videos if v.get("ctr") is not None]
        imps = [v["impressions"] for v in videos if v.get("impressions") is not None]
        ctr_pct = round(sum(ctrs) / len(ctrs) * 100.0, 2) if ctrs else None
        impressions_total = sum(imps) if imps else None

        slots = _summarize_by_key(videos, "published_slot") if videos else []
        fmts = _summarize_by_key(videos, "format_label") if videos else []
        if fmts and slots:
            next_test = f"Testar `{fmts[0]['label']}` em `{slots[0]['label']}` e re-coletar em 48–72h"
        elif videos:
            next_test = "Classificar formatos e re-coletar após fechar lag"
        else:
            next_test = "Aguardar coleta inicial"

        top_title = sanitize_untrusted_text(videos[0]["title"])[0] if videos else "—"
        items.append(
            {
                "alias": ch.alias,
                "name": ch.name,
                "handle": ch.handle,
                "status": ch.status,
                "public_videos": len(videos),
                "data_views": data_ch.get("views"),
                "data_views_sum": sum(v["data_views"] for v in videos),
                "subscribers_current": data_ch.get("subscribers"),
                "analytics_views": ana_views,
                "avg_retention_sec": ana_ch.get("avg_view_duration_sec"),
                "subs_per_1k": subs_1k,
                "conversion_label": conv_label,
                "lag_pending": lag_count,
                "lag_total_videos": len(videos),
                "ctr_status": m["ctr_status"],
                "ctr_pct": ctr_pct,
                "impressions_total": impressions_total,
                "top_video": top_title,
                "next_test": next_test,
                "snapshot_date": data_ch.get("snapshot_date"),
                "analytics_window": (
                    f"{ana_ch.get('window_start')} → {ana_ch.get('window_end')}"
                    if ana_ch.get("window_start")
                    else None
                ),
            }
        )

        # Histórico diário (views e inscritos no tempo)
        snaps = db.execute(
            select(ChannelDailySnapshot)
            .where(ChannelDailySnapshot.channel_alias == ch.alias, ChannelDailySnapshot.source == "data_api")
            .order_by(asc(ChannelDailySnapshot.snapshot_date))
        ).scalars().all()
        timeseries.append(
            {
                "alias": ch.alias,
                "name": ch.name,
                "points": [
                    {
                        "date": s.snapshot_date,
                        "views": int(s.views or 0),
                        "subscribers": int(s.subscribers or 0),
                    }
                    for s in snaps
                ],
            }
        )

        # Retenção por formato (separa consolidado vs lag)
        fmt_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for v in videos:
            fmt_groups[v["format_label"]].append(v)
        for flabel, vlist in fmt_groups.items():
            rets = [v["avg_view_percentage"] for v in vlist if v["avg_view_percentage"] is not None]
            has_lag = any(v["lag_status"] in ("lag_total", "lag_parcial") for v in vlist)
            retention_by_format.append(
                {
                    "channel": ch.name,
                    "format": flabel,
                    "videos": len(vlist),
                    "avg_retention_pct": round(sum(rets) / len(rets), 1) if rets else None,
                    "has_lag": has_lag,
                }
            )

        # Conversão por vídeo (nunca chama lag de zero)
        for v in videos:
            safe_title, _ = sanitize_untrusted_text(v["title"], max_len=46)
            is_lag = v["lag_status"] in ("lag_total", "lag_parcial")
            conversion_by_video.append(
                {
                    "channel": ch.name,
                    "video_id": v["video_id"],
                    "title": safe_title,
                    "data_views": v["data_views"],
                    "subs_per_1k": None if is_lag else v["subs_per_1k"],
                    "lag_status": v["lag_status"],
                }
            )

    retention_by_format.sort(key=lambda x: (x["avg_retention_pct"] is None, -(x["avg_retention_pct"] or 0)))
    conversion_by_video.sort(key=lambda x: (x["subs_per_1k"] is None, -(x["subs_per_1k"] or 0)))

    # Alertas de token OAuth (sem expor caminhos/segredos)
    token_alerts: list[dict[str, Any]] = []
    if cfg is not None:
        raw_checks = check_all_tokens(cfg.channels, warn_before_days=2)
        for t in raw_checks:
            token_alerts.append(
                {
                    "channel_alias": t["channel_alias"],
                    "name": t["name"],
                    "status": t["status"],
                    "alert": bool(t["alert"]),
                    "estimated_expires_at": t["estimated_expires_at"],
                    "days_remaining": t["days_remaining"],
                }
            )

    is_demo = any(c.alias.startswith("canal_demo") for c in channels)
    return mask_sensitive(
        {
            "readonly": True,
            "is_demo": is_demo,
            "channels": items,
            "timeseries": timeseries,
            "retention_by_format": retention_by_format[:10],
            "conversion_by_video": conversion_by_video[:12],
            "token_alerts": token_alerts,
        }
    )


DASHBOARD_HTML = """<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Channel Analytics — Tela de Decisão</title>
  <style>
    :root {
      --bg: #0c0e13;
      --card: #151922;
      --card-2: #1b202b;
      --border: #262d3d;
      --text: #edf1f7;
      --muted: #8f9bb3;
      --blue: #4f8cff;
      --green: #2ecc71;
      --amber: #f5a623;
      --red: #ff5c6c;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 24px 18px 48px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg); color: var(--text);
    }
    .wrap { max-width: 1200px; margin: 0 auto; display: flex; flex-direction: column; gap: 20px; }
    header { display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 10px; }
    h1 { margin: 0; font-size: 1.55rem; letter-spacing: -0.02em; }
    h2 { margin: 0 0 12px; font-size: 1.0rem; font-weight: 600; color: var(--text); }
    .sub { color: var(--muted); font-size: 0.86rem; }
    .pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; font-size: 0.74rem; font-weight: 600; }
    .pill-ok { background: rgba(46,204,113,.15); color: var(--green); }
    .pill-warn { background: rgba(245,166,35,.15); color: var(--amber); }
    .pill-err { background: rgba(255,92,108,.15); color: var(--red); }
    .pill-blue { background: rgba(79,140,255,.15); color: var(--blue); }
    .alerts { display: flex; flex-wrap: wrap; gap: 8px; }
    .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 14px; }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 18px; display: flex; flex-direction: column; gap: 12px;
    }
    .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
    .ch-name { font-size: 1.12rem; font-weight: 600; }
    .ch-handle { color: var(--muted); font-size: 0.82rem; margin-top: 2px; }
    .kpis { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
    .kpi { background: var(--card-2); border: 1px solid var(--border); border-radius: 8px; padding: 9px 10px; }
    .kpi-label { font-size: 0.70rem; color: var(--muted); margin-bottom: 3px; }
    .kpi-val { font-size: 0.98rem; font-weight: 600; font-variant-numeric: tabular-nums; }
    .flags { display: flex; flex-wrap: wrap; gap: 6px; }
    .next { background: rgba(79,140,255,.08); border: 1px solid rgba(79,140,255,.25); border-radius: 8px; padding: 10px 12px; font-size: 0.82rem; line-height: 1.4; }
    .next strong { color: var(--blue); }
    .bar-list { display: flex; flex-direction: column; gap: 10px; }
    .bar-row { display: flex; flex-direction: column; gap: 4px; }
    .bar-meta { display: flex; justify-content: space-between; font-size: 0.80rem; gap: 8px; }
    .bar-label { color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar-val { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
    .bar-track { height: 8px; background: var(--card-2); border-radius: 999px; overflow: hidden; }
    .bar-fill { height: 100%; border-radius: 999px; background: var(--blue); }
    .bar-fill-green { background: var(--green); }
    .bar-fill-amber { background: var(--amber); }
    svg { width: 100%; height: auto; display: block; }
    footer { font-size: 0.76rem; color: var(--muted); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>Channel Analytics <span id="modeBadge" class="pill pill-blue">somente leitura</span></h1>
        <div class="sub">Tela de decisão · Data API (tempo real) vs Analytics API (consolidado com lag)</div>
      </div>
      <div class="sub" id="updated">Carregando…</div>
    </header>

    <section class="card" id="tokenCard">
      <h2>Saúde de Tokens OAuth (modo Testing)</h2>
      <div class="alerts" id="tokenAlerts"></div>
    </section>

    <section class="grid-3" id="cards"></section>

    <section class="grid-2">
      <div class="card">
        <h2>Views e inscritos no tempo (Data API)</h2>
        <div id="tsChart" class="sub"></div>
      </div>
      <div class="card">
        <h2>Retenção média por formato (Analytics API)</h2>
        <div class="bar-list" id="retBars"></div>
      </div>
    </section>

    <section class="card">
      <h2>Conversão por vídeo (inscritos / 1.000 views · lag nunca é chamado de zero)</h2>
      <div class="bar-list" id="convBars"></div>
    </section>

    <footer>
      <span>Sem upload, edição ou segredos expostos.</span>
      <span>CTR exibido somente via YouTube Reporting API (nunca estimado).</span>
    </footer>
  </div>

  <script>
    const fmt = (n) => (n === null || n === undefined) ? "—" : Number(n).toLocaleString("pt-BR");
    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[m]));
    const fmtCtr = (c) => {
      if (c.ctr_pct !== null && c.ctr_pct !== undefined) return `${c.ctr_pct.toFixed(2)}%`;
      if (c.ctr_status === "pendente_48h_reporting_api") return "pendente ≤48h";
      return "indisponível";
    };

    function renderTimeSeries(series) {
      const container = document.getElementById("tsChart");
      const allPts = series.flatMap((s) => s.points.map((p) => ({ ...p, name: s.name })));
      if (!allPts.length) {
        container.textContent = "Sem histórico diário ainda.";
        return;
      }
      const uniqueDates = [...new Set(allPts.map((p) => p.date))].sort();
      const colors = ["#4f8cff", "#2ecc71", "#f5a623", "#ff5c6c"];
      if (uniqueDates.length === 1) {
        const rows = series.map((s, i) => {
          const p = s.points[0];
          if (!p) return "";
          return `<div class="bar-row">
            <div class="bar-meta"><span class="bar-label"><strong style="color:${colors[i % colors.length]}">●</strong> ${esc(s.name)} (${esc(p.date)})</span>
            <span class="bar-val">${fmt(p.views)} views · ${fmt(p.subscribers)} inscritos</span></div>
          </div>`;
        }).join("");
        container.innerHTML = `<div class="bar-list">${rows}</div><div style="margin-top:10px;font-size:0.78rem">1º ponto coletado (${esc(uniqueDates[0])}). O gráfico de linha evolui automaticamente a cada coleta diária.</div>`;
        return;
      }
      const w = 520, h = 160, pad = 28;
      const maxV = Math.max(...allPts.map((p) => p.views), 1);
      const xFor = (d) => pad + (uniqueDates.indexOf(d) / Math.max(uniqueDates.length - 1, 1)) * (w - pad * 2);
      const yFor = (v) => h - pad - (v / maxV) * (h - pad * 2);
      const lines = series.map((s, i) => {
        const pts = s.points.map((p) => `${xFor(p.date)},${yFor(p.views)}`).join(" ");
        return `<polyline fill="none" stroke="${colors[i % colors.length]}" stroke-width="2.5" points="${pts}" />`;
      }).join("");
      const legend = series.map((s, i) => `<span class="pill" style="color:${colors[i % colors.length]}">● ${esc(s.name)}</span>`).join(" ");
      container.innerHTML = `<svg viewBox="0 0 ${w} ${h}"><line x1="${pad}" y1="${h-pad}" x2="${w-pad}" y2="${h-pad}" stroke="#262d3d"/>${lines}</svg><div>${legend}</div>`;
    }

    fetch("/dashboard/data")
      .then((r) => r.json())
      .then((data) => {
        const chs = data.channels || [];
        if (data.is_demo) {
          document.getElementById("modeBadge").textContent = "DEMO FAKE · somente leitura";
          document.getElementById("modeBadge").className = "pill pill-warn";
        }
        document.getElementById("updated").textContent = `${chs.length} canal(is) · atualizado ${chs[0]?.snapshot_date || "—"}`;

        // Token alerts
        const tBox = document.getElementById("tokenAlerts");
        if (data.is_demo) {
          tBox.innerHTML = `<span class="pill pill-blue">Modo portfólio (sem OAuth real)</span>`;
        } else if ((data.token_alerts || []).length) {
          tBox.innerHTML = data.token_alerts.map((t) => {
            const cls = t.status === "ok" ? "pill-ok" : (t.status === "expiring_soon" ? "pill-warn" : "pill-err");
            const exp = t.estimated_expires_at ? ` · expira ~${esc(t.estimated_expires_at)} (${t.days_remaining}d)` : "";
            return `<span class="pill ${cls}">${esc(t.channel_alias)}: ${esc(t.status)}${exp}</span>`;
          }).join("");
        } else {
          tBox.innerHTML = `<span class="sub">Nenhum alerta configurado.</span>`;
        }

        // Channel cards
        document.getElementById("cards").innerHTML = chs.map((c) => {
          const lagCls = c.lag_pending > 0 ? "pill-warn" : "pill-ok";
          const lagTxt = c.lag_pending > 0 ? `${c.lag_pending}/${c.lag_total_videos} em lag` : "consolidado";
          const ctrCls = (c.ctr_pct !== null && c.ctr_pct !== undefined) ? "pill-ok" : "pill-warn";
          const ctrBadge = (c.ctr_pct !== null && c.ctr_pct !== undefined)
            ? `CTR ${c.ctr_pct.toFixed(2)}%${data.is_demo ? " (demo)" : ""}`
            : `CTR ${fmtCtr(c)}`;
          return `<article class="card">
            <div class="card-head">
              <div>
                <div class="ch-name">${esc(c.name)}</div>
                <div class="ch-handle">${esc(c.handle || c.alias)} · ${esc(c.status)}</div>
              </div>
              <span class="pill ${lagCls}">${esc(lagTxt)}</span>
            </div>
            <div class="kpis">
              <div class="kpi"><div class="kpi-label">Views (Data)</div><div class="kpi-val">${fmt(c.data_views)}</div></div>
              <div class="kpi"><div class="kpi-label">Inscritos atuais</div><div class="kpi-val">${fmt(c.subscribers_current)}</div></div>
              <div class="kpi"><div class="kpi-label">Retenção (Ana.)</div><div class="kpi-val">${c.avg_retention_sec != null ? c.avg_retention_sec.toFixed(0) + "s" : "—"}</div></div>
              <div class="kpi"><div class="kpi-label">Conversão</div><div class="kpi-val" style="font-size:0.84rem">${esc(c.conversion_label)}</div></div>
              <div class="kpi"><div class="kpi-label">Impressões</div><div class="kpi-val">${fmt(c.impressions_total)}</div></div>
              <div class="kpi"><div class="kpi-label">Views (Ana.)</div><div class="kpi-val">${fmt(c.analytics_views)}</div></div>
            </div>
            <div class="flags">
              <span class="pill ${ctrCls}">${esc(ctrBadge)}</span>
              <span class="pill pill-blue">${c.public_videos} público(s)</span>
            </div>
            <div class="next"><strong>Próximo teste:</strong> ${esc(c.next_test)}</div>
          </article>`;
        }).join("");

        renderTimeSeries(data.timeseries || []);

        // Retention by format
        document.getElementById("retBars").innerHTML = (data.retention_by_format || []).map((r) => {
          const pct = r.avg_retention_pct;
          const width = pct != null ? Math.min(pct, 100) : 0;
          const valTxt = pct != null ? `${pct.toFixed(1)}%${r.has_lag ? " (lag)" : ""}` : "pendente (lag)";
          const fillCls = r.has_lag ? "bar-fill bar-fill-amber" : "bar-fill bar-fill-green";
          return `<div class="bar-row">
            <div class="bar-meta"><span class="bar-label">${esc(r.channel)} · <code>${esc(r.format)}</code> (n=${r.videos})</span><span class="bar-val">${esc(valTxt)}</span></div>
            <div class="bar-track"><div class="${fillCls}" style="width:${width}%"></div></div>
          </div>`;
        }).join("") || `<div class="sub">Sem dados de retenção ainda.</div>`;

        // Conversion by video
        const conv = data.conversion_by_video || [];
        const maxSubs = Math.max(...conv.map((v) => v.subs_per_1k || 0), 1);
        document.getElementById("convBars").innerHTML = conv.map((v) => {
          const isLag = v.lag_status === "lag_total" || v.lag_status === "lag_parcial";
          const width = (!isLag && v.subs_per_1k != null) ? Math.min((v.subs_per_1k / maxSubs) * 100, 100) : 0;
          const valTxt = isLag ? `pendente (${v.lag_status}) · ${fmt(v.data_views)} views` : (v.subs_per_1k != null ? `${v.subs_per_1k.toFixed(2)}/1k · ${fmt(v.data_views)} views` : "—");
          const fillCls = isLag ? "bar-fill bar-fill-amber" : "bar-fill";
          return `<div class="bar-row">
            <div class="bar-meta"><span class="bar-label">${esc(v.channel)} · ${esc(v.title)}</span><span class="bar-val">${esc(valTxt)}</span></div>
            <div class="bar-track"><div class="${fillCls}" style="width:${width}%"></div></div>
          </div>`;
        }).join("") || `<div class="sub">Sem vídeos públicos ainda.</div>`;
      })
      .catch(() => {
        document.getElementById("updated").textContent = "Erro ao carregar dados.";
      });
  </script>
</body>
</html>
"""


def render_dashboard_html() -> HTMLResponse:
    return HTMLResponse(content=DASHBOARD_HTML)
