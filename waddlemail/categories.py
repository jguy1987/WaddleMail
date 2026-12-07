"""Colour categories for mail, meetings and tasks (no Qt imports; unit-testable).

Categories are Outlook's own (Graph's masterCategories): a name and one of 25 preset colours,
kept per mailbox and shared by its mail, calendar and tasks, so they look the same in every
Outlook. An item lists the names it is in. Outlook doesn't let a category be renamed, so a
rename here makes the new category, moves the items WaddleMail has downloaded into it and
removes the old one.
"""
from __future__ import annotations

import json

from .calendars import PRESET_COLORS

# Outlook's preset names, in its order (preset0 ... preset24)
PRESET_NAMES = ["Red", "Orange", "Brown", "Yellow", "Green", "Teal", "Olive", "Blue", "Purple",
                "Cranberry", "Steel", "Dark steel", "Gray", "Dark gray", "Black", "Dark red",
                "Dark orange", "Dark brown", "Dark yellow", "Dark green", "Dark teal",
                "Dark olive", "Dark blue", "Dark purple", "Dark cranberry"]
PRESETS = [(f"preset{i}", name, PRESET_COLORS[f"preset{i}"])
           for i, name in enumerate(PRESET_NAMES)]
_BY_COLOR = {color: preset for preset, _name, color in reversed(PRESETS)}
DEFAULT_COLOR = "#8e9aaf"


def preset_of(color: str) -> str:
    """The preset id for a colour as stored (hex); the first preset when it isn't one."""
    return _BY_COLOR.get((color or "").lower(), "preset0")


def readable_on(color: str) -> str:
    """Black or white text, whichever reads on `color` (#rrggbb)."""
    try:
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, IndexError):
        return "#ffffff"
    return "#000000" if 0.299 * r + 0.587 * g + 0.114 * b > 150 else "#ffffff"


def names(value: str | None) -> list[str]:
    """The categories column (JSON list) as names; [] for none or rubbish."""
    try:
        found = json.loads(value) if value else []
    except (ValueError, TypeError):
        return []
    return [n for n in found if isinstance(n, str)] if isinstance(found, list) else []


def should_add(have: list[list[str]], name: str) -> bool:
    """Choosing `name` for several items: add it unless every one already has it."""
    return not (have and all(name in h for h in have))


def problem_with_name(name: str, existing) -> str | None:
    """Why `name` can't be a new category, or None."""
    name = name.strip()
    if not name:
        return "A category needs a name."
    if len(name) > 255 or "," in name or ";" in name:
        return "Use a shorter name, without commas or semicolons."
    if name.casefold() in {e.casefold() for e in existing}:
        return f"There is already a category called {name}."
    return None
