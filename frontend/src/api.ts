const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "";

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} — ${path}`);
  return res.json() as Promise<T>;
}

export type Route = { route_id: string; short_name: string; long_name: string; color: string | null; text_color: string | null };
export type Stop = {
  stop_id: string; stop_code: string | null; name: string; lat: number; lon: number;
  direction_id: number; stop_order: number; headsign: string | null;
};
export type Shape = { direction_id: number; shape_id: string; headsign: string | null; points: [number, number][] };
export type Vehicle = {
  vehicle_id: string; trip_id: string | null; direction_id: number | null; headsign: string | null;
  lat: number; lon: number; bearing: number | null; speed_kmh: number | null; on_route: boolean;
  current_status: string | null; observed_at: string; age_s: number;
};
export type Eta = { arrival: string; minutes: number; lower: string | null; upper: string | null };
export type Arrival = {
  trip_id: string; vehicle_id: string | null; headsign: string | null; direction_id: number | null;
  official: Eta; scheduled: Eta | null; baseline: Eta | null; ml: Eta | null;
  dist_remaining_m: number | null; stops_away: number | null; vehicle_age_s: number | null;
};
export type StopArrivals = { stop: Stop | null; generated_at: string; model_version: string | null; arrivals: Arrival[] };
export type MethodMetrics = { n: number; mae_s: number | null; rmse_s: number | null; bias_s: number | null; within_60s_pct: number | null };
export type HorizonEval = { horizon_min: number; n: number; methods: Record<string, MethodMetrics> };
export type Evaluation = {
  route_id: string; days: number; n_labelled: number; model_versions: string[];
  all_methods: HorizonEval[]; with_ml: HorizonEval[];
  by_hour: { hour: number; n: number; methods: Record<string, MethodMetrics> }[];
};
export type Health = {
  status: string; database: boolean; last_poll_at: string | null; last_poll_status: string | null;
  seconds_since_last_poll: number | null; model_version: string | null; feed_version: string | null;
};
export type ModelSummary = {
  model_version: string; selected_model: string;
  rows: Record<string, number>; service_days: Record<string, number>; date_range: [string, string];
  test_mae_s: Record<string, number>; improvement_vs_official_pct: number;
  improvement_vs_official_pct_ci95: [number, number]; interval_coverage_80: number;
  intervals_published: boolean; claim_supported: boolean;
};
export type ModelInfo = {
  loaded: boolean;
  metadata: { version: string; model_name: string; trained_at: string } | null;
  report: {
    summary: ModelSummary;
    test_by_horizon: Record<string, Record<string, { n: number; mae_s?: number; rmse_s?: number }>>;
    feature_importance: { feature: string; mae_increase_s: number }[];
  } | null;
};
export type Collection = {
  positions_total: number; positions_24h: number; first_observation: string | null; last_observation: string | null;
  snapshots_total: number; snapshots_labelled: number; actual_arrivals: number;
  actual_arrivals_by_confidence: Record<string, number>; trips_processed: number;
  polls_24h: number; poll_errors_24h: number;
  hourly_positions: { hour: string; count: number }[];
  recent_runs: {
    started_at: string; status: string; n_vehicles: number | null; n_new_positions: number | null;
    n_etas: number | null; n_snapshots: number | null; n_rejected: number | null; detail: string | null;
  }[];
};

export const api = {
  health: () => get<Health>("/api/health"),
  routes: () => get<Route[]>("/api/routes"),
  stops: (r: string) => get<Stop[]>(`/api/routes/${r}/stops`),
  shape: (r: string) => get<Shape[]>(`/api/routes/${r}/shape`),
  vehicles: (r: string) => get<Vehicle[]>(`/api/routes/${r}/vehicles`),
  arrivals: (stop: string, r: string) => get<StopArrivals>(`/api/stops/${stop}/arrivals?route_id=${r}`),
  evaluation: (r: string, days: number) => get<Evaluation>(`/api/evaluation?route_id=${r}&days=${days}`),
  model: () => get<ModelInfo>("/api/model"),
  collection: () => get<Collection>("/api/stats/collection"),
};
