# -*- coding: utf-8 -*-
"""
Shared Flagship UI Popups for MeetingSense (Linear / macOS Sonoma Craft)
- FlagshipPopupMenu: Frameless translucent floating card with ultra-fine hairline border,
  tight ambient shadow, crisp Lucide 24x24 SVG icons at native DPR, anti-aliased native
  Chinese typography (zero Windows ClearType jaggedness on translucent windows),
  primary CTA pill row, minimal status dot header, and sleek mini toggle switch.
- FlagshipAlertDialog: Cohesive Architectural Gallery Light replacement for stock QMessageBox.
"""

import re
from collections import OrderedDict
from typing import Callable, List, Optional, Tuple
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from meeting_copilot.ui.design_tokens import C as _LC, FONT_UI, G
from meeting_copilot.ui.win_effects import remove_win11_border


def _escape_qt_ampersand(text: str) -> str:
    """Idempotently escapes single '&' to '&&' so Qt never eats '&' as a mnemonic."""
    return re.sub(r"(?<!&)&(?!&)", "&&", str(text or ""))


_RESOLVED_UI_FAMILY: Optional[str] = None


def _default_ui_family() -> str:
    global _RESOLVED_UI_FAMILY
    if _RESOLVED_UI_FAMILY is not None:
        return _RESOLVED_UI_FAMILY
    try:
        from PySide6.QtGui import QFontDatabase
        fams = set(QFontDatabase.families())
        for cand in ("Noto Sans SC", "HarmonyOS Sans SC", "MiSans", "PingFang SC", "Microsoft YaHei UI"):
            if cand in fams:
                _RESOLVED_UI_FAMILY = cand
                return cand
    except Exception:
        pass
    _RESOLVED_UI_FAMILY = "Microsoft YaHei UI"
    return _RESOLVED_UI_FAMILY


def _crisp_font(px: int, bold: bool = False, family: Optional[str] = None) -> QFont:
    """
    Returns an explicitly anti-aliased QFont preferring Noto Sans SC (with graceful fallback
    to Microsoft YaHei UI) and NoSubpixelAntialias for silk-smooth Google Material / macOS text.
    """
    f = QFont(family or _default_ui_family())
    f.setPixelSize(int(px))
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    f.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias
    )
    return f


crisp_font = _crisp_font


_CRISP_TEXT_CACHE: "OrderedDict[tuple, QImage]" = OrderedDict()
_CRISP_TEXT_CACHE_MAX = 160


def draw_crisp_text(
    painter: QPainter,
    rect: QRectF,
    flags: Qt.AlignmentFlag,
    text: str,
    font: QFont,
    color: QColor,
) -> None:
    """
    Renders zero-ClearType, macOS Retina-grade grayscale anti-aliased text onto any
    WA_TranslucentBackground widget by rasterizing into a cached HiDPI Format_ARGB32_Premultiplied
    QImage (bypassing Qt6 Windows QBackingStore GDI/ClearType RGB subpixel fringing).
    """
    txt = str(text or "")
    if not txt:
        return
    w = max(1, int(round(rect.width())))
    h = max(1, int(round(rect.height())))
    dev = painter.device()
    try:
        dpr = max(2.0, float(dev.devicePixelRatioF())) if dev is not None else 2.0
    except Exception:
        scr = QGuiApplication.primaryScreen()
        dpr = max(2.0, float(scr.devicePixelRatio())) if scr else 2.0
    dpr_k = round(dpr, 2)
    qc = QColor(color)
    key = (
        txt,
        font.family(),
        font.pixelSize(),
        font.pointSize(),
        int(font.weight()),
        qc.rgba(),
        w,
        h,
        int(flags),
        dpr_k,
    )
    img = _CRISP_TEXT_CACHE.get(key)
    if img is not None:
        _CRISP_TEXT_CACHE.move_to_end(key)
    else:
        pw = max(1, int(round(w * dpr_k)))
        ph = max(1, int(round(h * dpr_k)))
        img = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr_k)
        img.fill(Qt.GlobalColor.transparent)
        ip = QPainter(img)
        ip.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        ip.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        ip.setPen(qc)
        ip.setFont(font)
        ip.drawText(QRectF(0.0, 0.0, float(w), float(h)), flags, txt)
        ip.end()
        _CRISP_TEXT_CACHE[key] = img
        if len(_CRISP_TEXT_CACHE) > _CRISP_TEXT_CACHE_MAX:
            _CRISP_TEXT_CACHE.popitem(last=False)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(rect.topLeft(), img)
    painter.restore()


