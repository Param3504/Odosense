import { useEffect, useState } from "react";
import { fetchSummary } from "./api";
import type { FleetSummary, SummaryCar } from "./types";

function show(value: number | string | null | undefined): string {
  return value === null || value === undefined ? "none" : String(value);
}

function EnergyCell({ car }: { car: SummaryCar }) {
  if (car.energy.length === 0) {
    return <span>no energy window closed in this period</span>;
  }
  return (
    <div>
      {car.energy.map((e) => (
        <p key={`${e.energy_type}-${e.unit}-${e.measure_point}`}>
          {e.energy_type} {e.unit}
          {e.measure_point ? ` (${e.measure_point})` : ""}: used {e.used_qty} {e.unit}, expected {e.expected_qty} {e.unit}
          , gap {e.gap_qty} {e.unit} in {e.windows_judged} windows judged; {e.windows_not_judged} windows not judged,{" "}
          {e.not_judged_qty} {e.unit}
        </p>
      ))}
    </div>
  );
}

function CarRow({ car }: { car: SummaryCar }) {
  return (
    <tr>
      <td>
        {car.registration}
        {car.retired_on && <span className="badge"> retired on {car.retired_on}</span>}
      </td>
      <td>
        GPS {show(car.distance.gps_km)} km, odometer {show(car.distance.odometer_km)} km, unexplained{" "}
        {show(car.distance.unexplained_km)} km
        {car.intervals.map((i) => (
          <p key={`${i.start_day}-${i.end_day}`}>
            interval {i.start_day} to {i.end_day}: GPS {show(i.gps_km)} km, odometer {show(i.odo_km)} km
          </p>
        ))}
        {car.intervals_outside > 0 && <p>{car.intervals_outside} interval(s) end after this period and are not counted here</p>}
      </td>
      <td>
        <EnergyCell car={car} />
        {car.windows.map((w) => (
          <p key={w.id}>
            window {show(w.opened_at)} to {show(w.closed_at)}: {w.used_qty} {w.unit}
          </p>
        ))}
        {car.open_windows.map((w) => (
          <p key={`${w.energy_type}-${w.opened_at}`}>
            open since {show(w.opened_at)}: {w.used_qty_so_far} {w.unit} so far
          </p>
        ))}
        {car.events_held > 0 && <p>{car.events_held} fills held</p>}
      </td>
      <td>
        {Object.entries(car.days.by_state)
          .filter(([, n]) => n > 0)
          .map(([state, n]) => `${state} ${n}`)
          .join(", ")}
        {car.days.no_row > 0 ? `, no row ${car.days.no_row}` : ""}
        {car.days.caveat && <p>{car.days.caveat}</p>}
      </td>
      <td>
        flags {car.flags.flag}, watch {car.flags.watch}, held {car.flags.held}
      </td>
    </tr>
  );
}

export default function Summary({ token }: { token: string }) {
  const [period, setPeriod] = useState<"week" | "month" | "range">("week");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [data, setData] = useState<FleetSummary | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(query: string) {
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
    void load("");
  }, [token]);

  function choose(next: "week" | "month") {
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
          Month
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
      </div>
      {problem && <p className="error">{problem}</p>}
      {data && (
        <>
          {data.report_lag.lagging && <p className="note">{data.report_lag.message}</p>}
          {data.freshness.stale && <p className="note">{data.freshness.message}</p>}
          <p className="note">
            {data.period}: {show(data.start)} to {show(data.end)}, {data.days_in_period} days. Showing {period}.
          </p>
          {data.cars.length === 0 && <p className="note">No cars have rows in this period.</p>}
          {data.cars.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Distance</th>
                  <th>Energy</th>
                  <th>Days</th>
                  <th>Flags</th>
                </tr>
              </thead>
              <tbody>
                {data.cars.map((c) => (
                  <CarRow key={c.vehicle_id} car={c} />
                ))}
                <tr>
                  <td>All cars ({data.totals.cars})</td>
                  <td>
                    GPS {show(data.totals.gps_km)} km, odometer {show(data.totals.odometer_km)} km, unexplained{" "}
                    {show(data.totals.unexplained_km)} km
                  </td>
                  <td>
                    {data.totals.energy.map((e) => (
                      <p key={`${e.energy_type}-${e.unit}-${e.measure_point}`}>
                        {e.energy_type} {e.unit}
                        {e.measure_point ? ` (${e.measure_point})` : ""}: used {e.used_qty} {e.unit}, expected{" "}
                        {e.expected_qty} {e.unit}, gap {e.gap_qty} {e.unit}
                      </p>
                    ))}
                  </td>
                  <td></td>
                  <td></td>
                </tr>
              </tbody>
            </table>
          )}
        </>
      )}
    </section>
  );
}
