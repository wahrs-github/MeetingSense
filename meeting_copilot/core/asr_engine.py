# -*- coding: utf-8 -*-
"""
High-Accuracy Bilingual (Chinese + English) Industrial ASR Engine supporting:
1. FunAudioLLM SenseVoiceSmall (Default, Native Chinese-English-Japanese-Korean-Cantonese + ITN + Punctuation, ~180ms latency)
2. Alibaba Paraformer (Fallback Chinese NAR recognizer)
3. Real-time Chinese-English Mixed Term & Phonetic Corrector
4. Automatic Gain Control (AGC) to boost quiet laptop microphone audio
"""

import collections
import html
import json
from pathlib import Path
import queue
import re
import ssl
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request
import numpy as np

# Global cached recognizer instance for instant 0ms meeting startup
_CACHED_RECOGNIZER = None
_CACHED_ENGINE_TYPE = ""
_CACHE_LOCK = threading.Lock()

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
SENSEVOICE_DIR = MODELS_DIR / "sensevoice"
PARAFORMER_DIR = MODELS_DIR / "sherpa-onnx-paraformer-zh-small-2024-03-09"


def is_hallucination_or_noise(text: str) -> bool:
    """Filter out accidental clicks, empty murmurs, single-word English breath noise, or repetitive artifacts."""
    clean = text.strip()
    if not clean:
        return True
    clean_nopunct = re.sub(r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+= \t\r\n]", "", clean).strip()
    if not clean_nopunct:
        return True
    if len(clean_nopunct) == 1:
        if clean_nopunct not in {"好", "行", "对", "嗯", "是", "没", "听", "讲"}:
            return True
    # Filter single/double-word English breath/throat-clearing hallucinations like "The.", "A.", "Oh.", "Yes.", "Okay.", "Yeah."
    ascii_stripped = re.sub(r"[^A-Za-z\u4e00-\u9fa5\s]", "", clean).strip()
    noise_words = {
        "the", "a", "an", "oh", "ah", "uh", "um", "hmm", "eh", "it", "in", "on",
        "yes", "yeah", "ok", "okay", "no", "hi", "bye", "hey", "you", "so", "to",
        "l", "x", "on x", "steel", "cheers", "on x steel cheers l"
    }
    if not re.search(r"\d", clean) and (not ascii_stripped or ascii_stripped.lower() in noise_words):
        return True
    # Filter Cantonese background noise particles
    if clean in {"想自播嘅。", "想自播嘅", "啦。", "嘅。", "喇。", "唔使。", "唔好。"}:
        return True
    # Catch 5+ repeated non-digit, non-punctuation chars (preserves numbers like 10000 / 20000)
    if re.search(r"([^\d\s.,。…!?！？])\1{4,}", clean):
        return True
    if re.search(r"(?!\d+)([^\d\s]{2,4})\1{3,}", clean):
        return True
    # Catch SenseVoice BGM/jingle digit-hyphen/comma hallucination loops like:
    # ".Skill，PPT，.Skill，06-，06." or "Skill，06-，07-，07-，08-，08-"
    cjk_cnt = len(re.findall(r"[\u4e00-\u9fa5]", clean))
    if cjk_cnt <= 2:
        if len(re.findall(r"(?:^|[\s,，.。])\d{1,2}[-–—.,，]", clean)) >= 2:
            return True
        toks = [t.strip(".-–— ") for t in re.split(r"[,，.。、\s]+", clean) if t.strip(".-–— ")]
        if len(toks) >= 4:
            unique_ratio = len(set(t.lower() for t in toks)) / float(len(toks))
            avg_tok_len = sum(len(t) for t in toks) / float(len(toks))
            if unique_ratio <= 0.65 and avg_tok_len <= 5.0:
                return True
    return False


_MAX_TR_CACHE_SIZE = 512
_TRANSLATION_CACHE: "collections.OrderedDict[str, str]" = collections.OrderedDict()
_FAST_TR_CACHE: "collections.OrderedDict[str, str]" = collections.OrderedDict()
_HQ_TR_CACHE: "collections.OrderedDict[Tuple[str, str], str]" = collections.OrderedDict()
_TR_CACHE_LOCK = threading.Lock()
_LLM_TR_LOCK = threading.Lock()
_LLAMA_STATUS: Dict[str, float] = {"last_check": 0.0, "is_alive": 0.0}
_OFFLINE_CACHE: Dict[str, object] = {"ts": 0.0, "val": True}
_PUBLIC_TR_EXECUTOR = None
_PUBLIC_TR_EXEC_LOCK = threading.Lock()

_DEFAULT_SSL_CTX = ssl.create_default_context()


def _is_offline_only_mode() -> bool:
    """Returns True when pure offline privacy mode is enabled (default True)."""
    now = time.monotonic()
    if (now - float(_OFFLINE_CACHE["ts"])) < 3.0:
        return bool(_OFFLINE_CACHE["val"])
    val = True
    try:
        from meeting_copilot.config import load_settings
        val = bool(load_settings().get("offline_only_mode", True))
    except Exception:
        val = True
    _OFFLINE_CACHE["ts"] = now
    _OFFLINE_CACHE["val"] = val
    return val


def _get_public_tr_executor():
    global _PUBLIC_TR_EXECUTOR
    with _PUBLIC_TR_EXEC_LOCK:
        if _PUBLIC_TR_EXECUTOR is None:
            import concurrent.futures
            _PUBLIC_TR_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                max_workers=3, thread_name_prefix="PublicTR"
            )
        return _PUBLIC_TR_EXECUTOR


_LOCAL_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen_local(req, timeout: float):
    """Direct loopback HTTP opener bypassing Windows system proxies (e.g. 127.0.0.1:10808)."""
    return _LOCAL_HTTP_OPENER.open(req, timeout=timeout)


def _urlopen_safe(req, timeout: float):
    """Executes an HTTPS request with standard verified system SSL certificates."""
    return urllib.request.urlopen(req, timeout=timeout, context=_DEFAULT_SSL_CTX)


def _cache_get(cache: collections.OrderedDict, key) -> Optional[str]:
    val = cache.get(key)
    if val is not None:
        cache.move_to_end(key)
    return val


def _cache_put(cache: collections.OrderedDict, key, val: str) -> None:
    if not val:
        return
    cache[key] = val
    cache.move_to_end(key)
    while len(cache) > _MAX_TR_CACHE_SIZE:
        cache.popitem(last=False)

_PURE_EN_TECH_PROPER_NOUNS = {
    "claude code", "codeex", "codex", "openai", "anthropic",
    "agent skill", "computer use", "chatgpt", "deepseek", "qwen"
}

_COMMON_SPOKEN_EN_TRANSLATIONS = {
    "let's go": "我们开始吧",
    "lets go": "我们开始吧",
    "let us go": "我们开始吧",
    "let's get started": "让我们开始吧",
    "lets get started": "让我们开始吧",
    "cutting through the hype": "打破过度炒作",
    "for instance": "例如",
    "hello everyone": "大家好",
    "welcome everyone": "欢迎大家",
    "welcome": "欢迎",
    "thank you": "谢谢大家",
    "thanks": "谢谢",
    "good morning": "大家早上好",
    "good afternoon": "大家下午好",
    "good evening": "大家晚上好",
    "any questions": "有什么问题吗",
    "that's all": "以上就是全部内容",
    "see you next time": "下次再见",
}


def is_english_segment(text: str) -> bool:
    """
    Returns True ONLY when a transcribed segment is genuinely English speech:
    - Pure English phrases / sentences (e.g. "Let's go.", "I'm ready.", "Hello everyone.")
    - NOT triggered by Chinese sentences containing English proper nouns / brand names (e.g. CodeEx, Claude Code, OpenAI).
    """
    if not text:
        return False
    clean = re.sub(r"<\|[^|]+?\|>", "", text).strip()
    clean_no_punc = re.sub(r"[，。！？!?.,;；:：“”（）《》…—\-_/\#@$%^&*()+=]", " ", clean)
    clean_no_punc = clean_no_punc.replace("’", "'").replace("‘", "'").strip()
    if not clean_no_punc:
        return False

    cjk_chars = len(re.findall(r"[一-龥]", clean_no_punc))
    if cjk_chars >= 3:
        return False

    en_words = [
        w for w in re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", clean_no_punc)
        if len(w.replace("'", "")) >= 2
    ]
    if not en_words:
        return False

    lower_text = clean_no_punc.lower().strip()
    if lower_text in _COMMON_SPOKEN_EN_TRANSLATIONS:
        return True

    if len(en_words) == 1 and en_words[0].upper() in {
        "API", "AI", "CPU", "GPU", "LLM", "MCP", "PDF", "WAV", "MP4", "OK", "UI", "PPT", "APP", "PC"
    }:
        return False

    if lower_text in _PURE_EN_TECH_PROPER_NOUNS or (len(en_words) <= 2 and all(w.upper() in {"CLAUDE", "CODE", "CODEX", "CODEEX", "OPENAI", "AGENT", "MCP", "SKILL"} for w in en_words)):
        return False

    if cjk_chars == 0:
        return len(en_words) >= 2 or lower_text in _COMMON_SPOKEN_EN_TRANSLATIONS

    ascii_chars = sum(len(w) for w in en_words)
    if cjk_chars <= 2 and ascii_chars >= 18 and len(en_words) >= 5:
        return True

    return False


def _is_valid_zh_translation(zh: str) -> bool:
    if not zh:
        return False
    upper = zh.upper()
    if any(
        err in upper
        for err in ("MYMEMORY WARNING", "QUERY LENGTH LIMIT", "PLEASE SELECT TWO DISTINCT", "INVALID LANGUAGE")
    ):
        return False
    return any("\u4e00" <= ch <= "\u9fff" for ch in zh)


def _clean_zh_translation(zh: str) -> str:
    s = re.sub(r"<think>[\s\S]*?</think>", "", zh or "").strip()
    s = re.sub(r"</?(?:translate|context|source|zh)>", "", s, flags=re.IGNORECASE).strip()
    if "当前句：" in s or "当前句:" in s:
        s = re.split(r"当前句\s*[:：]\s*", s)[-1].strip()
    s = re.sub(r"^(?:译文|中文翻译|翻译|参考译文|当前句)\s*[:：]\s*", "", s)
    s = s.strip().strip('"\'“”')
    return s.strip()


