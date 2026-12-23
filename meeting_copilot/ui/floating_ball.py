# -*- coding: utf-8 -*-
"""
Apple Dynamic Island Style Desktop Floating Capsule (灵动岛桌面悬浮胶囊)
- 100% borderless on Windows 11 (removes DWM rectangular border in showEvent)
- Authentic Apple Voice Memos vector microphone icon
- Smart inward expansion so the recording capsule is NEVER cut off at screen edge
- Smooth 20fps waveform animation & one-click Subtitle ('词') / Pause / Stop controls
"""

import math
import time
from typing import Optional
from PySide6.QtCore import Qt, QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QWidget,
)
from meeting_copilot.ui.win_effects import remove_win11_border
from meeting_copilot.i18n import get_language, is_english, set_language, tr
from meeting_copilot.ui.design_tokens import C as _LC, FONT_UI, G, R, T

C_ACCENT = _LC.accent

_GLASS_FILL = QColor(255, 255, 255, 250)
_GLASS_LINE = QColor(203, 213, 225, 230)
_CHIP = QColor(241, 245, 249, 255)
_CHIP_HOVER = QColor(226, 232, 240, 255)


class WelcomeTipPopup(QWidget):
    """
    Sleek macOS-style floating banner pointing to the floating orb on startup.
    Fades in/out gracefully and auto-dismisses after 6 seconds or upon click.
    """
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(270, 52)

        self._title = "MeetingSense 已就绪"
        self._subtitle = "点击悬浮球一键开启会议 →"

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def mousePressEvent(self, event):
        self.hide()
        self.clicked.emit()

    def show_tip_near(
        self,
        x: int,
        y: int,
        duration_ms: int = 6000,
        title: str = "MeetingSense 已就绪",
        subtitle: str = "点击悬浮球一键开启会议 →",
    ):
        self._title = title
        self._subtitle = subtitle
        self.move(x, y)
        self.show()
        self.raise_()
        remove_win11_border(self)
        self.update()
        self._hide_timer.start(duration_ms)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        painter.setBrush(_GLASS_FILL)
        painter.setPen(QPen(_GLASS_LINE, 1.0))
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        painter.drawRoundedRect(rect, float(R.md), float(R.md))

        painter.setBrush(QColor(G.accent))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(14, 21, 10, 10))

        painter.setPen(QColor(G.text))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRectF(32, 9, 225, 16),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._title,
        )

        font.setPixelSize(10)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(G.text_dim))
        painter.drawText(
            QRectF(32, 27, 230, 16),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._subtitle,
        )


