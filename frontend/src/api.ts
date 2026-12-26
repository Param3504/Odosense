import type { DecisionsResult, FleetDecisionGroup, FleetReport, FleetSummary, ReportResult, SummaryResult } from "./types";

export async function fetchReport(token: string): Promise<ReportResult> {
  let response: Response;
  try {
    response = await fetch("/api/fleet/report", {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch (e) {
    return { kind: "error", message: (e as Error).message };
  }
  if (response.status === 401) {
    return { kind: "unauthorised" };
  }
  if (!response.ok) {
    return { kind: "error", message: `HTTP ${response.status}` };
  }
  return { kind: "ok", report: (await response.json()) as FleetReport };
}

export type ReviewOutcome = { ok: true } | { ok: false; message: string };

export async function reviewReading(
  token: string,
  readingId: number,
  body: { status: "confirmed" | "corrected"; corrected_km?: number; note?: string },
): Promise<ReviewOutcome> {
  let response: Response;
  try {
    response = await fetch(`/api/odometer-readings/${readingId}/review`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    return { ok: false, message: (e as Error).message };
  }
  if (response.ok) {
    return { ok: true };
  }
  let detail = "";
  try {
    const data = await response.json();
    detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
  } catch {
    detail = "";
  }
  return { ok: false, message: `${response.status} ${detail}`.trim() };
}

export async function postAction(
  token: string,
  path: string,
  body: unknown,
  method: "POST" | "DELETE" | "PATCH" = "POST",
): Promise<ReviewOutcome> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    return { ok: false, message: (e as Error).message };
  }
  if (response.ok) {
    return { ok: true };
  }
  let detail = "";
  try {
    const data = await response.json();
    detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
  } catch {
    detail = "";
  }
  return { ok: false, message: `${response.status} ${detail}`.trim() };
}

export async function fetchSummary(token: string, query: string): Promise<SummaryResult> {
  let response: Response;
  try {
    response = await fetch(`/api/fleet/summary${query}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch (e) {
    return { kind: "error", message: (e as Error).message };
  }
  if (!response.ok) {
    let detail = "";
    try {
      const data = await response.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      detail = "";
    }
    return { kind: "error", message: `${response.status} ${detail}`.trim() };
  }
  return { kind: "ok", summary: (await response.json()) as FleetSummary };
}

export async function fetchDecisions(token: string, query: string): Promise<DecisionsResult> {
  let response: Response;
  try {
    response = await fetch(`/api/fleet/decisions${query}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch (e) {
    return { kind: "error", message: (e as Error).message };
  }
  if (!response.ok) {
    return { kind: "error", message: `HTTP ${response.status}` };
  }
  const data = (await response.json()) as {
    note: string;
    cars: ({ vehicle_id: number | null } & FleetDecisionGroup)[];
  };
  const fleet = data.cars.find((c) => c.vehicle_id === null) ?? null;
  return {
    kind: "ok",
    note: data.note,
    decisions: data.cars.filter((c) => c.vehicle_id !== null).flatMap((c) => c.decisions),
    fleet,
  };
}

export type DownloadOutcome = { ok: true; blob: Blob; filename: string } | { ok: false; message: string };

export async function downloadSummary(token: string, query: string): Promise<DownloadOutcome> {
  let response: Response;
  try {
    response = await fetch(`/api/fleet/summary.csv${query}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch (e) {
    return { ok: false, message: (e as Error).message };
  }
  if (!response.ok) {
    return { ok: false, message: `HTTP ${response.status}` };
  }
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  return { ok: true, blob: await response.blob(), filename: match ? match[1] : "odosense-summary.csv" };
}
