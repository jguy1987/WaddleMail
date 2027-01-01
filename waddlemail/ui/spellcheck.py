"""Spell checking for the message editor: misspelled words get a red wavy underline as you
type, and right-clicking one offers corrections, "Add to dictionary" and "Ignore".

The dictionaries are the system's (Enchant, which uses Hunspell), so any language installed
on the computer works; pyenchant is optional, and without it there is simply no checking.
Words you add go to a list in the data folder. The underline is drawn by a highlighter, so it
is never part of the message: what is sent is exactly what was typed.
"""
from __future__ import annotations

import re
from functools import cache

from PySide6.QtCore import QLocale
from PySide6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat

from .. import config

try:
    import enchant
except Exception:  # not installed, or no libenchant: no spell checking
    enchant = None

# A word: letters, with apostrophes inside ("don't"); not part of an address or a code.
WORD = re.compile(r"(?<![\w@/.#-])[^\W\d_]+(?:['’][^\W\d_]+)*(?![\w@/-])")
CHUNK = re.compile(r"\S+")


def available() -> bool:
    return enchant is not None


def languages() -> list[str]:
    if enchant is None:
        return []
    try:
        return sorted(enchant.list_languages())
    except Exception:
        return []


def default_language() -> str | None:
    """The system's language if there is a dictionary for it, else the same language in
    another country (de_AT for de_DE), else English."""
    have = set(languages())
    want = QLocale.system().name()  # "en_US"
    for tag in (want, want.split("_")[0]):
        if tag in have:
            return tag
    same = sorted(t for t in have if t.split("_")[0] == want.split("_")[0])
    if same:
        return same[0]
    return next((t for t in ("en_US", "en_GB") if t in have), None)


def words_in(text: str):
    """(start, end, word) of each word worth checking in `text`."""
    for chunk in CHUNK.finditer(text):
        piece = chunk.group()
        if "://" in piece or "@" in piece or piece.lower().startswith("www."):
            continue  # a web or email address
        for m in WORD.finditer(piece):
            word = m.group()
            letters = re.sub(r"['’]", "", word)
            if len(letters) < 2 or letters.isupper() or (
                    letters[1:] != letters[1:].lower()):  # acronyms, camelCase, McDonald
                continue
            yield chunk.start() + m.start(), chunk.start() + m.end(), word


def word_at(text: str, column: int):
    """(start, end, word) of the checkable word covering `column`, if any."""
    return next(((s, e, w) for s, e, w in words_in(text) if s <= column <= e), None)


class Speller:
    def __init__(self, language: str) -> None:
        path = config.data_dir() / f"spelling-{language}.txt"  # the words you added
        self.language = language
        self._dict = enchant.DictWithPWL(language, str(path))
        self._ignored: set[str] = set()

    def ok(self, word: str) -> bool:
        word = word.replace("’", "'")
        return word.lower() in self._ignored or self._dict.check(word)

    def suggest(self, word: str, limit: int = 5) -> list[str]:
        return self._dict.suggest(word.replace("’", "'"))[:limit]

    def add(self, word: str) -> None:
        self._dict.add(word.replace("’", "'"))

    def ignore(self, word: str) -> None:
        self._ignored.add(word.lower())


@cache  # loading a dictionary takes a moment: once per language per run
def speller(language: str) -> Speller | None:
    if enchant is None or not language:
        return None
    try:
        return Speller(language)
    except Exception:
        return None


def make(language: str = "") -> Speller | None:
    """The speller for `language` (or the system's), or None if none can be had."""
    return speller(language or default_language() or "")


class Highlighter(QSyntaxHighlighter):
    """Underlines misspelled words (not in the quoted original of a reply: `limit()` says
    where that starts)."""

    def __init__(self, document, spell: Speller, limit=None) -> None:
        super().__init__(document)
        self.spell = spell
        self.limit = limit or (lambda: None)
        self._format = QTextCharFormat()
        self._format.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SpellCheckUnderline)
        self._format.setUnderlineColor(QColor("#e03131"))

    def highlightBlock(self, text: str) -> None:
        stop = self.limit()
        if stop is not None and self.currentBlock().position() >= stop:
            return
        for start, end, word in words_in(text):
            if not self.spell.ok(word):
                self.setFormat(start, end - start, self._format)
