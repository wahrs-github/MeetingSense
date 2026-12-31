# -*- coding: utf-8 -*-
"""
Dedicated Pure-Local CPU Translation Service (`127.0.0.1:18081`)

Design goals:
- Runs a tiny, translation-specialized GGUF model (default: `HY-MT1.5-1.8B-Q4_K_M.gguf`, ~1.08 GB)
  using MeetingSense's bundled `llama-server.exe` in **CPU-only mode (`-ngl 0`, `-np 2`, `-c 2048`)**.
- Zero GPU/Vulkan contention and zero inference-slot contention with 亿灵 (Ailyn) Hub (`49010`)
  or MeetingSense's main 35B LLM (`18080`).
- Lazy on-demand startup (~1-2s cold start), automatic Windows Job Object cleanup on exit,
  and idle auto-unload so RAM returns to 0 MB when idle.
- Strictly isolated and toggleable via `settings.json` (`use_local_translator`) or
  `MEETINGSENSE_DISABLE_LOCAL_TRANSLATOR=1`.
"""

import atexit
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Tuple

_TRANSLATOR_PORT = int(os.environ.get("MEETINGSENSE_TRANSLATOR_PORT", "18081") or "18081")
_TRANSLATOR_LOCK = threading.Lock()
_TRANSLATOR_PROC: Optional[subprocess.Popen] = None
_TRANSLATOR_STOPPING = False
_TRANSLATOR_MODEL_PATH: Optional[Path] = None
_TRANSLATOR_JOB_HANDLE = None

_TRANSLATOR_ACTIVITY_LOCK = threading.Lock()
_TRANSLATOR_LAST_ACTIVITY = 0.0
_TRANSLATOR_INFLIGHT = 0
_TRANSLATOR_WATCHDOG_STARTED = False
_TRANSLATOR_IDLE_UNLOAD_SEC = 300.0

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen_loopback(req_or_url, timeout: float = 10.0):
    return _LOCAL_OPENER.open(req_or_url, timeout=timeout)


def _assign_job_kill_on_close(pid: int) -> None:
    """Attaches child llama-server PID to a Windows Job Object so exit never leaves orphans."""
    global _TRANSLATOR_JOB_HANDLE
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        if _TRANSLATOR_JOB_HANDLE is None:
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                job,
                9,  # JobObjectExtendedLimitInformation
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                kernel32.CloseHandle(job)
                return
            _TRANSLATOR_JOB_HANDLE = job

        h_proc = kernel32.OpenProcess(0x001F0FFF, False, int(pid))
        if h_proc:
            try:
                kernel32.AssignProcessToJobObject(_TRANSLATOR_JOB_HANDLE, h_proc)
            finally:
                kernel32.CloseHandle(h_proc)
    except Exception:
        pass


def is_local_translator_enabled() -> bool:
    """Returns False if explicitly disabled via env var or settings.json."""
    env_off = os.environ.get("MEETINGSENSE_DISABLE_LOCAL_TRANSLATOR", "").strip().lower()
    if env_off in ("1", "true", "yes", "on"):
        return False
    try:
        from meeting_copilot.config import load_settings
        return bool(load_settings().get("use_local_translator", True))
    except Exception:
        return True


def find_translator_binary_and_model() -> Tuple[Optional[Path], Optional[Path]]:
    """Locates bundled `llama-server.exe` and a lightweight translation GGUF model."""
    from meeting_copilot.config import BASE_DIR

    # 1. Reuse bundled llama-server.exe from models/llm/bin
    exe_candidates = [
        BASE_DIR / "models" / "llm" / "bin" / "llama-server.exe",
        Path.cwd() / "meeting_copilot" / "models" / "llm" / "bin" / "llama-server.exe",
    ]
    server_exe = next((p for p in exe_candidates if p.exists()), None)

    # 2. Locate translator GGUF model
    env_model = os.environ.get("MEETINGSENSE_TRANSLATOR_MODEL", "").strip()
    if env_model:
        mp = Path(env_model)
        if mp.exists():
            return server_exe, mp

    search_dirs = [
        BASE_DIR / "models" / "translator",
        Path.cwd() / "meeting_copilot" / "models" / "translator",
    ]
    ggufs = []
    for d in search_dirs:
        if d.exists():
            for p in d.glob("*.gguf"):
                if p.is_file() and p.stat().st_size > 100 * 1024 * 1024:
                    ggufs.append(p)

    if not ggufs:
        return server_exe, None

    def _rank(p: Path) -> Tuple[int, str]:
        name = p.name.lower()
        if "hy-mt1.5" in name:
            return (0, name)
        if "hy-mt" in name or "hunyuan-mt" in name:
            return (1, name)
        if "qwen2.5-1.5b" in name or "qwen2.5-0.5b" in name:
            return (2, name)
        return (3, name)

    ggufs.sort(key=_rank)
    return server_exe, ggufs[0]


def is_local_translator_available() -> bool:
    """True when enabled and both llama-server.exe and a translator GGUF model are present."""
    if not is_local_translator_enabled():
        return False
    exe, model = find_translator_binary_and_model()
    return bool(exe and model)


