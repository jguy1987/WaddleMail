"""The search language of the quick filter (no Qt imports).

    from:alice  to:me  cc:"Bob Smith"  bcc:me  subject:invoice  body:"quarterly report"
    category:red  after:2026-01-01  before:2026-03-01  on:yesterday  newer:7d
    has:attachment  is:unread  is:read  is:flagged  importance:high  in:mailbox
    -from:newsletter            (a leading minus excludes)
    plain words                 (anywhere: sender, recipients, subject, preview, body)

Several terms must all match. Quote a value with spaces. `in:` says where to look:
`folder` (the one open; the default), `mailbox` or `all` (every mailbox).
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

# Fields whose value is matched against stored message headers (exact on a stored row).
HEADER_FIELDS = ("from", "to", "cc", "bcc", "subject", "category")
TEXT_FIELDS = (*HEADER_FIELDS, "body")
DATE_FIELDS = ("after", "before", "on", "newer", "older")
FIELDS = (*TEXT_FIELDS, *DATE_FIELDS, "has", "is", "importance", "in")
ALIASES = {"cat": "category", "categories": "category", "sender": "from", "since": "after",
           "until": "before", "folder": "in", "scope": "in", "attachment": "has"}
SCOPES = ("folder", "mailbox", "all")

_TOKEN = re.compile(r'(-?)(?:([A-Za-z]+):)?(?:"([^"]*)"?|(\S+))')


@dataclass(frozen=True)
class Term:
    field: str | None      # None: the word may be anywhere
    value: str
    negate: bool = False


@dataclass
class Query:
    terms: list[Term] = field(default_factory=list)
    after: dt.datetime | None = None     # received at or after (UTC)
    before: dt.datetime | None = None    # received before (UTC)
    unread: bool | None = None           # True unread, False read
    flagged: bool = False
    attachments: bool = False
    importance: str | None = None        # high / normal / low
    scope: str = "folder"
    errors: list[str] = field(default_factory=list)  # parts that weren't understood

    @property
    def empty(self) -> bool:
        return not (self.terms or self.after or self.before or self.unread is not None
                    or self.flagged or self.attachments or self.importance)

    def words(self) -> list[str]:
        """The un-fielded words, for the full-text part."""
        return [t.value for t in self.terms if t.field is None and not t.negate]


def _local_midnight(day: dt.date) -> dt.datetime:
    """The start of a local calendar day, as UTC."""
    return dt.datetime.combine(day, dt.time()).astimezone().astimezone(dt.timezone.utc)


def parse_day(text: str, today: dt.date | None = None) -> tuple[dt.date, dt.date] | None:
    """A day, month or year as [first day, day after the last): `2026-03-14`, `2026-03`,
    `2026`, `today`, `yesterday`, or `7d` / `2w` / `3m` / `1y` ago (that day)."""
    text = text.strip().lower()
    today = today or dt.date.today()
    one = dt.timedelta(days=1)
    if text == "today":
        return today, today + one
    if text == "yesterday":
        return today - one, today
    m = re.fullmatch(r"(\d+)([dwmy])", text)
    if m:
        n = int(m.group(1))
        days = n * {"d": 1, "w": 7, "m": 30, "y": 365}[m.group(2)]
        day = today - dt.timedelta(days=days)
        return day, day + one
    m = re.fullmatch(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", text)
    if not m:
        return None
    try:
        y, mo, d = int(m.group(1)), m.group(2), m.group(3)
        if d:
            day = dt.date(y, int(mo), int(d))
            return day, day + one
        if mo:
            first = dt.date(y, int(mo), 1)
            return first, (dt.date(y + (int(mo) == 12), int(mo) % 12 + 1, 1))
        return dt.date(y, 1, 1), dt.date(y + 1, 1, 1)
    except ValueError:
        return None


def parse(text: str, today: dt.date | None = None) -> Query:
    """Parse the text of the filter box. Anything not understood (an unknown `word:`) is kept
    as a plain word, so what you type is never silently dropped."""
    q = Query()
    for m in _TOKEN.finditer(text or ""):
        neg, name, quoted, bare = m.groups()
        value = quoted if quoted is not None else bare
        name = (name or "").lower()
        name = ALIASES.get(name, name)
        if name and name not in FIELDS:  # "http://x", "re:" ...: just a word
            value, name = (m.group(0)[len(neg):]).strip('"'), ""
        if not name:
            if not value:
                continue
            if neg and not (value[:1].isalpha() or quoted is not None):
                value, neg = "-" + value, ""
            q.terms.append(Term(None, value, bool(neg)))
            continue
        value = (value or "").strip()
        if not value:
            continue
        low = value.lower()
        if name in TEXT_FIELDS:
            q.terms.append(Term(name, value, bool(neg)))
        elif name in DATE_FIELDS:
            span = parse_day(value, today)
            if span is None:
                q.errors.append(f"{name}:{value}")
                continue
            first, after_last = span
            if name == "after":      # after:2026-03 means from March on
                q.after = _later(q.after, _local_midnight(first))
            elif name == "before":
                q.before = _earlier(q.before, _local_midnight(first))
            elif name == "newer":    # newer:7d, within the last 7 days
                q.after = _later(q.after, _local_midnight(first))
            elif name == "older":
                q.before = _earlier(q.before, _local_midnight(first))
            else:                    # on:
                q.after = _later(q.after, _local_midnight(first))
                q.before = _earlier(q.before, _local_midnight(after_last))
        elif name == "has":
            if low in ("attachment", "attachments", "file", "files"):
                q.attachments = not neg
            else:
                q.errors.append(f"has:{value}")
        elif name == "is":
            if low in ("unread", "read"):
                q.unread = (low == "unread") != bool(neg)
            elif low in ("flagged", "flag"):
                q.flagged = not neg
            else:
                q.errors.append(f"is:{value}")
        elif name == "importance":
            if low in ("high", "normal", "low"):
                q.importance = low
            else:
                q.errors.append(f"importance:{value}")
        elif name == "in":
            if low in ("mailbox", "account"):
                q.scope = "mailbox"
            elif low in ("all", "everywhere", "mailboxes"):
                q.scope = "all"
            elif low in ("folder", "here"):
                q.scope = "folder"
            else:
                q.errors.append(f"in:{value}")
    return q


def _later(a, b):
    return b if a is None or b > a else a


def _earlier(a, b):
    return b if a is None or b < a else a


def quote(value: str) -> str:
    return '"' + value.replace('"', "") + '"' if re.search(r"\s", value) else value


def build(*, words: str = "", **fields: str) -> str:
    """Operator text for the Advanced form: `build(words="x", from_="alice", subject="a b")`
    -> `x from:alice subject:"a b"`. Empty values are left out; `-` negation isn't built."""
    parts = [words.strip()] if words.strip() else []
    for key, value in fields.items():
        value = (value or "").strip()
        if value:
            parts.append(f"{key.rstrip('_')}:{quote(value)}")
    return " ".join(parts)


