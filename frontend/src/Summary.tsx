import { useEffect, useRef, useState } from "react";
import { downloadSummary, fetchDecisions, fetchSummary } from "./api";
import type {
  DecisionsResult,
  FleetReport,
  FleetSummary,
  Recorded,
  SummaryCar,
  SummaryDistance,
  SummaryEnergy,
} from "./types";

const PERIOD_NAMES = {
  week: "Week",
  month: "Last 30 days",
  last_month: "Last calendar month",
  range: "Range",
};

function show(value: number | string | null | undefined): string {
  return value === null || value === undefined ? "not judged" : String(value);
}

function km(shownText: string): string {
  return shownText === "not judged" ? shownText : `${shownText} km`;
}

function when(value: string | null): string {
  return value ?? "no time recorded";
}

const NOT_COMPARED_WHY: Record<string, string> = {
  reading_after_period: "the odometer reading covering them falls after this period",
  trip_waiting: "a trip is waiting for your decision",
  odometer_went_back: "the odometer went back",
  odometer_did_not_move: "the odometer did not move",
  odometer_reset: "the odometer was reset",
  no_reading: "no odometer reading to compare yet",
};

const WINDOW_WHY: Record<string, string> = {
  netted_partner_outside: "the window it is netted with is outside this period",
};

function whyWindow(why: string): string {
  return WINDOW_WHY[why] ?? why.replace(/_/g, " ");
}

