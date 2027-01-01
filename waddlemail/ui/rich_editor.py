"""A WYSIWYG editor: a white page in the light theme, a dark one in the dark theme (see
"Dark page" below for how it still sends black-on-white), with a formatting bar: font, size, bold, italic, underline, strikethrough, colour, highlight,
bullets, numbering, indent, alignment, link, picture and clear formatting. It can switch to
plain text. Used for composing mail and for signatures.

Pictures (inserted, pasted or dropped) are held in the document as data: URIs; sending turns
them into inline attachments (inline.extract_inline). Click one to select it, then drag a
corner to resize it (keeping its proportions); right-click for set sizes."""
from __future__ import annotations

import mimetypes
import os
import re

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QPoint, QRect, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import (
    QAction, QColor, QFont, QImage, QPainter, QPalette, QPen, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QTextDocument, QTextImageFormat, QTextListFormat,
)
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QComboBox, QFileDialog, QFontComboBox, QInputDialog, QMessageBox, QTextEdit,
    QToolBar, QVBoxLayout, QWidget,
)

from ..inline import data_uri
from ..linkify import trim_url
from . import iconset, spellcheck

# -- Dark page ------------------------------------------------------------------------------
# In the dark theme the page is dark and the text light, but the message must not be: the
# recipient's client shows what we send. So text in the editor's default colour carries no
# colour of its own (it shows in the theme's text colour) and html() puts your chosen default
# colour on the body, which is what goes out. Coming in (a quoted reply, a signature, a draft,
# a paste), black text and white backgrounds are dropped the same way, so they don't end up
# black on dark or light on white; they are black on white again when sent.
_COLOR_RE = re.compile(r"""(?<![-\w])color\s*:\s*([^;"'}]+)\s*;?""", re.I)
_BG_RE = re.compile(r"""background(?:-color)?\s*:\s*([^;"'}]+)\s*;?""", re.I)
_ATTR_RE = re.compile(r"""\s(color|bgcolor)\s*=\s*["']?([^"'\s>]+)["']?""", re.I)


def _rgb(value: str):
    value = value.strip().lower()
    names = {"black": (0, 0, 0), "white": (255, 255, 255)}
    if value in names:
        return names[value]
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", value)
    if m:
        h = m.group(1)
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", value)
    return tuple(int(g) for g in m.groups()) if m else None


def _near_black(value: str) -> bool:
    rgb = _rgb(value)
    return rgb is not None and max(rgb) <= 0x40 and max(rgb) - min(rgb) <= 0x10


def _near_white(value: str) -> bool:
    rgb = _rgb(value)
    return rgb is not None and min(rgb) >= 0xF0


def for_dark_page(html: str) -> str:
    """HTML coming into the dark page: without its black text and its white backgrounds."""
    html = _COLOR_RE.sub(lambda m: "" if _near_black(m.group(1)) else m.group(0), html)
    html = _BG_RE.sub(lambda m: "" if _near_white(m.group(1)) else m.group(0), html)

    def attr(m):
        dark = _near_black if m.group(1).lower() == "color" else _near_white
        return "" if dark(m.group(2)) else m.group(0)
    return _ATTR_RE.sub(attr, html)


def with_body_color(html: str, color: str) -> str:
    """The editor's HTML with `color` as the body's text colour (what the unset text shows as
    to the recipient)."""
    return re.sub(r'<body style="', f'<body style="color:{color};', html, count=1)


SIZES = [8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 36, 48, 72]
PICTURE_WIDTH = 640                  # wider pictures go in at this width (the file is kept)
MAX_PICTURE = 10 * 1024 * 1024       # bigger ones should be attached instead
PICTURE_FILES = "Pictures (*.png *.jpg *.jpeg *.gif *.bmp *.webp)"
HANDLE = 8                           # the corner handles of a selected picture, in pixels
MIN_PICTURE = 16
# an address typed or pasted as text: http(s)://... or www....
_TYPED_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.I)
LINK_COLOR = "#0563c1"

def is_picture(path: str) -> bool:
    kind, _ = mimetypes.guess_type(path)
    return bool(kind) and kind.startswith("image/") and kind != "image/svg+xml"


