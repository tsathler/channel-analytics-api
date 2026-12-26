"""Dashboard simples de tela única (somente leitura, sem login novo, sem segredos)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Channel
from .reporter import _summarize_by_key
from .security import mask_sensitive, sanitize_untrusted_text


def build_dashboard_payload(
    db: Session,
    get_metrics_fn,
    lag_days_threshold: int,
    min_sample_views: int,
) -> dict[str, Any]:
    channels = db.execute(select(Channel).order_by(Channel.alias)).scalars().all()
    items: list[dict[str, Any]] = []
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
    return mask_sensitive({"readonly": True, "channels": items})


DASHBOARD_HTML = """<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Channel Analytics — Dashboard</title>
  <style>
    :root {
      --bg: #0f1115;
      --card: #171a21;
      --border: #262b36;
      --text: #e8ecf2;
      --muted: #8b95a7;
      --accent: #4f8cff;
      --ok: #2ecc71;
      --warn: #f5a623;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 28px 20px 48px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg); color: var(--text);
    }
    .wrap { max-width: 1120px; margin: 0 auto; }
    header { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 8px; margin-bottom: 24px; }
    h1 { margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }
    .sub { color: var(--muted); font-size: 0.9rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 16px; margin-bottom: 24px; }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 18px 20px; display: flex; flex-direction: column; gap: 12px;
    }
    .card-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .ch-name { font-size: 1.12rem; font-weight: 600; }
    .ch-handle { color: var(--muted); font-size: 0.85rem; }
    .badge { font-size: 0.72rem; padding: 3px 8px; border-radius: 999px; font-weight: 600; text-transform: uppercase; }
    .badge-ok { background: rgba(46,204,113,.15); color: var(--ok); }
    .badge-warn { background: rgba(245,166,35,.15); color: var(--warn); }
    .kpis { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .kpi { background: rgba(255,255,255,.02); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
    .kpi-label { font-size: 0.72rem; color: var(--muted); margin-bottom: 4px; }
    .kpi-val { font-size: 1.05rem; font-weight: 600; }
    .note { font-size: 0.82rem; color: var(--muted); line-height: 1.4; border-top: 1px solid var(--border); padding-top: 10px; }
    .note strong { color: var(--text); }
    table { width: 100%; border-collapse: collapse; background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }
    th, td { padding: 11px 14px; text-align: left; border-bottom: 1px solid var(--border); font-size: 0.86rem; }
    th { color: var(--muted); font-weight: 500; font-size: 0.78rem; text-transform: uppercase; }
    tr:last-child td { border-bottom: none; }
    .mono { font-variant-numeric: tabular-nums; }
    footer { margin-top: 18px; font-size: 0.78rem; color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>Channel Analytics</h1>
        <div class="sub">Visão consolidada somente leitura · Data API (tempo real) vs Analytics API (com lag)</div>
      </div>
      <div class="sub" id="updated">Carregando…</div>
    </header>
    <section class="grid" id="cards"></section>
    <table>
      <thead>
        <tr>
          <th>Canal</th>
          <th>Views (Data)</th>
          <th>Inscritos atuais</th>
          <th>Views (Ana.)</th>
          <th>Retenção</th>
          <th>Conversão</th>
          <th>Lag</th>
          <th>CTR</th>
          <th>Próximo teste</th>
        </tr>
      </thead>
      <tbody id="rows"></tbody>
    </table>
    <footer>Sem upload, edição ou exposição de segredos. CTR só aparece quando entregue pela YouTube Reporting API (nunca estimado).</footer>
  </div>
  <script>
    const fmt = (n) => (n === null || n === undefined) ? "—" : Number(n).toLocaleString("pt-BR");
    const fmtCtr = (c) => {
      if (c.ctr_pct !== null && c.ctr_pct !== undefined) return `${c.ctr_pct.toFixed(2)}%`;
      if (c.ctr_status === "pendente_48h_reporting_api") return "pendente (≤48h)";
      return "indisponível";
    };
    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[m]));
    fetch("/dashboard/data")
      .then((r) => r.json())
      .then((data) => {
        const chs = data.channels || [];
        document.getElementById("updated").textContent = `${chs.length} canal(is) · somente leitura`;
        const cards = document.getElementById("cards");
        const rows = document.getElementById("rows");
        cards.innerHTML = "";
        rows.innerHTML = "";
        for (const c of chs) {
          const lagBadge = c.lag_pending > 0
            ? `<span class="badge badge-warn">${c.lag_pending}/${c.lag_total_videos} lag</span>`
            : `<span class="badge badge-ok">consolidado</span>`;
          cards.insertAdjacentHTML("beforeend", `
            <article class="card">
              <div class="card-head">
                <div>
                  <div class="ch-name">${esc(c.name)}</div>
                  <div class="ch-handle">${esc(c.handle || c.alias)} · ${esc(c.status)}</div>
                </div>
                ${lagBadge}
              </div>
              <div class="kpis">
                <div class="kpi"><div class="kpi-label">Views (Data API)</div><div class="kpi-val mono">${fmt(c.data_views)}</div></div>
                <div class="kpi"><div class="kpi-label">Inscritos atuais</div><div class="kpi-val mono">${fmt(c.subscribers_current)}</div></div>
                <div class="kpi"><div class="kpi-label">Retenção média (Ana.)</div><div class="kpi-val mono">${c.avg_retention_sec !== null && c.avg_retention_sec !== undefined ? c.avg_retention_sec.toFixed(0) + "s" : "—"}</div></div>
                <div class="kpi"><div class="kpi-label">Conversão (Ana.)</div><div class="kpi-val mono">${esc(c.conversion_label)}</div></div>
                <div class="kpi"><div class="kpi-label">CTR</div><div class="kpi-val mono">${esc(fmtCtr(c))}</div></div>
                <div class="kpi"><div class="kpi-label">Impressões</div><div class="kpi-val mono">${fmt(c.impressions_total)}</div></div>
              </div>
              <div class="note"><strong>Próximo teste:</strong> ${esc(c.next_test)}</div>
            </article>
          `);
          rows.insertAdjacentHTML("beforeend", `
            <tr>
              <td><strong>${esc(c.name)}</strong><br><span class="ch-handle">${esc(c.handle || c.alias)}</span></td>
              <td class="mono">${fmt(c.data_views)}</td>
              <td class="mono">${fmt(c.subscribers_current)}</td>
              <td class="mono">${fmt(c.analytics_views)}</td>
              <td class="mono">${c.avg_retention_sec !== null && c.avg_retention_sec !== undefined ? c.avg_retention_sec.toFixed(0) + "s" : "—"}</td>
              <td class="mono">${esc(c.conversion_label)}</td>
              <td class="mono">${c.lag_pending}/${c.lag_total_videos}</td>
              <td class="mono">${esc(fmtCtr(c))}</td>
              <td>${esc(c.next_test)}</td>
            </tr>
          `);
        }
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
