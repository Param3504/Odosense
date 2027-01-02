MAX_PARTNERS = 3


def _days(window):
    close = window["close_day"]
    if close is None:
        return None
    return window["open_day"], close


def _overlap(a, b):
    first = _days(a)
    second = _days(b)
    if first is None or second is None:
        return False
    return max(first[0], second[0]) <= min(first[1], second[1])


def _within(low, gap):
    shortfall = -low["gap_qty"]
    surplus = gap["gap_qty"]
    room = (low["expected_uncertainty_qty"] or 0) + (gap["expected_uncertainty_qty"] or 0)
    return abs(shortfall - surplus) <= room


def pair_windows(windows) -> list:
    lows = [w for w in windows if w["state"] == "low" and w["gap_qty"] is not None]
    gaps = [w for w in windows if w["state"] == "gap" and w["gap_qty"] is not None and w["gap_qty"] > 0]
    found = []
    for low in lows:
        partners = [
            g
            for g in gaps
            if g["vehicle_id"] != low["vehicle_id"]
            and g["unit"] == low["unit"]
            and _overlap(low, g)
            and _within(low, g)
        ]
        if partners:
            found.append({"low": low, "partners": partners})
    return found
