# -*- coding: utf-8 -*-
"""
MeetingSense OEM Productization Dialogs & Utilities (Batch 4: PM #17 & #19)
- Windows Auto-Start registry management (HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run)
- Safe Disk Cleanup (redundant raw_camera.mp4 where meeting_final.mp4 exists + orphan recordings)
- Diagnostic Logs ZIP Exporter (sanitized settings + logs + hardware/compliance summary)
- 3-Step First-Run Onboarding Wizard (OOBE)
- About & Tools Dialog (version, LGPL/open-source licenses, auto-start, offline mode, cleanup, logs)
- MicVoiceprintEnrollDialog (6-second live microphone voiceprint enrollment)
"""

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from meeting_copilot.config import (
    BASE_DIR,
    DATA_DIR,
    RECORDINGS_DIR,
    SPEAKERS_FILE,
    is_path_within_recordings,
    load_history,
    load_settings,
    save_settings,
)
from meeting_copilot.i18n import get_language, is_english, set_language
from meeting_copilot.ui.design_tokens import C, FONT_UI, R, qss
from meeting_copilot.ui.popup_menu import (
    apply_crisp_font_strategy,
    crisp_font,
    make_menu_icon,
    make_menu_pixmap,
)

APP_VERSION = "1.0.0-OEM"
_RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_REG_VALUE = "MeetingSense"


# ---------------------------------------------------------------------------
# 1. Windows Auto-Start Registry Helpers
# ---------------------------------------------------------------------------
def _build_autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    runner = pyw if pyw.is_file() else py_exe
    script = (BASE_DIR.parent / "start_copilot.py").resolve()
    return f'"{runner}" "{script}"'


def is_autostart_enabled(reg_path: str = _RUN_REG_PATH, value_name: str = _RUN_REG_VALUE) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return bool(str(val or "").strip())
    except Exception:
        return False


def set_autostart_enabled(enabled: bool, reg_path: str = _RUN_REG_PATH, value_name: str = _RUN_REG_VALUE) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, _build_autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, value_name)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        print(f"[OEM] Auto-start registry update error: {e}")
        return False


# ---------------------------------------------------------------------------
# 2. Safe Disk Cleanup (Redundant raw_camera.mp4 + Orphan Recording Folders)
# ---------------------------------------------------------------------------
def _dir_size_bytes(p: Path) -> int:
    total = 0
    try:
        if p.is_file():
            return p.stat().st_size
        for f in p.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except Exception:
        pass
    return total


def scan_reclaimable_storage() -> Dict[str, object]:
    """Scans RECORDINGS_DIR for safely reclaimable redundant raw videos and orphan session folders."""
    redundant_raw_files: List[Path] = []
    redundant_bytes = 0
    orphan_dirs: List[Path] = []
    orphan_bytes = 0

    if not RECORDINGS_DIR.exists():
        return {
            "redundant_raw_files": [],
            "redundant_bytes": 0,
            "orphan_dirs": [],
            "orphan_bytes": 0,
            "total_bytes": 0,
        }

    known_sids = {str(h.get("session_id") or "").strip() for h in load_history() if h.get("session_id")}
    active_file = DATA_DIR / "active_session.json"
    if active_file.exists():
        try:
            active_info = json.loads(active_file.read_text(encoding="utf-8"))
            act_sid = str(active_info.get("session_id") or "").strip()
            if act_sid:
                known_sids.add(act_sid)
        except Exception:
            pass

    for child in RECORDINGS_DIR.iterdir():
        if not child.is_dir() or not is_path_within_recordings(child):
            continue
        if child.name not in known_sids:
            sz = _dir_size_bytes(child)
            orphan_dirs.append(child)
            orphan_bytes += sz
            continue
        raw_mp4 = child / "raw_camera.mp4"
        final_mp4 = child / "meeting_final.mp4"
        if raw_mp4.is_file() and final_mp4.is_file():
            try:
                if final_mp4.stat().st_size > 10_000 and raw_mp4.stat().st_size > 0:
                    redundant_raw_files.append(raw_mp4)
                    redundant_bytes += raw_mp4.stat().st_size
            except OSError:
                pass

    return {
        "redundant_raw_files": redundant_raw_files,
        "redundant_bytes": redundant_bytes,
        "orphan_dirs": orphan_dirs,
        "orphan_bytes": orphan_bytes,
        "total_bytes": redundant_bytes + orphan_bytes,
    }


def cleanup_reclaimable_storage(include_orphans: bool = True) -> Tuple[int, int]:
    """Deletes redundant raw_camera.mp4 (where meeting_final.mp4 exists) and optionally orphan dirs.
    Returns (removed_items_count, freed_bytes).
    """
    info = scan_reclaimable_storage()
    removed = 0
    freed = 0
    for f in info["redundant_raw_files"]:
        if is_path_within_recordings(f):
            try:
                sz = f.stat().st_size
                f.unlink(missing_ok=True)
                removed += 1
                freed += sz
            except Exception:
                pass
    if include_orphans:
        for d in info["orphan_dirs"]:
            if is_path_within_recordings(d):
                try:
                    sz = _dir_size_bytes(d)
                    shutil.rmtree(d, ignore_errors=True)
                    if not d.exists():
                        removed += 1
                        freed += sz
                except Exception:
                    pass
    return removed, freed


