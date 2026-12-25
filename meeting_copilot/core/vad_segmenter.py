# -*- coding: utf-8 -*-
"""
High-Precision Neural VAD & Semantic Chunk Merger for MeetingSense.
Replaces legacy 50ms RMS energy thresholding with Silero-VAD ONNX model.

Features:
1. Robust neural speech activity detection resistant to keyboard clicks, breathing, and background hiss.
2. Natural clause and semantic chunk merging (5 - 15s) with boundary padding (150 - 250ms).
3. Eliminates fragmented 1-2s audio chunks that cause Whisper repetition loops and hallucination.
"""

from pathlib import Path
import threading
from typing import Callable, List, Optional, Tuple
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
SILERO_VAD_PATH = MODELS_DIR / "silero_vad.onnx"

_VAD_DETECTOR = None
_VAD_LOCK = threading.Lock()


def get_silero_vad_path() -> Optional[Path]:
    """Find local silero_vad.onnx model path (no hardcoded personal user directories)."""
    candidates = [
        SILERO_VAD_PATH,
        Path.home() / ".cache" / "modelscope" / "models" / "silero_vad.onnx",
    ]
    for p in candidates:
        if p.exists() and p.stat().st_size > 100_000:
            return p
    return None


def create_silero_vad_detector(
    sample_rate: int = 16000,
    threshold: float = 0.40,
    min_silence_duration: float = 0.50,
    min_speech_duration: float = 0.25,
    max_speech_duration: float = 16.0,
):
    """Create a new sherpa_onnx VoiceActivityDetector powered by Silero-VAD."""
    model_path = get_silero_vad_path()
    if not model_path:
        return None
    try:
        import sherpa_onnx
        silero_cfg = sherpa_onnx.SileroVadModelConfig(
            model=str(model_path),
            threshold=threshold,
            min_silence_duration=min_silence_duration,
            min_speech_duration=min_speech_duration,
            window_size=512,
            max_speech_duration=max_speech_duration,
        )
        cfg = sherpa_onnx.VadModelConfig(silero_vad=silero_cfg, sample_rate=sample_rate)
        return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=300)
    except Exception as e:
        print(f"[VAD] Failed to initialize Silero-VAD: {e}")
        return None


def extract_raw_vad_segments(
    samples: np.ndarray,
    sr: int = 16000,
    threshold: float = 0.40,
    min_silence_duration: float = 0.50,
    min_speech_duration: float = 0.25,
) -> List[Tuple[float, float]]:
    """
    Run Silero-VAD over 1-D audio float32 waveform, returning list of raw (start_sec, end_sec).
    """
    if len(samples) == 0:
        return []

    vad = create_silero_vad_detector(
        sample_rate=sr,
        threshold=threshold,
        min_silence_duration=min_silence_duration,
        min_speech_duration=min_speech_duration,
    )
    if vad is None:
        # Fallback to simple RMS windowing if Silero-VAD is missing
        return _fallback_rms_segments(samples, sr)

    chunk_size = 512
    raw_segments: List[Tuple[float, float]] = []

    for i in range(0, len(samples), chunk_size):
        chunk = samples[i : i + chunk_size]
        if len(chunk) < chunk_size:
            # Pad final chunk to 512
            chunk = np.pad(chunk, (0, chunk_size - len(chunk)))
        vad.accept_waveform(chunk)
        while not vad.empty():
            seg = vad.front
            st = seg.start / float(sr)
            dur = len(seg.samples) / float(sr)
            if dur >= min_speech_duration:
                raw_segments.append((st, st + dur))
            vad.pop()

    vad.flush()
    while not vad.empty():
        seg = vad.front
        st = seg.start / float(sr)
        dur = len(seg.samples) / float(sr)
        if dur >= min_speech_duration:
            raw_segments.append((st, st + dur))
        vad.pop()

    return raw_segments