class DesktopFloatingBall(QWidget):
    """
    Apple Dynamic Island inspired floating orb & recording capsule.
    """
    start_requested = Signal()
    stop_requested = Signal()
    pause_toggled = Signal()
    subtitle_toggled = Signal()
    camera_toggled = Signal()
    history_requested = Signal()
    settings_requested = Signal()
    about_tools_requested = Signal()
    bookmark_requested = Signal()
    quit_requested = Signal()

    def __init__(self):
        super().__init__()
        self._allow_close = False
        self._audio_monitoring = False
        self._silent_sec = 0
        self._silence_warning = False
        self._bookmark_flash_ticks = 0
        self._silence_pill = QLabel()
        self._silence_pill.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self._silence_pill.setStyleSheet(
            f"background:#FFF8E6; color:#B45309; border:1px solid #F59E0B; border-radius:10px;"
            f" padding:4px 10px; font-family:{FONT_UI}; font-size:11.5px; font-weight:600;"
        )
        self._silence_pill.hide()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.state = "idle"  # "idle", "recording", "paused", "finalizing"
        self.elapsed_sec = 0
        self.subtitles_visible = True

        self.current_volume = 0.0
        self._target_volume = 0.0

        self._drag_pos = QPoint()
        self._idle_pos: Optional[QPoint] = None
        self.is_dragging = False
        self._hover_zone = None  # "sub", "pause", "stop", or None
        self._is_hovered = False
        self.setMouseTracking(True)

        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self._on_anim_tick)

        self.sec_timer = QTimer(self)
        self.sec_timer.timeout.connect(self._on_sec_tick)

        self._pulse_ticks = 0
        self.pulse_timer = QTimer(self)
        self.pulse_timer.timeout.connect(self._on_pulse_tick)

        self.welcome_tip = WelcomeTipPopup()
        self.welcome_tip.clicked.connect(self._on_tip_clicked)
        self._tip_mode = "start"

        self._setup_initial_geometry()

    def _on_tip_clicked(self):
        if self._tip_mode == "subtitle":
            self.subtitle_toggled.emit()
        elif self.state == "idle":
            self.start_requested.emit()

    def _current_screen(self):
        return (
            QGuiApplication.screenAt(self.frameGeometry().center())
            or self.screen()
            or QApplication.primaryScreen()
        )

    def show_welcome_tip(self):
        """Displays the stylish floating banner pointing to the orb."""
        self._tip_mode = "start"
        screen = self._current_screen()
        geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        tip_x = max(geom.x() + 10, self.x() - 280)
        tip_y = max(geom.y() + 10, min(self.y() - 2, geom.y() + geom.height() - 62))
        self.welcome_tip.show_tip_near(
            tip_x,
            tip_y,
            duration_ms=6000,
            title="MeetingSense Ready" if is_english() else "MeetingSense 已就绪",
            subtitle="Click orb to start meeting →" if is_english() else "点击悬浮球一键开启会议 →",
        )

    def show_subtitle_closed_tip(self):
        """Prompts user how to re-open the subtitle bar when they close it."""
        self._tip_mode = "subtitle"
        screen = self._current_screen()
        geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        tip_x = max(geom.x() + 10, self.x() - 280)
        tip_y = max(geom.y() + 10, min(self.y() - 4, geom.y() + geom.height() - 62))
        self.welcome_tip.show_tip_near(
            tip_x,
            tip_y,
            duration_ms=4200,
            title="Live Captions Hidden" if is_english() else "实时字幕已隐藏",
            subtitle="Click caption button or right-click to reopen →" if is_english() else "点击胶囊上「词」按钮或右键即可重新打开 →",
        )

    def set_subtitles_visible(self, visible: bool):
        if self.subtitles_visible != visible:
            self.subtitles_visible = bool(visible)
            self.update()

    def pulse(self, duration_ms: int = 3000):
        """Breathing blue glow ring around the idle orb for a few seconds."""
        self._pulse_ticks = max(1, duration_ms // 40)
        self.pulse_timer.start(40)

    def _on_pulse_tick(self):
        self._pulse_ticks -= 1
        if self._pulse_ticks <= 0:
            self.pulse_timer.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        remove_win11_border(self)

    def moveEvent(self, event):
        super().moveEvent(event)
        if getattr(self, "_silence_warning", False):
            self._position_silence_pill()

    def _setup_initial_geometry(self):
        self.relocate_to_default_position()

    def relocate_to_default_position(self):
        """Emergency recovery: brings floating ball back to its default visible anchor."""
        if getattr(self, "_snap_anim", None) is not None:
            self._snap_anim.stop()
        screen = QApplication.primaryScreen()
        w = 56 if self.state == "idle" else (178 if self.state == "finalizing" else 262)
        h = 56 if self.state == "idle" else 46
        if screen:
            geom = screen.availableGeometry()
            tx, ty = geom.x() + geom.width() - w - 18, geom.y() + (geom.height() // 2) - 80
        else:
            tx, ty = 1200, 400
        self.setGeometry(int(tx), int(ty), int(w), int(h))
        self.show()
        self.raise_()
        self.pulse(3000)

    def set_audio_monitoring(self, enabled: bool):
        self._audio_monitoring = bool(enabled)
        self._silent_sec = 0
        self.set_silence_warning(False)

    def set_silence_warning(self, active: bool):
        active = bool(active)
        if self._silence_warning == active:
            if active:
                self._position_silence_pill()
            return
        self._silence_warning = active
        if active and self.state == "recording":
            self._silence_pill.setText(
                "⚠ No audio — check mic" if is_english() else "⚠ 未检测到声音，请检查麦克风"
            )
            self._silence_pill.adjustSize()
            self._position_silence_pill()
            self._silence_pill.show()
            self._silence_pill.raise_()
        else:
            self._silence_pill.hide()
        self.update()

    def _position_silence_pill(self):
        if not hasattr(self, "_silence_pill"):
            return
        screen = self._current_screen()
        geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        pw = self._silence_pill.width()
        ph = self._silence_pill.height()
        px = self.x() + (self.width() - pw) // 2
        px = max(geom.x() + 8, min(px, geom.x() + geom.width() - pw - 8))
        above_y = self.y() - ph - 6
        if above_y >= geom.y() + 6:
            py = above_y
        else:
            py = min(geom.y() + geom.height() - ph - 8, self.y() + self.height() + 6)
        self._silence_pill.move(px, py)

    def flash_bookmark_saved(self):
        self._bookmark_flash_ticks = 24
        self.update()

    def set_volume_level(self, vol: float):
        self._target_volume = max(0.0, min(1.0, vol))
        if vol >= 0.015:
            self._silent_sec = 0
            if self._silence_warning:
                self.set_silence_warning(False)

    def _ensure_within_screen_bounds(self):
        """Clamps widget strictly inside current screen's availableGeometry."""
        screen = self._current_screen()
        if not screen:
            return
        geom = screen.availableGeometry()
        margin = 12
        max_x = max(geom.x() + margin, geom.x() + geom.width() - self.width() - margin)
        max_y = max(geom.y() + margin, geom.y() + geom.height() - self.height() - margin)
        cx = max(geom.x() + margin, min(self.x(), max_x))
        cy = max(geom.y() + margin, min(self.y(), max_y))
        if cx != self.x() or cy != self.y():
            self.move(int(cx), int(cy))

    def set_state(self, new_state: str):
        if getattr(self, "_snap_anim", None) is not None:
            self._snap_anim.stop()
        old_x = self.x()
        old_right = old_x + self.width()
        old_center_x = old_x + self.width() // 2
        old_center_y = self.y() + self.height() // 2

        screen = self._current_screen()
        geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        margin = 14
        on_right_half = old_center_x >= (geom.x() + geom.width() // 2)

        prev_state = self.state
        self.state = new_state
        if new_state in ["recording", "paused", "finalizing"]:
            self.welcome_tip.hide()
            new_w, new_h = (178, 46) if new_state == "finalizing" else (262, 46)
            if new_state == "recording":
                if prev_state == "idle":
                    self.elapsed_sec = 0
                    self._silent_sec = 0
                    self.set_silence_warning(False)
                if not self.sec_timer.isActive():
                    self.sec_timer.start(1000)
                if not self.anim_timer.isActive():
                    self.anim_timer.start(50)
            elif new_state == "finalizing":
                self.sec_timer.stop()
                self.set_silence_warning(False)
                if not self.anim_timer.isActive():
                    self.anim_timer.start(50)
            else:
                self.sec_timer.stop()
                self.set_silence_warning(False)

            # Expand in-place right at the floating orb's anchored edge (never jumping away or clipping off-screen)
            new_x = (old_right - new_w) if on_right_half else old_x
            new_y = old_center_y - new_h // 2
            new_x = max(geom.x() + margin, min(new_x, geom.x() + geom.width() - new_w - margin))
            new_y = max(geom.y() + margin, min(new_y, geom.y() + geom.height() - new_h - margin))
            self.setGeometry(int(new_x), int(new_y), int(new_w), int(new_h))
            self.raise_()
            QTimer.singleShot(0, self._ensure_within_screen_bounds)
        else:
            self.sec_timer.stop()
            self.anim_timer.stop()
            self.elapsed_sec = 0
            self.current_volume = 0.0
            self._silent_sec = 0
            self.set_silence_warning(False)
            new_w, new_h = 56, 56
            new_x = (old_right - new_w) if on_right_half else old_x
            new_y = old_center_y - new_h // 2
            new_x = max(geom.x() + margin, min(new_x, geom.x() + geom.width() - new_w - margin))
            new_y = max(geom.y() + margin, min(new_y, geom.y() + geom.height() - new_h - margin))
            self.setGeometry(int(new_x), int(new_y), int(new_w), int(new_h))
            QTimer.singleShot(0, self._ensure_within_screen_bounds)

        remove_win11_border(self)
        self.update()

    def _on_sec_tick(self):
        if self.state == "recording":
            self.elapsed_sec += 1
            if self._audio_monitoring:
                if self._target_volume < 0.015 and self.current_volume < 0.015:
                    self._silent_sec += 1
                    if self._silent_sec >= 12 and not self._silence_warning:
                        self.set_silence_warning(True)
                else:
                    self._silent_sec = 0
                    if self._silence_warning:
                        self.set_silence_warning(False)
            self.update()

    def _on_anim_tick(self):
        self.current_volume += (self._target_volume - self.current_volume) * 0.4
        self._target_volume *= 0.82
        if self._bookmark_flash_ticks > 0:
            self._bookmark_flash_ticks -= 1
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if getattr(self, "_snap_anim", None) is not None:
                self._snap_anim.stop()
            self._press_state = self.state
            self._press_consumed = False
            if self.state in ["recording", "paused"]:
                x = event.position().x()
                if 112 <= x <= 144:
                    self._press_consumed = True
                    self.subtitle_toggled.emit()
                    event.accept()
                    return
                elif 148 <= x <= 180:
                    self._press_consumed = True
                    self.flash_bookmark_saved()
                    self.bookmark_requested.emit()
                    event.accept()
                    return
                elif 184 <= x <= 216:
                    self._press_consumed = True
                    self.pause_toggled.emit()
                    event.accept()
                    return
                elif 220 <= x <= 254:
                    self._press_consumed = True
                    self.stop_requested.emit()
                    event.accept()
                    return

            self.is_dragging = False
            self._press_global_pos = event.globalPosition().toPoint()
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            if not self.is_dragging:
                press_pos = getattr(self, "_press_global_pos", event.globalPosition().toPoint())
                if (event.globalPosition().toPoint() - press_pos).manhattanLength() < QApplication.startDragDistance():
                    event.accept()
                    return
                self.is_dragging = True
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            if self._silence_warning:
                self._position_silence_pill()
            event.accept()
            return

        if self.state in ["recording", "paused"]:
            x = event.position().x()
            if 112 <= x <= 144:
                new_zone = "sub"
                self.setToolTip(tr("ball_btn_subtitles"))
            elif 148 <= x <= 180:
                new_zone = "bookmark"
                self.setToolTip("Mark Highlight (Ctrl+Alt+M)" if is_english() else "标记重点 (Ctrl+Alt+M)")
            elif 184 <= x <= 216:
                new_zone = "pause"
                self.setToolTip(tr("ball_btn_resume") if self.state == "paused" else tr("ball_btn_pause"))
            elif 220 <= x <= 254:
                new_zone = "stop"
                self.setToolTip(tr("ball_btn_stop"))
            else:
                new_zone = None
                mins = int(getattr(self, "elapsed_sec", 0) // 60)
                secs = int(getattr(self, "elapsed_sec", 0) % 60)
                dur_str = f"{mins:02d}:{secs:02d}"
                if is_english():
                    spk = getattr(self, "_current_speaker", "") or "Listening"
                    self.setToolTip(f"MeetingSense Recording\n⏱ {dur_str} · 💬 {spk}\nDrag to move · Right-click for menu")
                else:
                    spk = getattr(self, "_current_speaker", "") or "正在聆听"
                    self.setToolTip(f"MeetingSense 正在录制\n⏱ 历时 {dur_str} · 💬 {spk}\n按住可拖拽 (松开自动吸附边缘) · 右键菜单")
            if new_zone != self._hover_zone:
                self._hover_zone = new_zone
                self.update()
        else:
            if not getattr(self, "_is_hovered", False):
                self._is_hovered = True
                self.update()
            self.setToolTip(tr("ball_tip_idle"))

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.state == "idle":
            self._is_hovered = True
            self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._hover_zone is not None:
            self._hover_zone = None
            self.update()
        if getattr(self, "_is_hovered", False):
            self._is_hovered = False
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            consumed = getattr(self, "_press_consumed", False)
            press_state = getattr(self, "_press_state", None)
            self._press_consumed = False
            self._press_state = None
            if consumed:
                self._drag_pos = QPoint()
                self.is_dragging = False
                event.accept()
                return
            if not self.is_dragging:
                if self.state == "idle" and press_state == "idle":
                    self.start_requested.emit()
            else:
                self._snap_to_screen_edge()
            self.is_dragging = False
            self._drag_pos = QPoint()
            event.accept()

    def _snap_to_screen_edge(self):
        screen = self._current_screen()
        if not screen:
            return
        geom = screen.availableGeometry()
        cur_pos = self.pos()
        margin = 12
        min_x = geom.x() + margin
        max_x = geom.x() + geom.width() - self.width() - margin
        min_y = geom.y() + margin
        max_y = geom.y() + geom.height() - self.height() - margin

        if self.state == "idle":
            # Idle orb: magnetic snap to closest horizontal edge (left or right)
            center_x = cur_pos.x() + self.width() / 2.0
            screen_center_x = geom.x() + geom.width() / 2.0
            target_x = min_x if center_x < screen_center_x else max_x
            target_y = max(min_y, min(cur_pos.y(), max_y))
            self._idle_pos = QPoint(int(target_x), int(target_y))
        else:
            # Recording capsule: free placement within bounds with gentle snap near top / center / side edges
            target_x = max(min_x, min(cur_pos.x(), max_x))
            target_y = max(min_y, min(cur_pos.y(), max_y))
            if target_y - min_y <= 44:
                target_y = min_y
                center_target_x = geom.x() + (geom.width() - self.width()) // 2
                if abs(target_x - center_target_x) <= 64:
                    target_x = center_target_x
            elif target_x - min_x <= 36:
                target_x = min_x
            elif max_x - target_x <= 36:
                target_x = max_x

        target_pos = QPoint(int(target_x), int(target_y))

        # Check if offscreen platform (test mode)
        if QApplication.platformName() == "offscreen":
            self.move(target_pos)
            return

        # Smooth OutCubic animation
        if hasattr(self, "_snap_anim") and self._snap_anim is not None:
            self._snap_anim.stop()
        self._snap_anim = QPropertyAnimation(self, b"pos", self)
        self._snap_anim.setDuration(220)
        self._snap_anim.setStartValue(cur_pos)
        self._snap_anim.setEndValue(target_pos)
        self._snap_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._snap_anim.start()

    @staticmethod
    def _make_menu_icon(kind: str, color_hex: str = "#475569"):
        from PySide6.QtGui import QIcon, QPixmap
        pm = QPixmap(32, 32)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        col = QColor(color_hex)
        pen = QPen(col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        if kind == "record":
            p.setPen(QPen(QColor(_LC.accent), 2.2))
            p.drawEllipse(QRectF(6.0, 6.0, 20.0, 20.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(_LC.accent))
            p.drawEllipse(QRectF(11.5, 11.5, 9.0, 9.0))
        elif kind == "stop":
            p.setPen(QPen(QColor(G.rec), 2.2))
            p.drawEllipse(QRectF(6.0, 6.0, 20.0, 20.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(G.rec))
            p.drawRoundedRect(QRectF(12.0, 12.0, 8.0, 8.0), 1.8, 1.8)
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

        p.end()
        pm.setDevicePixelRatio(2.0)
        return QIcon(pm)

    def _show_context_menu(self, pos: QPoint):
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout

        en = is_english()

        class _OrbPopupMenu(QWidget):
            """Flagship frameless translucent floating menu with zero sharp Win11 corners."""

            def __init__(self, parent_orb: "DesktopFloatingBall"):
                super().__init__(None)
                self.setWindowFlags(
                    Qt.WindowType.Popup
                    | Qt.WindowType.FramelessWindowHint
                    | Qt.WindowType.NoDropShadowWindowHint
                    | Qt.WindowType.WindowStaysOnTopHint
                )
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self._orb = parent_orb

                outer = QVBoxLayout(self)
                outer.setContentsMargins(10, 10, 10, 12)
                outer.setSpacing(0)

                card = QFrame(self)
                card.setObjectName("orb_menu_card")
                card.setMinimumWidth(224)
                card.setStyleSheet(
                    f"QFrame#orb_menu_card{{background:#FFFFFF; border:1px solid {_LC.line_strong}; border-radius:12px;}}"
                )
                cl = QVBoxLayout(card)
                cl.setContentsMargins(6, 8, 6, 6)
                cl.setSpacing(2)

                # Compact Brand + Status Header
                hdr = QHBoxLayout()
                hdr.setContentsMargins(8, 2, 8, 6)
                hdr.setSpacing(8)
                brand = QLabel("MeetingSense")
                brand.setStyleSheet(
                    f"color:{_LC.ink_primary}; font-family:{FONT_UI}; font-size:12px; font-weight:700; background:transparent;"
                )
                hdr.addWidget(brand)
                hdr.addStretch()

                if parent_orb.state == "recording":
                    m_s = int(parent_orb.elapsed_sec // 60)
                    s_s = int(parent_orb.elapsed_sec % 60)
                    st_txt = f"● {m_s:02d}:{s_s:02d}"
                    st_fg, st_bg = G.rec, _LC.rec_tint
                elif parent_orb.state == "paused":
                    st_txt = "Paused" if en else "已暂停"
                    st_fg, st_bg = G.warning, _LC.warning_tint
                elif parent_orb.state == "finalizing":
                    st_txt = "Summarizing" if en else "整理中"
                    st_fg, st_bg = _LC.accent, _LC.accent_tint
                else:
                    st_txt = "Ready" if en else "已就绪"
                    st_fg, st_bg = G.success, _LC.success_tint
                st_pill = QLabel(st_txt)
                st_pill.setStyleSheet(
                    f"background:{st_bg}; color:{st_fg}; border-radius:8px; padding:1px 7px;"
                    f" font-family:{FONT_UI}; font-size:10.5px; font-weight:600;"
                )
                hdr.addWidget(st_pill)
                cl.addLayout(hdr)

                def _add_sep():
                    sep = QFrame(card)
                    sep.setFixedHeight(1)
                    sep.setStyleSheet(f"background:{_LC.line_subtle}; border:none; margin:3px 6px;")
                    cl.addWidget(sep)

                def _add_item(label: str, icon_kind: str, callback=None, variant: str = "normal", enabled: bool = True):
                    btn = QPushButton(label, card)
                    btn.setFixedHeight(34)
                    btn.setEnabled(enabled)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
                    icon_col = _LC.accent if variant == "primary" else (G.rec if variant == "danger" else "#475569")
                    btn.setIcon(DesktopFloatingBall._make_menu_icon(icon_kind, icon_col))
                    btn.setIconSize(QSize(15, 15))
                    if variant == "danger":
                        css = (
                            f"QPushButton{{background:transparent; color:{G.rec}; border:none; border-radius:7px;"
                            f" text-align:left; padding:0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;}}"
                            f"QPushButton:hover{{background:{_LC.rec_tint}; color:{G.rec};}}"
                        )
                    elif variant == "primary":
                        css = (
                            f"QPushButton{{background:transparent; color:{_LC.accent}; border:none; border-radius:7px;"
                            f" text-align:left; padding:0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:600;}}"
                            f"QPushButton:hover{{background:{_LC.accent_tint}; color:{_LC.accent_hover};}}"
                        )
                    else:
                        css = (
                            f"QPushButton{{background:transparent; color:{_LC.ink_primary}; border:none; border-radius:7px;"
                            f" text-align:left; padding:0 10px; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;}}"
                            f"QPushButton:hover{{background:{_LC.bg_sunken}; color:{_LC.ink_primary};}}"
                            f"QPushButton:disabled{{color:{_LC.ink_disabled};}}"
                        )
                    btn.setStyleSheet(css)
                    if callback is not None:
                        def _run():
                            self.close()
                            QTimer.singleShot(0, callback)
                        btn.clicked.connect(_run)
                    cl.addWidget(btn)

                _add_sep()

                if parent_orb.state == "idle":
                    _add_item(tr("ball_menu_start"), "record", parent_orb.start_requested.emit, variant="primary")
                elif parent_orb.state in ("recording", "paused"):
                    sub_label = (
                        ("Hide Live Captions" if parent_orb.subtitles_visible else "Show Live Captions")
                        if en else
                        ("隐藏实时字幕框" if parent_orb.subtitles_visible else "打开实时字幕框")
                    )
                    cam_label = "Toggle Camera Window" if en else "显示/隐藏摄像头悬浮窗"
                    bm_label = "Mark Highlight (Ctrl+Alt+M)" if en else "标记重点 (Ctrl+Alt+M)"
                    stop_label = "Stop & Generate Summary" if en else "停止录制并生成纪要"
                    _add_item(sub_label, "captions", parent_orb.subtitle_toggled.emit)
                    _add_item(cam_label, "camera", parent_orb.camera_toggled.emit)
                    _add_item(bm_label, "star", lambda: (parent_orb.flash_bookmark_saved(), parent_orb.bookmark_requested.emit()))
                    _add_sep()
                    _add_item(stop_label, "stop", parent_orb.stop_requested.emit, variant="danger")
                else:
                    _add_item("Generating summary..." if en else "正在整理纪要...", "tools", enabled=False)

                _add_sep()
                _add_item(tr("ball_menu_history"), "history", parent_orb.history_requested.emit)
                _add_item(tr("ball_menu_settings"), "settings", parent_orb.settings_requested.emit)
                _add_item("About & System Tools" if en else "设置与系统工具", "tools", parent_orb.about_tools_requested.emit)
                lang_clean = tr("menu_switch_lang").replace("🌐", "").strip()
                _add_item(lang_clean, "globe", lambda: set_language("en" if get_language() == "zh" else "zh"))

                _add_sep()
                _add_item(tr("ball_menu_quit"), "quit", parent_orb.quit_requested.emit, variant="danger")

                outer.addWidget(card)
                self.adjustSize()

            def showEvent(self, ev):
                super().showEvent(ev)
                remove_win11_border(self)

            def paintEvent(self, ev):
                p = QPainter(self)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                # Soft cool ambient drop shadow (zero sharp Win11 corners)
                card_r = QRectF(10.0, 10.0, self.width() - 20.0, self.height() - 22.0)
                p.setPen(Qt.PenStyle.NoPen)
                for inset, dy, alpha in [(8, 4, 5), (5, 3, 9), (3, 2, 13), (1, 1, 16)]:
                    sh = card_r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
                    p.setBrush(QColor(15, 23, 42, alpha))
                    p.drawRoundedRect(sh, 12.0 + inset * 0.5, 12.0 + inset * 0.5)

        popup = _OrbPopupMenu(self)
        self._active_context_menu = popup

        # Smart screen-bounds placement so menu never clips off right/bottom edges
        scr = self._current_screen()
        geom = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        mx = min(max(geom.x() + 6, pos.x() - 10), geom.x() + geom.width() - popup.width() - 6)
        my = min(max(geom.y() + 6, pos.y() - 10), geom.y() + geom.height() - popup.height() - 6)
        popup.move(mx, my)
        popup.show()
        popup.raise_()

    def closeEvent(self, event):
        if not self._allow_close and self.state != "idle":
            event.ignore()
            self.quit_requested.emit()
            return
        if hasattr(self, "_silence_pill"):
            self._silence_pill.hide()
        super().closeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        w, h = self.width(), self.height()

        if self.state == "idle":
            is_hover = getattr(self, "_is_hovered", False)
            cx, cy = w / 2.0, h / 2.0

            try:
                from meeting_copilot.ui.brand_icon import draw_floating_orb
                if self._pulse_ticks > 0:
                    glow_alpha = int(90 + 90 * (0.5 + 0.5 * math.sin(self._pulse_ticks * 0.35)))
                    painter.setPen(QPen(QColor(37, 99, 235, glow_alpha), 2.0))
                    painter.setBrush(QColor(37, 99, 235, 22))
                    painter.drawEllipse(QPointF(cx, cy), 26.5, 26.5)
                draw_floating_orb(painter, w, h, hover=is_hover)
            except Exception:
                # Guaranteed failsafe paint: clean vector orb
                painter.setBrush(QColor(37, 99, 235))
                painter.setPen(QPen(QColor(255, 255, 255), 1.5))
                painter.drawEllipse(QPointF(cx, cy), 24.0, 24.0)

        elif self.state == "finalizing":
            pill_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
            painter.setBrush(_GLASS_FILL)
            painter.setPen(QPen(_GLASS_LINE, 1.0))
            painter.drawRoundedRect(pill_rect, h / 2.0 - 1.0, h / 2.0 - 1.0)

            t = time.time() * 6.0
            spin_x, spin_y = 22.0, h / 2.0
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 122, 255, 56), 2.0))
            painter.drawEllipse(QPoint(int(spin_x), int(spin_y)), 7, 7)
            painter.setPen(QPen(QColor(G.accent), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            start_angle = int((t * 180.0) % 360) * 16
            painter.drawArc(QRectF(spin_x - 7, spin_y - 7, 14, 14), start_angle, 120 * 16)

            painter.setPen(QColor(G.text))
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(
                QRect(38, 0, w - 46, h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                "Summarizing..." if is_english() else "正在智能提炼纪要...",
            )

        else:
            # Apple Dynamic Island Capsule (226 x 46)
            pill_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)

            # Soft cool ambient drop shadow around pill
            painter.setPen(QPen(QColor(15, 23, 42, 18), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(pill_rect.adjusted(-1.0, 0.0, 1.0, 1.5), h / 2.0, h / 2.0)

            # Crisp cool-white surface + 1px hairline
            painter.setBrush(_GLASS_FILL)
            painter.setPen(QPen(QColor(15, 23, 42, 26), 1.0))
            painter.drawRoundedRect(pill_rect, h / 2.0 - 1.0, h / 2.0 - 1.0)

            # 1. Symmetrical Vertical Dual-Column Drag Handle (x = 14.5..20, crisp slate)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(100, 116, 139))
            for col in range(2):
                hx = 14.5 + col * 4.5
                for row in range(3):
                    hy = 16.5 + row * 5.5
                    painter.drawEllipse(QRectF(hx, hy, 2.2, 2.2))

            # 2. Modern Clean Sans-Serif Timer (x = 28..78, generous breathing room from handle)
            mins = self.elapsed_sec // 60
            secs = self.elapsed_sec % 60
            time_str = f"{mins:02d}:{secs:02d}"

            painter.setPen(QColor(G.text))
            timer_font = QFont("Segoe UI", 12, QFont.Weight.DemiBold)
            timer_font.setStyleHint(QFont.StyleHint.SansSerif)
            painter.setFont(timer_font)
            painter.drawText(
                QRectF(28.0, 0.0, 50.0, float(h)),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                time_str,
            )

            # 3. Mini Live Audio Equalizer (x = 81..103, restrained brand blue / slate)
            n_bars = 4
            bar_w = 2.4
            bar_gap = 2.4
            base_x = 81.0
            t = time.time() * 10.0
            base_h = [4.0, 9.5, 6.5, 4.0]

            for i in range(n_bars):
                osc = (math.sin(t + i * 1.2) + 1.0) * 0.5
                if self.state == "paused":
                    bar_h = 3.0
                else:
                    bar_h = base_h[i] + self.current_volume * 12.0 * (0.35 + osc * 0.65)
                bar_h = max(base_h[i], min(18.0, bar_h))
                bx = base_x + i * (bar_w + bar_gap)
                by = (h - bar_h) / 2.0

                col = QColor(G.warning) if (self.state == "paused" or self._silence_warning) else (
                    QColor(G.accent) if self.current_volume > 0.08 else QColor(148, 163, 184)
                )
                painter.setBrush(col)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRectF(bx, by, bar_w, bar_h), 1.2, 1.2)

            # 4. Subtitle Toggle Button: Restrained tinted active state (112..140)
            if self.subtitles_visible:
                sub_bg = QColor("#DBEAFE") if self._hover_zone == "sub" else QColor("#EFF6FF")
                sub_fg = QColor(_LC.accent)
            else:
                sub_bg = _CHIP_HOVER if self._hover_zone == "sub" else _CHIP
                sub_fg = QColor(G.text_dim)
            painter.setBrush(sub_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(112.0, 9.0, 28.0, 28.0))

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(sub_fg, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawRoundedRect(QRectF(119.0, 17.5, 14.0, 11.0), 2.0, 2.0)
            painter.drawLine(QPointF(122.0, 21.0), QPointF(130.0, 21.0))
            painter.drawLine(QPointF(122.0, 24.5), QPointF(127.5, 24.5))

            # 5. Highlight Bookmark Circle (148..176, clean vector star outline matching CC/Pause stroke)
            if self._bookmark_flash_ticks > 0:
                bm_bg = QColor("#FEF3C7")
                bm_fg = QColor("#D97706")
            else:
                bm_bg = _CHIP_HOVER if self._hover_zone == "bookmark" else _CHIP
                bm_fg = QColor("#D97706") if self._hover_zone == "bookmark" else QColor("#334155")
            painter.setBrush(bm_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(148.0, 9.0, 28.0, 28.0))
            star = QPainterPath()
            scx, scy = 162.0, 23.0
            r_out, r_in = 6.2, 2.7
            for k in range(10):
                ang = math.radians(-90 + k * 36)
                rr = r_out if k % 2 == 0 else r_in
                pt = QPointF(scx + rr * math.cos(ang), scy + rr * math.sin(ang))
                if k == 0:
                    star.moveTo(pt)
                else:
                    star.lineTo(pt)
            star.closeSubpath()
            painter.setPen(QPen(bm_fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(bm_fg if self._bookmark_flash_ticks > 0 else Qt.BrushStyle.NoBrush)
            painter.drawPath(star)

            # 6. Pause/Resume Circle (184..212, neutral slate fill)
            pause_bg = _CHIP_HOVER if self._hover_zone == "pause" else _CHIP
            painter.setBrush(pause_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(184.0, 9.0, 28.0, 28.0))

            if self.state == "paused":
                tri = QPainterPath()
                tri.moveTo(195.0, 18.0)
                tri.lineTo(204.0, 23.0)
                tri.lineTo(195.0, 28.0)
                tri.closeSubpath()
                painter.setBrush(QColor("#1E293B"))
                painter.drawPath(tri)
            else:
                painter.setBrush(QColor("#1E293B"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRectF(193.0, 18.0, 3.0, 10.0), 1.2, 1.2)
                painter.drawRoundedRect(QRectF(200.0, 18.0, 3.0, 10.0), 1.2, 1.2)

            # 7. Stop Circle (220..248, visually balanced 26px crimson pill with 9px square)
            stop_bg = QColor("#DC2626") if self._hover_zone == "stop" else QColor("#EF4444")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(stop_bg)
            painter.drawEllipse(QRectF(221.0, 10.0, 26.0, 26.0))

            # Inner white square (strictly borderless)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawRoundedRect(QRectF(229.5, 18.5, 9.0, 9.0), 2.0, 2.0)