def apply_crisp_font_strategy(root: QWidget) -> None:
    """Applies PreferAntialias | NoSubpixelAntialias to a frameless translucent window and its descendants."""
    try:
        strategy = QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias
        rf = QFont(root.font())
        rf.setStyleStrategy(strategy)
        root.setFont(rf)
        for child in root.findChildren(QWidget):
            cf = QFont(child.font())
            cf.setStyleStrategy(strategy)
            child.setFont(cf)
    except Exception:
        pass


# Authentic Lucide 24x24 SVG icon inner paths (MIT licensed, refined 1.75 stroke weight)
_LUCIDE_PATHS = {
    "record": (
        '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>'
        '<path d="M19 10v2a7 7 0 0 1-14 0v-2"/>'
        '<line x1="12" x2="12" y1="19" y2="22"/>'
    ),
    "stop": '<rect width="12" height="12" x="6" y="6" rx="2.5" fill="currentColor" stroke="none"/>',
    "captions": (
        '<rect width="18" height="14" x="3" y="5" rx="2" ry="2"/>'
        '<path d="M7 15h4M15 15h2M7 11h2M13 11h4"/>'
    ),
    "camera": (
        '<path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/>'
        '<rect x="2" y="6" width="14" height="12" rx="2"/>'
    ),
    "star": '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
    "history": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>'
    ),
    "settings": (
        '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/>'
        '<line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/>'
        '<line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/>'
        '<line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/>'
        '<line x1="16" x2="16" y1="18" y2="22"/>'
    ),
    "tools": (
        '<circle cx="12" cy="12" r="10"/>'
        '<path d="M12 16v-4"/><path d="M12 8h.01"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="10"/>'
        '<path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/>'
        '<path d="M2 12h20"/>'
    ),
    "quit": (
        '<path d="M12 2v10"/>'
        '<path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>'
    ),
    "locate": (
        '<circle cx="12" cy="12" r="10"/>'
        '<line x1="22" x2="18" y1="12" y2="12"/><line x1="6" x2="2" y1="12" y2="12"/>'
        '<line x1="12" x2="12" y1="6" y2="2"/><line x1="12" x2="12" y1="22" y2="18"/>'
    ),
    "cursor": (
        '<path d="M14 4.1 12 6"/><path d="m5.1 8-2.9-.8"/><path d="m6 12-1.9 2"/>'
        '<path d="M7.2 2.2 8 5.1"/>'
        '<path d="M9.037 9.69a.498.498 0 0 1 .653-.653l11 4.5a.5.5 0 0 1-.074.949l-4.349 1.041a1 1 0 0 0-.74.739l-1.04 4.35a.5.5 0 0 1-.95.074z"/>'
    ),
    "memory": (
        '<rect width="16" height="16" x="4" y="4" rx="2"/>'
        '<rect width="6" height="6" x="9" y="9" rx="1"/>'
        '<path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/>'
        '<path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>'
    ),
    "pin": (
        '<path d="M12 17v5"/>'
        '<path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'
    ),
    "folder_tag": (
        '<path d="M12 10v6"/><path d="M9 13h6"/>'
        '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'
    ),
    "folder_open": (
        '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>'
    ),
    "folder": (
        '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'
    ),
    "edit": (
        '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'
        '<path d="m15 5 4 4"/>'
    ),
    "trash": (
        '<path d="M3 6h18"/>'
        '<path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>'
        '<path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>'
        '<line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>'
    ),
    "refresh": (
        '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/>'
        '<path d="M21 3v5h-5"/>'
        '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/>'
        '<path d="M8 16H3v5"/>'
    ),
    "copy": (
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    "file_md": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>'
    ),
    "file_doc": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="M9 13v-1h6v1"/><path d="M12 12v6"/><path d="M11 18h2"/>'
    ),
    "file_html": (
        '<path d="M4 22h14a2 2 0 0 0 2-2V7l-5-5H6a2 2 0 0 0-2 2v4"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<path d="m5 12-3 3 3 3"/><path d="m9 18 3-3-3-3"/>'
    ),
    "file_txt": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<line x1="8" x2="16" y1="13" y2="13"/><line x1="8" x2="13" y1="17" y2="17"/>'
    ),
    "file_pdf": (
        '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
        '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
        '<circle cx="10" cy="13" r="1.5"/><path d="m20 17-3.5-3.5a1.5 1.5 0 0 0-2.1 0L9 19"/>'
    ),
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "alert": (
        '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
        '<path d="M12 9v4"/><path d="M12 17h.01"/>'
    ),
    "info": (
        '<circle cx="12" cy="12" r="10"/>'
        '<path d="M12 16v-4"/><path d="M12 8h.01"/>'
    ),
    "search": (
        '<circle cx="11" cy="11" r="8"/>'
        '<path d="m21 21-4.3-4.3"/>'
    ),
    "play": '<polygon points="6 4 20 12 6 20 6 4" fill="currentColor" stroke="none"/>',
    "pause": (
        '<rect x="6" y="4" width="4" height="16" rx="1.2" fill="currentColor" stroke="none"/>'
        '<rect x="14" y="4" width="4" height="16" rx="1.2" fill="currentColor" stroke="none"/>'
    ),
    "volume": (
        '<path d="M11 4.702a.705.705 0 0 0-1.203-.498L6.413 7.587A1.4 1.4 0 0 1 5.416 8H3a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2.416a1.4 1.4 0 0 1 .997.413l3.383 3.384A.705.705 0 0 0 11 19.298z"/>'
        '<path d="M16 9a5 5 0 0 1 0 6"/>'
        '<path d="M19.364 18.364a9 9 0 0 0 0-12.728"/>'
    ),
    "volume_mute": (
        '<path d="M11 4.702a.705.705 0 0 0-1.203-.498L6.413 7.587A1.4 1.4 0 0 1 5.416 8H3a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2.416a1.4 1.4 0 0 1 .997.413l3.383 3.384A.705.705 0 0 0 11 19.298z"/>'
        '<line x1="22" x2="16" y1="9" y2="15"/>'
        '<line x1="16" x2="22" y1="9" y2="15"/>'
    ),
    "sparkles": (
        '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/>'
    ),
    "chevron_down": '<path d="m6 9 6 6 6-6"/>',
    "chevron_right": '<path d="m9 18 6-6-6-6"/>',
    "upload": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<polyline points="17 8 12 3 7 8"/>'
        '<line x1="12" x2="12" y1="3" y2="15"/>'
    ),
    "download": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<polyline points="7 10 12 15 17 10"/>'
        '<line x1="12" x2="12" y1="15" y2="3"/>'
    ),
    "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
    "video": (
        '<path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/>'
        '<rect x="2" y="6" width="14" height="12" rx="2"/>'
    ),
    "user_plus": (
        '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/>'
        '<circle cx="9" cy="7" r="4"/>'
        '<line x1="19" x2="19" y1="8" y2="14"/>'
        '<line x1="22" x2="16" y1="11" y2="11"/>'
    ),
    "shield": (
        '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>'
        '<path d="m9 12 2 2 4-4"/>'
    ),
    "star_filled": '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" fill="currentColor"/>',
}

