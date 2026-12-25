# -*- coding: utf-8 -*-
"""
Asynchronous Low-Impact Multimodal Vision Analyzer
Runs in a separate background worker thread (polling every 1.5s - 1.8s) so it NEVER blocks
the 30FPS camera preview or the Qt main GUI thread.
- Multi-person face detection & tracking via OpenCV YuNet + SFace
- High-definition circular avatar cropping for each distinct speaker in the camera frame
- Speech-face association: detects active speaking face when multiple people are visible
- RapidOCR slide & whiteboard text capture with intelligent de-duplication
"""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
import cv2
import numpy as np
from PIL import Image, ImageDraw

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
YUNET_MODEL = MODELS_DIR / "face_detection_yunet.onnx"
SFACE_MODEL = MODELS_DIR / "face_recognition_sface.onnx"


def cv2_imread_unicode(file_path: Path) -> Optional[np.ndarray]:
    """Safely decodes an image on Windows even when path contains Chinese/Unicode characters."""
    try:
        p = Path(file_path)
        if not p.exists():
            return None
        data = np.fromfile(str(p), dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def cv2_imwrite_unicode(file_path: Path, img: np.ndarray, params: Optional[List[int]] = None) -> bool:
    """Safely encodes and writes an image on Windows even when path contains Chinese/Unicode characters."""
    try:
        p = Path(file_path)
        ext = p.suffix or ".jpg"
        ok, buf = cv2.imencode(ext, img, params or [])
        if not ok:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(buf.tobytes())
        return True
    except Exception:
        return False


def _create_yunet_detector(
    model_path: Path,
    input_size: Tuple[int, int],
    score_threshold: float = 0.55,
    nms_threshold: float = 0.30,
    top_k: int = 5000,
):
    """Unicode-safe OpenCV YuNet creator (loads ONNX bytes in memory so Chinese paths never fail)."""
    model_bytes = Path(model_path).read_bytes()
    return cv2.FaceDetectorYN.create(
        "onnx",
        model_bytes,
        b"",
        input_size,
        score_threshold,
        nms_threshold,
        top_k,
    )


def _create_sface_recognizer(model_path: Path):
    """Unicode-safe OpenCV SFace creator (loads ONNX bytes in memory so Chinese paths never fail)."""
    model_bytes = Path(model_path).read_bytes()
    return cv2.FaceRecognizerSF.create("onnx", model_bytes, b"")


def extract_face_feature_from_image(image_path: Path) -> Optional[List[float]]:
    """Extracts 128-dim normalized SFace feature vector from an avatar/photo image file."""
    if not image_path or not Path(image_path).exists():
        return None
    try:
        if not (YUNET_MODEL.exists() and SFACE_MODEL.exists() and hasattr(cv2, "FaceDetectorYN") and hasattr(cv2, "FaceRecognizerSF")):
            return None
        bgr = cv2_imread_unicode(image_path)
        if bgr is None:
            return None
        h, w = bgr.shape[:2]
        target_w = max(160, w)
        target_h = max(160, h)
        if target_w != w or target_h != h:
            resized_bgr = cv2.resize(bgr, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
        else:
            resized_bgr = bgr

        ov_det = None
        try:
            from meeting_copilot.core.ov_accelerator import get_npu_yunet_detector, get_npu_sface_recognizer
            ov_det = get_npu_yunet_detector(YUNET_MODEL)
        except Exception:
            ov_det = None

        faces = None
        if ov_det is not None:
            try:
                ov_faces = ov_det.detect(resized_bgr, score_threshold=0.30, nms_threshold=0.30, top_k=5)
                if ov_faces:
                    faces = ov_faces
            except Exception:
                faces = None
        if faces is None:
            detector = _create_yunet_detector(YUNET_MODEL, (target_w, target_h), score_threshold=0.30)
            _, faces = detector.detect(resized_bgr)

        cv_rec = _create_sface_recognizer(SFACE_MODEL)
        try:
            from meeting_copilot.core.ov_accelerator import get_npu_sface_recognizer
            recognizer = get_npu_sface_recognizer(SFACE_MODEL, cv_rec) or cv_rec
        except Exception:
            recognizer = cv_rec

        if faces is not None and len(faces) > 0:
            aligned = recognizer.alignCrop(resized_bgr, faces[0])
            feat = recognizer.feature(aligned)
        else:
            # Fallback for closely-cropped avatars: standard face geometry
            bw, bh = float(target_w), float(target_h)
            f_box = np.array([
                bw * 0.1, bh * 0.1, bw * 0.8, bh * 0.8,
                bw * 0.35, bh * 0.38,
                bw * 0.65, bh * 0.38,
                bw * 0.50, bh * 0.55,
                bw * 0.38, bh * 0.72,
                bw * 0.62, bh * 0.72,
                0.90,
            ], dtype=np.float32)
            aligned = recognizer.alignCrop(resized_bgr, f_box)
            feat = recognizer.feature(aligned)

        if feat is not None:
            norm = float(np.linalg.norm(feat))
            if norm > 1e-6:
                feat = feat / norm
            return [float(x) for x in feat.flatten()]
    except Exception as e:
        print(f"[Vision] Extract face feature error: {e}")
    return None


def crop_round_avatar(
    rgb_img: np.ndarray,
    face_box: Tuple[int, int, int, int],
    save_path: Path,
    avatar_size: int = 256,
) -> str:
    """Crops a square-proportioned face region with generous padding and saves a crisp high-res circular PNG avatar."""
    save_path.parent.mkdir(parents=True, exist_ok=True)
    x, y, w, h = [int(v) for v in face_box]
    H, W = rgb_img.shape[:2]
    if w < 10 or h < 10 or H < 10 or W < 10:
        return ""

    # Preserve 1:1 square aspect ratio centered on the face (1.45x framing keeps facial features large & crisp)
    cx = x + w / 2.0
    cy = y + h / 2.0
    side = max(int(round(max(w, h) * 1.45)), 32)
    half = side / 2.0
    x1, y1 = int(round(cx - half)), int(round(cy - half))
    x2, y2 = int(round(cx + half)), int(round(cy + half))

    pad_l = max(0, -x1)
    pad_t = max(0, -y1)
    pad_r = max(0, x2 - W)
    pad_b = max(0, y2 - H)

    face_crop = rgb_img[max(0, y1):min(H, y2), max(0, x1):min(W, x2)]
    if face_crop.shape[0] < 10 or face_crop.shape[1] < 10:
        return ""
    if pad_l or pad_t or pad_r or pad_b:
        face_crop = cv2.copyMakeBorder(
            face_crop, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE
        )

    from PIL import ImageFilter
    pil_img = Image.fromarray(face_crop).convert("RGBA")
    pil_img = pil_img.resize((avatar_size, avatar_size), Image.Resampling.LANCZOS)
    pil_img = pil_img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=65, threshold=2))

    mask = Image.new("L", (avatar_size, avatar_size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, avatar_size, avatar_size), fill=255)

    result = Image.new("RGBA", (avatar_size, avatar_size), (0, 0, 0, 0))
    result.paste(pil_img, (0, 0), mask=mask)
    try:
        result.save(str(save_path), "PNG")
        return str(save_path)
    except Exception as e:
        print(f"[Vision] Failed saving avatar {save_path}: {e}")
        return ""


