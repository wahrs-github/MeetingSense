# -*- coding: utf-8 -*-
"""
OpenVINO NPU Heterogeneous Accelerator for MeetingSense Vision Pipeline
Offloads visual models to Intel AI Boost NPU with automatic per-model CPU fallback:
  1. YuNet face detection (face_detection_yunet.onnx, static [1,3,640,640] BGR)
  2. SFace face recognition (face_recognition_sface.onnx, static [1,3,112,112] RGB)
  3. RapidOCR det/cls/rec sessions (static shapes + width bucketing for rec)
"""

import os
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"


def _resolve_ov_cache_dir() -> Path:
    """
    Uses writable user DATA_DIR/ov_cache so Program Files installations never fail with PermissionError.
    Falls back to legacy models/ov_cache only when writable and already populated in portable mode.
    """
    try:
        from meeting_copilot.config import OV_CACHE_DIR as _CFG_OV_CACHE
        legacy = MODELS_DIR / "ov_cache"
        if not _CFG_OV_CACHE.exists() and legacy.exists():
            # Keep existing compiled cache in portable workspace if writable; else copy/create under user data
            try:
                probe = legacy / f".probe_{os.getpid()}.tmp"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink(missing_ok=True)
                return legacy
            except Exception:
                pass
        _CFG_OV_CACHE.mkdir(parents=True, exist_ok=True)
        return _CFG_OV_CACHE
    except Exception:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        p = (Path(local_app) if local_app else Path.home()) / "MeetingSense" / "data" / "ov_cache"
        p.mkdir(parents=True, exist_ok=True)
        return p


OV_CACHE_DIR = _resolve_ov_cache_dir()

_CORE_LOCK = threading.RLock()
_OV_CORE = None
_OV_NPU_AVAILABLE: Optional[bool] = None
_COMPILED_CACHE: Dict[Tuple[str, Tuple[int, ...], str], object] = {}
_DEVICE_SUMMARY: Dict[str, str] = {
    "yunet": "CPU",
    "sface": "CPU",
    "ocr_det": "CPU",
    "ocr_cls": "CPU",
    "ocr_rec": "CPU",
}


def is_npu_disabled() -> bool:
    return os.environ.get("MEETINGSENSE_DISABLE_NPU", "").strip().lower() in ("1", "true", "yes")


def get_ov_core():
    """Returns process-wide OpenVINO Core singleton with disk CACHE_DIR configured."""
    global _OV_CORE, _OV_NPU_AVAILABLE
    with _CORE_LOCK:
        if _OV_CORE is not None:
            return _OV_CORE
        try:
            import openvino as ov
            OV_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            core = ov.Core()
            core.set_property({"CACHE_DIR": str(OV_CACHE_DIR.resolve())})
            _OV_CORE = core
            _OV_NPU_AVAILABLE = ("NPU" in core.available_devices) and (not is_npu_disabled())
            return _OV_CORE
        except Exception as e:
            print(f"[OV] OpenVINO Core init skipped: {e}")
            _OV_NPU_AVAILABLE = False
            return None


def is_npu_available() -> bool:
    if is_npu_disabled():
        return False
    if _OV_NPU_AVAILABLE is None:
        get_ov_core()
    return bool(_OV_NPU_AVAILABLE)


def get_vision_device_summary() -> Dict[str, str]:
    return dict(_DEVICE_SUMMARY)


def _compile_static_npu_model(model_path: Path, static_shape: Tuple[int, ...], device: str = "NPU"):
    """Reads, reshapes to static shape, and compiles an ONNX model on target OpenVINO device (cached)."""
    key = (str(Path(model_path).resolve()), tuple(static_shape), device)
    with _CORE_LOCK:
        cached = _COMPILED_CACHE.get(key)
        if cached is not None:
            return cached
        core = get_ov_core()
        if core is None:
            raise RuntimeError("OpenVINO Core unavailable")
        model = core.read_model(str(Path(model_path).resolve()))
        inp_name = model.inputs[0].get_any_name()
        model.reshape({inp_name: list(static_shape)})
        compiled = core.compile_model(model, device)
        _COMPILED_CACHE[key] = compiled
        return compiled


