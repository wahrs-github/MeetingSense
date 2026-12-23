# -*- coding: utf-8 -*-
"""
MeetingSense Copilot Main Coordinator (Thread-Safe Qt Signal Architecture)
All background workers (Audio, Video, ASR, Vision) communicate with UI exclusively
via Qt queued signals so the UI runs at a locked 60FPS with zero lag.
"""

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import numpy as np
from PySide6.QtCore import QObject, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from meeting_copilot.agent_bridge.antigravity_bridge import (
    auto_generate_and_save_minutes,
    build_meeting_markdown,
    derive_meeting_title,
    ensure_local_llama_server,
    generate_two_stage_minutes,
    stop_local_llama_server,
)
from meeting_copilot.config import (
    DATA_DIR,
    RECORDINGS_DIR,
    SPEAKERS_FILE,
    _atomic_write_text,
    add_history_entry,
    ensure_directories,
    load_settings,
    save_settings,
)
from meeting_copilot.i18n import (
    get_language,
    is_english,
    register_language_listener,
    set_language,
    tr,
)
from meeting_copilot.core.asr_engine import StreamingASREngine, preload_asr_model
from meeting_copilot.core.pdf_generator import generate_slides_pdf
from meeting_copilot.core.recorder import (
    RealtimeAudioStreamer,
    VideoRecorderCV,
    capture_desktop_screen,
    list_devices,
    merge_audio_video,
    release_prewarmed_camera,
    resolve_default_devices,
)
from meeting_copilot.core.speaker_matcher import SpeakerMatcher
from meeting_copilot.core.visual_extractor import AsyncVisionAnalyzer
from meeting_copilot.ui.camera_pip import CameraPiPWindow
from meeting_copilot.ui.floating_ball import DesktopFloatingBall
from meeting_copilot.ui.history_dialog import HistoryDialog
from meeting_copilot.ui.live_subtitles import LiveSubtitlesWindow
from meeting_copilot.ui.start_dialog import StartRecordingDialog
from meeting_copilot.ui.design_tokens import C, FONT_UI, R, T, apply_global_style


class WorkerSignalBridge(QObject):
    """Thread-safe Qt signal bus bridging background worker threads to the main GUI thread."""
    preview_frame_ready = Signal(object)                # rgb numpy array
    volume_updated = Signal(float)                      # 0.0 ~ 1.0
    speech_active_changed = Signal(bool)                # True when speaking
    subtitle_received = Signal(dict)                    # segment dict
    partial_subtitle_received = Signal(dict)            # real-time streaming preview dict
    vision_status_updated = Signal(bool, bool, str)     # has_face, has_text, avatar_path
    text_roi_updated = Signal(object)                   # ROI dict or None
    slide_captured = Signal(dict)                       # slide entry dict
    slide_ocr_updated = Signal(dict)                    # deferred OCR completion dict
    finalize_completed = Signal(str)                    # emitted with session_id when post-processing finishes
    minutes_stream_chunk = Signal(str, str, str)        # (session_id, stage, accumulated_md)
    minutes_stage_changed = Signal(str, str, str)       # (session_id, stage, template_id)


