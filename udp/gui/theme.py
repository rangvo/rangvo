"""Skins (colour palettes) + the style sheet built from them + the icon helper.

Phase 46: the "Paper" skin (cream pages, a dark side bar, terracotta accent – made for reading), side-bar tokens
(NAV_*) so a skin can give the main navigation its own colours, and the styles of the Library home (cards, pill
buttons, serif headings – Georgia / Cambria, fonts every Windows PC already has).

Phase 67 – the look made calmer and more modern: the **"Clean"** skin (the default – crisp white panels on a cool
light grey, one deep-indigo accent; contrast checked: text 14:1, muted text 5.4:1, white on the accent 6.3:1), the
**Inter** typeface bundled with the app (OFL; Segoe UI where a character isn't in it), one icon family everywhere –
**Lucide** (ISC; the same 2 px line for every icon, drawn from its icon font – `LUCIDE` maps the app's icon names to
it; a name it doesn't have falls back to Material Design), and more room: bigger paddings on buttons, fields and
lists. CANVAS is the colour around a document page."""
from __future__ import annotations

import contextlib

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QComboBox, QStyledItemDelegate

# ---------------------------------------------------------------- skins
# Each skin is a palette; the style sheet below is built from it. The skin is chosen before any
# window is created (Settings → General → Skin), so every page picks it up.
SKINS: dict[str, dict[str, str]] = {
    # Phase 141 – neutral greys, no colour cast; the main button is near-black on light and near-white on dark (as
    # Vercel's Geist, Linear and GitLab do in 2026). ACCENT is a hair off TEXT on purpose: icons and reskin_styles
    # find a token by its value. Measured in tests/test_phase141.py.
    "Clean": dict(ACCENT="#1b1b1b", ACCENT_2="#3a3a39", ON_ACCENT="#fefefe", BG="#f6f6f5", PANEL="#ffffff",
                  PANEL_2="#f2f2f0", BORDER="#e4e4e2", TEXT="#1c1c1c", MUTED="#62625f", ALT="#fafaf9", SELECT="#e9e9e7",
                  SELECT_2="#e0e0dd", SEL_TEXT="#1d1d1d", INDICATOR="#8a8a87", DISABLED="#a2a29f", BAR="#c6c6c3",
                  NAV_BG="#f5f5f4", NAV_TEXT="#1c1c1c", NAV_MUTED="#62625f", NAV_SELECT="#e8e8e6",
                  NAV_SEL_TEXT="#1c1c1c", NAV_HOVER="#eeeeec", NAV_BORDER="#e4e4e2", CANVAS="#ebebea",
                  MARK="#1f6feb", OK="#1b7f4d", WARN="#8f5b00", ERR="#c4302b",
                  MEDIA_BG="#ececec", MEDIA_PANEL="#fbfbfb", MEDIA_PANEL_2="#f3f3f3", MEDIA_BORDER="#d9d9d9"),
    "Dark": dict(ACCENT="#ededed", ACCENT_2="#fdfdfd", ON_ACCENT="#171717", BG="#161616", PANEL="#1f1f1f",
                 PANEL_2="#282828", BORDER="#333333", TEXT="#ececec", MUTED="#a3a3a3", ALT="#1c1c1c", SELECT="#2e2e2e",
                 SELECT_2="#3a3a3a", SEL_TEXT="#ffffff", INDICATOR="#7c7c7c", DISABLED="#6e6e6e", BAR="#555555",
                 NAV_BG="#131313", NAV_TEXT="#e6e6e6", NAV_MUTED="#9d9d9d", NAV_SELECT="#2d2d2d",
                 NAV_SEL_TEXT="#fefefe", NAV_HOVER="#212121", NAV_BORDER="#262626", CANVAS="#101010",
                 MARK="#3b82f6", OK="#34c38f", WARN="#f1b44c", ERR="#f46a6a",
                 MEDIA_BG="#151515", MEDIA_PANEL="#1e1e1e", MEDIA_PANEL_2="#272727", MEDIA_BORDER="#343434"),
    # Phase 46 – contrast checked (WCAG AA): text 13:1, muted 5:1, white on accent 5.4:1, side bar 10.8:1
    "Paper": dict(ACCENT="#a8502f", ACCENT_2="#944325", BG="#f4efe6", PANEL="#fbf8f2", PANEL_2="#efe7da",
                  BORDER="#e0d5c4", TEXT="#2b2620", MUTED="#6f6456", ALT="#f7f2ea", SELECT="#f0dccf",
                  SELECT_2="#ead2c2", SEL_TEXT="#3a1d10", INDICATOR="#8b7f6e", DISABLED="#b0a594",
                  NAV_BG="#2c2f33", NAV_TEXT="#ece6dc", NAV_MUTED="#a29c92", NAV_SELECT="#a8502f",
                  NAV_SEL_TEXT="#ffffff", NAV_HOVER="#383c41", NAV_BORDER="#2c2f33", TITLE_FONT="SERIF",
                  ON_ACCENT="#fefefe", BAR="#dba98f", MARK="#a8502f", OK="#1b7f4d", WARN="#8f5b00", ERR="#b92d28",
                  MEDIA_BG="#ececec", MEDIA_PANEL="#fbfbfb", MEDIA_PANEL_2="#f3f3f3", MEDIA_BORDER="#d9d9d9"),
}
SERIF = "'Georgia', 'Cambria', 'Times New Roman', serif"
SANS = "'Inter', 'Segoe UI', sans-serif"
SKIN = "Clean"
ACCENT = ACCENT_2 = BG = PANEL = PANEL_2 = BORDER = TEXT = MUTED = ALT = SELECT = SELECT_2 = SEL_TEXT = ""
INDICATOR = DISABLED = CANVAS = ON_ACCENT = BAR = MARK = MEDIA_BG = MEDIA_PANEL = MEDIA_PANEL_2 = MEDIA_BORDER = ""
NAV_BG = NAV_TEXT = NAV_MUTED = NAV_SELECT = NAV_SEL_TEXT = NAV_HOVER = NAV_BORDER = TITLE_FONT = ""
OK = "#34c38f"
WARN = "#f1b44c"
ERR = "#f46a6a"


# Phase 88: three skins kept (the owner: "remove unwanted skins that does not have professional values … keep clean,
# dark and paper"); a skin chosen before goes to the nearest one kept
RETIRED = {"Light": "Clean", "Midnight blue": "Dark", "AMOLED black": "Dark", "Graphite green": "Dark",
           "Sunset": "Dark"}


def set_skin(name: str) -> str:
    """Switch the palette (call before creating windows; apply() refreshes an open app)."""
    global SKIN
    name = RETIRED.get(name, name)
    SKIN = name if name in SKINS else "Clean"
    pal = SKINS[SKIN]
    globals().update(pal)
    globals()["CANVAS"] = pal.get("CANVAS", pal["PANEL_2"])
    # side bar: its own colours where the skin says so (Paper), else the page colours as before
    globals().update(NAV_BG=pal.get("NAV_BG", pal["PANEL"]), NAV_TEXT=pal.get("NAV_TEXT", pal["TEXT"]),
                     NAV_MUTED=pal.get("NAV_MUTED", pal["MUTED"]), NAV_SELECT=pal.get("NAV_SELECT", pal["SELECT"]),
                     NAV_SEL_TEXT=pal.get("NAV_SEL_TEXT", pal["SEL_TEXT"]),
                     NAV_HOVER=pal.get("NAV_HOVER", pal["PANEL_2"]), NAV_BORDER=pal.get("NAV_BORDER", pal["BORDER"]),
                     TITLE_FONT=SERIF if pal.get("TITLE_FONT") == "SERIF" else SANS)
    globals()["SLIDER_RING"] = _mix(pal["BORDER"], pal["MUTED"], 0.3)    # (Phase 94: a slider's round handle)
    globals()["BG_IS_LIGHT"] = QColor(pal["BG"]).lightness() > 128
    STATUS_COLORS.update({"downloading": ACCENT, "processing": ACCENT_2, "running": ACCENT,
                          "queued": MUTED, "canceled": MUTED, "completed": OK, "failed": ERR, "paused": WARN})
    return SKIN


