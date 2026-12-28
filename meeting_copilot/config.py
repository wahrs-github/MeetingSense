# -*- coding: utf-8 -*-
"""
MeetingSense Copilot Configuration & Persistence
"""

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent


def _is_dir_writable(target: Path) -> bool:
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _is_under_program_files(path: Path) -> bool:
    norm = os.path.normcase(str(path.resolve()))
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        pf = os.environ.get(env_key, "").strip()
        if pf:
            pf_norm = os.path.normcase(str(Path(pf).resolve()))
            if norm == pf_norm or norm.startswith(pf_norm + os.sep):
                return True
    return False


def resolve_data_dir() -> Path:
    """
    Resolves writable application data directory:
    1. Explicit MEETINGSENSE_DATA_DIR env override
    2. Portable BASE_DIR/data when NOT under Program Files and writable
    3. Per-user %LOCALAPPDATA%/MeetingSense/data fallback (prevents Program Files PermissionError)
    """
    env_dir = os.environ.get("MEETINGSENSE_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    portable = BASE_DIR / "data"
    if (not _is_under_program_files(BASE_DIR)) and _is_dir_writable(portable):
        return portable
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    fallback_root = Path(local_app) if local_app else Path.home()
    return fallback_root / "MeetingSense" / "data"


DATA_DIR = resolve_data_dir()
SETTINGS_FILE = DATA_DIR / "settings.json"
RECORDINGS_DIR = DATA_DIR / "recordings"
SPEAKERS_FILE = DATA_DIR / "speakers.json"
SPEAKERS_PHOTOS_DIR = DATA_DIR / "speakers_photos"
HISTORY_FILE = DATA_DIR / "history.json"
OV_CACHE_DIR = DATA_DIR / "ov_cache"

_DATA_IO_LOCK = threading.RLock()


def is_path_within_recordings(target: Path) -> bool:
    """Returns True ONLY when target resolves strictly inside RECORDINGS_DIR (never RECORDINGS_DIR itself)."""
    raw = "" if target is None else str(target).strip()
    if not raw or raw in (".", ".."):
        return False
    try:
        root = RECORDINGS_DIR.resolve()
        cand = Path(target).resolve()
        if cand == root:
            return False
        cand.relative_to(root)
        return True
    except Exception:
        return False


def ensure_directories() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    SPEAKERS_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)