class OVYuNetDetector:
    """
    OpenVINO NPU wrapper for YuNet (face_detection_yunet.onnx).
    Static input: [1, 3, 640, 640] float32 BGR [0..255] NCHW.
    Returns list of 15-dim float32 arrays matching cv2.FaceDetectorYN output format.
    """

    INPUT_SIZE = 640
    STRIDES = (8, 16, 32)

    def __init__(self, model_path: Path):
        self.model_path = Path(model_path)
        self._lock = threading.Lock()
        self._compiled = _compile_static_npu_model(
            self.model_path, (1, 3, self.INPUT_SIZE, self.INPUT_SIZE), "NPU"
        )
        self._req = self._compiled.create_infer_request()
        self._out_names = [o.get_any_name() for o in self._compiled.outputs]
        self._grids = {}
        for s in self.STRIDES:
            g = self.INPUT_SIZE // s
            cols, rows = np.meshgrid(np.arange(g, dtype=np.float32), np.arange(g, dtype=np.float32))
            self._grids[s] = (cols.reshape(-1), rows.reshape(-1))
        _DEVICE_SUMMARY["yunet"] = "NPU"

    def detect(
        self,
        bgr_frame: np.ndarray,
        score_threshold: float = 0.55,
        nms_threshold: float = 0.30,
        top_k: int = 10,
    ) -> List[np.ndarray]:
        if bgr_frame is None or bgr_frame.size == 0:
            return []
        frame = np.ascontiguousarray(bgr_frame)
        H, W = frame.shape[:2]
        if H < 16 or W < 16:
            return []

        sz = self.INPUT_SIZE
        scale = min(sz / float(W), sz / float(H))
        nw = max(1, int(round(W * scale)))
        nh = max(1, int(round(H * scale)))
        resized = frame if (nw == W and nh == H) else cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)

        canvas = np.zeros((sz, sz, 3), dtype=np.float32)
        canvas[:nh, :nw, :] = resized
        blob = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None, ...], dtype=np.float32)

        with self._lock:
            self._req.infer({0: blob})
            out_map = {
                name: np.array(self._req.get_output_tensor(i).data, copy=True)
                for i, name in enumerate(self._out_names)
            }

        all_boxes = []
        all_scores = []
        all_kps = []

        for s in self.STRIDES:
            cls = out_map[f"cls_{s}"].reshape(-1)
            obj = out_map[f"obj_{s}"].reshape(-1)
            bbox = out_map[f"bbox_{s}"].reshape(-1, 4)
            kps = out_map[f"kps_{s}"].reshape(-1, 10)

            scores = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
            keep = np.where(scores >= score_threshold)[0]
            if len(keep) == 0:
                continue

            cols, rows = self._grids[s]
            c_k = cols[keep]
            r_k = rows[keep]
            b_k = bbox[keep]
            k_k = kps[keep]
            sc_k = scores[keep]

            cx = (c_k + b_k[:, 0]) * s
            cy = (r_k + b_k[:, 1]) * s
            bw = np.exp(b_k[:, 2]) * s
            bh = np.exp(b_k[:, 3]) * s
            x1 = cx - bw * 0.5
            y1 = cy - bh * 0.5

            pts = np.empty((len(keep), 10), dtype=np.float32)
            for j in range(5):
                pts[:, 2 * j] = (c_k + k_k[:, 2 * j]) * s
                pts[:, 2 * j + 1] = (r_k + k_k[:, 2 * j + 1]) * s

            all_boxes.append(np.stack([x1, y1, bw, bh], axis=1))
            all_scores.append(sc_k)
            all_kps.append(pts)

        if not all_boxes:
            return []

        boxes_np = np.concatenate(all_boxes, axis=0)
        scores_np = np.concatenate(all_scores, axis=0)
        kps_np = np.concatenate(all_kps, axis=0)

        nms_boxes = boxes_np.tolist()
        nms_scores = scores_np.tolist()
        indices = cv2.dnn.NMSBoxes(nms_boxes, nms_scores, float(score_threshold), float(nms_threshold))
        if indices is None or len(indices) == 0:
            return []

        flat_idx = [int(i) for i in np.array(indices).reshape(-1)]
        flat_idx.sort(key=lambda i: float(scores_np[i]), reverse=True)
        flat_idx = flat_idx[: max(1, int(top_k))]

        inv_scale = 1.0 / scale
        results: List[np.ndarray] = []
        for idx in flat_idx:
            bx, by, bw, bh = boxes_np[idx] * inv_scale
            kp = kps_np[idx] * inv_scale
            row = np.empty(15, dtype=np.float32)
            row[0] = np.clip(bx, 0.0, float(W))
            row[1] = np.clip(by, 0.0, float(H))
            row[2] = max(0.0, min(float(W) - row[0], bw))
            row[3] = max(0.0, min(float(H) - row[1], bh))
            row[4:14] = kp
            row[14] = float(scores_np[idx])
            results.append(row)
        return results