STATUS_COLORS = {
    "downloading": ACCENT,
    "processing": ACCENT_2,
    "completed": OK,
    "failed": ERR,
    "paused": WARN,
    "queued": MUTED,
    "running": ACCENT,
    "canceled": MUTED,
}

def _mix(a: str, b: str, t: float) -> str:
    """#rrggbb between a (t = 0) and b (t = 1)."""
    try:
        ca, cb = QColor(a), QColor(b)
        return QColor(round(ca.red() + (cb.red() - ca.red()) * t), round(ca.green() + (cb.green() - ca.green()) * t),
                      round(ca.blue() + (cb.blue() - ca.blue()) * t)).name()
    except Exception:  # noqa: BLE001
        return a


SLIDER_RING = ""
BG_IS_LIGHT = True


def build_qss() -> str:
    return f"""
* {{ font-family: 'Inter', 'Segoe UI', sans-serif; font-size: 10pt; }}
QMainWindow, QDialog {{ background: {BG}; color: {TEXT}; }}
QWidget {{ color: {TEXT}; }}
QToolBar {{ background: {PANEL}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px; spacing: 2px; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 6px 9px; color: {TEXT}; }}
QToolButton:hover {{ background: {PANEL_2}; border-color: {BORDER}; }}
QToolButton:pressed, QToolButton:checked {{ background: {BORDER}; }}
QTabWidget::pane {{ border: none; background: {BG}; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 8px 18px; border: none; border-bottom: 2px solid transparent; font-weight: 600; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTableView, QTreeView, QListWidget, QListView {{ background: {PANEL}; alternate-background-color: {ALT}; border: 1px solid {BORDER};
    border-radius: 8px; gridline-color: {BORDER}; selection-background-color: {SELECT_2}; selection-color: {SEL_TEXT}; outline: 0; }}
QHeaderView::section {{ background: {PANEL_2}; color: {MUTED}; padding: 6px; border: none; border-right: 1px solid {BORDER}; font-weight: 600; }}
QTableView::item {{ padding: 4px; }}
QListWidget#sidebar {{ background: {PANEL}; border: none; border-right: 1px solid {BORDER}; border-radius: 0; padding-top: 6px; }}
QListWidget#sidebar::item {{ padding: 7px 12px; border-radius: 6px; margin: 1px 6px; }}
QListWidget#sidebar::item:selected {{ background: {SELECT}; color: {SEL_TEXT}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTimeEdit {{ background: {PANEL_2}; border: 1px solid {BORDER};
    border-radius: 8px; padding: 6px 10px; selection-background-color: {ACCENT}; selection-color: {ON_ACCENT}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox {{ combobox-popup: 0; }}   /* Phase 99: the list drops down under the box (not over it, up past the window) */
QComboBox QAbstractItemView {{ padding: 4px; border: 1px solid {BORDER}; border-radius: 8px; background: {PANEL}; outline: 0; }}
QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 0 8px; border-radius: 5px; color: {TEXT}; }}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{ background: {SELECT}; color: {SEL_TEXT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url(@DOWN@); width: 12px; height: 12px; margin-right: 6px; }}
QSpinBox, QDoubleSpinBox, QTimeEdit {{ padding-right: 22px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QTimeEdit::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button, QTimeEdit::down-button {{
    subcontrol-origin: border; width: 20px; border: none; background: transparent; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QTimeEdit::up-button {{ subcontrol-position: top right; }}
QSpinBox::down-button, QDoubleSpinBox::down-button, QTimeEdit::down-button {{ subcontrol-position: bottom right; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QTimeEdit::up-arrow {{ image: url(@UP@); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QTimeEdit::down-arrow {{ image: url(@DOWN@); width: 10px; height: 10px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {INDICATOR};
    background: {PANEL_2}; }}
QCheckBox::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url(@CHECK@); }}
QRadioButton::indicator:checked {{ border: 1px solid {ACCENT}; background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,
    fx:0.5, fy:0.5, stop:0 {ACCENT}, stop:0.45 {ACCENT}, stop:0.55 {PANEL_2}, stop:1 {PANEL_2}); }}
QTableWidget::indicator {{ width: 16px; height: 16px; border: 1px solid {INDICATOR}; border-radius: 4px; background: {PANEL_2}; }}
QTableWidget::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url(@CHECK@); }}
QListView::indicator, QTreeView::indicator {{ width: 12px; height: 12px; border: 1px solid {INDICATOR}; border-radius: 3px; background: {PANEL_2}; }}
QListView::indicator:checked, QTreeView::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url(@CHECK@); }}
QPushButton {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 7px 16px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {SELECT_2}; }}
QPushButton:disabled {{ color: {DISABLED}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QRadioButton:disabled, QCheckBox:disabled {{ color: {DISABLED}; }}   /* Phase 101: a box that doesn't apply looks it */
QPushButton#primary {{ background: {ACCENT}; border: none; color: {ON_ACCENT}; font-weight: 600; }}
QPushButton#primary:hover, QPushButton#primary:pressed {{ background: {ACCENT_2}; }}
QPushButton#primary:disabled {{ background: {PANEL_2}; border: 1px solid {BORDER}; color: {DISABLED}; }}
QPushButton#danger {{ color: {ERR}; }}
QProgressBar {{ background: {PANEL_2}; border: none; border-radius: 5px; text-align: center; height: 14px; color: {TEXT}; }}
QProgressBar::chunk {{ border-radius: 5px; background: {BAR}; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 8px; margin-top: 12px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QMenu {{ background: {PANEL_2}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: {SELECT_2}; color: {SEL_TEXT}; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QToolButton#more::menu-indicator {{ image: none; width: 0px; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 5px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QSlider:horizontal {{ min-height: 22px; }}
QSlider:vertical {{ min-width: 22px; }}
QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {BORDER}; }}
QSlider::groove:vertical {{ width: 4px; border-radius: 2px; background: {BORDER}; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::add-page:horizontal {{ background: {BORDER}; border-radius: 2px; }}
QSlider::add-page:vertical {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::sub-page:vertical {{ background: {BORDER}; border-radius: 2px; }}
QSlider::handle:horizontal {{ image: url(@KNOB@); width: 22px; height: 22px; margin: -9px -3px; background: transparent; border: none; }}
QSlider::handle:vertical {{ image: url(@KNOB@); width: 22px; height: 22px; margin: -3px -9px; background: transparent; border: none; }}
QSlider::handle:horizontal:hover, QSlider::handle:vertical:hover {{ image: url(@KNOB_HOVER@); }}
QSlider::handle:horizontal:pressed, QSlider::handle:vertical:pressed {{ image: url(@KNOB_DOWN@); }}
QSlider::sub-page:horizontal:disabled, QSlider::add-page:vertical:disabled {{ background: {MUTED}; }}
QSlider::handle:horizontal:disabled, QSlider::handle:vertical:disabled {{ image: url(@KNOB_OFF@); }}
QLabel#hint {{ color: {MUTED}; }}
QToolButton#chip {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 13px; min-height: 20px; padding: 3px 10px; color: {MUTED}; }}   /* Phase 141: a radius over half the height is ignored – they were square */
QToolButton#chip:checked {{ background: {SELECT}; border-color: {ACCENT}; color: {SEL_TEXT}; }}
QToolButton#chip:hover {{ border-color: {ACCENT}; }}
QListWidget#mainNav {{ background: {NAV_BG}; border: none; border-right: 1px solid {NAV_BORDER}; border-radius: 0; padding: 8px 6px; outline: 0; }}
QListWidget#mainNav::item {{ padding: 9px 12px; border-radius: 8px; margin: 1px 2px; color: {NAV_TEXT}; }}
QListWidget#mainNav::item:selected {{ background: {NAV_SELECT}; color: {NAV_SEL_TEXT}; }}
QListWidget#mainNav::item:hover:!selected {{ background: {NAV_HOVER}; }}
QWidget#navFrame {{ background: {NAV_BG}; border-right: 1px solid {NAV_BORDER}; }}
QWidget#brand, QFrame#navFoot {{ background: {NAV_BG}; border-right: 1px solid {NAV_BORDER}; }}
QLabel#brandName {{ font-size: 14pt; font-weight: 700; color: {NAV_TEXT}; background: transparent; }}
QWidget#navFrame QLabel, QWidget#navFrame QToolButton {{ color: {NAV_TEXT}; }}
QWidget#navFrame QToolButton:hover {{ background: {NAV_HOVER}; border-color: {NAV_HOVER}; }}
QListWidget#nav {{ background: {PANEL}; border: none; border-right: 1px solid {BORDER}; border-radius: 0; padding: 8px 6px; outline: 0; }}
QListWidget#nav::item {{ padding: 9px 12px; border-radius: 8px; margin: 1px 2px; color: {TEXT}; }}
QListWidget#nav::item:selected {{ background: {SELECT}; color: {SEL_TEXT}; }}
QListWidget#nav::item:hover:!selected {{ background: {PANEL_2}; }}
QListWidget#toolList {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; padding: 8px; outline: 0; }}
QListWidget#toolList::item {{ padding: 8px 10px; border-radius: 8px; margin: 1px 0; }}
QTreeWidget#toolNav {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; padding: 10px 8px; outline: 0; }}
QTreeWidget#toolNav::item {{ padding: 7px 10px; border-radius: 8px; margin: 1px 0; color: {TEXT}; }}
QTreeWidget#toolNav::item:selected {{ background: {SELECT}; color: {SEL_TEXT}; }}
QTreeWidget#toolNav::item:hover:!selected {{ background: {PANEL_2}; }}
QTreeWidget#toolNav::branch {{ background: transparent; border: none; image: none; }}
QFrame#docBar {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#docBar QToolButton {{ padding: 6px 10px; }}
QFrame#docBar QToolButton:checked {{ background: {SELECT}; color: {SEL_TEXT}; border-color: {SELECT}; }}
QScrollArea#docArea, QWidget#docCanvas {{ background: {CANVAS}; border: none; border-radius: 12px; }}
QLineEdit#pathField {{ background: transparent; border: 1px solid transparent; color: {MUTED}; padding: 6px 4px; }}
QLineEdit#pathField:hover, QLineEdit#pathField:focus {{ border-color: {BORDER}; background: {PANEL}; color: {TEXT}; }}
QFrame#headBar {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; }}
QLabel#emptyTitle {{ font-size: 13pt; font-weight: 600; }}
QScrollArea {{ border: none; }}
QToolButton#tight {{ padding: 4px 5px; }}
QFrame#card[shown="true"] {{ border: 1px solid {ACCENT}; }}
QLabel#warn {{ color: {WARN}; }}
QLabel#sideFind {{ background: {NAV_HOVER}; color: {NAV_MUTED}; border: 1px solid {NAV_BORDER}; border-radius: 8px;
    padding: 7px 10px 7px 32px; }}
QLabel#sideFind:hover {{ border-color: {ACCENT}; }}
QToolButton#fixButton {{ border: 1px solid {BORDER}; background: {BG}; padding: 6px 8px; text-align: left; }}
QToolButton#fixButton:hover {{ border-color: {ACCENT}; }}
QToolButton#fixButton:checked {{ background: {SELECT}; color: {SEL_TEXT}; border-color: {ACCENT}; }}
QToolButton#fixButton:disabled {{ color: {MUTED}; background: transparent; }}
QToolButton#fixButton[popupMode="1"] {{ padding-right: 18px; }}
QToolButton#fixButton::menu-button {{ border: none; border-left: 1px solid {BORDER}; width: 16px; }}
QTabWidget#sideTabs QTabBar::tab {{ padding: 7px 7px; }}
QListWidget#toolList::item:selected {{ background: {SELECT}; color: {SEL_TEXT}; }}
QListWidget#pageList::item {{ border: 2px solid transparent; border-radius: 6px; padding: 2px; margin: 0 5px; }}
QListWidget#pageList::item:selected {{ background: {SELECT}; border: 2px solid {ACCENT}; color: {SEL_TEXT}; }}
QListWidget#pageList::item:hover:!selected {{ border: 2px solid {PANEL_2}; }}
QListWidget#toolList::item:hover:!selected {{ background: {PANEL_2}; }}
QLabel#pageTitle {{ font-family: {TITLE_FONT}; font-size: 15pt; font-weight: 600; }}
QLabel#pageSub {{ color: {MUTED}; }}
QToolBar#pageBar {{ background: transparent; border: none; padding: 0; }}
QLabel#title {{ font-size: 15pt; font-weight: 700; }}
QFrame#card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QToolTip {{ background: {PANEL_2}; color: {TEXT}; border: 1px solid {BORDER}; }}
QFrame#homeCard {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 16px; }}
QFrame#heroCard {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 16px; }}
QFrame#statTile {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 12px; }}
QLabel#homeHello {{ font-family: {SERIF}; font-size: 25pt; }}
QLabel#homeH2 {{ font-family: {SERIF}; font-size: 16pt; }}
QLabel#bookTitle {{ font-family: {SERIF}; font-size: 21pt; }}
QLabel#bookTitleBig {{ font-family: {SERIF}; font-size: 26pt; }}
QLabel#statBig {{ font-size: 16pt; font-weight: 600; }}
QLabel#kicker {{ color: {MUTED}; font-size: 9pt; font-weight: 600; }}
QLabel#factLabel {{ font-weight: 600; }}
QLabel#chip {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 9px; padding: 1px 8px; color: {MUTED};
    font-size: 8.5pt; }}
QPushButton#inkPill {{ background: {TEXT}; color: {BG}; border: none; border-radius: 15px; padding: 8px 22px; min-height: 18px; font-weight: 600; }}
QPushButton#inkPill:hover {{ background: {ACCENT}; color: {ON_ACCENT}; }}
QPushButton#accentPill {{ background: {ACCENT}; color: {ON_ACCENT}; border: none; border-radius: 15px; padding: 8px 22px; min-height: 18px; font-weight: 600; }}
QPushButton#accentPill:hover {{ background: {ACCENT_2}; }}
QPushButton#linkButton {{ background: transparent; border: none; color: {ACCENT}; padding: 2px 4px; text-decoration: underline; }}
QPushButton#linkButton:hover {{ text-decoration: underline; }}
QToolButton#roundTool {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 17px; padding: 7px; }}
QToolButton#roundTool:hover {{ border-color: {ACCENT}; }}
QProgressBar#thinBar {{ background: {BORDER}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar#thinBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QListWidget#shelfRow {{ background: transparent; border: none; }}
QToolButton#rowArrow {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 17px; padding: 0; }}
QToolButton#rowArrow:hover {{ background: {PANEL_2}; border-color: {ACCENT}; }}
QListWidget#shelfRow::item {{ border-radius: 8px; padding: 4px; }}
QListWidget#shelfRow::item:hover {{ background: {PANEL_2}; }}
QListWidget#shelfRow::item:selected {{ background: {SELECT}; color: {SEL_TEXT}; }}
QScrollArea#homeScroll, QWidget#homeBody {{ background: {BG}; border: none; }}
QTextBrowser#readingBody {{ font-family: {SERIF}; font-size: 12pt; background: {PANEL}; border: 1px solid {BORDER};
    border-radius: 12px; padding: 14px 22px; }}
QFrame#worldRow {{ background: transparent; border-radius: 10px; }}
QFrame#worldRow:hover {{ background: {PANEL_2}; }}
QFrame#readerBar {{ background: {PANEL}; border: none; border-bottom: 1px solid {BORDER}; }}
QLabel#readerTitle {{ font-family: {SERIF}; font-size: 11.5pt; }}
QFrame#wsBar {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 10px; }}
QToolButton#wsButton {{ border: none; border-radius: 7px; padding: 5px 12px; color: {MUTED}; font-weight: 600; }}
QToolButton#wsButton:hover {{ color: {TEXT}; background: transparent; }}
QToolButton#wsButton:checked {{ background: {PANEL}; color: {TEXT}; border: 1px solid {BORDER}; }}
QToolButton#projectMenu {{ font-weight: 600; padding: 5px 10px; }}
QToolButton#projectMenu::menu-indicator {{ image: url(@DOWN@); width: 10px; height: 10px; subcontrol-position: right center; }}
QToolButton#projectMenu {{ padding-right: 22px; }}
QFrame#libRail {{ background: {PANEL_2}; border-right: 1px solid {BORDER}; }}
QToolButton#libButton {{ border-radius: 8px; padding: 0; }}
QToolButton#libButton:checked {{ background: {SELECT}; border-color: {SELECT}; }}
QFrame#libPage {{ background: {PANEL}; border: none; }}
QListWidget#libList {{ border: none; background: transparent; }}
QListWidget#libList::item {{ padding: 6px 6px; border-radius: 6px; }}
QListWidget#libList::item:hover:!selected {{ background: {PANEL_2}; }}
QDoubleSpinBox#slideNumber {{ border-radius: 6px; padding: 2px 5px; }}   /* 30 Dec 2026: the number of a slider – low and narrow */
QLabel#sectionTitle {{ font-weight: 600; }}
QToolButton#sectionHead {{ border: none; background: transparent; padding: 7px 2px; font-weight: 600; text-align: left; }}
QToolButton#sectionHead:hover {{ color: {ACCENT}; background: transparent; }}
QToolButton#sectionHead:checked {{ background: transparent; }}
QFrame#sectionLine {{ background: {BORDER}; border: none; }}
QFrame#sectionBody {{ background: transparent; border: none; }}
QToolButton#linkButton {{ border: none; background: transparent; color: {ACCENT}; padding: 2px 4px; font-weight: 600; text-decoration: underline; }}
QToolButton#linkButton::menu-indicator {{ image: none; width: 0px; }}
QLabel#badge {{ background: {SELECT}; color: {SEL_TEXT}; border-radius: 8px; padding: 1px 7px; font-size: 8.5pt; }}
QPushButton#onClipName {{ background: transparent; border: none; text-align: left; padding: 3px 2px; }}
QPushButton#onClipName:hover {{ color: {ACCENT}; }}
QPushButton#onClipName[off="true"] {{ color: {MUTED}; text-decoration: line-through; }}
QToolButton#stripClip {{ border: 2px solid transparent; border-radius: 6px; padding: 1px; }}
QToolButton#stripClip:checked {{ border-color: {ACCENT}; background: transparent; }}
QToolButton#styleCard {{ background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 9px; padding: 6px 8px; text-align: left; }}
QToolButton#styleCard:hover {{ border-color: {ACCENT}; }}
QToolButton#styleCard:checked {{ background: {SELECT}; border-color: {ACCENT}; color: {SEL_TEXT}; }}
QPushButton#toolRow {{ background: transparent; border: 1px solid transparent; text-align: left; padding: 6px 8px; }}
QPushButton#toolRow:hover {{ background: {PANEL_2}; border-color: {BORDER}; }}
QFrame#wsDock {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QWidget#inspector {{ background: transparent; }}
QTabBar#headTabs::tab {{ padding: 6px 14px; margin-right: 2px; }}
QTabBar#pdfTabs::tab {{ background: transparent; color: {MUTED}; font-weight: 500; padding: 7px 6px 7px 10px; margin-right: 3px; border: 1px solid transparent; border-bottom: none; border-top-left-radius: 9px; border-top-right-radius: 9px; min-width: 130px; }}
QTabBar#pdfTabs::tab:selected {{ background: {PANEL}; color: {TEXT}; border-color: {BORDER}; font-weight: 600; }}
QTabBar#pdfTabs::tab:hover:!selected {{ background: {PANEL_2}; color: {TEXT}; }}
QToolButton#tabClose {{ border: none; border-radius: 4px; padding: 1px; background: transparent; }}
QToolButton#tabClose:hover {{ background: {PANEL_2}; }}
QToolButton#tabsMore::menu-indicator {{ image: none; width: 0px; }}
QToolButton#playMain {{ background: {ACCENT}; border: 1px solid {ACCENT}; border-radius: 16px; padding: 0px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px; }}
QToolButton#playMain:hover {{ background: {ACCENT_2}; }}
QPushButton#plainMenu::menu-indicator {{ image: none; width: 0px; }}
QFrame#infoBar {{ background: {SELECT}; border: none; border-bottom: 1px solid {BORDER}; }}
QFrame#infoBar QLabel {{ color: {SEL_TEXT}; background: transparent; }}
/* Phase 141: around a video or photo a pure grey (R = G = B) in every skin – a tint there shifts how colours look */
QWidget#mediaRoom {{ background: {MEDIA_BG}; }}
QWidget#mediaRoom QFrame#wsDock, QWidget#mediaRoom QFrame#card {{ background: {MEDIA_PANEL}; border-color: {MEDIA_BORDER}; }}
QWidget#mediaRoom QFrame#wsBar {{ background: {MEDIA_PANEL_2}; border-color: {MEDIA_BORDER}; }}
QWidget#mediaRoom QPushButton, QWidget#mediaRoom QComboBox, QWidget#mediaRoom QSpinBox, QWidget#mediaRoom QDoubleSpinBox,
QWidget#mediaRoom QLineEdit {{ background: {MEDIA_PANEL_2}; border-color: {MEDIA_BORDER}; }}
QWidget#mediaRoom QPushButton#primary {{ background: {ACCENT}; }}
QWidget#mediaRoom QPushButton#primary:disabled {{ background: {MEDIA_PANEL_2}; }}
QWidget#mediaRoom QPushButton#linkButton, QWidget#mediaRoom QPushButton#onClipName {{ background: transparent; border: none; }}
QWidget#mediaRoom QToolButton:checked, QWidget#mediaRoom QToolButton:pressed {{ background: {MEDIA_BORDER}; border-color: {MEDIA_BORDER}; }}
QWidget#mediaRoom QFrame#libRail {{ background: {MEDIA_PANEL_2}; border-color: {MEDIA_BORDER}; }}
QWidget#mediaRoom QFrame#libPage {{ background: {MEDIA_PANEL}; }}
QWidget#mediaRoom QScrollBar::handle {{ background: {MEDIA_BORDER}; }}
QWidget#mediaRoom QScrollArea, QWidget#mediaRoom QScrollArea > QWidget#qt_scrollarea_viewport,
QWidget#mediaRoom QScrollArea > QWidget#qt_scrollarea_viewport > QWidget {{ background: {MEDIA_BG}; }}
QWidget#mediaRoom QListWidget {{ background: {MEDIA_PANEL}; border-color: {MEDIA_BORDER}; }}
QLabel[room="true"] {{ background: {MEDIA_BG}; border-radius: 8px; }}
QWidget#emptyNote QLabel {{ color: {MUTED}; background: transparent; }}
"""


