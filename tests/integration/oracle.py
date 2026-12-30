"""Slow reference calculation using only the Python standard library."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID


@dataclass(frozen=True)
class View:
    id: UUID
    user: str
    arm: str
    expected: str | None
    at: datetime


@dataclass(frozen=True)
class Purchase:
    id: UUID
    user: str
    amount: int
    at: datetime


def oracle(
    arms: list[str],
    views: list[View],
    sales: list[Purchase],
    start: datetime,
    stop: datetime | None,
    seconds: int,
    now: datetime,
) -> dict[str, object]:
    period = timedelta(seconds=seconds)
    seen: dict[str, list[View]] = {}
    mismatches = 0
    ids: set[UUID] = set()
    for view in views:
        if view.id in ids:
            continue
        ids.add(view.id)
        if view.at < start - timedelta(minutes=5) or (stop and view.at > stop):
            continue
        seen.setdefault(view.user, []).append(view)
        mismatches += view.arm != view.expected
    unique: dict[UUID, Purchase] = {}
    for purchase in sales:
        unique.setdefault(purchase.id, purchase)
    totals = {arm: [0, 0, 0, 0] for arm in arms}
    multi = unknown = pending = 0
    for user, history in seen.items():
        if len({v.arm for v in history}) > 1:
            multi += 1
            continue
        first = min(history, key=lambda v: (v.at, v.id))
        if first.arm not in totals:
            unknown += 1
            continue
        end = first.at + period
        pending += now <= end
        amounts = [
            sale.amount
            for sale in unique.values()
            if sale.user == user
            and first.at <= sale.at <= end
            and (stop is None or sale.at <= stop + period)
        ]
        revenue = sum(amounts)
        row = totals[first.arm]
        row[0] += 1
        row[1] += bool(amounts)
        row[2] += revenue
        row[3] += revenue**2
    return {
        "arms": totals,
        "exposed": len(seen),
        "multi": multi,
        "unknown": unknown,
        "mismatches": mismatches,
        "open": pending,
    }