class MeetingCopilotApp:
    def __init__(self):
        ensure_directories()
        self.settings = load_settings()
        preload_asr_model()
        threading.Thread(target=list_devices, daemon=True).start()
        # Privacy & OEM rule: NEVER pre-open/occupy webcam while idle (avoids LED on + Teams/Zoom conflict)

        # Thread-safe signal bus
        self.bus = WorkerSignalBridge()
        self.bus.preview_frame_ready.connect(self._gui_on_preview_frame)
        self.bus.volume_updated.connect(self._gui_on_volume)
        self.bus.speech_active_changed.connect(self._gui_on_speech_active)
        self.bus.subtitle_received.connect(self._gui_on_subtitle)
        self.bus.partial_subtitle_received.connect(self._gui_on_partial_subtitle)
        self.bus.vision_status_updated.connect(self._gui_on_vision_status)
        self.bus.text_roi_updated.connect(self._gui_on_text_roi_updated)
        self.bus.slide_captured.connect(self._gui_on_slide_captured)
        self.bus.slide_ocr_updated.connect(self._gui_on_slide_ocr_updated)
        self.bus.finalize_completed.connect(self._gui_on_finalize_completed)
        self.bus.minutes_stream_chunk.connect(self._gui_on_minutes_stream_chunk)
        self.bus.minutes_stage_changed.connect(self._gui_on_minutes_stage_changed)
        self._live_minutes_stream_state: Dict[str, Dict[str, str]] = {}

        # UI Components
        self.floating_ball = DesktopFloatingBall()
        self.live_subtitles = LiveSubtitlesWindow(
            click_through=bool(self.settings.get("click_through_subtitles", False)),
            font_size=int(self.settings.get("subtitle_font_size", 16) or 16),
        )
        self.camera_pip = CameraPiPWindow()
        self.history_dialog: HistoryDialog = None

        # Session State
        self.session_id: str = ""
        self.session_dir: Path = None
        self.started_at: str = ""
        self.start_timestamp: float = 0.0
        self._session_mono_start: float = 0.0
        self._session_paused_total: float = 0.0
        self._session_pause_started: Optional[float] = None
        self._session_bookmarks: List[Dict[str, object]] = []
        self._hotkey_mgr = None

        # Background Engines
        self.audio_streamer: RealtimeAudioStreamer = None
        self.video_recorder: VideoRecorderCV = None
        self.asr_engine: StreamingASREngine = None
        self.vision_analyzer: AsyncVisionAnalyzer = None

        # Multimodal Multi-Speaker Recognition & Voiceprint Matcher
        self.speaker_matcher = SpeakerMatcher(SPEAKERS_FILE)

        self._current_speaker = "发言人 1"
        self._current_avatar: str = None
        self._last_committed_utt_id: int = 0
        self._finalize_thread: threading.Thread = None
        self._shutting_down: bool = False
        self._quit_after_finalize: bool = False
        self._force_quit_requested: bool = False
        self._single_instance_server = None
        self.tray = None

        self._setup_system_tray()
        self._connect_ui_signals()
        self._setup_global_hotkeys()
        self._setup_agent_trigger_watcher()
        QTimer.singleShot(600, self._maybe_show_onboarding)
        QTimer.singleShot(1100, self._check_crashed_session_recovery)

    def _setup_system_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.floating_ball)
        
        # Load high-tech AI smart meeting tray icon
        res_dir = Path(__file__).resolve().parent / "ui" / "resources"
        tray_png = res_dir / "tray_icon.png"
        app_ico = res_dir / "app_icon.ico"
        app_png = res_dir / "app_icon.png"
        
        if tray_png.exists():
            self.tray.setIcon(QIcon(str(tray_png)))
        elif app_ico.exists():
            self.tray.setIcon(QIcon(str(app_ico)))
        elif app_png.exists():
            self.tray.setIcon(QIcon(str(app_png)))
        else:
            pixmap = QPixmap(32, 32)
            pixmap.fill(Qt.GlobalColor.transparent)
            p = QPainter(pixmap)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor("#007AFF"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(2, 2, 28, 28), 7, 7)
            p.setPen(QColor("#FFFFFF"))
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(15)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRectF(0, 0, 32, 32), Qt.AlignmentFlag.AlignCenter, "M")
            p.end()
            self.tray.setIcon(QIcon(pixmap))

        self.tray.setToolTip(tr("tray_tooltip"))

        tray_menu = QMenu()
        tray_menu.setStyleSheet(
            f"QMenu{{background-color:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
            f" border-radius:{R.md}px; padding:6px; font-family:{FONT_UI}; font-size:{T.caption.size}px;}}"
            f"QMenu::item{{padding:7px 24px 7px 14px; border-radius:{R.xs}px; margin:1px 4px;}}"
            f"QMenu::item:selected{{background-color:{C.accent_tint}; color:{C.accent};}}"
            f"QMenu::item:disabled{{color:{C.ink_disabled};}}"
            f"QMenu::separator{{height:1px; background:{C.line_subtle}; margin:4px 8px;}}"
        )
        self.act_start = tray_menu.addAction(tr("tray_start"))
        self.act_start.triggered.connect(self.on_start_requested)

        self.act_locate = tray_menu.addAction("Locate Floating Orb" if is_english() else "定位/恢复悬浮球")
        self.act_locate.triggered.connect(self.floating_ball.relocate_to_default_position)

        self.act_sub = tray_menu.addAction(tr("ball_btn_subtitles"))
        self.act_sub.triggered.connect(self.live_subtitles.reopen_by_user)

        self.act_click_through = tray_menu.addAction(
            "Subtitle Click-Through" if is_english() else "字幕鼠标穿透"
        )
        self.act_click_through.setCheckable(True)
        self.act_click_through.setChecked(bool(self.settings.get("click_through_subtitles", False)))
        self.act_click_through.toggled.connect(self._on_click_through_toggled)

        self.act_history = tray_menu.addAction(tr("tray_history"))
        self.act_history.triggered.connect(lambda: self.on_history_requested())
        self.act_settings = tray_menu.addAction(tr("tray_settings"))
        self.act_settings.triggered.connect(self.on_settings_requested)
        self.act_about = tray_menu.addAction("About & Tools" if is_english() else "关于与系统工具")
        self.act_about.triggered.connect(self.on_about_tools_requested)
        self.act_lang = tray_menu.addAction(tr("menu_switch_lang"))
        self.act_lang.triggered.connect(lambda: set_language("en" if get_language() == "zh" else "zh"))
        self.act_unload_llm = tray_menu.addAction("Release LLM Memory" if is_english() else "释放大模型内存")
        self.act_unload_llm.triggered.connect(self._on_manual_unload_llm)
        tray_menu.addSeparator()
        self.act_quit = tray_menu.addAction(tr("tray_quit"))
        self.act_quit.triggered.connect(self.request_quit)

        def _sync_tray_menu():
            is_idle = self.floating_ball.state == "idle"
            en = is_english()
            self.act_start.setEnabled(is_idle)
            if is_idle:
                self.act_start.setText(tr("tray_start"))
            else:
                self.act_start.setText(f"In Progress ({self.floating_ball.state})" if en else f"会议进行中 ({self.floating_ball.state})")
            self.act_locate.setText("Locate Floating Orb" if en else "定位/恢复悬浮球")
            self.act_sub.setText(tr("ball_btn_subtitles"))
            self.act_click_through.setText("Subtitle Click-Through" if en else "字幕鼠标穿透")
            self.act_click_through.blockSignals(True)
            self.act_click_through.setChecked(bool(self.live_subtitles.click_through))
            self.act_click_through.blockSignals(False)
            self.act_history.setText(tr("tray_history"))
            self.act_settings.setText(tr("tray_settings"))
            self.act_about.setText("About & Tools" if en else "关于与系统工具")
            self.act_lang.setText(tr("menu_switch_lang"))
            self.act_unload_llm.setText("Release LLM Memory" if en else "释放大模型内存")
            try:
                from meeting_copilot.agent_bridge.antigravity_bridge import is_local_llama_running
                self.act_unload_llm.setEnabled(is_local_llama_running())
            except Exception:
                self.act_unload_llm.setEnabled(False)
            self.act_quit.setText(tr("tray_quit"))

        tray_menu.aboutToShow.connect(_sync_tray_menu)
        self.tray_menu = tray_menu
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

        register_language_listener(self._on_language_changed)

    def _on_language_changed(self, lang: str):
        self.settings["language"] = lang
        if self.asr_engine is not None:
            self.asr_engine.language = lang
        self.tray.setToolTip(tr("tray_tooltip"))
        self.live_subtitles.refresh_language()
        self.camera_pip.update()
        self.floating_ball.update()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.floating_ball.relocate_to_default_position()
            if self.floating_ball.state in ("recording", "paused"):
                self.live_subtitles.reopen_by_user()

    def _connect_ui_signals(self):
        self.floating_ball.start_requested.connect(self.on_start_requested)
        self.floating_ball.stop_requested.connect(self.on_stop_requested)
        self.floating_ball.pause_toggled.connect(self.on_pause_toggled)
        self.floating_ball.subtitle_toggled.connect(self.on_subtitle_toggled)
        self.floating_ball.camera_toggled.connect(self.on_camera_pip_toggled)
        self.floating_ball.history_requested.connect(self.on_history_requested)
        self.floating_ball.settings_requested.connect(self.on_settings_requested)
        self.floating_ball.about_tools_requested.connect(self.on_about_tools_requested)
        self.floating_ball.bookmark_requested.connect(self.on_bookmark_requested)
        self.floating_ball.quit_requested.connect(self.request_quit)
        self.live_subtitles.bookmark_requested.connect(self.on_bookmark_requested)
        self.live_subtitles.font_size_changed.connect(self._on_subtitle_font_size_changed)
        self.live_subtitles.visibility_changed.connect(self._on_subtitle_visibility_changed)
        self.camera_pip.switch_view_requested.connect(self.on_switch_camera_view)
        self.camera_pip.mirror_toggle_requested.connect(self.on_toggle_camera_mirror)
        self.camera_pip.manual_capture_requested.connect(self.on_manual_capture_whiteboard)

    def _setup_global_hotkeys(self):
        try:
            from meeting_copilot.ui.win_hotkeys import GlobalHotkeyManager
            mgr = GlobalHotkeyManager()
            app = QApplication.instance()
            if app is not None:
                mgr.install(app)
                mgr.register_defaults(
                    on_pause=self.on_pause_toggled,
                    on_snap=self.on_manual_capture_whiteboard,
                    on_bookmark=self.on_bookmark_requested,
                )
            self._hotkey_mgr = mgr
        except Exception as e:
            print(f"[Meeting Copilot] Global hotkeys skipped: {e}")

    def _on_click_through_toggled(self, enabled: bool):
        self.live_subtitles.set_click_through(bool(enabled))
        self.settings["click_through_subtitles"] = bool(enabled)
        save_settings(self.settings)

    def _on_subtitle_font_size_changed(self, px: int):
        self.settings["subtitle_font_size"] = int(px)
        save_settings(self.settings)

    def on_bookmark_requested(self, note: str = ""):
        """Marks a timestamped highlight bookmark during an active meeting."""
        if self.floating_ball.state not in ("recording", "paused"):
            return
        elapsed = round(max(0.0, self._get_session_elapsed_sec()), 1)
        sec_i = int(elapsed)
        ts_str = f"{sec_i // 60:02d}:{sec_i % 60:02d}"
        snippet = (note or "").strip()
        if not snippet and self.asr_engine is not None and getattr(self.asr_engine, "all_segments", None):
            try:
                snippet = str(self.asr_engine.all_segments[-1].get("text", "")).strip()[:80]
            except Exception:
                snippet = ""
        bm = {
            "timestamp_sec": elapsed,
            "time_str": ts_str,
            "speaker": self._current_speaker or "发言人 1",
            "note": snippet or ("Key Moment" if is_english() else "重点标记"),
        }
        self._session_bookmarks.append(bm)
        self.floating_ball.flash_bookmark_saved()
        self.live_subtitles.flash_bookmark_saved(ts_str)

    def _on_subtitle_visibility_changed(self, visible: bool):
        self.floating_ball.set_subtitles_visible(visible)
        if not visible and self.floating_ball.state in ("recording", "paused") and self.live_subtitles.user_closed:
            self.floating_ball.show_subtitle_closed_tip()

    def on_subtitle_toggled(self):
        if self.floating_ball.state in ("recording", "paused"):
            self.live_subtitles.toggle_by_user()

    def on_camera_pip_toggled(self):
        if self.floating_ball.state in ("recording", "paused") and self.video_recorder is not None:
            if self.camera_pip.isVisible():
                self.camera_pip.hide()
            else:
                self.camera_pip.show()
                self.camera_pip.raise_()

    def on_switch_camera_view(self):
        if self.video_recorder is not None:
            new_view = self.video_recorder.cycle_camera_view()
            self.camera_pip.set_camera_view_mode(new_view)
            self.settings["camera_view"] = new_view
            save_settings(self.settings)

    def on_toggle_camera_mirror(self):
        if self.video_recorder is not None:
            new_state = self.video_recorder.toggle_mirror()
            self.camera_pip.set_mirrored_state(new_state)
            self.settings["camera_mirror"] = bool(new_state)
            save_settings(self.settings)
            if is_english():
                tip = "Camera flipped horizontally" if new_state else "Camera restored to original view"
                self.live_subtitles.display_subtitle("System", tip)
            else:
                tip = "已水平翻转画面（文字正向）" if new_state else "已恢复原始镜头画面"
                self.live_subtitles.display_subtitle("系统", tip)

    def on_manual_capture_whiteboard(self):
        """Instantly (<10ms) snapshots current camera or desktop screen upon user click/hotkey (📸 拍板书)."""
        if not self.vision_analyzer:
            return
        frame = None
        use_screen = getattr(self.vision_analyzer, "_slide_source", "camera") == "screen"
        if use_screen or self.video_recorder is None:
            frame = capture_desktop_screen()
        else:
            frame = self.video_recorder.get_latest_frame()
        if frame is None:
            return
        # Fire shutter flash immediately (<1ms) so capture feels instantaneous
        if self.camera_pip.isVisible():
            self.camera_pip.trigger_shutter_flash()
        slide = self.vision_analyzer.force_capture_slide_async(
            frame,
            on_ocr_done=lambda sl: self.bus.slide_ocr_updated.emit(sl),
        )
        if slide:
            self.live_subtitles.display_slide_captured(
                slide["slide_index"],
                slide["ocr_text"],
                slide["image_path"],
                is_manual=True,
            )

    def _setup_agent_trigger_watcher(self):
        self.trigger_timer = QTimer()
        self.trigger_timer.timeout.connect(self._check_agent_triggers)
        self.trigger_timer.start(800)

    def _check_agent_triggers(self):
        start_req = DATA_DIR / "agent_start_request.json"
        if start_req.exists():
            try:
                mode = "video"
                try:
                    req_data = json.loads(start_req.read_text(encoding="utf-8"))
                    if isinstance(req_data, dict):
                        mode = str(req_data.get("mode") or "video").lower()
                except Exception:
                    mode = "video"
                start_req.unlink(missing_ok=True)
                if self.floating_ball.state == "idle":
                    self.start_meeting(mic=True, cam=(mode != "audio"))
            except Exception:
                pass

        stop_req = DATA_DIR / "agent_stop_request.json"
        if stop_req.exists():
            try:
                stop_req.unlink(missing_ok=True)
                if self.floating_ball.state in ["recording", "paused"]:
                    self.on_stop_requested()
            except Exception:
                pass

    def run(self):
        self.floating_ball.show()
        self.show_welcome()

    def show_welcome(self):
        """启动时的优雅视觉反馈：悬浮球呼吸高亮 + macOS 气泡提示 + 任务栏托盘提示。"""
        self.floating_ball.show()
        self.floating_ball.raise_()
        self.floating_ball.pulse(4000)
        self.floating_ball.show_welcome_tip()
        if hasattr(self, "tray") and self.tray.isVisible():
            self.tray.showMessage(
                "MeetingSense Copilot",
                "Ready — floating orb is on the right edge of your screen."
                if is_english()
                else "智能感知插件已就绪，悬浮球已出现在屏幕右侧。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def on_activate_requested(self):
        """重复双击启动脚本时的响应：如果空闲，直接弹出会议启动对话框！"""
        self.floating_ball.show()
        self.floating_ball.raise_()
        self.floating_ball.pulse()
        if self.floating_ball.state == "idle":
            self.on_start_requested()
        elif self.floating_ball.state in ("recording", "paused"):
            self.live_subtitles.reopen_by_user()

    def on_start_requested(self):
        if self.floating_ball.state != "idle":
            return
        self.settings = load_settings()
        if not self.settings.get("remember_choice", False):
            dlg = StartRecordingDialog()
            if dlg.exec():
                self.settings = load_settings()
                opts = dlg.get_selected_options()
                self.start_meeting(
                    mic=opts["mic"],
                    cam=opts["cam"],
                    camera_view=opts.get("camera_view", "both"),
                    system_audio=opts.get("system_audio", self.settings.get("enable_system_audio", True)),
                    auto_ocr_slides=opts.get("auto_ocr_slides", self.settings.get("enable_ocr_slides", True)),
                    screen_capture=opts.get("screen_capture", self.settings.get("enable_screen_capture", False)),
                    slide_source=opts.get("slide_source"),
                )
        else:
            screen_pref = bool(
                self.settings.get(
                    "enable_screen_capture",
                    str(self.settings.get("slide_source") or "camera") == "screen",
                )
            )
            self.start_meeting(
                mic=self.settings.get("enable_microphone", True),
                cam=self.settings.get("enable_camera", True),
                camera_view=self.settings.get("camera_view", "both"),
                system_audio=self.settings.get("enable_system_audio", True),
                auto_ocr_slides=self.settings.get("enable_ocr_slides", self.settings.get("auto_ocr_slides", True)),
                screen_capture=screen_pref,
                slide_source="screen" if screen_pref else "camera",
            )

    def _rollback_failed_start(self, err: Exception):
        """Rolls back partial startup state if microphone or worker initialization fails."""
        print(f"[Meeting Copilot] Start meeting failed, rolling back: {err}")
        for comp_name in ("audio_streamer", "asr_engine", "vision_analyzer", "video_recorder"):
            comp = getattr(self, comp_name, None)
            if comp is not None:
                try:
                    comp.stop()
                except Exception:
                    pass
                setattr(self, comp_name, None)
        self.camera_pip.hide()
        self.live_subtitles.dismiss_and_hide()
        self.floating_ball.set_state("idle")
        try:
            release_prewarmed_camera()
        except Exception:
            pass
        for f in (DATA_DIR / "active_session.json", DATA_DIR / "live_context.json"):
            try:
                if f.exists():
                    f.unlink()
            except Exception:
                pass
        if getattr(self, "tray", None) and self.tray.isVisible():
            self.tray.showMessage(
                "MeetingSense Start Failed" if is_english() else "MeetingSense 启动失败",
                f"Unable to start recording: {err}" if is_english() else f"无法启动录制：{err}",
                QSystemTrayIcon.MessageIcon.Warning,
                4000,
            )

    def _schedule_llama_warmup(self):
        if self._shutting_down or self.floating_ball.state not in ("recording", "paused"):
            return
        threading.Thread(
            target=lambda: ensure_local_llama_server(wait=False),
            daemon=True,
        ).start()

    def start_meeting(
        self,
        mic: bool,
        cam: bool,
        camera_view: str = None,
        system_audio: Optional[bool] = None,
        auto_ocr_slides: Optional[bool] = None,
        slide_source: Optional[str] = None,
        screen_capture: Optional[bool] = None,
    ):
        if self.floating_ball.state != "idle" or self._shutting_down:
            return
        if self._finalize_thread is not None and self._finalize_thread.is_alive():
            self.tray.showMessage(
                "MeetingSense",
                "Previous meeting is still finalizing, please wait a few seconds."
                if is_english()
                else "上一场会议仍在后台收尾整理中，请稍候几秒再开始新录制。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            return
        if system_audio is None:
            system_audio = bool(self.settings.get("enable_system_audio", True))
        if auto_ocr_slides is None:
            auto_ocr_slides = bool(self.settings.get("enable_ocr_slides", self.settings.get("auto_ocr_slides", True)))
        if screen_capture is None:
            if slide_source is not None:
                screen_capture = (slide_source == "screen")
            else:
                screen_capture = bool(
                    self.settings.get(
                        "enable_screen_capture",
                        str(self.settings.get("slide_source") or "camera") == "screen",
                    )
                )
        else:
            screen_capture = bool(screen_capture)
        slide_source = "screen" if screen_capture else "camera"
        if not mic and not system_audio and not cam and not screen_capture:
            try:
                release_prewarmed_camera()
            except Exception:
                pass
            return

        now = datetime.now()
        self.session_id = now.strftime("meeting_%Y%m%d_%H%M%S")
        self.session_dir = RECORDINGS_DIR / self.session_id
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.started_at = now.strftime("%Y-%m-%d %H:%M:%S")
        self.start_timestamp = time.time()
        self._session_mono_start = time.monotonic()
        self._session_paused_total = 0.0
        self._session_pause_started = None
        self._session_bookmarks = []
        self._current_speaker = "发言人 1"
        self._current_avatar = None
        self._last_committed_utt_id = 0

        try:
            stale_live = DATA_DIR / "live_context.json"
            if stale_live.exists():
                stale_live.unlink()
        except Exception:
            pass

        raw_wav = self.session_dir / "raw_audio.wav"
        raw_mp4 = self.session_dir / "raw_camera.mp4"
        avatars_dir = self.session_dir / "avatars"
        slides_dir = self.session_dir / "slides"

        chosen_view = str(camera_view or self.settings.get("camera_view") or "both")
        dev_idx = 0
        if chosen_view.startswith("dev_"):
            try:
                dev_idx = int(chosen_view.split("_")[1])
            except Exception:
                dev_idx = 0
            chosen_view = "both"

        vr = None
        if cam:
            mirror_pref = self.settings.get("camera_mirror", True)
            self.camera_pip.reset_state()
            self.camera_pip.set_camera_view_mode(chosen_view)
            self.camera_pip.set_mirrored_state(mirror_pref)
            self.camera_pip.show()
            self.camera_pip.raise_()
            # Start camera first so pre-warmed frame renders immediately (<20ms)
            vr = VideoRecorderCV(
                raw_mp4,
                device_index=dev_idx,
                fps=24,
                camera_view=chosen_view,
                unmirror=mirror_pref,
            )
            vr.on_preview_frame = lambda rgb: self.bus.preview_frame_ready.emit(rgb)
            vr.start()
            self.video_recorder = vr
        else:
            self.camera_pip.hide()
            self.video_recorder = None
            release_prewarmed_camera()

        self.live_subtitles.reset_for_new_session()
        self.live_subtitles.display_subtitle(tr("speaker_default"), tr("sub_listening"))
        self.floating_ball.set_audio_monitoring(bool(mic or system_audio))
        self.floating_ball.set_state("recording")

        # 1. Pre-initialize Vision Analyzer BEFORE starting audio so YuNet/SFace model init
        # never shifts face_timeline t=0 behind raw_audio.wav!
        # Also supports desktop screen-share PPT capture when screen_capture is enabled.
        need_vision = bool((cam and vr is not None) or screen_capture)
        self.speaker_matcher.reset_session()
        try:
            if need_vision:
                self.vision_analyzer = AsyncVisionAnalyzer(
                    slides_dir=slides_dir,
                    avatars_dir=avatars_dir,
                    poll_interval=1.8,
                )
                self.vision_analyzer.auto_dewarp = bool(self.settings.get("auto_dewarp", True))
                self.vision_analyzer.enable_ocr_slides = bool(auto_ocr_slides or screen_capture)
                self.vision_analyzer.on_status_updated = (
                    lambda f, t, av: self.bus.vision_status_updated.emit(f, t, av or "")
                )
                self.vision_analyzer.on_text_roi_updated = lambda roi: self.bus.text_roi_updated.emit(roi)
                self.vision_analyzer.on_slide_captured = lambda sl: self.bus.slide_captured.emit(sl)

            # 2. Start Audio (Mic and/or WASAPI System Audio) + Streaming ASR with 3D-Speaker Diarization
            if mic or system_audio:
                aud_dev = None
                if mic:
                    aud_dev, _ = resolve_default_devices(self.settings.get("audio_device"), None)
                self.audio_streamer = RealtimeAudioStreamer(
                    raw_wav,
                    aud_dev,
                    enable_mic=bool(mic),
                    enable_system_audio=bool(system_audio),
                )

                self.asr_engine = StreamingASREngine(
                    model_size=self.settings.get("whisper_model", "sensevoice"),
                    language=self.settings.get("language", "zh"),
                    speaker_matcher=self.speaker_matcher,
                    wav_path=raw_wav,
                    avatar_provider=lambda t0=None, t1=None: (
                        self.vision_analyzer.get_dominant_face_for_window(t0, t1)
                        if (
                            getattr(self, "vision_analyzer", None) is not None
                            and hasattr(self.vision_analyzer, "get_dominant_face_for_window")
                        )
                        else (
                            self.vision_analyzer.get_unambiguous_face_avatar()
                            if (
                                getattr(self, "vision_analyzer", None) is not None
                                and hasattr(self.vision_analyzer, "get_unambiguous_face_avatar")
                            )
                            else None
                        )
                    ),
                )
                self.asr_engine.on_subtitle = lambda seg: self.bus.subtitle_received.emit(seg)
                self.asr_engine.on_partial_subtitle = lambda seg: self.bus.partial_subtitle_received.emit(seg)
                self.asr_engine.on_speech_detected = lambda active: self.bus.speech_active_changed.emit(active)
                self.asr_engine.start()

                self.audio_streamer.on_volume_level = lambda vol: self.bus.volume_updated.emit(vol)
                self.audio_streamer.on_pcm_chunk = self.asr_engine.feed_pcm
                self.audio_streamer.on_pcm_chunk_with_meta = self.asr_engine.feed_pcm
                self._session_mono_start = time.monotonic()
                self._session_paused_total = 0.0
                self._session_pause_started = None
                self.audio_streamer.start()
            else:
                self._session_mono_start = time.monotonic()
                self._session_paused_total = 0.0
                self._session_pause_started = None

            # 3. Start Asynchronous Low-Impact Vision Worker locked to pause-aware shared session clock
            if self.vision_analyzer is not None:
                eff_slide_src = "screen" if screen_capture else ("camera" if auto_ocr_slides else "none")
                eff_slide_provider = capture_desktop_screen if eff_slide_src == "screen" else None
                eff_cam_provider = vr.get_latest_frame if (cam and vr is not None) else None
                try:
                    self.vision_analyzer.start(
                        frame_provider=eff_cam_provider,
                        slide_frame_provider=eff_slide_provider,
                        slide_source=eff_slide_src,
                        clock_provider=self._get_session_elapsed_sec,
                    )
                except TypeError:
                    self.vision_analyzer.start(
                        frame_provider=eff_cam_provider,
                        slide_frame_provider=eff_slide_provider,
                        slide_source=eff_slide_src,
                    )
        except Exception as e:
            self._rollback_failed_start(e)
            return

        # Delay local Qwen3 Vulkan LLM server warm-up by 2.5s so it warms up quickly without competing with camera/mic startup
        QTimer.singleShot(2500, self._schedule_llama_warmup)

        try:
            _atomic_write_text(
                DATA_DIR / "active_session.json",
                json.dumps({"session_id": self.session_id, "status": "recording"}, ensure_ascii=False),
            )
        except Exception:
            pass

    # --- Thread-Safe GUI Slot Handlers ---

    def _gui_on_preview_frame(self, rgb_array: np.ndarray):
        self.camera_pip.update_rgb_frame(rgb_array)

    def _gui_on_volume(self, vol: float):
        self.floating_ball.set_volume_level(vol)
        self.live_subtitles.set_volume_level(vol)

    def _gui_on_speech_active(self, is_speaking: bool):
        self.live_subtitles.set_speaking_active(is_speaking)

    def _get_session_elapsed_sec(self) -> float:
        """
        Pause-aware shared session clock (seconds):
        Uses audio_streamer's exact written WAV sample clock whenever active so face_timeline
        aligns sample-accurately with raw_audio.wav across startup and pauses; falls back to
        a pause-aware monotonic stopwatch for camera-only sessions or pre-first-tick startup.
        """
        streamer = getattr(self, "audio_streamer", None)
        if streamer is not None and hasattr(streamer, "get_elapsed_sec"):
            try:
                aud_t = float(streamer.get_elapsed_sec())
                if aud_t > 0.0:
                    return aud_t
            except Exception:
                pass
        if self._session_mono_start <= 0.0:
            return 0.0
        now_ref = self._session_pause_started if self._session_pause_started is not None else time.monotonic()
        return max(0.0, now_ref - self._session_mono_start - self._session_paused_total)

    def _resolve_speaker_avatar(self, speaker: str, va_override=None, bind_if_missing: bool = False) -> Optional[str]:
        """
        Read-only, non-blocking speaker avatar lookup (never runs ONNX inference on the GUI thread
        and never pre-binds arbitrary camera faces before voiceprint clustering confirms identity):
        1. Checks if speaker_matcher already has an avatar bound to this speaker.
        2. Checks enrolled voiceprint database (speakers.json).
        """
        if not speaker:
            return None
        av = self.speaker_matcher.get_avatar(speaker)
        if av and Path(str(av)).exists():
            return str(av)

        try:
            from meeting_copilot.core.speaker_matcher import load_speakers_db
            db = load_speakers_db(self.speaker_matcher.speakers_db_path)
            if speaker in db and db[speaker].get("avatar_path"):
                cand = db[speaker]["avatar_path"]
                if cand and Path(str(cand)).exists():
                    return str(cand)
        except Exception:
            pass

        return None

    def _gui_on_partial_subtitle(self, seg: dict):
        utt_id = int(seg.get("_utt_id") or 0)
        if utt_id and utt_id <= self._last_committed_utt_id:
            return
        text = seg.get("text", "")
        speaker = seg.get("speaker") or self._current_speaker or "发言人 1"
        avatar = seg.get("avatar_path") or self._resolve_speaker_avatar(speaker, bind_if_missing=False)

        translation = seg.get("translation")
        is_english = bool(seg.get("is_english", False))

        if self.floating_ball.state == "recording":
            self.live_subtitles.display_partial_subtitle(
                text, speaker, avatar, translation=translation, is_english=is_english
            )

    def _gui_on_vision_status(self, has_face: bool, has_text: bool, avatar_path: str):
        if self.floating_ball.state != "recording":
            return
        self.camera_pip.update_perception_status(has_face, has_text)
        if not has_text:
            self.camera_pip.set_text_roi(None)
        if avatar_path and Path(avatar_path).exists():
            self._current_avatar = avatar_path
            cur_spk = self._current_speaker or "发言人 1"
            existing = self.speaker_matcher.get_avatar(cur_spk)
            # Only refresh the displayed avatar if cur_spk is ALREADY bound to this exact avatar file
            # (e.g., sharper face upgrade on disk). NEVER pre-bind a face before speech is clustered!
            if existing and os.path.normcase(os.path.abspath(existing)) == os.path.normcase(os.path.abspath(avatar_path)):
                self.live_subtitles.update_avatar(avatar_path)

    def _gui_on_text_roi_updated(self, roi):
        if self.floating_ball.state != "recording":
            self.camera_pip.set_text_roi(None)
            return
        self.camera_pip.set_text_roi(roi)

    def _gui_on_slide_captured(self, slide: dict):
        if self.floating_ball.state != "recording":
            return
        if self.camera_pip.isVisible():
            self.camera_pip.trigger_shutter_flash()
        self.live_subtitles.display_slide_captured(
            slide["slide_index"],
            slide["ocr_text"],
            slide["image_path"],
            is_manual=False,
        )
        if self.asr_engine is not None and slide.get("ocr_text"):
            try:
                self.asr_engine.update_ocr_keywords(slide["ocr_text"])
            except Exception:
                pass

    def _gui_on_slide_ocr_updated(self, slide: dict):
        if self.floating_ball.state != "recording":
            return
        self.live_subtitles.update_slide_ocr(
            slide["slide_index"],
            slide["ocr_text"],
        )
        if self.asr_engine is not None and slide.get("ocr_text"):
            try:
                self.asr_engine.update_ocr_keywords(slide["ocr_text"])
            except Exception:
                pass

    def _write_live_context(self, text: str, translation: Optional[str]):
        if not self.session_id:
            return
        live_file = DATA_DIR / "live_context.json"
        try:
            slides_n = 0
            va = self.vision_analyzer
            if va is not None:
                if hasattr(va, "get_slides_count"):
                    slides_n = va.get_slides_count()
                else:
                    slides_n = len(getattr(va, "captured_slides", []))
            recent_list = []
            if self.asr_engine is not None and getattr(self.asr_engine, "all_segments", None):
                for s_item in list(self.asr_engine.all_segments)[-60:]:
                    recent_list.append({
                        "start": s_item.get("start", 0.0),
                        "end": s_item.get("end", 0.0),
                        "speaker": s_item.get("speaker", "发言人 1"),
                        "text": s_item.get("text", ""),
                        "translation": s_item.get("translation", ""),
                    })
            elapsed = max(0, int(self._get_session_elapsed_sec())) if self.start_timestamp > 0 else 0
            _atomic_write_text(
                live_file,
                json.dumps(
                    {
                        "session_id": self.session_id,
                        "elapsed_sec": elapsed,
                        "latest_speaker": self._current_speaker,
                        "latest_text": text,
                        "latest_translation": translation or "",
                        "slides_captured": slides_n,
                        "recent_transcripts": recent_list,
                    },
                    ensure_ascii=False,
                ),
            )
        except Exception:
            pass

    def _gui_on_subtitle(self, seg: dict):
        text = seg.get("text", "")
        translation = seg.get("translation")
        utt_id = int(seg.get("_utt_id") or 0)

        # In-place text/translation refinement: always keep live_context.json fresh,
        # and update on-screen pill if this utterance is still the latest non-streaming one.
        if seg.get("_is_refinement"):
            if self.session_id:
                latest_seg = (
                    self.asr_engine.all_segments[-1]
                    if (self.asr_engine is not None and getattr(self.asr_engine, "all_segments", None))
                    else seg
                )
                self._write_live_context(
                    str(latest_seg.get("text", text)),
                    latest_seg.get("translation"),
                )
            if utt_id and utt_id < self._last_committed_utt_id:
                return
            if self.live_subtitles.is_streaming:
                return
            if text:
                self.live_subtitles.update_subtitle_text(text)
            if translation and translation not in ("正在实时翻译...", "正在实时同声传译...", "Translating to English...", "Translating live..."):
                self.live_subtitles.update_translation(translation)
            elif not translation:
                self.live_subtitles.clear_pending_translation()
            return

        if utt_id:
            if utt_id < self._last_committed_utt_id:
                return
            self._last_committed_utt_id = utt_id

        speaker = seg.get("speaker") or self._current_speaker or "发言人 1"
        avatar = seg.get("avatar_path") or self._resolve_speaker_avatar(speaker, bind_if_missing=False)

        self._current_speaker = speaker
        seg["speaker"] = speaker
        seg["avatar_path"] = avatar

        if self.floating_ball.state == "recording":
            self.live_subtitles.display_subtitle(
                speaker, text, avatar, translation=translation
            )

        self._write_live_context(text, translation)

    def on_pause_toggled(self):
        if self.floating_ball.state == "recording":
            self._session_pause_started = time.monotonic()
            if self.audio_streamer:
                self.audio_streamer.set_paused(True)
            if self.asr_engine:
                self.asr_engine.set_paused(True)
            if self.video_recorder:
                self.video_recorder.set_paused(True)
            if self.vision_analyzer:
                self.vision_analyzer.set_paused(True)
            self.floating_ball.set_state("paused")
            self.live_subtitles.display_subtitle(
                self._current_speaker,
                "Recording paused (audio, video & ASR suspended)" if is_english() else "会议录制已暂停（音视频与转写已挂起）",
                self._current_avatar,
            )
        elif self.floating_ball.state == "paused":
            if self._session_pause_started is not None:
                self._session_paused_total += max(0.0, time.monotonic() - self._session_pause_started)
                self._session_pause_started = None
            if self.audio_streamer:
                self.audio_streamer.set_paused(False)
            if self.asr_engine:
                self.asr_engine.set_paused(False)
            if self.video_recorder:
                self.video_recorder.set_paused(False)
            if self.vision_analyzer:
                self.vision_analyzer.set_paused(False)
            self.floating_ball.set_state("recording")
            self.live_subtitles.display_subtitle(
                self._current_speaker,
                "Recording resumed, listening..." if is_english() else "会议录制已继续，正在聆听...",
                self._current_avatar,
            )

    def on_stop_requested(self):
        if self.floating_ball.state not in ["recording", "paused"]:
            return

        # Flush any active pause interval so paused time is excluded from meeting duration
        if self._session_pause_started is not None:
            self._session_paused_total += max(0.0, time.monotonic() - self._session_pause_started)
            self._session_pause_started = None

        # Immediately dismiss live recording overlays (camera PiP + bottom subtitle bar)
        # Keep status feedback exclusively in the floating capsule ("正在整理纪要...") to avoid duplicate prompts
        self.camera_pip.set_text_roi(None)
        self.camera_pip.hide()
        self.live_subtitles.dismiss_and_hide()
        self.floating_ball.set_state("finalizing")

        snap = {
            "session_id": self.session_id,
            "session_dir": self.session_dir,
            "started_at": self.started_at,
            "start_timestamp": self.start_timestamp,
            "paused_total_sec": float(self._session_paused_total),
            "bookmarks": list(self._session_bookmarks),
            "current_avatar": self._current_avatar,
            "audio_streamer": self.audio_streamer,
            "asr_engine": self.asr_engine,
            "vision_analyzer": self.vision_analyzer,
            "video_recorder": self.video_recorder,
        }
        self.audio_streamer = None
        self.asr_engine = None
        self.vision_analyzer = None
        self.video_recorder = None

        # Finalize in background thread so UI never freezes
        self._finalize_thread = threading.Thread(target=self._finalize_worker, args=(snap,), daemon=True)
        self._finalize_thread.start()

    def _finalize_worker(self, snap: dict):
        session_id = snap["session_id"]
        session_dir = snap["session_dir"]
        started_at = snap["started_at"]
        start_ts = snap["start_timestamp"]
        current_avatar = snap["current_avatar"]
        audio_streamer = snap["audio_streamer"]
        asr_engine = snap["asr_engine"]
        vision_analyzer = snap["vision_analyzer"]
        video_recorder = snap["video_recorder"]

        try:
            # Pre-warm local llama-server in parallel with ASR refinement / FFmpeg muxing
            # so VRAM loading overlaps with post-processing instead of blocking at the end.
            try:
                from meeting_copilot.agent_bridge.antigravity_bridge import ensure_local_llama_server
                threading.Thread(
                    target=ensure_local_llama_server,
                    kwargs={"wait": False},
                    daemon=True,
                ).start()
            except Exception:
                pass

            now = datetime.now()
            ended_at = str(snap.get("ended_at_override") or now.strftime("%Y-%m-%d %H:%M:%S"))
            if snap.get("duration_sec_override") is not None:
                duration_sec = max(1, int(round(float(snap["duration_sec_override"]))))
            else:
                paused_total = max(0.0, float(snap.get("paused_total_sec") or 0.0))
                duration_sec = max(1, int(round(max(1.0, (time.time() - start_ts) - paused_total))))
            mins = duration_sec // 60
            secs = duration_sec % 60
            session_lang_pre = str(self.settings.get("language") or "zh").strip().lower()
            if session_lang_pre.startswith("en"):
                duration_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"
            else:
                duration_str = f"{mins}分{secs}秒" if mins > 0 else f"{secs}秒"

            # 1. Stop Audio FIRST so WAV writer flushes/closes cleanly and no more PCM chunks arrive
            if audio_streamer is not None:
                try:
                    audio_streamer.stop()
                except Exception as e:
                    print(f"[Meeting Copilot] Audio stop error: {e}")

            raw_wav = (session_dir / "raw_audio.wav") if session_dir is not None else None
            will_offline_refine = bool(raw_wav is not None and raw_wav.exists() and raw_wav.stat().st_size > 16000 * 2 * 0.4)

            # 2. Stop ASR SECOND after audio writer has stopped
            # Skip redundant live consolidation when full offline refinement is about to run
            transcripts = []
            if asr_engine is not None:
                try:
                    try:
                        transcripts = asr_engine.stop(skip_consolidate=will_offline_refine)
                    except TypeError:
                        transcripts = asr_engine.stop()
                except Exception as e:
                    print(f"[Meeting Copilot] ASR stop error: {e}")

            slides = []
            face_timeline = []
            if vision_analyzer is not None:
                try:
                    if hasattr(vision_analyzer, "get_face_timeline_snapshot"):
                        face_timeline = vision_analyzer.get_face_timeline_snapshot()
                    slides = vision_analyzer.stop()
                except Exception as e:
                    print(f"[Meeting Copilot] Vision stop error: {e}")

            if video_recorder is not None:
                try:
                    video_recorder.stop()
                except Exception as e:
                    print(f"[Meeting Copilot] Video stop error: {e}")

            if session_dir is None:
                return

            # Full-Session High-Fidelity Refinement Pass:
            # Scans raw_audio.wav with natural sentence boundaries + timestamp-aligned face timeline + mic/sys source tracks
            session_lang = str(self.settings.get("language") or "zh").strip().lower()
            raw_mic_wav = session_dir / "raw_audio_mic.wav"
            raw_sys_wav = session_dir / "raw_audio_sys.wav"
            offline_refined_ok = False
            if will_offline_refine:
                try:
                    from meeting_copilot.core.asr_engine import refine_full_session_transcripts
                    refined = refine_full_session_transcripts(
                        raw_wav,
                        self.speaker_matcher,
                        slides=slides,
                        language=session_lang,
                        face_timeline=face_timeline,
                        mic_wav=raw_mic_wav if raw_mic_wav.exists() else None,
                        sys_wav=raw_sys_wav if raw_sys_wav.exists() else None,
                    )
                    if refined and len(refined) > 0:
                        transcripts = refined
                        offline_refined_ok = True
                except Exception as e:
                    print(f"[Meeting Copilot] Full session transcript refinement error: {e}")

            # If offline refinement fell back to live transcripts and we skipped live consolidation,
            # run consolidation now WITH face_timeline.
            if not offline_refined_ok and will_offline_refine and transcripts:
                try:
                    transcripts = self.speaker_matcher.consolidate_transcripts(
                        transcripts, wav_path=raw_wav, face_timeline=face_timeline
                    )
                except Exception as e:
                    print(f"[Meeting Copilot] Fallback consolidation error: {e}")

            # Trust consolidate_transcripts's optimal 1-to-1 speaker-face bindings:
            # ONLY fill enrolled DB avatars (bind_if_missing=False) and strip any stale local camera face
            # from remote system-audio anonymous speakers. Never force-stamp current_avatar or leftover tracked_faces!
            spk_src_durs: dict = {}
            for seg in transcripts:
                spk_k = str(seg.get("speaker", "发言人 1"))
                src_k = str(seg.get("audio_source") or "").strip().lower()
                dur_k = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
                if src_k:
                    spk_src_durs.setdefault(spk_k, {})[src_k] = spk_src_durs.get(spk_k, {}).get(src_k, 0.0) + dur_k
            sys_dominant_spks = {
                spk_k for spk_k, dmap in spk_src_durs.items()
                if dmap.get("system", 0.0) > dmap.get("mic", 0.0) and dmap.get("system", 0.0) >= max(0.5, sum(dmap.values()) * 0.5)
            }
            for seg in transcripts:
                spk = str(seg.get("speaker", "发言人 1"))
                is_anon = spk.startswith("发言人")
                is_remote_sys = (spk in sys_dominant_spks) or (str(seg.get("audio_source") or "").strip().lower() == "system")
                if is_remote_sys and is_anon:
                    av = None
                else:
                    av = seg.get("avatar_path") or self._resolve_speaker_avatar(spk, bind_if_missing=False)
                if av and Path(str(av)).exists():
                    seg["avatar_path"] = str(av)
                else:
                    seg["avatar_path"] = None

            # Robust Translation Backfill Pass:
            # ZH mode: ensure 100% of English segments have Chinese translations.
            # EN mode: ensure 100% of Chinese segments have English translations.
            try:
                from meeting_copilot.core.asr_engine import (
                    needs_auto_translation,
                    translate_for_target,
                )
                prev_src_ctx = ""
                for seg in transcripts:
                    txt = str(seg.get("text", "")).strip()
                    if txt and needs_auto_translation(txt, session_lang):
                        if not seg.get("translation"):
                            tr_out = translate_for_target(txt, target_lang=session_lang, prev_context=prev_src_ctx)
                            if tr_out:
                                seg["translation"] = tr_out
                        prev_src_ctx = ((prev_src_ctx + " " + txt).strip())[-240:]
            except Exception as e:
                print(f"[Meeting Copilot] Backfill translation error: {e}")

            raw_mp4 = session_dir / "raw_camera.mp4"
            final_mp4 = session_dir / "meeting_final.mp4"
            pdf_path = session_dir / "slides_and_whiteboards.pdf"
            minutes_path = session_dir / "meeting_minutes.md"

            default_tpl = str(load_settings().get("default_minutes_template") or "general")
            from meeting_copilot.agent_bridge.antigravity_bridge import has_meaningful_meeting_content, clean_transcripts as _clean_tr
            has_content_for_ai = has_meaningful_meeting_content(_clean_tr(transcripts), slides)
            init_stage = "streaming_fast" if has_content_for_ai else "empty"

            # Save a provisional history entry & markdown immediately after refinement so the user
            # sees the History window IMMEDIATELY while fast brief streams and full minutes build in background.
            provisional_title = derive_meeting_title({
                "session_dir": str(session_dir.resolve()),
                "slides": slides,
                "date": started_at,
            })
            try:
                prov_md = build_meeting_markdown(
                    session_id=session_id,
                    title=provisional_title,
                    started_at=started_at,
                    ended_at=ended_at,
                    duration_str=duration_str,
                    transcripts=transcripts,
                    slides=slides,
                    slides_pdf_path=None,
                )
                _atomic_write_text(minutes_path, prov_md)
                add_history_entry(
                    {
                        "session_id": session_id,
                        "title": provisional_title,
                        "date": started_at,
                        "duration": duration_str,
                        "slides_count": len(slides),
                        "session_dir": str(session_dir.resolve()),
                        "minutes_md_path": str(minutes_path.resolve()),
                        "slides_pdf_path": None,
                        "final_video_path": None,
                        "raw_audio_path": str(raw_wav.resolve()) if raw_wav.exists() else None,
                        "transcripts": transcripts,
                        "slides": slides,
                        "bookmarks": list(snap.get("bookmarks") or []),
                        "template_id": default_tpl,
                        "minutes_stage": init_stage,
                    }
                )
                history_inserted = True
            except Exception as e:
                print(f"[Meeting Copilot] Provisional history save error: {e}")
                history_inserted = False

            # Open HistoryDialog IMMEDIATELY (unless quitting) so the user watches Stage 1 stream live!
            emitted_open = False
            if not self._quit_after_finalize:
                try:
                    self.bus.finalize_completed.emit(session_id)
                    emitted_open = True
                except Exception:
                    pass

            # Overlap CPU/disk media packaging (FFmpeg mux + PDF) with GPU two-stage LLM minutes generation
            media_state = {"pdf_generated": False}

            def _package_media():
                if raw_wav.exists() and raw_mp4.exists():
                    try:
                        ok_mp4 = merge_audio_video(raw_mp4, raw_wav, final_mp4)
                        if ok_mp4 and final_mp4.exists():
                            from meeting_copilot.config import update_history_item
                            update_history_item(
                                session_id,
                                lambda old: {**old, "final_video_path": str(final_mp4.resolve())},
                            )
                    except Exception as e:
                        print(f"[Meeting Copilot] Video merge error: {e}")
                if slides:
                    try:
                        pdf_title = (
                            f"Meeting Slides & Whiteboards ({started_at})"
                            if session_lang.startswith("en")
                            else f"会议板书与演示集锦 ({started_at})"
                        )
                        media_state["pdf_generated"] = bool(
                            generate_slides_pdf(
                                slides=slides,
                                output_pdf_path=pdf_path,
                                meeting_title=pdf_title,
                                meeting_date=started_at,
                            )
                        )
                    except Exception as e:
                        print(f"[Meeting Copilot] Slides PDF error: {e}")

            media_thread = threading.Thread(target=_package_media, daemon=True)
            media_thread.start()

            # Two-stage post-meeting summary:
            # Stage 1 streams 200-300 char ultra-fast brief into HistoryDialog;
            # Stage 2 silently upgrades to full template minutes in background (reusing KV prefix cache).
            if has_content_for_ai and not self._shutting_down:
                try:
                    generate_two_stage_minutes(
                        session_dir=session_dir,
                        session_id=session_id,
                        started_at=started_at,
                        duration_str=duration_str,
                        transcripts=transcripts,
                        slides=slides,
                        slides_pdf_path=str(pdf_path.resolve()) if slides else None,
                        language=session_lang,
                        template_id=default_tpl,
                        on_stream_chunk=lambda stage, acc: self.bus.minutes_stream_chunk.emit(session_id, stage, acc),
                        on_stage_changed=lambda stage, tpl: self.bus.minutes_stage_changed.emit(session_id, stage, tpl),
                    )
                except Exception as e:
                    print(f"[Meeting Copilot] Two-stage minutes generation error: {e}")

            media_thread.join(timeout=60.0)
            pdf_generated = media_state["pdf_generated"] or pdf_path.exists()

            smart_title = derive_meeting_title({
                "session_dir": str(session_dir.resolve()),
                "slides": slides,
                "date": started_at,
            })

            minutes_md = build_meeting_markdown(
                session_id=session_id,
                title=smart_title,
                started_at=started_at,
                ended_at=ended_at,
                duration_str=duration_str,
                transcripts=transcripts,
                slides=slides,
                slides_pdf_path=str(pdf_path.resolve()) if pdf_generated else None,
            )
            _atomic_write_text(minutes_path, minutes_md)

            final_entry = {
                "session_id": session_id,
                "title": smart_title,
                "date": started_at,
                "duration": duration_str,
                "slides_count": len(slides),
                "session_dir": str(session_dir.resolve()),
                "minutes_md_path": str(minutes_path.resolve()),
                "slides_pdf_path": str(pdf_path.resolve()) if pdf_generated else None,
                "final_video_path": str(final_mp4.resolve()) if final_mp4.exists() else None,
                "raw_audio_path": str(raw_wav.resolve()) if raw_wav.exists() else None,
                "transcripts": transcripts,
                "slides": slides,
                "bookmarks": list(snap.get("bookmarks") or []),
            }
            if history_inserted:
                from meeting_copilot.config import update_history_item

                def _merge_final_preserve_edits(old: dict) -> dict:
                    merged = {**old, **final_entry}
                    # Preserve any manual speaker rename / transcript / title edit made while AI minutes generated
                    if old.get("transcripts"):
                        merged["transcripts"] = old["transcripts"]
                    if str(old.get("custom_title") or "").strip():
                        merged["custom_title"] = old["custom_title"]
                        merged["title"] = old["custom_title"]
                    return merged

                if not update_history_item(session_id, _merge_final_preserve_edits):
                    final_entry.setdefault("template_id", default_tpl)
                    add_history_entry(final_entry)
            else:
                final_entry.setdefault("template_id", default_tpl)
                add_history_entry(final_entry)
        except Exception as e:
            import traceback
            print(f"[Meeting Copilot] Finalize worker failed: {e}\n{traceback.format_exc()}")
        finally:
            # Only delete active_session.json / live_context.json if they still belong to THIS session
            for stale_file in (DATA_DIR / "active_session.json", DATA_DIR / "live_context.json"):
                try:
                    if stale_file.exists():
                        owner_ok = True
                        try:
                            st_data = json.loads(stale_file.read_text(encoding="utf-8"))
                            st_sid = str(st_data.get("session_id") or "")
                            if st_sid and st_sid != session_id:
                                owner_ok = False
                        except Exception:
                            pass
                        if owner_ok:
                            stale_file.unlink()
                except Exception:
                    pass
            if not locals().get("emitted_open", False):
                try:
                    self.bus.finalize_completed.emit(session_id)
                except Exception:
                    pass

    def _gui_on_minutes_stream_chunk(self, session_id: str, stage: str, accumulated_md: str):
        self._live_minutes_stream_state[session_id] = {
            "stage": f"streaming_{stage}" if not stage.startswith("streaming_") else stage,
            "md": accumulated_md,
        }
        if self.history_dialog is not None and not self.history_dialog.isHidden():
            if hasattr(self.history_dialog, "on_minutes_stream_chunk"):
                self.history_dialog.on_minutes_stream_chunk(session_id, stage, accumulated_md)

    def _gui_on_minutes_stage_changed(self, session_id: str, stage: str, template_id: str):
        if stage in ("full_ready", "empty", "error"):
            self._live_minutes_stream_state.pop(session_id, None)
        else:
            st = self._live_minutes_stream_state.setdefault(session_id, {})
            st["stage"] = stage
            st["template_id"] = template_id
        if self.history_dialog is not None and not self.history_dialog.isHidden():
            if hasattr(self.history_dialog, "on_minutes_stage_changed"):
                self.history_dialog.on_minutes_stage_changed(session_id, stage, template_id)

    def _gui_on_finalize_completed(self, session_id: str = ""):
        self.floating_ball.set_state("idle")
        self.live_subtitles.hide()
        if self._shutting_down:
            return
        if self._quit_after_finalize:
            self._quit_after_finalize = False
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return
        self.on_history_requested(focus_session_id=session_id or self.session_id)

    def _on_manual_unload_llm(self):
        def _bg_unload():
            from meeting_copilot.agent_bridge.antigravity_bridge import unload_local_llama_server
            unloaded = unload_local_llama_server()
            if getattr(self, "tray", None):
                en = is_english()
                title = "MeetingSense"
                if unloaded:
                    msg = "Local LLM unloaded to free RAM/VRAM." if en else "已释放本地大模型内存，下次使用时将自动拉起。"
                else:
                    msg = "No idle local LLM running (or currently generating)." if en else "当前无空闲本地大模型（或正在生成纪要中）。"
                try:
                    QTimer.singleShot(
                        0,
                        lambda m=msg: self.tray.showMessage(title, m, QSystemTrayIcon.MessageIcon.Information, 3000),
                    )
                except Exception:
                    pass

        threading.Thread(target=_bg_unload, daemon=True, name="ManualUnloadLLM").start()

    def request_quit(self):
        """Interactive quit guard: prevents accidental data loss during recording or finalizing."""
        en = is_english()
        st = self.floating_ball.state
        if st in ("recording", "paused"):
            box = QMessageBox(self.floating_ball)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Recording in Progress" if en else "正在录制会议")
            box.setText(
                "A meeting is currently being recorded. Save and finalize before quitting?"
                if en else
                "当前正在录制会议，直接退出将中断录制。建议先停止并保存会议后再退出。"
            )
            btn_save = box.addButton("Stop, Save & Quit" if en else "停止并保存后退出", QMessageBox.ButtonRole.AcceptRole)
            btn_force = box.addButton("Quit Without Saving" if en else "直接强制退出", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("Cancel" if en else "取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_save)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_save:
                self._quit_after_finalize = True
                self.on_stop_requested()
                return
            elif clicked == btn_force:
                self._force_quit_requested = True
                app = QApplication.instance()
                if app is not None:
                    app.quit()
                return
            return

        if st == "finalizing" or (self._finalize_thread is not None and self._finalize_thread.is_alive()):
            box = QMessageBox(self.floating_ball)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Finalizing Meeting" if en else "正在生成会议纪要")
            box.setText(
                "Meeting minutes and video packaging are still running. Quitting now may leave them incomplete."
                if en else
                "正在整理会议纪要与合成录像，现在退出会中断保存。是否继续等待完成？"
            )
            btn_wait = box.addButton("Keep Waiting" if en else "继续等待完成", QMessageBox.ButtonRole.RejectRole)
            btn_force = box.addButton("Force Quit" if en else "仍要强制退出", QMessageBox.ButtonRole.DestructiveRole)
            box.setDefaultButton(btn_wait)
            box.exec()
            if box.clickedButton() == btn_force:
                self._force_quit_requested = True
                app = QApplication.instance()
                if app is not None:
                    app.quit()
            return

        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _check_crashed_session_recovery(self):
        """Checks if a previous session ended abnormally (power loss/crash) and offers 1-click recovery."""
        if self._shutting_down or self.floating_ball.state != "idle":
            return
        active_file = DATA_DIR / "active_session.json"
        if not active_file.exists():
            return
        try:
            info = json.loads(active_file.read_text(encoding="utf-8"))
            sid = str(info.get("session_id") or "").strip()
        except Exception:
            sid = ""
        if not sid:
            try:
                active_file.unlink(missing_ok=True)
            except Exception:
                pass
            return

        from meeting_copilot.config import load_history, is_path_within_recordings
        existing_ids = {str(h.get("session_id") or "") for h in load_history()}
        sdir = RECORDINGS_DIR / sid
        raw_wav = sdir / "raw_audio.wav"
        if sid in existing_ids or not is_path_within_recordings(sdir) or not raw_wav.exists() or raw_wav.stat().st_size < 10_000:
            try:
                active_file.unlink(missing_ok=True)
            except Exception:
                pass
            return

        en = is_english()
        res = QMessageBox.question(
            self.floating_ball,
            "Recover Interrupted Recording" if en else "发现未正常保存的会议录音",
            (
                f"Detected an interrupted meeting ({sid}) with recorded audio.\nRecover and generate transcript & minutes now?"
                if en else
                f"检测到上次异常退出的会议录音（{sid}），磁盘音频完整。\n是否立即恢复转写并补全到历史记录？"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if res == QMessageBox.StandardButton.Yes:
            self._recover_crashed_session(sid, sdir)
        else:
            try:
                active_file.unlink(missing_ok=True)
            except Exception:
                pass

    def _recover_crashed_session(self, sid: str, sdir: Path):
        """Recovers an interrupted recording directory in the background finalize worker."""
        import wave as _wave
        self.session_id = sid
        self.session_dir = sdir
        raw_wav = sdir / "raw_audio.wav"
        try:
            mtime = raw_wav.stat().st_mtime
        except Exception:
            mtime = time.time()
        wav_dur = 0.0
        try:
            with _wave.open(str(raw_wav), "rb") as wf:
                fr = wf.getframerate() or 16000
                wav_dur = float(wf.getnframes()) / float(fr)
        except Exception:
            try:
                wav_dur = max(1.0, float(max(0, raw_wav.stat().st_size - 44)) / 32000.0)
            except Exception:
                wav_dur = 1.0
        wav_dur = max(1.0, wav_dur)
        start_ts_est = max(0.0, mtime - wav_dur)
        started_str = datetime.fromtimestamp(start_ts_est).strftime("%Y-%m-%d %H:%M:%S")
        ended_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
        self.floating_ball.set_state("finalizing")
        snap = {
            "session_id": sid,
            "session_dir": sdir,
            "started_at": started_str,
            "ended_at_override": ended_str,
            "duration_sec_override": wav_dur,
            "start_timestamp": start_ts_est,
            "paused_total_sec": 0.0,
            "current_avatar": None,
            "audio_streamer": None,
            "asr_engine": None,
            "vision_analyzer": None,
            "video_recorder": None,
        }
        self._finalize_thread = threading.Thread(target=self._finalize_worker, args=(snap,), daemon=True)
        self._finalize_thread.start()

    def shutdown(self):
        """Synchronously releases capture devices, threads, IPC server, and local LLM on app quit."""
        if self._shutting_down:
            return
        self._shutting_down = True

        try:
            if getattr(self, "_hotkey_mgr", None) is not None:
                self._hotkey_mgr.unregister_all(QApplication.instance())
        except Exception:
            pass

        try:
            if getattr(self, "trigger_timer", None):
                self.trigger_timer.stop()
        except Exception:
            pass

        for comp_name in ("audio_streamer", "asr_engine", "vision_analyzer", "video_recorder"):
            comp = getattr(self, comp_name, None)
            if comp is not None:
                try:
                    comp.stop()
                except Exception:
                    pass
                setattr(self, comp_name, None)

        if self._finalize_thread is not None and self._finalize_thread.is_alive():
            join_sec = 3.0 if self._force_quit_requested else 30.0
            self._finalize_thread.join(timeout=join_sec)

        try:
            if self.history_dialog is not None:
                self.history_dialog.close()
        except Exception:
            pass

        if getattr(self, "floating_ball", None) is not None:
            self.floating_ball._allow_close = True
        for win in (getattr(self, "camera_pip", None), getattr(self, "live_subtitles", None), getattr(self, "floating_ball", None)):
            if win is not None:
                try:
                    win.close()
                except Exception:
                    pass

        try:
            if getattr(self, "tray", None):
                self.tray.hide()
        except Exception:
            pass

        try:
            release_prewarmed_camera(blocking=True)
        except Exception:
            pass

        try:
            if self._single_instance_server is not None:
                self._single_instance_server.close()
                self._single_instance_server = None
        except Exception:
            pass

        stop_local_llama_server()

    def on_history_requested(self, focus_session_id: str = None):
        if self.history_dialog is not None and not self.history_dialog.isHidden():
            self.history_dialog._load_list(focus_session_id, reload=True)
            self.history_dialog.showNormal()
            self.history_dialog.raise_()
            self.history_dialog.activateWindow()
            return

        if self.history_dialog is not None:
            try:
                self.history_dialog.close()
                self.history_dialog.deleteLater()
            except Exception:
                pass
            self.history_dialog = None

        self.history_dialog = HistoryDialog(
            focus_session_id=focus_session_id or None,
            on_start_recording=self.on_start_requested,
        )
        self.history_dialog.show()
        self.history_dialog.raise_()
        self.history_dialog.activateWindow()
        if focus_session_id and focus_session_id in self._live_minutes_stream_state:
            st = self._live_minutes_stream_state[focus_session_id]
            if st.get("stage"):
                self.history_dialog.on_minutes_stage_changed(
                    focus_session_id, st["stage"], st.get("template_id", "")
                )
            if st.get("md"):
                self.history_dialog.on_minutes_stream_chunk(
                    focus_session_id, st.get("stage", "fast"), st["md"]
                )

    def on_settings_requested(self):
        dlg = StartRecordingDialog(settings_only=True)
        if dlg.exec():
            self.settings = load_settings()

    def on_about_tools_requested(self):
        from meeting_copilot.ui.oem_dialogs import AboutAndToolsDialog, OnboardingDialog
        dlg = AboutAndToolsDialog(
            parent=self.floating_ball,
            on_rerun_oobe=lambda: OnboardingDialog(self.floating_ball).exec(),
        )
        dlg.exec()
        self.settings = load_settings()

    def _maybe_show_onboarding(self):
        if self._shutting_down or self.floating_ball.state != "idle":
            return
        if os.environ.get("MEETINGSENSE_SKIP_OOBE", "").strip().lower() in ("1", "true", "yes"):
            return
        if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
            return
        if not self.settings.get("onboarding_completed", False):
            try:
                from meeting_copilot.ui.oem_dialogs import OnboardingDialog
                dlg = OnboardingDialog(self.floating_ball)
                dlg.exec()
                self.settings = load_settings()
            except Exception as e:
                print(f"[Meeting Copilot] Onboarding dialog skipped: {e}")


def main():
    import traceback

    def _qt_excepthook(exc_type, exc_value, exc_tb):
        err_txt = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        print(f"[Uncaught Exception]\n{err_txt}", file=sys.stderr, flush=True)
        try:
            (DATA_DIR / "startup_error.log").write_text(err_txt, encoding="utf-8")
        except Exception:
            pass

    sys.excepthook = _qt_excepthook

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "MeetingSense.Copilot.Desktop.1.0"
            )
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("MeetingSense Copilot")
    app.setQuitOnLastWindowClosed(False)

    # Set Window and Taskbar Icon
    res_dir = Path(__file__).resolve().parent / "ui" / "resources"
    ico_path = res_dir / "app_icon.ico"
    png_path = res_dir / "app_icon.png"
    if ico_path.exists():
        app.setWindowIcon(QIcon(str(ico_path)))
    elif png_path.exists():
        app.setWindowIcon(QIcon(str(png_path)))

    from meeting_copilot.ui.design_tokens import apply_global_style
    apply_global_style(app)

    # ---- 单实例：若已在运行，则通知已有实例高亮悬浮球后退出 ----
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    server_name = "MeetingSenseCopilot_SingleInstance"
    probe = QLocalSocket()
    probe.connectToServer(server_name)
    if probe.waitForConnected(300):
        probe.write(b"show")
        probe.flush()
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        sys.exit(0)

    copilot = MeetingCopilotApp()
    app.aboutToQuit.connect(copilot.shutdown)

    QLocalServer.removeServer(server_name)
    server = QLocalServer()
    server.listen(server_name)

    def _on_new_connection():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
        copilot.on_activate_requested()

    server.newConnection.connect(_on_new_connection)
    copilot._single_instance_server = server

    copilot.run()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
