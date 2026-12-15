# -*- coding: utf-8 -*-
"""
MeetingSense Brand Icon — 3D Luminous Crystal Acoustic Sphere ("Siri / Quiet Studio")
Vectorized NumPy 3D spherical shader with:
- Warm Pearl Ceramic Squircle / Ring Base (#FFFFFF -> #FAF8F4 -> #EAE4DA)
- 3D Sapphire-Cyan-Indigo Crystal Sphere with subsurface aurora glow
- 3D Swirling Translucent Silk Acoustic Ribbons wrapping in spherical space
- Sculpted Voice-Wave Capsules + 4-Point AI Starlight Crown
- Fresnel Rim Lighting & Crescent Glass Specular Highlight
"""
import numpy as np
from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen, QPixmap


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0 + 1e-8), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _pil_to_qpixmap(im: Image.Image) -> QPixmap:
    im = im.convert("RGBA")
    data = im.tobytes("raw", "RGBA")
    qim = QImage(data, im.width, im.height, im.width * 4, QImage.Format.Format_RGBA8888).copy()
    return QPixmap.fromImage(qim)


def _render_crystal_core(ux: np.ndarray, uy: np.ndarray, uz: np.ndarray, hover: bool = False):
    """
    Renders the 3D Sapphire-Cyan-Indigo Crystal Sphere interior on unit sphere coordinates (ux, uy, uz).
    Returns (or_r, or_g, or_b) in [0, 255].
    """
    # 1. Deep Luminous Sapphire-Azure Base Gradient
    t_orb = np.clip((ux * 0.38 + uy * 0.68 + 1.0) * 0.5, 0.0, 1.0)
    or_r = 38.0 * (1.0 - t_orb) + 8.0 * t_orb
    or_g = 184.0 * (1.0 - t_orb) + 36.0 * t_orb
    or_b = 255.0 * (1.0 - t_orb) + 148.0 * t_orb

    # Subsurface volumetric glow pockets:
    # Upper-left Aqua-Cyan glow
    g_aqua = np.exp(-((ux + 0.32) ** 2 + (uy + 0.32) ** 2) / (2.0 * 0.42 ** 2))
    or_g += (82.0 if hover else 72.0) * g_aqua
    or_b += 65.0 * g_aqua

    # Lower-right Iris-Violet glow (rich AI depth)
    g_iris = np.exp(-((ux - 0.34) ** 2 + (uy - 0.36) ** 2) / (2.0 * 0.44 ** 2))
    or_r += (105.0 if hover else 92.0) * g_iris
    or_g += 20.0 * g_iris
    or_b += 98.0 * g_iris

    # Central core radiance
    g_core = np.exp(-(ux ** 2 + uy ** 2) / (2.0 * 0.36 ** 2)) * (1.28 if hover else 1.0)
    or_r += 20.0 * g_core
    or_g += 70.0 * g_core
    or_b += 85.0 * g_core

    # 2. 3D Swirling Translucent Silk / Glass Ribbons (wrapping seamlessly via uz)
    lat_env = uz

    # Ribbon 3 (Back layer): Soft Indigo-Violet Silk Wave
    w3_y = 0.22 * np.sin(ux * 3.0 + 1.8) * lat_env + 0.14
    w3_w = 0.24 * (0.45 + 0.55 * lat_env)
    w3_t = np.clip((uy - w3_y) / (w3_w + 1e-5), -1.0, 1.0)
    w3_m = (1.0 - _smoothstep(0.86, 1.0, np.abs(w3_t))) * _smoothstep(0.02, 0.25, lat_env)
    w3_nz = np.sqrt(np.maximum(0.0, 1.0 - w3_t ** 2))
    w3_edge = (1.0 - w3_nz) ** 2.0
    w3_alpha = (0.18 + 0.52 * w3_edge) * w3_m
    or_r = or_r * (1.0 - w3_alpha) + (165.0 + 75.0 * w3_edge) * w3_alpha
    or_g = or_g * (1.0 - w3_alpha) + (135.0 + 95.0 * w3_edge) * w3_alpha
    or_b = or_b * (1.0 - w3_alpha) + 255.0 * w3_alpha

    # Ribbon 2 (Mid layer): Luminous Sky-Azure Counter-Wave
    w2_y = -0.25 * np.sin(ux * 3.1 - 0.35) * lat_env + 0.04
    w2_w = 0.22 * (0.45 + 0.55 * lat_env)
    w2_t = np.clip((uy - w2_y) / (w2_w + 1e-5), -1.0, 1.0)
    w2_m = (1.0 - _smoothstep(0.86, 1.0, np.abs(w2_t))) * _smoothstep(0.02, 0.25, lat_env)
    w2_nz = np.sqrt(np.maximum(0.0, 1.0 - w2_t ** 2))
    w2_edge = (1.0 - w2_nz) ** 2.1
    w2_alpha = (0.22 + 0.58 * w2_edge) * w2_m
    or_r = or_r * (1.0 - w2_alpha) + (110.0 + 135.0 * w2_edge) * w2_alpha
    or_g = or_g * (1.0 - w2_alpha) + (215.0 + 40.0 * w2_edge) * w2_alpha
    or_b = or_b * (1.0 - w2_alpha) + 255.0 * w2_alpha

    # Ribbon 1 (Front layer): Brilliant Aqua-Cyan Glass Wave
    w1_y = 0.26 * np.sin(ux * 3.3 + 0.42) * lat_env - 0.02
    w1_w = 0.24 * (0.45 + 0.55 * lat_env)
    w1_t = np.clip((uy - w1_y) / (w1_w + 1e-5), -1.0, 1.0)
    w1_m = (1.0 - _smoothstep(0.88, 1.0, np.abs(w1_t))) * _smoothstep(0.02, 0.25, lat_env)
    w1_nz = np.sqrt(np.maximum(0.0, 1.0 - w1_t ** 2))
    w1_edge = (1.0 - w1_nz) ** 2.2
    w1_alpha = (0.25 + 0.62 * w1_edge) * w1_m
    or_r = or_r * (1.0 - w1_alpha) + (75.0 + 175.0 * w1_edge) * w1_alpha
    or_g = or_g * (1.0 - w1_alpha) + (238.0 + 17.0 * w1_edge) * w1_alpha
    or_b = or_b * (1.0 - w1_alpha) + 255.0 * w1_alpha

    # 3. Foreground Sculpted Voice-Wave Capsules + AI Starlight Crown
    bars = (
        (-0.40, -0.10, +0.16, 0.044),
        (-0.21, -0.27, +0.31, 0.046),
        (-0.02, -0.42, +0.44, 0.049),
        (+0.17, -0.24, +0.28, 0.046),
        (+0.36, -0.04, +0.15, 0.044),
    )
    for bx, y0, y1, bw in bars:
        yc = 0.5 * (y0 + y1)
        yh = 0.5 * (y1 - y0)
        dx = np.abs(ux - bx)
        dy = np.maximum(0.0, np.abs(uy - yc) - yh)
        d_cap = np.sqrt(dx ** 2 + dy ** 2)

        # Subtle deep-blue drop shadow behind each capsule
        dx_s = np.abs(ux - (bx + 0.012))
        dy_s = np.maximum(0.0, np.abs((uy - 0.022) - yc) - yh)
        d_sh = np.sqrt(dx_s ** 2 + dy_s ** 2)
        sh_m = (1.0 - _smoothstep(bw * 0.6, bw * 2.2, d_sh)) * 0.28
        or_r *= 1.0 - sh_m
        or_g *= 1.0 - sh_m * 0.85
        or_b *= 1.0 - sh_m * 0.45

        # Controlled soft cyan halo
        halo_m = np.exp(-((np.maximum(0.0, d_cap - bw * 0.8)) / (bw * 1.4)) ** 2) * (0.28 if hover else 0.22)
        or_r = np.minimum(255.0, or_r + 120.0 * halo_m)
        or_g = np.minimum(255.0, or_g + 235.0 * halo_m)
        or_b = np.minimum(255.0, or_b + 255.0 * halo_m)

        # Crisp capsule body
        bar_m = 1.0 - _smoothstep(bw - 0.007, bw + 0.007, d_cap)
        vt = np.clip((uy - y0) / (y1 - y0 + 1e-5), 0.0, 1.0)
        cap_r = 255.0 * (1.0 - 0.08 * vt)
        cap_g = 255.0 * (1.0 - 0.02 * vt)
        cap_b = 255.0
        or_r = or_r * (1.0 - bar_m) + cap_r * bar_m
        or_g = or_g * (1.0 - bar_m) + cap_g * bar_m
        or_b = or_b * (1.0 - bar_m) + cap_b * bar_m

    # 4. Sculpted 4-Point AI Star at Upper-Right (ux = +0.36, uy = -0.32)
    sx, sy = ux - 0.36, uy - (-0.32)
    sr = 0.215 if hover else 0.205
    star_d = (np.abs(sx / sr) ** 0.54 + np.abs(sy / sr) ** 0.54) ** (1.0 / 0.54)
    star_m = 1.0 - _smoothstep(0.90, 1.04, star_d)
    star_rad = np.sqrt(sx ** 2 + sy ** 2)
    star_glow = np.exp(-(star_rad / (sr * 0.72)) ** 1.65) * (0.65 if hover else 0.52)
    or_r = np.minimum(255.0, or_r + 160.0 * star_glow)
    or_g = np.minimum(255.0, or_g + 235.0 * star_glow)
    or_b = np.minimum(255.0, or_b + 255.0 * star_glow)

    or_r = or_r * (1.0 - star_m) + 255.0 * star_m
    or_g = or_g * (1.0 - star_m) + 255.0 * star_m
    or_b = or_b * (1.0 - star_m) + 255.0 * star_m

    # 5. 3D Crystal Sphere Fresnel Rim & Crisp Crescent Top-Left Glass Highlight
    fresnel = (1.0 - uz) ** 3.2
    or_r = or_r * (1.0 - 0.58 * fresnel) + 165.0 * (0.58 * fresnel)
    or_g = or_g * (1.0 - 0.58 * fresnel) + 235.0 * (0.58 * fresnel)
    or_b = or_b * (1.0 - 0.58 * fresnel) + 255.0 * (0.58 * fresnel)

    ang = -2.22
    ca, sa = np.cos(ang), np.sin(ang)
    rx = ux * ca + uy * sa
    ry = -ux * sa + uy * ca
    r_sph = np.sqrt(ux ** 2 + uy ** 2)
    cres_radial = np.exp(-((r_sph - 0.84) / 0.075) ** 2)
    cres_angular = np.exp(-(ry / 0.42) ** 2) * _smoothstep(0.1, 0.6, rx)
    cres = cres_radial * cres_angular * (0.60 if hover else 0.52)
    or_r = np.minimum(255.0, or_r + 255.0 * cres)
    or_g = np.minimum(255.0, or_g + 255.0 * cres)
    or_b = np.minimum(255.0, or_b + 255.0 * cres)

    return np.clip(or_r, 0, 255), np.clip(or_g, 0, 255), np.clip(or_b, 0, 255)