def merge_into_semantic_chunks(
    raw_segments: List[Tuple[float, float]],
    total_duration: float,
    max_chunk_sec: float = 15.0,
    min_chunk_sec: float = 2.5,
    max_pause_sec: float = 0.80,
    speech_pad_sec: float = 0.18,
) -> List[Tuple[float, float]]:
    """
    Merge raw VAD segments into 5 - 15 second semantic chunks:
    1. Adjacent segments with pause <= max_pause_sec are joined together.
    2. Isolated short fragments (< 2.0s) are absorbed into previous or next chunks if gap <= 1.2s.
    3. Segments are split when merged duration exceeds max_chunk_sec.
    4. Adds boundary padding (speech_pad_sec) to avoid clipping initial or final consonants.
    5. Guarantees non-overlapping intervals within [0, total_duration].
    """
    if not raw_segments:
        return []

    # Pass 1: standard pause-based join
    merged: List[List[float]] = []
    for st, ed in raw_segments:
        if not merged:
            merged.append([st, ed])
            continue

        prev_st, prev_ed = merged[-1]
        pause = st - prev_ed
        curr_merged_dur = ed - prev_st

        if pause <= max_pause_sec and curr_merged_dur <= max_chunk_sec:
            merged[-1][1] = ed
        else:
            merged.append([st, ed])

    # Pass 2: Short fragment absorption (absorb < 2.0s fragments into neighbors if gap <= 1.2s)
    absorbed: List[List[float]] = []
    for i, seg in enumerate(merged):
        st, ed = seg
        dur = ed - st
        if dur < 2.0 and absorbed:
            prev_st, prev_ed = absorbed[-1]
            gap = st - prev_ed
            if gap <= 1.2 and (ed - prev_st) <= max_chunk_sec:
                # Absorb into previous chunk
                absorbed[-1][1] = ed
                continue
        absorbed.append([st, ed])

    # Apply boundary padding (180ms) without overlapping
    padded: List[Tuple[float, float]] = []
    prev_boundary = 0.0

    for i, (st, ed) in enumerate(absorbed):
        # Left pad: clamp to halfway to previous segment or prev_boundary
        left_pad = min(speech_pad_sec, max(0.0, (st - prev_boundary) / 2.0))
        new_st = max(0.0, st - left_pad)

        # Right pad: clamp to halfway to next segment or total_duration
        if i + 1 < len(absorbed):
            next_st = absorbed[i + 1][0]
            right_pad = min(speech_pad_sec, max(0.0, (next_st - ed) / 2.0))
        else:
            right_pad = min(speech_pad_sec, max(0.0, total_duration - ed))
        new_ed = min(total_duration, ed + right_pad)

        if new_ed > new_st + 0.35:
            padded.append((round(new_st, 3), round(new_ed, 3)))
            prev_boundary = new_ed

    return padded