def _atomic_write_text(path: Path, text: str) -> None:
    """Atomically writes UTF-8 text via a temporary sibling file + os.replace()."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _backup_corrupt_file(path: Path) -> None:
    """Preserves unreadable JSON files for inspection instead of silently losing them."""
    if not path.exists():
        return
    try:
        backup = path.with_name(f"{path.name}.corrupt.{int(time.time())}")
        shutil.copy2(path, backup)
    except Exception:
        pass


DEFAULT_SETTINGS: Dict[str, Any] = {
    "remember_choice": False,
    "enable_microphone": True,
    "enable_camera": True,
    "enable_video_recording": False,
    "enable_system_audio": True,
    "enable_screen_capture": False,
    "audio_device": None,
    "video_device": None,
    "camera_view": "both",
    "slide_source": "camera",
    "default_minutes_template": "general",
    "whisper_model": "sensevoice",
    "language": "zh",
    "click_through_subtitles": False,
    "subtitle_font_size": 16,
    "enable_ocr_slides": True,
    "auto_ocr_slides": True,
    "auto_dewarp": True,
    "offline_only_mode": True,
    "use_ailyn_llm_hub": True,
    "use_local_translator": True,
    "llm_idle_unload_sec": 180,
    "onboarding_completed": False,
    "auto_start": False,
    "slide_delta_threshold": 0.15,
    "slide_debounce_sec": 1.5,
    "output_dir": str(RECORDINGS_DIR.resolve()),
}


def load_settings() -> Dict[str, Any]:
    with _DATA_IO_LOCK:
        ensure_directories()
        if not SETTINGS_FILE.exists():
            save_settings(DEFAULT_SETTINGS)
            return DEFAULT_SETTINGS.copy()
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("settings root is not a JSON object")
            merged = DEFAULT_SETTINGS.copy()
            merged.update(data)
            return merged
        except Exception as e:
            print(f"[Config] Settings load error, backing up corrupt file: {e}")
            _backup_corrupt_file(SETTINGS_FILE)
            return DEFAULT_SETTINGS.copy()


def save_settings(settings: Dict[str, Any]) -> None:
    with _DATA_IO_LOCK:
        ensure_directories()
        _atomic_write_text(SETTINGS_FILE, json.dumps(settings, ensure_ascii=False, indent=2))


def heal_history_item(item: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """
    Self-healing normalizer: heals stale/absolute paths (e.g. from moved folders
    or different Windows user accounts) by matching against the local RECORDINGS_DIR.
    """
    changed = False
    sid = item.get("session_id")
    sdir = item.get("session_dir")

    actual_dir: Path = None
    if sid:
        cand = RECORDINGS_DIR / str(sid)
        if cand.exists() and is_path_within_recordings(cand):
            actual_dir = cand.resolve()
    if actual_dir is None and sdir and Path(str(sdir)).exists():
        cand_sdir = Path(str(sdir)).resolve()
        if is_path_within_recordings(cand_sdir):
            actual_dir = cand_sdir

    if actual_dir:
        actual_dir_str = str(actual_dir)
        if sdir != actual_dir_str:
            item["session_dir"] = actual_dir_str
            changed = True

        # 1. minutes_md_path
        m_path = item.get("minutes_md_path")
        cand_m = actual_dir / "meeting_minutes.md"
        if cand_m.exists() and (not m_path or not Path(str(m_path)).exists() or str(m_path) != str(cand_m)):
            item["minutes_md_path"] = str(cand_m)
            changed = True

        # 2. slides_pdf_path
        p_path = item.get("slides_pdf_path")
        cand_pdf = actual_dir / "slides_and_whiteboards.pdf"
        if cand_pdf.exists() and (not p_path or not Path(str(p_path)).exists() or str(p_path) != str(cand_pdf)):
            item["slides_pdf_path"] = str(cand_pdf)
            changed = True

        # 3. final_video_path
        v_path = item.get("final_video_path")
        cand_v = actual_dir / "meeting_final.mp4"
        if cand_v.exists() and (not v_path or not Path(str(v_path)).exists() or str(v_path) != str(cand_v)):
            item["final_video_path"] = str(cand_v)
            changed = True

        # 4. raw_audio_path
        a_path = item.get("raw_audio_path")
        cand_a = actual_dir / "raw_audio.wav"
        if cand_a.exists() and (not a_path or not Path(str(a_path)).exists() or str(a_path) != str(cand_a)):
            item["raw_audio_path"] = str(cand_a)
            changed = True

        # 5. slides images
        slides = item.get("slides")
        if isinstance(slides, list):
            for sl in slides:
                if isinstance(sl, dict):
                    img_p = sl.get("image_path")
                    if img_p and not Path(str(img_p)).exists():
                        cand_img = actual_dir / "slides" / Path(str(img_p)).name
                        if cand_img.exists():
                            sl["image_path"] = str(cand_img)
                            changed = True

        # 6. transcripts avatar images
        transcripts = item.get("transcripts")
        if isinstance(transcripts, list):
            for tr in transcripts:
                if isinstance(tr, dict):
                    av_p = tr.get("avatar_path")
                    if av_p and not Path(str(av_p)).exists():
                        cand_av = actual_dir / "avatars" / Path(str(av_p)).name
                        if cand_av.exists():
                            tr["avatar_path"] = str(cand_av)
                            changed = True
                        elif SPEAKERS_PHOTOS_DIR.exists():
                            cand_spk = SPEAKERS_PHOTOS_DIR / Path(str(av_p)).name
                            if cand_spk.exists():
                                tr["avatar_path"] = str(cand_spk)
                                changed = True

    return item, changed


def load_history() -> List[Dict[str, Any]]:
    with _DATA_IO_LOCK:
        ensure_directories()
        if not HISTORY_FILE.exists():
            return []
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                raise ValueError("history root is not a JSON list")
            any_changed = False
            for item in data:
                if isinstance(item, dict):
                    _, ch = heal_history_item(item)
                    if ch:
                        any_changed = True
            if any_changed:
                try:
                    _atomic_write_text(HISTORY_FILE, json.dumps(data, ensure_ascii=False, indent=2))
                except Exception as ex:
                    print(f"[Config] Failed to persist healed history: {ex}")
            return data
        except Exception as e:
            print(f"[Config] History load error, backing up corrupt file: {e}")
            _backup_corrupt_file(HISTORY_FILE)
            return []


def save_history(history: List[Dict[str, Any]]) -> None:
    """Thread-safe atomic overwrite of the history index."""
    with _DATA_IO_LOCK:
        ensure_directories()
        _atomic_write_text(HISTORY_FILE, json.dumps(list(history), ensure_ascii=False, indent=2))


def add_history_entry(entry: Dict[str, Any]) -> None:
    with _DATA_IO_LOCK:
        ensure_directories()
        history = load_history()
        sid = entry.get("session_id")
        if sid:
            history = [h for h in history if h.get("session_id") != sid]
        history.insert(0, entry)
        _atomic_write_text(HISTORY_FILE, json.dumps(history, ensure_ascii=False, indent=2))


def update_history_item(session_id: str, updater: Callable[[Dict[str, Any]], Dict[str, Any]]) -> bool:
    """Atomically reads, updates one meeting entry by session_id, and saves."""
    if not session_id:
        return False
    with _DATA_IO_LOCK:
        history = load_history()
        changed = False
        new_history: List[Dict[str, Any]] = []
        for item in history:
            if not changed and item.get("session_id") == session_id:
                updated = updater(dict(item))
                new_history.append(updated if isinstance(updated, dict) else item)
                changed = True
            else:
                new_history.append(item)
        if changed:
            _atomic_write_text(HISTORY_FILE, json.dumps(new_history, ensure_ascii=False, indent=2))
        return changed


def remove_history_items(session_ids: set) -> List[Dict[str, Any]]:
    """Atomically removes matching session_id entries and returns removed entries."""
    with _DATA_IO_LOCK:
        history = load_history()
        kept: List[Dict[str, Any]] = []
        removed: List[Dict[str, Any]] = []
        for item in history:
            if item.get("session_id") in session_ids:
                removed.append(item)
            else:
                kept.append(item)
        _atomic_write_text(HISTORY_FILE, json.dumps(kept, ensure_ascii=False, indent=2))
        return removed