def is_local_translator_healthy(timeout: float = 0.4) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{_TRANSLATOR_PORT}/health", method="GET")
        with _urlopen_loopback(req, timeout=timeout) as resp:
            return resp.status in (200, 204)
    except Exception:
        return False


def _touch_activity() -> None:
    global _TRANSLATOR_LAST_ACTIVITY
    with _TRANSLATOR_ACTIVITY_LOCK:
        _TRANSLATOR_LAST_ACTIVITY = time.monotonic()


def _detach_managed_locked() -> Optional[subprocess.Popen]:
    global _TRANSLATOR_PROC
    proc = _TRANSLATOR_PROC
    _TRANSLATOR_PROC = None
    return proc


def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
    except Exception:
        pass


def _idle_watchdog_loop() -> None:
    while True:
        time.sleep(15.0)
        with _TRANSLATOR_ACTIVITY_LOCK:
            inflight = _TRANSLATOR_INFLIGHT
            last_act = _TRANSLATOR_LAST_ACTIVITY
        if inflight > 0 or last_act <= 0.0:
            continue
        if (time.monotonic() - last_act) >= _TRANSLATOR_IDLE_UNLOAD_SEC:
            proc_to_stop = None
            with _TRANSLATOR_LOCK:
                if _TRANSLATOR_PROC is not None and _TRANSLATOR_PROC.poll() is None:
                    with _TRANSLATOR_ACTIVITY_LOCK:
                        if _TRANSLATOR_INFLIGHT == 0 and (time.monotonic() - _TRANSLATOR_LAST_ACTIVITY) >= _TRANSLATOR_IDLE_UNLOAD_SEC:
                            print("[Translator] Idle timeout reached; unloading local CPU translator to free RAM.")
                            proc_to_stop = _detach_managed_locked()
            if proc_to_stop is not None:
                _terminate_proc(proc_to_stop)


def _ensure_watchdog_locked() -> None:
    global _TRANSLATOR_WATCHDOG_STARTED
    if not _TRANSLATOR_WATCHDOG_STARTED:
        _TRANSLATOR_WATCHDOG_STARTED = True
        threading.Thread(target=_idle_watchdog_loop, daemon=True, name="LocalTranslatorIdleWatchdog").start()


