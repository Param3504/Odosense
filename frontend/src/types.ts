export type NamedCar = { vehicle_id: number; registration: string };

export type CarList = { count: number; cars: NamedCar[] };

export type LongRunning = {
  vehicle_id: number;
  registration: string;
  flag_id: number;
  running_km: number | null;
  weeks_building: number | null;
  building_days: number | null;
};

export type FreshnessSource = {
  kind: string;
  source: string;
  latest_day: string;
  days_since: number;
  lagging: boolean;
};

export type Freshness = {
  as_of: string;
  last_upload_at: string | null;
  days_since_upload: number | null;
  latest_data_day: string | null;
  days_since_data: number | null;
  stale_days: number;
  stale: boolean;
  message: string | null;
  sources: FreshnessSource[];
  ignored: { future_rows: number; after_retirement_rows: number; text: string | null };
};

export type ReportLagUpload = {
  upload_id: number;
  kind: string;
  filename: string;
  uploaded_at: string;
  state: string;
  error: string | null;
};

export type ReportLag = {
  rebuilt_at: string | null;
  pending_uploads: number;
  failed_uploads: number;
  latest_upload_at: string | null;
  lagging: boolean;
  message: string | null;
  uploads: ReportLagUpload[];
};

export type Headline = {
  week_start: string | null;
  week_end: string | null;
  rebuilt_at: string | null;
  freshness: Freshness;
  report_lag: ReportLag;
  cars_flagged: CarList;
  cars_watched: CarList;
  cars_held: CarList;
  learning_cars: CarList;
  earlier_flags: { count: number; latest_last_as_of: string | null };
  long_running_watch: LongRunning[];
  held_odometer_high: CarList;
  readings_held: CarList;
  standing_notices: number;
  estimated_value_total: number | null;
  value_currency?: string | null;
};

export type EvidenceDay = {
  day: string;
  odo_km: number | null;
  gps_km: number | null;
  unexplained_km: number | null;
  excess_km: number | null;
  state: string;
  problem: string;
  reason: string | null;
};

export type EvidenceWindow = {
  id: number;
  energy_type: string;
  unit: string;
  opened_at: string | null;
  closed_at: string | null;
  used_qty: number | null;
  expected_qty: number | null;
  gap_qty: number | null;
  gap_pct: number | null;
  distance_km: number | null;
  uncertainty_km: number | null;
  state: string;
  reason: string | null;
  is_estimate: boolean;
};

export type EvidenceEvent = {
  id: number;
  occurred_at: string;
  quantity: number;
  unit: string;
  reason: string | null;
};

export type Evidence = {
  days: EvidenceDay[];
  windows: EvidenceWindow[];
  events: EvidenceEvent[];
  total_days: number;
  truncated: boolean;
};

export type FlagRow = {
  id: number;
  kind: string;
  tier: string;
  first_as_of: string;
  last_as_of: string;
  unexplained_km: number | null;
  unexplained_energy: number | null;
  energy_unit: string | null;
  explanation: string;
  suppressed_by_notice: boolean;
  held_label: string | null;
  evidence: Evidence;
  building_days?: number | null;
  paused_days?: number | null;
  running_km?: number | null;
  weeks_building?: number | null;
  long_running?: boolean;
  status?: string;
  estimated_value?: number | null;
  value_currency?: string | null;
};

export type WithdrawnRow = {
  id: number;
  kind: string;
  first_as_of: string;
  last_as_of: string;
  withdrawn_at: string | null;
  withdrawn_reason: string | null;
  withdrawn_note: string | null;
  evidence: Evidence;
};

export type SteadyRatio = {
  status: string;
  review_state: string;
  applying: boolean;
  lapses_on: string | null;
  ignored_km_week: number | null;
  proposed_ignored_km_week: number | null;
  confirmed_ratio: number | null;
  applied_text: string | null;
};

export type BaselineNote = { state: string; text: string } | null;

export type Car = {
  vehicle_id: number;
  registration: string;
  energy_type: string;
  flagged: boolean;
  flags: FlagRow[];
  held: FlagRow[];
  watch: FlagRow[];
  withdrawn: WithdrawnRow[];
  unexplained_km: number | null;
  unexplained_energy: { value: number; unit: string } | null;
  state_counts: Record<string, number>;
  revised_days: number;
  settling_days: number;
  settling_label: string | null;
  steady_ratio: SteadyRatio;
  capacity_recorded: boolean;
  baseline_note: BaselineNote;
  days_of_data: number;
  learning: boolean;
  learning_text: string | null;
  estimated_value?: number | null;
  value_partial?: boolean;
};

export type CarCheck = {
  vehicle_id: number;
  registration: string;
  odo_km: number;
  usual_day_km: number | null;
  multiple: number | null;
  high: boolean | null;
  text: string;
};

export type Notice = {
  day: string;
  problem: string;
  kind: string;
  cars_affected: number;
  cars_assessed: number;
  run_days: number;
  standing: boolean;
  message: string;
  held_flags: number[];
  car_checks: CarCheck[];
};

export type EventOdometer = {
  vehicle_id: number;
  event_id: number;
  occurred_at: string;
  entered_km: number | null;
  before_km: number | null;
  after_km: number | null;
  label: string;
};

export type CapacityCheck = {
  vehicle_id: number;
  registration: string;
  capacity_recorded: boolean;
  status: string;
};

export type HeldReading = {
  vehicle_id: number;
  registration: string;
  reading_id: number;
  recorded_at: string;
  reading_km: number;
  previous_km: number | null;
  next_km: number | null;
  previous_recorded_at: string | null;
  next_recorded_at: string | null;
  previous_gps_km: number | null;
  next_gps_km: number | null;
  text: string;
};

export type Checks = {
  odometer_readings_held: HeldReading[];
  capacity: CapacityCheck[];
  shared_meters: string;
  ratio_reviews_due: number[];
  held_odometer_high: number[];
  baseline_notes: number[];
  event_odometer: EventOdometer[];
  ev_levels_missing: { vehicle_id: number; registration: string; text: string }[];
};

export type SettingInForce = {
  key: string;
  value: number;
  default: number;
  overridden: boolean;
};

export type FleetReport = {
  week_start: string | null;
  week_end: string | null;
  rebuilt_at: string | null;
  headline: Headline;
  settings_in_force: SettingInForce[];
  notices: Notice[];
  checks: Checks;
  cars: Car[];
};

export type ReportResult =
  | { kind: "ok"; report: FleetReport }
  | { kind: "unauthorised" }
  | { kind: "error"; message: string };
