import { useState } from "react";
import { reviewReading } from "./api";
import { CarFacts } from "./CarFacts";
import Summary from "./Summary";
import Upload from "./Upload";
import { NotFullyChecked, Unchecked, Waiting } from "./Waiting";
import {
  AfterRetirementRow,
  AllDifferentCars,
  CheckedControl,
  DismissGroup,
  EventOdometerRow,
  FillHeldRow,
  FillTimeRow,
  FullAssumedRow,
  RowConflictRow,
  DeviceOverlapRow,
  ConflictBatchRow,
  ConflictGroupRow,
  ImplausibleTripRow,
  OdometerStepRow,
  OwnReferenceRow,
  StartingValuesSection,
  ReferenceOfferControl,
  RegistrationMatchRow,
  RejectionDismissalRow,
  ReportedCancelledRow,
  NewTimeMeaning,
  TimeMeaningRow,
  UnknownPlateRow,
} from "./Notes";
import type {
  WaitingEntry,
  Car,
  CarList,
  Evidence,
  FlagRow,
  FleetReport,
  Freshness,
  HeldReading,
  Notice,
  RefusedFiles,
  RejectedRows,
  ReportLag,
  WithdrawnRow,
} from "./types";

function show(value: number | string | null | undefined): string {
  return value === null || value === undefined ? "none" : String(value);
}

function Names({ list }: { list: Omit<CarList, "period_text"> }) {
  return (
    <span className="names">
      {list.cars.map((c) => (
        <span key={c.vehicle_id} className="reg">
          {c.registration}
          <Unchecked id={c.vehicle_id} />
        </span>
      ))}
    </span>
  );
}