def _palette_now() -> dict:
    return {k: v for k, v in globals().items() if k.isupper() and isinstance(v, str) and v.startswith("#")
            and len(v) == 7}


def reskin_styles(app: QApplication, old: dict) -> int:
    """Phase 95: widgets that set their own colours (a red warning line, a card) used the skin of the moment they
    were made – each colour of the old skin in their style is replaced by the same colour of the new one.
    Returns how many widgets changed."""
    new = _palette_now()
    order = ("TEXT", "MUTED", "BORDER", "PANEL", "PANEL_2", "BG", "ACCENT", "ACCENT_2", "OK", "ERR", "WARN",
             "SELECT", "SEL_TEXT", "NAV_BG", "NAV_TEXT", "NAV_BORDER", "CANVAS", "ALT", "SELECT_2", "DISABLED")
    swap: dict[str, str] = {}
    for k in order + tuple(sorted(old)):
        o, n = old.get(k), new.get(k)
        if o and n and o.lower() not in swap and o.lower() != n.lower():
            swap[o.lower()] = n
    if not swap:
        return 0
    import re as _re
    pat = _re.compile("|".join(_re.escape(k) for k in sorted(swap, key=len, reverse=True)), _re.I)
    changed = 0
    for w in app.allWidgets():
        css = w.styleSheet()
        if css and pat.search(css):
            w.setStyleSheet(pat.sub(lambda m: swap[m.group(0).lower()], css))
            changed += 1
    return changed


