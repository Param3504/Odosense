import { useRef, useState } from "react";
import { uploadFile } from "./api";
import type { UploadKind, UploadResponse } from "./types";

const KINDS: UploadKind[] = ["vehicles", "odometer", "trips", "energy", "device_seen", "vehicle_events"];

function Result({ body }: { body: UploadResponse }) {
  const shown = body.issues.slice(0, 20);
  const rest = body.issues.length - shown.length;
  return (
    <div className="upload-result">
      <p>
        {body.kind}: {body.rows_total} rows, {body.loaded} loaded, {body.duplicates} duplicates, {body.rejected}{" "}
        rejected, {body.overlaps} overlaps, {body.matched} matched, {body.held} held.
      </p>
      {shown.length > 0 && (
        <ul>
          {shown.map((i, n) => (
            <li key={n}>
              line {i.row}: {i.reason}
            </li>
          ))}
        </ul>
      )}
      {rest > 0 && <p className="note">and {rest} more</p>}
      {body.dates_read && (
        <p className="note">
          Dates read, {body.dates_read.column}: {body.dates_read.first ?? "none"} to {body.dates_read.last ?? "none"} (
          {body.dates_read.rows} rows)
        </p>
      )}
      {body.numbers_read && body.numbers_read.length > 0 && (
        <p className="note">
          Numbers read:{" "}
          {body.numbers_read
            .map((n) => `${n.column} ${n.min} to ${n.max} ${n.unit ?? "unit not stated"} (${n.rows} values)`)
            .join("; ")}
        </p>
      )}
      {body.rejections && body.rejections.rows > 0 && (
        <p className="note">
          {body.rejections.text}{" "}
          {body.rejections.groups
            .map((g) => [g.registration ?? g.plate, g.first_day && `${g.first_day} to ${g.last_day}`].filter(Boolean).join(", "))
            .filter((t) => t !== "")
            .join("; ")}
        </p>
      )}
      {body.conflict_message && <p className="note">{body.conflict_message}</p>}
      {body.fills_read?.message && <p className="note">{body.fills_read.message}</p>}
      {(body.car_refusals ?? []).map((c) => (
        <p key={c.vehicle_id} className="error">
          {c.text}
        </p>
      ))}
      {body.message && <p className="note">{body.message}</p>}
      {body.rebuild_message && <p className="error">{body.rebuild_message}</p>}
    </div>
  );
}

export default function Upload({ token, reload }: { token: string; reload: () => void }) {
  const [kind, setKind] = useState<UploadKind>("odometer");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<UploadResponse | null>(null);
  const input = useRef<HTMLInputElement>(null);

  async function send() {
    if (file === null) {
      return;
    }
    setBusy(true);
    setProblem(null);
    setResult(null);
    const outcome = await uploadFile(token, kind, file);
    setBusy(false);
    if (outcome.ok) {
      setResult(outcome.body);
      setFile(null);
      if (input.current) {
        input.current.value = "";
      }
    } else {
      setProblem(outcome.message);
    }
    reload();
  }

  return (
    <section className="upload">
      <h3>Upload a file</h3>
      <label>
        Kind{" "}
        <select value={kind} onChange={(e) => setKind(e.target.value as UploadKind)}>
          {KINDS.map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
      </label>{" "}
      <input ref={input} type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />{" "}
      <button type="button" disabled={file === null || busy} onClick={send}>
        Upload
      </button>
      {problem && <p className="error">{problem}</p>}
      {result && <Result body={result} />}
    </section>
  );
}
