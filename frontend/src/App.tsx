import { useEffect, useMemo, useState, type CSSProperties } from "react";
import type { ChannelCard, DashboardPayload } from "./types";

const COLORS = ["#22D3EE", "#C084FC", "#FB923C"];

const fmt = (n: number | null | undefined): string =>
  n == null ? "—" : Number(n).toLocaleString("pt-BR");

const fmtCtr = (c: ChannelCard, isDemo: boolean): string => {
  if (c.ctr_pct != null) return `${c.ctr_pct.toFixed(2)}%${isDemo ? " DEMO" : ""}`;
  if (c.ctr_status === "pendente_48h_reporting_api") return "PENDENTE ≤48h";
  return "INDISPONÍVEL";
};

export function App() {
  const [data, setData] = useState<DashboardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tsMetric, setTsMetric] = useState<"views" | "subscribers">("views");
  const [convFilter, setConvFilter] = useState<string>("all");

  useEffect(() => {
    fetch("/dashboard/data")
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json() as Promise<DashboardPayload>;
      })
      .then((payload) => {
        setData(payload);
        if (payload.is_demo) {
          document.body.classList.add("demo-mode");
        } else {
          document.body.classList.remove("demo-mode");
        }
      })
      .catch(() => setError("Erro ao carregar dados da API."));
  }, []);

  const colorMap = useMemo(() => {
    const map: Record<string, string> = {};
    (data?.channels ?? []).forEach((ch, idx) => {
      map[ch.alias] = COLORS[idx % COLORS.length];
    });
    return map;
  }, [data]);

  const filteredConv = useMemo(() => {
    const rows = data?.conversion_by_video ?? [];
    return convFilter === "all" ? rows : rows.filter((v) => v.channel_alias === convFilter);
  }, [data, convFilter]);

  const maxConv = useMemo(
    () => Math.max(...filteredConv.map((v) => v.subs_per_1k ?? 0), 1),
    [filteredConv]
  );

  const hasExpiredToken = (data?.token_alerts ?? []).some((t) => t.status === "expired");
  const allDates = useMemo(() => {
    const s = new Set<string>();
    (data?.timeseries ?? []).forEach((ch) => ch.points.forEach((p) => s.add(p.date)));
    return [...s].sort();
  }, [data]);

  const maxTsVal = useMemo(() => {
    let m = 1;
    (data?.timeseries ?? []).forEach((ch) => {
      ch.points.forEach((p) => {
        const val = tsMetric === "views" ? p.views : p.subscribers;
        if (val > m) m = val;
      });
    });
    return m;
  }, [data, tsMetric]);

  return (
    <>
      {data?.is_demo && (
        <div className="banner banner-demo">
          MODO PORTFÓLIO · DADOS SIMULADOS (NÃO REFLETE CANAIS REAIS)
        </div>
      )}
      {!data?.is_demo && hasExpiredToken && (
        <div className="banner banner-err">
          ATENÇÃO: há token OAuth expirado — execute auth-channel para retomar a coleta.
        </div>
      )}

      <div className="wrap">
        <header className="topbar">
          <div className="brand">
            <span className="dot" style={{ background: "var(--accent-primary)" }} />
            <span className="brand-title">Channel Analytics</span>
            <span className={`pill ${data?.is_demo ? "pill-demo" : "pill-neutral"}`}>
              {data?.is_demo ? "DEMO FAKE · SOMENTE LEITURA" : "INTERNAL · SOMENTE LEITURA"}
            </span>
            <span className="pill pill-neutral mono">
              {error ? error : `snapshot ${data?.channels[0]?.snapshot_date ?? "—"}`}
            </span>
          </div>

          <div className="token-strip">
            {data?.is_demo ? (
              <span className="pill pill-demo">OAuth desabilitado (modo portfólio)</span>
            ) : (
              (data?.token_alerts ?? []).map((t) => {
                const cls =
                  t.status === "ok"
                    ? "pill-ok"
                    : t.status === "expiring_soon"
                    ? "pill-lag"
                    : "pill-err";
                const dotCol =
                  t.status === "ok"
                    ? "var(--status-ok)"
                    : t.status === "expiring_soon"
                    ? "var(--status-lag)"
                    : "var(--status-err)";
                const label =
                  t.status === "ok"
                    ? `${t.channel_alias} · OK ${t.days_remaining}d`
                    : `${t.channel_alias} · ${t.status.toUpperCase()}`;
                return (
                  <span key={t.channel_alias} className={`pill ${cls} mono`}>
                    <span
                      className={`dot ${t.status === "expired" ? "dot-pulse" : ""}`}
                      style={{ background: dotCol }}
                    />
                    {label}
                  </span>
                );
              })
            )}
          </div>
        </header>

        <section className="grid-3">
          {(data?.channels ?? []).map((c, idx) => {
            const col = COLORS[idx % COLORS.length];
            const convIsPending =
              c.subs_per_1k == null && c.conversion_label.includes("pendente");
            const retBar =
              c.avg_retention_pct != null ? Math.min(c.avg_retention_pct, 100) : 0;
            return (
              <article
                key={c.alias}
                className="panel ch-card"
                style={{ "--ch-color": col } as CSSProperties}
              >
                <div className="ch-head">
                  <div>
                    <div className="ch-title-row">
                      <span className="dot" style={{ background: col }} />
                      <span className="ch-name">{c.name}</span>
                    </div>
                    <div className="ch-handle">
                      {c.handle || c.alias} · {c.status}
                    </div>
                  </div>
                  <span className={`pill mono ${c.lag_pending > 0 ? "pill-lag" : "pill-ok"}`}>
                    {c.lag_pending > 0 ? `LAG ${c.lag_pending}/${c.lag_total_videos}` : "SYNC OK"}
                  </span>
                </div>

                <div className="hero-block">
                  <span className="hero-label">Views (Data API · realtime)</span>
                  <span className="hero-val">{fmt(c.data_views)}</span>
                  <div className="hero-contrast">
                    <span>
                      Analytics API: <strong className="mono">{fmt(c.analytics_views)}</strong>
                    </span>
                    <span className="pill pill-neutral mono">{c.public_videos} público(s)</span>
                  </div>
                </div>

                <div className="kpi-grid">
                  <div className="kpi">
                    <span className="kpi-label">Inscritos atuais</span>
                    <span className="kpi-val">{fmt(c.subscribers_current)}</span>
                    <span className="kpi-sub">Data API</span>
                  </div>
                  <div className="kpi">
                    <span className="kpi-label">Retenção média</span>
                    <span className="kpi-val">
                      {c.avg_retention_sec != null ? `${c.avg_retention_sec.toFixed(0)}s` : "—"}
                    </span>
                    <div className="mini-track">
                      <div className="mini-fill" style={{ width: `${retBar}%`, background: col }} />
                    </div>
                  </div>
                  <div className="kpi">
                    <span className="kpi-label">Conversão / 1k</span>
                    <span
                      className="kpi-val"
                      style={
                        convIsPending
                          ? { color: "var(--status-lag)", fontSize: "13px" }
                          : undefined
                      }
                    >
                      {convIsPending ? "—" : c.conversion_label}
                    </span>
                    <span className="kpi-sub">
                      {convIsPending ? "aguardando Analytics" : "insc. consolidados"}
                    </span>
                  </div>
                  <div className="kpi">
                    <span className="kpi-label">CTR / Impressões</span>
                    <div>
                      <span
                        className={`pill mono ${
                          c.ctr_pct != null
                            ? data?.is_demo
                              ? "pill-demo"
                              : "pill-ok"
                            : "pill-lag"
                        }`}
                        title="YouTube Reporting API leva até 48h para consolidar CTR. Sem estimativa."
                      >
                        {fmtCtr(c, Boolean(data?.is_demo))}
                      </span>
                    </div>
                    <span className="kpi-sub">
                      {c.impressions_total != null
                        ? `${fmt(c.impressions_total)} imp.`
                        : "sem estimativa"}
                    </span>
                  </div>
                </div>

                <div className="next-test">
                  <div className="next-head">Próximo Teste</div>
                  <div className="next-body">{c.next_test}</div>
                </div>
              </article>
            );
          })}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2 className="panel-title">Views e Inscritos no Tempo (Data API)</h2>
            <div className="controls">
              <button
                type="button"
                className={`btn ${tsMetric === "views" ? "active" : ""}`}
                onClick={() => setTsMetric("views")}
              >
                Views
              </button>
              <button
                type="button"
                className={`btn ${tsMetric === "subscribers" ? "active" : ""}`}
                onClick={() => setTsMetric("subscribers")}
              >
                Inscritos
              </button>
            </div>
          </div>

          {allDates.length === 0 ? (
            <div className="empty">Sem snapshots diários ainda.</div>
          ) : allDates.length === 1 ? (
            <div className="ts-single">
              {(data?.timeseries ?? []).map((s) => {
                const p = s.points[0];
                const col = colorMap[s.alias] || "#38BDF8";
                const val = p ? (tsMetric === "views" ? p.views : p.subscribers) : null;
                return (
                  <div
                    key={s.alias}
                    className="ts-node"
                    style={{ borderTop: `2px solid ${col}` }}
                  >
                    <span className="hero-label">
                      {s.name} · {allDates[0]}
                    </span>
                    <span className="ts-node-val" style={{ color: col }}>
                      {fmt(val)}
                    </span>
                    <span className="kpi-sub">
                      {tsMetric === "views" ? "views totais" : "inscritos atuais"} · 1º ponto coletado
                    </span>
                  </div>
                );
              })}
            </div>
          ) : (
            <svg className="ts-svg" viewBox="0 0 960 210">
              {[0, 0.33, 0.66, 1].map((t) => {
                const y = 18 + t * (210 - 18 - 28);
                const lv = Math.round(maxTsVal * (1 - t));
                return (
                  <g key={t}>
                    <line x1={56} y1={y} x2={940} y2={y} stroke="rgba(148,163,184,0.08)" />
                    <text
                      x={48}
                      y={y + 4}
                      textAnchor="end"
                      fill="#64748B"
                      fontSize="10"
                      fontFamily="monospace"
                    >
                      {fmt(lv)}
                    </text>
                  </g>
                );
              })}
              {(data?.timeseries ?? []).map((s) => {
                const col = colorMap[s.alias] || "#38BDF8";
                const pts = s.points
                  .map((p) => {
                    const x =
                      56 + (allDates.indexOf(p.date) / Math.max(allDates.length - 1, 1)) * 884;
                    const v = tsMetric === "views" ? p.views : p.subscribers;
                    const y = 18 + (1 - v / maxTsVal) * (210 - 18 - 28);
                    return `${x},${y}`;
                  })
                  .join(" ");
                return (
                  <polyline
                    key={s.alias}
                    fill="none"
                    stroke={col}
                    strokeWidth={2.2}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    points={pts}
                  />
                );
              })}
              {allDates.map((d) => {
                const x = 56 + (allDates.indexOf(d) / Math.max(allDates.length - 1, 1)) * 884;
                return (
                  <text
                    key={d}
                    x={x}
                    y={202}
                    textAnchor="middle"
                    fill="#64748B"
                    fontSize="10"
                    fontFamily="monospace"
                  >
                    {d.slice(5)}
                  </text>
                );
              })}
            </svg>
          )}
        </section>

        <section className="grid-5-7">
          <div className="panel">
            <div className="panel-head">
              <h2 className="panel-title">Retenção Média por Formato</h2>
              <span className="pill pill-neutral">Analytics API</span>
            </div>
            <div className="bars">
              {(data?.retention_by_format ?? []).map((r) => {
                const col = colorMap[r.channel_alias] || "#38BDF8";
                return (
                  <div key={`${r.channel_alias}-${r.format}`} className="bar-row">
                    <div className="bar-meta">
                      <span className="bar-label">
                        <span className="dot" style={{ background: col }} />
                        {r.channel} · <span className="mono">{r.format}</span> (n={r.videos})
                      </span>
                      <span
                        className="bar-val"
                        style={r.has_lag ? { color: "var(--status-lag)" } : undefined}
                      >
                        {r.avg_retention_pct != null
                          ? `${r.avg_retention_pct.toFixed(1)}%${r.has_lag ? " · lag" : ""}`
                          : "LAG · PENDENTE"}
                      </span>
                    </div>
                    <div className="bar-track">
                      {r.avg_retention_pct != null ? (
                        <div
                          className="bar-fill"
                          style={{
                            width: `${Math.min(r.avg_retention_pct, 100)}%`,
                            background: `linear-gradient(90deg, ${col}70, ${col})`,
                          }}
                        />
                      ) : (
                        <div className="bar-lag" />
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="panel">
            <div className="panel-head">
              <h2 className="panel-title">Conversão por Vídeo (insc./1k views)</h2>
              <div className="controls">
                <button
                  type="button"
                  className={`btn ${convFilter === "all" ? "active" : ""}`}
                  onClick={() => setConvFilter("all")}
                >
                  Todos
                </button>
                {(data?.channels ?? []).map((c) => (
                  <button
                    key={c.alias}
                    type="button"
                    className={`btn ${convFilter === c.alias ? "active" : ""}`}
                    onClick={() => setConvFilter(c.alias)}
                  >
                    {c.name.split(" ")[0]}
                  </button>
                ))}
              </div>
            </div>
            <div className="bars">
              {filteredConv.map((v) => {
                const col = colorMap[v.channel_alias] || "#38BDF8";
                const isLag = v.lag_status === "lag_total" || v.lag_status === "lag_parcial";
                const w =
                  !isLag && v.subs_per_1k != null
                    ? Math.max(4, Math.min((v.subs_per_1k / maxConv) * 100, 100))
                    : 0;
                return (
                  <div key={v.video_id} className="bar-row">
                    <div className="bar-meta">
                      <span className="bar-label">
                        <span className="dot" style={{ background: col }} />
                        {v.title}
                      </span>
                      <span
                        className="bar-val"
                        style={isLag ? { color: "var(--status-lag)" } : undefined}
                      >
                        {isLag
                          ? `LAG · PENDENTE (${fmt(v.data_views)} views)`
                          : v.subs_per_1k != null
                          ? `${v.subs_per_1k.toFixed(2)}/1k · ${fmt(v.data_views)} views`
                          : "—"}
                      </span>
                    </div>
                    <div className="bar-track">
                      {isLag ? (
                        <div className="bar-lag" />
                      ) : (
                        <div
                          className="bar-fill"
                          style={{
                            width: `${w}%`,
                            background: `linear-gradient(90deg, ${col}70, ${col})`,
                          }}
                        />
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        <footer>
          <span>Data API v3 (tempo real) + Analytics API v2 (atraso 24–72h) + Reporting API (CTR).</span>
          <span>Sem upload, edição ou segredos expostos. Pendências nunca viram zero.</span>
        </footer>
      </div>
    </>
  );
}