def style_title_bar(w) -> None:
    """Phase 95 (the owner: "a white bar at the top in dark mode"): Windows draws the title bar itself – asked here
    to draw it dark on a dark skin (Windows 10 and 11) and, on Windows 11, in the skin's own colour."""
    import sys
    if sys.platform != "win32" or w is None:
        return
    try:
        import ctypes
        hwnd = int(w.winId())
        dark = ctypes.c_int(0 if BG_IS_LIGHT else 1)
        for attr in (20, 19):                          # DWMWA_USE_IMMERSIVE_DARK_MODE (19 on old Windows 10)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(dark), 4) == 0:
                break

        def ref(c):
            q = QColor(c)
            return ctypes.c_uint(q.red() | (q.green() << 8) | (q.blue() << 16))
        cap, txt = ref(NAV_BG or BG), ref(NAV_TEXT or TEXT)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), 4)   # caption colour (Win 11)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(txt), 4)   # caption text colour
    except Exception:  # noqa: BLE001 – an older Windows: its own title bar, as before
        pass


class _ListDelegate(QStyledItemDelegate):
    """Phase 99: a drop-down's rows in the app's style – and its separator lines (Qt marks them with the
    accessible description "separator")."""

    def _sep(self, index) -> bool:
        return index.data(Qt.AccessibleDescriptionRole) == "separator"

    def paint(self, painter, option, index):
        if self._sep(index):
            y = option.rect.center().y()
            painter.save()
            painter.setPen(QColor(BORDER))
            painter.drawLine(option.rect.left() + 6, y, option.rect.right() - 6, y)
            painter.restore()
            return
        super().paint(painter, option, index)

    def sizeHint(self, option, index):
        sh = super().sizeHint(option, index)
        if self._sep(index):
            sh.setHeight(9)
        return sh


