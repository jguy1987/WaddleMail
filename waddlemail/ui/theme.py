"""The look: rounded, softly glassy, in a light or a dark theme.

Qt can't blur what is behind a window (and most Linux desktops wouldn't let it), so the
"glass" is made the way glass UIs are drawn on a flat surface: a faint gradient wash behind
everything, panels that are translucent white (or smoke) with a bright hairline edge and a
lighter top, and generous corner radii. Everything is built from the palette below, so
custom-painted widgets (which read `QApplication.palette()`) follow along.

The theme setting is "system" (follow the desktop's light/dark choice), "light" or "dark".
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

MODES = (("system", "Match the system"), ("light", "Light"), ("dark", "Dark"))
RADIUS = 10

LIGHT = {
    "window": "#e9ecf8", "window2": "#dfe6f5",        # the wash behind everything
    "g1": "#e6effd", "g2": "#e8eafa", "g3": "#f0e9f8",  # ...a blue to lavender gradient
    "base": "#fbfcff", "alt": "#f1f5fc",               # list and editor backgrounds
    "text": "#1b2030", "dim": "#6b7488", "disabled": "#a6adbd",
    "accent": "#3b82f6", "accent2": "#2563eb", "on_accent": "#ffffff",
    "glass_hi": "rgba(255,255,255,0.85)", "glass_lo": "rgba(255,255,255,0.45)",
    "edge": "rgba(255,255,255,0.9)", "line": "rgba(30,45,90,0.14)",
    "hover": "rgba(59,130,246,0.12)", "press": "rgba(59,130,246,0.22)",
    "field": "rgba(255,255,255,0.75)", "menu": "#f7f9fe", "tip": "#1b2030", "tip_text": "#ffffff",
    "link": "#2563eb", "scroll": "rgba(40,55,95,0.28)", "scroll_hover": "rgba(40,55,95,0.5)",
}
DARK = {
    "window": "#110e24", "window2": "#0f1730",
    "g1": "#0c1a3f", "g2": "#141233", "g3": "#0a0612",  # deep navy, through indigo, to black-purple
    "base": "#10132a", "alt": "#161a36",
    "text": "#e7eaf3", "dim": "#8b93a8", "disabled": "#576078",
    "accent": "#6a9bff", "accent2": "#8060f0", "on_accent": "#0b1020",
    "glass_hi": "rgba(130,140,255,0.16)", "glass_lo": "rgba(150,90,255,0.05)",
    "edge": "rgba(165,170,255,0.24)", "line": "rgba(150,150,255,0.15)",
    "hover": "rgba(120,130,255,0.20)", "press": "rgba(130,110,255,0.32)",
    "field": "rgba(150,150,255,0.08)", "menu": "#181a35", "tip": "#e7eaf3", "tip_text": "#12151d",
    "link": "#7db1ff", "scroll": "rgba(255,255,255,0.22)", "scroll_hover": "rgba(255,255,255,0.42)",
}


# Accent colours: (light theme, dark theme), each as (accent, second stop of the gradient on the
# default button). "blue" is the original look.
ACCENTS = {
    "blue": (("#3b82f6", "#2563eb"), ("#6a9bff", "#8060f0")),
    "violet": (("#7c3aed", "#6d28d9"), ("#a78bfa", "#8b5cf6")),
    "teal": (("#0d9488", "#0f766e"), ("#2dd4bf", "#14b8a6")),
    "green": (("#16a34a", "#15803d"), ("#4ade80", "#22c55e")),
    "orange": (("#ea580c", "#c2410c"), ("#fb923c", "#f97316")),
    "rose": (("#e11d48", "#be123c"), ("#fb7185", "#f43f5e")),
}
ACCENT_NAMES = (("blue", "Blue"), ("violet", "Violet"), ("teal", "Teal"), ("green", "Green"),
                ("orange", "Orange"), ("rose", "Rose"))


def is_dark(mode: str) -> bool:
    if mode == "dark":
        return True
    if mode == "light":
        return False
    scheme = QGuiApplication.styleHints().colorScheme()
    if scheme != Qt.ColorScheme.Unknown:
        return scheme == Qt.ColorScheme.Dark
    return False


def tokens(dark: bool, accent: str = "blue") -> dict[str, str]:
    """The colours of a theme in an accent colour."""
    base = dict(DARK if dark else LIGHT)
    if accent not in ACCENTS:
        accent = "blue"
    if accent == "blue":
        return base
    main, second = ACCENTS[accent][1 if dark else 0]
    c = QColor(main)
    rgb = f"{c.red()},{c.green()},{c.blue()}"
    hover, press = (0.20, 0.32) if dark else (0.12, 0.22)
    base.update(accent=main, accent2=second, link=main if dark else second,
                hover=f"rgba({rgb},{hover})", press=f"rgba({rgb},{press})",
                on_accent="#0b1020" if c.lightness() > 140 else "#ffffff")
    return base


def palette(dark: bool, accent: str = "blue") -> QPalette:
    t, p = tokens(dark, accent), QPalette()
    R, G = QPalette.ColorRole, QPalette.ColorGroup
    for role, key in ((R.Window, "window"), (R.Base, "base"), (R.AlternateBase, "alt"),
                      (R.WindowText, "text"), (R.Text, "text"), (R.ButtonText, "text"),
                      (R.Button, "menu"), (R.Highlight, "accent"),
                      (R.HighlightedText, "on_accent"), (R.ToolTipBase, "tip"),
                      (R.ToolTipText, "tip_text"), (R.Link, "link"), (R.LinkVisited, "link"),
                      (R.PlaceholderText, "dim"), (R.BrightText, "on_accent")):
        p.setColor(role, QColor(t[key]))
    base = QColor(t["base"])
    p.setColor(R.Light, base.lighter(115))
    p.setColor(R.Midlight, base.lighter(108))
    p.setColor(R.Mid, QColor(t["dim"]))
    p.setColor(R.Dark, QColor(t["dim"]).darker(130))
    p.setColor(R.Shadow, QColor("#000000"))
    for role in (R.WindowText, R.Text, R.ButtonText):
        p.setColor(G.Disabled, role, QColor(t["disabled"]))
    p.setColor(G.Disabled, R.Highlight, QColor(t["disabled"]))
    return p


def _arrows(color: str) -> dict[str, str]:
    """Chevron images for the combo and spin boxes (a style sheet can only point at files)."""
    folder = Path(tempfile.gettempdir()) / f"waddlemail-theme-{os.getuid() if hasattr(os, 'getuid') else 0}"
    folder.mkdir(exist_ok=True)
    out = {}
    for name, d in (("up", "M2 8l4-4 4 4"), ("down", "M2 4l4 4 4-4")):
        path = folder / f"{name}-{color.lstrip('#')}.svg"
        if not path.exists():
            path.write_text(
                "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12' fill='none' "
                f"stroke='{color}' stroke-width='1.8' stroke-linecap='round' "
                f"stroke-linejoin='round'><path d='{d}'/></svg>")
        out[name] = path.as_posix()
    return out


def stylesheet(dark: bool, accent: str = "blue") -> str:
    t = tokens(dark, accent)
    r = RADIUS
    sheet = """