def _find_lowest_energy_cut(
    samples: np.ndarray,
    sr: int,
    center_sec: float,
    radius_sec: float = 0.40,
    min_sec: float = 0.0,
    max_sec: float = 0.0,
) -> float:
    """Snap a candidate split timestamp to the lowest-RMS 20ms frame within ±radius_sec."""
    win = max(160, int(sr * 0.02))
    s_lo = max(int(min_sec * sr), int((center_sec - radius_sec) * sr))
    s_hi = min(int(max_sec * sr) if max_sec > 0 else len(samples), int((center_sec + radius_sec) * sr))
    if s_hi <= s_lo + win:
        return center_sec
    n_frames = (s_hi - s_lo) // win
    if n_frames < 1:
        return center_sec
    view = samples[s_lo : s_lo + n_frames * win].reshape(n_frames, win)
    rms = np.sqrt(np.mean(view ** 2, axis=1))
    best_idx = int(np.argmin(rms))
    return (s_lo + best_idx * win + (win // 2)) / float(sr)


def split_segment_on_speaker_change(
    samples: np.ndarray,
    sr: int,
    st: float,
    ed: float,
    speaker_matcher,
    change_threshold: float = 0.45,
    win_sec: float = 1.45,
    step_sec: float = 0.35,
    min_sub_sec: float = 1.35,
) -> List[Tuple[float, float]]:
    """
    Detect rapid mid-segment speaker turns (e.g. <0.25s turn-taking gap) inside a continuous
    VAD segment using sliding-window CAM++ embedding cosine similarity, snapping each split
    point to the lowest-energy 20ms frame so words are never chopped mid-syllable.
    """
    dur = ed - st
    if speaker_matcher is None or dur < 3.0:
        return [(st, ed)]

    eff_win = min(win_sec, max(1.15, (dur - 0.15) / 2.0))
    if dur < (eff_win * 2.0 + 0.05):
        return [(st, ed)]

    # Scan candidate split points every step_sec using RAW un-AGC'd speech
    # (speaker_matcher trims silence before peak normalization; invalid silent windows stay None so they never create fake valleys!)
    points: List[Tuple[float, Optional[float]]] = []
    t = st + eff_win
    while t <= ed - eff_win + 0.05:
        l_chunk = samples[int((t - eff_win) * sr) : int(t * sr)]
        r_chunk = samples[int(t * sr) : int((t + eff_win) * sr)]
        el = speaker_matcher.extract_embedding(l_chunk, sr)
        er = speaker_matcher.extract_embedding(r_chunk, sr)
        sim = float(np.dot(el, er)) if (el is not None and er is not None) else None
        points.append((t, sim))
        t += step_sec

    valid_pts = [(idx, pt, sim) for idx, (pt, sim) in enumerate(points) if sim is not None]
    if len(valid_pts) < 2:
        return [(st, ed)]

    valid_med = float(np.median([s for _, _, s in valid_pts]))
    far_field_seg = (valid_med < 0.56)

    # Pick genuine local minima: in far-field rooms require a deep relative valley prominence
    # so single-speaker room reverberation fluctuations don't shatter continuous sentences,
    # while true A->B speaker turns (deep sharp dips) are still cleanly split.
    candidates: List[Tuple[float, float]] = []
    for k, (idx, pt, sim) in enumerate(valid_pts):
        if far_field_seg:
            eff_th = min(0.36, valid_med - 0.08)
            if sim >= eff_th:
                continue
        else:
            if sim >= change_threshold:
                continue

        left_ok = (k == 0) or (sim <= valid_pts[k - 1][2] + 0.01)
        right_ok = (k == len(valid_pts) - 1) or (sim <= valid_pts[k + 1][2] + 0.01)
        if not (left_ok and right_ok):
            continue

        if far_field_seg:
            lo_k = max(0, k - 5)
            hi_k = min(len(valid_pts), k + 6)
            local_peak = max(valid_pts[j][2] for j in range(lo_k, hi_k))
            if (local_peak - sim) < 0.14:
                continue

        candidates.append((sim, pt))

    if not candidates:
        return [(st, ed)]

    candidates.sort(key=lambda x: x[0])
    chosen_cuts: List[float] = []
    for _, pt in candidates:
        if (pt - st) < min_sub_sec or (ed - pt) < min_sub_sec:
            continue
        if any(abs(pt - c) < min_sub_sec for c in chosen_cuts):
            continue
        snapped = _find_lowest_energy_cut(
            samples, sr, pt, radius_sec=0.35,
            min_sec=st + min_sub_sec * 0.75,
            max_sec=ed - min_sub_sec * 0.75,
        )
        chosen_cuts.append(snapped)

    if not chosen_cuts:
        return [(st, ed)]

    chosen_cuts.sort()
    out: List[Tuple[float, float]] = []
    cur = st
    for cut in chosen_cuts:
        if cut - cur >= 0.40:
            out.append((cur, cut))
            cur = cut
    if ed - cur >= 0.40:
        out.append((cur, ed))
    return out or [(st, ed)]


def merge_speaker_aware_chunks(
    raw_segments: List[Tuple[float, float]],
    samples: np.ndarray,
    sr: int,
    total_duration: float,
    speaker_matcher=None,
    max_chunk_sec: float = 12.0,
    max_pause_sec: float = 0.75,
    same_speaker_threshold: float = 0.72,
    speech_pad_sec: float = 0.18,
    source_classifier: Optional[Callable[[float, float], Optional[str]]] = None,
    clean_chunk_provider: Optional[Callable[[float, float, Optional[str]], np.ndarray]] = None,
) -> List[Tuple[float, float]]:
    """
    Speaker-aware semantic chunk builder:
    1. Splits continuous VAD segments (>=2.4s) when a mid-segment speaker turn is detected.
    2. Extracts a CAM++ embedding per fine sub-segment (using separated clean track when available).
    3. Strictly isolates mic vs system audio_source boundaries so local & remote speakers never fuse.
    4. Routes short (<1.3s) boundary fragments to the acoustically closer neighbor without blind merging.
    5. Merges adjacent segments ONLY when they belong to the same speaker (cosine >= same_speaker_threshold)
       and within pause / max_chunk_sec limits.
    6. Applies non-overlapping boundary padding.
    """
    if not raw_segments:
        return []
    if speaker_matcher is None or samples is None or len(samples) == 0:
        return merge_into_semantic_chunks(
            raw_segments,
            total_duration=total_duration,
            max_chunk_sec=max_chunk_sec,
            max_pause_sec=max_pause_sec,
            speech_pad_sec=speech_pad_sec,
        )

    from meeting_copilot.core.asr_engine import agc_normalize

    def _sources_conflict(s1: Optional[str], s2: Optional[str]) -> bool:
        return (s1 == "mic" and s2 == "system") or (s1 == "system" and s2 == "mic")

    # Step 1: Split continuous raw VAD segments (>=3.0s) on genuine mid-segment speaker turns
    fine_segs: List[Tuple[float, float]] = []
    for st, ed in raw_segments:
        if (ed - st) >= 3.0:
            fine_segs.extend(
                split_segment_on_speaker_change(
                    samples, sr, st, ed, speaker_matcher,
                    change_threshold=0.45,
                    win_sec=1.45,
                    step_sec=0.35,
                    min_sub_sec=1.35,
                )
            )
        else:
            fine_segs.append((st, ed))

    # Step 2: Classify audio_source & compute one embedding per fine segment (RAW un-AGC'd clean track)
    seg_srcs: List[Optional[str]] = []
    seg_embs: List[Optional[np.ndarray]] = []
    for st, ed in fine_segs:
        src = source_classifier(st, ed) if callable(source_classifier) else None
        seg_srcs.append(src)
        if callable(clean_chunk_provider):
            ch = clean_chunk_provider(st, ed, src)
        else:
            ch = samples[max(0, int(st * sr)) : min(len(samples), int(ed * sr))]
        if ch is not None and len(ch) >= int(sr * 0.35):
            emb = speaker_matcher.extract_embedding(ch, sr)
        else:
            emb = None
        seg_embs.append(emb)

    # Far-field merge threshold adaptation: only lowers threshold when adjacent compatible chunks
    # clearly live in a far-field reverberant regime (median < 0.58); near-field stays unchanged.
    eff_same_th = same_speaker_threshold
    eff_short_th = 0.58
    adj_sims: List[float] = []
    for idx in range(1, len(fine_segs)):
        if (
            seg_embs[idx - 1] is not None
            and seg_embs[idx] is not None
            and not _sources_conflict(seg_srcs[idx - 1], seg_srcs[idx])
        ):
            adj_sims.append(float(np.dot(seg_embs[idx - 1], seg_embs[idx])))
    if len(adj_sims) >= 4 and float(np.median(adj_sims)) < 0.58:
        eff_same_th = max(0.48, min(same_speaker_threshold, float(np.percentile(adj_sims, 65))))
        eff_short_th = max(0.42, eff_same_th - 0.08)

    # Step 3 & 4: Speaker-aware merge with forward-affinity check for short fragments
    # Each group: [st, ed, weighted_emb_sum, emb_dur_weight, dominant_src]
    groups: List[List[object]] = []

    def _group_unit_emb(g: List[object]) -> Optional[np.ndarray]:
        v = g[2]
        if v is None:
            return None
        n = float(np.linalg.norm(v))
        return (v / n) if n > 1e-6 else None

    for idx, (st, ed) in enumerate(fine_segs):
        dur = ed - st
        emb = seg_embs[idx]
        src = seg_srcs[idx]

        if not groups:
            groups.append([st, ed, emb * dur if emb is not None else None, dur if emb is not None else 0.0, src])
            continue

        prev_g = groups[-1]
        prev_st = float(prev_g[0])
        prev_ed = float(prev_g[1])
        prev_src = prev_g[4]
        pause = st - prev_ed
        combined_dur = ed - prev_st
        prev_emb = _group_unit_emb(prev_g)

        can_merge = False
        if (not _sources_conflict(prev_src, src)) and pause <= max_pause_sec and combined_dur <= max_chunk_sec:
            if prev_emb is not None and emb is not None:
                sim_prev = float(np.dot(prev_emb, emb))
                if dur < 1.3:
                    # Short fragment: check if next segment is a much better acoustic match
                    prefer_next = False
                    if idx + 1 < len(fine_segs):
                        next_st, _ = fine_segs[idx + 1]
                        next_emb = seg_embs[idx + 1]
                        next_src = seg_srcs[idx + 1]
                        if (not _sources_conflict(src, next_src)) and (next_st - ed) <= max_pause_sec and next_emb is not None:
                            sim_next = float(np.dot(emb, next_emb))
                            if sim_next > sim_prev + 0.06:
                                prefer_next = True
                    if not prefer_next and sim_prev >= eff_short_th:
                        can_merge = True
                else:
                    if sim_prev >= eff_same_th:
                        can_merge = True
            elif dur < 1.0:
                # Very short fragment without reliable embedding: keep with previous ONLY on tiny gap (<=0.35s)
                if pause <= 0.35:
                    can_merge = True

        if can_merge:
            prev_g[1] = ed
            if prev_g[4] is None and src is not None:
                prev_g[4] = src
            elif prev_g[4] != src and src is not None:
                prev_g[4] = "mixed"
            if emb is not None:
                if prev_g[2] is None:
                    prev_g[2] = emb * dur
                    prev_g[3] = dur
                else:
                    prev_g[2] = prev_g[2] + emb * dur
                    prev_g[3] = float(prev_g[3]) + dur
        else:
            groups.append([st, ed, emb * dur if emb is not None else None, dur if emb is not None else 0.0, src])

    # Step 4b: Forward-merge leading short fragments (< 1.3s) into their following group if same speaker
    consolidated: List[List[object]] = []
    i = 0
    while i < len(groups):
        g = groups[i]
        g_dur = float(g[1]) - float(g[0])
        if g_dur < 1.3 and i + 1 < len(groups):
            nxt = groups[i + 1]
            gap = float(nxt[0]) - float(g[1])
            comb = float(nxt[1]) - float(g[0])
            if (not _sources_conflict(g[4], nxt[4])) and gap <= max_pause_sec and comb <= max_chunk_sec:
                e_g = _group_unit_emb(g)
                e_n = _group_unit_emb(nxt)
                allow_fwd = False
                if e_g is not None and e_n is not None:
                    allow_fwd = float(np.dot(e_g, e_n)) >= 0.55
                elif gap <= 0.35:
                    # Do NOT unconditionally forward-merge missing-embedding fragments across >0.35s gaps
                    allow_fwd = True
                if allow_fwd:
                    nxt[0] = g[0]
                    if nxt[4] is None and g[4] is not None:
                        nxt[4] = g[4]
                    elif nxt[4] != g[4] and g[4] is not None:
                        nxt[4] = "mixed"
                    if g[2] is not None:
                        nxt[2] = g[2] if nxt[2] is None else (nxt[2] + g[2])
                        nxt[3] = float(nxt[3]) + float(g[3])
                    i += 1
                    continue
        consolidated.append(g)
        i += 1

    # Step 5: Apply non-overlapping boundary padding
    padded: List[Tuple[float, float]] = []
    prev_boundary = 0.0
    for i, g in enumerate(consolidated):
        st, ed = float(g[0]), float(g[1])
        left_pad = min(speech_pad_sec, max(0.0, (st - prev_boundary) / 2.0))
        new_st = max(0.0, st - left_pad)
        if i + 1 < len(consolidated):
            next_st = float(consolidated[i + 1][0])
            right_pad = min(speech_pad_sec, max(0.0, (next_st - ed) / 2.0))
        else:
            right_pad = min(speech_pad_sec, max(0.0, total_duration - ed))
        new_ed = min(total_duration, ed + right_pad)
        if new_ed > new_st + 0.35:
            padded.append((round(new_st, 3), round(new_ed, 3)))
            prev_boundary = new_ed

    return padded


def _fallback_rms_segments(samples: np.ndarray, sr: int) -> List[Tuple[float, float]]:
    """Legacy RMS energy segmentation fallback if ONNX VAD unavailable."""
    win = int(sr * 0.05)
    n_win = len(samples) // win
    if n_win < 2:
        return []
    framed = samples[: n_win * win].reshape(n_win, win)
    rms_arr = np.sqrt(np.mean(framed ** 2, axis=1))
    noise_floor = float(np.percentile(rms_arr, 15))
    speech_thresh = max(0.0015, noise_floor * 1.55)

    segments = []
    in_sp = False
    st_f = 0
    sil_cnt = 0
    pause_frames = int(0.70 / 0.05)

    for i in range(n_win):
        if rms_arr[i] > speech_thresh:
            if not in_sp:
                in_sp = True
                st_f = max(0, i - 4)
            sil_cnt = 0
        else:
            if in_sp:
                sil_cnt += 1
                dur = (i - st_f) * 0.05
                if sil_cnt >= pause_frames or dur >= 12.0:
                    ed_f = min(n_win, i - sil_cnt + 4)
                    if (ed_f - st_f) * 0.05 >= 0.40:
                        segments.append((st_f * 0.05, ed_f * 0.05))
                    in_sp = False
                    sil_cnt = 0
    if in_sp:
        segments.append((st_f * 0.05, len(samples) / float(sr)))
    return segments