SeparatorDelegate = _ListDelegate          # Phase 102: the same thin lines in other lists (the Library's authors)


class _TitleBars(QObject):
    """Every window and dialog gets the skin's title bar when it is first shown."""

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Polish and isinstance(obj, QComboBox):
            style_list(obj)
            return False
        if e.type() == QEvent.Show and getattr(obj, "isWindow", None) and obj.isWindow() and \
                obj.property("udp_titlebar") != SKIN:
            obj.setProperty("udp_titlebar", SKIN)
            style_title_bar(obj)
        return False


_TITLE_FILTER = None


_APP_FILTERS: list = []          # 106.1: the app-wide event filters (in Python) – stepped aside during a skin change


class _Hub(QObject):
    """106.1 (the owner's freezes.log: "the window didn't answer for 2.4 s" while a page was made): every
    app-wide event filter written in Python is called for EVERY event in the app – paints, mouse moves, the 40,000
    events of building the Video Editor – and there were five of them. Now there is one, installed once, and it
    hands an event only to the filters that asked for that kind (most events stop at one dictionary look-up)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.by_type: dict = {}          # QEvent.Type → [filters], the newest first (Qt's own order)
        self.every: list = []            # filters that asked for every event
        self.aside = False               # Phase 140: stepped aside (building())

    def add(self, obj, types) -> None:
        if types is None:
            self.every.insert(0, obj)
        else:
            for t in types:
                self.by_type.setdefault(t, []).insert(0, obj)

    def drop(self, obj) -> None:
        self.every = [f for f in self.every if f is not obj]
        for t in list(self.by_type):
            left = [f for f in self.by_type[t] if f is not obj]
            if left:
                self.by_type[t] = left
            else:
                del self.by_type[t]

    def eventFilter(self, o, e):
        fs = self.by_type.get(e.type())
        if fs is None and not self.every:
            return False
        for f in (fs or []) + self.every:
            try:
                if f.eventFilter(o, e):
                    return True
            except RuntimeError:                # (its page is gone)
                remove_app_filter(f)
            except Exception:  # noqa: BLE001 – one filter's mistake never stops the others (written to the log)
                import logging
                logging.getLogger("udp").exception("an app-wide event filter failed")
        return False


_HUB: _Hub | None = None


def _hub() -> _Hub | None:
    global _HUB
    app = QApplication.instance()
    if app is None:
        return None
    if _HUB is None:
        _HUB = _Hub(app)
        app.installEventFilter(_HUB)
    return _HUB


def install_app_filter(obj, types=None) -> None:
    """An app-wide event filter: `obj.eventFilter(o, e)` for the event types listed (None: every event – slow,
    avoid). All of them sit behind one hub; a skin change steps it aside (every widget gets a few events while its
    style is redone – seconds in all when Python saw each one)."""
    hub = _hub()
    if hub is None or obj in _APP_FILTERS:
        return
    hub.add(obj, None if types is None else tuple(types))
    _APP_FILTERS.append(obj)


def remove_app_filter(obj) -> None:
    if _HUB is not None:
        _HUB.drop(obj)
    if obj in _APP_FILTERS:
        _APP_FILTERS.remove(obj)


@contextlib.contextmanager
def building():
    """Phase 140: while a hidden page is made, the app-wide listener steps aside (as for a skin change): Qt called it
    45,000 times for the Video Editor alone, a third of the second that took – and nothing in it is on the screen yet.
    Its one job there, the drop-downs' look, is done afterwards: `style_lists`."""
    app, hub = QApplication.instance(), _HUB
    if app is None or hub is None or hub.aside:
        yield
        return
    hub.aside = True
    app.removeEventFilter(hub)
    try:
        yield
    finally:
        hub.aside = False
        app.installEventFilter(hub)


