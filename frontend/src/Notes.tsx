import { useEffect, useState } from "react";
import { postAction } from "./api";
import type { Refusal } from "./api";
import { Unchecked, Waiting } from "./Waiting";
import type {
  DeviceOverlapItem,
  EventOdometer,
  FillHeld,
  FillInsideTrip,
  FlagRow,
  FullAssumedCar,
  ImplausibleTrip,
  EnergyLow,
  OdometerStep,
  OwnReferenceItem,
  RegistrationMatchHeld,
  StartingValuesBlock,
  ReportedCancelled,
  RowConflictGroup,
  RowConflictItem,
  AfterRetirementCar,
  RejectionDismissalItem,
  RejectionGroup,
  UnknownPlateItem,
  TimeMeaningItem,
} from "./types";

function show(value: number | string | null | undefined): string {
  return value === null || value === undefined ? "none" : String(value);
}

export function ImplausibleTripRow({ row, token, reload }: { row: ImplausibleTrip; token: string; reload: () => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function send(status: "confirmed" | "excluded") {
    setBusy(true);
    setProblem(null);
    const outcome = await postAction(token, `/trips/${row.trip_id}/review`, {
      status,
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
      <td>{row.started_at}</td>
      <td>{row.ended_at}</td>
      <td>{row.distance_km_shown} km</td>
      <td>{row.speed_kmh_shown} km per hour</td>
      <td>
        {row.day_figures.map((f) => (
          <p key={f.day}>
            {f.day}: with the trip GPS {f.with_trip.gps_km_shown} km, unexplained {f.with_trip.unexplained_km_shown} km;
            without it GPS {f.without_trip.gps_km_shown} km, unexplained {f.without_trip.unexplained_km_shown} km
          </p>
        ))}
      </td>
      <td>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        <label>
          Note (needed to leave it out){" "}
          <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        <div className="actions">
          <button type="button" disabled={busy} onClick={() => send("confirmed")}>
            Keep the trip
          </button>
          <button type="button" disabled={busy || note.trim() === ""} onClick={() => send("excluded")}>
            Leave it out
          </button>
        </div>
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

function useAction(token: string, reload: () => void) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  async function run(path: string, body: unknown) {
    setBusy(true);
    setProblem(null);
    setRefusal(null);
    const outcome = await postAction(token, path, body);
    setBusy(false);
    if (outcome.ok) {
      reload();
    } else {
      setProblem(outcome.message);
      setRefusal(outcome.refusal);
    }
  }
  return { busy, problem, refusal, run };
}

function NoteField({
  note,
  setNote,
  label = "Note (optional)",
}: {
  note: string;
  setNote: (v: string) => void;
  label?: string;
}) {
  return (
    <label>
      {label}{" "}
      <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
    </label>
  );
}

function withNote(body: Record<string, unknown>, note: string) {
  return note.trim() !== "" ? { ...body, note: note.trim() } : body;
}

export function FillHeldRow({ row, token, reload }: { row: FillHeld; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [entering, setEntering] = useState(false);
  const [figure, setFigure] = useState("");
  const [note, setNote] = useState("");
  const valid = figure.trim() !== "" && Number.isFinite(Number(figure)) && Number(figure) > 0;
  const path = `/energy-events/${row.event_id}/review`;
  const duplicate = row.duplicate_of;
  return (
    <tr>
      <td>
        {row.registration}
        <Unchecked id={row.vehicle_id} />
      </td>
      <td>{row.occurred_at}</td>
      <td>
        {row.quantity_shown} {row.unit} from {row.source}
        {duplicate && (
          <p>
            other fill: {duplicate.quantity_shown} {duplicate.unit} on {duplicate.occurred_at} from {duplicate.source}
          </p>
        )}
      </td>
      <td>
        {row.capacity_qty === null ? "not recorded" : `${row.capacity_qty_shown} ${row.unit}`}
      </td>
      <td>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        <NoteField
          note={note}
          setNote={setNote}
          label={duplicate ? "Note (needed to leave this one out)" : "Note (optional)"}
        />
        <div className="actions">
          <button type="button" disabled={busy} onClick={() => run(path, withNote({ status: "confirmed" }, note))}>
            {duplicate
              ? "Keep both"
              : row.corrected_quantity !== null
                ? `Keep as entered (${row.uploaded_quantity_shown} ${row.unit})`
                : "Keep as entered"}
          </button>
          {duplicate && (
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() => run(path, withNote({ status: "excluded" }, note))}
            >
              Leave this one out
            </button>
          )}
          {!duplicate && !entering && (
            <button type="button" disabled={busy} onClick={() => setEntering(true)}>
              Enter the right quantity
            </button>
          )}
        </div>
        {entering && (
          <div className="actions">
            <label>
              Right quantity ({row.unit}){" "}
              <input type="number" min="0" step="any" value={figure} onChange={(e) => setFigure(e.target.value)} />
            </label>
            <button
              type="button"
              disabled={busy || !valid}
              onClick={() => run(path, withNote({ status: "corrected", corrected_quantity: Number(figure) }, note))}
            >
              Save quantity
            </button>
          </div>
        )}
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

export function ReportedCancelledRow({
  row,
  token,
  reload,
}: {
  row: ReportedCancelled;
  token: string;
  reload: () => void;
}) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const path = `/energy-events/${row.energy_event_id}/review`;
  return (
    <tr>
      <td>
        {row.registration}
        <Unchecked id={row.vehicle_id} />
      </td>
      <td>
        {row.fill.occurred_at}: {row.fill.quantity_shown} {row.fill.unit} from {row.fill.source}
      </td>
      <td>
        {row.reports.map((r) => (
          <p key={r.not_counted_id}>
            {r.status}: {r.quantity_shown} {r.unit} from {r.source}
          </p>
        ))}
      </td>
      <td>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        <NoteField note={note} setNote={setNote} label="Note (needed to leave it out)" />
        <div className="actions">
          <button
            type="button"
            disabled={busy || note.trim() === ""}
            onClick={() => run(path, withNote({ status: "excluded" }, note))}
          >
            Leave it out
          </button>
          <button type="button" disabled={busy} onClick={() => run(path, withNote({ status: "confirmed" }, note))}>
            Keep it counted
          </button>
        </div>
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

export function OdometerStepRow({
  row,
  token,
  reload,
}: {
  row: OdometerStep;
  token: string;
  reload: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const path = `/odometer-readings/${row.odometer_reading_id}/reset`;
  async function send(method: "POST" | "DELETE") {
    setBusy(true);
    setProblem(null);
    const outcome = await postAction(token, path, { note: note.trim() }, method);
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
      <td>
        {row.from_km_shown} km to {row.to_km_shown} km on {row.recorded_at}
      </td>
      <td>
        <p>{row.text}</p>
        {row.state === "open" && <Waiting days={row.waiting_days} keeps={row.keeps} />}
        {row.recorded_text && <p className="note">{row.recorded_text}</p>}
        {(row.state === "recorded" || row.continues) && (
          <>
            <NoteField note={note} setNote={setNote} label="Note (required)" />
            <div className="actions">
              {row.state === "open" ? (
                <button type="button" disabled={busy || note.trim() === ""} onClick={() => send("POST")}>
                  Record as reset
                </button>
              ) : (
                <button type="button" disabled={busy || note.trim() === ""} onClick={() => send("DELETE")}>
                  Remove
                </button>
              )}
            </div>
          </>
        )}
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

export function FillTimeRow({ row, token, reload }: { row: FillInsideTrip; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [entering, setEntering] = useState(false);
  const [moment, setMoment] = useState("");
  const [note, setNote] = useState("");
  const path = `/energy-events/${row.event_id}/time`;
  return (
    <tr>
      <td>
        {row.registration}
        <Unchecked id={row.vehicle_id} />
      </td>
      <td>{row.occurred_at}</td>
      <td>
        {row.trip_started_at} to {row.trip_ended_at}, {show(row.trip_source)}
      </td>
      <td>{row.state}</td>
      <td>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        {row.state === "noted" && (
          <>
            <NoteField note={note} setNote={setNote} />
            <div className="actions">
              <button type="button" disabled={busy} onClick={() => run(path, withNote({ status: "confirmed" }, note))}>
                Keep this time
              </button>
              {!entering && (
                <button type="button" disabled={busy} onClick={() => setEntering(true)}>
                  Enter the right time
                </button>
              )}
            </div>
            {entering && (
              <div className="actions">
                <label>
                  Right time{" "}
                  <input type="datetime-local" value={moment} onChange={(e) => setMoment(e.target.value)} />
                </label>
                <button
                  type="button"
                  disabled={busy || moment === ""}
                  onClick={() => run(path, withNote({ status: "corrected", corrected_at: moment }, note))}
                >
                  Save time
                </button>
              </div>
            )}
          </>
        )}
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

export function RegistrationMatchRow({
  row,
  token,
  reload,
}: {
  row: RegistrationMatchHeld;
  token: string;
  reload: () => void;
}) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const path = `/registration-matches/${row.match_id}`;
  return (
    <tr>
      <td>{row.incoming_registration}</td>
      <td>
        {row.candidate_registration}
        <Unchecked id={row.candidate_vehicle_id} />
      </td>
      <td>{row.rows_held}</td>
      <td>{row.created_at.slice(0, 10)}</td>
      <td>
        <p>{row.text}</p>
        <Waiting days={row.waiting_days} keeps={row.keeps} />
        <NoteField note={note} setNote={setNote} />
        <div className="actions">
          <button type="button" disabled={busy} onClick={() => run(path, withNote({ decision: "different_car" }, note))}>
            Different car
          </button>
          <button type="button" disabled={busy} onClick={() => run(path, withNote({ decision: "same_car" }, note))}>
            Same car
          </button>
        </div>
        {problem && <p className="error">{problem}</p>}
      </td>
    </tr>
  );
}

export function AllDifferentCars({ token, reload }: { token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  return (
    <div className="actions">
      <button type="button" disabled={busy} onClick={() => run("/registration-matches/decide", { decision: "different_car" })}>
        All different cars
      </button>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function EventOdometerRow({
  row,
  registration,
  token,
  reload,
}: {
  row: EventOdometer;
  registration: string;
  token: string;
  reload: () => void;
}) {
  const { busy, problem, run } = useAction(token, reload);
  const [entering, setEntering] = useState(false);
  const [figure, setFigure] = useState("");
  const path = `/energy-events/${row.event_id}/odometer`;
  const valid = figure.trim() !== "" && Number.isFinite(Number(figure)) && Number(figure) >= 0;
  return (
    <div>
      <p>
        {registration}
        <Unchecked id={row.vehicle_id} />: {row.label}. Entered {row.entered_km_shown} km on {row.occurred_at}, readings around it{" "}
        {row.before_km_shown} km and {row.after_km_shown} km.
      </p>
      <Waiting days={row.waiting_days} keeps={row.keeps} />
      <div className="actions">
        <button type="button" disabled={busy} onClick={() => run(path, { status: "confirmed" })}>
          Keep as entered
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
            <input type="number" min="0" step="any" value={figure} onChange={(e) => setFigure(e.target.value)} />
          </label>
          <button
            type="button"
            disabled={busy || !valid}
            onClick={() => run(path, { status: "corrected", reading_km: Number(figure) })}
          >
            Save figure
          </button>
        </div>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function CheckedControl({ flag, token, reload }: { flag: FlagRow; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  return (
    <div className="checked">
      {flag.checked_at && (
        <p className="note">
          checked on {flag.checked_at.slice(0, 10)}: {flag.checked_note}
        </p>
      )}
      {flag.checked_at && flag.since_check && <p className="note building">{flag.since_check.text}</p>}
      {flag.kind === "energy_event_held" && flag.status === "open" && <p>Decide this under Fills held</p>}
      {flag.kind !== "energy_event_held" && flag.status === "open" && !open && (
        <button type="button" onClick={() => setOpen(true)}>
          Mark as checked
        </button>
      )}
      {open && (
        <div className="actions">
          <label>
            Note{" "}
            <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <button type="button" disabled={busy || note.trim() === ""} onClick={() => run(`/flags/${flag.id}/check`, { note: note.trim() })}>
            Save as checked
          </button>
        </div>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function FullAssumedRow({ row, token, reload }: { row: FullAssumedCar; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  return (
    <div>
      <p>
        {row.registration}
        <Unchecked id={row.vehicle_id} /> {row.text}
      </p>
      <NoteField note={note} setNote={setNote} label="Note (needed to say it was not a full fill)" />
      <ul>
        {row.events.map((e) => (
          <li key={e.event_id}>
            {e.occurred_at}: {e.quantity_shown} {e.unit}{" "}
            <button
              type="button"
              disabled={busy}
              onClick={() => run(`/energy-events/${e.event_id}/full`, withNote({ is_full: true }, note))}
            >
              It was a full fill
            </button>{" "}
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() => run(`/energy-events/${e.event_id}/full`, withNote({ is_full: false }, note))}
            >
              It was not a full fill
            </button>
          </li>
        ))}
      </ul>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function RowConflictRow({ row, token, reload }: { row: RowConflictItem; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const path = `/row-conflicts/${row.id}`;
  const noted = note.trim() !== "";
  return (
    <div>
      <p>
        {row.text}
        <Unchecked id={row.vehicle_id} />
      </p>
      <Waiting days={row.waiting_days} keeps={row.keeps} />
      {row.state === "open" && (
        <>
          <NoteField note={note} setNote={setNote} label="Note (needed to use the uploaded figure)" />
          <div className="actions">
            <button type="button" disabled={busy} onClick={() => run(`${path}/keep`, withNote({}, note))}>
              Keep the stored figure
            </button>
            <button
              type="button"
              disabled={busy || !noted || !row.actionable}
              onClick={() => run(`${path}/use`, withNote({}, note))}
            >
              Use the uploaded figure
            </button>
          </div>
        </>
      )}
      {row.state === "used" && (
        <>
          <NoteField note={note} setNote={setNote} label="Note (needed to reverse)" />
          <div className="actions">
            <button type="button" disabled={busy || !noted} onClick={() => run(`${path}/reverse`, withNote({}, note))}>
              Reverse: use the stored figure again
            </button>
          </div>
        </>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function DeviceOverlapRow({ row, token, reload }: { row: DeviceOverlapItem; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const path = `/vehicles/${row.vehicle_id}/primary-device`;
  const noted = note.trim() !== "";
  return (
    <div>
      <p>
        {row.text}
        <Unchecked id={row.vehicle_id} />
      </p>
      <NoteField note={note} setNote={setNote} label="Note (needed to name the device)" />
      <div className="actions">
        {[row.device_a, row.device_b].map((serial) => (
          <button
            key={serial}
            type="button"
            disabled={busy || !noted || row.primary_device === serial}
            onClick={() => run(path, { source: row.source, device_serial: serial, note: note.trim() })}
          >
            Use device {serial}
          </button>
        ))}
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

const PLATE_UNITS: Record<string, string> = { petrol: "km/l", diesel: "km/l", cng: "km/kg", ev: "km/kWh" };

export function UnknownPlateRow({ row, token, reload }: { row: UnknownPlateItem; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const [model, setModel] = useState("");
  const [type, setType] = useState("petrol");
  const [baseline, setBaseline] = useState("");
  const [maxKm, setMaxKm] = useState("");
  const [capacity, setCapacity] = useState("");
  const path = `/unknown-plates/${row.id}`;
  const waiting = row.state === "open" || row.reopened;
  const valid =
    model.trim() !== "" &&
    Number(baseline) > 0 &&
    (maxKm.trim() === "" || Number(maxKm) > 0) &&
    (capacity.trim() === "" || Number(capacity) > 0);
  function addCar() {
    const body: Record<string, unknown> = {
      model: model.trim(),
      energy_type: type,
      baseline_efficiency: Number(baseline),
      efficiency_unit: PLATE_UNITS[type],
    };
    if (maxKm.trim() !== "") {
      body.odometer_max_km = Number(maxKm);
    }
    if (capacity.trim() !== "") {
      body.capacity = Number(capacity);
    }
    run(`${path}/add-car`, body);
  }
  return (
    <div>
      <p>{row.text}</p>
      <Waiting days={waiting ? row.waiting_days : null} keeps={null} />
      {waiting && (
        <>
          <div className="actions">
            <label>
              Model <input type="text" value={model} onChange={(e) => setModel(e.target.value)} />
            </label>{" "}
            <label>
              Type{" "}
              <select value={type} onChange={(e) => setType(e.target.value)}>
                {Object.keys(PLATE_UNITS).map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </label>{" "}
            <span>{PLATE_UNITS[type]}</span>{" "}
            <label>
              Baseline <input type="number" min="0" value={baseline} onChange={(e) => setBaseline(e.target.value)} />
            </label>{" "}
            <label>
              Odometer maximum (optional){" "}
              <input type="number" min="0" value={maxKm} onChange={(e) => setMaxKm(e.target.value)} />
            </label>{" "}
            <label>
              Capacity (optional) <input type="number" min="0" value={capacity} onChange={(e) => setCapacity(e.target.value)} />
            </label>{" "}
            <button type="button" disabled={busy || !valid} onClick={addCar}>
              Add this car
            </button>
          </div>
          <NoteField note={note} setNote={setNote} label="Note (needed to say it is not ours)" />
          <div className="actions">
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() => run(`${path}/ignore`, withNote({}, note))}
            >
              Not ours
            </button>
          </div>
        </>
      )}
      {row.state === "ignored" && !row.reopened && (
        <>
          <NoteField note={note} setNote={setNote} label="Note (needed to take it back)" />
          <div className="actions">
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() => run(`${path}/reverse`, withNote({}, note))}
            >
              Reverse: it is ours
            </button>
          </div>
        </>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function AfterRetirementRow({ row, token, reload }: { row: AfterRetirementCar; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const [capped, setCapped] = useState<string | null>(null);
  async function unretire() {
    const outcome = await postAction(token, `/vehicles/${row.vehicle_id}/retire`, { note: note.trim() }, "DELETE");
    if (outcome.ok) {
      setCapped(null);
      reload();
    } else {
      setCapped(outcome.message.includes("fleet limit") ? `${outcome.message}. Retire another car first.` : outcome.message);
    }
  }
  return (
    <div>
      <p>{row.text}</p>
      <NoteField note={note} setNote={setNote} label="Note (needed to ignore these rows or to put the car back)" />
      <div className="actions">
        <button type="button" disabled={busy || note.trim() === ""} onClick={unretire}>
          This car is not retired
        </button>
        <button
          type="button"
          disabled={busy || note.trim() === ""}
          onClick={() => run(`/vehicles/${row.vehicle_id}/retirement-ignore`, withNote({}, note))}
        >
          Ignore these rows
        </button>
      </div>
      {capped && <p className="error">{capped}</p>}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function DismissGroup({ group, token, reload }: { group: RejectionGroup; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  if (group.dismissal) {
    return (
      <p className="note">
        {group.registration ?? group.plate ?? "no plate"}: dismissed on {group.dismissal.on}: {group.dismissal.note}
        {group.dismissal.more > 0 ? ` (${group.dismissal.more} more rows since)` : ""}
      </p>
    );
  }
  const target = group.dismiss;
  if (!target) {
    return null;
  }
  return (
    <div>
      <NoteField note={note} setNote={setNote} label={`Note (needed to dismiss ${target.rows} rows of ${group.registration ?? group.plate ?? "no plate"})`} />
      <div className="actions">
        <button
          type="button"
          disabled={busy || note.trim() === ""}
          onClick={() =>
            run("/upload-rejections/dismiss", {
              kind: target.kind,
              code: target.code,
              vehicle_id: target.vehicle_id,
              plate_key: target.plate_key,
              expected_rows: target.rows,
              note: note.trim(),
            })
          }
        >
          Dismiss with a note
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function RejectionDismissalRow({
  row,
  token,
  reload,
}: {
  row: RejectionDismissalItem;
  token: string;
  reload: () => void;
}) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  return (
    <div>
      <p>{row.text}</p>
      {row.reversed_on === null && (
        <>
          <NoteField note={note} setNote={setNote} label="Note (needed to count these rows again)" />
          <div className="actions">
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() => run(`/upload-rejections/dismissals/${row.id}/reverse`, withNote({}, note))}
            >
              Count these rows again
            </button>
          </div>
        </>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function ConflictGroupRow({ group, token, reload }: { group: RowConflictGroup; token: string; reload: () => void }) {
  const { busy, problem, refusal, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const [leftOut, setLeftOut] = useState<number[]>([]);
  const blockers = refusal && refusal.others !== undefined ? refusal.items : [];
  useEffect(() => {
    setLeftOut(blockers.map((b) => b.id));
  }, [refusal]);
  const noted = note.trim() !== "";
  const body = {
    kind: group.kind,
    fields: group.fields,
    upload_id: group.upload_id,
    vehicle_id: group.vehicle_id,
    unit: group.unit,
    expected: group.count,
  };
  return (
    <div>
      <p>
        {group.text} {group.registrations.join(", ")}
      </p>
      <NoteField note={note} setNote={setNote} label={`Note (needed to use the uploaded figures of all ${group.count})`} />
      <div className="actions">
        <button type="button" disabled={busy} onClick={() => run("/row-conflicts/bulk/keep", withNote(body, note))}>
          Keep the stored figures ({group.count})
        </button>
        <button
          type="button"
          disabled={busy || !noted || !group.actionable}
          onClick={() => run("/row-conflicts/bulk/use", withNote(body, note))}
        >
          Use the uploaded figures ({group.count})
        </button>
      </div>
      {blockers.length > 0 && (
        <div className="blockers">
          {blockers.map((b) => (
            <label key={b.id}>
              <input
                type="checkbox"
                checked={leftOut.includes(b.id)}
                onChange={(e) =>
                  setLeftOut(e.target.checked ? [...leftOut, b.id] : leftOut.filter((id) => id !== b.id))
                }
              />{" "}
              left out: {b.car} {b.date} {b.figure_shown}
            </label>
          ))}
          <button
            type="button"
            disabled={busy || !noted}
            onClick={() =>
              run("/row-conflicts/bulk/use", {
                ...withNote(body, note),
                leave_out: leftOut,
              })
            }
          >
            Use the other {refusal?.others}
          </button>
        </div>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function ConflictBatchRow({ batchId, count, token, reload }: { batchId: number; count: number; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  return (
    <div>
      <p>
        {count} uploaded figures were used together (batch {batchId}).
      </p>
      <NoteField note={note} setNote={setNote} label="Note (needed to reverse the batch)" />
      <div className="actions">
        <button
          type="button"
          disabled={busy || note.trim() === ""}
          onClick={() => run("/row-conflicts/bulk/reverse", withNote({ batch_id: batchId, expected: count }, note))}
        >
          Reverse the batch: use the stored figures again ({count})
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

const MEANING_OPTIONS = [
  ["start", "start of the charge"],
  ["end", "end of the charge"],
  ["not_stated", "not stated"],
  ["date_only", "date only"],
  ["posted_date", "posted date"],
] as const;

function MeaningControl({
  source,
  current,
  currentLag,
  token,
  reload,
}: {
  source: string;
  current: TimeMeaningItem["meaning"];
  currentLag: number | null;
  token: string;
  reload: () => void;
}) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const [meaning, setMeaning] = useState(current);
  const [lag, setLag] = useState(currentLag === null ? "" : String(currentLag));
  const unchanged = meaning === current && (meaning !== "posted_date" || lag === (currentLag === null ? "" : String(currentLag)));
  return (
    <div>
      <label>
        Time in the file{" "}
        <select value={meaning} onChange={(e) => setMeaning(e.target.value as TimeMeaningItem["meaning"])}>
          {MEANING_OPTIONS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {meaning === "posted_date" && (
        <label>
          Days between the fill and the posting (optional){" "}
          <input type="number" min={0} max={14} value={lag} onChange={(e) => setLag(e.target.value)} />
        </label>
      )}
      <NoteField note={note} setNote={setNote} label={`Note (needed to set the time meaning of ${source})`} />
      <div className="actions">
        <button
          type="button"
          disabled={busy || note.trim() === "" || unchanged}
          onClick={() =>
            run(`/energy-sources/${encodeURIComponent(source)}/time-meaning`, {
              meaning,
              note: note.trim(),
              ...(meaning === "posted_date" && lag !== "" ? { lag_days: Number(lag) } : {}),
            })
          }
        >
          Set the time meaning
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function TimeMeaningRow({ item, token, reload }: { item: TimeMeaningItem; token: string; reload: () => void }) {
  return (
    <div>
      <p>
        {item.source}: {item.meaning.replace("_", " ")}
        {item.lag_days !== null ? `, ${item.lag_days} days` : ""}
        {item.set_on ? `, set on ${item.set_on}` : ""}
        {item.note ? `: ${item.note}` : ""}
      </p>
      {item.check_text && (
        <p className="note">
          {item.check_text} ({item.fills_not_checked} fills)
        </p>
      )}
      <MeaningControl source={item.source} current={item.meaning} currentLag={item.lag_days} token={token} reload={reload} />
    </div>
  );
}

export function NewTimeMeaning({ token, reload }: { token: string; reload: () => void }) {
  const [source, setSource] = useState("");
  return (
    <div>
      <label>
        A source that states only dates (its name, as in the source column of the file){" "}
        <input type="text" maxLength={16} value={source} onChange={(e) => setSource(e.target.value)} />
      </label>
      {source.trim() !== "" && (
        <MeaningControl source={source.trim()} current="not_stated" currentLag={null} token={token} reload={reload} />
      )}
    </div>
  );
}

export function ReferenceOfferControl({ row, token, reload }: { row: EnergyLow; token: string; reload: () => void }) {
  const { busy, problem, run } = useAction(token, reload);
  const [note, setNote] = useState("");
  const offer = row.proposal ?? null;
  if (offer === null) {
    return null;
  }
  return (
    <div>
      <p>{offer.text}</p>
      {offer.state === "offered" && (
        <>
          <NoteField note={note} setNote={setNote} label="Note (required)" />
          <div className="actions">
            <button
              type="button"
              disabled={busy || note.trim() === ""}
              onClick={() =>
                run(`/vehicles/${row.vehicle_id}/reference/confirm`, { efficiency: offer.efficiency, note: note.trim() })
              }
            >
              Use this figure as the car's own reference
            </button>
          </div>
        </>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function OwnReferenceRow({ row, token, reload }: { row: OwnReferenceItem; token: string; reload: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState("");
  async function send(path: string, method: "POST" | "DELETE") {
    setBusy(true);
    setProblem(null);
    const outcome = await postAction(token, path, { note: note.trim() }, method);
    setBusy(false);
    if (outcome.ok) {
      reload();
    } else {
      setProblem(outcome.message);
    }
  }
  const path = `/vehicles/${row.vehicle_id}/reference`;
  return (
    <div>
      <p>{row.text}</p>
      {row.state === "due" && <p className="note">Review due since {row.review_due_on}.</p>}
      {row.state === "lapsed" && <p className="note">Lapsed: the model figure applies again.</p>}
      <NoteField note={note} setNote={setNote} label="Note (required)" />
      <div className="actions">
        {row.state === "due" && (
          <button type="button" disabled={busy || note.trim() === ""} onClick={() => send(`${path}/review`, "POST")}>
            Review and keep
          </button>
        )}
        <button type="button" disabled={busy || note.trim() === ""} onClick={() => send(path, "DELETE")}>
          Remove the reference
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function StartingValuesSection({ block, token, reload }: { block: StartingValuesBlock; token: string; reload: () => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  async function send() {
    setBusy(true);
    setProblem(null);
    const outcome = await postAction(token, "/settings/starting-values/reviewed", { note: note.trim() });
    setBusy(false);
    if (outcome.ok) {
      setNote("");
      reload();
    } else {
      setProblem(outcome.message);
    }
  }
  return (
    <div>
      <p className="note">Data so far: {block.weeks_of_data} weeks. Last reviewed: {block.last_reviewed_on ?? "never"}.</p>
      {block.text && <p className="note">{block.text}</p>}
      {block.items.length === 0 && <p className="note">Nothing this week rests on a starting value.</p>}
      {block.items.map((i) => (
        <p key={i.key}>{i.text}</p>
      ))}
      <p>
        <a href={block.link}>See what a different value would change</a>
      </p>
      <NoteField note={note} setNote={setNote} label="Note (required)" />
      <div className="actions">
        <button type="button" disabled={busy || note.trim() === ""} onClick={send}>
          I looked at the starting values and kept them
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}
