"""Icons take their colour from the palette when painted, so a theme switch recolours them."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtGui import QColor, QIcon, QPalette  # noqa: E402

from waddlemail.ui import iconset  # noqa: E402


def _ink(icon: QIcon, mode=QIcon.Mode.Normal) -> QColor:
    """The colour of the most opaque pixel of the icon."""
    img = icon.pixmap(QSize(48, 48), mode).toImage()
    best = max(((img.pixelColor(x, y) for x in range(48) for y in range(48))),
               key=lambda c: c.alpha())
    return QColor(best.red(), best.green(), best.blue())


def test_an_icon_follows_the_palette_after_it_was_loaded(qapp):
    old = qapp.palette()
    try:
        icon = iconset.load("send")
        assert not icon.isNull()
        dark_text, light_text = QColor("#101010"), QColor("#f0f0f0")
        for text in (dark_text, light_text):
            pal = QPalette(old)
            pal.setColor(QPalette.ColorRole.WindowText, text)
            qapp.setPalette(pal)
            got = _ink(icon)
            assert abs(got.lightness() - text.lightness()) < 12, (text.name(), got.name())
        pal = QPalette(old)
        pal.setColor(QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText,
                     QColor("#ff0000"))
        qapp.setPalette(pal)
        assert _ink(icon, QIcon.Mode.Selected).red() > 200  # (selected rows: their own colour)
    finally:
        qapp.setPalette(old)
