# -*- coding: utf-8 -*-
"""
Apple FaceTime Style Picture-in-Picture (PiP) Camera Window
- Pure edge-to-edge rounded video canvas (16px radius)
- Supports Dual-Camera side-by-side ("both") and Single-Camera ("cam1", "cam2") views
- Top-right quick controls: Switch Camera (双摄/镜头1/镜头2), Mirror Flip (镜像), Expand (⤢), Close (✕)
"""

import time
from typing import Optional
from PySide6.QtCore import Qt, QPoint, QPointF, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
)
from meeting_copilot.ui.win_effects import remove_win11_border
from meeting_copilot.i18n import tr, is_english
from meeting_copilot.ui.design_tokens import C as _LC, G, R
from meeting_copilot.ui.popup_menu import crisp_font, draw_crisp_text


class CameraPiPWindow(QWidget):
    """
    Apple FaceTime-inspired edge-to-edge rounded PiP video window.
    """

    switch_view_requested = Signal()
    mirror_toggle_requested = Signal()
    manual_capture_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self.camera_view = "both"  # "both", "cam1", "cam2"
        self.is_expanded = False
        self.is_mirrored = True
        self.is_fullscreen = False
        self._pip_geometry = None

        self._drag_pos = QPoint()
        self._current_qimage: QImage = None
        self.has_face = False
        self.has_text = False
        self._text_roi: Optional[dict] = None
        self._hovered = False
        self._hover_btn = None  # "cam", "mirror", "expand", or "close"

        self._flash_alpha = 0
        self._flash_timer = QTimer(self)
        self._flash_timer.timeout.connect(self._on_flash_tick)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(45)
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self._anim_timer.start()

        self._apply_view_size(reposition_top_right=True)

    def _on_anim_tick(self):
        if self._current_qimage is None and self.isVisible():
            self.update()

    def _get_target_dimensions(self):
        if self.camera_view == "both":
            return (840, 320) if self.is_expanded else (500, 195)
        return (680, 420) if self.is_expanded else (380, 235)

    def set_camera_view_mode(self, view_mode: str):
        if view_mode in ("both", "cam1", "cam2"):
            if self.camera_view != view_mode:
                self._text_roi = None
            self.camera_view = view_mode
            self._apply_view_size(reposition_top_right=False)

    def _current_screen(self):
        return (
            QGuiApplication.screenAt(self.frameGeometry().center())
            or self.screen()
            or QApplication.primaryScreen()
        )

    def reset_state(self):
        """Resets perception badges, flash overlay, and stale frame buffers for a new session."""
        self.has_face = False
        self.has_text = False
        self._text_roi = None
        self._flash_alpha = 0
        self._flash_timer.stop()
        self._current_qimage = None
        self._rgb_ref = None
        self._hover_btn = None
        self._hovered = False
        if self.is_fullscreen:
            self.is_fullscreen = False
        self.is_expanded = False
        self._apply_view_size(reposition_top_right=True)
        self.update()

    def set_mirrored_state(self, mirrored: bool):
        new_m = bool(mirrored)
        if self.is_mirrored != new_m:
            self._text_roi = None
        self.is_mirrored = new_m
        self.update()

    def set_text_roi(self, roi: Optional[dict]):
        """Updates the live effective text/whiteboard ROI overlay (or clears it when None)."""
        self._text_roi = dict(roi) if isinstance(roi, dict) else None
        if self.isVisible():
            self.update()

    def _draw_text_roi_overlay(self, painter: QPainter, video_rect: QRectF):
        """Draws the live auto-detected text/whiteboard ROI box or perspective quad over video_rect."""
        roi = self._text_roi
        if not roi or video_rect.width() < 20.0 or video_rect.height() < 20.0:
            return

        # Verify ROI dual/single layout matches the currently displayed QImage aspect ratio
        if self._current_qimage is not None and not self._current_qimage.isNull():
            img_is_dual = self._current_qimage.width() >= int(self._current_qimage.height() * 2.15)
            if bool(roi.get("is_dual", False)) != img_is_dual:
                return

        # Skip full-lens overlay wash (> 90% of active lens or explicitly flagged is_full_lens)
        if bool(roi.get("is_full_lens", False)):
            return
        nr_chk = roi.get("norm_rect")
        if nr_chk and len(nr_chk) == 4 and not roi.get("should_dewarp", False):
            active_lens_norm_area = 0.5 if bool(roi.get("is_dual", False)) else 1.0
            roi_norm_area = max(0.0, float(nr_chk[2]) - float(nr_chk[0])) * max(0.0, float(nr_chk[3]) - float(nr_chk[1]))
            if roi_norm_area / active_lens_norm_area > 0.90:
                return

        vx, vy, vw, vh = video_rect.x(), video_rect.y(), video_rect.width(), video_rect.height()
        norm_quad = roi.get("norm_quad")
        should_dewarp = bool(roi.get("should_dewarp", False))

        painter.save()
        accent_border = QColor(52, 211, 153, 225)   # Crisp emerald
        accent_corner = QColor(110, 231, 183, 250)  # Bright mint corners
        accent_fill = QColor(16, 185, 129, 26)      # Subtle translucent wash

        label_anchor = None

        if norm_quad and len(norm_quad) == 4:
            pts = [
                QPointF(vx + float(px) * vw, vy + float(py) * vh)
                for px, py in norm_quad
            ]
            poly = QPolygonF(pts)
            painter.setBrush(accent_fill)
            painter.setPen(QPen(accent_border, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPolygon(poly)

            # Corner nodes
            painter.setBrush(accent_corner)
            painter.setPen(Qt.PenStyle.NoPen)
            r_dot = 3.5 if self.is_fullscreen else 2.6
            for pt in pts:
                painter.drawEllipse(pt, r_dot, r_dot)

            min_x = min(p.x() for p in pts)
            min_y = min(p.y() for p in pts)
            label_anchor = QPointF(min_x, min_y)
        else:
            norm_rect = roi.get("norm_rect")
            if not norm_rect or len(norm_rect) != 4:
                painter.restore()
                return
            nx1, ny1, nx2, ny2 = [float(v) for v in norm_rect]
            rx1 = vx + nx1 * vw
            ry1 = vy + ny1 * vh
            rx2 = vx + nx2 * vw
            ry2 = vy + ny2 * vh
            bw = rx2 - rx1
            bh = ry2 - ry1
            if bw < 12.0 or bh < 10.0:
                painter.restore()
                return

            box_rect = QRectF(rx1, ry1, bw, bh)
            painter.setBrush(accent_fill)
            painter.setPen(QPen(accent_border, 1.6))
            painter.drawRoundedRect(box_rect, 4.0, 4.0)

            # Crisp L-shaped scanner corner brackets
            arm = max(7.0, min(18.0, min(bw, bh) * 0.18))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent_corner, 2.6 if self.is_fullscreen else 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            # Top-left
            painter.drawLine(QPointF(rx1, ry1 + arm), QPointF(rx1, ry1))
            painter.drawLine(QPointF(rx1, ry1), QPointF(rx1 + arm, ry1))
            # Top-right
            painter.drawLine(QPointF(rx2 - arm, ry1), QPointF(rx2, ry1))
            painter.drawLine(QPointF(rx2, ry1), QPointF(rx2, ry1 + arm))
            # Bottom-left
            painter.drawLine(QPointF(rx1, ry2 - arm), QPointF(rx1, ry2))
            painter.drawLine(QPointF(rx1, ry2), QPointF(rx1 + arm, ry2))
            # Bottom-right
            painter.drawLine(QPointF(rx2 - arm, ry2), QPointF(rx2, ry2))
            painter.drawLine(QPointF(rx2, ry2), QPointF(rx2, ry2 - arm))

            label_anchor = QPointF(rx1, ry1)

        # Compact floating badge strictly below the top 42px status/control bar so it never collides with pills/buttons
        if label_anchor is not None and vw >= 220.0:
            en = is_english()
            if should_dewarp:
                tag_text = "Auto-Dewarp" if en else "透视拉直"
            else:
                tag_text = "Text ROI" if en else "有效文本区"
            font = crisp_font(12 if self.is_fullscreen else 11, bold=False)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(tag_text)
            th = fm.height()
            pill_w = tw + 14.0
            pill_h = th + 6.0
            px = max(vx + 4.0, min(label_anchor.x(), vx + vw - pill_w - 4.0))
            top_safe_y = max(vy + 4.0, 42.0)
            py = label_anchor.y() - pill_h - 4.0
            if py < top_safe_y:
                py = max(top_safe_y, label_anchor.y() + 4.0)
            py = min(py, vy + vh - pill_h - 4.0)
            pill_rect = QRectF(px, py, pill_w, pill_h)
            painter.setBrush(QColor(6, 28, 22, 214))
            painter.setPen(QPen(accent_border, 1.0))
            painter.drawRoundedRect(pill_rect, 6.0, 6.0)
            draw_crisp_text(
                painter,
                pill_rect,
                Qt.AlignmentFlag.AlignCenter,
                tag_text,
                font,
                QColor(167, 243, 208),
            )

        painter.restore()

    def _apply_view_size(self, reposition_top_right: bool = False):
        if self.is_fullscreen:
            return
        target_w, target_h = self._get_target_dimensions()
        if reposition_top_right:
            self.resize(target_w, target_h)
            self._position_at_top_right()
        else:
            screen = self._current_screen()
            geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
            old_right = self.x() + self.width()
            y = max(geom.y() + 10, min(self.y(), geom.y() + geom.height() - target_h - 10))
            self.resize(target_w, target_h)
            new_x = max(geom.x() + 14, min(old_right - target_w, geom.x() + geom.width() - target_w - 14))
            self.move(new_x, y)
            remove_win11_border(self)
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        remove_win11_border(self)

    def _position_at_top_right(self):
        screen = self._current_screen()
        if screen:
            geom = screen.availableGeometry()
            x = geom.x() + geom.width() - self.width() - 24
            y = geom.y() + 24
            self.move(x, y)

    def update_rgb_frame(self, rgb_array):
        """Receives RGB numpy array via Qt signal."""
        if not self.isVisible():
            return
        h, w, ch = rgb_array.shape
        # Auto-sync aspect ratio if incoming frame is dual-camera vs single-camera
        incoming_dual = w >= int(h * 2.15)
        if incoming_dual and self.camera_view != "both":
            self.set_camera_view_mode("both")
        elif not incoming_dual and self.camera_view == "both":
            self.set_camera_view_mode("cam1")

        self._rgb_ref = rgb_array
        self._current_qimage = QImage(
            self._rgb_ref.data, w, h, ch * w, QImage.Format.Format_RGB888
        )
        self.update()

    def update_perception_status(self, has_face: bool, has_text: bool):
        if self.has_face != has_face or self.has_text != has_text:
            self.has_face = has_face
            self.has_text = has_text
            self.update()

    def trigger_shutter_flash(self):
        self._flash_alpha = 170
        self._flash_timer.start(30)

    def _on_flash_tick(self):
        self._flash_alpha -= 28
        if self._flash_alpha <= 0:
            self._flash_alpha = 0
            self._flash_timer.stop()
        self.update()

    def toggle_fullscreen(self):
        """Toggles true Fullscreen display across the monitor."""
        screen = self._current_screen()
        if not screen:
            return

        if not self.is_fullscreen:
            self._pip_geometry = self.geometry()
            self.is_fullscreen = True
            geom = screen.geometry()
            self.setGeometry(geom)
            self.raise_()
            self.activateWindow()
            self.setFocus()
        else:
            self.is_fullscreen = False
            if self._pip_geometry is not None and self._pip_geometry.isValid():
                self.setGeometry(self._pip_geometry)
            self._apply_view_size(reposition_top_right=not (self._pip_geometry and self._pip_geometry.isValid()))
            remove_win11_border(self)
        self.update()

    def toggle_expand(self):
        """Toggles between standard PiP and enlarged PiP window."""
        self.is_expanded = not self.is_expanded
        self._apply_view_size(reposition_top_right=False)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self.is_fullscreen:
                self.toggle_fullscreen()
                event.accept()
                return
        elif event.key() in (Qt.Key.Key_F, Qt.Key.Key_F11):
            self.toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self.update()

    def leaveEvent(self, event):
        self._hovered = False
        self._hover_btn = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip("")
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._hit_test_top_buttons(event.position()) is not None:
                self.mousePressEvent(event)
                return
            self.toggle_fullscreen()
            event.accept()

    def _hit_test_top_buttons(self, pos) -> str:
        w = self.width()
        if 10 <= pos.y() <= 38:
            if w - 214 <= pos.x() <= w - 162:
                return "snap"
            elif w - 157 <= pos.x() <= w - 101:
                return "cam"
            elif w - 96 <= pos.x() <= w - 72:
                return "mirror"
            elif w - 67 <= pos.x() <= w - 43:
                return "fullscreen"
            elif w - 38 <= pos.x() <= w - 14:
                return "close"
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test_top_buttons(event.position())
            if hit == "snap":
                self.manual_capture_requested.emit()
                event.accept()
                return
            elif hit == "cam":
                self.switch_view_requested.emit()
                event.accept()
                return
            elif hit == "mirror":
                self.mirror_toggle_requested.emit()
                event.accept()
                return
            elif hit == "fullscreen":
                self.toggle_fullscreen()
                event.accept()
                return
            elif hit == "close":
                if self.is_fullscreen:
                    self.toggle_fullscreen()
                self.hide()
                event.accept()
                return

            if not self.is_fullscreen:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = QPoint()
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        if not self.is_fullscreen and event.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return

        btn = self._hit_test_top_buttons(event.position())
        if btn != self._hover_btn:
            self._hover_btn = btn
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if btn else Qt.CursorShape.ArrowCursor
            )
            tooltips = {
                "snap": tr("pip_tip_snap"),
                "cam": tr("pip_tip_cam"),
                "mirror": tr("pip_tip_mirror"),
                "fullscreen": tr("pip_tip_fs_exit") if self.is_fullscreen else tr("pip_tip_fs_enter"),
                "close": tr("pip_tip_close"),
            }
            self.setToolTip(tooltips.get(btn, ""))
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        w, h = self.width(), self.height()
        card_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

        if self.is_fullscreen:
            # Fullscreen Cinema-grade Letterbox Canvas
            painter.fillRect(self.rect(), QColor("#181715"))
            if self._current_qimage is not None and not self._current_qimage.isNull():
                iw = self._current_qimage.width()
                ih = self._current_qimage.height()
                scale = min(w / float(iw), h / float(ih))
                dw = int(iw * scale)
                dh = int(ih * scale)
                dx = (w - dw) // 2
                dy = (h - dh) // 2
                target_rect = QRectF(dx, dy, dw, dh)
                painter.drawImage(target_rect, self._current_qimage)
                self._draw_text_roi_overlay(painter, target_rect)
                if self.camera_view == "both":
                    painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
                    painter.drawLine(w // 2, dy, w // 2, dy + dh)
            else:
                draw_crisp_text(
                    painter,
                    QRectF(self.rect()),
                    Qt.AlignmentFlag.AlignCenter,
                    tr("pip_connecting"),
                    crisp_font(15, bold=False),
                    QColor(226, 232, 240, 220),
                )
        else:
            clip_path = QPainterPath()
            clip_path.addRoundedRect(card_rect, float(R.lg), float(R.lg))
            painter.setClipPath(clip_path)

            # Draw video frame or dark placeholder
            if self._current_qimage is not None and not self._current_qimage.isNull():
                painter.drawImage(card_rect, self._current_qimage)
                self._draw_text_roi_overlay(painter, card_rect)
                # Subtle divider line in the middle when showing dual cameras side-by-side
                if self.camera_view == "both":
                    painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
                    painter.drawLine(w // 2, 0, w // 2, h)
            else:
                # Dark obsidian-slate studio gradient
                grad = QLinearGradient(0, 0, 0, h)
                grad.setColorAt(0.0, QColor("#181C25"))
                grad.setColorAt(1.0, QColor("#0F1219"))
                painter.fillRect(card_rect, grad)

                # Hairline specular highlight across top
                painter.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
                painter.drawLine(18, 2, int(w - 18), 2)

                # Smooth animated radar spinner
                t = time.time() * 3.6
                cx, cy = w / 2.0, h / 2.0 - 10.0
                painter.setPen(QPen(QColor(255, 255, 255, 28), 2.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(cx, cy), 13.0, 13.0)

                painter.setPen(QPen(QColor("#3B82F6"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                start_angle = int((t * 180.0) % 360) * 16
                painter.drawArc(QRectF(cx - 13.0, cy - 13.0, 26.0, 26.0), start_angle, 135 * 16)

                # Silk-smooth connecting label (zero GDI ClearType jaggedness)
                draw_crisp_text(
                    painter,
                    QRectF(0.0, cy + 21.0, float(w), 20.0),
                    Qt.AlignmentFlag.AlignCenter,
                    tr("pip_connecting"),
                    crisp_font(12, bold=False),
                    QColor(226, 232, 240, 235),
                )

        # Top-Left Apple Frosted Pill Overlay
        cam_label = {
            "both": tr("pip_dual"),
            "cam1": tr("pip_cam1"),
            "cam2": tr("pip_cam2"),
        }.get(self.camera_view, "LIVE")
        status_parts = [cam_label]
        if self.is_fullscreen:
            status_parts.append("Fullscreen · ESC or double-click to exit" if is_english() else "全屏模式 · 按 ESC 或双击退出")
        else:
            if self.has_face:
                status_parts.append("Face" if is_english() else "人像")
            if self.has_text:
                status_parts.append("OCR" if is_english() else "板书")
        status_str = " · ".join(status_parts)

        pill_font = crisp_font(11, bold=False)
        painter.setFont(pill_font)
        fm = painter.fontMetrics()
        max_pill_w = max(72.0, float(w - 230))
        text_w = fm.horizontalAdvance(status_str)
        # Symmetrical hug-contents pill: 10px left pad + 6.5px dot + 6px gap + text_w + 11px right pad
        desired_w = float(23 + text_w + 12)
        pill_w = min(desired_w, max_pill_w)
        elided_status = fm.elidedText(status_str, Qt.TextElideMode.ElideRight, max(20, int(pill_w - 32)))

        _hud_bg = QColor(15, 23, 42, 206)
        _hud_line = QColor(255, 255, 255, 38)

        pill_rect = QRectF(14.0, 12.0, pill_w, 24.0)
        painter.setBrush(_hud_bg)
        painter.setPen(QPen(_hud_line, 1.0))
        painter.drawRoundedRect(pill_rect, 12.0, 12.0)

        dot_color = QColor(G.success) if self.has_face else QColor(G.rec)
        painter.setBrush(dot_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(24.0, 20.75, 6.5, 6.5))

        draw_crisp_text(
            painter,
            QRectF(36.0, 11.5, float(max(16, int(pill_w - 30))), 24.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_status,
            pill_font,
            QColor("#F8FAFC"),
        )

        # Top-Right Control Buttons (Quiet Glass, sleek compact proportions, 14px symmetrical right inset)
        hud_btn_font = crisp_font(11, bold=False)
        snap_bg = QColor(G.success) if self._hover_btn == "snap" else _hud_bg
        painter.setBrush(snap_bg)
        painter.setPen(QPen(_hud_line, 1.0))
        painter.drawRoundedRect(QRectF(w - 214.0, 12.0, 52.0, 24.0), 12.0, 12.0)
        draw_crisp_text(
            painter,
            QRectF(w - 214.0, 11.5, 52.0, 24.0),
            Qt.AlignmentFlag.AlignCenter,
            tr("pip_snap"),
            hud_btn_font,
            QColor("#F8FAFC"),
        )

        cam_bg = QColor(_LC.accent) if self._hover_btn == "cam" else _hud_bg
        painter.setBrush(cam_bg)
        painter.setPen(QPen(_hud_line, 1.0))
        painter.drawRoundedRect(QRectF(w - 157.0, 12.0, 56.0, 24.0), 12.0, 12.0)
        draw_crisp_text(
            painter,
            QRectF(w - 157.0, 11.5, 56.0, 24.0),
            Qt.AlignmentFlag.AlignCenter,
            tr("pip_switch"),
            hud_btn_font,
            QColor("#F8FAFC"),
        )

        # 1. Mirror Flip Button: Restrained dark glass active blue tint (harmonizes with dark PiP chrome)
        if self._hover_btn == "mirror":
            mir_bg = QColor(59, 130, 246, 145)
            mir_border = QColor(147, 197, 253, 200)
        elif self.is_mirrored:
            mir_bg = QColor(37, 99, 235, 110)
            mir_border = QColor(96, 165, 250, 175)
        else:
            mir_bg = _hud_bg
            mir_border = _hud_line
        painter.setBrush(mir_bg)
        painter.setPen(QPen(mir_border, 1.0))
        painter.drawEllipse(QRectF(w - 96.0, 12.0, 24.0, 24.0))

        mcx, mcy = w - 84.0, 24.0
        # Center vertical mirror axis
        painter.setPen(QPen(QColor(255, 255, 255, 210), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(mcx, mcy - 5.2), QPointF(mcx, mcy + 5.2))
        # Left filled triangle
        left_tri = QPainterPath()
        left_tri.moveTo(mcx - 2.0, mcy - 3.6)
        left_tri.lineTo(mcx - 5.8, mcy + 3.6)
        left_tri.lineTo(mcx - 2.0, mcy + 3.6)
        left_tri.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawPath(left_tri)
        # Right outlined triangle (reflected image)
        right_tri = QPainterPath()
        right_tri.moveTo(mcx + 2.0, mcy - 3.6)
        right_tri.lineTo(mcx + 5.8, mcy + 3.6)
        right_tri.lineTo(mcx + 2.0, mcy + 3.6)
        right_tri.closeSubpath()
        painter.setPen(QPen(QColor("#FFFFFF"), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(right_tri)

        # 2. Fullscreen Button: Universal expand/contract geometric corners (always visible)
        fs_bg = QColor(_LC.accent) if (self._hover_btn == "fullscreen" or self.is_fullscreen) else _hud_bg
        painter.setBrush(fs_bg)
        painter.setPen(QPen(_hud_line, 1.0))
        painter.drawEllipse(QRectF(w - 67.0, 12.0, 24.0, 24.0))

        fcx, fcy = w - 55.0, 24.0
        painter.setPen(QPen(QColor("#FFFFFF"), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.is_fullscreen:
            # Contract corners (exit fullscreen)
            painter.drawLine(QPointF(fcx - 5.0, fcy - 2.0), QPointF(fcx - 2.0, fcy - 2.0))
            painter.drawLine(QPointF(fcx - 2.0, fcy - 5.0), QPointF(fcx - 2.0, fcy - 2.0))
            painter.drawLine(QPointF(fcx + 5.0, fcy + 2.0), QPointF(fcx + 2.0, fcy + 2.0))
            painter.drawLine(QPointF(fcx + 2.0, fcy + 5.0), QPointF(fcx + 2.0, fcy + 2.0))
        else:
            # Expand corners (enter fullscreen: 4 outwards brackets)
            painter.drawLine(QPointF(fcx - 4.5, fcy - 2.0), QPointF(fcx - 4.5, fcy - 4.5))
            painter.drawLine(QPointF(fcx - 4.5, fcy - 4.5), QPointF(fcx - 2.0, fcy - 4.5))
            painter.drawLine(QPointF(fcx + 4.5, fcy - 2.0), QPointF(fcx + 4.5, fcy - 4.5))
            painter.drawLine(QPointF(fcx + 4.5, fcy - 4.5), QPointF(fcx + 2.0, fcy - 4.5))
            painter.drawLine(QPointF(fcx - 4.5, fcy + 2.0), QPointF(fcx - 4.5, fcy + 4.5))
            painter.drawLine(QPointF(fcx - 4.5, fcy + 4.5), QPointF(fcx - 2.0, fcy + 4.5))
            painter.drawLine(QPointF(fcx + 4.5, fcy + 2.0), QPointF(fcx + 4.5, fcy + 4.5))
            painter.drawLine(QPointF(fcx + 4.5, fcy + 4.5), QPointF(fcx + 2.0, fcy + 4.5))

        # 3. Close Button ('✕', symmetrical 14px right margin matching left pill 14px)
        cls_bg = QColor(G.rec) if self._hover_btn == "close" else _hud_bg
        painter.setBrush(cls_bg)
        painter.setPen(QPen(_hud_line, 1.0))
        painter.drawEllipse(QRectF(w - 38.0, 12.0, 24.0, 24.0))
        ccx, ccy = w - 26.0, 24.0
        painter.setPen(QPen(QColor("#FFFFFF"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(ccx - 3.8, ccy - 3.8), QPointF(ccx + 3.8, ccy + 3.8))
        painter.drawLine(QPointF(ccx + 3.8, ccy - 3.8), QPointF(ccx - 3.8, ccy + 3.8))

        # Camera Shutter Flash
        if self._flash_alpha > 0:
            flash_rect = self.rect() if self.is_fullscreen else card_rect
            painter.fillRect(flash_rect, QColor(255, 255, 255, self._flash_alpha))

        # Subtle Inner Specular Hairline Border (PiP mode only)
        if not self.is_fullscreen:
            painter.setClipping(False)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
            painter.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), 16.0, 16.0)