_ICON_CACHE: dict = {}
_PIXMAP_CACHE: dict = {}


def make_menu_pixmap(
    kind: str,
    color_hex: str,
    size: int = 15,
    pad_left: int = 0,
    pad_right: int = 0,
) -> QPixmap:
    """Renders a razor-sharp Lucide 24x24 SVG QPixmap at exact native screen DPR with optional horizontal breathing pad."""
    scr = QGuiApplication.primaryScreen()
    dpr = max(2.0, float(scr.devicePixelRatio())) if scr else 2.0
    pl = max(0, int(pad_left))
    pr = max(0, int(pad_right))
    cache_key = (kind, color_hex, size, pl, pr, round(dpr, 2))
    cached = _PIXMAP_CACHE.get(cache_key)
    if cached is not None:
        return cached

    inner = _LUCIDE_PATHS.get(kind, _LUCIDE_PATHS["tools"])
    svg_xml = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"'
        f' fill="none" stroke="{color_hex}" stroke-width="1.5"'
        f' stroke-linecap="round" stroke-linejoin="round" color="{color_hex}">'
        f'{inner}</svg>'
    ).encode("utf-8")

    icon_px = max(12, int(round(size * dpr)))
    total_w_px = max(icon_px, int(round((size + pl + pr) * dpr)))
    pm = QPixmap(total_w_px, icon_px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer = QSvgRenderer(svg_xml)
    renderer.render(p, QRectF(float(pl) * dpr, 0.0, float(icon_px), float(icon_px)))
    p.end()
    pm.setDevicePixelRatio(dpr)
    _PIXMAP_CACHE[cache_key] = pm
    return pm


def make_menu_icon(
    kind: str,
    color_hex: str,
    size: int = 16,
    pad_left: int = 0,
    pad_right: int = 0,
) -> QIcon:
    """Renders razor-sharp Lucide 24x24 SVG QIcon at exact native screen DPR."""
    scr = QGuiApplication.primaryScreen()
    dpr = max(2.0, float(scr.devicePixelRatio())) if scr else 2.0
    pl = max(0, int(pad_left))
    pr = max(0, int(pad_right))
    cache_key = (kind, color_hex, size, pl, pr, round(dpr, 2))
    cached = _ICON_CACHE.get(cache_key)
    if cached is not None:
        return cached
    icon = QIcon(make_menu_pixmap(kind, color_hex, size=size, pad_left=pl, pad_right=pr))
    _ICON_CACHE[cache_key] = icon
    return icon


class _MiniTogglePill(QWidget):
    """Sleek macOS/Linear mini toggle switch (28x16px) for boolean menu items."""

    def __init__(self, checked: bool, parent=None):
        super().__init__(parent)
        self._checked = bool(checked)
        self.setFixedSize(28, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(_LC.accent) if self._checked else QColor("#CBD5E1"))
        p.drawRoundedRect(QRectF(0.0, 0.0, 28.0, 16.0), 8.0, 8.0)
        knob_x = 14.0 if self._checked else 2.0
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(knob_x, 2.0, 12.0, 12.0))


