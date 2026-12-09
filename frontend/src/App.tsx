import { useEffect, useState } from "react";

type Health = { status: string; service: string; version: string };
type State = { kind: "loading" } | { kind: "ok"; data: Health } | { kind: "error"; message: string };

export default function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    fetch("/health")
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json() as Promise<Health>;
      })
      .then((data) => setState({ kind: "ok", data }))
      .catch((e: Error) => setState({ kind: "error", message: e.message }));
  }, []);

  return (
    <main className="shell">
      <h1>OdoSense</h1>
      <p className="tag">Fleet mileage intelligence</p>
      <div className={`status ${state.kind}`}>
        {state.kind === "loading" && "Checking the backend…"}
        {state.kind === "ok" && `Backend ${state.data.status}, v${state.data.version}`}
        {state.kind === "error" && `Backend unreachable: ${state.message}`}
      </div>
    </main>
  );
}