class OVSFaceRecognizer:
    """
    OpenVINO NPU wrapper for SFace (face_recognition_sface.onnx).
    Retains cv2.FaceRecognizerSF for alignCrop() and match(), replacing forward feature() with NPU.
    Static input: [1, 3, 112, 112] float32 RGB [0..255] NCHW.
    Output: L2-normalized (1, 128) float32 array.
    """

    def __init__(self, model_path: Path, cv_recognizer):
        self.model_path = Path(model_path)
        self._cv_rec = cv_recognizer
        self._lock = threading.Lock()
        self._compiled = _compile_static_npu_model(self.model_path, (1, 3, 112, 112), "NPU")
        self._req = self._compiled.create_infer_request()
        _DEVICE_SUMMARY["sface"] = "NPU"

    def alignCrop(self, bgr_frame: np.ndarray, face_box: np.ndarray) -> np.ndarray:
        return self._cv_rec.alignCrop(bgr_frame, face_box)

    def match(self, feat1: np.ndarray, feat2: np.ndarray, dis_type: int = 0) -> float:
        return float(self._cv_rec.match(feat1, feat2, dis_type))

    def feature(self, aligned_bgr: np.ndarray) -> np.ndarray:
        img = np.ascontiguousarray(aligned_bgr)
        if img.shape[0] != 112 or img.shape[1] != 112:
            img = cv2.resize(img, (112, 112), interpolation=cv2.INTER_LINEAR)
        # RGB [0..255] float32 NCHW (exact match to OpenCV SFace)
        rgb = img[:, :, ::-1].astype(np.float32)
        blob = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None, ...], dtype=np.float32)
        with self._lock:
            self._req.infer({0: blob})
            raw = np.array(self._req.get_output_tensor(0).data, dtype=np.float32, copy=True)
        vec = raw.reshape(1, -1)
        nrm = float(np.linalg.norm(vec))
        if nrm > 1e-6:
            vec = vec / nrm
        return vec.astype(np.float32)