def style_list(box: QComboBox) -> None:
    """Phase 99: a list that drops down uses Qt's plain item painter, which ignores the style sheet (rows squeezed
    together) – every drop-down gets the styled one (not lists that bring their own)."""
    v = box.view()
    if v is not None and v.itemDelegate() is not None and \
            v.itemDelegate().metaObject().className() == "QComboBoxDelegate":
        box.setItemDelegate(_ListDelegate(box))


def style_lists(root) -> None:
    for box in root.findChildren(QComboBox):
        style_list(box)


def apply(app: QApplication, skin: str | None = None) -> None:
    global _TITLE_FILTER
    old = _palette_now() if ACCENT else {}
    if skin or not ACCENT:
        set_skin(skin or SKIN)
    load_fonts()
    # 106.1 (the owner: "changing the skin freezes the app for 6 seconds"): Fusion is set once (setting it again
    # restyled every widget a second time); the windows don't paint while their style is redone; the app-wide
    # filters step aside meanwhile
    if not app.property("udp_fusion"):
        app.setStyle("Fusion")
        app.setProperty("udp_fusion", True)
    tops = [w for w in app.topLevelWidgets() if w.isVisible() and w.updatesEnabled()]
    for w in tops:
        w.setUpdatesEnabled(False)
    hub = _HUB
    if hub is not None:
        app.removeEventFilter(hub)
    try:
        _apply(app, old)
    finally:
        if hub is not None:
            app.installEventFilter(hub)
        for w in tops:
            try:
                w.setUpdatesEnabled(True)
            except RuntimeError:
                pass


def _apply(app: QApplication, old: dict) -> None:
    global _TITLE_FILTER
    pal = QPalette()
    for role, color in [(QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, PANEL),
                        (QPalette.AlternateBase, ALT), (QPalette.Text, TEXT),
                        (QPalette.Button, PANEL_2), (QPalette.ButtonText, TEXT),
                        (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, ON_ACCENT),
                        (QPalette.ToolTipBase, PANEL_2), (QPalette.ToolTipText, TEXT),
                        (QPalette.PlaceholderText, MUTED)]:
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(_qss_with_images())
    if old:
        reskin_styles(app, old)
        _repaint_icon_labels(app)
        for w in app.topLevelWidgets():
            if w.isVisible():
                w.setProperty("udp_titlebar", SKIN)
                style_title_bar(w)
    if _TITLE_FILTER is None:
        _TITLE_FILTER = _TitleBars()
        install_app_filter(_TITLE_FILTER, (QEvent.Polish, QEvent.Show))
        from .table_fit import TableFit  # (Phase 95: every table fits its window)
        _TITLE_FILTER.tables = TableFit(_TITLE_FILTER)
        install_app_filter(_TITLE_FILTER.tables, (QEvent.Show, QEvent.Resize))
        from .press import Press         # (Phase 141: every button moves the same way when pressed)
        _TITLE_FILTER.press = Press(_TITLE_FILTER)
        install_app_filter(_TITLE_FILTER.press, (QEvent.MouseButtonPress,))


def knob_png(target, ring: str, ring_w: float, fill: str, shadow: int = 90, size: int = 22, knob: float = 16.0) -> None:
    """Phase 95: a slider's round handle with a soft shadow – drawn 4× larger and scaled down (smooth edges), saved
    as `target` and `name@2x.png` (sharp on high-resolution screens)."""
    from PIL import Image, ImageDraw, ImageFilter
    for scale, out in ((1, target), (2, target.with_name(target.stem + "@2x.png"))):
        k = 4 * scale
        n = size * k
        img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        c = n / 2
        r = knob * k / 2
        if shadow:
            sh = Image.new("RGBA", (n, n), (0, 0, 0, 0))
            ImageDraw.Draw(sh).ellipse([c - r, c - r + 1.2 * k, c + r, c + r + 1.2 * k], fill=(15, 23, 42, shadow))
            img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(1.5 * k)))
        d = ImageDraw.Draw(img)
        rr = QColor(ring)
        ff = QColor(fill)
        w = ring_w * k
        d.ellipse([c - r, c - r, c + r, c + r], fill=(rr.red(), rr.green(), rr.blue(), 255))
        d.ellipse([c - r + w, c - r + w, c + r - w, c + r - w], fill=(ff.red(), ff.green(), ff.blue(), 255))
        img.resize((size * scale, size * scale), Image.LANCZOS).save(str(out))


def _qss_with_images() -> str:
    """Qt style sheets need image files for arrows/checkmarks: render them once from the icon font."""
    from .. import paths
    folder = paths.data_dir() / "ui"
    folder.mkdir(exist_ok=True)
    tag = SKIN.lower().replace(" ", "_") + "_v141"         # (Phase 141: the neutral skins)
    files = {"@DOWN@": ("chevron-down", MUTED, f"down_{tag}.png"), "@UP@": ("chevron-up", MUTED, f"up_{tag}.png"),
             "@CHECK@": ("check-bold", ON_ACCENT, f"check_{tag}.png")}
    qss = build_qss()
    # Phase 95 (the owner: "add a slight shadow behind the round of the slider – in the Clean skin it is barely
    # visible"): the handle is a picture – a white knob with a soft shadow under it and a fine ring; the ring turns
    # to the accent colour under the pointer and grows while dragged (a style sheet can't draw a shadow)
    knobs = {"@KNOB@": ("knob", SLIDER_RING, 1.0, "#ffffff"), "@KNOB_HOVER@": ("knob_hover", ACCENT, 1.6, "#ffffff"),
             "@KNOB_DOWN@": ("knob_down", ACCENT, 2.4, "#ffffff"), "@KNOB_OFF@": ("knob_off", BORDER, 1.0, PANEL_2)}
    for key, (name, ring, width, fill) in knobs.items():
        fname = f"{name}_{SKIN.lower().replace(' ', '_')}_{ring.lstrip('#')}_v95.png"
        target = folder / fname
        if not target.exists():
            try:
                knob_png(target, ring, width, fill, shadow=0 if name == "knob_off" else (90 if BG_IS_LIGHT else 140))
            except Exception:  # noqa: BLE001
                pass
        qss = qss.replace(key, target.as_posix())
    for key, (name, color, fname) in files.items():
        target = folder / fname
        if not target.exists():
            try:
                icon(name, color).pixmap(32, 32).save(str(target))
            except Exception:  # noqa: BLE001
                pass
        qss = qss.replace(key, target.as_posix())
    return qss


