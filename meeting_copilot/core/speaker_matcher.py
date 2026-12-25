# -*- coding: utf-8 -*-
"""
High-Precision Multimodal Speaker Diarization & Voiceprint Recognition
- Model: 3D-Speaker CAM++ (Chinese 16kHz, 192-dim) via sherpa-onnx
- Features:
  1. Real-time dynamic clustering for multi-speaker meetings ("发言人 1", "发言人 2", ...)
  2. Persistent speaker database (speakers.json) for recognized team members
  3. Seamless binding between acoustic speaker and camera facial avatar
  4. Speaker rename & voiceprint enrollment API
"""

import json
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import numpy as np

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
CAMPPLUS_MODEL_PATH = MODELS_DIR / "campplus_zh.onnx"
_SPEAKERS_DB_LOCK = threading.RLock()


def load_speakers_db(db_path: Path) -> Dict[str, dict]:
    """Loads enrolled speaker voiceprints from speakers.json."""
    with _SPEAKERS_DB_LOCK:
        if not db_path.exists():
            return {}
        try:
            data = json.loads(db_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def save_speakers_db(db_path: Path, data: Dict[str, dict]) -> None:
    """Atomically saves enrolled speaker voiceprints to speakers.json."""
    from meeting_copilot.config import _atomic_write_text
    with _SPEAKERS_DB_LOCK:
        _atomic_write_text(db_path, json.dumps(data, ensure_ascii=False, indent=2))


class SpeakerMatcher:
    """
    Manages acoustic speaker identification and voiceprint clustering.
    Utilizes 3D-Speaker CAM++ 192-dim neural embeddings for high-accuracy
    speaker discrimination across multi-person meeting scenarios.
    """

    def __init__(
        self,
        speakers_db_path: Path,
        cluster_threshold: float = 0.62,
        enrolled_threshold: float = 0.72,
        lazy_model: bool = False,
    ):
        self.speakers_db_path = Path(speakers_db_path)
        self.cluster_threshold = cluster_threshold
        self.enrolled_threshold = enrolled_threshold
        self._lock = threading.RLock()

        self._extractor = None
        self._model_init_attempted = False
        if not lazy_model:
            self._init_model()

        # Session-level clusters:
        # [{"label": "发言人 1", "centroid": np.ndarray(192,), "count": int, "avatar_path": str, "max_dur": float}]
        self.clusters: List[Dict[str, object]] = []

        # Mapping: speaker_label -> avatar_file_path
        self._speaker_avatars: Dict[str, str] = {}
        self._seen_canon_faces: List[str] = []
        self._last_speaker_label: str = "发言人 1"
        self._last_embedding: Optional[np.ndarray] = None
        self._last_voiced_dur: float = 0.0

    def _init_model(self) -> None:
        """Initializes sherpa-onnx CAM++ extractor."""
        self._model_init_attempted = True
        if not CAMPPLUS_MODEL_PATH.exists():
            return
        try:
            import sherpa_onnx
            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(CAMPPLUS_MODEL_PATH.resolve()),
                num_threads=2,
                provider="cpu",
            )
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        except Exception as e:
            print(f"[SpeakerMatcher] CAM++ init failed: {e}")
            self._extractor = None

    def reset_session(self, preserve_avatars: bool = False) -> None:
        """Resets dynamic clusters at the start of a new meeting session (or refinement pass)."""
        with self._lock:
            self.clusters = []
            self._seen_canon_faces = []
            if not preserve_avatars:
                self._speaker_avatars = {}
            else:
                # Only preserve enrolled (non-anonymous) avatars; never carry stale live-session
                # anonymous "发言人 N" bindings into offline refinement passes.
                self._speaker_avatars = {
                    k: v for k, v in self._speaker_avatars.items()
                    if not self._is_anonymous_label(str(k))
                }
            self._last_speaker_label = "发言人 1"
            self._last_embedding = None
            self._last_voiced_dur = 0.0

    @staticmethod
    def _trim_speech_samples(samples: np.ndarray, sr: int = 16000) -> Tuple[np.ndarray, float]:
        """
        Trims leading/trailing silence AND long internal dead-silence gaps (>240ms)
        using an adaptive RMS energy gate (max(0.0045, 0.10 * p90_rms)) while preserving
        40ms voiced padding and applying 5ms Hann fades across internal splice cuts.
        Returns (clean_samples, raw_voiced_dur_sec). Returns (empty, 0.0) on silence/noise floor.
        """
        arr = np.asarray(samples, dtype=np.float32)
        if len(arr) < int(sr * 0.35):
            return np.empty(0, dtype=np.float32), 0.0
        win = max(1, int(sr * 0.02))  # 20ms frame
        n_frames = len(arr) // win
        if n_frames < 2:
            return np.empty(0, dtype=np.float32), 0.0
        framed = arr[: n_frames * win].reshape(n_frames, win)
        frame_rms = np.sqrt(np.mean(framed ** 2, axis=1))
        p90_rms = float(np.percentile(frame_rms, 90))
        if p90_rms < 0.0045:
            return np.empty(0, dtype=np.float32), 0.0

        rms_th = max(0.0045, 0.10 * p90_rms)
        voiced = frame_rms >= rms_th
        voiced_idx = np.where(voiced)[0]
        if len(voiced_idx) == 0:
            return np.empty(0, dtype=np.float32), 0.0

        raw_voiced_dur = float(len(voiced_idx) * win) / float(sr)
        voiced_rms = float(np.mean(frame_rms[voiced_idx]))
        if raw_voiced_dur < 0.45 or voiced_rms < 0.0055:
            return np.empty(0, dtype=np.float32), raw_voiced_dur

        # Keep 2 frames (40ms) padding around voiced frames, and bridge short pauses <= 12 frames (240ms)
        padded = voiced.copy()
        for shift in (-2, -1, 1, 2):
            shifted = np.roll(voiced, shift)
            if shift > 0:
                shifted[:shift] = False
            else:
                shifted[shift:] = False
            padded |= shifted

        # Bridge short silence runs <= 12 frames (240ms) so natural consonant closures stay intact
        inv = ~padded
        diff = np.diff(np.pad(inv.astype(np.int32), (1, 1), "constant"))
        gap_starts = np.where(diff == 1)[0]
        gap_ends = np.where(diff == -1)[0]
        for gs, ge in zip(gap_starts, gap_ends):
            if gs > 0 and ge < n_frames and (ge - gs) <= 12:
                padded[gs:ge] = True

        # Extract contiguous kept runs and apply 5ms half-Hann fade across internal splice boundaries
        p_diff = np.diff(np.pad(padded.astype(np.int32), (1, 1), "constant"))
        run_starts = np.where(p_diff == 1)[0]
        run_ends = np.where(p_diff == -1)[0]
        if len(run_starts) == 0:
            return np.empty(0, dtype=np.float32), 0.0

        fade_len = max(1, int(sr * 0.005))  # 5ms Hann taper
        chunks: List[np.ndarray] = []
        n_runs = len(run_starts)
        for r_i, (rs, re_idx) in enumerate(zip(run_starts, run_ends)):
            seg = arr[int(rs * win) : int(re_idx * win)].copy()
            if len(seg) == 0:
                continue
            fl = min(fade_len, len(seg) // 4)
            if fl >= 2:
                half_hann = (0.5 * (1.0 - np.cos(np.pi * np.arange(fl, dtype=np.float32) / float(fl)))).astype(np.float32)
                if r_i > 0:
                    seg[:fl] *= half_hann
                if r_i < n_runs - 1:
                    seg[-fl:] *= half_hann[::-1]
            chunks.append(seg)

        if not chunks:
            return np.empty(0, dtype=np.float32), 0.0
        kept = chunks[0] if len(chunks) == 1 else np.concatenate(chunks)
        return kept, raw_voiced_dur

    def _extract_embedding_with_dur(self, samples: np.ndarray, sr: int = 16000) -> Tuple[Optional[np.ndarray], float]:
        """
        Extracts 192-dim L2-normalized CAM++ acoustic voiceprint + actual voiced speech duration.
        Requires >= 0.45s of voiced speech above noise floor; applies unified peak normalization.
        """
        with self._lock:
            if self._extractor is None and not self._model_init_attempted:
                self._init_model()
            if self._extractor is None:
                return None, 0.0
        if samples is None or len(samples) < int(sr * 0.45):
            return None, 0.0

        clean_samples, voiced_dur = self._trim_speech_samples(samples, sr)
        if voiced_dur < 0.45 or len(clean_samples) < int(sr * 0.45):
            return None, voiced_dur

        # Unified amplitude normalization so live ASR, offline consolidation, and WAV enrollment match
        pk = float(np.max(np.abs(clean_samples)))
        if pk < 0.005:
            return None, 0.0
        if pk < 0.65:
            clean_samples = np.clip(clean_samples * (0.75 / pk), -0.95, 0.95).astype(np.float32)
        elif pk > 0.95:
            clean_samples = np.clip(clean_samples * (0.90 / pk), -0.95, 0.95).astype(np.float32)

        try:
            with self._lock:
                extractor = self._extractor
                if extractor is None:
                    return None, voiced_dur
                stream = extractor.create_stream()
                stream.accept_waveform(sr, clean_samples)
                stream.input_finished()
                emb = np.array(extractor.compute(stream), dtype=np.float32)
            norm = float(np.linalg.norm(emb))
            if norm > 1e-6:
                return (emb / norm).astype(np.float32), voiced_dur
            return None, voiced_dur
        except Exception as e:
            print(f"[SpeakerMatcher] Extract error: {e}")
            return None, voiced_dur

    def extract_embedding(self, samples: np.ndarray, sr: int = 16000) -> Optional[np.ndarray]:
        """
        Extracts 192-dim L2-normalized CAM++ acoustic voiceprint from 16kHz float32 audio.
        Requires at least 0.45s of voiced speech above noise floor for reliable embedding.
        """
        emb, _ = self._extract_embedding_with_dur(samples, sr)
        return emb

    @staticmethod
    def _score_against_cluster(emb: np.ndarray, cluster: Dict[str, object]) -> float:
        """Scores an embedding against a cluster using 70% centroid + 30% top-2 exemplar bank."""
        cent = cluster.get("centroid")
        if cent is None:
            return -1.0
        v_cent = float(np.dot(emb, cent))
        exems = cluster.get("exemplars")
        if not exems:
            return v_cent
        sims = sorted((float(np.dot(emb, e)) for e in exems), reverse=True)
        v_ex = float(np.mean(sims[:2]))
        return 0.70 * v_cent + 0.30 * v_ex

    @staticmethod
    def _append_exemplar(cluster: Dict[str, object], emb: np.ndarray, sim_to_cent: float) -> None:
        """Maintains up to 5 clean, diverse high-confidence exemplars per speaker cluster."""
        if sim_to_cent < 0.70:
            return
        exems = cluster.setdefault("exemplars", [])
        if not exems:
            exems.append(emb)
            return
        max_dup = max(float(np.dot(emb, e)) for e in exems)
        if len(exems) < 5:
            if max_dup < 0.94:
                exems.append(emb)
        elif sim_to_cent >= 0.78 and max_dup < 0.92:
            # Replace the exemplar least aligned with the current centroid
            cent = cluster["centroid"]
            worst_i = min(range(len(exems)), key=lambda i: float(np.dot(exems[i], cent)))
            if sim_to_cent > float(np.dot(exems[worst_i], cent)):
                exems[worst_i] = emb

    @staticmethod
    def _normalize_source(audio_source: Optional[str]) -> str:
        s = str(audio_source or "").strip().lower()
        return s if s in ("mic", "system", "mixed") else ""

    @staticmethod
    def _dominant_source_from_durs(src_durs: Optional[Dict[str, float]]) -> str:
        """Returns dominant pure source ('mic' or 'system') when >=75% of pure-source duration agrees (ignoring 'mixed')."""
        if not src_durs:
            return ""
        mic_d = float(src_durs.get("mic", 0.0) or 0.0)
        sys_d = float(src_durs.get("system", 0.0) or 0.0)
        tot = mic_d + sys_d
        if tot <= 1e-6:
            return ""
        if mic_d / tot >= 0.75:
            return "mic"
        if sys_d / tot >= 0.75:
            return "system"
        return ""

    @staticmethod
    def _sources_conflict(src_a: str, src_b: str) -> bool:
        return (src_a == "mic" and src_b == "system") or (src_a == "system" and src_b == "mic")

    def _next_anonymous_label(self) -> str:
        """Returns the smallest unused anonymous label '发言人 K' across current clusters."""
        used = {str(c.get("label") or "") for c in self.clusters}
        k = 1
        while f"发言人 {k}" in used:
            k += 1
        return f"发言人 {k}"

    def _register_seen_faces(
        self,
        hint_avatar: Optional[str] = None,
        session_avatars: Optional[List[str]] = None,
    ) -> int:
        """Tracks canonical distinct faces seen in this session (via SFace >= 0.36)."""
        cands: List[str] = []
        if hint_avatar and Path(str(hint_avatar)).exists():
            cands.append(str(hint_avatar))
        if session_avatars:
            for p in session_avatars:
                if p and Path(str(p)).exists():
                    cands.append(str(p))
        for c in self.clusters:
            av = c.get("avatar_path")
            if av and Path(str(av)).exists():
                cands.append(str(av))
        if cands:
            try:
                from meeting_copilot.core.visual_extractor import compare_avatar_faces
            except Exception:
                compare_avatar_faces = None
            for cand in cands:
                matched = False
                for cf in self._seen_canon_faces:
                    if cf == cand:
                        matched = True
                        break
                    if compare_avatar_faces is not None:
                        try:
                            if compare_avatar_faces(cf, cand) >= 0.36:
                                matched = True
                                break
                        except Exception:
                            pass
                if not matched:
                    self._seen_canon_faces.append(cand)
        return len(self._seen_canon_faces)

    @staticmethod
    def _compare_hint_with_enrolled_face(hint_avatar: str, enrolled_info: Dict[str, object]) -> Optional[float]:
        """Compares a camera avatar path with an enrolled speaker using stored face_feature if available, else avatar PNG."""
        try:
            from meeting_copilot.core.visual_extractor import _get_cached_avatar_feature, compare_avatar_faces
            stored_feat = enrolled_info.get("face_feature")
            if stored_feat:
                ref_f = np.asarray(stored_feat, dtype=np.float32).flatten()
                rn = float(np.linalg.norm(ref_f))
                if rn > 1e-6:
                    ref_f /= rn
                    hint_f = _get_cached_avatar_feature(Path(hint_avatar))
                    if hint_f is not None and hint_f.shape == ref_f.shape:
                        return max(0.0, min(1.0, float(np.dot(hint_f, ref_f))))
            enrolled_av = enrolled_info.get("avatar_path")
            if enrolled_av and Path(str(enrolled_av)).exists():
                return compare_avatar_faces(str(hint_avatar), str(enrolled_av))
        except Exception:
            pass
        return None

    def _find_best_enrolled(self, emb: np.ndarray) -> Tuple[Optional[str], float, float, Dict[str, dict]]:
        """Returns (best_name, best_sim, second_sim, db) with L2-normalized refs and optional multi-exemplar scoring."""
        db = load_speakers_db(self.speakers_db_path)
        best_name = None
        best_sim = -1.0
        second_sim = -1.0
        for name, info in db.items():
            if "embedding" not in info:
                continue
            ref = np.array(info["embedding"], dtype=np.float32)
            if ref.shape != emb.shape:
                continue
            rn = float(np.linalg.norm(ref))
            if rn <= 1e-6:
                continue
            ref = ref / rn
            sim = float(np.dot(emb, ref))
            # Support optional multi-exemplar list while remaining 100% compatible with legacy single-embedding schema
            extra_embs = info.get("embeddings")
            if isinstance(extra_embs, list) and extra_embs:
                ex_sims = []
                for ex in extra_embs:
                    ex_arr = np.asarray(ex, dtype=np.float32)
                    if ex_arr.shape == emb.shape:
                        en = float(np.linalg.norm(ex_arr))
                        if en > 1e-6:
                            ex_sims.append(float(np.dot(emb, ex_arr / en)))
                if ex_sims:
                    sim = 0.70 * sim + 0.30 * max(ex_sims)
            if sim > best_sim:
                second_sim = best_sim
                best_sim = sim
                best_name = name
            elif sim > second_sim:
                second_sim = sim
        return best_name, best_sim, second_sim, db

    def peek_speaker(
        self,
        samples: np.ndarray,
        sr: int = 16000,
        hint_avatar: Optional[str] = None,
        audio_source: Optional[str] = None,
    ) -> Tuple[str, float]:
        """
        Strictly read-only speaker lookup for streaming partial previews.
        Does NOT spawn new clusters or mutate centroids / _speaker_avatars / _last_speaker_label.
        When audio clearly diverges from all existing clusters (>= 1.6s voiced),
        previews the next anonymous speaker label ("发言人 K") immediately.
        """
        src_norm = self._normalize_source(audio_source)
        if src_norm == "system":
            hint_avatar = None
        emb, speech_dur = self._extract_embedding_with_dur(samples, sr)
        with self._lock:
            fallback = str(self._last_speaker_label if self.clusters else "发言人 1")
            if emb is None:
                return fallback, 0.50

            best_name, best_enrolled_sim, second_enrolled_sim, db = self._find_best_enrolled(emb)
            eff_enr_th = self.enrolled_threshold + (0.06 if speech_dur < 1.2 else 0.0)
            enr_margin_ok = (second_enrolled_sim < -0.5) or ((best_enrolled_sim - second_enrolled_sim) >= 0.05)
            if best_name and best_enrolled_sim >= eff_enr_th and enr_margin_ok:
                enrolled_info = db.get(best_name, {})
                face_vetoed = False
                if hint_avatar and Path(str(hint_avatar)).exists() and best_enrolled_sim < 0.80:
                    f_sim = self._compare_hint_with_enrolled_face(str(hint_avatar), enrolled_info)
                    if f_sim is not None and f_sim < 0.25:
                        face_vetoed = True
                if not face_vetoed:
                    return best_name, round(best_enrolled_sim, 2)

            if not self.clusters:
                return fallback, 0.50

            best_lbl = fallback
            best_sim = -1.0
            best_raw_sim = -1.0
            second_sim = -1.0
            has_hint = bool(hint_avatar and Path(str(hint_avatar)).exists())
            # Also detect brand-new face on live camera even before cluster 2 has been committed
            hint_differs_existing = False
            if has_hint:
                compared_existing = 0
                diff_existing = 0
                for c in self.clusters:
                    c_av = c.get("avatar_path") or self._speaker_avatars.get(str(c["label"]))
                    if not c_av or not Path(str(c_av)).exists():
                        continue
                    compared_existing += 1
                    if str(c_av) == str(hint_avatar):
                        continue
                    try:
                        from meeting_copilot.core.visual_extractor import compare_avatar_faces
                        if compare_avatar_faces(str(hint_avatar), str(c_av)) < 0.25:
                            diff_existing += 1
                    except Exception:
                        pass
                hint_differs_existing = (compared_existing > 0 and diff_existing == compared_existing)
            allow_face_bias = has_hint and (len(self._seen_canon_faces) >= 2 or hint_differs_existing)
            hint_compared_any = False
            hint_disagrees_all = True
            compat_count = 0
            for c in self.clusters:
                c_dom_src = self._dominant_source_from_durs(c.get("source_durs"))
                if src_norm in ("mic", "system") and self._sources_conflict(src_norm, c_dom_src):
                    continue
                compat_count += 1
                raw_s = self._score_against_cluster(emb, c)
                sim = raw_s
                if allow_face_bias:
                    c_av = c.get("avatar_path") or self._speaker_avatars.get(str(c["label"]))
                    if c_av and Path(str(c_av)).exists():
                        hint_compared_any = True
                        if str(c_av) == str(hint_avatar):
                            if raw_s >= 0.58 and (raw_s >= 0.65 or speech_dur < 1.8):
                                sim += 0.08
                            hint_disagrees_all = False
                        else:
                            try:
                                from meeting_copilot.core.visual_extractor import compare_avatar_faces
                                f_s = compare_avatar_faces(str(hint_avatar), str(c_av))
                                if f_s >= 0.40:
                                    if raw_s >= 0.58 and (raw_s >= 0.65 or speech_dur < 1.8):
                                        sim += 0.08
                                    hint_disagrees_all = False
                                elif f_s < 0.25:
                                    if raw_s < 0.80:
                                        sim -= 0.10
                                else:
                                    hint_disagrees_all = False
                            except Exception:
                                hint_disagrees_all = False
                if sim > best_sim:
                    second_sim = best_sim
                    best_sim = sim
                    best_raw_sim = raw_s
                    best_lbl = str(c["label"])
                elif sim > second_sim:
                    second_sim = sim

            if compat_count == 0:
                if speech_dur >= 1.0:
                    return self._next_anonymous_label(), 0.40
                return fallback, 0.45

            if best_sim >= self.cluster_threshold - 0.04:
                return best_lbl, round(best_sim, 2)

            # When multiple speakers exist and one clearly beats all others, switch to it instead of sticking to fallback
            if compat_count >= 2 and best_lbl != fallback and best_sim >= 0.56 and (best_sim - second_sim) >= 0.08:
                return best_lbl, round(best_sim, 2)

            # Camera confirms a brand-new face distinct from all existing clusters -> preview new speaker fast
            # Guard with raw acoustic similarity < 0.56 so B-roll portraits during same-speaker talk never flash a false switch.
            if allow_face_bias and hint_compared_any and hint_disagrees_all and speech_dur >= 0.90 and best_raw_sim < 0.56:
                return self._next_anonymous_label(), round(max(0.35, best_raw_sim), 2)

            # Strong unmistakable acoustic divergence -> preview next speaker promptly (~1.35s voiced)
            if speech_dur >= 1.35 and best_raw_sim < 0.46:
                return self._next_anonymous_label(), round(max(0.35, best_raw_sim), 2)

            # Moderate divergence -> require >= 1.85s voiced speech so single-speaker inflection never flashes phantom IDs
            if speech_dur >= 1.85 and best_sim < self.cluster_threshold - 0.10:
                return self._next_anonymous_label(), round(max(0.35, best_sim), 2)

            return fallback, round(max(0.45, best_sim), 2)

    def match_or_cluster(
        self,
        samples: np.ndarray,
        sr: int = 16000,
        hint_avatar: Optional[str] = None,
        session_avatars: Optional[List[str]] = None,
        audio_source: Optional[str] = None,
    ) -> Tuple[str, float]:
        """
        Given a speech audio segment:
        1. Compare with enrolled speakers in speakers.json (normalized refs, margin >= 0.05, duration-tightened)
        2. Compare with source-compatible session dynamic clusters (face_adj only when >=2 distinct faces & raw_sim >= 0.58)
        3. Update centroids/exemplars ONLY with strict acoustic margin (never bypassed by face_adj) & >= 1.5s voiced
        4. If genuinely distinct speaker with sufficient voiced speech -> create new cluster.
        """
        src_norm = self._normalize_source(audio_source)
        if src_norm == "system":
            hint_avatar = None
            session_avatars = None

        emb, speech_dur = self._extract_embedding_with_dur(samples, sr)
        with self._lock:
            self._last_embedding = emb
            self._last_voiced_dur = speech_dur
            if emb is None:
                fallback = self._last_speaker_label if self.clusters else "发言人 1"
                return str(fallback), 0.50

            n_seen_faces = self._register_seen_faces(hint_avatar, session_avatars)

            # Step 1: Check enrolled database (normalized, margin-checked, short-clip tightened, face-vetoed)
            best_enrolled_name, best_enrolled_sim, second_enrolled_sim, db = self._find_best_enrolled(emb)
            eff_enr_th = self.enrolled_threshold + (0.06 if speech_dur < 1.2 else 0.0)
            enr_margin_ok = (second_enrolled_sim < -0.5) or ((best_enrolled_sim - second_enrolled_sim) >= 0.05)
            if best_enrolled_name and best_enrolled_sim >= eff_enr_th and enr_margin_ok:
                enrolled_info = db.get(best_enrolled_name, {})
                enrolled_avatar = enrolled_info.get("avatar_path")
                face_vetoed = False
                if (enrolled_info.get("face_feature") or (enrolled_avatar and Path(str(enrolled_avatar)).exists())) and best_enrolled_sim < 0.80:
                    try:
                        if hint_avatar and Path(str(hint_avatar)).exists():
                            f_s = self._compare_hint_with_enrolled_face(str(hint_avatar), enrolled_info)
                            if f_s is not None and f_s < 0.25:
                                face_vetoed = True
                        elif session_avatars:
                            valid_avs = [str(p) for p in session_avatars if p and Path(str(p)).exists()]
                            sims = [self._compare_hint_with_enrolled_face(p, enrolled_info) for p in valid_avs]
                            sims = [s for s in sims if s is not None]
                            if sims and all(s < 0.25 for s in sims):
                                face_vetoed = True
                    except Exception:
                        pass
                # Also respect mic/system isolation if this enrolled speaker already has a conflicting pure source in session
                if not face_vetoed and src_norm in ("mic", "system"):
                    for c in self.clusters:
                        if c["label"] == best_enrolled_name:
                            if self._sources_conflict(src_norm, self._dominant_source_from_durs(c.get("source_durs"))):
                                face_vetoed = True
                            break
                if not face_vetoed:
                    if enrolled_avatar and Path(str(enrolled_avatar)).exists():
                        self._speaker_avatars[best_enrolled_name] = enrolled_avatar
                    elif hint_avatar and Path(str(hint_avatar)).exists() and not self._speaker_avatars.get(best_enrolled_name):
                        self._speaker_avatars[best_enrolled_name] = hint_avatar

                    self._update_session_cluster(best_enrolled_name, emb, speech_dur, audio_source=src_norm)
                    self._last_speaker_label = best_enrolled_name
                    return best_enrolled_name, round(best_enrolled_sim, 2)

            # Step 2: Compare with session dynamic clusters
            if not self.clusters:
                lbl = "发言人 1"
                valid_hint = str(hint_avatar) if (hint_avatar and Path(str(hint_avatar)).exists()) else None
                init_entry: Dict[str, object] = {
                    "label": lbl,
                    "centroid": emb,
                    "exemplars": [emb],
                    "intra_sim_ema": 0.0,
                    "count": 1,
                    "total_dur": speech_dur,
                    "avatar_path": valid_hint,
                    "max_dur": speech_dur,
                    "provisional": (speech_dur < 1.8),
                    "face_durs": ({valid_hint: speech_dur} if valid_hint else {}),
                    "source_durs": ({src_norm: speech_dur} if src_norm else {}),
                }
                self.clusters.append(init_entry)
                if valid_hint:
                    self._speaker_avatars[lbl] = valid_hint
                self._last_speaker_label = lbl
                return lbl, 1.0

            # Stabilize provisional (<1.8s voiced) Cluster 1 seed once a clean >=1.4s same-speaker turn arrives
            if (
                len(self.clusters) == 1
                and bool(self.clusters[0].get("provisional"))
                and str(self.clusters[0].get("label")) not in db
                and speech_dur >= 1.4
            ):
                c0 = self.clusters[0]
                c0_src = self._dominant_source_from_durs(c0.get("source_durs"))
                if not (src_norm in ("mic", "system") and self._sources_conflict(src_norm, c0_src)):
                    sim0 = self._score_against_cluster(emb, c0)
                    c0_av = c0.get("avatar_path") or self._speaker_avatars.get(str(c0["label"]))
                    face_conflict_c0 = False
                    same_face_c0 = False
                    if hint_avatar and c0_av and Path(str(hint_avatar)).exists() and Path(str(c0_av)).exists():
                        if str(hint_avatar) == str(c0_av):
                            same_face_c0 = True
                        else:
                            try:
                                from meeting_copilot.core.visual_extractor import compare_avatar_faces
                                f_c0 = compare_avatar_faces(str(hint_avatar), str(c0_av))
                                if f_c0 < 0.25:
                                    face_conflict_c0 = True
                                elif f_c0 >= 0.40:
                                    same_face_c0 = True
                            except Exception:
                                pass
                    # Guard against hijacking Cluster 1 when a different same-gender speaker speaks 2nd
                    # (typical cross-speaker CAM++ cosine is 0.45..0.56). Require >= 0.58 without face match,
                    # >= 0.54 with same-face confirmation, and ALWAYS duration-blend instead of overwriting.
                    min_prov_sim = 0.54 if same_face_c0 else 0.58
                    if not face_conflict_c0 and sim0 >= min_prov_sim:
                        prev_d0 = float(c0.get("total_dur", 1.0))
                        blended0 = (c0["centroid"] * prev_d0 + emb * speech_dur) / (prev_d0 + speech_dur)
                        n0 = float(np.linalg.norm(blended0))
                        c0["centroid"] = (blended0 / n0).astype(np.float32) if n0 > 1e-6 else emb
                        c0["exemplars"] = [c0["centroid"], emb] if sim0 < 0.92 else [c0["centroid"]]
                        c0["provisional"] = (prev_d0 + speech_dur) < 2.4
                        c0["count"] = int(c0.get("count", 1)) + 1
                        c0["total_dur"] = prev_d0 + speech_dur
                        c0["max_dur"] = max(float(c0.get("max_dur", 0.0)), speech_dur)
                        if src_norm:
                            sd = c0.setdefault("source_durs", {})
                            sd[src_norm] = float(sd.get(src_norm, 0.0)) + speech_dur
                        if hint_avatar and Path(str(hint_avatar)).exists():
                            fd = c0.setdefault("face_durs", {})
                            fd[str(hint_avatar)] = float(fd.get(str(hint_avatar), 0.0)) + speech_dur
                            if not self._speaker_avatars.get(str(c0["label"])) and not self._is_avatar_claimed_by_other(str(c0["label"]), hint_avatar):
                                self._speaker_avatars[str(c0["label"])] = str(hint_avatar)
                                c0["avatar_path"] = str(hint_avatar)
                        self._last_speaker_label = str(c0["label"])
                        return str(c0["label"]), round(max(0.65, sim0), 2)

            # Evaluate all source-compatible clusters
            scored_clusters: List[Tuple[Dict[str, object], float, float, float]] = []
            has_hint = bool(hint_avatar and Path(str(hint_avatar)).exists())
            allow_face_bias = has_hint and (n_seen_faces >= 2)
            hint_compared_any = False
            hint_disagrees_all = True
            for c in self.clusters:
                c_dom_src = self._dominant_source_from_durs(c.get("source_durs"))
                if src_norm in ("mic", "system") and self._sources_conflict(src_norm, c_dom_src):
                    continue
                lbl_c = str(c["label"])
                raw_sim = self._score_against_cluster(emb, c)
                # Multimodal face-lock bonus/penalty ONLY when >= 2 distinct faces exist in session
                face_adj = 0.0
                if allow_face_bias:
                    c_av = c.get("avatar_path") or self._speaker_avatars.get(lbl_c)
                    if c_av and Path(str(c_av)).exists():
                        hint_compared_any = True
                        if str(c_av) == str(hint_avatar):
                            if raw_sim >= 0.58:
                                face_adj = 0.08 if (raw_sim >= 0.65 or speech_dur < 1.8) else 0.02
                            hint_disagrees_all = False
                        else:
                            try:
                                from meeting_copilot.core.visual_extractor import compare_avatar_faces
                                f_s = compare_avatar_faces(str(hint_avatar), str(c_av))
                                if f_s >= 0.40:
                                    if raw_sim >= 0.58:
                                        face_adj = 0.08 if (raw_sim >= 0.65 or speech_dur < 1.8) else 0.02
                                    hint_disagrees_all = False
                                elif f_s < 0.25:
                                    face_adj = -0.10 if raw_sim < 0.72 else 0.0
                                else:
                                    hint_disagrees_all = False
                            except Exception:
                                hint_disagrees_all = False
                # Enrolled speakers in session clusters must clear enrolled_threshold (no continuity hijack)
                if lbl_c in db:
                    eff_sim = raw_sim + min(0.0, face_adj)
                else:
                    continuity_bonus = 0.0
                    if face_adj >= 0.0 and lbl_c == self._last_speaker_label:
                        if speech_dur < 3.0 and raw_sim >= 0.60:
                            continuity_bonus = 0.02
                        elif len(self.clusters) == 1 and int(c.get("count", 1)) <= 2 and float(c.get("total_dur", 0.0)) < 6.0 and raw_sim >= 0.56:
                            continuity_bonus = 0.05
                    eff_sim = raw_sim + continuity_bonus + face_adj
                scored_clusters.append((c, eff_sim, raw_sim, face_adj))

            best_c = None
            best_c_sim = -1.0
            best_raw_sim = -1.0
            second_raw_sim = -1.0
            best_face_adj = 0.0
            if scored_clusters:
                scored_clusters.sort(key=lambda item: item[1], reverse=True)
                best_c, best_c_sim, best_raw_sim, best_face_adj = scored_clusters[0]
                if len(scored_clusters) >= 2:
                    # Exact max raw_sim over all OTHER compatible clusters (fixes tracking bug)
                    second_raw_sim = max(item[2] for item in scored_clusters[1:])

            # Matching existing cluster (enrolled requires enrolled_threshold; anonymous requires cluster_threshold)
            req_thresh = (
                self.enrolled_threshold
                if (best_c is not None and str(best_c["label"]) in db)
                else self.cluster_threshold
            )
            if (
                best_c is not None
                and str(best_c["label"]) not in db
                and int(best_c.get("count", 1)) >= 2
                and speech_dur >= 1.8
            ):
                ema_sim = float(best_c.get("intra_sim_ema", 0.0) or 0.0)
                if ema_sim >= 0.84:
                    if best_face_adj < 0.0:
                        req_thresh = max(req_thresh, min(0.81, ema_sim - 0.10))
                    elif best_raw_sim < (ema_sim - 0.12):
                        req_thresh = max(req_thresh, min(0.80, ema_sim - 0.12))

            if best_c is not None and best_c_sim >= req_thresh:
                lbl = str(best_c["label"])
                is_enrolled_cluster = lbl in db
                # Strict acoustic margin: NEVER let face_adj bypass clear_margin or lower centroid update floor
                clear_margin = (
                    len(scored_clusters) < 2
                    or (best_raw_sim - second_raw_sim) >= 0.04
                )
                can_update_centroid = (
                    speech_dur >= 1.35
                    and not is_enrolled_cluster
                    and clear_margin
                    and best_raw_sim >= 0.62
                )
                if can_update_centroid:
                    prev_dur = float(best_c.get("total_dur", float(best_c.get("count", 1)) * 2.5))
                    w_old = min(prev_dur, 45.0)
                    w_new = min(speech_dur, 12.0 if best_raw_sim >= 0.74 else (5.0 if best_raw_sim >= 0.68 else 3.5))
                    new_c = (best_c["centroid"] * w_old + emb * w_new) / (w_old + w_new)
                    norm = float(np.linalg.norm(new_c))
                    if norm > 1e-6:
                        best_c["centroid"] = new_c / norm
                    best_c["count"] = int(best_c["count"]) + 1
                    best_c["total_dur"] = prev_dur + speech_dur
                    best_c["provisional"] = False
                    prev_ema = float(best_c.get("intra_sim_ema", 0.0) or 0.0)
                    best_c["intra_sim_ema"] = best_raw_sim if prev_ema <= 0.0 else (0.72 * prev_ema + 0.28 * best_raw_sim)
                    self._append_exemplar(best_c, emb, best_raw_sim)
                best_c["max_dur"] = max(float(best_c.get("max_dur", 0.0)), speech_dur)
                if src_norm:
                    sd = best_c.setdefault("source_durs", {})
                    sd[src_norm] = float(sd.get(src_norm, 0.0)) + speech_dur

                # Update face co-occurrence duration on cluster so B-roll opening frames can be superseded by true face
                if hint_avatar and Path(str(hint_avatar)).exists():
                    fd = best_c.setdefault("face_durs", {})
                    fd[str(hint_avatar)] = float(fd.get(str(hint_avatar), 0.0)) + speech_dur
                    cur_av = self._speaker_avatars.get(lbl)
                    if not cur_av:
                        if not self._is_avatar_claimed_by_other(lbl, hint_avatar):
                            self._speaker_avatars[lbl] = str(hint_avatar)
                            best_c["avatar_path"] = str(hint_avatar)
                    elif str(cur_av) != str(hint_avatar):
                        best_f_av, best_f_dur = max(fd.items(), key=lambda x: x[1])
                        cur_f_dur = float(fd.get(str(cur_av), 0.0))
                        if best_f_av == str(hint_avatar) and best_f_dur > (cur_f_dur + 4.0):
                            if not self._is_avatar_claimed_by_other(lbl, hint_avatar):
                                self._speaker_avatars[lbl] = str(hint_avatar)
                                best_c["avatar_path"] = str(hint_avatar)
                self._last_speaker_label = lbl
                return lbl, round(max(0.50, best_raw_sim), 2)

            # Prevent short/noisy fragments from spawning phantom speakers, while letting
            # genuine distinct speakers (clearly divergent voice or confirmed new face) spawn cleanly.
            is_confirmed_new_face = bool(allow_face_bias and hint_compared_any and hint_disagrees_all and best_raw_sim < 0.64)
            best_ema = float(best_c.get("intra_sim_ema", 0.0) or 0.0) if best_c is not None else 0.0
            if best_c is None:
                # First segment from a distinct isolated audio_source (e.g., first remote 'system' speaker)
                min_dur_for_new = 1.0
            elif is_confirmed_new_face:
                min_dur_for_new = 1.15
            elif best_raw_sim < 0.48:
                min_dur_for_new = 1.45
            elif best_raw_sim < 0.56:
                min_dur_for_new = 1.85 if best_ema >= 0.85 else 2.25
            else:
                min_dur_for_new = 2.00 if best_ema >= 0.85 else 2.80

            same_face_guard = bool(
                allow_face_bias
                and best_c is not None
                and best_face_adj >= 0.06
                and speech_dur < 2.2
                and best_raw_sim >= 0.55
            )
            short_borderline_guard = bool(
                not is_confirmed_new_face
                and best_c is not None
                and best_face_adj >= 0.0
                and speech_dur < 2.2
                and best_raw_sim >= 0.54
                and (len(scored_clusters) == 1 or str(best_c["label"]) == self._last_speaker_label)
            )
            weak_seed_guard = bool(
                not is_confirmed_new_face
                and best_c is not None
                and len(self.clusters) == 1
                and float(best_c.get("total_dur", 0.0)) < 3.0
                and best_raw_sim >= (0.50 if best_face_adj >= 0.06 else 0.54)
                and speech_dur < 2.5
            )
            if speech_dur < min_dur_for_new or same_face_guard or short_borderline_guard or weak_seed_guard:
                lbl = str(best_c["label"]) if best_c is not None else self._last_speaker_label
                if best_raw_sim >= 0.50 or best_c is None:
                    self._last_speaker_label = lbl
                return lbl, round(max(0.45, best_raw_sim), 2)

            # Step 3: Genuinely new speaker (speech_dur >= min_dur_for_new and best_c_sim < req_thresh)
            new_label = self._next_anonymous_label()
            valid_hint = str(hint_avatar) if (hint_avatar and Path(str(hint_avatar)).exists()) else None
            safe_av = valid_hint if (valid_hint and not self._is_avatar_claimed_by_other(new_label, valid_hint)) else None
            new_entry: Dict[str, object] = {
                "label": new_label,
                "centroid": emb,
                "exemplars": [emb],
                "intra_sim_ema": 0.0,
                "count": 1,
                "total_dur": speech_dur,
                "avatar_path": safe_av,
                "max_dur": speech_dur,
                "provisional": False,
                "face_durs": ({valid_hint: speech_dur} if valid_hint else {}),
                "source_durs": ({src_norm: speech_dur} if src_norm else {}),
            }
            if safe_av and not self._speaker_avatars.get(new_label):
                self._speaker_avatars[new_label] = safe_av
            self.clusters.append(new_entry)
            self._last_speaker_label = new_label
            return new_label, round(max(0.35, best_raw_sim), 2)

    def _update_session_cluster(
        self,
        label: str,
        emb: np.ndarray,
        voiced_dur: float = 2.5,
        audio_source: str = "",
    ) -> None:
        """Finds or creates session cluster for an enrolled speaker (preserving exemplars and source_durs)."""
        with self._lock:
            for c in self.clusters:
                if c["label"] == label:
                    if voiced_dur >= 1.5:
                        prev_dur = float(c.get("total_dur", float(c.get("count", 1)) * 2.5))
                        sim_c = float(np.dot(emb, c["centroid"]))
                        w_old = min(prev_dur, 30.0)
                        w_new = min(voiced_dur, 12.0)
                        new_c = (c["centroid"] * w_old + emb * w_new) / (w_old + w_new)
                        norm = float(np.linalg.norm(new_c))
                        if norm > 1e-6:
                            new_c /= norm
                        c["centroid"] = new_c
                        c["count"] = int(c["count"]) + 1
                        c["total_dur"] = prev_dur + voiced_dur
                        self._append_exemplar(c, emb, sim_c)
                    if audio_source:
                        sd = c.setdefault("source_durs", {})
                        sd[audio_source] = float(sd.get(audio_source, 0.0)) + voiced_dur
                    c["max_dur"] = max(float(c.get("max_dur", 0.0)), voiced_dur)
                    return

            init_centroid = emb
            init_dur = voiced_dur
            init_exems = [emb]
            db = load_speakers_db(self.speakers_db_path)
            if label in db and "embedding" in db[label]:
                ref = np.array(db[label]["embedding"], dtype=np.float32)
                rn = float(np.linalg.norm(ref))
                if ref.shape == emb.shape and rn > 1e-6:
                    ref = ref / rn
                    blended = ref * 15.0 + emb * min(voiced_dur, 12.0)
                    norm = float(np.linalg.norm(blended))
                    if norm > 1e-6:
                        init_centroid = (blended / norm).astype(np.float32)
                        init_dur = 15.0 + voiced_dur
                        init_exems = [ref, emb] if float(np.dot(ref, emb)) < 0.94 else [ref]

            self.clusters.append({
                "label": label,
                "centroid": init_centroid,
                "exemplars": init_exems,
                "count": 1,
                "total_dur": init_dur,
                "avatar_path": self._speaker_avatars.get(label),
                "max_dur": voiced_dur,
                "provisional": False,
                "face_durs": {},
                "source_durs": ({audio_source: voiced_dur} if audio_source else {}),
            })

    def _is_avatar_claimed_by_other(self, speaker_label: str, avatar_path: Optional[str]) -> bool:
        """Returns True if avatar_path (or an SFace-matching face >= 0.38) is already claimed by another speaker."""
        if not avatar_path or not Path(str(avatar_path)).exists():
            return True
        import os
        norm_cand = os.path.normcase(os.path.abspath(str(avatar_path)))
        for spk_k, spk_av in self._speaker_avatars.items():
            if spk_k == speaker_label or not spk_av or not Path(str(spk_av)).exists():
                continue
            if os.path.normcase(os.path.abspath(str(spk_av))) == norm_cand:
                return True
            try:
                from meeting_copilot.core.visual_extractor import compare_avatar_faces
                if compare_avatar_faces(str(spk_av), str(avatar_path)) >= 0.38:
                    return True
            except Exception:
                pass
        return False

    def bind_speaker_avatar(self, speaker_label: str, avatar_path: str) -> None:
        """Associates a cropped face avatar with a speaker label."""
        if speaker_label and avatar_path:
            with self._lock:
                self._speaker_avatars[speaker_label] = avatar_path
                for c in self.clusters:
                    if c["label"] == speaker_label:
                        c["avatar_path"] = avatar_path
                        break

    def get_avatar(self, speaker_label: str) -> Optional[str]:
        """Returns the bound avatar path for a speaker."""
        with self._lock:
            return self._speaker_avatars.get(speaker_label)

    @staticmethod
    def sanitize_filename(name: str) -> str:
        import re
        s = re.sub(r'[\\/*?:"<>|]', "", name).strip()
        return s or "speaker"

    def save_avatar_to_library(self, name: str, src_path: str) -> str:
        """Copies or formats avatar photo into persistent SPEAKERS_PHOTOS_DIR."""
        if not src_path or not Path(src_path).exists():
            return src_path or ""
        try:
            from meeting_copilot.config import SPEAKERS_PHOTOS_DIR
            SPEAKERS_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            safe_name = self.sanitize_filename(name)
            dst_path = SPEAKERS_PHOTOS_DIR / f"{safe_name}.png"
            from PIL import Image, ImageDraw
            src = Path(src_path)
            try:
                if src.resolve() == dst_path.resolve():
                    return str(dst_path)
            except Exception:
                pass
            with Image.open(src) as im:
                im = im.convert("RGBA")
                w, h = im.size
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                crop = im.crop((left, top, left + side, top + side))
                crop = crop.resize((128, 128), Image.Resampling.LANCZOS)
                mask = Image.new("L", (128, 128), 0)
                draw = ImageDraw.Draw(mask)
                draw.ellipse((0, 0, 128, 128), fill=255)
                result = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
                result.paste(crop, (0, 0), mask=mask)
                result.save(str(dst_path), "PNG")
                return str(dst_path)
        except Exception as e:
            print(f"[SpeakerMatcher] Save avatar to library error: {e}")
            return str(src_path)

    def enroll_speaker(
        self,
        name: str,
        embedding: np.ndarray,
        avatar_path: Optional[str] = None,
        source_session: Optional[str] = None,
    ) -> None:
        """Saves speaker voiceprint and persistent photo into speakers.json database for future recognition."""
        with self._lock:
            db = load_speakers_db(self.speakers_db_path)
            norm = float(np.linalg.norm(embedding))
            if norm > 1e-6:
                embedding = embedding / norm

            av = avatar_path or self._speaker_avatars.get(name)
            if not av and name in db:
                av = db[name].get("avatar_path")

            if av and Path(av).exists():
                av = self.save_avatar_to_library(name, av)
                self._speaker_avatars[name] = av

            face_feat = None
            if av and Path(av).exists():
                try:
                    from meeting_copilot.core.visual_extractor import extract_face_feature_from_image
                    face_feat = extract_face_feature_from_image(Path(av))
                except Exception:
                    face_feat = None

            import datetime
            prev = db.get(name) if isinstance(db.get(name), dict) else None
            final_emb = embedding.astype(np.float32)
            sample_count = 1
            exemplar_list: List[List[float]] = [[float(x) for x in final_emb]]

            if prev and "embedding" in prev:
                prev_emb = np.asarray(prev["embedding"], dtype=np.float32)
                pn = float(np.linalg.norm(prev_emb))
                if prev_emb.shape == final_emb.shape and pn > 1e-6:
                    prev_emb = prev_emb / pn
                    sim_prev = float(np.dot(prev_emb, final_emb))
                    if sim_prev >= 0.55:
                        prev_cnt = min(max(1, int(prev.get("sample_count", 1) or 1)), 8)
                        blended = (prev_emb * float(prev_cnt) + final_emb) / float(prev_cnt + 1)
                        bn = float(np.linalg.norm(blended))
                        if bn > 1e-6:
                            final_emb = (blended / bn).astype(np.float32)
                        sample_count = prev_cnt + 1
                        # Maintain up to 4 diverse normalized exemplars (backward-compatible optional field)
                        kept_ex: List[np.ndarray] = []
                        raw_prev_ex = prev.get("embeddings")
                        if isinstance(raw_prev_ex, list) and raw_prev_ex:
                            for ex in raw_prev_ex:
                                ea = np.asarray(ex, dtype=np.float32)
                                en = float(np.linalg.norm(ea))
                                if ea.shape == final_emb.shape and en > 1e-6:
                                    kept_ex.append((ea / en).astype(np.float32))
                        else:
                            kept_ex.append(prev_emb)
                        max_dup = max((float(np.dot(embedding, e)) for e in kept_ex), default=-1.0)
                        if max_dup < 0.94:
                            if len(kept_ex) < 4:
                                kept_ex.append(embedding.astype(np.float32))
                            else:
                                worst_i = min(range(len(kept_ex)), key=lambda idx: float(np.dot(kept_ex[idx], final_emb)))
                                if float(np.dot(embedding, final_emb)) > float(np.dot(kept_ex[worst_i], final_emb)):
                                    kept_ex[worst_i] = embedding.astype(np.float32)
                        exemplar_list = [[float(x) for x in e] for e in kept_ex]

            db[name] = {
                "name": name,
                "embedding": [float(x) for x in final_emb],
                "embeddings": exemplar_list,
                "sample_count": sample_count,
                "avatar_path": av,
                "face_feature": face_feat,
                "enrolled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "source_session": source_session or "",
            }
            save_speakers_db(self.speakers_db_path, db)

    def list_enrolled_speakers(self) -> List[Dict[str, object]]:
        db = load_speakers_db(self.speakers_db_path)
        res = []
        for name, info in db.items():
            res.append({
                "name": name,
                "avatar_path": info.get("avatar_path"),
                "enrolled_at": info.get("enrolled_at", ""),
                "has_embedding": bool(info.get("embedding")),
                "has_face": bool(info.get("face_feature")),
                "source_session": info.get("source_session", ""),
            })
        return res

    def get_enrolled_speaker(self, name: str) -> Optional[Dict[str, object]]:
        db = load_speakers_db(self.speakers_db_path)
        return db.get(name)

    def delete_enrolled_speaker(self, name: str) -> bool:
        with self._lock:
            db = load_speakers_db(self.speakers_db_path)
            if name in db:
                info = db.pop(name)
                av = info.get("avatar_path")
                if av and Path(av).exists() and "speakers_photos" in av:
                    try:
                        av_res = Path(av).resolve()
                        still_used = any(
                            v.get("avatar_path") and Path(str(v["avatar_path"])).resolve() == av_res
                            for v in db.values()
                        )
                        if not still_used:
                            Path(av).unlink(missing_ok=True)
                    except Exception:
                        pass
                save_speakers_db(self.speakers_db_path, db)
                self._speaker_avatars.pop(name, None)
                return True
        return False

    def update_enrolled_speaker(
        self,
        old_name: str,
        new_name: str,
        new_avatar_path: Optional[str] = None,
    ) -> bool:
        with self._lock:
            db = load_speakers_db(self.speakers_db_path)
            if old_name not in db:
                return False
            data = db.pop(old_name)
            new_name = new_name.strip() or old_name
            data["name"] = new_name
            if new_avatar_path and Path(new_avatar_path).exists():
                saved_av = self.save_avatar_to_library(new_name, new_avatar_path)
                data["avatar_path"] = saved_av
                try:
                    from meeting_copilot.core.visual_extractor import extract_face_feature_from_image
                    data["face_feature"] = extract_face_feature_from_image(Path(saved_av))
                except Exception:
                    pass
            elif old_name != new_name and data.get("avatar_path"):
                saved_av = self.save_avatar_to_library(new_name, data["avatar_path"])
                data["avatar_path"] = saved_av

            db[new_name] = data
            save_speakers_db(self.speakers_db_path, db)
            if old_name in self._speaker_avatars:
                av = self._speaker_avatars.pop(old_name)
                self._speaker_avatars[new_name] = data.get("avatar_path") or av
            return True

    @staticmethod
    def _load_wav_mono(wav_path: Optional[Path]) -> Tuple[Optional[np.ndarray], int]:
        if not wav_path or not Path(wav_path).exists():
            return None, 16000
        p = Path(wav_path)
        try:
            import wave
            with wave.open(str(p), "rb") as wf:
                if wf.getsampwidth() != 2 or wf.getcomptype() != "NONE":
                    raise ValueError("non-16bit-pcm wav")
                wav_sr = wf.getframerate() or 16000
                n_ch = wf.getnchannels() or 1
                raw = wf.readframes(wf.getnframes())
                s = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if n_ch > 1:
                    usable = len(s) - (len(s) % n_ch)
                    s = s[:usable].reshape(-1, n_ch).mean(axis=1)
                return s, wav_sr
        except Exception:
            pass

        # Fallback via ffmpeg for compressed formats (.mp3, .m4a, .aac, .flac, etc.)
        try:
            import subprocess
            from meeting_copilot.core.recorder import get_ffmpeg_path
            no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            res = subprocess.run(
                [
                    get_ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(p.resolve()),
                    "-ar", "16000", "-ac", "1", "-f", "s16le", "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
                creationflags=no_win,
            )
            if res.returncode == 0 and res.stdout:
                usable = len(res.stdout) - (len(res.stdout) % 2)
                if usable > 0:
                    s = np.frombuffer(res.stdout[:usable], dtype=np.int16).astype(np.float32) / 32768.0
                    return s, 16000
        except Exception:
            pass
        return None, 16000

    def enroll_speaker_from_wav(
        self,
        wav_path: Path,
        segments: List[Dict[str, object]],
        target_speaker: str,
        new_name: str,
        avatar_path: Optional[str] = None,
        source_session: Optional[str] = None,
    ) -> bool:
        """Extracts a voiceprint from historical WAV segments on disk and enrolls into speakers.json."""
        wav_samples, wav_sr = self._load_wav_mono(wav_path)
        if wav_samples is None or len(wav_samples) == 0:
            return False

        matching: List[Tuple[float, float, float]] = []
        cand_avatar = avatar_path
        for seg in segments or []:
            if str(seg.get("speaker") or "") != target_speaker:
                continue
            st = float(seg.get("start", 0.0) or 0.0)
            ed = float(seg.get("end", st) or st)
            dur = max(0.0, ed - st)
            if not cand_avatar and seg.get("avatar_path"):
                av = str(seg.get("avatar_path"))
                if Path(av).exists():
                    cand_avatar = av
            if dur >= 0.4:
                matching.append((dur, st, ed))

        matching.sort(key=lambda x: x[0], reverse=True)
        embs: List[Tuple[float, np.ndarray]] = []
        for dur, st, ed in matching[:8]:
            i0 = max(0, int(st * wav_sr))
            i1 = min(len(wav_samples), int(ed * wav_sr))
            chunk = wav_samples[i0:i1]
            if len(chunk) >= int(wav_sr * 0.45):
                emb, v_dur = self._extract_embedding_with_dur(chunk, wav_sr)
                if emb is not None and v_dur >= 0.55:
                    embs.append((v_dur, emb))
            if len(embs) >= 5:
                break

        if not embs:
            return False

        # Medoid consistency filter: reject mis-diarized outlier segments before averaging
        if len(embs) >= 3:
            mean_sims = [
                float(np.mean([float(np.dot(embs[a][1], embs[b][1])) for b in range(len(embs)) if b != a]))
                for a in range(len(embs))
            ]
            medoid_idx = int(np.argmax(mean_sims))
            medoid_emb = embs[medoid_idx][1]
            inliers = [(d, e) for d, e in embs if float(np.dot(e, medoid_emb)) >= 0.55]
            if inliers:
                embs = inliers

        weighted = np.sum([e * d for d, e in embs], axis=0)
        norm = float(np.linalg.norm(weighted))
        if norm <= 1e-6:
            return False
        centroid = (weighted / norm).astype(np.float32)
        self.enroll_speaker(new_name, centroid, cand_avatar, source_session=source_session)
        return True

    def rename_speaker(
        self,
        old_label: str,
        new_name: str,
        wav_path: Optional[Path] = None,
        segments: Optional[List[Dict[str, object]]] = None,
        custom_avatar_path: Optional[str] = None,
        source_session: Optional[str] = None,
    ) -> bool:
        """
        Renames a speaker and enrolls their voiceprint & photo into speakers.json
        (falling back to historical WAV voiceprint extraction if session clusters were cleared).
        """
        new_name = (new_name or "").strip()
        if not new_name:
            return False

        with self._lock:
            target_cluster = None
            for c in self.clusters:
                if c["label"] == old_label:
                    c["label"] = new_name
                    target_cluster = c
                    break

            av = custom_avatar_path or self._speaker_avatars.pop(old_label, None)
            if av:
                self._speaker_avatars[new_name] = av

            if target_cluster is not None:
                self.enroll_speaker(new_name, target_cluster["centroid"], av, source_session=source_session)
                return True

        # Fallback 1: historical session WAV extraction for past recordings
        if wav_path and segments:
            if self.enroll_speaker_from_wav(Path(wav_path), segments, old_label, new_name, av, source_session=source_session):
                return True

        # Fallback 2: renaming an already-enrolled speaker key in speakers.json
        with self._lock:
            db = load_speakers_db(self.speakers_db_path)
            if old_label in db and "embedding" in db[old_label]:
                entry = dict(db.pop(old_label))
                entry["name"] = new_name
                if av:
                    entry["avatar_path"] = self.save_avatar_to_library(new_name, av)
                db[new_name] = entry
                save_speakers_db(self.speakers_db_path, db)
                return True
        return False

    @staticmethod
    def _is_anonymous_label(label: str) -> bool:
        return label.startswith("发言人") or label == "本地用户"

    @staticmethod
    def _solve_optimal_face_assignment(
        spk_face_durs: Dict[str, Dict[str, float]],
        min_dur: float = 1.2,
    ) -> Dict[str, str]:
        """
        Solves exact maximum-weight 1-to-1 bipartite matching between speakers and face avatars
        using total on-camera co-occurrence duration W[speaker, face].
        """
        from itertools import permutations
        spks = sorted(spk_face_durs.keys())
        faces = sorted({f for d in spk_face_durs.values() for f in d.keys()})
        if not spks or not faces:
            return {}
        if len(spks) <= 7 and len(faces) <= 7:
            best_map: Dict[str, str] = {}
            best_w = -1.0
            if len(spks) <= len(faces):
                for perm in permutations(faces, len(spks)):
                    w = sum(spk_face_durs[s].get(f, 0.0) for s, f in zip(spks, perm))
                    if w > best_w:
                        best_w = w
                        best_map = {s: f for s, f in zip(spks, perm) if spk_face_durs[s].get(f, 0.0) >= min_dur}
            else:
                for perm in permutations(spks, len(faces)):
                    w = sum(spk_face_durs[s].get(f, 0.0) for s, f in zip(perm, faces))
                    if w > best_w:
                        best_w = w
                        best_map = {s: f for s, f in zip(perm, faces) if spk_face_durs[s].get(f, 0.0) >= min_dur}
            return best_map
        # Greedy fallback for > 7 speakers
        pairs = [
            (w, s, f)
            for s, fd in spk_face_durs.items()
            for f, w in fd.items()
            if w >= min_dur
        ]
        pairs.sort(reverse=True)
        used_s, used_f = set(), set()
        out: Dict[str, str] = {}
        for _w, s, f in pairs:
            if s not in used_s and f not in used_f:
                out[s] = f
                used_s.add(s)
                used_f.add(f)
        return out

    def _run_global_av_clustering(
        self,
        transcripts: List[Dict[str, object]],
        seg_embs: List[Optional[np.ndarray]],
        seg_faces: List[Optional[str]],
        seg_voiced_durs: Optional[List[float]] = None,
    ) -> Optional[Dict[str, str]]:
        """
        Global Audio-Visual Average-Linkage Agglomerative Clustering (with min-pairwise chaining guard
        & multi-speaker nearest-neighbor adaptive acoustic floor) + Post-Cluster Cohesion-Guarded
        Centroid Merge + 3-iteration Leave-One-Out Exemplar-Bank EM Re-attribution.
        - Single-face safety: when <= 1 canonical face exists in session, face is non-discriminative
          and ZERO face boost/merge/EM bonus is applied.
        - Strict dominant-source mic <-> system isolation (ignoring 'mixed' bleed segments).
        Returns an optimal 1-to-1 speaker->avatar binding dict if face timeline hints were available.
        """
        anon_idx = [
            i for i, seg in enumerate(transcripts)
            if self._is_anonymous_label(str(seg.get("speaker") or "发言人 1"))
        ]
        if len(anon_idx) < 3:
            return None

        # Canonicalize face paths via SFace >= 0.36 so distinct PNGs of the same person share one face key
        from meeting_copilot.core.visual_extractor import compare_avatar_faces
        canon_faces: List[str] = []
        seg_canon_face: Dict[int, Optional[str]] = {}
        for i in anon_idx:
            fp = seg_faces[i]
            if not fp or not Path(str(fp)).exists():
                seg_canon_face[i] = None
                continue
            matched_cf = None
            for cf in canon_faces:
                if cf == fp or compare_avatar_faces(cf, fp) >= 0.36:
                    matched_cf = cf
                    break
            if matched_cf is None:
                canon_faces.append(str(fp))
                matched_cf = str(fp)
            seg_canon_face[i] = matched_cf

        # CRITICAL: Only treat camera faces as discriminative when >= 2 distinct SUBSTANTIAL faces exist
        # (a 1-segment / <1.5s glitch face must never activate multi-face penalties, unless it's backed by a real turn >=1.2s).
        face_seg_stats: Dict[str, Tuple[int, float]] = {}
        for i in anon_idx:
            cf = seg_canon_face.get(i)
            if cf:
                d_i = max(0.2, float(transcripts[i].get("end", 0.0) or 0.0) - float(transcripts[i].get("start", 0.0) or 0.0))
                cnt_f, dur_f = face_seg_stats.get(cf, (0, 0.0))
                face_seg_stats[cf] = (cnt_f + 1, dur_f + d_i)
        substantial_faces = [cf for cf, (cnt_f, dur_f) in face_seg_stats.items() if cnt_f >= 2 or dur_f >= 1.4]
        has_multi_faces = (len(substantial_faces) >= 2)

        def _wall_dur(i: int) -> float:
            return max(0.2, float(transcripts[i].get("end", 0.0) or 0.0) - float(transcripts[i].get("start", 0.0) or 0.0))

        def _dur(i: int) -> float:
            if seg_voiced_durs is not None and i < len(seg_voiced_durs) and seg_voiced_durs[i] > 0.0:
                return float(seg_voiced_durs[i])
            return _wall_dur(i)

        def _seg_src(seg_i: int) -> str:
            return self._normalize_source(transcripts[seg_i].get("audio_source"))

        core_idx = [i for i in anon_idx if seg_embs[i] is not None and _dur(i) >= 1.2]
        if len(core_idx) <= 1:
            core_idx = [i for i in anon_idx if seg_embs[i] is not None and _dur(i) >= 0.8]
        if len(core_idx) <= 1:
            core_idx = [i for i in anon_idx if seg_embs[i] is not None]
        if len(core_idx) <= 1:
            return None

        # 1. Pairwise pure voice cosine similarity matrix on core segments
        m_core = len(core_idx)
        V = np.zeros((m_core, m_core), dtype=np.float32)
        for a in range(m_core):
            ea = seg_embs[core_idx[a]]
            V[a, a] = 1.0
            for b in range(a + 1, m_core):
                eb = seg_embs[core_idx[b]]
                s = float(np.dot(ea, eb))
                V[a, b] = V[b, a] = s

        # 2. Adaptive acoustic-floor threshold (robust for BOTH 2-speaker and 3-5+ speaker rooms!)
        compat_upper = [
            V[a, b]
            for a in range(m_core)
            for b in range(a + 1, m_core)
            if not self._sources_conflict(_seg_src(core_idx[a]), _seg_src(core_idx[b]))
        ]
        p85 = float(np.percentile(compat_upper, 85)) if compat_upper else 0.75
        p35 = float(np.percentile(compat_upper, 35)) if compat_upper else 0.75
        p20 = float(np.percentile(compat_upper, 20)) if compat_upper else 0.75
        base_th = 0.62
        if p85 >= 0.88 and (p85 - p20) >= 0.10:
            base_th = min(0.83, max(0.66, 0.55 * p85 + 0.45 * p20))

        # Nearest-neighbor intra-speaker cohesion estimator: works even when K=3..6 speakers
        # push within-speaker pair fraction below 15% (where global p85 falls into cross-speaker pairs).
        med_nn = 0.75
        is_far_field = False
        if m_core >= 4:
            nn_sims = []
            for a in range(m_core):
                sa = _seg_src(core_idx[a])
                cands = [
                    V[a, b] for b in range(m_core)
                    if b != a and not self._sources_conflict(sa, _seg_src(core_idx[b]))
                ]
                if cands:
                    nn_sims.append(max(cands))
            if len(nn_sims) >= 4:
                med_nn = float(np.median(nn_sims))
                # Use p35 so a single opposite-gender speaker in a multi-person room doesn't drag the floor down,
                # while still requiring clear bimodal spread (med_nn - p35 >= 0.10) so 1-speaker rooms never split.
                if med_nn >= 0.84 and (med_nn - p35) >= 0.10:
                    nn_th = min(0.83, max(0.66, 0.55 * med_nn + 0.45 * p35))
                    base_th = max(base_th, nn_th)
                elif med_nn < 0.64:
                    # Far-field reverberant room regime (empirically separated from near-field >= 0.77 by >0.13):
                    # adapt threshold downward smoothly without affecting near-field multi-speaker precision.
                    is_far_field = True
                    far_th = 0.72 * med_nn + 0.28 * max(p35, med_nn - 0.16)
                    base_th = max(0.45, min(0.58, far_th))

        if has_multi_faces:
            same_f_sims, diff_f_sims = [], []
            for a in range(m_core):
                fa = seg_canon_face.get(core_idx[a])
                if not fa:
                    continue
                for b in range(a + 1, m_core):
                    fb = seg_canon_face.get(core_idx[b])
                    if not fb:
                        continue
                    if self._sources_conflict(_seg_src(core_idx[a]), _seg_src(core_idx[b])):
                        continue
                    if fa == fb:
                        same_f_sims.append(V[a, b])
                    else:
                        diff_f_sims.append(V[a, b])
            if len(same_f_sims) >= 2 and len(diff_f_sims) >= 2:
                med_same = float(np.median(same_f_sims))
                med_diff = float(np.median(diff_f_sims))
                if med_same >= 0.82 and (med_same - med_diff) >= 0.10:
                    vis_th = 0.50 * med_same + 0.50 * med_diff
                    base_th = max(base_th, min(0.84, vis_th))

        # 3. Audio-Visual Affinity Matrix A (strict mic/system isolation + multi-face-only acoustic-floored boost)
        A = V.copy()
        for a in range(m_core):
            sa = _seg_src(core_idx[a])
            fa = seg_canon_face.get(core_idx[a])
            for b in range(a + 1, m_core):
                sb = _seg_src(core_idx[b])
                if self._sources_conflict(sa, sb):
                    A[a, b] = A[b, a] = -1.0
                    continue
                if not has_multi_faces:
                    continue
                fb = seg_canon_face.get(core_idx[b])
                if not fa or not fb:
                    continue
                v = float(V[a, b])
                if fa == fb:
                    # Never boost acoustically distinct voices (< 0.58) even when face matches
                    if v >= 0.58:
                        A[a, b] = A[b, a] = min(1.0, v + 0.08)
                elif v < 0.84:
                    A[a, b] = A[b, a] = v - 0.08

        def _cl_dom_source(members: List[int]) -> str:
            sd: Dict[str, float] = {}
            for k in members:
                sk = _seg_src(core_idx[k])
                if sk:
                    sd[sk] = sd.get(sk, 0.0) + _dur(core_idx[k])
            return self._dominant_source_from_durs(sd)

        # 4. Average-Linkage Agglomerative Clustering on A with Min-Pairwise Chaining Guard (O(M^2) incremental)
        clusters: List[List[int]] = [[i] for i in range(m_core)]
        if m_core > 1:
            sum_a = A.astype(np.float64, copy=True)
            sum_v = V.astype(np.float64, copy=True)
            min_v_mat = V.astype(np.float64, copy=True)
            cl_sizes = [1] * m_core
            cl_sdurs: List[Dict[str, float]] = []
            for k in range(m_core):
                sk = _seg_src(core_idx[k])
                cl_sdurs.append({sk: _dur(core_idx[k])} if sk else {})
            cl_srcs: List[str] = [self._dominant_source_from_durs(sd) for sd in cl_sdurs]
            active_ids: List[int] = list(range(m_core))

            while len(active_ids) > 1:
                best_pair = None
                best_score = -999.0
                n_act = len(active_ids)
                for p in range(n_act):
                    ci = active_ids[p]
                    si = cl_sizes[ci]
                    src_i = cl_srcs[ci]
                    row_a = sum_a[ci]
                    row_v = sum_v[ci]
                    row_mv = min_v_mat[ci]
                    for q in range(p + 1, n_act):
                        cj = active_ids[q]
                        if self._sources_conflict(src_i, cl_srcs[cj]):
                            continue
                        denom = float(si * cl_sizes[cj])
                        avg_sim = float(row_a[cj]) / denom
                        if avg_sim < base_th or avg_sim <= best_score:
                            continue
                        # Guard against agglomerative chaining across acoustically distant speakers
                        if float(row_mv[cj]) < (base_th - 0.14):
                            continue
                        if si >= 2 and cl_sizes[cj] >= 2:
                            if (float(row_v[cj]) / denom) < (base_th - 0.04):
                                continue
                        best_score = avg_sim
                        best_pair = (p, q, ci, cj)
                if best_pair is None:
                    break
                _, q_idx, ci, cj = best_pair
                clusters[ci].extend(clusters[cj])
                clusters[cj] = []
                cl_sizes[ci] += cl_sizes[cj]
                for sk, dv in cl_sdurs[cj].items():
                    cl_sdurs[ci][sk] = cl_sdurs[ci].get(sk, 0.0) + dv
                cl_srcs[ci] = self._dominant_source_from_durs(cl_sdurs[ci])
                # Incremental O(M) matrix update for merged cluster ci
                sum_a[ci, :] += sum_a[cj, :]
                sum_a[:, ci] = sum_a[ci, :]
                sum_v[ci, :] += sum_v[cj, :]
                sum_v[:, ci] = sum_v[ci, :]
                merged_mv = np.minimum(min_v_mat[ci, :], min_v_mat[cj, :])
                min_v_mat[ci, :] = merged_mv
                min_v_mat[:, ci] = merged_mv
                active_ids.pop(q_idx)

            clusters = [clusters[ci] for ci in active_ids]

        # 5. Post-agglomerative Centroid Merge & Micro-cluster Absorption (with cohesion-gap & single-face guards)
        def _cl_centroid(members: List[int]) -> np.ndarray:
            vec = np.sum([seg_embs[core_idx[k]] * _dur(core_idx[k]) for k in members], axis=0)
            nrm = float(np.linalg.norm(vec))
            return (vec / nrm).astype(np.float32) if nrm > 1e-6 else seg_embs[core_idx[members[0]]]

        def _cl_dom_face(members: List[int]) -> Optional[str]:
            if not has_multi_faces:
                return None
            fd: Dict[str, float] = {}
            for k in members:
                cf = seg_canon_face.get(core_idx[k])
                if cf:
                    fd[cf] = fd.get(cf, 0.0) + _dur(core_idx[k])
            if not fd:
                return None
            bf, bd = max(fd.items(), key=lambda x: x[1])
            return bf if bd / sum(fd.values()) >= 0.60 else None

        def _cl_mean_intra(members: List[int], cent: np.ndarray) -> float:
            if len(members) < 2:
                return 0.0
            return float(np.mean([float(np.dot(seg_embs[core_idx[k]], cent)) for k in members]))

        merged_any = True
        while merged_any and len(clusters) > 1:
            merged_any = False
            cents = [_cl_centroid(cl) for cl in clusters]
            dom_fs = [_cl_dom_face(cl) for cl in clusters]
            dom_srcs = [_cl_dom_source(cl) for cl in clusters]
            intras = [_cl_mean_intra(cl, cents[idx]) for idx, cl in enumerate(clusters)]
            durs = [sum(_dur(core_idx[k]) for k in cl) for cl in clusters]
            best_pair = None
            best_priority = -999.0
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    if self._sources_conflict(dom_srcs[i], dom_srcs[j]):
                        continue
                    csim = float(np.dot(cents[i], cents[j]))
                    fi, fj = dom_fs[i], dom_fs[j]
                    same_face = (has_multi_faces and fi is not None and fj is not None and fi == fj)
                    diff_face = (has_multi_faces and fi is not None and fj is not None and fi != fj)
                    min_d = min(durs[i], durs[j])
                    min_cnt = min(len(clusters[i]), len(clusters[j]))
                    # Cohesion-gap guard: if BOTH clusters have >=2 segs and each is much tighter
                    # internally than their cross-centroid similarity, never collapse distinct speakers!
                    cohesion_veto = (
                        len(clusters[i]) >= 2
                        and len(clusters[j]) >= 2
                        and (min(intras[i], intras[j]) - csim) >= 0.07
                    )
                    should_merge = False
                    face_floor = min(0.58, base_th - 0.04) if is_far_field else 0.58
                    if same_face:
                        # Even with >=2 distinct faces in session, NEVER force-merge below acoustic floor
                        if csim >= face_floor and not cohesion_veto:
                            other_diff = [
                                max(float(np.dot(cents[i], cents[k])), float(np.dot(cents[j], cents[k])))
                                for k in range(len(clusters))
                                if k not in (i, j) and dom_fs[k] is not None and dom_fs[k] != fi
                            ]
                            if not other_diff or max(other_diff) < min(0.82, csim + 0.05):
                                should_merge = True
                    elif diff_face:
                        if csim >= 0.87 and not cohesion_veto:
                            should_merge = True
                    else:
                        if min_cnt == 1 and min_d <= 8.0:
                            single_idx = i if len(clusters[i]) == 1 else j
                            other_sims = [
                                float(np.dot(cents[single_idx], cents[k]))
                                for k in range(len(clusters))
                                if k not in (i, j) and not self._sources_conflict(dom_srcs[single_idx], dom_srcs[k])
                            ]
                            second_s = max(other_sims) if other_sims else -1.0
                            if is_far_field:
                                req_single = max(0.39, base_th - 0.10) if min_d <= 3.0 else max(0.45, base_th - 0.04)
                            else:
                                req_single = max(0.50, base_th - 0.18) if min_d <= 3.0 else max(0.58, base_th - 0.10)
                            req_margin = 0.04 if min_d <= 3.0 else 0.06
                            if csim >= req_single and (not other_sims or (csim - second_s) >= req_margin):
                                should_merge = True
                        elif csim >= (max(0.50, base_th + 0.03) if is_far_field else max(0.68, base_th + 0.02)) and not cohesion_veto:
                            should_merge = True
                    cand_priority = csim + (0.15 if same_face else 0.0)
                    if should_merge and cand_priority > best_priority:
                        best_priority = cand_priority
                        best_pair = (i, j)
            if best_pair is not None:
                i, j = best_pair
                clusters[i] = clusters[i] + clusters[j]
                clusters.pop(j)
                merged_any = True

        # 6. Assign non-core (<1.2s voiced) segments + 3-iter Leave-One-Out Exemplar-Bank EM Re-attribution
        labels: Dict[int, int] = {i: -1 for i in anon_idx}
        for cid, members in enumerate(clusters):
            for k in members:
                labels[core_idx[k]] = cid

        def _build_models(exclude_seg: int = -1):
            c_items: Dict[int, List[Tuple[float, np.ndarray]]] = {}
            c_fdurs: Dict[str, Dict[str, float]] = {}
            c_sdurs: Dict[int, Dict[str, float]] = {}
            for i in anon_idx:
                cid = labels[i]
                if cid < 0 or i == exclude_seg:
                    continue
                d = _dur(i)
                if seg_embs[i] is not None:
                    c_items.setdefault(cid, []).append((d, seg_embs[i]))
                cf = seg_canon_face.get(i)
                if cf:
                    ckey = str(cid)
                    c_fdurs.setdefault(ckey, {})[cf] = c_fdurs.get(ckey, {}).get(cf, 0.0) + d
                sk = _seg_src(i)
                if sk:
                    c_sdurs.setdefault(cid, {})[sk] = c_sdurs.get(cid, {}).get(sk, 0.0) + d
            centroids: Dict[int, np.ndarray] = {}
            exemplars: Dict[int, List[np.ndarray]] = {}
            dom_srcs: Dict[int, str] = {}
            for cid, items in c_items.items():
                long_it = [(d, e) for d, e in items if d >= 1.2] or items
                vec = np.sum([e * d for d, e in long_it], axis=0)
                nrm = float(np.linalg.norm(vec))
                if nrm > 1e-6:
                    cent = (vec / nrm).astype(np.float32)
                    centroids[cid] = cent
                    ranked = sorted(long_it, key=lambda x: float(np.dot(x[1], cent)) + 0.02 * min(x[0], 10.0), reverse=True)
                    exemplars[cid] = [e for _, e in ranked[:5]]
                dom_srcs[cid] = self._dominant_source_from_durs(c_sdurs.get(cid))
            return centroids, exemplars, c_fdurs, dom_srcs

        for _em in range(3):
            base_cents, base_exems, c_fdurs, base_dom_srcs = _build_models()
            f_bind = self._solve_optimal_face_assignment(c_fdurs, min_dur=1.2) if has_multi_faces else {}
            # Pre-index per-cluster members so leave-one-out only recomputes cur_c (O(N) instead of O(N^2))
            c_members: Dict[int, List[int]] = {}
            for j in anon_idx:
                cid_j = labels[j]
                if cid_j >= 0 and seg_embs[j] is not None:
                    c_members.setdefault(cid_j, []).append(j)

            def _loo_cluster_model(cid_target: int, exclude_idx: int):
                items = [(_dur(j), seg_embs[j]) for j in c_members.get(cid_target, []) if j != exclude_idx]
                if not items:
                    return None, None, ""
                sd: Dict[str, float] = {}
                for j in c_members.get(cid_target, []):
                    if j == exclude_idx:
                        continue
                    sk = _seg_src(j)
                    if sk:
                        sd[sk] = sd.get(sk, 0.0) + _dur(j)
                long_it = [(d, e) for d, e in items if d >= 1.2] or items
                vec = np.sum([e * d for d, e in long_it], axis=0)
                nrm = float(np.linalg.norm(vec))
                cent = (vec / nrm).astype(np.float32) if nrm > 1e-6 else None
                ex = None
                if cent is not None:
                    ranked = sorted(long_it, key=lambda x: float(np.dot(x[1], cent)) + 0.02 * min(x[0], 10.0), reverse=True)
                    ex = [e for _, e in ranked[:5]]
                return cent, ex, self._dominant_source_from_durs(sd)

            def _refresh_cluster(cid_target: int) -> None:
                if cid_target < 0:
                    return
                cent, ex, dom_s = _loo_cluster_model(cid_target, -1)
                if cent is None:
                    base_cents.pop(cid_target, None)
                    base_exems.pop(cid_target, None)
                    base_dom_srcs.pop(cid_target, None)
                else:
                    base_cents[cid_target] = cent
                    base_exems[cid_target] = ex or [cent]
                    base_dom_srcs[cid_target] = dom_s

            def _move_seg(seg_i: int, old_c: int, new_c: int) -> None:
                labels[seg_i] = new_c
                if old_c >= 0 and seg_i in c_members.get(old_c, ()):
                    c_members[old_c].remove(seg_i)
                    _refresh_cluster(old_c)
                if new_c >= 0:
                    c_members.setdefault(new_c, []).append(seg_i)
                    _refresh_cluster(new_c)

            changed = False
            for i in anon_idx:
                emb = seg_embs[i]
                if emb is None:
                    continue
                cur_c = labels[i]
                cur_others = len(c_members.get(cur_c, ())) - (1 if cur_c >= 0 and i in c_members.get(cur_c, ()) else 0)
                is_singleton_orphan = (cur_c >= 0 and cur_others == 0)
                if cur_c >= 0:
                    loo_cent, loo_ex, loo_src = _loo_cluster_model(cur_c, i)
                    cents = dict(base_cents)
                    exems = dict(base_exems)
                    cid_dom_srcs = dict(base_dom_srcs)
                    if loo_cent is None:
                        cents.pop(cur_c, None)
                        exems.pop(cur_c, None)
                        cid_dom_srcs.pop(cur_c, None)
                    else:
                        cents[cur_c] = loo_cent
                        exems[cur_c] = loo_ex or [loo_cent]
                        cid_dom_srcs[cur_c] = loo_src
                else:
                    cents, exems, cid_dom_srcs = base_cents, base_exems, base_dom_srcs
                if not cents:
                    continue
                best_c = cur_c
                best_sc = -999.0
                best_v_cent = -999.0
                cur_sc = -999.0
                cur_v_cent = -999.0
                cf = seg_canon_face.get(i)
                seg_s_src = _seg_src(i)
                for cid, cent in cents.items():
                    if seg_s_src in ("mic", "system") and self._sources_conflict(seg_s_src, cid_dom_srcs.get(cid, "")):
                        continue
                    v_cent = float(np.dot(emb, cent))
                    ex_list = exems.get(cid) or [cent]
                    ex_sims = sorted((float(np.dot(emb, e)) for e in ex_list), reverse=True)
                    v_ex = float(np.mean(ex_sims[:2]))
                    v_score = 0.70 * v_cent + 0.30 * v_ex
                    f_bonus = 0.0
                    if has_multi_faces:
                        bound_f = f_bind.get(str(cid))
                        if cf and bound_f:
                            if bound_f == cf and v_cent >= 0.58:
                                f_bonus = 0.06 if v_cent < 0.86 else 0.02
                            elif bound_f != cf and v_cent < 0.84:
                                f_bonus = -0.05
                    tot = v_score + f_bonus
                    if cid == cur_c:
                        cur_sc = tot
                        cur_v_cent = v_cent
                    if tot > best_sc:
                        best_sc = tot
                        best_c = cid
                        best_v_cent = v_cent
                if best_c < 0:
                    continue
                # Orphan singleton cluster: absorb into another compatible cluster if matching
                if is_singleton_orphan:
                    tgt_diff_face = bool(has_multi_faces and cf and f_bind.get(str(best_c)) and f_bind.get(str(best_c)) != cf)
                    if is_far_field:
                        orphan_th = max(0.38, base_th - 0.10) if _dur(i) <= 3.0 else max(0.44, base_th - 0.04)
                    else:
                        orphan_th = max(0.50, base_th - 0.18) if _dur(i) <= 3.0 else max(0.60, base_th - 0.08)
                    if not tgt_diff_face and best_sc >= orphan_th:
                        _move_seg(i, cur_c, best_c)
                        changed = True
                    continue
                if has_multi_faces:
                    cur_matches_face = bool(cf and cur_c >= 0 and f_bind.get(str(cur_c)) == cf and cur_v_cent >= 0.55)
                    tgt_diff_face = bool(cf and best_c >= 0 and f_bind.get(str(best_c)) and f_bind.get(str(best_c)) != cf)
                    if cur_matches_face and tgt_diff_face and best_v_cent < 0.82:
                        continue
                if cur_c < 0:
                    # Non-core segment (<1.2s voiced): if it has >=0.85s voiced speech and unmistakably
                    # diverges from every existing cluster, keep it as its own cluster
                    # rather than forcing an opposite-voice turn into an unrelated speaker.
                    new_cl_floor = min(0.36, max(0.24, base_th - 0.18)) if is_far_field else 0.36
                    if _dur(i) >= 0.85 and best_v_cent < new_cl_floor:
                        new_cid = max((c_val for c_val in labels.values() if c_val >= 0), default=-1) + 1
                        _move_seg(i, cur_c, new_cid)
                        changed = True
                    else:
                        _move_seg(i, cur_c, best_c)
                        changed = True
                elif best_c != cur_c and (best_sc - cur_sc) >= 0.03:
                    _move_seg(i, cur_c, best_c)
                    changed = True
            if not changed:
                break

        # Assign any segments without embeddings to nearest source-compatible assigned neighbor
        _, _, _, final_dom_srcs = _build_models()
        for i in anon_idx:
            if labels[i] < 0:
                seg_s_src = _seg_src(i)
                for require_src_match in (True, False):
                    found = False
                    for offset in range(1, len(transcripts)):
                        for cand_idx in (i - offset, i + offset):
                            if cand_idx in labels and labels[cand_idx] >= 0:
                                cand_cid = labels[cand_idx]
                                if require_src_match and seg_s_src in ("mic", "system") and self._sources_conflict(seg_s_src, final_dom_srcs.get(cand_cid, "")):
                                    continue
                                labels[i] = cand_cid
                                found = True
                                break
                        if found:
                            break
                    if found:
                        break
                if labels[i] < 0:
                    labels[i] = 0

        # Apply sequential anonymous speaker labels in chronological appearance order
        cid_to_lbl: Dict[int, str] = {}
        nxt = 1
        for i in anon_idx:
            c = labels[i]
            if c not in cid_to_lbl:
                cid_to_lbl[c] = f"发言人 {nxt}"
                nxt += 1
            transcripts[i]["speaker"] = cid_to_lbl[c]

        # Compute optimal 1-to-1 speaker->avatar binding across all anonymous speakers
        spk_fdurs: Dict[str, Dict[str, float]] = {}
        for i in anon_idx:
            cf = seg_canon_face.get(i)
            if cf:
                sp = str(transcripts[i]["speaker"])
                spk_fdurs.setdefault(sp, {})[cf] = spk_fdurs.get(sp, {}).get(cf, 0.0) + _dur(i)
        return self._solve_optimal_face_assignment(spk_fdurs, min_dur=1.2)

    def consolidate_transcripts(
        self,
        transcripts: List[Dict[str, object]],
        wav_path: Optional[Path] = None,
        face_timeline: Optional[List[Dict[str, object]]] = None,
    ) -> List[Dict[str, object]]:
        """
        Global multi-speaker comparison & unification across a meeting session:
        1. Runs Global Audio-Visual Average-Linkage Clustering + Multi-Speaker Adaptive Acoustic Floor +
           Exemplar-Bank EM Re-attribution + Optimal 1-to-1 Bipartite Speaker-Face Binding.
        2. Re-matches anonymous clusters to enrolled speakers, enforces mic<->system isolation everywhere,
           and unifies each speaker's avatar cleanly.
        """
        if not transcripts:
            return transcripts

        from meeting_copilot.core.visual_extractor import (
            compare_avatar_faces,
            dominant_face_from_timeline,
        )

        # Only decode WAV file from disk if any segment lacks a cached embedding
        wav_samples = None
        wav_sr = 16000
        if wav_path and Path(wav_path).exists() and any(seg.get("_emb") is None for seg in transcripts):
            wav_samples, wav_sr = self._load_wav_mono(Path(wav_path))

        # Gather per-segment embeddings, voiced durations & timestamp-aligned face hints
        seg_embs: List[Optional[np.ndarray]] = []
        seg_voiced_durs: List[float] = []
        seg_faces: List[Optional[str]] = []
        spk_embs: Dict[str, List[Tuple[float, np.ndarray]]] = {}
        spk_high_embs: Dict[str, List[Tuple[float, np.ndarray]]] = {}
        spk_avatars: Dict[str, str] = {}
        spk_max_dur: Dict[str, float] = {}

        with self._lock:
            session_avatars_copy = dict(self._speaker_avatars)
            clusters_copy = [dict(c) for c in self.clusters]

        for seg in transcripts:
            spk = str(seg.get("speaker") or "发言人 1")
            st = float(seg.get("start", 0.0) or 0.0)
            ed = float(seg.get("end", st) or st)
            dur = max(0.2, ed - st)
            conf = float(seg.get("confidence", 1.0) or 1.0)
            spk_max_dur[spk] = max(spk_max_dur.get(spk, 0.0), dur)

            is_remote_sys = (self._normalize_source(seg.get("audio_source")) == "system")
            f_hint = None if is_remote_sys else seg.get("_face_hint")
            if not is_remote_sys and not f_hint and face_timeline:
                f_hint = dominant_face_from_timeline(face_timeline, st, ed)
            seg_faces.append(str(f_hint) if (f_hint and Path(str(f_hint)).exists()) else None)

            av = None if is_remote_sys else (seg.get("avatar_path") or session_avatars_copy.get(spk))
            if av and Path(str(av)).exists() and spk not in spk_avatars:
                spk_avatars[spk] = str(av)

            emb = seg.get("_emb")
            v_dur = float(seg.get("_voiced_dur") or 0.0)
            if emb is None and wav_samples is not None:
                i0 = max(0, int(st * wav_sr))
                i1 = min(len(wav_samples), int(ed * wav_sr))
                chunk = wav_samples[i0:i1]
                if len(chunk) >= int(wav_sr * 0.45):
                    emb, v_dur = self._extract_embedding_with_dur(chunk, wav_sr)
            elif emb is not None and v_dur <= 0.0:
                v_dur = dur
            seg_embs.append(emb)
            seg_voiced_durs.append(v_dur)
            if emb is not None:
                eff_d = v_dur if v_dur > 0.0 else dur
                spk_embs.setdefault(spk, []).append((eff_d, emb))
                if conf >= 0.58:
                    spk_high_embs.setdefault(spk, []).append((eff_d, emb))

        # Run Global Audio-Visual Clustering on anonymous segments (order-independent, adaptive acoustic floor)
        av_face_bindings = self._run_global_av_clustering(
            transcripts, seg_embs, seg_faces, seg_voiced_durs=seg_voiced_durs
        )
        global_av_ran = (av_face_bindings is not None)
        if global_av_ran:
            # ALWAYS clear stale pre-clustering anonymous avatar hints (even when av_face_bindings == {})
            for sp_k in list(spk_avatars.keys()):
                if self._is_anonymous_label(sp_k):
                    spk_avatars.pop(sp_k, None)
            for sp_k in list(session_avatars_copy.keys()):
                if self._is_anonymous_label(sp_k):
                    session_avatars_copy.pop(sp_k, None)
            for sp_k, av_v in (av_face_bindings or {}).items():
                if av_v and Path(str(av_v)).exists():
                    spk_avatars[sp_k] = str(av_v)
                    session_avatars_copy[sp_k] = str(av_v)

        def _compute_centroids(
            segs: List[Dict[str, object]],
            prefer_high_conf: bool = True,
        ) -> Dict[str, np.ndarray]:
            c_embs: Dict[str, List[Tuple[float, np.ndarray]]] = {}
            c_high: Dict[str, List[Tuple[float, np.ndarray]]] = {}
            for i_seg, seg_item in enumerate(segs):
                e_vec = seg_embs[i_seg]
                if e_vec is None:
                    continue
                sp = str(seg_item.get("speaker") or "发言人 1")
                d = seg_voiced_durs[i_seg] if seg_voiced_durs[i_seg] > 0.0 else max(0.2, float(seg_item.get("end", 0.0) or 0.0) - float(seg_item.get("start", 0.0) or 0.0))
                cf = float(seg_item.get("confidence", 1.0) or 1.0)
                c_embs.setdefault(sp, []).append((d, e_vec))
                if cf >= 0.58:
                    c_high.setdefault(sp, []).append((d, e_vec))

            out: Dict[str, np.ndarray] = {}
            for c in clusters_copy:
                lbl = str(c["label"])
                # Do NOT leak stale pre-clustering anonymous clusters after global AV clustering renumbered them
                if global_av_ran and self._is_anonymous_label(lbl):
                    continue
                if c.get("centroid") is not None:
                    out[lbl] = np.array(c["centroid"], dtype=np.float32)
                if c.get("avatar_path") and Path(str(c["avatar_path"])).exists() and lbl not in spk_avatars:
                    spk_avatars[lbl] = str(c["avatar_path"])

            for sp, items in c_embs.items():
                src_items = (c_high.get(sp) or items) if prefer_high_conf else items
                long_items = [e * d for d, e in src_items if d >= 1.2]
                vec = np.sum(long_items, axis=0) if long_items else np.sum([e * d for d, e in src_items], axis=0)
                norm = float(np.linalg.norm(vec))
                if norm > 1e-6:
                    out[sp] = (vec / norm).astype(np.float32)
            return out

        spk_centroids = _compute_centroids(transcripts, prefer_high_conf=True)

        # Re-match anonymous post-clustering speaker centroids against enrolled speakers.json
        # so an enrolled speaker whose segments missed online matching unifies cleanly at enrolled_threshold.
        enrolled_db = load_speakers_db(self.speakers_db_path)
        if enrolled_db:
            spk_src_map_pre: Dict[str, str] = {}
            for sp_k in list(spk_centroids.keys()):
                sd_tmp: Dict[str, float] = {}
                for idx_s, seg_s in enumerate(transcripts):
                    if str(seg_s.get("speaker") or "发言人 1") == sp_k:
                        src_s = self._normalize_source(seg_s.get("audio_source"))
                        if src_s:
                            d_s = seg_voiced_durs[idx_s] if seg_voiced_durs[idx_s] > 0.0 else max(0.2, float(seg_s.get("end", 0.0) or 0.0) - float(seg_s.get("start", 0.0) or 0.0))
                            sd_tmp[src_s] = sd_tmp.get(src_s, 0.0) + d_s
                spk_src_map_pre[sp_k] = self._dominant_source_from_durs(sd_tmp)

            enr_relabel: Dict[str, str] = {}
            for sp_k, cent in spk_centroids.items():
                if not self._is_anonymous_label(sp_k):
                    continue
                b_name, b_sim, s_sim, _ = self._find_best_enrolled(cent)
                if not b_name or b_sim < self.enrolled_threshold:
                    continue
                if s_sim > -0.5 and (b_sim - s_sim) < 0.05:
                    continue
                # Respect source conflict with existing enrolled cluster
                if b_name in spk_src_map_pre and self._sources_conflict(spk_src_map_pre.get(sp_k, ""), spk_src_map_pre.get(b_name, "")):
                    continue
                # Respect face-veto
                av_anon = spk_avatars.get(sp_k)
                if av_anon and Path(av_anon).exists() and b_sim < 0.80:
                    f_s = self._compare_hint_with_enrolled_face(av_anon, enrolled_db.get(b_name, {}))
                    if f_s is not None and f_s < 0.25:
                        continue
                enr_relabel[sp_k] = b_name
                enr_av = enrolled_db.get(b_name, {}).get("avatar_path")
                if enr_av and Path(str(enr_av)).exists():
                    spk_avatars[b_name] = str(enr_av)
                elif av_anon and b_name not in spk_avatars:
                    spk_avatars[b_name] = av_anon
            if enr_relabel:
                for seg_s in transcripts:
                    sp_old = str(seg_s.get("speaker") or "发言人 1")
                    if sp_old in enr_relabel:
                        seg_s["speaker"] = enr_relabel[sp_old]
                spk_centroids = _compute_centroids(transcripts, prefer_high_conf=True)

        # Iterative EM re-attribution BEFORE cluster merging (only needed when global AV clustering did not run)
        if (not global_av_ran) and len(spk_centroids) >= 2:
            for _em_iter in range(2):
                changed = False
                for idx, seg in enumerate(transcripts):
                    emb = seg_embs[idx]
                    if emb is None:
                        continue
                    cur_s = str(seg.get("speaker") or "发言人 1")
                    if not self._is_anonymous_label(cur_s):
                        continue
                    seg_src_i = self._normalize_source(seg.get("audio_source"))
                    dur = max(0.2, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
                    conf = float(seg.get("confidence", 1.0) or 1.0)
                    other_pairs = [
                        (
                            max(0.2, float(transcripts[j].get("end", 0.0) or 0.0) - float(transcripts[j].get("start", 0.0) or 0.0)),
                            seg_embs[j],
                        )
                        for j in range(len(transcripts))
                        if j != idx and seg_embs[j] is not None and str(transcripts[j].get("speaker") or "发言人 1") == cur_s
                    ]
                    other_dur = sum(d_j for d_j, _ in other_pairs)
                    if other_pairs and other_dur >= 2.0 and other_dur >= dur * 0.5:
                        loo_vec = np.sum([e_j * d_j for d_j, e_j in other_pairs], axis=0)
                        loo_norm = float(np.linalg.norm(loo_vec))
                        cur_c = (loo_vec / loo_norm).astype(np.float32) if loo_norm > 1e-6 else spk_centroids.get(cur_s)
                    else:
                        cur_c = spk_centroids.get(cur_s)
                    cur_sim = float(np.dot(emb, cur_c)) if cur_c is not None else -1.0
                    best_s = cur_s
                    best_sim = cur_sim
                    for cand_s, cand_c in spk_centroids.items():
                        if cand_s == cur_s:
                            continue
                        if seg_src_i in ("mic", "system"):
                            c_sd: Dict[str, float] = {}
                            for j_s, sj in enumerate(transcripts):
                                if j_s != idx and str(sj.get("speaker") or "发言人 1") == cand_s:
                                    sn = self._normalize_source(sj.get("audio_source"))
                                    if sn:
                                        c_sd[sn] = c_sd.get(sn, 0.0) + max(0.2, float(sj.get("end", 0.0) or 0.0) - float(sj.get("start", 0.0) or 0.0))
                            if self._sources_conflict(seg_src_i, self._dominant_source_from_durs(c_sd)):
                                continue
                        s_val = float(np.dot(emb, cand_c))
                        if s_val > best_sim:
                            best_sim = s_val
                            best_s = cand_s
                    if best_s != cur_s:
                        should_move = False
                        if conf < 0.58 and best_sim >= 0.45 and (best_sim - cur_sim) >= 0.03:
                            should_move = True
                        elif dur < 3.0 and best_sim >= 0.52 and (best_sim - cur_sim) >= 0.06:
                            should_move = True
                        elif best_sim >= 0.58 and (best_sim - cur_sim) >= 0.12:
                            should_move = True
                        if should_move:
                            seg["speaker"] = best_s
                            changed = True
                if not changed:
                    break
                spk_centroids = _compute_centroids(transcripts, prefer_high_conf=False)

        # Compute pre-merge speaking durations and substantial-segment counts per speaker
        pre_merge_durs: Dict[str, float] = {}
        pre_merge_long_cnt: Dict[str, int] = {}
        for idx_s, seg in enumerate(transcripts):
            sp = str(seg.get("speaker") or "发言人 1")
            d = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
            vd = seg_voiced_durs[idx_s] if seg_voiced_durs[idx_s] > 0.0 else d
            pre_merge_durs[sp] = pre_merge_durs.get(sp, 0.0) + d
            if vd >= 1.2:
                pre_merge_long_cnt[sp] = pre_merge_long_cnt.get(sp, 0) + 1

        # Order speakers by first appearance
        ordered_speakers: List[str] = []
        for seg in transcripts:
            s = str(seg.get("speaker") or "发言人 1")
            if s not in ordered_speakers:
                ordered_speakers.append(s)

        def _resolve(name: str) -> str:
            seen = set()
            while label_map.get(name, name) != name and name not in seen:
                seen.add(name)
                name = label_map[name]
            return name

        # Precompute dominant audio_source per speaker (ignoring 'mixed' so bleed never disables mic<->system isolation)
        spk_pure_src: Dict[str, str] = {}
        for sp_k in ordered_speakers:
            sd_k: Dict[str, float] = {}
            for seg in transcripts:
                if str(seg.get("speaker") or "发言人 1") == sp_k:
                    sn = self._normalize_source(seg.get("audio_source"))
                    if sn:
                        d_k = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
                        sd_k[sn] = sd_k.get(sn, 0.0) + d_k
            dom_src_k = self._dominant_source_from_durs(sd_k)
            if dom_src_k:
                spk_pure_src[sp_k] = dom_src_k

        # Pairwise comparison & merging of same-person clusters (preserving enrolled names)
        label_map: Dict[str, str] = {s: s for s in ordered_speakers}
        for i, s_later in enumerate(ordered_speakers):
            cur_later = _resolve(s_later)
            for j in range(i):
                cur_earlier = _resolve(ordered_speakers[j])
                if cur_earlier == cur_later:
                    continue

                # Never merge two distinct enrolled human names
                if (not self._is_anonymous_label(cur_earlier)) and (not self._is_anonymous_label(cur_later)):
                    continue
                # Strict dominant-source mic vs system isolation
                if self._sources_conflict(spk_pure_src.get(cur_earlier, ""), spk_pure_src.get(cur_later, "")):
                    continue
                # When global AV clustering already separated anonymous speakers adaptively,
                # do not let legacy fixed-threshold pairwise merge collapse them back together
                if global_av_ran and self._is_anonymous_label(cur_earlier) and self._is_anonymous_label(cur_later):
                    continue

                c1 = spk_centroids.get(cur_earlier)
                c2 = spk_centroids.get(cur_later)
                voice_sim = float(np.dot(c1, c2)) if (c1 is not None and c2 is not None) else 0.0
                av1 = spk_avatars.get(cur_earlier)
                av2 = spk_avatars.get(cur_later)
                face_sim = 0.0
                if av1 and av2 and av1 != av2 and Path(av1).exists() and Path(av2).exists():
                    try:
                        face_sim = compare_avatar_faces(av1, av2)
                    except Exception:
                        face_sim = 0.0

                has_two_distinct_faces = bool(
                    av1 and av2 and av1 != av2 and Path(av1).exists() and Path(av2).exists()
                )
                face_veto_merge = has_two_distinct_faces and face_sim < 0.25
                dur_earlier = pre_merge_durs.get(cur_earlier, 0.0)
                dur_later = pre_merge_durs.get(cur_later, 0.0)
                min_dur = min(dur_earlier, dur_later) if (dur_earlier > 0 and dur_later > 0) else 5.0
                # Use enrolled_threshold (0.72) when merging an anonymous cluster into an enrolled speaker
                involves_enrolled = (not self._is_anonymous_label(cur_earlier)) or (not self._is_anonymous_label(cur_later))
                merge_th = self.enrolled_threshold if involves_enrolled else (0.76 if min_dur < 8.0 else 0.78)
                if (not involves_enrolled) and min_dur >= 8.0 and c1 is not None and c2 is not None:
                    intra_1 = [
                        float(np.dot(seg_embs[k], c1))
                        for k, seg_k in enumerate(transcripts)
                        if seg_embs[k] is not None and _resolve(str(seg_k.get("speaker") or "")) == cur_earlier
                    ]
                    intra_2 = [
                        float(np.dot(seg_embs[k], c2))
                        for k, seg_k in enumerate(transcripts)
                        if seg_embs[k] is not None and _resolve(str(seg_k.get("speaker") or "")) == cur_later
                    ]
                    if len(intra_1) >= 2 and len(intra_2) >= 2:
                        m1 = float(np.mean(intra_1))
                        m2 = float(np.mean(intra_2))
                        min_intra = min(m1, m2)
                        max_intra = max(m1, m2)
                        if (
                            (min_intra - voice_sim) >= 0.05
                            or (max_intra - voice_sim) >= 0.06
                            or (min_dur >= 20.0 and len(intra_1) >= 4 and len(intra_2) >= 4)
                        ):
                            merge_th = 0.84

                if (
                    (not face_veto_merge and voice_sim >= merge_th)
                    or (face_veto_merge and voice_sim >= 0.85)
                    or (voice_sim >= 0.58 and face_sim >= 0.42)
                ):
                    if self._is_anonymous_label(cur_earlier) and not self._is_anonymous_label(cur_later):
                        label_map[cur_earlier] = cur_later
                        if not spk_avatars.get(cur_later) and av1:
                            spk_avatars[cur_later] = av1
                    else:
                        label_map[cur_later] = cur_earlier
                        if not spk_avatars.get(cur_earlier) and av2:
                            spk_avatars[cur_earlier] = av2
                    break

        # Micro-cluster absorption: absorb tiny fragment clusters (<= 3.2s total and no >= 1.2s voiced turn)
        # into closest source-compatible, non-face-vetoed established speaker.
        surviving_after_merge: List[str] = []
        for s in ordered_speakers:
            rs = _resolve(s)
            if rs not in surviving_after_merge:
                surviving_after_merge.append(rs)

        if len(surviving_after_merge) >= 2:
            established = [
                s for s in surviving_after_merge
                if pre_merge_durs.get(s, 0.0) >= 10.0 and s in spk_centroids
            ]
            if established:
                for s in surviving_after_merge:
                    rs = _resolve(s)
                    if not self._is_anonymous_label(rs):
                        continue
                    if pre_merge_durs.get(rs, 0.0) > 3.2 or pre_merge_long_cnt.get(rs, 0) > 0:
                        continue
                    c_micro = spk_centroids.get(rs)
                    if c_micro is None:
                        continue
                    scored_est: List[Tuple[float, float, str]] = []
                    av_m = spk_avatars.get(rs)
                    src_m = spk_pure_src.get(rs, "")
                    for est_s in established:
                        if est_s == rs:
                            continue
                        if self._sources_conflict(src_m, spk_pure_src.get(est_s, "")):
                            continue
                        v_sim = float(np.dot(c_micro, spk_centroids[est_s]))
                        f_sim = 0.0
                        av_e = spk_avatars.get(est_s)
                        if av_m and av_e and av_m != av_e and Path(av_m).exists() and Path(av_e).exists():
                            try:
                                f_sim = compare_avatar_faces(av_m, av_e)
                            except Exception:
                                f_sim = 0.0
                            if f_sim < 0.25 and v_sim < 0.84:
                                continue
                        scored_est.append((v_sim, f_sim, est_s))
                    if not scored_est:
                        continue
                    scored_est.sort(key=lambda x: x[0], reverse=True)
                    best_v, best_f, best_est = scored_est[0]
                    second_v = scored_est[1][0] if len(scored_est) > 1 else -1.0
                    if (best_v >= 0.66 and (len(scored_est) == 1 or (best_v - second_v) >= 0.06)) or (best_v >= 0.58 and best_f >= 0.40):
                        label_map[rs] = best_est
                        if not spk_avatars.get(best_est) and av_m:
                            spk_avatars[best_est] = av_m

        # Apply cluster merge mapping & record pre-merge avatars under surviving names
        for idx, seg in enumerate(transcripts):
            orig_s = str(seg.get("speaker") or "发言人 1")
            surv = _resolve(orig_s)
            if surv != orig_s and orig_s in spk_avatars and surv not in spk_avatars:
                spk_avatars[surv] = spk_avatars[orig_s]
            seg["speaker"] = surv

        # Recompute surviving cluster centroids and dominant sources
        merged_embs: Dict[str, List[Tuple[float, np.ndarray]]] = {}
        merged_src_durs: Dict[str, Dict[str, float]] = {}
        for idx, seg in enumerate(transcripts):
            d = seg_voiced_durs[idx] if seg_voiced_durs[idx] > 0.0 else max(0.2, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
            sp = str(seg["speaker"])
            if seg_embs[idx] is not None:
                merged_embs.setdefault(sp, []).append((d, seg_embs[idx]))
            sn = self._normalize_source(seg.get("audio_source"))
            if sn:
                merged_src_durs.setdefault(sp, {})[sn] = merged_src_durs.get(sp, {}).get(sn, 0.0) + d

        merged_dom_src: Dict[str, str] = {
            sp: self._dominant_source_from_durs(sd) for sp, sd in merged_src_durs.items()
        }
        merged_centroids: Dict[str, np.ndarray] = {}
        for spk, items in merged_embs.items():
            long_items = [e * d for d, e in items if d >= 1.2]
            vec = np.sum(long_items, axis=0) if long_items else np.sum([e * d for d, e in items], axis=0)
            norm = float(np.linalg.norm(vec))
            if norm > 1e-6:
                merged_centroids[spk] = (vec / norm).astype(np.float32)

        if (not global_av_ran) and len(merged_centroids) >= 2:
            for idx, seg in enumerate(transcripts):
                emb = seg_embs[idx]
                if emb is None:
                    continue
                cur_s = str(seg.get("speaker") or "发言人 1")
                if not self._is_anonymous_label(cur_s):
                    continue
                seg_src_i = self._normalize_source(seg.get("audio_source"))
                dur = max(0.2, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
                conf = float(seg.get("confidence", 1.0) or 1.0)
                cur_c = merged_centroids.get(cur_s)
                cur_sim = float(np.dot(emb, cur_c)) if cur_c is not None else -1.0
                best_s = cur_s
                best_sim = cur_sim
                for cand_s, cand_c in merged_centroids.items():
                    if cand_s == cur_s:
                        continue
                    if seg_src_i in ("mic", "system") and self._sources_conflict(seg_src_i, merged_dom_src.get(cand_s, "")):
                        continue
                    s_val = float(np.dot(emb, cand_c))
                    if s_val > best_sim:
                        best_sim = s_val
                        best_s = cand_s
                if best_s != cur_s and best_sim >= 0.52:
                    if (dur < 3.0 and (best_sim - cur_sim) >= 0.06) or (conf < 0.58 and (best_sim - cur_sim) >= 0.05 and best_sim >= 0.54) or ((best_sim - cur_sim) >= 0.12 and best_sim >= 0.60):
                        seg["speaker"] = best_s

        # Sandwich smoothing: respect mic<->system isolation AND distinct-face veto
        post_seg_counts: Dict[str, int] = {}
        for seg in transcripts:
            sp_c = str(seg.get("speaker") or "")
            post_seg_counts[sp_c] = post_seg_counts.get(sp_c, 0) + 1

        for idx in range(1, len(transcripts) - 1):
            prev_s = transcripts[idx - 1]["speaker"]
            curr_s = transcripts[idx]["speaker"]
            next_s = transcripts[idx + 1]["speaker"]
            dur = float(transcripts[idx].get("end", 0)) - float(transcripts[idx].get("start", 0))
            is_single_occ = post_seg_counts.get(curr_s, 0) == 1 and dur <= 3.5
            if prev_s == next_s and curr_s != prev_s and (dur < 2.8 or is_single_occ) and self._is_anonymous_label(curr_s):
                seg_src_i = self._normalize_source(transcripts[idx].get("audio_source"))
                if seg_src_i in ("mic", "system") and self._sources_conflict(seg_src_i, merged_dom_src.get(str(prev_s), "")):
                    continue
                if self._sources_conflict(merged_dom_src.get(str(curr_s), ""), merged_dom_src.get(str(prev_s), "")):
                    continue
                av_cur = seg_faces[idx] or spk_avatars.get(str(curr_s))
                av_prv = spk_avatars.get(str(prev_s))
                if av_cur and av_prv and av_cur != av_prv and Path(av_cur).exists() and Path(av_prv).exists():
                    try:
                        if compare_avatar_faces(av_cur, av_prv) < 0.25:
                            continue
                    except Exception:
                        pass
                emb = seg_embs[idx]
                ref_c = merged_centroids.get(prev_s)
                if ref_c is None:
                    ref_c = spk_centroids.get(prev_s)
                cur_c = merged_centroids.get(curr_s)
                if cur_c is None:
                    cur_c = spk_centroids.get(curr_s)
                sim_prev = float(np.dot(emb, ref_c)) if (emb is not None and ref_c is not None) else 0.5
                sim_curr = float(np.dot(emb, cur_c)) if (emb is not None and cur_c is not None) else 0.0
                best_other = max(
                    (
                        float(np.dot(emb, oc))
                        for os_lbl, oc in merged_centroids.items()
                        if os_lbl not in (prev_s, curr_s) and emb is not None
                    ),
                    default=-1.0,
                )
                if (
                    (dur < 1.8 and (
                        sim_prev >= 0.58
                        or (sim_prev >= 0.48 and sim_prev > sim_curr + 0.10)
                    ))
                    or (dur >= 1.8 and sim_prev >= 0.68)
                    or (
                        is_single_occ
                        and dur < 2.2
                        and emb is not None
                        and ref_c is not None
                        and best_other > -0.5
                        and sim_prev >= 0.60
                        and sim_prev >= best_other + 0.08
                    )
                ):
                    post_seg_counts[curr_s] = max(0, post_seg_counts.get(curr_s, 1) - 1)
                    post_seg_counts[prev_s] = post_seg_counts.get(prev_s, 0) + 1
                    transcripts[idx]["speaker"] = prev_s

        # Transient cluster absorption: absorb tiny phantom fragments (<= 1.2s total, <= 2.6s with sim >= 0.50,
        # or tiny <= 1.6s backchannel fillers <= 4 chars) while strictly respecting mic<->system isolation & distinct faces.
        spk_total_durs: Dict[str, float] = {}
        spk_seg_counts: Dict[str, int] = {}
        for seg in transcripts:
            sp = str(seg.get("speaker") or "")
            d = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
            spk_total_durs[sp] = spk_total_durs.get(sp, 0.0) + d
            spk_seg_counts[sp] = spk_seg_counts.get(sp, 0) + 1

        dominant_spks = {sp for sp, td in spk_total_durs.items() if td >= 8.0}
        if dominant_spks:
            transient_spks = {
                sp for sp, td in spk_total_durs.items()
                if self._is_anonymous_label(sp) and td <= 2.6 and spk_seg_counts.get(sp, 0) <= 2
            }
            for idx, seg in enumerate(transcripts):
                curr_s = str(seg.get("speaker") or "")
                if curr_s not in transient_spks:
                    continue
                curr_td = spk_total_durs.get(curr_s, 0.0)
                seg_src_i = self._normalize_source(seg.get("audio_source"))
                cur_dom_s = merged_dom_src.get(curr_s, "")
                av_cur_tr = seg_faces[idx] or spk_avatars.get(curr_s)

                def _dom_compat(cand_sp: str) -> bool:
                    c_src = merged_dom_src.get(cand_sp, "")
                    if seg_src_i in ("mic", "system") and self._sources_conflict(seg_src_i, c_src):
                        return False
                    if self._sources_conflict(cur_dom_s, c_src):
                        return False
                    av_cand = spk_avatars.get(cand_sp)
                    if av_cur_tr and av_cand and av_cur_tr != av_cand and Path(av_cur_tr).exists() and Path(av_cand).exists():
                        try:
                            if compare_avatar_faces(av_cur_tr, av_cand) < 0.25:
                                return False
                        except Exception:
                            pass
                    return True

                compat_doms = [d_sp for d_sp in dominant_spks if _dom_compat(d_sp)]
                if not compat_doms:
                    continue

                target_s = None
                best_sim_dom = -1.0
                emb_i = seg_embs[idx]
                c_cur = merged_centroids.get(curr_s)
                if c_cur is None:
                    c_cur = spk_centroids.get(curr_s)
                probe_vec = emb_i if emb_i is not None else c_cur
                if probe_vec is not None:
                    for d_sp in compat_doms:
                        c_tgt = merged_centroids.get(d_sp)
                        if c_tgt is None:
                            c_tgt = spk_centroids.get(d_sp)
                        if c_tgt is not None:
                            sv = float(np.dot(probe_vec, c_tgt))
                            if sv > best_sim_dom:
                                best_sim_dom = sv
                                target_s = d_sp

                if target_s is None:
                    for k in range(idx + 1, len(transcripts)):
                        cand = str(transcripts[k].get("speaker") or "")
                        if cand in compat_doms:
                            target_s = cand
                            break
                if target_s is None:
                    for k in range(idx - 1, -1, -1):
                        cand = str(transcripts[k].get("speaker") or "")
                        if cand in compat_doms:
                            target_s = cand
                            break

                if target_s is not None:
                    import re as _re
                    clean_txt_tr = _re.sub(r"[\s，。！？,.!?；;：:、\"'“”‘’]", "", str(seg.get("text") or ""))
                    is_tiny_filler = (curr_td <= 1.65 and len(clean_txt_tr) <= 4 and spk_seg_counts.get(curr_s, 0) == 1)
                    has_acoustic = (probe_vec is not None and best_sim_dom > -0.5)
                    if has_acoustic:
                        # Respect acoustic evidence: never absorb a genuinely distinct voice (e.g. cos < 0.44)
                        allow_absorb = (
                            (best_sim_dom >= 0.50)
                            or ((curr_td <= 1.2 or is_tiny_filler) and best_sim_dom >= 0.44)
                        )
                    else:
                        allow_absorb = (curr_td <= 1.2) or is_tiny_filler
                    if allow_absorb:
                        d = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
                        seg["speaker"] = target_s
                        spk_total_durs[target_s] = spk_total_durs.get(target_s, 0.0) + d
                        spk_total_durs[curr_s] = max(0.0, spk_total_durs.get(curr_s, 0.0) - d)

        # Renumber anonymous "发言人 X" sequentially in order of appearance ("发言人 1", "发言人 2", ...)
        final_rename: Dict[str, str] = {}
        anon_counter = 1
        for seg in transcripts:
            s = str(seg.get("speaker") or "发言人 1")
            if s not in final_rename:
                if s.startswith("发言人"):
                    final_rename[s] = f"发言人 {anon_counter}"
                    anon_counter += 1
                else:
                    final_rename[s] = s

        # Identify remote system-audio dominant speakers so local camera faces are NEVER bound to them
        spk_src_durs: Dict[str, Dict[str, float]] = {}
        for seg in transcripts:
            sp_k = str(seg.get("speaker") or "发言人 1")
            src_k = self._normalize_source(seg.get("audio_source"))
            d_k = max(0.1, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
            if src_k:
                spk_src_durs.setdefault(sp_k, {})[src_k] = spk_src_durs.get(sp_k, {}).get(src_k, 0.0) + d_k
        sys_dominant_old = {
            sp_k for sp_k, dmap in spk_src_durs.items()
            if dmap.get("system", 0.0) > dmap.get("mic", 0.0) and dmap.get("system", 0.0) >= max(0.5, sum(dmap.values()) * 0.5)
        }

        # Unify avatars per final speaker: prioritize dominant speakers with most talk time
        final_avatars: Dict[str, Optional[str]] = {}
        assigned_face_avatars: List[str] = []
        sorted_rename_pairs = sorted(
            final_rename.items(),
            key=lambda kv: spk_total_durs.get(kv[0], 0.0),
            reverse=True,
        )
        for old_s, new_s in sorted_rename_pairs:
            if old_s in sys_dominant_old and self._is_anonymous_label(new_s):
                final_avatars[new_s] = None
                continue
            cand_av = spk_avatars.get(old_s) or session_avatars_copy.get(old_s) or spk_avatars.get(new_s) or session_avatars_copy.get(new_s)
            if cand_av and Path(cand_av).exists():
                duplicate_face = False
                for prev_av in assigned_face_avatars:
                    if cand_av == prev_av or compare_avatar_faces(cand_av, prev_av) >= 0.36:
                        duplicate_face = True
                        break
                if not duplicate_face:
                    final_avatars[new_s] = cand_av
                    assigned_face_avatars.append(cand_av)
                else:
                    final_avatars[new_s] = None
            else:
                final_avatars[new_s] = None

        # Fallback for single-face sessions: ONLY assign an unassigned face avatar when there is 1 non-system speaker
        valid_session_faces = sorted(
            p for p in set(list(spk_avatars.values()) + list(session_avatars_copy.values()))
            if p and Path(p).exists()
        )
        non_sys_pairs = [(old_s, new_s) for old_s, new_s in sorted_rename_pairs if old_s not in sys_dominant_old]
        if valid_session_faces and len(non_sys_pairs) == 1:
            dominant_new_s = non_sys_pairs[0][1]
            if not final_avatars.get(dominant_new_s):
                for vf in valid_session_faces:
                    if not any(vf == prev_av or compare_avatar_faces(vf, prev_av) >= 0.36 for prev_av in assigned_face_avatars):
                        final_avatars[dominant_new_s] = vf
                        assigned_face_avatars.append(vf)
                        break

        # Rebuild synchronized centroids & session clusters under lock (prioritizing reliable >=1.2s voiced segments)
        final_centroids: Dict[str, List[Tuple[float, np.ndarray]]] = {}
        final_src_durs: Dict[str, Dict[str, float]] = {}
        final_max_dur: Dict[str, float] = {}
        for idx, seg in enumerate(transcripts):
            old_s = str(seg.get("speaker") or "发言人 1")
            new_s = final_rename.get(old_s, old_s)
            seg["speaker"] = new_s
            seg["avatar_path"] = final_avatars.get(new_s)
            dur = max(0.2, float(seg.get("end", 0.0) or 0.0) - float(seg.get("start", 0.0) or 0.0))
            v_dur = seg_voiced_durs[idx] if seg_voiced_durs[idx] > 0.0 else dur
            final_max_dur[new_s] = max(final_max_dur.get(new_s, 0.0), v_dur)
            if seg_embs[idx] is not None:
                final_centroids.setdefault(new_s, []).append((v_dur, seg_embs[idx]))
            sn = self._normalize_source(seg.get("audio_source"))
            if sn:
                final_src_durs.setdefault(new_s, {})[sn] = final_src_durs.get(new_s, {}).get(sn, 0.0) + v_dur
            seg.pop("_emb", None)
            seg.pop("_face_hint", None)
            seg.pop("_voiced_dur", None)

        new_clusters: List[Dict[str, object]] = []
        for new_s in final_rename.values():
            if any(c["label"] == new_s for c in new_clusters):
                continue
            items = final_centroids.get(new_s, [])
            centroid = None
            exems: List[np.ndarray] = []
            if items:
                long_items = [(d, e) for d, e in items if d >= 1.2] or items
                vec = np.sum([e * d for d, e in long_items], axis=0)
                norm = float(np.linalg.norm(vec))
                if norm > 1e-6:
                    centroid = (vec / norm).astype(np.float32)
                    ranked = sorted(long_items, key=lambda x: float(np.dot(x[1], centroid)) + 0.02 * min(x[0], 10.0), reverse=True)
                    exems = [e for _, e in ranked[:5]]
            elif new_s in spk_centroids:
                centroid = spk_centroids[new_s]
                exems = [centroid]
            if centroid is not None:
                new_clusters.append({
                    "label": new_s,
                    "centroid": centroid,
                    "exemplars": exems,
                    "count": max(1, len(items)),
                    "total_dur": sum(d for d, _ in items) if items else final_max_dur.get(new_s, 0.0),
                    "avatar_path": final_avatars.get(new_s),
                    "max_dur": final_max_dur.get(new_s, 0.0),
                    "provisional": False,
                    "face_durs": {},
                    "source_durs": final_src_durs.get(new_s, {}),
                })

        with self._lock:
            self._speaker_avatars = {k: v for k, v in final_avatars.items() if v}
            if new_clusters:
                self.clusters = new_clusters

        try:
            n_spks = len({str(t.get("speaker") or "") for t in transcripts})
            n_avs = len([v for v in final_avatars.values() if v])
            print(f"[SpeakerMatcher] Consolidated {len(transcripts)} segs -> {n_spks} speakers ({n_avs} with avatars)")
        except Exception:
            pass

        return transcripts

