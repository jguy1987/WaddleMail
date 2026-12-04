"""Meeting rooms (no Qt imports; unit-testable).

Rooms come from the organization's directory (Graph places: rooms and room lists). A room is a
mailbox with a calendar: booking it means inviting it to the meeting as a resource, and it
answers by accepting or declining like a person. Whether it is free is its free/busy
(getSchedule), the same as for people.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from .calendars import busy_periods

# Graph's room features worth showing (device names are set when the room has one)
BLOCKING = {"busy", "oof", "tentative", "workingElsewhere"}
FREE, BUSY, UNKNOWN = "free", "busy", "unknown"


@dataclass
class Room:
    name: str
    address: str
    capacity: int = 0
    building: str = ""
    floor: str = ""
    features: list[str] = field(default_factory=list)

    @property
    def where(self) -> str:
        return ", ".join(x for x in (self.building, f"floor {self.floor}" if self.floor else "")
                         if x)

    def search_text(self) -> str:
        return " ".join((self.name, self.address, self.building, self.floor,
                         *self.features)).lower()


def parse_room(item: dict) -> Room | None:
    """From a Graph room; None without a mailbox address (it can't be invited)."""
    address = (item.get("emailAddress") or "").strip()
    if not address:
        return None
    features = []
    if item.get("videoDeviceName"):
        features.append("Video")
    if item.get("displayDeviceName"):
        features.append("Display")
    if item.get("audioDeviceName"):
        features.append("Audio")
    if item.get("isWheelChairAccessible"):
        features.append("Wheelchair accessible")
    features += [str(t) for t in item.get("tags") or []]
    floor = item.get("floorLabel") or item.get("floorNumber")
    return Room(name=item.get("displayName") or address, address=address,
                capacity=int(item.get("capacity") or 0), building=item.get("building") or "",
                floor="" if floor is None else str(floor), features=features)


def parse_rooms(items: list[dict]) -> list[Room]:
    """The rooms with an address, once each: by building (rooms with none last), then A-Z."""
    seen: dict[str, Room] = {}
    for item in items:
        room = parse_room(item)
        if room and room.address.lower() not in seen:
            seen[room.address.lower()] = room
    return sorted(seen.values(), key=lambda r: (not r.building, r.building.lower(), r.name.lower()))


def filter_rooms(rooms: list[Room], text: str = "", min_capacity: int = 0) -> list[Room]:
    """Rooms matching every word of `text` (name, building, address, features) with room for at
    least `min_capacity` people (rooms that don't say how many are kept: unknown isn't small)."""
    words = text.lower().split()
    return [r for r in rooms
            if all(w in r.search_text() for w in words)
            and (not min_capacity or not r.capacity or r.capacity >= min_capacity)]


def availability(entry: dict | None, start: dt.datetime, end: dt.datetime) -> str:
    """FREE / BUSY / UNKNOWN for one getSchedule entry and the meeting's time."""
    if not entry or entry.get("error"):
        return UNKNOWN
    if any(s < end and e > start and st in BLOCKING for s, e, st in busy_periods(entry)):
        return BUSY
    return FREE


def batches(addresses: list[str], size: int = 20) -> list[list[str]]:
    """getSchedule takes at most 20 mailboxes at a time."""
    return [addresses[i:i + size] for i in range(0, len(addresses), size)]