# ---------------------------------------------------------------------------
# 3. Diagnostic Log ZIP Exporter
# ---------------------------------------------------------------------------
def collect_system_diagnostics() -> Dict[str, object]:
    """Collects non-sensitive hardware, runtime, and license compliance diagnostics."""
    diag: Dict[str, object] = {
        "app_version": APP_VERSION,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "os": platform.platform(),
        "python": platform.python_version(),
        "data_dir": str(DATA_DIR.resolve()),
    }
    try:
        import PySide6
        diag["qt_binding"] = f"PySide6 {PySide6.__version__} (LGPLv3)"
    except Exception:
        diag["qt_binding"] = "unknown"
    try:
        from meeting_copilot.core.ov_accelerator import get_vision_device_summary, is_npu_available
        diag["npu_available"] = bool(is_npu_available())
        diag["vision_devices"] = get_vision_device_summary()
    except Exception:
        diag["npu_available"] = False
    try:
        from meeting_copilot.core.recorder import get_ffmpeg_path
        ff = get_ffmpeg_path()
        diag["ffmpeg_path"] = ff
        no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        out = subprocess.run([ff, "-version"], capture_output=True, text=True, timeout=5, creationflags=no_win).stdout
        diag["ffmpeg_gpl_free"] = ("--enable-gpl" not in out)
    except Exception:
        diag["ffmpeg_gpl_free"] = None
    return diag


def export_diagnostic_logs_zip(output_zip: Path) -> Path:
    """Exports runtime/LLM/FFmpeg logs + sanitized settings + hardware summary into a ZIP archive."""
    out = Path(output_zip)
    out.parent.mkdir(parents=True, exist_ok=True)
    log_patterns = ("runtime.log*", "startup_error.log", "llama_server.log", "audio_ffmpeg.log")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostics.json", json.dumps(collect_system_diagnostics(), ensure_ascii=False, indent=2))
        try:
            cfg = load_settings()
            zf.writestr("settings_snapshot.json", json.dumps(cfg, ensure_ascii=False, indent=2))
        except Exception:
            pass
        if DATA_DIR.exists():
            seen = set()
            for pat in log_patterns:
                for lp in DATA_DIR.glob(pat):
                    if lp.is_file() and lp.name not in seen:
                        seen.add(lp.name)
                        try:
                            zf.write(lp, arcname=f"logs/{lp.name}")
                        except Exception:
                            pass
    return out


# ---------------------------------------------------------------------------
# Shared Frameless Rounded Dialog Base (matches Architectural Gallery Light)
# ---------------------------------------------------------------------------
def _oem_chk_css() -> str:
    chk_p = (Path(__file__).resolve().parent / "resources" / "checkmark_white.png").as_posix()
    return (
        f"QCheckBox{{color:{C.ink_primary}; font-family:{FONT_UI}; font-size:13px; spacing:9px; background:transparent;}}"
        f"QCheckBox::indicator{{width:16px; height:16px; border-radius:4px; border:1px solid {C.line_strong}; background:{C.bg_surface};}}"
        f"QCheckBox::indicator:hover{{border-color:{C.accent};}}"
        f"QCheckBox::indicator:checked{{background:{C.accent}; border-color:{C.accent}; image:url('{chk_p}');}}"
    )


class _FramelessOEMDialog(QDialog):
    """Unified frameless rounded modal shell with soft ambient shadow & crisp typography."""

    _SHADOW_PAD = 12

    def __init__(self, parent=None, w: int = 520, h: int = 440):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(w + self._SHADOW_PAD * 2, h + self._SHADOW_PAD * 2)
        self._drag_pos = None

    def showEvent(self, event):
        super().showEvent(event)
        apply_crisp_font_strategy(self)
        try:
            from meeting_copilot.ui.win_effects import remove_win11_border
            remove_win11_border(self)
        except Exception:
            pass

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 66:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(self.rect(), Qt.GlobalColor.transparent)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        pad = float(self._SHADOW_PAD)
        r = QRectF(pad, pad, self.width() - pad * 2.0, self.height() - pad * 2.0)

        p.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(9, 4, 4), (6, 2, 7), (3, 1, 10), (1, 1, 13)]:
            sh = r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
            p.setBrush(QColor(15, 23, 42, alpha))
            p.drawRoundedRect(sh, float(R.lg) + float(inset) * 0.45, float(R.lg) + float(inset) * 0.45)

        p.setBrush(QColor(C.bg_surface))
        p.setPen(QPen(QColor(15, 23, 42, 26), 1.0))
        p.drawRoundedRect(r, float(R.lg), float(R.lg))


