import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import type { ChannelCard, DashboardPayload, TokenAlertRow } from "./types";

const COLORS = ["#22D3EE", "#C084FC", "#FB923C"];

const nfInt = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 0 });
const nfDec1 = new Intl.NumberFormat("pt-BR", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const nfDec2 = new Intl.NumberFormat("pt-BR", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const dfShort = new Intl.DateTimeFormat("pt-BR", {
  day: "2-digit",
  month: "2-digit",
});

const fmtInt = (n: number | null | undefined): string =>
  n == null ? "—" : nfInt.format(n);
const fmtDec2 = (n: number): string => nfDec2.format(n);
const fmtPct1 = (n: number): string => `${nfDec1.format(n)}%`;
const fmtPct2 = (n: number): string => `${nfDec2.format(n)}%`;
const fmtDate = (iso: string): string => {
  const parsed = new Date(`${iso}T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? iso : dfShort.format(parsed);
};

const STATUS_LABEL: Record<string, string> = {
  active: "ativo",
  provisional: "provisório",
  paused: "pausado",
  planned: "planejado",
};

const formatTokenPill = (
  t: TokenAlertRow
): { cls: string; dotCol: string; pulse: boolean; label: string } => {
  if (t.status === "ok") {
    return {
      cls: "pill-ok",
      dotCol: "var(--status-ok)",
      pulse: false,
      label: `${t.channel_alias} · OK ${fmtInt(t.days_remaining)}d`,
    };
  }
  if (t.status === "expiring_soon") {
    const when = t.days_remaining <= 0 ? "HOJE" : `EM ${fmtInt(t.days_remaining)}d`;
    return {
      cls: "pill-lag",
      dotCol: "var(--status-lag)",
      pulse: false,
      label: `${t.channel_alias} · EXPIRA ${when}`,
    };
  }
  if (t.status === "expired") {
    return {
      cls: "pill-err",
      dotCol: "var(--status-err)",
      pulse: true,
      label: `${t.channel_alias} · EXPIRADO`,
    };
  }
  return {
    cls: "pill-missing",
    dotCol: "var(--text-muted)",
    pulse: false,
    label: `${t.channel_alias} · NÃO CONECTADO`,
  };
};

const lagRatioOf = (c: ChannelCard): number =>
  c.lag_total_videos > 0 ? c.lag_pending / c.lag_total_videos : 0;

export function App() {
  const [data, setData] = useState<DashboardPayload | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [tsMetric, setTsMetric] = useState<"views" | "subscribers">("views");
  const [tsChannel, setTsChannel] = useState<string>("all");
  const [convFilter, setConvFilter] = useState<string>("all");

  const loadDashboard = useCallback(() => {
    setIsLoading(true);
    setError(null);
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
      .catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : "Erro de conexão";
        setError(`Falha ao consultar /dashboard/data (${msg}).`);
      })
      .finally(() => setIsLoading(false));
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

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

  const tokenBanner = useMemo(() => {
    if (!data || data.is_demo) return null;
    const alerts = data.token_alerts.filter(
      (t) => t.status === "expired" || t.status === "expiring_soon" || t.status === "missing"
    );
    if (alerts.length === 0) return null;
    const hasExpired = alerts.some((t) => t.status === "expired");
    const details = alerts
      .map((t) => {
        if (t.status === "expired") return `${t.channel_alias} expirado`;
        if (t.status === "missing") return `${t.channel_alias} não conectado`;
        const when = t.days_remaining <= 0 ? "hoje" : `em ${fmtInt(t.days_remaining)}d`;
        return `${t.channel_alias} expira ${when}`;
      })
      .join(" · ");
    return {
      isErr: hasExpired,
      text: `Saúde OAuth: ${details}.`,
    };
  }, [data]);

  const triage = useMemo(() => {
    const channels = data?.channels ?? [];
    const totalLag = channels.reduce((acc, c) => acc + c.lag_pending, 0);
    const totalVideos = channels.reduce((acc, c) => acc + c.lag_total_videos, 0);
    const activeCount = channels.filter((c) => c.status === "active").length;
    let worst: ChannelCard | null = null;
    for (const c of channels) {
      if (!worst || lagRatioOf(c) > lagRatioOf(worst)) worst = c;
    }
    const worstRatio = worst ? lagRatioOf(worst) : 0;
    return {
      activeCount,
      totalLag,
      totalVideos,
      worstName: worst && worstRatio >= 0.6 ? worst.name : null,
      worstPct: Math.round(worstRatio * 100),
    };
  }, [data]);

  const allDates = useMemo(() => {
    const s = new Set<string>();
    (data?.timeseries ?? []).forEach((ch) => ch.points.forEach((p) => s.add(p.date)));
    return [...s].sort();
  }, [data]);

  const visibleSeries = useMemo(() => {
    const list = data?.timeseries ?? [];
    return tsChannel === "all" ? list : list.filter((s) => s.alias === tsChannel);
  }, [data, tsChannel]);

  const maxTsVal = useMemo(() => {
    let m = 1;
    visibleSeries.forEach((ch) => {
      ch.points.forEach((p) => {
        const val = tsMetric === "views" ? p.views : p.subscribers;
        if (val > m) m = val;
      });
    });
    return m;
  }, [visibleSeries, tsMetric]);

  const yTicks = useMemo(() => {
    const seen = new Map<string, number>();
    [0, 1 / 3, 2 / 3, 1].forEach((ratio) => {
      const value = Math.round(maxTsVal * (1 - ratio));
      const label = fmtInt(value);
      if (!seen.has(label)) {
        seen.set(label, 18 + ratio * (220 - 18 - 32));
      }
    });
    return [...seen.entries()].map(([label, y]) => ({ label, y }));
  }, [maxTsVal]);

  const xTickDates = useMemo(() => {
    if (allDates.length <= 6) return allDates;
    const step = Math.max(1, Math.ceil((allDates.length - 1) / 5));
    return allDates.filter(
      (_, idx) => idx === 0 || idx === allDates.length - 1 || idx % step === 0
    );
  }, [allDates]);

  const latestDate = data?.channels[0]?.snapshot_date ?? allDates[0] ?? null;

  return (
    <>
      {data?.is_demo && (
        <div className="banner banner-demo" role="status">
          MODO PORTFÓLIO · DADOS SIMULADOS (NÃO REFLETE CANAIS REAIS)
        </div>
      )}
      {tokenBanner && (
        <div
          className={`banner ${tokenBanner.isErr ? "banner-err" : "banner-warn"}`}
          role={tokenBanner.isErr ? "alert" : "status"}
        >
          {tokenBanner.text}
        </div>
      )}

      <div className="wrap">
        <header className="topbar">
          <div className="brand">
            <span
              className="dot"
              aria-hidden="true"
              style={{ background: "var(--accent-primary)" }}
            />
            <span className="brand-title">Channel Analytics</span>
            <span className={`pill ${data?.is_demo ? "pill-demo" : "pill-neutral"}`}>
              {data?.is_demo ? "DEMO FAKE · SOMENTE LEITURA" : "INTERNAL · SOMENTE LEITURA"}
            </span>
            <span className="pill pill-neutral mono">
              {latestDate ? `snapshot ${fmtDate(latestDate)}` : "sem snapshot"}
            </span>
          </div>

          <div className="token-strip" aria-label="Saúde dos tokens OAuth">
            {isLoading && !data ? (
              <>
                <span className="skeleton-shimmer skel-pill" />
                <span className="skeleton-shimmer skel-pill" />
              </>
            ) : data?.is_demo ? (
              <span className="pill pill-demo">OAuth desabilitado (modo portfólio)</span>
            ) : (
              (data?.token_alerts ?? []).map((t) => {
                const view = formatTokenPill(t);
                return (
                  <span key={t.channel_alias} className={`pill ${view.cls} mono`}>
                    <span
                      className={`dot ${view.pulse ? "dot-pulse" : ""}`}
                      aria-hidden="true"
                      style={{ background: view.dotCol }}
                    />
                    {view.label}
                  </span>
                );
              })
            )}
          </div>
        </header>

        {isLoading && !data && (
          <main aria-busy="true" aria-label="Carregando painel de canais" className="grid-3">
            {[0, 1, 2].map((i) => (
              <div key={i} className="panel">
                <div className="skeleton-shimmer skel-line" />
                <div className="skeleton-shimmer skel-hero" />
                <div className="kpi-grid">
                  <div className="skeleton-shimmer skel-kpi" />
                  <div className="skeleton-shimmer skel-kpi" />
                  <div className="skeleton-shimmer skel-kpi" />
                  <div className="skeleton-shimmer skel-kpi" />
                </div>
                <div className="skeleton-shimmer skel-next" />
              </div>
            ))}
          </main>
        )}

        {error && (
          <section className="panel-error" role="alert">
            <h2 className="error-title">Não foi possível carregar os dados dos canais</h2>
            <p className="error-detail mono">{error}</p>
            <button type="button" className="btn active" onClick={loadDashboard}>
              Tentar novamente
            </button>
          </section>
        )}

        {data && !error && (
          <>
            <div className="summary-strip">
              <div className="summary-metrics">
                <span>
                  <strong className="mono">{fmtInt(triage.activeCount)}</strong> canais ativos
                </span>
                <span aria-hidden="true">·</span>
                <span>
                  <strong className="mono">
                    {fmtInt(triage.totalLag)}/{fmtInt(triage.totalVideos)}
                  </strong>{" "}
                  vídeos em lag
                </span>
              </div>
              {triage.worstName && (
                <span className="pill pill-lag-high mono">
                  Maior lag: {triage.worstName} ({fmtInt(triage.worstPct)}%)
                </span>
              )}
            </div>

            <section className="grid-3" aria-label="Resumo por canal">
              {data.channels.map((c, idx) => {
                const col = COLORS[idx % COLORS.length];
                const convIsPending =
                  c.subs_per_1k == null && c.conversion_label.includes("pendente");
                const ratio = lagRatioOf(c);
                const isHighLag = ratio >= 0.6;
                const statusText = STATUS_LABEL[c.status] ?? c.status;
                const retPct = c.avg_retention_pct;

                return (
                  <article
                    key={c.alias}
                    className={`panel ch-card ${isHighLag ? "ch-card--high-lag" : ""}`}
                    style={{ "--ch-color": col } as CSSProperties}
                  >
                    <div className="ch-head">
                      <div>
                        <div className="ch-title-row">
                          <span className="dot" aria-hidden="true" style={{ background: col }} />
                          <span className="ch-name">{c.name}</span>
                        </div>
                        <div className="ch-handle">
                          {c.handle || c.alias} · {statusText}
                        </div>
                      </div>
                      <span
                        className={`pill mono ${
                          c.lag_pending === 0
                            ? "pill-ok"
                            : isHighLag
                            ? "pill-lag-high"
                            : "pill-lag"
                        }`}
                      >
                        {c.lag_pending === 0
                          ? "SYNC OK"
                          : isHighLag
                          ? `LAG ALTO · ${c.lag_pending}/${c.lag_total_videos}`
                          : `LAG · ${c.lag_pending}/${c.lag_total_videos}`}
                      </span>
                    </div>

                    <div className="hero-block">
                      <span className="hero-label">Views (Data API · tempo real)</span>
                      <span className="hero-val">{fmtInt(c.data_views)}</span>
                      <div className="hero-contrast">
                        <span>
                          Analytics API: <strong className="mono">{fmtInt(c.analytics_views)}</strong>
                        </span>
                        <span className="pill pill-neutral mono">{c.public_videos} público(s)</span>
                      </div>
                      {c.analytics_window && (
                        <span className="hero-window mono">Janela: {c.analytics_window}</span>
                      )}
                    </div>

                    <div className="kpi-grid">
                      <div className="kpi">
                        <span className="kpi-label">Inscritos atuais</span>
                        <span className="kpi-val">{fmtInt(c.subscribers_current)}</span>
                        <span className="kpi-sub">Data API</span>
                      </div>

                      <div className="kpi">
                        <span className="kpi-label">Retenção média</span>
                        {retPct != null ? (
                          <>
                            <span className="kpi-val">{fmtPct1(retPct)}</span>
                            <span className="kpi-sub">
                              {c.avg_retention_sec != null
                                ? `${fmtInt(c.avg_retention_sec)}s de média`
                                : "Analytics API"}
                            </span>
                            <div className="mini-track" aria-hidden="true">
                              <div
                                className="mini-fill"
                                style={{
                                  width: `${Math.min(Math.max(retPct, 0), 100)}%`,
                                  background: col,
                                }}
                              />
                            </div>
                          </>
                        ) : (
                          <>
                            <span className="kpi-val">
                              {c.avg_retention_sec != null
                                ? `${fmtInt(c.avg_retention_sec)}s`
                                : "—"}
                            </span>
                            <span className="kpi-sub kpi-sub--lag">% em lag · pendente</span>
                            <div className="mini-track mini-track--pending" aria-hidden="true" />
                          </>
                        )}
                      </div>

                      <div className="kpi">
                        <span className="kpi-label">Conversão / 1k</span>
                        <span className={`kpi-val ${convIsPending ? "kpi-val--pending" : ""}`}>
                          {convIsPending
                            ? "Pendente"
                            : c.subs_per_1k != null
                            ? fmtDec2(c.subs_per_1k)
                            : c.conversion_label}
                        </span>
                        <span className={`kpi-sub ${convIsPending ? "kpi-sub--lag" : ""}`}>
                          {convIsPending ? "aguardando Analytics" : "insc. consolidados"}
                        </span>
                      </div>

                      <div className="kpi">
                        <span className="kpi-label">CTR / Impressões</span>
                        {c.ctr_pct != null ? (
                          <>
                            <span className="kpi-val">{fmtPct2(c.ctr_pct)}</span>
                            <span className="kpi-sub">
                              {c.impressions_total != null
                                ? `${fmtInt(c.impressions_total)} imp.`
                                : "Reporting API"}
                            </span>
                          </>
                        ) : (
                          <>
                            <div>
                              <span
                                className="pill pill-lag mono"
                                title="YouTube Reporting API leva até 48h para consolidar CTR. Sem estimativa."
                              >
                                {c.ctr_status === "pendente_48h_reporting_api"
                                  ? "PENDENTE ≤48h"
                                  : "INDISPONÍVEL"}
                              </span>
                            </div>
                            <span className="kpi-sub">sem estimativa</span>
                          </>
                        )}
                      </div>
                    </div>

                    {c.top_video && (
                      <div className="top-video">
                        <span className="top-video-label">Top vídeo</span>
                        <span className="top-video-title" title={c.top_video}>
                          {c.top_video}
                        </span>
                      </div>
                    )}

                    <div className="next-test">
                      <div className="next-head">Próximo Teste</div>
                      <div className="next-body">{c.next_test}</div>
                    </div>
                  </article>
                );
              })}
            </section>

            {allDates.length <= 1 ? (
              <section className="ts-slim" aria-label="Status da série temporal">
                <div className="ts-slim-left">
                  <span
                    className="dot"
                    aria-hidden="true"
                    style={{ background: "var(--accent-primary)" }}
                  />
                  <span>Série temporal em formação</span>
                  <span className="pill pill-neutral mono">
                    {allDates.length === 1 ? `1 coleta (${fmtDate(allDates[0])})` : "0 coletas"}
                  </span>
                </div>
                <span className="ts-slim-right">
                  A curva de views e inscritos será exibida automaticamente a partir de 2 dias
                  coletados.
                </span>
              </section>
            ) : (
              <section className="panel">
                <div className="panel-head">
                  <div className="panel-title-group">
                    <h2 className="panel-title">Views e Inscritos no Tempo (Data API)</h2>
                  </div>
                  <div className="controls">
                    <button
                      type="button"
                      className={`btn ${tsChannel === "all" ? "active" : ""}`}
                      aria-pressed={tsChannel === "all"}
                      onClick={() => setTsChannel("all")}
                    >
                      Todos
                    </button>
                    {data.channels.map((c) => (
                      <button
                        key={c.alias}
                        type="button"
                        className={`btn btn-filter ${tsChannel === c.alias ? "active" : ""}`}
                        aria-pressed={tsChannel === c.alias}
                        title={c.name}
                        onClick={() => setTsChannel(c.alias)}
                      >
                        <span
                          className="dot"
                          aria-hidden="true"
                          style={{ background: colorMap[c.alias] || "#38BDF8" }}
                        />
                        {c.name}
                      </button>
                    ))}
                    <button
                      type="button"
                      className={`btn ${tsMetric === "views" ? "active" : ""}`}
                      aria-pressed={tsMetric === "views"}
                      onClick={() => setTsMetric("views")}
                    >
                      Views
                    </button>
                    <button
                      type="button"
                      className={`btn ${tsMetric === "subscribers" ? "active" : ""}`}
                      aria-pressed={tsMetric === "subscribers"}
                      onClick={() => setTsMetric("subscribers")}
                    >
                      Inscritos
                    </button>
                  </div>
                </div>

                <div className="chart-scroll-wrap">
                  <svg
                    className="ts-svg"
                    viewBox="0 0 720 220"
                    role="img"
                    aria-label={`Série temporal de ${
                      tsMetric === "views" ? "views" : "inscritos"
                    } por canal`}
                  >
                    <title>
                      {`Evolução diária de ${
                        tsMetric === "views" ? "views" : "inscritos"
                      } (Data API)`}
                    </title>
                    {yTicks.map((t) => (
                      <g key={t.label}>
                        <line
                          x1={64}
                          y1={t.y}
                          x2={700}
                          y2={t.y}
                          stroke="rgba(148,163,184,0.1)"
                        />
                        <text
                          x={56}
                          y={t.y + 4}
                          textAnchor="end"
                          fill="var(--text-muted)"
                          fontSize="12"
                          fontFamily="monospace"
                        >
                          {t.label}
                        </text>
                      </g>
                    ))}
                    {visibleSeries.map((s) => {
                      const col = colorMap[s.alias] || "#38BDF8";
                      const coords = s.points.map((p) => {
                        const x =
                          64 +
                          (allDates.indexOf(p.date) / Math.max(allDates.length - 1, 1)) * 636;
                        const v = tsMetric === "views" ? p.views : p.subscribers;
                        const y = 18 + (1 - v / maxTsVal) * (220 - 18 - 32);
                        return { x, y, date: p.date, v };
                      });
                      const pts = coords.map((c) => `${c.x},${c.y}`).join(" ");
                      return (
                        <g key={s.alias}>
                          <polyline
                            fill="none"
                            stroke={col}
                            strokeWidth={2.2}
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            points={pts}
                          />
                          {coords.map((c) => (
                            <circle
                              key={`${s.alias}-${c.date}`}
                              cx={c.x}
                              cy={c.y}
                              r={3.5}
                              fill="var(--bg-surface-1)"
                              stroke={col}
                              strokeWidth={2}
                            >
                              <title>{`${s.name} · ${fmtDate(c.date)}: ${fmtInt(c.v)}`}</title>
                            </circle>
                          ))}
                        </g>
                      );
                    })}
                    {xTickDates.map((d) => {
                      const x =
                        64 + (allDates.indexOf(d) / Math.max(allDates.length - 1, 1)) * 636;
                      return (
                        <text
                          key={d}
                          x={x}
                          y={210}
                          textAnchor="middle"
                          fill="var(--text-muted)"
                          fontSize="12"
                          fontFamily="monospace"
                        >
                          {fmtDate(d)}
                        </text>
                      );
                    })}
                  </svg>
                </div>
              </section>
            )}

            <section className="grid-5-7">
              <div className="panel">
                <div className="panel-head">
                  <div className="panel-title-group">
                    <h2 className="panel-title">Retenção Média por Formato</h2>
                    <span className="panel-subtitle">Percentual médio retido via Analytics API</span>
                  </div>
                  <span className="pill pill-neutral">Analytics API</span>
                </div>
                <div className="bars">
                  {data.retention_by_format.map((r) => {
                    const col = colorMap[r.channel_alias] || "#38BDF8";
                    const labelText = `${r.channel} · ${r.format} (n=${r.videos})`;
                    return (
                      <div key={`${r.channel_alias}-${r.format}`} className="bar-row">
                        <div className="bar-meta">
                          <span className="bar-label" title={labelText}>
                            <span className="dot" aria-hidden="true" style={{ background: col }} />
                            <span className="bar-label-text">
                              {r.channel} · <span className="mono">{r.format}</span> (n={r.videos})
                            </span>
                          </span>
                          <span className={`bar-val ${r.has_lag ? "bar-val--lag" : ""}`}>
                            {r.avg_retention_pct != null
                              ? `${fmtPct1(r.avg_retention_pct)}${r.has_lag ? " · lag" : ""}`
                              : "LAG · PENDENTE"}
                          </span>
                        </div>
                        <div className="bar-track">
                          {r.avg_retention_pct != null ? (
                            <div
                              className="bar-fill"
                              style={{
                                width: `${Math.min(Math.max(r.avg_retention_pct, 0), 100)}%`,
                                background: `linear-gradient(90deg, ${col}70, ${col})`,
                              }}
                            />
                          ) : (
                            <div className="bar-lag" aria-label="Dado pendente por lag" />
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="panel">
                <div className="panel-head">
                  <div className="panel-title-group">
                    <h2 className="panel-title">Conversão por Vídeo (insc./1k views)</h2>
                    <span className="panel-subtitle">
                      Consolidado via Analytics API · vídeos recentes via Data API aparecem em lag
                    </span>
                  </div>
                  <div className="controls">
                    <button
                      type="button"
                      className={`btn ${convFilter === "all" ? "active" : ""}`}
                      aria-pressed={convFilter === "all"}
                      onClick={() => setConvFilter("all")}
                    >
                      Todos
                    </button>
                    {data.channels.map((c) => (
                      <button
                        key={c.alias}
                        type="button"
                        className={`btn btn-filter ${convFilter === c.alias ? "active" : ""}`}
                        aria-pressed={convFilter === c.alias}
                        title={c.name}
                        onClick={() => setConvFilter(c.alias)}
                      >
                        {c.name}
                      </button>
                    ))}
                  </div>
                </div>

                {filteredConv.length === 0 ? (
                  <div className="empty-box">
                    <span>Nenhum vídeo disponível para este filtro.</span>
                    {convFilter !== "all" && (
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setConvFilter("all")}
                      >
                        Ver todos os canais
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="bars">
                    {filteredConv.map((v) => {
                      const col = colorMap[v.channel_alias] || "#38BDF8";
                      const isLagTotal = v.lag_status === "lag_total";
                      const isLagParcial = v.lag_status === "lag_parcial";
                      const isLag = isLagTotal || isLagParcial;
                      const w =
                        !isLag && v.subs_per_1k != null
                          ? Math.max(4, Math.min((v.subs_per_1k / maxConv) * 100, 100))
                          : 0;
                      const lagTitle = isLagTotal
                        ? "Analytics API ainda não consolidou dados deste vídeo."
                        : "Views já disponíveis na Data API; conversão aguarda fechamento da Analytics API.";
                      return (
                        <div key={v.video_id} className="bar-row">
                          <div className="bar-meta">
                            <span className="bar-label" title={v.title}>
                              <span
                                className="dot"
                                aria-hidden="true"
                                style={{ background: col }}
                              />
                              <span className="bar-label-text">{v.title}</span>
                            </span>
                            <span
                              className={`bar-val ${isLag ? "bar-val--lag" : ""}`}
                              title={isLag ? lagTitle : undefined}
                            >
                              {isLagTotal
                                ? `LAG TOTAL · SEM ANALYTICS (${fmtInt(v.data_views)} views)`
                                : isLagParcial
                                ? `LAG PARCIAL · EM CONSOLIDAÇÃO (${fmtInt(v.data_views)} views)`
                                : v.subs_per_1k != null
                                ? `${fmtDec2(v.subs_per_1k)}/1k · ${fmtInt(v.data_views)} views`
                                : "—"}
                            </span>
                          </div>
                          <div className="bar-track">
                            {isLag ? (
                              <div
                                className={`bar-lag ${isLagParcial ? "bar-lag--partial" : ""}`}
                                aria-label={lagTitle}
                              />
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
                )}
              </div>
            </section>
          </>
        )}

        <footer>
          <span>
            Data API v3 (tempo real) + Analytics API v2 (atraso 24–72h) + Reporting API (CTR).
          </span>
          <span>Sem upload, edição ou segredos expostos. Pendências nunca viram zero.</span>
        </footer>
      </div>
    </>
  );
}
