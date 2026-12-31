# -*- coding: utf-8 -*-
"""
Apple macOS Sequoia Control Center Style Start Dialog
- Frameless translucent dark sheet (#1C1C1E) with zero Windows 11 rectangular border
- Custom vector icon badges & authentic Apple iOS Green (#30D158) toggle switches
- Supports Microphone device selection & Dual-Camera / Multi-Camera selection
"""

from pathlib import Path
import threading
from PySide6.QtCore import Qt, QPoint, QRectF, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from meeting_copilot.config import load_settings, save_settings
from meeting_copilot.i18n import get_language, set_language, tr
from meeting_copilot.core.recorder import (
    detect_camera_holders,
    list_devices,
    prewarm_camera,
    process_camera_preview_frame,
    read_prewarmed_frame,
    release_prewarmed_camera,
)
from meeting_copilot.ui.win_effects import remove_win11_border
from meeting_copilot.ui.design_tokens import C, FONT_UI, R, T, qss
from meeting_copilot.ui.win_controls import WinCaptionButton
from meeting_copilot.ui.popup_menu import (
    apply_crisp_font_strategy,
    crisp_font,
    draw_crisp_text,
    make_menu_icon,
    make_menu_pixmap,
)


class AppleToggleSwitch(QWidget):
    """Authentic iOS / macOS System Settings green toggle switch."""
    toggled = Signal(bool)

    def __init__(self, checked: bool = True, parent=None):
        super().__init__(parent)
        self.setFixedSize(40, 22)
        self._checked = checked
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool):
        new_val = bool(checked)
        changed = (self._checked != new_val)
        self._checked = new_val
        self.update()
        if changed:
            self.toggled.emit(self._checked)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.toggled.emit(self._checked)
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        track_color = QColor(C.accent) if self._checked else QColor("#CBD5E1")
        painter.setBrush(track_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 11.0, 11.0)

        thumb_x = 20.0 if self._checked else 2.0
        # Subtle soft knob shadow
        painter.setBrush(QColor(15, 23, 42, 24))
        painter.drawEllipse(QRectF(thumb_x, 2.8, 18.0, 18.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(thumb_x, 2.0, 18.0, 18.0))


class _AppleIconBadge(QWidget):
    """Refined Lucide 24x24 SVG device icon badge with dynamic checked state tinting."""

    def __init__(self, kind: str = "mic", checked: bool = True, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.is_checked = checked
        self.setFixedSize(40, 40)

    def set_checked(self, checked: bool):
        self.is_checked = checked
        self.update()

    def paintEvent(self, event):
        from PySide6.QtCore import QPointF
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self.is_checked:
            bg_col = QColor(C.accent_tint)
            fg_hex = C.accent
            border_col = QColor(37, 99, 235, 42)
        else:
            bg_col = QColor(C.bg_sunken)
            fg_hex = C.ink_disabled
            border_col = QColor(C.line_subtle)

        p.setBrush(bg_col)
        p.setPen(QPen(border_col, 1.0))
        p.drawRoundedRect(QRectF(1.0, 1.0, 38.0, 38.0), 10.0, 10.0)

        ic_kind = "record" if self.kind == "mic" else "camera"
        pm = make_menu_pixmap(ic_kind, fg_hex, size=19)
        p.drawPixmap(QPointF((self.width() - 19.0) / 2.0, (self.height() - 19.0) / 2.0), pm)


class DeviceCard(QFrame):
    """Linear / Quiet Studio settings group row card with crisp Lucide icon badge."""

    def __init__(self, kind: str, title: str, subtitle: str, checked: bool = True, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(76)
        self.setStyleSheet(
            f"DeviceCard{{background-color:{C.bg_surface}; border:1px solid rgba(15, 23, 42, 0.08); border-radius:{R.md}px;}}"
            f"DeviceCard:hover{{border:1px solid rgba(15, 23, 42, 0.15);}}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        self.badge = _AppleIconBadge(kind=kind, checked=checked, parent=self)
        layout.addWidget(self.badge)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.setContentsMargins(0, 0, 0, 0)

        self.title_lbl = QLabel(title)
        self.title_lbl.setFont(crisp_font(13, bold=True))
        self.title_lbl.setStyleSheet(f"color:{C.ink_primary}; background:transparent; border:none;")
        text_col.addWidget(self.title_lbl)

        self.sub_lbl = QLabel(subtitle)
        self.sub_lbl.setFont(crisp_font(12, bold=False))
        self.sub_lbl.setStyleSheet(f"color:{C.ink_secondary}; background:transparent; border:none;")
        self.sub_lbl.setWordWrap(True)
        text_col.addWidget(self.sub_lbl)

        layout.addLayout(text_col, 1)

        self.toggle = AppleToggleSwitch(checked=checked, parent=self)
        self.toggle.toggled.connect(self.badge.set_checked)
        layout.addWidget(self.toggle)

    def isChecked(self) -> bool:
        return self.toggle.isChecked()



class _LiveVolumeMeter(QWidget):
    """
    Genuine real-time microphone VU level meter:
    - Listens to the selected audio input device via sounddevice.InputStream
    - Computes real RMS amplitude from incoming audio blocks
    - Ballistics: instant peak attack + exponential smooth decay
    - True silence floor: level is 0.0 when quiet (zero random jumping!)
    - Gracefully handles device changes, unplugs, and muted microphones
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(18)
        self._level: float = 0.0
        self._target_rms: float = 0.0
        self._active: bool = True
        self._stream = None
        self._device_name = None

        # UI animation timer running at ~30 FPS (33ms)
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(33)
        self._ui_timer.timeout.connect(self._on_ui_tick)
        self._ui_timer.start()

    def set_active(self, active: bool):
        self._active = active
        if not active:
            self._stop_stream()
            self._level = 0.0
            self.update()
        else:
            self.set_device(self._device_name)

    def set_device(self, dev_name):
        self._device_name = str(dev_name or "").strip()
        self._stop_stream()
        if not self._active:
            return
        self._start_stream()

    def _start_stream(self):
        try:
            import sounddevice as sd
            import numpy as np
            sd_idx = None
            if self._device_name:
                target = self._device_name.lower()
                for i, d in enumerate(sd.query_devices()):
                    if d.get("max_input_channels", 0) > 0:
                        dname = str(d.get("name", "")).lower()
                        if target in dname or dname in target:
                            sd_idx = i
                            break

            def _audio_cb(indata, frames, time_info, status):
                if not self._active:
                    self._target_rms = 0.0
                    return
                # True root-mean-square amplitude
                rms = float(np.sqrt(np.mean(indata**2)))
                self._target_rms = rms

            self._stream = sd.InputStream(
                device=sd_idx,
                channels=1,
                samplerate=16000,
                blocksize=512,
                callback=_audio_cb,
            )
            self._stream.start()
        except Exception as e:
            self._stream = None
            self._target_rms = 0.0

    def _stop_stream(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
            self._target_rms = 0.0

    def _on_ui_tick(self):
        import math
        # Ambient noise floor cutoff: below 0.0006 is absolute zero
        if not self._active or self._target_rms < 0.0006:
            target_val = 0.0
        else:
            # Scale from -46dB (quiet ambient room floor) to -4dB (normal clear speech)
            db = 20.0 * math.log10(max(1e-5, self._target_rms))
            target_val = max(0.0, min(1.0, (db + 46.0) / 42.0))

        # Audio VU meter ballistics: Instant rise on speech, gentle smooth decay on silence
        if target_val > self._level:
            self._level = target_val
        else:
            self._level = max(0.0, self._level * 0.82)

        self.update()

    def closeEvent(self, e):
        self._stop_stream()
        super().closeEvent(e)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Sleek 20-segment rounded VU meter
        n_segs = 20
        gap = 3.0
        seg_w = max(2.0, (self.width() - gap * (n_segs - 1)) / n_segs)
        seg_h = 8.0
        y = (self.height() - seg_h) / 2.0
        active_segs = int(round(self._level * n_segs)) if self._active else 0

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n_segs):
            x = i * (seg_w + gap)
            if i < active_segs:
                if i >= int(n_segs * 0.82):
                    col = QColor(C.warning)
                else:
                    col = QColor(C.success)
            else:
                col = QColor(C.line_subtle)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(x, y, seg_w, seg_h), 2.5, 2.5)


class _PreviewCanvas(QWidget):
    """Rounded live video thumbnail canvas for pre-flight camera preview."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(112, 64)
        self._qimage = None
        self._rgb_ref = None
        self._placeholder_text = "连接镜头..."

    def set_rgb_frame(self, rgb_array):
        h, w, ch = rgb_array.shape
        self._rgb_ref = rgb_array
        self._qimage = QImage(
            self._rgb_ref.data, w, h, ch * w, QImage.Format.Format_RGB888
        )
        self.update()

    def clear_frame(self, placeholder_text: str):
        self._qimage = None
        self._rgb_ref = None
        self._placeholder_text = placeholder_text
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        clip = QPainterPath()
        clip.addRoundedRect(rect, float(R.sm), float(R.sm))
        p.setClipPath(clip)

        if self._qimage is not None and not self._qimage.isNull():
            iw = self._qimage.width()
            ih = self._qimage.height()
            tw = float(self.width())
            th = float(self.height())
            if iw > 0 and ih > 0:
                # Aspect-fill center crop for single lens; aspect-fit for ultra-wide dual lens
                if iw >= int(ih * 2.2):
                    p.fillRect(rect, QColor("#181715"))
                    scale = min(tw / iw, th / ih)
                    dw = iw * scale
                    dh = ih * scale
                    dx = (tw - dw) / 2.0
                    dy = (th - dh) / 2.0
                    p.drawImage(QRectF(dx, dy, dw, dh), self._qimage)
                else:
                    scale = max(tw / iw, th / ih)
                    dw = iw * scale
                    dh = ih * scale
                    dx = (tw - dw) / 2.0
                    dy = (th - dh) / 2.0
                    p.drawImage(QRectF(dx, dy, dw, dh), self._qimage)
        else:
            # Sleek dark slate gradient viewfinder placeholder with crisp Lucide camera icon
            from PySide6.QtCore import QPointF
            from PySide6.QtGui import QLinearGradient
            vf_grad = QLinearGradient(0, 0, self.width(), self.height())
            vf_grad.setColorAt(0.0, QColor("#1E293B"))
            vf_grad.setColorAt(1.0, QColor("#0F172A"))
            p.fillRect(rect, vf_grad)
            cx = self.width() / 2.0
            cy = self.height() / 2.0 - 8.0
            cam_pm = make_menu_pixmap("camera", "#94A3B8", size=19)
            p.drawPixmap(QPointF(cx - 9.5, cy - 9.5), cam_pm)
            draw_crisp_text(
                p,
                QRectF(0.0, cy + 10.0, float(self.width()), 18.0),
                Qt.AlignmentFlag.AlignCenter,
                self._placeholder_text,
                crisp_font(11, bold=False),
                QColor("#CBD5E1"),
            )

        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#334155") if self._qimage is None else QColor(C.line_strong), 1.0))
        p.drawRoundedRect(rect, float(R.sm), float(R.sm))


class _CameraPreviewBox(QFrame):
    """Visual camera pre-flight check preview card with live video feed."""

    _frame_ready = Signal(object, int, int)
    _status_ready = Signal(str, str, str, str)  # status_text, color, detail_text, placeholder

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(84)
        self.setStyleSheet(
            f"_CameraPreviewBox{{background:{C.bg_surface}; border:1px solid rgba(15, 23, 42, 0.08); border-radius:{R.md}px;}}"
        )
        l = QHBoxLayout(self)
        l.setContentsMargins(14, 10, 14, 10)
        l.setSpacing(14)

        # Left: Live camera thumbnail canvas
        self.thumb = _PreviewCanvas(self)
        l.addWidget(self.thumb)

        # Right: Camera inspection status (tightly grouped vertically centered)
        r_col = QVBoxLayout()
        r_col.setSpacing(4)
        r_col.setContentsMargins(0, 0, 0, 0)
        r_col.addStretch()
        self.lbl_cam_status = QLabel(tr("cam_status_connecting"))
        self.lbl_cam_status.setFont(crisp_font(12, bold=True))
        self.lbl_cam_status.setStyleSheet(
            f"background:transparent; border:none; color:{C.ink_primary};"
        )
        r_col.addWidget(self.lbl_cam_status)

        self.lbl_cam_detail = QLabel(tr("cam_detail_init"))
        self.lbl_cam_detail.setStyleSheet(
            f"background:transparent; border:none; color:{C.ink_tertiary}; font-family:{FONT_UI}; font-size:12px;"
        )
        r_col.addWidget(self.lbl_cam_detail)
        r_col.addStretch()
        l.addLayout(r_col, 1)

        self._state_lock = threading.Lock()
        self._active = False
        self._device_index = 0
        self._view_mode = "both"
        self._unmirror = True
        self._stop_event = threading.Event()
        self._thread = None
        self._last_status_key = None

        self._frame_ready.connect(self._on_frame_ready)
        self._status_ready.connect(self._on_status_ready)

    @staticmethod
    def parse_camera_selection(view_key: str):
        key = str(view_key or "both")
        if key.startswith("dev_"):
            try:
                return int(key.split("_")[1]), "both"
            except Exception:
                return 0, "both"
        if key in ("both", "cam1", "cam2"):
            return 0, key
        return 0, "both"

    def set_unmirror(self, unmirror: bool):
        with self._state_lock:
            self._unmirror = bool(unmirror)

    def set_camera_view(self, view_key: str):
        dev_idx, mode = self.parse_camera_selection(view_key)
        dev_changed = False
        with self._state_lock:
            dev_changed = (dev_idx != self._device_index)
            self._device_index = dev_idx
            self._view_mode = mode
            active = self._active
        if dev_changed and active:
            self._last_status_key = None
            self.thumb.clear_frame(tr("cam_preview_placeholder"))
            self._apply_status(tr("cam_status_connecting"), C.ink_secondary, tr("cam_detail_init"))
            prewarm_camera(dev_idx)

    def set_active(self, active: bool):
        active = bool(active)
        with self._state_lock:
            was_active = self._active
            self._active = active
            dev_idx = self._device_index
        if not active:
            self.stop_preview()
            if was_active:
                release_prewarmed_camera()
            self._last_status_key = "disabled"
            self.thumb.clear_frame(tr("cam_preview_placeholder"))
            self._apply_status(tr("cam_status_off"), C.ink_tertiary, tr("cam_detail_off"))
        else:
            self._last_status_key = None
            self.thumb.clear_frame(tr("cam_preview_placeholder"))
            self._apply_status(tr("cam_status_connecting"), C.ink_secondary, tr("cam_detail_init"))
            prewarm_camera(dev_idx)
            self.start_preview()

    def retry_preview(self):
        """Re-triggers camera pre-warm & preview (e.g. after plugging in a camera and clicking refresh)."""
        with self._state_lock:
            if not self._active:
                return
            dev_idx = self._device_index
        self._last_status_key = None
        self.thumb.clear_frame(tr("cam_preview_placeholder"))
        self._apply_status(tr("cam_status_connecting"), C.ink_secondary, tr("cam_detail_init"))
        prewarm_camera(dev_idx)
        self.start_preview()

    def start_preview(self):
        with self._state_lock:
            if not self._active:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(target=self._preview_loop, daemon=True)
            self._thread = t
        t.start()

    def stop_preview(self):
        self._stop_event.set()
        with self._state_lock:
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.8)

    def _apply_status(self, text: str, color: str, detail: str):
        self.lbl_cam_status.setText(text)
        self.lbl_cam_status.setFont(crisp_font(12, bold=True))
        self.lbl_cam_status.setStyleSheet(
            f"background:transparent; border:none; color:{color};"
        )
        self.lbl_cam_detail.setText(detail)

    def _on_frame_ready(self, rgb_array, src_w: int, src_h: int):
        if self._stop_event.is_set():
            return
        self.thumb.set_rgb_frame(rgb_array)
        status_key = f"ready:{src_w}x{src_h}:{get_language()}"
        if self._last_status_key != status_key:
            self._last_status_key = status_key
            self._apply_status(
                tr("cam_status_ready"),
                C.success,
                tr("cam_detail_live", w=src_w, h=src_h),
            )

    def _on_status_ready(self, status_text: str, color: str, detail_text: str, placeholder: str):
        if self._stop_event.is_set():
            return
        if self._last_status_key != status_text:
            self._last_status_key = status_text
            self.thumb.clear_frame(placeholder)
            self._apply_status(status_text, color, detail_text)

    def _preview_loop(self):
        import cv2
        import time

        while not self._stop_event.is_set():
            with self._state_lock:
                if not self._active:
                    break
                dev_idx = self._device_index
                view_mode = self._view_mode
                unmirror = self._unmirror

            frame, status = read_prewarmed_frame(dev_idx)
            if self._stop_event.is_set():
                break

            if status == "ready" and frame is not None:
                try:
                    view_bgr = process_camera_preview_frame(frame, camera_view=view_mode, unmirror=unmirror)
                    vh, vw = view_bgr.shape[:2]
                    if vw >= int(vh * 2.2):
                        thumb_bgr = cv2.resize(view_bgr, (224, 84), interpolation=cv2.INTER_AREA)
                    else:
                        thumb_bgr = cv2.resize(view_bgr, (224, 128), interpolation=cv2.INTER_AREA)
                    rgb = cv2.cvtColor(thumb_bgr, cv2.COLOR_BGR2RGB).copy()
                    self._frame_ready.emit(rgb, vw, vh)
                except RuntimeError:
                    break
                except Exception:
                    pass
                self._stop_event.wait(0.066)
            elif status == "in_use":
                try:
                    self._status_ready.emit(
                        tr("cam_status_in_use"),
                        C.accent,
                        tr("cam_detail_in_use"),
                        tr("cam_preview_placeholder"),
                    )
                except RuntimeError:
                    break
                self._stop_event.wait(0.35)
            elif status == "unavailable":
                try:
                    holders = detect_camera_holders()
                    if holders:
                        apps_str = ", ".join(holders[:2])
                        self._status_ready.emit(
                            tr("cam_status_occupied", apps=apps_str),
                            C.warning,
                            tr("cam_detail_occupied"),
                            tr("cam_preview_placeholder"),
                        )
                    else:
                        self._status_ready.emit(
                            tr("cam_status_unavail"),
                            C.ink_tertiary,
                            tr("cam_detail_unavail"),
                            tr("cam_preview_placeholder"),
                        )
                except RuntimeError:
                    break
                self._stop_event.wait(0.8)
            else:
                try:
                    self._status_ready.emit(
                        tr("cam_status_connecting"),
                        C.ink_secondary,
                        tr("cam_detail_init"),
                        tr("cam_preview_placeholder"),
                    )
                except RuntimeError:
                    break
                self._stop_event.wait(0.12)

    def closeEvent(self, e):
        self.stop_preview()
        super().closeEvent(e)


class StartRecordingDialog(QDialog):
    """
    macOS Sequoia Control Center Sheet for starting a meeting session or configuring devices.
    """

    _devices_loaded = Signal(dict)

    def __init__(self, parent=None, settings_only: bool = False):
        super().__init__(parent)
        self._settings_only = settings_only
        self._closing = False
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Dialog
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(520, 628)

        self._drag_pos = QPoint()
        self.settings = load_settings()
        if self.settings.get("enable_camera", True):
            init_dev_idx, _ = _CameraPreviewBox.parse_camera_selection(
                str(self.settings.get("camera_view") or "both")
            )
            prewarm_camera(init_dev_idx)
        self._devices_loaded.connect(self._on_devices_loaded)
        self._last_device_signature = None
        self._init_ui()
        self._start_async_device_probe(force_refresh=True)

        # Automatic hot-plug polling timer (every 2.0s checks if a USB mic was inserted/removed)
        self._hotplug_timer = QTimer(self)
        self._hotplug_timer.setInterval(2000)
        self._hotplug_timer.timeout.connect(self._check_device_hotplug)
        self._hotplug_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        remove_win11_border(self)

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(32, 28, 32, 28)
        main_layout.setSpacing(12)

        # Header
        header = QHBoxLayout()
        header.setSpacing(8)
        self.lbl_dialog_title = QLabel(tr("settings_title") if self._settings_only else tr("start_title"))
        self.lbl_dialog_title.setFont(crisp_font(16, bold=True))
        self.lbl_dialog_title.setStyleSheet(f"color:{C.ink_primary}; background:transparent; border:none;")
        header.addWidget(self.lbl_dialog_title)
        header.addStretch()

        # Compact ZH / EN language toggle pill in header
        lang_wrap = QFrame(self)
        lang_wrap.setStyleSheet(f"QFrame{{background:{C.bg_sunken}; border-radius:{R.sm}px; border:1px solid {C.line_subtle};}}")
        lang_l = QHBoxLayout(lang_wrap)
        lang_l.setContentsMargins(2, 2, 2, 2)
        lang_l.setSpacing(2)
        self._btn_lang_zh = QPushButton("中")
        self._btn_lang_en = QPushButton("EN")
        for b, code in ((self._btn_lang_zh, "zh"), (self._btn_lang_en, "en")):
            b.setCheckable(True)
            b.setFixedSize(32, 22)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                f"QPushButton{{background:transparent; color:{C.ink_secondary}; border:none; border-radius:6px;"
                f" font-family:{FONT_UI}; font-size:11.5px; font-weight:600;}}"
                f"QPushButton:checked{{background:{C.bg_surface}; color:{C.accent};}}"
                f"QPushButton:hover:!checked{{color:{C.ink_primary};}}"
            )
            b.clicked.connect(lambda _, c=code: self._on_lang_selected(c))
            lang_l.addWidget(b)
        cur_lang = get_language()
        self._btn_lang_zh.setChecked(cur_lang == "zh")
        self._btn_lang_en.setChecked(cur_lang == "en")
        header.addWidget(lang_wrap)

        self.btn_close = WinCaptionButton("close", tr("close"), parent=self)
        self.btn_close.clicked.connect(self._on_cancel)
        header.addWidget(self.btn_close)
        main_layout.addLayout(header)

        # Cards
        self.card_mic = DeviceCard(
            kind="mic",
            title=tr("card_audio_title"),
            subtitle=tr("card_audio_sub"),
            checked=self.settings.get("enable_microphone", True),
            parent=self,
        )
        main_layout.addWidget(self.card_mic)

        self.card_cam = DeviceCard(
            kind="cam",
            title=tr("card_cam_title"),
            subtitle=tr("card_cam_sub"),
            checked=self.settings.get("enable_camera", True),
            parent=self,
        )
        main_layout.addWidget(self.card_cam)

        chevron_p = (Path(__file__).resolve().parent / "resources" / "chevron_down.png").as_posix()
        combo_style = (
            f"QComboBox{{background-color:{C.bg_surface}; color:{C.ink_primary};"
            f" border:1px solid {C.line_strong}; border-radius:{R.sm}px; padding:6px 32px 6px 12px;"
            f" font-family:{FONT_UI}; font-size:13px; font-weight:400;}}"
            f"QComboBox:hover{{border-color:{C.ink_tertiary};}}"
            f"QComboBox:focus{{border:1.5px solid {C.accent};}}"
            f"QComboBox::drop-down{{subcontrol-origin:padding; subcontrol-position:top right; width:28px; border:none; background:transparent;}}"
            f"QComboBox::down-arrow{{image:url('{chevron_p}'); width:11px; height:11px;}}"
            f"QComboBox QAbstractItemView{{background-color:{C.bg_surface}; color:{C.ink_primary};"
            f" selection-background-color:{C.accent_tint}; selection-color:{C.accent};"
            f" border:1px solid {C.line_strong}; border-radius:{R.sm}px; padding:4px; outline:none;}}"
            f"QComboBox QAbstractItemView::item{{min-height:28px; padding:4px 8px; border-radius:4px; font-size:13px;}}"
        )

        # 1. Microphone device selector (populated asynchronously so dialog opens instantly)
        mic_row = QHBoxLayout()
        mic_row.setSpacing(10)
        self.mic_lbl = QLabel(tr("lbl_input_dev").rstrip(":："))
        self.mic_lbl.setFixedWidth(84)
        self.mic_lbl.setStyleSheet(f"color:{C.ink_secondary}; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;")
        mic_row.addWidget(self.mic_lbl)

        self.combo_mic = QComboBox()
        self.combo_mic.setStyleSheet(combo_style)
        self.combo_mic.addItem(tr("mic_auto"), "")
        saved_mic = str(self.settings.get("audio_device") or "")
        if saved_mic:
            self.combo_mic.addItem(saved_mic, saved_mic)
            self.combo_mic.setCurrentIndex(1)
        self.combo_mic.currentIndexChanged.connect(self._on_mic_device_changed)
        mic_row.addWidget(self.combo_mic, 1)

        self.btn_refresh_mic = QPushButton("")
        self.btn_refresh_mic.setFixedSize(32, 32)
        self.btn_refresh_mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh_mic.setToolTip(tr("btn_refresh_tip"))
        from PySide6.QtCore import QSize
        self.btn_refresh_mic.setIcon(self._make_refresh_icon())
        self.btn_refresh_mic.setIconSize(QSize(15, 15))
        self.btn_refresh_mic.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
            f" border-radius:{R.sm}px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.accent};}}"
        )
        self.btn_refresh_mic.clicked.connect(self._manual_refresh_devices)
        mic_row.addWidget(self.btn_refresh_mic)
        main_layout.addLayout(mic_row)

        # Live Volume Meter
        meter_row = QHBoxLayout()
        meter_row.setContentsMargins(0, 0, 0, 0)
        meter_row.setSpacing(10)
        self.meter_lbl = QLabel(tr("lbl_mic_level").rstrip(":："))
        self.meter_lbl.setFixedWidth(84)
        self.meter_lbl.setStyleSheet(f"color:{C.ink_secondary}; font-family:{FONT_UI}; font-size:12px;")
        meter_row.addWidget(self.meter_lbl)
        self.vu_meter = _LiveVolumeMeter(self)
        meter_row.addWidget(self.vu_meter, 1)

        self.lbl_mic_status = QLabel("● " + ("Listening" if get_language() == "en" else "等待声音"))
        self.lbl_mic_status.setStyleSheet(f"color:{C.ink_tertiary}; font-family:{FONT_UI}; font-size:11.5px;")
        meter_row.addWidget(self.lbl_mic_status)
        main_layout.addLayout(meter_row)

        # Connect mic toggle to volume meter
        self.card_mic.toggle.toggled.connect(self.vu_meter.set_active)

        # 2. Camera view / lens selector
        cam_row = QHBoxLayout()
        cam_row.setSpacing(10)
        self.cam_lbl = QLabel(tr("lbl_cam_view").rstrip(":："))
        self.cam_lbl.setFixedWidth(84)
        self.cam_lbl.setStyleSheet(f"color:{C.ink_secondary}; font-family:{FONT_UI}; font-size:12.5px; font-weight:500;")
        cam_row.addWidget(self.cam_lbl)

        self.combo_cam = QComboBox()
        self.combo_cam.setStyleSheet(combo_style)
        self.combo_cam.addItem(tr("cam_both"), "both")
        self.combo_cam.addItem(tr("cam_1"), "cam1")
        self.combo_cam.addItem(tr("cam_2"), "cam2")

        saved_cam_view = str(self.settings.get("camera_view") or "both")
        if saved_cam_view.startswith("dev_"):
            dev_lbl = f"External Device ({saved_cam_view})" if get_language() == "en" else f"独立设备 ({saved_cam_view})"
            self.combo_cam.addItem(dev_lbl, saved_cam_view)
        for i in range(self.combo_cam.count()):
            if self.combo_cam.itemData(i) == saved_cam_view:
                self.combo_cam.setCurrentIndex(i)
                break
        self.combo_cam.currentIndexChanged.connect(self._on_cam_view_changed)
        cam_row.addWidget(self.combo_cam, 1)
        main_layout.addLayout(cam_row)

        # Camera Pre-flight Preview Box
        self.cam_preview = _CameraPreviewBox(self)
        self.cam_preview.set_unmirror(self.settings.get("camera_mirror", True))
        self.cam_preview.set_camera_view(saved_cam_view)
        self.cam_preview.set_active(self.card_cam.isChecked())
        self.card_cam.toggle.toggled.connect(self._on_cam_toggled)
        main_layout.addWidget(self.cam_preview)

        # Extended source options grouped in a balanced 50/50 2-column grid panel
        from PySide6.QtWidgets import QGridLayout
        chk_p = (Path(__file__).resolve().parent / "resources" / "checkmark_white.png").as_posix()
        chk_style = (
            f"QCheckBox{{color:{C.ink_primary}; font-family:{FONT_UI}; font-size:12.5px; spacing:8px; background:transparent;}}"
            f"QCheckBox::indicator{{width:16px; height:16px; border-radius:4px; border:1px solid {C.line_strong}; background:{C.bg_surface};}}"
            f"QCheckBox::indicator:hover{{border-color:{C.accent};}}"
            f"QCheckBox::indicator:checked{{background:{C.accent}; border-color:{C.accent}; image:url('{chk_p}');}}"
        )
        opts_card = QFrame(self)
        opts_card.setObjectName("opts_card")
        opts_card.setStyleSheet(
            f"QFrame#opts_card{{background:{C.bg_sunken}; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;}}"
        )
        opts_grid = QGridLayout(opts_card)
        opts_grid.setContentsMargins(14, 11, 14, 11)
        opts_grid.setHorizontalSpacing(12)
        opts_grid.setVerticalSpacing(9)
        opts_grid.setColumnStretch(0, 11)
        opts_grid.setColumnStretch(1, 10)

        self.cb_system_audio = QCheckBox(tr("chk_sys_audio"))
        self.cb_system_audio.setChecked(self.settings.get("enable_system_audio", True))
        self.cb_system_audio.setStyleSheet(chk_style)
        opts_grid.addWidget(self.cb_system_audio, 0, 0)

        screen_init = bool(
            self.settings.get(
                "enable_screen_capture",
                str(self.settings.get("slide_source") or "camera") == "screen",
            )
        )
        self.cb_screen_capture = QCheckBox(tr("chk_screen_capture"))
        self.cb_screen_capture.setChecked(screen_init)
        self.cb_screen_capture.setStyleSheet(chk_style)
        opts_grid.addWidget(self.cb_screen_capture, 0, 1)

        self.cb_ocr_slides = QCheckBox(tr("chk_auto_ocr"))
        ocr_init = bool(self.settings.get("enable_ocr_slides", self.settings.get("auto_ocr_slides", True)))
        self.cb_ocr_slides.setChecked(ocr_init)
        self.cb_ocr_slides.setStyleSheet(chk_style)
        opts_grid.addWidget(self.cb_ocr_slides, 1, 0)

        rec_vid_lbl = "Record video" if get_language() == "en" else "开启录像"
        self.cb_record_video = QCheckBox(rec_vid_lbl)
        self.cb_record_video.setToolTip(
            "Record camera video (MP4) when camera is enabled; off saves disk space while keeping face avatars & whiteboard capture"
            if get_language() == "en" else
            "开启摄像头时同步录制视频文件（关闭仍可正常识别人脸头像与抓拍板书，更省磁盘空间）"
        )
        self.cb_record_video.setChecked(bool(self.settings.get("enable_video_recording", False)))
        self.cb_record_video.setEnabled(self.card_cam.isChecked())
        self.cb_record_video.setStyleSheet(chk_style)
        opts_grid.addWidget(self.cb_record_video, 1, 1)

        rem_short = "Remember && auto-start" if get_language() == "en" else "记住选择，下次直接开始"
        self.cb_remember = QCheckBox(rem_short)
        self.cb_remember.setToolTip(tr("chk_remember"))
        self.cb_remember.setChecked(self.settings.get("remember_choice", False))
        self.cb_remember.setStyleSheet(chk_style)
        opts_grid.addWidget(self.cb_remember, 2, 0, 1, 2)
        main_layout.addWidget(opts_card)

        main_layout.addStretch()

        # Footer divider + compact right-aligned primary/secondary action bar
        foot_line = QFrame(self)
        foot_line.setFixedHeight(1)
        foot_line.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        main_layout.addWidget(foot_line)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        self.btn_cancel = QPushButton(tr("cancel"))
        self.btn_cancel.setFixedSize(104, 36)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setStyleSheet(qss.button("secondary", R.sm))
        self.btn_cancel.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.btn_cancel)

        primary_text = tr("btn_save_settings") if self._settings_only else tr("btn_start_rec")
        self.btn_start = QPushButton(primary_text)
        self.btn_start.setFixedSize(136, 36)
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setStyleSheet(qss.button("primary", R.sm))
        self.btn_start.clicked.connect(self._on_start)
        btn_row.addWidget(self.btn_start)

        main_layout.addLayout(btn_row)
        apply_crisp_font_strategy(self)

    def _on_lang_selected(self, lang_code: str):
        set_language(lang_code, persist=True, notify=True)
        self.settings["language"] = lang_code
        self._btn_lang_zh.setChecked(lang_code == "zh")
        self._btn_lang_en.setChecked(lang_code == "en")
        self._apply_language()

    def _apply_language(self):
        self.lbl_dialog_title.setText(tr("settings_title") if self._settings_only else tr("start_title"))
        self.btn_close.setToolTip(tr("close"))
        self.card_mic.title_lbl.setText(tr("card_audio_title"))
        self.card_mic.sub_lbl.setText(tr("card_audio_sub"))
        self.card_cam.title_lbl.setText(tr("card_cam_title"))
        self.card_cam.sub_lbl.setText(tr("card_cam_sub"))
        self.mic_lbl.setText(tr("lbl_input_dev").rstrip(":："))
        self.meter_lbl.setText(tr("lbl_mic_level").rstrip(":："))
        self.cam_lbl.setText(tr("lbl_cam_view").rstrip(":："))
        self.btn_refresh_mic.setToolTip(tr("btn_refresh_tip"))
        if self.combo_mic.count() > 0 and self.combo_mic.itemData(0) == "":
            self.combo_mic.setItemText(0, tr("mic_auto"))
        cam_map = {"both": tr("cam_both"), "cam1": tr("cam_1"), "cam2": tr("cam_2")}
        for i in range(self.combo_cam.count()):
            d = self.combo_cam.itemData(i)
            if d in cam_map:
                self.combo_cam.setItemText(i, cam_map[d])
        self.cb_system_audio.setText(tr("chk_sys_audio"))
        self.cb_screen_capture.setText(tr("chk_screen_capture"))
        self.cb_ocr_slides.setText(tr("chk_auto_ocr"))
        if hasattr(self, "cb_record_video"):
            self.cb_record_video.setText("Record video" if get_language() == "en" else "开启录像")
            self.cb_record_video.setToolTip(
                "Record camera video (MP4) when camera is enabled; off saves disk space while keeping face avatars & whiteboard capture"
                if get_language() == "en" else
                "开启摄像头时同步录制视频文件（关闭仍可正常识别人脸头像与抓拍板书，更省磁盘空间）"
            )
        self.cb_remember.setText("Remember && auto-start" if get_language() == "en" else "记住选择，下次直接开始")
        self.cb_remember.setToolTip(tr("chk_remember"))
        self.btn_cancel.setText(tr("cancel"))
        self.btn_start.setText(tr("btn_save_settings") if self._settings_only else tr("btn_start_rec"))
        if hasattr(self, "lbl_mic_status"):
            self.lbl_mic_status.setText("● Listening" if get_language() == "en" else "● 等待声音")
        if hasattr(self, "cam_preview"):
            self.cam_preview._last_status_key = None
            if not self.card_cam.isChecked():
                self.cam_preview.thumb.clear_frame(tr("cam_preview_placeholder"))
                self.cam_preview._apply_status(tr("cam_status_off"), C.ink_tertiary, tr("cam_detail_off"))
        self.card_mic.updateGeometry()
        self.card_cam.updateGeometry()
        if self.layout():
            self.layout().activate()

    def _on_mic_device_changed(self, idx: int):
        selected = self.combo_mic.itemData(idx) or ""
        self.vu_meter.set_device(selected)
        if hasattr(self, "lbl_mic_status"):
            self.lbl_mic_status.setText("● Listening" if get_language() == "en" else "● 监听中")
            self.lbl_mic_status.setStyleSheet(f"color:{C.ink_secondary}; font-family:{FONT_UI}; font-size:11px;")

    def _manual_refresh_devices(self):
        if hasattr(self, "lbl_mic_status"):
            self.lbl_mic_status.setText("Scanning devices..." if get_language() == "en" else "正在扫描新设备...")
            self.lbl_mic_status.setStyleSheet(f"color:{C.accent}; font-family:{FONT_UI}; font-size:11px;")
        self._start_async_device_probe(force_refresh=True)
        if hasattr(self, "cam_preview") and self.card_cam.isChecked():
            self.cam_preview.retry_preview()

    def _check_device_hotplug(self):
        if self._closing:
            return
        try:
            import sounddevice as sd
            names = sorted([d["name"] for d in sd.query_devices() if d.get("max_input_channels", 0) > 0])
            sig = "|".join(names)
            if self._last_device_signature is not None and sig != self._last_device_signature:
                # Hotplug change detected! Re-probe
                self._start_async_device_probe(force_refresh=True)
            self._last_device_signature = sig
        except Exception:
            pass

    def _start_async_device_probe(self, force_refresh: bool = True):
        def _worker():
            try:
                devs = list_devices(refresh=force_refresh)
            except Exception:
                devs = {"audio_devices": [], "video_devices": []}
            if not self._closing:
                try:
                    self._devices_loaded.emit(devs)
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_devices_loaded(self, all_devs: dict):
        if self._closing:
            return
        aud_devs = all_devs.get("audio_devices", [])
        vid_devs = all_devs.get("video_devices", [])

        current_mic = self.combo_mic.currentData() or ""
        prev_mics = [self.combo_mic.itemData(i) for i in range(self.combo_mic.count())]

        self.combo_mic.blockSignals(True)
        self.combo_mic.clear()
        self.combo_mic.addItem(tr("mic_auto"), "")

        newly_inserted = []
        for d in aud_devs:
            dev_name = str(d.get("name", "")) if isinstance(d, dict) else str(d)
            if dev_name:
                self.combo_mic.addItem(dev_name, dev_name)
                if dev_name not in prev_mics and prev_mics != [""]:
                    newly_inserted.append(dev_name)

        # Auto-select newly inserted device if detected
        if newly_inserted:
            target_dev = newly_inserted[0]
            for i in range(self.combo_mic.count()):
                if self.combo_mic.itemData(i) == target_dev:
                    self.combo_mic.setCurrentIndex(i)
                    current_mic = target_dev
                    if hasattr(self, "lbl_mic_status"):
                        self.lbl_mic_status.setText(
                            f"✓ Found mic: {target_dev[:18]}" if get_language() == "en" else f"✓ 已发现新麦克风: {target_dev[:18]}"
                        )
                        self.lbl_mic_status.setStyleSheet(f"color:{C.success}; font-family:{FONT_UI}; font-size:11px; font-weight:600;")
                    break
        else:
            selected_idx = 0
            for i in range(self.combo_mic.count()):
                if self.combo_mic.itemData(i) == current_mic:
                    selected_idx = i
                    break
            self.combo_mic.setCurrentIndex(selected_idx)

        self.combo_mic.blockSignals(False)

        # Sync volume meter immediately with the active device
        active_dev = self.combo_mic.currentData() or ""
        self.vu_meter.set_device(active_dev)

        current_cam = self.combo_cam.currentData() or "both"
        existing_cams = {self.combo_cam.itemData(i): i for i in range(self.combo_cam.count())}
        if len(vid_devs) > 1:
            en_now = (get_language() == "en")
            for idx, vd in enumerate(vid_devs[1:], start=1):
                fallback_cam = f"External Camera {idx + 1}" if en_now else f"外接摄像头 {idx + 1}"
                vname = str(vd.get("name", fallback_cam)) if isinstance(vd, dict) else str(vd)
                key = f"dev_{idx}"
                lbl_cam = f"Device #{idx + 1}: {vname}" if en_now else f"独立设备 #{idx + 1}: {vname}"
                if key in existing_cams:
                    self.combo_cam.setItemText(existing_cams[key], lbl_cam)
                else:
                    self.combo_cam.addItem(lbl_cam, key)
        for i in range(self.combo_cam.count()):
            if self.combo_cam.itemData(i) == current_cam:
                self.combo_cam.setCurrentIndex(i)
                break

    def _on_cam_toggled(self, checked: bool):
        if hasattr(self, "cam_preview"):
            self.cam_preview.set_active(checked)
        if hasattr(self, "cb_record_video"):
            self.cb_record_video.setEnabled(bool(checked))

    def _on_cam_view_changed(self, idx: int):
        if hasattr(self, "cam_preview"):
            selected = self.combo_cam.itemData(idx) or "both"
            self.cam_preview.set_camera_view(selected)

    def _stop_preview_resources(self):
        self._closing = True
        if hasattr(self, "_hotplug_timer"):
            self._hotplug_timer.stop()
        if hasattr(self, "vu_meter"):
            self.vu_meter._stop_stream()
        if hasattr(self, "cam_preview"):
            self.cam_preview.stop_preview()

    def closeEvent(self, event):
        self._stop_preview_resources()
        super().closeEvent(event)

    def reject(self):
        self._stop_preview_resources()
        release_prewarmed_camera()
        super().reject()

    def _on_cancel(self):
        self.reject()

    def _on_start(self):
        mic_on = self.card_mic.isChecked()
        cam_on = self.card_cam.isChecked()
        sys_on = self.cb_system_audio.isChecked()
        screen_on = self.cb_screen_capture.isChecked()
        ocr_on = self.cb_ocr_slides.isChecked()
        slide_src = "screen" if screen_on else "camera"

        if not self._settings_only and not mic_on and not sys_on and not cam_on and not screen_on:
            from meeting_copilot.ui.popup_menu import show_flagship_alert
            en = (get_language() == "en")
            show_flagship_alert(
                title="No Capture Source Selected" if en else "未选择任何采集源",
                message=(
                    "Please enable at least one capture source (Microphone, System Audio, Camera, or Screen Capture) before starting."
                    if en else
                    "请至少开启麦克风、系统声音、摄像头或捕捉电脑屏幕中的一项后再开始录制。"
                ),
                buttons=[("ok", "OK" if en else "知道了", "primary")],
                tone="warning",
                parent=self,
            )
            return

        self._stop_preview_resources()
        self.settings["enable_microphone"] = mic_on
        self.settings["enable_camera"] = cam_on
        self.settings["enable_video_recording"] = bool(self.cb_record_video.isChecked())
        self.settings["audio_device"] = self.combo_mic.currentData() or ""
        self.settings["camera_view"] = self.combo_cam.currentData() or "both"
        self.settings["enable_screen_capture"] = screen_on
        self.settings["slide_source"] = slide_src
        self.settings["remember_choice"] = self.cb_remember.isChecked()
        self.settings["enable_system_audio"] = sys_on
        self.settings["enable_ocr_slides"] = ocr_on
        self.settings["auto_ocr_slides"] = ocr_on
        self.settings["language"] = get_language()
        save_settings(self.settings)
        if not cam_on or self._settings_only:
            release_prewarmed_camera()
        self.accept()

    def get_selected_options(self):
        screen_on = self.cb_screen_capture.isChecked()
        return {
            "mic": self.card_mic.isChecked(),
            "cam": self.card_cam.isChecked(),
            "audio_device": self.combo_mic.currentData() or None,
            "camera_view": self.combo_cam.currentData() or "both",
            "screen_capture": screen_on,
            "slide_source": "screen" if screen_on else "camera",
            "system_audio": self.cb_system_audio.isChecked(),
            "auto_ocr_slides": self.cb_ocr_slides.isChecked(),
            "record_video": bool(self.card_cam.isChecked() and self.cb_record_video.isChecked()),
        }

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def _make_refresh_icon(self):
        return make_menu_icon("refresh", C.ink_secondary, size=15)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        # 12px padding inset creates generous margin for clean soft ambient shadow
        card_rect = QRectF(12.0, 12.0, self.width() - 24.0, self.height() - 24.0)

        # Soft cool slate ambient drop shadow matching FlagshipPopupMenu
        painter.setPen(Qt.PenStyle.NoPen)
        for inset, dy, alpha in [(9, 4, 4), (6, 2, 7), (3, 1, 10), (1, 1, 13)]:
            sh_r = card_rect.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
            painter.setBrush(QColor(15, 23, 42, alpha))
            painter.drawRoundedRect(sh_r, float(R.lg) + float(inset) * 0.5, float(R.lg) + float(inset) * 0.5)

        painter.setBrush(QColor(C.bg_canvas))
        painter.setPen(QPen(QColor(15, 23, 42, 26), 1.0))
        painter.drawRoundedRect(card_rect, float(R.lg), float(R.lg))