function DistanceCell({
  distance,
  days,
  notCompared,
}: {
  distance: SummaryDistance;
  days: string;
  notCompared: boolean;
}) {
  const { split, not_compared } = distance;
  return (
    <div>
      <p>
        Compared over {distance.compared_days} {days}: GPS {km(distance.gps_km_shown)}, odometer {km(distance.odometer_km_shown)},
        unexplained {km(distance.unexplained_km_shown)}
      </p>
      {distance.unexplained_km !== null && (
        <ul>
          <li>on gap days {km(split.on_gap_days.km_shown)}</li>
          <li>within the daily tolerance {km(split.within_tolerance.km_shown)}</li>
          {split.within_tolerance.of_which_rounding_km !== null && split.within_tolerance.of_which_rounding_km > 0 && (
            <li>of which allowed for reading rounding {km(split.within_tolerance.of_which_rounding_km_shown)}</li>
          )}
          {split.learning.days > 0 && <li>learning {km(split.learning.km_shown)}</li>}
        </ul>
      )}
      {distance.gps_exceeds_odometer_km !== null && (
        <p>GPS above the odometer by {distance.gps_exceeds_odometer_km_shown} km</p>
      )}
      {notCompared && not_compared.days > 0 && (
        <>
          <p>
            not compared: {not_compared.gps_km_shown} km GPS on {not_compared.days} {days}
          </p>
          <ul>
            {not_compared.reasons.map((r) => (
              <li key={r.why}>
                {r.gps_km_shown} km GPS on {r.days} {days}: {NOT_COMPARED_WHY[r.why] ?? r.why}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function EnergyLines({ entries, notes }: { entries: SummaryEnergy[]; notes: boolean }) {
  return (
    <>
      {entries.map((e) => {
        const name = `${e.energy_type} ${e.unit}${e.measure_point ? ` (${e.measure_point})` : ""}`;
        return (
          <div key={name}>
            {e.windows_judged > 0 ? (
              <p>
                {name}: used {e.used_qty_shown} {e.unit}, expected {e.expected_qty_shown} {e.unit}, gap{" "}
                {e.gap_qty_shown} {e.unit} in {e.windows_judged} windows judged
              </p>
            ) : (
              <p>
                {name}: used: not judged, expected: not judged, gap: not judged
              </p>
            )}
            {notes && e.gap_unconfirmed_qty !== null && e.gap_unconfirmed_qty > 0 && (
              <p>
                {e.gap_unconfirmed_qty_shown} {e.unit} of the gap is within the stated uncertainty
              </p>
            )}
            {notes && e.not_judged.map((n) => (
              <p key={n.why}>
                not judged: {n.qty_shown} {e.unit} in {n.windows} windows, {whyWindow(n.why)}
              </p>
            ))}
          </div>
        );
      })}
    </>
  );
}

function noValue(entry: Recorded): string {
  if (entry.measure_point === "battery") {
    return "no value: battery figures are not priced";
  }
  if (entry.unpriced_events > 0) {
    return `no value: ${entry.unpriced_events} fills or charges have no recorded price`;
  }
  return "no value";
}

function RecordedLines({ entries }: { entries: Recorded[] }) {
  if (entries.length === 0) {
    return null;
  }
  return (
    <div>
      <p>recorded fills and charges (as uploaded, not the energy used)</p>
      {entries.map((e) => {
        const name = `${e.energy_type} ${e.unit}${e.measure_point ? ` (${e.measure_point})` : ""}`;
        return (
          <p key={name}>
            {name}: {e.quantity_shown} {e.unit} in {e.events} fills or charges
            {e.held_events > 0 ? `, of which ${e.held_quantity_shown} ${e.unit} in ${e.held_events} held or left out` : ""}
            ; {e.value === null ? noValue(e) : `${e.value_shown} ${e.currency} at your recorded price`}
          </p>
        );
      })}
    </div>
  );
}

function Decisions({
  token,
  car,
  start,
  end,
  version,
}: {
  token: string;
  car: SummaryCar;
  start: string;
  end: string;
  version: FleetReport;
}) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<DecisionsResult | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    const query = `?vehicle_id=${car.vehicle_id}&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`;
    void fetchDecisions(token, query).then(setResult);
  }, [open, token, car.vehicle_id, start, end, version]);

  return (
    <div>
      <button type="button" onClick={() => setOpen(!open)}>
        Decisions ({car.decisions.count})
      </button>
      {car.decisions.count > 0 && (
        <span className="note">
          {" "}
          {car.decisions.leaving_evidence_out} left evidence out, {car.decisions.without_note} with no note given
        </span>
      )}
      {open && result?.kind === "error" && <p className="error">{result.message}</p>}
      {open && result?.kind === "ok" && (
        <>
          {result.decisions.length === 0 && <p className="note">No decisions in this period.</p>}
          <ul>
            {result.decisions.map((d) => (
              <li key={d.id}>
                {d.decided_at}: {d.text}
                {d.reversed_on && <span className="badge"> reversed on {d.reversed_on}</span>}
              </li>
            ))}
          </ul>
          <p className="note">{result.note}</p>
        </>
      )}
    </div>
  );
}

function FleetDecisions({
  token,
  start,
  end,
  version,
}: {
  token: string;
  start: string;
  end: string;
  version: FleetReport;
}) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<DecisionsResult | null>(null);

  useEffect(() => {
    const query = `?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`;
    void fetchDecisions(token, query).then(setResult);
  }, [token, start, end, version]);

  if (result?.kind !== "ok" || result.fleet === null) {
    return null;
  }
  const group = result.fleet;
  return (
    <div>
      <h3>{group.registration}</h3>
      <button type="button" onClick={() => setOpen(!open)}>
        Decisions ({group.count})
      </button>
      <span className="note">
        {" "}
        {group.leaving_evidence_out} left evidence out, {group.without_note} with no note given
      </span>
      {open && (
        <>
          <ul>
            {group.decisions.map((d) => (
              <li key={d.id}>
                {d.decided_at}: {d.text}
                {d.reversed_on && <span className="badge"> reversed on {d.reversed_on}</span>}
              </li>
            ))}
          </ul>
          <p className="note">{result.note}</p>
        </>
      )}
    </div>
  );
}

function CarRow({
  car,
  token,
  start,
  end,
  version,
}: {
  car: SummaryCar;
  token: string;
  start: string;
  end: string;
  version: FleetReport;
}) {
  const { distance } = car;
  return (
    <tr>
      <td>
        {car.registration}
        {car.not_fully_checked && <span className="badge"> not fully checked</span>}
        {car.retired_text && <span className="badge"> {car.retired_text}</span>}
      </td>
      <td>
        <DistanceCell distance={distance} days="days" notCompared={false} />
        {car.intervals.map((i) => (
          <p key={`${i.start_day}-${i.end_day}`}>
            interval {i.start_day} to {i.end_day}: GPS {km(i.gps_km_shown)}, odometer {km(i.odo_km_shown)}
          </p>
        ))}
      </td>
      <td>
        <EnergyLines entries={car.energy} notes={false} />
        {car.windows.map((w) => (
          <p key={w.id}>
            window {when(w.opened_at)} to {when(w.closed_at)}: {w.used_qty_shown} {w.unit}
            {w.label && <span className="note"> {w.label}</span>}
            {w.state_label && <span className="note"> {w.state_label}. {w.text}</span>}
          </p>
        ))}
        {car.open_windows.map((w) => (
          <p key={`${w.energy_type}-${w.opened_at}`}>
            open since {when(w.opened_at)}: {w.used_qty_so_far_shown} {w.unit} so far
          </p>
        ))}
        <RecordedLines entries={car.recorded} />
      </td>
      <td>
        {Object.entries(car.days.by_state)
          .filter(([, n]) => n > 0)
          .map(([state, n]) => `${state} ${n}`)
          .join(", ")}
        {car.days.no_row > 0 ? `, no row ${car.days.no_row}` : ""}
      </td>
      <td>
        <ul>
          {car.caveat_lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </td>
      <td>
        flags {car.flags.flag}, watch {car.flags.watch}, held {car.flags.held}
        <Decisions token={token} car={car} start={start} end={end} version={version} />
      </td>
    </tr>
  );
}

export default function Summary({ token, version }: { token: string; version: FleetReport }) {
  const [period, setPeriod] = useState<"week" | "month" | "last_month" | "range">("week");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [data, setData] = useState<FleetSummary | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const lastQuery = useRef("");

  async function load(query: string) {
    lastQuery.current = query;
    setLoading(true);
    setProblem(null);
    const result = await fetchSummary(token, query);
    setLoading(false);
    if (result.kind === "ok") {
      setData(result.summary);
    } else {
      setProblem(result.message);
    }
  }

  useEffect(() => {
    void load(lastQuery.current);
  }, [token, version]);

  async function download() {
    setProblem(null);
    const result = await downloadSummary(token, lastQuery.current);
    if (!result.ok) {
      setProblem(result.message);
      return;
    }
    const address = URL.createObjectURL(result.blob);
    const link = document.createElement("a");
    link.href = address;
    link.download = result.filename;
    link.click();
    URL.revokeObjectURL(address);
  }

  function choose(next: "week" | "month" | "last_month") {
    setPeriod(next);
    void load(`?period=${next}`);
  }

  function applyRange() {
    setPeriod("range");
    void load(`?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`);
  }

  return (
    <section className="summary">
      <h2>Every car</h2>
      <div className="actions">
        <button type="button" disabled={loading} onClick={() => choose("week")}>
          Week
        </button>
        <button type="button" disabled={loading} onClick={() => choose("month")}>
          Last 30 days
        </button>
        <button type="button" disabled={loading} onClick={() => choose("last_month")}>
          Last calendar month
        </button>
        <label>
          From <input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
        </label>
        <label>
          To <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
        </label>
        <button type="button" disabled={loading || start === "" || end === ""} onClick={applyRange}>
          Show range
        </button>
        <button type="button" disabled={loading || data === null} onClick={() => void download()}>
          Download (CSV)
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
      {data && (
        <>
          {data.report_lag.lagging && <p className="note">{data.report_lag.message}</p>}
          {data.upload_refused.text && <p className="note">{data.upload_refused.text}</p>}
          {data.value_not_estimated.text && <p className="note">{data.value_not_estimated.text}</p>}
          <p className="note">{data.figures_note}</p>
          {data.freshness.stale && <p className="note">{data.freshness.message}</p>}
          <p className="note">
            {PERIOD_NAMES[period]}: {show(data.start)} to {show(data.end)}, {data.days_in_period} days.
          </p>
          {data.period_rule && (
            <p className="note">
              Period rule: {data.period_rule}. Read as of {data.period_reference}.
            </p>
          )}
          {data.period_caveat && <p className="note">{data.period_caveat}</p>}
          {data.cars.length === 0 && <p className="note">No cars have rows in this period.</p>}
          {data.cars.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Distance</th>
                  <th>Energy</th>
                  <th>Days</th>
                  <th>Caveats</th>
                  <th>Flags</th>
                </tr>
              </thead>
              <tbody>
                {data.cars.map((c) => (
                  <CarRow
                    key={c.vehicle_id}
                    car={c}
                    token={token}
                    start={data.start ?? ""}
                    end={data.end ?? ""}
                    version={version}
                  />
                ))}
                <tr>
                  <td>{data.totals.text}</td>
                  <td>
                    <DistanceCell distance={data.totals} days="car-days" notCompared />
                  </td>
                  <td>
                    <EnergyLines entries={data.totals.energy} notes />
                    <RecordedLines entries={data.totals.recorded} />
                  </td>
                  <td></td>
                  <td></td>
                  <td></td>
                </tr>
              </tbody>
            </table>
          )}
          {data.start && data.end && <FleetDecisions token={token} start={data.start} end={data.end} version={version} />}
        </>
      )}
    </section>
  );
}