# ---------------------------------------------------------------- icons (Phase 67: Lucide)
# The app names its icons as Material Design does; these are drawn with the Lucide icon of the same meaning.
# Names Lucide has as they are (or without "-outline" / "-variant") need no line here.
LUCIDE: dict[str, str] = {
    "delete": "trash-2", "delete-outline": "trash-2", "delete-forever": "trash-2", "delete-empty": "trash",
    "access-point-network": "radio-tower", "account-multiple-outline": "users",
    "account-question-outline": "user-round-search", "account-voice": "audio-lines", "account-voice-off": "mic-off",
    "alert-outline": "triangle-alert", "align-horizontal-left": "align-horizontal-justify-start",
    "alpha-s-circle-outline": "circle-dot", "application-cog-outline": "app-window",
    "application-outline": "app-window", "arrow-bottom-left": "arrow-down-left",
    "arrow-bottom-right": "arrow-down-right", "arrow-collapse-all": "minimize-2",
    "arrow-collapse-left": "panel-left-close", "arrow-collapse-vertical": "fold-vertical",
    "arrow-down-bold-box-outline": "square-arrow-down", "arrow-expand-all": "maximize-2",
    "arrow-expand-horizontal": "move-horizontal", "arrow-left-bold-box-outline": "square-arrow-left",
    "arrow-top-left": "arrow-up-left", "arrow-top-right": "arrow-up-right", "auto-fix": "wand-sparkles",
    "book-arrow-right-outline": "book-up", "book-open-page-variant": "book-open",
    "book-open-page-variant-outline": "book-open", "book-sync-outline": "refresh-cw",
    "bookmark-remove-outline": "bookmark-x", "call-split": "split", "cast-connected": "cast",
    "cast-off": "monitor-off", "cellphone-link": "smartphone", "check-bold": "check",
    "check-decagram": "badge-check", "checkbox-blank-outline": "square", "checkbox-marked": "square-check",
    "checkbox-marked-outline": "square-check", "checkbox-multiple-blank-outline": "copy",
    "checkbox-multiple-marked-outline": "list-checks", "chevron-double-left": "chevrons-left",
    "chevron-double-right": "chevrons-right", "circle-double": "circle-dot", "circle-half-full": "contrast",
    "close": "x", "close-box-outline": "square-x", "close-circle": "circle-x", "close-circle-outline": "circle-x",
    "close-octagon-outline": "octagon-x", "cloud-search-outline": "cloud",
    "comment-remove-outline": "message-square-x", "compare-horizontal": "git-compare", "contain-end": "text-cursor",
    "contain-start": "text-cursor", "content-copy": "copy", "content-cut": "scissors",
    "content-duplicate": "copy-plus", "content-paste": "clipboard-paste", "content-save-cog-outline": "save",
    "content-save-edit-outline": "save", "content-save-outline": "save", "crop-free": "scan",
    "crop-portrait": "rectangle-vertical", "crosshairs-gps": "locate-fixed",
    "cursor-default-click-outline": "mouse-pointer-click", "cursor-default-outline": "mouse-pointer-2",
    "delete-sweep-outline": "trash-2", "dock-left": "panel-left", "dock-right": "panel-right", "dock-bottom": "panel-bottom",
    "dock-window": "app-window", "dots-horizontal": "ellipsis", "dots-vertical": "ellipsis-vertical",
    "download-circle": "circle-arrow-down", "draw-pen": "signature", "ear-hearing": "ear",
    "equalizer-outline": "sliders-vertical", "export": "share", "export-variant": "share-2", "eyedropper": "pipette",
    "fast-forward-10": "fast-forward", "file-certificate-outline": "file-badge",
    "file-delimited-outline": "file-spreadsheet", "file-document-edit-outline": "file-pen-line",
    "file-document-outline": "file-text", "file-download-outline": "file-down", "file-export-outline": "file-output",
    "file-find-outline": "file-search", "file-hidden": "file-question", "file-import-outline": "file-input",
    "file-multiple-outline": "files", "file-pdf-box": "file-text", "file-presentation-box": "presentation",
    "file-remove-outline": "file-x", "file-replace-outline": "file-symlink", "file-star-outline": "file-heart",
    "file-table-outline": "file-spreadsheet", "file-tree-outline": "folder-tree", "filmstrip": "film",
    "find-replace": "replace", "fire": "flame", "folder-multiple-outline": "folders",
    "folder-play-outline": "folder-open", "folder-star-outline": "folder-heart",
    "folder-swap-outline": "folder-sync", "folder-zip-outline": "folder-archive",
    "form-dropdown": "square-chevron-down", "form-select": "layout-template", "form-textbox": "text-cursor-input",
    "format-font-size-decrease": "a-arrow-down", "format-font-size-increase": "a-arrow-up",
    "format-list-bulleted": "list", "format-quote-close": "quote", "format-strikethrough": "strikethrough",
    "format-text": "type", "format-underline": "underline",
    "format-vertical-align-top": "align-vertical-justify-start", "fullscreen-exit": "minimize", "fullscreen": "maximize",
    "google-chrome": "chrome", "gradient-horizontal": "blend", "home-sound-out-outline": "house",
    "image-edit-outline": "image-plus", "image-multiple-outline": "images", "image-remove-outline": "image-off",
    "information-outline": "info", "lan": "network", "lan-pending": "network", "link-plus": "link",
    "link-variant-off": "link-2-off", "magnify": "search", "magnify-expand": "zoom-in",
    "magnify-minus-outline": "zoom-out", "magnify-plus-outline": "zoom-in", "magnify-scan": "scan-search",
    "marker": "highlighter", "microphone-outline": "mic", "minus-box": "square-minus",
    "monitor-screenshot": "monitor", "movie-edit-outline": "clapperboard", "movie-open-edit-outline": "clapperboard",
    "movie-open-outline": "film", "movie-outline": "film", "music-box-multiple-outline": "library",
    "music-note": "music", "music-note-off-outline": "music", "music-note-outline": "music", "note": "sticky-note",
    "note-text-outline": "notebook-text", "open-in-app": "square-arrow-out-up-right", "open-in-new": "external-link",
    "package-variant-closed": "package", "page-layout-sidebar-left": "panel-left",
    "palette-swatch-outline": "swatch-book", "picture-in-picture-bottom-right": "picture-in-picture-2",
    "play-box-outline": "square-play", "play-speed": "gauge", "playlist-play": "list-video",
    "playlist-plus": "list-plus", "playlist-remove": "list-x", "progress-clock": "clock",
    "radiobox-marked": "circle-dot", "record-rec": "circle-dot", "refresh": "refresh-cw", "restart": "rotate-ccw",
    "restore": "history", "rewind-10": "rewind", "rhombus": "diamond", "rhombus-outline": "diamond",
    "rotate-left": "rotate-ccw", "rotate-right": "rotate-cw", "scale-balance": "scale", "scanner": "scan-line",
    "scissors-cutting": "scissors", "selection-drag": "square-dashed-mouse-pointer", "set-merge": "merge",
    "shape-outline": "shapes", "sine-wave": "audio-waveform", "skip-next": "skip-forward",
    "skip-previous": "skip-back", "sort-reverse-variant": "arrow-down-wide-narrow", "speedometer": "gauge",
    "stop": "square", "swap-horizontal": "arrow-left-right", "swap-horizontal-bold": "arrow-left-right",
    "swap-vertical": "arrow-up-down", "sync": "refresh-cw", "table-arrow-right": "sheet",
    "table-row-plus-after": "between-horizontal-end", "tag-remove-outline": "tag", "tag-text-outline": "tag",
    "television": "tv", "television-classic": "tv-minimal", "text-box-outline": "text",
    "text-recognition": "scan-text", "timer-sand": "hourglass", "tools": "wrench", "transition": "blend",
    "translate": "languages", "tray-full": "inbox", "tune": "sliders-horizontal",
    "tune-variant": "sliders-horizontal", "tune-vertical": "sliders-vertical", "update": "refresh-ccw-dot",
    "usb-flash-drive-outline": "usb", "view-grid-outline": "layout-grid", "view-week-outline": "columns-3",
    "volume-high": "volume-2", "volume-plus": "volume-2", "web": "globe", "web-plus": "globe",
    "window-restore": "app-window", "zip-box-outline": "file-archive",
}
# filled / empty pairs that show a state (a rated star, a set bookmark…) stay Material Design – Lucide draws lines only
KEEP_MDI = {"star", "star-outline", "star-half-full", "bookmark", "bookmark-outline", "heart", "heart-outline", "pin",
            "pin-outline", "checkbox-blank-outline", "checkbox-marked", "checkbox-marked-outline", "radiobox-marked",
            "radiobox-blank", "circle", "circle-outline", "record-rec", "thumb-up", "thumb-down"}
