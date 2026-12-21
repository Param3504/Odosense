from datetime import timedelta

POSSIBLE_DUPLICATE = "possible_duplicate"
LEFT_OUT = "left_out"
DUPLICATE_REASONS = (POSSIBLE_DUPLICATE, LEFT_OUT)


def check_duplicate_fills(events, settings, reviews=()):
    reviewed = {r.energy_event_id: r for r in reviews}
    window = timedelta(hours=settings.dup_fill_hours)

    def quantity(event):
        review = reviewed.get(event.id)
        if review is not None and review.status == "corrected":
            return review.corrected_quantity
        return event.quantity

    found = {}
    earlier = []
    for event in sorted(events, key=lambda e: (e.occurred_at, e.id)):
        if event.id not in reviewed:
            for other in reversed(earlier):
                if event.occurred_at - other.occurred_at > window:
                    break
                larger = max(quantity(event), quantity(other))
                if (
                    other.energy_type == event.energy_type
                    and other.unit == event.unit
                    and getattr(other, "source", None) != getattr(event, "source", None)
                    and abs(quantity(event) - quantity(other)) <= settings.dup_fill_share * larger + 1e-9
                ):
                    found[event.id] = other.id
                    break
        earlier.append(event)
    return found
