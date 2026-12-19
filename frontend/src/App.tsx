import { FormEvent, useState } from "react";
import { fetchReport } from "./api";
import Report from "./Report";
import type { ReportResult } from "./types";

type View = { kind: "idle" } | { kind: "loading" } | ReportResult;

export default function App() {
  const [token, setToken] = useState("");
  const [view, setView] = useState<View>({ kind: "idle" });

  function load(event: FormEvent) {
    event.preventDefault();
    setView({ kind: "loading" });
    fetchReport(token).then(setView);
  }

  function reload() {
    fetchReport(token).then(setView);
  }

  return (
    <main className="shell">
      <header className="top">
        <h1>OdoSense</h1>
        <p className="tag">Fleet mileage intelligence</p>
        <form className="token" onSubmit={load}>
          <label htmlFor="token">Access token</label>
          <input
            id="token"
            type="password"
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <button type="submit" disabled={token === ""}>
            Show report
          </button>
        </form>
      </header>
      {view.kind === "loading" && <p className="note">Loading the report.</p>}
      {view.kind === "unauthorised" && <p className="error">token not accepted</p>}
      {view.kind === "error" && <p className="error">Could not load the report: {view.message}</p>}
      {view.kind === "ok" && <Report report={view.report} token={token} reload={reload} />}
    </main>
  );
}
