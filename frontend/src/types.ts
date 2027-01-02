export type Keeps =
  | { days: number; odometer_km: number | null; odometer_km_shown: string }
  | { days: number; judged_as_one: boolean }
  | { quantity: number; quantity_shown: string; unit: string }
  | { rows: number }
  | null;

export type Aged = { waiting_days: number | null; keeps: Keeps };

export type NotFullyCheckedList = {
  count: number;
  cars: {
    vehicle_id: number;
    registration: string;
    oldest_waiting_days: number;
    items: { kind: string; count: number; oldest_waiting_days: number }[];
    text: string;
  }[];
};

export type NamedCar = { vehicle_id: number; registration: string };

export type CarList = { count: number; cars: NamedCar[]; period_text: string };

export type LongRunning = {
  running_km_shown: string;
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
  rhythm: { days: number; uploads: number; text: string } | null;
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

export type FullAssumedCar = {
  vehicle_id: number;
  registration: string;
  windows: number;
  fills: number;
  events: { event_id: number; occurred_at: string; quantity: number; quantity_shown: string; unit: string }[];
  text: string;
};

export type SourceUnit = {
  items: {
    source: string;
    vehicle_ids: number[];
    registrations: string[];
    factor: number;
    label: string;
    days: number;
    gps_km: number;
    odo_km: number;
    ratio: number;
    per_car: boolean;
    text: string;
  }[];
  text: string;
};

export type ValueNotEstimated = { cars: { vehicle_id: number; registration: string }[]; text: string };

export type RefusedFiles = {
  items: { kind: string; filename: string; at: string; reason: string; text: string; refused: boolean }[];
  text: string;
};

export type RejectionGroup = {
  code: string;
  label: string;
  rows: number;
  open: number;
  vehicle_id: number | null;
  registration: string | null;
  plate: string | null;
  quantity: Record<string, number>;
  km: number | null;
  first_line: number;
  first_day: string | null;
  last_day: string | null;
  text: string;
  dismissal: { id: number; on: string; note: string; more: number } | null;
  dismiss: { kind: string; code: string; vehicle_id: number | null; plate_key: string | null; rows: number } | null;
};

export type Rejections = {
  rows: number;
  open: number;
  cleared: number;
  dismissed: number;
  groups: RejectionGroup[];
  more_groups: number;
  text: string;
};

export type RejectedRows = {
  items: { upload_id: number; kind: string; filename: string; at: string; rows_total: number; open: number; text: string }[];
  text: string;
};

export type UploadKind = "vehicles" | "odometer" | "trips" | "energy" | "device_seen" | "vehicle_events";

export type UploadResponse = {
  upload_id: number;
  kind: string;
  rows_total: number;
  loaded: number;
  duplicates: number;
  rejected: number;
  overlaps: number;
  conflicts?: number;
  conflict_message?: string | null;
  matched: number;
  held: number;
  message: string | null;
  issues: { row: number; category: string; reason: string }[];
  dates_read: { column: string; first: string | null; last: string | null; rows: number } | null;
  numbers_read: { column: string; unit: string | null; min: number; max: number; rows: number }[] | null;
  rebuild_state: string;
  rebuild_message: string | null;
  fills_read?: { message: string | null } | null;
  car_refusals?: { vehicle_id: number; text: string }[];
  rejections?: Rejections;
};

export type HeadlinePeriod = {
  start: string | null;
  end: string | null;
  basis: string;
  data_through: string | null;
  built_at: string | null;
  reference: string;
  lagging: boolean;
  text: string;
};

export type Headline = {
  period: HeadlinePeriod;
  estimated_value_total_shown: string;
  week_start: string | null;
  week_end: string | null;
  rebuilt_at: string | null;
  freshness: Freshness;
  report_lag: ReportLag;
  refused_files: RefusedFiles;
  rejected_rows: RejectedRows;
  after_retirement: { cars: string[]; text: string };
  odometer_silent: OdometerSilentHeadline;
  source_unit: SourceUnit;
  value_not_estimated: ValueNotEstimated;
  cars_flagged: CarList;
  cars_watched: CarList;
  cars_held: CarList;
  learning_cars: CarList;
  earlier_flags: { count: number; latest_last_as_of: string | null; period_text: string };
  long_running_watch: LongRunning[];
  held_odometer_high: CarList;
  readings_held: CarList;
  odometer_trip_meter: CarList;
  standby_notes: CarList;
  cars_energy_low: CarList;
  flags_on_starting_values: CarList;
  trips_undecided: CarList;
  not_fully_checked: NotFullyCheckedList;
  waiting_for_you: {
    total: number;
    items: { kind: string; count: number }[];
    period_text: string;
    decisions: number;
    text: string;
    ordered: WaitingEntry[];
  };
  standing_notices: number;
  decisions: { period_text: string; week_count: number; leaving_evidence_out: number; from: string | null; to: string | null; cars: { vehicle_id: number; registration: string; count: number }[] };
  checked_building: { count: number; cars: CheckedBuilding[] };
  estimated_value_total: number | null;
  value_currency?: string | null;
};

export type EvidenceDay = {
  odo_km_shown: string;
  gps_km_shown: string;
  unexplained_km_shown: string;
  excess_km_shown: string;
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
  used_qty_shown: string;
  expected_qty_shown: string;
  gap_qty_shown: string;
  gap_pct_shown: string;
  distance_km_shown: string;
  uncertainty_km_shown: string;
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
  less_certain_reason: string | null;
};

export type EvidenceEvent = {
  quantity_shown: string;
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

export type SinceCheck = {
  value: number | null;
  unit: string | null;
  checked_on: string;
  checked_through: string | null;
  growth_threshold: number | null;
  text: string;
};

export type CheckedTimes = {
  count: number;
  weeks: number;
  total_km: number | null;
  total_energy: { unit: string; value: number }[];
  text: string;
};

export type CheckedBuilding = {
  vehicle_id: number;
  registration: string;
  flag_id: number;
  checked_on: string;
  since_check_value: number;
  unit: string;
  checked_figure: number;
  text: string;
};

export type FlagRow = {
  raised_times: number;
  rests_on?: RestsOn[];
  returned_text: string | null;
  earlier: {
    flag_id: number;
    first_as_of: string;
    last_as_of: string;
    withdrawn_at: string | null;
    reason: string | null;
    reason_text: string | null;
    note: string | null;
    checked_note: string | null;
    text: string;
  } | null;
  history_earlier: number;
  history: { event: string; at: string; reason: string | null; reason_text: string | null; note: string | null }[];
  unexplained_km_shown: string;
  unexplained_energy_shown: string;
  running_km_shown: string;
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
  status: string;
  checked_at: string | null;
  checked_note: string | null;
  checked_through: string | null;
  since_check: SinceCheck | null;
  building_days?: number | null;
  paused_days?: number | null;
  running_km?: number | null;
  weeks_building?: number | null;
  long_running?: boolean;
  estimated_value?: number | null;
  value_currency?: string | null;
  value_withheld: boolean;
};

export type WithdrawnRow = {
  id: number;
  kind: string;
  first_as_of: string;
  last_as_of: string;
  withdrawn_at: string | null;
  withdrawn_reason: string | null;
  withdrawn_reason_text: string | null;
  withdrawn_note: string | null;
  evidence: Evidence;
};

export type SteadyRatio = {
  ignored_km_week_shown: string;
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

export type FactChange = {
  fact: string;
  value: number | null;
  unit: string | null;
  changed_on: string | null;
  note: string | null;
};

export type Correction = {
  kind: string;
  item_id: number;
  day: string;
  uploaded: number | string | null;
  corrected: number | string | null;
  unit: string | null;
  note: string | null;
  decided_at: string;
};

export type Formerly = { alias_id: number; registration: string; until: string };

export type Car = {
  used_days: number;
  too_few_to_judge: boolean;
  too_few_text: string | null;
  unexplained_km_shown: string;
  estimated_value_shown: string;
  vehicle_id: number;
  registration: string;
  energy_type: string;
  retired_on: string | null;
  fills_loaded: boolean;
  odometer_silent: boolean;
  odometer_silent_text: string | null;
  fact_changes: FactChange[];
  formerly: Formerly[];
  corrections: Correction[];
  flagged: boolean;
  flags: FlagRow[];
  held: FlagRow[];
  watch: FlagRow[];
  withdrawn: WithdrawnRow[];
  unexplained_km: number | null;
  unexplained_energy: { value: number; value_shown: string; unit: string } | null;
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
  checked_times: CheckedTimes | null;
  estimated_value?: number | null;
  value_partial?: boolean;
  value_withheld: boolean;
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

export type EventOdometer = Aged & {
  entered_km_shown: string;
  before_km_shown: string;
  after_km_shown: string;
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

export type HeldReading = Aged & {
  reading_km_shown: string;
  previous_km_shown: string;
  next_km_shown: string;
  previous_gps_km_shown: string;
  next_gps_km_shown: string;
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
  hold_reason: string;
  level_km: number | null;
  text: string;
};

export type TripMeterNote = {
  vehicle_id: number;
  registration: string;
  count: number;
  level_km: number;
  dates: string[];
  readings: { odometer_reading_id: number; reading_km: number; recorded_at: string }[];
  waiting_days: number | null;
  text: string;
};

export type ReferenceOffer = {
  state: "offered" | "withheld";
  reason: string | null;
  efficiency: number;
  energy_unit: string;
  text: string;
};

export type RestsOn = { key: string; setting_value: number | string | boolean | null; setting_unit: string };

export type StartingValueItem = {
  key: string;
  label: string;
  value: number | string | boolean | null;
  unit: string;
  items: number;
  kinds: string[];
  text: string;
};

export type StartingValuesBlock = {
  items: StartingValueItem[];
  weeks_of_data: number;
  last_reviewed_on: string | null;
  review_due: boolean;
  text: string | null;
  link: string;
};

export type OwnReferenceItem = {
  vehicle_id: number;
  registration: string;
  state: "confirmed" | "due" | "lapsed";
  review_due_on: string;
  text: string;
};

export type WaitingEntry = {
  rank: number;
  first: boolean;
  kind: string;
  group: string | null;
  members: number;
  vehicle_id: number | null;
  registration: string;
  age_days: number | null;
  unjudged: { qty: number; unit: string; qty_shown: string }[] | null;
  value: { amount: number; currency: string; shown: string } | null;
  text: string;
};

export type EnergyLow = {
  kind: "energy_low" | "fill_other_car";
  proposal?: ReferenceOffer | null;
  vehicle_id: number;
  registration: string;
  window_ids: number[];
  as_of_day: string;
  unit: string;
  shortfall_qty: number;
  shortfall_qty_shown: string;
  text: string;
};

export type StandbyNote = {
  quantity_shown: string;
  minimum_shown: string;
  vehicle_id: number;
  registration: string;
  first_day: string;
  last_day: string;
  event_count: number;
  quantity: number;
  unit: string;
  minimum: number;
  text: string;
};

export type DayFigure = {
  day: string;
  interval: boolean;
  with_trip: { gps_km: number | null; unexplained_km: number | null; gps_km_shown: string; unexplained_km_shown: string };
  without_trip: { gps_km: number | null; unexplained_km: number | null; gps_km_shown: string; unexplained_km_shown: string };
};

export type ImplausibleTrip = Aged & {
  distance_km_shown: string;
  vehicle_id: number;
  registration: string;
  trip_id: number;
  source: string;
  started_at: string;
  ended_at: string;
  distance_km: number;
  speed_kmh: number | null;
  speed_kmh_shown: string;
  limit_kmh: number;
  state: string;
  day_figures: DayFigure[];
  held_from: string | null;
  held_to: string | null;
  held_days: number | null;
  text: string;
};

export type FillHeld = Aged & {
  quantity_shown: string;
  uploaded_quantity_shown: string;
  capacity_qty_shown: string;
  vehicle_id: number;
  registration: string;
  event_id: number;
  occurred_at: string;
  quantity: number;
  uploaded_quantity: number;
  corrected_quantity: number | null;
  unit: string;
  energy_type: string;
  reason: string;
  capacity_qty: number | null;
  far: { multiple: number; reference_qty: number; earlier_fills: number; unit: string; capacity_at_least_qty: number } | null;
  source: string;
  duplicate_of: { event_id: number; occurred_at: string; quantity: number; quantity_shown: string; unit: string; source: string } | null;
  text: string;
};

export type ReportedCancelled = Aged & {
  energy_event_id: number;
  vehicle_id: number;
  registration: string;
  fill: { occurred_at: string; quantity: number; quantity_shown: string; unit: string; energy_type: string; source: string };
  reports: {
    not_counted_id: number;
    status: string;
    quantity: number;
    quantity_shown: string;
    unit: string;
    source: string;
    upload_id: number | null;
  }[];
  window: { start: string; end: string | null; state: string } | null;
  text: string;
};

export type OdometerStep = Aged & {
  from_km_shown: string;
  to_km_shown: string;
  odometer_reading_id: number;
  vehicle_id: number;
  registration: string;
  from_km: number;
  to_km: number;
  recorded_at: string;
  previous_recorded_at: string;
  continues: boolean;
  readings_since: number;
  state: "open" | "recorded";
  recorded_note: string | null;
  recorded_on: string | null;
  recorded_text: string | null;
  text: string;
};

export type TimeMeaningItem = {
  source: string;
  meaning: "start" | "end" | "not_stated" | "date_only" | "posted_date";
  lag_days: number | null;
  fills_not_checked: number;
  check_text: string | null;
  set_on: string | null;
  note: string | null;
};

export type FillInsideTrip = Aged & {
  unit: string;
  session_started_at: string | null;
  time_meaning: string | null;
  vehicle_id: number;
  registration: string;
  event_id: number;
  occurred_at: string;
  trip_started_at: string;
  trip_ended_at: string;
  trip_source: string | null;
  state: string;
  text: string;
};

export type RegistrationMatchHeld = Aged & {
  match_id: number;
  incoming_registration: string;
  candidate_vehicle_id: number;
  candidate_registration: string;
  rows_held: number;
  created_at: string;
  text: string;
};

export type FuelTypeUnchecked = {
  vehicle_id: number;
  registration: string;
  events_total: number;
  events_unchecked: number;
  text: string;
};

export type RecentUpload = {
  upload_id: number | null;
  refusal_id: number | null;
  refused: boolean;
  mostly_rejected: boolean;
  reason: string | null;
  column: string | null;
  line: number | null;
  value: string | null;
  accepted: string | null;
  kind: string;
  filename: string;
  uploaded_at: string;
  rows_loaded: number;
  rows_rejected: number;
  dates_first: string | null;
  dates_last: string | null;
  text: string;
  numbers_read: { column: string; unit: string | null; min: number; max: number; rows: number }[] | null;
  numbers_text: string | null;
  fills_text: string | null;
  rows_conflict: number;
  conflicts_text: string | null;
  rejections: Rejections | null;
};

export type UnknownPlateItem = {
  id: number;
  plate: string;
  state: string;
  reopened: boolean;
  vehicle_id: number | null;
  rows: number;
  quantity: Record<string, number>;
  first_day: string | null;
  last_day: string | null;
  upload_ids: number[];
  waiting_days: number | null;
  text: string;
};

export type RejectionDismissalItem = {
  id: number;
  kind: string;
  code: string;
  label: string;
  registration: string | null;
  plate: string | null;
  rows: number;
  quantity: Record<string, number>;
  km: number | null;
  note: string;
  on: string;
  more_since: number | null;
  reversed_on: string | null;
  text: string;
};

export type AfterRetirementCar = {
  vehicle_id: number;
  registration: string;
  retired_on: string;
  fills: number;
  fill_quantity: Record<string, number>;
  trips: number;
  trip_km: number;
  readings: number;
  first_day: string;
  last_day: string;
  ignored: boolean;
  new_rows_since_ignore: number | null;
  text: string;
};

export type RowConflictItem = Aged & {
  id: number;
  vehicle_id: number;
  registration: string;
  kind: string;
  when: string;
  stored: Record<string, number | string | boolean | null>;
  uploaded: Record<string, number | string | boolean | null>;
  unit: string | null;
  actionable: boolean;
  state: string;
  note: string | null;
  decided_at: string | null;
  upload_id: number | null;
  line: number;
  batch_id: number | null;
  text: string;
};

export type RowConflictGroup = {
  kind: string;
  fields: string[];
  upload_id: number | null;
  vehicle_id: number | null;
  unit: string | null;
  count: number;
  actionable: boolean;
  first_day: string;
  last_day: string;
  registrations: string[];
  text: string;
};

export type ResolutionEffect = {
  step_km: number;
  usual_unit_odometer_km: number | null;
  allowed_km_per_reading: number | null;
  readings_per_week: number | null;
  ignored_km_per_week: number | null;
  text: string;
};

export type EnergyNotCounted = {
  id: number;
  vehicle_id: number;
  registration: string;
  occurred_at: string;
  event_type: string;
  quantity: number;
  unit: string;
  status: string;
  source: string;
  text: string;
};

export type EnergyStatus = {
  status_column_seen: boolean | null;
  message: string;
  not_counted: EnergyNotCounted[];
};

export type PeerEntry = {
  vehicle_id: number;
  registration: string;
  state: string;
  days: number;
  window_start: string;
  window_end: string;
  unexplained_km: number | null;
  paid_km: number | null;
  ratio: number | null;
  peer_count: number;
  peer_median_ratio: number | null;
  multiple: number | null;
  text: string;
};

export type SettingDiffers = {
  key: string;
  value: number;
  default: number;
  changed_on: string | null;
  note: string | null;
  loosens: boolean;
};

export type OdometerSilentCar = {
  vehicle_id: number;
  registration: string;
  silent_days: number;
  last_reading_on: string | null;
  trips: number;
  gps_km: number;
  fills: { unit: string; quantity: number; count: number }[];
  latest_activity_on: string;
  text: string;
};

export type OdometerSilentHeadline = {
  cars: { vehicle_id: number; registration: string; silent_days: number }[];
  text: string;
};

export type DeviceOverlapItem = {
  vehicle_id: number;
  registration: string;
  source: string;
  device_a: string;
  device_b: string;
  trips: number;
  km_once: number;
  km_twice: number;
  first_day: string;
  last_day: string;
  primary_device: string | null;
  named_on: string | null;
  text: string;
};

export type Checks = {
  device_overlap: { cars: DeviceOverlapItem[]; text: string };
  odometer_silent: { cars: OdometerSilentCar[]; text: string };
  peer_empty_running: { cars: PeerEntry[]; text: string };
  settings_changed: { items: SettingDiffers[]; text: string };
  source_unit: SourceUnit;
  full_assumed: { cars: FullAssumedCar[]; text: string };
  row_conflicts: {
    items: RowConflictItem[];
    groups: RowConflictGroup[];
    batches: { batch_id: number; count: number }[];
    text: string;
  };
  unknown_plates: { items: UnknownPlateItem[]; text: string };
  rejection_dismissals: { items: RejectionDismissalItem[]; text: string };
  after_retirement: { cars: AfterRetirementCar[]; text: string };
  car_type_refused: {
    cars: { vehicle_id: number; registration: string; rows: number; upload_id: number; uploaded_at: string; text: string }[];
    text: string;
  };
  fills_no_full: { cars: { vehicle_id: number; registration: string; text: string }[]; text: string };
  recent_uploads: RecentUpload[];
  energy_status: EnergyStatus;
  fills_held: FillHeld[];
  energy_reported_cancelled: ReportedCancelled[];
  odometer_resolution: {
    vehicle_id: number;
    registration: string;
    text: string;
    suggested_step_km: number | null;
    suggestion: string | null;
    resolution_effect: ResolutionEffect | null;
  }[];
  fill_inside_trip: FillInsideTrip[];
  energy_time_meanings: { items: TimeMeaningItem[] };
  registration_matches_held: RegistrationMatchHeld[];
  fuel_type_unchecked: FuelTypeUnchecked[];
  standby_notes: StandbyNote[];
  energy_low: EnergyLow[];
  own_references: OwnReferenceItem[];
  starting_values: StartingValuesBlock;
  implausible_trips: ImplausibleTrip[];
  odometer_readings_held: HeldReading[];
  odometer_steps: OdometerStep[];
  odometer_trip_meter: TripMeterNote[];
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

export type NotJudged = { why: string; windows: number; qty: number; qty_shown: string };

export type SummaryEnergy = {
  energy_type: string;
  unit: string;
  measure_point: string | null;
  used_qty: number | null;
  expected_qty: number | null;
  gap_qty: number | null;
  gap_unconfirmed_qty: number | null;
  used_qty_shown: string;
  expected_qty_shown: string;
  gap_qty_shown: string;
  gap_unconfirmed_qty_shown: string;
  windows_judged: number;
  windows_not_judged: number;
  not_judged_qty: number;
  not_judged: NotJudged[];
};

export type SplitPart = { days: number; km: number | null; km_shown: string };

export type SummaryDistance = {
  compared_days: number;
  gps_km: number | null;
  odometer_km: number | null;
  unexplained_km: number | null;
  gps_exceeds_odometer_km: number | null;
  gps_km_shown: string;
  odometer_km_shown: string;
  unexplained_km_shown: string;
  gps_exceeds_odometer_km_shown: string;
  split: {
    on_gap_days: SplitPart & { settling_days: number; fleet_held_days: number };
    within_tolerance: SplitPart & { of_which_rounding_km: number | null; of_which_rounding_km_shown: string };
    learning: SplitPart;
  };
  not_compared: {
    days: number;
    gps_km: number;
    gps_km_shown: string;
    reasons: { why: string; days: number; gps_km: number; gps_km_shown: string }[];
  };
};

export type Recorded = {
  energy_type: string;
  unit: string;
  measure_point: string | null;
  events: number;
  quantity: number;
  held_events: number;
  held_quantity: number;
  quantity_shown: string;
  held_quantity_shown: string;
  value_shown: string;
  value: number | null;
  currency: string | null;
  unpriced_events: number;
};

export type SummaryCar = {
  used_days: number;
  too_few_to_judge: boolean;
  vehicle_id: number;
  registration: string;
  energy_type: string;
  retired_on: string | null;
  live_days: number;
  retired_text: string | null;
  learning: boolean;
  days_of_data: number;
  days: {
    with_rows: number;
    no_row: number;
    by_state: Record<string, number>;
    problems: Record<string, number>;
    settling: number;
    baseline_changed: number;
    reading_held: number;
    trip_excluded: number;
    fleet_held: number;
    revised: number;
    judged: number;
    judged_in_interval: number;
    not_judged: number;
    caveat: string | null;
  };
  distance: SummaryDistance & {
    includes_empty_running: boolean;
    ratio_covered_km: number | null;
    trip_sources: string[];
    odometer_source: string | null;
    coverage: string;
  };
  intervals: {
    start_day: string;
    end_day: string;
    odo_km: number | null;
    odo_km_shown: string;
    gps_km: number;
    gps_km_shown: string;
    unexplained_km: number | null;
    state: string;
  }[];
  intervals_outside: number;
  energy: (SummaryEnergy & { efficiency_source: string | null; is_estimate: boolean })[];
  recorded: Recorded[];
  windows: {
    id: number;
    opened_at: string | null;
    closed_at: string | null;
    used_qty: number;
    used_qty_shown: string;
    unit: string;
    label: string | null;
    state: string;
    state_label: string | null;
    text: string | null;
  }[];
  open_windows: { energy_type: string; unit: string; opened_at: string | null; used_qty_so_far: number; used_qty_so_far_shown: string }[];
  events_held: number;
  odometer_silent: boolean;
  not_fully_checked: boolean;
  flags: { flag: number; watch: number; held: number };
  decisions: { count: number; leaving_evidence_out: number; without_note: number };
  caveat_lines: string[];
  watch: { flag_id: number; kind: string; first_as_of: string; running_km: number | null }[];
};

export type FleetSummary = {
  as_of: string;
  data_through: string | null;
  start: string | null;
  end: string | null;
  days_in_period: number;
  period: string;
  period_rule: string | null;
  period_reference: string;
  days_after_data: number;
  period_caveat: string | null;
  freshness: Freshness;
  report_lag: ReportLag;
  upload_refused: RefusedFiles;
  value_not_estimated: ValueNotEstimated;
  figures_note: string;
  cars: SummaryCar[];
  totals: SummaryDistance & {
    cars: number;
    retired_in_period: number;
    text: string;
    energy: SummaryEnergy[];
    recorded: Recorded[];
  };
};

export type SummaryResult =
  | { kind: "ok"; summary: FleetSummary }
  | { kind: "error"; message: string };

export type DecisionEntry = {
  id: number;
  decided_at: string;
  kind: string;
  choice: string;
  note: string | null;
  item_date: string | null;
  text: string;
  leaves_evidence_out: boolean;
  reverses_id: number | null;
  reversed_by_id: number | null;
  reversed_on: string | null;
};

export type FleetDecisionGroup = {
  registration: string;
  count: number;
  leaving_evidence_out: number;
  without_note: number;
  decisions: DecisionEntry[];
};

export type DecisionsResult =
  | { kind: "ok"; note: string; decisions: DecisionEntry[]; fleet: FleetDecisionGroup | null }
  | { kind: "error"; message: string };