function StaleNotice({ freshness }: { freshness: Freshness }) {
  const lagging = freshness.sources.filter((s) => s.lagging);
  return (
    <section className="stale">
      <p>{freshness.message}</p>
      {freshness.rhythm && <p className="note">{freshness.rhythm.text}</p>}
      {lagging.length > 0 && (
        <ul>
          {lagging.map((s) => (
            <li key={`${s.kind}-${s.source}`}>
              {s.kind} source {s.source}: latest {s.latest_day}, {s.days_since} days ago.
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function IgnoredLine({ freshness }: { freshness: Freshness }) {
  return freshness.ignored.text ? <p className="note ignored">{freshness.ignored.text}</p> : null;
}

function LagNotice({ lag }: { lag: ReportLag }) {
  return (
    <section className="stale lag">
      <p>{lag.message}</p>
      <ul>
        {lag.uploads.map((u) => (
          <li key={u.upload_id}>
            {u.kind} file {u.filename}, uploaded {u.uploaded_at}: {u.state}
            {u.error ? ` (${u.error})` : ""}
          </li>
        ))}
      </ul>
    </section>
  );
}

function RejectedRowsNotice({ rejected }: { rejected: RejectedRows }) {
  return (
    <section className="stale refused">
      <ul>
        {rejected.items.map((i) => (
          <li key={i.upload_id}>{i.text}</li>
        ))}
      </ul>
    </section>
  );
}

function RefusedNotice({ refused }: { refused: RefusedFiles }) {
  return (
    <section className="stale refused">
      <ul>
        {refused.items.map((i) => (
          <li key={i.kind}>{i.text}</li>
        ))}
      </ul>
    </section>
  );
}

function HeldReadingRow({ row, token, reload }: { row: HeldReading; token: string; reload: () => void }) {
  const [entering, setEntering] = useState(false);
  const [figure, setFigure] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const valid = figure.trim() !== "" && Number.isFinite(Number(figure)) && Number(figure) >= 0;

  async function send(body: { status: "confirmed" | "corrected"; corrected_km?: number }) {
    setBusy(true);
    setProblem(null);
    const outcome = await reviewReading(token, row.reading_id, {
      ...body,
      ...(note.trim() !== "" ? { note: note.trim() } : {}),
    });
    setBusy(false);
    if (outcome.ok) {
      reload();
    } else {
      setProblem(outcome.message);
    }
  }

  return (
    <tr>
      <td>
        {row.registration}
        <Unchecked id={row.vehicle_id} />
      </td>
      <td>{row.recorded_at.slice(0, 10)}</td>
      <td>{row.reading_km_shown} km</td>
      <td>
        {show(row.previous_recorded_at?.slice(0, 10))}, {row.previous_km_shown} km
      </td>
      <td>
        {show(row.next_recorded_at?.slice(0, 10))}, {row.next_km_shown} km
      </td>
      <td>
        {row.hold_reason === "trip_meter"
          ? "not compared with GPS"
          : `${row.previous_gps_km_shown} km before, ${row.next_gps_km_shown} km after`}
      </td>
      <td>
        <p>{row.hold_reason === "trip_meter" ? "this reading looks like a trip meter" : "this reading looks wrong"}</p>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        <label>
          Note (optional){" "}
          <input type="text" maxLength={200} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        <div className="actions">
          <button type="button" disabled={busy} onClick={() => send({ status: "confirmed" })}>
            Keep as typed
          </button>
          {!entering && (
            <button type="button" disabled={busy} onClick={() => setEntering(true)}>
              Enter the right figure
            </button>
          )}
        </div>
        {entering && (
          <div className="actions">
            <label>
              Right figure (km){" "}
              <input
                type="number"
                min="0"
                step="any"
                value={figure}
                onChange={(e) => setFigure(e.target.value)}
              />
            </label>
            <button
              type="button"
              disabled={busy || !valid}
              onClick={() => send({ status: "corrected", corrected_km: Number(figure) })}
            >
              Save figure
            </button>
          </div>
        )}
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

function Count({ label, list }: { label: string; list: CarList }) {
  return (
    <div className="count">
      <div className="figure">{list.count}</div>
      <div className="label">
        {label}, {list.period_text}
      </div>
      <Names list={list} />
    </div>
  );
}

function EvidenceView({ evidence }: { evidence: Evidence }) {
  return (
    <div className="evidence">
      {evidence.days.length > 0 && (
        <table>
          <caption>
            Evidence days, newest first
            {evidence.truncated ? `. Only the newest are shown; ${evidence.total_days} days in all.` : ""}
          </caption>
          <thead>
            <tr>
              <th>Day</th>
              <th>Odometer km</th>
              <th>GPS km</th>
              <th>Unexplained km</th>
              <th>Excess km</th>
              <th>State</th>
              <th>Problem</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {evidence.days.map((d) => (
              <tr key={d.day}>
                <td>{d.day}</td>
                <td>{d.odo_km_shown}</td>
                <td>{d.gps_km_shown}</td>
                <td>{d.unexplained_km_shown}</td>
                <td>{d.excess_km_shown}</td>
                <td>{d.state}</td>
                <td>{d.problem}</td>
                <td>{show(d.reason)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {evidence.windows.length > 0 && (
        <table>
          <caption>Energy windows</caption>
          <thead>
            <tr>
              <th>Opened</th>
              <th>Closed</th>
              <th>Used</th>
              <th>Expected</th>
              <th>Gap</th>
              <th>Gap percent</th>
              <th>Distance km</th>
              <th>Uncertainty km</th>
              <th>State</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {evidence.windows.map((w) => (
              <tr key={w.id}>
                <td>{show(w.opened_at)}</td>
                <td>{show(w.closed_at)}</td>
                <td>
                  {w.used_qty_shown} {w.unit}
                </td>
                <td>
                  {w.expected_qty_shown} {w.unit}
                </td>
                <td>
                  {w.gap_qty_shown} {w.unit}
                </td>
                <td>{w.gap_pct_shown}</td>
                <td>{w.distance_km_shown}</td>
                <td>{w.uncertainty_km_shown}</td>
                <td>
                  {w.state}
                  {w.is_estimate ? " (estimate)" : ""}
                </td>
                <td>
                  {show(w.reason)}
                  {w.less_certain_reason ? ` (less certain: ${w.less_certain_reason})` : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {evidence.events.length > 0 && (
        <table>
          <caption>Fills</caption>
          <thead>
            <tr>
              <th>When</th>
              <th>Quantity</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {evidence.events.map((e) => (
              <tr key={e.id}>
                <td>{e.occurred_at}</td>
                <td>
                  {e.quantity_shown} {e.unit}
                </td>
                <td>{show(e.reason)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

const WAITING_LABELS: Record<string, string> = {
  readings_held: "odometer readings",
  odometer_steps: "odometer steps",
  fills_held: "fills held",
  fills_reported_cancelled: "fills reported cancelled",
  fill_time: "fill times",
  fill_odometer: "fill odometer figures",
  registration_matches: "registration matches",
  trips_undecided: "trips",
  car_type_refused: "cars whose fills were refused",
  row_conflicts: "rows that differ from stored figures",
  unknown_plates: "registrations that are not cars",
  after_retirement: "retired cars with rows after their date",
};

function Reg({ car }: { car: Car }) {
  return (
    <>
      {car.registration}
      {car.formerly.length > 0 && (
        <span className="note">
          {" "}
          (formerly {car.formerly.map((f) => `${f.registration} until ${f.until}`).join(", ")})
        </span>
      )}
      <Unchecked id={car.vehicle_id} />
      {car.retired_on && <span className="badge"> retired on {car.retired_on}</span>}
      {car.odometer_silent_text && <span className="note"> {car.odometer_silent_text}</span>}
    </>
  );
}

function WaitingLine({ entry }: { entry: WaitingEntry }) {
  return (
    <li>
      {entry.registration !== "" && <strong>{entry.registration} </strong>}
      {entry.text}
      {entry.members > 1 && ` (${entry.members} items, one decision)`}
      {entry.age_days === null ? " Waiting: age not stated." : ` Waiting ${entry.age_days} days.`}
      {entry.unjudged === null
        ? " Left unjudged: not stated."
        : ` Left unjudged: ${entry.unjudged.map((u) => `${u.qty_shown} ${u.unit}`).join(", ")}.`}
      {entry.value !== null && ` At your recorded price: ${entry.value.shown} ${entry.value.currency}.`}
    </li>
  );
}

function WaitingList({ entries, total }: { entries: WaitingEntry[]; total: number }) {
  if (entries.length === 0) {
    return null;
  }
  const first = entries.filter((e) => e.first);
  const rest = entries.filter((e) => !e.first);
  return (
    <>
      <ol>
        {first.map((e) => (
          <WaitingLine key={e.rank} entry={e} />
        ))}
      </ol>
      {rest.length > 0 && (
        <>
          <p className="note">All {total} are listed below.</p>
          <ol start={first.length + 1}>
            {rest.map((e) => (
              <WaitingLine key={e.rank} entry={e} />
            ))}
          </ol>
        </>
      )}
    </>
  );
}

function FlagView({ flag, token, reload }: { flag: FlagRow; token: string; reload: () => void }) {
  return (
    <article className={flag.suppressed_by_notice ? "flag held" : "flag"}>
      <div className="meta">
        {flag.kind} from {flag.first_as_of} to {flag.last_as_of}
        {flag.unexplained_km !== null && <span> | unexplained {flag.unexplained_km_shown} km</span>}
        {flag.unexplained_energy !== null && (
          <span>
            {" "}
            | unexplained {flag.unexplained_energy_shown} {show(flag.energy_unit)}
          </span>
        )}
        {flag.held_label && <span className="badge"> {flag.held_label}: held back by a fleet notice</span>}
      </div>
      <p>{flag.explanation}</p>
      {flag.earlier && <p className="note">{flag.earlier.text}</p>}
      {flag.rests_on && flag.rests_on.length > 0 && (
        <p className="note">
          Rests on starting values:{" "}
          {flag.rests_on.map((r) => `${r.key.replace(/_/g, " ")} ${String(r.setting_value)} ${r.setting_unit}`.trim()).join("; ")}
        </p>
      )}
      {flag.returned_text && (
        <div className="note">
          <p>{flag.returned_text}</p>
          <ul>
            {flag.history_earlier > 0 && <li>and {flag.history_earlier} earlier</li>}
            {flag.history.map((h) => (
              <li key={`${h.at}-${h.event}`}>
                {h.at.slice(0, 10)}: {h.event.replace("_", " ")}
                {h.reason_text ? `, ${h.reason_text}` : ""}
                {h.note ? `: ${h.note}` : ""}
              </li>
            ))}
          </ul>
        </div>
      )}
      <CheckedControl flag={flag} token={token} reload={reload} />
      <details>
        <summary>Evidence</summary>
        <EvidenceView evidence={flag.evidence} />
      </details>
    </article>
  );
}

function WithdrawnView({ row }: { row: WithdrawnRow }) {
  return (
    <article className="flag withdrawn">
      <div className="meta">
        Withdrawn this week: {row.kind} from {row.first_as_of} to {row.last_as_of}. Reason:{" "}
        {show(row.withdrawn_reason_text ?? row.withdrawn_reason)}
        {row.withdrawn_note ? `. ${row.withdrawn_note}` : ""}
      </div>
      <details>
        <summary>Evidence</summary>
        <EvidenceView evidence={row.evidence} />
      </details>
    </article>
  );
}

function HeldCar({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  return (
    <section className="car">
      <h3>
        <Reg car={car} />
      </h3>
      {car.learning_text && <p className="note">{car.learning_text}</p>}
      {car.too_few_text && <p className="note">{car.too_few_text}</p>}
      {car.checked_times && <p className="note">{car.checked_times.text}</p>}
      {car.held.map((f) => (
        <FlagView key={f.id} flag={f} token={token} reload={reload} />
      ))}
    </section>
  );
}

function WithdrawnCar({ car }: { car: Car }) {
  return (
    <section className="car">
      <h3>
        <Reg car={car} />
      </h3>
      {car.withdrawn.map((w) => (
        <WithdrawnView key={w.id} row={w} />
      ))}
    </section>
  );
}

function FlaggedCar({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  return (
    <section className="car">
      <h3>
        <Reg car={car} />
        {car.revised_days > 0 && <span className="badge"> revised</span>}
        {car.settling_label && <span className="badge"> {car.settling_label}</span>}
      </h3>
      {car.learning_text && <p className="note">{car.learning_text}</p>}
      {car.too_few_text && <p className="note">{car.too_few_text}</p>}
      {car.checked_times && <p className="note">{car.checked_times.text}</p>}
      <div className="figures">
        {car.unexplained_km !== null && <span>Unexplained distance {car.unexplained_km_shown} km</span>}
        {car.value_withheld && <span>Not estimated: the source may report another unit.</span>}
        {!car.value_withheld && car.estimated_value !== undefined && car.estimated_value !== null && (
          <span>
            Estimate at your recorded price {car.estimated_value_shown} {show(car.flags[0]?.value_currency)}
            {car.value_partial ? ", not counting flags that have no value" : ""}
          </span>
        )}
        {car.unexplained_energy !== null && (
          <span>
            Unexplained energy {car.unexplained_energy.value_shown} {car.unexplained_energy.unit}
          </span>
        )}
      </div>
      {car.flags.map((f) => (
        <FlagView key={f.id} flag={f} token={token} reload={reload} />
      ))}
      {car.withdrawn.map((w) => (
        <WithdrawnView key={w.id} row={w} />
      ))}
    </section>
  );
}

function WatchCar({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  return (
    <section className="car">
      <h3>
        <Reg car={car} />
      </h3>
      {car.watch
        .filter((w) => !w.long_running)
        .map((w) => (
        <article key={w.id} className="flag watch">
          <div className="meta">
            Small gap building up, not yet a flag. Days building: {show(w.building_days)}. Days not judged:{" "}
            {show(w.paused_days)}. Running total: {w.running_km_shown} km.
          </div>
          <p>{w.explanation}</p>
          <CheckedControl flag={w} token={token} reload={reload} />
          <details>
            <summary>Evidence</summary>
            <EvidenceView evidence={w.evidence} />
          </details>
        </article>
      ))}
    </section>
  );
}

function NoticeView({ notice }: { notice: Notice }) {
  return (
    <article className={notice.standing ? "notice standing" : "notice"}>
      <div className="meta">
        {notice.day}: {notice.kind}
        {notice.standing ? ", standing" : ""}. Cars affected {notice.cars_affected} of {notice.cars_assessed}, day{" "}
        {notice.run_days} of the run.
      </div>
      <p>{notice.message}</p>
      {notice.car_checks.length > 0 && (
        <ul>
          {notice.car_checks.map((c) => (
            <li key={c.vehicle_id} className={c.high ? "high" : ""}>
              {c.registration}
              <Unchecked id={c.vehicle_id} />: {c.text}
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

export default function Report({
  report,
  token,
  reload,
}: {
  report: FleetReport;
  token: string;
  reload: () => void;
}) {
  const head = report.headline;
  const fresh = head.freshness;
  const lag = head.report_lag;
  const refused = head.refused_files;
  const rejected = head.rejected_rows;
  const quiet =
    fresh.stale ||
    lag.lagging ||
    refused.items.length > 0 ||
    rejected.items.length > 0 ||
    head.odometer_silent.cars.length > 0;
  if (report.week_start === null) {
    return (
      <div className="report">
        {lag.lagging && <LagNotice lag={lag} />}
        {refused.items.length > 0 && <RefusedNotice refused={refused} />}
        {rejected.items.length > 0 && <RejectedRowsNotice rejected={rejected} />}
        {head.after_retirement.text && <p className="note silent">{head.after_retirement.text}</p>}
        {head.odometer_silent.text && <p className="note silent">{head.odometer_silent.text}</p>}
        {fresh.stale && <StaleNotice freshness={fresh} />}
        <IgnoredLine freshness={fresh} />
        <p className="note">no data yet</p>
        <Upload token={token} reload={reload} />
        {head.decisions.week_count > 0 && (
          <p className="note">
            Decisions {head.decisions.period_text}: {head.decisions.week_count}, {head.decisions.leaving_evidence_out} that left
            evidence out
          </p>
        )}
      </div>
    );
  }
  const registration = (id: number) => report.cars.find((c) => c.vehicle_id === id)?.registration ?? "";
  const withFlags = report.cars.filter((c) => c.flags.length > 0);
  const withHeld = report.cars.filter((c) => c.held.length > 0);
  const onlyWithdrawn = report.cars.filter((c) => c.flags.length === 0 && c.withdrawn.length > 0);
  const withWatch = report.cars.filter((c) => c.watch.some((w) => !w.long_running));
  const quietCars = report.cars.filter(
    (c) => c.flags.length === 0 && c.held.length === 0 && c.withdrawn.length === 0 && c.watch.length === 0,
  );
  const standing = report.notices.filter((n) => n.standing);
  const others = report.notices.filter((n) => !n.standing);
  const ratioCars = report.cars.filter((c) => report.checks.ratio_reviews_due.includes(c.vehicle_id));
  const baselineCars = report.cars.filter((c) => c.baseline_note !== null);
  const noCapacity = report.checks.capacity.filter((c) => c.status === "unchecked");
  const unchecked = new Set(head.not_fully_checked.cars.map((c) => c.vehicle_id));

  return (
    <NotFullyChecked.Provider value={unchecked}>
      <div className="report">
        {lag.lagging && <LagNotice lag={lag} />}
        {refused.items.length > 0 && <RefusedNotice refused={refused} />}
        {rejected.items.length > 0 && <RejectedRowsNotice rejected={rejected} />}
        {head.after_retirement.text && <p className="note silent">{head.after_retirement.text}</p>}
        {head.odometer_silent.text && <p className="note silent">{head.odometer_silent.text}</p>}
        {fresh.stale && <StaleNotice freshness={fresh} />}
        <IgnoredLine freshness={fresh} />
        <section>
          <h2>
            Week {report.week_start} to {report.week_end}
          </h2>
          <p className="note">{head.period.text}</p>
        </section>

        {(head.not_fully_checked.count > 0 || !quiet) && (
          <p className="note unchecked">
            Not fully checked: {head.not_fully_checked.count}{" "}
            <span className="names">
              {head.not_fully_checked.cars.map((c) => (
                <span key={c.vehicle_id} className="reg">
                  {c.registration}
                </span>
              ))}
            </span>
            {head.not_fully_checked.cars.map((c) => (
              <span key={c.vehicle_id} className="note">
                {" "}
                {c.registration}: {c.text}.
              </span>
            ))}
          </p>
        )}

        {head.decisions.week_count > 0 && (
          <p className="note">
            Decisions {head.decisions.period_text}: {head.decisions.week_count}, {head.decisions.leaving_evidence_out} that left
            evidence out
          </p>
        )}

        {head.checked_building.cars.map((c) => (
          <p key={c.flag_id} className="note building">
            {c.text}
          </p>
        ))}

        <section className="headline">
          <Count label="cars flagged" list={head.cars_flagged} />
          <Count label="cars watched" list={head.cars_watched} />
          <Count label="cars held" list={head.cars_held} />
          <Count label="held, odometer high" list={head.held_odometer_high} />
          <Count label="cars still learning" list={head.learning_cars} />
        </section>

        {(head.waiting_for_you.total > 0 || !quiet) && (
          <div className="note waiting">
            <p>
              Waiting for your decision ({head.waiting_for_you.period_text}): {head.waiting_for_you.text}
              {head.waiting_for_you.items.length > 0 &&
                ` (${head.waiting_for_you.items
                  .map((i) => `${i.count} ${WAITING_LABELS[i.kind] ?? i.kind}`)
                  .join(", ")})`}
            </p>
            <WaitingList entries={head.waiting_for_you.ordered} total={head.waiting_for_you.total} />
          </div>
        )}

        {(head.readings_held.count > 0 || !quiet) && (
          <p className="note">
            Readings held ({head.readings_held.period_text}): {head.readings_held.count} <Names list={head.readings_held} />
          </p>
        )}

        {head.odometer_trip_meter.count > 0 && (
          <p className="note">
            Odometer looks like a trip meter: {head.odometer_trip_meter.count}{" "}
            {head.odometer_trip_meter.count === 1 ? "car" : "cars"} <Names list={head.odometer_trip_meter} />
          </p>
        )}

        {(head.standby_notes.count > 0 || !quiet) && (
          <p className="note">
            Small energy notes, {head.standby_notes.period_text}: {head.standby_notes.count} <Names list={head.standby_notes} />
          </p>
        )}

        {(head.cars_energy_low.count > 0 || !quiet) && (
          <p className="note">
            Less energy than expected, {head.cars_energy_low.period_text}: {head.cars_energy_low.count} <Names list={head.cars_energy_low} />
          </p>
        )}

        {head.flags_on_starting_values.count > 0 && (
          <p className="note">
            Flags resting on a starting value, {head.flags_on_starting_values.period_text}: {head.flags_on_starting_values.count}{" "}
            <Names list={head.flags_on_starting_values} />
          </p>
        )}

        {(head.trips_undecided.count > 0 || !quiet) && (
          <p className="note">
            Trips waiting for your decision, {head.trips_undecided.period_text}: {head.trips_undecided.count} <Names list={head.trips_undecided} />
          </p>
        )}

        {head.estimated_value_total !== null && (
          <p className="note">
            Estimate at your recorded price for the cars flagged: {head.estimated_value_total_shown} {show(head.value_currency)}
          </p>
        )}
        {head.value_not_estimated.cars.length > 0 && head.value_currency && (
          <p className="note">
            {head.value_not_estimated.text}{" "}
            <Names list={{ count: head.value_not_estimated.cars.length, cars: head.value_not_estimated.cars }} />
          </p>
        )}

        {head.earlier_flags.count > 0 && (
          <p className="note">
            Earlier flags {head.earlier_flags.period_text}: {head.earlier_flags.count}, the latest last seen on{" "}
            {show(head.earlier_flags.latest_last_as_of)}. They are not counted above.
          </p>
        )}

        {head.long_running_watch.length > 0 && (
          <section className="long-running">
            <h2>Long-running watch</h2>
            {head.long_running_watch.map((r) => (
              <p key={r.flag_id}>
                {r.registration}
                <Unchecked id={r.vehicle_id} />: small gap building for {show(r.weeks_building)} weeks, {r.running_km_shown} km so far.
                Days building: {show(r.building_days)}.
              </p>
            ))}
          </section>
        )}

        <section>
          <h2>Fleet notices</h2>
          {report.notices.length === 0 && !quiet && <p className="note">No fleet notices this week.</p>}
          {standing.map((n) => (
            <NoticeView key={`${n.day}-${n.kind}-${n.problem}`} notice={n} />
          ))}
          {others.map((n) => (
            <NoticeView key={`${n.day}-${n.kind}-${n.problem}`} notice={n} />
          ))}
        </section>

        <section className="held-cars">
          <h2>Held: GPS missing or very low</h2>
          {withHeld.length === 0 && !quiet && <p className="note">No cars held.</p>}
          {withHeld.map((c) => (
            <HeldCar key={c.vehicle_id} car={c} token={token} reload={reload} />
          ))}
          {head.held_odometer_high.count > 0 && (
            <p className="note">
              Odometer high on the held days: <Names list={head.held_odometer_high} />
            </p>
          )}
        </section>

        <section className="held-readings">
          <h2>Odometer readings held</h2>
          {report.checks.odometer_readings_held.length === 0 && !quiet && (
            <p className="note">No odometer readings held.</p>
          )}
          {report.checks.odometer_readings_held.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Date</th>
                  <th>Reading</th>
                  <th>Previous reading</th>
                  <th>Next reading</th>
                  <th>GPS km each side</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.odometer_readings_held.map((r) => (
                  <HeldReadingRow key={r.reading_id} row={r} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="odometer-steps">
          <h2>Odometer steps</h2>
          {report.checks.odometer_steps.length === 0 && !quiet && <p className="note">No odometer steps.</p>}
          {report.checks.odometer_steps.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Step</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.odometer_steps.map((r) => (
                  <OdometerStepRow key={r.odometer_reading_id} row={r} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="implausible-trips">
          <h2>Implausible trips</h2>
          {report.checks.implausible_trips.length === 0 && !quiet && <p className="note">No trips waiting.</p>}
          {report.checks.implausible_trips.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Start</th>
                  <th>End</th>
                  <th>Distance</th>
                  <th>Speed</th>
                  <th>Day figures</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.implausible_trips.map((t) => (
                  <ImplausibleTripRow key={t.trip_id} row={t} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="fills-held">
          <h2>Fills held</h2>
          {report.checks.fills_held.length === 0 && !quiet && <p className="note">No fills held.</p>}
          {report.checks.fills_held.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>When</th>
                  <th>Quantity</th>
                  <th>Capacity</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.fills_held.map((f) => (
                  <FillHeldRow key={f.event_id} row={f} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="reported-cancelled">
          <h2>Reported cancelled after it was counted</h2>
          {report.checks.energy_reported_cancelled.length === 0 && !quiet && (
            <p className="note">No fills reported cancelled after they were counted.</p>
          )}
          {report.checks.energy_reported_cancelled.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Fill counted</th>
                  <th>Reported later</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.energy_reported_cancelled.map((r) => (
                  <ReportedCancelledRow key={r.energy_event_id} row={r} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="fill-time">
          <h2>Fill time inside a trip</h2>
          {report.checks.fill_inside_trip.length === 0 && !quiet && <p className="note">No fill times to check.</p>}
          {report.checks.fill_inside_trip.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>Fill time</th>
                  <th>Trip</th>
                  <th>State</th>
                  <th>What to do</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.fill_inside_trip.map((f) => (
                  <FillTimeRow key={f.event_id} row={f} token={token} reload={reload} />
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="registration-matches">
          <h2>Registration matches held</h2>
          {report.checks.registration_matches_held.length === 0 && !quiet && (
            <p className="note">No registration matches held.</p>
          )}
          {report.checks.registration_matches_held.length > 0 && (
            <>
              <table>
                <thead>
                  <tr>
                    <th>Registration in the file</th>
                    <th>Close to</th>
                    <th>Rows not loaded</th>
                    <th>Held on</th>
                    <th>What to do</th>
                  </tr>
                </thead>
                <tbody>
                  {report.checks.registration_matches_held.map((m) => (
                    <RegistrationMatchRow key={m.match_id} row={m} token={token} reload={reload} />
                  ))}
                </tbody>
              </table>
              <AllDifferentCars token={token} reload={reload} />
            </>
          )}
        </section>

        {head.source_unit.items.length > 0 && (
          <section className="source-unit">
            <h2>A source may report another unit</h2>
            {head.source_unit.items.map((i) => (
              <p key={`${i.source}-${i.vehicle_ids.join("-")}`}>{i.text}</p>
            ))}
          </section>
        )}

        <section>
          <h2>Cars flagged</h2>
          {withFlags.length === 0 && !quiet && <p className="note">No cars flagged this week.</p>}
          {withFlags.map((c) => (
            <FlaggedCar key={c.vehicle_id} car={c} token={token} reload={reload} />
          ))}
        </section>

        {onlyWithdrawn.length > 0 && (
          <section>
            <h2>Withdrawn this week</h2>
            {onlyWithdrawn.map((c) => (
              <WithdrawnCar key={c.vehicle_id} car={c} />
            ))}
          </section>
        )}

        <section>
          <h2>Watch list: small gap building up, not yet a flag</h2>
          {withWatch.length === 0 && !quiet && <p className="note">Nothing on the watch list.</p>}
          {withWatch.map((c) => (
            <WatchCar key={c.vehicle_id} car={c} token={token} reload={reload} />
          ))}
        </section>

        <section>
          <h2>Checks</h2>
          <h3>Steady ratio reviews</h3>
          {ratioCars.length === 0 && <p className="note">None due.</p>}
          {ratioCars.map((c) => (
            <p key={c.vehicle_id}>
              {c.registration}
              <Unchecked id={c.vehicle_id} />: review {c.steady_ratio.review_state}, ratio {c.steady_ratio.applying ? "applying" : "not applying"}
              {c.steady_ratio.lapses_on ? `, stops applying on ${c.steady_ratio.lapses_on}` : ""}. Takes off about{" "}
              {c.steady_ratio.ignored_km_week_shown} km a week. {c.steady_ratio.applied_text}
            </p>
          ))}
          <h3>Own baseline against the model figure</h3>
          {baselineCars.length === 0 && <p className="note">No notes.</p>}
          {baselineCars.map((c) => (
            <p key={c.vehicle_id}>
              {c.registration}
              <Unchecked id={c.vehicle_id} />: {c.baseline_note?.text}
            </p>
          ))}
          <h3>Odometer on a fill</h3>
          {report.checks.event_odometer.length === 0 && <p className="note">No fills look wrong.</p>}
          {report.checks.event_odometer.map((e) => (
            <EventOdometerRow
              key={e.event_id}
              row={e}
              registration={registration(e.vehicle_id)}
              token={token}
              reload={reload}
            />
          ))}
          <h3>Odometer resolution and rounding allowance</h3>
        {report.checks.odometer_resolution.length === 0 && <p className="note">Recorded for every car with readings.</p>}
        {report.checks.odometer_resolution.map((o) => (
          <p key={o.vehicle_id}>
            {o.registration}
            <Unchecked id={o.vehicle_id} />: {o.text}
            {o.suggestion ? `. ${o.suggestion}` : ""}
          </p>
        ))}
        <h3>Car facts</h3>
        {report.cars.map((c) => (
          <CarFacts key={c.vehicle_id} car={c} token={token} reload={reload} />
        ))}
        <h3>A paid-only car beside the others</h3>
        {report.checks.peer_empty_running.cars.length === 0 && <p className="note">No paid-only cars.</p>}
        {report.checks.peer_empty_running.text && <p className="note">{report.checks.peer_empty_running.text}</p>}
        {report.checks.peer_empty_running.cars
          .filter((c) => c.text !== "")
          .map((c) => (
            <p key={c.vehicle_id}>
              <Unchecked id={c.vehicle_id} />
              {c.text}
            </p>
          ))}
        <h3>Fills with none marked full</h3>
        {report.checks.fills_no_full.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.fills_no_full.cars.map((c) => (
          <p key={`${c.vehicle_id}-${c.text}`}>
            <Unchecked id={c.vehicle_id} />
            {c.text}
          </p>
        ))}
        <h3>Fills refused because of the car's fuel type</h3>
        {report.checks.car_type_refused.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.car_type_refused.cars.map((c) => (
          <p key={c.vehicle_id}>
            <Unchecked id={c.vehicle_id} />
            {c.text}
          </p>
        ))}
        <h3>Odometer readings missing</h3>
        {report.checks.odometer_silent.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.odometer_silent.cars.map((c) => (
          <p key={c.vehicle_id}>
            <Unchecked id={c.vehicle_id} />
            {c.text}
          </p>
        ))}
        <h3>Two devices on one source</h3>
        {report.checks.device_overlap.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.device_overlap.cars.map((c) => (
          <DeviceOverlapRow key={`${c.vehicle_id}-${c.source}-${c.device_a}-${c.device_b}`} row={c} token={token} reload={reload} />
        ))}
        <h3>Dated after retirement</h3>
        {report.checks.after_retirement.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.after_retirement.cars.map((c) => (
          <AfterRetirementRow key={c.vehicle_id} row={c} token={token} reload={reload} />
        ))}
        <h3>Fills on registrations not in your fleet</h3>
        {report.checks.unknown_plates.items.length === 0 && <p className="note">No registrations.</p>}
        {report.checks.unknown_plates.items.some((p) => p.state === "open" || p.reopened) && (
          <p className="note">If the fleet is full, "Not ours" is the way out; retire a car to add another.</p>
        )}
        {report.checks.unknown_plates.items.map((p) => (
          <UnknownPlateRow key={p.id} row={p} token={token} reload={reload} />
        ))}
        <h3>Rows that differ from stored figures</h3>
        {report.checks.row_conflicts.items.length === 0 && <p className="note">No rows differ.</p>}
        {report.checks.row_conflicts.groups.map((g) => (
          <ConflictGroupRow key={`${g.kind}-${g.upload_id}-${g.unit}-${g.fields.join("-")}`} group={g} token={token} reload={reload} />
        ))}
        {report.checks.row_conflicts.batches.map((b) => (
          <ConflictBatchRow key={`b${b.batch_id}`} batchId={b.batch_id} count={b.count} token={token} reload={reload} />
        ))}
        {report.checks.row_conflicts.items.map((c) => (
          <RowConflictRow key={c.id} row={c} token={token} reload={reload} />
        ))}
        <h3>Windows resting on a full fill the file did not state</h3>
        {report.checks.full_assumed.cars.length === 0 && <p className="note">No cars.</p>}
        {report.checks.full_assumed.cars.map((c) => (
          <FullAssumedRow key={c.vehicle_id} row={c} token={token} reload={reload} />
        ))}
        <h3>A whole source in another distance unit</h3>
        {report.checks.source_unit.items.length === 0 && <p className="note">No source notes.</p>}
        {report.checks.source_unit.items.map((i) => (
          <p key={`${i.source}-${i.vehicle_ids.join("-")}`}>
            <span className="names">
              {i.registrations.map((r) => (
                <span key={r} className="reg">
                  {r}
                </span>
              ))}
            </span>{" "}
            {i.text}
          </p>
        ))}
        <h3>Settings that differ from the defaults</h3>
        {report.checks.settings_changed.items.length === 0 && <p className="note">No settings differ.</p>}
        {report.checks.settings_changed.text && <p className="note">{report.checks.settings_changed.text}</p>}
        {report.checks.settings_changed.items.map((i) => (
          <p key={i.key}>
            {i.key}: {i.value} (default {i.default})
            {i.changed_on ? `, changed on ${i.changed_on}` : ""}
            {i.note ? `: ${i.note}` : ""}
          </p>
        ))}
        <h3>What the time in a charge file means</h3>
        {report.checks.energy_time_meanings.items.length === 0 && <p className="note">No charge sources.</p>}
        {report.checks.energy_time_meanings.items.map((i) => (
          <TimeMeaningRow key={i.source} item={i} token={token} reload={reload} />
        ))}
        <NewTimeMeaning token={token} reload={reload} />
        <Upload token={token} reload={reload} />
        <h3>Recent uploads: dates and numbers read</h3>
        {report.checks.recent_uploads.length === 0 && <p className="note">No uploads yet.</p>}
        {report.checks.recent_uploads.map((u) => (
          <p key={u.refused ? `r${u.refusal_id}` : `u${u.upload_id}`} className={u.refused ? "error" : undefined}>
            {u.refused ? u.text : `${u.text}, ${u.rows_loaded} loaded, ${u.rows_rejected} rejected`}
            {u.numbers_text ? `. Numbers read: ${u.numbers_text}` : ""}
            {u.fills_text ? `. Fills read: ${u.fills_text}` : ""}
            {u.conflicts_text ? `. ${u.conflicts_text}` : ""}
            {u.rejections && u.rejections.rows > 0 && (
              <>
                {" "}
                {u.rejections.text}
                {u.rejections.groups.map((g) => (
                  <span key={`${g.code}-${g.vehicle_id ?? g.plate}`} className="note">
                    {" "}
                    ({g.registration ?? g.plate ?? "no plate"}, line {g.first_line}
                    {g.first_day ? `, ${g.first_day} to ${g.last_day}` : ""})
                  </span>
                ))}
                {u.rejections.more_groups > 0 && <span className="note"> and {u.rejections.more_groups} more groups</span>}
              </>
            )}
          </p>
        ))}
        {report.checks.recent_uploads.map(
          (u) =>
            u.rejections &&
            u.rejections.groups.map((g) => (
              <DismissGroup
                key={`d${u.upload_id}-${g.code}-${g.vehicle_id ?? g.plate}`}
                group={g}
                token={token}
                reload={reload}
              />
            )),
        )}
        <h3>Rejected rows dismissed with a note</h3>
        {report.checks.rejection_dismissals.items.length === 0 && <p className="note">None dismissed.</p>}
        {report.checks.rejection_dismissals.items.map((d) => (
          <RejectionDismissalRow key={d.id} row={d} token={token} reload={reload} />
        ))}
        <h3>Odometer looks like a trip meter</h3>
        {report.checks.odometer_trip_meter.length === 0 && <p className="note">No notes.</p>}
        {report.checks.odometer_trip_meter.map((n) => (
          <p key={n.vehicle_id}>
            <Unchecked id={n.vehicle_id} />
            {n.text}
          </p>
        ))}
        <h3>Not counted</h3>
        {report.checks.energy_status.message && <p className="note">{report.checks.energy_status.message}</p>}
        {report.checks.energy_status.status_column_seen === true && report.checks.energy_status.not_counted.length === 0 && (
          <p className="note">No energy rows were marked cancelled, declined, failed or refunded.</p>
        )}
        {report.checks.energy_status.not_counted.map((r) => (
          <p key={r.id}>
            {r.registration}
            <Unchecked id={r.vehicle_id} />: {r.text}
          </p>
        ))}
        <h3>Fuel type not checked</h3>
          {report.checks.fuel_type_unchecked.length === 0 && <p className="note">Checked for every fill.</p>}
          {report.checks.fuel_type_unchecked.map((f) => (
            <p key={f.vehicle_id}>
              {f.registration}
              <Unchecked id={f.vehicle_id} />: {f.text}
            </p>
          ))}
          <h3>Tank or battery capacity not recorded</h3>
          {noCapacity.length === 0 && <p className="note">Recorded for every car.</p>}
          {noCapacity.map((c) => (
            <p key={c.vehicle_id}>
              {c.registration}
              <Unchecked id={c.vehicle_id} />: unchecked, so an impossible fill cannot be caught.
            </p>
          ))}
          <h3>EV charge levels</h3>
          {report.checks.ev_levels_missing.length === 0 && <p className="note">Nothing missing.</p>}
          {report.checks.ev_levels_missing.map((e) => (
            <p key={e.vehicle_id}>
              {e.registration}
              <Unchecked id={e.vehicle_id} />: {e.text}.
            </p>
          ))}
          <h3>Small energy while parked</h3>
          {report.checks.standby_notes.length === 0 && <p className="note">No small energy notes this week.</p>}
          {report.checks.standby_notes.length > 0 && (
            <table>
              <thead>
                <tr>
                  <th>Car</th>
                  <th>First day</th>
                  <th>Last day</th>
                  <th>Fills or charges</th>
                  <th>Quantity</th>
                  <th>Minimum for a flag</th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {report.checks.standby_notes.map((n) => (
                  <tr key={`${n.vehicle_id}-${n.first_day}-${n.unit}`}>
                    <td>
                      {n.registration}
                      <Unchecked id={n.vehicle_id} />
                    </td>
                    <td>{n.first_day}</td>
                    <td>{n.last_day}</td>
                    <td>{n.event_count}</td>
                    <td>
                      {n.quantity_shown} {n.unit}
                    </td>
                    <td>
                      {n.minimum_shown} {n.unit}
                    </td>
                    <td>{n.text}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <h3>Less energy than expected</h3>
          {report.checks.energy_low.length === 0 && <p className="note">No car has two windows in a row with less energy than expected.</p>}
          {report.checks.energy_low.map((n) => (
            <div key={`${n.kind}-${n.vehicle_id}-${n.unit}-${n.window_ids.join("-")}`}>
              <p>
                {n.text}
                <Unchecked id={n.vehicle_id} />
              </p>
              <ReferenceOfferControl row={n} token={token} reload={reload} />
            </div>
          ))}
          <h3>Own references</h3>
          {report.checks.own_references.length === 0 && <p className="note">No car has a confirmed reference.</p>}
          {report.checks.own_references.map((r) => (
            <div key={r.vehicle_id}>
              <OwnReferenceRow row={r} token={token} reload={reload} />
            </div>
          ))}
          <h3>Starting values in use</h3>
          <StartingValuesSection block={report.checks.starting_values} token={token} reload={reload} />
          <h3>Shared meters</h3>
          <p>{report.checks.shared_meters}</p>
        </section>

        <section>
          <h2>Other cars</h2>
          {quietCars.length === 0 && <p className="note">None.</p>}
          {quietCars.map((c) => (
            <p key={c.vehicle_id}>
              <Reg car={c} />:{" "}
              {Object.entries(c.state_counts)
                .filter(([, n]) => n > 0)
                .map(([state, n]) => `${state} ${n}`)
                .join(", ")}
              {c.learning_text ? `. ${c.learning_text}` : ""}
            </p>
          ))}
        </section>

        <Summary token={token} version={report} />

        <details className="settings">
          <summary>Settings in force</summary>
          <table>
            <thead>
              <tr>
                <th>Setting</th>
                <th>Value</th>
                <th>Default</th>
                <th>Changed</th>
              </tr>
            </thead>
            <tbody>
              {report.settings_in_force.map((s) => (
                <tr key={s.key}>
                  <td>{s.key}</td>
                  <td>{s.value}</td>
                  <td>{s.default}</td>
                  <td>{s.overridden ? "yes" : "no"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      </div>
    </NotFullyChecked.Provider>
  );
}