def kql(q: Query, me: list[str] | None = None, dates: bool = True) -> str:
    """The Graph `$search` text for what the server can evaluate; "" when nothing it can.

    Graph's KQL takes `from:`, `to:`, `cc:`, `bcc:`, `subject:`, `body:`, `received`,
    `hasattachment` and `importance`. A negated term, a category, `is:` flags and `bcc:me` for
    mail you received are left out (they are checked on the stored rows). Phrases become
    their words (the stored rows are checked again afterwards for headers)."""
    parts: list[str] = []

    def words(value: str) -> list[str]:
        out = []
        for w in re.sub(r'["\\()]', " ", value).split():
            out.append(w.lower() if w.upper() in ("AND", "OR", "NOT") else w)
        return out

    for t in q.terms:
        if t.negate or t.field == "category":
            continue
        ws = words(t.value)
        if t.field in ("to", "cc", "bcc", "from") and t.value.lower() == "me":
            if t.field == "from" or t.field == "bcc":
                continue
            ws = list(me or [])[:1]
            if not ws:
                continue
        if not ws:
            continue
        prefix = f"{t.field}:" if t.field else ""
        parts.extend(prefix + w for w in ws)
    if dates and q.after:
        parts.append(f"received>={q.after.astimezone().date().isoformat()}")
    if dates and q.before:
        parts.append(f"received<{q.before.astimezone().date().isoformat()}")
    if q.attachments:
        parts.append("hasattachment:true")
    if q.importance:
        parts.append(f"importance:{q.importance}")
    return " AND ".join(parts)
