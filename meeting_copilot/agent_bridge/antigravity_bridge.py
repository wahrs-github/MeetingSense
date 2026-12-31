# -*- coding: utf-8 -*-
"""
Antigravity Agent Integration Bridge & Apple-Style Report Renderer
Generates:
1. Clean, structured Markdown meeting minutes (meeting_minutes.md)
2. Rich Apple Notes / Craft style HTML document for in-app preview (with properly sized 24px avatars)
"""

import atexit
import html
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Shared helpers (used by the History window, Markdown export and MCP server)
# ---------------------------------------------------------------------------

AI_MINUTES_FILENAME = "ai_minutes.md"
AI_MINUTES_FAST_FILENAME = "ai_minutes_fast.md"

_SESSION_GEN_LOCK = threading.Lock()
_SESSION_CANCEL_EVENTS: Dict[str, threading.Event] = {}


def begin_session_minutes_job(session_id: str) -> threading.Event:
    """Cancels any prior in-flight minutes generation for session_id and returns a fresh cancel event."""
    key = str(session_id or "__default__")
    ev = threading.Event()
    with _SESSION_GEN_LOCK:
        prev = _SESSION_CANCEL_EVENTS.get(key)
        if prev is not None:
            prev.set()
        _SESSION_CANCEL_EVENTS[key] = ev
    return ev


def cancel_session_minutes_job(session_id: str) -> None:
    """Cancels any in-flight minutes generation for session_id."""
    key = str(session_id or "__default__")
    with _SESSION_GEN_LOCK:
        prev = _SESSION_CANCEL_EVENTS.get(key)
        if prev is not None:
            prev.set()


def _norm(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?]", "", text or "")


def clean_transcripts(transcripts: List[Dict[str, object]], merge_gap: float = 4.0) -> List[Dict[str, object]]:
    """
    Removes Whisper duplicate / repeated lines and merges consecutive sentences
    from the same speaker into readable paragraphs (preserving bilingual translation).
    Returns: [{speaker, avatar_path, start, end, text, translation}]
    """
    groups: List[Dict[str, object]] = []
    last_norm = ""
    for raw_idx, seg in enumerate(transcripts or []):
        text = str(seg.get("text", "")).strip()
        n = _norm(text)
        if not n:
            continue
        # Only drop exact consecutive duplicate hallucinations (e.g. infinite ASR repeat loops)
        if len(n) >= 10 and n == last_norm:
            continue
        last_norm = n
        spk = str(seg.get("speaker", "发言人 1"))
        start = float(seg.get("start", 0) or 0)
        end = float(seg.get("end", start) or start)
        trans = str(seg.get("translation", "") or "").strip()
        if trans in ("正在实时翻译...", "正在实时同声传译..."):
            trans = ""
        prev = groups[-1] if groups else None
        # Group adjacent clauses from the same speaker (within 2.8s) into natural paragraphs
        if prev and prev["speaker"] == spk and (start - float(prev["end"])) <= 2.8 and len(str(prev["text"])) < 120:
            prev_t = str(prev["text"])
            if re.search(r"[，。！？,.!?]$", prev_t):
                sep = " " if (re.search(r"[,.!?]$", prev_t) and re.match(r"^[A-Za-z0-9]", text)) else ""
            elif re.search(r"[A-Za-z0-9]$", prev_t) and re.match(r"^[A-Za-z0-9]", text):
                sep = " "
            else:
                sep = "，"
            prev["text"] = f"{prev_t}{sep}{text}"
            prev["end"] = end
            prev["raw_indices"].append(raw_idx)
            if trans:
                prev_tr = str(prev.get("translation", "") or "").strip()
                prev["translation"] = f"{prev_tr} {trans}".strip() if prev_tr else trans
            if not prev.get("avatar_path") and seg.get("avatar_path"):
                prev["avatar_path"] = seg.get("avatar_path")
        else:
            groups.append({
                "speaker": spk,
                "avatar_path": seg.get("avatar_path"),
                "start": start,
                "end": end,
                "text": text,
                "translation": trans,
                "raw_indices": [raw_idx],
            })
    return groups


