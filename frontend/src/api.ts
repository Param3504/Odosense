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