class _MenuRowButton(QPushButton):
    """
    Custom Linear/Raycast-grade menu row with dedicated icon slot (10px breathing gap),
    silk-smooth anti-aliased Microsoft YaHei UI text, and optional macOS mini toggle switch.
    Supports `primary` (solid cobalt CTA pill), `accent` (soft blue highlight),
    `danger` (refined crimson), and `normal` (clean slate).
    """

    def __init__(
        self,
        label: str,
        icon_kind: str,
        variant: str = "normal",
        enabled: bool = True,
        checked: Optional[bool] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__("", parent)
        self._variant = variant
        self._hovered = False
        self._label_text = str(label or "")
        self.setEnabled(enabled)
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.setFixedHeight(36 if variant == "primary" else 34)
        self.setStyleSheet("QPushButton{background:transparent; border:none; padding:0;}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(12)

        if not enabled:
            icon_col = "#9AA0A6"
            text_col = "#9AA0A6"
        elif variant == "primary":
            icon_col = "#FFFFFF"
            text_col = "#FFFFFF"
        elif variant == "accent":
            icon_col = _LC.accent
            text_col = _LC.accent
        elif variant == "danger":
            icon_col = "#E11D48"
            text_col = "#E11D48"
        else:
            icon_col = "#5F6368"
            text_col = "#3C4043"

        self._icon_lbl = QLabel(self)
        self._icon_lbl.setFixedSize(18, 18)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setPixmap(make_menu_pixmap(icon_kind, icon_col, size=17))
        self._icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._icon_lbl.setStyleSheet("background:transparent; border:none;")
        lay.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self._text_lbl = QLabel(self._label_text, self)
        self._text_lbl.setFont(_crisp_font(13, bold=(variant == "primary")))
        self._text_lbl.setStyleSheet(f"color:{text_col}; background:transparent; border:none;")
        self._text_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._text_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        if checked is not None:
            lay.addSpacing(8)
            lay.addWidget(_MiniTogglePill(checked, self), 0, Qt.AlignmentFlag.AlignVCenter)

    def text(self) -> str:
        return self._label_text

    def enterEvent(self, ev):
        if self.isEnabled():
            self._hovered = True
            self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hovered = False
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(0.0, 0.0, float(self.width()), float(self.height()))

        if self._variant == "primary":
            bg = QColor("#1D4ED8") if (self._hovered and self.isEnabled()) else QColor("#2563EB")
            if not self.isEnabled():
                bg = QColor("#CBD5E1")
            p.setBrush(bg)
            p.drawRoundedRect(r, 8.5, 8.5)
        elif self._hovered and self.isEnabled():
            if self._variant == "danger":
                p.setBrush(QColor("#FFF1F2"))
            elif self._variant == "accent":
                p.setBrush(QColor("#EFF6FF"))
            else:
                p.setBrush(QColor("#F1F5F9"))
            p.drawRoundedRect(r, 7.5, 7.5)


class FlagshipPopupMenu(QWidget):
    """
    Reusable Linear/macOS Sonoma-style frameless translucent popup menu.
    Zero Windows GDI font aliasing, crisp Lucide SVG icons, refined hairline border,
    and smart anchor placement that never overlaps the trigger orb or clips off-screen.
    """

    def __init__(self, parent: Optional[QWidget] = None, min_width: int = 224):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 14)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("flagship_popup_card")
        self._card.setMinimumWidth(min_width)
        self._card.setStyleSheet(
            "QFrame#flagship_popup_card{"
            "background:#FFFFFF;"
            "border:1px solid rgba(15, 23, 42, 0.09);"
            "border-radius:13px;"
            "}"
        )
        self._cl = QVBoxLayout(self._card)
        self._cl.setContentsMargins(7, 8, 7, 7)
        self._cl.setSpacing(2)
        outer.addWidget(self._card)

    def add_header(self, title: str, badge_text: str = "", badge_fg: str = "", badge_bg: str = "") -> None:
        hdr = QHBoxLayout()
        hdr.setContentsMargins(9, 2, 9, 6)
        hdr.setSpacing(6)

        lbl = QLabel(title, self._card)
        lbl.setFont(_crisp_font(12, bold=True))
        lbl.setStyleSheet("color:#0F172A; background:transparent; border:none;")
        hdr.addWidget(lbl)
        hdr.addStretch()

        if badge_text:
            dot_col = badge_fg or G.success
            clean_txt = str(badge_text).lstrip("● ").strip()

            status_row = QHBoxLayout()
            status_row.setContentsMargins(0, 0, 0, 0)
            status_row.setSpacing(5)

            dot = QLabel(self._card)
            dot.setFixedSize(7, 7)
            dot.setStyleSheet(f"background:{dot_col}; border-radius:3px; border:none;")
            status_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

            st_lbl = QLabel(clean_txt, self._card)
            st_lbl.setFont(_crisp_font(11, bold=False))
            st_lbl.setStyleSheet("color:#64748B; background:transparent; border:none;")
            status_row.addWidget(st_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            hdr.addLayout(status_row)

        self._cl.addLayout(hdr)

    def add_separator(self) -> None:
        sep = QFrame(self._card)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:rgba(15, 23, 42, 0.07); border:none; margin:4px 8px;")
        self._cl.addWidget(sep)

    def add_item(
        self,
        label: str,
        icon_kind: str,
        callback: Optional[Callable[[], None]] = None,
        variant: str = "normal",
        enabled: bool = True,
        checked: Optional[bool] = None,
    ) -> QPushButton:
        row = _MenuRowButton(
            label=label,
            icon_kind=icon_kind,
            variant=variant,
            enabled=enabled,
            checked=checked,
            parent=self._card,
        )
        if callback is not None:
            def _run():
                self.close()
                QTimer.singleShot(0, callback)
            row.clicked.connect(_run)
        if variant == "primary":
            wrap = QHBoxLayout()
            wrap.setContentsMargins(2, 2, 2, 2)
            wrap.addWidget(row)
            self._cl.addLayout(wrap)
        else:
            self._cl.addWidget(row)
        return row

    def popup_at(
        self,
        global_pos: QPoint,
        anchor_above: bool = False,
        avoid_rect: Optional[QRect] = None,
    ) -> None:
        self.adjustSize()
        scr = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
        geom = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)

        if avoid_rect is not None and avoid_rect.isValid():
            # Place cleanly beside the floating orb/capsule without covering it!
            gap = 2
            card_w = self.width()
            card_h = self.height()
            # Prefer opening to the left if trigger is on the right half of screen
            if avoid_rect.center().x() >= geom.center().x():
                x = avoid_rect.left() - card_w + 10 - gap
                if x < geom.x() + 4:
                    x = avoid_rect.right() - 10 + gap
            else:
                x = avoid_rect.right() - 10 + gap
                if x + card_w > geom.x() + geom.width() - 4:
                    x = avoid_rect.left() - card_w + 10 - gap
            y = avoid_rect.top() - 8
        else:
            x = global_pos.x() - 12
            y = (global_pos.y() - self.height() + 10) if anchor_above else (global_pos.y() - 6)

        mx = min(max(geom.x() + 4, x), geom.x() + geom.width() - self.width() - 4)
        my = min(max(geom.y() + 4, y), geom.y() + geom.height() - self.height() - 4)
        self.move(mx, my)
        self.show()
        self.raise_()
        self.activateWindow()

    def showEvent(self, ev):
        super().showEvent(ev)
        remove_win11_border(self)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card_r = QRectF(12.0, 10.0, self.width() - 24.0, self.height() - 24.0)
        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(9, 5, 4), (6, 3, 7), (3, 2, 10), (1, 1, 13)]:
            sh = card_r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
            p.setBrush(QColor(15, 23, 42, alpha))
            p.drawRoundedRect(sh, 13.0 + inset * 0.45, 13.0 + inset * 0.45)


