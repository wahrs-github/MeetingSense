# -*- coding: utf-8 -*-
"""
Zero-Lag High-Definition Video Capture & Low-Latency Audio Streamer
- Camera: Instant DirectShow capture supporting Dual-Camera (1280x480 stereo/dual-lens)
  and Multi-Camera devices, with automatic un-mirroring so text on whiteboards/phones is never backwards.
- Audio: Low-latency DirectShow PCM pipe with nobuffer flags
"""

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
import numpy as np


def get_ffmpeg_path() -> str:
    """Finds ffmpeg executable, strongly preferring the bundled LGPL ffmpeg.exe."""
    env_override = os.environ.get("MEETINGSENSE_FFMPEG_PATH", "").strip()
    if env_override and Path(env_override).is_file():
        return str(Path(env_override).resolve())
    bundled = Path(__file__).resolve().parent.parent / "bin" / "ffmpeg" / "ffmpeg.exe"
    if bundled.is_file():
        return str(bundled.resolve())
    found = shutil.which("ffmpeg")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        winget_pattern = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_pattern.exists():
            for p in winget_pattern.glob("**/ffmpeg.exe"):
                if p.is_file():
                    return str(p.resolve())
    return "ffmpeg"


_CACHED_DEVICES: Optional[Dict[str, List[Dict[str, str]]]] = None
_CACHED_DEVICES_LOCK = threading.Lock()
_PREWARMED_CAP = None
_PREWARMED_DEV_IDX = 0
_PREWARMED_LOCK = threading.Lock()
_PREWARM_EPOCH = 0
_PREWARM_THREAD: Optional[threading.Thread] = None
_PREWARM_TARGET_IDX: Optional[int] = None
_PREWARM_FAILED_IDX: Optional[int] = None
_PREWARM_FAILED_AT: float = 0.0
_PREWARM_RETRY_INTERVAL_SEC: float = 3.5
_PREWARM_RETRYING_IDX: Optional[int] = None
_PREWARM_READ_FAILS: int = 0
_ACTIVE_RECORDER_DEVS: set = set()