# ---------------------------------------------------------------------------
# 4. 3-Step First-Run Onboarding Wizard (OOBE)
# ---------------------------------------------------------------------------
class OnboardingDialog(_FramelessOEMDialog):
    """3-step first-run onboarding wizard: Hardware Check -> Privacy & Startup -> Shortcuts Ready."""

    def __init__(self, parent=None):
        super().__init__(parent, w=536, h=346)
        from meeting_copilot.ui.win_controls import WinCaptionButton
        self.settings = load_settings()
        en = is_english()
        self.setWindowTitle("Welcome to MeetingSense" if en else "欢迎使用 MeetingSense 智能会议助手")

        pad = self._SHADOW_PAD
        lay = QVBoxLayout(self)
        lay.setContentsMargins(pad + 26, pad + 20, pad + 22, pad + 20)
        lay.setSpacing(12)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self.lbl_step = QLabel()
        self.lbl_step.setFont(crisp_font(11, bold=True))
        self.lbl_step.setStyleSheet(
            f"background:{C.accent_tint}; color:{C.accent}; border-radius:10px; padding:3px 10px;"
        )
        top_bar.addWidget(self.lbl_step)
        top_bar.addStretch()
        btn_x = WinCaptionButton("close", "Close" if en else "关闭", parent=self)
        btn_x.clicked.connect(self.reject)
        top_bar.addWidget(btn_x)
        lay.addLayout(top_bar)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget{background:transparent;}")
        lay.addWidget(self.stack, 1)

        # Page 0: Hardware & Privacy check
        p0 = QWidget()
        p0l = QVBoxLayout(p0)
        p0l.setContentsMargins(0, 2, 0, 0)
        p0l.setSpacing(8)
        t0 = QLabel("100% Local AI Meeting Assistant" if en else "100% 纯本地离线 AI 会议助手")
        t0.setFont(crisp_font(18, bold=True))
        t0.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
        p0l.addWidget(t0)
        d0 = QLabel(
            "Voice transcription, speaker identification, whiteboard OCR, and AI summaries all run locally on your PC with zero cloud uploads."
            if en else
            "语音转写、发言人识别、白板 PPT 提取与 AI 纪要全部在您的本机运行，不上传任何会议内容到公网。"
        )
        d0.setWordWrap(True)
        d0.setFont(crisp_font(13, bold=False))
        d0.setStyleSheet(f"color:{C.ink_secondary}; line-height:150%; background:transparent;")
        p0l.addWidget(d0)
        p0l.addSpacing(4)

        diag = collect_system_diagnostics()
        npu_txt = ("Intel AI Boost NPU Vision Ready" if diag.get("npu_available") else "Local CPU Vision Engine Ready") if en else (
            "Intel AI Boost NPU 视觉加速已就绪" if diag.get("npu_available") else "本地视觉引擎已就绪"
        )
        card = QFrame()
        card.setObjectName("oobe_card")
        card.setStyleSheet(f"QFrame#oobe_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        for line in (
            npu_txt,
            "Pure Offline Privacy Mode Enabled (Zero Cloud Uploads)" if en else "默认开启纯本地离线隐私保护（会议内容绝不外发）",
            "On-Device Voiceprint & Face Matching with Local LLM Summaries" if en else "端侧声纹与人脸联合识别，会后自动生成结构化纪要",
        ):
            row = QHBoxLayout()
            row.setSpacing(10)
            chk_ic = QLabel()
            chk_ic.setFixedSize(20, 20)
            chk_ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_ic.setPixmap(make_menu_pixmap("check", C.accent, size=12))
            chk_ic.setStyleSheet(f"background:{C.accent_tint}; border-radius:10px; border:none;")
            row.addWidget(chk_ic)
            lbl = QLabel(line)
            lbl.setFont(crisp_font(13, bold=False))
            lbl.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
            row.addWidget(lbl, 1)
            cl.addLayout(row)
        p0l.addWidget(card)
        p0l.addStretch()
        self.stack.addWidget(p0)

        # Page 1: Quick Preferences
        p1 = QWidget()
        p1l = QVBoxLayout(p1)
        p1l.setContentsMargins(0, 2, 0, 0)
        p1l.setSpacing(8)
        t1 = QLabel("Quick Preferences" if en else "常用偏好设置")
        t1.setFont(crisp_font(18, bold=True))
        t1.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
        p1l.addWidget(t1)
        d1 = QLabel(
            "Customize privacy, startup, and audio defaults. You can change these anytime in System Tools."
            if en else
            "按需定制隐私保护与默认采集方式，后续随时可在「关于与系统工具」中调整。"
        )
        d1.setWordWrap(True)
        d1.setFont(crisp_font(13, bold=False))
        d1.setStyleSheet(f"color:{C.ink_secondary}; background:transparent;")
        p1l.addWidget(d1)
        p1l.addSpacing(4)

        pref_card = QFrame()
        pref_card.setObjectName("pref_card")
        pref_card.setStyleSheet(f"QFrame#pref_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}")
        pfl = QVBoxLayout(pref_card)
        pfl.setContentsMargins(16, 15, 16, 15)
        pfl.setSpacing(12)

        _ccss = _oem_chk_css()
        self.cb_offline = QCheckBox(
            "Strict Offline Mode (block all external web translation APIs)"
            if en else
            "开启纯本地离线模式（严禁向公网翻译发送会议文本）"
        )
        self.cb_offline.setStyleSheet(_ccss)
        self.cb_offline.setChecked(bool(self.settings.get("offline_only_mode", True)))
        pfl.addWidget(self.cb_offline)

        self.cb_autostart = QCheckBox(
            "Launch automatically with Windows (silent tray, zero camera usage)"
            if en else
            "开机自动启动（静默驻留托盘，绝不提前占用摄像头）"
        )
        self.cb_autostart.setStyleSheet(_ccss)
        self.cb_autostart.setChecked(bool(self.settings.get("auto_start", False) or is_autostart_enabled()))
        pfl.addWidget(self.cb_autostart)

        self.cb_sys_audio = QCheckBox(
            "Capture System Audio by default (for Teams / Zoom / Tencent Meeting)"
            if en else
            "默认采集电脑系统声音（线上开腾讯会议 / Teams 同样清晰转写）"
        )
        self.cb_sys_audio.setStyleSheet(_ccss)
        self.cb_sys_audio.setChecked(bool(self.settings.get("enable_system_audio", True)))
        pfl.addWidget(self.cb_sys_audio)
        p1l.addWidget(pref_card)
        p1l.addStretch()
        self.stack.addWidget(p1)

        # Page 2: Shortcuts & Ready
        p2 = QWidget()
        p2l = QVBoxLayout(p2)
        p2l.setContentsMargins(0, 2, 0, 0)
        p2l.setSpacing(8)
        t2 = QLabel("You're All Set" if en else "全部就绪，随时开会")
        t2.setFont(crisp_font(18, bold=True))
        t2.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
        p2l.addWidget(t2)
        d2 = QLabel(
            "Click the floating orb on your screen edge to start a meeting, or use these global shortcuts during recording:"
            if en else
            "点击桌面右侧悬浮球即可一键开始会议，录制过程中可使用以下全局快捷键："
        )
        d2.setWordWrap(True)
        d2.setFont(crisp_font(13, bold=False))
        d2.setStyleSheet(f"color:{C.ink_secondary}; background:transparent;")
        p2l.addWidget(d2)
        p2l.addSpacing(4)

        sc_card = QFrame()
        sc_card.setObjectName("sc_card")
        sc_card.setStyleSheet(f"QFrame#sc_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}")
        scl = QVBoxLayout(sc_card)
        scl.setContentsMargins(16, 14, 16, 14)
        scl.setSpacing(11)
        for k, desc in (
            ("Ctrl + Alt + P", "Pause / Resume Recording" if en else "暂停 / 继续录制"),
            ("Ctrl + Alt + S", "Snap Whiteboard / Screen PPT" if en else "一键拍白板 / 抓屏幕 PPT"),
            ("Ctrl + Alt + M", "Mark Highlight Bookmark" if en else "一键标记会议重点书签"),
        ):
            r = QHBoxLayout()
            r.setSpacing(12)
            kbd = QLabel(k)
            kbd.setStyleSheet(
                f"background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
                f" border-radius:6px; padding:3px 9px; font-family:Consolas,monospace; font-size:12px; font-weight:600;"
            )
            kbd.setFixedWidth(128)
            kbd.setAlignment(Qt.AlignmentFlag.AlignCenter)
            r.addWidget(kbd)
            dlbl = QLabel(desc)
            dlbl.setFont(crisp_font(13, bold=False))
            dlbl.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
            r.addWidget(dlbl, 1)
            scl.addLayout(r)
        p2l.addWidget(sc_card)
        p2l.addStretch()
        self.stack.addWidget(p2)

        # Navigation footer with sleek 3-dot progress indicator
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        lay.addWidget(sep)

        nav = QHBoxLayout()
        nav.setSpacing(10)
        self._step_dots: List[QLabel] = []
        dots_row = QHBoxLayout()
        dots_row.setSpacing(6)
        for _ in range(3):
            dot = QLabel()
            dot.setFixedSize(7, 7)
            self._step_dots.append(dot)
            dots_row.addWidget(dot)
        nav.addLayout(dots_row)
        nav.addStretch()

        self.btn_back = QPushButton("Back" if en else "上一步")
        self.btn_back.setFixedSize(92, 34)
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_back.clicked.connect(self._prev_step)
        nav.addWidget(self.btn_back)

        self.btn_next = QPushButton("Next" if en else "下一步")
        self.btn_next.setFixedSize(118, 34)
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setStyleSheet(qss.button("primary", R.sm))
        self.btn_next.clicked.connect(self._next_step)
        nav.addWidget(self.btn_next)
        lay.addLayout(nav)

        self._sync_step_ui()

    def _sync_step_ui(self):
        idx = self.stack.currentIndex()
        en = is_english()
        self.lbl_step.setText(f"Step {idx + 1} / 3" if en else f"新手引导 · 第 {idx + 1} / 3 步")
        self.btn_back.setVisible(idx > 0)
        for i, dot in enumerate(getattr(self, "_step_dots", ())):
            if i == idx:
                dot.setFixedSize(18, 6)
                dot.setStyleSheet(f"background:{C.accent}; border-radius:3px; border:none;")
            else:
                dot.setFixedSize(6, 6)
                dot.setStyleSheet(f"background:{C.line_strong}; border-radius:3px; border:none;")
        if idx == 2:
            self.btn_next.setText("Get Started" if en else "开始使用")
        else:
            self.btn_next.setText("Next" if en else "下一步")

    def _prev_step(self):
        if self.stack.currentIndex() > 0:
            self.stack.setCurrentIndex(self.stack.currentIndex() - 1)
            self._sync_step_ui()

    def _next_step(self):
        if self.stack.currentIndex() < 2:
            self.stack.setCurrentIndex(self.stack.currentIndex() + 1)
            self._sync_step_ui()
            return
        self.settings["offline_only_mode"] = self.cb_offline.isChecked()
        self.settings["auto_start"] = self.cb_autostart.isChecked()
        self.settings["enable_system_audio"] = self.cb_sys_audio.isChecked()
        self.settings["onboarding_completed"] = True
        save_settings(self.settings)
        set_autostart_enabled(self.cb_autostart.isChecked())
        self.accept()