class FlagshipAlertDialog(QDialog):
    """
    Cohesive Architectural Gallery Light replacement for stock Windows QMessageBox.
    """

    def __init__(
        self,
        title: str,
        message: str,
        buttons: List[Tuple[str, str, str]],
        tone: str = "info",
        parent: Optional[QWidget] = None,
    ):
        """
        buttons: list of (key, label, variant) where variant in {"primary", "danger", "secondary"}
        tone: "info" | "warning" | "danger"
        """
        super().__init__(parent)
        self._cancel_key: str = "cancel"
        for k, _, v in buttons:
            if k in ("cancel", "no", "wait") or v == "secondary":
                self._cancel_key = k
                break
        else:
            if buttons:
                self._cancel_key = buttons[0][0]
        self.selected_key: str = self._cancel_key
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 16)

        card = QFrame(self)
        card.setObjectName("flagship_alert_card")
        card.setMinimumWidth(440)
        card.setMaximumWidth(520)
        card.setStyleSheet(
            "QFrame#flagship_alert_card{background:#FFFFFF; border:1px solid rgba(15, 23, 42, 0.10); border-radius:14px;}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(14)
        top.setAlignment(Qt.AlignmentFlag.AlignTop)

        badge = QLabel(card)
        badge.setFixedSize(38, 38)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if tone == "danger":
            bg_c, fg_c, ic_kind = _LC.rec_tint, G.rec, "alert"
        elif tone == "warning":
            bg_c, fg_c, ic_kind = _LC.warning_tint, G.warning, "alert"
        else:
            bg_c, fg_c, ic_kind = _LC.accent_tint, _LC.accent, "info"
        badge.setPixmap(make_menu_pixmap(ic_kind, fg_c, size=18))
        badge.setStyleSheet(f"background:{bg_c}; border-radius:19px;")
        top.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(6)
        lbl_t = QLabel(title, card)
        lbl_t.setWordWrap(True)
        lbl_t.setFont(_crisp_font(15, bold=True))
        lbl_t.setStyleSheet(f"color:{_LC.ink_primary}; background:transparent;")
        lbl_m = QLabel(message, card)
        lbl_m.setWordWrap(True)
        lbl_m.setFont(_crisp_font(13, bold=False))
        lbl_m.setStyleSheet(f"color:{_LC.ink_secondary}; background:transparent;")
        txt_col.addWidget(lbl_t)
        txt_col.addWidget(lbl_m)
        top.addLayout(txt_col, 1)
        lay.addLayout(top)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        default_btn: Optional[QPushButton] = None
        fallback_safe_btn: Optional[QPushButton] = None
        for key, label, variant in buttons:
            b = QPushButton(_escape_qt_ampersand(label), card)
            b.setFixedHeight(34)
            b.setAutoDefault(False)
            b.setDefault(False)
            b.setFont(_crisp_font(12, bold=(variant in ("primary", "danger"))))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if variant == "primary":
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.accent}; color:#FFFFFF; border:none; border-radius:8px; padding:0 16px;}}"
                    f"QPushButton:hover{{background:{_LC.accent_hover};}}"
                )
                if default_btn is None:
                    default_btn = b
            elif variant == "danger":
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.rec_tint}; color:{G.rec}; border:1px solid #FECACA; border-radius:8px; padding:0 14px;}}"
                    f"QPushButton:hover{{background:{G.rec}; color:#FFFFFF; border-color:{G.rec};}}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.bg_sunken}; color:{_LC.ink_primary}; border:1px solid {_LC.line_subtle}; border-radius:8px; padding:0 14px;}}"
                    f"QPushButton:hover{{background:{_LC.bg_hover};}}"
                )
                if fallback_safe_btn is None:
                    fallback_safe_btn = b
            b.clicked.connect(lambda _=False, k=key: self._choose(k))
            btn_row.addWidget(b)
        safe_default = default_btn or fallback_safe_btn
        if safe_default is not None:
            safe_default.setAutoDefault(True)
            safe_default.setDefault(True)
            safe_default.setFocus()
        lay.addLayout(btn_row)

        outer.addWidget(card)
        self.adjustSize()

    def _choose(self, key: str) -> None:
        self.selected_key = key
        self.accept()

    def reject(self) -> None:
        self.selected_key = self._cancel_key
        super().reject()

    def showEvent(self, ev):
        super().showEvent(ev)
        remove_win11_border(self)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card_r = QRectF(14.0, 14.0, self.width() - 28.0, self.height() - 30.0)
        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(10, 5, 5), (6, 3, 9), (3, 2, 13), (1, 1, 17)]:
            sh = card_r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
            p.setBrush(QColor(15, 23, 42, alpha))
            p.drawRoundedRect(sh, 14.0 + inset * 0.5, 14.0 + inset * 0.5)


def show_flagship_alert(
    title: str,
    message: str,
    buttons: List[Tuple[str, str, str]],
    tone: str = "info",
    parent: Optional[QWidget] = None,
) -> str:
    dlg = FlagshipAlertDialog(title=title, message=message, buttons=buttons, tone=tone, parent=parent)
    dlg.exec()
    return dlg.selected_key