def fmt_ts(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def ai_minutes_path(item_data: Dict[str, object]) -> Optional[Path]:
    d = item_data.get("session_dir")
    if d and Path(str(d)).exists():
        return Path(str(d)) / AI_MINUTES_FILENAME
    sid = item_data.get("session_id")
    if sid:
        from meeting_copilot.config import RECORDINGS_DIR
        cand = RECORDINGS_DIR / str(sid) / AI_MINUTES_FILENAME
        if cand.exists():
            return cand
    return Path(str(d)) / AI_MINUTES_FILENAME if d else None


def load_ai_minutes(item_data: Dict[str, object]) -> Optional[str]:
    p = ai_minutes_path(item_data)
    if p and p.exists():
        try:
            txt = p.read_text(encoding="utf-8").strip()
            return txt or None
        except Exception:
            return None
    return None


def ai_minutes_fast_path(item_data: Dict[str, object]) -> Optional[Path]:
    d = item_data.get("session_dir")
    if d and Path(str(d)).exists():
        return Path(str(d)) / AI_MINUTES_FAST_FILENAME
    sid = item_data.get("session_id")
    if sid:
        from meeting_copilot.config import RECORDINGS_DIR
        cand = RECORDINGS_DIR / str(sid) / AI_MINUTES_FAST_FILENAME
        if cand.exists():
            return cand
    return Path(str(d)) / AI_MINUTES_FAST_FILENAME if d else None


def load_fast_minutes(item_data: Dict[str, object]) -> Optional[str]:
    p = ai_minutes_fast_path(item_data)
    if p and p.exists():
        try:
            txt = p.read_text(encoding="utf-8").strip()
            return txt or None
        except Exception:
            return None
    return None


def load_meeting_minutes_content(
    item_data: Dict[str, object],
    auto_generate: bool = True,
) -> Tuple[Optional[str], str]:
    """
    Returns (minutes_markdown, kind) where kind is "ai" (LLM structured) or "standard" (sensor-based).
    Guarantees that historical meetings with valid speech or slides never face an empty state.
    """
    if not item_data:
        return None, ""

    # 1. First check if ai_minutes.md exists
    ai_txt = load_ai_minutes(item_data)
    if ai_txt:
        return ai_txt, "ai"

    # 2. Check meeting_minutes.md fallback
    p_min = item_data.get("minutes_md_path")
    cand_min = Path(str(p_min)) if p_min else None
    if not cand_min or not cand_min.exists():
        sdir = item_data.get("session_dir")
        if sdir and Path(str(sdir)).exists():
            cand_min = Path(str(sdir)) / "meeting_minutes.md"
        else:
            sid = item_data.get("session_id")
            if sid:
                from meeting_copilot.config import RECORDINGS_DIR
                cand_min = RECORDINGS_DIR / str(sid) / "meeting_minutes.md"

    if cand_min and cand_min.exists():
        try:
            txt = cand_min.read_text(encoding="utf-8").strip()
            if txt:
                return txt, "standard"
        except Exception:
            pass

    if not auto_generate:
        return None, ""

    # 3. If neither file exists on disk, but the meeting has transcripts or slides, synthesize and auto-save
    trans = item_data.get("transcripts") or []
    slides = item_data.get("slides") or []
    if has_meaningful_meeting_content(clean_transcripts(trans), slides):
        sid = str(item_data.get("session_id") or "")
        sdir_path = Path(str(item_data.get("session_dir") or ""))
        if not sdir_path.exists() and sid:
            from meeting_copilot.config import RECORDINGS_DIR
            sdir_path = RECORDINGS_DIR / sid
        if sdir_path.exists():
            try:
                auto_generate_and_save_minutes(
                    session_dir=sdir_path,
                    session_id=sid,
                    started_at=str(item_data.get("date", "")),
                    duration_str=str(item_data.get("duration", "")),
                    transcripts=trans,
                    slides=slides,
                    slides_pdf_path=item_data.get("slides_pdf_path"),
                )
                ai_txt2 = load_ai_minutes(item_data)
                if ai_txt2:
                    return ai_txt2, "ai"
            except Exception:
                pass

    return None, ""


def _slide_headline(ocr_text: str) -> str:
    for line in str(ocr_text or "").splitlines():
        line = line.strip()
        if len(line) >= 4 and not re.fullmatch(r"[\d:：./\-\s%]+", line):
            return line[:40]
    return ""


def _clean_meeting_title(raw: str, max_len: int = 64) -> str:
    """Trims a meeting title cleanly without slicing an English word in half."""
    s = str(raw or "").strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    # If ASCII word continues past max_len, back up to the last space
    if s[max_len - 1].isascii() and s[max_len - 1].isalnum() and s[max_len].isascii() and s[max_len].isalnum():
        sp = cut.rfind(" ")
        if sp >= max_len // 2:
            cut = cut[:sp]
    return cut.rstrip(" ,;:-—–")


def derive_meeting_title(item_data: Dict[str, object]) -> str:
    """Best-effort human title: custom_title > item title > AI minutes H1 > localized 'Meeting HH:MM'."""
    ct = str(item_data.get("custom_title", "") or "").strip()
    if ct:
        return _clean_meeting_title(ct, 64)
    t = str(item_data.get("title", "")).strip()
    if t and not t.startswith("会议纪要 ") and "智能纪要" not in t:
        return _clean_meeting_title(t, 64)
    ai = load_ai_minutes(item_data)
    if ai:
        for line in ai.splitlines():
            if line.startswith("# "):
                return _clean_meeting_title(line[2:].strip(), 64)
    date = str(item_data.get("date", ""))
    try:
        from meeting_copilot.i18n import is_english
        en = is_english()
    except Exception:
        en = False
    if en:
        return f"Meeting {date[11:16]}" if len(date) >= 16 else "Untitled Meeting"
    return f"会议 {date[11:16]}" if len(date) >= 16 else "未命名会议"


def build_agent_prompt(item_data: Dict[str, object]) -> str:
    """Prompt handed to Antigravity / any Agent so its LLM writes Feishu & DingTalk standard minutes."""
    groups = clean_transcripts(item_data.get("transcripts") or [])
    slides = item_data.get("slides") or []
    out_path = ai_minutes_path(item_data)

    transcript_txt = "\n".join(
        f"[{fmt_ts(g['start'])}] {g['speaker']}：{g['text']}" for g in groups
    ) or "（本场未识别到有效语音）"
    slides_txt = "\n\n".join(
        f"--- 第 {sl.get('slide_index')} 页（{fmt_ts(float(sl.get('timestamp_sec', 0)))}）---\n{sl.get('ocr_text', '')}"
        for sl in slides
    ) or "（本场未抓拍到板书/PPT）"

    return f"""请根据以下会议的真实语音转写与现场板书 OCR，参照「飞书妙记」与「钉钉AI听记」的专业标准，生成一份结构严谨、逻辑清晰的高质量中文会议纪要。

【结构规范要求】：
1. **第一行主标题**：用 “# 会议主旨标题” 给出一个能精准概括本次研讨主题的标题（不超过 20 字）。
2. **依次包含以下五个核心模块**（严格遵循 Markdown 规范）：
   - ## 💡 会议核心速览 (Executive Summary)
     用 1~2 段精炼语言，结论先行，高度概括会议背景、主要探讨方向与核心产出（严禁流水账）。
   - ## 📌 分议题看板与深度研讨 (Topics & Discussions)
     严禁按时间线性流水账复述，必须自动聚类归纳为 2~4 个讨论议题（如：### 议题一：...、### 议题二：...）；
     每个议题下清晰包含：
     - **【讨论焦点】**：探讨的问题与背景；
     - **【各方观点与细节】**：包含具体发言人及时间锚点（如 `[01:23] 发言人1`）、关键数据指标、技术差异与案例；
     - **【议题结论】**：该议题达成的共识。
   - ## 🎯 关键结论与决策 (Key Decisions)
     明确列出本次会议正式定案的结论（分点清晰，区分已定案项与待定争议项）。
   - ## 📋 待办事项与任务跟踪 (Action Items & DDL)
     制作标准的 Markdown 表格：
     | 序号 | 待办任务 | 责任人 (Owner) | 截止时间 / 优先级 (DDL) | 交付物 / 跟进要点 | 状态 |
     （待办任务必须提取具体行动动词；若本场无明确待办写“本场会议暂无明确派发待办”）。
   - ## 👥 各方观点速览 (Speaker Perspectives)
     针对各主要发言人，用 1~2 句话梳理其核心主张与建议。
3. 严格依据下方提供的材料，不要编造未提及的事实；结合上下文纠正可能的同音字转写错误。
4. 将最终 Markdown 以 UTF-8 保存到：{out_path}
   （MeetingSense 会议纪要窗口会自动刷新显示）

会议时间：{item_data.get('date', '')}　时长：{item_data.get('duration', '')}

【语音转写】
{transcript_txt}

【板书 / PPT OCR】
{slides_txt}
"""


def save_ai_minutes(session_id: str, markdown: str) -> Optional[str]:
    """Writes Agent-generated minutes into the session folder (used by MCP `save_minutes`)."""
    from meeting_copilot.config import _atomic_write_text, load_history
    for item in load_history():
        if item.get("session_id") == session_id or not session_id:
            p = ai_minutes_path(item)
            if p:
                _atomic_write_text(p, markdown)
                return str(p)
    return None


def _infer_smart_title(
    clean_segs: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    started_at: str,
) -> str:
    """
    Infers a concise, readable meeting title without raw spoken filler truncation.
    Priority:
    1. Valid Chinese/meaningful slide headline
    2. Keyword/topic extraction from transcript sentences
    3. Clean time-based title
    """
    for sl in slides or []:
        h = _slide_headline(str(sl.get("ocr_text", "")))
        if h and any("\u4e00" <= ch <= "\u9fff" for ch in h) and len(h) <= 28:
            return h

    full_text = " ".join(str(s.get("text", "")) for s in clean_segs)
    if full_text.strip():
        # Match explicit topic patterns like "讨论一下XXX", "关于XXX", "讲一下XXX", "介绍XXX", "测试XXX"
        topic_match = re.search(
            r"(?:讨论一下|讨论|关于|介绍一下|介绍|分享|测试一下|测试|演示|复盘|评审|研究)([^，。！？,.!?]{3,16})",
            full_text,
        )
        if topic_match:
            phrase = topic_match.group(1).strip()
            phrase = re.sub(r"^(这个|那个|一下|一些|我们|今天|现在)+", "", phrase).strip()
            if len(phrase) >= 3:
                return f"关于{phrase}的会议讨论"[:24]

        # Extract high-value domain nouns / phrases if present
        domain_terms = [
            "悬浮窗", "文字识别", "语音识别", "声纹", "人脸识别", "摄像头", "麦克风",
            "远程会议", "视频会议", "纪要", "大模型", "板书", "产品", "接口", "方案",
            "项目进度", "需求评审", "技术规格", "测试", "Bug修复",
        ]
        matched_terms = [term for term in domain_terms if term.lower() in full_text.lower()]
        if matched_terms:
            top_terms = "与".join(matched_terms[:2])
            return f"{top_terms}专项讨论"

        # Clean up first substantive clause by stripping spoken fillers
        for seg in clean_segs:
            clause = str(seg.get("text", "")).strip()
            # Split by punctuation and inspect clauses
            for part in re.split(r"[，。！？,.!?]", clause):
                part = re.sub(
                    r"^(出了很多\s*bug\s*|数了很多\s*bug\s*|就是|然后|那个|这个|但是|因为|所以|大家好|我是|那我们|今天|现在|哎|嗯|啊|哦)+",
                    "",
                    part.strip(),
                    flags=re.IGNORECASE,
                ).strip()
                if 5 <= len(part) <= 18:
                    return part

    time_part = started_at[11:16] if len(started_at) >= 16 else started_at[:10]
    return f"会议记录 ({time_part})"


_LLAMA_SERVER_PROC = None
_LLAMA_JOB_HANDLE = None
_LLAMA_SERVER_PORT = 18080
_LLAMA_LOCK = threading.RLock()
_LLAMA_STOPPING = False


def _assign_job_kill_on_close(pid: int) -> None:
    """Binds child llama-server to a Windows Job Object with KILL_ON_JOB_CLOSE."""
    global _LLAMA_JOB_HANDLE
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        if _LLAMA_JOB_HANDLE is None:
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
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

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.CloseHandle(job)
                return
            _LLAMA_JOB_HANDLE = job

        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        proc_h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if proc_h:
            try:
                kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
                kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
                kernel32.AssignProcessToJobObject(_LLAMA_JOB_HANDLE, proc_h)
            finally:
                kernel32.CloseHandle(proc_h)
    except Exception:
        pass


def _find_llama_server_and_model():
    """Locates built-in llama-server.exe and preferred .gguf model in models/llm/."""
    from meeting_copilot.config import BASE_DIR
    llm_dir = BASE_DIR / "models" / "llm"

    server_candidates: List[Path] = []
    env_exe = os.environ.get("MEETINGSENSE_LLAMA_SERVER", "").strip()
    if env_exe:
        server_candidates.append(Path(env_exe))
    server_candidates.extend([
        llm_dir / "bin" / "llama-server.exe",
        llm_dir / "llama-server.exe",
        BASE_DIR.parent / "llama-server.exe",
    ])
    which_exe = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if which_exe:
        server_candidates.append(Path(which_exe))
    server_exe = next((p for p in server_candidates if p.exists() and p.is_file()), None)

    model_path = None
    env_model = os.environ.get("MEETINGSENSE_LLM_MODEL", "").strip()
    if env_model and Path(env_model).is_file():
        model_path = Path(env_model)

    if model_path is None:
        # Optional factory-image manifest override: models/manifest.json {"llm_model": "relative_or_abs.gguf"}
        manifest_path = BASE_DIR / "models" / "manifest.json"
        if manifest_path.is_file():
            try:
                import json as _json
                mf = _json.loads(manifest_path.read_text(encoding="utf-8"))
                mf_rel = str(mf.get("llm_model") or "").strip() if isinstance(mf, dict) else ""
                if mf_rel:
                    cand_mf = Path(mf_rel)
                    if not cand_mf.is_absolute():
                        cand_mf = llm_dir / mf_rel
                    if cand_mf.is_file():
                        model_path = cand_mf
            except Exception:
                pass

    if model_path is None:
        llm_dirs: List[Path] = [llm_dir]
        # Optional shared per-user model directory (no hardcoded personal paths)
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            shared_llm = Path(local_app) / "MeetingSense" / "models" / "llm"
            if shared_llm not in llm_dirs:
                llm_dirs.append(shared_llm)

        for cand_dir in llm_dirs:
            if not cand_dir.exists():
                continue
            # Filter out vision projectors (mmproj) and non-first split shards (-00002-of-*, etc.)
            raw_ggufs = sorted(
                list(cand_dir.glob("*.gguf")) + list(cand_dir.glob("*/*.gguf")),
                key=lambda p: p.name.lower(),
            )
            ggufs = [
                g for g in raw_ggufs
                if "mmproj" not in g.name.lower()
                and not re.search(r"-(?!00001-of-)\d{5}-of-\d{5}\.gguf$", g.name.lower())
            ]
            if ggufs:
                # Priority 1: Qwen4-35B-A3B (latest flagship MoE)
                for g in ggufs:
                    nl = g.name.lower()
                    if "qwen4" in nl and "a3b" in nl:
                        model_path = g
                        break
                # Priority 2: Any Qwen4 model
                if model_path is None:
                    for g in ggufs:
                        if "qwen4" in g.name.lower():
                            model_path = g
                            break
                # Priority 3: MoE A3B or smaller fast models
                if model_path is None:
                    for g in ggufs:
                        if "a3b" in g.name.lower() or "3b" in g.name.lower() or "7b" in g.name.lower():
                            model_path = g
                            break
                if model_path is None:
                    model_path = ggufs[0]
                break
    return server_exe, model_path


_TARGET_LLAMA_CTX = 16384
_LLAMA_LAST_USED_MONO: float = 0.0
_LLAMA_ACTIVE_REQUESTS: int = 0
_LLAMA_IDLE_WATCHDOG_THREAD: Optional[threading.Thread] = None


def touch_local_llama_activity() -> None:
    """Marks local llama-server as actively used so the idle auto-unloader resets its timer."""
    global _LLAMA_LAST_USED_MONO
    import time as _t
    _LLAMA_LAST_USED_MONO = _t.monotonic()


from contextlib import contextmanager as _contextmanager


@_contextmanager
def llama_request_guard():
    """Tracks an active localhost LLM request so idle/manual unloads never kill llama-server mid-inference."""
    global _LLAMA_ACTIVE_REQUESTS
    with _LLAMA_LOCK:
        _LLAMA_ACTIVE_REQUESTS += 1
    touch_local_llama_activity()
    try:
        yield
    finally:
        with _LLAMA_LOCK:
            _LLAMA_ACTIVE_REQUESTS = max(0, _LLAMA_ACTIVE_REQUESTS - 1)
        touch_local_llama_activity()


def is_local_llama_running() -> bool:
    """Returns True if a managed llama-server child process is currently alive."""
    with _LLAMA_LOCK:
        return _LLAMA_SERVER_PROC is not None and _LLAMA_SERVER_PROC.poll() is None


def unload_local_llama_server() -> bool:
    """
    Gracefully unloads the managed llama-server process to release RAM/VRAM without
    blocking future on-demand restarts (does NOT set _LLAMA_STOPPING).
    Detaches under _LLAMA_LOCK and terminates/waits OUTSIDE the lock to avoid blocking
    concurrent llama_request_guard() or status checks.
    Returns True if a running managed server was unloaded.
    """
    proc = None
    with _LLAMA_LOCK:
        if _LLAMA_ACTIVE_REQUESTS > 0:
            return False
        if _LLAMA_SERVER_PROC is None or _LLAMA_SERVER_PROC.poll() is not None:
            return False
        proc = _detach_managed_llama_locked()
    if proc is not None:
        _terminate_proc_unlocked(proc)
        print("[LLM] Unloaded local llama-server to release RAM/VRAM.")
        return True
    return False


def _ensure_idle_watchdog_locked() -> None:
    """Starts (or revives) a single lightweight daemon watchdog that unloads idle llama-server after meetings."""
    global _LLAMA_IDLE_WATCHDOG_THREAD
    if _LLAMA_IDLE_WATCHDOG_THREAD is not None and _LLAMA_IDLE_WATCHDOG_THREAD.is_alive():
        return

    def _watchdog():
        import time as _t
        import meeting_copilot.config as _cfg
        while not _LLAMA_STOPPING:
            try:
                _t.sleep(15.0)
                if _LLAMA_STOPPING:
                    break
                try:
                    idle_limit = int(_cfg.load_settings().get("llm_idle_unload_sec", 180) or 0)
                except Exception:
                    idle_limit = 180
                if idle_limit <= 0:
                    continue
                idle_limit = max(30, idle_limit)
                # Never unload while a meeting is actively recording
                if (_cfg.DATA_DIR / "active_session.json").exists():
                    touch_local_llama_activity()
                    continue
                proc_to_stop = None
                with _LLAMA_LOCK:
                    if _LLAMA_SERVER_PROC is None or _LLAMA_SERVER_PROC.poll() is not None:
                        continue
                    if _LLAMA_ACTIVE_REQUESTS > 0:
                        continue
                    if _LLAMA_LAST_USED_MONO > 0 and (_t.monotonic() - _LLAMA_LAST_USED_MONO) >= idle_limit:
                        proc_to_stop = _detach_managed_llama_locked()
                if proc_to_stop is not None:
                    _terminate_proc_unlocked(proc_to_stop)
                    print(f"[LLM] Auto-unloaded idle llama-server after {idle_limit}s to release RAM/VRAM.")
            except Exception as exc:
                print(f"[LLM] Idle watchdog iteration error (continuing): {exc}")

    th = threading.Thread(target=_watchdog, daemon=True, name="LLMIdleWatchdog")
    _LLAMA_IDLE_WATCHDOG_THREAD = th
    th.start()


def _urlopen_local(req, timeout: float):
    """Direct loopback HTTP opener bypassing Windows system proxies (e.g. 127.0.0.1:10808)."""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def _is_llama_server_healthy(timeout: float = 0.5) -> bool:
    import urllib.request
    import json
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/health", method="GET")
        with _urlopen_local(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("status") == "ok"
    except Exception:
        return False


def _get_running_llama_n_ctx(timeout: float = 0.8) -> int:
    """Queries running llama-server /slots or /props for per-slot n_ctx."""
    import urllib.request
    import json
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/slots", method="GET")
        with _urlopen_local(req, timeout=timeout) as resp:
            slots = json.loads(resp.read().decode("utf-8"))
            if isinstance(slots, list) and slots:
                vals = [int(s.get("n_ctx", 0) or 0) for s in slots if isinstance(s, dict)]
                if vals:
                    return min(vals)
    except Exception:
        pass
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/props", method="GET")
        with _urlopen_local(req, timeout=timeout) as resp:
            props = json.loads(resp.read().decode("utf-8"))
            if isinstance(props, dict):
                dgs = props.get("default_generation_settings") or {}
                if isinstance(dgs, dict) and dgs.get("n_ctx"):
                    return int(dgs["n_ctx"])
                if props.get("n_ctx"):
                    return int(props["n_ctx"])
    except Exception:
        pass
    return 0


def _detach_managed_llama_locked():
    """Detaches _LLAMA_SERVER_PROC under _LLAMA_LOCK so callers can terminate/wait outside the lock."""
    global _LLAMA_SERVER_PROC
    proc = _LLAMA_SERVER_PROC
    _LLAMA_SERVER_PROC = None
    return proc


def _terminate_proc_unlocked(proc) -> None:
    """Terminates a detached Popen handle without holding _LLAMA_LOCK."""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except Exception:
                pass


def _terminate_managed_llama_locked() -> None:
    """Terminates the managed llama-server child process WITHOUT setting _LLAMA_STOPPING."""
    proc = _detach_managed_llama_locked()
    _terminate_proc_unlocked(proc)


def _terminate_external_llama_on_port(port: int) -> bool:
    """
    If an unmanaged stale llama-server.exe occupies `port` (e.g., old -c 4096 instance),
    verifies its process name is llama-server.exe before terminating it cleanly.
    """
    if os.name != "nt":
        return False
    import subprocess
    no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            stderr=subprocess.DEVNULL,
            creationflags=no_win,
            timeout=5,
        ).decode("utf-8", errors="replace")
        pids = set()
        needle = f":{port}"
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[1].endswith(needle) and parts[3].upper() == "LISTENING":
                if parts[4].isdigit():
                    pids.add(int(parts[4]))
        killed_any = False
        for pid in pids:
            tl = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                stderr=subprocess.DEVNULL,
                creationflags=no_win,
                timeout=5,
            ).decode("utf-8", errors="replace").lower()
            if "llama-server.exe" in tl:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=no_win,
                    timeout=5,
                )
                killed_any = True
        return killed_any
    except Exception:
        return False