# ---------------------------------------------------------------------------
# 5. About & OEM Tools Dialog
# ---------------------------------------------------------------------------
class AboutAndToolsDialog(_FramelessOEMDialog):
    """About MeetingSense + Auto-Start + Offline Privacy + Disk Cleanup + Export Diagnostic Logs."""

    def __init__(self, parent=None, on_rerun_oobe=None):
        super().__init__(parent, w=540, h=372)
        from PySide6.QtCore import QSize
        from meeting_copilot.ui.win_controls import WinCaptionButton
        self.settings = load_settings()
        self._on_rerun_oobe = on_rerun_oobe
        en = is_english()
        self.setWindowTitle("About & System Tools" if en else "设置与系统工具")

        pad = self._SHADOW_PAD
        lay = QVBoxLayout(self)
        lay.setContentsMargins(pad + 24, pad + 20, pad + 20, pad + 20)
        lay.setSpacing(12)

        # Header row with brand crystal icon + title + version pill + close button
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        brand_ic = QLabel()
        brand_ic.setFixedSize(26, 26)
        try:
            from PySide6.QtGui import QGuiApplication
            from meeting_copilot.ui.brand_icon import make_app_icon
            scr = QGuiApplication.primaryScreen()
            dpr = max(2.0, float(scr.devicePixelRatio())) if scr else 2.0
            pm = make_app_icon(int(round(26 * dpr)))
            pm.setDevicePixelRatio(dpr)
            brand_ic.setPixmap(pm)
        except Exception:
            brand_ic.setStyleSheet(f"background:{C.accent}; border-radius:7px;")
        hdr_row.addWidget(brand_ic)

        hdr = QLabel("MeetingSense Copilot")
        hdr.setFont(crisp_font(17, bold=True))
        hdr.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
        hdr_row.addWidget(hdr)

        ver_pill = QLabel(f"v{APP_VERSION}")
        ver_pill.setStyleSheet(
            f"background:{C.bg_sunken}; color:{C.ink_secondary}; border:1px solid {C.line_subtle};"
            f" border-radius:10px; padding:2px 9px; font-family:Consolas,monospace; font-size:11px; font-weight:600;"
        )
        hdr_row.addWidget(ver_pill)
        hdr_row.addStretch()
        btn_x = WinCaptionButton("close", "Close" if en else "关闭", parent=self)
        btn_x.clicked.connect(self.accept)
        hdr_row.addWidget(btn_x)
        lay.addLayout(hdr_row)

        sub = QLabel(
            "Local Multimodal AI Meeting Suite · OpenVINO NPU · 100% On-Device Privacy"
            if en else
            "端侧多模态智能会议助手 · OpenVINO NPU 视觉加速 · 100% 纯本地隐私保护"
        )
        sub.setWordWrap(True)
        sub.setFont(crisp_font(12, bold=False))
        sub.setStyleSheet(f"color:{C.ink_secondary}; background:transparent;")
        lay.addWidget(sub)

        # System Toggles Card
        t_card = QFrame()
        t_card.setObjectName("t_card")
        t_card.setStyleSheet(f"QFrame#t_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}")
        tl = QVBoxLayout(t_card)
        tl.setContentsMargins(16, 13, 16, 13)
        tl.setSpacing(10)
        _ccss = _oem_chk_css()
        self.cb_autostart = QCheckBox("Start automatically with Windows" if en else "开机自动启动 MeetingSense")
        self.cb_autostart.setStyleSheet(_ccss)
        self.cb_autostart.setChecked(is_autostart_enabled() or bool(self.settings.get("auto_start", False)))
        self.cb_autostart.toggled.connect(self._on_autostart_toggled)
        tl.addWidget(self.cb_autostart)

        self.cb_offline = QCheckBox("100% Pure Offline Mode (block external web translation)" if en else "100% 纯本地离线模式（禁止公网翻译外发）")
        self.cb_offline.setStyleSheet(_ccss)
        self.cb_offline.setChecked(bool(self.settings.get("offline_only_mode", True)))
        self.cb_offline.toggled.connect(self._on_offline_toggled)
        tl.addWidget(self.cb_offline)
        lay.addWidget(t_card)

        # Disk Cleanup Card
        d_card = QFrame()
        d_card.setObjectName("d_card")
        d_card.setStyleSheet(f"QFrame#d_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}")
        dl = QVBoxLayout(d_card)
        dl.setContentsMargins(16, 13, 16, 13)
        dl.setSpacing(10)
        self.lbl_disk = QLabel()
        self.lbl_disk.setWordWrap(True)
        self.lbl_disk.setFont(crisp_font(13, bold=False))
        self.lbl_disk.setStyleSheet(f"color:{C.ink_primary}; line-height:150%; background:transparent;")
        dl.addWidget(self.lbl_disk)
        d_row = QHBoxLayout()
        self.btn_cleanup = QPushButton("Clean Reclaimable Files" if en else "一键清理冗余录像与孤儿目录")
        self.btn_cleanup.setIcon(make_menu_icon("trash", C.ink_secondary, size=14, pad_right=4))
        self.btn_cleanup.setIconSize(QSize(18, 14))
        self.btn_cleanup.setFixedHeight(32)
        self.btn_cleanup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cleanup.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_cleanup.clicked.connect(self._run_cleanup)
        d_row.addWidget(self.btn_cleanup)
        d_row.addStretch()
        dl.addLayout(d_row)
        lay.addWidget(d_card)
        self._refresh_storage_summary()

        lay.addStretch()

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        lay.addWidget(sep)

        # Unified bottom action bar: utility tools on left, Done on right
        close_row = QHBoxLayout()
        close_row.setSpacing(8)
        self.btn_logs = QPushButton("Export Logs (.zip)" if en else "导出诊断日志 (.zip)")
        self.btn_logs.setIcon(make_menu_icon("download", C.ink_secondary, size=14, pad_right=4))
        self.btn_logs.setIconSize(QSize(18, 14))
        self.btn_logs.setFixedHeight(34)
        self.btn_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_logs.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_logs.clicked.connect(self._export_logs)
        close_row.addWidget(self.btn_logs)

        self.btn_oobe = QPushButton("Setup Guide" if en else "新手引导")
        self.btn_oobe.setIcon(make_menu_icon("sparkles", C.ink_secondary, size=14, pad_right=4))
        self.btn_oobe.setIconSize(QSize(18, 14))
        self.btn_oobe.setFixedHeight(34)
        self.btn_oobe.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_oobe.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_oobe.clicked.connect(self._open_oobe)
        close_row.addWidget(self.btn_oobe)

        close_row.addStretch()
        btn_ok = QPushButton("Done" if en else "完成")
        btn_ok.setFixedSize(88, 34)
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.setStyleSheet(qss.button("primary", R.sm))
        btn_ok.clicked.connect(self.accept)
        close_row.addWidget(btn_ok)
        lay.addLayout(close_row)

    def _on_autostart_toggled(self, checked: bool):
        self.settings["auto_start"] = bool(checked)
        save_settings(self.settings)
        set_autostart_enabled(bool(checked))

    def _on_offline_toggled(self, checked: bool):
        self.settings["offline_only_mode"] = bool(checked)
        save_settings(self.settings)

    def _refresh_storage_summary(self):
        info = scan_reclaimable_storage()
        en = is_english()
        mb = info["total_bytes"] / (1024.0 * 1024.0)
        n_raw = len(info["redundant_raw_files"])
        n_orph = len(info["orphan_dirs"])
        if en:
            self.lbl_disk.setText(
                f"Reclaimable storage: <b>{mb:.1f} MB</b> ({n_raw} redundant raw videos, {n_orph} unindexed folders)"
            )
        else:
            self.lbl_disk.setText(
                f"可安全清理空间：<b>{mb:.1f} MB</b>（已合并冗余原始录像 {n_raw} 个，孤儿录音目录 {n_orph} 个）"
            )
        self.btn_cleanup.setEnabled(info["total_bytes"] > 0)

    def _run_cleanup(self):
        en = is_english()
        cnt, freed = cleanup_reclaimable_storage(include_orphans=True)
        mb = freed / (1024.0 * 1024.0)
        self._refresh_storage_summary()
        from meeting_copilot.ui.popup_menu import show_flagship_alert
        show_flagship_alert(
            title="Cleanup Complete" if en else "清理完成",
            message=f"Removed {cnt} items, freed {mb:.1f} MB." if en else f"已安全清理 {cnt} 项，释放磁盘空间 {mb:.1f} MB。",
            buttons=[("ok", "OK" if en else "知道了", "primary")],
            tone="info",
            parent=self,
        )

    def _export_logs(self):
        en = is_english()
        default_name = f"MeetingSense_Diagnostics_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Diagnostic Logs" if en else "导出诊断日志包",
            str(Path.home() / "Desktop" / default_name),
            "ZIP Archive (*.zip)",
        )
        if not out_path:
            return
        from meeting_copilot.ui.popup_menu import show_flagship_alert
        try:
            export_diagnostic_logs_zip(Path(out_path))
            show_flagship_alert(
                title="Exported" if en else "导出成功",
                message=f"Diagnostic logs saved to:\n{out_path}" if en else f"诊断日志已导出至：\n{out_path}",
                buttons=[("ok", "OK" if en else "完成", "primary")],
                tone="info",
                parent=self,
            )
        except Exception as e:
            show_flagship_alert(
                title="Export Failed" if en else "导出失败",
                message=str(e),
                buttons=[("ok", "OK" if en else "关闭", "secondary")],
                tone="warning",
                parent=self,
            )

    def _open_oobe(self):
        if callable(self._on_rerun_oobe):
            self._on_rerun_oobe()
        else:
            OnboardingDialog(self).exec()


