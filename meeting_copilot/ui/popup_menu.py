# -*- coding: utf-8 -*-
"""
Shared Flagship UI Popups for MeetingSense (Architectural Gallery Light)
- FlagshipPopupMenu: Frameless translucent floating menu with soft ambient drop shadow,
  2x HiDPI monochrome vector icons (zero OS emojis), optional brand/status header,
  and smart screen-bounds placement.
- FlagshipAlertDialog: Replaces stock Windows QMessageBox with a cohesive frameless
  rounded card, vector status badge, and clean pill buttons.
"""

import math
from typing import Callable, List, Optional, Tuple
from PySide6.QtCore import Qt, QPoint, QPointF, QRect, QRectF, QSize, QTimer
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from meeting_copilot.ui.design_tokens import C as _LC, FONT_UI, G, R
from meeting_copilot.ui.win_effects import remove_win11_border


def make_menu_icon(kind: str, color_hex: str) -> QIcon:
    """Renders crisp 2x HiDPI monochrome vector icons for all popup menus."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    col = QColor(color_hex)
    pen = QPen(col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "record":
        p.drawRoundedRect(QRectF(12.0, 5.5, 8.0, 13.0), 4.0, 4.0)
        p.drawArc(QRectF(8.5, 11.0, 15.0, 12.0), 180 * 16, 180 * 16)
        p.drawLine(QPointF(16.0, 23.0), QPointF(16.0, 27.0))
        p.drawLine(QPointF(12.0, 27.0), QPointF(20.0, 27.0))
    elif kind == "stop":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(9.0, 9.0, 14.0, 14.0), 3.0, 3.0)
    elif kind == "captions":
        p.drawRoundedRect(QRectF(5.0, 8.5, 22.0, 15.0), 3.0, 3.0)
        p.drawLine(QPointF(9.5, 14.0), QPointF(22.5, 14.0))
        p.drawLine(QPointF(9.5, 18.5), QPointF(18.0, 18.5))
    elif kind == "camera":
        p.drawRoundedRect(QRectF(5.0, 9.5, 14.5, 13.0), 3.0, 3.0)
        tri = QPainterPath()
        tri.moveTo(20.5, 13.5)
        tri.lineTo(27.0, 10.0)
        tri.lineTo(27.0, 22.0)
        tri.lineTo(20.5, 18.5)
        tri.closeSubpath()
        p.drawPath(tri)
    elif kind == "star":
        star = QPainterPath()
        for k in range(10):
            ang = math.radians(-90 + k * 36)
            rr = 10.5 if k % 2 == 0 else 4.6
            pt = QPointF(16.0 + rr * math.cos(ang), 16.0 + rr * math.sin(ang))
            if k == 0:
                star.moveTo(pt)
            else:
                star.lineTo(pt)
        star.closeSubpath()
        p.drawPath(star)
    elif kind == "history":
        p.drawRoundedRect(QRectF(7.0, 5.5, 18.0, 21.0), 3.0, 3.0)
        p.drawLine(QPointF(11.0, 11.5), QPointF(21.0, 11.5))
        p.drawLine(QPointF(11.0, 16.0), QPointF(21.0, 16.0))
        p.drawLine(QPointF(11.0, 20.5), QPointF(17.0, 20.5))
    elif kind == "settings":
        p.drawLine(QPointF(6.0, 10.5), QPointF(26.0, 10.5))
        p.drawLine(QPointF(6.0, 21.5), QPointF(26.0, 21.5))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(10.0, 7.0, 7.0, 7.0))
        p.drawEllipse(QRectF(16.0, 18.0, 7.0, 7.0))
    elif kind == "tools":
        p.drawEllipse(QRectF(6.0, 6.0, 20.0, 20.0))
        p.drawLine(QPointF(16.0, 14.5), QPointF(16.0, 21.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QRectF(14.6, 10.0, 2.8, 2.8))
    elif kind == "globe":
        p.drawEllipse(QRectF(6.0, 6.0, 20.0, 20.0))
        p.drawEllipse(QRectF(11.0, 6.0, 10.0, 20.0))
        p.drawLine(QPointF(6.5, 16.0), QPointF(25.5, 16.0))
    elif kind == "quit":
        p.drawArc(QRectF(7.0, 8.0, 18.0, 18.0), 130 * 16, 280 * 16)
        p.drawLine(QPointF(16.0, 5.5), QPointF(16.0, 15.0))
    elif kind == "locate":
        p.drawEllipse(QRectF(8.5, 8.5, 15.0, 15.0))
        p.drawLine(QPointF(16.0, 4.5), QPointF(16.0, 8.5))
        p.drawLine(QPointF(16.0, 23.5), QPointF(16.0, 27.5))
        p.drawLine(QPointF(4.5, 16.0), QPointF(8.5, 16.0))
        p.drawLine(QPointF(23.5, 16.0), QPointF(27.5, 16.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QRectF(14.0, 14.0, 4.0, 4.0))
    elif kind == "cursor":
        path = QPainterPath()
        path.moveTo(9.0, 6.0)
        path.lineTo(23.0, 15.0)
        path.lineTo(16.5, 16.8)
        path.lineTo(19.5, 24.0)
        path.lineTo(16.2, 25.4)
        path.lineTo(13.2, 18.2)
        path.lineTo(9.0, 22.0)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "memory":
        p.drawRoundedRect(QRectF(9.0, 9.0, 14.0, 14.0), 2.5, 2.5)
        for offset in (12.5, 19.5):
            p.drawLine(QPointF(offset, 5.5), QPointF(offset, 9.0))
            p.drawLine(QPointF(offset, 23.0), QPointF(offset, 26.5))
            p.drawLine(QPointF(5.5, offset), QPointF(9.0, offset))
            p.drawLine(QPointF(23.0, offset), QPointF(26.5, offset))
    elif kind == "pin":
        p.drawLine(QPointF(12.0, 7.0), QPointF(20.0, 7.0))
        p.drawLine(QPointF(13.0, 7.0), QPointF(11.5, 16.0))
        p.drawLine(QPointF(19.0, 7.0), QPointF(20.5, 16.0))
        p.drawLine(QPointF(9.0, 16.0), QPointF(23.0, 16.0))
        p.drawLine(QPointF(16.0, 16.0), QPointF(16.0, 26.5))
    elif kind == "folder":
        path = QPainterPath()
        path.moveTo(5.5, 10.0)
        path.lineTo(5.5, 23.5)
        path.lineTo(26.5, 23.5)
        path.lineTo(26.5, 11.5)
        path.lineTo(15.5, 11.5)
        path.lineTo(13.0, 8.5)
        path.lineTo(7.0, 8.5)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "edit":
        path = QPainterPath()
        path.moveTo(7.0, 25.0)
        path.lineTo(11.5, 24.0)
        path.lineTo(24.5, 11.0)
        path.lineTo(21.0, 7.5)
        path.lineTo(8.0, 20.5)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "trash":
        p.drawLine(QPointF(7.0, 9.5), QPointF(25.0, 9.5))
        p.drawLine(QPointF(13.0, 6.5), QPointF(19.0, 6.5))
        p.drawRoundedRect(QRectF(9.5, 9.5, 13.0, 16.5), 2.0, 2.0)
        p.drawLine(QPointF(13.8, 13.5), QPointF(13.8, 22.0))
        p.drawLine(QPointF(18.2, 13.5), QPointF(18.2, 22.0))
    elif kind == "copy":
        p.drawRoundedRect(QRectF(11.0, 10.5, 14.0, 15.5), 2.5, 2.5)
        path = QPainterPath()
        path.moveTo(11.0, 21.5)
        path.lineTo(7.5, 21.5)
        path.lineTo(7.5, 6.5)
        path.lineTo(20.5, 6.5)
        path.lineTo(20.5, 10.5)
        p.drawPath(path)
    elif kind in ("file_md", "file_doc", "file_html", "file_txt", "file_pdf"):
        path = QPainterPath()
        path.moveTo(8.0, 5.5)
        path.lineTo(19.0, 5.5)
        path.lineTo(24.0, 10.5)
        path.lineTo(24.0, 26.5)
        path.lineTo(8.0, 26.5)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(18.5, 5.5), QPointF(18.5, 11.0))
        p.drawLine(QPointF(18.5, 11.0), QPointF(24.0, 11.0))
        if kind == "file_doc":
            p.drawLine(QPointF(11.5, 16.0), QPointF(20.5, 16.0))
            p.drawLine(QPointF(11.5, 20.5), QPointF(20.5, 20.5))
        elif kind == "file_html":
            p.drawLine(QPointF(13.5, 16.0), QPointF(11.0, 18.5))
            p.drawLine(QPointF(11.0, 18.5), QPointF(13.5, 21.0))
            p.drawLine(QPointF(18.5, 16.0), QPointF(21.0, 18.5))
            p.drawLine(QPointF(21.0, 18.5), QPointF(18.5, 21.0))
        elif kind == "file_pdf":
            p.drawRoundedRect(QRectF(11.5, 15.0, 9.0, 7.0), 1.5, 1.5)
        else:
            p.drawLine(QPointF(11.5, 16.5), QPointF(20.5, 16.5))
            p.drawLine(QPointF(11.5, 21.0), QPointF(17.5, 21.0))
    elif kind == "check":
        p.drawLine(QPointF(8.0, 16.5), QPointF(13.5, 22.0))
        p.drawLine(QPointF(13.5, 22.0), QPointF(24.0, 10.5))

    p.end()
    pm.setDevicePixelRatio(2.0)
    return QIcon(pm)


class FlagshipPopupMenu(QWidget):
    """
    Reusable frameless translucent popup menu with soft ambient shadow,
    crisp 2x vector icons, optional header badge, and checked-state pill.
    """

    def __init__(self, parent: Optional[QWidget] = None, min_width: int = 228):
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
        outer.setContentsMargins(10, 10, 10, 12)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("flagship_popup_card")
        self._card.setMinimumWidth(min_width)
        self._card.setStyleSheet(
            f"QFrame#flagship_popup_card{{background:#FFFFFF; border:1px solid {_LC.line_strong}; border-radius:12px;}}"
        )
        self._cl = QVBoxLayout(self._card)
        self._cl.setContentsMargins(6, 7, 6, 7)
        self._cl.setSpacing(2)
        outer.addWidget(self._card)

    def add_header(self, title: str, badge_text: str = "", badge_fg: str = "", badge_bg: str = "") -> None:
        hdr = QHBoxLayout()
        hdr.setContentsMargins(8, 2, 8, 5)
        hdr.setSpacing(8)
        lbl = QLabel(title, self._card)
        lbl.setStyleSheet(
            f"color:{_LC.ink_primary}; font-family:{FONT_UI}; font-size:12px; font-weight:700; background:transparent;"
        )
        hdr.addWidget(lbl)
        hdr.addStretch()
        if badge_text:
            pill = QLabel(badge_text, self._card)
            pill.setStyleSheet(
                f"background:{badge_bg or _LC.accent_tint}; color:{badge_fg or _LC.accent};"
                f" border-radius:8px; padding:1px 7px; font-family:{FONT_UI}; font-size:10.5px; font-weight:600;"
            )
            hdr.addWidget(pill)
        self._cl.addLayout(hdr)

    def add_separator(self) -> None:
        sep = QFrame(self._card)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{_LC.line_subtle}; border:none; margin:3px 6px;")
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
        btn = QPushButton(label, self._card)
        btn.setFixedHeight(34)
        btn.setEnabled(enabled)
        btn.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

        if not enabled:
            icon_col = _LC.ink_disabled
        elif variant == "primary":
            icon_col = _LC.accent
        elif variant == "danger":
            icon_col = G.rec
        elif checked is True:
            icon_col = _LC.accent
        else:
            icon_col = "#475569"

        btn.setIcon(make_menu_icon(icon_kind, icon_col))
        btn.setIconSize(QSize(15, 15))

        if checked is not None:
            row_lay = QHBoxLayout(btn)
            row_lay.setContentsMargins(0, 0, 10, 0)
            row_lay.addStretch()
            dot = QLabel("ON" if checked else "OFF", btn)
            dot.setFixedHeight(18)
            dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
            dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            if checked:
                dot.setStyleSheet(
                    f"background:{_LC.accent_tint}; color:{_LC.accent}; border-radius:9px;"
                    f" padding:0 7px; font-family:{FONT_UI}; font-size:10px; font-weight:700;"
                )
            else:
                dot.setStyleSheet(
                    f"background:{_LC.bg_sunken}; color:{_LC.ink_tertiary}; border-radius:9px;"
                    f" padding:0 7px; font-family:{FONT_UI}; font-size:10px; font-weight:600;"
                )
            row_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

        right_pad = 48 if checked is not None else 12
        if variant == "danger":
            css = (
                f"QPushButton{{background:transparent; color:{G.rec}; border:none; border-radius:7px;"
                f" text-align:left; padding:0 {right_pad}px 0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;}}"
                f"QPushButton:hover{{background:{_LC.rec_tint}; color:{G.rec};}}"
                f"QPushButton:disabled{{color:{_LC.ink_disabled};}}"
            )
        elif variant == "primary":
            css = (
                f"QPushButton{{background:transparent; color:{_LC.accent}; border:none; border-radius:7px;"
                f" text-align:left; padding:0 {right_pad}px 0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:600;}}"
                f"QPushButton:hover{{background:{_LC.accent_tint}; color:{_LC.accent_hover};}}"
                f"QPushButton:disabled{{color:{_LC.ink_disabled};}}"
            )
        else:
            css = (
                f"QPushButton{{background:transparent; color:{_LC.ink_primary}; border:none; border-radius:7px;"
                f" text-align:left; padding:0 {right_pad}px 0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;}}"
                f"QPushButton:hover{{background:{_LC.bg_sunken}; color:{_LC.ink_primary};}}"
                f"QPushButton:disabled{{color:{_LC.ink_disabled};}}"
            )
        btn.setStyleSheet(css)

        if callback is not None:
            def _run():
                self.close()
                QTimer.singleShot(0, callback)
            btn.clicked.connect(_run)

        self._cl.addWidget(btn)
        return btn

    def popup_at(self, global_pos: QPoint, anchor_above: bool = False) -> None:
        self.adjustSize()
        scr = QGuiApplication.screenAt(global_pos) or QGuiApplication.primaryScreen()
        geom = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        x = global_pos.x() - 10
        y = (global_pos.y() - self.height() + 10) if anchor_above else (global_pos.y() - 6)
        mx = min(max(geom.x() + 6, x), geom.x() + geom.width() - self.width() - 6)
        my = min(max(geom.y() + 6, y), geom.y() + geom.height() - self.height() - 6)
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
        card_r = QRectF(10.0, 10.0, self.width() - 20.0, self.height() - 22.0)
        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(8, 4, 5), (5, 3, 9), (3, 2, 13), (1, 1, 16)]:
            sh = card_r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
            p.setBrush(QColor(15, 23, 42, alpha))
            p.drawRoundedRect(sh, 12.0 + inset * 0.5, 12.0 + inset * 0.5)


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
        self.selected_key: str = buttons[-1][0] if buttons else "cancel"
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
        card.setFixedWidth(400)
        card.setStyleSheet(
            f"QFrame#flagship_alert_card{{background:#FFFFFF; border:1px solid {_LC.line_strong}; border-radius:14px;}}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        # Top row: tone badge + title/message
        top = QHBoxLayout()
        top.setSpacing(14)
        top.setAlignment(Qt.AlignmentFlag.AlignTop)

        badge = QLabel(card)
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if tone == "danger":
            bg_c, fg_c, sym = _LC.rec_tint, G.rec, "!"
        elif tone == "warning":
            bg_c, fg_c, sym = _LC.warning_tint, G.warning, "!"
        else:
            bg_c, fg_c, sym = _LC.accent_tint, _LC.accent, "i"
        badge.setText(sym)
        badge.setStyleSheet(
            f"background:{bg_c}; color:{fg_c}; border-radius:18px;"
            f" font-family:{FONT_UI}; font-size:16px; font-weight:800;"
        )
        top.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(6)
        lbl_t = QLabel(title, card)
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet(
            f"color:{_LC.ink_primary}; font-family:{FONT_UI}; font-size:15px; font-weight:700; background:transparent;"
        )
        lbl_m = QLabel(message, card)
        lbl_m.setWordWrap(True)
        lbl_m.setStyleSheet(
            f"color:{_LC.ink_secondary}; font-family:{FONT_UI}; font-size:12.5px; line-height:1.5; background:transparent;"
        )
        txt_col.addWidget(lbl_t)
        txt_col.addWidget(lbl_m)
        top.addLayout(txt_col, 1)
        lay.addLayout(top)

        # Action buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        for key, label, variant in buttons:
            b = QPushButton(label, card)
            b.setFixedHeight(34)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if variant == "primary":
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.accent}; color:#FFFFFF; border:none; border-radius:8px;"
                    f" padding:0 16px; font-family:{FONT_UI}; font-size:12.5px; font-weight:600;}}"
                    f"QPushButton:hover{{background:{_LC.accent_hover};}}"
                )
            elif variant == "danger":
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.rec_tint}; color:{G.rec}; border:1px solid #FECACA; border-radius:8px;"
                    f" padding:0 14px; font-family:{FONT_UI}; font-size:12.5px; font-weight:600;}}"
                    f"QPushButton:hover{{background:{G.rec}; color:#FFFFFF; border-color:{G.rec};}}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton{{background:{_LC.bg_sunken}; color:{_LC.ink_primary}; border:1px solid {_LC.line_subtle}; border-radius:8px;"
                    f" padding:0 14px; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;}}"
                    f"QPushButton:hover{{background:{_LC.bg_hover};}}"
                )
            b.clicked.connect(lambda _=False, k=key: self._choose(k))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        outer.addWidget(card)
        self.adjustSize()

    def _choose(self, key: str) -> None:
        self.selected_key = key
        self.accept()

    def showEvent(self, ev):
        super().showEvent(ev)
        remove_win11_border(self)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card_r = QRectF(14.0, 14.0, self.width() - 28.0, self.height() - 30.0)
        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(10, 5, 6), (6, 3, 10), (3, 2, 14), (1, 1, 18)]:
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
