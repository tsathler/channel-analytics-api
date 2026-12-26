export interface ChannelCard {
  alias: string;
  name: string;
  handle: string;
  status: string;
  public_videos: number;
  data_views: number | null;
  data_views_sum: number;
  subscribers_current: number | null;
  analytics_views: number | null;
  avg_retention_sec: number | null;
  avg_retention_pct: number | null;
  subs_per_1k: number | null;
  conversion_label: string;
  lag_pending: number;
  lag_total_videos: number;
  ctr_status: string;
  ctr_pct: number | null;
  impressions_total: number | null;
  top_video: string;
  next_test: string;
  snapshot_date: string | null;
  analytics_window: string | null;
}

export interface TimePoint {
  date: string;
  views: number;
  subscribers: number;
}

export interface ChannelSeries {
  alias: string;
  name: string;
  points: TimePoint[];
}

export interface RetentionFormatRow {
  channel_alias: string;
  channel: string;
  format: string;
  videos: number;
  avg_retention_pct: number | null;
  has_lag: boolean;
}

export interface ConversionVideoRow {
  channel_alias: string;
  channel: string;
  video_id: string;
  title: string;
  data_views: number;
  subs_per_1k: number | null;
  lag_status: string;
}

export interface TokenAlertRow {
  channel_alias: string;
  name: string;
  status: "ok" | "expiring_soon" | "expired" | "missing" | string;
  alert: boolean;
  estimated_expires_at: string | null;
  days_remaining: number;
}

export interface DashboardPayload {
  readonly: boolean;
  is_demo: boolean;
  channels: ChannelCard[];
  timeseries: ChannelSeries[];
  retention_by_format: RetentionFormatRow[];
  conversion_by_video: ConversionVideoRow[];
  token_alerts: TokenAlertRow[];
}
