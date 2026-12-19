import type { FleetReport, ReportResult } from "./types";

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
