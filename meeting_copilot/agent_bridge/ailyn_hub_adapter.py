# -*- coding: utf-8 -*-
"""
MeetingSense <-> 亿灵 (Ailyn · Agent OS) Local Model Hub Adapter (Option B)

Design goals:
- Strictly isolated module so Ailyn Hub reuse can be disabled via settings/env or cleanly reverted.
- Auto-discovers Ailyn Hub port from `%APPDATA%\\Ailyn\\run\\ports.json` and default chat model from
  `%APPDATA%\\Ailyn\\hub\\default_chat_model.json`.
- Probes `GET http://127.0.0.1:<hub_port>/v1/models` (proxy-bypassed loopback, <=0.45s timeout)
  with short TTL caching so idle checks cost ~0ms.
- Returns `None` whenever disabled, Ailyn is not running, or no chat model is ready, allowing
  MeetingSense to seamlessly fall back to its built-in `llama-server.exe`.
"""
import contextlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

_CACHE_LOCK = threading.Lock()
_AILYN_SLOT_LOCK = threading.Lock()
_CACHE_STATE: Dict[str, object] = {
    "ts": 0.0,
    "result": None,
    "ok": False,
    "cooldown_until": 0.0,
}
_POSITIVE_TTL_SEC = 5.0
_NEGATIVE_TTL_SEC = 4.0
_UNHEALTHY_COOLDOWN_SEC = 60.0

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_NON_CHAT_KEYWORDS = (
    "whisper",
    "kokoro",
    "tts",
    "asr",
    "embed",
    "bge-",
    "rerank",
    "ocr",
    "mms-",
)


def _urlopen_loopback(req_or_url, timeout: float = 0.5):
    return _LOCAL_OPENER.open(req_or_url, timeout=timeout)


def is_ailyn_hub_enabled() -> bool:
    """Returns False if explicitly disabled by env var or settings.json (`use_ailyn_llm_hub`)."""
    env_off = os.environ.get("MEETINGSENSE_DISABLE_AILYN_HUB", "").strip().lower()
    if env_off in ("1", "true", "yes", "on"):
        return False
    try:
        from meeting_copilot.config import load_settings
        return bool(load_settings().get("use_ailyn_llm_hub", True))
    except Exception:
        return True


def _ailyn_appdata_dir() -> Path:
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "Ailyn"
    return Path.home() / "AppData" / "Roaming" / "Ailyn"


def discover_ailyn_hub_config() -> Tuple[Optional[str], Optional[str]]:
    """
    Discovers `(base_url, preferred_model_id)` from env overrides or Ailyn's runtime config files.
    Never reads secrets or auth tokens; strictly loopback HTTP.
    """
    env_url = os.environ.get("MEETINGSENSE_AILYN_HUB_URL", "").strip().rstrip("/")
    env_model = os.environ.get("MEETINGSENSE_AILYN_MODEL", "").strip() or None

    base_url = env_url or None
    preferred_model = env_model

    ailyn_dir = _ailyn_appdata_dir()

    if not base_url:
        ports_file = ailyn_dir / "run" / "ports.json"
        if ports_file.exists():
            try:
                pdata = json.loads(ports_file.read_text(encoding="utf-8"))
                hub_port = int(pdata.get("hub") or 0)
                if 1024 <= hub_port <= 65535:
                    base_url = f"http://127.0.0.1:{hub_port}"
            except Exception:
                pass

    if not base_url:
        # Fallback to Ailyn skill config if present
        skill_cfg = Path.home() / ".ailyn" / "agent" / "skills" / "multimodal" / "config.json"
        if skill_cfg.exists():
            try:
                sdata = json.loads(skill_cfg.read_text(encoding="utf-8"))
                cand = str(sdata.get("hub_base_url") or "").strip().rstrip("/")
                if cand.startswith("http://127.0.0.1:") or cand.startswith("http://localhost:"):
                    base_url = cand
            except Exception:
                pass

    if not preferred_model:
        def_file = ailyn_dir / "hub" / "default_chat_model.json"
        if def_file.exists():
            try:
                ddata = json.loads(def_file.read_text(encoding="utf-8"))
                raw_id = str(ddata.get("default_chat_model_id") or "").strip()
                if raw_id:
                    # Format example: "local:device-pc_msp-...:qwen3.6-35b-a3b" (or model IDs containing ':')
                    parts = raw_id.split(":", 2)
                    preferred_model = (parts[2] if len(parts) == 3 else parts[-1]).strip() or None
            except Exception:
                pass

    return base_url, preferred_model