def ensure_local_translator_server(
    wait: bool = False,
    max_wait_sec: float = 25.0,
    cancel_event: Optional[threading.Event] = None,
) -> bool:
    """Starts the dedicated CPU-only local translator llama-server on 127.0.0.1:18081."""
    global _TRANSLATOR_PROC, _TRANSLATOR_STOPPING, _TRANSLATOR_MODEL_PATH
    if not is_local_translator_enabled():
        return False

    server_exe, model_path = find_translator_binary_and_model()
    if not server_exe or not model_path:
        return False

    from meeting_copilot.config import DATA_DIR

    _touch_activity()
    proc = None
    with _TRANSLATOR_LOCK:
        _TRANSLATOR_STOPPING = False
        _TRANSLATOR_MODEL_PATH = model_path
        _ensure_watchdog_locked()
        if is_local_translator_healthy(timeout=0.4):
            _touch_activity()
            return True

        if _TRANSLATOR_PROC is None or _TRANSLATOR_PROC.poll() is not None:
            no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            log_file = None
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                log_path = DATA_DIR / "translator_server.log"
                if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
                    try:
                        os.replace(str(log_path), str(DATA_DIR / "translator_server.log.1"))
                    except Exception:
                        pass
                log_file = open(log_path, "a", encoding="utf-8", errors="replace")
            except Exception:
                log_file = None

            cpu_cnt = os.cpu_count() or 8
            threads = max(2, min(6, cpu_cnt // 2))
            try:
                _TRANSLATOR_PROC = subprocess.Popen(
                    [
                        str(server_exe),
                        "-m", str(model_path),
                        "--host", "127.0.0.1",
                        "--port", str(_TRANSLATOR_PORT),
                        "-ngl", "0",
                        "-t", str(threads),
                        "-c", "2048",
                        "-np", "2",
                        "--kv-unified",
                        "--no-warmup",
                    ],
                    cwd=str(server_exe.parent),
                    stdout=subprocess.DEVNULL,
                    stderr=log_file if log_file is not None else subprocess.DEVNULL,
                    creationflags=no_win,
                )
                _assign_job_kill_on_close(_TRANSLATOR_PROC.pid)
            except Exception as e:
                print(f"[Translator] Failed to start local CPU translator: {e}")
                return False
            finally:
                if log_file is not None:
                    try:
                        log_file.close()
                    except Exception:
                        pass
        proc = _TRANSLATOR_PROC

    if not wait:
        return True

    t0 = time.monotonic()
    while (time.monotonic() - t0) < max_wait_sec:
        if _TRANSLATOR_STOPPING or (cancel_event is not None and cancel_event.is_set()):
            return False
        if proc is not None and proc.poll() is not None:
            return False
        if is_local_translator_healthy(timeout=0.5):
            _touch_activity()
            return True
        time.sleep(0.25)
    return False


def stop_local_translator_server() -> None:
    """Cleanly stops the managed local CPU translator process without holding lock during wait."""
    global _TRANSLATOR_STOPPING
    with _TRANSLATOR_LOCK:
        _TRANSLATOR_STOPPING = True
        proc_to_stop = _detach_managed_locked()
    _terminate_proc(proc_to_stop)


atexit.register(stop_local_translator_server)


def get_local_translator_info() -> Optional[Dict[str, str]]:
    if not is_local_translator_available():
        return None
    _, mp = find_translator_binary_and_model()
    return {
        "source": "local_cpu_translator",
        "base_url": f"http://127.0.0.1:{_TRANSLATOR_PORT}",
        "chat_url": f"http://127.0.0.1:{_TRANSLATOR_PORT}/v1/chat/completions",
        "model": mp.name if mp else "",
        "device": "CPU (-ngl 0)",
    }


def _is_hymt_model() -> bool:
    mp = _TRANSLATOR_MODEL_PATH
    if mp is None:
        _, mp = find_translator_binary_and_model()
    if mp is None:
        return False
    low = mp.name.lower()
    return "hy-mt" in low or "hunyuan-mt" in low


def _build_translation_messages(text: str, target_lang: str, prev_context: str = "") -> list:
    is_en = str(target_lang or "zh").strip().lower().startswith("en")
    ctx = (prev_context or "").strip()[-160:]
    if _is_hymt_model():
        # Official Tencent HY-MT1.5 prompt templates (no system prompt by design)
        target_name = "英语" if is_en else "中文"
        if ctx:
            prompt = (
                f"{ctx}\n"
                f"参考上面的信息，把下面的文本翻译成{target_name}，注意不需要翻译上文，也不要额外解释：\n"
                f"{text}"
            )
        else:
            prompt = (
                f"将以下文本翻译为{target_name}，注意只需要输出翻译后的结果，不要额外解释：\n\n"
                f"{text}"
            )
        return [{"role": "user", "content": prompt}]

    # Generic fallback for small instruct GGUF models (e.g. Qwen2.5-1.5B-Instruct)
    if is_en:
        sys_p = (
            "You are a simultaneous interpreter. Translate the text inside <translate> into natural, "
            "concise English. Use optional <context> only for disambiguation (never repeat it). "
            "Output ONLY the final English translation."
        )
    else:
        sys_p = (
            "你是专业同声传译员。将 <translate> 内的英文翻译为自然流畅的简体中文，"
            "仅将可选的 <context> 作为前文语境参考（严禁翻译或复述前文）。只输出最终中文译文。"
        )
    usr_p = f"<context>{ctx}</context>\n<translate>{text}</translate>" if ctx else f"<translate>{text}</translate>"
    return [
        {"role": "system", "content": sys_p},
        {"role": "user", "content": usr_p},
    ]


def translate_with_local_translator(
    text: str,
    target_lang: str = "zh",
    prev_context: str = "",
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 12.0,
) -> str:
    """
    Translates a single speech segment using the dedicated CPU-only local translator (`18081`).
    Returns raw translated text (caller validates/cleans) or "" if unavailable/cancelled.
    """
    global _TRANSLATOR_INFLIGHT, _TRANSLATOR_LAST_ACTIVITY
    clean = (text or "").strip()
    if not clean:
        return ""
    if cancel_event is not None and cancel_event.is_set():
        return ""
    if not is_local_translator_available():
        return ""

    if not is_local_translator_healthy(timeout=0.35):
        if not ensure_local_translator_server(wait=True, max_wait_sec=20.0, cancel_event=cancel_event):
            return ""

    if cancel_event is not None and cancel_event.is_set():
        return ""

    is_hymt = _is_hymt_model()
    payload_dict: Dict[str, object] = {
        "messages": _build_translation_messages(clean, target_lang=target_lang, prev_context=prev_context),
        "max_tokens": min(320, max(96, len(clean) * 3)),
        "cache_prompt": True,
    }
    if is_hymt:
        payload_dict["temperature"] = 0.25
        payload_dict["top_k"] = 20
        payload_dict["top_p"] = 0.6
        payload_dict["repeat_penalty"] = 1.05
    else:
        payload_dict["temperature"] = 0.1

    req = urllib.request.Request(
        f"http://127.0.0.1:{_TRANSLATOR_PORT}/v1/chat/completions",
        data=json.dumps(payload_dict).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with _TRANSLATOR_ACTIVITY_LOCK:
        _TRANSLATOR_INFLIGHT += 1
        _TRANSLATOR_LAST_ACTIVITY = time.monotonic()
    try:
        with _urlopen_loopback(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        out = str(msg.get("content") or "").strip()
        out = re.sub(r"<think>[\s\S]*?</think>", "", out, flags=re.IGNORECASE).strip()
        return out
    except Exception as e:
        print(f"[Translator] Local CPU translation error: {e}")
        return ""
    finally:
        with _TRANSLATOR_ACTIVITY_LOCK:
            _TRANSLATOR_INFLIGHT = max(0, _TRANSLATOR_INFLIGHT - 1)
            _TRANSLATOR_LAST_ACTIVITY = time.monotonic()
