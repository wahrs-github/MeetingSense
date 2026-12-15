# -*- coding: utf-8 -*-
"""
Windows 11 Fluent Caption Buttons & Window Controls
Re-usable vector-drawn Microsoft Windows style titlebar controls ('min' | 'max' | 'close')
following the Quiet Studio + Apple Blue design tokens.
"""

from typing import Callable, Optional
from PySide6.QtCore import Qt, QPoint, QRectF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QPushButton
from meeting_copilot.ui.design_tokens import C, R


class WinCaptionButton(QPushButton):
    """
    Microsoft Windows 11 Fluent vector caption button ('min' | 'max' | 'close').
    - Clean vector lines instead of low-res bitmap or emojis.
    - Close button highlights with Windows red (#E5484D / #C42B1C) on hover/pressed.
    - Min / Max buttons highlight with soft neutral hover tone.
    """

    def __init__(
        self,
        kind: str,
        tip: str = "",
        is_maximized_fn: Optional[Callable[[], bool]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.kind = kind
        self._is_max_fn = is_maximized_fn
        self._hover = False
        self._pressed = False
        self.setFixedSize(36, 26)
        if tip:
            self.setToolTip(tip)
            self.setAccessibleName(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.0, 0.0, float(self.width()), float(self.height()))

        # Background fill on hover / pressed
        if self.kind == "close":
            if self._pressed:
                p.setBrush(QColor("#C42B1C"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, float(R.xs), float(R.xs))
            elif self._hover:
                p.setBrush(QColor(C.rec))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, float(R.xs), float(R.xs))
        else:
            if self._pressed:
                p.setBrush(QColor(C.line_strong))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, float(R.xs), float(R.xs))
            elif self._hover:
                p.setBrush(QColor(C.bg_hover))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, float(R.xs), float(R.xs))

        # Vector icon stroke color
        if self.kind == "close" and (self._hover or self._pressed):
            fg = QColor("#FFFFFF")
        elif self._hover or self._pressed:
            fg = QColor(C.ink_primary)
        else:
            fg = QColor(C.ink_secondary)

        p.setPen(QPen(fg, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)

        cx, cy = self.width() / 2.0, self.height() / 2.0

        if self.kind == "min":
            p.drawLine(QPoint(int(cx - 5), int(cy + 2)), QPoint(int(cx + 5), int(cy + 2)))
        elif self.kind == "max":
            if self._is_max_fn and self._is_max_fn():
                # Restore: overlapping two rectangles
                p.drawRect(QRectF(cx - 4.5, cy - 2.5, 7.0, 7.0))
                p.drawLine(QPoint(int(cx - 2), int(cy - 3)), QPoint(int(cx - 2), int(cy - 5)))
                p.drawLine(QPoint(int(cx - 2), int(cy - 5)), QPoint(int(cx + 5), int(cy - 5)))
                p.drawLine(QPoint(int(cx + 5), int(cy - 5)), QPoint(int(cx + 5), int(cy + 2)))
                p.drawLine(QPoint(int(cx + 3), int(cy + 2)), QPoint(int(cx + 5), int(cy + 2)))
            else:
                p.drawRoundedRect(QRectF(cx - 4.5, cy - 4.5, 9.0, 9.0), 1.0, 1.0)
        elif self.kind == "close":
            arm = 4.2
            p.drawLine(QPoint(int(cx - arm), int(cy - arm)), QPoint(int(cx + arm), int(cy + arm)))
            p.drawLine(QPoint(int(cx + arm), int(cy - arm)), QPoint(int(cx - arm), int(cy + arm)))
