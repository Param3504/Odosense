import type {
  DecisionsResult,
  FleetDecisionGroup,
  FleetReport,
  FleetSummary,
  ReportResult,
  SummaryResult,
  UploadKind,
  UploadResponse,
} from "./types";

export type RefusalItem = {
  kind: string;
  id: number;
  car: string;
  date: string | null;
  figure_shown: string | null;
  why: string;
};

export type Refusal = { sentence: string; items: RefusalItem[]; reload: boolean; others?: number };

const REFUSED = "That was refused and nothing was changed. Reload the page and try again.";

function itemLine(item: RefusalItem): string {
  const who = [item.car, item.date, item.figure_shown].filter((part) => part).join(" ");
  return who ? `${who}: ${item.why}` : item.why;
}

export async function words(response: Response): Promise<{ message: string; refusal: Refusal | null }> {
  let body: { detail?: unknown; errors?: unknown };
  try {
    body = await response.json();
  } catch {
    return { message: REFUSED, refusal: null };
  }
  const detail = body.detail;
  if (typeof detail === "string") {
    return { message: detail, refusal: null };
  }
  if (detail && typeof detail === "object" && typeof (detail as Refusal).sentence === "string") {
    const refusal = detail as Refusal;
    return { message: [refusal.sentence, ...refusal.items.map(itemLine)].join("\n"), refusal };
  }
  if (Array.isArray(body.errors)) {
    const lines = (body.errors as { key?: string; message?: string }[])
      .filter((e) => typeof e.message === "string")
      .map((e) => (e.key ? `${e.key}: ${e.message}` : (e.message as string)));
    if (lines.length > 0) {
      return { message: lines.join("\n"), refusal: null };
    }
  }
  if (detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string") {
    const found = detail as Record<string, unknown>;
    const parts = [found.message as string];
    for (const key of ["column", "line", "value", "accepted"]) {
      if (found[key] !== undefined && found[key] !== null) {
        parts.push(`${key}: ${found[key]}`);
      }
    }
    return { message: parts.join("\n"), refusal: null };
  }
  return { message: REFUSED, refusal: null };
}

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
    return { kind: "error", message: (await words(response)).message };
  }
  return { kind: "ok", report: (await response.json()) as FleetReport };
}

export type ReviewOutcome = { ok: true } | { ok: false; message: string; refusal: Refusal | null };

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
    return { ok: false, message: (e as Error).message, refusal: null };
  }
  if (response.ok) {
    return { ok: true };
  }
  return { ok: false, ...(await words(response)) };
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
    return { ok: false, message: (e as Error).message, refusal: null };
  }
  if (response.ok) {
    return { ok: true };
  }
  return { ok: false, ...(await words(response)) };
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
    return { kind: "error", message: (await words(response)).message };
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
    return { kind: "error", message: (await words(response)).message };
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
    return { ok: false, message: (await words(response)).message };
  }
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const match = /filename="([^"]+)"/.exec(disposition);
  return { ok: true, blob: await response.blob(), filename: match ? match[1] : "odosense-summary.csv" };
}

export type UploadOutcome = { ok: true; body: UploadResponse } | { ok: false; message: string };

export async function uploadFile(token: string, kind: UploadKind, file: File): Promise<UploadOutcome> {
  const form = new FormData();
  form.append("file", file);
  let response: Response;
  try {
    response = await fetch(`/api/uploads/${kind}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: form,
    });
  } catch (e) {
    return { ok: false, message: (e as Error).message };
  }
  if (response.ok) {
    return { ok: true, body: (await response.json()) as UploadResponse };
  }
  const { message } = await words(response);
  return { ok: false, message };
}
