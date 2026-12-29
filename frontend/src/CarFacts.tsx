import { useState } from "react";
import { postAction } from "./api";
import type { Car, Correction, FactChange } from "./types";

const CORRECTION_LABELS: Record<string, string> = {
  reading: "Odometer reading",
  fill_quantity: "Fill quantity",
  fill_odometer: "Odometer on a fill",
  fill_fields: "Fill unit, measure point, amount or charge level",
  fill_time: "Fill time",
};

function CorrectionLine({ row }: { row: Correction }) {
  const unit = row.unit && row.unit !== "minutes" ? ` ${row.unit}` : "";
  return (
    <li>
      {CORRECTION_LABELS[row.kind] ?? row.kind} on {row.day}: uploaded {row.uploaded}
      {unit}, corrected to {row.corrected}
      {unit}
      {row.note ? `: ${row.note}` : ""}
    </li>
  );
}

const LABELS: Record<string, string> = {
  capacity: "Tank or battery capacity",
  odometer_max: "Odometer maximum",
  resolution: "Odometer resolution",
};

const FIELDS: Record<string, string> = {
  capacity: "capacity_qty",
  odometer_max: "odometer_max_km",
  resolution: "odometer_resolution_km",
};

function FactLine({ fact }: { fact: FactChange }) {
  const value = fact.value === null ? "not recorded" : `${fact.value} ${fact.unit ?? ""}`.trim();
  const when = fact.changed_on === null ? "set when loaded" : `changed on ${fact.changed_on}: ${fact.note ?? "no note given"}`;
  return (
    <li>
      {LABELS[fact.fact] ?? fact.fact}: {value} ({when})
    </li>
  );
}

const TYPE_UNITS: Record<string, string> = {
  petrol: "km/l",
  diesel: "km/l",
  cng: "km/kg",
  ev: "km/kWh",
};

function TypeCorrection({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  const [type, setType] = useState("petrol");
  const [baseline, setBaseline] = useState("");
  const [capacity, setCapacity] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const valid =
    baseline.trim() !== "" &&
    Number(baseline) > 0 &&
    note.trim() !== "" &&
    (capacity.trim() === "" || Number(capacity) > 0);
  async function save() {
    setBusy(true);
    setProblem(null);
    const body: Record<string, unknown> = {
      energy_type: type,
      efficiency_unit: TYPE_UNITS[type],
      baseline_efficiency: Number(baseline),
      note: note.trim(),
    };
    if (capacity.trim() !== "") {
      body.capacity_qty = Number(capacity);
    }
    const outcome = await postAction(token, `/vehicles/${car.vehicle_id}/type-correction`, body);
    setBusy(false);
    if (outcome.ok) {
      setBaseline("");
      setCapacity("");
      setNote("");
      reload();
    } else {
      setProblem(outcome.message);
    }
  }
  return (
    <div className="actions">
      <strong>Correct the fuel type</strong>{" "}
      <label>
        Type{" "}
        <select value={type} onChange={(e) => setType(e.target.value)}>
          {Object.keys(TYPE_UNITS).map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </label>{" "}
      <span>{TYPE_UNITS[type]}</span>{" "}
      <label>
        Baseline <input type="number" min="0" value={baseline} onChange={(e) => setBaseline(e.target.value)} />
      </label>{" "}
      <label>
        Capacity (optional) <input type="number" min="0" value={capacity} onChange={(e) => setCapacity(e.target.value)} />
      </label>{" "}
      <label>
        Note <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>{" "}
      <button type="button" disabled={busy || !valid} onClick={save}>
        Correct the fuel type
      </button>
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}

export function CarFacts({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  const [fact, setFact] = useState("capacity");
  const [figure, setFigure] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const valid = figure.trim() !== "" && Number.isFinite(Number(figure)) && Number(figure) > 0;
  async function save(value: number | null) {
    setBusy(true);
    setProblem(null);
    const body: Record<string, unknown> = { [FIELDS[fact]]: value };
    if (note.trim() !== "") {
      body.note = note.trim();
    }
    const outcome = await postAction(token, `/vehicles/${car.vehicle_id}`, body, "PATCH");
    setBusy(false);
    if (outcome.ok) {
      setFigure("");
      setNote("");
      reload();
    } else {
      setProblem(outcome.message);
    }
  }
  return (
    <div className="car-facts">
      <p>{car.registration}</p>
      <ul>
        {car.fact_changes.map((f) => (
          <FactLine key={f.fact} fact={f} />
        ))}
      </ul>
      <div className="actions">
        <label>
          Fact{" "}
          <select value={fact} onChange={(e) => setFact(e.target.value)}>
            {Object.keys(LABELS).map((k) => (
              <option key={k} value={k}>
                {LABELS[k]}
              </option>
            ))}
          </select>
        </label>{" "}
        <label>
          New figure <input type="number" min="0" value={figure} onChange={(e) => setFigure(e.target.value)} />
        </label>{" "}
        <label>
          Note <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>{" "}
        <button type="button" disabled={busy || !valid} onClick={() => save(Number(figure))}>
          Save
        </button>{" "}
        <button type="button" disabled={busy} onClick={() => save(null)}>
          Clear
        </button>
      </div>
      {problem && <p className="error">{problem}</p>}
      {!car.fills_loaded && car.energy_type !== "hybrid" && <TypeCorrection car={car} token={token} reload={reload} />}
      {car.corrections.length > 0 && (
        <ul>
          {car.corrections.map((c) => (
            <CorrectionLine key={`${c.kind}-${c.item_id}`} row={c} />
          ))}
        </ul>
      )}
      <NewRegistration car={car} token={token} reload={reload} />
    </div>
  );
}

function NewRegistration({ car, token, reload }: { car: Car; token: string; reload: () => void }) {
  const [plate, setPlate] = useState("");
  const [day, setDay] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [removeNote, setRemoveNote] = useState("");
  const newest = car.formerly[0];
  async function send(path: string, body: unknown, method: "POST" | "DELETE") {
    setBusy(true);
    setProblem(null);
    const outcome = await postAction(token, path, body, method);
    setBusy(false);
    if (outcome.ok) {
      setPlate("");
      setDay("");
      setNote("");
      setRemoveNote("");
      reload();
    } else {
      setProblem(outcome.message);
    }
  }
  return (
    <div className="actions">
      <label>
        New registration <input type="text" maxLength={32} value={plate} onChange={(e) => setPlate(e.target.value)} />
      </label>{" "}
      <label>
        From <input type="date" value={day} onChange={(e) => setDay(e.target.value)} />
      </label>{" "}
      <label>
        Note <input type="text" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </label>{" "}
      <button
        type="button"
        disabled={busy || plate.trim() === "" || day === "" || note.trim() === ""}
        onClick={() =>
          send(`/vehicles/${car.vehicle_id}/registration`, { registration: plate.trim(), effective_on: day, note: note.trim() }, "POST")
        }
      >
        Record a new registration
      </button>
      {newest && (
        <>
          {" "}
          <label>
            Note <input type="text" maxLength={500} value={removeNote} onChange={(e) => setRemoveNote(e.target.value)} />
          </label>{" "}
          <button
            type="button"
            disabled={busy || removeNote.trim() === ""}
            onClick={() =>
              send(`/vehicles/${car.vehicle_id}/registration/${newest.alias_id}`, { note: removeNote.trim() }, "DELETE")
            }
          >
            Remove (back to {newest.registration})
          </button>
        </>
      )}
      {problem && <p className="error">{problem}</p>}
    </div>
  );
}