_LUC: dict = {}


def _qtawesome():
    """The icon package – without Qt's 3D-chart and OpenGL modules (about 10 MB), which its helper qtpy loads at every
    start and nothing here uses (Phase 132)."""
    from ..utils import leaving_out
    with leaving_out("PySide6.QtDataVisualization", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets"):
        import qtawesome
    return qtawesome


def _lucide() -> set:
    """Load the Lucide icon font once (assets/icons); an empty set when it isn't there."""
    if "names" not in _LUC:
        _LUC["names"] = set()
        try:
            import json

            qta = _qtawesome()
            from ..tools import resource_path
            folder = resource_path("assets/icons")
            if (folder / "lucide.ttf").exists():
                qta.load_font("lucide", "lucide.ttf", "lucide-charmap.json", directory=str(folder))
                _LUC["names"] = set(json.loads((folder / "lucide-charmap.json").read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            _LUC["names"] = set()
    return _LUC["names"]


def lucide_name(name: str) -> str:
    """The Lucide icon used for an app icon name ("" = draw it with Material Design)."""
    if name in KEEP_MDI:
        return ""
    names = _lucide()
    if not names:
        return ""
    if name in LUCIDE and LUCIDE[name] in names:
        return LUCIDE[name]
    for cand in (name, name.replace("-outline", ""), name.replace("-variant", ""),
                 name.replace("-outline", "").replace("-variant", "")):
        if cand in names:
            return cand
    return ""


def _static_icon(name: str, color: str) -> QIcon:
    try:
        qta = _qtawesome()
        luc = lucide_name(name)
        if luc:
            return qta.icon(f"lucide.{luc}", color=color)
        return qta.icon(f"mdi6.{name}", color=color)
    except Exception:  # noqa: BLE001
        return QIcon()


# Phase 95 (the owner: "after changing the skin it needs a restart"): an icon drawn in one of the skin's colours
# follows the skin – it asks for the colour when it is painted, so a new skin repaints every such icon at once
ICON_TOKENS = ("TEXT", "MUTED", "ACCENT", "ACCENT_2", "NAV_TEXT", "NAV_MUTED", "SEL_TEXT", "OK", "ERR", "WARN",
               "BORDER", "DISABLED", "INDICATOR", "ON_ACCENT", "MARK")


def _token_of(color: str | None) -> str:
    """The skin colour an icon is drawn in: a token name ("NAV_TEXT") is taken as it is; a colour value is matched
    to the token that has it now (TEXT first)."""
    if not color:
        return "TEXT"
    if color in ICON_TOKENS:
        return color
    c = color.lower()
    for k in ICON_TOKENS:
        v = globals().get(k)
        if isinstance(v, str) and v.lower() == c:
            return k
    return ""


class _SkinIconEngine(QIconEngine):
    _cache: dict = {}

    def __init__(self, name: str, token: str):
        super().__init__()
        self.name, self.token = name, token

    def _icon(self) -> QIcon:
        col = globals().get(self.token) or TEXT
        key = (self.name, col)
        ic = self._cache.get(key)
        if ic is None:
            ic = self._cache[key] = _static_icon(self.name, col)
        return ic

    def paint(self, painter, rect, mode, state):
        self._icon().paint(painter, rect, Qt.AlignCenter, mode, state)

    def pixmap(self, size, mode, state):
        return self._icon().pixmap(size, mode, state)

    def clone(self):
        return _SkinIconEngine(self.name, self.token)


_HAS_ICON: dict = {}                     # Phase 97: an icon's name checked once (it was built again for every icon)


def icon(name: str, color: str | None = None) -> QIcon:
    token = _token_of(color)
    if token:
        has = _HAS_ICON.get(name)
        if has is None:
            has = _HAS_ICON[name] = not _static_icon(name, TEXT).isNull()
        if has:
            return QIcon(_SkinIconEngine(name, token))
    return _static_icon(name, globals().get(color, color) if color in ICON_TOKENS else (color or TEXT))


def skin_swatch(name: str) -> QIcon:
    """Phase 142 (the owner: the skins' icons looked swapped – each was drawn in its own skin's ink, so Clean's black
    one vanished on Dark and Dark's white one on Clean): the skin itself, small – its ground, a panel, its main button –
    with an edge that shows on any ground."""
    pal = SKINS[name]
    ic = QIcon()
    for k in (1, 2):
        pm = QPixmap(18 * k, 18 * k)
        pm.setDevicePixelRatio(k)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#777777"), 1.4))
        p.setBrush(QColor(pal["NAV_BG"]))
        p.drawRoundedRect(QRectF(1.1, 1.1, 15.8, 15.8), 4, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(pal["PANEL"]))
        p.drawRoundedRect(QRectF(6, 3.4, 8.6, 11.2), 1.8, 1.8)
        p.setBrush(QColor(pal["ACCENT"]))
        p.drawEllipse(QRectF(8, 6.7, 4.6, 4.6))
        p.end()
        for mode in (QIcon.Normal, QIcon.Selected, QIcon.Active):
            ic.addPixmap(pm, mode)
    return ic


def icon_pixmap(label, name: str, color: str | None = None, size: int = 20) -> None:
    """Phase 95: an icon shown as a label's picture – drawn again in the new skin's colour when the skin changes."""
    token = _token_of(color)
    label.setProperty("udp_icon", f"{name}|{token}|{color or ''}|{int(size)}")
    label.setPixmap(icon(name, token or color).pixmap(int(size), int(size)))


def _repaint_icon_labels(app: QApplication) -> None:
    for w in app.allWidgets():
        spec = w.property("udp_icon")
        if isinstance(spec, str) and spec.count("|") == 3:
            name, token, color, size = spec.split("|")
            if token:
                w.setPixmap(icon(name, token).pixmap(int(size), int(size)))


def load_fonts() -> list[str]:
    """Phase 67: the Inter typeface that comes with the app (assets/fonts) – registered once, before the style
    sheet asks for it. Returns the families added."""
    if "fonts" in _LUC:
        return _LUC["fonts"]
    fams: list[str] = []
    try:
        from PySide6.QtGui import QFontDatabase

        from ..tools import resource_path
        for f in sorted(resource_path("assets/fonts").glob("Inter-*.ttf")):
            fid = QFontDatabase.addApplicationFont(str(f))
            if fid >= 0:
                fams += QFontDatabase.applicationFontFamilies(fid)
    except Exception:  # noqa: BLE001
        pass
    _LUC["fonts"] = sorted(set(fams))
    return _LUC["fonts"]


def app_icon() -> QIcon:
    from ..tools import resource_path
    p = resource_path("assets/icon.ico")
    if p.exists():
        return QIcon(str(p))
    return icon("download-circle", ACCENT)


set_skin("Clean")