def _is_chat_model_id(model_id: str) -> bool:
    low = (model_id or "").strip().lower()
    if not low:
        return False
    return not any(kw in low for kw in _NON_CHAT_KEYWORDS)


_READY_AVAILABILITY = frozenset({"available", "ready", "online", "running", "idle"})


def _is_offline_only_mode() -> bool:
    try:
        from meeting_copilot.config import load_settings
        return bool(load_settings().get("offline_only_mode", True))
    except Exception:
        return True


def _select_chat_model(
    models_payload: object,
    preferred_model: Optional[str],
    offline_only: Optional[bool] = None,
) -> Optional[str]:
    """
    Selects the best available chat model ID from Ailyn Hub `/v1/models` JSON response.
    - Strictly enforces `availability` whitelist when present (rejects unavailable/loading/degraded/offline).
    - Enforces `location == "local"` when `offline_only_mode` is enabled so cloud models are never picked offline.
    """
    if offline_only is None:
        offline_only = _is_offline_only_mode()

    items: List[str] = []
    if isinstance(models_payload, dict):
        raw_list = models_payload.get("data") or models_payload.get("models") or []
    elif isinstance(models_payload, list):
        raw_list = models_payload
    else:
        raw_list = []

    for entry in raw_list:
        if isinstance(entry, dict):
            mid = str(entry.get("id") or entry.get("model_id") or "").strip()
            avail = str(entry.get("availability") or "").strip().lower()
            if avail and avail not in _READY_AVAILABILITY:
                continue
            loc = str(entry.get("location") or "").strip().lower()
            if offline_only and loc and loc != "local":
                continue
            caps = entry.get("capabilities")
            if isinstance(caps, list) and caps and "chat" not in [str(c).lower() for c in caps]:
                continue
        elif isinstance(entry, str):
            mid = entry.strip()
        else:
            continue
        if mid and _is_chat_model_id(mid):
            items.append(mid)

    if not items:
        return None
    if preferred_model:
        for mid in items:
            if mid == preferred_model or mid.endswith(f":{preferred_model}"):
                return mid
    return items[0]


def invalidate_ailyn_cache(cooldown_sec: float = 0.0) -> None:
    """Clears cached probe result; optionally applies a circuit-breaker cooldown so fallback sticks."""
    with _CACHE_LOCK:
        _CACHE_STATE["ts"] = 0.0
        _CACHE_STATE["result"] = None
        _CACHE_STATE["ok"] = False
        if cooldown_sec > 0.0:
            _CACHE_STATE["cooldown_until"] = max(
                float(_CACHE_STATE.get("cooldown_until") or 0.0),
                time.monotonic() + float(cooldown_sec),
            )


