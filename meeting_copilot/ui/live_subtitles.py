# -*- coding: utf-8 -*-
"""
Apple macOS Sequoia / Dynamic Island Style Live Captions Bar (灵动流式字幕胶囊)
- Real-time streaming typing transcription (<30ms latency)
- Dynamic 4-bar Apple Voice Memos live audio visualizer
- Draggable obsidian frosted glass pill with specular rim highlight
- Integrated bilingual translation pill with [译] badge
- Quick copy to clipboard & Apple-style one-click close
"""

import html
import re
import math
import sys
from pathlib import Path
import time
from typing import Optional
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from meeting_copilot.ui.win_effects import remove_win11_border
from meeting_copilot.i18n import (
    display_speaker_name,
    is_english as is_en_ui,
    register_language_listener,
    tr,
    unregister_language_listener,
)
from meeting_copilot.ui.design_tokens import FONT_UI, G, R, T, speaker_avatar_chars, speaker_color
from meeting_copilot.ui.popup_menu import apply_crisp_font_strategy, crisp_font, make_menu_icon

_STATUS_COLORS = {"active": G.success, "info": G.accent, "idle": "#5F6672"}


def _status_css(kind: str) -> str:
    weight = 500 if kind == "idle" else 600
    return (
        f"color:{_STATUS_COLORS.get(kind, '#475569')}; font-family:{FONT_UI};"
        f" font-size:12px; font-weight:{weight}; background:transparent; padding:0px;"
    )


_TR_CSS = (
    f"color:{G.text_dim}; font-family:{FONT_UI}; font-size:{T.subtitle_trans.size}px;"
    f" font-weight:{T.subtitle_trans.weight}; background:transparent;"
)
_TR_PENDING_CSS = (
    f"color:{G.text_dim}; font-family:{FONT_UI}; font-size:{T.caption.size}px; background:transparent;"
)
_CURSOR_ON = f"<span style='color:{G.accent}; font-weight:300; font-size:15px; margin-left:2px;'> |</span>"
_CURSOR_OFF = "<span style='color:transparent; font-weight:300; font-size:15px; margin-left:2px;'> |</span>"