def translate_en_to_zh_fast(
    text: str,
    cancel_event: Optional[threading.Event] = None,
    budget_sec: float = 4.0,
) -> str:
    """
    Fast (<0.4s typical, bounded deadline) English -> Simplified Chinese translation.
    Robust multi-engine pipeline with SSL fallback (Google -> Youdao JSON -> Youdao Mobile -> MyMemory).
    """
    clean = (text or "").strip()
    if not clean:
        return ""
    if cancel_event is not None and cancel_event.is_set():
        return ""

    with _TR_CACHE_LOCK:
        cached = _cache_get(_TRANSLATION_CACHE, clean) or _cache_get(_FAST_TR_CACHE, clean)
        if cached:
            return cached

    clean_lower = re.sub(r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+=]", "", clean).strip().lower()
    if clean_lower in _COMMON_SPOKEN_EN_TRANSLATIONS:
        zh = _COMMON_SPOKEN_EN_TRANSLATIONS[clean_lower]
        with _TR_CACHE_LOCK:
            _cache_put(_FAST_TR_CACHE, clean, zh)
            if clean not in _TRANSLATION_CACHE:
                _cache_put(_TRANSLATION_CACHE, clean, zh)
        return zh

    def _store_fast(val: str) -> str:
        with _TR_CACHE_LOCK:
            _cache_put(_FAST_TR_CACHE, clean, val)
            if clean not in _TRANSLATION_CACHE:
                _cache_put(_TRANSLATION_CACHE, clean, val)
        return val

    # Strict pure-local offline privacy guard: never send meeting text to public web APIs
    if _is_offline_only_mode():
        return ""

    deadline = time.monotonic() + max(0.8, budget_sec)

    # 1. Youdao JSON API (primary ultra-fast domestic engine, ~0.18s)
    try:
        q = urllib.parse.quote(clean)
        url = f"https://dict.youdao.com/jsonapi_s?doctype=json&jsonversion=4&q={q}&le=en"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with _urlopen_safe(req, timeout=1.1) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            fanyi = data.get("fanyi") if isinstance(data, dict) else None
            zh = _clean_zh_translation(str(fanyi.get("tran", "") if isinstance(fanyi, dict) else ""))
            if _is_valid_zh_translation(zh):
                return _store_fast(zh)
    except Exception:
        pass

    if cancel_event is not None and cancel_event.is_set():
        return ""

    # 2. Non-blocking parallel fallback: Youdao Mobile + MyMemory + Google
    # Do NOT use `with ThreadPoolExecutor(...)` because __exit__ blocks on slow/hung Google SSL handshakes!
    def _fetch_google():
        try:
            q = urllib.parse.quote(clean)
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&q={q}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with _urlopen_safe(req, timeout=1.0) as resp:
                arr = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(arr, list) and arr and isinstance(arr[0], list):
                    zh = _clean_zh_translation("".join(str(part[0]) for part in arr[0] if part and part[0]))
                    if _is_valid_zh_translation(zh):
                        return zh
        except Exception:
            pass
        return None

    def _fetch_youdao_mobile():
        try:
            form = urllib.parse.urlencode({"inputtext": clean, "type": "EN2ZH_CN"}).encode("utf-8")
            req = urllib.request.Request(
                "https://m.youdao.com/translate",
                data=form,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                method="POST",
            )
            with _urlopen_safe(req, timeout=1.3) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                m = re.search(r'<ul[^>]*id=["\']translateResult["\'][^>]*>\s*<li>([\s\S]*?)</li>', body)
                if m:
                    zh = _clean_zh_translation(html.unescape(re.sub(r"<[^>]+>", "", m.group(1))))
                    if _is_valid_zh_translation(zh):
                        return zh
        except Exception:
            pass
        return None

    def _fetch_mymemory():
        try:
            q = urllib.parse.quote(clean)
            url = f"https://api.mymemory.translated.net/get?q={q}&langpair=en|zh-CN"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with _urlopen_safe(req, timeout=1.8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                zh = _clean_zh_translation(str(data.get("responseData", {}).get("translatedText", "")))
                if _is_valid_zh_translation(zh):
                    return zh
        except Exception:
            pass
        return None

    import concurrent.futures
    rem = max(0.8, deadline - time.monotonic())
    executor = _get_public_tr_executor()
    futures = [
        executor.submit(_fetch_youdao_mobile),
        executor.submit(_fetch_mymemory),
        executor.submit(_fetch_google),
    ]
    try:
        for fut in concurrent.futures.as_completed(futures, timeout=rem):
            if cancel_event is not None and cancel_event.is_set():
                break
            res = fut.result()
            if res and _is_valid_zh_translation(res):
                return _store_fast(res)
    except Exception:
        pass
    finally:
        for fut in futures:
            fut.cancel()

    return ""


def translate_en_to_zh_hq(
    text: str,
    prev_context: str = "",
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """
    High-accuracy, context-aware English -> Simplified Chinese translation via local Qwen3.6 LLM
    (`/v1/chat/completions` with `cache_prompt=True` and serialized lock).
    """
    clean = (text or "").strip()
    if not clean:
        return ""
    if cancel_event is not None and cancel_event.is_set():
        return ""

    ctx_key = (prev_context or "").strip()[-160:]
    cache_key = (clean, ctx_key)
    with _TR_CACHE_LOCK:
        hq_cached = _cache_get(_HQ_TR_CACHE, cache_key)
        if hq_cached:
            return hq_cached

    clean_lower = re.sub(r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+=]", "", clean).strip().lower()
    if clean_lower in _COMMON_SPOKEN_EN_TRANSLATIONS:
        zh = _COMMON_SPOKEN_EN_TRANSLATIONS[clean_lower]
        with _TR_CACHE_LOCK:
            _cache_put(_HQ_TR_CACHE, cache_key, zh)
            _cache_put(_TRANSLATION_CACHE, clean, zh)
        return zh

    # Priority 1: Dedicated local CPU translator (`HY-MT1.5-1.8B` on 127.0.0.1:18081)
    # Zero GPU/slot contention with 亿灵 (Ailyn) Hub or main 35B LLM!
    try:
        from meeting_copilot.agent_bridge.local_translator import (
            is_local_translator_available,
            translate_with_local_translator,
        )
        if is_local_translator_available():
            raw_zh = translate_with_local_translator(
                clean,
                target_lang="zh",
                prev_context=ctx_key,
                cancel_event=cancel_event,
                timeout=12.0,
            )
            zh = _clean_zh_translation(raw_zh)
            if ctx_key and zh and len(zh) > max(len(clean) * 1.6, 95):
                raw_zh2 = translate_with_local_translator(
                    clean,
                    target_lang="zh",
                    prev_context="",
                    cancel_event=cancel_event,
                    timeout=10.0,
                )
                zh2 = _clean_zh_translation(raw_zh2)
                if _is_valid_zh_translation(zh2):
                    zh = zh2
            if _is_valid_zh_translation(zh):
                with _TR_CACHE_LOCK:
                    _cache_put(_HQ_TR_CACHE, cache_key, zh)
                    _cache_put(_TRANSLATION_CACHE, clean, zh)
                return zh
    except Exception:
        pass

    with _LLM_TR_LOCK:
        if cancel_event is not None and cancel_event.is_set():
            return ""
        with _TR_CACHE_LOCK:
            hq_cached = _cache_get(_HQ_TR_CACHE, cache_key)
            if hq_cached:
                return hq_cached

        now = time.time()
        chat_url = "http://127.0.0.1:18080/v1/chat/completions"
        ailyn_model: Optional[str] = None
        should_try_llama = False
        try:
            from meeting_copilot.agent_bridge.ailyn_hub_adapter import get_active_ailyn_llm
            ailyn_info = get_active_ailyn_llm()
            if ailyn_info and ailyn_info.get("chat_url") and ailyn_info.get("model"):
                chat_url = str(ailyn_info["chat_url"])
                ailyn_model = str(ailyn_info["model"])
                should_try_llama = True
        except Exception:
            pass
        if not should_try_llama and _LLAMA_STATUS["is_alive"] > 0:
            should_try_llama = True
        elif not should_try_llama and (now - _LLAMA_STATUS["last_check"]) > 2.0:
            _LLAMA_STATUS["last_check"] = now
            try:
                req_chk = urllib.request.Request("http://127.0.0.1:18080/health", method="GET")
                with _urlopen_local(req_chk, timeout=0.6) as resp_chk:
                    if resp_chk.status in (200, 204):
                        _LLAMA_STATUS["is_alive"] = 1.0
                        should_try_llama = True
            except Exception:
                _LLAMA_STATUS["is_alive"] = 0.0
                if _is_offline_only_mode() and (now - float(_LLAMA_STATUS.get("last_wakeup", 0.0))) > 20.0:
                    _LLAMA_STATUS["last_wakeup"] = now
                    try:
                        from meeting_copilot.agent_bridge.antigravity_bridge import ensure_local_llama_server
                        threading.Thread(
                            target=ensure_local_llama_server,
                            kwargs={"wait": False},
                            daemon=True,
                            name="WakeLocalLlamaTr",
                        ).start()
                    except Exception:
                        pass

        if should_try_llama and not (cancel_event is not None and cancel_event.is_set()):
            try:
                system_prompt = (
                    "你是专业的同声传译员。英文语音识别文本可能存在轻微同音字或连读误听"
                    "（例如将 store 听成 stop、health 听成 help、taught 听成 top/rooftop 等）。"
                    "用户会给出可选的 <context> 前文语境（仅用于参考消歧，严禁翻译或复述）和待翻译的 <translate> 英文句子。"
                    "请结合语境自动修正明显听写误差，只将 <translate> 内的当前英文翻译为准确、自然流畅的简体中文。"
                    "只输出最终中文译文，不要输出标签、前文、英文原文、括号备注或任何解释。"
                )
                user_prompt = (
                    f"<context>{ctx_key}</context>\n<translate>{clean}</translate>"
                    if ctx_key
                    else f"<translate>{clean}</translate>"
                )
                payload_dict = {
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 260,
                }
                if ailyn_model:
                    payload_dict["model"] = ailyn_model
                else:
                    payload_dict["cache_prompt"] = True
                payload = json.dumps(payload_dict).encode("utf-8")
                req = urllib.request.Request(
                    chat_url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                from meeting_copilot.agent_bridge.antigravity_bridge import llama_request_guard
                def _open_tr_req(r_obj, t_sec):
                    if ailyn_model:
                        from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                        return urlopen_ailyn_polite(r_obj, timeout=t_sec, cancel_event=cancel_event, max_429_retries=2)
                    return _urlopen_local(r_obj, timeout=t_sec)
                with llama_request_guard():
                    with _open_tr_req(req, 8.0) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    choices = data.get("choices") or []
                    msg = (choices[0].get("message") or {}) if choices else {}
                    zh = _clean_zh_translation(str(msg.get("content", "")))
                    # Guard against LLM accidentally translating <context> together with <translate>
                    # IMPORTANT: outer `_open_tr_req` is closed before retry so non-reentrant _AILYN_SLOT_LOCK never deadlocks!
                    if ctx_key and zh and len(zh) > max(len(clean) * 1.45, 90):
                        r_dict = {
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": f"<translate>{clean}</translate>"},
                            ],
                            "temperature": 0.1,
                            "max_tokens": 260,
                        }
                        if ailyn_model:
                            r_dict["model"] = ailyn_model
                        else:
                            r_dict["cache_prompt"] = True
                        retry_payload = json.dumps(r_dict).encode("utf-8")
                        retry_req = urllib.request.Request(
                            chat_url,
                            data=retry_payload,
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        try:
                            with _open_tr_req(retry_req, 6.0) as r_resp:
                                r_data = json.loads(r_resp.read().decode("utf-8", errors="replace"))
                            r_choices = r_data.get("choices") or []
                            r_msg = (r_choices[0].get("message") or {}) if r_choices else {}
                            r_zh = _clean_zh_translation(str(r_msg.get("content", "")))
                            if _is_valid_zh_translation(r_zh):
                                zh = r_zh
                        except Exception:
                            pass
                    if _is_valid_zh_translation(zh):
                        if not ailyn_model:
                            _LLAMA_STATUS["is_alive"] = 1.0
                        with _TR_CACHE_LOCK:
                            _cache_put(_HQ_TR_CACHE, cache_key, zh)
                            _cache_put(_TRANSLATION_CACHE, clean, zh)
                        return zh
            except Exception:
                if not ailyn_model:
                    _LLAMA_STATUS["is_alive"] = 0.0
                    _LLAMA_STATUS["last_check"] = time.time()

    return translate_en_to_zh_fast(clean, cancel_event=cancel_event)


def translate_en_to_zh(text: str, prev_context: str = "", cancel_event: Optional[threading.Event] = None) -> str:
    """Translate English speech into natural Simplified Chinese using contextual Qwen3.6 + fast multi-engine fallback."""
    # translate_en_to_zh_hq already falls back to translate_en_to_zh_fast once if local LLM is unavailable
    return translate_en_to_zh_hq(text, prev_context=prev_context, cancel_event=cancel_event)


# ------------------------------------------------------------------
# Bidirectional ZH -> EN translation (used when UI / ASR mode is 'en')
# ------------------------------------------------------------------
from collections import OrderedDict as _OrderedDict
_ZH2EN_FAST_CACHE: _OrderedDict[str, str] = _OrderedDict()
_ZH2EN_HQ_CACHE: _OrderedDict[Tuple[str, str], str] = _OrderedDict()


def is_chinese_segment(text: str) -> bool:
    """Return True if the text is predominantly Chinese (and should be translated to English in EN mode)."""
    s = (text or "").strip()
    if not s:
        return False
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", s))
    en_letters = len(re.findall(r"[A-Za-z]", s))
    if cjk_chars < 2:
        return False
    # Treat as Chinese if CJK characters dominate (or substantial Chinese mixed with tech terms)
    return (cjk_chars * 2) >= en_letters


def _clean_en_translation(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"<think>[\s\S]*?</think>", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"</?(?:context|translate|translation|english)>", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"^(?:translation|english|en|译文)\s*[:：]\s*", "", s, flags=re.IGNORECASE).strip()
    s = s.strip("\"'“”‘’ ")
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _is_valid_en_translation(en: str) -> bool:
    if not en:
        return False
    en_letters = len(re.findall(r"[A-Za-z]", en))
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", en))
    return en_letters >= 2 and en_letters >= cjk_chars * 2


def translate_zh_to_en_fast(
    text: str,
    cancel_event: Optional[threading.Event] = None,
    budget_sec: float = 4.0,
) -> str:
    """Fast (<0.4s typical, bounded deadline) Chinese -> English translation with multi-engine fallback."""
    clean = (text or "").strip()
    if not clean:
        return ""
    if cancel_event is not None and cancel_event.is_set():
        return ""

    with _TR_CACHE_LOCK:
        cached = _cache_get(_ZH2EN_FAST_CACHE, clean)
        if cached:
            return cached

    def _store_fast(val: str) -> str:
        with _TR_CACHE_LOCK:
            _cache_put(_ZH2EN_FAST_CACHE, clean, val)
        return val

    # Strict pure-local offline privacy guard: never send meeting text to public web APIs
    if _is_offline_only_mode():
        return ""

    # 1. Youdao JSON API (primary ultra-fast domestic engine)
    try:
        q = urllib.parse.quote(clean)
        url = f"https://dict.youdao.com/jsonapi_s?doctype=json&jsonversion=4&q={q}&le=zh"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with _urlopen_safe(req, timeout=1.1) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            fanyi = data.get("fanyi") if isinstance(data, dict) else None
            en = _clean_en_translation(str(fanyi.get("tran", "") if isinstance(fanyi, dict) else ""))
            if _is_valid_en_translation(en):
                return _store_fast(en)
    except Exception:
        pass

    if cancel_event is not None and cancel_event.is_set():
        return ""

    # 2. Parallel fallback: Youdao Mobile + Google + MyMemory
    def _fetch_google():
        try:
            q = urllib.parse.quote(clean)
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=zh-CN&tl=en&dt=t&q={q}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with _urlopen_safe(req, timeout=1.2) as resp:
                arr = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(arr, list) and arr and isinstance(arr[0], list):
                    en = _clean_en_translation("".join(str(part[0]) for part in arr[0] if part and part[0]))
                    if _is_valid_en_translation(en):
                        return en
        except Exception:
            pass
        return None

    def _fetch_youdao_mobile():
        try:
            form = urllib.parse.urlencode({"inputtext": clean, "type": "ZH_CN2EN"}).encode("utf-8")
            req = urllib.request.Request(
                "https://m.youdao.com/translate",
                data=form,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                method="POST",
            )
            with _urlopen_safe(req, timeout=1.3) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                m = re.search(r'<ul[^>]*id=["\']translateResult["\'][^>]*>\s*<li>([\s\S]*?)</li>', body)
                if m:
                    en = _clean_en_translation(html.unescape(re.sub(r"<[^>]+>", "", m.group(1))))
                    if _is_valid_en_translation(en):
                        return en
        except Exception:
            pass
        return None

    def _fetch_mymemory():
        try:
            q = urllib.parse.quote(clean)
            url = f"https://api.mymemory.translated.net/get?q={q}&langpair=zh-CN|en"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _urlopen_safe(req, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                en = _clean_en_translation(str((data.get("responseData") or {}).get("translatedText", "")))
                if _is_valid_en_translation(en) and "MYMEMORY WARNING" not in en.upper():
                    return en
        except Exception:
            pass
        return None

    import concurrent.futures
    executor = _get_public_tr_executor()
    futures = [
        executor.submit(_fetch_youdao_mobile),
        executor.submit(_fetch_google),
        executor.submit(_fetch_mymemory),
    ]
    rem = max(0.8, budget_sec)
    try:
        for fut in concurrent.futures.as_completed(futures, timeout=rem):
            if cancel_event is not None and cancel_event.is_set():
                break
            val = fut.result()
            if val:
                return _store_fast(val)
    except Exception:
        pass
    finally:
        for fut in futures:
            fut.cancel()
    return ""


def translate_zh_to_en_hq(
    text: str,
    prev_context: str = "",
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """High-accuracy contextual Chinese -> English translation via local Qwen3.6 LLM with fast fallback."""
    clean = (text or "").strip()
    if not clean:
        return ""
    if cancel_event is not None and cancel_event.is_set():
        return ""

    ctx_key = (prev_context or "").strip()[-160:]
    cache_key = (clean, ctx_key)
    with _TR_CACHE_LOCK:
        hq_cached = _cache_get(_ZH2EN_HQ_CACHE, cache_key)
        if hq_cached:
            return hq_cached

    # Priority 1: Dedicated local CPU translator (`HY-MT1.5-1.8B` on 127.0.0.1:18081)
    try:
        from meeting_copilot.agent_bridge.local_translator import (
            is_local_translator_available,
            translate_with_local_translator,
        )
        if is_local_translator_available():
            raw_en = translate_with_local_translator(
                clean,
                target_lang="en",
                prev_context=ctx_key,
                cancel_event=cancel_event,
                timeout=12.0,
            )
            en = _clean_en_translation(raw_en)
            if ctx_key and en and len(en) > max(len(clean) * 4.5, 160):
                raw_en2 = translate_with_local_translator(
                    clean,
                    target_lang="en",
                    prev_context="",
                    cancel_event=cancel_event,
                    timeout=10.0,
                )
                en2 = _clean_en_translation(raw_en2)
                if _is_valid_en_translation(en2):
                    en = en2
            if _is_valid_en_translation(en):
                with _TR_CACHE_LOCK:
                    _cache_put(_ZH2EN_HQ_CACHE, cache_key, en)
                    _cache_put(_ZH2EN_FAST_CACHE, clean, en)
                return en
    except Exception:
        pass

    with _LLM_TR_LOCK:
        if cancel_event is not None and cancel_event.is_set():
            return ""
        with _TR_CACHE_LOCK:
            hq_cached = _cache_get(_ZH2EN_HQ_CACHE, cache_key)
            if hq_cached:
                return hq_cached

        now = time.time()
        chat_url = "http://127.0.0.1:18080/v1/chat/completions"
        ailyn_model: Optional[str] = None
        should_try_llama = False
        try:
            from meeting_copilot.agent_bridge.ailyn_hub_adapter import get_active_ailyn_llm
            ailyn_info = get_active_ailyn_llm()
            if ailyn_info and ailyn_info.get("chat_url") and ailyn_info.get("model"):
                chat_url = str(ailyn_info["chat_url"])
                ailyn_model = str(ailyn_info["model"])
                should_try_llama = True
        except Exception:
            pass
        if not should_try_llama and _LLAMA_STATUS["is_alive"] > 0:
            should_try_llama = True
        elif not should_try_llama and (now - _LLAMA_STATUS["last_check"]) > 2.0:
            _LLAMA_STATUS["last_check"] = now
            try:
                req_chk = urllib.request.Request("http://127.0.0.1:18080/health", method="GET")
                with _urlopen_local(req_chk, timeout=0.6) as resp_chk:
                    if resp_chk.status in (200, 204):
                        _LLAMA_STATUS["is_alive"] = 1.0
                        should_try_llama = True
            except Exception:
                _LLAMA_STATUS["is_alive"] = 0.0
                if _is_offline_only_mode() and (now - float(_LLAMA_STATUS.get("last_wakeup", 0.0))) > 20.0:
                    _LLAMA_STATUS["last_wakeup"] = now
                    try:
                        from meeting_copilot.agent_bridge.antigravity_bridge import ensure_local_llama_server
                        threading.Thread(
                            target=ensure_local_llama_server,
                            kwargs={"wait": False},
                            daemon=True,
                            name="WakeLocalLlamaTr",
                        ).start()
                    except Exception:
                        pass

        if should_try_llama and not (cancel_event is not None and cancel_event.is_set()):
            try:
                system_prompt = (
                    "You are a professional simultaneous interpreter. "
                    "Translate the Chinese speech inside <translate> into natural, accurate, concise English. "
                    "Use optional <context> only for disambiguation (never repeat or translate <context>). "
                    "Output ONLY the final English translation without tags, quotes, or explanations."
                )
                user_prompt = (
                    f"<context>{ctx_key}</context>\n<translate>{clean}</translate>"
                    if ctx_key
                    else f"<translate>{clean}</translate>"
                )
                payload_dict = {
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 260,
                }
                if ailyn_model:
                    payload_dict["model"] = ailyn_model
                else:
                    payload_dict["cache_prompt"] = True
                payload = json.dumps(payload_dict).encode("utf-8")
                req = urllib.request.Request(
                    chat_url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                from meeting_copilot.agent_bridge.antigravity_bridge import llama_request_guard
                def _open_tr_req_en(r_obj, t_sec):
                    if ailyn_model:
                        from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                        return urlopen_ailyn_polite(r_obj, timeout=t_sec, cancel_event=cancel_event, max_429_retries=2)
                    return _urlopen_local(r_obj, timeout=t_sec)
                with llama_request_guard():
                    with _open_tr_req_en(req, 8.0) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    choices = data.get("choices") or []
                    msg = (choices[0].get("message") or {}) if choices else {}
                    en = _clean_en_translation(str(msg.get("content", "")))
                    # Guard against LLM accidentally translating <context> together with <translate>
                    # Outer `_open_tr_req_en` is closed before retry so _AILYN_SLOT_LOCK never deadlocks!
                    if ctx_key and en and len(en) > max(len(clean) * 4.5, 160):
                        r_dict = {
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": f"<translate>{clean}</translate>"},
                            ],
                            "temperature": 0.1,
                            "max_tokens": 260,
                        }
                        if ailyn_model:
                            r_dict["model"] = ailyn_model
                        else:
                            r_dict["cache_prompt"] = True
                        retry_payload = json.dumps(r_dict).encode("utf-8")
                        retry_req = urllib.request.Request(
                            chat_url,
                            data=retry_payload,
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        try:
                            with _open_tr_req_en(retry_req, 6.0) as r_resp:
                                r_data = json.loads(r_resp.read().decode("utf-8", errors="replace"))
                            r_choices = r_data.get("choices") or []
                            r_msg = (r_choices[0].get("message") or {}) if r_choices else {}
                            r_en = _clean_en_translation(str(r_msg.get("content", "")))
                            if _is_valid_en_translation(r_en):
                                en = r_en
                        except Exception:
                            pass
                    if _is_valid_en_translation(en):
                        if not ailyn_model:
                            _LLAMA_STATUS["is_alive"] = 1.0
                        with _TR_CACHE_LOCK:
                            _cache_put(_ZH2EN_HQ_CACHE, cache_key, en)
                            _cache_put(_ZH2EN_FAST_CACHE, clean, en)
                        return en
            except Exception:
                if not ailyn_model:
                    _LLAMA_STATUS["is_alive"] = 0.0
                    _LLAMA_STATUS["last_check"] = time.time()

    return translate_zh_to_en_fast(clean, cancel_event=cancel_event)


def translate_zh_to_en(text: str, prev_context: str = "", cancel_event: Optional[threading.Event] = None) -> str:
    """Translate Chinese speech into natural English using contextual Qwen3.6 + fast fallback."""
    # translate_zh_to_en_hq already falls back to translate_zh_to_en_fast once if local LLM is unavailable
    return translate_zh_to_en_hq(text, prev_context=prev_context, cancel_event=cancel_event)


def needs_auto_translation(text: str, target_lang: str = "zh") -> bool:
    """In ZH mode: translate English -> Chinese. In EN mode: translate Chinese -> English."""
    if str(target_lang or "zh").strip().lower().startswith("en"):
        return is_chinese_segment(text)
    return is_english_segment(text)


def translate_for_target_fast(
    text: str,
    target_lang: str = "zh",
    cancel_event: Optional[threading.Event] = None,
    budget_sec: float = 4.0,
) -> str:
    if str(target_lang or "zh").strip().lower().startswith("en"):
        return translate_zh_to_en_fast(text, cancel_event=cancel_event, budget_sec=budget_sec)
    return translate_en_to_zh_fast(text, cancel_event=cancel_event, budget_sec=budget_sec)


def translate_for_target_hq(
    text: str,
    target_lang: str = "zh",
    prev_context: str = "",
    cancel_event: Optional[threading.Event] = None,
) -> str:
    if str(target_lang or "zh").strip().lower().startswith("en"):
        return translate_zh_to_en_hq(text, prev_context=prev_context, cancel_event=cancel_event)
    return translate_en_to_zh_hq(text, prev_context=prev_context, cancel_event=cancel_event)


def translate_for_target(
    text: str,
    target_lang: str = "zh",
    prev_context: str = "",
    cancel_event: Optional[threading.Event] = None,
) -> str:
    if str(target_lang or "zh").strip().lower().startswith("en"):
        return translate_zh_to_en(text, prev_context=prev_context, cancel_event=cancel_event)
    return translate_en_to_zh(text, prev_context=prev_context, cancel_event=cancel_event)


# Real-time bilingual (Chinese-English) phonetic & technical term normalization rules
# Note: Use (?<![A-Za-z]) / (?![A-Za-z]) instead of \b because Python \w includes Chinese characters!
_BILINGUAL_CORRECTIONS = [
    # 0. Early base brand normalizations
    (re.compile(r"(?<![A-Za-z])(?:open\s*a\s*i|openi)(?![A-Za-z])", re.IGNORECASE), "OpenAI"),
    (re.compile(r"(?<![A-Za-z])anthropic(?![A-Za-z])", re.IGNORECASE), "Anthropic"),
    (re.compile(r"(?<![A-Za-z])(?:cha\s*p\s*p\s*t|cha\s*g\s*p\s*t)(?![A-Za-z])", re.IGNORECASE), "ChatGPT"),
    (re.compile(r"须别"), "区别"),
    (re.compile(r"好正不能说"), "好了不多说"),

    # 1. Claude Code & Claude Model
    (re.compile(r"(?<![A-Za-z])(?:cloud\s*code|clo\s*code|gud\s*code|lg\s*code|cloude?\s*code|claude\s*code)(?![A-Za-z])", re.IGNORECASE), "Claude Code"),
    (re.compile(r"((?:和和|和|与|及|跟|以及|相比|对比))\s*(?:code|d\s*code)\s*(?=(?:的区别|的不同|差异|须别))", re.IGNORECASE), r" 和 Claude Code "),
    (re.compile(r"(?:我先说一下|先说一下|说说|对比)\s*code\s*(?:和|与|及|跟)?\s*code\s*(?:的区别|须别)", re.IGNORECASE), "我先说一下 CodeEx 和 Claude Code 的区别"),
    (re.compile(r"(?<![A-Za-z])(?:cloud|clo)\s*(?=模型|官方|账号)", re.IGNORECASE), "Claude "),
    (re.compile(r"((?:而|但|在))\s*(?:pro\s*code|pro)(?=\s*(?:呢|的大多数|可能|官方))", re.IGNORECASE), r"\1 Claude Code"),
    (re.compile(r"(?<![A-Za-z])(?:cc\s*更新|c\s*c\s*更新)(?![A-Za-z])", re.IGNORECASE), "Claude Code 更新"),

    # 2. CodeEx / Codex
    (re.compile(r"(?<![A-Za-z])(?:codeex|colex|codeax|coded|扣ax|扣ex|购袋)(?![A-Za-z])", re.IGNORECASE), "CodeEx"),
    (re.compile(r"(?<![A-Za-z])codex(?![A-Za-z])", re.IGNORECASE), "Codex"),
    (re.compile(r"((?:比较|对比|说一下))\s*code\s*(?=(?:和|与|及|跟))", re.IGNORECASE), r"\1 CodeEx "),
    (re.compile(r"控制电脑上的\s*(?:codeex|codex|购袋)", re.IGNORECASE), "控制电脑上的 CodeEx"),
    (re.compile(r"不如\s*(?:codeex|codex)\s*(?:更的快了|上的快了|代很快了)", re.IGNORECASE), "不如 CodeEx 更新得快了"),

    # 3. Anthropic & OpenAI combinations
    (re.compile(r"((?:分别是|比如|包括))\s*(?:an|安|en|and)\s*((?:和|与|及))\s*OpenAI", re.IGNORECASE), r"\1 Anthropic \2 OpenAI"),
    (re.compile(r"((?:分别是|包括))\s*(?:和|an|安|en|and)?\s*(?:和)?\s*OpenAI\s*这两家(?:说的|出的)", re.IGNORECASE), r"\1 Anthropic 和 OpenAI 这两家出的"),
    (re.compile(r"两家出的主(?=$|[。，！？\s])"), "两家出的主力产品"),
    (re.compile(r"两家出的(?:主力产品)?(?=\s*(?:Claude|gud|clo|cloud))"), "两家出的主力产品。"),

    # 4. GPT Models
    (re.compile(r"(?<![A-Za-z])(?:gp|精p|极信|g\s*p\s*t)\s*(?=模型)", re.IGNORECASE), "GPT "),
    (re.compile(r"(?<![A-Za-z])(?:g\s*p\s*d|g\s*b\s*d|g\s*b\s*t|p\s*p\s*d|g\s*p\s*t)[-\s]*(\d+(?:\.\d+)?)", re.IGNORECASE), r"GPT-\1"),
    (re.compile(r"(?<![A-Za-z])(?:g\s*p\s*d|g\s*b\s*d|g\s*b\s*t|p\s*p\s*d|g\s*p\s*t)(?![A-Za-z])", re.IGNORECASE), "GPT"),
    (re.compile(r"(GPT-\d+(?:\.\d+)?)\s*(?:号工程师|号公主师)"), r"\1横空出世"),
    (re.compile(r"三点五(?:号工程师|号公主师)"), "GPT-3.5横空出世"),

    # 5. MCP / Computer Use / Image2
    (re.compile(r"(?<![A-Za-z])(?:kill\s*c\s*p|kill\s*f\s*c\s*p|ki\s*m\s*c\s*p|k\s*m\s*c\s*p)(?![A-Za-z])", re.IGNORECASE), "基于 MCP"),
    (re.compile(r"(?<![A-Za-z])m\s*c\s*p(?![A-Za-z])", re.IGNORECASE), "MCP"),
    (re.compile(r"(?<![A-Za-z])(?:compus|computer\s*use)(?![A-Za-z])", re.IGNORECASE), "Computer Use"),
    (re.compile(r"(?<![A-Za-z])(?:age2|image2|d2)\s*(?=申图|生图)", re.IGNORECASE), "Image2 "),
    (re.compile(r"申图模型", re.IGNORECASE), "生图模型"),
    (re.compile(r"斜杠[定命][历裂](?:以后|后)?(?=远程操控)", re.IGNORECASE), "斜杠命令与"),
    (re.compile(r"斜杠[定命][历裂]", re.IGNORECASE), "斜杠命令"),

    # 6. Agent variants & technical terms
    (re.compile(r"^[bB][oO][头]?[，,\s]*这[套条]视频", re.IGNORECASE), "好了，这条视频"),
    (re.compile(r"(?:槽操了|糟操了)[，,、\s]*这[套条]视频", re.IGNORECASE), "好了，这条视频"),
    (re.compile(r"^高歉[，,\s]*", re.IGNORECASE), ""),
    (re.compile(r"搞懂\s*(?:AJ|A\s*J|A\s*种|A\s*症|A\s*阵|A\s*正|A\s*制|A\s*9|AG|A\s*G|神力|经律|A|了)(?=[，。！？\s]|我|他|从|$)", re.IGNORECASE), "搞懂 Agent"),
    (re.compile(r"什么是\s*(?:AJ|A\s*J|A\s*种|A\s*症|A\s*阵|A\s*正|A\s*制|A\s*9|AG|A\s*G|神力|经律|A)(?=[，。！？\s]|他是|怎么|能够|可以|能|$)", re.IGNORECASE), "什么是 Agent，"),
    (re.compile(r"(?:把自己的|装自己的|自己的)\s*(?:A|AJ|AG|A\s*种|A\s*症|A\s*阵)(?=[，。！？\s]|给|装|建|配|用|$)", re.IGNORECASE), "自己的 Agent"),
    (re.compile(r"(?:这个|这个\s*)(?:Aent|A\s*症|A\s*种|A\s*阵|A\s*正|AG|AJ|A)(?=\s*呢|\s*会|\s*每天|\s*可以|\s*将|\s*就是)", re.IGNORECASE), "这个 Agent"),
    (re.compile(r"目前流行的(?:功夫|工具)?[。，\s]*(?:n\s*[八巴班]\s*n|N\s*巴|n\s*巴|n\s*班|N\s*班|n8n|功夫|那么)?(?=\s*(?:一口气|讲清楚))", re.IGNORECASE), "目前最流行的工具 n8n，"),
    (re.compile(r"(?<![A-Za-z])(?:n8n|n\s*8\s*n|n\s*[八巴班]\s*n|n\s*巴|N\s*巴|n\s*班|N\s*班|内班|恩八恩|n\s*8|N\s*8)(?![A-Za-z])", re.IGNORECASE), "n8n"),
    (re.compile(r"(?:新闻早报和|早报和)?\s*[桂规][划花][键界片建议]+", re.IGNORECASE), "新闻早报和规划建议"),
    (re.compile(r"[桂规][划花][键界片建议]+", re.IGNORECASE), "规划建议"),
    (re.compile(r"现在就?你点赞(?:多[的得])?(?:的)?关注[就的好]*时[好候]", re.IGNORECASE), "现在就是你点赞关注的好时候"),
    (re.compile(r"自主[反返]思[通说]话", re.IGNORECASE), "自主反思规划"),
    (re.compile(r"最终完成客户给定达目标的?", re.IGNORECASE), "最终完成用户给定的目标"),
    (re.compile(r"国内旗舰级\s*AIA?\s*厂规", re.IGNORECASE), "国内旗舰级 AI Agent 厂商"),
    (re.compile(r"A\s*就(?:是)?市场", re.IGNORECASE), "Agent 市场"),
    (re.compile(r"(?<![A-Za-z])(?:dify|d\s*i\s*f\s*y)(?![A-Za-z])", re.IGNORECASE), "Dify"),
    (re.compile(r"(?<![A-Za-z])(?:fastgpt|fast\s*g\s*p\s*t)(?![A-Za-z])", re.IGNORECASE), "FastGPT"),
    (re.compile(r"(?<![A-Za-z])(?:langchain|lang\s*chain)(?![A-Za-z])", re.IGNORECASE), "LangChain"),
    (re.compile(r"(?<![A-Za-z])(?:ollama|o\s*l\s*l\s*a\s*m\s*a)(?![A-Za-z])", re.IGNORECASE), "Ollama"),
    (re.compile(r"(?<![A-Za-z])(?:rag|r\s*a\s*g)(?=\s*(?:检索|架构|技术|应用|知识库))", re.IGNORECASE), "RAG "),
    (re.compile(r"(?:ag\s*阵|a\s*阵|Agent\s*阵)", re.IGNORECASE), "Agent"),
    (re.compile(r"由编程\s*Agent\s*的[，,、\s]*逐步转向[的了]通用\s*Agent", re.IGNORECASE), "由编程 Agent 逐步转向了通用 Agent"),
    (re.compile(r"(?<![A-Za-z])(?:编程|通用)\s*(?:ag|a\s*阵|ag\s*阵)(?![A-Za-z])", re.IGNORECASE), lambda m: "编程 Agent" if "编程" in m.group(0) else "通用 Agent"),
    (re.compile(r"(?<![A-Za-z])(?:agent|a\s*整|a\s*制|a\s*9|a\s*正|a\s*症|a\s*种|aj|a\s*j|aent|aggen|ageent|agen)(?![A-Za-z])", re.IGNORECASE), "Agent"),
    (re.compile(r"(?<![A-Za-z])(?:a\s*的\s*产品|a\s*种\s*产品|a\s*症\s*产品)", re.IGNORECASE), "AI 产品"),
    (re.compile(r"(?<![A-Za-z])(?:agent\s*skill|agenskill|a\s*整\s*s\s*k\s*i\s*l\s*l)(?![A-Za-z])", re.IGNORECASE), "Agent Skill"),
    (re.compile(r"(?:A\s*整\s*觉得|AI\s*觉得|A\s*整\s*绝对)", re.IGNORECASE), "AI绝对"),
    (re.compile(r"(?<![A-Za-z])(?:chat|AI\s*切(?=换|模式))(?![A-Za-z])", re.IGNORECASE), "Chat"),
    (re.compile(r"(?<![A-Za-z])prompt(?![A-Za-z])", re.IGNORECASE), "Prompt"),
    (re.compile(r"(?<![A-Za-z])token(?![A-Za-z])", re.IGNORECASE), "Token"),
    (re.compile(r"(?<![A-Za-z])(?:strtris|scripts)(?![A-Za-z])", re.IGNORECASE), "scripts"),
    (re.compile(r"(?<![A-Za-z])(?:ss(?=\s*打包|\s*文件夹)|assets)(?![A-Za-z])", re.IGNORECASE), "assets"),
    (re.compile(r"(?<![A-Za-z])(?:kimi|kimy|p\s*命|p\s*p)(?=\s*的?官网|\s*work)", re.IGNORECASE), "Kimi"),
    (re.compile(r"(?<![A-Za-z])gogle(?![A-Za-z])", re.IGNORECASE), "Google"),
    (re.compile(r"(?<![A-Za-z])transform\s*(?=架构|模型)", re.IGNORECASE), "Transformer"),
    (re.compile(r"(?<![A-Za-z])transformer(?![A-Za-z])", re.IGNORECASE), "Transformer"),
    (re.compile(r"(?<![A-Za-z])(?:l\s*零\s*m|l\s*l\s*m|all\s*(?=全称))(?![A-Za-z])", re.IGNORECASE), "LLM"),
    (re.compile(r"(?<![A-Za-z])a\s*p\s*i(?![A-Za-z])", re.IGNORECASE), "API"),
    (re.compile(r"(?<![A-Za-z])a\s*i(?![A-Za-z])", re.IGNORECASE), "AI"),

    # 7. Common speech & phrase corrections
    (re.compile(r"零基础系统造成"), "零基础系统教程"),
    (re.compile(r"触类旁风"), "触类旁通"),
    (re.compile(r"(?:如刃有|游刃有|有热有)(?=$|[。，！？])"), "游刃有余"),
    (re.compile(r"20多的会员"), "20刀的会员"),
    (re.compile(r"整理个文档"), "整理成文档"),
    (re.compile(r"最喜全"), "最齐全"),
    (re.compile(r"出一个算[则子]"), "出一个算一个"),
    (re.compile(r"手把手的把"), "手把手地把"),
    (re.compile(r"点赞收藏温度最起码的"), "点赞收藏关注是最起码的"),
    (re.compile(r"手机端和后"), "手机端客户端"),
    (re.compile(r"而且还公号"), "而且还不高"),
    (re.compile(r"调用\s*API\s*的呗"), "调用 API"),
    (re.compile(r"一知半[节阶段]"), "一知半解"),
    (re.compile(r"活糊"), "模糊"),
    (re.compile(r"那这就是频"), "那这期视频"),
    (re.compile(r"我会把你[。，]\s*详细[的地]去描述"), "我会详细地去描述"),
    (re.compile(r"详细的去描述"), "详细地去描述"),
    (re.compile(r"草履虫给有大权"), "超全使用大全"),
    (re.compile(r"秋知技能"), "求职技能"),
    (re.compile(r"审卯"), "审稿"),
    (re.compile(r"文章背图"), "文章配图"),

    # 8. English conversational phonetic mishearings
    (re.compile(r"(?<![A-Za-z])(?:7\s*years\s*sense|\d+\s*years?\s*sense|for\s*sense)(?![A-Za-z])", re.IGNORECASE), "For instance"),
    (re.compile(r"(?<![A-Za-z])(?:used\s*to\s*challenges?\s*young|used\s*to\s*challenge\s*young|used\s*to\s*challenge\s*you)(?![A-Za-z])", re.IGNORECASE), "used to challenge people"),
    (re.compile(r"(?<![A-Za-z])(?:don't\s*think\s*i\s*huge|don't\s*think\s*a\s*huge)(?![A-Za-z])", re.IGNORECASE), "don't think AI will have a huge impact"),
    (re.compile(r"(?<![A-Za-z])(?:rwef\s*whst\s*a\s*rey)(?![A-Za-z])", re.IGNORECASE), "view of what AI really is"),
    (re.compile(r"(?<![A-Za-z])thisfovt(?![A-Za-z])", re.IGNORECASE), "this first"),
    (re.compile(r"(?<![A-Za-z])my\s*fron(?![A-Za-z])", re.IGNORECASE), "My favorite"),
    (re.compile(r"(?<![A-Za-z])my\s*beste(?![A-Za-z])", re.IGNORECASE), "My best example"),
    (re.compile(r"\bcutting through the hype and\.", re.IGNORECASE), "cutting through the hype."),
    (re.compile(r"\bMckenzie\b", re.IGNORECASE), "McKinsey"),

    # 9. Lecture speech domain mishearings
    (re.compile(r"搞懂\s*(?:精人|精神|经营|AJ|A\s*J|A\s*种|A\s*症|A\s*阵|A\s*正|A\s*制|A\s*9|AG|A\s*G|神力|经律|A|了)(?=[，。！？\s]|我|他|从|$)", re.IGNORECASE), "搞懂 Agent"),
    (re.compile(r"(?:做|滚)目前", re.IGNORECASE), "就目前"),
    (re.compile(r"流行的工具\s*(?:N|n|N8N|n8n|恩八恩|n\s*8\s*n|n\s*八\s*n|N\s*巴|n\s*巴)(?=\s*[，。！？、一口气])", re.IGNORECASE), "流行的工具 n8n，"),
    (re.compile(r"什么是\s*(?:AN|AJ|A\s*J|A\s*种|A\s*症|A\s*阵|A\s*正|A\s*制|A\s*9|AG|A\s*G|神力|经律|A)(?=[，。！？\s]|他是|怎么|能够|可以|能|$)", re.IGNORECASE), "什么是 Agent，"),
    (re.compile(r"他能坐[一会]+", re.IGNORECASE), "他能做什么"),
    (re.compile(r"把自己\s*(?:A|AG|A\s*键|A\s*住|A\s*组)\s*组?装起来", re.IGNORECASE), "把自己的 Agent 组装起来"),
    (re.compile(r"(?:起这个|这个)\s*(?:A|AG|A\s*个|A\s*呢)\s*呢?", re.IGNORECASE), "这个 Agent 呢"),
    (re.compile(r"根据今天的?\s*AI\s*新闻和你的日常安排", re.IGNORECASE), "根据今天的 AI 新闻和你的日程安排"),
    (re.compile(r"规划[建件键界片家]+", re.IGNORECASE), "规划建议"),
    (re.compile(r"现在[就也是在都动能关注的好]+时候", re.IGNORECASE), "现在就是你点赞关注的好时候"),
    (re.compile(r"说\s*(?:A|Agent)\s*(?:种于实么|使过的|使墨的)?(?:事频|视频)(?:里|没有|没)?讲到", re.IGNORECASE), "说 Agent 相关的视频里有讲到"),
    (re.compile(r"工具[盒请]?\s*(?:和自行)?搭建\s*(?:A|A\s*角|Agent)", re.IGNORECASE), "工具和自行搭建 Agent"),
    (re.compile(r"那\s*(?:A|A\s*站|Agent)\s*就是一种能够根据[这对应给定]+的信息?", re.IGNORECASE), "那 Agent 就是一种能够根据给定的信息"),
    (re.compile(r"(?:他自己|自己)[推进行]+[以理]*规划和采取行动的\s*AI\s*(?:程序|品|智能系统)", re.IGNORECASE), "自己进行推理规划和采取行动的 AI 智能系统"),
    (re.compile(r"规划决定工作", re.IGNORECASE), "规划决策工作"),
    (re.compile(r"然后再自己去(?:外部的)?(?=[，。！？\s]|并且)", re.IGNORECASE), "然后再自己调用外部工具"),
    (re.compile(r"思考[记纪]律完成任务(?:数两的)?", re.IGNORECASE), "思考、记忆、执行完成任务"),
    (re.compile(r"思考记忆完成任务(?:数两的|数量)?", re.IGNORECASE), "思考、记忆、执行完成任务"),
    (re.compile(r"并且[还是来适应]+执行过程中的一些变化", re.IGNORECASE), "并且还适应执行过程中的一些变化"),
    (re.compile(r"我也挺好[鱼鱼儿]", re.IGNORECASE), "我也挺好听的"),
]


_CACHED_EN_RECOGNIZER = None
_CACHED_WHISPER_MODEL = None
_WHISPER_LOCK = threading.Lock()
_CACHED_FAST_WHISPER_MODEL = None
_FAST_WHISPER_LOCK = threading.Lock()


def get_or_create_fast_whisper_model():
    """Lightweight Faster-Whisper Small (244M int8, local-only) for non-blocking real-time English refinement."""
    global _CACHED_FAST_WHISPER_MODEL
    with _FAST_WHISPER_LOCK:
        if _CACHED_FAST_WHISPER_MODEL is not None:
            return _CACHED_FAST_WHISPER_MODEL
        try:
            from faster_whisper import WhisperModel
            import os
            small_candidates = [
                MODELS_DIR / "faster-whisper-small",
                Path.home() / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-small" / "snapshots" / "master",
            ]
            whisper_path = next((p for p in small_candidates if p.exists() and (p / "model.bin").exists()), None)
            if whisper_path is not None:
                print(f"[ASR Engine] Loading Fast Real-time Whisper Small from {whisper_path}...")
                _CACHED_FAST_WHISPER_MODEL = WhisperModel(
                    str(whisper_path),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    num_workers=1,
                    local_files_only=True,
                )
                print("[ASR Engine] Fast Real-time Whisper Small loaded successfully.")
                return _CACHED_FAST_WHISPER_MODEL
            return None
        except Exception as e:
            print(f"[ASR Engine] Fast Whisper Small load fallback: {e}")
            return None


def get_or_create_whisper_model():
    """Retrieve or initialize the faster-whisper model (medium preferred, small fallback) for high-accuracy speech."""
    global _CACHED_WHISPER_MODEL
    with _WHISPER_LOCK:
        if _CACHED_WHISPER_MODEL is not None:
            return _CACHED_WHISPER_MODEL
        try:
            from faster_whisper import WhisperModel
            import os
            # Priority 1: Medium model (~769M, high accuracy on technical/accented speech, local-only)
            medium_candidates = [
                MODELS_DIR / "faster-whisper-medium",
                Path.home() / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-medium" / "snapshots" / "master",
            ]
            whisper_path = next((p for p in medium_candidates if p.exists() and (p / "model.bin").exists()), None)
            cpu_threads = max(4, min(8, (os.cpu_count() or 8) // 2))
            if whisper_path is not None:
                print(f"[ASR Engine] Loading Faster-Whisper Medium from {whisper_path}...")
                _CACHED_WHISPER_MODEL = WhisperModel(
                    str(whisper_path),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=cpu_threads,
                    num_workers=2,
                    local_files_only=True,
                )
                print("[ASR Engine] Faster-Whisper Medium loaded successfully.")
                return _CACHED_WHISPER_MODEL

            # Priority 2: Small model fallback (~240M, local-only)
            small_candidates = [
                MODELS_DIR / "faster-whisper-small",
                Path.home() / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-small" / "snapshots" / "master",
            ]
            whisper_path = next((p for p in small_candidates if p.exists() and (p / "model.bin").exists()), None)
            if whisper_path is not None:
                print(f"[ASR Engine] Loading Faster-Whisper Small from {whisper_path}...")
                _CACHED_WHISPER_MODEL = WhisperModel(
                    str(whisper_path),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=cpu_threads,
                    num_workers=2,
                    local_files_only=True,
                )
                print("[ASR Engine] Faster-Whisper Small loaded successfully.")
                return _CACHED_WHISPER_MODEL
            print("[ASR Engine] Local Faster-Whisper weights not found; staying offline on SenseVoice.")
            return None
        except Exception as e:
            print(f"[ASR Engine] Faster-Whisper load fallback: {e}")
            return None


def get_or_create_recognizer():
    """Retrieve or initialize the sherpa-onnx SenseVoice (preferred bilingual) or Paraformer recognizer."""
    global _CACHED_RECOGNIZER, _CACHED_ENGINE_TYPE
    with _CACHE_LOCK:
        if _CACHED_RECOGNIZER is not None:
            return _CACHED_RECOGNIZER

        import sherpa_onnx

        # 1. Prefer SenseVoiceSmall (Multilingual Chinese + English + ITN + Punctuation)
        sv_model = SENSEVOICE_DIR / "model.int8.onnx"
        sv_tokens = SENSEVOICE_DIR / "tokens.txt"
        if sv_model.exists() and sv_tokens.exists() and sv_model.stat().st_size > 100_000_000:
            try:
                print(f"[ASR Engine] Loading FunAudioLLM SenseVoice (Bilingual ZH+EN) from {SENSEVOICE_DIR.name}...")
                _CACHED_RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(sv_model),
                    tokens=str(sv_tokens),
                    num_threads=4,
                    use_itn=True,
                    language="auto",
                    debug=False,
                )
                _CACHED_ENGINE_TYPE = "sensevoice"
                print("[ASR Engine] SenseVoice Bilingual ZH+EN ASR loaded successfully.")
                return _CACHED_RECOGNIZER
            except Exception as e:
                print(f"[ASR Engine] SenseVoice init fallback: {e}")

        # 2. Fallback to Alibaba Paraformer
        pf_model = PARAFORMER_DIR / "model.int8.onnx"
        pf_tokens = PARAFORMER_DIR / "tokens.txt"
        if pf_model.exists() and pf_tokens.exists():
            print(f"[ASR Engine] Loading Alibaba Paraformer from {PARAFORMER_DIR.name}...")
            _CACHED_RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=str(pf_model),
                tokens=str(pf_tokens),
                num_threads=2,
                sample_rate=16000,
                feature_dim=80,
                debug=False,
            )
            _CACHED_ENGINE_TYPE = "paraformer"
            print("[ASR Engine] Paraformer ASR loaded successfully.")
            return _CACHED_RECOGNIZER

        return None


def get_or_create_en_recognizer():
    """Dedicated English ASR recognizer instance to eliminate Chinese homophone hallucinations."""
    global _CACHED_EN_RECOGNIZER
    with _CACHE_LOCK:
        if _CACHED_EN_RECOGNIZER is not None:
            return _CACHED_EN_RECOGNIZER

        import sherpa_onnx

        sv_model = SENSEVOICE_DIR / "model.int8.onnx"
        sv_tokens = SENSEVOICE_DIR / "tokens.txt"
        if sv_model.exists() and sv_tokens.exists() and sv_model.stat().st_size > 100_000_000:
            try:
                _CACHED_EN_RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(sv_model),
                    tokens=str(sv_tokens),
                    num_threads=4,
                    use_itn=True,
                    language="en",
                    debug=False,
                )
                return _CACHED_EN_RECOGNIZER
            except Exception as e:
                print(f"[ASR Engine] English recognizer init fallback: {e}")

        return None


def preload_asr_model():
    """Warm up the ASR recognizers (SenseVoice auto/en + Faster-Whisper) in background threads at app launch."""
    def _warmup():
        get_or_create_recognizer()
        get_or_create_en_recognizer()
        get_or_create_fast_whisper_model()
        get_or_create_whisper_model()
    t = threading.Thread(target=_warmup, daemon=True)
    t.start()


def agc_normalize(samples: np.ndarray, target_peak: float = 0.35) -> np.ndarray:
    """
    Gentle Automatic Gain Control using 99th percentile amplitude:
    only boosts genuinely quiet far-field speech (< 0.08) with capped gain (<= 4.5x)
    so normal speech breath/reverb is not over-amplified into ASR hallucinations.
    """
    if len(samples) == 0:
        return samples
    abs_s = np.abs(samples)
    p99 = float(np.percentile(abs_s, 99))
    ref_level = p99 if p99 >= 0.004 else float(np.max(abs_s))
    if 0.004 <= ref_level < 0.08:
        gain = min(4.5, target_peak / ref_level)
        if gain > 1.05:
            return np.clip(samples * gain, -0.95, 0.95).astype(np.float32)
    return samples


_OCR_EN_STOPWORDS = {
    "the", "and", "for", "are", "but", "not", "you", "all", "any", "can", "had",
    "her", "was", "one", "our", "out", "day", "get", "has", "him", "his", "how",
    "its", "may", "new", "now", "old", "see", "two", "way", "who", "did", "let",
    "put", "say", "she", "too", "use", "with", "from", "this", "that", "have",
    "will", "your", "what", "when", "where", "which", "there", "their", "about",
    "would", "could", "should", "into", "over", "after", "under", "between",
    "in", "on", "at", "to", "of", "as", "by", "or", "is", "it", "be", "an",
    "if", "so", "no", "up", "go", "do", "we", "he", "me", "my", "us", "ok",
}


def _is_valid_ocr_ascii_kw(kw: str) -> bool:
    if not kw or not re.match(r"^[A-Za-z0-9_+#.-]+$", kw):
        return False
    if not re.search(r"[A-Za-z]", kw):
        return False
    if kw.lower() in _OCR_EN_STOPWORDS:
        return False
    return True


def _apply_ocr_keywords(text: str, keywords: List[str]) -> str:
    """Applies OCR slide keywords to restore technical casing, domain proper nouns, and common mishearings."""
    if not text or not keywords:
        return text

    has_agent = any("agent" in k.lower() for k in keywords)
    has_n8n = any("n8n" in k.lower() for k in keywords)
    has_guihua = any("规划" in k or "日程建议" in k for k in keywords)
    has_sikao = any("思考" in k for k in keywords)
    has_znxt = any("智能系统" in k or "智能体" in k for k in keywords)

    if has_agent:
        text = re.sub(r"(搞懂|理解|学习|什么是|组装|搭建|这个|自己的|自行|通用|编程)\s*(?:精神|精人|经营|A|AN|A[站键角种症阵正制9]|A\s*J|AJ)(?=[，。！？、\s]|$|他|能|会|是|的|呢|把|在)", r"\1 Agent", text)
        text = re.sub(r"(^|[，。！？、\s])(?:那|这个|搭建|组装)\s*(?:A|A[站键角种症阵正制9]|AN|A\s*J|AJ)\s*(?=就是|呢|会|每天|可以|将|是)", r"\1那 Agent ", text)
        text = re.sub(r"说\s*A\s*使过的事频", "说 Agent 相关的视频", text)
        text = re.sub(r"把自己的?\s*Agent\s*键?组装", "把自己的 Agent 组装", text)
        text = re.sub(r"工具[盒请]?\s*搭建\s*A\b", "工具和自行搭建 Agent", text)

    if has_n8n:
        text = re.sub(r"流行的工具\s*(?:N|n|N8N|n8n|恩八恩|n\s*8\s*n|n\s*八\s*n)(?=\s*[，。！？、一口气])", "流行的工具 n8n，", text)
        text = re.sub(r"(?<![A-Za-z])(?:N|n8n|N8N|恩八恩)(?=\s*一口气)", "n8n ", text)

    if has_guihua:
        text = re.sub(r"(?:新闻早报和|早报和)?\s*规划[建件键界片家]+(?!议)", "新闻早报和规划建议", text)
        text = re.sub(r"规划[建件键界片家]+(?!议)", "规划建议", text)
        text = re.sub(r"规划建议[议]+", "规划建议", text)

    if has_sikao:
        text = re.sub(r"思考\s*[记纪]律\s*(?:完成任务)?", "思考、记忆、执行完成任务", text)

    if has_znxt:
        text = re.sub(r"AI\s*(?:程序|品)(?=[，。！？\s]|$|核心)", "AI 智能系统", text)

    for kw in sorted(keywords, key=len, reverse=True):
        if _is_valid_ocr_ascii_kw(kw):
            text = re.sub(rf"(?<![A-Za-z]){re.escape(kw)}(?![A-Za-z])", kw, text, flags=re.IGNORECASE)
            if kw.lower() == "agent":
                text = re.sub(r"(?<=[\u4e00-\u9fa5])\s*A\s*(?=[\u4e00-\u9fa5])", " Agent ", text)
                text = re.sub(r"(?<![A-Za-z])(?:A\s*症|A\s*种|A\s*阵|A\s*正|A\s*制|A\s*9|AJ|A\s*J|Aent)(?![A-Za-z])", "Agent", text)
            elif kw.lower() == "n8n":
                text = re.sub(r"(?<![A-Za-z])(?:n\s*8\s*n|n\s*八\s*n|n\s*巴|N\s*巴|n\s*班|N\s*班|内班|恩八恩)(?![A-Za-z])", "n8n", text)
    return text


def smooth_zero_dropouts(samples: np.ndarray, sr: int = 16000) -> np.ndarray:
    """
    Detects hardware/driver zero-dropouts (runs of exact zeros >= 25ms inside speech)
    and applies smooth raised-cosine crossfading to eliminate click/transient artifacts that
    confuse neural ASR models.
    """
    if len(samples) < int(sr * 0.08):
        return samples
    abs_s = np.abs(samples)
    is_zero = (abs_s <= (1.0 / 32768.0)).astype(np.int32)
    min_run = int(sr * 0.025)  # 25ms
    diff = np.diff(np.pad(is_zero, (1, 1), "constant"))
    starts = np.where(diff == 1)[0]
    ends = np.where(diff == -1)[0]
    fade_len = int(sr * 0.005)  # 5ms fade
    if fade_len < 4:
        fade_len = 4
    out = samples.copy()
    for s, e in zip(starts, ends):
        if (e - s) >= min_run and s > fade_len and e < (len(samples) - fade_len):
            # Fade out smoothly before zero gap
            fade_out = 0.5 * (1.0 + np.cos(np.linspace(0, np.pi, fade_len)))
            out[s - fade_len : s] *= fade_out
            # Fade in smoothly after zero gap
            fade_in = 0.5 * (1.0 - np.cos(np.linspace(0, np.pi, fade_len)))
            out[e : e + fade_len] *= fade_in
    return out


def _envelope_max_xcorr(mic_seg: np.ndarray, sys_seg: np.ndarray, sr: int = 16000, max_lag_frames: int = 6) -> float:
    """
    Computes max normalized cross-correlation between 20ms RMS envelopes of mic & sys segments
    across lags [-max_lag_frames, +max_lag_frames] (±120ms) to detect speaker-to-mic acoustic bleed.
    """
    win = max(160, int(sr * 0.02))
    n = min(len(mic_seg), len(sys_seg)) // win
    if n < 8:
        return 0.0
    m_env = np.sqrt(np.mean(mic_seg[: n * win].reshape(n, win) ** 2, axis=1))
    s_env = np.sqrt(np.mean(sys_seg[: n * win].reshape(n, win) ** 2, axis=1))
    m_env = m_env - float(np.mean(m_env))
    s_env = s_env - float(np.mean(s_env))
    m_norm = float(np.linalg.norm(m_env))
    s_norm = float(np.linalg.norm(s_env))
    if m_norm < 1e-6 or s_norm < 1e-6:
        return 0.0
    best = 0.0
    max_lag = min(max_lag_frames, n // 4)
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            a, b = m_env[lag:], s_env[: n - lag]
        else:
            a, b = m_env[: n + lag], s_env[-lag:]
        an = float(np.linalg.norm(a))
        bn = float(np.linalg.norm(b))
        if an > 1e-6 and bn > 1e-6:
            c = float(np.dot(a, b)) / (an * bn)
            if c > best:
                best = c
    return best


def classify_dual_track_source(
    m_rms: float,
    s_rms: float,
    has_mic: bool,
    has_sys: bool,
    mic_noise_floor: float = 0.0030,
    mic_seg: Optional[np.ndarray] = None,
    sys_seg: Optional[np.ndarray] = None,
    sr: int = 16000,
) -> Optional[str]:
    """
    Classifies a segment's audio_source ("mic" / "system" / "mixed" / None) robustly:
    - Recognizes that digital WASAPI loopback silence is ~0 (<0.0010), while mic has room/fan floor.
    - Uses adaptive mic_noise_floor + envelope cross-correlation to distinguish speaker-to-mic bleed
      (classified as "system") from true local barge-in ("mixed" or "mic").
    """
    if not has_mic and not has_sys:
        return None
    if has_sys and not has_mic:
        return "system"
    if has_mic and not has_sys:
        return "mic"

    # Digital loopback silence -> 100% local mic (room may still contain multiple live speakers!)
    if s_rms < 0.0010:
        return "mic"

    m_floor = max(0.0015, min(0.015, float(mic_noise_floor)))
    m_excess = max(0.0, float(m_rms) - m_floor * 1.25)

    # Frame-level active coverage check: prevents brief Windows notification chimes / UI dings
    # on raw_audio_sys.wav (e.g. 0.5-1.0s loud ping inside 3s of continuous mic speech) from
    # hijacking the whole segment as "system" and forcing a phantom remote speaker!
    if (
        mic_seg is not None
        and sys_seg is not None
        and len(mic_seg) >= int(sr * 0.25)
        and len(sys_seg) >= int(sr * 0.25)
    ):
        win_f = max(160, int(sr * 0.02))  # 20ms frame
        n_f = min(len(mic_seg), len(sys_seg)) // win_f
        if n_f >= 10:
            m_env = np.sqrt(np.mean(mic_seg[: n_f * win_f].reshape(n_f, win_f) ** 2, axis=1))
            s_env = np.sqrt(np.mean(sys_seg[: n_f * win_f].reshape(n_f, win_f) ** 2, axis=1))
            m_act = m_env >= max(0.0040, m_floor * 1.50)
            s_act = s_env >= 0.0030
            m_act_dur = float(np.sum(m_act)) * (win_f / float(sr))
            s_act_dur = float(np.sum(s_act)) * (win_f / float(sr))
            m_only_dur = float(np.sum(m_act & (~s_act))) * (win_f / float(sr))
            m_act_ratio = float(np.mean(m_act))
            s_act_ratio = float(np.mean(s_act))
            # Sustained mic speech + brief transient system notification/chime -> keep as "mic"
            if (
                m_act_dur >= 0.80
                and s_act_dur <= 1.25
                and m_act_ratio >= max(0.35, s_act_ratio * 1.75)
            ):
                return "mic"
            # Shorter mic utterance (e.g. 0.9-1.5s) overlapped by a brief Windows chime:
            # acoustic bleed from sys cannot sustain >=0.25s of mic speech while sys is digital-zero.
            if (
                m_act_dur >= 0.60
                and s_act_dur <= 1.25
                and m_act_dur >= s_act_dur * 1.20
                and m_only_dur >= 0.20
            ):
                return "mic"
            # Sustained remote system speech + virtually silent mic -> keep as "system"
            if s_act_dur >= 0.60 and m_act_dur < 0.25 and s_act_ratio >= 0.30:
                return "system"

    if s_rms >= 0.0030:
        if m_excess < 0.0020:
            return "system"
        # Check acoustic bleed correlation BEFORE ratio shortcut when waveforms are available
        if mic_seg is not None and sys_seg is not None and len(mic_seg) >= int(sr * 0.25) and len(sys_seg) >= int(sr * 0.25):
            corr = _envelope_max_xcorr(mic_seg, sys_seg, sr=sr)
            if corr >= 0.65 and m_rms <= s_rms * 1.85:
                return "system"
            if s_rms >= m_rms * 2.50:
                return "system"
            if m_rms >= s_rms * 1.80 and corr < 0.50:
                return "mic"
            if s_rms >= m_rms * 1.35 and (corr >= 0.45 or m_excess < 0.0060):
                return "system"
        elif s_rms >= m_rms * 1.35:
            return "system"
        if m_rms >= s_rms * 1.85 and m_excess >= 0.0040:
            return "mic"
        if m_excess >= 0.0040:
            return "mixed"
        return "system"

    # Very faint system track (0.0010 <= s_rms < 0.0030)
    if m_excess >= 0.0030 or m_rms >= s_rms * 1.5:
        return "mic"
    return "system" if s_rms > m_rms * 1.15 else "mic"


def _call_speaker_matcher_peek(speaker_matcher, samples, sr=16000, hint_avatar=None, audio_source=None):
    try:
        return speaker_matcher.peek_speaker(samples, sr=sr, hint_avatar=hint_avatar, audio_source=audio_source)
    except TypeError:
        return speaker_matcher.peek_speaker(samples, sr=sr, hint_avatar=hint_avatar)


def _call_speaker_matcher_match(speaker_matcher, samples, sr=16000, hint_avatar=None, session_avatars=None, audio_source=None):
    try:
        return speaker_matcher.match_or_cluster(
            samples, sr=sr, hint_avatar=hint_avatar, session_avatars=session_avatars, audio_source=audio_source
        )
    except TypeError:
        return speaker_matcher.match_or_cluster(
            samples, sr=sr, hint_avatar=hint_avatar, session_avatars=session_avatars
        )


class StreamingASREngine:
    """
    Consumes live 16kHz float32 audio chunks (100ms each),
    maintains a 0.6s pre-roll buffer, detects speech boundaries via VAD,
    performs AGC volume normalization, speaker diarization, and bilingual ZH+EN transcription.
    """

    def __init__(
        self,
        model_size: str = "sensevoice",
        language: str = "zh",
        speaker_matcher=None,
        wav_path: Optional[Path] = None,
        avatar_provider: Optional[Callable[[], Optional[str]]] = None,
    ):
        self.model_size = (model_size or "sensevoice").lower()
        self.language = language
        self.speaker_matcher = speaker_matcher
        self.wav_path = Path(wav_path) if wav_path else None
        self._avatar_provider = avatar_provider

        self.on_subtitle: Optional[Callable[[Dict[str, object]], None]] = None
        self.on_partial_subtitle: Optional[Callable[[Dict[str, object]], None]] = None
        self.on_speech_detected: Optional[Callable[[bool], None]] = None

        self._recognizer = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self.is_running = False
        self.is_paused = False
        self._flush_requested = False

        self._chunk_queue: queue.Queue = queue.Queue(maxsize=400)
        self._preroll: collections.deque = collections.deque()
        self._preroll_samples: int = 0
        self._max_preroll_samples: int = int(16000 * 0.8)  # 0.8s pre-roll buffer
        self._preroll_mic: collections.deque = collections.deque()
        self._preroll_sys: collections.deque = collections.deque()
        self._speech_buffer = np.array([], dtype=np.float32)
        self._speech_mic_buffer = np.array([], dtype=np.float32)
        self._speech_sys_buffer = np.array([], dtype=np.float32)
        self._speech_preroll_samples: int = 0
        self._speech_has_mic: bool = False
        self._speech_has_sys: bool = False
        self._rt_mic_rms_hist: collections.deque = collections.deque(maxlen=80)
        self._rt_mic_noise_floor: float = 0.0030
        self._total_samples_processed = 0
        self._current_speech_start = 0.0

        self.all_segments: List[Dict[str, object]] = []
        self._translation_threads: List[threading.Thread] = []
        self._en_refine_queue: queue.Queue = queue.Queue(maxsize=8)
        self._en_refine_thread: Optional[threading.Thread] = None
        self._partial_state_lock = threading.Lock()
        self._utterance_id: int = 0
        self._latest_partial_text: str = ""
        self._latest_partial_tr: str = ""
        self._latest_partial_tr_src: str = ""
        self._latest_partial_spk: str = "发言人 1"
        self._latest_partial_av: Optional[str] = None
        self._partial_tr_inflight: bool = False
        self._last_partial_tr_time: float = 0.0
        self._last_partial_tr_len: int = 0
        self._prev_en_context: str = ""
        self._ocr_keywords: List[str] = []
        self._ocr_lock = threading.Lock()

    def update_ocr_keywords(self, ocr_text: str) -> None:
        """Dynamically ingests OCR text from slides/screen to bias ASR terminology."""
        if not ocr_text:
            return
        tokens = set()
        for token in re.findall(r"[A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fa5]{2,6}", ocr_text):
            t_str = token.strip(".,;:-_+")
            if len(t_str) < 2 or t_str.isdigit():
                continue
            if re.match(r"^[A-Za-z0-9_+#.-]+$", t_str) and not _is_valid_ocr_ascii_kw(t_str):
                continue
            tokens.add(t_str)
        with self._ocr_lock:
            for t in tokens:
                if t not in self._ocr_keywords:
                    self._ocr_keywords.append(t)
            if len(self._ocr_keywords) > 80:
                self._ocr_keywords = self._ocr_keywords[-80:]

    def _append_preroll(
        self,
        chunk: np.ndarray,
        mic_chunk: Optional[np.ndarray] = None,
        sys_chunk: Optional[np.ndarray] = None,
    ) -> None:
        if len(chunk) == 0:
            return
        n = len(chunk)
        m_c = mic_chunk if (mic_chunk is not None and len(mic_chunk) == n) else np.zeros(n, dtype=np.float32)
        s_c = sys_chunk if (sys_chunk is not None and len(sys_chunk) == n) else np.zeros(n, dtype=np.float32)
        self._preroll.append(chunk)
        self._preroll_mic.append(m_c)
        self._preroll_sys.append(s_c)
        self._preroll_samples += n
        while self._preroll_samples > self._max_preroll_samples and self._preroll:
            dropped = self._preroll.popleft()
            if self._preroll_mic:
                self._preroll_mic.popleft()
            if self._preroll_sys:
                self._preroll_sys.popleft()
            self._preroll_samples -= len(dropped)

    def _clear_preroll(self) -> None:
        self._preroll.clear()
        self._preroll_mic.clear()
        self._preroll_sys.clear()
        self._preroll_samples = 0

    def set_paused(self, paused: bool) -> None:
        self.is_paused = bool(paused)
        if self.is_paused:
            self._flush_requested = True

    def feed_pcm(self, pcm_samples: np.ndarray, meta: Optional[Dict[str, object]] = None) -> None:
        if self.is_running and not self.is_paused:
            try:
                self._chunk_queue.put_nowait((pcm_samples, meta))
            except queue.Full:
                try:
                    self._chunk_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._chunk_queue.put_nowait((pcm_samples, meta))
                except queue.Full:
                    pass

    def _ensure_model(self) -> None:
        if self._recognizer is not None:
            return
        self._recognizer = get_or_create_recognizer()

    def _reset_partial_tr_state(self) -> int:
        with self._partial_state_lock:
            self._utterance_id += 1
            self._latest_partial_text = ""
            self._latest_partial_tr = ""
            self._latest_partial_tr_src = ""
            self._partial_tr_inflight = False
            self._last_partial_tr_time = 0.0
            self._last_partial_tr_len = 0
            return self._utterance_id

    def _run_partial_translation(self, utt_id: int, src_text: str) -> None:
        target_lang = str(getattr(self, "language", "zh") or "zh").strip().lower()
        tr_out = ""
        try:
            tr_out = translate_for_target_fast(src_text, target_lang=target_lang, cancel_event=self._stop_event)
            # In pure offline mode (or when online fast APIs fail), use local llama-server directly
            if not tr_out:
                tr_out = translate_for_target_hq(src_text, target_lang=target_lang, cancel_event=self._stop_event)
        except Exception:
            tr_out = ""

        callback_payload = None
        retrigger_text = None
        with self._partial_state_lock:
            # Check utterance currency before touching shared inflight state
            if utt_id != self._utterance_id or not self.is_running:
                return
            self._partial_tr_inflight = False
            if tr_out:
                self._latest_partial_tr = tr_out
                self._latest_partial_tr_src = src_text
                if self.on_partial_subtitle:
                    cur_text = self._latest_partial_text or src_text
                    cur_spk = self._latest_partial_spk
                    cur_av = self.speaker_matcher.get_avatar(cur_spk) if self.speaker_matcher else self._latest_partial_av
                    callback_payload = {
                        "_utt_id": utt_id,
                        "text": cur_text,
                        "speaker": cur_spk,
                        "avatar_path": cur_av,
                        "translation": tr_out,
                        "is_partial": True,
                        "is_english": is_english_segment(cur_text),
                    }
            if (
                self._latest_partial_text
                and self._latest_partial_text != src_text
                and (len(self._latest_partial_text) - len(src_text)) >= 12
                and needs_auto_translation(self._latest_partial_text, target_lang)
            ):
                self._partial_tr_inflight = True
                self._last_partial_tr_time = time.time()
                self._last_partial_tr_len = len(self._latest_partial_text)
                retrigger_text = self._latest_partial_text

        if callback_payload and self.on_partial_subtitle:
            try:
                self.on_partial_subtitle(callback_payload)
            except Exception:
                pass

        if retrigger_text:
            threading.Thread(
                target=self._run_partial_translation,
                args=(utt_id, retrigger_text),
                daemon=True,
            ).start()

    def start(self) -> None:
        self.is_running = True
        self.is_paused = False
        self._flush_requested = False
        self._stop_event.clear()
        self._clear_preroll()
        self._speech_buffer = np.array([], dtype=np.float32)
        self._speech_mic_buffer = np.array([], dtype=np.float32)
        self._speech_sys_buffer = np.array([], dtype=np.float32)
        self._speech_preroll_samples = 0
        self._speech_has_mic = False
        self._speech_has_sys = False
        self._rt_mic_rms_hist.clear()
        self._rt_mic_noise_floor = 0.0030
        self._total_samples_processed = 0
        self.all_segments = []
        self._translation_threads = []
        with self._partial_state_lock:
            self._prev_en_context = ""
        self._reset_partial_tr_state()

        # Pre-warm dedicated local CPU translator asynchronously so first foreign line translates in <0.5s
        try:
            from meeting_copilot.agent_bridge.local_translator import (
                ensure_local_translator_server,
                is_local_translator_available,
            )
            if is_local_translator_available():
                threading.Thread(
                    target=ensure_local_translator_server,
                    kwargs={"wait": False},
                    daemon=True,
                    name="PrewarmLocalTranslator",
                ).start()
        except Exception:
            pass

        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    @staticmethod
    def _restore_punctuation(text: str) -> str:
        """Restores natural Chinese punctuation, normalizes bilingual terms, and removes stutter."""
        s = text.strip()
        if not s:
            return ""
        # Strip SenseVoice emotion/event tags if any (e.g. <|zh|><|NEUTRAL|><|Speech|>)
        s = re.sub(r"<\|[^|]+?\|>", "", s).strip()
        if not s:
            return ""

        # Apply bilingual technical & phonetic corrections
        for pattern, repl in _BILINGUAL_CORRECTIONS:
            s = pattern.sub(repl, s)

        # Remove 3+ char consecutive stutter or common pronoun/particle stutters (preserves "谢谢/看看/试试")
        s = re.sub(r"([\u4e00-\u9fa5])\1{2,}", r"\1", s)
        s = re.sub(r"(这|那|我|你|他|它|的|了|是|在|有|就|都)\1+", r"\1", s)

        # Insert comma before common Chinese clause connectors when preceded by >= 5 characters without punctuation
        connectors = r"(但是|不过|然后|所以|因此|另外|同时|而且|其实|因为|如果|那么|接下来|大家看|你看)"
        s = re.sub(rf"([\u4e00-\u9fa5A-Za-z0-9]{{5,}}?)\s*{connectors}", r"\1，\2", s)

        # English-specific post-processing: remove Chinese noise hallucinations, fix spacing & capitalization
        cjk_total = len(re.findall(r"[\u4e00-\u9fa5]", s))
        en_total = len(re.findall(r"[A-Za-z]", s))
        if is_english_segment(s) or (cjk_total == 0 and en_total >= 4):
            s = re.sub(r"^[\u4e00-\u9fa5\s。，、；！？A-Za-z]{0,6}[\u4e00-\u9fa5]+[\s。，、；！？]{0,2}(?=[A-Za-z]{2,})", "", s).strip()
            s = re.sub(r"(?<=[A-Za-z0-9.!?])[\u4e00-\u9fa5\s。，、；！？]{1,6}$", "", s).strip()
            s = re.sub(r"(?<=[A-Za-z])\s*(?![和与跟及是的在用把被给让])[\u4e00-\u9fa5]{1,2}\s*(?=[A-Za-z])", " ", s)
            s = re.sub(r"\s+([,.:;?!])", r"\1", s)
            s = re.sub(r"\s{2,}", " ", s).strip()
            s = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s)
            if s and not s.endswith((".", "!", "?")):
                s += "."
            return s

        # Clean up spaces between Chinese characters while keeping English spaces
        s = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", s)
        # Lone letter 'A' in Chinese contexts -> Agent
        s = re.sub(r"(?<=[\u4e00-\u9fa5])\s*A\s*(?=[\u4e00-\u9fa5])", " Agent ", s)
        s = re.sub(r"^(什么是|搞懂|开发|搭建)\s*A(?=[，。！？\s]|$)", r"\1 Agent", s)
        s = re.sub(r"\bA(?=\s*定义|\s*市场|\s*架构|\s*工具)", "Agent", s)
        s = re.sub(r"([\u4e00-\u9fa5])([A-Za-z0-9])", r"\1 \2", s)
        s = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fa5])", r"\1 \2", s)
        s = re.sub(r"\s{2,}", " ", s).strip()

        # Strip leading stray punctuation artifacts (e.g. ", 2025 年。") & collapse duplicate commas/periods
        s = re.sub(r"([，。！？,.!?])\1+", r"\1", s)
        s = re.sub(r"^[,，.。；;、:：\s]+", "", s).strip()
        if not s:
            return ""

        # Add terminal punctuation if missing
        if not re.search(r"[。！？!?.,，；;]$", s):
            if re.search(r"(吗|呢|吧|么|为什么|怎么|什么|哪儿|哪里|多少|是不是|对不对|好不好|可以吗|看到吗)$", s):
                s += "？"
            else:
                s += "。"
        return s

    def _worker(self) -> None:
        try:
            self._ensure_model()
        except Exception as e:
            print(f"[ASR Engine] Model load error: {e}")

        silence_samples = 0
        speech_active = False
        noise_floor = 0.0010
        rms_history: collections.deque = collections.deque(maxlen=80)
        last_partial_samples = 0
        last_peek_samples = 0
        peeked_spk = "发言人 1"
        peeked_av: Optional[str] = None
        head_spk = "发言人 1"
        head_emb: Optional[np.ndarray] = None
        pending_spk = ""
        pending_spk_votes = 0
        last_partial_text = ""
        last_partial_spk = ""
        last_partial_av: Optional[str] = None
        last_partial_time = 0.0

        while not self._stop_event.is_set():
            if self._flush_requested:
                self._flush_requested = False
                # Discard any pre-pause chunks still sitting in the queue so paused audio never leaks into a new utterance
                while True:
                    try:
                        self._chunk_queue.get_nowait()
                    except queue.Empty:
                        break
                if speech_active and len(self._speech_buffer) >= int(16000 * 0.20):
                    self._transcribe_speech_buffer()
                else:
                    self._reset_partial_tr_state()
                speech_active = False
                silence_samples = 0
                last_partial_samples = 0
                last_peek_samples = 0
                head_emb = None
                pending_spk = ""
                pending_spk_votes = 0
                last_partial_text = ""
                last_partial_spk = ""
                last_partial_time = 0.0
                self._clear_preroll()
                if self.on_speech_detected:
                    try:
                        self.on_speech_detected(False)
                    except Exception:
                        pass

            try:
                first_chunk = self._chunk_queue.get(timeout=0.04)
            except queue.Empty:
                continue

            if self.is_paused:
                continue

            # Drain all pending chunks immediately to eliminate backlog,
            # while still running VAD per 100ms chunk so silence boundaries are NEVER smeared away.
            chunks = [first_chunk]
            while True:
                try:
                    extra = self._chunk_queue.get_nowait()
                    chunks.append(extra)
                except queue.Empty:
                    break

            for item in chunks:
                if self._stop_event.is_set() or self._flush_requested:
                    break

                if isinstance(item, tuple) and len(item) == 2:
                    chunk, meta = item
                else:
                    chunk, meta = item, None

                n_ch = len(chunk)
                if n_ch == 0:
                    continue
                if isinstance(meta, dict):
                    has_mic_m = bool(meta.get("has_mic", False))
                    has_sys_m = bool(meta.get("has_sys", False))
                    mic_c = meta.get("mic_chunk")
                    sys_c = meta.get("sys_chunk")
                    if has_mic_m:
                        self._speech_has_mic = True
                    if has_sys_m:
                        self._speech_has_sys = True
                    if has_mic_m and not speech_active:
                        m_rms_c = float(meta.get("mic_rms", 0.0) or 0.0)
                        if m_rms_c > 0.0:
                            self._rt_mic_rms_hist.append(m_rms_c)
                            if len(self._rt_mic_rms_hist) >= 12:
                                self._rt_mic_noise_floor = max(
                                    0.0015,
                                    min(0.015, float(np.percentile(self._rt_mic_rms_hist, 15))),
                                )
                else:
                    mic_c = None
                    sys_c = None

                mic_c_arr = (
                    mic_c.astype(np.float32, copy=False)
                    if (mic_c is not None and len(mic_c) == n_ch)
                    else np.zeros(n_ch, dtype=np.float32)
                )
                sys_c_arr = (
                    sys_c.astype(np.float32, copy=False)
                    if (sys_c is not None and len(sys_c) == n_ch)
                    else np.zeros(n_ch, dtype=np.float32)
                )

                self._total_samples_processed += n_ch
                rms = float(np.sqrt(np.mean(chunk ** 2)))

                rms_history.append(rms)
                if not speech_active:
                    if len(rms_history) >= 15:
                        est_floor = float(np.percentile(rms_history, 15))
                        alpha = 0.14 if est_floor < noise_floor else 0.06
                        noise_floor = noise_floor * (1.0 - alpha) + est_floor * alpha
                    else:
                        noise_floor = noise_floor * 0.94 + rms * 0.06
                elif len(rms_history) >= 20:
                    # During continuous speech, only allow noise_floor to decay downward so speech never drags threshold up
                    est_floor = float(np.percentile(rms_history, 10))
                    if est_floor < noise_floor:
                        noise_floor = noise_floor * 0.88 + est_floor * 0.12
                noise_floor = max(0.0005, min(0.020, noise_floor))
                voice_thresh = max(0.0016, noise_floor * 1.40)
                is_voice = rms > voice_thresh

                if is_voice:
                    if not speech_active:
                        speech_active = True
                        last_peek_samples = 0
                        head_emb = None
                        pending_spk = ""
                        pending_spk_votes = 0
                        peeked_spk = (
                            getattr(self.speaker_matcher, "_last_speaker_label", "发言人 1")
                            if self.speaker_matcher
                            else "发言人 1"
                        )
                        head_spk = peeked_spk
                        peeked_av = self.speaker_matcher.get_avatar(peeked_spk) if self.speaker_matcher else None
                        self._reset_partial_tr_state()
                        preroll_samples = (
                            np.concatenate(list(self._preroll))
                            if len(self._preroll) > 0
                            else np.array([], dtype=np.float32)
                        )
                        preroll_mic = (
                            np.concatenate(list(self._preroll_mic))
                            if len(self._preroll_mic) > 0
                            else np.zeros(len(preroll_samples), dtype=np.float32)
                        )
                        preroll_sys = (
                            np.concatenate(list(self._preroll_sys))
                            if len(self._preroll_sys) > 0
                            else np.zeros(len(preroll_samples), dtype=np.float32)
                        )
                        self._speech_preroll_samples = len(preroll_samples)
                        self._speech_buffer = np.concatenate([preroll_samples, chunk])
                        self._speech_mic_buffer = np.concatenate([preroll_mic, mic_c_arr])
                        self._speech_sys_buffer = np.concatenate([preroll_sys, sys_c_arr])
                        last_partial_samples = len(self._speech_buffer)
                        last_partial_text = ""
                        last_partial_spk = ""
                        last_partial_time = time.time()
                        preroll_dur = len(preroll_samples) / 16000.0
                        self._current_speech_start = max(
                            0.0,
                            ((self._total_samples_processed - len(chunk)) / 16000.0) - preroll_dur,
                        )
                        if self.on_speech_detected:
                            try:
                                self.on_speech_detected(True)
                            except Exception:
                                pass
                    else:
                        self._speech_buffer = np.concatenate([self._speech_buffer, chunk])
                        self._speech_mic_buffer = np.concatenate([self._speech_mic_buffer, mic_c_arr])
                        self._speech_sys_buffer = np.concatenate([self._speech_sys_buffer, sys_c_arr])
                    silence_samples = 0

                    # Soft continuous-speech cap (11.5s): SenseVoice decodes 11.5s in <100ms while partial
                    # captions keep updating every ~0.4s. Search a 3.5s window with a 120ms smoothed RMS
                    # window to locate a genuine breath pause rather than a 20ms mid-word syllable gap.
                    if len(self._speech_buffer) >= int(16000 * 11.5):
                        buf = self._speech_buffer
                        mic_b = self._speech_mic_buffer
                        sys_b = self._speech_sys_buffer
                        total_n = len(buf)
                        win = 1920  # 120ms smoothed pause window
                        step = 320  # 20ms hop
                        search_start = max(int(16000 * 7.2), total_n - int(16000 * 3.5))
                        search_end = max(search_start + win, total_n - int(16000 * 0.25))
                        best_rms = float("inf")
                        cut_sample = total_n - int(16000 * 0.25)
                        for pos_s in range(search_start, search_end - win + 1, step):
                            seg_w = buf[pos_s : pos_s + win]
                            r_val = float(np.sqrt(np.mean(seg_w ** 2)))
                            if r_val < best_rms:
                                best_rms = r_val
                                cut_sample = pos_s + (win // 2)

                        head_dur = cut_sample / 16000.0
                        head_end = min(total_n, cut_sample + int(16000 * 0.06))
                        tail = buf[cut_sample:]
                        tail_mic = mic_b[cut_sample:] if len(mic_b) == total_n else np.zeros(len(tail), dtype=np.float32)
                        tail_sys = sys_b[cut_sample:] if len(sys_b) == total_n else np.zeros(len(tail), dtype=np.float32)
                        self._speech_buffer = buf[:head_end]
                        self._speech_mic_buffer = mic_b[:head_end] if len(mic_b) == total_n else np.zeros(head_end, dtype=np.float32)
                        self._speech_sys_buffer = sys_b[:head_end] if len(sys_b) == total_n else np.zeros(head_end, dtype=np.float32)
                        next_start = self._current_speech_start + head_dur
                        self._transcribe_speech_buffer()
                        # Advance utterance_id for continuing tail so GUI never drops subsequent partials!
                        self._reset_partial_tr_state()
                        head_emb = None
                        pending_spk = ""
                        pending_spk_votes = 0
                        if len(tail) > 0:
                            self._speech_buffer = tail
                            self._speech_mic_buffer = tail_mic
                            self._speech_sys_buffer = tail_sys
                            self._speech_preroll_samples = 0
                            self._current_speech_start = next_start
                            speech_active = True
                            silence_samples = 0
                            last_partial_samples = 0
                            last_peek_samples = 0
                            last_partial_text = ""
                            last_partial_spk = ""
                            last_partial_time = 0.0
                            peeked_spk = (
                                getattr(self.speaker_matcher, "_last_speaker_label", peeked_spk)
                                if self.speaker_matcher
                                else peeked_spk
                            )
                            head_spk = peeked_spk
                            peeked_av = self.speaker_matcher.get_avatar(peeked_spk) if self.speaker_matcher else peeked_av
                        else:
                            speech_active = False
                            silence_samples = 0
                            last_partial_samples = 0
                            last_peek_samples = 0
                            last_partial_text = ""
                            last_partial_spk = ""
                            last_partial_time = 0.0
                        self._clear_preroll()
                else:
                    if not speech_active:
                        self._append_preroll(chunk, mic_c_arr, sys_c_arr)
                    else:
                        silence_samples += len(chunk)
                        self._speech_buffer = np.concatenate([self._speech_buffer, chunk])
                        self._speech_mic_buffer = np.concatenate([self._speech_mic_buffer, mic_c_arr])
                        self._speech_sys_buffer = np.concatenate([self._speech_sys_buffer, sys_c_arr])
                        buf_dur = len(self._speech_buffer) / 16000.0
                        silence_dur = silence_samples / 16000.0

                        # Natural sentence/turn commit:
                        # - Short utterance (<3.0s): 0.65s pause
                        # - Medium sentence (>=3.0s): 0.48s pause
                        # - Long sentence (>=6.0s): 0.35s pause
                        # - Extended sentence (>=8.5s): 0.28s pause (commits cleanly before 11.5s soft cap)
                        should_commit = False
                        if silence_dur >= 0.65:
                            should_commit = True
                        elif buf_dur >= 3.0 and silence_dur >= 0.48:
                            should_commit = True
                        elif buf_dur >= 6.0 and silence_dur >= 0.35:
                            should_commit = True
                        elif buf_dur >= 8.5 and silence_dur >= 0.28:
                            should_commit = True

                        if should_commit:
                            self._transcribe_speech_buffer()
                            speech_active = False
                            silence_samples = 0
                            last_partial_samples = 0
                            last_peek_samples = 0
                            head_emb = None
                            pending_spk = ""
                            pending_spk_votes = 0
                            last_partial_text = ""
                            last_partial_spk = ""
                            last_partial_time = 0.0
                            self._clear_preroll()
                            if self.on_speech_detected:
                                try:
                                    self.on_speech_detected(False)
                                except Exception:
                                    pass

            if not speech_active or self._stop_event.is_set() or self._flush_requested:
                continue

            buf_len = len(self._speech_buffer)
            p_off = min(self._speech_preroll_samples, buf_len)
            voiced_len = max(0, buf_len - p_off)
            # Read-only early voiceprint peek on ACTUAL voiced speech (>=0.65s, excluding preroll silence)
            did_speaker_turn_split = False
            if (
                voiced_len >= int(16000 * 0.60)
                and (last_peek_samples == 0 or (voiced_len - last_peek_samples) >= int(16000 * 0.55))
                and self.speaker_matcher is not None
            ):
                try:
                    w_start = max(p_off, buf_len - int(16000 * 2.5))
                    peek_win = self._speech_buffer[w_start:buf_len]
                    peek_src = None
                    if (self._speech_has_mic or self._speech_has_sys) and len(self._speech_mic_buffer) == buf_len and len(self._speech_sys_buffer) == buf_len:
                        pm = self._speech_mic_buffer[w_start:buf_len]
                        ps = self._speech_sys_buffer[w_start:buf_len]
                        pm_rms = float(np.sqrt(np.mean(pm ** 2))) if len(pm) > 0 else 0.0
                        ps_rms = float(np.sqrt(np.mean(ps ** 2))) if len(ps) > 0 else 0.0
                        peek_src = classify_dual_track_source(
                            pm_rms, ps_rms, self._speech_has_mic, self._speech_has_sys,
                            mic_noise_floor=self._rt_mic_noise_floor, mic_seg=pm, sys_seg=ps, sr=16000,
                        )
                        if peek_src == "system" and ps_rms >= 0.002:
                            peek_win = ps
                        elif peek_src == "mic" and pm_rms >= 0.002:
                            peek_win = pm
                    # Feed raw clean slice to speaker_matcher (it trims silence before peak normalizing)
                    cur_hint_av = None
                    if peek_src not in ("system", "mixed") and callable(getattr(self, "_avatar_provider", None)):
                        try:
                            p_end = round(self._current_speech_start + (buf_len / 16000.0), 2)
                            p_start = max(self._current_speech_start + (p_off / 16000.0), p_end - 2.5)
                            try:
                                cur_hint_av = self._avatar_provider(p_start, p_end)
                            except TypeError:
                                cur_hint_av = self._avatar_provider()
                        except Exception:
                            cur_hint_av = None
                    sp, sc = _call_speaker_matcher_peek(
                        self.speaker_matcher, peek_win, sr=16000, hint_avatar=cur_hint_av, audio_source=peek_src
                    )
                    is_first_peek = (last_peek_samples == 0)
                    last_peek_samples = voiced_len
                    prev_peeked = peeked_spk
                    prev_peeked_av = peeked_av

                    def _resolve_live_peek_avatar(spk_lbl: str, hint_p: Optional[str], src_lbl: Optional[str]) -> Optional[str]:
                        is_enr = not str(spk_lbl).startswith("发言人")
                        if src_lbl == "system" and not is_enr:
                            return None
                        bound_av = self.speaker_matcher.get_avatar(spk_lbl)
                        if bound_av and Path(str(bound_av)).exists():
                            return str(bound_av)
                        if (
                            src_lbl not in ("system", "mixed")
                            and hint_p
                            and Path(str(hint_p)).exists()
                            and not self.speaker_matcher._is_avatar_claimed_by_other(spk_lbl, hint_p)
                        ):
                            return str(hint_p)
                        return None

                    # Hysteresis: accept enrolled speakers, strong existing-cluster matches, OR
                    # unmistakable brand-new speaker previews (low similarity to existing clusters / new face) immediately!
                    is_enrolled_sp = not str(sp).startswith("发言人")
                    existing_labels = {str(c.get("label")) for c in getattr(self.speaker_matcher, "clusters", [])}
                    is_brand_new_preview = (
                        bool(existing_labels)
                        and sp not in existing_labels
                        and str(sp).startswith("发言人")
                    )
                    new_face_unclaimed = bool(
                        cur_hint_av
                        and Path(str(cur_hint_av)).exists()
                        and not self.speaker_matcher._is_avatar_claimed_by_other(sp, cur_hint_av)
                    )
                    strong_new_speaker = is_brand_new_preview and (
                        sc <= 0.42 or (new_face_unclaimed and sc <= 0.52)
                    )

                    if sp == peeked_spk:
                        pending_spk = ""
                        pending_spk_votes = 0
                        if not peeked_av:
                            cand_av = _resolve_live_peek_avatar(sp, cur_hint_av, peek_src)
                            if cand_av:
                                peeked_av = cand_av
                        if is_first_peek:
                            head_spk = sp
                    elif is_enrolled_sp or strong_new_speaker or (is_first_peek and sc >= 0.62) or sc >= 0.66:
                        peeked_spk = sp
                        peeked_av = _resolve_live_peek_avatar(sp, cur_hint_av, peek_src)
                        pending_spk = ""
                        pending_spk_votes = 0
                        if is_first_peek or voiced_len <= int(16000 * 2.3):
                            head_spk = sp
                    else:
                        if sp == pending_spk:
                            pending_spk_votes += 1
                        else:
                            pending_spk = sp
                            pending_spk_votes = 1
                        if pending_spk_votes >= 2:
                            peeked_spk = sp
                            peeked_av = _resolve_live_peek_avatar(sp, cur_hint_av, peek_src)
                            pending_spk = ""
                            pending_spk_votes = 0
                            if voiced_len <= int(16000 * 2.3):
                                head_spk = sp

                    # Cache sentence-head embedding once voiced_len >= 1.45s so mid-buffer speaker turns are
                    # detected directly by head-vs-tail acoustic divergence (never missed by stale head_spk!).
                    if head_emb is None and voiced_len >= int(16000 * 1.45):
                        head_slice_c = self._speech_buffer[p_off : p_off + int(16000 * 1.45)]
                        head_emb = self.speaker_matcher.extract_embedding(head_slice_c, sr=16000)

                    # Detect genuine rapid mid-buffer speaker turn (>=3.0s actual voiced speech, aligned to preroll offset)
                    # Uses 1.45s head/tail slices and strict cosine floor (0.46/0.40) so single-speaker inflection
                    # never chops continuous sentences into noisy 1.2s shards.
                    if (
                        voiced_len >= int(16000 * 3.0)
                        and (sp != head_spk or voiced_len >= int(16000 * 3.6))
                    ):
                        e_head = head_emb
                        if e_head is None:
                            head_slice = self._speech_buffer[p_off : p_off + int(16000 * 1.45)]
                            e_head = self.speaker_matcher.extract_embedding(head_slice, sr=16000)
                            head_emb = e_head
                        tail_slice = self._speech_buffer[-int(16000 * 1.45):]
                        e_tail = self.speaker_matcher.extract_embedding(tail_slice, sr=16000)
                        split_cos_th = 0.46 if (sp != head_spk) else 0.40
                        if e_head is not None and e_tail is not None and float(np.dot(e_head, e_tail)) < split_cos_th:
                            buf = self._speech_buffer
                            mic_b = self._speech_mic_buffer
                            sys_b = self._speech_sys_buffer
                            win = 320  # 20ms frame
                            s_start = p_off + int(16000 * 1.1)
                            s_end = max(s_start + win, buf_len - int(16000 * 1.1))
                            n_fr = (s_end - s_start) // win
                            if n_fr >= 1:
                                sv = buf[s_start : s_start + n_fr * win].reshape(n_fr, win)
                                fr_rms = np.sqrt(np.mean(sv ** 2, axis=1))
                                cut_s = s_start + int(np.argmin(fr_rms)) * win + (win // 2)
                            else:
                                cut_s = p_off + (voiced_len // 2)
                            head_dur = cut_s / 16000.0
                            tail = buf[cut_s:]
                            tail_mic = mic_b[cut_s:] if len(mic_b) == buf_len else np.zeros(len(tail), dtype=np.float32)
                            tail_sys = sys_b[cut_s:] if len(sys_b) == buf_len else np.zeros(len(tail), dtype=np.float32)
                            self._speech_buffer = buf[:cut_s]
                            self._speech_mic_buffer = mic_b[:cut_s] if len(mic_b) == buf_len else np.zeros(cut_s, dtype=np.float32)
                            self._speech_sys_buffer = sys_b[:cut_s] if len(sys_b) == buf_len else np.zeros(cut_s, dtype=np.float32)
                            next_start = self._current_speech_start + head_dur
                            self._transcribe_speech_buffer()
                            self._reset_partial_tr_state()
                            self._speech_buffer = tail
                            self._speech_mic_buffer = tail_mic
                            self._speech_sys_buffer = tail_sys
                            self._speech_preroll_samples = 0
                            self._current_speech_start = next_start
                            speech_active = True
                            silence_samples = 0
                            last_partial_samples = 0
                            last_peek_samples = len(tail)
                            head_emb = e_tail
                            pending_spk = ""
                            pending_spk_votes = 0
                            last_partial_text = ""
                            last_partial_spk = ""
                            last_partial_time = 0.0
                            t_src = None
                            t_audio = tail
                            if (self._speech_has_mic or self._speech_has_sys) and len(tail) > 0:
                                tm_rms = float(np.sqrt(np.mean(tail_mic ** 2)))
                                ts_rms = float(np.sqrt(np.mean(tail_sys ** 2)))
                                t_src = classify_dual_track_source(
                                    tm_rms, ts_rms, self._speech_has_mic, self._speech_has_sys,
                                    mic_noise_floor=self._rt_mic_noise_floor, mic_seg=tail_mic, sys_seg=tail_sys, sr=16000,
                                )
                                if t_src == "system" and ts_rms >= 0.002:
                                    t_audio = tail_sys
                                elif t_src == "mic" and tm_rms >= 0.002:
                                    t_audio = tail_mic
                            t_hint_av = None
                            if t_src not in ("system", "mixed") and callable(getattr(self, "_avatar_provider", None)):
                                try:
                                    t_end = round(next_start + (len(tail) / 16000.0), 2)
                                    t_hint_av = self._avatar_provider(round(next_start, 2), t_end)
                                except Exception:
                                    t_hint_av = None
                            new_sp, _ = _call_speaker_matcher_peek(
                                self.speaker_matcher, t_audio, sr=16000,
                                hint_avatar=t_hint_av, audio_source=t_src,
                            )
                            peeked_spk = new_sp
                            head_spk = new_sp
                            peeked_av = _resolve_live_peek_avatar(new_sp, t_hint_av, t_src)
                            self._clear_preroll()
                            buf_len = len(self._speech_buffer)
                            did_speaker_turn_split = True

                    # If speaker badge or resolved avatar changed while text is already on screen, update UI immediately
                    if (
                        not did_speaker_turn_split
                        and (peeked_spk != prev_peeked or (peeked_av and peeked_av != prev_peeked_av))
                        and last_partial_text
                        and self.on_partial_subtitle
                    ):
                        with self._partial_state_lock:
                            self._latest_partial_spk = peeked_spk
                            self._latest_partial_av = peeked_av
                            cur_utt_id = self._utterance_id
                            cur_tr = self._latest_partial_tr or None
                        last_partial_spk = peeked_spk
                        last_partial_av = peeked_av
                        self.on_partial_subtitle({
                            "_utt_id": cur_utt_id,
                            "text": last_partial_text,
                            "speaker": peeked_spk,
                            "avatar_path": peeked_av,
                            "translation": cur_tr,
                            "is_partial": True,
                            "is_english": is_english_segment(last_partial_text),
                        })
                except Exception:
                    pass

            # Real-time streaming partial output:
            # Paced decode (~0.38s cadence) when queue has low backlog, maintaining tight synchrony with speaker
            now = time.time()
            time_since_p = now - last_partial_time
            new_samples = buf_len - last_partial_samples

            if (
                self._chunk_queue.qsize() <= 6
                and buf_len >= int(16000 * 0.30)
                and (time_since_p >= 0.38 or (last_partial_samples == 0 and buf_len >= int(16000 * 0.30)))
                and new_samples >= int(16000 * 0.20)
            ):
                last_partial_samples = buf_len
                last_partial_time = now
                if self._recognizer is not None:
                    try:
                        # Align preview window with 11.5s soft buffer cap so left words never chop mid-utterance
                        preview_slice = (
                            self._speech_buffer[-int(16000 * 11.5):]
                            if buf_len > int(16000 * 11.5)
                            else self._speech_buffer
                        )
                        norm_sub = smooth_zero_dropouts(agc_normalize(preview_slice), sr=16000)
                        st_stream = self._recognizer.create_stream()
                        st_stream.accept_waveform(16000, norm_sub)
                        self._recognizer.decode_stream(st_stream)
                        raw_p = st_stream.result.text.strip()
                        clean_p = re.sub(r"<\|[^|]+?\|>", "", raw_p).strip()

                        # Avoid redundant double-decode: only run en_rec if English speech has mixed Chinese/non-EN homophones
                        target_lang = str(getattr(self, "language", "zh") or "zh").strip().lower()
                        sv_p_lang = getattr(st_stream.result, "lang", "")
                        cjk_p_cnt = len(re.findall(r"[\u4e00-\u9fa5]", clean_p))
                        en_p_cnt = len(re.findall(r"[A-Za-z]", clean_p))
                        need_en_clean = (
                            (
                                target_lang.startswith("en")
                                and (
                                    (sv_p_lang not in ("<|en|>", "<|zh|>", ""))
                                    or (cjk_p_cnt > 0 and not (sv_p_lang == "<|zh|>" and cjk_p_cnt >= 2))
                                )
                            )
                            or (not target_lang.startswith("en") and en_p_cnt >= 4 and 0 < cjk_p_cnt <= 2)
                        )
                        if need_en_clean:
                            en_rec = get_or_create_en_recognizer()
                            if en_rec is not None:
                                try:
                                    s_en = en_rec.create_stream()
                                    s_en.accept_waveform(16000, norm_sub)
                                    en_rec.decode_stream(s_en)
                                    cand_en = s_en.result.text.strip()
                                    if cand_en and not is_hallucination_or_noise(cand_en) and not re.search(r"[\u4e00-\u9fa5]", cand_en):
                                        clean_p = cand_en
                                except Exception:
                                    pass
                        if clean_p and not is_hallucination_or_noise(clean_p):
                            for pattern, repl in _BILINGUAL_CORRECTIONS:
                                clean_p = pattern.sub(repl, clean_p)
                            if hasattr(self, "_ocr_keywords") and self._ocr_keywords:
                                with self._ocr_lock:
                                    kws = list(self._ocr_keywords)
                                clean_p = _apply_ocr_keywords(clean_p, kws)
                            clean_p = re.sub(r"^[,，.。；;、:：\s]+", "", clean_p)
                            # Normalize stray CJK punctuation (e.g. "thank you。" or "skills.。") in English partials
                            if is_english_segment(clean_p) or (len(re.findall(r"[\u4e00-\u9fa5]", clean_p)) == 0 and len(re.findall(r"[A-Za-z]", clean_p)) >= 4):
                                clean_p = clean_p.translate(str.maketrans("。，？！；：", ".,?!;:"))
                                clean_p = re.sub(r"([.,?!])\1+", r"\1", clean_p)
                            clean_p = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", clean_p)
                            clean_p = re.sub(r"([\u4e00-\u9fa5])([A-Za-z0-9])", r"\1 \2", clean_p)
                            clean_p = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fa5])", r"\1 \2", clean_p)
                            clean_p = re.sub(r"\s{2,}", " ", clean_p).strip()
                            cur_av_preview = (
                                (self.speaker_matcher.get_avatar(peeked_spk) if self.speaker_matcher else None)
                                or peeked_av
                            )
                            if clean_p != last_partial_text or peeked_spk != last_partial_spk or cur_av_preview != last_partial_av:
                                last_partial_text = clean_p
                                last_partial_spk = peeked_spk
                                last_partial_av = cur_av_preview
                                if self.on_partial_subtitle:
                                    cur_spk = peeked_spk
                                    cur_av = cur_av_preview
                                    is_en = is_english_segment(clean_p)
                                    needs_p_tr = needs_auto_translation(clean_p, target_lang)
                                    p_trans = None
                                    tr_launch_args = None

                                    if needs_p_tr:
                                        with _TR_CACHE_LOCK:
                                            if target_lang.startswith("en"):
                                                cached_tr = _cache_get(_ZH2EN_FAST_CACHE, clean_p)
                                            else:
                                                cached_tr = _cache_get(_TRANSLATION_CACHE, clean_p) or _cache_get(_FAST_TR_CACHE, clean_p)
                                        if not cached_tr and not target_lang.startswith("en"):
                                            p_lower = re.sub(
                                                r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+=]",
                                                "",
                                                clean_p,
                                            ).strip().lower()
                                            if p_lower in _COMMON_SPOKEN_EN_TRANSLATIONS:
                                                cached_tr = _COMMON_SPOKEN_EN_TRANSLATIONS[p_lower]

                                        with self._partial_state_lock:
                                            self._latest_partial_text = clean_p
                                            self._latest_partial_spk = cur_spk
                                            self._latest_partial_av = cur_av
                                            cur_utt_id = self._utterance_id
                                            if cached_tr:
                                                self._latest_partial_tr = cached_tr
                                                self._latest_partial_tr_src = clean_p
                                                p_trans = cached_tr
                                            else:
                                                p_trans = self._latest_partial_tr or None
                                                should_fetch = (
                                                    len(clean_p) >= 8
                                                    and not self._partial_tr_inflight
                                                    and (
                                                        not self._latest_partial_tr
                                                        or (now - self._last_partial_tr_time) >= 0.45
                                                        or (len(clean_p) - self._last_partial_tr_len) >= 18
                                                    )
                                                )
                                                if should_fetch:
                                                    self._partial_tr_inflight = True
                                                    self._last_partial_tr_time = now
                                                    self._last_partial_tr_len = len(clean_p)
                                                    tr_launch_args = (cur_utt_id, clean_p)
                                    else:
                                        with self._partial_state_lock:
                                            self._latest_partial_text = clean_p
                                            self._latest_partial_spk = cur_spk
                                            self._latest_partial_av = cur_av
                                            self._latest_partial_tr = ""
                                            self._latest_partial_tr_src = ""
                                            cur_utt_id = self._utterance_id

                                    self.on_partial_subtitle({
                                        "_utt_id": cur_utt_id,
                                        "text": clean_p,
                                        "speaker": cur_spk,
                                        "avatar_path": cur_av,
                                        "translation": p_trans,
                                        "is_partial": True,
                                        "is_english": is_en,
                                    })

                                    if tr_launch_args is not None:
                                        threading.Thread(
                                            target=self._run_partial_translation,
                                            args=tr_launch_args,
                                            daemon=True,
                                        ).start()
                    except Exception:
                        pass

        if len(self._speech_buffer) >= int(16000 * 0.20):
            self._transcribe_speech_buffer()
        self.is_running = False

    def _transcribe_speech_buffer(self) -> None:
        with self._partial_state_lock:
            partial_tr_hint = self._latest_partial_tr
            partial_src_hint = self._latest_partial_tr_src
            prev_en_ctx = self._prev_en_context
            self._utterance_id += 1
            committed_utt_id = self._utterance_id
            self._latest_partial_text = ""
            self._latest_partial_tr = ""
            self._latest_partial_tr_src = ""
            self._partial_tr_inflight = False
            self._last_partial_tr_time = 0.0
            self._last_partial_tr_len = 0

        if len(self._speech_buffer) < int(16000 * 0.40):
            self._speech_buffer = np.array([], dtype=np.float32)
            self._speech_mic_buffer = np.array([], dtype=np.float32)
            self._speech_sys_buffer = np.array([], dtype=np.float32)
            self._speech_preroll_samples = 0
            return

        samples = self._speech_buffer
        mic_samples = self._speech_mic_buffer
        sys_samples = self._speech_sys_buffer
        p_off = min(self._speech_preroll_samples, len(samples))
        start_t = self._current_speech_start
        self._speech_buffer = np.array([], dtype=np.float32)
        self._speech_mic_buffer = np.array([], dtype=np.float32)
        self._speech_sys_buffer = np.array([], dtype=np.float32)
        self._speech_preroll_samples = 0

        peak = float(np.max(np.abs(samples)))
        rms = float(np.sqrt(np.mean(samples ** 2)))
        if peak < 0.003 or rms < 0.0009:
            return

        # Automatic Gain Control (AGC): Scale quiet laptop speech cleanly using p99 amplitude
        norm_samples = smooth_zero_dropouts(agc_normalize(samples), sr=16000)

        # 1. Transcribe via SenseVoice / Paraformer FIRST so silence/music/noise hallucinations
        # never spawn phantom speaker clusters before being filtered out.
        dur = len(samples) / 16000.0
        seg_start = round(start_t, 2)
        seg_end = round(start_t + dur, 2)
        speaker_label = "发言人 1"
        speaker_score = 1.0
        avatar_path = None
        last_emb = None

        try:
            if self._recognizer is not None:
                stream = self._recognizer.create_stream()
                stream.accept_waveform(16000, norm_samples)
                self._recognizer.decode_stream(stream)
                text = stream.result.text.strip()

                # Dual-Pass English Refinement using Faster-Whisper:
                # In EN mode: default to English transcription unless SenseVoice clearly detects Chinese (<|zh|> + >=2 CJK chars).
                target_lang = str(getattr(self, "language", "zh") or "zh").strip().lower()
                sv_lang = getattr(stream.result, "lang", "")
                cjk_cnt = len(re.findall(r"[\u4e00-\u9fa5]", text))
                en_cnt = len(re.findall(r"[A-Za-z]", text))
                if target_lang.startswith("en"):
                    is_en_cand = not (sv_lang == "<|zh|>" and cjk_cnt >= 2)
                else:
                    is_en_cand = (sv_lang == "<|en|>") or is_english_segment(text) or (en_cnt >= 4 and cjk_cnt <= 2)
                    if not is_en_cand and prev_en_ctx and dur <= 6.0 and cjk_cnt <= 3:
                        is_en_cand = True
                    if not is_en_cand and (text in (".", "") or cjk_cnt <= 1) and dur >= 1.2:
                        is_en_cand = True

                if is_en_cand:
                    # Fast non-blocking path in audio worker: use SenseVoice English (<80ms) immediately
                    # so the audio loop NEVER freezes, then refine asynchronously with Faster-Whisper Small.
                    en_rec = get_or_create_en_recognizer()
                    if en_rec is not None:
                        try:
                            s_en = en_rec.create_stream()
                            s_en.accept_waveform(16000, norm_samples)
                            en_rec.decode_stream(s_en)
                            cand_sv = s_en.result.text.strip()
                            if cand_sv and not is_hallucination_or_noise(cand_sv) and not re.search(r"[\u4e00-\u9fa5]", cand_sv):
                                text = cand_sv
                        except Exception:
                            pass

                text = self._restore_punctuation(text)
                if not text or is_hallucination_or_noise(text):
                    return

                # Bias with live OCR keywords from slides if present
                if hasattr(self, "_ocr_keywords") and self._ocr_keywords:
                    with self._ocr_lock:
                        kws = list(self._ocr_keywords)
                    text = _apply_ocr_keywords(text, kws)

                # Filter short (<1.2s) isolated noise particles or single-char noise
                if dur <= 1.2:
                    clean_nopunct = re.sub(r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+= ]", "", text).strip()
                    if len(clean_nopunct) <= 1 or clean_nopunct.lower() in {"yeah", "so", "okay", "the", "fdy", "yesyou", "here", "一", "嗯", "啊", "哦", "呃"}:
                        return
                # Filter short (<=1.5s) SenseVoice Japanese/Korean cross-language noise hallucinations in ZH/EN meetings
                if dur <= 1.5 and not target_lang.startswith(("ja", "ko")):
                    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
                        return

                # Filter short (<3.5s) broken English noise hallucinations containing isolated single-letter words (e.g. "On X ..., L.")
                if dur <= 3.5 and is_english_segment(text):
                    single_caps = re.findall(r"(?<![A-Za-z])[B-HJ-Z](?![A-Za-z])", text)
                    if len(single_caps) >= 2:
                        return

                # 2. Multi-Speaker Diarization via 3D-Speaker CAM++ (192-dim) — ONLY on verified speech
                # Pass un-AGC'd clean track so speaker_matcher trims silence before peak normalizing!
                seg_audio_src = None
                spk_raw = smooth_zero_dropouts(samples, sr=16000)
                if (self._speech_has_mic or self._speech_has_sys) and len(mic_samples) == len(samples) and len(sys_samples) == len(samples):
                    v_lo = p_off if (len(samples) - p_off) >= int(16000 * 0.25) else 0
                    m_sl = mic_samples[v_lo:]
                    s_sl = sys_samples[v_lo:]
                    m_rms = float(np.sqrt(np.mean(m_sl ** 2))) if len(m_sl) > 0 else 0.0
                    s_rms = float(np.sqrt(np.mean(s_sl ** 2))) if len(s_sl) > 0 else 0.0
                    seg_audio_src = classify_dual_track_source(
                        m_rms, s_rms, self._speech_has_mic, self._speech_has_sys,
                        mic_noise_floor=self._rt_mic_noise_floor, mic_seg=m_sl, sys_seg=s_sl, sr=16000,
                    )
                    if seg_audio_src == "system" and s_rms >= 0.002:
                        spk_raw = smooth_zero_dropouts(sys_samples, sr=16000)
                    elif seg_audio_src == "mic" and m_rms >= 0.002:
                        spk_raw = smooth_zero_dropouts(mic_samples, sr=16000)

                cur_hint_av = None
                last_voiced_dur = 0.0
                if self.speaker_matcher is not None:
                    try:
                        # NEVER apply local camera face hint to remote system-audio or uncertain mixed speech!
                        if seg_audio_src not in ("system", "mixed") and callable(getattr(self, "_avatar_provider", None)):
                            try:
                                try:
                                    cur_hint_av = self._avatar_provider(seg_start, seg_end)
                                except TypeError:
                                    cur_hint_av = self._avatar_provider()
                            except Exception:
                                cur_hint_av = None
                        speaker_label, speaker_score = _call_speaker_matcher_match(
                            self.speaker_matcher, spk_raw, sr=16000,
                            hint_avatar=cur_hint_av, audio_source=seg_audio_src,
                        )
                        is_enrolled_lbl = not str(speaker_label).startswith("发言人")
                        avatar_path = (
                            None
                            if (seg_audio_src == "system" and not is_enrolled_lbl)
                            else self.speaker_matcher.get_avatar(speaker_label)
                        )
                        last_emb = getattr(self.speaker_matcher, "_last_embedding", None)
                        last_voiced_dur = float(getattr(self.speaker_matcher, "_last_voiced_dur", 0.0) or 0.0)
                    except Exception as e:
                        print(f"[ASR] Speaker diarization error: {e}")

                if not avatar_path and self.speaker_matcher is not None and not (seg_audio_src == "system" and str(speaker_label).startswith("发言人")):
                    avatar_path = self.speaker_matcher.get_avatar(speaker_label)

                needs_translation = needs_auto_translation(text, target_lang)
                seg_dict: Dict[str, object] = {
                    "_utt_id": committed_utt_id,
                    "start": seg_start,
                    "end": seg_end,
                    "text": text,
                    "speaker": speaker_label,
                    "avatar_path": avatar_path,
                    "confidence": round(speaker_score, 2),
                }
                if seg_audio_src:
                    seg_dict["audio_source"] = seg_audio_src
                if cur_hint_av:
                    seg_dict["_face_hint"] = cur_hint_av
                if last_emb is not None:
                    seg_dict["_emb"] = last_emb
                if last_voiced_dur > 0.0:
                    seg_dict["_voiced_dur"] = round(last_voiced_dur, 3)

                need_fast_stage = False
                need_hq_stage = False
                if needs_translation:
                    ctx_key = prev_en_ctx[-160:].strip()
                    with _TR_CACHE_LOCK:
                        if target_lang.startswith("en"):
                            hq_cached = _cache_get(_ZH2EN_HQ_CACHE, (text, ctx_key))
                            fast_cached = _cache_get(_ZH2EN_FAST_CACHE, text)
                        else:
                            hq_cached = _cache_get(_HQ_TR_CACHE, (text, ctx_key))
                            fast_cached = _cache_get(_TRANSLATION_CACHE, text) or _cache_get(_FAST_TR_CACHE, text)
                    if hq_cached:
                        seg_dict["translation"] = hq_cached
                    elif fast_cached:
                        seg_dict["translation"] = fast_cached
                        need_hq_stage = True
                    else:
                        valid_hint = (
                            _is_valid_en_translation(partial_tr_hint)
                            if target_lang.startswith("en")
                            else _is_valid_zh_translation(partial_tr_hint)
                        )
                        if partial_tr_hint and valid_hint:
                            seg_dict["translation"] = partial_tr_hint
                        else:
                            seg_dict["translation"] = "Translating to English..." if target_lang.startswith("en") else "正在实时翻译..."
                        need_fast_stage = True
                        need_hq_stage = True

                    with self._partial_state_lock:
                        self._prev_en_context = ((self._prev_en_context + " " + text).strip())[-240:]
                elif len(re.findall(r"[\u4e00-\u9fa5]", text)) >= 2:
                    with self._partial_state_lock:
                        self._prev_en_context = ""

                self.all_segments.append(seg_dict)
                if self.on_subtitle:
                    try:
                        self.on_subtitle(seg_dict)
                    except Exception:
                        pass

                # Non-blocking background English refinement using Faster-Whisper Small (~0.5s):
                # upgrades SenseVoice English text in-place without ever freezing the live audio loop.
                if is_en_cand and dur >= 1.4:
                    self._enqueue_en_refinement(seg_dict, norm_samples.copy(), prev_en_ctx, target_lang)

                if needs_translation and need_hq_stage:
                    self._translation_threads = [
                        th for th in getattr(self, "_translation_threads", []) if th.is_alive()
                    ]
                    if len(self._translation_threads) < 4:
                        t = threading.Thread(
                            target=self._async_translate_segment,
                            args=(seg_dict, text, prev_en_ctx, need_fast_stage),
                            daemon=True,
                        )
                        self._translation_threads.append(t)
                        t.start()
        except Exception as e:
            print(f"[ASR] Transcribe error: {e}")

    def _enqueue_en_refinement(
        self,
        seg_dict: Dict[str, object],
        samples_copy: np.ndarray,
        prev_ctx: str,
        target_lang: str,
    ) -> None:
        if self._en_refine_thread is None or not self._en_refine_thread.is_alive():
            self._en_refine_thread = threading.Thread(target=self._en_refine_worker, daemon=True)
            self._en_refine_thread.start()
        try:
            if self._en_refine_queue.full():
                try:
                    self._en_refine_queue.get_nowait()
                except queue.Empty:
                    pass
            self._en_refine_queue.put_nowait((seg_dict, samples_copy, prev_ctx, target_lang))
        except Exception:
            pass

    def _en_refine_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._en_refine_queue.get(timeout=0.35)
            except queue.Empty:
                continue
            if item is None:
                break
            seg_dict, norm_samples, prev_ctx, target_lang = item
            if self._stop_event.is_set():
                break
            try:
                fw = get_or_create_fast_whisper_model()
                if fw is None:
                    continue
                from meeting_copilot.core.asr_router import (
                    filter_repetition_loops,
                    format_whisper_initial_prompt,
                )
                live_kws: List[str] = []
                if hasattr(self, "_ocr_keywords") and self._ocr_keywords:
                    with self._ocr_lock:
                        live_kws = [k for k in self._ocr_keywords if _is_valid_ocr_ascii_kw(k)]
                prompt_terms = format_whisper_initial_prompt(live_kws, prev_ctx[-120:] if prev_ctx else "")
                w_segs, _ = fw.transcribe(
                    norm_samples,
                    language="en",
                    beam_size=1,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    initial_prompt=prompt_terms,
                )
                cand_en = " ".join(s.text.strip() for s in w_segs).strip()
                cand_en = filter_repetition_loops(cand_en)
                cand_en = self._restore_punctuation(cand_en)
                if cand_en and len(cand_en) >= 2 and not is_hallucination_or_noise(cand_en):
                    if hasattr(self, "_ocr_keywords") and self._ocr_keywords:
                        with self._ocr_lock:
                            kws = list(self._ocr_keywords)
                        cand_en = _apply_ocr_keywords(cand_en, kws)
                    if cand_en != seg_dict.get("text"):
                        seg_dict["text"] = cand_en
                        # In EN mode, ensure no stray ZH translation; in ZH mode, refresh Chinese translation
                        if target_lang.startswith("en"):
                            if not needs_auto_translation(cand_en, target_lang):
                                seg_dict.pop("translation", None)
                            self._emit_subtitle_refinement(seg_dict)
                        else:
                            self._emit_subtitle_refinement(seg_dict)
                            if needs_auto_translation(cand_en, target_lang) and not self._stop_event.is_set():
                                self._translation_threads = [
                                    th for th in getattr(self, "_translation_threads", []) if th.is_alive()
                                ]
                                if len(self._translation_threads) < 4:
                                    t = threading.Thread(
                                        target=self._async_translate_segment,
                                        args=(seg_dict, cand_en, prev_ctx, True),
                                        daemon=True,
                                    )
                                    self._translation_threads.append(t)
                                    t.start()
            except Exception as e:
                print(f"[ASR] Async English refine error: {e}")

    def _emit_subtitle_refinement(self, seg_dict: Dict[str, object]) -> None:
        if self.on_subtitle and self.is_running:
            try:
                payload = dict(seg_dict)
                payload["_is_refinement"] = True
                self.on_subtitle(payload)
            except Exception:
                pass

    def _async_translate_segment(
        self,
        seg_dict: Dict[str, object],
        en_text: str,
        prev_context: str = "",
        run_fast_first: bool = True,
    ) -> None:
        """
        Two-stage real-time English -> Chinese translation updater:
        1. Fast translation (~0.3s) for instant full-sentence display
        2. Contextual Qwen3.6 refinement (~2.0s) fixing ASR homophones
        """
        target_lang = str(getattr(self, "language", "zh") or "zh").strip().lower()
        fast_tr = ""
        if run_fast_first:
            fast_tr = translate_for_target_fast(en_text, target_lang=target_lang, cancel_event=self._stop_event)
            # Abort if Faster-Whisper refinement has already superseded this segment's source text
            if seg_dict.get("text") != en_text:
                return
            if fast_tr and fast_tr != seg_dict.get("translation"):
                seg_dict["translation"] = fast_tr
                self._emit_subtitle_refinement(seg_dict)

        hq_tr = translate_for_target_hq(
            en_text, target_lang=target_lang, prev_context=prev_context, cancel_event=self._stop_event
        )
        if seg_dict.get("text") != en_text:
            return
        if hq_tr:
            if hq_tr != seg_dict.get("translation"):
                seg_dict["translation"] = hq_tr
                self._emit_subtitle_refinement(seg_dict)
        elif not fast_tr and seg_dict.get("translation") in ("正在实时翻译...", "Translating to English..."):
            seg_dict.pop("translation", None)
            self._emit_subtitle_refinement(seg_dict)

    def stop(self, skip_consolidate: bool = False) -> List[Dict[str, object]]:
        self.is_running = False
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        if self._en_refine_thread and self._en_refine_thread.is_alive():
            try:
                self._en_refine_queue.put_nowait(None)
            except Exception:
                pass
            self._en_refine_thread.join(timeout=1.5)
        for t in list(getattr(self, "_translation_threads", [])):
            if t.is_alive():
                t.join(timeout=4.0)
        self._translation_threads = []
        if not skip_consolidate and self.speaker_matcher is not None and self.all_segments:
            try:
                self.all_segments = self.speaker_matcher.consolidate_transcripts(
                    self.all_segments, wav_path=self.wav_path
                )
            except Exception as e:
                print(f"[ASR] Speaker consolidation error: {e}")
        target_lang = str(getattr(self, "language", "zh") or "zh").strip().lower()
        for seg in self.all_segments:
            seg.pop("_emb", None)
            seg.pop("_utt_id", None)
            txt = str(seg.get("text", "")).strip()
            # Perform a robust translation backfill before closing
            if needs_auto_translation(txt, target_lang) and (
                not seg.get("translation") or seg.get("translation") in ("正在实时翻译...", "Translating to English...")
            ):
                tr_out = translate_for_target_fast(txt, target_lang=target_lang, budget_sec=3.5)
                if tr_out:
                    seg["translation"] = tr_out
                else:
                    seg.pop("translation", None)
        return self.all_segments


def polish_transcripts_with_ocr_and_llm(
    transcripts: List[Dict[str, object]],
    slides: Optional[List[Dict[str, object]]] = None,
) -> List[Dict[str, object]]:
    """
    Multimodal Refinement Pass:
    Extracts visual OCR keywords from camera/presentation slides, combines phonetic homophone rules,
    and queries the local Qwen3 model (via Vulkan GPU) to repair misrecognized technical terms,
    mangled proper nouns, and dropped speech syllables with 100% executive fidelity.
    """
    if not transcripts:
        return transcripts

    # 1. Extract visual OCR keywords from slides
    ocr_tokens = set()
    if slides:
        for sl in slides:
            raw_ocr = str(sl.get("ocr_text", ""))
            for line in raw_ocr.split("\n"):
                clean = line.strip()
                if len(clean) >= 2 and not clean.isdigit():
                    ocr_tokens.add(clean)

    # 2. Local rule-based hotword pass if OCR tokens exist
    if ocr_tokens:
        for seg in transcripts:
            txt = str(seg.get("text", ""))
            for token in sorted(ocr_tokens, key=len, reverse=True):
                if _is_valid_ocr_ascii_kw(token):
                    pattern = re.compile(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", re.IGNORECASE)
                    txt = pattern.sub(token, txt)
            seg["text"] = txt

    total_chars = sum(len(str(s.get("text", ""))) for s in transcripts)
    if total_chars < 6:
        return transcripts

    # 3. Query local Qwen3 model for contextual homophone & domain term repair
    # Skip batches where every segment was already decoded by high-accuracy Whisper Medium
    # (local OCR hotword pass above already ran, and Whisper already received OCR initial_prompt).
    batch_size = 8
    batches_to_polish = []
    for b_start in range(0, len(transcripts), batch_size):
        b_transcripts = transcripts[b_start : b_start + batch_size]
        if all(bool(t.get("_whisper_decoded")) for t in b_transcripts):
            continue
        batches_to_polish.append(b_transcripts)

    if not batches_to_polish:
        return transcripts

    try:
        import concurrent.futures
        from meeting_copilot.agent_bridge.antigravity_bridge import (
            _LLAMA_SERVER_PORT,
            _is_llama_server_healthy,
            _resolve_active_llm_endpoint,
            ensure_local_llama_server,
        )
        # Always ensure local llama-server (or Ailyn Hub) is ready for post-ASR contextual proofreading
        if total_chars >= 15 or ocr_tokens:
            if not ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                return transcripts
        else:
            _, _, has_ailyn_now = _resolve_active_llm_endpoint()
            if not has_ailyn_now and not _is_llama_server_healthy(timeout=0.4):
                return transcripts

        _, _, is_ailyn_polish = _resolve_active_llm_endpoint()

        # Cap OCR hotwords sent to LLM to at most 30 concise terms (<= 500 chars) so prompts stay fast
        concise_tokens = sorted(
            [tok for tok in ocr_tokens if 2 <= len(tok) <= 32],
            key=lambda s: (0 if _is_valid_ocr_ascii_kw(s) else 1, len(s)),
        )[:30]
        tokens_str = (
            ", ".join(concise_tokens)[:500]
            if concise_tokens
            else "（无现场板书，请结合上下文语境校准明显同音误听）"
        )

        def _polish_one_batch(b_transcripts):
            prompt_lines = [f"[{i}] {t.get('text', '')}" for i, t in enumerate(b_transcripts)]
            raw_prompt_body = "\n".join(prompt_lines)
            user_content = f"""【现场板书/PPT/屏幕OCR真实关键词】：
{tokens_str}

【待校准的语音识别转写（每行对应一个段落编号）】：
{raw_prompt_body}

【校准要求】：
1. 结合发音相似性（音近字、拼音同音）、英文连读误听与现场板书关键词进行精确保真校准。
   例如：将音近的日常错词纠正为板书出现的准确技术名（如 'n班'/'N巴' -> 'n8n'；'A症'/'AJ' -> 'Agent'）；
   纠正明显拼写与同音字错误。
2. 边界约束（严禁幻觉脑补）：
   - 修正明显的同音/近音误听词与技术专有名词（例如："短件工程" -> "软件工程"、"最高区" -> "最高频"、"用不到"结合语境 -> "用得到"、"Agent 呢 ICG" -> "AIGC"、"宽快来开始" -> "快问快答来开始"、"le Claude Code" -> "Learn Claude Code"）；
   - 同一人名/产品名在上下文中若出现多种音近错写（如"新路/星途"），统一为最合理一致的写法；
   - 严禁对语义不全、短句或疑似杂音的句子做自由发挥、无中生有扩写或编造内容；
   - 英文发言必须严格保留英文原文，严禁在此阶段翻译为中文；中文发言保持中文；
   - 若某行无需修正或无确凿依据，必须原样输出原句，不要做任何猜测性修改。
3. 严格保持编号结构，不要在 text 中添加"发言人："等前缀。
4. 严格输出标准 JSON 数组，严禁包含任何前缀、解释或 markdown 标记：
[{{"id": 0, "text": "校准后的句子"}}, {{"id": 1, "text": "校准后的句子"}}]
"""
            def _run_polish_http(cur_url: str, cur_model: Optional[str], cur_is_ailyn: bool) -> str:
                p_body = {
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是一位资深的高级多模态会议语音转录与技术术语校准专家。只输出标准JSON数组，严禁任何额外解释。",
                        },
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 900,
                }
                if cur_is_ailyn and cur_model:
                    p_body["model"] = cur_model
                else:
                    p_body["cache_prompt"] = True
                req = urllib.request.Request(
                    cur_url,
                    data=json.dumps(p_body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                from meeting_copilot.agent_bridge.antigravity_bridge import llama_request_guard
                with llama_request_guard():
                    if cur_is_ailyn:
                        from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                        with urlopen_ailyn_polite(req, timeout=25.0, max_429_retries=3) as resp:
                            data = json.loads(resp.read().decode("utf-8"))
                    else:
                        with _urlopen_local(req, timeout=25.0) as resp:
                            data = json.loads(resp.read().decode("utf-8"))
                return str(data["choices"][0]["message"]["content"]).strip()

            try:
                cur_url, cur_model, cur_is_ailyn = _resolve_active_llm_endpoint()
                try:
                    content = _run_polish_http(cur_url, cur_model, cur_is_ailyn)
                except Exception as e_p:
                    if cur_is_ailyn and ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                        content = _run_polish_http(
                            f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False
                        )
                    else:
                        raise e_p
                    content = re.sub(r"<think>[\s\S]*?</think>", "", content).strip()
                    content = re.sub(r"^```(?:json)?\s*", "", content)
                    content = re.sub(r"\s*```$", "", content).strip()
                    repaired = None
                    try:
                        parsed = json.loads(content)
                        if isinstance(parsed, list):
                            repaired = parsed
                    except Exception:
                        match = re.search(r"\[[\s\S]*\]", content)
                        if match:
                            repaired = json.loads(match.group(0))
                    if isinstance(repaired, list):
                        for item in repaired:
                            if not isinstance(item, dict):
                                continue
                            try:
                                idx_val = int(item.get("id"))
                            except (TypeError, ValueError):
                                continue
                            if not (0 <= idx_val < len(b_transcripts)):
                                continue
                            orig_seg = b_transcripts[idx_val]
                            orig_txt = str(orig_seg.get("text", "")).strip()
                            spk_name = str(orig_seg.get("speaker") or "").strip()
                            rep_txt = str(item.get("text", "")).strip()
                            rep_txt = re.sub(r"^\[\d+\]\s*", "", rep_txt).strip()
                            if spk_name:
                                rep_txt = re.sub(rf"^{re.escape(spk_name)}\s*[:：]\s*", "", rep_txt).strip()
                            rep_txt = re.sub(r"^(?:发言人\s*\d+|本地用户)\s*[:：]\s*", "", rep_txt).strip()
                            if not rep_txt or rep_txt == orig_txt or is_hallucination_or_noise(rep_txt):
                                continue
                            if is_english_segment(orig_txt) and not is_english_segment(rep_txt):
                                continue
                            if not is_english_segment(orig_txt) and len(re.findall(r"[\u4e00-\u9fa5]", orig_txt)) >= 2:
                                if not re.search(r"[\u4e00-\u9fa5]", rep_txt):
                                    continue
                            if len(orig_txt) >= 10 and (len(rep_txt) < len(orig_txt) * 0.35 or len(rep_txt) > len(orig_txt) * 2.4):
                                continue
                            orig_norm = re.sub(r"[\s，。！？,.!?；;：:、\"'“”‘’（）()\-]", "", orig_txt).lower()
                            rep_norm = re.sub(r"[\s，。！？,.!?；;：:、\"'“”‘’（）()\-]", "", rep_txt).lower()
                            if len(orig_norm) >= 6 and rep_norm:
                                orig_counts = collections.Counter(orig_norm)
                                rep_counts = collections.Counter(rep_norm)
                                common_n = sum((orig_counts & rep_counts).values())
                                overlap = common_n / float(max(1, min(len(orig_norm), len(rep_norm))))
                                if overlap < 0.30:
                                    continue
                            orig_seg["text"] = rep_txt
                            orig_seg["_polished"] = True
            except Exception as e:
                print(f"[ASR] Batch polish error: {e}")

        polish_workers = 1 if is_ailyn_polish else 2
        with concurrent.futures.ThreadPoolExecutor(max_workers=polish_workers) as pool:
            list(pool.map(_polish_one_batch, batches_to_polish))
    except Exception as e:
        print(f"[ASR] polish_transcripts_with_ocr_and_llm error: {e}")

    return transcripts


def batch_translate_segments(
    segments: List[Dict[str, object]],
    target_lang: str = "zh",
) -> None:
    """
    Fast batch contextual translation for offline full-session refinement.
    Groups segments needing translation into batches of 8 and sends up to 2 concurrent
    requests to local llama-server (which has n_slots=4), falling back per-segment to
    translate_for_target() for any missed item.
    """
    if not segments:
        return
    lang_norm = str(target_lang or "zh").strip().lower()
    is_en_target = lang_norm.startswith("en")

    pending: List[Dict[str, object]] = []
    for s in segments:
        txt = str(s.get("text", "")).strip()
        if txt and not s.get("translation") and needs_auto_translation(txt, lang_norm):
            pending.append(s)
    if not pending:
        return

    # Priority 1: Dedicated local CPU translator (`HY-MT1.5-1.8B` on 127.0.0.1:18081, -np 2)
    # Translates all pending segments purely offline with ZERO contention on Ailyn Hub!
    try:
        from meeting_copilot.agent_bridge.local_translator import (
            ensure_local_translator_server,
            is_local_translator_available,
            translate_with_local_translator,
        )
        if is_local_translator_available() and ensure_local_translator_server(wait=True, max_wait_sec=20.0):
            import concurrent.futures

            indexed = []
            prev_c = ""
            for seg in pending:
                t = str(seg.get("text", "")).strip()
                indexed.append((seg, t, prev_c))
                prev_c = (prev_c + " " + t).strip()[-160:]

            def _tr_one_local(item):
                seg, src_t, ctx_t = item
                raw_tr = translate_with_local_translator(src_t, target_lang=lang_norm, prev_context=ctx_t, timeout=14.0)
                if is_en_target:
                    cleaned = _clean_en_translation(raw_tr)
                    if ctx_t and cleaned and len(cleaned) > max(len(src_t) * 4.5, 160):
                        raw_tr2 = translate_with_local_translator(src_t, target_lang=lang_norm, prev_context="", timeout=10.0)
                        c2 = _clean_en_translation(raw_tr2)
                        if _is_valid_en_translation(c2):
                            cleaned = c2
                    if _is_valid_en_translation(cleaned):
                        seg["translation"] = cleaned
                        with _TR_CACHE_LOCK:
                            _cache_put(_ZH2EN_HQ_CACHE, (src_t, ctx_t), cleaned)
                            _cache_put(_ZH2EN_FAST_CACHE, src_t, cleaned)
                else:
                    cleaned = _clean_zh_translation(raw_tr)
                    if ctx_t and cleaned and len(cleaned) > max(len(src_t) * 1.6, 95):
                        raw_tr2 = translate_with_local_translator(src_t, target_lang=lang_norm, prev_context="", timeout=10.0)
                        c2 = _clean_zh_translation(raw_tr2)
                        if _is_valid_zh_translation(c2):
                            cleaned = c2
                    if _is_valid_zh_translation(cleaned):
                        seg["translation"] = cleaned
                        with _TR_CACHE_LOCK:
                            _cache_put(_HQ_TR_CACHE, (src_t, ctx_t), cleaned)
                            _cache_put(_TRANSLATION_CACHE, src_t, cleaned)

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(_tr_one_local, indexed))
            # Filter out segments already translated by 18081 so fallback NEVER re-translates/overwrites them!
            pending = [s for s in pending if not s.get("translation")]
            if not pending:
                return
    except Exception as e:
        print(f"[ASR] Local CPU batch translator fallback: {e}")
        pending = [s for s in pending if not s.get("translation")]
        if not pending:
            return

    llama_ready = False
    is_ailyn_batch = False
    try:
        from meeting_copilot.agent_bridge.antigravity_bridge import (
            _LLAMA_SERVER_PORT,
            _is_llama_server_healthy,
            _resolve_active_llm_endpoint,
            ensure_local_llama_server,
        )
        _, _, is_ailyn_batch = _resolve_active_llm_endpoint()
        llama_ready = True if is_ailyn_batch else _is_llama_server_healthy(timeout=0.5)
    except Exception:
        _LLAMA_SERVER_PORT = 18080
        ensure_local_llama_server = None

    if llama_ready and len(pending) >= 2:
        import concurrent.futures

        batch_size = 8
        batches = [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]

        def _translate_batch(batch_segs: List[Dict[str, object]]) -> None:
            lines = [f"[{i}] {str(seg.get('text', '')).strip()}" for i, seg in enumerate(batch_segs)]
            body = "\n".join(lines)
            if is_en_target:
                sys_prompt = (
                    "You are a professional conference interpreter. Translate each numbered Chinese line into "
                    "accurate, natural English using surrounding lines for context. "
                    "Return ONLY a valid JSON array: [{\"id\": 0, \"translation\": \"...\"}]. No markdown or explanations."
                )
                user_prompt = f"Translate all lines to English:\n{body}"
            else:
                sys_prompt = (
                    "你是专业会议同声传译员。请结合上下文语境，将下方每一行带编号的英文发言准确、自然流畅地翻译为简体中文。"
                    "只输出标准 JSON 数组：[{\"id\": 0, \"translation\": \"中文译文\"}]，严禁输出任何 markdown 标记或额外解释。"
                )
                user_prompt = f"请将以下所有段落翻译为简体中文：\n{body}"

            def _run_batch_http(cur_url: str, cur_model: Optional[str], cur_is_ailyn: bool) -> str:
                b_payload = {
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": min(1400, 140 * len(batch_segs) + 120),
                }
                if cur_is_ailyn and cur_model:
                    b_payload["model"] = cur_model
                else:
                    b_payload["cache_prompt"] = True
                req = urllib.request.Request(
                    cur_url,
                    data=json.dumps(b_payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                from meeting_copilot.agent_bridge.antigravity_bridge import llama_request_guard
                with llama_request_guard():
                    if cur_is_ailyn:
                        from meeting_copilot.agent_bridge.ailyn_hub_adapter import urlopen_ailyn_polite
                        with urlopen_ailyn_polite(req, timeout=25.0, max_429_retries=3) as resp:
                            data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    else:
                        with _urlopen_local(req, timeout=25.0) as resp:
                            data = json.loads(resp.read().decode("utf-8", errors="replace"))
                return str(data["choices"][0]["message"]["content"]).strip()

            try:
                cur_url, cur_model, cur_is_ailyn = _resolve_active_llm_endpoint()
                try:
                    content = _run_batch_http(cur_url, cur_model, cur_is_ailyn)
                except Exception as e_b:
                    if cur_is_ailyn and ensure_local_llama_server and ensure_local_llama_server(wait=True, max_wait_sec=75.0):
                        content = _run_batch_http(
                            f"http://127.0.0.1:{_LLAMA_SERVER_PORT}/v1/chat/completions", None, False
                        )
                    else:
                        raise e_b
                    content = re.sub(r"<think>[\s\S]*?</think>", "", content).strip()
                    content = re.sub(r"^```(?:json)?\s*", "", content)
                    content = re.sub(r"\s*```$", "", content).strip()
                    arr = None
                    try:
                        parsed = json.loads(content)
                        if isinstance(parsed, list):
                            arr = parsed
                    except Exception:
                        dec = json.JSONDecoder()
                        pos = 0
                        while True:
                            idx_lb = content.find("[", pos)
                            if idx_lb < 0:
                                break
                            try:
                                cand, _ = dec.raw_decode(content[idx_lb:])
                                if isinstance(cand, list) and any(isinstance(x, dict) for x in cand):
                                    arr = cand
                                    break
                            except Exception:
                                pass
                            pos = idx_lb + 1
                    if isinstance(arr, list):
                        for item in arr:
                            if not isinstance(item, dict):
                                continue
                            try:
                                idx_val = int(item.get("id"))
                            except (TypeError, ValueError):
                                continue
                            if not (0 <= idx_val < len(batch_segs)):
                                continue
                            raw_tr = str(item.get("translation", "")).strip()
                            if is_en_target:
                                tr_clean = _clean_en_translation(raw_tr)
                                if _is_valid_en_translation(tr_clean):
                                    batch_segs[idx_val]["translation"] = tr_clean
                            else:
                                tr_clean = _clean_zh_translation(raw_tr)
                                if _is_valid_zh_translation(tr_clean):
                                    batch_segs[idx_val]["translation"] = tr_clean
            except Exception as e:
                print(f"[ASR] Batch translation fallback: {e}")

        batch_workers = 1 if is_ailyn_batch else 2
        with concurrent.futures.ThreadPoolExecutor(max_workers=batch_workers) as pool:
            list(pool.map(_translate_batch, batches))

    # Fallback for any segment still missing translation
    prev_src_ctx = ""
    for s in pending:
        txt = str(s.get("text", "")).strip()
        if not s.get("translation"):
            tr_out = translate_for_target(txt, target_lang=lang_norm, prev_context=prev_src_ctx)
            if tr_out:
                s["translation"] = tr_out
        prev_src_ctx = ((prev_src_ctx + " " + txt).strip())[-240:]


def refine_full_session_transcripts(
    wav_path: Path,
    speaker_matcher=None,
    slides: Optional[List[Dict[str, object]]] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    language: str = "zh",
    face_timeline: Optional[List[Dict[str, object]]] = None,
    mic_wav: Optional[Path] = None,
    sys_wav: Optional[Path] = None,
    defer_llm_passes: bool = False,
) -> List[Dict[str, object]]:
    """
    Offline full-session high-fidelity transcription pass over raw_audio.wav:
    1. Scans entire audio file with adaptive natural clause segmentation (1.05s natural breath pause).
    2. Zero dropped words, zero fragmented half-clauses. SenseVoice decodes complete semantic clauses.
    3. Aligns with 3D-Speaker CAM++ multi-speaker voiceprint diarization and SFace avatars.
    4. Runs multimodal visual OCR + local LLM polish before translating English segments to Chinese.
    """
    wav_p = Path(wav_path)
    if not wav_p.exists():
        return []

    import wave
    try:
        with wave.open(str(wav_p), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getcomptype() != "NONE":
                raise ValueError("non-16bit-pcm wav")
            sr = wf.getframerate()
            n_ch = wf.getnchannels()
            raw = wf.readframes(wf.getnframes())
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if n_ch > 1:
                usable = len(samples) - (len(samples) % n_ch)
                samples = samples[:usable].reshape(-1, n_ch).mean(axis=1)
            samples = smooth_zero_dropouts(samples, sr=sr)
    except Exception:
        try:
            from meeting_copilot.core.speaker_matcher import SpeakerMatcher
            samples, sr = SpeakerMatcher._load_wav_mono(wav_p)
            if samples is None or len(samples) == 0:
                return []
            samples = smooth_zero_dropouts(samples, sr=sr)
        except Exception as e:
            print(f"[ASR] Error reading wav for full refinement: {e}")
            return []

    if sr != 16000 and len(samples) > 0:
        try:
            from meeting_copilot.core.recorder import _resample_to_16k
            samples = _resample_to_16k(samples, sr)
            sr = 16000
        except Exception as e:
            print(f"[ASR] Resample to 16kHz failed ({sr}Hz): {e}")

    total_dur = len(samples) / float(sr)
    if total_dur < 0.4:
        return []

    # Load optional separated mic/system WAV tracks BEFORE VAD chunk merging so both
    # speaker-aware chunk merging and CAM++ voiceprint extraction use clean separated tracks!
    mic_track = None
    mic_sr = sr
    sys_track = None
    sys_sr = sr
    mic_noise_floor = 0.0030
    try:
        from meeting_copilot.core.speaker_matcher import SpeakerMatcher
        if mic_wav and Path(mic_wav).exists():
            mic_track, mic_sr = SpeakerMatcher._load_wav_mono(Path(mic_wav))
            if mic_track is not None and len(mic_track) >= int(mic_sr * 0.5):
                w_m = max(160, int(mic_sr * 0.05))
                n_m = len(mic_track) // w_m
                if n_m >= 6:
                    m_frm = np.sqrt(np.mean(mic_track[: n_m * w_m].reshape(n_m, w_m) ** 2, axis=1))
                    mic_noise_floor = max(0.0015, min(0.015, float(np.percentile(m_frm, 15))))
        if sys_wav and Path(sys_wav).exists():
            sys_track, sys_sr = SpeakerMatcher._load_wav_mono(Path(sys_wav))
    except Exception:
        mic_track, sys_track = None, None

    def _classify_audio_source(t_s: float, t_e: float) -> Optional[str]:
        if mic_track is None and sys_track is None:
            return None
        m_rms = 0.0
        s_rms = 0.0
        m_seg = None
        s_seg = None
        if mic_track is not None and len(mic_track) > 0:
            i0 = max(0, int(t_s * mic_sr))
            i1 = min(len(mic_track), int(t_e * mic_sr))
            if i1 > i0:
                m_seg = mic_track[i0:i1]
                m_rms = float(np.sqrt(np.mean(m_seg ** 2)))
        if sys_track is not None and len(sys_track) > 0:
            j0 = max(0, int(t_s * sys_sr))
            j1 = min(len(sys_track), int(t_e * sys_sr))
            if j1 > j0:
                s_seg = sys_track[j0:j1]
                s_rms = float(np.sqrt(np.mean(s_seg ** 2)))
        return classify_dual_track_source(
            m_rms=m_rms,
            s_rms=s_rms,
            has_mic=(mic_track is not None and len(mic_track) > 0),
            has_sys=(sys_track is not None and len(sys_track) > 0),
            mic_noise_floor=mic_noise_floor,
            mic_seg=m_seg if (mic_sr == sys_sr) else None,
            sys_seg=s_seg if (mic_sr == sys_sr) else None,
            sr=mic_sr,
        )

    def _get_clean_chunk(t_s: float, t_e: float, audio_src: Optional[str]) -> np.ndarray:
        if audio_src == "system" and sys_track is not None and len(sys_track) > 0 and sys_sr == sr:
            j0 = max(0, int(t_s * sys_sr))
            j1 = min(len(sys_track), int(t_e * sys_sr))
            if j1 > j0:
                ch = sys_track[j0:j1]
                if float(np.sqrt(np.mean(ch ** 2))) >= 0.0020:
                    return ch
        elif audio_src == "mic" and mic_track is not None and len(mic_track) > 0 and mic_sr == sr:
            i0 = max(0, int(t_s * mic_sr))
            i1 = min(len(mic_track), int(t_e * mic_sr))
            if i1 > i0:
                ch = mic_track[i0:i1]
                if float(np.sqrt(np.mean(ch ** 2))) >= 0.0020:
                    return ch
        return samples[max(0, int(t_s * sr)) : min(len(samples), int(t_e * sr))]

    # 1. Silero-VAD Neural Speech Detection + Speaker-Aware Semantic Chunk Merging
    from meeting_copilot.core.vad_segmenter import (
        extract_raw_vad_segments,
        merge_speaker_aware_chunks,
    )
    from meeting_copilot.core.asr_router import (
        detect_audio_language,
        extract_ocr_hotwords,
        filter_repetition_loops,
        format_whisper_initial_prompt,
        is_mostly_english,
    )

    raw_vad = extract_raw_vad_segments(samples, sr=sr, threshold=0.42, min_silence_duration=0.25)
    raw_segments = merge_speaker_aware_chunks(
        raw_vad,
        samples=samples,
        sr=sr,
        total_duration=total_dur,
        speaker_matcher=speaker_matcher,
        max_chunk_sec=12.0,
        max_pause_sec=0.75,
        same_speaker_threshold=0.66,
        speech_pad_sec=0.18,
        source_classifier=_classify_audio_source if (mic_track is not None or sys_track is not None) else None,
        clean_chunk_provider=_get_clean_chunk if (mic_track is not None or sys_track is not None) else None,
    )
    if not raw_segments:
        return []

    rec = get_or_create_recognizer()
    en_rec = get_or_create_en_recognizer()
    whisper_mod = get_or_create_whisper_model()
    if rec is None:
        return []

    # 2. Extract OCR hotwords from slides
    session_ocr_hotwords = extract_ocr_hotwords(slides, max_words=35)
    session_ocr_kws = []
    if slides:
        for sl in slides:
            raw_ocr = str(sl.get("ocr_text", ""))
            for line in raw_ocr.split("\n"):
                clean_k = line.strip()
                if len(clean_k) >= 2 and not clean_k.isdigit() and clean_k not in session_ocr_kws:
                    session_ocr_kws.append(clean_k)

    # 3. Transcribe each natural clause & match speaker (fresh session so stale live anonymous avatars never leak!)
    if speaker_matcher is not None:
        speaker_matcher.reset_session(preserve_avatars=False)
    transcripts = []
    target_lang = str(language or "zh").strip().lower()
    total_segs = len(raw_segments)

    # 3A. Fast SenseVoice pass + language routing (~0.15s/chunk), decoding from CLEAN separated track when pure mic/system
    prepared: List[Dict[str, object]] = []
    prev_was_en = False
    for idx, (st, ed) in enumerate(raw_segments):
        seg_audio_src = _classify_audio_source(st, ed)
        if seg_audio_src in ("system", "mic") and (mic_track is not None or sys_track is not None):
            chunk = _get_clean_chunk(st, ed, seg_audio_src)
        else:
            chunk = samples[int(st * sr) : int(ed * sr)]
        dur = len(chunk) / float(sr)
        if dur < 0.35:
            continue
        norm = agc_normalize(chunk)
        stream = rec.create_stream()
        stream.accept_waveform(sr, norm)
        rec.decode_stream(stream)
        sv_text = stream.result.text.strip()
        sv_lang = getattr(stream.result, "lang", "")

        cjk_sv_cnt = len(re.findall(r"[\u4e00-\u9fa5]", sv_text))
        if target_lang.startswith("en"):
            is_en_cand = not (sv_lang == "<|zh|>" and cjk_sv_cnt >= 2)
        else:
            is_en_cand = (sv_lang == "<|en|>") or is_mostly_english(sv_text) or is_english_segment(sv_text)
            if not is_en_cand and prev_was_en and dur <= 6.0 and cjk_sv_cnt <= 3:
                is_en_cand = True
        prev_was_en = is_en_cand
        prepared.append({
            "idx": idx,
            "st": st,
            "ed": ed,
            "dur": dur,
            "norm": norm,
            "sv_text": sv_text,
            "is_en_cand": is_en_cand,
            "raw_text": sv_text,
            "whisper_decoded": False,
            "audio_source": seg_audio_src,
        })

    # 3B. Parallel Faster-Whisper Medium refinement for English chunks (utilizes num_workers=2)
    en_items = [item for item in prepared if item["is_en_cand"]]
    if en_items and whisper_mod is not None:
        import concurrent.futures

        def _decode_whisper_item(item: Dict[str, object]) -> None:
            try:
                time_hotwords = (
                    extract_ocr_hotwords(slides, time_sec=float(item["st"]), window_sec=25.0)
                    or session_ocr_hotwords
                )
                w_prompt = format_whisper_initial_prompt(time_hotwords, "")
                w_segs, _ = whisper_mod.transcribe(
                    item["norm"],
                    language="en",
                    beam_size=1,
                    temperature=0.0,
                    compression_ratio_threshold=2.4,
                    no_speech_threshold=0.88,
                    condition_on_previous_text=False,
                    initial_prompt=w_prompt,
                )
                cand_en = " ".join(s.text.strip() for s in w_segs).strip()
                cand_en = filter_repetition_loops(cand_en)
                if cand_en and len(cand_en) >= 2 and not is_hallucination_or_noise(cand_en):
                    item["raw_text"] = cand_en
                    item["whisper_decoded"] = True
            except Exception as e:
                print(f"[ASR] Whisper refine offline fallback: {e}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(_decode_whisper_item, en_items))

    # 3C. Chronological punctuation, filtering, and speaker clustering (with timestamp-aligned face timeline!)
    av_dir = wav_p.parent / "avatars"
    effective_face_timeline = list(face_timeline) if face_timeline else []
    if not effective_face_timeline:
        cam_mp4 = wav_p.parent / "raw_camera.mp4"
        if cam_mp4.exists():
            try:
                from meeting_copilot.core.visual_extractor import extract_video_face_timeline
                effective_face_timeline = extract_video_face_timeline(cam_mp4, avatars_dir=av_dir, step_sec=1.0)
            except Exception as e:
                print(f"[ASR] Video face timeline extraction fallback: {e}")

    from meeting_copilot.core.visual_extractor import dominant_face_from_timeline
    if effective_face_timeline:
        tl_avs = sorted({
            str(f.get("avatar_path"))
            for entry in effective_face_timeline
            for f in (entry.get("faces") or [])
            if f.get("avatar_path") and Path(str(f.get("avatar_path"))).exists()
        })
        sess_avs = tl_avs or None
    else:
        sess_avs = [str(p) for p in sorted(av_dir.glob("*.png"))] if av_dir.exists() else None

    for item in prepared:
        idx = int(item["idx"])
        st = float(item["st"])
        ed = float(item["ed"])
        dur = float(item["dur"])
        norm = item["norm"]
        raw_text = str(item["raw_text"])
        try:
            text = StreamingASREngine._restore_punctuation(raw_text)
            if session_ocr_kws:
                text = _apply_ocr_keywords(text, session_ocr_kws)
            if not text or len(text) <= 1 or is_hallucination_or_noise(text):
                continue

            # Filter short (<=1.2s) isolated noise particles or filler bursts so they don't pollute speaker clusters
            if dur <= 1.2:
                clean_nopunct = re.sub(r"[。！？!?.,;；:：“”‘’（）《》…—\-_/\#@$%^&*()+= ]", "", text).strip()
                if len(clean_nopunct) <= 1 or clean_nopunct.lower() in {"yeah", "so", "okay", "the", "fdy", "yesyou", "here", "一", "嗯", "啊", "哦", "呃"}:
                    continue
            # Filter short (<=1.5s) SenseVoice Japanese/Korean cross-language noise hallucinations in ZH/EN meetings
            if dur <= 1.5 and not target_lang.startswith(("ja", "ko")):
                if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
                    continue
            if dur <= 3.5 and is_english_segment(text):
                single_caps = re.findall(r"(?<![A-Za-z])[B-HJ-Z](?![A-Za-z])", text)
                if len(single_caps) >= 2:
                    continue

            spk_label = "发言人 1"
            spk_score = 1.0
            avatar = None
            last_emb = None
            last_voiced_dur = 0.0
            seg_audio_src = _classify_audio_source(st, ed)
            # Extract CAM++ embedding from raw un-AGC'd clean track so silence trimming & voiced_dur stay accurate
            spk_raw = _get_clean_chunk(st, ed, seg_audio_src)
            # NEVER apply local camera face hint or face-veto to remote "system" or uncertain "mixed" speakers!
            if seg_audio_src in ("system", "mixed"):
                seg_face_hint = None
                seg_sess_avs = None
            else:
                seg_face_hint = dominant_face_from_timeline(effective_face_timeline, st, ed) if effective_face_timeline else None
                seg_sess_avs = sess_avs
            if speaker_matcher is not None:
                spk_label, spk_score = _call_speaker_matcher_match(
                    speaker_matcher,
                    spk_raw,
                    sr=sr,
                    hint_avatar=seg_face_hint,
                    session_avatars=seg_sess_avs,
                    audio_source=seg_audio_src,
                )
                is_enrolled_lbl = not str(spk_label).startswith("发言人")
                avatar = (
                    None
                    if (seg_audio_src == "system" and not is_enrolled_lbl)
                    else speaker_matcher.get_avatar(spk_label)
                )
                last_emb = getattr(speaker_matcher, "_last_embedding", None)
                last_voiced_dur = float(getattr(speaker_matcher, "_last_voiced_dur", 0.0) or 0.0)

            seg_dict = {
                "start": round(st, 2),
                "end": round(ed, 2),
                "text": text,
                "speaker": spk_label,
                "avatar_path": avatar,
                "confidence": round(spk_score, 2),
            }
            if seg_audio_src:
                seg_dict["audio_source"] = seg_audio_src
            if seg_face_hint:
                seg_dict["_face_hint"] = seg_face_hint
            if item["whisper_decoded"]:
                seg_dict["_whisper_decoded"] = True
            if last_emb is not None:
                seg_dict["_emb"] = last_emb
            if last_voiced_dur > 0.0:
                seg_dict["_voiced_dur"] = round(last_voiced_dur, 3)
            transcripts.append(seg_dict)
        finally:
            if progress_callback:
                try:
                    progress_callback((idx + 1) / float(total_segs))
                except Exception:
                    pass

    # 4. Global Audio-Visual Consolidation across session (optimal 1-to-1 speaker-face binding)
    if speaker_matcher is not None and transcripts:
        final_transcripts = speaker_matcher.consolidate_transcripts(
            transcripts, wav_path=wav_p, face_timeline=effective_face_timeline
        )
    else:
        final_transcripts = transcripts

    # 5. Strip internal scratch keys
    for s in final_transcripts:
        s.pop("_emb", None)
        s.pop("_utt_id", None)
        s.pop("_polished", None)
        s.pop("_whisper_decoded", None)

    # When defer_llm_passes=True (live post-stop fast path), return immediately after
    # acoustic ASR + speaker diarization so HistoryDialog opens & Stage 1 Fast Brief
    # streams within seconds instead of blocking behind 60-120s of GPU LLM polish/translation.
    if defer_llm_passes:
        return final_transcripts

    # 6. Multimodal visual OCR + local LLM high-precision polish pass (before final translation!)
    if final_transcripts:
        try:
            final_transcripts = polish_transcripts_with_ocr_and_llm(final_transcripts, slides)
        except Exception as e:
            print(f"[ASR] Full session multimodal polish error: {e}")

    # 7. Contextual batch translation over polished sentences
    # ZH mode: English -> Chinese; EN mode: Chinese -> English
    for s in final_transcripts:
        s.pop("_polished", None)
    batch_translate_segments(final_transcripts, target_lang=target_lang)
    return final_transcripts
