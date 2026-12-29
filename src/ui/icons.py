"""Programmatic vector SVG icons rendered crisply at high DPI for ModAnvil's UI."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer


_SVG_PATHS: dict[str, str] = {
    "anvil": (
        '<path d="M3 6h18v3c0 2.2-1.8 4-4 4h-1.2l1.2 4H19v2H5v-2h2l1.2-4H7C4.8 13 3 11.2 3 9V6z" '
        'fill="{color}"/>'
    ),
    "home": (
        '<path d="M12 3.2L3 10.5v9.3a1.2 1.2 0 0 0 1.2 1.2H9.5v-6h5v6h5.3a1.2 1.2 0 0 0 1.2-1.2v-9.3L12 3.2z" '
        'fill="{color}"/>'
    ),
    "cube": (
        '<path d="M12 2.5L3.5 7.2v9.6L12 21.5l8.5-4.7V7.2L12 2.5zm0 2.1l6.1 3.4L12 11.4 5.9 8 12 4.6z'
        'M5.3 9.7l5.8 3.2v6.3l-5.8-3.2V9.7zm13.4 0v6.3l-5.8 3.2v-6.3l5.8-3.2z" fill="{color}"/>'
    ),
    "wrench": (
        '<path d="M21.2 6.8a5.5 5.5 0 0 1-7.4 6.9l-6.9 6.9a1.8 1.8 0 0 1-2.5-2.5l6.9-6.9a5.5 5.5 0 0 1 '
        '6.9-7.4l-2.9 2.9 1.9 1.9 4-1.8z" fill="{color}"/>'
    ),
    "updates": (
        '<path d="M17.6 6.4A7.9 7.9 0 0 0 4.2 10h2.1a5.8 5.8 0 0 1 9.8-2.1L14 10h6V4l-2.4 2.4z'
        'M17.7 14a5.8 5.8 0 0 1-9.8 2.1L10 14H4v6l2.4-2.4A7.9 7.9 0 0 0 19.8 14h-2.1z" fill="{color}"/>'
    ),
    "cleanup": (
        '<path d="M19.3 3.3a1 1 0 0 1 1.4 1.4l-6.6 6.6 2.2 2.2c.6.6.6 1.5 0 2.1l-4.6 4.6c-.4.4-1 .5-1.5.2'
        'L5.1 17.8c-.6-.3-.8-1.1-.4-1.6l3.4-4.1c.4-.5 1.1-.6 1.7-.3l1.3.7 6.8-6.8 1.4-2.4z" fill="{color}"/>'
    ),
    "settings": (
        '<path d="M19.4 13a7.9 7.9 0 0 0 .1-1 7.9 7.9 0 0 0-.1-1l2.1-1.6a.5.5 0 0 0 .1-.6l-2-3.5a.5.5 0 0 0-.6-.2'
        'l-2.5 1a7.4 7.4 0 0 0-1.7-1l-.4-2.6a.5.5 0 0 0-.5-.4h-4a.5.5 0 0 0-.5.4l-.4 2.6a7.4 7.4 0 0 0-1.7 1'
        'l-2.5-1a.5.5 0 0 0-.6.2l-2 3.5a.5.5 0 0 0 .1.6L4.6 11a7.9 7.9 0 0 0-.1 1 7.9 7.9 0 0 0 .1 1l-2.1 1.6'
        'a.5.5 0 0 0-.1.6l2 3.5a.5.5 0 0 0 .6.2l2.5-1a7.4 7.4 0 0 0 1.7 1l.4 2.6a.5.5 0 0 0 .5.4h4a.5.5 0 0 0 .5-.4'
        'l.4-2.6a7.4 7.4 0 0 0 1.7-1l2.5 1a.5.5 0 0 0 .6-.2l2-3.5a.5.5 0 0 0-.1-.6L19.4 13z'
        'M12 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z" fill="{color}"/>'
    ),
    "search": (
        '<path d="M10.5 3a7.5 7.5 0 1 0 4.6 13.4l4.7 4.7 1.4-1.4-4.7-4.7A7.5 7.5 0 0 0 10.5 3z'
        'm0 2a5.5 5.5 0 1 1 0 11 5.5 5.5 0 0 1 0-11z" fill="{color}"/>'
    ),
    "folder": (
        '<path d="M3 6a2 2 0 0 1 2-2h4.6l2 2H19a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6z" '
        'fill="{color}"/>'
    ),
    "chart": (
        '<path d="M4 13h3v7H4v-7zm6-5h3v12h-3V8zm6-4h3v16h-3V4z" fill="{color}"/>'
    ),
    "check_circle": (
        '<path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-1.2 14.2L6.6 12l1.4-1.4 2.8 2.8 5.4-5.4 1.4 1.4-6.8 6.8z" '
        'fill="{color}"/>'
    ),
    "alert_circle": (
        '<path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z" '
        'fill="{color}"/>'
    ),
    "warning_triangle": (
        '<path d="M12 3L2 20h20L12 3zm1 13h-2v-2h2v2zm0-4h-2V8h2v4z" fill="{color}"/>'
    ),
    "bolt": (
        '<path d="M13 2L4.5 13.5H11l-1 8.5 8.5-11.5H12L13 2z" fill="{color}"/>'
    ),
    "send": (
        '<path d="M21 3L3 10.6l7.3 2.7L13 20.6 21 3z" fill="{color}"/>'
    ),
    "sparkle": (
        '<path d="M12 2l2.2 6.8L21 11l-6.8 2.2L12 20l-2.2-6.8L3 11l6.8-2.2L12 2z" fill="{color}"/>'
    ),
    "user": (
        '<path d="M12 12a4.2 4.2 0 1 0-4.2-4.2A4.2 4.2 0 0 0 12 12zm0 2.2c-3.9 0-7.2 2-7.2 4.5V20h14.4v-1.3c0-2.5-3.3-4.5-7.2-4.5z" '
        'fill="{color}"/>'
    ),
    "pause": (
        '<path d="M7 5h3.5v14H7V5zm6.5 0H17v14h-3.5V5z" fill="{color}"/>'
    ),
    "external": (
        '<path d="M14 4h6v6h-2V7.4l-7.3 7.3-1.4-1.4L16.6 6H14V4zM5 6h6v2H7v9h9v-4h2v6H5V6z" fill="{color}"/>'
    ),
    "bulb": (
        '<path d="M12 2a6.5 6.5 0 0 0-3.8 11.8c.5.4.8 1 .8 1.7V17h6v-1.5c0-.7.3-1.3.8-1.7A6.5 6.5 0 0 0 12 2z'
        'M9.5 19h5v1.5a1.5 1.5 0 0 1-1.5 1.5h-2a1.5 1.5 0 0 1-1.5-1.5V19z" fill="{color}"/>'
    ),
    "check": (
        '<path d="M9.5 16.2L5.3 12l1.4-1.4 2.8 2.8 7.8-7.8 1.4 1.4-9.2 9.2z" fill="{color}"/>'
    ),
    "paperclip": (
        '<path d="M16.5 6.5l-7.8 7.8a2.5 2.5 0 0 0 3.5 3.5l8.5-8.5a4.5 4.5 0 0 0-6.4-6.4L5.8 11.4a6.5 6.5 0 0 0 9.2 9.2l7-7-1.4-1.4-7 7a4.5 4.5 0 0 1-6.4-6.4l8.5-8.5a2.5 2.5 0 1 1 3.5 3.5l-8.5 8.5a.5.5 0 0 1-.7-.7l7.8-7.8-1.3-1.3z" fill="{color}"/>'
    ),
    "circle_ring": (
        '<circle cx="12" cy="12" r="8" fill="none" stroke="{color}" stroke-width="3"/>'
    ),
    "circle_empty": (
        '<circle cx="12" cy="12" r="8" fill="none" stroke="{color}" stroke-width="2"/>'
    ),
    "info_circle": (
        '<path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z" fill="{color}"/>'
    ),
    "shield": (
        '<path d="M12 2L4 5.5v5.8c0 5.1 3.4 9.8 8 11.2 4.6-1.4 8-6.1 8-11.2V5.5L12 2zm-1.1 13.7L7.5 12.3l1.4-1.4 2 2 4.6-4.6 1.4 1.4-6 6z" fill="{color}"/>'
    ),
    "trash": (
        '<path d="M6 7h12l-1 13a2 2 0 0 1-2 1.8H9A2 2 0 0 1 7 20L6 7zm3-4h6l1 2H8l1-2zM4 5h16v2H4V5z" fill="{color}"/>'
    ),
    "pin": (
        '<path d="M15 3l6 6-1.5 1.5-1.7-.6-3.2 3.2.8 3.6L14 18l-3.6-3.6L5 19.8 4.2 19l5.4-5.4L6 10l1.3-1.4 3.6.8 3.2-3.2-.6-1.7L15 3z" fill="{color}"/>'
    ),
    "download": (
        '<path d="M11 3h2v10.2l3.3-3.3 1.4 1.4L12 17l-5.7-5.7 1.4-1.4L11 13.2V3zM4 19h16v2H4v-2z" fill="{color}"/>'
    ),
    "arrow_down": (
        '<path d="M11 4h2v11.6l3.6-3.6 1.4 1.4L12 19.4l-6-6 1.4-1.4L11 15.6V4z" fill="{color}"/>'
    ),
    "plus": (
        '<path d="M11 4h2v7h7v2h-7v7h-2v-7H4v-2h7V4z" fill="{color}"/>'
    ),
    "chevron_down": (
        '<path d="M6.7 9.3a1 1 0 0 1 1.4 0L12 13.2l3.9-3.9a1 1 0 1 1 1.4 1.4l-4.6 4.6a1 1 0 0 1-1.4 0L6.7 10.7a1 1 0 0 1 0-1.4z" fill="{color}"/>'
    ),
    "chevron_left": (
        '<path d="M14.7 6.7a1 1 0 0 1 0 1.4L10.8 12l3.9 3.9a1 1 0 1 1-1.4 1.4l-4.6-4.6a1 1 0 0 1 0-1.4l4.6-4.6a1 1 0 0 1 1.4 0z" fill="{color}"/>'
    ),
    "chevron_right": (
        '<path d="M9.3 6.7a1 1 0 0 1 1.4 0l4.6 4.6a1 1 0 0 1 0 1.4l-4.6 4.6a1 1 0 1 1-1.4-1.4l3.9-3.9-3.9-3.9a1 1 0 0 1 0-1.4z" fill="{color}"/>'
    ),
    "close": (
        '<path d="M6.7 6.7a1 1 0 0 1 1.4 0L12 10.6l3.9-3.9a1 1 0 1 1 1.4 1.4L13.4 12l3.9 3.9a1 1 0 0 1-1.4 1.4L12 13.4l-3.9 3.9a1 1 0 0 1-1.4-1.4L10.6 12 6.7 8.1a1 1 0 0 1 0-1.4z" fill="{color}"/>'
    ),
    "win_minimize": (
        '<path d="M5 11.2h14v1.6H5z" fill="{color}"/>'
    ),
    "win_maximize": (
        '<rect x="5.5" y="5.5" width="13" height="13" rx="1.5" fill="none" stroke="{color}" stroke-width="1.6"/>'
    ),
    "win_restore": (
        '<path d="M8 5.5h9a1.5 1.5 0 0 1 1.5 1.5v9" fill="none" stroke="{color}" stroke-width="1.5" stroke-linecap="round"/>'
        '<rect x="5" y="8" width="10.5" height="10.5" rx="1.5" fill="none" stroke="{color}" stroke-width="1.6"/>'
    ),
    "copy": (
        '<rect x="9" y="9" width="10" height="11" rx="2" fill="none" stroke="{color}" stroke-width="1.8"/>'
        '<path d="M6 15H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v1" fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round"/>'
    ),
    "palette": (
        '<path d="M12 3a9 9 0 0 0 0 18h1.4a2.2 2.2 0 0 0 1.6-3.7 1.8 1.8 0 0 1 1.3-3.1H18a3 3 0 0 0 3-3'
        'C21 6.5 17 3 12 3zm-4.5 9a1.3 1.3 0 1 1 0-2.6 1.3 1.3 0 0 1 0 2.6zm2.5-3.8a1.3 1.3 0 1 1 0-2.6 '
        '1.3 1.3 0 0 1 0 2.6zm4.2 0a1.3 1.3 0 1 1 0-2.6 1.3 1.3 0 0 1 0 2.6zm2.8 3.3a1.3 1.3 0 1 1 0-2.6 '
        '1.3 1.3 0 0 1 0 2.6z" fill="{color}"/>'
    ),
}


def render_svg_pixmap(name: str, size: int = 20, color: str = "#e4e8f0") -> QPixmap:
    """Render a named SVG vector icon to a crisp high-DPI QPixmap."""
    body = _SVG_PATHS.get(name, _SVG_PATHS["cube"]).format(color=color)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def make_icon(
    name: str,
    size: int = 18,
    color: str = "#9da5b8",
    active_color: str | None = None,
) -> QIcon:
    """Create a QIcon preserving intended ink contrast in normal, active, and selected states."""
    icon = QIcon()
    normal_pm = render_svg_pixmap(name, size=size, color=color)
    active_pm = (
        render_svg_pixmap(name, size=size, color=active_color)
        if active_color is not None
        else normal_pm
    )
    icon.addPixmap(normal_pm, QIcon.Normal, QIcon.Off)
    icon.addPixmap(active_pm, QIcon.Selected, QIcon.Off)
    icon.addPixmap(active_pm, QIcon.Active, QIcon.Off)
    return icon
