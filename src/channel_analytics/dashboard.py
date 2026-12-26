"""Dashboard analítico escuro (direção visual Gemini Neon) — somente leitura, zero CDN, sem login novo, sem segredos."""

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
            conv_label = f"{subs_1k:.2f}"
        else:
            subs_1k = None
            conv_label = "—"

        weighted_pairs = [
            (v["ctr"], v["impressions"])
            for v in videos
            if v.get("ctr") is not None and (v.get("impressions") or 0) > 0
        ]
        ctrs = [v["ctr"] for v in videos if v.get("ctr") is not None]
        imps = [v["impressions"] for v in videos if v.get("impressions") is not None]
        if weighted_pairs:
            imp_w = sum(imp for _, imp in weighted_pairs)
            ctr_pct = round(sum(ctr * imp for ctr, imp in weighted_pairs) / imp_w * 100.0, 2)
        elif ctrs:
            ctr_pct = round(sum(ctrs) / len(ctrs) * 100.0, 2)
        else:
            ctr_pct = None
        impressions_total = sum(imps) if imps else None

        slots = _summarize_by_key(videos, "published_slot") if videos else []
        fmts = _summarize_by_key(videos, "format_label") if videos else []
        if fmts and slots:
            next_test = f"Testar {fmts[0]['label']} em {slots[0]['label']} e re-coletar em 48–72h."
        elif videos:
            next_test = "Classificar formatos e re-coletar após fechar lag."
        else:
            next_test = "Aguardar coleta inicial."

        ret_vals = [
            v["avg_view_percentage"]
            for v in videos
            if v["avg_view_percentage"] is not None
            and v["lag_status"] != "lag_total"
            and (v.get("ana_views") or 0) >= min_sample_views
        ]
        avg_ret_pct = round(sum(ret_vals) / len(ret_vals), 1) if ret_vals else None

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
                "avg_retention_pct": avg_ret_pct,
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

        fmt_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for v in videos:
            fmt_groups[v["format_label"]].append(v)
        for flabel, vlist in fmt_groups.items():
            rets = [
                v["avg_view_percentage"]
                for v in vlist
                if v["avg_view_percentage"] is not None
                and v["lag_status"] != "lag_total"
                and (v.get("ana_views") or 0) >= min_sample_views
            ]
            has_lag = any(v["lag_status"] in ("lag_total", "lag_parcial") for v in vlist)
            retention_by_format.append(
                {
                    "channel_alias": ch.alias,
                    "channel": ch.name,
                    "format": flabel,
                    "videos": len(vlist),
                    "avg_retention_pct": round(sum(rets) / len(rets), 1) if rets else None,
                    "has_lag": has_lag,
                }
            )

        for v in videos:
            safe_title, _ = sanitize_untrusted_text(v["title"], max_len=52)
            is_lag = v["lag_status"] in ("lag_total", "lag_parcial")
            conversion_by_video.append(
                {
                    "channel_alias": ch.alias,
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
  <title>Channel Analytics — Cockpit</title>
  <style>
    :root {
      --bg-canvas:        #07090E;
      --bg-surface-1:     #0D1119;
      --bg-surface-2:     #121824;
      --bg-surface-hover: #172030;
      --bg-elevated:      #1B2538;

      --border-subtle:    rgba(148, 163, 184, 0.12);
      --border-default:   rgba(148, 163, 184, 0.20);
      --border-strong:    rgba(148, 163, 184, 0.34);

      --text-primary:     #F1F5F9;
      --text-secondary:   #94A3B8;
      --text-muted:       #64748B;

      --accent-primary:   #38BDF8;
      --status-ok:        #22E58B;
      --status-ok-bg:     rgba(34, 229, 139, 0.10);
      --status-lag:       #F5B731;
      --status-lag-bg:    rgba(245, 183, 49, 0.12);
      --status-err:       #FF4D6D;
      --status-err-bg:    rgba(255, 77, 109, 0.12);
      --status-demo:      #A78BFA;
      --status-demo-bg:   rgba(167, 139, 250, 0.14);

      --ch-1: #22D3EE;
      --ch-2: #C084FC;
      --ch-3: #FB923C;

      --radius-card: 12px;
      --radius-inner: 8px;
      --radius-pill: 999px;
      --mono: ui-monospace, "Cascadia Code", "SFMono-Regular", Consolas, monospace;
      --sans: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg-canvas);
      color: var(--text-primary);
      font-family: var(--sans);
      font-variant-numeric: tabular-nums;
      -webkit-font-smoothing: antialiased;
    }
    body.demo-mode { border-top: 2px solid var(--status-demo); }

    .banner {
      display: none;
      width: 100%;
      padding: 8px 24px;
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      align-items: center;
      gap: 8px;
    }
    .banner.show { display: flex; }
    .banner-demo {
      background: var(--status-demo-bg);
      border-bottom: 1px solid rgba(167, 139, 250, 0.40);
      color: var(--status-demo);
    }
    .banner-err {
      background: var(--status-err-bg);
      border-bottom: 1px solid rgba(255, 77, 109, 0.40);
      border-left: 3px solid var(--status-err);
      color: var(--status-err);
    }

    .wrap {
      max-width: 1440px;
      margin: 0 auto;
      padding: 20px 24px 32px;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }

    /* Faixa 1: Topbar */
    .topbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      padding-bottom: 12px;
      border-bottom: 1px solid var(--border-subtle);
    }
    .brand { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .brand-title { font-size: 15px; font-weight: 600; letter-spacing: -0.01em; }
    .token-strip { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }

    .pill {
      display: inline-flex; align-items: center; gap: 6px;
      padding: 4px 10px; border-radius: var(--radius-pill);
      font-size: 11px; font-weight: 600; letter-spacing: 0.02em;
      border: 1px solid transparent; white-space: nowrap;
    }
    .pill-ok { background: var(--status-ok-bg); color: var(--status-ok); border-color: rgba(34,229,139,0.28); }
    .pill-lag { background: var(--status-lag-bg); color: var(--status-lag); border: 1px dashed rgba(245,183,49,0.45); }
    .pill-err { background: var(--status-err-bg); color: var(--status-err); border-color: rgba(255,77,109,0.45); }
    .pill-demo { background: var(--status-demo-bg); color: var(--status-demo); border-color: rgba(167,139,250,0.40); }
    .pill-neutral { background: var(--bg-elevated); color: var(--text-secondary); border-color: var(--border-subtle); }
    .mono { font-family: var(--mono); }

    .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
    @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
    .dot-pulse { animation: pulse 2s ease-in-out infinite; }

    /* Faixa 2: 3 Cards */
    .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
    .grid-5-7 { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 7fr); gap: 16px; }

    .panel {
      background: var(--bg-surface-1);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-card);
      padding: 16px;
      box-shadow: inset 0 1px 0 rgba(255,255,255,0.05);
      display: flex;
      flex-direction: column;
      gap: 14px;
      min-width: 0;
    }

    .ch-card {
      position: relative;
      overflow: hidden;
    }
    .ch-card::before {
      content: "";
      position: absolute;
      inset: 0 0 auto 0;
      height: 2px;
      background: var(--ch-color, var(--accent-primary));
    }
    .ch-card::after {
      content: "";
      position: absolute;
      top: -60px; left: -60px; width: 200px; height: 140px;
      background: radial-gradient(circle, var(--ch-glow, rgba(56,189,248,0.06)), transparent 70%);
      pointer-events: none;
    }

    .ch-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
    .ch-title-row { display: flex; align-items: center; gap: 8px; }
    .ch-name { font-size: 16px; font-weight: 650; letter-spacing: -0.015em; }
    .ch-handle { font-size: 11.5px; color: var(--text-muted); margin-top: 2px; font-family: var(--mono); }

    .hero-block { display: flex; flex-direction: column; gap: 4px; }
    .hero-label { font-size: 10.5px; font-weight: 500; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); }
    .hero-val { font-size: 30px; font-weight: 700; line-height: 1.05; letter-spacing: -0.03em; color: var(--text-primary); }
    .hero-contrast { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; color: var(--text-secondary); }

    .kpi-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .kpi {
      background: var(--bg-surface-2);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-inner);
      padding: 10px 12px;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .kpi-label { font-size: 10.5px; font-weight: 500; text-transform: uppercase; letter-spacing: 0.03em; color: var(--text-muted); }
    .kpi-val { font-size: 17px; font-weight: 650; letter-spacing: -0.02em; }
    .kpi-sub { font-size: 10.5px; color: var(--text-muted); }
    .mini-track { height: 3px; background: rgba(148,163,184,0.12); border-radius: 99px; overflow: hidden; margin-top: 2px; }
    .mini-fill { height: 100%; border-radius: 99px; }

    .next-test {
      margin-top: auto;
      background: var(--bg-surface-2);
      border: 1px solid var(--border-subtle);
      border-left: 2px solid var(--ch-color, var(--accent-primary));
      border-radius: var(--radius-inner);
      padding: 10px 12px;
    }
    .next-head { font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ch-color, var(--accent-primary)); margin-bottom: 4px; }
    .next-body { font-size: 12.5px; line-height: 1.45; color: var(--text-primary); }

    .panel-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
    .panel-title { font-size: 12.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-secondary); margin: 0; }
    .controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .btn {
      background: var(--bg-surface-2);
      color: var(--text-secondary);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-pill);
      padding: 4px 11px;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn:hover { background: var(--bg-surface-hover); color: var(--text-primary); }
    .btn.active { background: var(--bg-elevated); color: var(--text-primary); border-color: var(--accent-primary); }

    /* Bar lists */
    .bars { display: flex; flex-direction: column; gap: 10px; }
    .bar-row { display: flex; flex-direction: column; gap: 5px; }
    .bar-meta { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 12px; }
    .bar-label { display: flex; align-items: center; gap: 7px; color: var(--text-primary); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .bar-val { font-family: var(--mono); font-size: 11.5px; color: var(--text-secondary); white-space: nowrap; }
    .bar-track {
      position: relative;
      height: 10px;
      background: rgba(148,163,184,0.08);
      border-radius: 5px;
      overflow: hidden;
    }
    .bar-fill { height: 100%; border-radius: 5px; }
    .bar-lag {
      height: 100%;
      width: 28%;
      border-radius: 5px;
      background: repeating-linear-gradient(
        -45deg,
        rgba(245,183,49,0.22),
        rgba(245,183,49,0.22) 5px,
        rgba(245,183,49,0.08) 5px,
        rgba(245,183,49,0.08) 10px
      );
      border: 1px dashed rgba(245,183,49,0.5);
    }

    .ts-wrap { width: 100%; }
    .ts-svg { width: 100%; height: auto; display: block; }
    .ts-empty { font-size: 12.5px; color: var(--text-secondary); }
    .ts-single { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
    .ts-node {
      background: var(--bg-surface-2);
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius-inner);
      padding: 12px;
      display: flex; flex-direction: column; gap: 4px;
    }
    .ts-node-val { font-size: 20px; font-weight: 700; }

    footer {
      display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
      font-size: 11px; color: var(--text-muted);
      padding-top: 8px; border-top: 1px solid var(--border-subtle);
    }

    @media (max-width: 1100px) {
      .grid-3 { grid-template-columns: 1fr; }
      .grid-5-7 { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div id="demoBanner" class="banner banner-demo">MODO PORTFÓLIO · DADOS SIMULADOS (NÃO REFLETE CANAIS REAIS)</div>
  <div id="errBanner" class="banner banner-err"></div>

  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <span class="dot" style="background: var(--accent-primary);"></span>
        <span class="brand-title">Channel Analytics</span>
        <span id="modePill" class="pill pill-neutral">INTERNAL · SOMENTE LEITURA</span>
        <span id="snapPill" class="pill pill-neutral mono">—</span>
      </div>
      <div class="token-strip" id="tokenStrip"></div>
    </header>

    <section class="grid-3" id="cards"></section>

    <section class="panel">
      <div class="panel-head">
        <h2 class="panel-title">Views e Inscritos no Tempo (Data API)</h2>
        <div class="controls">
          <button class="btn active" id="btnViews" type="button">Views</button>
          <button class="btn" id="btnSubs" type="button">Inscritos</button>
        </div>
      </div>
      <div id="tsWrap" class="ts-wrap"></div>
    </section>

    <section class="grid-5-7">
      <div class="panel">
        <div class="panel-head">
          <h2 class="panel-title">Retenção Média por Formato</h2>
          <span class="pill pill-neutral">Analytics API</span>
        </div>
        <div class="bars" id="retBars"></div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h2 class="panel-title">Conversão por Vídeo (insc./1k views)</h2>
          <div class="controls" id="convFilters"></div>
        </div>
        <div class="bars" id="convBars"></div>
      </div>
    </section>

    <footer>
      <span>Data API v3 (tempo real) + Analytics API v2 (atraso 24–72h) + Reporting API (CTR).</span>
      <span>Sem upload, edição ou segredos expostos. Pendências nunca viram zero.</span>
    </footer>
  </div>

  <script>
    const COLORS = ["#22D3EE", "#C084FC", "#FB923C"];
    const GLOWS  = ["rgba(34,211,238,0.08)", "rgba(192,132,252,0.08)", "rgba(251,146,60,0.08)"];
    const fmt = (n) => (n == null) ? "—" : Number(n).toLocaleString("pt-BR");
    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[m]));
    const fmtCtr = (c, isDemo) => {
      if (c.ctr_pct != null) return `${c.ctr_pct.toFixed(2)}%${isDemo ? " DEMO" : ""}`;
      if (c.ctr_status === "pendente_48h_reporting_api") return "PENDENTE ≤48h";
      return "INDISPONÍVEL";
    };

    let STATE = null;
    let TS_METRIC = "views";
    let CONV_FILTER = "all";
    const COLOR_MAP = {};

    function renderTs() {
      const box = document.getElementById("tsWrap");
      const series = STATE.timeseries || [];
      const allPts = series.flatMap((s) => s.points.map((p) => ({ ...p, alias: s.alias, name: s.name })));
      if (!allPts.length) { box.innerHTML = `<div class="ts-empty">Sem snapshots diários ainda.</div>`; return; }
      const dates = [...new Set(allPts.map((p) => p.date))].sort();
      if (dates.length === 1) {
        box.innerHTML = `<div class="ts-single">${series.map((s) => {
          const p = s.points[0];
          const val = p ? (TS_METRIC === "views" ? p.views : p.subscribers) : null;
          const col = COLOR_MAP[s.alias] || "#38BDF8";
          return `<div class="ts-node" style="border-top:2px solid ${col}">
            <span class="hero-label">${esc(s.name)} · ${esc(dates[0])}</span>
            <span class="ts-node-val" style="color:${col}">${fmt(val)}</span>
            <span class="kpi-sub">${TS_METRIC === "views" ? "views totais (Data API)" : "inscritos atuais (Data API)"} · 1º ponto coletado</span>
          </div>`;
        }).join("")}</div>`;
        return;
      }
      const w = 960, h = 210, padL = 56, padR = 20, padT = 18, padB = 28;
      const vals = allPts.map((p) => TS_METRIC === "views" ? p.views : p.subscribers);
      const maxV = Math.max(...vals, 1);
      const xFor = (d) => padL + (dates.indexOf(d) / Math.max(dates.length - 1, 1)) * (w - padL - padR);
      const yFor = (v) => padT + (1 - v / maxV) * (h - padT - padB);
      const grid = [0, 0.33, 0.66, 1].map((t) => {
        const y = padT + t * (h - padT - padB);
        const lv = Math.round(maxV * (1 - t));
        return `<line x1="${padL}" y1="${y}" x2="${w-padR}" y2="${y}" stroke="rgba(148,163,184,0.08)" />
                <text x="${padL-8}" y="${y+4}" text-anchor="end" fill="#64748B" font-size="10" font-family="monospace">${fmt(lv)}</text>`;
      }).join("");
      const paths = series.map((s) => {
        const col = COLOR_MAP[s.alias] || "#38BDF8";
        const pts = s.points.map((p) => `${xFor(p.date)},${yFor(TS_METRIC === "views" ? p.views : p.subscribers)}`).join(" ");
        return `<polyline fill="none" stroke="${col}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" points="${pts}"/>`;
      }).join("");
      const xLabels = dates.map((d) => `<text x="${xFor(d)}" y="${h-8}" text-anchor="middle" fill="#64748B" font-size="10" font-family="monospace">${esc(d.slice(5))}</text>`).join("");
      box.innerHTML = `<svg class="ts-svg" viewBox="0 0 ${w} ${h}">${grid}${paths}${xLabels}</svg>`;
    }

    function renderConv() {
      const box = document.getElementById("convBars");
      const all = STATE.conversion_by_video || [];
      const rows = CONV_FILTER === "all" ? all : all.filter((v) => v.channel_alias === CONV_FILTER);
      const maxS = Math.max(...rows.map((v) => v.subs_per_1k || 0), 1);
      box.innerHTML = rows.map((v) => {
        const col = COLOR_MAP[v.channel_alias] || "#38BDF8";
        const isLag = v.lag_status === "lag_total" || v.lag_status === "lag_parcial";
        const w = (!isLag && v.subs_per_1k != null) ? Math.max(4, Math.min((v.subs_per_1k / maxS) * 100, 100)) : 0;
        const valTxt = isLag ? `LAG · PENDENTE (${fmt(v.data_views)} views)` : (v.subs_per_1k != null ? `${v.subs_per_1k.toFixed(2)}/1k · ${fmt(v.data_views)} views` : "—");
        const bar = isLag
          ? `<div class="bar-lag"></div>`
          : `<div class="bar-fill" style="width:${w}%;background:linear-gradient(90deg, ${col}70, ${col})"></div>`;
        return `<div class="bar-row">
          <div class="bar-meta">
            <span class="bar-label"><span class="dot" style="background:${col}"></span>${esc(v.title)}</span>
            <span class="bar-val" style="${isLag ? "color:var(--status-lag)" : ""}">${esc(valTxt)}</span>
          </div>
          <div class="bar-track">${bar}</div>
        </div>`;
      }).join("") || `<div class="ts-empty">Sem vídeos para este filtro.</div>`;
    }

    fetch("/dashboard/data")
      .then((r) => r.json())
      .then((data) => {
        STATE = data;
        const chs = data.channels || [];
        chs.forEach((c, i) => { COLOR_MAP[c.alias] = COLORS[i % COLORS.length]; });

        if (data.is_demo) {
          document.body.classList.add("demo-mode");
          document.getElementById("demoBanner").classList.add("show");
          const mp = document.getElementById("modePill");
          mp.textContent = "DEMO FAKE · SOMENTE LEITURA";
          mp.className = "pill pill-demo";
        }
        document.getElementById("snapPill").textContent = `snapshot ${chs[0]?.snapshot_date || "—"}`;

        // Token strip
        const tStrip = document.getElementById("tokenStrip");
        if (data.is_demo) {
          tStrip.innerHTML = `<span class="pill pill-demo">OAuth desabilitado (modo portfólio)</span>`;
        } else {
          const alerts = data.token_alerts || [];
          const hasExp = alerts.some((t) => t.status === "expired");
          if (hasExp) {
            const eb = document.getElementById("errBanner");
            eb.textContent = "ATENÇÃO: há token OAuth expirado — execute auth-channel para retomar a coleta.";
            eb.classList.add("show");
          }
          tStrip.innerHTML = alerts.map((t) => {
            const cls = t.status === "ok" ? "pill-ok" : (t.status === "expiring_soon" ? "pill-lag" : "pill-err");
            const dotCol = t.status === "ok" ? "var(--status-ok)" : (t.status === "expiring_soon" ? "var(--status-lag)" : "var(--status-err)");
            const pulse = t.status === "expired" ? " dot-pulse" : "";
            const txt = t.status === "ok" ? `${t.channel_alias} · OK ${t.days_remaining}d` : `${t.channel_alias} · ${t.status.toUpperCase()}`;
            return `<span class="pill ${cls} mono"><span class="dot${pulse}" style="background:${dotCol}"></span>${esc(txt)}</span>`;
          }).join("");
        }

        // Channel cards
        document.getElementById("cards").innerHTML = chs.map((c, i) => {
          const col = COLORS[i % COLORS.length];
          const glow = GLOWS[i % GLOWS.length];
          const lagPill = c.lag_pending > 0
            ? `<span class="pill pill-lag mono">LAG ${c.lag_pending}/${c.lag_total_videos}</span>`
            : `<span class="pill pill-ok mono">SYNC OK</span>`;
          const ctrPill = (c.ctr_pct != null)
            ? `<span class="pill ${data.is_demo ? "pill-demo" : "pill-ok"} mono">${esc(fmtCtr(c, data.is_demo))}</span>`
            : `<span class="pill pill-lag mono" title="YouTube Reporting API leva até 48h para consolidar CTR. Sem estimativa.">${esc(fmtCtr(c, data.is_demo))}</span>`;
          const convIsPend = c.subs_per_1k == null && c.conversion_label.includes("pendente");
          const retBar = c.avg_retention_pct != null ? Math.min(c.avg_retention_pct, 100) : 0;
          return `<article class="panel ch-card" style="--ch-color:${col};--ch-glow:${glow}">
            <div class="ch-head">
              <div>
                <div class="ch-title-row"><span class="dot" style="background:${col}"></span><span class="ch-name">${esc(c.name)}</span></div>
                <div class="ch-handle">${esc(c.handle || c.alias)} · ${esc(c.status)}</div>
              </div>
              ${lagPill}
            </div>
            <div class="hero-block">
              <span class="hero-label">Views (Data API · realtime)</span>
              <span class="hero-val">${fmt(c.data_views)}</span>
              <div class="hero-contrast">
                <span>Analytics API: <strong class="mono">${fmt(c.analytics_views)}</strong></span>
                <span class="pill pill-neutral mono">${c.public_videos} público(s)</span>
              </div>
            </div>
            <div class="kpi-grid">
              <div class="kpi">
                <span class="kpi-label">Inscritos atuais</span>
                <span class="kpi-val">${fmt(c.subscribers_current)}</span>
                <span class="kpi-sub">Data API</span>
              </div>
              <div class="kpi">
                <span class="kpi-label">Retenção média</span>
                <span class="kpi-val">${c.avg_retention_sec != null ? c.avg_retention_sec.toFixed(0) + "s" : "—"}</span>
                <div class="mini-track"><div class="mini-fill" style="width:${retBar}%;background:${col}"></div></div>
              </div>
              <div class="kpi">
                <span class="kpi-label">Conversão / 1k</span>
                <span class="kpi-val" style="${convIsPend ? "color:var(--status-lag);font-size:13px" : ""}">${convIsPend ? "—" : esc(c.conversion_label)}</span>
                <span class="kpi-sub">${convIsPend ? "aguardando Analytics" : "insc. consolidados"}</span>
              </div>
              <div class="kpi">
                <span class="kpi-label">CTR / Impressões</span>
                <div>${ctrPill}</div>
                <span class="kpi-sub">${c.impressions_total != null ? fmt(c.impressions_total) + " imp." : "sem estimativa"}</span>
              </div>
            </div>
            <div class="next-test">
              <div class="next-head">Próximo Teste</div>
              <div class="next-body">${esc(c.next_test)}</div>
            </div>
          </article>`;
        }).join("");

        // Timeseries + toggles
        renderTs();
        document.getElementById("btnViews").onclick = () => {
          TS_METRIC = "views";
          document.getElementById("btnViews").classList.add("active");
          document.getElementById("btnSubs").classList.remove("active");
          renderTs();
        };
        document.getElementById("btnSubs").onclick = () => {
          TS_METRIC = "subscribers";
          document.getElementById("btnSubs").classList.add("active");
          document.getElementById("btnViews").classList.remove("active");
          renderTs();
        };

        // Retention by format
        document.getElementById("retBars").innerHTML = (data.retention_by_format || []).map((r) => {
          const col = COLOR_MAP[r.channel_alias] || "#38BDF8";
          const pct = r.avg_retention_pct;
          const bar = pct != null
            ? `<div class="bar-fill" style="width:${Math.min(pct,100)}%;background:linear-gradient(90deg, ${col}70, ${col})"></div>`
            : `<div class="bar-lag"></div>`;
          const valTxt = pct != null ? `${pct.toFixed(1)}%${r.has_lag ? " · lag" : ""}` : "LAG · PENDENTE";
          return `<div class="bar-row">
            <div class="bar-meta">
              <span class="bar-label"><span class="dot" style="background:${col}"></span>${esc(r.channel)} · <span class="mono">${esc(r.format)}</span> (n=${r.videos})</span>
              <span class="bar-val" style="${r.has_lag ? "color:var(--status-lag)" : ""}">${esc(valTxt)}</span>
            </div>
            <div class="bar-track">${bar}</div>
          </div>`;
        }).join("") || `<div class="ts-empty">Sem dados de retenção.</div>`;

        // Conversion filters + bars
        const fBox = document.getElementById("convFilters");
        fBox.innerHTML = `<button class="btn active" data-ch="all" type="button">Todos</button>` +
          chs.map((c) => `<button class="btn" data-ch="${esc(c.alias)}" type="button">${esc(c.name.split(" ")[0])}</button>`).join("");
        fBox.querySelectorAll("button").forEach((btn) => {
          btn.onclick = () => {
            CONV_FILTER = btn.dataset.ch;
            fBox.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
            renderConv();
          };
        });
        renderConv();
      })
      .catch(() => {
        document.getElementById("snapPill").textContent = "erro ao carregar";
      });
  </script>
</body>
</html>
"""


def render_dashboard_html() -> HTMLResponse:
    return HTMLResponse(content=DASHBOARD_HTML)