def _warm_pearl_field(X: np.ndarray, Y: np.ndarray, hover: bool = False):
    """Generates the base Warm Pearl Ceramic color field without container rim lines."""
    t_bg = np.clip((X * 0.35 + Y * 0.65 + 1.0) * 0.5, 0.0, 1.0)
    if hover:
        bg_r = 255.0 * (1.0 - t_bg) + 235.0 * t_bg
        bg_g = 255.0 * (1.0 - t_bg) + 244.0 * t_bg
        bg_b = 255.0 * (1.0 - t_bg) + 255.0 * t_bg
    else:
        bg_r = 255.0 * (1.0 - t_bg) + 236.0 * t_bg
        bg_g = 255.0 * (1.0 - t_bg) + 231.0 * t_bg
        bg_b = 255.0 * (1.0 - t_bg) + 221.0 * t_bg

    dish_glow = np.exp(-(X ** 2 + (Y + 0.02) ** 2) / (2.0 * 0.42 ** 2))
    glow_w = 0.22 if hover else 0.14
    bg_r = bg_r * (1.0 - glow_w * dish_glow) + 205.0 * (glow_w * dish_glow)
    bg_g = bg_g * (1.0 - glow_w * dish_glow) + 235.0 * (glow_w * dish_glow)
    bg_b = bg_b * (1.0 - glow_w * dish_glow) + 255.0 * (glow_w * dish_glow)
    return bg_r, bg_g, bg_b