def evaluate_face_quality(
    rgb_frame: np.ndarray,
    f: np.ndarray,
    prev_box: Optional[Tuple[float, float, float, float]] = None,
) -> float:
    """
    Evaluates portrait snapshot quality (0 - 100 pts) to select the most flattering,
    sharp, well-lit, unclipped frontal face frame as a speaker's avatar:
    1. Scale-invariant sharpness (96x96 normalized Laplacian variance)
    2. Full 3D frontal pose (roll eye-levelness + yaw symmetry + pitch not looking down/up)
    3. Framing & edge/dual-cam seam clipping penalty (avoids half-cut faces)
    4. Exposure & contrast (avoids dark backlit or overexposed frames)
    5. Face resolution & YuNet detection confidence
    6. Motion stability & natural expression (avoids mid-turn motion blur / extreme mouth distortion)
    """
    if len(f) < 14:
        return 10.0
    x, y, w, h = [int(v) for v in f[:4]]
    H, W = rgb_frame.shape[:2]
    x1, y1 = max(0, x), max(0, y)
    x2, y2 = min(W, x + w), min(H, y + h)
    cw, ch = x2 - x1, y2 - y1
    if cw < 28 or ch < 28:
        return 0.0

    ar = cw / float(ch)
    if ar < 0.62 or ar > 1.28:
        return 5.0

    # 1. Scale-invariant sharpness (0..25 pts)
    crop = rgb_frame[y1:y2, x1:x2]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    gray_norm = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA)
    lap_var = float(cv2.Laplacian(gray_norm, cv2.CV_64F).var())
    sharp_score = min(25.0, (max(0.0, lap_var) ** 0.5) * 1.45)

    # 2. Frontal pose: Roll (0..10) + Yaw (0..12) + Pitch (0..8) = 30 pts
    rx, ry = float(f[4]), float(f[5])
    lx, ly = float(f[6]), float(f[7])
    nx, ny = float(f[8]), float(f[9])
    mrx, mry = float(f[10]), float(f[11])
    mlx, mly = float(f[12]), float(f[13])

    eye_dist = max(1.0, float(np.hypot(lx - rx, ly - ry)))
    eye_tilt = abs(ly - ry) / eye_dist
    roll_score = max(0.0, (1.0 - min(1.0, eye_tilt * 4.5)) * 10.0)

    # Yaw: combine nose-to-eyes ratio and nose horizontal centering
    d_r = float(np.hypot(nx - rx, ny - ry))
    d_l = float(np.hypot(nx - lx, ny - ly))
    yaw_ratio = min(d_r, d_l) / max(1e-4, max(d_r, d_l))
    eye_mid_x = 0.5 * (rx + lx)
    nose_center_err = abs(nx - eye_mid_x) / eye_dist
    yaw_center_factor = max(0.0, 1.0 - max(0.0, nose_center_err - 0.06) * 2.4)
    yaw_score = (0.5 * yaw_ratio + 0.5 * yaw_center_factor) * 12.0

    # Pitch: ideal frontal nose sits ~48%-58% down from eye-line to mouth-line
    eye_mid_y = 0.5 * (ry + ly)
    mouth_mid_y = 0.5 * (mry + mly)
    em_span = max(1.0, mouth_mid_y - eye_mid_y)
    pitch_pos = (ny - eye_mid_y) / em_span
    pitch_err = abs(pitch_pos - 0.53)
    pitch_score = max(0.0, (1.0 - min(1.0, max(0.0, pitch_err - 0.06) * 3.8)) * 8.0)

    # 3. Framing & edge/seam clipping score (0..15 pts, heavy penalty if clipped)
    cx = x + w * 0.5
    cy = y + h * 0.5
    is_dual = (W >= int(H * 2.1))
    lens_left = (W // 2) if (is_dual and cx >= W * 0.5) else 0
    lens_right = (W // 2) if (is_dual and cx < W * 0.5) else W
    side = max(max(w, h) * 1.45, 32.0)
    half = side * 0.5
    overflow = (
        max(0.0, lens_left - (cx - half))
        + max(0.0, (cx + half) - lens_right)
        + max(0.0, 0.0 - (cy - half))
        + max(0.0, (cy + half) - H)
    )
    overflow_ratio = overflow / side
    if overflow_ratio <= 0.02:
        framing_score = 15.0
    elif overflow_ratio <= 0.15:
        framing_score = 15.0 * (1.0 - (overflow_ratio - 0.02) / 0.13)
    else:
        framing_score = -min(25.0, (overflow_ratio - 0.15) * 60.0)

    # 4. Exposure & contrast (0..10 pts)
    mean_l = float(gray.mean())
    std_l = float(gray.std())
    if 85.0 <= mean_l <= 185.0:
        lum_score = 6.0
    elif mean_l < 85.0:
        lum_score = max(0.0, 6.0 * (mean_l - 30.0) / 55.0)
    else:
        lum_score = max(0.0, 6.0 * (240.0 - mean_l) / 55.0)
    contrast_score = min(4.0, max(0.0, (std_l - 12.0) / 26.0) * 4.0)
    exposure_score = lum_score + contrast_score

    # 5. Face size & detection confidence (0..12 pts)
    conf = float(f[14]) if len(f) >= 15 else 0.8
    size_score = min(7.0, (min(w, h) / 140.0) * 7.0)
    conf_score = max(0.0, min(1.0, conf)) * 5.0

    # 6. Stability & natural expression bonus (0..8 pts)
    mouth_w = float(np.hypot(mlx - mrx, mly - mry))
    m_ratio = mouth_w / eye_dist
    expr_score = 4.0 if (0.52 <= m_ratio <= 0.96) else max(0.0, 4.0 - abs(m_ratio - 0.74) * 5.0)
    motion_score = 4.0
    if prev_box is not None and len(prev_box) >= 4:
        px, py, pw, ph = prev_box[:4]
        shift = float(np.hypot(cx - (px + pw * 0.5), cy - (py + ph * 0.5)))
        rel_shift = shift / max(20.0, float(max(w, h)))
        motion_score = max(0.0, 4.0 * (1.0 - min(1.0, rel_shift * 2.5)))

    total = sharp_score + roll_score + yaw_score + pitch_score + framing_score + exposure_score + size_score + conf_score + expr_score + motion_score
    return round(max(0.0, total), 2)


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Orders 4 2D points into [top-left, top-right, bottom-right, bottom-left]."""
    arr = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    ordered = np.zeros((4, 2), dtype=np.float32)
    s = arr.sum(axis=1)
    ordered[0] = arr[int(np.argmin(s))]
    ordered[2] = arr[int(np.argmax(s))]
    diff = np.diff(arr, axis=1).ravel()
    ordered[1] = arr[int(np.argmin(diff))]
    ordered[3] = arr[int(np.argmax(diff))]
    return ordered


def _quad_angles_valid(quad: np.ndarray, min_deg: float = 58.0, max_deg: float = 122.0) -> bool:
    """Ensures all interior angles of a 4-point polygon are plausible for a projected rectangle."""
    for i in range(4):
        p_prev = quad[(i - 1) % 4]
        p_curr = quad[i]
        p_next = quad[(i + 1) % 4]
        v1 = p_prev - p_curr
        v2 = p_next - p_curr
        n1 = float(np.linalg.norm(v1))
        n2 = float(np.linalg.norm(v2))
        if n1 < 55.0 or n2 < 55.0:
            return False
        cos_a = float(np.clip(np.dot(v1, v2) / (n1 * n2 + 1e-6), -1.0, 1.0))
        deg = float(np.degrees(np.arccos(cos_a)))
        if deg < min_deg or deg > max_deg:
            return False
    return True


def _quad_needs_dewarp(quad: np.ndarray) -> bool:
    """Returns True when the quad has clear tilt (>= 5.0 deg) or perspective keystone (>= 1.10 ratio)."""
    tl, tr, br, bl = quad[0], quad[1], quad[2], quad[3]
    top_w = float(np.linalg.norm(tr - tl))
    bot_w = float(np.linalg.norm(br - bl))
    left_h = float(np.linalg.norm(bl - tl))
    right_h = float(np.linalg.norm(br - tr))
    w_ratio = max(top_w, bot_w) / max(1.0, min(top_w, bot_w))
    h_ratio = max(left_h, right_h) / max(1.0, min(left_h, right_h))
    if w_ratio >= 1.10 or h_ratio >= 1.10:
        return True

    top_ang = abs(float(np.degrees(np.arctan2(tr[1] - tl[1], tr[0] - tl[0]))))
    bot_ang = abs(float(np.degrees(np.arctan2(br[1] - bl[1], br[0] - bl[0]))))
    left_ang = abs(float(np.degrees(np.arctan2(bl[0] - tl[0], bl[1] - tl[1]))))
    right_ang = abs(float(np.degrees(np.arctan2(br[0] - tr[0], br[1] - tr[1]))))
    return max(top_ang, bot_ang, left_ang, right_ang) >= 5.0


def _expand_quad_outward(quad: np.ndarray, ratio: float, w: int, h: int) -> np.ndarray:
    """Expands a 4x2 quad outward around its center by ratio (e.g. 0.03) and clamps to lens bounds."""
    center = np.mean(quad, axis=0, keepdims=True)
    expanded = center + (quad - center) * (1.0 + float(ratio))
    expanded[:, 0] = np.clip(expanded[:, 0], 0.0, float(w - 1))
    expanded[:, 1] = np.clip(expanded[:, 1], 0.0, float(h - 1))
    return expanded.astype(np.float32)


def _compute_dhash_top85(
    bgr_frame: np.ndarray,
    lens_x0: int = 0,
    lens_x1: Optional[int] = None,
) -> Optional[np.ndarray]:
    """
    Computes a 64-bit difference hash (dHash) over the top 85% of the active lens
    (excluding the bottom 15% video subtitle band), smoothed via a 16x16 intermediate
    representation so minor webcam sensor grain never causes false slide flips.
    """
    if bgr_frame is None or bgr_frame.size == 0:
        return None
    h, w = bgr_frame.shape[:2]
    x0 = max(0, min(w - 1, int(lens_x0)))
    x1 = w if lens_x1 is None else max(x0 + 1, min(w, int(lens_x1)))
    y1 = max(16, int(round(h * 0.85)))
    crop = bgr_frame[:y1, x0:x1]
    if crop.size == 0:
        return None
    if len(crop.shape) == 3 and crop.shape[2] == 3:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    elif len(crop.shape) == 3 and crop.shape[2] == 4:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGRA2GRAY)
    else:
        gray = crop
    smooth16 = cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA)
    small = cv2.resize(smooth16, (9, 8), interpolation=cv2.INTER_AREA)
    return (small[:, 1:] > small[:, :-1]).reshape(-1)


def _dhash_hamming(h1: Optional[np.ndarray], h2: Optional[np.ndarray]) -> int:
    if h1 is None or h2 is None or h1.shape != h2.shape:
        return 999
    return int(np.count_nonzero(h1 != h2))


def _count_substantive_chars(text: str) -> int:
    """Counts meaningful CJK + ASCII alphanumeric characters (ignoring punctuation/spaces)."""
    import re
    return len(re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]", text or ""))


def _group_boxes_into_lines(boxes: List[Dict[str, object]]) -> int:
    """Counts distinct visual horizontal text lines by vertical overlap clustering."""
    if not boxes:
        return 0
    intervals = []
    for b in boxes:
        pts = np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2)
        y1, y2 = float(np.min(pts[:, 1])), float(np.max(pts[:, 1]))
        cy = 0.5 * (y1 + y2)
        bh = max(4.0, y2 - y1)
        intervals.append((cy, bh))
    intervals.sort(key=lambda item: item[0])
    lines: List[Tuple[float, float]] = []
    for cy, bh in intervals:
        placed = False
        for idx, (l_cy, l_bh) in enumerate(lines):
            if abs(cy - l_cy) <= 0.55 * max(bh, l_bh):
                lines[idx] = (0.5 * (l_cy + cy), max(l_bh, bh))
                placed = True
                break
        if not placed:
            lines.append((cy, bh))
    return len(lines)


def _filter_content_ocr_boxes(
    active_boxes: List[Dict[str, object]],
    lens_x0: int,
    lens_x1: int,
    img_h: int,
) -> List[Dict[str, object]]:
    """
    Separates main slide/whiteboard OCR boxes from:
      (a) isolated bottom-band single-line video subtitles (center in bottom 18% of lens),
      (b) isolated small corner watermarks (outer 15% margins, small area, far from main cluster —
          regardless of character length, catching watermarks like '秋芝2046'),
      (c) far isolated spatial noise outliers.
    """
    if not active_boxes:
        return []
    lens_w = float(max(1, lens_x1 - lens_x0))
    fh = float(max(1, img_h))
    lens_area = lens_w * fh

    meta = []
    for b in active_boxes:
        pts = np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2)
        x1, y1 = float(np.min(pts[:, 0])), float(np.min(pts[:, 1]))
        x2, y2 = float(np.max(pts[:, 0])), float(np.max(pts[:, 1]))
        cx, cy = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        bw, bh = max(1.0, x2 - x1), max(1.0, y2 - y1)
        cx_n = (cx - float(lens_x0)) / lens_w
        cy_n = cy / fh
        bh_n = bh / fh
        area_n = (bw * bh) / max(1.0, lens_area)
        meta.append({
            "box": b,
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": cx, "cy": cy, "bw": bw, "bh": bh,
            "cx_n": cx_n, "cy_n": cy_n, "bh_n": bh_n, "area_n": area_n,
        })

    # (a) Identify isolated bottom-band single-line subtitles (center in bottom 18% of lens)
    upper_items = [m for m in meta if m["cy_n"] < 0.80]
    bottom_items = [m for m in meta if m["cy_n"] >= 0.82]

    # Check if the ENTIRE frame only has 1 horizontal line sitting in the lower region (pure subtitle strip)
    all_y1 = min(m["y1"] for m in meta)
    all_y2 = max(m["y2"] for m in meta)
    all_v_span = (all_y2 - all_y1) / fh
    if len(meta) <= 2 and all_v_span <= 0.12 and min(m["cy_n"] for m in meta) >= 0.72:
        return []

    drop_ids = set()
    if bottom_items:
        bot_lines = _group_boxes_into_lines([m["box"] for m in bottom_items])
        if not upper_items:
            if bot_lines <= 1:
                for m in bottom_items:
                    drop_ids.add(id(m["box"]))
        else:
            # Check vertical isolation from nearest upper content box (excluding corner watermarks)
            non_corner_upper = [
                m for m in upper_items
                if not ((m["cx_n"] <= 0.17 or m["cx_n"] >= 0.83) and m["cy_n"] <= 0.16 and m["area_n"] <= 0.03)
            ]
            if not non_corner_upper:
                # Only corner watermark(s) + bottom subtitle -> pure talking-head video!
                if bot_lines <= 1:
                    for m in bottom_items:
                        drop_ids.add(id(m["box"]))
            else:
                max_upper_y2 = max(m["y2"] for m in non_corner_upper)
                min_bot_y1 = min(m["y1"] for m in bottom_items)
                v_gap_n = (min_bot_y1 - max_upper_y2) / fh
                if bot_lines <= 1 and v_gap_n >= 0.065:
                    for m in bottom_items:
                        drop_ids.add(id(m["box"]))

    # (b) Identify isolated small corner watermarks (outer 15% margins, small relative area, regardless of char len)
    rem_after_sub = [m for m in meta if id(m["box"]) not in drop_ids]
    non_corner = []
    corner_cands = []
    for m in rem_after_sub:
        in_x_margin = (m["cx_n"] <= 0.17 or m["cx_n"] >= 0.83)
        in_y_margin = (m["cy_n"] <= 0.16 or m["cy_n"] >= 0.84)
        is_small = (m["area_n"] <= 0.032 and m["bh_n"] <= 0.095)
        if in_x_margin and in_y_margin and is_small:
            corner_cands.append(m)
        else:
            non_corner.append(m)

    if corner_cands:
        if not non_corner:
            # Frame contains ONLY corner watermark(s) -> not a slide
            for m in corner_cands:
                drop_ids.add(id(m["box"]))
        else:
            for cm in corner_cands:
                min_dist_n = min(
                    float(np.hypot(cm["cx_n"] - om["cx_n"], cm["cy_n"] - om["cy_n"]))
                    for om in non_corner
                )
                if min_dist_n >= 0.22:
                    drop_ids.add(id(cm["box"]))

    kept_meta = [m for m in meta if id(m["box"]) not in drop_ids]
    if not kept_meta:
        return []

    # (c) General far spatial outlier pruning when we have a main text cluster (>= 4 boxes)
    if len(kept_meta) >= 4:
        xs = np.array([m["cx"] for m in kept_meta], dtype=np.float32)
        ys = np.array([m["cy"] for m in kept_meta], dtype=np.float32)
        med_x, med_y = float(np.median(xs)), float(np.median(ys))
        dists = np.hypot(xs - med_x, ys - med_y)
        mad = float(np.median(dists))
        dist_thresh = max(0.36 * float(max(lens_w, fh)), 3.0 * mad)
        filtered = []
        for m, d in zip(kept_meta, dists):
            txt_len = len(str(m["box"].get("text", "")).strip())
            conf = float(m["box"].get("conf", 0.5))
            if float(d) > dist_thresh and ((txt_len <= 6 and conf < 0.82) or m["area_n"] < 0.008):
                continue
            filtered.append(m)
        if filtered:
            kept_meta = filtered

    return [m["box"] for m in kept_meta]


def _detect_board_quad(
    lens_bgr: np.ndarray,
    box_corners: List[Tuple[float, float]],
) -> Tuple[Optional[np.ndarray], bool]:
    """
    Detects a clean full whiteboard / laptop screen / PPT quadrilateral in a single-lens image
    that encloses >= 92% of ALL 4 CORNERS of kept non-subtitle OCR boxes (never slicing headings/sidebars!).
    Searches both RETR_EXTERNAL and RETR_LIST across Canny, bright, and dark-bezel masks.
    Returns (ordered_quad_4x2_or_None, should_dewarp).
    """
    if lens_bgr is None or lens_bgr.size == 0 or not box_corners:
        return None, False

    h, w = lens_bgr.shape[:2]
    if h < 120 or w < 120:
        return None, False

    scale = 1.0
    max_dim = max(h, w)
    if max_dim > 960:
        scale = 960.0 / float(max_dim)
        work = cv2.resize(lens_bgr, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)
    else:
        work = lens_bgr

    wh, ww = work.shape[:2]
    work_area = float(wh * ww)
    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    # Candidate masks: Canny edges, bright board/screen (Otsu), and dark screen/bezel (inverted Otsu)
    med = float(np.median(blur))
    lo = int(max(15, 0.50 * med))
    hi = int(min(235, max(lo + 30, 1.40 * med)))
    edges = cv2.Canny(blur, lo, hi)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    edges_closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2)
    edges_dilated = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)

    _, bright_mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bright_mask = cv2.morphologyEx(bright_mask, cv2.MORPH_OPEN, kernel, iterations=1)
    bright_mask = cv2.morphologyEx(bright_mask, cv2.MORPH_CLOSE, kernel, iterations=2)

    dark_mask = cv2.bitwise_not(bright_mask)
    dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_OPEN, kernel, iterations=1)
    dark_mask = cv2.morphologyEx(dark_mask, cv2.MORPH_CLOSE, kernel, iterations=2)

    inv_s = 1.0 / scale
    lens_area = float(w * h)
    best_quad = None
    best_score = -999.0

    def _edge_support_ratio(quad_work: np.ndarray) -> float:
        hits = 0
        total = 0
        for e_i in range(4):
            p0 = quad_work[e_i]
            p1 = quad_work[(e_i + 1) % 4]
            for alpha in np.linspace(0.08, 0.92, 16):
                px = int(round(float(p0[0] + alpha * (p1[0] - p0[0]))))
                py = int(round(float(p0[1] + alpha * (p1[1] - p0[1]))))
                if 0 <= px < ww and 0 <= py < wh:
                    total += 1
                    if edges_dilated[py, px] > 0:
                        hits += 1
        return hits / float(max(1, total))

    for mask in (edges_closed, bright_mask, dark_mask):
        for retr_mode in (cv2.RETR_EXTERNAL, cv2.RETR_LIST):
            contours, _ = cv2.findContours(mask, retr_mode, cv2.CHAIN_APPROX_SIMPLE)
            if not contours:
                continue
            contours = sorted(contours, key=cv2.contourArea, reverse=True)[:16]
            for cnt in contours:
                area = float(cv2.contourArea(cnt))
                if area < 0.15 * work_area or area > 0.96 * work_area:
                    continue
                peri = float(cv2.arcLength(cnt, True))
                if peri < 120.0:
                    continue
                approx = None
                for eps in (0.015, 0.02, 0.03, 0.04):
                    cand = cv2.approxPolyDP(cnt, eps * peri, True)
                    if len(cand) == 4 and cv2.isContourConvex(cand):
                        approx = cand
                        break
                if approx is None:
                    continue

                quad_work = _order_quad_points(approx.reshape(4, 2).astype(np.float32))
                quad = quad_work * inv_s
                quad[:, 0] = np.clip(quad[:, 0], 0.0, float(w - 1))
                quad[:, 1] = np.clip(quad[:, 1], 0.0, float(h - 1))

                if not _quad_angles_valid(quad, min_deg=58.0, max_deg=122.0):
                    continue

                # Plausible screen/whiteboard aspect ratio [0.6, 2.4]
                tl, tr, br, bl = quad[0], quad[1], quad[2], quad[3]
                q_w = max(float(np.linalg.norm(tr - tl)), float(np.linalg.norm(br - bl)))
                q_h = max(float(np.linalg.norm(bl - tl)), float(np.linalg.norm(br - tr)))
                q_ar = q_w / max(1.0, q_h)
                if not (0.60 <= q_ar <= 2.40):
                    continue

                # CRITICAL: Check ALL 4 CORNERS of every kept OCR box (>= 92% inside with 8px tolerance)
                inside = 0
                for cx, cy in box_corners:
                    if cv2.pointPolygonTest(quad, (float(cx), float(cy)), True) >= -8.0:
                        inside += 1
                cov = inside / float(len(box_corners))
                if cov < 0.92:
                    continue

                edge_sup = _edge_support_ratio(quad_work)
                if edge_sup < 0.30:
                    continue

                # Prefer clean full-screen/bezel quads with high coverage & edge support (NEVER tiniest sub-card)
                area_ratio = float(cv2.contourArea(quad)) / max(1.0, lens_area)
                score = cov * 2.0 + edge_sup * 1.3 + min(0.88, area_ratio) * 0.9
                if score > best_score:
                    best_score = score
                    best_quad = quad

    if best_quad is None:
        return None, False
    return best_quad, _quad_needs_dewarp(best_quad)


def compute_effective_text_roi(
    bgr_frame: np.ndarray,
    text_boxes: List[Dict[str, object]],
    enable_dewarp: bool = True,
    auto_mode: bool = True,
) -> Optional[Dict[str, object]]:
    """
    Computes the full-content-preserving effective text/whiteboard/PPT ROI:
    1. Unified dual-camera threshold (W >= 2.15*H), selects the lens with higher substantive OCR weight.
    2. Pre-filters bottom-band single-line subtitles & isolated corner watermarks (regardless of char len).
    3. Detects clean screen/whiteboard quads enclosing >= 92% of ALL 4 OCR box corners:
       - Tilted quad (+ >= 18 substantive chars & >= 2 lines): expands +3% outward & sets should_dewarp=True.
       - Straight quad: KEEPS full board bounding box (+2% margin) so charts/diagrams/cards stay intact!
    4. Fallback rect: generous 18% padding (min 32px), aspect-ratio guard (never skinny strips),
       and snaps to full active lens when covering > 85% or < 2 lines.
    """
    if bgr_frame is None or bgr_frame.size == 0 or not text_boxes:
        return None

    h, w = bgr_frame.shape[:2]
    if h < 40 or w < 40:
        return None

    is_dual = w >= int(h * 2.15)
    if is_dual:
        half_w = w // 2
        groups: Dict[int, List[Dict[str, object]]] = {0: [], 1: []}
        for b in text_boxes:
            lidx = int(b.get("lens_idx", 0))
            if lidx not in groups:
                lidx = 0
            groups[lidx].append(b)
        score0 = sum(_count_substantive_chars(str(b.get("text", ""))) * max(0.3, float(b.get("conf", 0.5))) for b in groups[0])
        score1 = sum(_count_substantive_chars(str(b.get("text", ""))) * max(0.3, float(b.get("conf", 0.5))) for b in groups[1])
        if score0 == 0 and score1 == 0:
            return None
        active_lens = 0 if score0 >= score1 else 1
        active_boxes = groups[active_lens]
        lens_x0 = 0 if active_lens == 0 else half_w
        lens_x1 = half_w if active_lens == 0 else w
    else:
        active_lens = 0
        active_boxes = list(text_boxes)
        lens_x0 = 0
        lens_x1 = w

    if not active_boxes:
        return None

    # For background auto-capture, tighten box confidence to >= 0.50; keep manual mode lenient (>= 0.40)
    if auto_mode:
        conf_boxes = [b for b in active_boxes if float(b.get("conf", 0.0)) >= 0.50]
        if not conf_boxes:
            return None
        active_boxes = conf_boxes

    lens_w = max(1, lens_x1 - lens_x0)
    kept_boxes = _filter_content_ocr_boxes(active_boxes, lens_x0, lens_x1, h)
    if not kept_boxes:
        return None

    # Compute content metrics over kept non-subtitle, non-watermark boxes
    seen_lines = set()
    content_lines = []
    for b in kept_boxes:
        t_s = str(b.get("text", "")).strip()
        if t_s and t_s not in seen_lines:
            seen_lines.add(t_s)
            content_lines.append(t_s)
    content_text = "\n".join(content_lines)
    char_count = _count_substantive_chars(content_text)
    line_count = _group_boxes_into_lines(kept_boxes)
    avg_conf = float(np.mean([float(b.get("conf", 0.5)) for b in kept_boxes]))

    all_pts = np.vstack([np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2) for b in kept_boxes])
    x1 = float(np.min(all_pts[:, 0]))
    y1 = float(np.min(all_pts[:, 1]))
    x2 = float(np.max(all_pts[:, 0]))
    y2 = float(np.max(all_pts[:, 1]))
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    v_span = bh / float(max(1, h))
    box_h_ratios = [
        max(1.0, float(np.max(np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2)[:, 1]) - np.min(np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2)[:, 1]))) / float(max(1, h))
        for b in kept_boxes
    ]
    med_box_h_ratio = float(np.median(box_h_ratios)) if box_h_ratios else 0.0

    # Collect ALL 4 corners of every kept OCR box relative to active lens for board quad detection
    quad_pts = None
    norm_quad = None
    should_dewarp = False
    has_board_quad = False
    is_full_lens = False

    board_quad = None
    is_tilted = False
    if line_count >= 2 and char_count >= 12:
        try:
            lens_bgr = np.ascontiguousarray(bgr_frame[:, lens_x0:lens_x1])
            rel_corners: List[Tuple[float, float]] = []
            for b in kept_boxes:
                pts = np.asarray(b["pts"], dtype=np.float32).reshape(-1, 2)
                for px, py in pts:
                    rel_corners.append((float(px) - float(lens_x0), float(py)))
            board_quad, is_tilted = _detect_board_quad(lens_bgr, rel_corners)
        except Exception:
            board_quad, is_tilted = None, False

    if board_quad is not None:
        has_board_quad = True
        if enable_dewarp and is_tilted and char_count >= 18 and line_count >= 2:
            # Expand outward ~3% around center so text near bezel edges is NEVER clipped
            exp_quad = _expand_quad_outward(board_quad, 0.03, lens_w, h)
            full_quad = exp_quad.copy()
            full_quad[:, 0] += float(lens_x0)
            quad_pts = [[float(px), float(py)] for px, py in full_quad]
            norm_quad = [[float(px / float(w)), float(py / float(h))] for px, py in full_quad]
            should_dewarp = True
            rx1 = max(float(lens_x0), float(np.min(full_quad[:, 0])))
            ry1 = max(0.0, float(np.min(full_quad[:, 1])))
            rx2 = min(float(lens_x1), float(np.max(full_quad[:, 0])))
            ry2 = min(float(h), float(np.max(full_quad[:, 1])))
        else:
            # Straight (or non-dewarped) board: KEEP the full board quad bbox (+2% margin)
            # unioned with text bounds (+10% pad) so diagrams, right-hand cards, and headings stay intact!
            qx1 = float(np.min(board_quad[:, 0])) + float(lens_x0)
            qy1 = float(np.min(board_quad[:, 1]))
            qx2 = float(np.max(board_quad[:, 0])) + float(lens_x0)
            qy2 = float(np.max(board_quad[:, 1]))
            q_pad_x = max(8.0, (qx2 - qx1) * 0.02)
            q_pad_y = max(8.0, (qy2 - qy1) * 0.02)
            t_pad_x = max(16.0, bw * 0.10)
            t_pad_y = max(16.0, bh * 0.10)
            rx1 = max(float(lens_x0), min(qx1 - q_pad_x, x1 - t_pad_x))
            ry1 = max(0.0, min(qy1 - q_pad_y, y1 - t_pad_y))
            rx2 = min(float(lens_x1), max(qx2 + q_pad_x, x2 + t_pad_x))
            ry2 = min(float(h), max(qy2 + q_pad_y, y2 + t_pad_y))
    else:
        # Fallback rect (no clean board quad): generous 18% padding (min 32px)
        pad_x = max(32.0, bw * 0.18)
        pad_y = max(32.0, bh * 0.18)
        rx1 = max(float(lens_x0), x1 - pad_x)
        ry1 = max(0.0, y1 - pad_y)
        rx2 = min(float(lens_x1), x2 + pad_x)
        ry2 = min(float(h), y2 + pad_y)

        # Guarantee minimum readable crop size (220x160 clamped to active lens)
        min_w = min(float(lens_w), 220.0)
        min_h = min(float(h), 160.0)
        if (rx2 - rx1) < min_w:
            cx = 0.5 * (rx1 + rx2)
            rx1 = max(float(lens_x0), cx - 0.5 * min_w)
            rx2 = min(float(lens_x1), rx1 + min_w)
            rx1 = max(float(lens_x0), rx2 - min_w)
        if (ry2 - ry1) < min_h:
            cy = 0.5 * (ry1 + ry2)
            ry1 = max(0.0, cy - 0.5 * min_h)
            ry2 = min(float(h), ry1 + min_h)
            ry1 = max(0.0, ry2 - min_h)

        # Aspect-ratio guard: never save skinny strips (w/h > 3.2 or h/w > 2.5); expand short side cleanly
        cur_w = max(1.0, rx2 - rx1)
        cur_h = max(1.0, ry2 - ry1)
        if cur_w / cur_h > 3.2:
            target_h = min(float(h), cur_w / 3.0)
            cy = 0.5 * (ry1 + ry2)
            ry1 = max(0.0, cy - 0.5 * target_h)
            ry2 = min(float(h), ry1 + target_h)
            ry1 = max(0.0, ry2 - target_h)
        elif cur_h / cur_w > 2.5:
            target_w = min(float(lens_w), cur_h / 2.3)
            cx = 0.5 * (rx1 + rx2)
            rx1 = max(float(lens_x0), cx - 0.5 * target_w)
            rx2 = min(float(lens_x1), rx1 + target_w)
            rx1 = max(float(lens_x0), rx2 - target_w)

    # If ROI already covers > 85% of active lens (or < 2 lines without board quad), snap to full active lens
    lens_area = float(lens_w * h)
    roi_area_ratio = ((rx2 - rx1) * (ry2 - ry1)) / max(1.0, lens_area)
    if (not should_dewarp) and (roi_area_ratio > 0.85 or (line_count < 2 and not has_board_quad)):
        rx1, ry1, rx2, ry2 = float(lens_x0), 0.0, float(lens_x1), float(h)
        is_full_lens = True

    ix1, iy1, ix2, iy2 = int(round(rx1)), int(round(ry1)), int(round(rx2)), int(round(ry2))
    return {
        "rect": (ix1, iy1, ix2, iy2),
        "norm_rect": (
            max(0.0, min(1.0, rx1 / float(w))),
            max(0.0, min(1.0, ry1 / float(h))),
            max(0.0, min(1.0, rx2 / float(w))),
            max(0.0, min(1.0, ry2 / float(h))),
        ),
        "quad": quad_pts,
        "norm_quad": norm_quad,
        "should_dewarp": should_dewarp,
        "has_board_quad": has_board_quad,
        "is_full_lens": is_full_lens,
        "lens_idx": active_lens,
        "is_dual": is_dual,
        "box_count": len(kept_boxes),
        "line_count": line_count,
        "char_count": char_count,
        "avg_conf": round(avg_conf, 3),
        "v_span": round(v_span, 3),
        "med_box_h_ratio": round(med_box_h_ratio, 3),
        "content_text": content_text,
    }


def crop_and_dewarp_slide_region(
    bgr_frame: np.ndarray,
    roi: Optional[Dict[str, object]],
) -> np.ndarray:
    """
    Crops the effective text region (or applies 4-point perspective dewarp when tilted)
    from bgr_frame. Always falls back safely to the original frame on invalid geometry.
    """
    if bgr_frame is None or bgr_frame.size == 0 or roi is None:
        return bgr_frame

    h, w = bgr_frame.shape[:2]

    if roi.get("should_dewarp") and roi.get("quad"):
        try:
            src = _order_quad_points(np.asarray(roi["quad"], dtype=np.float32))
            tl, tr, br, bl = src[0], src[1], src[2], src[3]
            dst_w = int(round(max(float(np.linalg.norm(tr - tl)), float(np.linalg.norm(br - bl)))))
            dst_h = int(round(max(float(np.linalg.norm(bl - tl)), float(np.linalg.norm(br - tr)))))
            if 120 <= dst_w <= 3840 and 80 <= dst_h <= 2160:
                ar = dst_w / float(max(1, dst_h))
                if 0.25 <= ar <= 5.0:
                    dst = np.array(
                        [[0.0, 0.0], [dst_w - 1.0, 0.0], [dst_w - 1.0, dst_h - 1.0], [0.0, dst_h - 1.0]],
                        dtype=np.float32,
                    )
                    mat = cv2.getPerspectiveTransform(src, dst)
                    warped = cv2.warpPerspective(
                        bgr_frame,
                        mat,
                        (dst_w, dst_h),
                        flags=cv2.INTER_CUBIC,
                        borderMode=cv2.BORDER_REPLICATE,
                    )
                    if warped is not None and warped.size > 0:
                        return warped
        except Exception:
            pass

    rect = roi.get("rect")
    if not rect or len(rect) != 4:
        return bgr_frame
    x1, y1, x2, y2 = [int(v) for v in rect]
    x1 = max(0, min(w - 1, x1))
    y1 = max(0, min(h - 1, y1))
    x2 = max(x1 + 1, min(w, x2))
    y2 = max(y1 + 1, min(h, y2))
    if (x2 - x1) < 120 or (y2 - y1) < 80:
        return bgr_frame
    return np.ascontiguousarray(bgr_frame[y1:y2, x1:x2])


class AsyncVisionAnalyzer:
    """
    Background vision worker that inspects a snapshot every ~1.5 - 1.8 seconds.
    Zero impact on camera framerate or audio transcription.
    """

    def __init__(
        self,
        slides_dir: Path,
        avatars_dir: Path,
        poll_interval: float = 1.6,
    ):
        self.slides_dir = Path(slides_dir)
        self.avatars_dir = Path(avatars_dir)
        self.slides_dir.mkdir(parents=True, exist_ok=True)
        self.avatars_dir.mkdir(parents=True, exist_ok=True)
        self.poll_interval = poll_interval

        # Neural Face Models
        self._face_detector = None
        self._face_recognizer = None
        self._init_neural_face_models()

        # Fallback Haar Cascade
        self._face_cascade = None
        if self._face_detector is None and hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
            try:
                xml_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
                cc = cv2.CascadeClassifier(xml_path)
                if not cc.empty():
                    self._face_cascade = cc
            except Exception:
                self._face_cascade = None

        # Tracked Faces in this session:
        # [{"face_id": 1, "feature": np.ndarray(128,), "features": [np.ndarray], "avatar_path": str, ...}]
        self.tracked_faces: List[Dict[str, object]] = []
        # Timestamped face timeline: [{"t": elapsed_sec, "faces": [{"face_id": int, "avatar_path": str, "area": float, "mouth_motion": float}]}]
        self.face_timeline: List[Dict[str, object]] = []
        self._pending_new_faces: List[Dict[str, object]] = []

        self._ocr_engine = None
        self._ocr_lock = threading.Lock()
        self._slides_lock = threading.Lock()
        self._face_lock = threading.Lock()
        self._clock_lock = threading.Lock()
        self._ocr_executor: Optional[ThreadPoolExecutor] = None
        self._slide_ocr_future = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self.is_paused: bool = False
        self._frame_provider: Optional[Callable[[], Optional[np.ndarray]]] = None
        self._slide_frame_provider: Optional[Callable[[], Optional[np.ndarray]]] = None
        self._clock_provider: Optional[Callable[[], float]] = None
        self._slide_source: str = "screen"  # "screen", "camera", or "none"
        self._start_ts: float = 0.0
        self._start_mono: float = 0.0
        self._paused_total_sec: float = 0.0
        self._pause_started_mono: Optional[float] = None

        self.has_face: bool = False
        self.has_text: bool = False
        self.latest_avatar_path: Optional[str] = None
        self.is_single_face_active: bool = False
        self.auto_dewarp: bool = True
        self.enable_ocr_slides: bool = True
        self.latest_text_roi: Optional[Dict[str, object]] = None
        self._last_mouth_state: Dict[int, float] = {}
        self._face_poll_interval: float = 0.60
        self._last_slide_poll_ts: float = 0.0

        self._last_ocr_gray: Optional[np.ndarray] = None
        self._last_ocr_text: str = ""
        self._last_ocr_time: float = 0.0
        self._recent_slides_sig: List[Tuple[str, Optional[np.ndarray]]] = []
        self._last_slide_save_ts: float = -999.0
        self._roi_miss_streak: int = 0
        self.captured_slides: List[Dict[str, object]] = []

        # Callbacks
        # (has_face, has_text, active_avatar_path)
        self.on_status_updated: Optional[Callable[[bool, bool, Optional[str]], None]] = None
        self.on_slide_captured: Optional[Callable[[Dict[str, object]], None]] = None
        self.on_text_roi_updated: Optional[Callable[[Optional[Dict[str, object]]], None]] = None

    def get_slides_count(self) -> int:
        with self._slides_lock:
            return len(self.captured_slides)

    def get_slides_snapshot(self) -> List[Dict[str, object]]:
        with self._slides_lock:
            return [dict(s) for s in self.captured_slides]

    def _init_neural_face_models(self) -> None:
        """Initializes OpenVINO NPU (preferred) or OpenCV CPU YuNet detector and SFace recognizer."""
        self._ov_yunet = None
        if YUNET_MODEL.exists():
            try:
                from meeting_copilot.core.ov_accelerator import get_npu_yunet_detector
                self._ov_yunet = get_npu_yunet_detector(YUNET_MODEL)
            except Exception as e:
                print(f"[Vision] YuNet NPU init fallback: {e}")
                self._ov_yunet = None
            if hasattr(cv2, "FaceDetectorYN"):
                try:
                    self._face_detector = _create_yunet_detector(
                        YUNET_MODEL,
                        input_size=(640, 360),
                        score_threshold=0.55,
                        nms_threshold=0.30,
                        top_k=10,
                    )
                except Exception as e:
                    print(f"[Vision] YuNet CPU init error: {e}")
                    self._face_detector = None

        if SFACE_MODEL.exists() and hasattr(cv2, "FaceRecognizerSF"):
            try:
                cv_rec = _create_sface_recognizer(SFACE_MODEL)
                try:
                    from meeting_copilot.core.ov_accelerator import get_npu_sface_recognizer
                    self._face_recognizer = get_npu_sface_recognizer(SFACE_MODEL, cv_rec) or cv_rec
                except Exception:
                    self._face_recognizer = cv_rec
            except Exception as e:
                print(f"[Vision] SFace init error: {e}")
                self._face_recognizer = None

    def _ensure_ocr(self):
        if self._ocr_engine is not None:
            return
        with self._ocr_lock:
            if self._ocr_engine is not None:
                return
            try:
                from rapidocr_onnxruntime import RapidOCR
                ocr = RapidOCR()
                try:
                    from meeting_copilot.core.ov_accelerator import inject_rapidocr_npu
                    summary = inject_rapidocr_npu(ocr)
                    print(f"[Vision] OpenVINO device summary: {summary}")
                except Exception as e:
                    print(f"[Vision] RapidOCR NPU injection skipped: {e}")
                self._ocr_engine = ocr
            except Exception:
                self._ocr_engine = False

    def _get_elapsed_sec(self) -> float:
        """
        Returns active session elapsed seconds aligned with audio recording clock.
        Uses injected clock_provider when supplied; otherwise uses a pause-aware monotonic stopwatch.
        """
        if callable(self._clock_provider):
            try:
                return max(0.0, float(self._clock_provider()))
            except Exception:
                pass
        with self._clock_lock:
            if self._start_mono <= 0.0:
                return 0.0
            now_m = time.monotonic()
            paused = self._paused_total_sec
            if self._pause_started_mono is not None:
                paused += max(0.0, now_m - self._pause_started_mono)
            return max(0.0, (now_m - self._start_mono) - paused)

    def start(
        self,
        frame_provider: Optional[Callable[[], Optional[np.ndarray]]] = None,
        slide_frame_provider: Optional[Callable[[], Optional[np.ndarray]]] = None,
        slide_source: str = "screen",
        clock_provider: Optional[Callable[[], float]] = None,
    ) -> None:
        self._frame_provider = frame_provider
        self._slide_frame_provider = slide_frame_provider
        self._slide_source = slide_source
        self._clock_provider = clock_provider
        self.is_paused = False
        with self._clock_lock:
            self._start_ts = time.time()
            self._start_mono = time.monotonic()
            self._paused_total_sec = 0.0
            self._pause_started_mono = None
        self._stop_event.clear()
        with self._slides_lock:
            self.captured_slides = []
            self._last_ocr_gray = None
            self._last_ocr_text = ""
            self._last_ocr_time = 0.0
            self._recent_slides_sig = []
            self._last_slide_save_ts = -999.0
            self._roi_miss_streak = 0
        with self._face_lock:
            self.tracked_faces = []
            self.face_timeline = []
            self._pending_new_faces = []
            self._last_mouth_state = {}
            self.latest_avatar_path = None
        self._last_slide_poll_ts = 0.0
        self.has_face = False
        self.has_text = False
        self.latest_text_roi = None
        self._slide_ocr_future = None
        if self._ocr_executor is not None:
            try:
                self._ocr_executor.shutdown(wait=False)
            except Exception:
                pass
        self._ocr_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="VisionOCR")
        if self._slide_source != "none":
            # Warm up RapidOCR asynchronously so the first face poll NEVER stalls for 1-5s
            try:
                self._ocr_executor.submit(self._ensure_ocr)
            except Exception:
                pass
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def set_paused(self, paused: bool) -> None:
        """Pause or resume vision extraction while keeping monotonic elapsed clock paused in lockstep."""
        paused_b = bool(paused)
        with self._clock_lock:
            now_m = time.monotonic()
            if paused_b and not self.is_paused:
                self._pause_started_mono = now_m
            elif (not paused_b) and self.is_paused:
                if self._pause_started_mono is not None:
                    self._paused_total_sec += max(0.0, now_m - self._pause_started_mono)
                    self._pause_started_mono = None
            self.is_paused = paused_b

    def stop(self) -> List[Dict[str, object]]:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.5)
        if self._ocr_executor is not None:
            try:
                self._ocr_executor.shutdown(wait=True, cancel_futures=False)
            except Exception:
                pass
            self._ocr_executor = None
        self._slide_ocr_future = None
        return self.get_slides_snapshot()

    def _worker(self) -> None:
        # Do NOT call self._ensure_ocr() synchronously here — face tracking starts immediately!
        while not self._stop_event.is_set():
            time.sleep(self._face_poll_interval)
            if self._stop_event.is_set():
                break
            if self.is_paused:
                continue

            now = time.monotonic()
            do_slides = (
                self.enable_ocr_slides
                and self._slide_source != "none"
                and (now - self._last_slide_poll_ts) >= max(1.2, self.poll_interval)
            )
            if do_slides:
                self._last_slide_poll_ts = now

            cam_frame = self._frame_provider() if self._frame_provider else None
            slide_frame = None
            if do_slides:
                if self._slide_source == "screen" and self._slide_frame_provider:
                    slide_frame = self._slide_frame_provider()
                elif self._slide_source == "camera" and cam_frame is not None:
                    slide_frame = cam_frame

            if cam_frame is None and slide_frame is None:
                continue

            try:
                self._analyze_single_frame(
                    cam_frame.copy() if cam_frame is not None else None,
                    slide_frame.copy() if slide_frame is not None else None,
                )
            except Exception as e:
                print(f"[Vision] Frame analysis error: {e}")

    @staticmethod
    def _rect_iou(r1: Tuple[float, float, float, float], r2: Tuple[float, float, float, float]) -> float:
        ix1 = max(float(r1[0]), float(r2[0]))
        iy1 = max(float(r1[1]), float(r2[1]))
        ix2 = min(float(r1[2]), float(r2[2]))
        iy2 = min(float(r1[3]), float(r2[3]))
        iw = max(0.0, ix2 - ix1)
        ih = max(0.0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0.0:
            return 0.0
        a1 = max(0.0, (float(r1[2]) - float(r1[0])) * (float(r1[3]) - float(r1[1])))
        a2 = max(0.0, (float(r2[2]) - float(r2[0])) * (float(r2[3]) - float(r2[1])))
        return inter / max(1e-6, a1 + a2 - inter)

    def _smooth_live_roi(self, roi: Dict[str, object]) -> Dict[str, object]:
        """Applies lightweight EMA (alpha=0.55 when IoU >= 0.55) to eliminate live green-box flicker."""
        prev = self.latest_text_roi
        if not prev:
            return dict(roi)
        if prev.get("is_dual") != roi.get("is_dual") or prev.get("lens_idx") != roi.get("lens_idx"):
            return dict(roi)
        pr = prev.get("norm_rect")
        cr = roi.get("norm_rect")
        if not pr or not cr or len(pr) != 4 or len(cr) != 4:
            return dict(roi)
        if self._rect_iou(pr, cr) < 0.55:
            return dict(roi)
        alpha = 0.55
        out = dict(roi)
        out["norm_rect"] = tuple(
            alpha * float(c_v) + (1.0 - alpha) * float(p_v)
            for p_v, c_v in zip(pr, cr)
        )
        pq = prev.get("norm_quad")
        cq = roi.get("norm_quad")
        if pq and cq and len(pq) == 4 and len(cq) == 4:
            out["norm_quad"] = [
                [
                    alpha * float(c_pt[0]) + (1.0 - alpha) * float(p_pt[0]),
                    alpha * float(c_pt[1]) + (1.0 - alpha) * float(p_pt[1]),
                ]
                for p_pt, c_pt in zip(pq, cq)
            ]
        return out

    @staticmethod
    def _is_valid_auto_slide_roi(roi: Optional[Dict[str, object]], is_camera: bool) -> bool:
        """
        Strict structure gate for background auto-capture:
        - Rejects subtitle strips, corner watermarks, and occluded giant stage-signage gibberish.
        - Requires either (>= 3 non-subtitle lines spanning >= 12% lens height & >= 15 substantive chars),
          OR a validated board/screen quad with >= 2 lines & >= 18 substantive chars.
        """
        if not roi:
            return False
        lines = int(roi.get("line_count", 0) or 0)
        chars = int(roi.get("char_count", 0) or 0)
        avg_conf = float(roi.get("avg_conf", 0.0) or 0.0)
        v_span = float(roi.get("v_span", 0.0) or 0.0)
        med_bh = float(roi.get("med_box_h_ratio", 0.0) or 0.0)
        has_quad = bool(roi.get("has_board_quad", False))

        if chars < 15:
            return False
        if lines < 3 and avg_conf < 0.65:
            return False
        # Reject giant occluded stage-backdrop signage (1-2 lines of oversized backlit letters)
        if is_camera and lines <= 2 and med_bh >= 0.13:
            return False
        if lines >= 3 and v_span >= 0.12 and avg_conf >= 0.55:
            return True
        if has_quad and lines >= 2 and chars >= 18 and avg_conf >= 0.55:
            return True
        return False

    def _run_slide_ocr_task(self, slide_bgr_frame: np.ndarray, elapsed: float, frame_diff: float = 0.0) -> None:
        """Runs slide/whiteboard OCR asynchronously off the 0.6s face-polling thread."""
        try:
            self._ensure_ocr()
            if not self._ocr_engine:
                return
            is_cam = (self._slide_source == "camera")
            _, _, ocr_boxes = self._extract_text_and_boxes_robust(
                slide_bgr_frame, is_camera=is_cam, fast_mode=True
            )
            roi = compute_effective_text_roi(
                slide_bgr_frame, ocr_boxes, enable_dewarp=self.auto_dewarp, auto_mode=True
            ) if ocr_boxes else None

            if self._is_valid_auto_slide_roi(roi, is_camera=is_cam):
                self._roi_miss_streak = 0
                self.has_text = True
                smoothed_roi = self._smooth_live_roi(roi)
                self.latest_text_roi = smoothed_roi
                if self.on_text_roi_updated:
                    try:
                        self.on_text_roi_updated(dict(smoothed_roi))
                    except Exception:
                        pass

                # 1-tick stability check: do not auto-capture while frame diff is mid-spike (camera pan/motion)
                if is_cam and frame_diff >= 0.14:
                    return

                non_sub_text = str(roi.get("content_text") or "").strip()
                h_img, w_img = slide_bgr_frame.shape[:2]
                if roi.get("is_dual"):
                    half_w = w_img // 2
                    lx0 = 0 if int(roi.get("lens_idx", 0)) == 0 else half_w
                    lx1 = half_w if int(roi.get("lens_idx", 0)) == 0 else w_img
                else:
                    lx0, lx1 = 0, w_img
                cur_dhash = _compute_dhash_top85(slide_bgr_frame, lx0, lx1)

                # Rolling 5-slide text + visual dHash deduplication + 4.5s cooldown
                with self._slides_lock:
                    recent = list(self._recent_slides_sig[-5:])
                    last_save_ts = float(self._last_slide_save_ts)

                max_text_sim = 0.0
                min_hash_dist = 999
                for prev_txt, prev_hash in recent:
                    tsim = self._text_similarity(non_sub_text, prev_txt)
                    if tsim > max_text_sim:
                        max_text_sim = tsim
                    hd = _dhash_hamming(cur_dhash, prev_hash)
                    if hd < min_hash_dist:
                        min_hash_dist = hd

                if max_text_sim >= 0.72 or min_hash_dist <= 10:
                    return

                dt_since_save = elapsed - last_save_ts
                if dt_since_save < 4.5:
                    # Only bypass cooldown on an unmistakable full slide flip
                    if not (max_text_sim < 0.45 and min_hash_dist > 18):
                        return

                self._last_ocr_text = non_sub_text
                saved = self._save_verified_slide(slide_bgr_frame, elapsed, non_sub_text, roi=roi)
                if saved is not None:
                    with self._slides_lock:
                        self._recent_slides_sig.append((non_sub_text, cur_dhash))
                        if len(self._recent_slides_sig) > 5:
                            self._recent_slides_sig = self._recent_slides_sig[-5:]
                        self._last_slide_save_ts = elapsed
            else:
                self._roi_miss_streak += 1
                if self._roi_miss_streak >= 2:
                    self.has_text = False
                    if self.latest_text_roi is not None:
                        self.latest_text_roi = None
                        if self.on_text_roi_updated:
                            try:
                                self.on_text_roi_updated(None)
                            except Exception:
                                pass
        except Exception as e:
            print(f"[Vision] Async slide OCR error: {e}")

    def _analyze_single_frame(
        self,
        cam_bgr_frame: Optional[np.ndarray],
        slide_bgr_frame: Optional[np.ndarray] = None,
    ) -> None:
        now = time.monotonic()
        elapsed = self._get_elapsed_sec()

        # 1. Multi-Person Neural Face Detection & Tracking (scans both lenses in dual-camera mode)
        active_avatar = None
        if cam_bgr_frame is not None:
            fh, fw = cam_bgr_frame.shape[:2]
            if fw >= int(fh * 2.15):
                half_w = fw // 2
                left_faces = self._detect_faces_yunet(cam_bgr_frame[:, :half_w])
                right_faces = self._detect_faces_yunet(cam_bgr_frame[:, half_w:])
                detected_faces = list(left_faces)
                for rf in right_faces:
                    rx = rf[0]
                    rw = rf[2]
                    if rx < 8 or (rx + rw) > (half_w - 8):
                        continue
                    rf_full = rf.copy()
                    rf_full[0] += half_w
                    for k in range(4, 14, 2):
                        rf_full[k] += half_w
                    detected_faces.append(rf_full)
            else:
                detected_faces = self._detect_faces_yunet(cam_bgr_frame)

            valid_detected = []
            for f in detected_faces:
                w, h = float(f[2]), float(f[3])
                score = float(f[14]) if len(f) >= 15 else 0.8
                ms = min(w, h)
                req_sc = 0.74 if ms >= 44.0 else (0.80 if ms >= 34.0 else (0.85 if ms >= 26.0 else 2.0))
                if not (h > 0.0 and 0.65 <= (w / h) <= 1.45 and score >= req_sc):
                    continue
                if len(f) >= 14 and float(np.any(f[4:14] != 0.0)):
                    avg_eye_y = (float(f[5]) + float(f[7])) * 0.5
                    nose_y = float(f[9])
                    avg_mouth_y = (float(f[11]) + float(f[13])) * 0.5
                    if not (avg_eye_y < nose_y < avg_mouth_y):
                        continue
                valid_detected.append(f)
            detected_faces = valid_detected

            self.has_face = len(detected_faces) > 0
            if self.has_face:
                rgb_frame = cv2.cvtColor(cam_bgr_frame, cv2.COLOR_BGR2RGB)
                active_avatar = self._update_face_tracks(cam_bgr_frame, rgb_frame, detected_faces, now, elapsed_sec=elapsed)
                if active_avatar:
                    with self._face_lock:
                        self.latest_avatar_path = active_avatar
            else:
                self.is_single_face_active = False
                active_avatar = None
                # Record 0-face observation so window queries know when NO face was visible
                with self._face_lock:
                    self.face_timeline.append({"t": round(elapsed, 2), "faces": []})
                    if len(self.face_timeline) > 7200:
                        self.face_timeline = self.face_timeline[-7200:]
        else:
            self.has_face = False
            self.is_single_face_active = False

        # 2. Check if slide/whiteboard scene has changed or periodic timer elapsed (non-blocking)
        if slide_bgr_frame is not None and self._slide_source != "none":
            small = cv2.resize(slide_bgr_frame, (480, 270))
            if len(small.shape) == 3 and small.shape[2] == 3:
                gray_small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            elif len(small.shape) == 3 and small.shape[2] == 4:
                gray_small = cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY)
            else:
                gray_small = small
            should_check_ocr = False
            diff = 0.0
            time_since_ocr = now - getattr(self, "_last_ocr_time", 0.0)

            if self._last_ocr_gray is None:
                should_check_ocr = True
            elif self._slide_source == "camera":
                diff = float(np.mean(np.abs(gray_small.astype(np.float32) - self._last_ocr_gray.astype(np.float32))) / 255.0)
                if time_since_ocr >= 5.5 or (time_since_ocr >= 2.0 and diff >= 0.045):
                    should_check_ocr = True
            else:
                diff = float(np.mean(np.abs(gray_small.astype(np.float32) - self._last_ocr_gray.astype(np.float32))) / 255.0)
                if diff >= 0.06 or time_since_ocr >= 10.0:
                    should_check_ocr = True

            ocr_busy = (self._slide_ocr_future is not None and not self._slide_ocr_future.done())
            if should_check_ocr and self._ocr_engine and not ocr_busy:
                self._last_ocr_gray = gray_small
                self._last_ocr_time = now
                if self._ocr_executor is not None:
                    self._slide_ocr_future = self._ocr_executor.submit(
                        self._run_slide_ocr_task, slide_bgr_frame, elapsed, diff
                    )
                else:
                    self._run_slide_ocr_task(slide_bgr_frame, elapsed, diff)
        else:
            self.has_text = False

        if self.on_status_updated:
            try:
                self.on_status_updated(self.has_face, self.has_text, active_avatar)
            except Exception:
                pass

    def _detect_faces_yunet(self, bgr_frame: np.ndarray) -> List[np.ndarray]:
        """Detects all faces in frame using OpenVINO NPU YuNet (preferred) or OpenCV CPU YuNet."""
        H, W = bgr_frame.shape[:2]
        if H < 16 or W < 16:
            return []
        ov_yunet = getattr(self, "_ov_yunet", None)
        if ov_yunet is not None:
            try:
                return ov_yunet.detect(bgr_frame, score_threshold=0.55, nms_threshold=0.30, top_k=10)
            except Exception as e:
                print(f"[Vision] YuNet NPU runtime fallback to CPU: {e}")
                self._ov_yunet = None
        if self._face_detector is not None:
            scale = min(960.0 / W, 540.0 / H, 1.0)
            proc_w = max(32, int(round(W * scale)))
            proc_h = max(32, int(round(H * scale)))
            scaled_bgr = bgr_frame if (proc_w == W and proc_h == H) else cv2.resize(bgr_frame, (proc_w, proc_h))
            with self._face_lock:
                self._face_detector.setInputSize((proc_w, proc_h))
                _, faces = self._face_detector.detect(scaled_bgr)
            if faces is None or len(faces) == 0:
                return []

            # Scale coordinate boxes back to original resolution
            sx, sy = W / float(proc_w), H / float(proc_h)
            scaled_faces = []
            for f in faces:
                sf = f.copy()
                sf[0] *= sx
                sf[1] *= sy
                sf[2] *= sx
                sf[3] *= sy
                for k in range(4, 14, 2):
                    sf[k] *= sx
                    sf[k + 1] *= sy
                scaled_faces.append(sf)
            return scaled_faces

        # Fallback to Haar Cascade
        if self._face_cascade is not None:
            gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
            scale = min(480.0 / W, 360.0 / H, 1.0)
            sw = max(48, int(round(W * scale)))
            sh = max(48, int(round(H * scale)))
            small = gray if (sw == W and sh == H) else cv2.resize(gray, (sw, sh))
            faces = self._face_cascade.detectMultiScale(small, scaleFactor=1.15, minNeighbors=5, minSize=(32, 32))
            if len(faces) == 0:
                return []
            sx, sy = W / float(sw), H / float(sh)
            synth_faces = []
            for fx, fy, fw, fh in faces:
                row = np.zeros(15, dtype=np.float32)
                row[:4] = [fx * sx, fy * sy, fw * sx, fh * sy]
                row[14] = 0.90
                synth_faces.append(row)
            return synth_faces

        return []

    def _update_face_tracks(
        self,
        bgr_frame: np.ndarray,
        rgb_frame: np.ndarray,
        faces: List[np.ndarray],
        timestamp: float,
        elapsed_sec: Optional[float] = None,
    ) -> Optional[str]:
        """
        Matches detected faces with session tracked faces, crops avatars,
        and determines the most active speaking face.
        """
        H, W = bgr_frame.shape[:2]
        face_scores = []

        with self._face_lock:
            for f in faces:
                x, y, w, h = f[:4]
                if w < 22 or h < 22:
                    continue

                # Compute L2-normalized SFace 128-dim feature if recognizer available
                feature = None
                if self._face_recognizer is not None:
                    try:
                        aligned = self._face_recognizer.alignCrop(bgr_frame, f)
                        raw_feat = self._face_recognizer.feature(aligned)
                        if raw_feat is not None:
                            nrm = float(np.linalg.norm(raw_feat))
                            feature = (raw_feat / nrm).astype(np.float32) if nrm > 1e-6 else raw_feat
                    except Exception:
                        feature = None

                # Match against multi-pose SFace gallery (strict 0.36 cosine floor + centroid guard against chaining)
                matched_track = None
                best_sim = -1.0
                if feature is not None and self._face_recognizer is not None:
                    for track in self.tracked_faces:
                        gallery = track.get("features") or ([track["feature"]] if track.get("feature") is not None else [])
                        if not gallery:
                            continue
                        sim = max(
                            float(self._face_recognizer.match(feature, ref, cv2.FaceRecognizerSF_FR_COSINE))
                            for ref in gallery
                        )
                        if len(gallery) >= 2 and track.get("feature") is not None:
                            cent_sim = float(self._face_recognizer.match(feature, track["feature"], cv2.FaceRecognizerSF_FR_COSINE))
                            if cent_sim < 0.30:
                                continue
                        if sim > best_sim:
                            best_sim = sim
                            matched_track = track
                    if best_sim < 0.36:
                        matched_track = None
                    elif matched_track is not None and best_sim >= 0.40:
                        # L2-normalized EMA anchor + diverse multi-pose gallery (up to 6 poses)
                        blended = 0.85 * matched_track["feature"] + 0.15 * feature
                        bn = float(np.linalg.norm(blended))
                        if bn > 1e-6:
                            matched_track["feature"] = (blended / bn).astype(np.float32)
                        gal = matched_track.setdefault("features", [matched_track["feature"]])
                        if len(gal) < 6 and best_sim < 0.78:
                            gal.append(feature)

                # Spatial proximity fallback: ONLY when feature is missing OR SFace similarity is compatible (>= 0.28)
                # If SFace confirmed best_sim < 0.28, they are mathematically different persons - NEVER merge!
                if matched_track is None and len(self.tracked_faces) > 0:
                    if feature is None or best_sim >= 0.28:
                        for track in self.tracked_faces:
                            if (timestamp - track.get("last_seen", 0.0)) <= 2.5:
                                ox, oy, ow, oh = track.get("last_box", (0, 0, 0, 0))
                                dist = float(np.hypot((x + w / 2.0) - (ox + ow / 2.0), (y + h / 2.0) - (oy + oh / 2.0)))
                                if dist < 65.0:
                                    matched_track = track
                                    break
                    if matched_track is not None and matched_track.get("feature") is None and feature is not None:
                        matched_track["feature"] = feature
                        matched_track["features"] = [feature]

                prev_b = matched_track.get("last_box") if matched_track is not None else None
                quality = evaluate_face_quality(rgb_frame, f, prev_box=prev_b)

                if matched_track is None:
                    det_score = float(f[14]) if len(f) >= 15 else 0.85
                    if det_score < 0.64:
                        continue
                    # 2-frame confirmation gate for 2nd+ face tracks: blocks 1-frame video cross-dissolve /
                    # motion-blur ghosts (including dual-camera same-frame duplicates) from spawning bogus avatars.
                    confirmed_backfill = None
                    if len(self.tracked_faces) >= 1:
                        pending_list = getattr(self, "_pending_new_faces", None)
                        if pending_list is None:
                            pending_list = []
                            self._pending_new_faces = pending_list
                        # Prune stale pending candidates (> 4.0s old)
                        pending_list[:] = [p for p in pending_list if (timestamp - float(p["ts"])) <= 4.0]
                        cand_cx, cand_cy = float(x + w / 2.0), float(y + h / 2.0)
                        confirmed_idx = -1
                        for p_idx, p in enumerate(pending_list):
                            # Require a DISTINCT frame (>= 0.25s later) so dual-camera left+right views
                            # of a single transition frame cannot self-confirm in 1 frame.
                            if (timestamp - float(p["ts"])) < 0.25:
                                continue
                            p_feat = p.get("feature")
                            p_box = p["box"]
                            p_cx, p_cy = p_box[0] + p_box[2] / 2.0, p_box[1] + p_box[3] / 2.0
                            p_dist = float(np.hypot(cand_cx - p_cx, cand_cy - p_cy))
                            sim_ok = False
                            if feature is not None and p_feat is not None and self._face_recognizer is not None:
                                try:
                                    sim_p = float(self._face_recognizer.match(feature, p_feat, cv2.FaceRecognizerSF_FR_COSINE))
                                    if sim_p >= 0.34 or (sim_p >= 0.25 and p_dist < 85.0):
                                        sim_ok = True
                                except Exception:
                                    pass
                            elif p_dist < 75.0:
                                sim_ok = True
                            if sim_ok:
                                confirmed_idx = p_idx
                                break
                        if confirmed_idx < 0:
                            pending_list.append({
                                "feature": feature,
                                "box": (float(x), float(y), float(w), float(h)),
                                "ts": float(timestamp),
                                "quality": float(quality),
                                "tl_idx": len(self.face_timeline),
                                "area": round(float(w * h), 1),
                            })
                            continue
                        confirmed_backfill = pending_list.pop(confirmed_idx)
                    new_id = max((int(t.get("face_id", 0)) for t in self.tracked_faces), default=0) + 1
                    avatar_path = self.avatars_dir / f"speaker_{new_id}.png"
                    saved_path = crop_round_avatar(rgb_frame, (x, y, w, h), avatar_path)
                    matched_track = {
                        "face_id": new_id,
                        "feature": feature,
                        "features": [feature] if feature is not None else [],
                        "avatar_path": saved_path,
                        "best_quality": quality,
                        "last_box": (x, y, w, h),
                        "last_seen": timestamp,
                        "last_avatar_ts": timestamp,
                    }
                    self.tracked_faces.append(matched_track)
                    # Backfill confirmed Frame 1 into face_timeline so short 1.5-2.5s guest turns get full coverage
                    if confirmed_backfill is not None and saved_path:
                        bf_idx = int(confirmed_backfill.get("tl_idx", -1))
                        if 0 <= bf_idx < len(self.face_timeline) and (timestamp - float(confirmed_backfill.get("ts", 0.0))) <= 2.5:
                            bf_faces = self.face_timeline[bf_idx]["faces"]
                            if not any(int(item.get("face_id", -1)) == new_id for item in bf_faces):
                                bf_faces.append({
                                    "face_id": int(new_id),
                                    "avatar_path": str(saved_path),
                                    "area": float(confirmed_backfill.get("area", w * h)),
                                    "mouth_motion": 0.0,
                                })
                else:
                    matched_track["last_seen"] = timestamp
                    matched_track["last_box"] = (x, y, w, h)
                    # Identity guard: NEVER overwrite avatar PNG when feature is None; require SFace >= 0.40
                    same_person_for_upgrade = (feature is not None and best_sim >= 0.40)
                    if same_person_for_upgrade and quality > (matched_track.get("best_quality", 0.0) + 1.5) and matched_track.get("avatar_path"):
                        av_file = Path(matched_track["avatar_path"])
                        crop_round_avatar(rgb_frame, (x, y, w, h), av_file)
                        matched_track["best_quality"] = quality
                        matched_track["last_avatar_ts"] = timestamp

                mouth_act = 0.0
                if len(f) >= 14:
                    mouth_w = np.hypot(f[12] - f[10], f[13] - f[11])
                    eye_w = max(1.0, np.hypot(f[6] - f[4], f[7] - f[5]))
                    mouth_ratio = mouth_w / eye_w
                    fid = matched_track["face_id"]
                    last_r = self._last_mouth_state.get(fid, mouth_ratio)
                    mouth_act = abs(mouth_ratio - last_r) * 10.0
                    self._last_mouth_state[fid] = mouth_ratio

                area = float(w * h)
                total_score = area + mouth_act * 25000.0
                face_scores.append((total_score, matched_track["avatar_path"], matched_track["face_id"], area, mouth_act))

            # Always record timestamped observation (including 0-face frames) using pause-aware elapsed clock
            obs_elapsed = round(max(0.0, float(elapsed_sec if elapsed_sec is not None else self._get_elapsed_sec())), 2)
            seen_fids = set()
            frame_faces = []
            for _, av_p, fid, area, m_act in face_scores:
                if fid not in seen_fids and av_p:
                    seen_fids.add(fid)
                    frame_faces.append({
                        "face_id": int(fid),
                        "avatar_path": str(av_p),
                        "area": round(float(area), 1),
                        "mouth_motion": round(float(m_act), 4),
                    })
            self.face_timeline.append({"t": obs_elapsed, "faces": frame_faces})
            if len(self.face_timeline) > 7200:
                self.face_timeline = self.face_timeline[-7200:]

        if not face_scores:
            self.is_single_face_active = False
            return None

        # Only treat the camera face as an unambiguous speaker hint when exactly 1 face is in frame.
        self.is_single_face_active = (len(face_scores) == 1)
        face_scores.sort(key=lambda item: item[0], reverse=True)
        return face_scores[0][1]

    def get_unambiguous_face_avatar(self) -> Optional[str]:
        """Returns latest_avatar_path ONLY when a single unambiguous face is currently on screen."""
        if self.is_single_face_active and self.latest_avatar_path:
            return self.latest_avatar_path
        return None

    def get_face_timeline_snapshot(self) -> List[Dict[str, object]]:
        """Returns a thread-safe copy of the session's timestamped face timeline."""
        with self._face_lock:
            return [
                {"t": entry["t"], "faces": [dict(f) for f in entry["faces"]]}
                for entry in self.face_timeline
            ]

    def get_dominant_face_for_window(
        self,
        t_start: Optional[float] = None,
        t_end: Optional[float] = None,
    ) -> Optional[str]:
        """
        Returns the dominant unambiguous single-face avatar during [t_start, t_end] (audio elapsed sec).
        Counts multi-face & 0-face frames in the denominator so a flicker inside a multi-face window
        never pretends to be unambiguous. Tight ±0.15s pad first (±0.35s fallback only if 0 hits).
        """
        if t_start is None or t_end is None:
            return self.get_unambiguous_face_avatar()

        with self._face_lock:
            tl_snap = list(self.face_timeline)

        best_av, total_obs, multi_obs = _query_dominant_face_stats(tl_snap, float(t_start), float(t_end))
        if best_av is not None:
            return best_av
        # Only fall back to live single face when the window had ZERO observations at all (not multi-face/empty!)
        if total_obs == 0 and multi_obs == 0:
            elapsed_now = self._get_elapsed_sec()
            if abs(elapsed_now - float(t_end)) <= 2.2:
                return self.get_unambiguous_face_avatar()
        return None

    def get_avatar_for_speaker_index(self, index: int) -> Optional[str]:
        """Returns avatar file for speaker 1, 2, ..."""
        with self._face_lock:
            if 1 <= index <= len(self.tracked_faces):
                return str(self.tracked_faces[index - 1]["avatar_path"])
        p = self.avatars_dir / f"speaker_{index}.png"
        return str(p) if p.exists() else None

    @staticmethod
    def _text_similarity(t1: str, t2: str) -> float:
        """Normalized character + bigram similarity in [0.0, 1.0] ignoring spaces & punctuation."""
        import re
        c1 = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", (t1 or "").lower())
        c2 = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", (t2 or "").lower())
        if not c1 or not c2:
            return 0.0
        s1, s2 = set(c1), set(c2)
        char_j = len(s1 & s2) / float(max(len(s1), len(s2), 1))
        if len(c1) >= 2 and len(c2) >= 2:
            b1 = {c1[i:i + 2] for i in range(len(c1) - 1)}
            b2 = {c2[i:i + 2] for i in range(len(c2) - 1)}
            bi_j = len(b1 & b2) / float(max(len(b1), len(b2), 1))
            return 0.50 * char_j + 0.50 * bi_j
        return char_j

    @staticmethod
    def _is_similar_text(t1: str, t2: str) -> bool:
        return AsyncVisionAnalyzer._text_similarity(t1, t2) >= 0.72

    @staticmethod
    def _is_meaningful_auto_slide_text(combined_text: str) -> bool:
        """Filters out flickering 2-4 char OCR artifacts (like 'ALR', 'ooa', '0o') during video playback."""
        import re
        clean = re.sub(r"\s+", "", combined_text or "")
        if len(clean) < 4:
            return False
        cjk = len(re.findall(r"[\u4e00-\u9fa5]", clean))
        if cjk >= 2:
            return True
        words = re.findall(r"[A-Za-z]{3,}", combined_text or "")
        if len(words) >= 2:
            return True
        return len(clean) >= 8

    def _run_ocr_locked(self, img: np.ndarray):
        with self._ocr_lock:
            return self._ocr_engine(img)

    def _extract_text_and_boxes_robust(
        self, bgr_frame: np.ndarray, is_camera: bool = True, fast_mode: bool = False
    ) -> Tuple[str, List[str], List[Dict[str, object]]]:
        """
        Extracts text AND full-frame 4-point bounding boxes using RapidOCR:
        1. In dual-camera mode (aspect ratio >= 2.1), crops Left & Right lenses directly and maps box x-coords back
        2. Green-channel CLAHE contrast boosting when primary pass finds little text
        """
        if not self._ocr_engine:
            self._ensure_ocr()
        if not self._ocr_engine:
            return "", [], []

        h, w = bgr_frame.shape[:2]
        is_dual = w >= int(h * 2.15)
        if is_dual:
            half_w = w // 2
            candidates = [(0, 0, bgr_frame[:, :half_w]), (1, half_w, bgr_frame[:, half_w:])]
        else:
            candidates = [(0, 0, bgr_frame)]

        all_valid_lines: List[str] = []
        all_boxes: List[Dict[str, object]] = []
        conf_thresh = 0.40 if is_camera else 0.70

        for lens_idx, x_off, img in candidates:
            try:
                res, _ = self._run_ocr_locked(img)
                lines, boxes = self._filter_ocr_results_with_boxes(res, conf_thresh, x_offset=x_off, lens_idx=lens_idx)
                all_valid_lines.extend(lines)
                all_boxes.extend(boxes)
            except Exception:
                pass

        # Second pass: Green-channel CLAHE enhancement for faint markers on whiteboards
        if len("".join(all_valid_lines)) < 2 and is_camera:
            clahe_imgs = candidates[:1] if (fast_mode and is_dual) else candidates
            for lens_idx, x_off, img in clahe_imgs:
                try:
                    g = img[:, :, 1]
                    clahe = cv2.createCLAHE(clipLimit=2.8, tileGridSize=(8, 8))
                    enh = clahe.apply(g)
                    enh_bgr = cv2.cvtColor(enh, cv2.COLOR_GRAY2BGR)
                    res_enh, _ = self._run_ocr_locked(enh_bgr)
                    lines_enh, boxes_enh = self._filter_ocr_results_with_boxes(
                        res_enh, conf_thresh, x_offset=x_off, lens_idx=lens_idx
                    )
                    all_valid_lines.extend(lines_enh)
                    all_boxes.extend(boxes_enh)
                except Exception:
                    pass

        seen = set()
        unique_lines = []
        for line in all_valid_lines:
            if line not in seen:
                seen.add(line)
                unique_lines.append(line)

        combined = "\n".join(unique_lines)
        return combined, unique_lines, all_boxes

    def _extract_text_robust(
        self, bgr_frame: np.ndarray, is_camera: bool = True, fast_mode: bool = False
    ) -> Tuple[str, List[str]]:
        combined, unique_lines, _ = self._extract_text_and_boxes_robust(
            bgr_frame, is_camera=is_camera, fast_mode=fast_mode
        )
        return combined, unique_lines

    @staticmethod
    def _filter_ocr_results_with_boxes(
        res, min_conf: float = 0.40, x_offset: int = 0, lens_idx: int = 0
    ) -> Tuple[List[str], List[Dict[str, object]]]:
        if not res:
            return [], []
        lines: List[str] = []
        boxes: List[Dict[str, object]] = []
        for item in res:
            if len(item) >= 3:
                raw_box = item[0]
                txt = str(item[1]).strip()
                conf = float(item[2])
                if conf >= min_conf and len(txt) >= 2:
                    lines.append(txt)
                    try:
                        pts = np.array(raw_box, dtype=np.float32).reshape(-1, 2)
                        if pts.shape[0] >= 4:
                            pts[:, 0] += float(x_offset)
                            boxes.append({
                                "pts": pts,
                                "text": txt,
                                "conf": conf,
                                "lens_idx": lens_idx,
                            })
                    except Exception:
                        pass
        return lines, boxes

    @staticmethod
    def _filter_ocr_results(res, min_conf: float = 0.40) -> List[str]:
        lines, _ = AsyncVisionAnalyzer._filter_ocr_results_with_boxes(res, min_conf=min_conf)
        return lines

    def force_capture_slide(self, source_frame: Optional[np.ndarray] = None) -> Optional[Dict[str, object]]:
        """Synchronous manual capture helper (kept for compatibility)."""
        self._ensure_ocr()
        frame = source_frame
        if frame is None and self._frame_provider:
            frame = self._frame_provider()
        if frame is None:
            return None

        elapsed = self._get_elapsed_sec()

        combined_text, _, ocr_boxes = self._extract_text_and_boxes_robust(frame, is_camera=True, fast_mode=False)
        roi = compute_effective_text_roi(frame, ocr_boxes, enable_dewarp=self.auto_dewarp, auto_mode=False) if ocr_boxes else None
        # Only crop manual whiteboard photo when ROI has strong structure (>= 2 lines or validated board quad)
        crop_roi = roi if (roi is not None and (int(roi.get("line_count", 0)) >= 2 or bool(roi.get("has_board_quad", False)))) else None
        if not combined_text:
            from meeting_copilot.i18n import is_english
            combined_text = "Whiteboard / Slide Snapshot" if is_english() else "现场手写板书/线下实拍记录"

        return self._save_verified_slide(frame, elapsed, combined_text, roi=crop_roi)

    def force_capture_slide_async(
        self,
        source_frame: Optional[np.ndarray] = None,
        on_ocr_done: Optional[Callable[[Dict[str, object]], None]] = None,
    ) -> Optional[Dict[str, object]]:
        """
        Instantly (<10ms) snapshots and saves the current frame upon user click (📸 拍板书),
        then runs high-resolution OCR + auto-crop/dewarp in a background thread so UI shutter has ZERO delay.
        """
        raw_frame = source_frame
        if raw_frame is None and self._frame_provider:
            raw_frame = self._frame_provider()
        if raw_frame is None:
            return None

        frame = raw_frame.copy()
        elapsed = self._get_elapsed_sec()

        with self._slides_lock:
            slide_idx = len(self.captured_slides) + 1
            slide_filename = f"slide_{slide_idx:03d}_{int(elapsed)}s.jpg"
            slide_path = self.slides_dir / slide_filename
            write_ok = cv2_imwrite_unicode(slide_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if not write_ok:
                print(f"[Vision] Failed to write manual slide {slide_path}")
                return None

            from meeting_copilot.i18n import is_english
            en_mode = is_english()
            entry: Dict[str, object] = {
                "slide_index": slide_idx,
                "timestamp_sec": round(elapsed, 1),
                "image_path": str(slide_path.resolve()),
                "ocr_text": "Recognizing slide text..." if en_mode else "正在识别板书文字...",
            }
            self.captured_slides.append(entry)

        def _bg_ocr():
            fallback_txt = "Whiteboard / Slide Snapshot" if en_mode else "现场手写板书/线下实拍记录"
            try:
                self._ensure_ocr()
                combined_text, _, _ocr_boxes = self._extract_text_and_boxes_robust(frame, is_camera=True, fast_mode=False)
                if not combined_text:
                    combined_text = fallback_txt
                with self._slides_lock:
                    entry["ocr_text"] = combined_text
                    entry["dewarped"] = False
                    if combined_text != fallback_txt:
                        self._last_ocr_text = combined_text
                    snap_entry = dict(entry)
                if on_ocr_done:
                    try:
                        on_ocr_done(snap_entry)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[Vision] Manual OCR error: {e}")
                with self._slides_lock:
                    entry["ocr_text"] = fallback_txt

        if self._ocr_executor is not None:
            self._ocr_executor.submit(_bg_ocr)
        else:
            threading.Thread(target=_bg_ocr, daemon=True).start()
        return dict(entry)

    def _save_verified_slide(
        self,
        bgr_frame: np.ndarray,
        timestamp_sec: float,
        ocr_text: str,
        roi: Optional[Dict[str, object]] = None,
    ) -> Optional[Dict[str, object]]:
        # Always preserve the complete original frame without cropping or dewarping
        save_img = bgr_frame
        with self._slides_lock:
            slide_idx = len(self.captured_slides) + 1
            slide_filename = f"slide_{slide_idx:03d}_{int(timestamp_sec)}s.jpg"
            slide_path = self.slides_dir / slide_filename

            write_ok = cv2_imwrite_unicode(slide_path, save_img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if not write_ok:
                print(f"[Vision] Failed to write slide {slide_path}")
                return None

            entry: Dict[str, object] = {
                "slide_index": slide_idx,
                "timestamp_sec": round(timestamp_sec, 1),
                "image_path": str(slide_path.resolve()),
                "ocr_text": ocr_text,
                "dewarped": False,
            }
            self.captured_slides.append(entry)

        if self.on_slide_captured:
            try:
                self.on_slide_captured(dict(entry))
            except Exception:
                pass
        return dict(entry)


_COMPARE_FACE_LOCK = threading.Lock()
_COMPARE_DETECTOR = None
_COMPARE_OV_DETECTOR = None
_COMPARE_OV_DET_TRIED = False
_COMPARE_RECOGNIZER = None
_AVATAR_FEAT_CACHE: Dict[Tuple[str, int, int], np.ndarray] = {}


def _get_cached_avatar_feature(avatar_path: Path) -> Optional[np.ndarray]:
    """Extracts and caches the L2-normalized 128-dim SFace feature for an avatar file (NPU preferred, CPU fallback)."""
    global _COMPARE_DETECTOR, _COMPARE_OV_DETECTOR, _COMPARE_OV_DET_TRIED, _COMPARE_RECOGNIZER
    try:
        st = avatar_path.stat()
        cache_key = (str(avatar_path.resolve()), int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        return None

    with _COMPARE_FACE_LOCK:
        cached = _AVATAR_FEAT_CACHE.get(cache_key)
        if cached is not None:
            return cached

    img = cv2_imread_unicode(avatar_path)
    if img is None:
        return None
    ih, iw = img.shape[:2]
    if ih < 10 or iw < 10:
        return None

    with _COMPARE_FACE_LOCK:
        cached = _AVATAR_FEAT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        if not _COMPARE_OV_DET_TRIED and YUNET_MODEL.exists():
            _COMPARE_OV_DET_TRIED = True
            try:
                from meeting_copilot.core.ov_accelerator import get_npu_yunet_detector
                _COMPARE_OV_DETECTOR = get_npu_yunet_detector(YUNET_MODEL)
            except Exception:
                _COMPARE_OV_DETECTOR = None
        if _COMPARE_DETECTOR is None or _COMPARE_RECOGNIZER is None:
            if YUNET_MODEL.exists() and SFACE_MODEL.exists():
                if _COMPARE_DETECTOR is None:
                    _COMPARE_DETECTOR = _create_yunet_detector(
                        YUNET_MODEL, (160, 160), 0.35, 0.3, 100
                    )
                if _COMPARE_RECOGNIZER is None:
                    cv_rec = _create_sface_recognizer(SFACE_MODEL)
                    try:
                        from meeting_copilot.core.ov_accelerator import get_npu_sface_recognizer
                        _COMPARE_RECOGNIZER = get_npu_sface_recognizer(SFACE_MODEL, cv_rec) or cv_rec
                    except Exception:
                        _COMPARE_RECOGNIZER = cv_rec
        if _COMPARE_RECOGNIZER is None or (_COMPARE_OV_DETECTOR is None and _COMPARE_DETECTOR is None):
            return None

        scale = min(160.0 / iw, 160.0 / ih)
        nw, nh = max(16, int(round(iw * scale))), max(16, int(round(ih * scale)))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
        canvas = np.zeros((160, 160, 3), dtype=np.uint8)
        ox, oy = (160 - nw) // 2, (160 - nh) // 2
        canvas[oy:oy + nh, ox:ox + nw] = resized

        det = None
        if _COMPARE_OV_DETECTOR is not None:
            try:
                ov_res = _COMPARE_OV_DETECTOR.detect(canvas, score_threshold=0.35, nms_threshold=0.30, top_k=5)
                if ov_res:
                    det = ov_res
            except Exception:
                _COMPARE_OV_DETECTOR = None
        if det is None and _COMPARE_DETECTOR is not None:
            _COMPARE_DETECTOR.setInputSize((160, 160))
            _, cpu_det = _COMPARE_DETECTOR.detect(canvas)
            if cpu_det is not None and len(cpu_det) > 0:
                det = cpu_det

        if det is not None and len(det) > 0:
            aligned = _COMPARE_RECOGNIZER.alignCrop(canvas, det[0])
            feat = _COMPARE_RECOGNIZER.feature(aligned)
        else:
            # Synthetic 5-point face geometry alignment fallback (never raw unaligned resize into SFace!)
            bw, bh = float(nw), float(nh)
            f_box = np.array([
                ox + bw * 0.10, oy + bh * 0.10, bw * 0.80, bh * 0.80,
                ox + bw * 0.35, oy + bh * 0.38,
                ox + bw * 0.65, oy + bh * 0.38,
                ox + bw * 0.50, oy + bh * 0.55,
                ox + bw * 0.38, oy + bh * 0.72,
                ox + bw * 0.62, oy + bh * 0.72,
                0.90,
            ], dtype=np.float32)
            aligned = _COMPARE_RECOGNIZER.alignCrop(canvas, f_box)
            feat = _COMPARE_RECOGNIZER.feature(aligned)
        if feat is None:
            return None
        vec = feat.flatten().astype(np.float32)
        nrm = float(np.linalg.norm(vec))
        if nrm > 1e-6:
            vec /= nrm
        if len(_AVATAR_FEAT_CACHE) > 256:
            _AVATAR_FEAT_CACHE.clear()
        _AVATAR_FEAT_CACHE[cache_key] = vec
        return vec


def compare_avatar_faces(avatar_path_1: Optional[str], avatar_path_2: Optional[str]) -> float:
    """
    Compares two saved speaker avatar PNGs using cached OpenCV YuNet + SFace features.
    Returns cosine similarity in [0.0, 1.0]. >= 0.36 indicates the same person.
    """
    if not avatar_path_1 or not avatar_path_2:
        return 0.0
    if str(avatar_path_1) == str(avatar_path_2):
        return 1.0
    p1, p2 = Path(str(avatar_path_1)), Path(str(avatar_path_2))
    if not p1.exists() or not p2.exists():
        return 0.0
    try:
        f1 = _get_cached_avatar_feature(p1)
        f2 = _get_cached_avatar_feature(p2)
        if f1 is not None and f2 is not None and f1.shape == f2.shape:
            sim = float(np.dot(f1, f2))
            return max(0.0, min(1.0, sim))
    except Exception as e:
        print(f"[Vision] compare_avatar_faces error: {e}")
    return 0.0


def extract_video_face_timeline(
    mp4_path: Path,
    avatars_dir: Optional[Path] = None,
    step_sec: float = 1.0,
) -> List[Dict[str, object]]:
    """
    Extracts a lightweight timestamped face timeline from raw_camera.mp4 (at ~1fps)
    for offline audio-visual speaker diarization & optimal 1-to-1 face binding.
    Reuses existing high-res avatar PNGs in avatars_dir via SFace matching (and saves missing ones).
    """
    mp4_p = Path(mp4_path)
    if not mp4_p.exists() or not (YUNET_MODEL.exists() and SFACE_MODEL.exists()):
        return []
    cap = cv2.VideoCapture(str(mp4_p))
    if not cap.isOpened():
        return []
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        dur = total_frames / fps if fps > 0 else 0.0
        if dur < 0.5:
            return []

        ov_det = None
        try:
            from meeting_copilot.core.ov_accelerator import get_npu_yunet_detector, get_npu_sface_recognizer
            ov_det = get_npu_yunet_detector(YUNET_MODEL)
        except Exception:
            ov_det = None
        detector = None if ov_det is not None else _create_yunet_detector(YUNET_MODEL, (640, 360), score_threshold=0.58, nms_threshold=0.30, top_k=10)
        cv_rec = _create_sface_recognizer(SFACE_MODEL)
        try:
            from meeting_copilot.core.ov_accelerator import get_npu_sface_recognizer
            recognizer = get_npu_sface_recognizer(SFACE_MODEL, cv_rec) or cv_rec
        except Exception:
            recognizer = cv_rec

        # Seed tracks from existing saved avatars in avatars_dir so paths match seamlessly,
        # and allocate new IDs strictly above any existing speaker_<N>.png on disk to avoid overwrites.
        import re
        tracks: List[Dict[str, object]] = []
        max_existing_id = 0
        if avatars_dir and Path(avatars_dir).exists():
            for av_p in sorted(Path(avatars_dir).glob("*.png")):
                m_id = re.match(r"^speaker_(\d+)\.png$", av_p.name, re.IGNORECASE)
                if m_id:
                    max_existing_id = max(max_existing_id, int(m_id.group(1)))
                feat = _get_cached_avatar_feature(av_p)
                if feat is not None:
                    fid = int(m_id.group(1)) if m_id else (len(tracks) + 1)
                    max_existing_id = max(max_existing_id, fid)
                    tracks.append({
                        "face_id": fid,
                        "centroid": feat.copy(),
                        "features": [feat],
                        "avatar_path": str(av_p.resolve()),
                        "best_quality": 55.0,
                        "last_box": None,
                        "last_t": -999.0,
                    })

        def _detect_offline_single_lens(img_bgr: np.ndarray) -> List[np.ndarray]:
            if ov_det is not None:
                res = ov_det.detect(img_bgr, score_threshold=0.58, nms_threshold=0.30, top_k=10)
                return list(res) if res else []
            lh, lw = img_bgr.shape[:2]
            sc = min(640.0 / lw, 360.0 / lh, 1.0)
            pw, ph = max(32, int(round(lw * sc))), max(32, int(round(lh * sc)))
            small = cv2.resize(img_bgr, (pw, ph)) if (pw != lw or ph != lh) else img_bgr
            detector.setInputSize((pw, ph))
            _, dets = detector.detect(small)
            if dets is None or len(dets) == 0:
                return []
            sx_l, sy_l = lw / float(pw), lh / float(ph)
            out_list: List[np.ndarray] = []
            for f_item in dets:
                sf_item = f_item.copy()
                sf_item[0] *= sx_l; sf_item[1] *= sy_l; sf_item[2] *= sx_l; sf_item[3] *= sy_l
                for k_i in range(4, 14, 2):
                    sf_item[k_i] *= sx_l; sf_item[k_i + 1] *= sy_l
                out_list.append(sf_item)
            return out_list

        timeline: List[Dict[str, object]] = []
        pending_offline_faces: List[Dict[str, object]] = []
        track_seen_counts: Dict[int, int] = {}
        t = 0.5
        while t < dur:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
            ok, frame = cap.read()
            if not ok or frame is None:
                t += step_sec
                continue
            fh_img, fw_img = frame.shape[:2]
            # Support dual-camera panoramic frames (split left & right lenses)
            if fw_img >= int(fh_img * 2.15):
                half_w = fw_img // 2
                left_f = _detect_offline_single_lens(frame[:, :half_w])
                right_f = _detect_offline_single_lens(frame[:, half_w:])
                faces = list(left_f)
                for rf in right_f:
                    if rf[0] < 8 or (rf[0] + rf[2]) > (half_w - 8):
                        continue
                    rf_full = rf.copy()
                    rf_full[0] += half_w
                    for k_i in range(4, 14, 2):
                        rf_full[k_i] += half_w
                    faces.append(rf_full)
            else:
                faces = _detect_offline_single_lens(frame)

            frame_faces = []
            seen_fids = set()
            if faces:
                rgb_frame = None
                for sf in faces:
                    fw, fh = float(sf[2]), float(sf[3])
                    sc = float(sf[14]) if len(sf) >= 15 else 0.8
                    ms = min(fw, fh)
                    req_sc = 0.74 if ms >= 44.0 else (0.80 if ms >= 34.0 else (0.85 if ms >= 26.0 else 2.0))
                    if not (fh > 0.0 and 0.65 <= (fw / fh) <= 1.45 and sc >= req_sc):
                        continue
                    if len(sf) >= 14 and float(np.any(sf[4:14] != 0.0)):
                        avg_eye_y = (float(sf[5]) + float(sf[7])) * 0.5
                        nose_y = float(sf[9])
                        avg_mouth_y = (float(sf[11]) + float(sf[13])) * 0.5
                        if not (avg_eye_y < nose_y < avg_mouth_y):
                            continue
                    try:
                        aligned = recognizer.alignCrop(frame, sf)
                        feat = recognizer.feature(aligned).flatten().astype(np.float32)
                        nrm = float(np.linalg.norm(feat))
                        if nrm > 1e-6:
                            feat /= nrm
                    except Exception:
                        continue

                    best_tr, best_sim = None, -1.0
                    for tr in tracks:
                        sim = max(float(np.dot(feat, ref)) for ref in tr["features"])
                        if len(tr["features"]) >= 2 and tr.get("centroid") is not None:
                            if float(np.dot(feat, tr["centroid"])) < 0.30:
                                continue
                        if sim > best_sim:
                            best_sim = sim
                            best_tr = tr
                    if best_tr is not None and best_sim >= 0.36:
                        if best_sim >= 0.40:
                            blended = 0.85 * best_tr["centroid"] + 0.15 * feat
                            bn = float(np.linalg.norm(blended))
                            if bn > 1e-6:
                                best_tr["centroid"] = (blended / bn).astype(np.float32)
                            if len(best_tr["features"]) < 6 and best_sim < 0.76:
                                best_tr["features"].append(feat)
                        prev_b_off = best_tr.get("last_box")
                        best_tr["last_box"] = (float(sf[0]), float(sf[1]), fw, fh)
                        best_tr["last_t"] = t
                        # Upgrade track avatar whenever a clearly sharper, more frontal portrait appears
                        if avatars_dir and best_sim >= 0.42 and best_tr.get("avatar_path"):
                            if rgb_frame is None:
                                rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                            q_off = evaluate_face_quality(rgb_frame, sf, prev_box=prev_b_off)
                            if q_off > float(best_tr.get("best_quality", 50.0)) + 2.0:
                                crop_round_avatar(rgb_frame, (sf[0], sf[1], sf[2], sf[3]), Path(str(best_tr["avatar_path"])))
                                best_tr["best_quality"] = q_off
                        tr_use = best_tr
                    else:
                        # Spatial continuity fallback across consecutive 1s frames when pose briefly dips to 0.28..0.35
                        prox_tr = None
                        if best_sim >= 0.28:
                            cx, cy = float(sf[0]) + fw * 0.5, float(sf[1]) + fh * 0.5
                            for tr in tracks:
                                lb = tr.get("last_box")
                                if lb is not None and (t - float(tr.get("last_t", -999.0))) <= max(2.2, step_sec * 2.2):
                                    ocx, ocy = lb[0] + lb[2] * 0.5, lb[1] + lb[3] * 0.5
                                    if float(np.hypot(cx - ocx, cy - ocy)) < 75.0:
                                        prox_tr = tr
                                        break
                        if prox_tr is not None:
                            prox_tr["last_box"] = (float(sf[0]), float(sf[1]), fw, fh)
                            prox_tr["last_t"] = t
                            tr_use = prox_tr
                        else:
                            # 2-frame confirmation for 2nd+ offline face tracks across DISTINCT frames
                            # to reject 1-frame dissolve ghosts (including dual-camera left+right duplicates).
                            confirmed_off = None
                            if len(tracks) >= 1:
                                pending_offline_faces[:] = [
                                    p for p in pending_offline_faces
                                    if (t - float(p["t"])) <= max(3.5, step_sec * 3.5)
                                ]
                                cx_c, cy_c = float(sf[0]) + fw * 0.5, float(sf[1]) + fh * 0.5
                                min_dt = max(0.25, step_sec * 0.5)
                                matched_p_idx = -1
                                for p_idx, p in enumerate(pending_offline_faces):
                                    if (t - float(p["t"])) < min_dt:
                                        continue
                                    sim_p = float(np.dot(feat, p["feat"]))
                                    p_dist = float(np.hypot(cx_c - p["cx"], cy_c - p["cy"]))
                                    if sim_p >= 0.34 or (sim_p >= 0.25 and p_dist < 85.0):
                                        matched_p_idx = p_idx
                                        break
                                if matched_p_idx < 0:
                                    pending_offline_faces.append({
                                        "feat": feat.copy(),
                                        "cx": cx_c,
                                        "cy": cy_c,
                                        "t": t,
                                        "tl_idx": len(timeline),
                                        "area": round(fw * fh, 1),
                                    })
                                    continue
                                confirmed_off = pending_offline_faces.pop(matched_p_idx)
                            max_existing_id += 1
                            new_id = max_existing_id
                            saved_av = ""
                            init_q = 50.0
                            if avatars_dir:
                                if rgb_frame is None:
                                    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                                init_q = evaluate_face_quality(rgb_frame, sf)
                                av_p = Path(avatars_dir) / f"speaker_{new_id}.png"
                                saved_av = crop_round_avatar(rgb_frame, (sf[0], sf[1], sf[2], sf[3]), av_p)
                            tr_use = {
                                "face_id": new_id,
                                "centroid": feat.copy(),
                                "features": [feat],
                                "avatar_path": saved_av,
                                "best_quality": init_q,
                                "last_box": (float(sf[0]), float(sf[1]), fw, fh),
                                "last_t": t,
                            }
                            tracks.append(tr_use)
                            if confirmed_off is not None and saved_av:
                                bf_idx = int(confirmed_off.get("tl_idx", -1))
                                if 0 <= bf_idx < len(timeline):
                                    bf_faces = timeline[bf_idx]["faces"]
                                    if not any(int(item.get("face_id", -1)) == new_id for item in bf_faces):
                                        bf_faces.append({
                                            "face_id": int(new_id),
                                            "avatar_path": str(saved_av),
                                            "area": float(confirmed_off.get("area", round(fw * fh, 1))),
                                        })
                                        track_seen_counts[new_id] = track_seen_counts.get(new_id, 0) + 1

                    fid = int(tr_use["face_id"])
                    track_seen_counts[fid] = track_seen_counts.get(fid, 0) + 1
                    if fid not in seen_fids and tr_use.get("avatar_path"):
                        seen_fids.add(fid)
                        frame_faces.append({
                            "face_id": fid,
                            "avatar_path": str(tr_use["avatar_path"]),
                            "area": round(fw * fh, 1),
                        })
            # Record EVERY sampled frame (including 0-face frames) so window denominators stay accurate
            timeline.append({"t": round(t, 2), "faces": frame_faces})
            t += step_sec
        # Drop 1-frame ghost tracks (e.g. stale blurry PNGs seeded from disk) whenever a real face has >=3 frames
        if track_seen_counts and max(track_seen_counts.values()) >= 3:
            ghost_fids = {fid for fid, cnt in track_seen_counts.items() if cnt <= 1}
            if ghost_fids:
                for entry in timeline:
                    entry["faces"] = [f_item for f_item in entry["faces"] if int(f_item["face_id"]) not in ghost_fids]
        return timeline
    except Exception as e:
        print(f"[Vision] extract_video_face_timeline error: {e}")
        return []
    finally:
        cap.release()


def _query_dominant_face_stats(
    face_timeline: Optional[List[Dict[str, object]]],
    t_start: float,
    t_end: float,
) -> Tuple[Optional[str], int, int]:
    """
    Queries [t_start, t_end] for an unambiguous single face:
    - Tries tight padding (±0.15s) first; falls back to ±0.35s ONLY if 0 timeline entries fell in the tight window.
    - Counts ALL observations (0-face, 1-face, and >=2-face frames) in total_obs so brief flickers
      inside multi-face or empty windows never falsely qualify as unambiguous (>= 60% of total_obs).
    Returns (dominant_avatar_or_None, total_obs, multi_face_obs).
    """
    if not face_timeline:
        return None, 0, 0

    for pad in (0.15, 0.35):
        lo = float(t_start) - pad
        hi = float(t_end) + pad
        counts: Dict[str, int] = {}
        total_obs = 0
        multi_obs = 0
        for entry in face_timeline:
            et = float(entry.get("t", -999.0))
            if lo <= et <= hi:
                total_obs += 1
                faces = entry.get("faces") or []
                if len(faces) == 1:
                    av = str(faces[0].get("avatar_path") or "")
                    if av:
                        counts[av] = counts.get(av, 0) + 1
                elif len(faces) >= 2:
                    multi_obs += 1
        if total_obs > 0:
            if not counts:
                return None, total_obs, multi_obs
            best_av, best_cnt = max(counts.items(), key=lambda x: x[1])
            if best_cnt / float(total_obs) >= 0.60:
                return best_av, total_obs, multi_obs
            # Mid-turn camera cut / brief look-down recovery:
            # When ZERO multi-face ambiguity occurred and virtually all detected faces in the window
            # belong to a single person (>=85% of face frames, >=2 frames or short window, >=30% of total),
            # accept that unambiguous single face instead of dropping it to None.
            face_obs = sum(counts.values()) + multi_obs
            if (
                multi_obs == 0
                and face_obs > 0
                and (best_cnt / float(face_obs)) >= 0.85
                and (best_cnt >= 2 or (total_obs <= 2 and best_cnt >= 1))
                and (best_cnt / float(total_obs)) >= 0.30
            ):
                return best_av, total_obs, multi_obs
            return None, total_obs, multi_obs
    return None, 0, 0


def dominant_face_from_timeline(
    face_timeline: Optional[List[Dict[str, object]]],
    t_start: float,
    t_end: float,
) -> Optional[str]:
    """Returns the dominant unambiguous face avatar_path in [t_start, t_end] from a face_timeline."""
    best_av, _, _ = _query_dominant_face_stats(face_timeline, t_start, t_end)
    return best_av