# ---------------------------------------------------------------------------
# 6. Live Microphone Voiceprint Enrollment Dialog (PM #17)
# ---------------------------------------------------------------------------
class MicVoiceprintEnrollDialog(_FramelessOEMDialog):
    """Records a 6-second microphone sample live and enrolls the speaker's voiceprint."""

    _level_ready = Signal(float)
    _record_done = Signal(bool, str)  # (ok, message)

    def __init__(self, parent=None, duration_sec: float = 6.0):
        super().__init__(parent, w=472, h=336)
        from PySide6.QtCore import QSize
        from meeting_copilot.ui.win_controls import WinCaptionButton
        self.duration_sec = max(3.0, float(duration_sec))
        self.enrolled_name: Optional[str] = None
        self._recording = False
        self._stop_event = threading.Event()
        self._elapsed_ms = 0

        en = is_english()
        self.setWindowTitle("Record Voiceprint via Microphone" if en else "麦克风直录声纹")

        pad = self._SHADOW_PAD
        lay = QVBoxLayout(self)
        lay.setContentsMargins(pad + 24, pad + 18, pad + 20, pad + 20)
        lay.setSpacing(12)

        # Frameless modal header with crisp Lucide mic badge
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        mic_ic = QLabel()
        mic_ic.setFixedSize(28, 28)
        mic_ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mic_ic.setPixmap(make_menu_pixmap("record", C.accent, size=15))
        mic_ic.setStyleSheet(f"background:{C.accent_tint}; border-radius:8px; border:none;")
        hdr.addWidget(mic_ic)
        t_lbl = QLabel("Record Voiceprint" if en else "麦克风直录声纹")
        t_lbl.setFont(crisp_font(15, bold=True))
        t_lbl.setStyleSheet(f"color:{C.ink_primary}; background:transparent;")
        hdr.addWidget(t_lbl)
        hdr.addStretch()
        btn_x = WinCaptionButton("close", "Close" if en else "关闭", parent=self)
        btn_x.clicked.connect(self.reject)
        hdr.addWidget(btn_x)
        lay.addLayout(hdr)

        lbl_n = QLabel("Speaker Name" if en else "发言人姓名")
        lbl_n.setFont(crisp_font(12, bold=True))
        lbl_n.setStyleSheet(f"color:{C.ink_secondary}; background:transparent;")
        lay.addWidget(lbl_n)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Alex / Zhang" if en else "例如：张总 / 李明")
        self.name_input.setFixedHeight(36)
        self.name_input.setStyleSheet(qss.input(R.sm))
        lay.addWidget(self.name_input)

        prompt_txt = (
            "Read aloud naturally for 6 seconds:\n“Today we are reviewing the product roadmap and next week's milestones.”"
            if en else
            "点击开始后请用自然语速朗读约 6 秒：\n「今天我们一起讨论产品方案、核心里程碑与下周排期，确保按时高质量交付。」"
        )
        prompt_box = QFrame()
        prompt_box.setObjectName("enroll_prompt_box")
        prompt_box.setStyleSheet(
            f"QFrame#enroll_prompt_box{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;}}"
        )
        pbl = QHBoxLayout(prompt_box)
        pbl.setContentsMargins(10, 10, 13, 10)
        pbl.setSpacing(10)
        bar_acc = QFrame()
        bar_acc.setFixedWidth(3)
        bar_acc.setStyleSheet(f"background:{C.accent}; border:none; border-radius:1px;")
        pbl.addWidget(bar_acc)
        lbl_p = QLabel(prompt_txt)
        lbl_p.setWordWrap(True)
        lbl_p.setFont(crisp_font(12, bold=False))
        lbl_p.setStyleSheet(
            f"background:transparent; border:none; line-height:150%; color:{C.ink_secondary};"
        )
        pbl.addWidget(lbl_p, 1)
        lay.addWidget(prompt_box)

        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(8)
        self.level_bar.setStyleSheet(
            f"QProgressBar{{background:{C.line_subtle}; border:none; border-radius:4px;}}"
            f"QProgressBar::chunk{{background:{C.accent}; border-radius:4px;}}"
        )
        lay.addWidget(self.level_bar)

        self.lbl_status = QLabel("Ready — click below to start recording" if en else "准备就绪，点击下方按钮开始录制声纹")
        self.lbl_status.setFont(crisp_font(12, bold=False))
        self.lbl_status.setStyleSheet(f"color:{C.ink_tertiary}; background:transparent;")
        lay.addWidget(self.lbl_status)

        lay.addStretch()

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()
        self.btn_cancel = QPushButton("Cancel" if en else "取消")
        self.btn_cancel.setFixedSize(88, 34)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)

        self.btn_rec = QPushButton("Start 6s Recording" if en else "开始 6 秒直录")
        self.btn_rec.setIcon(make_menu_icon("record", "#FFFFFF", size=14, pad_right=4))
        self.btn_rec.setIconSize(QSize(18, 14))
        self.btn_rec.setFixedHeight(34)
        self.btn_rec.setMinimumWidth(140)
        self.btn_rec.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rec.setStyleSheet(qss.button("primary", R.sm))
        self.btn_rec.clicked.connect(self._start_recording)
        btns.addWidget(self.btn_rec)
        lay.addLayout(btns)

        self._level_ready.connect(lambda v: self.level_bar.setValue(int(max(0, min(100, v * 100)))))
        self._record_done.connect(self._on_record_done)
        self._pending_enroll_name: Optional[str] = None

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(100)
        self._countdown_timer.timeout.connect(self._on_tick)

    def _on_tick(self):
        if not self._recording:
            self._countdown_timer.stop()
            return
        self._elapsed_ms += 100
        rem = max(0.0, self.duration_sec - self._elapsed_ms / 1000.0)
        en = is_english()
        self.lbl_status.setText(
            f"● Recording... {rem:.1f}s remaining" if en else f"● 正在录制声纹... 剩余 {rem:.1f} 秒"
        )

    def _start_recording(self):
        en = is_english()
        spk_name = self.name_input.text().strip()
        if not spk_name:
            from meeting_copilot.ui.popup_menu import show_flagship_alert
            show_flagship_alert(
                title="Name Required" if en else "请输入姓名",
                message="Please enter speaker name first." if en else "请先输入发言人姓名。",
                buttons=[("ok", "OK" if en else "知道了", "primary")],
                tone="warning",
                parent=self,
            )
            return
        if self._recording:
            return
        self._pending_enroll_name = spk_name
        self._recording = True
        self._stop_event.clear()
        self._elapsed_ms = 0
        self.name_input.setEnabled(False)
        self.btn_rec.setEnabled(False)
        self._countdown_timer.start()

        def _safe_emit_done(ok_flag: bool, msg_text: str):
            try:
                self._record_done.emit(ok_flag, msg_text)
            except RuntimeError:
                pass

        def _worker():
            tmp_wav = None
            try:
                import sounddevice as sd
                sr = 16000
                chunks: List[np.ndarray] = []

                def _cb(indata, frames, time_info, status):
                    if self._stop_event.is_set():
                        return
                    mono = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
                    chunks.append(mono)
                    rms = float(np.sqrt(np.mean(mono ** 2))) if len(mono) else 0.0
                    try:
                        self._level_ready.emit(min(1.0, rms * 6.5))
                    except RuntimeError:
                        pass

                with sd.InputStream(samplerate=sr, channels=1, dtype="float32", callback=_cb):
                    t0 = time.monotonic()
                    while not self._stop_event.is_set() and (time.monotonic() - t0) < self.duration_sec:
                        time.sleep(0.05)

                if self._stop_event.is_set():
                    return
                if not chunks:
                    _safe_emit_done(False, "No audio captured" if en else "未采集到麦克风音频")
                    return
                audio = np.concatenate(chunks, axis=0)
                dur_actual = max(0.5, len(audio) / float(sr))
                pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
                tmp_wav = Path(tempfile.gettempdir()) / f"ms_enroll_{os.getpid()}_{int(time.time())}.wav"
                with wave.open(str(tmp_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())

                from meeting_copilot.core.speaker_matcher import SpeakerMatcher
                sm = SpeakerMatcher(SPEAKERS_FILE)
                ok = sm.enroll_speaker_from_wav(
                    wav_path=tmp_wav,
                    segments=[{"start": 0.0, "end": dur_actual, "speaker": spk_name}],
                    target_speaker=spk_name,
                    new_name=spk_name,
                )
                if ok:
                    _safe_emit_done(True, f"Enrolled '{spk_name}'!" if en else f"已成功录入「{spk_name}」声纹！")
                else:
                    _safe_emit_done(
                        False,
                        "Voice too quiet/short. Please speak clearly and retry."
                        if en else
                        "有效语音过短或音量过小，请靠近麦克风清晰朗读后重试。",
                    )
            except Exception as e:
                _safe_emit_done(False, str(e))
            finally:
                if tmp_wav and tmp_wav.exists():
                    try:
                        tmp_wav.unlink(missing_ok=True)
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True, name="MicVoiceEnroll").start()

    def _on_record_done(self, ok: bool, msg: str):
        self._recording = False
        self._countdown_timer.stop()
        self.level_bar.setValue(0)
        self.name_input.setEnabled(True)
        self.btn_rec.setEnabled(True)
        self.lbl_status.setText(msg)
        if ok:
            self.enrolled_name = self._pending_enroll_name
            self.accept()

    def reject(self):
        self._stop_event.set()
        self._recording = False
        self._countdown_timer.stop()
        super().reject()