def render_master_squircle_icon(size: int = 512, master_res: int = 512) -> QPixmap:
    """Renders the macOS/Win11 Warm Pearl Squircle + 3D Crystal Acoustic Sphere App Icon."""
    S = max(size, master_res)
    lin = np.linspace(-1.0, 1.0, S, dtype=np.float32)
    X, Y = np.meshgrid(lin, lin)
    R = np.sqrt(X ** 2 + Y ** 2)

    n_exp = 4.3
    sq_dist = (np.abs(X / 0.88) ** n_exp + np.abs(Y / 0.88) ** n_exp) ** (1.0 / n_exp)
    sq_mask = 1.0 - _smoothstep(0.992, 1.005, sq_dist)
    sq_dist_sh = (np.abs(X / 0.88) ** n_exp + np.abs((Y - 0.032) / 0.88) ** n_exp) ** (1.0 / n_exp)
    sh_alpha = (1.0 - _smoothstep(0.92, 1.08, sq_dist_sh)) * 0.22

    bg_r, bg_g, bg_b = _warm_pearl_field(X, Y, hover=False)

    inner_rim = _smoothstep(0.965, 0.985, sq_dist) * (1.0 - _smoothstep(0.985, 0.996, sq_dist))
    outer_rim = _smoothstep(0.988, 0.995, sq_dist) * (1.0 - _smoothstep(0.995, 1.005, sq_dist))
    bg_r = bg_r * (1.0 - inner_rim * 0.78) + 255.0 * (inner_rim * 0.78)
    bg_g = bg_g * (1.0 - inner_rim * 0.78) + 255.0 * (inner_rim * 0.78)
    bg_b = bg_b * (1.0 - inner_rim * 0.78) + 255.0 * (inner_rim * 0.78)
    bg_r = bg_r * (1.0 - outer_rim * 0.65) + 205.0 * (outer_rim * 0.65)
    bg_g = bg_g * (1.0 - outer_rim * 0.65) + 198.0 * (outer_rim * 0.65)
    bg_b = bg_b * (1.0 - outer_rim * 0.65) + 186.0 * (outer_rim * 0.65)

    orb_r = 0.64
    orb_sh_d = np.sqrt(X ** 2 + (Y - 0.065) ** 2)
    orb_sh = np.exp(-((orb_sh_d / (orb_r * 0.96)) ** 3.2)) * 0.40
    bg_r = bg_r * (1.0 - orb_sh) + 12.0 * orb_sh
    bg_g = bg_g * (1.0 - orb_sh) + 92.0 * orb_sh
    bg_b = bg_b * (1.0 - orb_sh) + 225.0 * orb_sh

    orb_mask = 1.0 - _smoothstep(orb_r - 0.005, orb_r + 0.005, R)
    ux = np.clip(X / orb_r, -1.0, 1.0)
    uy = np.clip(Y / orb_r, -1.0, 1.0)
    uz = np.sqrt(np.maximum(0.0, 1.0 - ux ** 2 - uy ** 2))

    or_r, or_g, or_b = _render_crystal_core(ux, uy, uz, hover=False)

    ring_rim = _smoothstep(orb_r - 0.015, orb_r - 0.005, R) * (1.0 - _smoothstep(orb_r - 0.005, orb_r + 0.005, R))
    or_r = or_r * (1.0 - ring_rim * 0.75) + 255.0 * (ring_rim * 0.75)
    or_g = or_g * (1.0 - ring_rim * 0.75) + 255.0 * (ring_rim * 0.75)
    or_b = or_b * (1.0 - ring_rim * 0.75) + 255.0 * (ring_rim * 0.75)

    final_r = bg_r * (1.0 - orb_mask) + or_r * orb_mask
    final_g = bg_g * (1.0 - orb_mask) + or_g * orb_mask
    final_b = bg_b * (1.0 - orb_mask) + or_b * orb_mask

    out_a = np.clip(sq_mask + sh_alpha * (1.0 - sq_mask), 0.0, 1.0)
    out_r = (final_r * sq_mask + 20.0 * sh_alpha * (1.0 - sq_mask)) / np.maximum(out_a, 1e-5)
    out_g = (final_g * sq_mask + 18.0 * sh_alpha * (1.0 - sq_mask)) / np.maximum(out_a, 1e-5)
    out_b = (final_b * sq_mask + 15.0 * sh_alpha * (1.0 - sq_mask)) / np.maximum(out_a, 1e-5)

    rgba = np.stack([
        np.clip(out_r, 0, 255).astype(np.uint8),
        np.clip(out_g, 0, 255).astype(np.uint8),
        np.clip(out_b, 0, 255).astype(np.uint8),
        np.clip(out_a * 255.0, 0, 255).astype(np.uint8),
    ], axis=-1)
    im = Image.fromarray(rgba, "RGBA")
    if size != S:
        im = im.resize((size, size), Image.Resampling.LANCZOS)
    return _pil_to_qpixmap(im)


