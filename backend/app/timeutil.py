from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(IST).replace(tzinfo=None)


def ist_day(dt: datetime) -> date:
    return to_ist(dt).date()


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day)


def now_ist() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)
