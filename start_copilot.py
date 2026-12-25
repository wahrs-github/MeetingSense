# -*- coding: utf-8 -*-
"""
Quick Launcher for MeetingSense Copilot
- 无控制台运行 (pythonw) 时，将 stdout/stderr 重定向到日志文件，避免第三方库写 stderr 崩溃
- 启动异常写入 meeting_copilot/data/startup_error.log 并弹窗提示，不再“无声失败”
"""
import os
import sys
import threading
import traceback
from pathlib import Path

# Enforce strict offline & zero-telemetry defaults for OpenVINO / HuggingFace SDKs
os.environ.setdefault("OPENVINO_TELEMETRY_OPT_IN", "0")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
# Use Qt6 FreeType smooth font rendering on Windows (matches Chromium/DirectWrite stroke weight)
os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=freetype")

workspace_dir = Path(__file__).resolve().parent
if str(workspace_dir) not in sys.path:
    sys.path.insert(0, str(workspace_dir))


def _resolve_log_dir() -> Path:
    env_data_dir = os.environ.get("MEETINGSENSE_DATA_DIR", "").strip()
    if env_data_dir:
        p = Path(env_data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    try:
        from meeting_copilot.config import DATA_DIR
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return DATA_DIR
    except Exception:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        p = (Path(local_app) if local_app else Path.home()) / "MeetingSense" / "data"
        p.mkdir(parents=True, exist_ok=True)
        return p


def _rotate_log_if_large(path: Path, max_bytes: int = 10 * 1024 * 1024, keep: int = 3) -> None:
    try:
        if path.exists() and path.stat().st_size >= max_bytes:
            for idx in range(keep, 1, -1):
                src = path.with_name(f"{path.name}.{idx - 1}")
                dst = path.with_name(f"{path.name}.{idx}")
                if src.exists():
                    os.replace(src, dst)
            os.replace(path, path.with_name(f"{path.name}.1"))
    except Exception:
        pass


log_dir = _resolve_log_dir()
runtime_log = log_dir / "runtime.log"
error_log = log_dir / "startup_error.log"
_rotate_log_if_large(runtime_log)

# pythonw.exe 下 sys.stdout / sys.stderr 为 None，任何 print/tqdm/warnings 都可能抛异常
if sys.stdout is None or sys.stderr is None:
    _log_fp = open(runtime_log, "a", encoding="utf-8", buffering=1)
    sys.stdout = _log_fp
    sys.stderr = _log_fp


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    tb = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    msg = f"[Thread:{getattr(args.thread, 'name', '?')}] Uncaught exception:\n{tb}"
    try:
        with open(runtime_log, "a", encoding="utf-8") as fp:
            fp.write(msg + "\n")
    except Exception:
        pass
    try:
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
    except Exception:
        pass


threading.excepthook = _thread_excepthook

# 若由控制台启动，隐藏黑色控制台窗口，并设置应用专属 AppUserModelID 确保任务栏图标独立显示
if sys.platform == "win32":
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "MeetingSense.Copilot.Desktop.1.0"
        )
    except Exception:
        pass

if str(workspace_dir) not in sys.path:
    sys.path.insert(0, str(workspace_dir))


def _report_fatal(exc_text: str) -> None:
    try:
        error_log.write_text(exc_text, encoding="utf-8")
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None,
                f"MeetingSense Copilot 启动失败：\n\n{exc_text[-900:]}\n\n完整日志：{error_log}",
                "MeetingSense Copilot",
                0x10,
            )
        except Exception:
            pass


if __name__ == "__main__":
    try:
        from meeting_copilot.main import main
        main()
    except SystemExit:
        raise
    except Exception:
        _report_fatal(traceback.format_exc())
        sys.exit(1)