def render_master_orb_icon(size: int = 224, hover: bool = False) -> QPixmap:
    """
    Renders the Quiet Studio Desktop Floating Launcher:
    - Pure flat warm-white frosted ceramic surface (#FFFFFF -> #F7F5F0)
    - Delicate 1px hairline border + soft ambient drop shadow (no 2010s plastic rim)
    - Modern Studio Indigo (#2563EB) minimalist acoustic wave emblem
    """
    S = max(256, size)
    pix = QPixmap(S, S)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    center = S / 2.0
    r_outer = S * 0.43

    # 1. Soft multi-layered ambient drop shadow
    shadow_layers = [(5.0, 10), (3.5, 18), (2.0, 28), (1.0, 38)] if not hover else [(6.0, 22), (4.0, 35), (2.5, 50)]
    for offset_y, alpha in shadow_layers:
        p.setPen(Qt.PenStyle.NoPen)
        sh_col = QColor(37, 99, 235, alpha) if hover else QColor(24, 24, 27, alpha)
        p.setBrush(sh_col)
        p.drawEllipse(QPointF(center, center + offset_y * (S / 100.0)), r_outer + 1.0, r_outer + 1.0)

    # 2. Main Disc Base (Warm White / Pure Glass)
    base_grad = QLinearGradient(0, center - r_outer, 0, center + r_outer)
    if hover:
        base_grad.setColorAt(0.0, QColor("#FFFFFF"))
        base_grad.setColorAt(1.0, QColor("#EFF4FF"))
        border_col = QColor(37, 99, 235, 120)
    else:
        base_grad.setColorAt(0.0, QColor("#FFFFFF"))
        base_grad.setColorAt(1.0, QColor("#F8F6F1"))
        border_col = QColor(0, 0, 0, 22)

    p.setBrush(base_grad)
    p.setPen(QPen(border_col, max(1.2, S / 100.0)))
    p.drawEllipse(QPointF(center, center), r_outer, r_outer)

    # 3. Center Studio Indigo Circular Accent Core (Slim modern 2px white halo instead of bloated lifebuoy ring)
    r_core = r_outer * 0.88
    core_grad = QLinearGradient(center - r_core, center - r_core, center + r_core, center + r_core)
    if hover:
        core_grad.setColorAt(0.0, QColor("#3B82F6"))
        core_grad.setColorAt(1.0, QColor("#1D4ED8"))
    else:
        core_grad.setColorAt(0.0, QColor("#2563EB"))
        core_grad.setColorAt(1.0, QColor("#1E40AF"))

    p.setBrush(core_grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(center, center), r_core, r_core)

    # 4. Crisp Pure White Acoustic Waveform Emblem (5 balanced vertical bars)
    p.setBrush(QColor("#FFFFFF"))
    p.setPen(Qt.PenStyle.NoPen)
    bar_w = S * 0.040
    bar_gap = S * 0.034
    # Heights relative to core radius
    heights = [0.32, 0.62, 0.94, 0.62, 0.32]
    total_w = len(heights) * bar_w + (len(heights) - 1) * bar_gap
    start_x = center - total_w / 2.0

    for i, h_factor in enumerate(heights):
        bx = start_x + i * (bar_w + bar_gap)
        bh = r_core * h_factor
        by = center - bh / 2.0
        p.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w / 2.0, bar_w / 2.0)

    p.end()
    return pix


