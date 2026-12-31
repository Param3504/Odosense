import { createContext, useContext } from "react";
import type { Keeps } from "./types";

export const NotFullyChecked = createContext<ReadonlySet<number>>(new Set());

export function Unchecked({ id }: { id: number }) {
  return useContext(NotFullyChecked).has(id) ? <span className="badge"> not fully checked</span> : null;
}

function kept(keeps: Keeps): string {
  if (keeps === null) {
    return "";
  }
  if ("odometer_km" in keeps) {
    const odometer = keeps.odometer_km === null ? "odometer km not known" : `${keeps.odometer_km_shown} km on the odometer`;
    return `; keeps ${keeps.days} days unjudged, ${odometer}`;
  }
  if ("judged_as_one" in keeps) {
    return `; keeps ${keeps.days} days judged as one figure, not per day`;
  }
  if ("rows" in keeps) {
    return `; keeps ${keeps.rows} rows out`;
  }
  return `; keeps ${keeps.quantity_shown} ${keeps.unit} out of the energy check`;
}

export function Waiting({ days, keeps }: { days: number | null; keeps: Keeps }) {
  if (days === null) {
    return null;
  }
  return (
    <p className="note">
      waiting {days} days{kept(keeps)}
    </p>
  );
}