class _Edit(QTextEdit):
    """Pasting a picture (or picture files) puts it in the text. A clicked picture is
    selected (so Delete, copy and typing over it work as on text) and gets corner handles to
    resize it by dragging; right-click it for set sizes."""

    def __init__(self, owner: "RichEditor"):
        super().__init__()
        self._owner = owner
        self.picture: int | None = None  # document position of the selected picture
        self._drag: tuple | None = None  # (corner, press point, w, h, moved) while resizing
        self.viewport().setMouseTracking(True)
        self.cursorPositionChanged.connect(self._follow_cursor)
        self.document().contentsChanged.connect(self._follow_cursor)

    # -- pictures: where they are ------------------------------------------------------------
    def picture_format(self, pos: int) -> QTextImageFormat | None:
        if pos < 0 or pos >= self.document().characterCount() - 1:
            return None
        c = QTextCursor(self.document())
        c.setPosition(pos)
        c.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
        fmt = c.charFormat()  # (the character at pos)
        return fmt.toImageFormat() if fmt.isImageFormat() else None

    def natural_size(self, fmt: QTextImageFormat) -> QSize:
        """The picture's own size in pixels (empty if it couldn't be loaded)."""
        res = self.document().resource(QTextDocument.ResourceType.ImageResource,
                                       QUrl(fmt.name()))
        return res.size() if hasattr(res, "size") else QSize()

    def picture_size(self, fmt: QTextImageFormat) -> QSize:
        """As shown: the width/height set on it, the other side in proportion if only one."""
        own = self.natural_size(fmt)
        w, h = fmt.width(), fmt.height()
        if w > 0 and h > 0:
            return QSize(round(w), round(h))
        if own.isEmpty():
            return QSize(round(w), round(h))
        if w > 0:
            return QSize(round(w), round(w * own.height() / own.width()))
        if h > 0:
            return QSize(round(h * own.width() / own.height()), round(h))
        return own

    def picture_rect(self, pos: int) -> QRect:
        """Where the picture at `pos` is, in viewport coordinates (empty if it isn't one)."""
        fmt = self.picture_format(pos)
        if fmt is None:
            return QRect()
        block = self.document().findBlock(pos)
        layout = block.layout()
        rel = pos - block.position()
        line = layout.lineForTextPosition(rel)
        if not line.isValid():
            return QRect()
        x = line.cursorToX(rel)
        x = x[0] if isinstance(x, tuple) else x
        size = self.picture_size(fmt)
        origin = layout.position()  # pictures sit on the baseline
        rect = QRectF(origin.x() + x, origin.y() + line.y() + line.ascent() - size.height(),
                      size.width(), size.height()).toRect()
        return rect.translated(-self.horizontalScrollBar().value(),
                               -self.verticalScrollBar().value())

    def picture_at(self, point: QPoint) -> int | None:
        """The position of the picture under a viewport point."""
        at = self.cursorForPosition(point).position()
        for pos in (at - 1, at):  # (the click lands on either side of it)
            if self.picture_rect(pos).contains(point):
                return pos
        return None

    def _corners(self) -> dict[str, QRect]:
        rect = self.picture_rect(self.picture) if self.picture is not None else QRect()
        if rect.isEmpty():
            return {}
        half = HANDLE // 2
        return {name: QRect(pt.x() - half, pt.y() - half, HANDLE, HANDLE)
                for name, pt in (("tl", rect.topLeft()), ("tr", rect.topRight()),
                                 ("bl", rect.bottomLeft()), ("br", rect.bottomRight()))}

    def _corner_at(self, point: QPoint) -> str | None:
        return next((name for name, r in self._corners().items()
                     if r.adjusted(-2, -2, 2, 2).contains(point)), None)

    # -- selecting and resizing ----------------------------------------------------------------
    def select_picture(self, pos: int | None) -> None:
        self.picture = pos
        if pos is not None:
            c = self.textCursor()
            c.setPosition(pos)
            c.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(c)
            self.picture = pos  # (moving the cursor may have cleared it)
        self.viewport().update()

    def _follow_cursor(self) -> None:
        """Forget the selected picture once the selection is something else."""
        if self.picture is None:
            return
        c = self.textCursor()
        if self.picture_format(self.picture) is None or \
                (c.selectionStart(), c.selectionEnd()) != (self.picture, self.picture + 1):
            self.picture = None
            self.viewport().update()

    def resize_picture(self, pos: int, width: int, join: bool = False) -> None:
        """Make the picture at `pos` `width` pixels wide, its height in proportion; with
        `join`, as part of the previous change (one undo for a whole drag)."""
        fmt = self.picture_format(pos)
        if fmt is None:
            return
        # in the picture's own proportions (the shown size is rounded: steps would drift)
        ratio = self.natural_size(fmt)
        if ratio.isEmpty():
            ratio = self.picture_size(fmt)
        if ratio.isEmpty():
            return
        width = max(MIN_PICTURE, width)
        fmt.setWidth(width)
        fmt.setHeight(max(1, round(width * ratio.height() / ratio.width())))
        c = QTextCursor(self.document())
        c.setPosition(pos)
        c.setPosition(pos + 1, QTextCursor.MoveMode.KeepAnchor)
        if join:
            c.joinPreviousEditBlock()
        else:
            c.beginEditBlock()
        c.setCharFormat(fmt)
        c.endEditBlock()
        self.viewport().update()

    def mousePressEvent(self, event):
        point = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton:
            corner = self._corner_at(point)
            if corner is not None:
                size = self.picture_size(self.picture_format(self.picture))
                self._drag = (corner, point, size.width(), size.height(), False)
                event.accept()
                return
        super().mousePressEvent(event)
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            pos = self.picture_at(point)
            if pos is not None or event.button() == Qt.MouseButton.LeftButton:
                self.select_picture(pos)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if self._drag is not None:
            corner, start, w, _h, moved = self._drag
            dx = point.x() - start.x()
            self.resize_picture(self.picture, w + (-dx if corner in ("tl", "bl") else dx),
                                join=moved)
            self._drag = self._drag[:4] + (True,)
            event.accept()
            return
        corner = self._corner_at(point)
        if corner is not None:
            self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor if corner in ("tl", "br")
                                      else Qt.CursorShape.SizeBDiagCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag is not None:
            self._drag = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        corners = self._corners()
        if not corners:
            return
        painter = QPainter(self.viewport())
        color = self.palette().color(QPalette.ColorRole.Highlight)
        painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
        painter.drawRect(self.picture_rect(self.picture).adjusted(0, 0, -1, -1))
        painter.setPen(QPen(color.darker(130), 1))
        for r in corners.values():
            painter.fillRect(r, QColor("white"))
            painter.drawRect(r)
        painter.end()

    def _spelling_actions(self, menu, pos) -> None:
        """At the top of the menu: corrections for a misspelled word under the mouse."""
        spell = self._owner.speller
        if spell is None:
            return
        cursor = self.cursorForPosition(pos)
        block = cursor.block()
        found = spellcheck.word_at(block.text(), cursor.positionInBlock())
        limit = self._owner.spell_limit()
        if found is None or (limit is not None and block.position() >= limit):
            return
        start, end, word = found
        if spell.ok(word):
            return
        first = menu.actions()[0] if menu.actions() else None
        suggestions = spell.suggest(word)
        for choice in suggestions:
            act = QAction(choice, menu)
            font = act.font()
            font.setBold(True)
            act.setFont(font)
            act.triggered.connect(lambda _=False, c=choice: self._replace(block, start, end, c))
            menu.insertAction(first, act)
        if not suggestions:
            none = QAction("(no suggestions)", menu)
            none.setEnabled(False)
            menu.insertAction(first, none)
        menu.insertSeparator(first)
        add = QAction(f"Add “{word}” to dictionary", menu)
        add.triggered.connect(lambda: (spell.add(word), self._owner.respell()))
        ignore = QAction("Ignore", menu)
        ignore.triggered.connect(lambda: (spell.ignore(word), self._owner.respell()))
        for act in (add, ignore):
            menu.insertAction(first, act)
        menu.insertSeparator(first)

    def _replace(self, block, start: int, end: int, text: str) -> None:
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(text)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu(event.pos())
        self._spelling_actions(menu, event.pos())
        pos = self.picture_at(event.pos())
        fmt = self.picture_format(pos) if pos is not None else None
        if fmt is not None:
            own = self.natural_size(fmt)
            sizes = menu.addMenu("Picture si&ze")
            if own.width() > 0:
                for label, width in (("&Original size", own.width()),
                                     ("&Three quarters", own.width() * 3 // 4),
                                     ("&Half", own.width() // 2),
                                     ("&Quarter", own.width() // 4)):
                    act = sizes.addAction(f"{label} ({max(width, MIN_PICTURE)} px)")
                    act.triggered.connect(lambda _=False, w=width: self.resize_picture(pos, w))
                if own.width() > PICTURE_WIDTH:
                    sizes.addAction(f"&Fit the page ({PICTURE_WIDTH} px)",
                                    lambda: self.resize_picture(pos, PICTURE_WIDTH))
                sizes.addSeparator()
            sizes.addAction("&Width…", lambda: self._ask_width(pos))
        menu.exec(event.globalPos())

    def _ask_width(self, pos: int) -> None:
        fmt = self.picture_format(pos)
        if fmt is None:
            return
        width, ok = QInputDialog.getInt(self, "Picture size", "Width in pixels (the height "
                                        "follows):", self.picture_size(fmt).width(),
                                        MIN_PICTURE, 4000)
        if ok:
            self.resize_picture(pos, width)

    # -- web addresses become links as you type or paste them ---------------------------------
    def autolink(self, start: int, end: int) -> None:
        """Make the web addresses between document positions `start` and `end` links (those
        that already are one stay as they are). One undo step with whatever made them."""
        doc = self.document()
        block = doc.findBlock(start)
        found: list[tuple[int, int, str]] = []
        while block.isValid() and block.position() <= end:
            text = block.text()
            for m in _TYPED_URL.finditer(text):
                url = trim_url(m.group(0))
                if not re.sub(r"^(?:https?://|www\.)", "", url, flags=re.I):
                    continue
                a, b = block.position() + m.start(), block.position() + m.start() + len(url)
                if b > start and a < end:
                    found.append((a, b, url))
            block = block.next()
        for a, b, url in found:
            c = QTextCursor(doc)
            c.setPosition(a)
            c.setPosition(b, QTextCursor.MoveMode.KeepAnchor)
            if c.charFormat().isAnchor():
                continue
            fmt = QTextCharFormat()
            fmt.setAnchor(True)
            fmt.setAnchorHref(url if url.lower().startswith("http") else "https://" + url)
            fmt.setForeground(QColor(LINK_COLOR))
            fmt.setFontUnderline(True)
            c.joinPreviousEditBlock()
            c.mergeCharFormat(fmt)
            c.endEditBlock()

    def keyPressEvent(self, event):
        super().keyPressEvent(event)
        if self._owner.is_plain() or self.isReadOnly():
            return
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Tab):
            # the word just finished: the line it was on, up to the key that finished it
            c = self.textCursor()
            if c.hasSelection():
                return
            end = c.position() - 1
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                c.movePosition(QTextCursor.MoveOperation.PreviousBlock)
                c.movePosition(QTextCursor.MoveOperation.EndOfBlock)
                end = c.position()
            start = c.block().position()
            if end > start:
                self.autolink(start, end)
                # what is typed next must not carry on the link
                cur = self.textCursor()
                if cur.charFormat().isAnchor():
                    fmt = cur.charFormat()
                    for prop in (QTextCharFormat.Property.AnchorHref,
                                 QTextCharFormat.Property.IsAnchor,
                                 QTextCharFormat.Property.TextUnderlineStyle,
                                 QTextCharFormat.Property.ForegroundBrush):
                        fmt.clearProperty(prop)
                    self.setCurrentCharFormat(fmt)

    def canInsertFromMimeData(self, source) -> bool:
        if not self._owner.is_plain() and (source.hasImage() or self._pictures(source)):
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if not self._owner.is_plain():
            files = self._pictures(source)
            if files:
                for path in files:
                    self._owner.insert_picture_file(path)
                return
            if source.hasImage() and not source.hasHtml():  # (HTML keeps its own pictures)
                image = QImage(source.imageData())
                if not image.isNull():
                    data = QByteArray()
                    buf = QBuffer(data)
                    buf.open(QIODevice.OpenModeFlag.WriteOnly)
                    image.save(buf, "PNG")
                    self._owner.insert_picture(bytes(data), "image/png")
                    return
        before = self.textCursor().selectionStart()
        if self._owner.dark and source.hasHtml():  # (see Dark page)
            adapted = QMimeData()
            adapted.setHtml(for_dark_page(source.html()))
            adapted.setText(source.text())
            source = adapted
        super().insertFromMimeData(source)
        if not self._owner.is_plain():
            self.autolink(before, self.textCursor().position())

    @staticmethod
    def _pictures(source) -> list[str]:
        if not source.hasUrls():
            return []
        paths = [u.toLocalFile() for u in source.urls() if u.isLocalFile()]
        return paths if paths and all(is_picture(p) for p in paths) else []


class RichEditor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bar = QToolBar("Format")
        self.bar.setIconSize(QSize(16, 16))
        self.edit = _Edit(self)
        self.edit.setAcceptRichText(True)
        self.edit.setTabChangesFocus(False)
        # Light theme: a white page with black text, like the message will look. Dark theme: a
        # dark page (the theme's own), which still sends as black on white (see Dark page).
        self.dark = QApplication.palette().color(QPalette.ColorRole.Base).lightness() < 128
        if not self.dark:
            pal = self.edit.palette()
            pal.setColor(QPalette.ColorRole.Base, QColor("white"))
            pal.setColor(QPalette.ColorRole.Text, QColor("black"))
            self.edit.setPalette(pal)
        lay.addWidget(self.bar)
        lay.addWidget(self.edit, 1)
        self._plain = False
        self._default_color = QColor("black")
        self.speller = None
        self.spell_limit = lambda: None
        self._highlighter = None

        self.font_box = QFontComboBox()
        self.font_box.setMaximumWidth(180)
        self.font_box.currentFontChanged.connect(
            lambda f: self._merge(lambda fmt: fmt.setFontFamilies([f.family()])))
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        for size in SIZES:
            self.size_box.addItem(str(size))
        self.size_box.textActivated.connect(self._set_size)
        self.bar.addWidget(self.font_box)
        self.bar.addWidget(self.size_box)
        self.bar.addSeparator()

        def toggle(icon, tip, key, apply):
            act = QAction(iconset.load(icon), tip, self)
            act.setCheckable(True)
            act.setToolTip(f"{tip} ({key})" if key else tip)
            if key:
                act.setShortcut(key)
                act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            act.triggered.connect(lambda on: self._merge(lambda fmt: apply(fmt, on)))
            self.bar.addAction(act)
            self.addAction(act)
            return act

        self.act_bold = toggle("bold", "Bold", "Ctrl+B", lambda f, on: f.setFontWeight(
            QFont.Weight.Bold if on else QFont.Weight.Normal))
        self.act_italic = toggle("italic", "Italic", "Ctrl+I", lambda f, on: f.setFontItalic(on))
        self.act_underline = toggle("underline", "Underline", "Ctrl+U",
                                    lambda f, on: f.setFontUnderline(on))
        self.act_strike = toggle("strikethrough", "Strikethrough", "",
                                 lambda f, on: f.setFontStrikeOut(on))
        self.bar.addSeparator()
        self.bar.addAction(iconset.load("baseline"), "Text colour", self._text_color)
        self.bar.addAction(iconset.load("highlighter"), "Highlight", self._highlight)
        self.bar.addSeparator()
        self.bar.addAction(iconset.load("list"), "Bullets",
                           lambda: self._list(QTextListFormat.Style.ListDisc))
        self.bar.addAction(iconset.load("list-ordered"), "Numbering",
                           lambda: self._list(QTextListFormat.Style.ListDecimal))
        self.bar.addAction(iconset.load("indent-decrease"), "Decrease indent",
                           lambda: self._indent(-1))
        self.bar.addAction(iconset.load("indent-increase"), "Increase indent",
                           lambda: self._indent(1))
        self.bar.addSeparator()
        self._aligns = {}
        for icon, tip, flag in (("align-left", "Align left", Qt.AlignmentFlag.AlignLeft),
                                ("align-center", "Centre", Qt.AlignmentFlag.AlignHCenter),
                                ("align-right", "Align right", Qt.AlignmentFlag.AlignRight),
                                ("align-justify", "Justify", Qt.AlignmentFlag.AlignJustify)):
            act = self.bar.addAction(iconset.load(icon), tip,
                                     lambda f=flag: self.edit.setAlignment(f))
            act.setCheckable(True)
            self._aligns[flag] = act
        self.bar.addSeparator()
        self.bar.addAction(iconset.load("image"), "Insert picture", self.choose_picture)
        act = self.bar.addAction(iconset.load("link"), "Insert link (Ctrl+K)", self.insert_link)
        act.setShortcut("Ctrl+K")
        act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAction(act)
        self.bar.addAction(iconset.load("remove-formatting"), "Clear formatting",
                           self.clear_formatting)
        self.edit.currentCharFormatChanged.connect(self._show_format)
        self.edit.cursorPositionChanged.connect(self._show_alignment)

    # -- defaults and modes -------------------------------------------------------------
    def set_default_font(self, family: str, size: int, color: str = "#000000"):
        font = QFont(family, size)
        self.edit.document().setDefaultFont(font)
        self._default_color = QColor(color)
        fmt = QTextCharFormat()
        fmt.setFontFamilies([family])
        fmt.setFontPointSize(size)
        self._default_foreground(fmt)
        self.edit.setCurrentCharFormat(fmt)
        self._show_format(fmt)

    # -- spelling (see spellcheck.py) -----------------------------------------------------
    def set_speller(self, spell, limit=None) -> None:
        """Check the text against `spell` (None: stop). `limit()` gives the document position
        the checking stops at (where a reply's quoted original starts), or None."""
        if self._highlighter is not None:
            self._highlighter.setDocument(None)
            self._highlighter = None
        self.speller = spell
        self.spell_limit = limit or (lambda: None)
        if spell is not None:
            self._highlighter = spellcheck.Highlighter(self.edit.document(), spell,
                                                       self.spell_limit)

    def respell(self) -> None:
        if self._highlighter is not None:
            self._highlighter.rehighlight()

    def _default_foreground(self, fmt: QTextCharFormat) -> None:
        if self.dark:
            fmt.clearForeground()  # shows in the theme's text colour; sent as the default colour
        else:
            fmt.setForeground(self._default_color)

    def adapt(self, html: str) -> str:
        """HTML on its way into this editor (see Dark page)."""
        return for_dark_page(html) if self.dark else html

    def is_plain(self) -> bool:
        return self._plain

    def set_plain(self, plain: bool):
        """Plain text: formatting is dropped (the text stays)."""
        if plain == self._plain:
            return
        self._plain = plain
        self.bar.setVisible(not plain)
        self.edit.setAcceptRichText(not plain)
        if plain:
            text = self.edit.toPlainText()
            self.edit.setPlainText(text)
        else:
            text = self.edit.toPlainText()
            self.edit.clear()
            cursor = self.edit.textCursor()
            cursor.insertText(text)
            self.edit.moveCursor(QTextCursor.MoveOperation.Start)

    def html(self) -> str:
        html = self.edit.toHtml()
        return with_body_color(html, self._default_color.name()) if self.dark else html

    def text(self) -> str:
        return self.edit.toPlainText()

    # -- formatting ------------------------------------------------------------------------
    @staticmethod
    def _inside_word(cursor: QTextCursor) -> bool:
        """The cursor is between two letters or digits, not at the edge of a word."""
        text, i = cursor.block().text(), cursor.positionInBlock()
        return 0 < i < len(text) and text[i - 1].isalnum() and text[i].isalnum()

    def _merge(self, change):
        """Apply a format to the selection. With none, to the word the cursor is inside (as
        Word does), else only to what is typed next: turning bold off after typing a bold
        word must not un-bold the word just typed."""
        fmt = QTextCharFormat()
        change(fmt)
        cursor = self.edit.textCursor()
        if not cursor.hasSelection() and self._inside_word(cursor):
            cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        if cursor.hasSelection():
            cursor.mergeCharFormat(fmt)
        self.edit.mergeCurrentCharFormat(fmt)
        self.edit.setFocus()

    def _set_size(self, text: str):
        try:
            size = float(text)
        except ValueError:
            return
        if size > 0:
            self._merge(lambda fmt: fmt.setFontPointSize(size))

    def _text_color(self):
        color = QColorDialog.getColor(self.edit.textColor(), self, "Text colour")
        if color.isValid():
            self._merge(lambda fmt: fmt.setForeground(color))

    def _highlight(self):
        color = QColorDialog.getColor(QColor("#ffff00"), self, "Highlight")
        if color.isValid():
            self._merge(lambda fmt: fmt.setBackground(color))

    def _list(self, style):
        cursor = self.edit.textCursor()
        current = cursor.currentList()
        if current is not None and current.format().style() == style:  # toggle off
            block = cursor.blockFormat()
            current.remove(cursor.block())
            block.setIndent(0)
            cursor.setBlockFormat(block)
            return
        fmt = QTextListFormat()
        fmt.setStyle(style)
        cursor.createList(fmt)

    def _indent(self, step: int):
        cursor = self.edit.textCursor()
        current = cursor.currentList()
        if current is not None:
            fmt = current.format()
            fmt.setIndent(max(fmt.indent() + step, 1))
            current.setFormat(fmt)
            return
        block = QTextBlockFormat(cursor.blockFormat())
        block.setIndent(max(block.indent() + step, 0))
        cursor.setBlockFormat(block)

    def insert_link(self):
        cursor = self.edit.textCursor()
        url, ok = QInputDialog.getText(self, "Insert link", "Address:", text="https://")
        if not ok or not url.strip() or url.strip() == "https://":
            return
        url = url.strip()
        text = cursor.selectedText() or url
        fmt = QTextCharFormat()
        fmt.setAnchor(True)
        fmt.setAnchorHref(QUrl.fromUserInput(url).toString())
        fmt.setForeground(QColor("#0563c1"))
        fmt.setFontUnderline(True)
        cursor.insertText(text, fmt)
        cursor.setCharFormat(QTextCharFormat())  # typing after the link isn't part of it

    # -- pictures ----------------------------------------------------------------------------
    def choose_picture(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Insert picture", "", PICTURE_FILES)
        for path in paths:
            self.insert_picture_file(path)

    def insert_picture_file(self, path: str, cursor: QTextCursor | None = None) -> bool:
        try:
            if os.path.getsize(path) > MAX_PICTURE:
                QMessageBox.warning(self, "Insert picture", f"{os.path.basename(path)} is over "
                                    "10 MB: attach it instead.")
                return False
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            QMessageBox.warning(self, "Insert picture", str(exc))
            return False
        kind, _ = mimetypes.guess_type(path)
        return self.insert_picture(data, kind or "image/png", cursor)

    def insert_picture(self, data: bytes, content_type: str,
                       cursor: QTextCursor | None = None) -> bool:
        """Put a picture in the text at the cursor, at most PICTURE_WIDTH wide."""
        image = QImage.fromData(data)
        if self._plain or image.isNull():
            return False
        fmt = QTextImageFormat()
        fmt.setName(data_uri(content_type, data))
        w, h = image.width(), image.height()
        scale = min(1.0, PICTURE_WIDTH / w) if w else 1.0
        fmt.setWidth(round(w * scale))
        fmt.setHeight(round(h * scale))
        (cursor or self.edit.textCursor()).insertImage(fmt)
        self.edit.setFocus()
        return True

    def clear_formatting(self):
        cursor = self.edit.textCursor()
        fmt = QTextCharFormat()
        doc_font = self.edit.document().defaultFont()
        fmt.setFontFamilies([doc_font.family()])
        fmt.setFontPointSize(doc_font.pointSizeF())
        self._default_foreground(fmt)
        if cursor.hasSelection():
            cursor.setCharFormat(fmt)
        self.edit.setCurrentCharFormat(fmt)

    # -- the bar follows the cursor --------------------------------------------------------
    def _show_format(self, fmt: QTextCharFormat):
        families = fmt.fontFamilies() or [self.edit.document().defaultFont().family()]
        self.font_box.blockSignals(True)
        self.font_box.setCurrentFont(QFont(families[0] if isinstance(families, list)
                                           else str(families)))
        self.font_box.blockSignals(False)
        size = fmt.fontPointSize() or self.edit.document().defaultFont().pointSizeF()
        self.size_box.setEditText(f"{size:g}")
        self.act_bold.setChecked(fmt.fontWeight() >= QFont.Weight.Bold)
        self.act_italic.setChecked(fmt.fontItalic())
        self.act_underline.setChecked(fmt.fontUnderline())
        self.act_strike.setChecked(fmt.fontStrikeOut())

    def _show_alignment(self):
        align = self.edit.alignment()
        for flag, act in self._aligns.items():
            act.setChecked(bool(align & flag))