def _resolve_active_llm_endpoint() -> Tuple[str, Optional[str], bool]:
    """
    Resolves the active local OpenAI-compatible chat endpoint:
    1. Running 亿灵 (Ailyn) Hub (when enabled & serving a chat model) -> avoids loading a 2nd 35B model.
    2. Built-in MeetingSense `llama-server.exe` on 127.0.0.1:_LLAMA_SERVER_PORT.
    Returns `(chat_url, model_id_or_None, is_ailyn_hub)`.
    """
    try:
        from meeting_copilot.agent_bridge.ailyn_hub_adapter import get_active_ailyn_llm
        ailyn_info = get_active_ailyn_llm()
        if ailyn_info and ailyn_info.get("chat_url") and ailyn_info.get("model"):
            return str(ailyn_info["chat_url"]), str(ailyn_info["model"]), True
    except Exception:
        pass
    return f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False


def _build_chat_payload(
    messages: List[Dict[str, str]],
    max_tokens: int,
    temperature: float,
    stream: bool = False,
    model_id: Optional[str] = None,
    is_ailyn: bool = False,
) -> bytes:
    import json
    body: Dict[str, object] = {
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if stream:
        body["stream"] = True
    if is_ailyn and model_id:
        body["model"] = model_id
    else:
        body["cache_prompt"] = True
    return json.dumps(body).encode("utf-8")


def ensure_local_llama_server(wait: bool = False, max_wait_sec: float = 75.0) -> bool:
    """
    Ensures a local LLM server is ready:
    - If 亿灵 (Ailyn) Hub is already running and serving a chat model, reuse it directly
      without spawning a duplicate 32GB llama-server.exe!
    - Otherwise launches MeetingSense's built-in llama.cpp Vulkan server on 127.0.0.1:18080
      with >= 16K unified context (-np 2 --kv-unified -fa off).
    """
    global _LLAMA_SERVER_PROC, _LLAMA_STOPPING
    import subprocess
    import time
    from meeting_copilot.config import DATA_DIR

    # Priority 1: Reuse running Ailyn Hub to avoid double 35B RAM/VRAM allocation
    try:
        from meeting_copilot.agent_bridge.ailyn_hub_adapter import get_active_ailyn_llm
        ailyn_info = get_active_ailyn_llm()
        if ailyn_info:
            return True
    except Exception:
        pass

    server_exe, model_path = _find_llama_server_and_model()
    if not server_exe or not model_path:
        return False

    proc = None
    touch_local_llama_activity()
    with _LLAMA_LOCK:
        _LLAMA_STOPPING = False
        _ensure_idle_watchdog_locked()
        if _is_llama_server_healthy(timeout=0.5):
            cur_ctx = _get_running_llama_n_ctx(timeout=0.8)
            if cur_ctx == 0 or cur_ctx >= _TARGET_LLAMA_CTX:
                touch_local_llama_activity()
                return True
            print(f"[LLM] Running llama-server n_ctx={cur_ctx} < {_TARGET_LLAMA_CTX}, restarting with 16K unified KV...")
            if _LLAMA_SERVER_PROC is not None and _LLAMA_SERVER_PROC.poll() is None:
                _terminate_managed_llama_locked()
            else:
                if not _terminate_external_llama_on_port(_LLAMA_SERVER_PORT):
                    # Cannot terminate external server; gracefully degrade to using it
                    return True
            t_wait_stop = time.time()
            while (time.time() - t_wait_stop) < 3.0 and _is_llama_server_healthy(timeout=0.3):
                time.sleep(0.25)

        if _LLAMA_STOPPING:
            return False
        if _LLAMA_SERVER_PROC is None or _LLAMA_SERVER_PROC.poll() is not None:
            no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            log_file = None
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                log_path = DATA_DIR / "llama_server.log"
                if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
                    bak_path = DATA_DIR / "llama_server.log.1"
                    try:
                        os.replace(str(log_path), str(bak_path))
                    except Exception:
                        pass
                log_file = open(log_path, "a", encoding="utf-8", errors="replace")
            except Exception:
                log_file = None
            try:
                _LLAMA_SERVER_PROC = subprocess.Popen(
                    [
                        str(server_exe),
                        "-m", str(model_path),
                        "--host", "127.0.0.1",
                        "--port", str(_LLAMA_SERVER_PORT),
                        "-ngl", "99",
                        "-c", "16384",
                        "-np", "2",
                        "--kv-unified",
                        "-fa", "off",
                        "--reasoning-budget", "0",
                    ],
                    cwd=str(server_exe.parent),
                    stdout=subprocess.DEVNULL,
                    stderr=log_file if log_file is not None else subprocess.DEVNULL,
                    creationflags=no_win,
                )
                _assign_job_kill_on_close(_LLAMA_SERVER_PROC.pid)
            except Exception as e:
                print(f"[LLM] Failed to start llama-server: {e}")
                return False
            finally:
                if log_file is not None:
                    try:
                        log_file.close()
                    except Exception:
                        pass
        proc = _LLAMA_SERVER_PROC

    if not wait:
        return True

    t0 = time.time()
    while (time.time() - t0) < max_wait_sec:
        if _LLAMA_STOPPING:
            return False
        if proc is not None and proc.poll() is not None:
            return False
        if _is_llama_server_healthy(timeout=0.8):
            return True
        time.sleep(0.8)
    return False


def stop_local_llama_server() -> None:
    """Stops managed llama-server.exe processes (main LLM + local CPU translator) cleanly on exit."""
    global _LLAMA_STOPPING
    with _LLAMA_LOCK:
        _LLAMA_STOPPING = True
        _terminate_managed_llama_locked()
    try:
        from meeting_copilot.agent_bridge.local_translator import stop_local_translator_server
        stop_local_translator_server()
    except Exception:
        pass


atexit.register(stop_local_llama_server)


def sync_speaker_rename_in_ai_minutes(item_data: Dict[str, object], old_name: str, new_name: str) -> bool:
    """
    Replaces occurrences of `old_name` (and English 'Speaker N' alias for '发言人 N') with `new_name`
    inside ai_minutes.md atomically, avoiding partial numeric prefix corruption (e.g. '发言人 1' vs '发言人 10').
    """
    old_n = (old_name or "").strip()
    new_n = (new_name or "").strip()
    if not old_n or not new_n or old_n == new_n:
        return False
    p = ai_minutes_path(item_data)
    if not p or not p.exists():
        return False
    try:
        from meeting_copilot.config import _atomic_write_text
        raw = p.read_text(encoding="utf-8", errors="ignore")
        updated = raw
        aliases = [old_n]
        m = re.match(r"^发言人\s*(\d+)$", old_n)
        if m:
            aliases.extend([f"发言人{m.group(1)}", f"Speaker {m.group(1)}", f"Speaker{m.group(1)}"])
        for alias in aliases:
            if alias and alias[-1].isdigit():
                pat = re.compile(re.escape(alias) + r"(?!\d)")
            else:
                pat = re.compile(re.escape(alias))
            updated = pat.sub(lambda _m, rep=new_n: rep, updated)
        if updated != raw:
            _atomic_write_text(p, updated)
            return True
    except Exception as e:
        print(f"[Bridge] sync_speaker_rename_in_ai_minutes error: {e}")
    return False


def has_meaningful_meeting_content(
    clean_segs: List[Dict[str, object]],
    slides: List[Dict[str, object]],
) -> bool:
    """
    Returns True only if the session contains enough actual speech or slide text
    to justify generating meeting minutes (prevents hallucinating minutes on empty/noise runs).
    """
    speech_chars = sum(len(_norm(str(s.get("text", "")))) for s in (clean_segs or []))
    slide_chars = sum(len(_norm(str(sl.get("ocr_text", "")))) for sl in (slides or []))
    return speech_chars >= 12 or slide_chars >= 25


def _truncate_budget(text: str, max_chars: int) -> str:
    """Caps long transcript/OCR blocks to keep prompts well inside the active context window."""
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.7)
    tail = max_chars - head - 32
    return text[:head] + "\n... [中间部分过长已省略] ...\n" + text[-max(0, tail):]


def _is_refusal_no_valid_content(md: str) -> bool:
    cleaned = re.sub(r"\s+", " ", (md or "")).strip()
    return cleaned == "NO_VALID_CONTENT" or (len(cleaned) < 120 and "NO_VALID_CONTENT" in cleaned)


