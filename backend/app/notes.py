from typing import Annotated

from pydantic import AfterValidator

NOTE_MAX = 500


def require_note(value):
    stripped = value.strip()
    if not stripped:
        raise ValueError("a note is required: say why")
    if len(stripped) > NOTE_MAX:
        raise ValueError(f"the note must be at most {NOTE_MAX} characters")
    return stripped


RequiredNote = Annotated[str, AfterValidator(require_note)]

NON_NOTE_KEYS = ("energy_time_meanings",)

NOTE_REGISTER = (
    {
        "kind": "odometer_reading_held",
        "edge_case": "EC-054",
        "checks_key": "odometer_readings_held",
        "section": "Odometer readings held",
        "action": "keep, enter the right figure",
    },
    {
        "kind": "odometer_trip_meter",
        "edge_case": "EC-078",
        "checks_key": "odometer_trip_meter",
        "section": "Odometer looks like a trip meter",
        "action": None,
    },
    {
        "kind": "odometer_step",
        "edge_case": "EC-079",
        "checks_key": "odometer_steps",
        "section": "Odometer steps",
        "action": "record as reset, remove",
    },
    {
        "kind": "implausible_trip",
        "edge_case": "EC-058",
        "checks_key": "implausible_trips",
        "section": "Implausible trips",
        "action": "keep the trip, leave it out",
    },
    {
        "kind": "fill_held",
        "edge_case": "EC-021",
        "checks_key": "fills_held",
        "section": "Fills held",
        "action": "keep as entered, enter the right quantity",
    },
    {
        "kind": "fill_reported_cancelled",
        "edge_case": "EC-080",
        "checks_key": "energy_reported_cancelled",
        "section": "Reported cancelled after it was counted",
        "action": "leave it out, keep it counted",
    },
    {
        "kind": "fill_inside_trip",
        "edge_case": "EC-048",
        "checks_key": "fill_inside_trip",
        "section": "Fill time inside a trip",
        "action": "keep this time, enter the right time",
    },
    {
        "kind": "fill_odometer",
        "edge_case": "EC-040",
        "checks_key": "event_odometer",
        "section": "Checks, Odometer on a fill",
        "action": "keep, enter the right figure",
    },
    {
        "kind": "registration_match_held",
        "edge_case": "EC-047",
        "checks_key": "registration_matches_held",
        "section": "Registration matches held",
        "action": "different car, same car, all different cars",
    },
    {
        "kind": "fuel_type_unchecked",
        "edge_case": "EC-052",
        "checks_key": "fuel_type_unchecked",
        "section": "Checks, Fuel type not checked",
        "action": None,
    },
    {
        "kind": "standby_note",
        "edge_case": "EC-059",
        "checks_key": "standby_notes",
        "section": "Checks, Small energy while parked",
        "action": None,
    },
    {
        "kind": "ratio_review_due",
        "edge_case": "EC-037",
        "checks_key": "ratio_reviews_due",
        "section": "Checks, Steady ratio reviews",
        "action": None,
    },
    {
        "kind": "baseline_note",
        "edge_case": "EC-039",
        "checks_key": "baseline_notes",
        "section": "Checks, Own baseline against the model figure",
        "action": None,
    },
    {
        "kind": "held_odometer_high",
        "edge_case": "EC-038",
        "checks_key": "held_odometer_high",
        "section": "Held: GPS missing or very low",
        "action": None,
    },
    {
        "kind": "ev_levels_missing",
        "edge_case": "EC-044",
        "checks_key": "ev_levels_missing",
        "section": "Checks, EV charge levels",
        "action": None,
    },
    {
        "kind": "capacity",
        "edge_case": "EC-021",
        "checks_key": "capacity",
        "section": "Checks, Tank or battery capacity not recorded",
        "action": None,
    },
    {
        "kind": "shared_meters",
        "edge_case": "EC-032",
        "checks_key": "shared_meters",
        "section": "Checks, Shared meters",
        "action": None,
    },
    {
        "kind": "peer_empty_running",
        "edge_case": "EC-085",
        "checks_key": "peer_empty_running",
        "section": "Checks, A paid-only car beside the others",
        "action": None,
    },
    {
        "kind": "recent_uploads",
        "edge_case": "EC-073",
        "checks_key": "recent_uploads",
        "section": "Checks, Recent uploads: dates read",
        "action": None,
    },
    {
        "kind": "energy_status",
        "edge_case": "EC-076",
        "checks_key": "energy_status",
        "section": "Checks, Not counted",
        "action": None,
    },
    {
        "kind": "energy_low",
        "edge_case": "EC-031",
        "checks_key": "energy_low",
        "section": "Checks, Less energy than expected",
        "action": None,
    },
    {
        "kind": "stale_feed",
        "edge_case": "EC-049",
        "checks_key": None,
        "section": "first elements of the page",
        "action": None,
    },
    {
        "kind": "held_car",
        "edge_case": "EC-015",
        "checks_key": None,
        "section": "Held: GPS missing or very low; Fleet notices",
        "action": None,
    },
    {
        "kind": "odometer_resolution",
        "edge_case": "EC-062",
        "checks_key": "odometer_resolution",
        "section": "Checks, Odometer resolution",
        "action": None,
    },
    {
        "kind": "not_fully_checked",
        "edge_case": "EC-069",
        "checks_key": None,
        "section": "Not fully checked, above the headline counts",
        "action": None,
    },
    {
        "kind": "decisions_this_week",
        "edge_case": "EC-074",
        "checks_key": None,
        "section": "Decisions in the last 7 days, under the headline counts",
        "action": None,
    },
    {
        "kind": "decisions_per_car",
        "edge_case": "EC-074",
        "checks_key": None,
        "section": "Every car, Decisions",
        "action": None,
    },
    {
        "kind": "checked_building",
        "edge_case": "EC-075",
        "checks_key": None,
        "section": "Checked, still building, under the headline counts",
        "action": None,
    },
    {
        "kind": "since_check",
        "edge_case": "EC-075",
        "checks_key": None,
        "section": "Cars flagged, Held, Watch list (since the check)",
        "action": None,
    },
    {
        "kind": "checked_times",
        "edge_case": "EC-075",
        "checks_key": None,
        "section": "Cars flagged, Every car (checked many times)",
        "action": None,
    },
    {
        "kind": "flag_checked",
        "edge_case": "EC-028",
        "checks_key": None,
        "section": "Cars flagged, Held, Watch list (checked on)",
        "action": "mark as checked",
    },
    {
        "kind": "fills_no_full",
        "edge_case": "EC-090",
        "checks_key": "fills_no_full",
        "section": "Checks, Fills with none marked full",
        "action": None,
    },
    {
        "kind": "settings_differ",
        "edge_case": "EC-087",
        "checks_key": "settings_changed",
        "section": "Checks, Settings that differ from the defaults",
        "action": None,
    },
    {
        "kind": "setting_changed",
        "edge_case": "EC-087",
        "checks_key": None,
        "section": "Decisions, Fleet and sources",
        "action": None,
    },
    {
        "kind": "source_recorded",
        "edge_case": "EC-083",
        "checks_key": None,
        "section": "Decisions, Fleet and sources",
        "action": None,
    },
    {
        "kind": "upload_refused",
        "edge_case": "EC-091",
        "checks_key": None,
        "section": "Above the headline counts with the lag notice; Checks, Recent uploads",
        "action": None,
    },
    {
        "kind": "source_unit",
        "edge_case": "EC-088",
        "checks_key": "source_unit",
        "section": "Above the flagged list; Checks, A whole source in another distance unit",
        "action": None,
    },
    {
        "kind": "full_assumed",
        "edge_case": "EC-092",
        "checks_key": "full_assumed",
        "section": "Checks, Windows resting on a full fill the file did not state",
        "action": "state the flag",
    },
    {
        "kind": "car_type_refused",
        "edge_case": "EC-093",
        "checks_key": "car_type_refused",
        "section": "Checks, Fills refused because of the car's fuel type; Car facts, Correct the fuel type",
        "action": "correct the car type",
    },
    {
        "kind": "row_conflict",
        "edge_case": "EC-097",
        "checks_key": "row_conflicts",
        "section": "Checks, Rows that differ from stored figures",
        "action": "keep the stored figure, use the uploaded figure",
    },
    {
        "kind": "upload_rejections",
        "edge_case": "EC-099",
        "checks_key": "rejection_dismissals",
        "section": "Recent uploads and the headline",
        "action": "fix the rows and upload the file again, or dismiss with a note",
    },
    {
        "kind": "unknown_plate",
        "edge_case": "EC-102",
        "checks_key": "unknown_plates",
        "section": "Checks, Fills on registrations not in your fleet",
        "action": "add this car, not ours",
    },
    {
        "kind": "after_retirement",
        "edge_case": "EC-100",
        "checks_key": "after_retirement",
        "section": "Checks, Dated after retirement",
        "action": "this car is not retired, ignore",
    },
    {
        "kind": "odometer_silent",
        "edge_case": "EC-095",
        "checks_key": "odometer_silent",
        "section": "Checks, Odometer readings missing; above the headline counts",
        "action": None,
    },
    {
        "kind": "device_overlap",
        "edge_case": "EC-098",
        "checks_key": "device_overlap",
        "section": "Checks, Two devices on one source",
        "action": "name the device to use",
    },
)
