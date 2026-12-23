# -*- coding: utf-8 -*-
"""
Language Routing and Anti-Hallucination Decoder for MeetingSense ASR Engine.
Implements Master Model's Architectural Decisions:
1. Acoustic Language Pre-Detection (Whisper / SenseVoice).
2. Segment-level routing: English technical speech routed to Whisper (language='en').
3. Multi-modal PPT OCR hotword injection for proper nouns and technical terms.
4. Repetition suppression and acoustic hallucination interception.
"""

from pathlib import Path
import re
import threading
from typing import Dict, List, Optional, Tuple
import numpy as np

_ROUTER_LOCK = threading.Lock()


def is_mostly_english(text: str) -> bool:
    """Check if a recognized string is predominantly English / Latin text."""
    clean = text.strip()
    if not clean:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fa5]", clean))
    ascii_letters = len(re.findall(r"[A-Za-z]", clean))
    if ascii_letters >= 4 and cjk == 0:
        return True
    if ascii_letters >= 6 and (ascii_letters / max(1, ascii_letters + cjk)) >= 0.70:
        return True
    return False


def detect_audio_language(
    whisper_model,
    chunk_samples: np.ndarray,
    sr: int = 16000,
) -> Tuple[str, float]:
    """
    Detect the primary language of an audio segment using Whisper.
    Returns (lang_code, probability), e.g. ('en', 0.94) or ('zh', 0.88).
    """
    if whisper_model is None or len(chunk_samples) < sr * 0.4:
        return ("zh", 0.5)
    try:
        # Pad or trim to 30s as standard for Whisper mel filterbank
        import faster_whisper
        # Use whisper_model's internal detect_language feature
        # Or transcribe with single beam just to read info
        segments, info = whisper_model.transcribe(
            chunk_samples,
            beam_size=1,
            max_new_tokens=1,
            temperature=0.0,
            condition_on_previous_text=False,
        )
        return (info.language, float(info.language_probability))
    except Exception as e:
        return ("zh", 0.5)


def filter_repetition_loops(text: str) -> str:
    """
    Detect and eliminate Whisper infinite repetition loops, such as:
    - 'Thank you. Thank you. Thank you. Thank you.'
    - 'That is 5S. That is 5S. That is 5S.'
    - '我们的动作。我们的动作。我们的动作。'
    """
    clean = text.strip()
    if not clean:
        return ""

    # 1. Exact phrase repetition: (phrase)[ ,.!?]*(phrase)[ ,.!?]*(phrase)
    # Match phrases of 2-25 characters repeated 3 or more times
    phrase_pattern = re.compile(r"([^\s,.!?。，！？]{2,20}[\s,.!?。，！？]+)\1{2,}", re.IGNORECASE)
    match = phrase_pattern.search(clean)
    if match:
        rep_phrase = match.group(1).strip()
        # Keep only one instance of the repeated phrase
        clean = phrase_pattern.sub(rep_phrase + " ", clean).strip()

    # 2. English phrase repetition like 'is 5S. That is 5S. That is 5S.'
    words = clean.split()
    if len(words) >= 6:
        # Check 2-word, 3-word, 4-word n-gram loops
        for n in [2, 3, 4]:
            if len(words) >= n * 3:
                ngrams = [" ".join(words[i : i + n]).lower() for i in range(len(words) - n + 1)]
                for i in range(len(ngrams) - n * 2):
                    g = ngrams[i]
                    if g == ngrams[i + n] == ngrams[i + n * 2]:
                        # Loop detected, truncate at first repeat and refresh words
                        clean = " ".join(words[: i + n])
                        words = clean.split()
                        break

    return clean.strip()


def extract_ocr_hotwords(
    slides: Optional[List[Dict[str, object]]],
    time_sec: Optional[float] = None,
    window_sec: float = 20.0,
    max_words: int = 40,
) -> List[str]:
    """
    Extract high-value technical terms, proper nouns, and acronyms from PPT / screen OCR.
    Prioritizes English terms (n8n, Agentic AI, Zero-shot, RAG, LLM) and unique keywords.
    If time_sec is provided, prioritizes slides displayed near [time_sec - window_sec, time_sec + window_sec].
    """
    if not slides:
        return []

    # If time_sec is given, filter or prioritize nearby slides
    filtered_slides = []
    if time_sec is not None:
        for sl in slides:
            t = sl.get("time") or sl.get("timestamp")
            if t is not None:
                try:
                    if abs(float(t) - float(time_sec)) <= window_sec:
                        filtered_slides.append(sl)
                except Exception:
                    pass
    if not filtered_slides:
        filtered_slides = slides

    hotwords = []
    seen = set()

    for sl in filtered_slides:
        raw = str(sl.get("ocr_text", ""))
        lines = raw.split("\n")
        for line in lines:
            line_str = line.strip()
            # Extract standalone English keywords / technical terms
            ascii_matches = re.findall(r"\b[A-Za-z0-9_\-\.]{2,25}\b", line_str)
            for m in ascii_matches:
                low = m.lower()
                # Exclude purely numeric strings or trivial words
                if not m.isdigit() and low not in {"the", "and", "for", "with", "from", "that", "this", "http", "https", "com", "www"}:
                    if low not in seen:
                        seen.add(low)
                        hotwords.append(m)

    # Return top technical keywords formatted for Whisper initial_prompt
    return hotwords[:max_words]


def format_whisper_initial_prompt(hotwords: List[str], prev_text: str = "") -> Optional[str]:
    """
    Build a clean, non-polluting initial_prompt for Whisper.
    Guides Whisper towards specific domain terms without causing hallucination.
    """
    prompt_parts = []
    if hotwords:
        prompt_parts.append(", ".join(hotwords[:25]))
    if prev_text:
        # Append recent verified context (truncated to 150 chars)
        clean_ctx = prev_text.strip()[-150:]
        if clean_ctx:
            prompt_parts.append(clean_ctx)

    if not prompt_parts:
        return None
    return ". ".join(prompt_parts)