class _LiveAudioWaveBars(QWidget):
    """Mini 4-bar dynamic audio equalizer that animates with microphone volume."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 16)
        self.volume = 0.0
        self.is_active = False

    def set_volume(self, vol: float, is_active: bool):
        self.volume = max(0.0, min(1.0, vol))
        self.is_active = is_active
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n_bars = 4
        bar_w = 2.6
        gap = 2.4
        t = time.time() * 12.0
        h_max = self.height() - 2.0

        # Harmonious acoustic equalizer baseline heights (ılıl pattern, eliminating flat dots)
        base_h = [4.0, 9.5, 6.5, 4.0]

        for i in range(n_bars):
            if not self.is_active:
                bh = base_h[i]
                col = QColor(195, 190, 180)
            else:
                osc = (math.sin(t + i * 1.3) + 1.0) * 0.5
                vol_factor = max(0.15, self.volume * 1.8)
                bh = max(base_h[i], min(h_max, base_h[i] + vol_factor * 8.0 * (0.4 + 0.6 * osc)))
                col = QColor(G.success) if self.volume > 0.06 else QColor(G.accent)

            x = i * (bar_w + gap) + 1.0
            y = (self.height() - bh) / 2.0
            p.setBrush(col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x, y, bar_w, bh), 1.3, 1.3)


class LiveSubtitlesWindow(QWidget):
    """
    Apple Live Captions inspired floating subtitle bar (real-time streaming, draggable & closable).
    """

    visibility_changed = Signal(bool)
    bookmark_requested = Signal()
    font_size_changed = Signal(int)

    _FONT_PRESETS = (16, 20, 24)

    def __init__(self, click_through: bool = False, font_size: int = 16):
        super().__init__()
        self.click_through = bool(click_through)
        self._font_size = font_size if font_size in self._FONT_PRESETS else 16
        self._history_expanded = False
        self._recent_history: list[dict] = []
        self.user_closed = False
        self._has_custom_pos = False
        self._drag_pos = QPoint()

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if self.click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if self.click_through:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

        self._slide_restore_timer = QTimer(self)
        self._slide_restore_timer.setSingleShot(True)
        self._slide_restore_timer.timeout.connect(self._restore_from_slide)

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(500)
        self._blink_timer.timeout.connect(self._on_blink_tick)
        self._cursor_on = True

        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(lambda: self.btn_copy.setText(tr("sub_copy")))

        self.is_active_session = False
        self.last_speaker = tr("speaker_default")
        self.last_text = tr("sub_listening")
        self.last_translation: Optional[str] = None
        self.last_avatar: Optional[str] = None
        self._speaker_avatars: dict[str, str] = {}
        self.is_speaking = False
        self.is_streaming = False
        self.current_volume = 0.0

        self._init_ui()
        self._position_at_bottom()
        self._lang_listener = lambda _l: QTimer.singleShot(0, self.refresh_language)
        register_language_listener(self._lang_listener)

    def closeEvent(self, event):
        if getattr(self, "_lang_listener", None) is not None:
            unregister_language_listener(self._lang_listener)
            self._lang_listener = None
        super().closeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        remove_win11_border(self)
        self._apply_win32_click_through(self.click_through)
        self.visibility_changed.emit(True)

    def _apply_win32_click_through(self, enabled: bool):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            if not hwnd:
                return
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            user32 = ctypes.windll.user32
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            ex = get_long(hwnd, GWL_EXSTYLE)
            if enabled:
                ex |= (WS_EX_LAYERED | WS_EX_TRANSPARENT)
            else:
                ex &= ~WS_EX_TRANSPARENT
            set_long(hwnd, GWL_EXSTYLE, ex)
        except Exception:
            pass

    def set_click_through(self, enabled: bool):
        """Enables or disables true mouse click-through so users can click apps beneath the caption bar."""
        self.click_through = bool(enabled)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self.click_through)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, self.click_through)
        self._apply_win32_click_through(self.click_through)
        if self.isVisible():
            self.show()
            self._apply_win32_click_through(self.click_through)

    def _tr_css(self, is_pending: bool = False) -> str:
        tr_px = max(13, self._font_size - 2)
        if is_pending:
            return f"color:{G.text_dim}; font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:12px; line-height:145%; background:transparent;"
        return (
            f"color:#475569; font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:{tr_px}px;"
            f" font-weight:400; line-height:145%; background:transparent;"
        )

    def set_font_size(self, px: int):
        """Sets caption font size (16 / 20 / 24px presets) and updates layout height."""
        if px not in self._FONT_PRESETS:
            px = min(self._FONT_PRESETS, key=lambda v: abs(v - int(px)))
        self._font_size = px
        if hasattr(self, "subtitle_text"):
            self.subtitle_text.setStyleSheet(
                f"color: {G.text}; font-family: {FONT_UI}; "
                f"font-size: {self._font_size}px; font-weight: 500; line-height: 145%;"
                " background: transparent; padding-top: 1px;"
            )
        if hasattr(self, "translation_label"):
            self.translation_label.setStyleSheet(self._tr_css(False))
        if hasattr(self, "_tr_badge_col"):
            top_pad = 6 if self._font_size >= 24 else (4 if self._font_size >= 20 else 2)
            self._tr_badge_col.setContentsMargins(0, top_pad, 0, 0)
        if hasattr(self, "btn_font"):
            self.btn_font.setText("Aa")
            self.btn_font.setToolTip(
                f"Font size: {self._font_size}px (click to cycle)"
                if is_en_ui()
                else f"当前字幕字号 {self._font_size}（点击切换小/中/大）"
            )
        self._adjust_height()

    def cycle_font_size(self):
        idx = self._FONT_PRESETS.index(self._font_size) if self._font_size in self._FONT_PRESETS else 0
        nxt = self._FONT_PRESETS[(idx + 1) % len(self._FONT_PRESETS)]
        self.set_font_size(nxt)
        self.font_size_changed.emit(nxt)

    def _sync_hist_btn_style(self):
        if not hasattr(self, "btn_hist"):
            return
        if self._history_expanded and len(self._recent_history) > 1:
            self.btn_hist.setStyleSheet(
                f"QPushButton{{background:#EFF6FF; color:{G.accent}; border:none; border-radius:6px;"
                f" font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:12px; font-weight:600; padding:0 7px;}}"
                f"QPushButton:hover{{background:#DBEAFE; color:{G.accent};}}"
            )
        else:
            self.btn_hist.setStyleSheet(
                f"QPushButton{{background:transparent; color:#64748B; border:none; border-radius:6px;"
                f" font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:12px; font-weight:500; padding:0 7px;}}"
                f"QPushButton:hover{{background:#F1F5F9; color:{G.accent};}}"
            )

    def toggle_history_drawer(self):
        if not self._history_expanded and len(self._recent_history) <= 1:
            self._history_expanded = False
            self._sync_hist_btn_style()
            return
        self._history_expanded = not self._history_expanded
        self._refresh_history_drawer()

    def _refresh_history_drawer(self):
        if not hasattr(self, "history_label"):
            return
        if not self._history_expanded or len(self._recent_history) <= 1:
            self.history_label.hide()
            self._sync_hist_btn_style()
            self._adjust_height()
            return
        prev_items = self._recent_history[:-1][-3:]
        colon = ": " if is_en_ui() else "："
        lines = []
        for it in prev_items:
            spk = html.escape(display_speaker_name(str(it.get("speaker") or "")))
            txt = html.escape(str(it.get("text") or ""))
            if len(txt) > 90:
                txt = txt[:88] + "…"
            lines.append(f"<span style='color:#6B7280;font-weight:600;'>{spk}{colon}</span>{txt}")
        self.history_label.setText("<br>".join(lines))
        self.history_label.show()
        self._sync_hist_btn_style()
        self._adjust_height()

    def flash_bookmark_saved(self, ts_str: str):
        if not self.is_active_session:
            return
        self.status_label.setText(
            f"● Highlight saved ({ts_str})" if is_en_ui() else f"● 已标记重点 ({ts_str})"
        )
        self.status_label.setStyleSheet(
            f"color:#D97706; font-family:{FONT_UI}; font-size:{T.micro.size}px; font-weight:600; background:transparent;"
        )
        self._slide_restore_timer.start(2200)

    def wheelEvent(self, event):
        if self.click_through:
            event.ignore()
            return
        dy = event.angleDelta().y()
        if dy > 0 and len(self._recent_history) > 1 and not self._history_expanded:
            self._history_expanded = True
            self._refresh_history_drawer()
            event.accept()
            return
        elif dy < 0 and self._history_expanded:
            self._history_expanded = False
            self._refresh_history_drawer()
            event.accept()
            return
        super().wheelEvent(event)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def _current_screen(self):
        return (
            QGuiApplication.screenAt(self.frameGeometry().center())
            or self.screen()
            or QApplication.primaryScreen()
        )

    def reset_for_new_session(self):
        """Resets all visual and session state cleanly for a new recording session."""
        self.is_active_session = True
        self.user_closed = False
        self.last_speaker = tr("speaker_default")
        self.last_avatar = None
        self._speaker_avatars = {}
        self.last_text = tr("sub_listening")
        self.last_translation = None
        self.is_streaming = False
        self.is_speaking = False
        self.current_volume = 0.0
        self._streaming_raw_text = ""
        self._recent_history = []
        self._history_expanded = False
        if hasattr(self, "history_label"):
            self.history_label.clear()
            self.history_label.hide()
        self.wave_bars.set_volume(0.0, False)
        self.speaker_label.setText(display_speaker_name(self.last_speaker))
        self.subtitle_text.setText(tr("sub_listening"))
        self.translation_label.setText("")
        self.translation_widget.hide()
        self.slide_thumb.clear()
        self.slide_thumb.hide()
        self.status_label.setText("● Listening" if is_en_ui() else "● 正在聆听")
        self.status_label.setStyleSheet(
            _status_css("idle")
        )
        self.refresh_language()
        self.set_default_avatar()
        self.translation_widget.hide()
        self.setFixedHeight(104)
        self._slide_restore_timer.stop()
        self._blink_timer.stop()
        if not self._has_custom_pos:
            self._position_at_bottom()

    def dismiss_and_hide(self):
        """Cleanly dismisses the subtitle bar and prevents any background callback from reopening it."""
        self.is_active_session = False
        self._slide_restore_timer.stop()
        self._blink_timer.stop()
        self.hide()

    def reopen_by_user(self):
        self.user_closed = False
        self.show()
        self.raise_()
        remove_win11_border(self)

    def close_by_user(self):
        self.user_closed = True
        self.hide()

    def toggle_by_user(self):
        if self.isVisible():
            self.close_by_user()
        else:
            self.reopen_by_user()

    def set_volume_level(self, vol: float):
        if not self.is_active_session:
            return
        self.current_volume = vol
        self.wave_bars.set_volume(vol, self.is_speaking)

    def _on_blink_tick(self):
        if not self.is_streaming:
            self._blink_timer.stop()
            return
        self._cursor_on = not self._cursor_on
        if hasattr(self, "_streaming_raw_text"):
            safe_txt = html.escape(self._streaming_raw_text or "").replace("\n", "<br>")
            c_tag = _CURSOR_ON if self._cursor_on else _CURSOR_OFF
            self.subtitle_text.setText(f"{safe_txt}{c_tag}")

    def _init_ui(self):
        self.setFixedWidth(796)
        self.setFixedHeight(104)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(26, 18, 24, 22)
        layout.setSpacing(12)

        # 1. Caption Text & Header Column (inline 24px avatar in header -> full-width bilingual text below!)
        content_col = QVBoxLayout()
        content_col.setSpacing(6)
        content_col.setContentsMargins(0, 0, 0, 0)

        header_row = QHBoxLayout()
        header_row.setSpacing(8)

        # Compact inline 24x24 circular speaker avatar
        self.avatar_label = QLabel()
        self.avatar_label.setFixedSize(24, 24)
        self.avatar_label.setStyleSheet("background: transparent;")
        header_row.addWidget(self.avatar_label, 0, Qt.AlignmentFlag.AlignVCenter)

        # Speaker Badge Pill (Harmonized dynamically with avatar semantic color)
        self.speaker_label = QLabel(tr("speaker_default"))
        self.speaker_label.setStyleSheet(
            f"background: #EFF6FF; color: {G.accent}; border: none; border-radius: 9px;"
            f" padding: 2px 9px; font-family: {FONT_UI}; font-size: 11.5px; font-weight: 600;"
        )
        header_row.addWidget(self.speaker_label)
        self.set_default_avatar()

        # Live Animated Audio Equalizer
        self.wave_bars = _LiveAudioWaveBars(self)
        header_row.addWidget(self.wave_bars)

        # Status text (Clean typography with fixed height so it never clips or doubles)
        self.status_label = QLabel(tr("sub_ready"))
        self.status_label.setFixedHeight(22)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.status_label.setStyleSheet(
            _status_css("idle")
        )
        header_row.addWidget(self.status_label)
        header_row.addStretch()

        # Inline top-right action controls (harmonized slate-500 weight matching fine-line vector star)
        _mini_btn_css = (
            f"QPushButton{{background:transparent; color:#64748B; border:none; border-radius:6px;"
            f" font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:11.5px; font-weight:500; padding:0 7px;}}"
            f"QPushButton:hover{{background:#F1F5F9; color:{G.accent};}}"
        )
        self.btn_hist = QPushButton("历史" if not is_en_ui() else "Log")
        self.btn_hist.setFixedHeight(24)
        self.btn_hist.setMinimumWidth(40)
        self.btn_hist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hist.setToolTip("Recent Captions (Scroll Up)" if is_en_ui() else "展开/收起前几句字幕（也可滚轮上滑）")
        self.btn_hist.setStyleSheet(_mini_btn_css)
        self.btn_hist.clicked.connect(self.toggle_history_drawer)
        header_row.addWidget(self.btn_hist)

        self.btn_font = QPushButton("Aa")
        self.btn_font.setFixedHeight(24)
        self.btn_font.setMinimumWidth(34)
        self.btn_font.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_font.setToolTip(
            f"Font size: {self._font_size}px (click to cycle)"
            if is_en_ui()
            else f"当前字幕字号 {self._font_size}（点击切换小/中/大）"
        )
        self.btn_font.setStyleSheet(_mini_btn_css)
        self.btn_font.clicked.connect(self.cycle_font_size)
        header_row.addWidget(self.btn_font)

        self.btn_bookmark = QPushButton("")
        self.btn_bookmark.setFixedSize(26, 24)
        self.btn_bookmark.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bookmark.setToolTip("Mark Highlight (Ctrl+Alt+M)" if is_en_ui() else "标记重点 (Ctrl+Alt+M)")
        from PySide6.QtCore import QSize
        self.btn_bookmark.setIcon(make_menu_icon("star", "#475569", size=14))
        self.btn_bookmark.setIconSize(QSize(14, 14))
        self.btn_bookmark.setStyleSheet(
            "QPushButton{background:transparent; border:none; border-radius:6px;}"
            "QPushButton:hover{background:#FEF3C7;}"
        )
        self.btn_bookmark.clicked.connect(self.bookmark_requested.emit)
        header_row.addWidget(self.btn_bookmark)

        self.btn_copy = QPushButton(tr("sub_copy"))
        self.btn_copy.setFixedHeight(24)
        self.btn_copy.setMinimumWidth(42)
        self.btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy.setToolTip(tr("sub_copy_tip"))
        self.btn_copy.setStyleSheet(_mini_btn_css)
        self.btn_copy.clicked.connect(self._copy_current_text)
        header_row.addWidget(self.btn_copy)

        # Subtle vertical divider separating tool actions from close button
        from PySide6.QtWidgets import QFrame
        close_sep = QFrame(self)
        close_sep.setFixedSize(1, 13)
        close_sep.setStyleSheet("background:rgba(15,23,42,0.10); border:none;")
        header_row.addWidget(close_sep)

        self.btn_close = QPushButton("")
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip(tr("sub_close_tip"))
        self.btn_close.setIcon(make_menu_icon("x", "#64748B", size=14))
        self.btn_close.setIconSize(QSize(14, 14))
        self.btn_close.setStyleSheet(
            "QPushButton{background:transparent; border:none; border-radius:6px;}"
            "QPushButton:hover{background:#FFE4E6;}"
        )
        self.btn_close.clicked.connect(self.close_by_user)
        header_row.addWidget(self.btn_close)

        content_col.addLayout(header_row)

        # Collapsible recent-sentences history drawer (shows previous 2-3 committed utterances)
        self.history_label = QLabel("")
        self.history_label.setTextFormat(Qt.TextFormat.RichText)
        self.history_label.setWordWrap(True)
        self.history_label.setStyleSheet(
            f"color:#64748B; font-family:{FONT_UI}; font-size:12px; line-height:145%;"
            " background:#F8FAFC; border:1px solid #EEF2F6; border-radius:8px; padding:6px 10px;"
        )
        self.history_label.hide()
        content_col.addWidget(self.history_label)

        # Main Subtitle Sentence (Crisp, High-Legibility Linear / Apple Typography)
        self.subtitle_text = QLabel(tr("sub_listening"))
        self.subtitle_text.setTextFormat(Qt.TextFormat.RichText)
        self.subtitle_text.setStyleSheet(
            f"color: {G.text}; font-family: {FONT_UI}; "
            f"font-size: {self._font_size}px; font-weight: 500; line-height: 145%;"
            " background: transparent; padding-top: 1px;"
        )
        self.subtitle_text.setWordWrap(True)
        content_col.addWidget(self.subtitle_text)

        # Bilingual Real-time Translation Pill (ZH mode: EN->ZH; EN mode: ZH->EN)
        self.translation_widget = QWidget()
        self.translation_widget.hide()
        tr_lay = QHBoxLayout(self.translation_widget)
        tr_lay.setContentsMargins(0, 2, 0, 0)
        tr_lay.setSpacing(7)

        self.tr_badge = QLabel("EN" if is_en_ui() else "译")
        self.tr_badge.setFixedSize(24, 19)
        self.tr_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tr_badge.setStyleSheet(
            f"background: #EFF6FF; color: {G.accent}; border: none; border-radius: 5px; "
            f"font-family: {FONT_UI}; font-size: {T.micro.size}px; font-weight: 600;"
        )
        self._tr_badge_col = QVBoxLayout()
        top_pad = 6 if self._font_size >= 24 else (4 if self._font_size >= 20 else 2)
        self._tr_badge_col.setContentsMargins(0, top_pad, 0, 0)
        self._tr_badge_col.setSpacing(0)
        self._tr_badge_col.addWidget(self.tr_badge, 0, Qt.AlignmentFlag.AlignTop)
        self._tr_badge_col.addStretch()
        tr_lay.addLayout(self._tr_badge_col)

        self.translation_label = QLabel("")
        self.translation_label.setStyleSheet(self._tr_css(False))
        self.translation_label.setWordWrap(True)
        tr_lay.addWidget(self.translation_label, 1)
        content_col.addWidget(self.translation_widget)

        layout.addLayout(content_col, 1)

        # Force grayscale antialiasing on layered translucent Win32 window to eliminate ClearType subpixel fringing
        _clean_font = QFont("Microsoft YaHei UI")
        _clean_font.setStyleStrategy(
            QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias
        )
        self.setFont(_clean_font)
        for _w in (
            self.speaker_label,
            self.status_label,
            self.subtitle_text,
            self.tr_badge,
            self.translation_label,
            self.history_label,
            self.btn_hist,
            self.btn_font,
            self.btn_bookmark,
            self.btn_copy,
            self.btn_close,
        ):
            _wf = QFont(_w.font())
            _wf.setStyleStrategy(
                QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias
            )
            _w.setFont(_wf)

        # 3. Slide Thumbnail Slot
        self.slide_thumb = QLabel()
        self.slide_thumb.setFixedSize(72, 48)
        self.slide_thumb.setStyleSheet("background: transparent;")
        self.slide_thumb.hide()
        layout.addWidget(self.slide_thumb, 0, Qt.AlignmentFlag.AlignVCenter)

    def refresh_language(self):
        if hasattr(self, "tr_badge"):
            self.tr_badge.setText("EN" if is_en_ui() else "译")
        if hasattr(self, "btn_hist"):
            self.btn_hist.setText("Log" if is_en_ui() else "历史")
            self.btn_hist.setToolTip("Recent Captions (Scroll Up)" if is_en_ui() else "展开/收起前几句字幕（也可滚轮上滑）")
        if hasattr(self, "btn_font"):
            self.btn_font.setToolTip("Cycle Font Size (16 / 20 / 24px)" if is_en_ui() else "切换字幕字号 (16 / 20 / 24px)")
        if hasattr(self, "btn_bookmark"):
            self.btn_bookmark.setToolTip("Mark Highlight (Ctrl+Alt+M)" if is_en_ui() else "标记重点 (Ctrl+Alt+M)")
        if hasattr(self, "btn_copy"):
            self.btn_copy.setText(tr("sub_copy"))
            self.btn_copy.setToolTip(tr("sub_copy_tip"))
        if hasattr(self, "btn_close"):
            self.btn_close.setToolTip(tr("sub_close_tip"))
        if hasattr(self, "speaker_label"):
            self.speaker_label.setText(display_speaker_name(self.last_speaker))
        if hasattr(self, "status_label") and not self.is_speaking:
            self.status_label.setText(tr("sub_ready"))
        if self._history_expanded:
            self._refresh_history_drawer()

    def _copy_current_text(self):
        txt = getattr(self, "last_text", "")
        if self.last_translation:
            prefix = "EN: " if is_en_ui() else "译："
            txt += f"\n{prefix}{self.last_translation}"
        QApplication.clipboard().setText(txt)
        self.btn_copy.setText(tr("sub_copied"))
        self._copy_reset_timer.start(1500)

    def _position_at_bottom(self):
        screen = self._current_screen()
        if screen:
            geom = screen.availableGeometry()
            x = geom.x() + (geom.width() - self.width()) // 2
            y = geom.y() + geom.height() - self.height() - 28
            self.move(x, y)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self._has_custom_pos = True
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._drag_pos = QPoint()
            event.accept()

    def set_speaker_badge(self, speaker_name: str):
        idx = 0
        if " " in speaker_name:
            try:
                idx = int(speaker_name.split()[-1]) - 1
            except Exception:
                idx = abs(hash(speaker_name))
        else:
            idx = abs(hash(speaker_name))

        c1, c2 = speaker_color(idx)[::-1]
        size = 24
        dpr = 2.0
        s = int(size * dpr)
        pix = QPixmap(s, s)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        grad = QLinearGradient(0, 0, s, s)
        grad.setColorAt(0.0, QColor(c1))
        grad.setColorAt(1.0, QColor(c2))
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(1.0, 1.0, s - 2.0, s - 2.0))
        p.setPen(QColor("#FFFFFF"))
        char = speaker_avatar_chars(speaker_name)
        af = QFont("Microsoft YaHei UI")
        af.setPixelSize(int(s * (0.37 if len(char) > 1 else 0.46)))
        af.setWeight(QFont.Weight.DemiBold)
        p.setFont(af)
        p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, char)
        p.end()
        pix.setDevicePixelRatio(dpr)
        self.avatar_label.setPixmap(pix)
        # Harmonize speaker name pill with the speaker's semantic avatar color
        if hasattr(self, "speaker_label"):
            qc = QColor(c2)
            bg_rgba = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 26)"
            self.speaker_label.setStyleSheet(
                f"background: {bg_rgba}; color: {c2}; border: none; border-radius: 10px;"
                f" padding: 2px 10px; font-family: {FONT_UI}; font-size: 11.5px; font-weight: 600;"
            )

    def set_default_avatar(self):
        self.set_speaker_badge(self.last_speaker or "发言人 1")

    def update_avatar(self, avatar_path: Optional[str]):
        if not self.is_active_session:
            return
        if avatar_path and Path(avatar_path).exists():
            self.last_avatar = avatar_path
            src = QPixmap(avatar_path)
            if not src.isNull():
                size = 24
                dpr = 2.0
                s = int(size * dpr)
                scaled_src = src.scaled(
                    s, s, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
                )
                out = QPixmap(s, s)
                out.fill(Qt.GlobalColor.transparent)
                p = QPainter(out)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                from PySide6.QtGui import QPainterPath
                path = QPainterPath()
                path.addEllipse(QRectF(1.0, 1.0, s - 2.0, s - 2.0))
                p.setClipPath(path)
                sx = max(0, (scaled_src.width() - s) // 2)
                sy = max(0, (scaled_src.height() - s) // 2)
                p.drawPixmap(0, 0, scaled_src, sx, sy, s, s)
                p.setClipping(False)
                p.end()
                out.setDevicePixelRatio(dpr)
                self.avatar_label.setPixmap(out)

    def update_subtitle_text(self, text: str):
        """Live updates finalized subtitle text in-place when async ASR refinement finishes."""
        if not self.is_active_session or self.is_streaming:
            return
        clean_txt = (text or "").strip()
        if not clean_txt or clean_txt == (self.last_text or "").strip():
            return
        self.last_text = clean_txt
        if self._recent_history:
            self._recent_history[-1]["text"] = clean_txt
            if self._history_expanded:
                self._refresh_history_drawer()
        self.subtitle_text.setText(html.escape(clean_txt).replace("\n", "<br>"))
        self._adjust_height()

    def update_translation(self, translation: str):
        """Live updates English-to-Chinese translation in-place without touching speech transcription."""
        if not self.is_active_session:
            return
        clean_tr = (translation or "").strip()
        if not clean_tr:
            return
        self.last_translation = clean_tr
        is_pending = clean_tr in ("正在实时翻译...", "正在实时同声传译...", "Translating to English...", "Translating live...")
        if self._recent_history and not is_pending:
            self._recent_history[-1]["translation"] = clean_tr
        self.translation_label.setText(clean_tr)
        self.translation_label.setStyleSheet(self._tr_css(is_pending))
        self.translation_widget.show()
        self._adjust_height()

    def clear_pending_translation(self):
        """Hides the translation row if it is still showing a pending placeholder."""
        if not self.is_active_session:
            return
        cur = self.translation_label.text().strip()
        if not cur or cur in ("正在实时翻译...", "正在实时同声传译...", "Translating to English...", "Translating live..."):
            self.last_translation = None
            self.translation_label.setText("")
            self.translation_widget.hide()
            self._adjust_height()

    def set_speaking_active(self, is_speaking: bool):
        if not self.is_active_session:
            return
        self.is_speaking = is_speaking
        self.wave_bars.set_volume(self.current_volume, is_speaking)
        if is_speaking:
            self.status_label.setText("Live transcribing..." if is_en_ui() else "正在实时识别...")
            self.status_label.setStyleSheet(
                _status_css("active")
            )
        else:
            # If a partial utterance was discarded as noise/short without emitting a final subtitle,
            # exit streaming state so the cursor never freezes and refinements are not blocked.
            if self.is_streaming:
                self.is_streaming = False
                self._blink_timer.stop()
                self._streaming_raw_text = ""
                if self.last_text:
                    self.subtitle_text.setText(html.escape(self.last_text).replace("\n", "<br>"))
                    if self.last_translation:
                        self.translation_label.setText(self.last_translation)
                        self.translation_widget.show()
                    else:
                        self.translation_widget.hide()
                else:
                    self.subtitle_text.setText(tr("sub_listening"))
                    self.translation_widget.hide()
                self._adjust_height()
            self.status_label.setText(tr("sub_ready"))
            self.status_label.setStyleSheet(
                _status_css("idle")
            )

    def _adjust_height(self):
        """Dynamically sizes the pill vertically so multi-line English + Chinese translations never clip."""
        avail_w = self.width() - (168 if self.slide_thumb.isVisible() else 96)
        h_hist = 0
        if hasattr(self, "history_label") and self.history_label.isVisible():
            h_hist = max(24, self.history_label.heightForWidth(avail_w - 16)) + 12
        h_sub = max(26, self.subtitle_text.heightForWidth(avail_w))
        h_tr = 0
        if self.translation_widget.isVisible():
            h_tr_lbl = max(22, self.translation_label.heightForWidth(avail_w - 32))
            self.translation_label.setMinimumHeight(h_tr_lbl)
            h_tr = h_tr_lbl + 12
        # Generous vertical budget including outer ambient shadow pad (16px)
        target_h = max(106, min(360, 90 + h_hist + h_sub + h_tr))
        if target_h != self.height():
            old_bottom = self.y() + self.height()
            self.setFixedHeight(target_h)
            screen = self._current_screen()
            if not self._has_custom_pos:
                if screen:
                    geom = screen.availableGeometry()
                    new_y = geom.y() + geom.height() - target_h - 28
                    self.move(self.x(), new_y)
            else:
                min_y = screen.availableGeometry().y() + 10 if screen else 10
                self.move(self.x(), max(min_y, old_bottom - target_h))

    def display_partial_subtitle(
        self,
        text: str,
        speaker: Optional[str] = None,
        avatar_path: Optional[str] = None,
        translation: Optional[str] = None,
        is_english: bool = False,
    ):
        """Displays real-time streaming output with typing cursor as the speaker talks."""
        if not self.is_active_session or not text:
            return
        was_streaming = self.is_streaming
        prev_speaker = self.last_speaker
        self.is_streaming = True
        self._streaming_raw_text = text
        if not self._blink_timer.isActive():
            self._cursor_on = True
            self._blink_timer.start()

        eff_speaker = speaker or self.last_speaker or tr("speaker_default")
        if speaker:
            self.last_speaker = speaker
            self.speaker_label.setText(display_speaker_name(speaker))

        safe_txt = html.escape(text).replace("\n", "<br>")
        c_tag = _CURSOR_ON if self._cursor_on else _CURSOR_OFF
        self.subtitle_text.setText(f"{safe_txt}{c_tag}")
        if not self._slide_restore_timer.isActive():
            self.status_label.setText("● Live transcribing..." if is_en_ui() else "● 流式转录中...")
            self.status_label.setStyleSheet(
                _status_css("info")
            )

        _pending_tokens = ("正在实时翻译...", "正在实时同声传译...", "Translating to English...", "Translating live...")
        clean_tr = (translation or "").strip()
        ui_en = is_en_ui()
        needs_pending_tr = (not ui_en and bool(is_english)) or (ui_en and any("\u4e00" <= ch <= "\u9fff" for ch in (text or "")))
        if clean_tr:
            self.last_translation = clean_tr
            is_pending = clean_tr in _pending_tokens
            self.translation_label.setText(clean_tr)
            self.translation_label.setStyleSheet(self._tr_css(is_pending))
            self.translation_widget.show()
        elif needs_pending_tr:
            existing_tr = self.translation_label.text().strip()
            if was_streaming and self.translation_widget.isVisible() and existing_tr and existing_tr not in _pending_tokens:
                pass
            elif was_streaming and self.last_translation and self.last_translation not in _pending_tokens:
                self.translation_label.setText(self.last_translation)
                self.translation_label.setStyleSheet(self._tr_css(False))
                self.translation_widget.show()
            else:
                self.last_translation = None
                self.translation_label.setText(tr("sub_translating"))
                self.translation_label.setStyleSheet(self._tr_css(True))
                self.translation_widget.show()
        else:
            self.last_translation = None
            self.translation_widget.hide()

        self._adjust_height()

        if avatar_path and Path(avatar_path).exists():
            self._speaker_avatars[eff_speaker] = avatar_path
            self.last_avatar = avatar_path
            self.update_avatar(avatar_path)
        else:
            known_av = self._speaker_avatars.get(eff_speaker)
            if known_av and Path(known_av).exists():
                self.last_avatar = known_av
                self.update_avatar(known_av)
            elif eff_speaker == prev_speaker and self.last_avatar and Path(self.last_avatar).exists():
                self.update_avatar(self.last_avatar)
            else:
                self.last_avatar = None
                self.set_speaker_badge(eff_speaker)

        if not self.user_closed and not self.isVisible():
            self.show()

    def display_subtitle(
        self,
        speaker: str,
        text: str,
        avatar_path: Optional[str] = None,
        translation: Optional[str] = None,
    ):
        """Commits the finalized segment with punctuation & optional translation."""
        if not self.is_active_session:
            return
        prev_speaker = self.last_speaker
        self.is_streaming = False
        self._blink_timer.stop()
        self.last_speaker = speaker
        self.last_text = text
        self.last_translation = translation

        clean_hist_txt = (text or "").strip()
        if clean_hist_txt and clean_hist_txt != tr("sub_listening"):
            if not self._recent_history or self._recent_history[-1].get("text") != clean_hist_txt:
                self._recent_history.append({
                    "speaker": speaker,
                    "text": clean_hist_txt,
                    "translation": (translation or "").strip(),
                })
                if len(self._recent_history) > 6:
                    self._recent_history = self._recent_history[-6:]
                if self._history_expanded:
                    self._refresh_history_drawer()

        if not self._slide_restore_timer.isActive():
            self.slide_thumb.hide()
            self.status_label.setText("● Captions Ready (Drag)" if is_en_ui() else "● 实时字幕就绪 (可拖动)")
            self.status_label.setStyleSheet(
                _status_css("idle")
            )

        self.speaker_label.setText(display_speaker_name(speaker))
        self.subtitle_text.setText(html.escape(text or "").replace("\n", "<br>"))

        clean_trans = (translation or "").strip()
        if clean_trans:
            self.last_translation = clean_trans
            is_pending = clean_trans in ("正在实时翻译...", "正在实时同声传译...", "Translating to English...", "Translating live...")
            self.translation_label.setText(clean_trans)
            self.translation_label.setStyleSheet(self._tr_css(is_pending))
            self.translation_widget.show()
        else:
            self.translation_widget.hide()

        self._adjust_height()

        if avatar_path and Path(avatar_path).exists():
            self._speaker_avatars[speaker] = avatar_path
            self.last_avatar = avatar_path
            self.update_avatar(avatar_path)
        else:
            known_av = self._speaker_avatars.get(speaker)
            if known_av and Path(known_av).exists():
                self.last_avatar = known_av
                self.update_avatar(known_av)
            elif speaker and speaker == prev_speaker and self.last_avatar and Path(self.last_avatar).exists():
                self.update_avatar(self.last_avatar)
            else:
                self.last_avatar = None
                self.set_speaker_badge(speaker)

        if not self.user_closed:
            self.show()

    def display_slide_captured(
        self,
        slide_index: int,
        ocr_snippet: str,
        image_path: Optional[str] = None,
        is_manual: bool = False,
    ):
        """
        Shows non-intrusive slide capture thumbnail & OCR toast without interrupting
        active speech captions or real-time English-to-Chinese translations.
        """
        if not self.is_active_session:
            return

        raw_ocr = (ocr_snippet or "").strip()
        if is_en_ui():
            # In English mode, prefer English OCR lines and never leak Chinese subtitle lines into the EN status bar
            en_lines = [
                ln.strip() for ln in raw_ocr.splitlines()
                if ln.strip() and not re.search(r"[\u4e00-\u9fff]", ln) and re.search(r"[A-Za-z]{2,}", ln)
            ]
            if en_lines:
                clean_ocr = " ".join(en_lines)
            else:
                en_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_+#.:/-]*", raw_ocr)
                clean_ocr = " ".join(en_tokens) if len(en_tokens) >= 2 else ""
        else:
            clean_ocr = raw_ocr.replace("\n", " ").strip()
        if len(clean_ocr) > 30:
            clean_ocr = clean_ocr[:28] + "..."

        if is_en_ui():
            badge_prefix = "Captured slide" if is_manual else "Auto-captured slide"
        else:
            badge_prefix = "已拍板书" if is_manual else "自动抓拍板书"
        self.status_label.setText(f"{badge_prefix} #{slide_index} · {clean_ocr}" if clean_ocr else f"{badge_prefix} #{slide_index}")
        self.status_label.setStyleSheet(
            _status_css("active")
        )

        # Only show full banner in text box if completely idle; otherwise preserve live subtitles & translation!
        if self.last_text in ("正在聆听会议发言...", "Listening for speech...") and not self.is_streaming:
            self.speaker_label.setText(f"Slide #{slide_index}" if is_en_ui() else f"文档/板书抓拍 #{slide_index}")
            self.subtitle_text.setText(html.escape(f"「{clean_ocr}」" if not is_en_ui() else clean_ocr))
            self.translation_widget.hide()

        if image_path and Path(image_path).exists():
            src_pm = QPixmap(image_path)
            if not src_pm.isNull():
                dpr = 2.0
                tw, th = int(72 * dpr), int(48 * dpr)
                scaled = src_pm.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                rounded = QPixmap(tw, th)
                rounded.fill(Qt.GlobalColor.transparent)
                rp = QPainter(rounded)
                rp.setRenderHint(QPainter.RenderHint.Antialiasing)
                rp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                from PySide6.QtGui import QPainterPath
                rpath = QPainterPath()
                rpath.addRoundedRect(QRectF(0, 0, tw, th), 6.0 * dpr, 6.0 * dpr)
                rp.setClipPath(rpath)
                rp.drawPixmap((tw - scaled.width()) // 2, (th - scaled.height()) // 2, scaled)
                rp.setClipping(False)
                rp.setPen(QPen(QColor(0, 0, 0, 26), 1.0 * dpr))
                rp.setBrush(Qt.BrushStyle.NoBrush)
                rp.drawRoundedRect(QRectF(0.5 * dpr, 0.5 * dpr, tw - dpr, th - dpr), 6.0 * dpr, 6.0 * dpr)
                rp.end()
                rounded.setDevicePixelRatio(dpr)
                self.slide_thumb.setPixmap(rounded)
                self.slide_thumb.show()

        self._adjust_height()
        if not self.user_closed:
            self.show()
        self._slide_restore_timer.start(3500)

    def update_slide_ocr(self, slide_index: int, ocr_snippet: str):
        """Refreshes the slide OCR status banner once background OCR completes."""
        if not self.is_active_session:
            return
        raw_ocr = (ocr_snippet or "").strip()
        if is_en_ui():
            en_lines = [
                ln.strip() for ln in raw_ocr.splitlines()
                if ln.strip() and not re.search(r"[\u4e00-\u9fff]", ln) and re.search(r"[A-Za-z]{2,}", ln)
            ]
            if en_lines:
                clean_ocr = " ".join(en_lines)
            else:
                en_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_+#.:/-]*", raw_ocr)
                clean_ocr = " ".join(en_tokens) if len(en_tokens) >= 2 else ""
        else:
            clean_ocr = raw_ocr.replace("\n", " ").strip()
        if len(clean_ocr) > 30:
            clean_ocr = clean_ocr[:28] + "..."
        cur_status = self.status_label.text()
        if self._slide_restore_timer.isActive() or "已拍板书" in cur_status or "Captured slide" in cur_status:
            prefix = "Captured slide" if is_en_ui() else "已拍板书"
            self.status_label.setText(f"{prefix} #{slide_index} · {clean_ocr}" if clean_ocr else f"{prefix} #{slide_index}")
            self._slide_restore_timer.start(3500)
        if self.speaker_label.text().startswith(("文档/板书抓拍", "Slide #")):
            self.subtitle_text.setText(html.escape(clean_ocr if is_en_ui() else f"「{clean_ocr}」"))
            self._adjust_height()

    def _restore_from_slide(self):
        if not self.is_active_session:
            return
        self.slide_thumb.hide()
        if self.is_streaming:
            self.status_label.setText("● Live transcribing..." if is_en_ui() else "● 流式转录中...")
            self.status_label.setStyleSheet(
                _status_css("info")
            )
            self._adjust_height()
        else:
            self.display_subtitle(self.last_speaker, self.last_text, self.last_avatar, self.last_translation)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        w, h = self.width(), self.height()
        pill_rect = QRectF(9.0, 7.0, w - 18.0, h - 19.0)

        # Silky 4-layer cool ambient drop shadow (matches FlagshipPopupMenu, strictly inside widget bounds)
        painter.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(7.0, 4.0, 4), (4.5, 2.5, 7), (2.2, 1.5, 11), (0.8, 0.8, 13)]:
            sh = pill_rect.adjusted(-inset, -inset + dy, inset, inset + dy)
            painter.setBrush(QColor(15, 23, 42, alpha))
            painter.drawRoundedRect(sh, 18.0 + inset * 0.4, 18.0 + inset * 0.4)

        # Pure white surface + ultra-fine hairline border
        painter.setBrush(QColor(255, 255, 255, 255))
        painter.setPen(QPen(QColor(15, 23, 42, 24), 1.0))
        painter.drawRoundedRect(pill_rect, 18.0, 18.0)