QMainWindow, QDialog {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 @g1, stop:0.55 @g2, stop:1 @g3);
}
QWidget { selection-background-color: @accent; selection-color: @on_accent; }

/* Panels: the lists, trees, editors. The viewport is left alone so custom row painting
   keeps working; the frame carries the glass edge and the rounding. */
QAbstractScrollArea {
    background: @base; border: 1px solid @line; border-radius: @rpx;
}
QTextEdit, QPlainTextEdit { padding: 4px; }
QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { width: 6px; }
QSplitter::handle:vertical { height: 6px; }

QMenuBar { background: transparent; padding: 3px 6px; }
QMenuBar::item { padding: 5px 11px; border-radius: 8px; background: transparent; }
QMenuBar::item:selected, QMenuBar::item:pressed { background: @hover; }
QMenu {
    background: @menu; border: 1px solid @line; border-radius: @rpx; padding: 6px;
}
QMenu::item { padding: 6px 26px 6px 14px; border-radius: 7px; margin: 1px 0; }
QMenu::item:selected { background: @accent; color: @on_accent; }
QMenu::item:disabled { color: @disabled; background: transparent; }
QMenu::separator { height: 1px; background: @line; margin: 5px 8px; }

QToolBar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @glass_hi, stop:1 @glass_lo);
    border: 1px solid @edge; border-radius: @rpx; margin: 4px 6px 2px 6px; padding: 3px; spacing: 2px;
}
QToolBar::separator { width: 1px; background: @line; margin: 5px 4px; }
QToolButton {
    background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 4px 7px;
}
QToolButton:hover { background: @hover; border-color: @line; }
QToolButton:pressed, QToolButton:checked { background: @press; }
QToolButton:disabled { color: @disabled; }
QToolButton::menu-indicator { image: none; width: 0; }

QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @glass_hi, stop:1 @glass_lo);
    border: 1px solid @line; border-top-color: @edge; border-radius: 9px;
    padding: 6px 16px; min-height: 18px;
}
QPushButton:hover { background: @hover; border-color: @accent; }
QPushButton:pressed { background: @press; }
QPushButton:default {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @accent, stop:1 @accent2);
    color: @on_accent; border-color: @accent2;
}
QPushButton:default:hover { background: @accent; }
QPushButton:disabled { color: @disabled; background: transparent; }

QLineEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit, QDateTimeEdit, QComboBox {
    background: @field; border: 1px solid @line; border-radius: 9px; padding: 5px 9px;
    min-height: 18px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTimeEdit:focus,
QDateTimeEdit:focus, QComboBox:focus { border: 1px solid @accent; }
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled { color: @disabled; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url(@down); width: 10px; height: 10px; }
QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit, QDateTimeEdit { padding-right: 22px; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button,
QDateEdit::up-button, QTimeEdit::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 20px; border: none;
    background: transparent; margin: 3px 3px 0 0;
}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button,
QDateEdit::down-button, QTimeEdit::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 20px; border: none;
    background: transparent; margin: 0 3px 3px 0;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateTimeEdit::up-arrow,
QDateEdit::up-arrow, QTimeEdit::up-arrow { image: url(@up); width: 8px; height: 8px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateTimeEdit::down-arrow,
QDateEdit::down-arrow, QTimeEdit::down-arrow { image: url(@down); width: 8px; height: 8px; }
QComboBox QAbstractItemView {
    background: @menu; border: 1px solid @line; border-radius: 8px; padding: 4px;
    selection-background-color: @accent; selection-color: @on_accent; outline: none;
}

QTabWidget::pane {
    border: 1px solid @line; border-radius: @rpx; top: -1px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @glass_hi, stop:1 @glass_lo);
}
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; padding: 6px 14px; margin: 2px 2px 4px 2px;
    border: 1px solid transparent; border-radius: 9px;
}
QTabBar::tab:hover { background: @hover; }
QTabBar::tab:selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @glass_hi, stop:1 @glass_lo);
    border: 1px solid @edge; border-bottom-color: @line;
}

QHeaderView { background: transparent; }
QHeaderView::section {
    background: transparent; border: none; border-bottom: 1px solid @line;
    padding: 5px 8px; color: @dim;
}

QGroupBox {
    border: 1px solid @line; border-radius: @rpx; margin-top: 12px; padding: 10px;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 @glass_lo, stop:1 transparent);
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; color: @dim; }

QCheckBox, QRadioButton { spacing: 8px; }

QStatusBar { background: transparent; }
QStatusBar::item { border: none; }
QProgressBar {
    background: @field; border: 1px solid @line; border-radius: 7px; text-align: center; min-height: 12px;
}
QProgressBar::chunk { background: @accent; border-radius: 6px; }

QScrollBar:vertical { background: transparent; width: 12px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 2px; }
QScrollBar::handle { background: @scroll; border-radius: 4px; min-height: 28px; min-width: 28px; }
QScrollBar::handle:hover { background: @scroll_hover; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; background: none; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QToolTip {
    background: @tip; color: @tip_text; border: none; border-radius: 8px; padding: 5px 9px;
}
"""
    out = sheet.replace("@rpx", f"{r}px")
    for name, path in _arrows(t["dim"]).items():
        out = out.replace("@" + name, path)
    for key in sorted(t, key=len, reverse=True):  # longest first: @accent2 before @accent
        out = out.replace("@" + key, t[key])
    return out


_applied: tuple | None = None  # (dark?, accent) of the theme now on the application
listeners: list = []  # called (no arguments) when a theme replaces another while running


def apply(mode: str, accent: str = "blue") -> bool:
    """Put the theme on the whole application; safe to call again when the setting changes.
    Returns whether it changed something and calls the listeners then, so what was drawn in
    the old colours can be drawn again (see MainWindow._retheme)."""
    global _applied
    app = QApplication.instance()
    dark = is_dark(mode)
    if accent not in ACCENTS:
        accent = "blue"
    if (dark, accent) == _applied:
        return False
    changed = _applied is not None
    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")  # the palette and sheet are drawn on a style that honours both
    app.setPalette(palette(dark, accent))
    app.setStyleSheet(stylesheet(dark, accent))
    _applied = (dark, accent)
    if changed:
        for fn in list(listeners):
            fn()
    return changed


def follow_system(get_mode, get_accent=lambda: "blue") -> None:
    """Re-apply when the desktop flips between light and dark (only matters for "system")."""
    def changed(*_):
        if get_mode() == "system":
            apply("system", get_accent())
    QGuiApplication.styleHints().colorSchemeChanged.connect(changed)
