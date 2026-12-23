"""Crisp HiDPI SVG vector icon renderer (zero emoji icons across the UI)."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_STROKE_ICONS: dict[str, str] = {
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "upload": (
        '<path d="M12 16V4M7 9l5-5 5 5"/>'
        '<path d="M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>'
    ),
    "folder": (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'
    ),
    "folder_open": (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v1H3z"/>'
        '<path d="M3 10h18l-1.5 7.5A2 2 0 0 1 17.5 19h-11a2 2 0 0 1-2-1.5z"/>'
    ),
    "refresh": (
        '<path d="M21 12a9 9 0 1 1-2.64-6.36"/>'
        '<path d="M21 4v5h-5"/>'
    ),
    "external_link": (
        '<path d="M15 4h5v5"/>'
        '<path d="M10 14L20 4"/>'
        '<path d="M19 13v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h5"/>'
    ),
    "settings": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06'
        "a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09"
        "a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06"
        "a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09"
        "a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06"
        "a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09"
        "a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06"
        'a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09'
        'a1.65 1.65 0 0 0-1.51 1z"/>'
    ),
    "search": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.8-3.8"/>',
    "play": '<polygon points="6,4 20,12 6,20" fill="currentColor" stroke="none"/>',
    "pause": (
        '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>'
        '<rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>'
    ),
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor" stroke="none"/>',
    "retry": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    "check": '<path d="M5 13l4 4L19 7"/>',
    "check_circle": '<circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.5 2.5 4.8-5"/>',
    "alert_circle": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M12 8v5"/><circle cx="12" cy="16.2" r="0.8" fill="currentColor"/>'
    ),
    "x_circle": '<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "history": (
        '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/>'
        '<path d="M3 3v5h5"/>'
        '<path d="M12 7v5l3 2"/>'
    ),
    "dot_circle": (
        '<circle cx="12" cy="12" r="7"/>'
        '<circle cx="12" cy="12" r="2.2" fill="currentColor"/>'
    ),
    "minus_circle": '<circle cx="12" cy="12" r="9"/><path d="M8 12h8"/>',
    "chevron_down": '<path d="M6 9l6 6 6-6"/>',
    "copy": (
        '<rect x="9" y="9" width="11" height="11" rx="2"/>'
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'
    ),
    "download": (
        '<path d="M12 4v11M7 10l5 5 5-5"/>'
        '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>'
    ),
    "sliders": (
        '<path d="M4 6h16M4 12h16M4 18h16"/>'
        '<circle cx="9" cy="6" r="2" fill="#0E1117"/>'
        '<circle cx="15" cy="12" r="2" fill="#0E1117"/>'
        '<circle cx="10" cy="18" r="2" fill="#0E1117"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M3 12h18M12 3a13 13 0 0 1 0 18M12 3a13 13 0 0 0 0 18"/>'
    ),
    "layers": (
        '<polygon points="12,3 21,8 12,13 3,8"/>'
        '<path d="M3 13l9 5 9-5"/><path d="M3 17.5l9 4.5 9-4.5"/>'
    ),
    "shield": (
        '<path d="M12 3l7 3v6c0 4.5-3 7.7-7 9-4-1.3-7-4.5-7-9V6z"/>'
        '<path d="M9 12l2 2 4-4"/>'
    ),
    "music": (
        '<path d="M9 18V5l12-2v13"/>'
        '<circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'
    ),
    "mic": (
        '<rect x="9" y="3" width="6" height="11" rx="3"/>'
        '<path d="M5 11a7 7 0 0 0 14 0M12 18v3M8 21h8"/>'
    ),
    "headphones": (
        '<path d="M4 14v-2a8 8 0 0 1 16 0v2"/>'
        '<rect x="3" y="14" width="4" height="6" rx="1.5"/>'
        '<rect x="17" y="14" width="4" height="6" rx="1.5"/>'
    ),
    "file_text": (
        '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/>'
        '<path d="M14 3v6h6M8 13h8M8 17h6"/>'
    ),
    "waveform": (
        '<path d="M3 12h2M7 8v8M11 5v14M15 9v6M19 11v2"/>'
    ),
}

_BRAND_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">
  <defs>
    <linearGradient id="sfBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#6366F1"/>
      <stop offset="100%" stop-color="#4338CA"/>
    </linearGradient>
    <linearGradient id="sfWave" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#E0E7FF"/>
      <stop offset="100%" stop-color="#4ADE80"/>
    </linearGradient>
  </defs>
  <rect x="1" y="1" width="34" height="34" rx="9" fill="url(#sfBg)"/>
  <g stroke="url(#sfWave)" stroke-width="2.6" stroke-linecap="round">
    <line x1="9" y1="15" x2="9" y2="21"/>
    <line x1="14" y1="11" x2="14" y2="25"/>
    <line x1="19" y1="8" x2="19" y2="28"/>
    <line x1="24" y1="12" x2="24" y2="24"/>
    <line x1="28.5" y1="15.5" x2="28.5" y2="20.5"/>
  </g>
</svg>"""


def _render_svg_pixmap(svg_text: str, size: int) -> QPixmap:
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    px.setDevicePixelRatio(scale)
    return px


@lru_cache(maxsize=256)
def svg_pixmap(name: str, color: str = "#E2E8F0", size: int = 16) -> QPixmap:
    """Render a cached crisp vector pixmap for the given icon name and color."""
    if name == "brand":
        return _render_svg_pixmap(_BRAND_SVG, size)
    body = _STROKE_ICONS.get(name, _STROKE_ICONS["dot_circle"]).replace("currentColor", color)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.85" '
        'stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )
    return _render_svg_pixmap(svg, size)


@lru_cache(maxsize=256)
def svg_icon(name: str, color: str = "#E2E8F0", size: int = 16) -> QIcon:
    """Return a QIcon backed by a crisp HiDPI SVG pixmap."""
    return QIcon(svg_pixmap(name, color, size))