def list_devices(refresh: bool = False) -> Dict[str, List[Dict[str, str]]]:
    """List available audio and video capture devices on Windows via DirectShow."""
    global _CACHED_DEVICES
    with _CACHED_DEVICES_LOCK:
        if refresh:
            _CACHED_DEVICES = None
        elif _CACHED_DEVICES is not None:
            return {
                "audio_devices": [dict(d) for d in _CACHED_DEVICES["audio_devices"]],
                "video_devices": [dict(d) for d in _CACHED_DEVICES["video_devices"]],
            }

    cmd = [get_ffmpeg_path(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
    probe_ok = False
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        probe_ok = bool(output.strip())
    except Exception as e:
        print(f"[Recorder] list_devices probe error: {e}")
        output = ""

    video_devices: List[Dict[str, str]] = []
    audio_devices: List[Dict[str, str]] = []
    last_device: Optional[Dict[str, str]] = None

    for line in output.splitlines():
        m_dev = re.search(r'\[(?:dshow|in#\d+)[^\]]*\]\s+"([^"]+)"\s+\((video|audio)\)', line)
        if m_dev:
            name, kind = m_dev.group(1), m_dev.group(2)
            entry = {"name": name, "alternative_name": ""}
            if kind == "video":
                video_devices.append(entry)
            else:
                audio_devices.append(entry)
            last_device = entry
            continue

        m_alt = re.search(r'\[(?:dshow|in#\d+)[^\]]*\]\s+Alternative name\s+"([^"]+)"', line)
        if m_alt and last_device is not None:
            last_device["alternative_name"] = m_alt.group(1)
            last_device = None

    # Cross-check with Windows sounddevice to catch hot-plugged USB microphones instantly
    try:
        import sounddevice as sd
        existing_audio_names = {d["name"].lower() for d in audio_devices}
        for d in sd.query_devices():
            if d.get("max_input_channels", 0) > 0:
                name = str(d.get("name", "")).strip()
                if not name or name.startswith("Microsoft 声音映射器") or name.startswith("主声音捕获") or name == "Input ()":
                    continue
                # If not already present in audio_devices
                if not any(name.lower() in exist or exist in name.lower() for exist in existing_audio_names):
                    audio_devices.append({"name": name, "alternative_name": ""})
                    existing_audio_names.add(name.lower())
    except Exception as e:
        pass

    result = {
        "audio_devices": audio_devices,
        "video_devices": video_devices,
    }
    if probe_ok and (audio_devices or video_devices):
        with _CACHED_DEVICES_LOCK:
            _CACHED_DEVICES = result
    return {
        "audio_devices": [dict(d) for d in audio_devices],
        "video_devices": [dict(d) for d in video_devices],
    }


def detect_camera_holders(exclude_self: bool = True) -> List[str]:
    """
    Queries Windows 10/11 CapabilityAccessManager registry (zero admin rights, ~1ms)
    to find applications currently holding the webcam (`LastUsedTimeStart > 0` and `LastUsedTimeStop == 0`).
    Returns clean app display names such as `['ailyn.exe']` or `['WindowsCamera']`.
    """
    if os.name != "nt":
        return []
    holders: List[str] = []
    seen = set()
    try:
        import winreg
        self_exe = os.path.basename(sys.executable or "").lower()
        base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"
        for sub in ("", r"\NonPackaged"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + sub) as k:
                    i = 0
                    while True:
                        try:
                            name = winreg.EnumKey(k, i)
                            i += 1
                        except OSError:
                            break
                        if name == "NonPackaged":
                            continue
                        try:
                            with winreg.OpenKey(k, name) as ak:
                                start, _ = winreg.QueryValueEx(ak, "LastUsedTimeStart")
                                stop, _ = winreg.QueryValueEx(ak, "LastUsedTimeStop")
                                if start and stop == 0:
                                    raw_path = name.replace("#", "\\")
                                    friendly = os.path.basename(raw_path) if "\\" in raw_path else raw_path.split("_")[0]
                                    friendly_low = friendly.lower()
                                    if exclude_self and self_exe and friendly_low == self_exe:
                                        continue
                                    if friendly and friendly_low not in seen:
                                        seen.add(friendly_low)
                                        holders.append(friendly)
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass
    return holders


def _probe_cap_frame(cap, max_reads: int = 3) -> bool:
    """Verifies a VideoCapture handle actually delivers a non-empty frame (not a dead DirectShow lock)."""
    if cap is None or not cap.isOpened():
        return False
    for _ in range(max_reads):
        try:
            ret, frame = cap.read()
            if ret and frame is not None and getattr(frame, "size", 0) > 0:
                return True
        except Exception:
            break
        time.sleep(0.03)
    return False


def _open_camera_fast(device_index: int = 0):
    """
    Opens USB camera reliably across DirectShow & Windows 11 Media Foundation (FrameServer):
    1. CAP_DSHOW + MJPG 1280x720 (fastest ~0.75s, full 1280x480 dual-lens when free)
    2. CAP_DSHOW default
    3. CAP_MSMF (Windows 11 FrameServer shared-access fallback — works even while another app holds camera!)
    Every candidate is verified with a real frame read so locked/dead handles never slip through.
    """
    import cv2

    candidates = [
        (
            "DSHOW_MJPG",
            lambda: cv2.VideoCapture(
                device_index,
                cv2.CAP_DSHOW,
                [
                    cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"),
                    cv2.CAP_PROP_FRAME_WIDTH, 1280,
                    cv2.CAP_PROP_FRAME_HEIGHT, 720,
                ],
            ),
            False,
        ),
        (
            "DSHOW_DEF",
            lambda: cv2.VideoCapture(device_index, cv2.CAP_DSHOW),
            False,
        ),
        (
            "MSMF_SHARED",
            lambda: cv2.VideoCapture(device_index, cv2.CAP_MSMF),
            True,
        ),
    ]

    for label, opener, is_msmf in candidates:
        cap = None
        try:
            cap = opener()
            if is_msmf and cap is not None and cap.isOpened():
                # Request full dual-lens resolution when available; harmless if FrameServer locks shared res
                try:
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                except Exception:
                    pass
            if _probe_cap_frame(cap, max_reads=3):
                if label != "DSHOW_MJPG":
                    print(f"[Recorder] Camera {device_index} opened via fallback backend: {label}")
                return cap
        except Exception:
            pass
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
    return cv2.VideoCapture()


def prewarm_camera(device_index: int = 0, silent_retry: bool = False) -> None:
    """Pre-opens camera in a background thread (e.g. while StartDialog is shown) for 0ms start."""
    global _PREWARM_EPOCH, _PREWARM_THREAD, _PREWARM_TARGET_IDX, _PREWARM_FAILED_IDX, _PREWARM_RETRYING_IDX

    device_index = int(device_index)
    with _PREWARMED_LOCK:
        if device_index in _ACTIVE_RECORDER_DEVS:
            return
        if _PREWARMED_CAP is not None and _PREWARMED_CAP.isOpened() and _PREWARMED_DEV_IDX == device_index:
            _PREWARM_FAILED_IDX = None
            _PREWARM_RETRYING_IDX = None
            return
        if (
            _PREWARM_THREAD is not None
            and _PREWARM_THREAD.is_alive()
            and _PREWARM_TARGET_IDX == device_index
        ):
            return
        _PREWARM_EPOCH += 1
        my_epoch = _PREWARM_EPOCH
        _PREWARM_TARGET_IDX = device_index
        if silent_retry:
            _PREWARM_RETRYING_IDX = device_index
        else:
            _PREWARM_RETRYING_IDX = None
            if _PREWARM_FAILED_IDX == device_index:
                _PREWARM_FAILED_IDX = None

    def _task():
        global _PREWARMED_CAP, _PREWARMED_DEV_IDX, _PREWARM_FAILED_IDX, _PREWARM_FAILED_AT, _PREWARM_RETRYING_IDX, _PREWARM_READ_FAILS
        list_devices(refresh=False)
        with _PREWARMED_LOCK:
            if my_epoch != _PREWARM_EPOCH or device_index in _ACTIVE_RECORDER_DEVS:
                return
            if _PREWARMED_CAP is not None and _PREWARMED_CAP.isOpened() and _PREWARMED_DEV_IDX == device_index:
                return
            if _PREWARMED_CAP is not None:
                try:
                    _PREWARMED_CAP.release()
                except Exception:
                    pass
                _PREWARMED_CAP = None
        # Open camera outside _PREWARMED_LOCK so shutdown/cancel is never blocked
        cap = _open_camera_fast(device_index)
        if cap is not None and cap.isOpened():
            ret, _ = cap.read()  # Prime first frame in driver buffer
            with _PREWARMED_LOCK:
                if my_epoch == _PREWARM_EPOCH and _PREWARMED_CAP is None and device_index not in _ACTIVE_RECORDER_DEVS:
                    _PREWARMED_CAP = cap
                    _PREWARMED_DEV_IDX = device_index
                    _PREWARM_FAILED_IDX = None
                    _PREWARM_RETRYING_IDX = None
                    _PREWARM_READ_FAILS = 0
                else:
                    try:
                        cap.release()
                    except Exception:
                        pass
        else:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            with _PREWARMED_LOCK:
                if my_epoch == _PREWARM_EPOCH:
                    _PREWARM_FAILED_IDX = device_index
                    _PREWARM_FAILED_AT = time.monotonic()
                    _PREWARM_RETRYING_IDX = None

    t = threading.Thread(target=_task, daemon=True)
    with _PREWARMED_LOCK:
        _PREWARM_THREAD = t
    t.start()


def read_prewarmed_frame(device_index: int = 0) -> Tuple[Optional[np.ndarray], str]:
    """
    Thread-safely reads a single BGR frame from the pre-warmed camera handle for live pre-flight preview.
    Returns (frame_bgr, status) where status is 'ready', 'opening', 'in_use', or 'unavailable'.
    Auto-retries silently every `_PREWARM_RETRY_INTERVAL_SEC` after failure without flickering the UI.
    """
    global _PREWARMED_CAP, _PREWARM_FAILED_IDX, _PREWARM_FAILED_AT, _PREWARM_RETRYING_IDX, _PREWARM_READ_FAILS
    device_index = int(device_index)
    need_prewarm = False
    silent_retry = False
    dead_cap = None

    with _PREWARMED_LOCK:
        if device_index in _ACTIVE_RECORDER_DEVS:
            return None, "in_use"
        if _PREWARMED_CAP is not None and _PREWARMED_CAP.isOpened() and _PREWARMED_DEV_IDX == device_index:
            try:
                ret, frame = _PREWARMED_CAP.read()
            except Exception:
                ret, frame = False, None
            if ret and frame is not None:
                _PREWARM_READ_FAILS = 0
                return frame, "ready"
            _PREWARM_READ_FAILS += 1
            if _PREWARM_READ_FAILS >= 15:
                dead_cap = _PREWARMED_CAP
                _PREWARMED_CAP = None
                _PREWARM_FAILED_IDX = device_index
                _PREWARM_FAILED_AT = time.monotonic()
                _PREWARM_READ_FAILS = 0
            else:
                return None, "opening"
        elif _PREWARM_FAILED_IDX == device_index:
            in_flight = (
                _PREWARM_THREAD is not None
                and _PREWARM_THREAD.is_alive()
                and _PREWARM_TARGET_IDX == device_index
            )
            if not in_flight and (time.monotonic() - _PREWARM_FAILED_AT) >= _PREWARM_RETRY_INTERVAL_SEC:
                _PREWARM_FAILED_AT = time.monotonic()
                need_prewarm = True
                silent_retry = True
            else:
                return None, "unavailable"
        else:
            in_flight = (
                _PREWARM_THREAD is not None
                and _PREWARM_THREAD.is_alive()
                and _PREWARM_TARGET_IDX == device_index
            )
            if in_flight and _PREWARM_RETRYING_IDX == device_index:
                return None, "unavailable"
            need_prewarm = not in_flight

    if dead_cap is not None:
        try:
            dead_cap.release()
        except Exception:
            pass
        return None, "unavailable"

    if need_prewarm:
        prewarm_camera(device_index, silent_retry=silent_retry)
        if silent_retry:
            return None, "unavailable"
    return None, "opening"


def process_camera_preview_frame(
    raw_frame: np.ndarray,
    camera_view: str = "both",
    unmirror: bool = True,
) -> np.ndarray:
    """Applies dual-sensor crop and optional horizontal un-mirroring to a raw BGR frame."""
    import cv2

    h, w = raw_frame.shape[:2]
    is_dual_sensor = w >= int(h * 2.2)

    if is_dual_sensor:
        half_w = w // 2
        left_cam = raw_frame[:, :half_w]
        right_cam = raw_frame[:, half_w:]
        if unmirror:
            left_cam = cv2.flip(left_cam, 1)
            right_cam = cv2.flip(right_cam, 1)
        if camera_view == "cam1":
            return left_cam
        if camera_view == "cam2":
            return right_cam
        return np.hstack([left_cam, right_cam])

    return cv2.flip(raw_frame, 1) if unmirror else raw_frame


def release_prewarmed_camera(blocking: bool = False) -> None:
    """Releases any unused pre-warmed camera handle (synchronously on shutdown if blocking=True)."""
    global _PREWARM_EPOCH, _PREWARMED_CAP, _PREWARM_TARGET_IDX, _PREWARM_FAILED_IDX, _PREWARM_RETRYING_IDX, _PREWARM_READ_FAILS
    with _PREWARMED_LOCK:
        _PREWARM_EPOCH += 1
        _PREWARM_TARGET_IDX = None
        _PREWARM_FAILED_IDX = None
        _PREWARM_RETRYING_IDX = None
        _PREWARM_READ_FAILS = 0
        prewarm_thread = _PREWARM_THREAD
        cap_to_release = _PREWARMED_CAP
        _PREWARMED_CAP = None

    def _release_cap(cap_obj):
        if cap_obj is not None:
            try:
                cap_obj.release()
            except Exception:
                pass

    if blocking:
        _release_cap(cap_to_release)
        if prewarm_thread is not None and prewarm_thread.is_alive() and prewarm_thread is not threading.current_thread():
            prewarm_thread.join(timeout=3.0)
        with _PREWARMED_LOCK:
            late_cap = _PREWARMED_CAP
            _PREWARMED_CAP = None
        _release_cap(late_cap)
    elif cap_to_release is not None:
        threading.Thread(target=_release_cap, args=(cap_to_release,), daemon=True).start()


def resolve_default_devices(
    audio_device: Optional[str] = None,
    video_device: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    devices = list_devices()
    if not audio_device and devices["audio_devices"]:
        audio_device = devices["audio_devices"][0]["name"]
    if not video_device and devices["video_devices"]:
        video_device = devices["video_devices"][0]["name"]
    return audio_device, video_device


class RealtimeAudioStreamer:
    """
    Low-latency 16kHz mono PCM audio streamer supporting:
    1. Microphone via FFmpeg DirectShow pipe
    2. Windows WASAPI System Audio Loopback via pyaudiowpatch (callback mode, any sample rate/ch -> 16kHz mono)
    3. Single 100ms synchronized mixer tick with speaker echo ducking (150-200ms hang time)
       and lockstep writing of raw_audio.wav + raw_audio_mic.wav + raw_audio_sys.wav.
    """

    def __init__(
        self,
        output_wav: Path,
        audio_device: Optional[str] = None,
        enable_mic: bool = True,
        enable_system_audio: bool = False,
    ):
        self.output_wav = Path(output_wav)
        self.audio_device = audio_device
        self.enable_mic = bool(enable_mic)
        self.enable_system_audio = bool(enable_system_audio)
        self.mic_wav: Optional[Path] = self.output_wav.parent / "raw_audio_mic.wav"
        self.sys_wav: Optional[Path] = self.output_wav.parent / "raw_audio_sys.wav"

        self.proc: Optional[subprocess.Popen] = None
        self.is_recording = False
        self.is_paused = False
        self._thread: Optional[threading.Thread] = None
        self._mic_reader_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._buf_lock = threading.Lock()
        self._mic_buf = np.zeros(0, dtype=np.float32)
        self._sys_buf = np.zeros(0, dtype=np.float32)
        self._sys_resample_tail = np.zeros(0, dtype=np.float32)
        self._sys_decim_phase: int = 0
        self._sys_frac_phase: float = 0.0
        self._pa = None
        self._lb_stream = None
        self._lb_active = False

        self._written_samples: int = 0
        self._latest_track_rms: Dict[str, float] = {
            "mic_rms": 0.0,
            "sys_rms": 0.0,
            "has_mic": 0.0,
            "has_sys": 0.0,
        }

        self.on_volume_level: Optional[Callable[[float], None]] = None
        self.on_pcm_chunk: Optional[Callable[[np.ndarray], None]] = None
        self.on_pcm_chunk_with_meta: Optional[Callable[[np.ndarray, Dict[str, object]], None]] = None
        self.current_volume = 0.0

    def get_elapsed_sec(self) -> float:
        """Pause-aware audio timeline elapsed seconds matching written 16kHz WAV samples."""
        return float(self._written_samples) / 16000.0

    def get_latest_track_rms(self) -> Dict[str, float]:
        """Thread-safe snapshot of the most recent 100ms chunk track RMS levels."""
        with self._buf_lock:
            return dict(self._latest_track_rms)

    def set_paused(self, paused: bool) -> None:
        self.is_paused = bool(paused)
        if self.is_paused:
            with self._buf_lock:
                self._mic_buf = np.zeros(0, dtype=np.float32)
                self._sys_buf = np.zeros(0, dtype=np.float32)
                self._sys_resample_tail = np.zeros(0, dtype=np.float32)
                self._sys_decim_phase = 0
                self._sys_frac_phase = 0.0
            self.current_volume = 0.0
            if self.on_volume_level:
                try:
                    self.on_volume_level(0.0)
                except Exception:
                    pass

    _LPF_KERNEL_CACHE: Dict[int, np.ndarray] = {}

    @classmethod
    def _get_lpf_kernel(cls, src_sr: int, numtaps: int = 33) -> np.ndarray:
        """Cached Kaiser-windowed sinc anti-aliasing low-pass FIR kernel (<7.2kHz cutoff)."""
        key = int(src_sr)
        kern = cls._LPF_KERNEL_CACHE.get(key)
        if kern is not None:
            return kern
        cutoff_hz = min(7200.0, 0.45 * float(src_sr))
        fc = cutoff_hz / float(src_sr)  # normalized cycles/sample (0..0.5)
        n = np.arange(numtaps, dtype=np.float64) - (numtaps - 1) / 2.0
        h = 2.0 * fc * np.sinc(2.0 * fc * n)
        w = np.kaiser(numtaps, beta=5.0)
        h = h * w
        h_sum = float(np.sum(h))
        if abs(h_sum) > 1e-9:
            h = h / h_sum
        kern = h.astype(np.float32)
        cls._LPF_KERNEL_CACHE[key] = kern
        return kern

    @staticmethod
    def _resample_to_16k(samples: np.ndarray, src_sr: int) -> np.ndarray:
        """Anti-aliased resampling to 16kHz float32 (uses scipy.signal.resample_poly if available, else Kaiser FIR LPF)."""
        if src_sr == 16000 or len(samples) == 0:
            return samples.astype(np.float32, copy=False)
        samples_f = samples.astype(np.float32, copy=False)
        try:
            from math import gcd
            from scipy.signal import resample_poly
            g = gcd(16000, int(src_sr))
            return resample_poly(samples_f, 16000 // g, int(src_sr) // g).astype(np.float32, copy=False)
        except Exception:
            pass
        if src_sr > 16000:
            kern = RealtimeAudioStreamer._get_lpf_kernel(src_sr, numtaps=33)
            pad_len = len(kern) // 2
            if len(samples_f) > 1:
                padded = np.pad(samples_f, (pad_len, pad_len), mode="edge")
                filtered = np.convolve(padded, kern, mode="valid").astype(np.float32, copy=False)
            else:
                filtered = samples_f
            if src_sr % 16000 == 0:
                factor = src_sr // 16000
                return filtered[::factor].astype(np.float32, copy=False)
        else:
            filtered = samples_f
        n_out = max(1, int(round(len(filtered) * 16000.0 / float(src_sr))))
        x_old = np.arange(len(filtered), dtype=np.float64)
        step = float(src_sr) / 16000.0
        x_new = np.arange(n_out, dtype=np.float64) * step
        x_new = np.clip(x_new, 0.0, max(0.0, float(len(filtered) - 1)))
        return np.interp(x_new, x_old, filtered).astype(np.float32)

    def _resample_sys_stream_chunk(self, pcm: np.ndarray, src_sr: int) -> np.ndarray:
        """Stateful anti-aliased streaming resampler for WASAPI callbacks with seamless cross-block edges."""
        if src_sr == 16000 or len(pcm) == 0:
            return pcm.astype(np.float32, copy=False)
        pcm_f = pcm.astype(np.float32, copy=False)
        if src_sr > 16000:
            kern = self._get_lpf_kernel(src_sr, numtaps=33)
            tail_n = len(kern) - 1
            if len(self._sys_resample_tail) == tail_n:
                ext = np.concatenate([self._sys_resample_tail, pcm_f])
            else:
                ext = np.pad(pcm_f, (tail_n, 0), mode="edge")
            if len(ext) >= tail_n:
                self._sys_resample_tail = ext[-tail_n:].copy()
            filtered = np.convolve(ext, kern, mode="valid").astype(np.float32, copy=False)
            if src_sr % 16000 == 0:
                factor = src_sr // 16000
                start_idx = self._sys_decim_phase
                out = filtered[start_idx::factor]
                n_filt = len(filtered)
                if n_filt > start_idx:
                    rem = (n_filt - start_idx) % factor
                    self._sys_decim_phase = (factor - rem) % factor
                else:
                    self._sys_decim_phase = start_idx - n_filt
                return out.astype(np.float32, copy=False)
        else:
            filtered = pcm_f

        # Non-integer rate (e.g. 44100Hz -> 16000Hz): fractional phase accumulator for drift-free continuity
        step = float(src_sr) / 16000.0
        n_filt = len(filtered)
        if n_filt == 0:
            return np.zeros(0, dtype=np.float32)
        pos = self._sys_frac_phase
        if pos >= float(n_filt):
            self._sys_frac_phase = pos - float(n_filt)
            return np.zeros(0, dtype=np.float32)
        n_out = int((float(n_filt) - pos - 1e-9) // step) + 1
        x_new = pos + np.arange(n_out, dtype=np.float64) * step
        self._sys_frac_phase = float(pos + n_out * step - float(n_filt))
        x_old = np.arange(n_filt, dtype=np.float64)
        x_clipped = np.clip(x_new, 0.0, float(n_filt - 1))
        return np.interp(x_clipped, x_old, filtered).astype(np.float32)

    def _start_mic_proc(self) -> None:
        if not self.audio_device:
            devices = list_devices()
            if devices["audio_devices"]:
                self.audio_device = devices["audio_devices"][0]["name"]
            else:
                raise RuntimeError("未检测到可用的麦克风音频设备。")

        cmd = [
            get_ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "warning",
            "-f", "dshow",
            "-rtbufsize", "64M",
            "-audio_buffer_size", "40",
            "-i", f"audio={self.audio_device}",
            "-af", "aresample=16000:async=1",
            "-ar", "16000", "-ac", "1",
            "-flush_packets", "1",
            "-f", "s16le", "-"
        ]
        no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        from meeting_copilot.config import DATA_DIR
        err_log = None
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            err_log = open(DATA_DIR / "audio_ffmpeg.log", "a", encoding="utf-8", errors="replace")
        except Exception:
            err_log = None
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=err_log if err_log is not None else subprocess.DEVNULL,
                bufsize=262144,
                creationflags=no_win,
            )
        finally:
            if err_log is not None:
                try:
                    err_log.close()
                except Exception:
                    pass

    def _start_wasapi_loopback(self) -> bool:
        """Starts pyaudiowpatch WASAPI Loopback capture in callback mode."""
        try:
            import pyaudiowpatch as pyaudio
            pa = pyaudio.PyAudio()
            self._pa = pa
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            def_out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
            loopback = None
            if def_out.get("isLoopbackDevice"):
                loopback = def_out
            else:
                for lb in pa.get_loopback_device_info_generator():
                    if def_out["name"] in lb["name"]:
                        loopback = lb
                        break
            if loopback is None:
                self._close_wasapi_loopback()
                return False

            src_sr = int(loopback["defaultSampleRate"])
            src_ch = max(1, int(loopback["maxInputChannels"]))

            def _lb_cb(in_data, frame_count, time_info, status_flags):
                if not self._stop_event.is_set() and not self.is_paused and in_data:
                    try:
                        pcm = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
                        if src_ch > 1:
                            usable = len(pcm) - (len(pcm) % src_ch)
                            pcm = pcm[:usable].reshape(-1, src_ch).mean(axis=1)
                        resamp = self._resample_sys_stream_chunk(pcm, src_sr)
                        if len(resamp) > 0:
                            with self._buf_lock:
                                self._sys_buf = np.concatenate([self._sys_buf, resamp])
                                # Bounded 250ms jitter buffer cap (never accumulate multi-second drift)
                                if len(self._sys_buf) > 4000:
                                    self._sys_buf = self._sys_buf[-2400:]
                    except Exception:
                        pass
                return (None, pyaudio.paContinue)

            stream = pa.open(
                format=pyaudio.paInt16,
                channels=src_ch,
                rate=src_sr,
                input=True,
                input_device_index=int(loopback["index"]),
                frames_per_buffer=max(256, int(src_sr * 0.04)),
                stream_callback=_lb_cb,
            )
            self._lb_stream = stream
            stream.start_stream()
            self._lb_active = True
            print(f"[Recorder] WASAPI Loopback active: {loopback['name']} ({src_sr}Hz, {src_ch}ch)")
            return True
        except Exception as e:
            print(f"[Recorder] WASAPI Loopback init fallback: {e}")
            self._close_wasapi_loopback()
            return False

    def _close_wasapi_loopback(self) -> None:
        self._lb_active = False
        if self._lb_stream is not None:
            try:
                self._lb_stream.stop_stream()
                self._lb_stream.close()
            except Exception:
                pass
            self._lb_stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    def start(self) -> None:
        if self.is_recording:
            return
        if not self.enable_mic and not self.enable_system_audio:
            raise RuntimeError("麦克风与系统音频均未启用。")
        self.output_wav.parent.mkdir(parents=True, exist_ok=True)
        self._stop_event.clear()
        self._written_samples = 0
        with self._buf_lock:
            self._mic_buf = np.zeros(0, dtype=np.float32)
            self._sys_buf = np.zeros(0, dtype=np.float32)
            self._sys_resample_tail = np.zeros(0, dtype=np.float32)
            self._sys_decim_phase = 0
            self._sys_frac_phase = 0.0
            self._latest_track_rms = {
                "mic_rms": 0.0,
                "sys_rms": 0.0,
                "has_mic": 1.0 if self.enable_mic else 0.0,
                "has_sys": 0.0,
            }

        # Start mic FFmpeg FIRST so DirectShow initialization doesn't put WASAPI loopback 0.3-0.8s ahead
        if self.enable_mic:
            self._start_mic_proc()

        lb_ok = False
        if self.enable_system_audio:
            lb_ok = self._start_wasapi_loopback()
            if not lb_ok and not self.enable_mic:
                raise RuntimeError("未检测到可用的 Windows WASAPI 系统音频回环设备。")

        with self._buf_lock:
            self._latest_track_rms["has_sys"] = 1.0 if lb_ok else 0.0

        self.is_recording = True
        if lb_ok:
            # Synchronized 100ms dual-track mixer (handles both mic+sys and sys-only cleanly)
            if self.enable_mic and self.proc is not None:
                self._mic_reader_thread = threading.Thread(target=self._mic_pipe_reader, daemon=True)
                self._mic_reader_thread.start()
            self._thread = threading.Thread(target=self._dual_mix_worker, daemon=True)
            self._thread.start()
        else:
            # Pure mic legacy direct pipe
            self._thread = threading.Thread(target=self._read_worker, daemon=True)
            self._thread.start()

    def _mic_pipe_reader(self) -> None:
        # 40ms reads (640 int16 samples = 1280 bytes) match -audio_buffer_size 40 for smooth low-jitter delivery
        chunk_bytes = 1280
        pending = b""
        while not self._stop_event.is_set() and self.proc and self.proc.poll() is None:
            raw = self.proc.stdout.read(chunk_bytes)
            if not raw:
                break
            if self.is_paused:
                pending = b""
                continue
            buf = pending + raw
            usable = len(buf) - (len(buf) % 2)
            pending = buf[usable:]
            pcm = buf[:usable]
            if not pcm:
                continue
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            with self._buf_lock:
                self._mic_buf = np.concatenate([self._mic_buf, samples])
                # Bounded 250ms jitter buffer cap (never accumulate multi-second drift)
                if len(self._mic_buf) > 4000:
                    self._mic_buf = self._mic_buf[-2400:]

    @staticmethod
    def _soft_limit(samples: np.ndarray, knee: float = 0.92, ceiling: float = 0.96) -> np.ndarray:
        """Transparent linear pass below knee, smooth tanh soft-clip above knee (avoids hard-clip harmonics)."""
        if len(samples) == 0:
            return samples
        pk = float(np.max(np.abs(samples)))
        if pk <= knee:
            return samples.astype(np.float32, copy=False)
        return (np.tanh(samples / ceiling) * ceiling).astype(np.float32)

    def _dual_mix_worker(self) -> None:
        """
        Single 100ms (1600 samples @ 16kHz) synchronized mixer loop:
        - Aligns mic & WASAPI loopback start before first tick and maintains bounded <=250ms jitter buffers
        - Applies smooth ramped conservative echo ducking (200ms hang) + soft limiter on raw_audio.wav
        - Writes equal-length, time-aligned 16kHz mono int16 WAVs:
          raw_audio.wav + raw_audio_mic.wav (pure unducked mic) + raw_audio_sys.wav (pure digital loopback)
        """
        wf_mix = wave.open(str(self.output_wav), "wb")
        wf_mix.setnchannels(1); wf_mix.setsampwidth(2); wf_mix.setframerate(16000)

        wf_sys = wave.open(str(self.sys_wav), "wb")
        wf_sys.setnchannels(1); wf_sys.setsampwidth(2); wf_sys.setframerate(16000)

        wf_mic = None
        if self.enable_mic and self.mic_wav is not None:
            wf_mic = wave.open(str(self.mic_wav), "wb")
            wf_mic.setnchannels(1); wf_mic.setsampwidth(2); wf_mic.setframerate(16000)

        TICK_SAMPLES = 1600  # 100ms @ 16kHz
        TICK_SEC = 0.10
        FADE_SAMPLES = 64    # 4ms anti-click taper on underrun edges
        duck_hang_ticks = 0
        prev_mic_gain = 1.0

        # Synchronize start: wait briefly for FFmpeg mic stream to emit its first bytes,
        # then flush pre-start buffers so t=0 aligns cleanly across mic & sys tracks.
        if self.enable_mic:
            prime_deadline = time.perf_counter() + 0.65
            while not self._stop_event.is_set() and time.perf_counter() < prime_deadline:
                with self._buf_lock:
                    if len(self._mic_buf) >= 640:
                        break
                self._stop_event.wait(timeout=0.015)
        with self._buf_lock:
            if len(self._mic_buf) > TICK_SAMPLES:
                self._mic_buf = self._mic_buf[-TICK_SAMPLES:]
            if len(self._sys_buf) > TICK_SAMPLES:
                self._sys_buf = self._sys_buf[-TICK_SAMPLES:]

        next_tick = time.perf_counter() + TICK_SEC

        try:
            while not self._stop_event.is_set():
                now = time.perf_counter()
                sleep_s = next_tick - now
                if sleep_s > 0.002:
                    self._stop_event.wait(timeout=sleep_s)
                    if self._stop_event.is_set():
                        break
                next_tick += TICK_SEC
                if time.perf_counter() - next_tick > 0.5:
                    next_tick = time.perf_counter() + TICK_SEC

                if self.is_paused:
                    prev_mic_gain = 1.0
                    duck_hang_ticks = 0
                    continue

                # Brief jitter grace (<=20ms) if mic buffer is slightly short of 1600 samples,
                # eliminating periodic zero-pad holes when a 40ms dshow burst arrives a few ms late.
                if self.enable_mic:
                    grace_deadline = time.perf_counter() + 0.020
                    while not self._stop_event.is_set() and time.perf_counter() < grace_deadline:
                        with self._buf_lock:
                            if len(self._mic_buf) >= TICK_SAMPLES:
                                break
                        self._stop_event.wait(timeout=0.005)

                with self._buf_lock:
                    if len(self._sys_buf) >= TICK_SAMPLES:
                        sys_chunk = self._sys_buf[:TICK_SAMPLES]
                        self._sys_buf = self._sys_buf[TICK_SAMPLES:]
                        # Keep sys jitter buffer tight (<=150ms surplus)
                        if len(self._sys_buf) > 2400:
                            self._sys_buf = self._sys_buf[-1600:]
                    elif len(self._sys_buf) > 0:
                        part = self._sys_buf
                        if len(part) >= FADE_SAMPLES:
                            part = part.copy()
                            part[-FADE_SAMPLES:] *= np.linspace(1.0, 0.0, FADE_SAMPLES, dtype=np.float32)
                        sys_chunk = np.pad(part, (0, TICK_SAMPLES - len(part)))
                        self._sys_buf = np.zeros(0, dtype=np.float32)
                    else:
                        sys_chunk = np.zeros(TICK_SAMPLES, dtype=np.float32)

                    if self.enable_mic:
                        if len(self._mic_buf) >= TICK_SAMPLES:
                            mic_chunk = self._mic_buf[:TICK_SAMPLES]
                            self._mic_buf = self._mic_buf[TICK_SAMPLES:]
                            # Keep mic jitter buffer tight (<=150ms surplus) to prevent drift ratchet
                            if len(self._mic_buf) > 2400:
                                self._mic_buf = self._mic_buf[-1600:]
                        elif len(self._mic_buf) > 0:
                            part = self._mic_buf
                            if len(part) >= FADE_SAMPLES:
                                part = part.copy()
                                part[-FADE_SAMPLES:] *= np.linspace(1.0, 0.0, FADE_SAMPLES, dtype=np.float32)
                            mic_chunk = np.pad(part, (0, TICK_SAMPLES - len(part)))
                            self._mic_buf = np.zeros(0, dtype=np.float32)
                        else:
                            mic_chunk = np.zeros(TICK_SAMPLES, dtype=np.float32)
                    else:
                        mic_chunk = np.zeros(TICK_SAMPLES, dtype=np.float32)

                sys_rms = float(np.sqrt(np.mean(sys_chunk ** 2)))
                mic_rms = float(np.sqrt(np.mean(mic_chunk ** 2)))

                # Smooth conservative echo ducking (200ms hang) for mixed stream ONLY:
                # Preserves near-field local barge-in speech (>=0.035 or >=1.15*sys_rms) while suppressing lower bleed.
                target_mic_gain = 1.0
                if self.enable_mic:
                    if sys_rms >= 0.015 and mic_rms < max(0.035, sys_rms * 1.15):
                        duck_hang_ticks = 3  # active tick + 2 full 100ms hang ticks = 200ms tail suppression
                    elif duck_hang_ticks > 0:
                        duck_hang_ticks -= 1
                    if duck_hang_ticks > 0:
                        target_mic_gain = 0.30

                if abs(target_mic_gain - prev_mic_gain) > 1e-4:
                    gain_curve = np.linspace(prev_mic_gain, target_mic_gain, TICK_SAMPLES, dtype=np.float32)
                else:
                    gain_curve = target_mic_gain
                prev_mic_gain = target_mic_gain

                mixed = self._soft_limit(mic_chunk * gain_curve + sys_chunk)
                sys_clean = self._soft_limit(sys_chunk)
                mic_clean = self._soft_limit(mic_chunk)

                wf_mix.writeframes((mixed * 32767.0).astype(np.int16).tobytes())
                wf_sys.writeframes((sys_clean * 32767.0).astype(np.int16).tobytes())
                if wf_mic is not None:
                    wf_mic.writeframes((mic_clean * 32767.0).astype(np.int16).tobytes())
                self._written_samples += TICK_SAMPLES

                with self._buf_lock:
                    self._latest_track_rms = {
                        "mic_rms": mic_rms,
                        "sys_rms": sys_rms,
                        "has_mic": 1.0 if self.enable_mic else 0.0,
                        "has_sys": 1.0,
                    }

                rms = float(np.sqrt(np.mean(mixed ** 2)))
                vol = min(1.0, rms * 14.0)
                self.current_volume = vol
                if self.on_volume_level:
                    try:
                        self.on_volume_level(vol)
                    except Exception:
                        pass
                if self.on_pcm_chunk_with_meta:
                    try:
                        self.on_pcm_chunk_with_meta(
                            mixed,
                            {
                                "mic_rms": mic_rms,
                                "sys_rms": sys_rms,
                                "has_mic": bool(self.enable_mic),
                                "has_sys": True,
                                "mic_chunk": mic_clean,
                                "sys_chunk": sys_clean,
                            },
                        )
                    except Exception:
                        pass
                elif self.on_pcm_chunk:
                    try:
                        self.on_pcm_chunk(mixed)
                    except Exception:
                        pass
        finally:
            for wf in (wf_mix, wf_sys, wf_mic):
                if wf is not None:
                    try:
                        wf.close()
                    except Exception:
                        pass
            self.is_recording = False

    def _read_worker(self) -> None:
        wf = wave.open(str(self.output_wav), "wb")
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)

        chunk_bytes = 3200
        pending = b""
        try:
            while not self._stop_event.is_set() and self.proc and self.proc.poll() is None:
                raw = self.proc.stdout.read(chunk_bytes)
                if not raw:
                    break

                if self.is_paused:
                    pending = b""
                    continue

                buf = pending + raw
                usable = len(buf) - (len(buf) % 2)
                pending = buf[usable:]
                pcm = buf[:usable]
                if not pcm:
                    continue

                wf.writeframes(pcm)

                samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                if len(samples) > 0:
                    self._written_samples += len(samples)
                    rms = float(np.sqrt(np.mean(samples ** 2)))
                    with self._buf_lock:
                        self._latest_track_rms = {
                            "mic_rms": rms,
                            "sys_rms": 0.0,
                            "has_mic": 1.0,
                            "has_sys": 0.0,
                        }
                    vol = min(1.0, rms * 14.0)
                    self.current_volume = vol

                    if self.on_volume_level:
                        try:
                            self.on_volume_level(vol)
                        except Exception:
                            pass

                    if self.on_pcm_chunk_with_meta:
                        try:
                            self.on_pcm_chunk_with_meta(
                                samples,
                                {
                                    "mic_rms": rms,
                                    "sys_rms": 0.0,
                                    "has_mic": True,
                                    "has_sys": False,
                                    "mic_chunk": samples,
                                    "sys_chunk": None,
                                },
                            )
                        except Exception:
                            pass
                    elif self.on_pcm_chunk:
                        try:
                            self.on_pcm_chunk(samples)
                        except Exception:
                            pass
            if not self._stop_event.is_set() and self.proc and self.proc.poll() not in (None, 0):
                print(f"[Recorder] Audio ffmpeg exited unexpectedly with code {self.proc.returncode}")
        finally:
            try:
                wf.close()
            except Exception:
                pass
            self.is_recording = False

    def stop(self) -> bool:
        self._stop_event.set()
        self._close_wasapi_loopback()
        proc = self.proc
        self.proc = None
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        if self._mic_reader_thread:
            self._mic_reader_thread.join(timeout=1.5)
        if self._thread:
            self._thread.join(timeout=2.5)
        self.is_recording = False
        return self.output_wav.exists() and self.output_wav.stat().st_size > 0


class VideoRecorderCV:
    """
    Zero-Lag Camera Capture supporting:
    - Dual-Camera side-by-side sensors (1280x480 -> "both" 双摄像头同屏, "cam1" 摄像头1, "cam2" 摄像头2)
    - Multi-device switching (device_index 0, 1, ...)
    - Automatic horizontal un-mirroring (unmirror=True by default) so text on phones/whiteboards reads normally
    """

    def __init__(
        self,
        output_mp4: Path,
        device_index: int = 0,
        fps: int = 24,
        camera_view: str = "both",
        unmirror: bool = True,
        record_to_file: bool = True,
    ):
        self.output_mp4 = Path(output_mp4)
        self.device_index = int(device_index)
        self.fps = fps
        self.camera_view = camera_view if camera_view in ("both", "cam1", "cam2") else "both"
        self.unmirror = bool(unmirror)
        self.record_to_file = bool(record_to_file)

        self.is_recording = False
        self.is_paused = False
        self._state_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self.on_preview_frame: Optional[Callable[[np.ndarray], None]] = None
        self.on_camera_error: Optional[Callable[[str], None]] = None
        self.latest_frame: Optional[np.ndarray] = None

        self.width = 1280
        self.height = 480

    def set_paused(self, paused: bool) -> None:
        with self._state_lock:
            self.is_paused = bool(paused)

    def set_camera_view(self, view_mode: str) -> None:
        """Dynamically switches between 'both' (双摄同显), 'cam1' (摄像头1), 'cam2' (摄像头2)."""
        if view_mode in ("both", "cam1", "cam2"):
            with self._state_lock:
                self.camera_view = view_mode

    def cycle_camera_view(self) -> str:
        """Cycles view mode: both -> cam1 -> cam2 -> both, returning the new mode."""
        order = ["both", "cam1", "cam2"]
        with self._state_lock:
            idx = (order.index(self.camera_view) + 1) % len(order) if self.camera_view in order else 0
            self.camera_view = order[idx]
            return self.camera_view

    def toggle_mirror(self) -> bool:
        """Toggles horizontal mirror flip and returns new unmirror state."""
        with self._state_lock:
            self.unmirror = not self.unmirror
            return self.unmirror

    def get_latest_frame(self) -> Optional[np.ndarray]:
        with self._state_lock:
            return None if self.latest_frame is None else self.latest_frame.copy()

    def start(self) -> None:
        self.output_mp4.parent.mkdir(parents=True, exist_ok=True)
        with self._state_lock:
            self.is_paused = False
            self.latest_frame = None
        self.is_recording = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _process_raw_frame(self, raw_frame: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Un-mirrors each sensor lens (so text is never backwards) and returns:
        (full_recording_frame, selected_preview_bgr)
        """
        import cv2
        with self._state_lock:
            view_mode = self.camera_view
            unmirror = self.unmirror

        h, w = raw_frame.shape[:2]
        is_dual_sensor = w >= int(h * 2.2)

        if is_dual_sensor:
            half_w = w // 2
            left_cam = raw_frame[:, :half_w]
            right_cam = raw_frame[:, half_w:]
            if unmirror:
                left_cam = cv2.flip(left_cam, 1)
                right_cam = cv2.flip(right_cam, 1)
            full_frame = np.hstack([left_cam, right_cam])

            if view_mode == "cam1":
                view_bgr = left_cam
            elif view_mode == "cam2":
                view_bgr = right_cam
            else:
                view_bgr = full_frame
            return full_frame, view_bgr
        else:
            frame = cv2.flip(raw_frame, 1) if unmirror else raw_frame
            return frame, frame

    @staticmethod
    def _make_preview_rgb(view_bgr: np.ndarray) -> np.ndarray:
        import cv2
        vh, vw = view_bgr.shape[:2]
        if vw >= int(vh * 2.2):
            # Dual-camera side-by-side (e.g. 1280x480 -> 768x288 preview)
            resized = cv2.resize(view_bgr, (768, 288), interpolation=cv2.INTER_AREA)
        else:
            # Single lens (e.g. 640x480 -> 640x360 or 480x360 preview)
            resized = cv2.resize(view_bgr, (640, 360), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).copy()

    def _worker(self) -> None:
        import cv2
        global _PREWARMED_CAP, _PREWARMED_DEV_IDX, _PREWARM_READ_FAILS

        # If a prewarm thread is currently opening this exact camera device, wait for it
        # to finish so we receive its handle cleanly instead of colliding on DirectShow.
        pending_prewarm = None
        with _PREWARMED_LOCK:
            if (
                _PREWARMED_CAP is None
                and _PREWARM_THREAD is not None
                and _PREWARM_THREAD.is_alive()
                and _PREWARM_TARGET_IDX == self.device_index
            ):
                pending_prewarm = _PREWARM_THREAD
        if pending_prewarm is not None:
            pending_prewarm.join(timeout=4.2)
            if self._stop_event.is_set():
                self.is_recording = False
                return

        cap = None
        with _PREWARMED_LOCK:
            _ACTIVE_RECORDER_DEVS.add(self.device_index)
            if (
                _PREWARMED_CAP is not None
                and _PREWARMED_CAP.isOpened()
                and _PREWARMED_DEV_IDX == self.device_index
            ):
                cap = _PREWARMED_CAP
                _PREWARMED_CAP = None
                _PREWARM_READ_FAILS = 0

        def _format_camera_err_msg() -> str:
            holders = detect_camera_holders()
            try:
                from meeting_copilot.i18n import tr
                if holders:
                    return tr("cam_recording_occupied", apps=", ".join(holders[:2]))
                return tr("cam_recording_unavail")
            except Exception:
                if holders:
                    return f"摄像头正被 {', '.join(holders[:2])} 占用，已保持音频录制并后台自动重连。"
                return "无法开启摄像头（可能被其他程序占用），已保持音频录制并后台自动重连。"

        writer = None
        try:
            if cap is None:
                cap = _open_camera_fast(self.device_index)

            # Resilient startup retries + background hot-reconnect when camera is temporarily held
            notified_err = False
            retry_waits = (0.8, 1.5, 4.0)
            attempt = 0
            while (cap is None or not cap.isOpened()) and not self._stop_event.is_set():
                if attempt >= 2 and not notified_err:
                    notified_err = True
                    err_msg = _format_camera_err_msg()
                    print(f"[Recorder] {err_msg}")
                    if self.on_camera_error:
                        try:
                            self.on_camera_error(err_msg)
                        except Exception:
                            pass
                wait_s = retry_waits[min(attempt, len(retry_waits) - 1)]
                attempt += 1
                if self._stop_event.wait(wait_s):
                    return
                cap = _open_camera_fast(self.device_index)

            if cap is None or not cap.isOpened() or self._stop_event.is_set():
                return

            ret, first_raw = cap.read()
            if ret and first_raw is not None:
                full_first, view_first = self._process_raw_frame(first_raw)
                actual_h, actual_w = full_first.shape[:2]
                self.width, self.height = actual_w, actual_h
                with self._state_lock:
                    self.latest_frame = view_first
                if self.on_preview_frame:
                    try:
                        self.on_preview_frame(self._make_preview_rgb(view_first))
                    except Exception:
                        pass
            else:
                actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1280
                actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 480
                self.width, self.height = actual_w, actual_h
                full_first = None

            if self.record_to_file:
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(str(self.output_mp4), fourcc, self.fps, (self.width, self.height))
                writer_ok = writer.isOpened()
            else:
                writer = None
                writer_ok = False
            written_frames = 0
            if writer_ok and full_first is not None:
                writer.write(full_first)
                written_frames = 1

            frame_interval = 1.0 / max(1, self.fps)
            active_time = 0.0
            last_tick = time.perf_counter()
            consec_read_fails = 0
            notified_mid_err = False
            while not self._stop_event.is_set():
                t0 = time.perf_counter()
                if cap is None or not cap.isOpened():
                    ret, raw_frame = False, None
                    consec_read_fails = 45
                else:
                    ret, raw_frame = cap.read()
                now_tick = time.perf_counter()
                dt = max(0.0, now_tick - last_tick)
                last_tick = now_tick

                if not ret or raw_frame is None:
                    consec_read_fails += 1
                    if consec_read_fails >= 45:
                        # Camera was preempted or disconnected mid-meeting: clear stale frame & auto-reopen
                        consec_read_fails = 0
                        with self._state_lock:
                            self.latest_frame = None
                        if not notified_mid_err:
                            notified_mid_err = True
                            err_msg = _format_camera_err_msg()
                            print(f"[Recorder] Mid-meeting camera lost: {err_msg}")
                            if self.on_camera_error:
                                try:
                                    self.on_camera_error(err_msg)
                                except Exception:
                                    pass
                        if cap is not None:
                            try:
                                cap.release()
                            except Exception:
                                pass
                            cap = None
                        if self._stop_event.wait(3.5):
                            break
                        cap = _open_camera_fast(self.device_index)
                        if cap is None or not cap.isOpened():
                            if self._stop_event.wait(4.0):
                                break
                    else:
                        time.sleep(0.04)
                    continue
                consec_read_fails = 0
                notified_mid_err = False

                full_frame, view_bgr = self._process_raw_frame(raw_frame)
                with self._state_lock:
                    paused = self.is_paused
                    if not paused:
                        self.latest_frame = view_bgr

                if not paused and writer_ok:
                    write_frame = full_frame
                    if write_frame.shape[1] != self.width or write_frame.shape[0] != self.height:
                        write_frame = cv2.resize(write_frame, (self.width, self.height), interpolation=cv2.INTER_AREA)
                    active_time += dt
                    target_frames = max(1, int(active_time * self.fps) + (1 if full_first is not None else 0))
                    if written_frames < target_frames:
                        to_write = min(5, target_frames - written_frames)
                        for _ in range(to_write):
                            writer.write(write_frame)
                            written_frames += 1

                if self.on_preview_frame:
                    try:
                        self.on_preview_frame(self._make_preview_rgb(view_bgr))
                    except Exception:
                        pass

                elapsed = time.perf_counter() - t0
                rem = frame_interval - elapsed
                if rem > 0.002:
                    time.sleep(rem)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            if writer is not None:
                try:
                    writer.release()
                except Exception:
                    pass
            with _PREWARMED_LOCK:
                _ACTIVE_RECORDER_DEVS.discard(self.device_index)
            self.is_recording = False

    def stop(self) -> bool:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        return self.output_mp4.exists() and self.output_mp4.stat().st_size > 0


def capture_desktop_screen() -> Optional[np.ndarray]:
    """Captures the primary desktop screen as a BGR numpy array."""
    import cv2
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab()
        rgb = np.array(img)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    except Exception:
        pass
    return None


def merge_audio_video(video_path: Path, audio_path: Path, output_path: Path) -> bool:
    """
    Mux video MP4 and audio WAV into a universally playable H.264 + AAC MP4 container.
    Uses LGPL-compliant encoders (Windows Media Foundation h264_mf -> libopenh264 -> copy fallback)
    so exported MP4s play reliably in Chrome/Edge/WeChat/Feishu/Windows Media Player without GPL libx264.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = get_ffmpeg_path()
    no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

    encoder_profiles = [
        ("h264_mf", ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "h264_mf", "-b:v", "2500k", "-pix_fmt", "yuv420p"]),
        ("libopenh264", ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libopenh264", "-b:v", "2500k", "-pix_fmt", "yuv420p"]),
        ("copy", ["-c:v", "copy"]),
    ]

    # Scale FFmpeg timeout dynamically for long meetings (16kHz mono int16 = 32000 B/s)
    try:
        est_audio_sec = max(0.0, float(audio_path.stat().st_size) / 32000.0)
    except Exception:
        est_audio_sec = 0.0
    merge_timeout = max(180, int(est_audio_sec * 0.6) + 60)
    tmp_out = output_path.with_name(f"{output_path.stem}.tmp.mp4")

    last_err = ""
    for label, v_args in encoder_profiles:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except Exception:
            pass
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path.resolve()),
            "-i", str(audio_path.resolve()),
            *v_args,
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(tmp_out.resolve()),
        ]
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=merge_timeout,
                creationflags=no_win,
            )
            if res.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
                os.replace(str(tmp_out), str(output_path))
                return True
            last_err = f"{label} rc={res.returncode}: {(res.stderr or '').strip()[:240]}"
        except Exception as e:
            last_err = f"{label} exc: {e}"
        finally:
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except Exception:
                pass

    print(f"[Recorder] merge_audio_video ffmpeg failed ({last_err})")
    return False
