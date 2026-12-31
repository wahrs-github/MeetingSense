#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MeetingSense CLI bridge for 亿灵 (Ailyn · Agent OS) Skill `meetingsense`.
Uses ONLY the Python standard library so it works with Ailyn's bundled skill_runtime Python
as well as system Python 3.12 with zero extra package requirements.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _load_skill_config() -> Dict[str, Any]:
    cfg_path = Path(__file__).resolve().parent.parent / "config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _is_under_program_files(path: Path) -> bool:
    norm = os.path.normcase(str(path.resolve()))
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        pf = os.environ.get(env_key, "").strip()
        if pf:
            pf_norm = os.path.normcase(str(Path(pf).resolve()))
            if norm == pf_norm or norm.startswith(pf_norm + os.sep):
                return True
    return False


def _resolve_paths() -> Dict[str, Path]:
    cfg = _load_skill_config()
    ms_root_str = os.environ.get("MEETINGSENSE_ROOT") or str(cfg.get("meetingsense_root") or "")
    ms_root = Path(ms_root_str) if ms_root_str else Path(r"C:\Users\PTL326\Desktop\T1\MeetingSense")

    data_override = os.environ.get("MEETINGSENSE_DATA_DIR") or str(cfg.get("data_dir") or "")
    if data_override and Path(data_override).exists():
        data_dir = Path(data_override)
    else:
        # Match meeting_copilot/config.py resolve_data_dir() order:
        # 1. Portable `meeting_copilot/data` when NOT under Program Files
        # 2. Per-user `%LOCALAPPDATA%/MeetingSense/data` fallback
        cand_repo = ms_root / "meeting_copilot" / "data"
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        cand_local = Path(local_app) / "MeetingSense" / "data" if local_app else Path.home() / "AppData" / "Local" / "MeetingSense" / "data"
        if (not _is_under_program_files(ms_root)) and cand_repo.exists():
            data_dir = cand_repo
        elif cand_local.exists():
            data_dir = cand_local
        elif not _is_under_program_files(ms_root):
            data_dir = cand_repo
        else:
            data_dir = cand_local

    return {
        "ms_root": ms_root,
        "data_dir": data_dir,
        "recordings_dir": data_dir / "recordings",
        "history_file": data_dir / "history.json",
        "live_context": data_dir / "live_context.json",
        "active_session": data_dir / "active_session.json",
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def _is_within_recordings(target: Path, recordings_dir: Path) -> bool:
    try:
        root = recordings_dir.resolve()
        cand = target.resolve()
        if cand == root:
            return False
        cand.relative_to(root)
        return True
    except Exception:
        return False


def _load_history(history_file: Path) -> List[Dict[str, Any]]:
    if not history_file.exists():
        return []
    try:
        data = json.loads(history_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _is_meetingsense_running() -> bool:
    """Fast (<1ms) single-instance named-pipe check matching MeetingSense's QLocalServer."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        kernel32.WaitNamedPipeW.restype = wintypes.BOOL
        # MeetingSense creates QLocalServer("MeetingSenseCopilot_SingleInstance") -> \\.\pipe\...
        pipe_name = r"\\.\pipe\MeetingSenseCopilot_SingleInstance"
        res = kernel32.WaitNamedPipeW(pipe_name, 50)
        if res != 0:
            return True
        # ERROR_SEM_TIMEOUT (121) / ERROR_PIPE_BUSY (231) -> exists; ERROR_FILE_NOT_FOUND (2) -> not running
        err = ctypes.get_last_error()
        if err in (121, 231):
            return True
        if err == 2:
            return False
    except Exception:
        pass
    # Fallback only if Win32 API fails
    try:
        out = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | Where-Object { $_.CommandLine -like '*start_copilot.py*' }).Count",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode("utf-8", errors="replace").strip()
        return int(out or "0") > 0
    except Exception:
        return False


def _ensure_meetingsense_launched(ms_root: Path) -> Tuple[bool, bool]:
    """Returns (ok, already_running). Launches detached without blocking sleep."""
    if _is_meetingsense_running():
        return True, True
    vbs = ms_root / "启动_MeetingSense.vbs"
    bat = ms_root / "start_copilot.bat"
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    detached = getattr(subprocess, "DETACHED_PROCESS", 0)
    flags = no_win | detached
    if vbs.exists():
        subprocess.Popen(["wscript.exe", str(vbs)], cwd=str(ms_root), creationflags=flags)
    elif bat.exists():
        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(ms_root), creationflags=flags)
    else:
        return False, False
    return True, False


def _resolve_session_dir(item: Dict[str, Any], recordings_dir: Path) -> Optional[Path]:
    sid = str(item.get("session_id") or "").strip()
    if sid and not any(tok in sid for tok in ("/", "\\", "..")):
        cand = recordings_dir / sid
        if cand.exists() and _is_within_recordings(cand, recordings_dir):
            return cand
    sdir = str(item.get("session_dir") or "").strip()
    if sdir:
        p = Path(sdir)
        if p.exists() and _is_within_recordings(p, recordings_dir):
            return p
    return None


def cmd_status(paths: Dict[str, Path]) -> Dict[str, Any]:
    running = _is_meetingsense_running()
    active = None
    if paths["active_session"].exists():
        try:
            active = json.loads(paths["active_session"].read_text(encoding="utf-8"))
        except Exception:
            active = {"recording": True}
    hist = _load_history(paths["history_file"])
    latest = None
    if hist:
        top = hist[0]
        latest = {
            "session_id": top.get("session_id"),
            "title": top.get("custom_title") or top.get("title"),
            "date": top.get("date"),
            "duration": top.get("duration"),
        }
    return {
        "ok": True,
        "app_running": running,
        "is_recording": bool(active),
        "active_session": active,
        "total_meetings": len(hist),
        "latest_meeting": latest,
    }


def cmd_start(paths: Dict[str, Path], mode: str) -> Dict[str, Any]:
    mode_norm = "audio" if str(mode).lower() == "audio" else "video"
    running = _is_meetingsense_running()
    if running and paths["active_session"].exists():
        return {
            "ok": True,
            "status": "already_recording",
            "already_running": True,
            "mode": mode_norm,
            "message": "MeetingSense 当前已在录制会议中，无需重复启动。",
        }
    # Always remove any stale stop trigger before writing start trigger so it can never abort this session
    stop_req = paths["data_dir"] / "agent_stop_request.json"
    try:
        stop_req.unlink(missing_ok=True)
    except Exception:
        pass
    # Write trigger file FIRST so MeetingSense picks it up on its very first 800ms timer tick!
    req_file = paths["data_dir"] / "agent_start_request.json"
    _atomic_write_text(req_file, json.dumps({"mode": mode_norm}, ensure_ascii=False))
    launched, already_running = _ensure_meetingsense_launched(paths["ms_root"])
    if not launched:
        try:
            req_file.unlink(missing_ok=True)
        except Exception:
            pass
        return {"ok": False, "error": f"MeetingSense launcher not found under {paths['ms_root']}"}
    return {
        "ok": True,
        "status": "started",
        "already_running": already_running,
        "mode": mode_norm,
        "message": (
            f"已触发 MeetingSense 开始 {mode_norm} 模式会议录制。"
            if already_running
            else f"正在后台启动 MeetingSense，就绪后将自动开始 {mode_norm} 模式会议录制。"
        ),
    }


def cmd_stop(paths: Dict[str, Path]) -> Dict[str, Any]:
    running = _is_meetingsense_running()
    start_req = paths["data_dir"] / "agent_start_request.json"
    stop_req = paths["data_dir"] / "agent_stop_request.json"
    if not running:
        # Never leave a lingering stop trigger file when app is offline (would kill next start!)
        for f in (start_req, stop_req):
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass
        return {
            "ok": True,
            "status": "not_running",
            "message": "MeetingSense 当前未运行，没有正在进行的会议需要停止。",
        }
    if not paths["active_session"].exists():
        for f in (start_req, stop_req):
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass
        return {
            "ok": True,
            "status": "not_recording",
            "message": "MeetingSense 当前未在录制会议。",
        }
    _atomic_write_text(stop_req, json.dumps({"stop": True}, ensure_ascii=False))
    return {
        "ok": True,
        "status": "stopping",
        "message": "已向 MeetingSense 发送停止录制信号，正在整理会议纪要。",
    }


def cmd_context(paths: Dict[str, Path], last_minutes: float) -> Dict[str, Any]:
    live_file = paths["live_context"]
    if not live_file.exists():
        return {"ok": True, "status": "idle", "message": "当前未在录制会议或暂无实时上下文。"}
    try:
        ctx = json.loads(live_file.read_text(encoding="utf-8"))
        if isinstance(ctx, dict) and isinstance(ctx.get("recent_transcripts"), list) and last_minutes > 0:
            recent = ctx["recent_transcripts"]
            if recent:
                max_end = max(float(s.get("end", 0) or 0) for s in recent)
                cutoff = max(0.0, max_end - last_minutes * 60.0)
                ctx["recent_transcripts"] = [s for s in recent if float(s.get("end", 0) or 0) >= cutoff]
        return {"ok": True, "status": "recording", "context": ctx}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def cmd_list(paths: Dict[str, Path], limit: int, query: str) -> Dict[str, Any]:
    hist = _load_history(paths["history_file"])
    q = (query or "").strip().lower()
    out: List[Dict[str, Any]] = []
    for item in hist:
        title = str(item.get("custom_title") or item.get("title") or "")
        sdir = _resolve_session_dir(item, paths["recordings_dir"])
        has_ai = bool(sdir and (sdir / "ai_minutes.md").exists())
        if q:
            hay = [title.lower()]
            for seg in (item.get("transcripts") or [])[:200]:
                hay.append(str(seg.get("text") or "").lower())
            for sl in (item.get("slides") or [])[:30]:
                hay.append(str(sl.get("ocr_text") or "").lower())
            if has_ai and sdir:
                try:
                    hay.append((sdir / "ai_minutes.md").read_text(encoding="utf-8", errors="ignore").lower())
                except Exception:
                    pass
            if not any(q in h for h in hay):
                continue
        out.append({
            "session_id": item.get("session_id"),
            "title": title,
            "date": item.get("date"),
            "duration": item.get("duration"),
            "slides_count": len(item.get("slides") or []),
            "transcripts_count": len(item.get("transcripts") or []),
            "has_ai_minutes": has_ai,
            "template_id": item.get("template_id") or "general",
        })
        if len(out) >= max(1, limit):
            break
    return {"ok": True, "count": len(out), "meetings": out}


def cmd_get(paths: Dict[str, Path], session_id: str, include_transcript: bool) -> Dict[str, Any]:
    hist = _load_history(paths["history_file"])
    if not hist:
        return {"ok": False, "error": "暂无历史会议记录。"}
    target = None
    sid = (session_id or "").strip()
    if sid:
        target = next((it for it in hist if str(it.get("session_id") or "") == sid), None)
    else:
        target = hist[0]
    if not target:
        return {"ok": False, "error": f"未找到会议记录: {sid}"}

    sdir = _resolve_session_dir(target, paths["recordings_dir"])
    ai_md = ""
    if sdir:
        for fname in ("ai_minutes.md", "ai_minutes_fast.md", "meeting_minutes.md"):
            fp = sdir / fname
            if fp.exists():
                ai_md = fp.read_text(encoding="utf-8", errors="replace")
                break

    slides_ocr = []
    for sl in (target.get("slides") or [])[:20]:
        ocr = str(sl.get("ocr_text") or "").strip()
        if ocr:
            slides_ocr.append({
                "slide_index": sl.get("slide_index"),
                "timestamp_sec": sl.get("timestamp_sec"),
                "ocr_text": ocr[:600],
            })

    res: Dict[str, Any] = {
        "ok": True,
        "session_id": target.get("session_id"),
        "title": target.get("custom_title") or target.get("title"),
        "date": target.get("date"),
        "duration": target.get("duration"),
        "template_id": target.get("template_id") or "general",
        "minutes_markdown": ai_md,
        "slides_ocr": slides_ocr,
    }
    if include_transcript:
        lines = []
        for seg in (target.get("transcripts") or []):
            t_s = float(seg.get("start") or 0.0)
            mm, ss = int(t_s // 60), int(t_s % 60)
            spk = str(seg.get("speaker") or "发言人")
            txt = str(seg.get("text") or "").strip()
            tr_txt = str(seg.get("translation") or "").strip()
            if txt:
                line = f"[{mm:02d}:{ss:02d}] {spk}: {txt}"
                if tr_txt:
                    line += f" ({tr_txt})"
                lines.append(line)
        res["transcript"] = "\n".join(lines)
    return res


def cmd_save_minutes(paths: Dict[str, Path], session_id: str, markdown: str, markdown_file: str) -> Dict[str, Any]:
    md_text = markdown or ""
    if markdown_file:
        mf = Path(markdown_file)
        if not mf.exists():
            return {"ok": False, "error": f"Markdown 文件不存在: {markdown_file}"}
        md_text = mf.read_text(encoding="utf-8")
    md_text = md_text.strip()
    if not md_text:
        return {"ok": False, "error": "纪要内容为空。"}

    hist = _load_history(paths["history_file"])
    if not hist:
        return {"ok": False, "error": "暂无历史会议记录。"}

    sid = (session_id or "").strip()
    if not sid:
        sid = str(hist[0].get("session_id") or "").strip()
    if not sid or any(tok in sid for tok in ("/", "\\", "..")):
        return {"ok": False, "error": "无效的会议 ID 或路径越界。"}

    target = next((it for it in hist if str(it.get("session_id") or "") == sid), None)
    if not target:
        return {"ok": False, "error": f"未找到会议记录: {sid}"}

    sdir = _resolve_session_dir(target, paths["recordings_dir"])
    if not sdir:
        return {"ok": False, "error": "会议目录不存在或超出允许范围。"}

    out_path = sdir / "ai_minutes.md"
    if not _is_within_recordings(out_path, paths["recordings_dir"]):
        return {"ok": False, "error": "目标写入路径越界。"}

    _atomic_write_text(out_path, md_text + "\n")
    return {
        "ok": True,
        "status": "saved",
        "session_id": sid,
        "message": "智能纪要已回写至 MeetingSense，历史纪要窗口将自动刷新显示。",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="MeetingSense CLI bridge for Ailyn")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Check MeetingSense running & recording status")

    p_start = sub.add_parser("start", help="Start a MeetingSense recording")
    p_start.add_argument("--mode", choices=["video", "audio"], default="video")

    sub.add_parser("stop", help="Stop current MeetingSense recording")

    p_ctx = sub.add_parser("context", help="Get live context from ongoing meeting")
    p_ctx.add_argument("--last_minutes", type=float, default=5.0)

    p_list = sub.add_parser("list", help="List or search historical meetings")
    p_list.add_argument("--limit", type=int, default=10)
    p_list.add_argument("--query", type=str, default="")

    p_get = sub.add_parser("get", help="Get a meeting summary, slides OCR, and optional transcript")
    p_get.add_argument("--session_id", type=str, default="")
    p_get.add_argument("--include_transcript", action="store_true")

    p_save = sub.add_parser("save_minutes", help="Save refined Markdown minutes back to MeetingSense")
    p_save.add_argument("--session_id", type=str, default="")
    p_save.add_argument("--markdown", type=str, default="")
    p_save.add_argument("--markdown_file", type=str, default="")

    args = parser.parse_args()
    paths = _resolve_paths()

    if args.cmd == "status":
        res = cmd_status(paths)
    elif args.cmd == "start":
        res = cmd_start(paths, args.mode)
    elif args.cmd == "stop":
        res = cmd_stop(paths)
    elif args.cmd == "context":
        res = cmd_context(paths, args.last_minutes)
    elif args.cmd == "list":
        res = cmd_list(paths, args.limit, args.query)
    elif args.cmd == "get":
        res = cmd_get(paths, args.session_id, args.include_transcript)
    elif args.cmd == "save_minutes":
        res = cmd_save_minutes(paths, args.session_id, args.markdown, args.markdown_file)
    else:
        res = {"ok": False, "error": f"Unknown command: {args.cmd}"}

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