MINUTES_TEMPLATES: Dict[str, Dict[str, str]] = {
    "general": {
        "id": "general",
        "label_zh": "通用标准纪要",
        "label_en": "General Standard",
        "prompt_zh": (
            "请将下方会议转写与板书 OCR 提炼为精炼、高密度的结构化中文会议纪要（结论先行，严禁废话与流水账复述）：\n"
            "1. 第一行：`# 会议主旨标题`（≤18字）\n"
            "2. **## 会议核心速览**：2~3 句话概括背景、核心内容与结论。\n"
            "3. **## 核心议题与结论**：按 1~4 个议题归纳（`### 议题一：...`），每议题 2~4 条精炼要点（关键论点/数据/时间锚点如 `[01:23]` + **【结论】**）。\n"
            "4. **## 待办事项**：Markdown 表格 `| 待办任务 | 责任人 | 优先级 | 状态 |`（无明确派发待办则用一句话说明“暂无明确派发待办”，勿硬凑）。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the meeting transcript and slide OCR below into concise, structured English meeting minutes (conclusion-first):\n"
            "1. First line: `# Meeting Title` (<= 10 words)\n"
            "2. **## Executive Summary**: 2-3 sentences covering context, core discussion, and key outcome.\n"
            "3. **## Key Topics & Decisions**: Group into 1-4 topics (`### Topic 1: ...`), each with 2-4 sharp bullets (key points/data/time anchors like `[01:23]` + **[Decision]**).\n"
            "4. **## Action Items**: Markdown table `| Task | Owner | Priority | Status |` (if no explicit tasks were assigned, write one line: \"No explicit action items assigned.\").{speaker_sec}"
        ),
    },
    "weekly": {
        "id": "weekly",
        "label_zh": "项目周会",
        "label_en": "Weekly Sync",
        "prompt_zh": (
            "请按「项目周会」标准提炼下方会议内容（结论与进度优先，保留具体指标与时间锚点如 `[01:23]`）：\n"
            "1. 第一行：`# 项目周会主旨标题`（≤18字）\n"
            "2. **## 本周进展与核心产出**：分点列出已完成里程碑、关键数据与交付物。\n"
            "3. **## 风险阻塞与跨组协调**：列出当前卡点、风险等级、影响范围及应对结论（无则写“暂无明显阻塞”）。\n"
            "4. **## 下周计划与待办跟踪**：Markdown 表格 `| 待办任务 | 责任人 | 截止时间/优先级 | 状态 |`。\n"
            "5. **## 关键决策记录**：列出本次周会确认的排期、资源或方案调整。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the meeting below as a **Weekly Project Sync** report (preserve metrics and `[MM:SS]` anchors):\n"
            "1. First line: `# Weekly Sync Title` (<= 10 words)\n"
            "2. **## Progress & Key Deliverables**: Bulleted completed milestones and metrics.\n"
            "3. **## Risks, Blockers & Dependencies**: Current blockers, impact, and mitigation decisions.\n"
            "4. **## Next Week Plan & Action Items**: Markdown table `| Task | Owner | Priority/DDL | Status |`.\n"
            "5. **## Key Decisions**: Confirmed schedule, scope, or resource decisions.{speaker_sec}"
        ),
    },
    "client": {
        "id": "client",
        "label_zh": "客户商务洽谈",
        "label_en": "Client / Sales Call",
        "prompt_zh": (
            "请按「客户商务洽谈」标准提炼下方会议内容（聚焦客户诉求、报价/商务条款与推进节点，保留时间锚点如 `[01:23]`）：\n"
            "1. 第一行：`# 客户沟通主旨标题`（≤18字）\n"
            "2. **## 客户背景与核心诉求**：概括客户痛点、目标场景与核心关切。\n"
            "3. **## 方案演示与商务要点**：提炼我方方案响应、客户反馈、价格/合同/排期关注点及共识。\n"
            "4. **## 异议与待确认事项**：列出客户顾虑、竞争对比或需内部评估的问题。\n"
            "5. **## 下一步推进计划 (Next Steps)**：Markdown 表格 `| 跟进事项 | 责任人 | 目标时间 | 状态 |`。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the meeting below as a **Client / Business Call** summary (preserve `[MM:SS]` anchors):\n"
            "1. First line: `# Client Call Title` (<= 10 words)\n"
            "2. **## Client Needs & Pain Points**: Core requirements, use cases, and priorities.\n"
            "3. **## Solution & Commercial Highlights**: Proposed solution, client feedback, pricing/timeline agreements.\n"
            "4. **## Objections & Open Questions**: Concerns, risks, or items needing follow-up verification.\n"
            "5. **## Next Steps**: Markdown table `| Follow-up Action | Owner | Target Date | Status |`.{speaker_sec}"
        ),
    },
    "tech_review": {
        "id": "tech_review",
        "label_zh": "产研技术评审",
        "label_en": "Tech / Design Review",
        "prompt_zh": (
            "请按「产研技术评审」标准提炼下方会议内容（保留架构术语、接口/性能数据与时间锚点如 `[01:23]`）：\n"
            "1. 第一行：`# 技术评审主旨标题`（≤18字）\n"
            "2. **## 评审背景与目标**：简述本次评审的需求/架构范围与核心目标。\n"
            "3. **## 技术方案与核心讨论**：按模块/议题归纳设计方案、方案对比、性能/兼容性/安全讨论与 **【评审结论】**。\n"
            "4. **## 遗留风险与技术债**：列出待压测、待验证或需降级兜底的技术风险。\n"
            "5. **## 研发改造与联调待办**：Markdown 表格 `| 改造项 | 责任人 | 优先级 | 状态 |`。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the meeting below as an **Engineering / Technical Review** (preserve exact terms, metrics, and `[MM:SS]` anchors):\n"
            "1. First line: `# Tech Review Title` (<= 10 words)\n"
            "2. **## Scope & Objectives**: Problem statement and review goals.\n"
            "3. **## Architecture & Technical Discussions**: Key design trade-offs, benchmarks, edge cases, and **[Review Decisions]**.\n"
            "4. **## Technical Risks & Fallbacks**: Open risks, compatibility concerns, or verification items.\n"
            "5. **## Engineering Action Items**: Markdown table `| Task | Owner | Priority | Status |`.{speaker_sec}"
        ),
    },
    "interview": {
        "id": "interview",
        "label_zh": "面试评估",
        "label_en": "Interview Evaluation",
        "prompt_zh": (
            "请按「面试评估」标准提炼下方对话内容（客观还原候选人表现，保留关键问答细节与时间锚点如 `[01:23]`）：\n"
            "1. 第一行：`# 面试评估：候选人/岗位主题`（≤18字）\n"
            "2. **## 候选人概况与岗位匹配度**：2~3 句话概括候选人核心经历、强项与目标岗位契合度。\n"
            "3. **## 专业能力与项目深挖**：按考察维度归纳（如架构/业务/编码/沟通），列举具体案例表现、**【亮点】**与**【待考察/短板】**（附 `[MM:SS]`）。\n"
            "4. **## 潜在风险与待核实项**：列出回答模糊、深度不足、薪资/到岗时间或需背调/下轮重点追问的问题。\n"
            "5. **## 综合建议与后续流程**：Markdown 表格 `| 评估项 / 跟进事项 | 结论 / 建议 | 责任人 | 状态 |`（明确给出建议进入下轮 / 待定 / 不建议推进的客观依据）。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the interview below into an objective **Interview Evaluation** report (preserve `[MM:SS]` anchors):\n"
            "1. First line: `# Interview Evaluation: Role / Candidate` (<= 10 words)\n"
            "2. **## Candidate Overview & Role Fit**: 2-3 sentences summarizing background and fit.\n"
            "3. **## Competency & Project Deep-Dive**: Group by competency areas with concrete evidence, **[Strengths]**, and **[Gaps]** (`[MM:SS]`).\n"
            "4. **## Risks & Follow-Up Questions**: Ambiguous points, concerns, or topics for the next round.\n"
            "5. **## Hiring Recommendation & Next Steps**: Markdown table `| Area / Follow-up | Assessment / Action | Owner | Status |`.{speaker_sec}"
        ),
    },
    "lecture": {
        "id": "lecture",
        "label_zh": "讲座学习",
        "label_en": "Lecture & Study Notes",
        "prompt_zh": (
            "请按「讲座学习笔记」标准提炼下方语音与板书内容（结构清晰、便于复盘吸收，保留术语、案例与时间锚点如 `[01:23]`）：\n"
            "1. 第一行：`# 学习笔记：核心主题`（≤18字）\n"
            "2. **## 主题脉络与核心收获**：2~3 句话概括本次分享/课程的核心论点与整体框架。\n"
            "3. **## 核心知识点与方法论**：按 2~5 个模块展开（`### 模块一：...`），提炼关键概念、步骤/公式/对比结论与板书要点（附 `[MM:SS]`）。\n"
            "4. **## 精彩案例与金句摘录**：摘录最具启发性的真实案例、数据或核心观点。\n"
            "5. **## 课后延伸与实践清单**：Markdown 表格 `| 复盘 / 实践项 | 关联知识点 | 优先级 | 状态 |`。{speaker_sec}"
        ),
        "prompt_en": (
            "Synthesize the lecture/talk and slides below into structured **Lecture & Study Notes** (preserve terms, examples, and `[MM:SS]` anchors):\n"
            "1. First line: `# Study Notes: Topic` (<= 10 words)\n"
            "2. **## Overview & Main Takeaways**: 2-3 sentences capturing the core thesis and framework.\n"
            "3. **## Key Concepts & Methodologies**: 2-5 structured modules (`### Module 1: ...`) covering definitions, steps, and slide highlights.\n"
            "4. **## Notable Examples & Quotes**: Memorable case studies, data points, or key insights.\n"
            "5. **## Review & Practice Checklist**: Markdown table `| Practice / Review Item | Related Concept | Priority | Status |`.{speaker_sec}"
        ),
    },
    "executive": {
        "id": "executive",
        "label_zh": "高层极简决策",
        "label_en": "Executive Brief",
        "prompt_zh": (
            "请按「高层极简决策」风格输出超精炼中文纪要（全文严格控制在 300 字以内，直击结论，零废话）：\n"
            "1. 第一行：`# 决策主旨标题`（≤15字）\n"
            "2. **## 一句话结论**：1~2 句话给出核心定论。\n"
            "3. **## 关键决策**：最多 3~5 条短句（每条 ≤30 字，附时间锚点如 `[01:23]`）。\n"
            "4. **## 核心待办**：Markdown 表格 `| 待办任务 | 责任人 | 优先级 | 状态 |`（最多 4 行，无则一句话说明）。"
        ),
        "prompt_en": (
            "Output an **Ultra-Concise Executive Brief** (strictly <= 200 words, zero fluff):\n"
            "1. First line: `# Executive Brief Title` (<= 8 words)\n"
            "2. **## Bottom Line**: 1-2 sentences stating the core outcome.\n"
            "3. **## Key Decisions**: 3-5 crisp bullets with `[MM:SS]` anchors.\n"
            "4. **## Top Action Items**: Markdown table `| Task | Owner | Priority | Status |` (max 4 rows)."
        ),
    },
}


def get_minutes_template_options(en_mode: bool = False) -> List[Tuple[str, str]]:
    """Returns ordered (template_id, localized_label) pairs for UI selectors."""
    key = "label_en" if en_mode else "label_zh"
    return [(tid, meta[key]) for tid, meta in MINUTES_TEMPLATES.items()]


def _split_transcript_chunks(raw_transcript: str, chunk_chars: int = 6000, overlap_lines: int = 2) -> List[str]:
    """Splits a long transcript on line boundaries into ~chunk_chars blocks with overlap_lines overlap."""
    lines = raw_transcript.splitlines()
    if not lines:
        return []
    chunks: List[str] = []
    start = 0
    n = len(lines)
    while start < n:
        cur_lines: List[str] = []
        cur_len = 0
        idx = start
        while idx < n:
            ln = lines[idx]
            if cur_lines and (cur_len + len(ln) + 1) > chunk_chars:
                break
            cur_lines.append(ln)
            cur_len += len(ln) + 1
            idx += 1
        chunks.append("\n".join(cur_lines))
        if idx >= n:
            break
        start = max(start + 1, idx - overlap_lines)
    return chunks


def _strip_streaming_think(raw: str) -> str:
    """Strips completed <think>...</think> blocks and hides an in-progress unclosed <think> block."""
    if not raw:
        return ""
    s = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE)
    open_idx = s.lower().find("<think>")
    if open_idx >= 0:
        s = s[:open_idx]
    return s.lstrip()