class _OVOCRDetSession:
    """NPU drop-in replacement for RapidOCR ocr.text_det.infer (static [1,3,640,640])."""

    SZ = 640

    def __init__(self, model_path: Path):
        self._lock = threading.Lock()
        self._compiled = _compile_static_npu_model(model_path, (1, 3, self.SZ, self.SZ), "NPU")
        self._req = self._compiled.create_infer_request()
        _DEVICE_SUMMARY["ocr_det"] = "NPU"

    def __call__(self, img: np.ndarray) -> List[np.ndarray]:
        arr = np.asarray(img, dtype=np.float32)
        _, _, h_in, w_in = arr.shape
        sz = self.SZ

        if h_in <= sz and w_in <= sz:
            padded = np.zeros((1, 3, sz, sz), dtype=np.float32)
            padded[:, :, :h_in, :w_in] = arr
            with self._lock:
                self._req.infer({0: padded})
                out = np.array(self._req.get_output_tensor(0).data, dtype=np.float32, copy=True)
            return [np.ascontiguousarray(out[:, :, :h_in, :w_in])]

        scale = min(sz / float(h_in), sz / float(w_in))
        new_h = max(1, int(round(h_in * scale)))
        new_w = max(1, int(round(w_in * scale)))
        hwc = np.transpose(arr[0], (1, 2, 0))
        resized = cv2.resize(hwc, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        padded = np.zeros((1, 3, sz, sz), dtype=np.float32)
        padded[0, :, :new_h, :new_w] = np.transpose(resized, (2, 0, 1))
        with self._lock:
            self._req.infer({0: padded})
            prob = np.array(self._req.get_output_tensor(0).data, dtype=np.float32, copy=True)
        # Crop valid region FIRST, then resize back to (w_in, h_in)
        valid_crop = prob[0, 0, :new_h, :new_w]
        restored = cv2.resize(valid_crop, (w_in, h_in), interpolation=cv2.INTER_LINEAR)
        return [restored[None, None, :, :].astype(np.float32)]


class _OVOCRClsSession:
    """NPU drop-in replacement for RapidOCR ocr.text_cls.infer (static [1,3,48,192])."""

    def __init__(self, model_path: Path):
        self._lock = threading.Lock()
        self._compiled = _compile_static_npu_model(model_path, (1, 3, 48, 192), "NPU")
        self._req = self._compiled.create_infer_request()
        _DEVICE_SUMMARY["ocr_cls"] = "NPU"

    def __call__(self, img_batch: np.ndarray) -> List[np.ndarray]:
        arr = np.asarray(img_batch, dtype=np.float32)
        b = arr.shape[0]
        outs = []
        with self._lock:
            for i in range(b):
                item = arr[i : i + 1]
                _, _, ih, iw = item.shape
                if ih != 48 or iw != 192:
                    hwc = np.transpose(item[0], (1, 2, 0))
                    hwc = cv2.resize(hwc, (192, 48), interpolation=cv2.INTER_LINEAR)
                    item = np.transpose(hwc, (2, 0, 1))[None, ...].astype(np.float32)
                self._req.infer({0: np.ascontiguousarray(item)})
                outs.append(np.array(self._req.get_output_tensor(0).data, dtype=np.float32, copy=True))
        return [np.concatenate(outs, axis=0)]


class _OVOCRRecSession:
    """
    NPU drop-in replacement for RapidOCR ocr.text_rec.session.
    Pre-compiles 3 static width buckets: [1,3,48,320], [1,3,48,640], [1,3,48,960].
    """

    BUCKETS = (320, 640, 960)

    def __init__(self, model_path: Path):
        self._lock = threading.Lock()
        self._reqs = {}
        for bw in self.BUCKETS:
            cm = _compile_static_npu_model(model_path, (1, 3, 48, bw), "NPU")
            self._reqs[bw] = cm.create_infer_request()
        _DEVICE_SUMMARY["ocr_rec"] = "NPU"

    def __call__(self, img_batch: np.ndarray) -> List[np.ndarray]:
        arr = np.asarray(img_batch, dtype=np.float32)
        b, _, ih, iw = arr.shape
        target_bw = next((bw for bw in self.BUCKETS if bw >= iw), self.BUCKETS[-1])
        req = self._reqs[target_bw]
        outs = []
        with self._lock:
            for i in range(b):
                item = arr[i]  # (3, ih, iw)
                if ih != 48 or iw > target_bw:
                    hwc = np.transpose(item, (1, 2, 0))
                    new_w = min(target_bw, max(1, int(round(iw * (48.0 / max(1, ih))))))
                    hwc = cv2.resize(hwc, (new_w, 48), interpolation=cv2.INTER_LINEAR)
                    item = np.transpose(hwc, (2, 0, 1))
                cur_w = item.shape[2]
                buf = np.zeros((1, 3, 48, target_bw), dtype=np.float32)
                buf[0, :, :48, :cur_w] = item[:, :48, :cur_w]
                req.infer({0: buf})
                outs.append(np.array(req.get_output_tensor(0).data, dtype=np.float32, copy=True))
        return [np.concatenate(outs, axis=0)]


_YUNET_SINGLETON_LOCK = threading.Lock()
_YUNET_SINGLETON: Optional[OVYuNetDetector] = None
_SFACE_SINGLETON_LOCK = threading.Lock()
_SFACE_SINGLETON: Optional[OVSFaceRecognizer] = None


def get_npu_yunet_detector(model_path: Path) -> Optional[OVYuNetDetector]:
    """Returns cached NPU YuNet detector, or None on failure (caller falls back to CPU)."""
    global _YUNET_SINGLETON
    if not is_npu_available():
        _DEVICE_SUMMARY["yunet"] = "CPU"
        return None
    with _YUNET_SINGLETON_LOCK:
        if _YUNET_SINGLETON is not None:
            return _YUNET_SINGLETON
        try:
            _YUNET_SINGLETON = OVYuNetDetector(model_path)
            return _YUNET_SINGLETON
        except Exception as e:
            print(f"[OV] YuNet NPU init failed, falling back to CPU: {e}")
            _DEVICE_SUMMARY["yunet"] = "CPU"
            return None


def get_npu_sface_recognizer(model_path: Path, cv_recognizer) -> Optional[OVSFaceRecognizer]:
    """Returns cached NPU SFace recognizer wrapping cv_recognizer, or None on failure."""
    global _SFACE_SINGLETON
    if not is_npu_available() or cv_recognizer is None:
        _DEVICE_SUMMARY["sface"] = "CPU"
        return None
    with _SFACE_SINGLETON_LOCK:
        if _SFACE_SINGLETON is not None:
            return _SFACE_SINGLETON
        try:
            _SFACE_SINGLETON = OVSFaceRecognizer(model_path, cv_recognizer)
            return _SFACE_SINGLETON
        except Exception as e:
            print(f"[OV] SFace NPU init failed, falling back to CPU: {e}")
            _DEVICE_SUMMARY["sface"] = "CPU"
            return None


def inject_rapidocr_npu(ocr_instance) -> Dict[str, str]:
    """
    Replaces RapidOCR's det/cls/rec OrtInferSession attributes with OpenVINO NPU wrappers.
    Each sub-model fails independently to its original CPU OrtInferSession.
    """
    if ocr_instance is None or not is_npu_available():
        _DEVICE_SUMMARY["ocr_det"] = "CPU"
        _DEVICE_SUMMARY["ocr_cls"] = "CPU"
        _DEVICE_SUMMARY["ocr_rec"] = "CPU"
        return get_vision_device_summary()

    # 1. text_det.infer
    try:
        det_path = Path(ocr_instance.text_det.infer.session._model_path)
        ocr_instance.text_det.infer = _OVOCRDetSession(det_path)
    except Exception as e:
        print(f"[OV] RapidOCR det NPU injection fallback to CPU: {e}")
        _DEVICE_SUMMARY["ocr_det"] = "CPU"

    # 2. text_cls.infer
    try:
        cls_path = Path(ocr_instance.text_cls.infer.session._model_path)
        ocr_instance.text_cls.infer = _OVOCRClsSession(cls_path)
    except Exception as e:
        print(f"[OV] RapidOCR cls NPU injection fallback to CPU: {e}")
        _DEVICE_SUMMARY["ocr_cls"] = "CPU"

    # 3. text_rec.session (NOTE: attribute is .session, NOT .infer)
    try:
        rec_path = Path(ocr_instance.text_rec.session.session._model_path)
        ocr_instance.text_rec.session = _OVOCRRecSession(rec_path)
    except Exception as e:
        print(f"[OV] RapidOCR rec NPU injection fallback to CPU: {e}")
        _DEVICE_SUMMARY["ocr_rec"] = "CPU"

    return get_vision_device_summary()
