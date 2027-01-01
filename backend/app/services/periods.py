from datetime import date, timedelta

WINDOWS = {"week": 7, "month": 30}
LAST_MONTH = "last_month"
RANGE = "range"


def _rule(name, end, data_through, given_end):
    if name == LAST_MONTH:
        return None
    if name == RANGE:
        return "the range you chose"
    days = WINDOWS[name]
    if given_end:
        return f"the {days} days ending {end.isoformat()}, the end you chose"
    return f"the {days} days ending the latest data day, {data_through.isoformat()}"


def resolve(name, reference: date, data_through, start=None, end=None):
    if name == LAST_MONTH:
        last = reference.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
        rule = f"the calendar month before {reference.isoformat()}"
    elif name == RANGE:
        first, last = start, end
        rule = _rule(name, end, data_through, False)
    else:
        given = end is not None
        last = end if given else data_through
        if last is None:
            return {
                "name": name,
                "start": None,
                "end": None,
                "reference": reference,
                "data_through": data_through,
                "rule": None,
                "days_after_data": 0,
            }
        first = last - timedelta(days=WINDOWS[name] - 1)
        rule = _rule(name, last, data_through, given)
    after = 0
    if data_through is not None and last > data_through:
        after = (last - max(first - timedelta(days=1), data_through)).days
    return {
        "name": name,
        "start": first,
        "end": last,
        "reference": reference,
        "data_through": data_through,
        "rule": rule,
        "days_after_data": after,
    }


def caveat(resolved):
    if resolved["days_after_data"] > 0:
        return (
            f"The period runs to {resolved['end'].isoformat()} but the data runs through "
            f"{resolved['data_through'].isoformat()}; {resolved['days_after_data']} days have no data."
        )
    return None