def get_active_ailyn_llm(force_refresh: bool = False, timeout: float = 0.45) -> Optional[Dict[str, str]]:
    """
    Returns active Ailyn Hub endpoint info if Ailyn is running and serving an AVAILABLE local chat model:
        {
            "source": "ailyn_hub",
            "base_url": "http://127.0.0.1:49010",
            "chat_url": "http://127.0.0.1:49010/v1/chat/completions",
            "model": "qwen3.6-35b-a3b",
        }
    Returns None otherwise (disabled, not running, node offline/unavailable, or in cooldown).
    """
    if not is_ailyn_hub_enabled():
        return None

    now = time.monotonic()
    if not force_refresh:
        with _CACHE_LOCK:
            if now < float(_CACHE_STATE.get("cooldown_until") or 0.0):
                return None
            ttl = _POSITIVE_TTL_SEC if _CACHE_STATE["ok"] else _NEGATIVE_TTL_SEC
            if (now - float(_CACHE_STATE["ts"])) < ttl:
                res = _CACHE_STATE["result"]
                return dict(res) if isinstance(res, dict) else None

    base_url, preferred_model = discover_ailyn_hub_config()
    result: Optional[Dict[str, str]] = None
    if base_url:
        try:
            req = urllib.request.Request(f"{base_url}/v1/models", method="GET")
            with _urlopen_loopback(req, timeout=timeout) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    chosen = _select_chat_model(payload, preferred_model)
                    if chosen:
                        result = {
                            "source": "ailyn_hub",
                            "base_url": base_url,
                            "chat_url": f"{base_url}/v1/chat/completions",
                            "model": chosen,
                        }
        except Exception:
            result = None

    with _CACHE_LOCK:
        _CACHE_STATE["ts"] = time.monotonic()
        _CACHE_STATE["result"] = dict(result) if result else None
        _CACHE_STATE["ok"] = result is not None
        if result is not None:
            _CACHE_STATE["cooldown_until"] = 0.0

    return result


def _sleep_cancelable(seconds: float, cancel_event: Optional[threading.Event] = None) -> bool:
    """Sleeps up to `seconds`, returning False early if `cancel_event` is set."""
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return False
        time.sleep(min(0.2, max(0.02, deadline - time.monotonic())))
    return not (cancel_event is not None and cancel_event.is_set())


@contextlib.contextmanager
def urlopen_ailyn_polite(
    req: urllib.request.Request,
    timeout: float = 60.0,
    cancel_event: Optional[threading.Event] = None,
    max_429_retries: int = 4,
) -> Iterator[object]:
    """
    Polite single-slot wrapper for Ailyn Hub HTTP requests:
    1. Serializes MeetingSense's own calls via `_AILYN_SLOT_LOCK` so MeetingSense never
       sends 2 concurrent requests to Ailyn's single-slot Vulkan backend.
    2. On HTTP 429 (`all inference slots are occupied`, i.e., user is actively chatting in Ailyn),
       releases the lock immediately, backs off politely (1.8s -> 3.0s -> 4.5s -> 6.0s),
       and retries without invalidating Ailyn's healthy cache.
    3. On connection/5xx errors, invalidates Ailyn cache so caller can fall back cleanly.
    """
    backoffs = (1.8, 3.0, 4.5, 6.0)
    attempt = 0
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Ailyn request cancelled")

        # Cancel-aware lock acquire so waiting requests abort promptly on cancellation
        acquired = False
        while not acquired:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Ailyn request cancelled while waiting for slot")
            acquired = _AILYN_SLOT_LOCK.acquire(timeout=0.2)

        resp = None
        should_retry = False
        try:
            resp = _urlopen_loopback(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            _AILYN_SLOT_LOCK.release()
            if e.code == 429 and attempt < max_429_retries:
                wait_s = backoffs[min(attempt, len(backoffs) - 1)]
                print(
                    f"[AilynHub] Slot busy (HTTP 429), yielding to Ailyn chat for {wait_s:.1f}s "
                    f"(retry {attempt + 1}/{max_429_retries})..."
                )
                attempt += 1
                should_retry = True
                if not _sleep_cancelable(wait_s, cancel_event):
                    raise RuntimeError("Ailyn request cancelled during 429 backoff")
            else:
                if e.code != 429:
                    invalidate_ailyn_cache(cooldown_sec=_UNHEALTHY_COOLDOWN_SEC)
                raise
        except Exception:
            _AILYN_SLOT_LOCK.release()
            invalidate_ailyn_cache(cooldown_sec=_UNHEALTHY_COOLDOWN_SEC)
            raise

        if should_retry:
            continue

        try:
            yield resp
            return
        except Exception:
            if cancel_event is None or not cancel_event.is_set():
                invalidate_ailyn_cache(cooldown_sec=_UNHEALTHY_COOLDOWN_SEC)
            raise
        finally:
            try:
                if resp is not None:
                    resp.close()
            except Exception:
                pass
            _AILYN_SLOT_LOCK.release()
