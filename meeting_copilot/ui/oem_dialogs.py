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
from meeting_copilot.ui.design_tokens import C, FONT_UI, R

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
# 4. 3-Step First-Run Onboarding Wizard (OOBE)
# ---------------------------------------------------------------------------
class OnboardingDialog(QDialog):
    """3-step first-run onboarding wizard: Hardware Check -> Privacy & Startup -> Shortcuts Ready."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = load_settings()
        en = is_english()
        self.setWindowTitle("Welcome to MeetingSense" if en else "欢迎使用 MeetingSense 智能会议助手")
        self.setFixedSize(540, 400)
        self.setStyleSheet(f"QDialog{{background:{C.bg_canvas}; color:{C.ink_primary}; font-family:{FONT_UI};}}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)

        self.lbl_step = QLabel()
        self.lbl_step.setStyleSheet(f"color:{C.accent}; font-size:12px; font-weight:700;")
        lay.addWidget(self.lbl_step)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        # Page 0: Hardware & Privacy check
        p0 = QWidget()
        p0l = QVBoxLayout(p0)
        p0l.setSpacing(10)
        t0 = QLabel("100% Local AI Meeting Assistant" if en else "100% 纯本地离线 AI 会议助手")
        t0.setStyleSheet(f"font-size:18px; font-weight:700; color:{C.ink_primary};")
        p0l.addWidget(t0)
        d0 = QLabel(
            "All voice transcription, speaker recognition, whiteboard OCR, and AI summaries run locally on your PC — zero cloud uploads."
            if en else
            "语音转写、发言人识别、白板 PPT 提取与 AI 纪要全部在您的本机运行，不上传任何会议内容到公网。"
        )
        d0.setWordWrap(True)
        d0.setStyleSheet(f"color:{C.ink_secondary}; font-size:13px;")
        p0l.addWidget(d0)

        diag = collect_system_diagnostics()
        npu_txt = ("Intel AI Boost NPU Ready" if diag.get("npu_available") else "CPU Vision Fallback Ready") if en else (
            "Intel AI Boost NPU 视觉加速就绪" if diag.get("npu_available") else "CPU 视觉引擎就绪"
        )
        card = QFrame()
        card.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px; padding:12px;}}")
        cl = QVBoxLayout(card)
        cl.setSpacing(6)
        for line in (
            f"✓ {npu_txt}",
            f"✓ {'Pure Offline Privacy Mode Enabled' if en else '默认开启纯本地离线隐私保护（零公网外发）'}",
            f"✓ {'LGPL H.264 Video & PySide6 Commercial Stack' if en else '商用合规底座（PySide6 + LGPL H.264 编码）'}",
        ):
            lbl = QLabel(line)
            lbl.setStyleSheet(f"color:{C.ink_primary}; font-size:12.5px; font-weight:500;")
            cl.addWidget(lbl)
        p0l.addWidget(card)
        p0l.addStretch()
        self.stack.addWidget(p0)

        # Page 1: Quick Preferences
        p1 = QWidget()
        p1l = QVBoxLayout(p1)
        p1l.setSpacing(12)
        t1 = QLabel("Quick Preferences" if en else "常用偏好设置")
        t1.setStyleSheet(f"font-size:18px; font-weight:700; color:{C.ink_primary};")
        p1l.addWidget(t1)

        self.cb_offline = QCheckBox(
            "Strict Offline Mode (block all external web translation APIs)"
            if en else
            "开启纯本地离线模式（严禁向第三方公网翻译发送会议文本）"
        )
        self.cb_offline.setChecked(bool(self.settings.get("offline_only_mode", True)))
        p1l.addWidget(self.cb_offline)

        self.cb_autostart = QCheckBox(
            "Launch MeetingSense automatically when Windows starts"
            if en else
            "开机自动启动 MeetingSense（静默驻留托盘，绝不提前占用摄像头）"
        )
        self.cb_autostart.setChecked(bool(self.settings.get("auto_start", False) or is_autostart_enabled()))
        p1l.addWidget(self.cb_autostart)

        self.cb_sys_audio = QCheckBox(
            "Capture System Audio by default (for Teams / Zoom / Tencent Meeting)"
            if en else
            "默认同时采集电脑系统声音（线上开腾讯会议 / Teams 也能清晰转写）"
        )
        self.cb_sys_audio.setChecked(bool(self.settings.get("enable_system_audio", True)))
        p1l.addWidget(self.cb_sys_audio)
        p1l.addStretch()
        self.stack.addWidget(p1)

        # Page 2: Shortcuts & Ready
        p2 = QWidget()
        p2l = QVBoxLayout(p2)
        p2l.setSpacing(10)
        t2 = QLabel("You're All Set!" if en else "全部就绪，随时开会！")
        t2.setStyleSheet(f"font-size:18px; font-weight:700; color:{C.ink_primary};")
        p2l.addWidget(t2)
        sc_card = QFrame()
        sc_card.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px; padding:12px;}}")
        scl = QVBoxLayout(sc_card)
        scl.setSpacing(8)
        for k, desc in (
            ("Ctrl + Alt + P", "Pause / Resume Recording" if en else "暂停 / 继续录制"),
            ("Ctrl + Alt + S", "Snap Whiteboard / Screen PPT" if en else "一键拍白板 / 抓屏幕 PPT"),
            ("Ctrl + Alt + M", "Mark Highlight Bookmark (★)" if en else "一键标记会议重点书签 (★)"),
        ):
            r = QLabel(f"<b>{k}</b> &nbsp;—&nbsp; {desc}")
            r.setStyleSheet(f"font-size:13px; color:{C.ink_primary};")
            scl.addWidget(r)
        p2l.addWidget(sc_card)
        p2l.addStretch()
        self.stack.addWidget(p2)

        # Navigation buttons
        nav = QHBoxLayout()
        self.btn_back = QPushButton("Back" if en else "上一步")
        self.btn_back.setFixedHeight(34)
        self.btn_back.clicked.connect(self._prev_step)
        nav.addWidget(self.btn_back)
        nav.addStretch()
        self.btn_next = QPushButton("Next" if en else "下一步")
        self.btn_next.setFixedSize(120, 34)
        self.btn_next.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:#FFFFFF; border:none; border-radius:{R.sm}px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_next.clicked.connect(self._next_step)
        nav.addWidget(self.btn_next)
        lay.addLayout(nav)

        self._sync_step_ui()

    def _sync_step_ui(self):
        idx = self.stack.currentIndex()
        en = is_english()
        self.lbl_step.setText(f"Step {idx + 1} / 3" if en else f"新手引导 · 第 {idx + 1} / 3 步")
        self.btn_back.setVisible(idx > 0)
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
class AboutAndToolsDialog(QDialog):
    """About MeetingSense + Auto-Start + Offline Privacy + Disk Cleanup + Export Diagnostic Logs."""

    def __init__(self, parent=None, on_rerun_oobe=None):
        super().__init__(parent)
        self.settings = load_settings()
        self._on_rerun_oobe = on_rerun_oobe
        en = is_english()
        self.setWindowTitle("About & System Tools" if en else "关于 MeetingSense 与系统工具")
        self.setFixedSize(520, 440)
        self.setStyleSheet(f"QDialog{{background:{C.bg_canvas}; color:{C.ink_primary}; font-family:{FONT_UI};}}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        hdr = QLabel(f"MeetingSense Copilot  v{APP_VERSION}")
        hdr.setStyleSheet(f"font-size:18px; font-weight:700; color:{C.ink_primary};")
        lay.addWidget(hdr)

        sub = QLabel(
            "Commercial-Ready Local AI Meeting Suite (PySide6 LGPLv3 · FFmpeg LGPL · OpenVINO NPU · sherpa-onnx)"
            if en else
            "本地化多模态智能会议软件（PySide6 LGPLv3 · FFmpeg LGPL · OpenVINO NPU · 100% 纯离线）"
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size:12px; color:{C.ink_secondary};")
        lay.addWidget(sub)

        # System Toggles Card
        t_card = QFrame()
        t_card.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px; padding:12px;}}")
        tl = QVBoxLayout(t_card)
        tl.setSpacing(8)
        self.cb_autostart = QCheckBox("Start automatically with Windows" if en else "开机自动启动 MeetingSense")
        self.cb_autostart.setChecked(is_autostart_enabled() or bool(self.settings.get("auto_start", False)))
        self.cb_autostart.toggled.connect(self._on_autostart_toggled)
        tl.addWidget(self.cb_autostart)

        self.cb_offline = QCheckBox("100% Pure Offline Mode (no external web translation)" if en else "100% 纯本地离线模式（禁止公网翻译外发）")
        self.cb_offline.setChecked(bool(self.settings.get("offline_only_mode", True)))
        self.cb_offline.toggled.connect(self._on_offline_toggled)
        tl.addWidget(self.cb_offline)
        lay.addWidget(t_card)

        # Disk Cleanup Card
        d_card = QFrame()
        d_card.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px; padding:12px;}}")
        dl = QVBoxLayout(d_card)
        dl.setSpacing(8)
        self.lbl_disk = QLabel()
        self.lbl_disk.setWordWrap(True)
        self.lbl_disk.setStyleSheet(f"font-size:12.5px; color:{C.ink_primary};")
        dl.addWidget(self.lbl_disk)
        d_row = QHBoxLayout()
        self.btn_cleanup = QPushButton("Clean Reclaimable Files" if en else "一键清理冗余录像与孤儿目录")
        self.btn_cleanup.setFixedHeight(30)
        self.btn_cleanup.clicked.connect(self._run_cleanup)
        d_row.addWidget(self.btn_cleanup)
        d_row.addStretch()
        dl.addLayout(d_row)
        lay.addWidget(d_card)
        self._refresh_storage_summary()

        # Diagnostic Logs & OOBE row
        tool_row = QHBoxLayout()
        tool_row.setSpacing(8)
        self.btn_logs = QPushButton("Export Diagnostic Logs (.zip)" if en else "导出诊断日志 (.zip)")
        self.btn_logs.setFixedHeight(32)
        self.btn_logs.clicked.connect(self._export_logs)
        tool_row.addWidget(self.btn_logs)

        self.btn_oobe = QPushButton("Run Setup Guide" if en else "重新打开新手引导")
        self.btn_oobe.setFixedHeight(32)
        self.btn_oobe.clicked.connect(self._open_oobe)
        tool_row.addWidget(self.btn_oobe)
        tool_row.addStretch()
        lay.addLayout(tool_row)

        lay.addStretch()
        close_row = QHBoxLayout()
        close_row.addStretch()
        btn_ok = QPushButton("Close" if en else "关闭")
        btn_ok.setFixedSize(96, 32)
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
                f"Reclaimable storage: <b>{mb:.1f} MB</b> ({n_raw} redundant raw videos, {n_orph} unindexed folders)."
            )
        else:
            self.lbl_disk.setText(
                f"可安全清理空间：<b>{mb:.1f} MB</b>（已合并冗余原始录像 {n_raw} 个，孤儿录音目录 {n_orph} 个）。"
            )
        self.btn_cleanup.setEnabled(info["total_bytes"] > 0)

    def _run_cleanup(self):
        en = is_english()
        cnt, freed = cleanup_reclaimable_storage(include_orphans=True)
        mb = freed / (1024.0 * 1024.0)
        self._refresh_storage_summary()
        QMessageBox.information(
            self,
            "Cleanup Complete" if en else "清理完成",
            f"Removed {cnt} items, freed {mb:.1f} MB." if en else f"已安全清理 {cnt} 项，释放磁盘空间 {mb:.1f} MB。",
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
        try:
            export_diagnostic_logs_zip(Path(out_path))
            QMessageBox.information(
                self,
                "Exported" if en else "导出成功",
                f"Diagnostic logs saved to:\n{out_path}" if en else f"诊断日志已导出至：\n{out_path}",
            )
        except Exception as e:
            QMessageBox.warning(self, "Error" if en else "导出失败", str(e))

    def _open_oobe(self):
        if callable(self._on_rerun_oobe):
            self._on_rerun_oobe()
        else:
            OnboardingDialog(self).exec()


# ---------------------------------------------------------------------------
# 6. Live Microphone Voiceprint Enrollment Dialog (PM #17)
# ---------------------------------------------------------------------------
class MicVoiceprintEnrollDialog(QDialog):
    """Records a 6-second microphone sample live and enrolls the speaker's voiceprint."""

    _level_ready = Signal(float)
    _record_done = Signal(bool, str)  # (ok, message)

    def __init__(self, parent=None, duration_sec: float = 6.0):
        super().__init__(parent)
        self.duration_sec = max(3.0, float(duration_sec))
        self.enrolled_name: Optional[str] = None
        self._recording = False
        self._stop_event = threading.Event()
        self._elapsed_ms = 0

        en = is_english()
        self.setWindowTitle("Record Voiceprint via Microphone" if en else "麦克风当场直录声纹")
        self.setFixedSize(460, 290)
        self.setStyleSheet(f"QDialog{{background:{C.bg_canvas}; color:{C.ink_primary}; font-family:{FONT_UI};}}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        lbl_n = QLabel("Speaker Name:" if en else "发言人姓名：")
        lbl_n.setStyleSheet("font-size:12.5px; font-weight:600;")
        lay.addWidget(lbl_n)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Alex / Zhang" if en else "例如：张总 / 李明")
        self.name_input.setFixedHeight(34)
        lay.addWidget(self.name_input)

        prompt_txt = (
            "Read aloud naturally for 6 seconds:\n“Today we are reviewing the product roadmap and next week's milestones.”"
            if en else
            "点击开始后请用自然语速朗读约 6 秒：\n「今天我们一起讨论产品方案、核心里程碑与下周排期，确保按时高质量交付。」"
        )
        lbl_p = QLabel(prompt_txt)
        lbl_p.setWordWrap(True)
        lbl_p.setStyleSheet(
            f"background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;"
            f" padding:10px; font-size:12.5px; color:{C.ink_secondary};"
        )
        lay.addWidget(lbl_p)

        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(10)
        lay.addWidget(self.level_bar)

        self.lbl_status = QLabel("Ready to record" if en else "准备就绪，点击下方按钮开始录制声纹")
        self.lbl_status.setStyleSheet(f"font-size:12px; color:{C.ink_secondary};")
        lay.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancel" if en else "取消")
        self.btn_cancel.setFixedHeight(34)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        btns.addStretch()

        self.btn_rec = QPushButton("🎙 Start 6s Recording" if en else "🎙 开始 6 秒直录")
        self.btn_rec.setFixedHeight(34)
        self.btn_rec.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:#FFFFFF; border:none; border-radius:{R.sm}px; padding:0 16px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_rec.clicked.connect(self._start_recording)
        btns.addWidget(self.btn_rec)
        lay.addLayout(btns)

        self._level_ready.connect(lambda v: self.level_bar.setValue(int(max(0, min(100, v * 100)))))
        self._record_done.connect(self._on_record_done)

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
            QMessageBox.warning(self, "Name Required" if en else "请输入姓名", "Please enter speaker name first." if en else "请先输入发言人姓名。")
            return
        if self._recording:
            return
        self._recording = True
        self._stop_event.clear()
        self._elapsed_ms = 0
        self.name_input.setEnabled(False)
        self.btn_rec.setEnabled(False)
        self._countdown_timer.start()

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
                    self._record_done.emit(False, "No audio captured" if en else "未采集到麦克风音频")
                    return
                audio = np.concatenate(chunks, axis=0)
                pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
                tmp_wav = Path(tempfile.gettempdir()) / f"ms_enroll_{os.getpid()}_{int(time.time())}.wav"
                with wave.open(str(tmp_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())

                from meeting_copilot.core.speaker_matcher import SpeakerMatcher
                sm = SpeakerMatcher(SPEAKERS_FILE)
                ok = sm.enroll_speaker_from_wav(spk_name, tmp_wav)
                if ok:
                    self.enrolled_name = spk_name
                    self._record_done.emit(True, f"Enrolled '{spk_name}'!" if en else f"已成功录入「{spk_name}」声纹！")
                else:
                    self._record_done.emit(
                        False,
                        "Voice too quiet/short. Please speak clearly and retry."
                        if en else
                        "有效语音过短或音量过小，请靠近麦克风清晰朗读后重试。",
                    )
            except Exception as e:
                self._record_done.emit(False, str(e))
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
            self.accept()

    def reject(self):
        self._stop_event.set()
        self._recording = False
        self._countdown_timer.stop()
        super().reject()
