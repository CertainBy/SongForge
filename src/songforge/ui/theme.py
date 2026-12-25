"""Dark Studio design tokens, QSS stylesheet, and Windows DWM dark titlebar helper."""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass

from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QComboBox, QWidget

from songforge.ui.icons import svg_pixmap


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    bg_canvas: str = "#0E1117"
    bg_surface: str = "#151A24"
    bg_elevated: str = "#1C2331"
    bg_subtle: str = "#121620"
    bg_hover: str = "#242D3F"
    bg_active: str = "#2A354B"

    border: str = "#252F42"
    border_strong: str = "#384764"
    focus_ring: str = "#818CF8"

    text_primary: str = "#F1F5F9"
    text_secondary: str = "#94A3B8"
    text_muted: str = "#64748B"

    primary: str = "#6366F1"
    primary_hover: str = "#5558E8"
    primary_pressed: str = "#4338CA"
    primary_disabled: str = "#353A66"
    primary_soft: str = "rgba(99, 102, 241, 0.16)"
    primary_border: str = "rgba(99, 102, 241, 0.50)"

    success: str = "#22C55E"
    success_text: str = "#4ADE80"
    success_soft: str = "rgba(34, 197, 94, 0.15)"
    success_border: str = "rgba(34, 197, 94, 0.35)"

    warning: str = "#F59E0B"
    warning_text: str = "#FBBF24"
    warning_soft: str = "rgba(245, 158, 11, 0.14)"
    warning_border: str = "rgba(245, 158, 11, 0.38)"

    danger: str = "#EF4444"
    danger_text: str = "#F87171"
    danger_soft: str = "rgba(239, 68, 68, 0.14)"
    danger_border: str = "rgba(239, 68, 68, 0.38)"

    info: str = "#38BDF8"
    info_soft: str = "rgba(56, 189, 248, 0.15)"
    info_border: str = "rgba(56, 189, 248, 0.38)"


TOKENS = ThemeTokens()

FONT_UI = '"Microsoft YaHei UI", "Segoe UI", sans-serif'
FONT_MONO = '"Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace'


class ChevronComboBox(QComboBox):
    """QComboBox with a crisp vector chevron indicator drawn natively over QSS."""

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = TOKENS.text_secondary if self.isEnabled() else TOKENS.text_muted
        pm = svg_pixmap("chevron_down", color, 14)
        x = self.width() - 24
        y = (self.height() - 14) // 2
        painter.drawPixmap(x, y, pm)
        painter.end()


def apply_dark_titlebar(widget: QWidget) -> None:
    """Enable Windows 10/11 immersive dark titlebar when running on a real Win32 window."""
    if os.name != "nt":
        return
    if os.environ.get("QT_QPA_PLATFORM", "").casefold() == "offscreen":
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1903+)
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                break
    except Exception:
        pass