def render_tray_icon(size: int = 64) -> QPixmap:
    """Renders the full-bleed 3D Crystal Sphere for maximum clarity in small 16px-32px system tray."""
    S = 256
    lin = np.linspace(-1.0, 1.0, S, dtype=np.float32)
    X, Y = np.meshgrid(lin, lin)
    R = np.sqrt(X ** 2 + Y ** 2)

    orb_r = 0.90
    orb_mask = 1.0 - _smoothstep(orb_r - 0.008, orb_r + 0.008, R)
    ux = np.clip(X / orb_r, -1.0, 1.0)
    uy = np.clip(Y / orb_r, -1.0, 1.0)
    uz = np.sqrt(np.maximum(0.0, 1.0 - ux ** 2 - uy ** 2))
    or_r, or_g, or_b = _render_crystal_core(ux, uy, uz, hover=False)

    rgba = np.stack([
        np.clip(or_r, 0, 255).astype(np.uint8),
        np.clip(or_g, 0, 255).astype(np.uint8),
        np.clip(or_b, 0, 255).astype(np.uint8),
        np.clip(orb_mask * 255.0, 0, 255).astype(np.uint8),
    ], axis=-1)
    im = Image.fromarray(rgba, "RGBA")
    if size != S:
        im = im.resize((size, size), Image.Resampling.LANCZOS)
    return _pil_to_qpixmap(im)


_ORB_CACHE = {}


def draw_floating_orb(painter: QPainter, w: int, h: int, hover: bool = False):
    """Draws the cached supersampled 3D crystal orb onto DesktopFloatingBall."""
    key = (bool(hover), int(w), int(h))
    if key not in _ORB_CACHE:
        _ORB_CACHE[key] = render_master_orb_icon(max(w, h) * 4, hover=hover)
    pm = _ORB_CACHE[key]
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(QRectF(0, 0, w, h), pm, QRectF(0, 0, pm.width(), pm.height()))
    painter.restore()


def draw_orb_base(painter: QPainter, cx: float, cy: float, r: float, hover: bool = False):
    """Backwards-compatible helper for legacy callers."""
    draw_floating_orb(painter, int(r * 2), int(r * 2), hover=hover)


def draw_emblem(painter: QPainter, cx: float, cy: float, scale: float = 1.0, hover: bool = False):
    """Backwards-compatible helper for legacy callers."""
    pass


def make_app_icon(size: int) -> QPixmap:
    return render_master_squircle_icon(size)


def make_tray_icon(size: int) -> QPixmap:
    return render_tray_icon(size)