def _sample_transcript_for_fast(raw_transcript: str, budget_chars: int = 6000) -> str:
    """Fast-brief transcript sampler: keeps full text when <= budget, else head + evenly sampled middle + tail."""
    if len(raw_transcript) <= budget_chars:
        return raw_transcript
    lines = raw_transcript.splitlines()
    if len(lines) <= 20:
        return _truncate_budget(raw_transcript, budget_chars)
    head_n = max(6, len(lines) // 6)
    tail_n = max(6, len(lines) // 6)
    head_lines = lines[:head_n]
    tail_lines = lines[-tail_n:]
    mid_lines = lines[head_n:-tail_n]
    step = max(1, len(mid_lines) // 24)
    sampled_mid = mid_lines[::step]
    combined = "\n".join(head_lines + ["..."] + sampled_mid + ["..."] + tail_lines)
    return _truncate_budget(combined, budget_chars)


def _call_local_llama_chat(
    system_content: str,
    user_content: str,
    max_tokens: int = 1200,
    temperature: float = 0.2,
    timeout: float = 180.0,
    max_429_retries: int = 4,
) -> Optional[str]:
    import urllib.request
    import json

    def _run_once(chat_url: str, model_id: Optional[str], is_ailyn: bool) -> Optional[str]:
        payload = _build_chat_payload(
            messages=[
                {"role": "system", "content": system_content},
                {"role": "user", "content": user_content},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            stream=False,
            model_id=model_id,
            is_ailyn=is_ailyn,
        )
        req = urllib.request.Request(
            chat_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if is_ailyn:
            from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
            with llama_request_guard():
                with urlopen_ailyn_polite(req, timeout=timeout, max_429_retries=max_429_retries) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                    md = str(res["choices"][0]["message"].get("content") or "").strip()
                    return _strip_streaming_think(md).strip()
        with llama_request_guard():
            with _urlopen_local(req, timeout=timeout) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                md = str(res["choices"][0]["message"].get("content") or "").strip()
                return _strip_streaming_think(md).strip()

    chat_url, model_id, is_ailyn = _resolve_active_llm_endpoint()
    try:
        return _run_once(chat_url, model_id, is_ailyn)
    except Exception as e:
        if is_ailyn:
            print(f"[LLM] Ailyn Hub chat failed ({e}); seamlessly falling back to built-in 18080...")
            try:
                from meeting_copilot.agent_bridge.ailyn_hub_adapter import invalidate_ailyn_cache
                invalidate_ailyn_cache(cooldown_sec=60.0)
            except Exception:
                pass
            if ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                return _run_once(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False)
        raise


def _stream_local_llama_chat(
    system_content: str,
    user_content: str,
    max_tokens: int = 1200,
    temperature: float = 0.2,
    timeout: float = 180.0,
    on_delta: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    throttle_sec: float = 0.07,
) -> Optional[str]:
    """
    Streams chat completions via SSE (`stream: true`) from Ailyn Hub or built-in local llama-server.
    Throttles UI delta callbacks cleanly, hides <think> blocks, and supports instant cancellation.
    """
    import urllib.request
    import json
    import time

    if cancel_event is not None and cancel_event.is_set():
        return None

    def _stream_once(chat_url: str, model_id: Optional[str], is_ailyn: bool) -> Optional[str]:
        payload = _build_chat_payload(
            messages=[
                {"role": "system", "content": system_content},
                {"role": "user", "content": user_content},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
            model_id=model_id,
            is_ailyn=is_ailyn,
        )
        req = urllib.request.Request(
            chat_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        raw_chunks: List[str] = []
        last_emit = 0.0
        last_emitted_len = 0

        def _open_stream():
            if is_ailyn:
                from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                return urlopen_ailyn_polite(req, timeout=timeout, cancel_event=cancel_event, max_429_retries=4)
            return _urlopen_local(req, timeout=timeout)

        with llama_request_guard():
            with _open_stream() as resp:
                for raw_line in resp:
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        evt = json.loads(data_str)
                    except Exception:
                        continue
                    choices = evt.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if not piece:
                        continue
                    raw_chunks.append(str(piece))
                    if on_delta is not None:
                        now_m = time.monotonic()
                        if (now_m - last_emit) >= throttle_sec:
                            clean_now = _strip_streaming_think("".join(raw_chunks))
                            if len(clean_now) > last_emitted_len:
                                last_emit = now_m
                                last_emitted_len = len(clean_now)
                                try:
                                    on_delta(clean_now)
                                except Exception:
                                    pass

        if cancel_event is not None and cancel_event.is_set():
            return None
        final_clean = _strip_streaming_think("".join(raw_chunks)).strip()
        if final_clean and on_delta is not None and len(final_clean) != last_emitted_len:
            try:
                on_delta(final_clean)
            except Exception:
                pass
        return final_clean or None

    chat_url, model_id, is_ailyn = _resolve_active_llm_endpoint()
    try:
        return _stream_once(chat_url, model_id, is_ailyn)
    except Exception as e:
        if is_ailyn and not (cancel_event is not None and cancel_event.is_set()):
            print(f"[LLM] Ailyn Hub stream failed ({e}); seamlessly falling back to built-in 18080...")
            try:
                from meeting_copilot.agent_bridge.ailyn_hub_adapter import invalidate_ailyn_cache
                invalidate_ailyn_cache(cooldown_sec=60.0)
            except Exception:
                pass
            if ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                return _stream_once(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False)
        raise


def _build_minutes_context_prefix(
    clean_segs: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    started_at: str,
    duration_str: str,
    is_en_mode: bool,
    transcript_budget: int = 14000,
    use_fast_sampler: bool = False,
) -> Tuple[str, str, str, str]:
    """
    Builds a KV-cache-friendly shared context prefix (`Time/Duration + <TRANSCRIPT> + <SLIDES>`)
    so Stage 2 full minutes reuses Stage 1 fast brief's prompt prefill cache in llama-server.
    Returns (system_content, raw_transcript, slides_txt, context_prefix).
    """
    raw_transcript = "\n".join(
        f"[{fmt_ts(g['start'])}] {g['speaker']}：{g['text']}"
        + (f" ({'English translation: ' if is_en_mode else '中文翻译：'}{g['translation']})" if g.get("translation") else "")
        for g in clean_segs
    ) or ("(No speech recorded)" if is_en_mode else "（无语音发言）")
    raw_slides = "\n\n".join(
        f"--- Slide {sl.get('slide_index')} ({fmt_ts(float(sl.get('timestamp_sec') or 0))}) ---\n{sl.get('ocr_text', '')}"
        if is_en_mode
        else f"--- 第 {sl.get('slide_index')} 页（{fmt_ts(float(sl.get('timestamp_sec') or 0))}）---\n{sl.get('ocr_text', '')}"
        for sl in (slides or [])[:30]
    ) or ("(No slides/whiteboard)" if is_en_mode else "（无板书/PPT）")

    slides_txt = _truncate_budget(raw_slides, 4000)
    if use_fast_sampler and len(raw_transcript) > transcript_budget:
        body_text = _sample_transcript_for_fast(raw_transcript, min(transcript_budget, 6000))
    else:
        body_text = _truncate_budget(raw_transcript, transcript_budget)

    if is_en_mode:
        system_content = (
            "You are a senior executive meeting secretary. Output concise, high-density structured English meeting minutes. "
            "Be direct, avoid filler or verbatim repetition, and never fabricate facts."
        )
        context_prefix = (
            f"Time: {started_at}  Duration: {duration_str}\n"
            f"<TRANSCRIPT>\n{body_text}\n</TRANSCRIPT>\n"
            f"<SLIDES>\n{slides_txt}\n</SLIDES>"
        )
    else:
        system_content = "你是资深会议纪要专家，擅长输出精炼、高密度的结构化中文纪要。言简意赅，禁止废话、禁止流水账、绝不编造事实。"
        context_prefix = (
            f"时间：{started_at}　时长：{duration_str}\n"
            f"<TRANSCRIPT>\n{body_text}\n</TRANSCRIPT>\n"
            f"<SLIDES>\n{slides_txt}\n</SLIDES>"
        )
    return system_content, raw_transcript, slides_txt, context_prefix


def _try_local_llm_fast_minutes(
    clean_segs: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    started_at: str,
    duration_str: str,
    language: Optional[str] = None,
    on_delta: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Optional[str]:
    """
    Stage 1 ultra-fast 200-300 char streaming executive preview via local llama-server SSE.
    Shares the exact system prompt & <TRANSCRIPT>/<SLIDES> prefix with Stage 2 for KV-cache reuse.
    """
    if not has_meaningful_meeting_content(clean_segs, slides):
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    from meeting_copilot.i18n import get_language

    lang_code = str(language or get_language() or "zh").strip().lower()
    is_en_mode = lang_code.startswith("en")
    system_content, raw_transcript, _, context_prefix = _build_minutes_context_prefix(
        clean_segs,
        slides,
        started_at,
        duration_str,
        is_en_mode=is_en_mode,
        transcript_budget=14000,
        use_fast_sampler=True,
    )
    if is_en_mode:
        fast_instruction = (
            "Output a **200-word Ultra-Fast Brief** based on the transcript and slides above (direct, zero fluff):\n"
            "1. First line: `# Meeting Title` (<= 8 words)\n"
            "2. **## Bottom Line**: 1-2 crisp sentences capturing the core conclusion.\n"
            "3. **## Key Highlights**: 3-5 short bullet points with `[MM:SS]` anchors.\n"
            "4. **## Immediate Actions**: 1-3 short bullets (or one line if none)."
        )
    else:
        fast_instruction = (
            "请基于上方会议转写与板书，输出一份 **200~300 字极速速览版纪要**（结论先行，极度精炼，严禁流水账）：\n"
            "1. 第一行：`# 会议主旨标题`（≤16字）\n"
            "2. **## 一句话结论**：1~2 句话直击本次会议核心主题与定论。\n"
            "3. **## 核心要点**：3~5 条极简要点（每条 ≤30 字，附时间锚点如 `[01:23]`）。\n"
            "4. **## 关键待办**：仅列出明确待办（1~3 条短句；若无明确待办则用一句话说明“暂无明确待办”）。"
        )
    user_prompt = f"{context_prefix}\n\n{fast_instruction}"

    if ensure_local_llama_server(wait=True, max_wait_sec=90.0):
        try:
            md = _stream_local_llama_chat(
                system_content,
                user_prompt,
                max_tokens=420,
                temperature=0.15,
                timeout=90.0,
                on_delta=on_delta,
                cancel_event=cancel_event,
            )
            if md and _is_refusal_no_valid_content(md):
                return None
            if md and len(md) >= 20:
                return md
        except Exception as e:
            print(f"[LLM] Fast brief stream error: {e}")
    return None


def _try_local_llm_minutes(
    clean_segs: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    started_at: str,
    duration_str: str,
    language: Optional[str] = None,
    template_id: str = "general",
    on_delta: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Optional[str]:
    """
    Queries the built-in llama.cpp Vulkan server (16K unified ctx, with Map-Reduce for >14K-char meetings)
    or local Ollama to synthesize executive-ready Markdown meeting minutes.
    Supports optional SSE streaming (`on_delta`) and instant cancellation (`cancel_event`).
    """
    if not has_meaningful_meeting_content(clean_segs, slides):
        return None
    if cancel_event is not None and cancel_event.is_set():
        return None
    import urllib.request
    import json
    from meeting_copilot.i18n import get_language

    lang_code = str(language or get_language() or "zh").strip().lower()
    is_en_mode = lang_code.startswith("en")
    tpl_id = template_id if template_id in MINUTES_TEMPLATES else "general"
    tpl = MINUTES_TEMPLATES[tpl_id]

    system_content, raw_transcript, slides_txt, direct_context_prefix = _build_minutes_context_prefix(
        clean_segs,
        slides,
        started_at,
        duration_str,
        is_en_mode=is_en_mode,
        transcript_budget=14000,
        use_fast_sampler=False,
    )
    unique_speakers = {str(g.get("speaker") or "发言人 1") for g in clean_segs}
    multi_speaker = len(unique_speakers) >= 2

    if is_en_mode:
        speaker_sec = (
            "\n5. **## Speaker Perspectives**: 1 concise sentence per speaker summarizing their key stance."
            if (multi_speaker and tpl_id != "executive")
            else ""
        )
        tpl_body = tpl["prompt_en"].format(speaker_sec=speaker_sec)
    else:
        speaker_sec = (
            "\n5. **## 各方观点**：每位主要发言人 1 句话概括核心立场。"
            if (multi_speaker and tpl_id != "executive")
            else ""
        )
        tpl_body = tpl["prompt_zh"].format(speaker_sec=speaker_sec)

    def _build_final_prompt(body_text: str, tag_name: str = "TRANSCRIPT") -> str:
        if is_en_mode:
            return (
                f"Time: {started_at}  Duration: {duration_str}\n"
                f"<{tag_name}>\n{body_text}\n</{tag_name}>\n"
                f"<SLIDES>\n{slides_txt}\n</SLIDES>\n\n"
                f"{tpl_body}"
            )
        return (
            f"时间：{started_at}　时长：{duration_str}\n"
            f"<{tag_name}>\n{body_text}\n</{tag_name}>\n"
            f"<SLIDES>\n{slides_txt}\n</SLIDES>\n\n"
            f"{tpl_body}"
        )

    # Adaptive output token budget (600..1800; tighter for executive brief)
    if tpl_id == "executive":
        target_max_tokens = 600
    elif len(raw_transcript) < 1200:
        target_max_tokens = 680
    elif len(raw_transcript) < 5000:
        target_max_tokens = 1100
    else:
        target_max_tokens = 1800

    # KV-cache-friendly direct prompt shares the exact prefix with Stage 1 fast brief
    user_prompt = f"{direct_context_prefix}\n\n{tpl_body}"

    # 1. Preferred: Built-in llama.cpp Vulkan server (16K unified ctx)
    if ensure_local_llama_server(wait=True, max_wait_sec=90.0):
        try:
            if cancel_event is not None and cancel_event.is_set():
                return None
            if len(raw_transcript) <= 14000:
                if on_delta is not None or cancel_event is not None:
                    md = _stream_local_llama_chat(
                        system_content,
                        user_prompt,
                        max_tokens=target_max_tokens,
                        temperature=0.2,
                        timeout=180.0,
                        on_delta=on_delta,
                        cancel_event=cancel_event,
                    )
                else:
                    md = _call_local_llama_chat(
                        system_content,
                        user_prompt,
                        max_tokens=target_max_tokens,
                        temperature=0.2,
                        timeout=180.0,
                    )
                if md and _is_refusal_no_valid_content(md):
                    return None
                if md and len(md) >= 20:
                    return md
            else:
                # Two-stage Map-Reduce for long meetings (> 14,000 chars)
                chunks = _split_transcript_chunks(raw_transcript, chunk_chars=6000, overlap_lines=2)
                map_notes: List[str] = []
                for ci, ch in enumerate(chunks, 1):
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    if is_en_mode:
                        map_prompt = (
                            f"Extract ALL substantive topics, decisions, exact metrics/numbers, `[MM:SS]` time anchors, "
                            f"speaker stances, and action items from Segment {ci}/{len(chunks)} below. "
                            f"If this segment contains ONLY trivial small-talk/chitchat with zero business value, reply exactly `NO_VALID_CONTENT`.\n\n"
                            f"<SEGMENT_{ci}>\n{ch}\n</SEGMENT_{ci}>"
                        )
                    else:
                        map_prompt = (
                            f"请从下方会议第 {ci}/{len(chunks)} 段转写中，完整提取所有实质性议题、明确决策、关键数据指标、发言人立场、`[MM:SS]` 时间锚点与待办事项（严禁遗漏任何决策或待办）。"
                            f"若本段纯属无实质意义的闲聊/寒暄，仅输出 `NO_VALID_CONTENT`。\n\n"
                            f"<SEGMENT_{ci}>\n{ch}\n</SEGMENT_{ci}>"
                        )
                    note = _call_local_llama_chat(
                        system_content,
                        map_prompt,
                        max_tokens=900,
                        temperature=0.15,
                        timeout=180.0,
                    )
                    if not note or _is_refusal_no_valid_content(note):
                        continue
                    map_notes.append(f"### Part {ci}\n{note}")

                if not map_notes or (cancel_event is not None and cancel_event.is_set()):
                    return None

                merged_notes = _truncate_budget("\n\n".join(map_notes), 14000)
                reduce_prompt = _build_final_prompt(merged_notes, "SEGMENT_SUMMARIES")
                user_prompt = reduce_prompt
                if on_delta is not None or cancel_event is not None:
                    md = _stream_local_llama_chat(
                        system_content,
                        reduce_prompt,
                        max_tokens=target_max_tokens,
                        temperature=0.2,
                        timeout=180.0,
                        on_delta=on_delta,
                        cancel_event=cancel_event,
                    )
                else:
                    md = _call_local_llama_chat(
                        system_content,
                        reduce_prompt,
                        max_tokens=target_max_tokens,
                        temperature=0.2,
                        timeout=180.0,
                    )
                if md and _is_refusal_no_valid_content(md):
                    return None
                if md and len(md) >= 20:
                    return md
        except Exception as e:
            print(f"[LLM] llama-server inference error: {e}")

    if cancel_event is not None and cancel_event.is_set():
        return None

    # 2. Fallback: Local Ollama server (http://127.0.0.1:11434) if installed
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
        with _urlopen_local(req, timeout=0.35) as resp:
            tags_data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("name") for m in tags_data.get("models", []) if m.get("name")]
        if models:
            chosen_model = models[0]
            for pref in ("qwen", "llama", "deepseek", "gemma"):
                matched = next((m for m in models if pref in m.lower()), None)
                if matched:
                    chosen_model = matched
                    break
            payload = json.dumps({
                "model": chosen_model,
                "prompt": user_prompt,
                "stream": False,
            }).encode("utf-8")
            gen_req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _urlopen_local(gen_req, timeout=90.0) as gen_resp:
                result = json.loads(gen_resp.read().decode("utf-8"))
                md = str(result.get("response", "")).strip()
                md = re.sub(r"<think>.*?</think>", "", md, flags=re.DOTALL).strip()
                if _is_refusal_no_valid_content(md):
                    return None
                if md and len(md) >= 20:
                    return md
    except Exception:
        pass
    return None


def auto_generate_and_save_minutes(
    session_dir: Path,
    session_id: str,
    started_at: str,
    duration_str: str,
    transcripts: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    slides_pdf_path: Optional[str] = None,
    language: Optional[str] = None,
    template_id: str = "general",
    on_delta: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Optional[Path]:
    """
    Automatically generates and saves ai_minutes.md right when recording ends,
    ONLY if the session actually has meaningful speech or slide content.
    If there is no meaningful content, removes any stale ai_minutes.md and returns None.
    """
    import json
    import time
    clean_segs = clean_transcripts(transcripts)
    out_file = session_dir / AI_MINUTES_FILENAME

    # Do NOT generate fake minutes when there is no meaningful input!
    if not has_meaningful_meeting_content(clean_segs, slides):
        if out_file.exists():
            try:
                out_file.unlink()
            except Exception:
                pass
        return None

    # 1. Smart Title Inference
    title = _infer_smart_title(clean_segs, slides, started_at)

    tpl_id = template_id if template_id in MINUTES_TEMPLATES else "general"
    # Try local LLM first
    llm_md = _try_local_llm_minutes(
        clean_segs,
        slides,
        started_at,
        duration_str,
        language=language,
        template_id=tpl_id,
        on_delta=on_delta,
        cancel_event=cancel_event,
    )
    if cancel_event is not None and cancel_event.is_set():
        return None
    if llm_md:
        for line in llm_md.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()[:36]
                break
        md_content = llm_md
    else:
        # 2. Speakers breakdown
        spk_counts: Dict[str, int] = {}
        total_chars = 0
        for seg in clean_segs:
            s = str(seg.get("speaker", "发言人 1"))
            t = str(seg.get("text", ""))
            spk_counts[s] = spk_counts.get(s, 0) + len(t)
            total_chars += len(t)

        speaker_list = []
        for s, c in sorted(spk_counts.items(), key=lambda x: x[1], reverse=True):
            pct = (c / total_chars * 100) if total_chars else 0
            speaker_list.append(f"- **{s}**（发言字数占比约 {pct:.0f}%）")

        # 3. Discussion Points
        discussion_points = []
        for seg in clean_segs:
            spk = seg.get("speaker", "发言人")
            txt = seg.get("text", "")
            if len(txt) > 4:
                discussion_points.append(f"- **{spk}**：{txt}")

        # 4. Action items (only if explicitly mentioned!)
        action_keywords = ("需要", "待办", "安排", "负责", "完成", "跟进", "计划", "测试", "优化", "修改", "确认", "下一步", "演示")
        actions = []
        for seg in clean_segs:
            txt = str(seg.get("text", "")).strip()
            spk = str(seg.get("speaker", "发言人 1"))
            if any(k in txt for k in action_keywords):
                actions.append((spk, txt))

        if actions:
            action_rows = [
                "| 序号 | 待办事项 / 跟进内容 | 责任人 | 状态 |",
                "| :---: | :--- | :---: | :---: |",
            ]
            for idx, (spk, act) in enumerate(actions[:6], 1):
                action_rows.append(f"| {idx} | {act[:60]} | {spk} | 进行中 |")
            action_section = "\n".join(action_rows)
        else:
            action_section = "- 本场会议暂无明确待办事项。"

        # 5. Slide OCR excerpts
        slide_excerpts = []
        for sl in (slides or [])[:8]:
            idx = sl.get("slide_index", 1)
            ts = float(sl.get("timestamp_sec") or 0)
            mins, secs = int(ts // 60), int(ts % 60)
            ocr = str(sl.get("ocr_text", "")).replace("\n", "  ").strip()
            if ocr:
                slide_excerpts.append(f"- **第 {idx} 页 (`{mins:02d}:{secs:02d}`)**：{ocr[:100]}")

        md_content = f"""# {title}

## 一、 会议概述
* **会议主题**：{title}
* **会议时间**：{started_at}（历时 {duration_str}）
* **参会人员**：
{chr(10).join(speaker_list) if speaker_list else "- 参会人"}

---

## 二、 核心议题与发言要点
{chr(10).join(discussion_points[:8]) if discussion_points else "- 详见下方板书或逐字稿记录。"}

---

## 三、 待办事项 (Action Items)
{action_section}
"""
        if slide_excerpts:
            md_content += f"""
---

## 四、 现场板书与演示重点 (共 {len(slides)} 页)
{chr(10).join(slide_excerpts)}
"""

    from meeting_copilot.config import DATA_DIR, _atomic_write_text, update_history_item

    out_file = session_dir / AI_MINUTES_FILENAME
    _atomic_write_text(out_file, md_content)
    try:
        if session_id:
            def _upd_full_meta(old: Dict[str, object]) -> Dict[str, object]:
                merged = {**old, "template_id": tpl_id, "minutes_stage": "full_ready"}
                if not str(old.get("custom_title") or "").strip() and title:
                    merged["title"] = title
                return merged
            update_history_item(session_id, _upd_full_meta)
    except Exception:
        pass

    # Also write a finalized session event so Antigravity or plugins can pick it up
    try:
        event_file = DATA_DIR / "session_finalized.json"
        _atomic_write_text(
            event_file,
            json.dumps({
                "session_id": session_id,
                "title": title,
                "started_at": started_at,
                "duration": duration_str,
                "minutes_path": str(out_file.resolve()),
                "slides_pdf_path": slides_pdf_path,
                "slides_count": len(slides or []),
                "transcripts_count": len(clean_segs),
                "timestamp": time.time(),
            }, ensure_ascii=False, indent=2),
        )
    except Exception:
        pass

    return out_file


def generate_two_stage_minutes(
    session_dir: Path,
    session_id: str,
    started_at: str,
    duration_str: str,
    transcripts: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    slides_pdf_path: Optional[str] = None,
    language: Optional[str] = None,
    template_id: str = "general",
    on_stream_chunk: Optional[Callable[[str, str], None]] = None,
    on_stage_changed: Optional[Callable[[str, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Optional[Path]:
    """
    Two-stage post-meeting summary pipeline for instant UX:
      Stage 1: Stream 200-300 char ultra-fast brief -> save ai_minutes_fast.md (+ initial ai_minutes.md).
      Stage 2: Generate full template minutes in background (reusing KV prefix cache) -> upgrade ai_minutes.md.
    """
    from meeting_copilot.config import _atomic_write_text, update_history_item

    clean_segs = clean_transcripts(transcripts)
    if not has_meaningful_meeting_content(clean_segs, slides):
        if on_stage_changed:
            try:
                on_stage_changed("empty", template_id)
            except Exception:
                pass
        return None

    tpl_id = template_id if template_id in MINUTES_TEMPLATES else "general"
    ev = cancel_event if cancel_event is not None else begin_session_minutes_job(session_id)

    def _emit_stage(st: str) -> None:
        if on_stage_changed:
            try:
                on_stage_changed(st, tpl_id)
            except Exception:
                pass

    # --- Stage 1: Streaming 200-300 char Fast Brief ---
    _emit_stage("streaming_fast")
    if session_id:
        try:
            update_history_item(session_id, lambda old: {**old, "minutes_stage": "streaming_fast", "template_id": tpl_id})
        except Exception:
            pass

    fast_md = _try_local_llm_fast_minutes(
        clean_segs=clean_segs,
        slides=slides,
        started_at=started_at,
        duration_str=duration_str,
        language=language,
        on_delta=(lambda acc: on_stream_chunk("fast", acc)) if on_stream_chunk else None,
        cancel_event=ev,
    )
    if ev.is_set():
        return None

    if fast_md:
        fast_file = session_dir / AI_MINUTES_FAST_FILENAME
        _atomic_write_text(fast_file, fast_md)
        out_file = session_dir / AI_MINUTES_FILENAME
        if not out_file.exists():
            _atomic_write_text(out_file, fast_md)
        fast_title = ""
        for ln in fast_md.splitlines():
            if ln.startswith("# "):
                fast_title = ln[2:].strip()[:36]
                break
        if session_id:
            try:
                def _upd_fast_meta(old: Dict[str, object]) -> Dict[str, object]:
                    merged = {**old, "minutes_stage": "fast_ready", "template_id": tpl_id}
                    if fast_title and not str(old.get("custom_title") or "").strip():
                        merged["title"] = fast_title
                    return merged
                update_history_item(session_id, _upd_fast_meta)
            except Exception:
                pass
        _emit_stage("fast_ready")

    if ev.is_set():
        return None

    # --- Stage 2: Full Template Minutes in Background ---
    _emit_stage("streaming_full")
    if session_id:
        try:
            update_history_item(session_id, lambda old: {**old, "minutes_stage": "streaming_full", "template_id": tpl_id})
        except Exception:
            pass

    res_path = auto_generate_and_save_minutes(
        session_dir=session_dir,
        session_id=session_id,
        started_at=started_at,
        duration_str=duration_str,
        transcripts=transcripts,
        slides=slides,
        slides_pdf_path=slides_pdf_path,
        language=language,
        template_id=tpl_id,
        on_delta=None,  # Full stage runs quietly in background so user can read fast brief without jumpiness
        cancel_event=ev,
    )
    if ev.is_set():
        return None
    _emit_stage("full_ready" if res_path else "error")
    return res_path


def _extract_smart_summary(
    transcripts: List[Dict[str, object]], slides: List[Dict[str, object]]
) -> Dict[str, object]:
    """
    Extracts structured summary points, decisions, and action items from actual speech & OCR,
    aligned with Feishu Minutes and DingTalk AI Listen & Record design patterns.
    """
    clean_segs = [s for s in (transcripts or []) if str(s.get("text", "")).strip()]
    ocr_blocks = [
        str(sl.get("ocr_text", "")).strip()
        for sl in (slides or [])
        if str(sl.get("ocr_text", "")).strip()
    ]

    # 1. Filter filler words / short greeting noises
    filler_set = {"好的", "对", "嗯", "喂", "啊", "收到", "是吧", "那个", "就是说"}
    meaningful_segs = [
        s for s in clean_segs
        if str(s.get("text", "")).strip() not in filler_set and len(str(s.get("text", "")).strip()) >= 2
    ]

    # 2. Executive Summary Highlights (high-density sentences with timestamp & speaker)
    highlights: List[str] = []
    if meaningful_segs:
        # Pick substantive sentences (longer sentences usually convey core proposals)
        top_sentences = sorted(
            meaningful_segs[:16], key=lambda s: len(str(s.get("text", ""))), reverse=True
        )
        for s in top_sentences[:5]:
            t = str(s.get("text", "")).strip()
            spk = str(s.get("speaker", "发言人"))
            ts = fmt_ts(float(s.get("start") or 0))
            highlights.append(f"[{ts}] {spk}：{t}")
    if ocr_blocks:
        for b in ocr_blocks[:2]:
            clean_b = b.replace("\n", " ；")
            highlights.append(f"【板书/演示要点】{clean_b[:80]}")

    if not highlights:
        highlights = ["本次录制期间未检测到有效语音发言或演示文档内容。"]

    # 3. Action Items extraction (Verb phrases + modal verbs)
    action_keywords = (
        "需要", "待办", "安排", "负责", "完成", "跟进", "计划",
        "测试", "优化", "修改", "确认", "下一步", "梳理", "上线", "排期", "落实",
    )
    actions: List[Dict[str, str]] = []
    seen_tasks = set()
    for seg in clean_segs:
        txt = str(seg.get("text", "")).strip()
        spk = str(seg.get("speaker", "发言人 1"))
        # Skip agenda openings
        if any(p in txt for p in ("开会讨论", "今天讨论", "本场会议", "讨论一下", "开个会")):
            continue
        if any(k in txt for k in action_keywords):
            clean_task = txt
            # Extract actionable phrase cleanly
            m = re.search(r"(?:负责|需要|安排|计划|跟进|下一步|梳理|确认|落实)\s*(.*)", txt)
            if m and len(m.group(1)) >= 4:
                clean_task = m.group(1).lstrip("：:，, ")
            else:
                for prefix in ("我觉得", "我们可能", "大概", "然后", "就是", "对，所以", "同意，", "好的，"):
                    if clean_task.startswith(prefix):
                        clean_task = clean_task[len(prefix):].lstrip("，, ")
            if clean_task not in seen_tasks and len(clean_task) >= 4:
                seen_tasks.add(clean_task)
                actions.append({
                    "owner": spk,
                    "task": clean_task,
                    "ddl": "待定",
                    "status": "待跟进",
                })
                if len(actions) >= 8:
                    break

    # 4. Speaker Perspectives
    speaker_views: Dict[str, List[str]] = {}
    for seg in meaningful_segs:
        spk = str(seg.get("speaker", "发言人 1"))
        txt = str(seg.get("text", "")).strip()
        speaker_views.setdefault(spk, []).append(txt)

    speaker_summary: List[str] = []
    for spk, texts in speaker_views.items():
        substantive = [t for t in texts if len(t) >= 6]
        if substantive:
            speaker_summary.append(f"**{spk}**：重点提及「{substantive[0][:40]}」等 {len(texts)} 条研讨内容。")

    return {
        "highlights": highlights,
        "actions": actions,
        "speaker_summary": speaker_summary,
    }


def build_meeting_markdown(
    session_id: str,
    title: str,
    started_at: str,
    ended_at: str,
    duration_str: str,
    transcripts: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    slides_pdf_path: Optional[str] = None,
) -> str:
    """
    Honest meeting record (no fabricated summary / action items).
    The intelligent summary is written by the connected Agent into ai_minutes.md.
    """
    groups = clean_transcripts(transcripts)
    pdf_name = Path(slides_pdf_path).name if slides_pdf_path else "无"

    slide_lines = []
    for sl in slides or []:
        ocr = str(sl.get("ocr_text", "")).replace("\n", " / ").strip()
        slide_lines.append(
            f"- **第 {sl.get('slide_index', 1)} 页 · {fmt_ts(float(sl.get('timestamp_sec', 0)))}**：{ocr}"
        )
    transcript_lines = [
        f"**{g['speaker']}** `{fmt_ts(g['start'])}`  \n{g['text']}"
        + (f"\n> 译：{g['translation']}\n" if g.get("translation") else "\n")
        for g in groups
    ]

    return f"""# {title}

> 时间：{started_at} – {ended_at[11:] if len(ended_at) > 11 else ended_at}　·　时长：{duration_str}　·　发言 {len(groups)} 段　·　板书 {len(slides or [])} 页（{pdf_name}）

## 智能纪要

> 由接入的 Agent（如 Antigravity）生成后保存为同目录下的 `{AI_MINUTES_FILENAME}`。

## 现场板书 / PPT

{chr(10).join(slide_lines) if slide_lines else "- 本场未抓拍到板书或演示文档。"}

## 逐字稿

{chr(10).join(transcript_lines) if transcript_lines else "本场未识别到有效语音。"}
"""


def _legacy_build_meeting_markdown(
    session_id: str,
    title: str,
    started_at: str,
    ended_at: str,
    duration_str: str,
    transcripts: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    slides_pdf_path: Optional[str] = None,
) -> str:
    """Builds clean, well-formatted Markdown meeting minutes without oversized raw images."""
    speaker_counts: Dict[str, int] = {}
    total_words = 0
    for seg in transcripts:
        spk = str(seg.get("speaker", "发言人 1"))
        txt = str(seg.get("text", ""))
        speaker_counts[spk] = speaker_counts.get(spk, 0) + len(txt)
        total_words += len(txt)

    speaker_stat_lines = []
    for spk, count in sorted(speaker_counts.items(), key=lambda x: x[1], reverse=True):
        ratio = (count / total_words * 100) if total_words > 0 else 0
        speaker_stat_lines.append(f"- **{spk}**：共发言 {count} 字（占比 {ratio:.1f}%）")

    summary_data = _extract_smart_summary(transcripts, slides)
    highlight_lines = [f"- {h}" for h in summary_data["highlights"]]

    action_lines = [
        "| 序号 | 待办事项与跟进内容 | 负责人 | 状态 |",
        "| :---: | :--- | :---: | :---: |",
    ]
    if summary_data["actions"]:
        for idx, act in enumerate(summary_data["actions"], 1):
            action_lines.append(f"| {idx} | {act['task']} | {act['owner']} | 待跟进 |")
    else:
        action_lines.append("| - | 本次会议暂无明确待办项 | - | - |")

    slide_lines = []
    if slides:
        for sl in slides:
            idx = sl.get("slide_index", 1)
            ts = float(sl.get("timestamp_sec") or 0)
            mins, secs = int(ts // 60), int(ts % 60)
            ocr = str(sl.get("ocr_text", "")).replace("\n", " / ").strip()
            slide_lines.append(f"- **第 {idx} 页 (`{mins:02d}:{secs:02d}`)**：{ocr}")
    else:
        slide_lines.append("- 本场会议未抓拍到板书或演示文档。")

    transcript_lines = []
    for seg in transcripts:
        s_sec = float(seg.get("start") or 0)
        e_sec = float(seg.get("end") or 0)
        s_m, s_s = int(s_sec // 60), int(s_sec % 60)
        e_m, e_s = int(e_sec // 60), int(e_sec % 60)
        spk = seg.get("speaker", "发言人 1")
        txt = seg.get("text", "")
        transcript_lines.append(f"- **`[{s_m:02d}:{s_s:02d} - {e_m:02d}:{e_s:02d}]` {spk}**：{txt}")

    pdf_name = Path(slides_pdf_path).name if slides_pdf_path else "无板书文档"

    return f"""# {title}

> **感知与生成引擎**：MeetingSense Copilot × Google Antigravity  
> **时间**：{started_at} 至 {ended_at}（历时 {duration_str}） | **板书集锦**：`{pdf_name}`

---

## 一、 核心要点摘要

{chr(10).join(highlight_lines)}

---

## 二、 参会人发言统计

{chr(10).join(speaker_stat_lines) if speaker_stat_lines else "- 暂无发言统计"}

---

## 三、 待办事项 (Action Items)

{chr(10).join(action_lines)}

---

## 四、 现场文档与板书摘录

{chr(10).join(slide_lines)}

---

## 五、 逐句语音转写实录

{chr(10).join(transcript_lines) if transcript_lines else "- 暂无语音转写记录。"}
"""


def build_meeting_html(item_data: Dict[str, object]) -> str:
    """
    Renders a clean, Quiet Studio style HTML document for HistoryDialog QTextBrowser.
    Properly sizes circular speaker avatars to 24x24px so they never blow up to full size.
    """
    title = html.escape(str(item_data.get("title", "会议纪要")))
    date = html.escape(str(item_data.get("date", "")))
    duration = html.escape(str(item_data.get("duration", "0秒")))
    slides_cnt = int(item_data.get("slides_count") or 0)
    transcripts: List[Dict[str, object]] = item_data.get("transcripts") or []
    slides: List[Dict[str, object]] = item_data.get("slides") or []

    # Fallback if loading older history entry that only saved markdown file
    if not transcripts and item_data.get("minutes_md_path"):
        md_p = Path(str(item_data["minutes_md_path"]))
        if md_p.exists():
            raw_md = md_p.read_text(encoding="utf-8")
            clean_md = re.sub(r"!\[avatar\]\([^)]+\)\s*", "", raw_md)
            lines_html = "<br>".join(
                html.escape(line) for line in clean_md.splitlines() if not line.startswith("# ")
            )
            return f"""
            <div style="font-family: -apple-system, 'Segoe UI', 'Microsoft YaHei UI', sans-serif; color: #1F1D1A; line-height: 1.6;">
                <h2 style="color: #1F1D1A; margin-bottom: 6px; font-weight: 700;">{title}</h2>
                <p style="color: #5E5A52; font-size: 12px; margin-top: 0;">{date} &nbsp;·&nbsp; {duration}</p>
                <hr style="border: none; border-top: 1px solid #E7E3DA; margin: 14px 0;">
                <div style="font-size: 13px; color: #1F1D1A;">{lines_html}</div>
            </div>
            """

    summary_data = _extract_smart_summary(transcripts, slides)

    # Highlights HTML
    highlights_html = "".join(
        f'<li style="margin-bottom: 6px; color: #1F1D1A;">{html.escape(str(h))}</li>'
        for h in summary_data["highlights"]
    )

    # Actions HTML
    if summary_data["actions"]:
        actions_rows = "".join(
            f"""
            <tr>
                <td style="padding: 8px 10px; border-bottom: 1px solid #E7E3DA; color: #007AFF; font-weight: 600; width: 90px;">{html.escape(str(act['owner']))}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #E7E3DA; color: #1F1D1A;">{html.escape(str(act['task']))}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #E7E3DA; color: #2E9E6B; width: 65px; text-align: right; font-weight: 600;">待办</td>
            </tr>
            """
            for act in summary_data["actions"]
        )
        actions_html = f'<table width="100%" cellspacing="0" cellpadding="0" style="font-size: 13px;">{actions_rows}</table>'
    else:
        actions_html = '<p style="color: #8F8A7F; font-size: 12px; margin: 4px 0;">本场会议暂无明确派发待办。</p>'

    # Speakers Summary HTML (Feishu Style)
    speakers_html = ""
    if summary_data.get("speaker_summary"):
        s_lis = "".join(
            f'<li style="margin-bottom: 6px; color: #1F1D1A;">{html.escape(s).replace("**", "")}</li>'
            for s in summary_data["speaker_summary"]
        )
        speakers_html = f"""
        <!-- Section: Speaker Perspectives -->
        <h3 style="color: #1F1D1A; font-size: 14px; font-weight: 600; margin-bottom: 8px;">各方观点速览</h3>
        <div style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px;">
            <ul style="margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.6;">
                {s_lis}
            </ul>
        </div>
        """

    # Slides HTML
    slides_html = ""
    if slides:
        s_cards = []
        for sl in slides:
            idx = int(sl.get("slide_index") or 1)
            ts = float(sl.get("timestamp_sec") or 0)
            mins, secs = int(ts // 60), int(ts % 60)
            ocr = html.escape(str(sl.get("ocr_text", ""))).replace("\n", "<br>")
            img_p = str(sl.get("image_path", ""))
            img_uri = html.escape(Path(img_p).as_uri()) if img_p and Path(img_p).exists() else ""
            img_tag = f'<img src="{img_uri}" width="180" height="102" style="border-radius: 6px; border: 1px solid #E7E3DA;">' if img_uri else ""
            s_cards.append(
                f"""
                <table width="100%" cellspacing="0" cellpadding="8" style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 8px; margin-bottom: 8px;">
                    <tr>
                        <td width="190" valign="top">{img_tag}</td>
                        <td valign="top">
                            <div style="color: #007AFF; font-size: 11px; font-weight: 600; margin-bottom: 4px;">
                                板书/演示抓拍 #{idx} &nbsp;({mins:02d}:{secs:02d})
                            </div>
                            <div style="color: #5E5A52; font-size: 12px; line-height: 1.5;">{ocr}</div>
                        </td>
                    </tr>
                </table>
                """
            )
        slides_html = f"""
        <h3 style="color: #1F1D1A; font-size: 14px; font-weight: 600; margin-top: 20px; margin-bottom: 8px;">现场板书与演示抓拍 ({len(slides)} 页)</h3>
        {''.join(s_cards)}
        """

    # Transcript Timeline HTML
    if transcripts:
        t_rows = []
        for seg in transcripts:
            s_sec = float(seg.get("start") or 0)
            s_m, s_s = int(s_sec // 60), int(s_sec % 60)
            spk = html.escape(str(seg.get("speaker", "发言人 1")))
            txt = html.escape(str(seg.get("text", "")))
            av_p = seg.get("avatar_path")
            av_uri = html.escape(Path(str(av_p)).as_uri()) if av_p and Path(str(av_p)).exists() else ""
            av_tag = (
                f'<img src="{av_uri}" width="24" height="24" style="vertical-align: middle; border-radius: 12px;">'
                if av_uri
                else '<span style="color: #007AFF; font-weight: bold;">●</span>'
            )
            t_rows.append(
                f"""
                <tr>
                    <td width="30" valign="top" style="padding: 8px 4px 8px 0;">{av_tag}</td>
                    <td valign="top" style="padding: 7px 0; border-bottom: 1px solid #EFECE5;">
                        <div>
                            <span style="color: #007AFF; font-size: 12px; font-weight: 600;">{spk}</span>
                            <span style="color: #8F8A7F; font-size: 11px; margin-left: 8px; font-family: 'Cascadia Mono', Consolas, monospace;">{s_m:02d}:{s_s:02d}</span>
                        </div>
                        <div style="color: #1F1D1A; font-size: 13px; margin-top: 3px; line-height: 1.5;">{txt}</div>
                    </td>
                </tr>
                """
            )
        transcript_html = f'<table width="100%" cellspacing="0" cellpadding="0">{"".join(t_rows)}</table>'
    else:
        transcript_html = '<p style="color: #8F8A7F; font-size: 13px;">本次录制未捕获到清晰语音片段。</p>'

    return f"""
    <div style="font-family: -apple-system, 'Segoe UI', 'Microsoft YaHei UI', sans-serif; color: #1F1D1A; padding: 4px;">
        <!-- Header Card -->
        <div style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 10px; padding: 16px; margin-bottom: 16px;">
            <div style="color: #007AFF; font-size: 11px; font-weight: 600; letter-spacing: 0.5px;">MEETINGSENSE 智能纪要</div>
            <h2 style="color: #1F1D1A; font-size: 18px; margin: 6px 0 8px 0; font-weight: 700;">{title}</h2>
            <div style="color: #5E5A52; font-size: 12px;">
                {date} &nbsp;&nbsp;|&nbsp;&nbsp; 历时 {duration} &nbsp;&nbsp;|&nbsp;&nbsp; 发言 {len(transcripts)} 句 &nbsp;&nbsp;|&nbsp;&nbsp; 板书 {slides_cnt} 页
            </div>
        </div>

        <!-- Section 1: Summary -->
        <h3 style="color: #1F1D1A; font-size: 14px; font-weight: 600; margin-bottom: 8px;">核心要点提炼</h3>
        <div style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px;">
            <ul style="margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.6;">
                {highlights_html}
            </ul>
        </div>

        <!-- Section 2: Action Items -->
        <h3 style="color: #1F1D1A; font-size: 14px; font-weight: 600; margin-bottom: 8px;">待办与跟进事项</h3>
        <div style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 8px; padding: 6px 12px; margin-bottom: 16px;">
            {actions_html}
        </div>

        {speakers_html}

        {slides_html}

        <!-- Section 3: Dialogue Timeline -->
        <h3 style="color: #1F1D1A; font-size: 14px; font-weight: 600; margin-top: 20px; margin-bottom: 8px;">对话时间轴实录</h3>
        <div style="background-color: #FFFFFF; border: 1px solid #E7E3DA; border-radius: 8px; padding: 8px 14px;">
            {transcript_html}
        </div>
    </div>
    """


def build_standalone_meeting_html(item_data: Dict[str, object]) -> str:
    """
    Generates a full, standalone, responsive HTML report file ready for browser viewing or printing.
    """
    body_content = build_meeting_html(item_data)
    title = html.escape(str(item_data.get("title", "会议纪要")))
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} - MeetingSense 智能会议报告</title>
<style>
  body {{
    margin: 0;
    padding: 32px 16px;
    background-color: #F6F4EF;
    color: #1F1D1A;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei UI", Roboto, sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .container {{
    max-width: 860px;
    margin: 0 auto;
    background-color: #F6F4EF;
  }}
  @media print {{
    body {{ background: #FFFFFF; padding: 0; }}
    .container {{ max-width: 100%; }}
  }}
</style>
</head>
<body>
<div class="container">
{body_content}
<div style="text-align: center; color: #8F8A7F; font-size: 11px; margin-top: 32px; padding: 16px 0;">
  Generated by MeetingSense Copilot · Quiet Studio
</div>
</div>
</body>
</html>
"""


def ask_meeting_local_llm(
    question: str,
    title: str,
    transcripts: List[Dict[str, object]],
    slides: List[Dict[str, object]],
    minutes_md: str = "",
    language: str = "zh",
    chat_history: Optional[List[Dict[str, str]]] = None,
    on_delta: Optional[Callable[[str], None]] = None,
    throttle_sec: float = 0.06,
) -> Tuple[bool, str]:
    """
    Answers a user follow-up question strictly grounded in the current meeting's
    minutes, timestamped transcripts, and slide OCR using the local 16K llama-server.
    Supports multi-turn `chat_history` ([{"role": "user"|"assistant", "content": "..."}])
    and places static meeting context in the system prompt for llama.cpp KV prefix caching.
    Zero cloud calls; protected by llama_request_guard().
    """
    q = str(question or "").strip()
    if not q:
        return False, "请输入您想追问的问题。" if language != "en" else "Please enter a question."

    if not ensure_local_llama_server(wait=True, max_wait_sec=90.0):
        return False, (
            "Local LLM server is unavailable. Please ensure a GGUF model is installed."
            if language == "en"
            else "本地大模型服务未就绪，请检查 models/llm 目录下的模型文件。"
        )

    # Assemble grounded meeting context within 16K budget
    lines: List[str] = []
    for seg in (transcripts or []):
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        spk = str(seg.get("speaker") or "发言人")
        t_sec = float(seg.get("start") or 0.0)
        mm, ss = int(t_sec // 60), int(t_sec % 60)
        lines.append(f"[{mm:02d}:{ss:02d}] {spk}: {txt}")
    transcript_block = "\n".join(lines)[:9000]

    ocr_bits: List[str] = []
    for s in (slides or [])[:20]:
        ot = str(s.get("ocr_text") or "").strip()
        if ot:
            ocr_bits.append(ot[:300])
    ocr_block = "\n---\n".join(ocr_bits)[:2000]

    min_block = str(minutes_md or "").strip()[:4000]

    is_en = (str(language or "zh").lower() == "en")
    if is_en:
        sys_prompt = (
            "You are MeetingSense, a precise local AI meeting assistant. "
            "Answer the user's question strictly based on the provided meeting minutes, transcripts, and slide OCR. "
            "Cite speaker names and [MM:SS] timestamps when helpful. "
            "If the meeting did not cover the asked detail, state that clearly instead of guessing. "
            "Use concise, well-structured Markdown.\n\n"
            f"Meeting Title: {title}\n\n"
            f"=== Summary ===\n{min_block or '(none)'}\n\n"
            f"=== Transcript ===\n{transcript_block or '(none)'}\n\n"
            f"=== Slide OCR ===\n{ocr_block or '(none)'}"
        )
    else:
        sys_prompt = (
            "你是 MeetingSense 本地会议助手。请严格依据下方提供的会议纪要、逐字稿与板书 OCR 回答用户追问。"
            "尽量引用具体发言人和 [MM:SS] 时间锚点；如果会议中未提及相关信息，请如实说明，严禁编造。"
            "回答使用清晰、简洁的 Markdown 排版。\n\n"
            f"会议标题：{title}\n\n"
            f"=== 会议纪要 ===\n{min_block or '（无）'}\n\n"
            f"=== 逐字稿 ===\n{transcript_block or '（无）'}\n\n"
            f"=== 板书 OCR ===\n{ocr_block or '（无）'}"
        )

    messages: List[Dict[str, str]] = [{"role": "system", "content": sys_prompt}]
    if chat_history:
        # Keep up to last 6 messages (3 Q&A turns) within token budget
        for turn in list(chat_history)[-6:]:
            role = str(turn.get("role") or "").strip()
            content_t = str(turn.get("content") or "").strip()
            if role in ("user", "assistant") and content_t:
                messages.append({"role": role, "content": content_t[:1200]})
    messages.append({"role": "user", "content": q})

    import json
    import time
    import urllib.request
    use_stream = on_delta is not None

    def _run_ask(chat_url: str, model_id: Optional[str], is_ailyn: bool) -> str:
        payload = _build_chat_payload(
            messages=messages,
            max_tokens=900,
            temperature=0.2,
            stream=use_stream,
            model_id=model_id,
            is_ailyn=is_ailyn,
        )
        headers = {"Content-Type": "application/json"}
        if use_stream:
            headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(chat_url, data=payload, headers=headers, method="POST")

        def _open_ask_req():
            if is_ailyn:
                from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                return urlopen_ailyn_polite(req, timeout=120.0, max_429_retries=4)
            return _urlopen_local(req, timeout=120.0)

        if use_stream:
            raw_chunks: List[str] = []
            last_emit = 0.0
            last_emitted_len = 0
            with llama_request_guard():
                with _open_ask_req() as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            evt = json.loads(data_str)
                        except Exception:
                            continue
                        choices = evt.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if not piece:
                            continue
                        raw_chunks.append(str(piece))
                        now_m = time.monotonic()
                        if (now_m - last_emit) >= throttle_sec:
                            clean_now = _strip_streaming_think("".join(raw_chunks))
                            if len(clean_now) > last_emitted_len:
                                last_emit = now_m
                                last_emitted_len = len(clean_now)
                                try:
                                    on_delta(clean_now)
                                except Exception:
                                    pass
            content = _strip_streaming_think("".join(raw_chunks)).strip()
            if content and len(content) > last_emitted_len:
                try:
                    on_delta(content)
                except Exception:
                    pass
            return content
        with llama_request_guard():
            with _open_ask_req() as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = str(data["choices"][0]["message"].get("content") or "").strip()
        return _strip_streaming_think(content).strip()

    chat_url, model_id, is_ailyn = _resolve_active_llm_endpoint()
    try:
        try:
            content = _run_ask(chat_url, model_id, is_ailyn)
        except Exception as e_first:
            if is_ailyn:
                print(f"[LLM] Ailyn Hub Ask AI failed ({e_first}); seamlessly falling back to built-in 18080...")
                try:
                    from meeting_copilot.agent_bridge.ailyn_hub_adapter import invalidate_ailyn_cache
                    invalidate_ailyn_cache(cooldown_sec=60.0)
                except Exception:
                    pass
                if ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                    content = _run_ask(f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False)
                else:
                    raise
            else:
                raise
        if not content:
            return False, "No response generated." if is_en else "本地模型未返回有效内容。"
        return True, content
    except Exception as e:
        return False, (f"Local LLM error: {e}" if is_en else f"本地模型推理出错：{e}")



def suggest_meeting_questions_local_llm(
    title: str,
    minutes_md: str,
    transcripts: List[Dict[str, object]],
    language: str = "zh",
    timeout: float = 45.0,
) -> List[Dict[str, str]]:
    """
    Asks the already-running local LLM (Ailyn Hub or built-in llama-server) for 3 meeting-specific
    follow-up questions. Never cold-starts a model. Returns [{"label": short, "q": full_question}, ...] or [].
    """
    _, _, is_ailyn = _resolve_active_llm_endpoint()
    if not is_ailyn and not _is_llama_server_healthy(0.5):
        return []
    is_en = str(language or "zh").lower() == "en"
    ctx = str(minutes_md or "").strip()[:3500]
    if len(ctx) < 200:
        lines: List[str] = []
        for seg in (transcripts or []):
            txt = str(seg.get("text") or "").strip()
            if txt:
                lines.append(f"{seg.get('speaker') or ''}: {txt}")
        ctx = (ctx + "\n" + "\n".join(lines))[:3500]
    if len(ctx.strip()) < 30:
        return []
    if is_en:
        sys_p = (
            "You suggest follow-up questions a user would want to ask about ONE specific meeting. "
            "Output exactly 3 lines, each formatted as `short label|full question`. "
            "Label <= 6 words; question must reference concrete topics, names, numbers or decisions from this meeting. "
            "No numbering, no generic questions, no extra text."
        )
    else:
        sys_p = (
            "你负责为某一场具体会议推荐用户最可能想追问的问题。严格输出 3 行，每行格式为 `短标签|完整问题`。"
            "短标签不超过 14 个汉字；问题必须点名本场会议中的具体议题、人物、数据或决策，禁止泛泛而谈（如“总结一下会议”）。"
            "不要编号，不要输出任何其他文字。"
        )
    user_p = f"{'Meeting' if is_en else '会议标题'}：{title}\n\n{ctx}"
    try:
        raw = _call_local_llama_chat(
            sys_p,
            user_p,
            max_tokens=260,
            temperature=0.4,
            timeout=timeout,
            max_429_retries=1,
        ) or ""
    except Exception:
        return []
    out: List[Dict[str, str]] = []
    for ln in raw.splitlines():
        s = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", ln.strip()).strip("`").strip()
        if "|" not in s:
            continue
        lab, q = [x.strip().strip("`*") for x in s.split("|", 1)]
        if not lab or len(q) < 6:
            continue
        max_lab = 40 if is_en else 18
        if len(lab) > max_lab:
            lab = lab[: max_lab - 1] + "…"
        out.append({"label": lab, "q": q})
        if len(out) >= 3:
            break
    return out if len(out) >= 2 else []