def build_stylesheet(t: ThemeTokens = TOKENS) -> str:
    """Generate unified Dark Studio Qt stylesheet across MainWindow and dialogs."""
    return f"""
    QMainWindow, QDialog {{
        background-color: {t.bg_canvas};
        color: {t.text_primary};
        font-family: {FONT_UI};
        font-size: 13px;
    }}
    QWidget {{
        color: {t.text_primary};
        font-family: {FONT_UI};
        font-size: 13px;
    }}
    QLabel {{
        background: transparent;
        color: {t.text_primary};
    }}
    QLabel#TitleLabel {{
        font-size: 20px;
        font-weight: 700;
        color: {t.text_primary};
    }}
    QLabel#SubtitleLabel {{
        font-size: 12px;
        color: {t.text_secondary};
    }}
    QLabel#SectionHeading {{
        font-size: 14px;
        font-weight: 600;
        color: {t.text_primary};
    }}
    QLabel#MutedLabel {{
        font-size: 12px;
        color: {t.text_secondary};
    }}
    QLabel#CaptionLabel {{
        font-size: 11px;
        color: {t.text_muted};
    }}
    QLabel#MonoLabel {{
        font-family: {FONT_MONO};
        font-size: 12px;
        color: {t.text_secondary};
    }}

    /* Cards & Surfaces */
    QFrame#SurfaceCard {{
        background-color: {t.bg_surface};
        border: 1px solid {t.border};
        border-radius: 10px;
    }}
    QFrame#SubtleCard {{
        background-color: {t.bg_subtle};
        border: 1px solid {t.border};
        border-radius: 10px;
    }}
    QFrame#SidebarFrame {{
        background-color: {t.bg_subtle};
        border-right: 1px solid {t.border};
    }}
    QFrame#DialogHeader {{
        background-color: {t.bg_subtle};
        border-bottom: 1px solid {t.border};
    }}
    QFrame#SegWrap {{
        background-color: {t.bg_subtle};
        border: 1px solid {t.border};
        border-radius: 8px;
    }}
    QFrame#BatchChip {{
        background-color: {t.bg_elevated};
        border: 1px solid {t.border_strong};
        border-radius: 8px;
    }}
    QFrame#FooterBar {{
        background-color: {t.bg_subtle};
        border-top: 1px solid {t.border};
    }}
    QFrame#ModelBanner {{
        background-color: #241D12;
        border: 1px solid {t.warning_border};
        border-radius: 10px;
    }}
    QFrame#BatchBar {{
        background-color: {t.bg_surface};
        border: 1px solid {t.primary_border};
        border-radius: 10px;
    }}
    QFrame#ReviewCallout {{
        background-color: #241D12;
        border: 1px solid {t.warning_border};
        border-radius: 10px;
    }}
    QFrame#ReviewCalloutOk {{
        background-color: #12241C;
        border: 1px solid {t.success_border};
        border-radius: 10px;
    }}
    QFrame#EmptyDropZone {{
        background-color: {t.bg_surface};
        border: 1.5px dashed {t.border_strong};
        border-radius: 12px;
    }}
    QFrame#EmptyDropZone[dragActive="true"],
    QFrame#QueueContainer[dragActive="true"] {{
        background-color: {t.primary_soft};
        border: 2px dashed {t.primary};
        border-radius: 12px;
    }}
    QFrame#QueueContainer {{
        background-color: {t.bg_surface};
        border: 1px solid {t.border};
        border-radius: 10px;
    }}

    /* Clickable KPI Filter Cards */
    QFrame#KpiCard {{
        background-color: {t.bg_surface};
        border: 1px solid {t.border};
        border-radius: 10px;
    }}
    QFrame#KpiCard:hover {{
        background-color: {t.bg_elevated};
        border: 1px solid {t.border_strong};
    }}
    QFrame#KpiCard[active="true"] {{
        background-color: {t.bg_elevated};
        border: 1.5px solid {t.primary};
    }}

    /* Selectable Option Cards (Review pitch decision) */
    QFrame#ChoiceCard {{
        background-color: {t.bg_elevated};
        border: 1px solid {t.border};
        border-radius: 8px;
    }}
    QFrame#ChoiceCard[selected="true"] {{
        background-color: {t.primary_soft};
        border: 1.5px solid {t.primary};
    }}

    /* Model Item Cards */
    QFrame#ModelCard {{
        background-color: {t.bg_surface};
        border: 1px solid {t.border};
        border-radius: 10px;
    }}

    /* Buttons */
    QPushButton {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border};
        border-radius: 7px;
        padding: 7px 14px;
        font-weight: 500;
        min-height: 20px;
    }}
    QPushButton:hover {{
        background-color: {t.bg_hover};
        border-color: {t.border_strong};
    }}
    QPushButton:pressed {{
        background-color: {t.bg_active};
    }}
    QPushButton:focus {{
        border: 1.5px solid {t.focus_ring};
        outline: none;
    }}
    QPushButton:disabled {{
        background-color: {t.bg_subtle};
        color: {t.text_muted};
        border-color: {t.border};
    }}
    QPushButton::menu-indicator {{
        width: 0px;
        image: none;
    }}

    QPushButton#PrimaryBtn {{
        background-color: {t.primary};
        color: #FFFFFF;
        border: 1px solid {t.primary};
        font-weight: 600;
        padding: 8px 18px;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {t.primary_hover};
        border-color: {t.focus_ring};
    }}
    QPushButton#PrimaryBtn:pressed {{
        background-color: {t.primary_pressed};
    }}
    QPushButton#PrimaryBtn:focus {{
        border: 2px solid #C7D2FE;
    }}
    QPushButton#PrimaryBtn:disabled {{
        background-color: {t.primary_disabled};
        color: #94A3B8;
        border-color: {t.primary_disabled};
    }}

    QPushButton#GhostBtn {{
        background-color: transparent;
        color: {t.text_secondary};
        border: 1px solid transparent;
        padding: 6px 10px;
    }}
    QPushButton#GhostBtn:hover {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border-color: {t.border};
    }}
    QPushButton#GhostBtn:focus {{
        border: 1.5px solid {t.focus_ring};
    }}

    QPushButton#DangerBtn {{
        background-color: {t.danger_soft};
        color: {t.danger_text};
        border: 1px solid {t.danger_border};
    }}
    QPushButton#DangerBtn:hover {{
        background-color: rgba(239, 68, 68, 0.24);
        border-color: {t.danger};
    }}
    QPushButton#DangerBtn:disabled {{
        background-color: {t.bg_subtle};
        color: {t.text_muted};
        border-color: {t.border};
    }}

    QPushButton#TableActionPrimary {{
        background-color: {t.primary_soft};
        color: #C7D2FE;
        border: 1px solid {t.primary_border};
        border-radius: 6px;
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 600;
        min-height: 16px;
    }}
    QPushButton#TableActionPrimary:hover {{
        background-color: {t.primary};
        color: #FFFFFF;
    }}

    QPushButton#TableActionBtn {{
        background-color: {t.bg_elevated};
        color: {t.text_secondary};
        border: 1px solid {t.border};
        border-radius: 6px;
        padding: 4px 10px;
        font-size: 12px;
        min-height: 16px;
    }}
    QPushButton#TableActionBtn:hover {{
        background-color: {t.bg_hover};
        color: {t.text_primary};
        border-color: {t.border_strong};
    }}

    QPushButton#TableActionDanger {{
        background-color: {t.danger_soft};
        color: {t.danger_text};
        border: 1px solid {t.danger_border};
        border-radius: 6px;
        padding: 4px 10px;
        font-size: 12px;
        min-height: 16px;
    }}
    QPushButton#TableActionDanger:hover {{
        background-color: rgba(239, 68, 68, 0.24);
        border-color: {t.danger};
        color: #FFFFFF;
    }}
    QPushButton#TableActionDanger:disabled {{
        background-color: {t.bg_subtle};
        color: {t.text_muted};
        border-color: {t.border};
    }}

    QPushButton#PlayBtn {{
        background-color: {t.primary};
        color: #FFFFFF;
        border: 1px solid {t.primary};
        border-radius: 17px;
        padding: 0px;
    }}
    QPushButton#PlayBtn:hover {{
        background-color: {t.primary_hover};
        border-color: {t.focus_ring};
    }}
    QPushButton#PlayBtn:pressed {{
        background-color: {t.primary_pressed};
    }}
    QPushButton#PlayBtn:focus {{
        border: 2px solid #C7D2FE;
    }}

    QPushButton#StopBtn {{
        background-color: {t.bg_elevated};
        color: {t.text_secondary};
        border: 1px solid {t.border};
        border-radius: 17px;
        padding: 0px;
    }}
    QPushButton#StopBtn:hover {{
        background-color: {t.bg_hover};
        border-color: {t.border_strong};
    }}

    QFrame#SegWrap QPushButton#SegmentBtn {{
        background-color: transparent;
        color: {t.text_secondary};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 5px 10px;
        font-size: 12px;
        font-weight: 500;
    }}
    QFrame#SegWrap QPushButton#SegmentBtn:hover {{
        color: {t.text_primary};
        background-color: {t.bg_hover};
    }}
    QFrame#SegWrap QPushButton#SegmentBtn:checked {{
        background-color: {t.primary};
        color: #FFFFFF;
        border: 1px solid {t.primary};
        font-weight: 600;
    }}

    QPushButton#NavBtn {{
        background-color: transparent;
        color: {t.text_secondary};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 9px 12px;
        text-align: left;
        font-weight: 500;
    }}
    QPushButton#NavBtn:hover {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
    }}
    QPushButton#NavBtn:checked {{
        background-color: {t.primary_soft};
        color: #E0E7FF;
        border: 1px solid {t.primary_border};
        font-weight: 600;
    }}

    QPushButton#BatchChipBtn {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 7px;
        padding: 5px 11px;
        font-size: 12px;
    }}
    QPushButton#BatchChipBtn:hover {{
        background-color: {t.bg_hover};
        border-color: {t.primary};
    }}

    /* Inputs */
    QLineEdit, QPlainTextEdit, QComboBox {{
        background-color: {t.bg_subtle};
        color: {t.text_primary};
        border: 1px solid {t.border};
        border-radius: 7px;
        padding: 7px 10px;
        selection-background-color: {t.primary};
        selection-color: #FFFFFF;
    }}
    QLineEdit:hover, QPlainTextEdit:hover, QComboBox:hover {{
        border-color: {t.border_strong};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{
        border: 1.5px solid {t.focus_ring};
        background-color: {t.bg_surface};
    }}
    QPlainTextEdit#LyricsEditor {{
        font-family: {FONT_MONO};
        font-size: 13px;
        line-height: 1.55;
        padding: 10px 12px;
        background-color: {t.bg_subtle};
        border: 1px solid {t.border};
        border-radius: 8px;
    }}
    QComboBox {{
        padding-right: 28px;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 28px;
    }}
    QComboBox::down-arrow {{
        image: none;
        width: 0px;
        height: 0px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 6px;
        selection-background-color: {t.primary_soft};
        selection-color: #FFFFFF;
        padding: 4px;
        outline: none;
    }}

    /* Checkboxes & Radios */
    QCheckBox, QRadioButton {{
        spacing: 8px;
        color: {t.text_primary};
    }}
    QCheckBox::indicator, QRadioButton::indicator {{
        width: 16px;
        height: 16px;
        border: 1.5px solid {t.border_strong};
        background-color: {t.bg_subtle};
    }}
    QCheckBox::indicator {{
        border-radius: 4px;
    }}
    QRadioButton::indicator {{
        border-radius: 9px;
    }}
    QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
        border-color: {t.focus_ring};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t.primary};
        border-color: {t.primary};
    }}
    QRadioButton::indicator:checked {{
        background-color: {t.primary};
        border: 4px solid {t.bg_elevated};
    }}

    /* Progress Bar */
    QProgressBar {{
        background-color: {t.bg_elevated};
        border: none;
        border-radius: 4px;
        max-height: 8px;
        min-height: 8px;
        text-align: center;
        color: transparent;
    }}
    QProgressBar::chunk {{
        background-color: {t.success};
        border-radius: 4px;
    }}

    /* Audio Seek Slider */
    QSlider::groove:horizontal {{
        height: 6px;
        background: {t.bg_hover};
        border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{
        background: {t.success};
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        background: #F8FAFC;
        border: 2px solid {t.success};
        width: 14px;
        height: 14px;
        margin: -5px 0;
        border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{
        background: #FFFFFF;
        border-color: #86EFAC;
    }}

    /* Table */
    QTableWidget {{
        background-color: transparent;
        alternate-background-color: rgba(255, 255, 255, 0.015);
        border: none;
        gridline-color: transparent;
        outline: none;
        selection-background-color: {t.bg_active};
        selection-color: {t.text_primary};
    }}
    QTableWidget::item {{
        padding: 8px 10px;
        border-bottom: 1px solid {t.border};
    }}
    QTableWidget::item:selected {{
        background-color: rgba(99, 102, 241, 0.14);
        color: {t.text_primary};
    }}
    QHeaderView::section {{
        background-color: {t.bg_subtle};
        color: {t.text_secondary};
        font-size: 12px;
        font-weight: 600;
        padding: 9px 10px;
        border: none;
        border-bottom: 1px solid {t.border};
    }}

    /* Menus & Tooltips */
    QMenu {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 8px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 7px 14px;
        border-radius: 6px;
    }}
    QMenu::item:selected {{
        background-color: {t.primary_soft};
        color: #FFFFFF;
    }}
    QMenu::separator {{
        height: 1px;
        background: {t.border};
        margin: 4px 8px;
    }}
    QToolTip {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 6px;
        padding: 6px 9px;
        font-size: 12px;
    }}

    /* Scrollbars */
    QScrollArea {{
        border: none;
        background-color: transparent;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: transparent;
    }}
    QWidget#ScrollContent {{
        background-color: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: {t.border_strong};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t.text_muted};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 0 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {t.border_strong};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
        width: 0px;
    }}

    /* Message boxes */
    QMessageBox {{
        background-color: {t.bg_canvas};
        color: {t.text_primary};
    }}
    QMessageBox QLabel {{
        color: {t.text_primary};
    }}
    """
