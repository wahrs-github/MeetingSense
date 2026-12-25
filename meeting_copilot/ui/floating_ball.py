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
from meeting_copilot.ui.popup_menu import crisp_font, draw_crisp_text, make_menu_pixmap

C_ACCENT = _LC.accent

_GLASS_FILL = QColor(255, 255, 255, 255)
_GLASS_LINE = QColor(15, 23, 42, 24)
_CHIP = QColor(241, 245, 249, 255)
_CHIP_HOVER = QColor(226, 232, 240, 255)


class _SilenceWarningPill(QWidget):
    """Frameless translucent amber warning pill with Lucide alert icon and zero square corner bleed."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._text = ""
        self._font = crisp_font(12, bold=False)

    def setText(self, text: str):
        self._text = str(text or "").lstrip("⚠ ").strip()
        self.adjustSize()
        self.update()

    def text(self) -> str:
        return self._text

    def adjustSize(self):
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(self._font)
        tw = fm.horizontalAdvance(self._text)
        # 8px shadow pad each side + 12px inner pad + 14px icon + 7px gap + text + 14px right pad
        w = max(140, 16 + 12 + 14 + 7 + tw + 14)
        h = 46  # 30px pill + 16px shadow pad
        self.setFixedSize(int(w), int(h))

    def showEvent(self, event):
        super().showEvent(event)
        remove_win11_border(self)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        card = QRectF(8.0, 6.0, self.width() - 16.0, self.height() - 16.0)
        rad = card.height() / 2.0

        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(5.0, 3.0, 5), (3.0, 2.0, 8), (1.0, 1.0, 12)]:
            sh = card.adjusted(-inset, -inset + dy, inset, inset + dy)
            p.setBrush(QColor(15, 23, 42, alpha))
            p.drawRoundedRect(sh, rad + inset * 0.4, rad + inset * 0.4)

        p.setBrush(QColor("#FFFBEB"))
        p.setPen(QPen(QColor(217, 119, 6, 92), 1.0))
        p.drawRoundedRect(card, rad, rad)

        ic_pm = make_menu_pixmap("alert", "#D97706", size=14)
        ic_x = card.left() + 12.0
        ic_y = card.top() + (card.height() - 14.0) / 2.0
        p.drawPixmap(QPointF(ic_x, ic_y), ic_pm)

        txt_r = QRectF(ic_x + 21.0, card.top(), card.width() - 35.0, card.height())
        draw_crisp_text(
            p,
            txt_r,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
            self._font,
            QColor("#92400E"),
        )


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
        self.setFixedSize(288, 70)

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

        rect = QRectF(10.0, 8.0, self.width() - 20.0, self.height() - 18.0)

        # Tight cool ambient shadow matching FlagshipPopupMenu
        painter.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(7.0, 4.0, 4), (4.5, 2.5, 7), (2.0, 1.5, 11), (0.8, 0.8, 13)]:
            sh = rect.adjusted(-inset, -inset + dy, inset, inset + dy)
            painter.setBrush(QColor(15, 23, 42, alpha))
            painter.drawRoundedRect(sh, 13.0 + inset * 0.4, 13.0 + inset * 0.4)

        painter.setBrush(_GLASS_FILL)
        painter.setPen(QPen(_GLASS_LINE, 1.0))
        painter.drawRoundedRect(rect, 13.0, 13.0)

        # Refined cobalt status dot with subtle outer halo
        cx = rect.left() + 18.0
        cy = rect.center().y()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(37, 99, 235, 34))
        painter.drawEllipse(QPointF(cx, cy), 8.0, 8.0)
        painter.setBrush(QColor(G.accent))
        painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)

        draw_crisp_text(
            painter,
            QRectF(rect.left() + 34.0, rect.top() + 8.0, rect.width() - 44.0, 18.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._title,
            crisp_font(12, bold=True),
            QColor(G.text),
        )

        draw_crisp_text(
            painter,
            QRectF(rect.left() + 34.0, rect.top() + 27.0, rect.width() - 44.0, 17.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._subtitle,
            crisp_font(11, bold=False),
            QColor(G.text_dim),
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
        self._silence_pill = _SilenceWarningPill()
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
        self._pre_record_center: Optional[QPoint] = None
        self._record_anchor: str = "right"
        self._moved_while_recording: bool = False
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

    def _set_geometry_atomic(self, x: int, y: int, w: int, h: int):
        """Updates position AND size in one atomic Win32 SetWindowPos (no 2-step jump/flash)."""
        x, y, w, h = int(x), int(y), int(w), int(h)
        self.setMinimumSize(1, 1)
        self.setMaximumSize(16777215, 16777215)
        self.setGeometry(x, y, w, h)
        self.setMinimumSize(w, h)
        self.setMaximumSize(w, h)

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
        self._set_geometry_atomic(tx, ty, w, h)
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
                "No audio detected — check microphone" if is_english() else "未检测到声音，请检查麦克风"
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
            self._snap_anim = None

        old_x = self.x()
        old_w = self.width()
        old_h = self.height()
        old_right = old_x + old_w
        old_center_x = old_x + old_w // 2
        old_center_y = self.y() + old_h // 2

        screen = self._current_screen()
        geom = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        margin = 14
        near_right = (geom.x() + geom.width() - old_right) <= 72
        near_left = (old_x - geom.x()) <= 72

        prev_state = self.state
        self.state = new_state
        if new_state in ["recording", "paused", "finalizing"]:
            self.welcome_tip.hide()
            if prev_state == "idle":
                self._pre_record_center = QPoint(old_center_x, old_center_y)
                self._moved_while_recording = False
                self._record_anchor = "right" if near_right else ("left" if near_left else "center")
            elif self._moved_while_recording:
                self._record_anchor = "right" if near_right else ("left" if near_left else "center")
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

            # Anchor consistently across recording -> paused -> finalizing using the locked anchor mode
            anchor = getattr(self, "_record_anchor", "right")
            if anchor == "right":
                new_x = old_right - new_w
            elif anchor == "left":
                new_x = old_x
            else:
                base_cx = (
                    self._pre_record_center.x()
                    if (self._pre_record_center is not None and not self._moved_while_recording)
                    else old_center_x
                )
                new_x = base_cx - new_w // 2
            new_y = old_center_y - new_h // 2
            new_x = max(geom.x() + margin, min(new_x, geom.x() + geom.width() - new_w - margin))
            new_y = max(geom.y() + margin, min(new_y, geom.y() + geom.height() - new_h - margin))
            self._set_geometry_atomic(new_x, new_y, new_w, new_h)
            self.raise_()
        else:
            self.sec_timer.stop()
            self.anim_timer.stop()
            self.elapsed_sec = 0
            self.current_volume = 0.0
            self._silent_sec = 0
            self.set_silence_warning(False)
            new_w, new_h = 56, 56
            anchor = getattr(self, "_record_anchor", "right")
            if self._pre_record_center is not None and not self._moved_while_recording:
                new_x = self._pre_record_center.x() - new_w // 2
                new_y = self._pre_record_center.y() - new_h // 2
            elif anchor == "right" or near_right:
                new_x = old_right - new_w
                new_y = old_center_y - new_h // 2
            elif anchor == "left" or near_left:
                new_x = old_x
                new_y = old_center_y - new_h // 2
            else:
                new_x = old_center_x - new_w // 2
                new_y = old_center_y - new_h // 2
            self._pre_record_center = None
            self._moved_while_recording = False
            new_x = max(geom.x() + margin, min(new_x, geom.x() + geom.width() - new_w - margin))
            new_y = max(geom.y() + margin, min(new_y, geom.y() + geom.height() - new_h - margin))
            self._set_geometry_atomic(new_x, new_y, new_w, new_h)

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
                if self.state in ("recording", "paused"):
                    self._moved_while_recording = True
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
                    self.setToolTip(f"MeetingSense Recording\n{dur_str} · {spk}\nDrag to move · Right-click for menu")
                else:
                    spk = getattr(self, "_current_speaker", "") or "正在聆听"
                    self.setToolTip(f"MeetingSense 正在录制\n历时 {dur_str} · {spk}\n按住可拖拽 · 右键打开快捷菜单")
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
            was_dragging = self.is_dragging
            self._press_consumed = False
            self._press_state = None
            self.is_dragging = False
            self._drag_pos = QPoint()
            if consumed:
                event.accept()
                return
            if not was_dragging:
                if self.state == "idle" and press_state == "idle":
                    QTimer.singleShot(0, self.start_requested.emit)
            else:
                self._snap_to_screen_edge()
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
            # Gentle edge magnetism: stay where the user dropped it, only snap if within 48px of left/right edge
            target_x = max(min_x, min(cur_pos.x(), max_x))
            target_y = max(min_y, min(cur_pos.y(), max_y))
            if target_x - min_x <= 48:
                target_x = min_x
            elif max_x - target_x <= 48:
                target_x = max_x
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

    def _show_context_menu(self, pos: QPoint):
        from meeting_copilot.ui.popup_menu import FlagshipPopupMenu

        en = is_english()
        popup = FlagshipPopupMenu(None, min_width=226)

        if self.state == "recording":
            m_s = int(self.elapsed_sec // 60)
            s_s = int(self.elapsed_sec % 60)
            popup.add_header("MeetingSense", f"● {m_s:02d}:{s_s:02d}", G.rec, _LC.rec_tint)
        elif self.state == "paused":
            popup.add_header("MeetingSense", "Paused" if en else "已暂停", G.warning, _LC.warning_tint)
        elif self.state == "finalizing":
            popup.add_header("MeetingSense", "Summarizing" if en else "整理中", _LC.accent, _LC.accent_tint)
        else:
            popup.add_header("MeetingSense", "Ready" if en else "已就绪", G.success, _LC.success_tint)

        if self.state == "idle":
            popup.add_item(tr("ball_menu_start"), "record", self.start_requested.emit, variant="primary")
        elif self.state in ("recording", "paused"):
            popup.add_separator()
            sub_label = (
                ("Hide Live Captions" if self.subtitles_visible else "Show Live Captions")
                if en else
                ("隐藏实时字幕框" if self.subtitles_visible else "打开实时字幕框")
            )
            cam_label = "Toggle Camera Window" if en else "显示/隐藏摄像头悬浮窗"
            bm_label = "Mark Highlight (Ctrl+Alt+M)" if en else "标记重点 (Ctrl+Alt+M)"
            stop_label = "Stop & Generate Summary" if en else "停止录制并生成纪要"
            popup.add_item(sub_label, "captions", self.subtitle_toggled.emit)
            popup.add_item(cam_label, "camera", self.camera_toggled.emit)
            popup.add_item(bm_label, "star", lambda: (self.flash_bookmark_saved(), self.bookmark_requested.emit()))
            popup.add_separator()
            popup.add_item(stop_label, "stop", self.stop_requested.emit, variant="danger")
        else:
            popup.add_item("Generating summary..." if en else "正在整理纪要...", "tools", enabled=False)

        popup.add_separator()
        popup.add_item(tr("ball_menu_history"), "history", self.history_requested.emit)
        popup.add_item(tr("ball_menu_settings"), "settings", self.settings_requested.emit)
        popup.add_item("About & System Tools" if en else "关于与系统工具", "tools", self.about_tools_requested.emit)
        lang_clean = tr("menu_switch_lang").replace("🌐", "").strip()
        popup.add_item(lang_clean, "globe", lambda: set_language("en" if get_language() == "zh" else "zh"))

        popup.add_separator()
        popup.add_item(tr("ball_menu_quit"), "quit", self.quit_requested.emit, variant="danger")

        self._active_context_menu = popup
        popup.popup_at(pos, avoid_rect=self.frameGeometry())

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
            pill_rect = QRectF(2.5, 1.5, w - 5.0, h - 4.0)
            rad = pill_rect.height() / 2.0
            painter.setPen(Qt.PenStyle.NoPen)
            for inset, dy, alpha in [(1.5, 1.5, 10), (0.6, 0.8, 14)]:
                sh = pill_rect.adjusted(-inset, -inset + dy, inset, inset + dy)
                painter.setBrush(QColor(15, 23, 42, alpha))
                painter.drawRoundedRect(sh, rad + 1.0, rad + 1.0)

            painter.setBrush(_GLASS_FILL)
            painter.setPen(QPen(_GLASS_LINE, 1.0))
            painter.drawRoundedRect(pill_rect, rad, rad)

            t = time.time() * 6.0
            spin_x, spin_y = 22.0, pill_rect.center().y()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#DBEAFE"), 2.2))
            painter.drawEllipse(QPointF(spin_x, spin_y), 7.0, 7.0)
            painter.setPen(QPen(QColor(_LC.accent), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            start_angle = int((t * 180.0) % 360) * 16
            painter.drawArc(QRectF(spin_x - 7.0, spin_y - 7.0, 14.0, 14.0), start_angle, 125 * 16)

            draw_crisp_text(
                painter,
                QRectF(38.0, pill_rect.top(), w - 48.0, pill_rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                "Summarizing..." if is_english() else "正在整理会议纪要...",
                crisp_font(12, bold=False),
                QColor(G.text),
            )

        else:
            # Linear / Dynamic Island Floating Capsule (262 x 46)
            pill_rect = QRectF(2.5, 1.5, w - 5.0, h - 4.0)
            rad = pill_rect.height() / 2.0

            # Tight non-clipping ambient shadow inside widget bounds
            painter.setPen(Qt.PenStyle.NoPen)
            for inset, dy, alpha in [(1.5, 1.5, 10), (0.6, 0.8, 14)]:
                sh = pill_rect.adjusted(-inset, -inset + dy, inset, inset + dy)
                painter.setBrush(QColor(15, 23, 42, alpha))
                painter.drawRoundedRect(sh, rad + 1.0, rad + 1.0)

            # Pure white card + ultra-fine hairline border
            painter.setBrush(_GLASS_FILL)
            painter.setPen(QPen(_GLASS_LINE, 1.0))
            painter.drawRoundedRect(pill_rect, rad, rad)

            cy = pill_rect.center().y()

            # 1. Symmetrical Vertical Dual-Column Drag Handle (x = 14..19.5, subtle slate-400)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(148, 163, 184))
            for col in range(2):
                hx = 14.5 + col * 4.2
                for row in range(3):
                    hy = cy - 6.0 + row * 5.0
                    painter.drawEllipse(QRectF(hx, hy, 2.0, 2.0))

            # 2. Crisp Anti-Aliased Sans-Serif Timer (x = 27..77)
            mins = self.elapsed_sec // 60
            secs = self.elapsed_sec % 60
            time_str = f"{mins:02d}:{secs:02d}"

            draw_crisp_text(
                painter,
                QRectF(27.0, pill_rect.top(), 52.0, pill_rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                time_str,
                crisp_font(14, bold=True, family="Segoe UI"),
                QColor(G.text),
            )

            # 3. Mini Live Audio Equalizer (x = 81..103)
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
                by = cy - bar_h / 2.0

                col = QColor(G.warning) if (self.state == "paused" or self._silence_warning) else (
                    QColor(G.accent) if self.current_volume > 0.08 else QColor(148, 163, 184)
                )
                painter.setBrush(col)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRectF(bx, by, bar_w, bar_h), 1.2, 1.2)

            # 4. Subtitle Toggle Button (112..140) — Crisp Lucide Captions SVG
            if self.subtitles_visible:
                sub_bg = QColor("#DBEAFE") if self._hover_zone == "sub" else QColor("#EFF6FF")
                sub_fg = _LC.accent
            else:
                sub_bg = _CHIP_HOVER if self._hover_zone == "sub" else _CHIP
                sub_fg = G.text_dim
            painter.setBrush(sub_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(112.0, cy - 14.0, 28.0, 28.0))
            painter.drawPixmap(QPointF(118.5, cy - 7.5), make_menu_pixmap("captions", sub_fg, size=15))

            # 5. Highlight Bookmark Circle (148..176) — Crisp Lucide Star SVG
            if self._bookmark_flash_ticks > 0:
                bm_bg = QColor("#FEF3C7")
                bm_fg = "#D97706"
                bm_kind = "star_filled"
            else:
                bm_bg = _CHIP_HOVER if self._hover_zone == "bookmark" else _CHIP
                bm_fg = "#D97706" if self._hover_zone == "bookmark" else "#475569"
                bm_kind = "star"
            painter.setBrush(bm_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(148.0, cy - 14.0, 28.0, 28.0))
            painter.drawPixmap(QPointF(154.5, cy - 7.5), make_menu_pixmap(bm_kind, bm_fg, size=15))

            # 6. Pause/Resume Circle (184..212) — Crisp Lucide Pause/Play SVG
            pause_bg = _CHIP_HOVER if self._hover_zone == "pause" else _CHIP
            painter.setBrush(pause_bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(184.0, cy - 14.0, 28.0, 28.0))
            p_kind = "play" if self.state == "paused" else "pause"
            px_off = 191.5 if self.state == "paused" else 191.0
            painter.drawPixmap(QPointF(px_off, cy - 7.0), make_menu_pixmap(p_kind, "#1E293B", size=14))

            # 7. Stop Circle (220..248) — Refined Crimson Stop Pill
            stop_bg = QColor("#BE123C") if self._hover_zone == "stop" else QColor(G.rec)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(stop_bg)
            painter.drawEllipse(QRectF(221.0, cy - 13.0, 26.0, 26.0))
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawRoundedRect(QRectF(229.5, cy - 4.5, 9.0, 9.0), 2.2, 2.2)
