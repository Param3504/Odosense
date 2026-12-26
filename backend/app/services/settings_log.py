from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import LOOSENING, SETTING_KEYS, Settings, _plain, loosens, stored_overrides
from app.freshness import COUNTED_ROWS, counted_clause
from app.models import DecisionLog, OwnerSetting, Vehicle
from app.timeutil import ist_day

CAVEAT_LIMIT = 5


def stale_car_count(session: Session, owner_id: int, as_of, stale_days) -> int:
    latest = {}
    for model, column in COUNTED_ROWS:
        rows = session.execute(
            select(model.vehicle_id, func.max(column))
            .join(Vehicle, Vehicle.id == model.vehicle_id)
            .where(model.owner_id == owner_id, Vehicle.retired_on.is_(None), counted_clause(column, as_of))
            .group_by(model.vehicle_id)
        )
        for vehicle_id, moment in rows:
            day = ist_day(moment)
            if vehicle_id not in latest or day > latest[vehicle_id]:
                latest[vehicle_id] = day
    return sum(1 for day in latest.values() if max(0, (as_of - day).days) > stale_days)


def _shown(value):
    return f"{_plain(value)}"


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def effect_text(key, before, after, default, figures, others):
    if after == default:
        head = f"{key} reset to the default {_shown(after)} (was {_shown(before)})"
    else:
        word = "raised" if after > before else "lowered"
        head = f"{key} {word} from {_shown(before)} to {_shown(after)}"
    parts = []
    if figures["flags_withdrawn"]:
        parts.append(f"{_plural(figures['flags_withdrawn'], 'flag')} withdrawn")
    if figures["flags_added"]:
        parts.append(f"{figures['flags_added']} added")
    if figures["days_changed"]:
        parts.append(f"{_plural(figures['days_changed'], 'car day')} changed")
    text = f"{head}: " + (", ".join(parts) if parts else "no flag, day or stale car changed")
    gap = figures["stale_cars_before"] - figures["stale_cars_after"]
    if gap > 0:
        text += f"; {_plural(gap, 'car')} no longer stale"
    elif gap < 0:
        text += f"; {_plural(-gap, 'car')} now stale"
    if others:
        text += (
            f" (with the other {_plural(others, 'change')} in the same request; "
            "the figures cover all of them)"
        )
    return text + "."


def build_effect(key, before, after, default, summary, stale_before, stale_after, others):
    figures = {
        "flags_added": summary["flags_added"],
        "flags_withdrawn": summary["flags_withdrawn"],
        "days_changed": summary["days_changed"],
        "stale_cars_before": stale_before,
        "stale_cars_after": stale_after,
    }
    return {
        "key": key,
        "before": _plain(before),
        "after": _plain(after),
        "default": _plain(default),
        "loosens": loosens(key, before, after),
        **figures,
        "withdrawn": [
            {"vehicle_id": w.get("vehicle_id"), "registration": w.get("registration"), "kind": w.get("kind")}
            for w in summary["withdrawn"][:20]
        ],
        "text": effect_text(key, before, after, default, figures, others),
    }


def choice_for(before, after, default):
    if after == default:
        return "reset"
    return "raised" if after > before else "lowered"


def last_changes(session: Session, owner_id: int) -> dict:
    found = {}
    for entry in session.scalars(
        select(DecisionLog)
        .where(DecisionLog.owner_id == owner_id, DecisionLog.kind == "setting_changed")
        .order_by(DecisionLog.id)
    ):
        found[(entry.effect or {}).get("key")] = {
            "changed_on": entry.decided_at.date().isoformat(),
            "note": entry.note,
        }
    return found


def updated_dates(session: Session, owner_id: int) -> dict:
    return {
        row.key: row.updated_at.date().isoformat()
        for row in session.scalars(select(OwnerSetting).where(OwnerSetting.owner_id == owner_id))
    }


def differing(session: Session, owner_id: int) -> list:
    defaults = Settings()
    overrides = stored_overrides(session, owner_id)
    dates = updated_dates(session, owner_id)
    last = last_changes(session, owner_id)
    items = []
    for key in SETTING_KEYS:
        if key not in overrides:
            continue
        default = getattr(defaults, key)
        if overrides[key] == default:
            continue
        items.append(
            {
                "key": key,
                "value": _plain(overrides[key]),
                "default": _plain(default),
                "changed_on": dates.get(key),
                "note": (last.get(key) or {}).get("note"),
                "loosens": loosens(key, default, overrides[key]),
            }
        )
    return items


def checks_block(session: Session, owner_id: int) -> dict:
    items = differing(session, owner_id)
    text = ""
    if items:
        keys = ", ".join(i["key"] for i in items)
        text = f"{len(items)} settings differ from the defaults: {keys}."
    return {"items": items, "text": text}


def caveat_lines(session: Session, owner_id: int) -> list:
    loosening = [i for i in differing(session, owner_id) if i["loosens"]]
    lines = [
        f"{i['key']} is {i['value']} (default {i['default']}) since {i['changed_on']}"
        for i in loosening[:CAVEAT_LIMIT]
    ]
    if len(loosening) > CAVEAT_LIMIT:
        lines.append(f"and {len(loosening) - CAVEAT_LIMIT} more")
    return lines
