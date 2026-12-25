# -*- coding: utf-8 -*-
"""
MeetingSense 会议纪要与回放中心（macOS Sequoia / 飞书妙记 / Apple Voice Memos 风格）

核心特性：
- 底部交互式音频播放进度条（Play/Pause、±5s 快进快退、倍速切换、声纹彩条时间轴、拖拽跳转）
- 逐字稿与音频进度双向实时联动：
  · 播放/拖动进度条时，自动高亮当前时间点对应的发言卡片并平滑滚动居中
  · 点击任意一段逐字稿卡片（或时间胶囊），立即从该句对应的时间点开始播放录音
- 全套 Apple 风格无边框弹窗与图形组件：
  · 自定义渐变声纹头像、空状态矢量插画、统计卡片矢量图标
  · 无边框 macOS Sheet 风格「重命名发言人」弹窗、「删除确认」弹窗、「板书高清预览」灯箱
"""

import html as _html
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from meeting_copilot.agent_bridge.antigravity_bridge import (
    ai_minutes_path,
    begin_session_minutes_job,
    build_agent_prompt,
    build_meeting_markdown,
    build_standalone_meeting_html,
    clean_transcripts,
    derive_meeting_title,
    fmt_ts,
    get_minutes_template_options,
    has_meaningful_meeting_content,
    load_ai_minutes,
    load_fast_minutes,
    load_meeting_minutes_content,
    sync_speaker_rename_in_ai_minutes,
)
from meeting_copilot.config import (
    load_history,
    remove_history_items,
    save_history,
    update_history_item,
)
from meeting_copilot.core.pdf_generator import generate_slides_pdf
from meeting_copilot.ui.win_effects import remove_win11_border
from meeting_copilot.i18n import (
    display_speaker_name,
    fmt_duration_i18n,
    get_language,
    is_english,
    register_language_listener,
    set_language,
    tr,
    unregister_language_listener,
)
from meeting_copilot.core.recorder import get_ffmpeg_path

from meeting_copilot.ui.win_controls import WinCaptionButton
from meeting_copilot.ui.popup_menu import (
    apply_crisp_font_strategy,
    crisp_font,
    draw_crisp_text,
    make_menu_icon,
    make_menu_pixmap,
)
from meeting_copilot.ui.design_tokens import (
    C,
    FONT_MONO,
    FONT_UI,
    R,
    SPEAKER_COLORS,
    T,
    qss,
    speaker_avatar_chars,
)

# ---------------------------------------------------------------- palette ("Quiet Studio" + Apple Blue)
FONT = FONT_UI
C_TEXT = C.ink_primary
C_SUB = C.ink_secondary
C_TER = C.ink_tertiary
C_SEP = C.line_subtle
C_BLUE = C.accent
C_SIDEBAR = QColor("#F7F8FA")
C_CANVAS = QColor(C.bg_canvas)
C_CARD = C.bg_sunken
SIDEBAR_W = 278
RADIUS = float(R.lg)
WEEKDAYS = "一二三四五六日"


# ---------------------------------------------------------------- helpers
def _speaker_color_pair(index_or_hash: int) -> Tuple[str, str]:
    return SPEAKER_COLORS[abs(index_or_hash) % len(SPEAKER_COLORS)]


def _rounded_pixmap(
    src: QPixmap, w: int, h: int, radius: float, dpr: float = 2.0, crop: bool = True
) -> QPixmap:
    """Renders `src` into w×h rounded frame; crops for avatars (`crop=True`) or letterbox-fits slides (`crop=False`)."""
    tw, th = max(1, int(w * dpr)), max(1, int(h * dpr))
    out = QPixmap(tw, th)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, tw, th), radius * dpr, radius * dpr)
    p.setClipPath(path)

    if not src.isNull():
        # Normalize incoming DPR to 1.0 so HiDPI QPixmaps (e.g. from _initial_avatar) never shrink to 1/4 size
        src_norm = QPixmap(src)
        src_norm.setDevicePixelRatio(1.0)
        mode = (
            Qt.AspectRatioMode.KeepAspectRatioByExpanding
            if crop
            else Qt.AspectRatioMode.KeepAspectRatio
        )
        scaled = src_norm.scaled(tw, th, mode, Qt.TransformationMode.SmoothTransformation)
        if not crop:
            p.fillRect(QRectF(0, 0, tw, th), QColor("#181715"))
        p.drawPixmap((tw - scaled.width()) // 2, (th - scaled.height()) // 2, scaled)

    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(0, 0, 0, 22), 1.0 * dpr))
    p.drawRoundedRect(QRectF(0.5 * dpr, 0.5 * dpr, tw - dpr, th - dpr), radius * dpr, radius * dpr)
    p.end()
    out.setDevicePixelRatio(dpr)
    return out


def _initial_avatar(name: str, size: int, color_pair: Tuple[str, str], dpr: float = 2.0) -> QPixmap:
    """Apple iOS Contact-style dual-tone linear gradient avatar with subtle specular ring."""
    s = int(size * dpr)
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    c_dark, c_light = color_pair if isinstance(color_pair, tuple) else (str(color_pair), str(color_pair))
    grad = QLinearGradient(0, 0, s, s)
    grad.setColorAt(0.0, QColor(c_light))
    grad.setColorAt(1.0, QColor(c_dark))

    p.setBrush(grad)
    p.setPen(QPen(QColor(255, 255, 255, 90), 1.0 * dpr))
    p.drawEllipse(QRectF(0.8 * dpr, 0.8 * dpr, s - 1.6 * dpr, s - 1.6 * dpr))

    p.setPen(QColor("#FFFFFF"))
    ch = speaker_avatar_chars(name)
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(int(s * (0.34 if len(ch) > 1 else 0.40)))
    f.setBold(True)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias)
    p.setFont(f)
    p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, ch)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def _inline_md(s: str) -> str:
    import html as _h
    import re as _re
    s = _h.escape(s)
    s = _re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    # Inline code: neutral cool slate pill (distinct from clickable blue timestamps)
    s = _re.sub(
        r"`(.+?)`",
        f"<span style='background:#F1F5F9; color:#334155; font-family:Consolas,monospace; font-size:12px; font-weight:500;'>&nbsp;\\1&nbsp;</span>",
        s,
    )
    # Clickable time anchors like [01:23]: blue pill with leading play triangle
    s = _re.sub(
        r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]",
        f"<a href='seek://\\1' style='text-decoration:none; background:{C.accent_tint}; color:{C.accent}; font-family:Segoe UI,Consolas,monospace; font-size:11.5px; font-weight:600;'>&nbsp;▶ \\1&nbsp;</a>",
        s,
    )
    # Highlight structured semantic tags like 【焦点与背景】【议题结论】
    s = _re.sub(
        r"(【[^】]{2,14}】)",
        f"<span style='background:{C.bg_sunken}; color:{C.ink_primary}; font-weight:700; font-size:12px;'>&nbsp;\\1&nbsp;</span>",
        s,
    )
    return s


def _md_to_html(md: str) -> str:
    """Structured Feishu/Notion-grade Markdown -> Qt rich-text HTML with clear visual hierarchy."""
    import re as _re
    out: List[str] = []
    lines = md.splitlines()
    i = 0
    first_h2 = True
    while i < len(lines):
        raw_line = lines[i].rstrip()
        st = raw_line.strip()
        if not st:
            i += 1
            continue
        if st.startswith("```"):
            i += 1
            code_lines: List[str] = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(_html.escape(lines[i]))
                i += 1
            if i < len(lines) and lines[i].strip().startswith("```"):
                i += 1
            out.append(
                f"<pre style='background:{C.bg_sunken}; padding:10px 12px; border-radius:{R.sm}px;"
                f" font-size:12px; color:{C_TEXT}; white-space:pre-wrap; margin:8px 0;'>"
                + "\n".join(code_lines)
                + "</pre>"
            )
            continue
        # Only match ATX headers at line start (# .. #### followed by whitespace)
        m = _re.match(r"^(#{1,4})\s+(.*)", raw_line.lstrip())
        if m:
            lvl = len(m.group(1))
            header_text = m.group(2).strip()
            clean_header = _re.sub(r"^[💡📌📝⚡🔍🎯📋👥\s]+", "", header_text)
            if lvl == 1:
                i += 1
                continue
            elif lvl == 2:
                top_m = "4px" if first_h2 else "20px"
                first_h2 = False
                # Structured section header bar with left accent indicator
                out.append(
                    f"<table width='100%' cellspacing='0' cellpadding='0' style='margin-top:{top_m}; margin-bottom:10px;'>"
                    f"<tr>"
                    f"<td width='4' style='background:{C.accent};'></td>"
                    f"<td style='padding:4px 0 4px 10px; border-bottom:1px solid {C.line_subtle};'>"
                    f"<span style='font-size:15px; font-weight:700; color:{C.ink_primary};'>{_inline_md(clean_header)}</span>"
                    f"</td></tr></table>"
                )
            else:
                # Editorial topic subheading (clean typography + subtle hairline, zero clunky gray bar)
                out.append(
                    f"<div style='margin-top:16px; margin-bottom:6px; padding-bottom:4px; border-bottom:1px solid {C.line_subtle};'>"
                    f"<span style='color:{C.accent}; font-size:10px;'>●</span>&nbsp;&nbsp;"
                    f"<span style='font-size:14px; font-weight:700; color:{C.ink_primary};'>{_inline_md(clean_header)}</span>"
                    f"</div>"
                )
            i += 1
            continue
        if st.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(_re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                html_tbl = (
                    "<table width='100%' cellspacing='0' cellpadding='8' "
                    f"style='margin-top:6px; margin-bottom:14px; border-collapse:collapse; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;'>"
                )
                for r_i, cells in enumerate(rows):
                    bg = C.bg_sunken if r_i == 0 else ("#F8FAFC" if r_i % 2 == 1 else C.bg_surface)
                    html_tbl += f"<tr style='background:{bg};'>"
                    for c in cells:
                        w = "700" if r_i == 0 else "400"
                        col = C_TEXT
                        c_fmt = _inline_md(c)
                        c_low = c.strip().lower()
                        if any(tag in c for tag in ["进行中", "待跟进", "待办"]) or c_low in (
                            "in progress", "pending", "to do", "todo", "follow-up", "open"
                        ):
                            c_fmt = f"<span style='background:{C.accent_tint}; color:{C.accent}; border-radius:4px; padding:2px 6px; font-size:11px; font-weight:600;'>&nbsp;{c_fmt}&nbsp;</span>"
                        elif any(tag in c for tag in ["已完成", "正常", "已就绪"]) or c_low in (
                            "done", "completed", "ready", "resolved", "ok"
                        ):
                            c_fmt = f"<span style='background:{C.success_tint}; color:{C.success}; border-radius:4px; padding:2px 6px; font-size:11px; font-weight:600;'>&nbsp;{c_fmt}&nbsp;</span>"
                        elif any(tag in c for tag in ["阻塞", "高风险", "延期"]) or c_low in (
                            "blocked", "risk", "high risk", "delayed"
                        ):
                            c_fmt = f"<span style='background:{C.rec_tint}; color:{C.rec}; border-radius:4px; padding:2px 6px; font-size:11px; font-weight:600;'>&nbsp;{c_fmt}&nbsp;</span>"
                        html_tbl += (
                            f"<td style='border-bottom:1px solid {C.line_subtle}; font-size:13px; font-weight:{w}; color:{col};'>"
                            f"{c_fmt}</td>"
                        )
                    html_tbl += "</tr>"
                out.append(html_tbl + "</table>")
            continue
        if _re.match(r"^([-*+]|\d+\.)\s+", st):
            ordered = bool(_re.match(r"^\d+\.", st))
            list_lines = []
            while i < len(lines) and _re.match(r"^\s*([-*+]|\d+\.)\s+", lines[i]):
                list_lines.append(lines[i])
                i += 1
            groups: List[Tuple[str, List[str]]] = []
            for ll in list_lines:
                indent = len(ll) - len(ll.lstrip(" "))
                clean_text = _re.sub(r"^\s*([-*+]|\d+\.)\s+", "", ll).strip()
                if indent >= 2 and groups:
                    groups[-1][1].append(clean_text)
                else:
                    groups.append((clean_text, []))
            tag = "ol" if ordered else "ul"
            html_lis = []
            for parent_text, sub_items in groups:
                p_li = f"<li style='margin-bottom:6px; font-size:13.5px; line-height:165%; color:{C_TEXT};'>{_inline_md(parent_text)}"
                if sub_items:
                    sub_lis = "".join(
                        f"<li style='margin-bottom:4px; font-size:13px; line-height:160%; color:{C.ink_secondary};'>{_inline_md(s)}</li>"
                        for s in sub_items
                    )
                    p_li += f"<ul style='margin-top:4px; margin-bottom:6px; margin-left:16px; list-style-type:circle;'>{sub_lis}</ul>"
                p_li += "</li>"
                html_lis.append(p_li)
            out.append(f"<{tag} style='margin-top:2px; margin-bottom:10px; padding-left:18px;'>{''.join(html_lis)}</{tag}>")
            continue
        if st.startswith(">"):
            out.append(
                "<table width='100%' cellspacing='0' cellpadding='0' style='margin:8px 0; border-collapse:collapse;'>"
                f"<tr>"
                f"<td width='3' style='background:{C_BLUE};'></td>"
                f"<td style='background:#F8FAFC; padding:8px 13px; color:{C_SUB}; font-size:13px; line-height:155%;'>"
                f"{_inline_md(st.lstrip('> '))}</td></tr></table>"
            )
            i += 1
            continue
        if _re.fullmatch(r"-{3,}|\*{3,}", st):
            i += 1
            continue
        para = [st]
        i += 1
        while i < len(lines) and lines[i].strip() and not _re.match(r"^(#{1,4}\s|\||[-*+]\s|\d+\.\s|>|```)", lines[i].lstrip()):
            para.append(lines[i].strip())
            i += 1
        out.append(
            f"<p style='margin-top:0; margin-bottom:10px; font-size:13.5px; line-height:170%; color:{C_TEXT};'>"
            f"{_inline_md(' '.join(para))}</p>"
        )
    return "".join(out)


_EN_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EN_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _friendly_date(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return date_str
    if is_english():
        return f"{_EN_MONTHS[dt.month]} {dt.day} {_EN_WEEKDAYS[dt.weekday()]} {dt:%H:%M}"
    return f"{dt.month}月{dt.day}日 周{WEEKDAYS[dt.weekday()]} {dt:%H:%M}"


def _group_label(date_str: str) -> str:
    try:
        d = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
    except Exception:
        return tr("hist_earlier")
    today = datetime.now().date()
    if d == today:
        return tr("hist_today")
    if d == today - timedelta(days=1):
        return tr("hist_yesterday")
    if d > today - timedelta(days=7):
        return tr("hist_last7")
    if is_english():
        return f"{_EN_MONTHS[d.month]} {d.year}"
    return f"{d.year}年{d.month}月"


def _label(text: str, size: int, color: str = C_TEXT, weight: int = 400, wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    lb.setStyleSheet(
        f"color:{color}; font-family:{FONT}; font-size:{size}px; font-weight:{weight}; background:transparent; border:none;"
    )
    lb.setWordWrap(wrap)
    return lb


def _pill_button(text: str, primary: bool = False, danger: bool = False) -> QPushButton:
    safe_txt = re.sub(r"(?<!&)&(?!&)", "&&", str(text))
    b = QPushButton(safe_txt)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFixedHeight(32)
    variant = "danger" if danger else ("primary" if primary else "secondary")
    b.setStyleSheet(qss.button(variant, radius=R.sm))
    return b


def _scroll(inner: QWidget) -> QScrollArea:
    inner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    sa = QScrollArea()
    sa.setWidget(inner)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setStyleSheet(
        "QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}"
        "QScrollBar:vertical{background:transparent; width:5px; margin:2px 0;}"
        "QScrollBar::handle:vertical{background:rgba(148,163,184,0.45); border-radius:2.5px; min-height:32px;}"
        "QScrollBar::handle:vertical:hover{background:rgba(100,116,139,0.75);}"
        "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
        "QScrollBar::add-page, QScrollBar::sub-page{background:transparent;}"
    )
    return sa


# ---------------------------------------------------------------- Apple Vector Illustrations & Badges
class _AppleIllustration(QWidget):
    """
    Quiet monochrome line-art graphic for empty states & dialogs (per DESIGN.md §8.9 / §9).
    kind: 'mic' | 'waveform' | 'slides' | 'sparkle'
    """

    def __init__(self, kind: str = "mic", size: int = 84, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        scale = w / 84.0

        p.setBrush(QColor(C.bg_sunken))
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawEllipse(QRectF(2.0, 2.0, w - 4.0, h - 4.0))

        p.setPen(QPen(QColor(C.ink_secondary), max(1.6, 1.85 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)

        if self.kind == "mic":
            p.drawRoundedRect(QRectF(cx - 5.5 * scale, cy - 13.0 * scale, 11.0 * scale, 16.0 * scale), 5.5 * scale, 5.5 * scale)
            p.drawArc(QRectF(cx - 10.0 * scale, cy - 9.0 * scale, 20.0 * scale, 17.0 * scale), 180 * 16, 180 * 16)
            p.drawLine(QPoint(int(cx), int(cy + 8.0 * scale)), QPoint(int(cx), int(cy + 14.0 * scale)))
            p.drawLine(QPoint(int(cx - 6.0 * scale), int(cy + 14.0 * scale)), QPoint(int(cx + 6.0 * scale), int(cy + 14.0 * scale)))
        elif self.kind == "waveform":
            heights = [8, 16, 24, 14, 20, 10]
            sx = cx - (len(heights) - 1) * 5.8 * scale / 2.0
            for idx, bh in enumerate(heights):
                x = sx + idx * 5.8 * scale
                p.drawLine(QPoint(int(x), int(cy - bh * 0.5 * scale)), QPoint(int(x), int(cy + bh * 0.5 * scale)))
        elif self.kind == "slides":
            p.drawRoundedRect(QRectF(cx - 14 * scale, cy - 10 * scale, 28 * scale, 20 * scale), 3.0, 3.0)
            p.drawEllipse(QRectF(cx - 8 * scale, cy - 5 * scale, 4.0 * scale, 4.0 * scale))
            path = QPainterPath()
            path.moveTo(cx - 10 * scale, cy + 7 * scale)
            path.lineTo(cx - 3 * scale, cy + 1 * scale)
            path.lineTo(cx + 2 * scale, cy + 5 * scale)
            path.lineTo(cx + 7 * scale, cy - 1 * scale)
            path.lineTo(cx + 11 * scale, cy + 7 * scale)
            p.drawPath(path)
        else:
            p.drawEllipse(QRectF(cx - 11 * scale, cy - 11 * scale, 22 * scale, 22 * scale))
            p.drawLine(QPoint(int(cx), int(cy - 5 * scale)), QPoint(int(cx), int(cy + 5 * scale)))
            p.drawLine(QPoint(int(cx - 5 * scale), int(cy)), QPoint(int(cx + 5 * scale), int(cy)))


class _StatMiniIcon(QWidget):
    """Subtle rounded mini-icon for the 4 summary stat tiles."""

    def __init__(self, kind: str, color: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.color = QColor(color)
        self.setFixedSize(22, 22)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(self.color)
        bg.setAlpha(26)
        p.setBrush(bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, 22, 22), 6.0, 6.0)

        p.setPen(QPen(self.color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if self.kind == "time":
            p.drawEllipse(QRectF(4.0, 4.0, 14.0, 14.0))
            p.drawLine(11, 8, 11, 11)
            p.drawLine(11, 11, 14, 13)
        elif self.kind == "speaker":
            p.drawEllipse(QRectF(8.0, 4.0, 6.0, 6.0))
            p.drawArc(QRectF(5.0, 11.0, 12.0, 8.0), 0, 180 * 16)
        elif self.kind == "words":
            p.drawLine(6, 7, 16, 7)
            p.drawLine(6, 11, 14, 11)
            p.drawLine(6, 15, 11, 15)
        else:
            p.drawRoundedRect(QRectF(5.0, 5.0, 12.0, 11.0), 2.0, 2.0)
            p.drawLine(8, 12, 11, 10)
            p.drawLine(11, 10, 15, 14)


class _MetricsRibbon(QFrame):
    """
    Compact responsive Metrics Ribbon (~44px) displaying:
    ⏱ 时长 00:01:26  |  👤 发言人 1 位  |  📝 字数 168 字  |  🖼 板书 2 页
    Optimized for no clipping across standard and narrow window sizes.
    """

    def __init__(self, duration: str, speakers: int, total_chars: int, slides_count: int, parent=None):
        super().__init__(parent)
        self.setFixedHeight(44)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            f"_MetricsRibbon{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(0)

        if is_english():
            items = [
                ("time", tr("hist_metric_dur"), fmt_duration_i18n(str(duration)), C.ink_secondary),
                ("speaker", tr("hist_metric_spk"), f"{speakers}", C.ink_secondary),
                ("words", tr("hist_metric_chars"), f"{total_chars}", C.ink_secondary),
                ("slides", tr("hist_metric_slides"), f"{slides_count}", C.ink_secondary),
            ]
        else:
            items = [
                ("time", "时长", str(duration), C.ink_secondary),
                ("speaker", "发言人", f"{speakers} 位", C.ink_secondary),
                ("words", "字数", f"{total_chars} 字", C.ink_secondary),
                ("slides", "板书", f"{slides_count} 页", C.ink_secondary),
            ]

        for i, (kind, label, val, col) in enumerate(items):
            cell = QHBoxLayout()
            cell.setSpacing(6)
            cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.addWidget(_StatMiniIcon(kind, col))

            txt_box = QHBoxLayout()
            txt_box.setSpacing(4)
            txt_box.addWidget(_label(label, 12, C.ink_tertiary, 500))
            txt_box.addWidget(_label(val, 13, C.ink_primary, 700))
            cell.addLayout(txt_box)

            lay.addLayout(cell, 1)

            if i < len(items) - 1:
                sep = QFrame()
                sep.setFixedSize(1, 16)
                sep.setStyleSheet(f"background:{C.line_subtle};")
                lay.addWidget(sep)


class _AutoHeightBrowser(QTextBrowser):
    """QTextBrowser that naturally expands its height to match document content, eliminating secondary inner scrollbars."""

    def __init__(self, parent=None, min_height: int = 240, max_height: Optional[int] = None):
        super().__init__(parent)
        self._min_h = max(24, int(min_height))
        self._max_h = int(max_height) if max_height is not None else None
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if self._max_h is not None else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.document().documentLayout().documentSizeChanged.connect(self._sync_height)

    def _clamped_height(self) -> int:
        vp_w = self.viewport().width() if self.viewport() else 0
        if vp_w > 40:
            self.document().setTextWidth(float(vp_w))
        doc_h = int(self.document().size().height()) + 20
        h = max(doc_h, self._min_h)
        if self._max_h is not None:
            h = min(h, self._max_h)
        return h

    def sizeHint(self) -> QSize:
        w = self.width() if self.width() > 0 else 280
        return QSize(w, self._clamped_height())

    def minimumSizeHint(self) -> QSize:
        if self._max_h is not None:
            return QSize(160, min(self._clamped_height(), self._min_h))
        return QSize(160, self._clamped_height())

    def _sync_height(self):
        if self.isHidden():
            return
        target_h = self._clamped_height()
        if self._max_h is not None:
            # Flexible capped browser (e.g. Ask Meeting answer): grows up to target_h
            # when vertical room exists, yet yields down to min_h so parent dialog never overflows 580px.
            self.setMinimumHeight(min(target_h, self._min_h))
            self.setMaximumHeight(target_h)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        else:
            self.setFixedHeight(target_h)
        self.updateGeometry()
        pw = self.parentWidget()
        if pw is not None and getattr(pw, "objectName", lambda: "")() == "doc_card":
            pw.setFixedHeight(target_h + 44)
            pw.updateGeometry()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_height()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self.isHidden() and e.oldSize().width() != e.size().width():
            QTimer.singleShot(0, self._sync_height)


class _FloatingToast(QWidget):
    """Modern floating pill notification inside HistoryDialog with anti-aliased rounded corners & Lucide icon."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FloatingToast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 9, 18, 9)
        lay.setSpacing(8)
        self._ic = QLabel(self)
        self._ic.setFixedSize(15, 15)
        self._ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ic.setStyleSheet("background:transparent; border:none;")
        lay.addWidget(self._ic)
        self.lbl = QLabel()
        self.lbl.setFont(crisp_font(12, bold=False))
        self.lbl.setStyleSheet(
            "color:#F8FAFC; background:transparent; border:none; padding:0px;"
        )
        lay.addWidget(self.lbl)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(QColor(15, 23, 42, 238))
        p.setPen(QPen(QColor(255, 255, 255, 32), 1.0))
        p.drawRoundedRect(r, 10.0, 10.0)

    def show_message(self, msg: str, timeout_ms: int = 3000):
        clean = str(msg or "").lstrip("✓✔ ").strip()
        is_err = any(k in clean.lower() for k in ("fail", "error", "失败", "无法", "未找到"))
        if is_err:
            self._ic.setPixmap(make_menu_pixmap("alert", "#FBBF24", size=14))
        else:
            self._ic.setPixmap(make_menu_pixmap("check", "#4ADE80", size=14))
        self.lbl.setText(clean)
        self.adjustSize()
        pw = self.parentWidget()
        pw_w = pw.width() if pw else 960
        pw_h = pw.height() if pw else 700
        x = SIDEBAR_W + max(20, (pw_w - SIDEBAR_W - self.width()) // 2)
        y = max(40, pw_h - 116)
        self.move(x, y)
        self.raise_()
        self.show()
        self._timer.start(timeout_ms)


# ---------------------------------------------------------------- Shared Modal Shadow Helper
def _paint_modal_card(widget: QWidget, radius: float = float(R.lg), pad: float = 12.0) -> None:
    """Paints a Linear/macOS Sonoma floating modal card with soft multi-layer cool ambient shadow."""
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    p.fillRect(widget.rect(), Qt.GlobalColor.transparent)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

    r = QRectF(pad, pad, widget.width() - pad * 2.0, widget.height() - pad * 2.0)
    p.setPen(Qt.PenStyle.NoPen)
    for inset, dy, alpha in [(9, 4, 4), (6, 2, 7), (3, 1, 10), (1, 1, 13)]:
        sh = r.adjusted(-float(inset), -float(inset) + float(dy), float(inset), float(inset) + float(dy))
        p.setBrush(QColor(15, 23, 42, alpha))
        p.drawRoundedRect(sh, radius + float(inset) * 0.45, radius + float(inset) * 0.45)

    p.setBrush(QColor(C.bg_surface))
    p.setPen(QPen(QColor(15, 23, 42, 26), 1.0))
    p.drawRoundedRect(r, radius, radius)


# ---------------------------------------------------------------- Windows 11 Fluent Secondary Dialogs
class WinProgressDialog(QDialog):
    """Frameless rounded progress sheet replacing stock Windows QProgressDialog during media import."""

    canceled = Signal()

    def __init__(self, parent, title: str, label_text: str, cancel_text: str):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(444, 184)
        self._drag_pos = QPoint()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(34, 28, 30, 28)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        ic = QLabel()
        ic.setFixedSize(26, 26)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(make_menu_pixmap("upload", C.accent, size=14))
        ic.setStyleSheet(f"background:{C.accent_tint}; border-radius:7px; border:none;")
        hdr.addWidget(ic)
        hdr.addWidget(_label(title, 14.5, C_TEXT, 700))
        hdr.addStretch()
        lay.addLayout(hdr)

        self._lbl = _label(label_text, 12.5, C_SUB, 400, wrap=True)
        lay.addWidget(self._lbl)

        from PySide6.QtWidgets import QProgressBar
        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setStyleSheet(
            f"QProgressBar{{background:{C.line_subtle}; border:none; border-radius:4px;}}"
            f"QProgressBar::chunk{{background:{C.accent}; border-radius:4px;}}"
        )
        lay.addWidget(self._bar)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        b_cancel = QPushButton(cancel_text)
        b_cancel.setFixedHeight(30)
        b_cancel.setMinimumWidth(78)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self._on_cancel)
        btn_row.addWidget(b_cancel)
        lay.addLayout(btn_row)
        apply_crisp_font_strategy(self)

    def _on_cancel(self):
        self.canceled.emit()
        self.close()

    def setLabelText(self, text: str):
        self._lbl.setText(text)

    def setValue(self, val: int):
        self._bar.setValue(int(val))

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 54:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def paintEvent(self, e):
        _paint_modal_card(self)


class WinConfirmDialog(QDialog):
    """Windows 11 Fluent Modal Alert with ambient shadow, Lucide icon, and optional disk purge."""

    def __init__(
        self,
        parent,
        title: str,
        message: str,
        confirm_text: Optional[str] = None,
        danger: bool = True,
        show_disk_option: bool = False,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(474, 282 if show_disk_option else 238)
        self._drag_pos = QPoint()
        self._base_message = message
        self._danger = danger
        en = is_english()
        self._base_confirm_text = confirm_text or tr("confirm_delete")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 24, 28, 28)
        lay.setSpacing(10)

        # Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        cap.addStretch()
        btn_close = WinCaptionButton("close", tr("close"), parent=self)
        btn_close.clicked.connect(self.reject)
        cap.addWidget(btn_close)
        lay.addLayout(cap)

        # Body Row with Crisp Lucide Badge & Message
        body = QHBoxLayout()
        body.setSpacing(16)
        body.setContentsMargins(4, 0, 6, 2)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(44, 44)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if danger:
            icon_lbl.setPixmap(make_menu_pixmap("alert", C.rec, size=20))
            icon_lbl.setStyleSheet(
                f"background:{C.rec_tint}; border:1px solid #FECDD3; border-radius:22px;"
            )
        else:
            icon_lbl.setPixmap(make_menu_pixmap("info", C.accent, size=20))
            icon_lbl.setStyleSheet(
                f"background:{C.accent_tint}; border:1px solid #BFDBFE; border-radius:22px;"
            )
        body.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(6)
        t = _label(title, 15, C_TEXT, 700)
        txt_col.addWidget(t)
        self.lbl_msg = _label(message, 12.5, C_SUB, wrap=True)
        txt_col.addWidget(self.lbl_msg)

        if show_disk_option:
            _chk_p = (Path(__file__).resolve().parent / "resources" / "checkmark_white.png").as_posix()
            self.chk_delete_disk = QCheckBox(
                "Also permanently delete raw files on disk (free space)"
                if en else
                "同时彻底删除磁盘原始文件（释放空间）"
            )
            self.chk_delete_disk.setStyleSheet(
                f"QCheckBox{{font-family:{FONT_UI}; font-size:12px; color:{C.ink_secondary}; spacing:8px; margin-top:4px;}}"
                f"QCheckBox:hover{{color:{C.rec};}}"
                f"QCheckBox::indicator{{width:16px; height:16px; border:1.5px solid {C.line_strong}; border-radius:4px; background:{C.bg_surface};}}"
                f"QCheckBox::indicator:hover{{border-color:{C.rec};}}"
                f"QCheckBox::indicator:checked{{background:{C.rec}; border-color:{C.rec}; image:url('{_chk_p}');}}"
            )
            self.chk_delete_disk.toggled.connect(self._on_disk_option_toggled)
            txt_col.addWidget(self.chk_delete_disk)
        else:
            self.chk_delete_disk = None

        body.addLayout(txt_col, 1)
        lay.addLayout(body)

        lay.addStretch()

        # Action Buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton(tr("cancel"))
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(84)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        self.b_ok = QPushButton(self._base_confirm_text)
        self.b_ok.setFixedHeight(34)
        self.b_ok.setMinimumWidth(124)
        self.b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_confirm_btn_style(solid_danger=False)
        self.b_ok.clicked.connect(self.accept)
        btns.addWidget(self.b_ok)

        lay.addLayout(btns)
        apply_crisp_font_strategy(self)

    def _apply_confirm_btn_style(self, solid_danger: bool = False):
        if not self._danger:
            self.b_ok.setStyleSheet(qss.button("primary", R.sm))
        elif solid_danger:
            self.b_ok.setStyleSheet(
                f"QPushButton{{background:{C.rec}; color:#FFFFFF; border:none; border-radius:{R.sm}px;"
                f" font-family:{FONT_UI}; font-size:13px; font-weight:600; padding:0 16px;}}"
                "QPushButton:hover{background:#BE123C;}"
                "QPushButton:pressed{background:#9F1239;}"
            )
        else:
            self.b_ok.setStyleSheet(
                f"QPushButton{{background:{C.rec_tint}; color:{C.rec}; border:1px solid #FECDD3; border-radius:{R.sm}px;"
                f" font-family:{FONT_UI}; font-size:13px; font-weight:600; padding:0 16px;}}"
                f"QPushButton:hover{{background:{C.rec}; color:#FFFFFF; border-color:{C.rec};}}"
                "QPushButton:pressed{background:#BE123C; color:#FFFFFF; border-color:#BE123C;}"
            )

    def _on_disk_option_toggled(self, checked: bool):
        en = is_english()
        if checked:
            self.lbl_msg.setText(
                "Audio (.wav), video (.mp4), slides (.pdf), and summaries will be permanently removed from disk and cannot be recovered."
                if en else
                "原始录音 (.wav)、录像 (.mp4)、板书集锦 (.pdf) 与纪要将从磁盘彻底删除，操作不可恢复。"
            )
            self.lbl_msg.setStyleSheet(f"color:{C.rec}; font-family:{FONT}; font-size:12px; font-weight:600; line-height:140%; background:transparent;")
            self.b_ok.setText(tr("delete_from_disk_btn"))
            self._apply_confirm_btn_style(solid_danger=True)
        else:
            self.lbl_msg.setText(self._base_message)
            self.lbl_msg.setStyleSheet(f"color:{C_SUB}; font-family:{FONT}; font-size:12.5px; font-weight:400; line-height:140%; background:transparent;")
            self.b_ok.setText(self._base_confirm_text)
            self._apply_confirm_btn_style(solid_danger=False)

    def delete_from_disk(self) -> bool:
        return self.chk_delete_disk is not None and self.chk_delete_disk.isChecked()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 54:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)

    def paintEvent(self, e):
        _paint_modal_card(self)


class WinRenameSpeakerDialog(QDialog):
    """Windows 11 Fluent Modal Sheet for renaming a speaker & enrolling their voiceprint and photo."""

    def __init__(self, parent, old_name: str, avatar_pixmap: QPixmap, avatar_path: Optional[str] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(460, 342)
        self._drag_pos = QPoint()
        self._current_avatar_path = avatar_path
        self._chosen_avatar_path = None
        self._avatar_pixmap = avatar_pixmap
        en = is_english()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(34, 24, 30, 30)
        lay.setSpacing(12)

        # Header Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        title_lbl = _label(
            "Edit Speaker & Voiceprint Photo" if en else "编辑发言人与声纹头像",
            14.5, C_TEXT, 700,
        )
        cap.addWidget(title_lbl)
        cap.addStretch()
        btn_close = WinCaptionButton("close", tr("close"), parent=self)
        btn_close.clicked.connect(self.reject)
        cap.addWidget(btn_close)
        lay.addLayout(cap)

        # Body Row with Avatar + Description
        body = QHBoxLayout()
        body.setSpacing(16)

        av_col = QVBoxLayout()
        av_col.setSpacing(4)
        av_col.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.av_lbl = QLabel()
        self.av_lbl.setFixedSize(54, 54)
        if avatar_path and Path(str(avatar_path)).exists():
            self.av_lbl.setPixmap(_rounded_pixmap(QPixmap(str(avatar_path)), 54, 54, 27.0))
        else:
            self.av_lbl.setPixmap(_initial_avatar(old_name, 54, ("#2563EB", "#60A5FA")))
        self.av_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        av_col.addWidget(self.av_lbl)

        btn_pick_img = QPushButton("Change Photo" if en else "更换相片")
        btn_pick_img.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick_img.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_BLUE}; border:none; font-family:{FONT}; font-size:11px; padding:0 2px;}}"
            f"QPushButton:hover{{text-decoration:underline;}}"
        )
        btn_pick_img.clicked.connect(self._on_pick_avatar)
        av_col.addWidget(btn_pick_img)
        body.addLayout(av_col)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(4)
        disp_old = display_speaker_name(old_name)
        t = _label(
            f"Bind name & photo for '{disp_old}'" if en else f"绑定「{old_name}」的真实姓名与相片",
            13, C_TEXT, 700,
        )
        txt_col.addWidget(t)
        sub = _label(
            "MeetingSense extracts their voiceprint and photo to automatically recognize them in future meetings."
            if en else
            "系统将自动提取该发言人的声纹特征并保存对应相片。后续会议无需手动标记，将自动识别出真实姓名并显示该头像。",
            11.5, C_SUB, wrap=True,
        )
        txt_col.addWidget(sub)
        body.addLayout(txt_col, 1)
        lay.addLayout(body)

        # Input
        self.edit = QLineEdit(old_name)
        self.edit.selectAll()
        self.edit.setFixedHeight(36)
        self.edit.setPlaceholderText(
            "Enter speaker's real name (e.g. Alex, Sarah)..."
            if en else
            "输入发言人真实姓名或称呼（如：张总、李工）..."
        )
        self.edit.setStyleSheet(qss.input(R.sm))
        self.edit.returnPressed.connect(self.accept)
        lay.addWidget(self.edit)

        # Checkbox: Remember into speaker library (with crisp white checkmark)
        from PySide6.QtWidgets import QCheckBox
        _chk_p2 = (Path(__file__).resolve().parent / "resources" / "checkmark_white.png").as_posix()
        self.cb_enroll = QCheckBox(
            "Save to Team Voiceprint Library for automatic future recognition"
            if en else
            "存入团队发言人库，下次会议自动识别姓名与相片"
        )
        self.cb_enroll.setChecked(True)
        self.cb_enroll.setStyleSheet(
            f"QCheckBox{{color:{C_TEXT}; font-family:{FONT}; font-size:12px; font-weight:500; spacing:8px;}}"
            f"QCheckBox::indicator{{width:16px; height:16px; border-radius:4px; border:1px solid {C.line_strong}; background:{C.bg_surface};}}"
            f"QCheckBox::indicator:checked{{background:{C_BLUE}; border-color:{C_BLUE}; image:url('{_chk_p2}');}}"
        )
        lay.addWidget(self.cb_enroll)

        lay.addStretch()

        # Action Buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton(tr("cancel"))
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(84)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        b_ok = QPushButton("Save & Enroll" if en else "保存并记住声纹")
        b_ok.setFixedHeight(34)
        b_ok.setMinimumWidth(136)
        b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        b_ok.setStyleSheet(qss.button("primary", R.sm))
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_ok)

        lay.addLayout(btns)
        apply_crisp_font_strategy(self)

    def _on_pick_avatar(self):
        from PySide6.QtWidgets import QFileDialog
        en = is_english()
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "Select Speaker Photo" if en else "选择发言人相片",
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp);;All Files (*.*)" if en else "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)",
        )
        if fn and Path(fn).exists():
            self._chosen_avatar_path = fn
            pm = QPixmap(fn)
            if not pm.isNull():
                self.av_lbl.setPixmap(_rounded_pixmap(pm, 54, 54, 27.0))

    def get_name(self) -> str:
        return self.edit.text().strip()

    def get_avatar_path(self) -> Optional[str]:
        return self._chosen_avatar_path or self._current_avatar_path

    def should_enroll(self) -> bool:
        return self.cb_enroll.isChecked()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 54:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)
        self.edit.setFocus()

    def paintEvent(self, e):
        _paint_modal_card(self)


class WinSpeakerManualEnrollDialog(QDialog):
    """Windows 11 Fluent Modal Sheet for manually enrolling a team speaker with photo & audio sample."""

    def __init__(self, parent, edit_speaker: Optional[Dict] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(486, 386)
        self._drag_pos = QPoint()
        self._edit_speaker = edit_speaker
        self._chosen_avatar_path = edit_speaker.get("avatar_path") if edit_speaker else None
        self._chosen_audio_path = None
        en = is_english()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(34, 24, 30, 30)
        lay.setSpacing(12)

        # Header Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        title_text = (
            ("Edit Speaker Profile" if edit_speaker else "Enroll Team Speaker")
            if en else
            ("编辑发言人档案" if edit_speaker else "录入新团队发言人")
        )
        title_lbl = _label(title_text, 14.5, C_TEXT, 700)
        cap.addWidget(title_lbl)
        cap.addStretch()
        btn_close = WinCaptionButton("close", tr("close"), parent=self)
        btn_close.clicked.connect(self.reject)
        cap.addWidget(btn_close)
        lay.addLayout(cap)

        # Body: Avatar + Form
        body = QHBoxLayout()
        body.setSpacing(16)

        # Avatar Column
        av_col = QVBoxLayout()
        av_col.setSpacing(5)
        av_col.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.av_lbl = QLabel()
        self.av_lbl.setFixedSize(60, 60)
        if self._chosen_avatar_path and Path(self._chosen_avatar_path).exists():
            init_pm = _rounded_pixmap(QPixmap(self._chosen_avatar_path), 60, 60, 30.0)
        else:
            init_ch = str(edit_speaker.get("name", "友")) if edit_speaker else ("A" if en else "友")
            init_pm = _initial_avatar(init_ch, 60, ("#2563EB", "#60A5FA"))
        self.av_lbl.setPixmap(init_pm)
        av_col.addWidget(self.av_lbl)

        btn_pick_img = QPushButton("Choose Photo" if en else "选择相片")
        btn_pick_img.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick_img.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_BLUE}; border:none; font-family:{FONT}; font-size:11px;}}"
            f"QPushButton:hover{{text-decoration:underline;}}"
        )
        btn_pick_img.clicked.connect(self._on_pick_avatar)
        av_col.addWidget(btn_pick_img)
        body.addLayout(av_col)

        # Form Column
        form_col = QVBoxLayout()
        form_col.setSpacing(6)

        t_lbl = _label("Speaker Name" if en else "发言人姓名", 12, C_TEXT, 700)
        form_col.addWidget(t_lbl)
        init_name = edit_speaker.get("name", "") if edit_speaker else ""
        self.edit_name = QLineEdit(init_name)
        self.edit_name.setFixedHeight(36)
        self.edit_name.setPlaceholderText("e.g. Alex, Sarah..." if en else "例如：张总、王工、李敏...")
        self.edit_name.setStyleSheet(qss.input(R.sm))
        form_col.addWidget(self.edit_name)

        # Audio sample selection
        form_col.addSpacing(4)
        aud_lbl = _label("Voice Sample (optional)" if en else "音频样本 (可选，用于提取声纹)", 12, C_TEXT, 700)
        form_col.addWidget(aud_lbl)

        aud_row = QHBoxLayout()
        aud_row.setSpacing(8)
        self.lbl_audio = _label(
            "No audio selected yet" if en else "未导入音频（可保存后在会议中自动绑定）",
            11.5, C_SUB,
        )
        if edit_speaker and edit_speaker.get("has_embedding"):
            self.lbl_audio.setText("CAM++ voiceprint extracted" if en else "已提取 CAM++ 声纹特征")
            self.lbl_audio.setStyleSheet(f"color:{C.success}; font-family:{FONT}; font-size:11.5px; font-weight:600; background:transparent;")
        aud_row.addWidget(self.lbl_audio, 1)

        btn_pick_aud = QPushButton("Browse..." if en else "选择音频...")
        btn_pick_aud.setFixedHeight(30)
        btn_pick_aud.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick_aud.setStyleSheet(qss.button("secondary", R.xs))
        btn_pick_aud.clicked.connect(self._on_pick_audio)
        aud_row.addWidget(btn_pick_aud)
        form_col.addLayout(aud_row)

        body.addLayout(form_col, 1)
        lay.addLayout(body)

        lay.addSpacing(4)
        tip = _label(
            "Tip: Once enrolled, MeetingSense automatically matches this speaker by voiceprint and facial features in future meetings."
            if en else
            "提示：录入后，下次无论开启新会议还是回顾录音，系统都将通过声纹与人脸特征自动匹配此发言人。",
            11.5, C_SUB, wrap=True,
        )
        lay.addWidget(tip)

        lay.addStretch()

        # Action Buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton(tr("cancel"))
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(84)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        b_ok = QPushButton("Save Profile" if en else "保存发言人档案")
        b_ok.setFixedHeight(34)
        b_ok.setMinimumWidth(136)
        b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        b_ok.setStyleSheet(qss.button("primary", R.sm))
        b_ok.clicked.connect(self._on_save)
        btns.addWidget(b_ok)

        lay.addLayout(btns)
        apply_crisp_font_strategy(self)

    def _on_pick_avatar(self):
        from PySide6.QtWidgets import QFileDialog
        en = is_english()
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "Select Speaker Photo" if en else "选择发言人相片",
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp);;All Files (*.*)" if en else "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)",
        )
        if fn and Path(fn).exists():
            self._chosen_avatar_path = fn
            pm = QPixmap(fn)
            if not pm.isNull():
                self.av_lbl.setPixmap(_rounded_pixmap(pm, 60, 60, 30.0))

    def _on_pick_audio(self):
        from PySide6.QtWidgets import QFileDialog
        en = is_english()
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "Select Voice Sample" if en else "选择发言人语音样本",
            "",
            "Audio Files (*.wav *.mp3 *.m4a *.aac *.flac);;All Files (*.*)" if en else "音频文件 (*.wav *.mp3 *.m4a *.aac *.flac);;所有文件 (*.*)",
        )
        if fn and Path(fn).exists():
            self._chosen_audio_path = fn
            self.lbl_audio.setText((f"Selected: {Path(fn).name[:20]}" if en else f"已选择: {Path(fn).name[:20]}"))
            self.lbl_audio.setStyleSheet(f"color:{C.success}; font-family:{FONT}; font-size:11.5px; font-weight:600; background:transparent;")

    def _on_save(self):
        name = self.edit_name.text().strip()
        if not name:
            self.edit_name.setFocus()
            return
        self.accept()

    def get_data(self) -> Dict[str, object]:
        return {
            "name": self.edit_name.text().strip(),
            "avatar_path": self._chosen_avatar_path,
            "audio_path": self._chosen_audio_path,
        }

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 54:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)
        self.edit_name.setFocus()

    def paintEvent(self, e):
        _paint_modal_card(self)


class _LightboxImageView(QWidget):
    """Responsive aspect-fit HiDPI canvas for WinSlideLightbox that scales cleanly in normal & fullscreen modes."""

    def __init__(self, img_path: str, parent=None):
        super().__init__(parent)
        self._src_pm = QPixmap(img_path) if (img_path and Path(img_path).exists()) else QPixmap()
        self._cached_key = None
        self._cached_pm = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(220)

    def paintEvent(self, e):
        w, h = self.width(), self.height()
        if w <= 4 or h <= 4:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._src_pm.isNull():
            dpr = max(2.0, float(self.devicePixelRatioF()))
            key = (w, h, round(dpr, 2))
            if self._cached_key != key:
                self._cached_pm = _rounded_pixmap(self._src_pm, w, h, 10.0, dpr=dpr, crop=False)
                self._cached_key = key
            p.drawPixmap(0, 0, self._cached_pm)
        else:
            r = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            p.setBrush(QColor("#181715"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, 10.0, 10.0)


class WinSlideLightbox(QDialog):
    """Windows 11 Fluent Lightbox Modal for viewing captured whiteboard / slide images."""

    def __init__(self, parent, img_path: str, title: str, ocr_text: str):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(900, 636)
        self.setMinimumSize(680, 480)
        self.img_path = img_path
        self._drag_pos = QPoint()
        en = is_english()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 24, 28, 30)
        lay.setSpacing(12)

        # Header with Windows Caption Controls
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        hdr.addWidget(_label(title, 15, C_TEXT, 700))
        hdr.addStretch()

        btn_ext = _pill_button("Open in Photos" if en else "在系统照片中打开")
        btn_ext.setFixedHeight(30)
        btn_ext.clicked.connect(lambda: os.startfile(str(Path(img_path).resolve())) if Path(img_path).exists() else None)
        hdr.addWidget(btn_ext)

        self._btn_max = WinCaptionButton("max", tr("maximize"), is_maximized_fn=self.isFullScreen, parent=self)
        self._btn_max.clicked.connect(self._toggle_fullscreen)
        hdr.addWidget(self._btn_max)

        btn_close = WinCaptionButton("close", tr("close"), parent=self)
        btn_close.clicked.connect(self.accept)
        hdr.addWidget(btn_close)
        lay.addLayout(hdr)

        self._img_view = _LightboxImageView(img_path, self)
        lay.addWidget(self._img_view, 1)

        if ocr_text.strip():
            ocr_box = QFrame()
            ocr_box.setObjectName("lightbox_ocr_box")
            ocr_box.setStyleSheet(
                f"QFrame#lightbox_ocr_box{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;}}"
            )
            ol = QHBoxLayout(ocr_box)
            ol.setContentsMargins(14, 10, 12, 10)
            ol.setSpacing(12)

            ocr_lbl_prefix = "OCR Text: " if en else "OCR 识别文本："
            ocr_browser = QTextBrowser()
            ocr_browser.setFrameShape(QFrame.Shape.NoFrame)
            ocr_browser.setMaximumHeight(82)
            ocr_browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            ocr_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            ocr_browser.setStyleSheet(
                f"QTextBrowser{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:12px;}}"
                "QScrollBar:vertical{width:5px; background:transparent;}"
                "QScrollBar::handle:vertical{background:rgba(148,163,184,0.5); border-radius:2.5px;}"
                "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
            )
            safe_ocr = _html.escape(ocr_text.strip()).replace("\n", "<br>")
            ocr_browser.setHtml(
                f"<div style='line-height:145%; color:{C_SUB};'>"
                f"<b style='color:{C_TEXT};'>{ocr_lbl_prefix}</b>{safe_ocr}</div>"
            )
            ol.addWidget(ocr_browser, 1)

            copy_default = "Copy Text" if en else "复制文字"
            btn_cp = _pill_button(copy_default)
            btn_cp.setIcon(make_menu_icon("copy", C.ink_secondary, size=13, pad_right=4))
            btn_cp.setIconSize(QSize(17, 13))
            btn_cp.setFixedHeight(30)

            def _safe_restore_copy():
                try:
                    btn_cp.setText(copy_default)
                except RuntimeError:
                    pass

            def _do_copy_ocr():
                QApplication.clipboard().setText(ocr_text)
                btn_cp.setText("Copied" if en else "已复制")
                QTimer.singleShot(1400, _safe_restore_copy)

            btn_cp.clicked.connect(_do_copy_ocr)
            ol.addWidget(btn_cp, 0, Qt.AlignmentFlag.AlignTop)
            lay.addWidget(ocr_box)
        apply_crisp_font_strategy(self)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._btn_max.update()
        remove_win11_border(self)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 58:
            self._toggle_fullscreen()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 58:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull() and not self.isFullScreen():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self._toggle_fullscreen()
                e.accept()
                return
            self.accept()
            return
        super().keyPressEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)

    def paintEvent(self, e):
        if self.isFullScreen():
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(C.bg_surface))
        else:
            _paint_modal_card(self)


# Backward compatibility aliases
_AppleConfirmDialog = WinConfirmDialog
_AppleRenameSpeakerDialog = WinRenameSpeakerDialog
_AppleSlideLightbox = WinSlideLightbox


class WinInputDialog(QDialog):
    """Unified frameless rounded input modal matching MeetingSense design tokens."""

    def __init__(
        self,
        parent,
        title: str,
        subtitle: str = "",
        mode: str = "text",  # "text" | "multiline" | "choice"
        text: str = "",
        placeholder: str = "",
        items: Optional[List[str]] = None,
        editable: bool = True,
        ok_text: Optional[str] = None,
        allow_empty: bool = False,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._mode = mode
        self._allow_empty = allow_empty
        self._drag_pos = QPoint()

        if mode == "multiline":
            self.setFixedSize(492, 304)
        else:
            self.setFixedSize(460, 232)

        en = is_english()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(36, 28, 32, 32)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        hdr.addWidget(_label(title, 15.5, C_TEXT, 700))
        hdr.addStretch()
        btn_close = WinCaptionButton("close", tr("close"), parent=self)
        btn_close.clicked.connect(self.reject)
        hdr.addWidget(btn_close)
        lay.addLayout(hdr)

        if subtitle:
            lay.addWidget(_label(subtitle, 12.5, C_SUB, 400, wrap=True))

        chevron_p = (Path(__file__).resolve().parent / "resources" / "chevron_down.png").as_posix()
        if mode == "multiline":
            self._editor = QTextEdit()
            self._editor.setPlainText(text or "")
            if placeholder:
                self._editor.setPlaceholderText(placeholder)
            self._editor.setStyleSheet(
                f"QTextEdit{{background:{C.bg_canvas}; color:{C_TEXT}; border:1px solid {C.line_strong};"
                f" border-radius:{R.sm}px; padding:10px 12px; font-family:{FONT}; font-size:13px;"
                f" selection-background-color:{C.accent_tint}; selection-color:{C_TEXT};}}"
                f"QTextEdit:focus{{background:{C.bg_surface}; border:1.5px solid {C.accent};}}"
            )
            lay.addWidget(self._editor, 1)
        elif mode == "choice":
            self._combo = QComboBox()
            self._combo.setEditable(editable)
            self._combo.setFixedHeight(36)
            self._combo.setStyleSheet(
                f"QComboBox{{background:{C.bg_canvas}; color:{C_TEXT}; border:1px solid {C.line_strong};"
                f" border-radius:{R.sm}px; padding:4px 32px 4px 12px; font-family:{FONT}; font-size:13px;}}"
                f"QComboBox:focus{{background:{C.bg_surface}; border:1.5px solid {C.accent};}}"
                f"QComboBox::drop-down{{subcontrol-origin:padding; subcontrol-position:top right; width:28px; border:none; background:transparent;}}"
                f"QComboBox::down-arrow{{image:url('{chevron_p}'); width:11px; height:11px;}}"
                f"QComboBox QAbstractItemView{{background:{C.bg_surface}; color:{C_TEXT};"
                f" selection-background-color:{C.accent_tint}; selection-color:{C.accent};"
                f" border:1px solid {C.line_strong}; border-radius:{R.sm}px; padding:4px; outline:none;}}"
                f"QComboBox QAbstractItemView::item{{min-height:28px; padding:4px 8px; border-radius:4px; font-size:13px;}}"
            )
            for it in (items or []):
                self._combo.addItem(str(it))
            if text:
                idx = self._combo.findText(text)
                if idx >= 0:
                    self._combo.setCurrentIndex(idx)
                elif editable:
                    self._combo.setEditText(text)
            if editable and self._combo.lineEdit():
                if placeholder:
                    self._combo.lineEdit().setPlaceholderText(placeholder)
                self._combo.lineEdit().returnPressed.connect(self._on_accept)
            lay.addWidget(self._combo)
        else:
            self._line = QLineEdit(text or "")
            self._line.setFixedHeight(38)
            if placeholder:
                self._line.setPlaceholderText(placeholder)
            self._line.setStyleSheet(
                f"QLineEdit{{background:{C.bg_canvas}; color:{C_TEXT}; border:1px solid {C.line_strong};"
                f" border-radius:{R.sm}px; padding:6px 12px; font-family:{FONT}; font-size:13.5px;"
                f" selection-background-color:{C.accent_tint}; selection-color:{C_TEXT};}}"
                f"QLineEdit:focus{{background:{C.bg_surface}; border:1.5px solid {C.accent};}}"
            )
            self._line.returnPressed.connect(self._on_accept)
            lay.addWidget(self._line)

        lay.addStretch()

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton("Cancel" if en else "取消")
        b_cancel.setFixedHeight(34)
        b_cancel.setMinimumWidth(82)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        b_ok = QPushButton(ok_text or ("Save" if en else "保存"))
        b_ok.setFixedHeight(34)
        b_ok.setMinimumWidth(88)
        b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        b_ok.setStyleSheet(qss.button("primary", R.sm))
        b_ok.clicked.connect(self._on_accept)
        btns.addWidget(b_ok)
        lay.addLayout(btns)
        apply_crisp_font_strategy(self)

    def _on_accept(self):
        val = self.value().strip()
        if not val and not self._allow_empty:
            if self._mode == "text":
                self._line.setFocus()
            elif self._mode == "multiline":
                self._editor.setFocus()
            return
        self.accept()

    def value(self) -> str:
        if self._mode == "multiline":
            return self._editor.toPlainText()
        if self._mode == "choice":
            return self._combo.currentText()
        return self._line.text()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        if (
            self._mode == "multiline"
            and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and (e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            self._on_accept()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 56:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)
        if self._mode == "text":
            self._line.setFocus()
            self._line.selectAll()
        elif self._mode == "multiline":
            self._editor.setFocus()
        elif self._mode == "choice":
            self._combo.setFocus()
            if self._combo.isEditable() and self._combo.lineEdit():
                self._combo.lineEdit().selectAll()

    def paintEvent(self, e):
        _paint_modal_card(self)

    @classmethod
    def get_text(cls, parent, title: str, subtitle: str = "", text: str = "", placeholder: str = "", ok_text: Optional[str] = None) -> Tuple[str, bool]:
        dlg = cls(parent, title=title, subtitle=subtitle, mode="text", text=text, placeholder=placeholder, ok_text=ok_text)
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return (dlg.value(), ok)

    @classmethod
    def get_multiline(cls, parent, title: str, subtitle: str = "", text: str = "", ok_text: Optional[str] = None) -> Tuple[str, bool]:
        dlg = cls(parent, title=title, subtitle=subtitle, mode="multiline", text=text, ok_text=ok_text)
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return (dlg.value(), ok)

    @classmethod
    def get_choice(
        cls,
        parent,
        title: str,
        subtitle: str = "",
        items: Optional[List[str]] = None,
        current: str = "",
        editable: bool = True,
        allow_empty: bool = False,
        ok_text: Optional[str] = None,
    ) -> Tuple[str, bool]:
        dlg = cls(
            parent,
            title=title,
            subtitle=subtitle,
            mode="choice",
            text=current,
            items=items,
            editable=editable,
            allow_empty=allow_empty,
            ok_text=ok_text,
        )
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return (dlg.value(), ok)


# ---------------------------------------------------------------- Interactive Audio Timeline & Player Bar
class _AppleTimelineScrubber(QWidget):
    """
    Apple Voice Memos / Feishu Minutes style timeline scrubber:
    - Shows colored speaker segment bars along the timeline
    - Smooth Playhead thumb & click/drag seeking (commits audio seek on mouse release)
    """
    seek_requested = Signal(float)  # target seconds committed on release
    scrub_preview = Signal(float)   # lightweight live preview timestamp while dragging

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

        self.duration_sec = 1.0
        self.current_sec = 0.0
        self.segments: List[Tuple[float, float, str]] = []  # (start_s, end_s, hex_color)
        self._dragging = False
        self._hovered = False

    def set_timeline_data(self, duration_sec: float, segments: List[Tuple[float, float, str]]):
        self.duration_sec = max(0.5, float(duration_sec))
        self.segments = segments or []
        self.update()

    def set_position(self, sec: float):
        if not self._dragging:
            self.current_sec = max(0.0, min(self.duration_sec, float(sec)))
            self.update()

    def _x_to_sec(self, x: float) -> float:
        pad = 10.0
        usable_w = max(1.0, self.width() - 2 * pad)
        ratio = max(0.0, min(1.0, (x - pad) / usable_w))
        return ratio * self.duration_sec

    def enterEvent(self, e):
        self._hovered = True
        self.update()

    def leaveEvent(self, e):
        self._hovered = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            target = self._x_to_sec(e.position().x())
            self.current_sec = target
            self.update()
            self.scrub_preview.emit(target)
            e.accept()

    def mouseMoveEvent(self, e):
        if self._dragging and (e.buttons() & Qt.MouseButton.LeftButton):
            target = self._x_to_sec(e.position().x())
            self.current_sec = target
            self.update()
            self.scrub_preview.emit(target)
            e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            target = self._x_to_sec(e.position().x())
            self.current_sec = target
            self.update()
            self.seek_requested.emit(target)
            e.accept()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        pad = 8.0
        usable_w = max(1.0, w - 2 * pad)
        cy = h / 2.0
        track_h = 4.0 if not self._hovered else 5.5

        # 1. Clean Continuous Background Track
        track_rect = QRectF(pad, cy - track_h / 2.0, usable_w, track_h)
        p.setBrush(QColor(C.line_subtle))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        # 1b. Subtle Speaker Segment Ticks along the Timeline Track (per DESIGN.md §8.10)
        if self.segments and self.duration_sec > 0.5:
            for s_t, e_t, hex_col in self.segments:
                r0 = max(0.0, min(1.0, s_t / self.duration_sec))
                r1 = max(r0, min(1.0, e_t / self.duration_sec))
                sx = pad + r0 * usable_w
                sw = max(2.0, (r1 - r0) * usable_w)
                seg_c = QColor(hex_col)
                seg_c.setAlpha(68)
                p.setBrush(seg_c)
                p.drawRoundedRect(QRectF(sx, cy - track_h / 2.0, sw, track_h), track_h / 2.0, track_h / 2.0)

        # 2. Played Progress Fill (Smooth continuous cobalt bar)
        progress_ratio = max(0.0, min(1.0, self.current_sec / self.duration_sec))
        fill_w = progress_ratio * usable_w
        if fill_w > 0.5:
            p.setBrush(QColor(C.accent))
            p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, fill_w, track_h), track_h / 2.0, track_h / 2.0)

        # 3. Refined Playhead Knob (restrained at rest, slightly larger on hover/drag)
        knob_x = pad + fill_w
        knob_r = 6.0 if (self._hovered or self._dragging) else 5.0
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(QColor(C.accent), 1.8))
        p.drawEllipse(QRectF(knob_x - knob_r, cy - knob_r, knob_r * 2.0, knob_r * 2.0))


class _VideoPlaybackDialog(QDialog):
    """Dark-studio cinema QtMultimedia video player dialog for recorded meeting MP4s."""

    def __init__(self, video_path: Path, title: str = "", parent=None):
        super().__init__(parent)
        self.video_path = Path(video_path)
        en = is_english()
        disp_title = title or ("Meeting Video Replay" if en else "会议录像回放")
        self.setWindowTitle(disp_title)
        # Frameless solid-dark shell (NO WA_TranslucentBackground so QVideoWidget GPU surface always paints cleanly)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.resize(880, 560)
        self.setMinimumSize(640, 420)
        self.setStyleSheet("QDialog{background:#0F1117; color:#F8FAFC; border:1px solid #262B36;}")

        self._player = None
        self._audio_out = None
        self._seeking = False
        self._drag_pos = QPoint()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Sleek dark-studio title bar
        hdr_bar = QFrame(self)
        hdr_bar.setObjectName("vid_hdr")
        hdr_bar.setFixedHeight(44)
        hdr_bar.setStyleSheet("QFrame#vid_hdr{background:#141720; border-bottom:1px solid #222734;}")
        hl = QHBoxLayout(hdr_bar)
        hl.setContentsMargins(16, 0, 10, 0)
        hl.setSpacing(8)

        vid_ic = QLabel(hdr_bar)
        vid_ic.setFixedSize(16, 16)
        vid_ic.setPixmap(make_menu_pixmap("video", "#60A5FA", size=15))
        hl.addWidget(vid_ic)

        lbl_title = QLabel(disp_title, hdr_bar)
        lbl_title.setFont(crisp_font(13, bold=True))
        lbl_title.setStyleSheet("color:#F1F5F9; background:transparent; border:none;")
        hl.addWidget(lbl_title, 1)

        btn_ext = QPushButton("External Player" if en else "系统播放器打开", hdr_bar)
        btn_ext.setFixedHeight(26)
        btn_ext.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ext.setStyleSheet(
            f"QPushButton{{background:#1E2433; color:#CBD5E1; border:1px solid #2E364A; border-radius:6px;"
            f" padding:0 10px; font-family:{FONT}; font-size:11.5px; font-weight:500;}}"
            "QPushButton:hover{background:#283044; color:#FFFFFF; border-color:#3B4660;}"
        )
        btn_ext.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.video_path.resolve()))))
        hl.addWidget(btn_ext)

        self._btn_max = QPushButton("□", hdr_bar)
        self._btn_max.setFixedSize(28, 26)
        self._btn_max.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_max.setToolTip(tr("maximize"))
        self._btn_max.setStyleSheet(
            "QPushButton{background:transparent; color:#CBD5E1; border:none; border-radius:6px; font-size:13px;}"
            "QPushButton:hover{background:rgba(255,255,255,0.10); color:#FFFFFF;}"
        )
        self._btn_max.clicked.connect(self._toggle_max)
        hl.addWidget(self._btn_max)

        btn_close = QPushButton("", hdr_bar)
        btn_close.setFixedSize(28, 26)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip(tr("close"))
        btn_close.setIcon(make_menu_icon("x", "#CBD5E1", size=14))
        btn_close.setIconSize(QSize(14, 14))
        btn_close.setStyleSheet(
            "QPushButton{background:transparent; border:none; border-radius:6px;}"
            f"QPushButton:hover{{background:{C.rec};}}"
        )
        btn_close.clicked.connect(self.close)
        hl.addWidget(btn_close)
        lay.addWidget(hdr_bar)

        # Video viewport
        body = QWidget(self)
        body.setStyleSheet("background:#0A0C10;")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(10, 10, 10, 10)
        bl.setSpacing(0)
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
            self._video_widget = QVideoWidget(body)
            self._video_widget.setMinimumHeight(320)
            bl.addWidget(self._video_widget, 1)

            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(1.0)
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio_out)
            self._player.setVideoOutput(self._video_widget)
            self._player.setSource(QUrl.fromLocalFile(str(self.video_path.resolve())))
        except Exception as e:
            lbl = QLabel(
                f"Embedded player unavailable ({e}). Use External Player above."
                if en else
                f"内嵌播放器不可用（{e}），可点击右上角按钮用系统播放器打开。"
            )
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color:#94A3B8; font-size:13px;")
            bl.addWidget(lbl, 1)
        lay.addWidget(body, 1)

        # Sleek dark bottom control bar
        ctrl_bar = QFrame(self)
        ctrl_bar.setObjectName("vid_ctrl")
        ctrl_bar.setFixedHeight(56)
        ctrl_bar.setStyleSheet("QFrame#vid_ctrl{background:#141720; border-top:1px solid #222734;}")
        ctrl = QHBoxLayout(ctrl_bar)
        ctrl.setContentsMargins(16, 0, 16, 0)
        ctrl.setSpacing(12)

        self.btn_play = QPushButton("", ctrl_bar)
        self.btn_play.setIcon(make_menu_icon("play", "#FFFFFF", size=14))
        self.btn_play.setIconSize(QSize(14, 14))
        self.btn_play.setFixedSize(36, 36)
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:#FFFFFF; border:none; border-radius:18px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_play.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.btn_play)

        self.lbl_pos = QLabel("00:00 / 00:00", ctrl_bar)
        self.lbl_pos.setStyleSheet("color:#CBD5E1; font-size:12px; font-family:'Segoe UI', sans-serif; background:transparent;")
        ctrl.addWidget(self.lbl_pos)

        _dark_slider_css = (
            "QSlider::groove:horizontal{height:4px; background:#2A3040; border-radius:2px;}"
            f"QSlider::sub-page:horizontal{{background:{C.accent}; border-radius:2px;}}"
            "QSlider::handle:horizontal{background:#FFFFFF; border:1.8px solid #2563EB;"
            " width:11px; height:11px; margin:-4px 0; border-radius:5.5px;}"
            "QSlider::handle:horizontal:hover{background:#EFF6FF;}"
        )
        self.slider_pos = QSlider(Qt.Orientation.Horizontal, ctrl_bar)
        self.slider_pos.setRange(0, 1000)
        self.slider_pos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider_pos.setStyleSheet(_dark_slider_css)
        self.slider_pos.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider_pos.sliderReleased.connect(self._commit_seek)
        ctrl.addWidget(self.slider_pos, 1)

        lbl_vol = QLabel(ctrl_bar)
        lbl_vol.setFixedSize(18, 18)
        lbl_vol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_vol.setPixmap(make_menu_pixmap("volume", "#94A3B8", size=15))
        lbl_vol.setStyleSheet("background:transparent;")
        ctrl.addWidget(lbl_vol)

        self.slider_vol = QSlider(Qt.Orientation.Horizontal, ctrl_bar)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(100)
        self.slider_vol.setFixedWidth(84)
        self.slider_vol.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider_vol.setStyleSheet(_dark_slider_css)
        self.slider_vol.valueChanged.connect(self._on_vol_changed)
        ctrl.addWidget(self.slider_vol)
        lay.addWidget(ctrl_bar)

        if self._player is not None:
            self._player.positionChanged.connect(self._on_pos_changed)
            self._player.durationChanged.connect(self._on_dur_changed)
            self._player.playbackStateChanged.connect(self._on_state_changed)
            self._player.play()

    def _toggle_max(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Space:
            self._toggle_play()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 44 and not self.isMaximized():
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull() and not self.isMaximized():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def mouseReleaseEvent(self, e):
        self._drag_pos = QPoint()
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 44:
            self._toggle_max()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def _toggle_play(self):
        if self._player is None:
            return
        from PySide6.QtMultimedia import QMediaPlayer
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _on_state_changed(self, state):
        from PySide6.QtMultimedia import QMediaPlayer
        is_p = state == QMediaPlayer.PlaybackState.PlayingState
        self.btn_play.setIcon(make_menu_icon("pause" if is_p else "play", "#FFFFFF", size=14))

    def _on_dur_changed(self, dur_ms: int):
        self.slider_pos.setRange(0, max(1, int(dur_ms)))
        self._update_time_lbl(self._player.position() if self._player else 0, dur_ms)

    def _on_pos_changed(self, pos_ms: int):
        if not self._seeking:
            self.slider_pos.setValue(int(pos_ms))
        dur_ms = self._player.duration() if self._player else 0
        self._update_time_lbl(pos_ms, dur_ms)

    def _update_time_lbl(self, pos_ms: int, dur_ms: int):
        self.lbl_pos.setText(f"{fmt_ts(pos_ms / 1000.0)} / {fmt_ts(dur_ms / 1000.0)}")

    def _commit_seek(self):
        self._seeking = False
        if self._player is not None:
            self._player.setPosition(int(self.slider_pos.value()))

    def _on_vol_changed(self, val: int):
        if self._audio_out is not None:
            self._audio_out.setVolume(max(0.0, min(1.0, val / 100.0)))

    def closeEvent(self, event):
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        super().closeEvent(event)


class _AudioPlayerBar(QFrame):
    """
    Bottom Audio Player Dock for synchronized transcript playback.
    Emits `position_changed(sec)` at ~12Hz during playback so transcript cards highlight & auto-scroll.
    """
    position_changed = Signal(float)
    watch_video_requested = Signal()
    _audio_loaded = Signal(int, object, int, float)  # (gen, samples, sample_rate, duration_sec)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("audio_dock")
        self.setFixedHeight(64)
        self.setStyleSheet(
            f"QFrame#audio_dock{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
        )

        self._audio_samples: Optional[np.ndarray] = None
        self._sample_rate: int = 16000
        self.duration_sec: float = 0.0
        self.current_sec: float = 0.0
        self.is_playing: bool = False
        self.speed: float = 1.0
        self.volume: float = 1.0
        self.is_muted: bool = False
        self._play_wall_t0: float = 0.0
        self._play_offset_sec: float = 0.0
        self._segment_end_sec: Optional[float] = None
        self._load_gen: int = 0
        self._pending_segments_meta: List[Tuple[float, float, str]] = []

        self._audio_loaded.connect(self._on_audio_loaded)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(80)
        self._tick_timer.timeout.connect(self._on_tick)

        self._build_ui()

    def _make_skip_icon(self, forward: bool = True):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QIcon
        pm = QPixmap(44, 44)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        col = QColor(C_SUB)
        p.setPen(QPen(col, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if forward:
            p.drawArc(QRectF(8.0, 9.0, 28.0, 28.0), 90 * 16, -270 * 16)
            p.drawLine(QPointF(21.0, 5.2), QPointF(26.2, 9.0))
            p.drawLine(QPointF(26.2, 9.0), QPointF(21.2, 12.8))
        else:
            p.drawArc(QRectF(8.0, 9.0, 28.0, 28.0), 90 * 16, 270 * 16)
            p.drawLine(QPointF(23.0, 5.2), QPointF(17.8, 9.0))
            p.drawLine(QPointF(17.8, 9.0), QPointF(22.8, 12.8))
        p.setPen(col)
        f = QFont("Segoe UI")
        f.setPixelSize(16)
        f.setWeight(QFont.Weight.Bold)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias)
        p.setFont(f)
        p.drawText(QRectF(8.0, 12.0, 28.0, 22.0), Qt.AlignmentFlag.AlignCenter, "5")
        p.end()
        pm.setDevicePixelRatio(2.0)
        return QIcon(pm)

    def _make_vol_icon(self, muted: bool = False):
        return make_menu_icon("volume_mute" if muted else "volume", C_TER if muted else C_SUB, size=16)

    def _build_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(8)

        # 1. Rewind -5s button (crisp vector skip icon)
        self.btn_back = QPushButton("")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setFixedSize(30, 30)
        self.btn_back.setToolTip("快退 5 秒")
        self.btn_back.setIcon(self._make_skip_icon(forward=False))
        self.btn_back.setIconSize(QSize(22, 22))
        self.btn_back.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; border-radius:8px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_TEXT};}}"
        )
        self.btn_back.clicked.connect(lambda: self.seek_to(self.current_sec - 5.0))
        lay.addWidget(self.btn_back)

        # 2. Play / Pause Circular Button (crisp Lucide play/pause SVG)
        self.btn_play = QPushButton("")
        self.btn_play.setIcon(make_menu_icon("play", "#FFFFFF", size=15))
        self.btn_play.setIconSize(QSize(15, 15))
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.setFixedSize(38, 38)
        self.btn_play.setToolTip("播放 / 暂停会议录音")
        self.btn_play.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:19px; padding-left:2px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}} QPushButton:pressed{{background:{C.accent_pressed};}}"
            f"QPushButton:disabled{{background:{C.line_strong}; color:{C.bg_surface};}}"
        )
        self.btn_play.clicked.connect(self.toggle_play)
        lay.addWidget(self.btn_play)

        # 3. Forward +5s button (crisp vector skip icon)
        self.btn_fwd = QPushButton("")
        self.btn_fwd.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fwd.setFixedSize(30, 30)
        self.btn_fwd.setToolTip("快进 5 秒")
        self.btn_fwd.setIcon(self._make_skip_icon(forward=True))
        self.btn_fwd.setIconSize(QSize(22, 22))
        self.btn_fwd.setStyleSheet(self.btn_back.styleSheet())
        self.btn_fwd.clicked.connect(lambda: self.seek_to(self.current_sec + 5.0))
        lay.addWidget(self.btn_fwd)

        # 4. Current Time Label (Clean sans-serif typography, zero dotted/slashed zeros)
        self.lbl_cur = _label("00:00", 12, C_TEXT, 600)
        self.lbl_cur.setStyleSheet(self.lbl_cur.styleSheet() + "font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif;")
        self.lbl_cur.setFixedWidth(40)
        self.lbl_cur.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.lbl_cur)

        # 5. Interactive Scrubber (clean continuous track, hint moved to tooltip)
        self.scrubber = _AppleTimelineScrubber(self)
        self.scrubber.setToolTip(tr("hist_player_hint"))
        self.scrubber.scrub_preview.connect(lambda s: self.lbl_cur.setText(fmt_ts(s)))
        self.scrubber.seek_requested.connect(self.seek_to)
        lay.addWidget(self.scrubber, 1)

        # 6. Total Duration Label
        self.lbl_total = _label("00:00", 12, C_SUB, 500)
        self.lbl_total.setStyleSheet(self.lbl_total.styleSheet() + "font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif;")
        self.lbl_total.setFixedWidth(40)
        lay.addWidget(self.lbl_total)

        # 7. Hidden status holder (keeps backward-compatible attribute without cluttering player bar)
        self.lbl_speaker_now = _label("", 11.5, C.ink_tertiary, 500)
        self.lbl_speaker_now.hide()

        # 8. Playback Speed Pill Button
        self.btn_speed = QPushButton("1.0x")
        self.btn_speed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_speed.setFixedSize(44, 26)
        self.btn_speed.setToolTip("Playback speed" if is_english() else "切换回放倍速")
        self.btn_speed.setStyleSheet(
            f"QPushButton{{background:{C.bg_sunken}; color:{C_TEXT}; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;"
            f" font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:11.5px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_BLUE};}}"
        )
        self.btn_speed.clicked.connect(self._cycle_speed)
        lay.addWidget(self.btn_speed)

        # 9. Mute toggle (crisp monochrome vector speaker icon, zero OS emoji) + Volume slider
        self.btn_mute = QPushButton("")
        self.btn_mute.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mute.setFixedSize(26, 26)
        self.btn_mute.setIcon(self._make_vol_icon(False))
        self.btn_mute.setIconSize(QSize(16, 16))
        self.btn_mute.setToolTip("Mute / Unmute" if is_english() else "静音 / 取消静音")
        self.btn_mute.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_TEXT}; border:none; border-radius:6px;}}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
        )
        self.btn_mute.clicked.connect(self._toggle_mute)
        lay.addWidget(self.btn_mute)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(100)
        self.vol_slider.setFixedWidth(56)
        self.vol_slider.setToolTip("Volume" if is_english() else "调节音量")
        self.vol_slider.setStyleSheet(
            f"QSlider::groove:horizontal{{height:4px; background:{C.line_subtle}; border-radius:2px;}}"
            f"QSlider::sub-page:horizontal{{background:{C.accent}; border-radius:2px;}}"
            f"QSlider::handle:horizontal{{background:{C.bg_surface}; border:1.8px solid {C.accent};"
            f" width:10px; height:10px; margin:-4px 0; border-radius:5px;}}"
            f"QSlider::handle:horizontal:hover{{background:{C.accent_tint};}}"
        )
        self.vol_slider.valueChanged.connect(self._on_volume_slider_changed)
        lay.addWidget(self.vol_slider)

        # 10. Watch Video button (shown when recording MP4 exists, crisp Lucide video icon with 4px gap)
        self.btn_video = QPushButton("Video" if is_english() else "录像")
        self.btn_video.setIcon(make_menu_icon("video", C.accent, size=14, pad_right=4))
        self.btn_video.setIconSize(QSize(18, 14))
        self.btn_video.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_video.setFixedHeight(28)
        self.btn_video.setToolTip("Replay recorded meeting video" if is_english() else "播放本场会议录像")
        self.btn_video.setStyleSheet(
            f"QPushButton{{background:{C.accent_tint}; color:{C.accent}; border:1px solid rgba(37, 99, 235, 0.20); border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:11.5px; font-weight:600; padding:0 10px;}}"
            f"QPushButton:hover{{background:#DBEAFE; border-color:rgba(37, 99, 235, 0.38);}}"
        )
        self.btn_video.clicked.connect(self.watch_video_requested.emit)
        self.btn_video.hide()
        lay.addWidget(self.btn_video)

        self._vol_debounce_timer = QTimer(self)
        self._vol_debounce_timer.setSingleShot(True)
        self._vol_debounce_timer.setInterval(120)
        self._vol_debounce_timer.timeout.connect(self._apply_debounced_volume)

        self.refresh_language()

    def _apply_debounced_volume(self):
        if self.is_playing:
            self._start_sd_from(self.current_sec, self._segment_end_sec)

    def set_video_available(self, available: bool):
        if hasattr(self, "btn_video"):
            self.btn_video.setVisible(bool(available))

    def _toggle_mute(self):
        self.is_muted = not self.is_muted
        self.btn_mute.setIcon(self._make_vol_icon(self.is_muted or self.volume <= 0.001))
        if self.is_playing:
            self._start_sd_from(self.current_sec, self._segment_end_sec)

    def _on_volume_slider_changed(self, val: int):
        self.volume = max(0.0, min(1.0, float(val) / 100.0))
        if self.volume > 0.0 and self.is_muted:
            self.is_muted = False
        self.btn_mute.setIcon(self._make_vol_icon(self.is_muted or self.volume <= 0.001))
        if self.is_playing:
            self._vol_debounce_timer.start()

    def refresh_language(self):
        en = is_english()
        self.btn_back.setToolTip("Rewind 5s" if en else "快退 5 秒")
        self.btn_play.setToolTip("Play / Pause audio" if en else "播放 / 暂停会议录音")
        self.btn_fwd.setToolTip("Forward 5s" if en else "快进 5 秒")
        self.btn_speed.setToolTip("Playback speed" if en else "切换回放倍速")
        if hasattr(self, "btn_mute"):
            self.btn_mute.setToolTip("Mute / Unmute" if en else "静音 / 取消静音")
        if hasattr(self, "vol_slider"):
            self.vol_slider.setToolTip("Volume" if en else "调节音量")
        if hasattr(self, "btn_video"):
            self.btn_video.setText("Video" if en else "录像")
            self.btn_video.setToolTip("Replay recorded meeting video" if en else "播放本场会议录像")
        if self.lbl_speaker_now.text() in ("点击逐字稿即可定位", "点击逐字稿定位回放", "Click transcript to seek audio", ""):
            self.lbl_speaker_now.setText(tr("hist_player_hint"))

    def load_session_audio(
        self,
        wav_path: Optional[Path],
        segments_meta: List[Tuple[float, float, str]],
        fallback_duration: float = 0.0,
    ):
        self.stop_playback()
        self._audio_samples = None
        self.current_sec = 0.0
        self._load_gen += 1
        gen = self._load_gen
        self._pending_segments_meta = list(segments_meta)
        self.duration_sec = max(1.0, fallback_duration)
        self.lbl_cur.setText("00:00")
        self.lbl_total.setText(fmt_ts(self.duration_sec))
        self.scrubber.set_timeline_data(self.duration_sec, segments_meta)
        self.scrubber.set_position(0.0)

        if wav_path and wav_path.exists() and wav_path.stat().st_size > 44:
            self.btn_play.setEnabled(False)
            self.lbl_speaker_now.setText("Loading audio..." if is_english() else "正在加载音频...")
            target_path = Path(wav_path)

            def _bg_decode():
                loaded_samples = None
                sr = 16000
                dur = fallback_duration
                try:
                    with wave.open(str(target_path), "rb") as wf:
                        sr = wf.getframerate()
                        n_ch = wf.getnchannels()
                        n_frames = wf.getnframes()
                        raw = wf.readframes(n_frames)
                        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                        if n_ch > 1:
                            usable = len(samples) - (len(samples) % n_ch)
                            samples = samples[:usable].reshape(-1, n_ch).mean(axis=1)
                        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
                        if 0.005 < peak < 0.75:
                            samples = np.clip(samples / peak * 0.80, -0.98, 0.98)
                        loaded_samples = samples
                        dur = max(0.5, len(samples) / float(sr))
                except Exception as e:
                    print(f"[AudioPlayerBar] Failed to load wav: {e}")
                try:
                    self._audio_loaded.emit(gen, loaded_samples, int(sr), float(dur))
                except RuntimeError:
                    pass

            threading.Thread(target=_bg_decode, daemon=True).start()
        else:
            self.btn_play.setEnabled(False)
            self.btn_back.setEnabled(False)
            self.btn_fwd.setEnabled(False)
            self.btn_speed.setEnabled(False)
            self.scrubber.setEnabled(False)
            self.lbl_speaker_now.setText("")
            self.lbl_speaker_now.setStyleSheet("background:transparent;")

    def _on_audio_loaded(self, gen: int, samples, sr: int, dur: float):
        if gen != self._load_gen:
            return
        if samples is None:
            self.btn_play.setEnabled(False)
            self.btn_back.setEnabled(False)
            self.btn_fwd.setEnabled(False)
            self.btn_speed.setEnabled(False)
            self.scrubber.setEnabled(False)
            self.lbl_speaker_now.setText("")
            self.lbl_speaker_now.setStyleSheet("background:transparent;")
            return
        self._audio_samples = samples
        self._sample_rate = sr
        self.duration_sec = max(0.5, dur)
        self.btn_play.setEnabled(True)
        self.btn_back.setEnabled(True)
        self.btn_fwd.setEnabled(True)
        self.btn_speed.setEnabled(True)
        self.scrubber.setEnabled(True)
        self.lbl_speaker_now.setText(tr("hist_player_hint"))
        self.lbl_speaker_now.setStyleSheet(
            f"background:transparent; color:{C.ink_tertiary}; padding:2px 6px;"
            f" font-family:{FONT}; font-size:11px; font-weight:500;"
        )
        self.lbl_total.setText(fmt_ts(self.duration_sec))
        self.scrubber.set_timeline_data(self.duration_sec, self._pending_segments_meta)

    def release_audio(self):
        self._load_gen += 1
        self.stop_playback()
        self._audio_samples = None

    def set_active_speaker_badge(self, speaker: Optional[str], color_hex: str = C_BLUE):
        if speaker:
            disp_spk = display_speaker_name(speaker)
            self.lbl_speaker_now.setText(f"● Speaking: {disp_spk}" if is_english() else f"● 正在发言：{speaker}")
            self.lbl_speaker_now.setStyleSheet(
                f"background:{C.accent_tint}; color:{color_hex}; border:1px solid {C.line_subtle}; border-radius:10px;"
                f" padding:2px 8px; font-family:{FONT}; font-size:11px; font-weight:600;"
            )
        else:
            self.lbl_speaker_now.setText(tr("hist_player_hint"))
            self.lbl_speaker_now.setStyleSheet(
                f"background:transparent; color:{C.ink_tertiary}; padding:2px 6px;"
                f" font-family:{FONT}; font-size:11px; font-weight:500;"
            )

    def _cycle_speed(self):
        speeds = [1.0, 1.25, 1.5, 2.0]
        idx = (speeds.index(self.speed) + 1) % len(speeds) if self.speed in speeds else 0
        self.speed = speeds[idx]
        self.btn_speed.setText(f"{self.speed:g}x")
        if self.is_playing:
            self._start_sd_from(self.current_sec, self._segment_end_sec)

    def toggle_play(self):
        if self.is_playing:
            self.pause_playback()
        else:
            if self.current_sec >= self.duration_sec - 0.2:
                self.current_sec = 0.0
            self.play_from(self.current_sec, None)

    def seek_to(self, target_sec: float):
        target = max(0.0, min(self.duration_sec, float(target_sec)))
        self.current_sec = target
        self._segment_end_sec = None
        self.lbl_cur.setText(fmt_ts(target))
        self.scrubber.set_position(target)
        self.position_changed.emit(target)
        if self.is_playing:
            self._start_sd_from(target, None)

    def play_from(self, start_sec: float, end_sec: Optional[float] = None):
        if self._audio_samples is None:
            return
        target = max(0.0, min(self.duration_sec - 0.05, float(start_sec)))
        self.current_sec = target
        self._start_sd_from(target, end_sec)

    def _start_sd_from(self, start_sec: float, end_sec: Optional[float] = None):
        if self._audio_samples is None:
            return
        try:
            import sounddevice as sd
            sd.stop()
            start_idx = max(0, min(int(start_sec * self._sample_rate), len(self._audio_samples) - 1))
            slice_samples = self._audio_samples[start_idx:]
            if len(slice_samples) <= 0:
                return
            play_samples = slice_samples
            if abs(self.speed - 1.0) > 1e-3 and len(slice_samples) > 1:
                out_len = max(1, int(round(len(slice_samples) / self.speed)))
                xp = np.arange(len(slice_samples), dtype=np.float32)
                x_new = np.linspace(0, len(slice_samples) - 1, out_len, dtype=np.float32)
                play_samples = np.interp(x_new, xp, slice_samples).astype(np.float32)
            # Apply volume / mute gain cleanly before playback
            gain = 0.0 if self.is_muted else float(self.volume)
            if abs(gain - 1.0) > 1e-3:
                play_samples = (play_samples * gain).astype(np.float32)
            # Keep native hardware sample rate so audio drivers don't reject 1.25x/1.5x rates
            sd.play(play_samples, samplerate=self._sample_rate)
            self._play_offset_sec = start_sec
            self._play_wall_t0 = time.perf_counter()
            self._segment_end_sec = end_sec
            self.is_playing = True
            self.btn_play.setIcon(make_menu_icon("pause", "#FFFFFF", size=15))
            self.btn_play.setStyleSheet(
                f"QPushButton{{background:{C_BLUE}; color:{C.accent_on}; border:none; border-radius:19px;}}"
                f"QPushButton:hover{{background:{C.accent_hover};}}"
            )
            self._tick_timer.start()
            self.position_changed.emit(start_sec)
        except Exception as e:
            print(f"[AudioPlayerBar] Playback error: {e}")

    def pause_playback(self):
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass
        self.is_playing = False
        self._tick_timer.stop()
        self.btn_play.setIcon(make_menu_icon("play", "#FFFFFF", size=15))
        self.btn_play.setStyleSheet(
            f"QPushButton{{background:{C_BLUE}; color:{C.accent_on}; border:none; border-radius:19px; padding-left:2px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )

    def stop_playback(self):
        self.pause_playback()
        self.current_sec = 0.0
        self.lbl_cur.setText("00:00")
        self.scrubber.set_position(0.0)
        self.set_active_speaker_badge(None)

    def _on_tick(self):
        if not self.is_playing:
            return
        elapsed = (time.perf_counter() - self._play_wall_t0) * self.speed
        now_sec = self._play_offset_sec + elapsed
        if now_sec >= self.duration_sec:
            self.pause_playback()
            self.current_sec = self.duration_sec
            self.lbl_cur.setText(fmt_ts(self.duration_sec))
            self.scrubber.set_position(self.duration_sec)
            self.set_active_speaker_badge(None)
            return
        self.current_sec = now_sec
        self.lbl_cur.setText(fmt_ts(now_sec))
        self.scrubber.set_position(now_sec)
        self.position_changed.emit(now_sec)


class _MiniPlayingEqualizer(QWidget):
    """
    3-bar animated mini audio equalizer displayed on active playing transcript card.
    Draws 3 mini vertical bars that animate with rhythmic bounce when playing.
    """

    def __init__(self, color_hex: str = C_BLUE, parent=None):
        super().__init__(parent)
        self.color_hex = color_hex
        self.setFixedSize(14, 14)
        self._timer = QTimer(self)
        self._timer.setInterval(75)
        self._timer.timeout.connect(self.update)
        self._t = 0.0
        self.hide()

    def start(self):
        self._t = 0.0
        if not self._timer.isActive():
            self._timer.start()
        self.show()

    def stop(self):
        self._timer.stop()
        self.hide()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._t += 0.28
        bar_w = 2.4
        gap = 1.8
        col = QColor(self.color_hex)
        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        h_max = float(self.height() - 2.0)
        for i in range(3):
            val = (math.sin(self._t + i * 1.5) + 1.0) * 0.5
            bar_h = max(3.0, min(h_max, 3.0 + val * (h_max - 3.0)))
            x = 1.0 + i * (bar_w + gap)
            y = float(self.height()) - bar_h - 1.0
            p.drawRoundedRect(QRectF(x, y, bar_w, bar_h), 1.0, 1.0)


# ---------------------------------------------------------------- Interactive Transcript Card
class _TranscriptSegmentCard(QFrame):
    """
    Apple Notes / Feishu Minutes interactive transcript card:
    - Clicking anywhere on the card seeks the bottom audio player to `start_sec`
    - Automatically highlights with Apple Blue accent & animated equalizer when audio playback is inside `[start_sec, end_sec]`
    - Supports live keyword search highlighting with warm gold tags
    """

    def __init__(
        self,
        group: Dict,
        color_pair: Tuple[str, str],
        avatar_pm: QPixmap,
        on_play_click: Callable[[float, float], None],
        on_rename_click: Callable[[str, QPixmap, Optional[str]], None],
        on_edit_click: Optional[Callable[[Dict], None]] = None,
        on_reassign_click: Optional[Callable[[Dict], None]] = None,
        on_delete_click: Optional[Callable[[Dict], None]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("tcard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.group = group
        self.raw_indices = list(group.get("raw_indices") or [])
        self.speaker = str(group.get("speaker", "发言人 1"))
        self.avatar_path = str(group.get("avatar_path") or "")
        self.start_sec = float(group.get("start", 0) or 0)
        self.end_sec = float(group.get("end", self.start_sec + 4.0) or (self.start_sec + 4.0))
        if self.end_sec <= self.start_sec:
            self.end_sec = self.start_sec + 3.5
        self.color_hex = color_pair[0]
        self.avatar_pm = avatar_pm
        self._on_play_click = on_play_click
        self._on_rename_click = on_rename_click
        self._is_active = False

        self.raw_text = str(group.get("text", ""))
        self.raw_trans = str(group.get("translation", "") or "").strip()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 16, 12)
        lay.setSpacing(13)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Avatar
        av = QLabel()
        av.setFixedSize(36, 36)
        av.setPixmap(avatar_pm)
        av.setAlignment(Qt.AlignmentFlag.AlignTop)
        av.setCursor(Qt.CursorShape.PointingHandCursor)
        disp_spk = display_speaker_name(self.speaker)
        en = is_english()
        av.setToolTip(f"Edit speaker '{disp_spk}' name & photo" if en else f"点击编辑发言人「{self.speaker}」姓名与相片")
        av.mousePressEvent = lambda e: on_rename_click(self.speaker, self.avatar_pm, self.avatar_path)
        lay.addWidget(av, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(5)
        col.setContentsMargins(0, 0, 0, 0)
        self._col = col

        h_row = QHBoxLayout()
        h_row.setSpacing(8)

        spk_lbl = _label(f"<span style='color:{self.color_hex}; font-weight:700;'>{_html.escape(disp_spk)}</span>", 13)
        spk_lbl.setTextFormat(Qt.TextFormat.RichText)
        h_row.addWidget(spk_lbl)

        self.btn_ts = QPushButton(f"▶ {fmt_ts(self.start_sec)}")
        self.btn_ts.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ts.setToolTip("Play audio from this timestamp" if en else "点击从此处开始播放录音")
        self.btn_ts.clicked.connect(lambda: self._on_play_click(self.start_sec, self.end_sec))
        h_row.addWidget(self.btn_ts)

        # Mini Animated Playing Equalizer
        self.eq = _MiniPlayingEqualizer(color_hex=C_BLUE, parent=self)
        h_row.addWidget(self.eq)

        self._hover_btns: List[QPushButton] = []

        btn_ren = QPushButton("Rename" if en else "重命名")
        btn_ren.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ren.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:11.5px; padding:1px 6px; border-radius:4px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_BLUE};}}"
        )
        btn_ren.setToolTip(f"Edit '{disp_spk}' name & photo" if en else f"编辑「{self.speaker}」姓名与相片")
        btn_ren.clicked.connect(lambda: on_rename_click(self.speaker, self.avatar_pm, self.avatar_path))
        btn_ren.hide()
        self._hover_btns.append(btn_ren)
        h_row.addWidget(btn_ren)
        h_row.addStretch()

        _act_css = (
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; border-radius:4px;"
            f" font-family:{FONT}; font-size:11.5px; padding:1px 6px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_BLUE};}}"
        )
        if on_reassign_click is not None:
            btn_re = QPushButton("Reassign" if en else "改人")
            btn_re.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_re.setToolTip("Reassign speaker for this line only" if en else "仅修改本句的发言人")
            btn_re.setStyleSheet(_act_css)
            btn_re.clicked.connect(lambda _=False, g=group: on_reassign_click(g))
            btn_re.hide()
            self._hover_btns.append(btn_re)
            h_row.addWidget(btn_re)
        if on_edit_click is not None:
            btn_ed = QPushButton("Edit" if en else "编辑")
            btn_ed.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ed.setToolTip("Edit transcript text" if en else "编辑本句文字")
            btn_ed.setStyleSheet(_act_css)
            btn_ed.clicked.connect(lambda _=False, g=group: on_edit_click(g))
            btn_ed.hide()
            self._hover_btns.append(btn_ed)
            h_row.addWidget(btn_ed)
        if on_delete_click is not None:
            btn_del = QPushButton("")
            btn_del.setFixedSize(22, 22)
            btn_del.setIcon(make_menu_icon("x", C_TER, size=12))
            btn_del.setIconSize(QSize(12, 12))
            btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_del.setToolTip("Delete this line" if en else "删除本句")
            btn_del.setStyleSheet(
                "QPushButton{background:transparent; border:none; border-radius:5px;}"
                "QPushButton:hover{background:#FFE4E6;}"
            )
            btn_del.clicked.connect(lambda _=False, g=group: on_delete_click(g))
            btn_del.hide()
            self._hover_btns.append(btn_del)
            h_row.addWidget(btn_del)
        col.addLayout(h_row)

        self.body_lbl = _label(_html.escape(self.raw_text).replace("\n", "<br>"), 14, C_TEXT, wrap=True)
        self.body_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.body_lbl.setStyleSheet(self.body_lbl.styleSheet() + "line-height:158%;")
        col.addWidget(self.body_lbl)

        self.trans_box: Optional[QFrame] = None
        self.trans_lbl = None
        if self.raw_trans:
            self._create_translation_block(self.raw_trans)

        lay.addLayout(col, 1)
        self.set_playing_active(False)

    def _create_translation_block(self, trans_text: str):
        tr_prefix = "EN: " if is_english() else "译："
        box = QFrame(self)
        box.setObjectName("trans_box")
        box.setStyleSheet(
            f"QFrame#trans_box{{background:#F8FAFC; border:1px solid #EEF2F6; border-radius:{R.xs}px;}}"
        )
        bl = QHBoxLayout(box)
        bl.setContentsMargins(8, 6, 11, 6)
        bl.setSpacing(9)
        bar = QFrame(box)
        bar.setFixedWidth(3)
        bar.setStyleSheet("background:#CBD5E1; border:none; border-radius:1px;")
        bl.addWidget(bar)
        lbl = _label(
            f"<span style='color:{C_TER}; font-weight:600;'>{tr_prefix}</span>{_html.escape(trans_text)}",
            12.5,
            C_SUB,
            wrap=True,
        )
        lbl.setTextFormat(Qt.TextFormat.RichText)
        bl.addWidget(lbl, 1)
        self.trans_box = box
        self.trans_lbl = lbl
        self._col.addWidget(box)

    def update_translation(self, trans_text: str):
        """Live updates or creates translation badge on this card without full layout rebuild."""
        zh = (trans_text or "").strip()
        if not zh:
            return
        self.raw_trans = zh
        tr_prefix = "EN: " if is_english() else "译："
        if self.trans_lbl is not None and self.trans_box is not None:
            self.trans_lbl.setText(
                f"<span style='color:{C_TER}; font-weight:600;'>{tr_prefix}</span>{_html.escape(zh)}"
            )
            self.trans_box.show()
        else:
            self._create_translation_block(zh)

    def enterEvent(self, e):
        super().enterEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.show()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.hide()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._on_play_click(self.start_sec, self.end_sec)
            e.accept()

    def set_playing_active(self, active: bool):
        self._is_active = active
        if active:
            self.setStyleSheet(
                f"QFrame#tcard{{background:{C.accent_tint}; border:1px solid {C.line_subtle};"
                f" border-left:3.5px solid {C_BLUE}; border-radius:{R.md}px;}}"
            )
            self.btn_ts.setText(f"{fmt_ts(self.start_sec)} Playing" if is_english() else f"{fmt_ts(self.start_sec)} 正在播放")
            self.btn_ts.setStyleSheet(
                f"QPushButton{{background:{C_BLUE}; color:{C.accent_on}; border:none; border-radius:{R.xs}px;"
                f" font-family:{FONT_MONO}; font-size:11px; font-weight:600; padding:2px 8px;}}"
            )
            self.eq.start()
        else:
            self.setStyleSheet(
                f"QFrame#tcard{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
                f"QFrame#tcard:hover{{border-color:{C.line_strong};}}"
            )
            self.btn_ts.setText(f"▶ {fmt_ts(self.start_sec)}")
            self.btn_ts.setStyleSheet(
                f"QPushButton{{background:{C.bg_sunken}; color:{C_SUB}; border:none; border-radius:{R.xs}px;"
                f" font-family:{FONT_MONO}; font-size:11px; font-weight:500; padding:2px 8px;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; color:{C_BLUE};}}"
            )
            self.eq.stop()

    def highlight_search(self, query: str) -> bool:
        """
        Highlights matching substrings in body text and translation.
        Returns True if this card contains matches, False otherwise.
        """
        q = (query or "").strip()
        tr_prefix = "EN: " if is_english() else "译："
        if not q:
            self.body_lbl.setText(_html.escape(self.raw_text).replace("\n", "<br>"))
            if hasattr(self, "trans_lbl") and self.raw_trans:
                self.trans_lbl.setText(
                    f"<span style='color:{C_TER}; font-weight:600;'>{tr_prefix}</span>{_html.escape(self.raw_trans)}"
                )
            return False

        has_match = False
        body_html, m1 = self._apply_highlight(self.raw_text, q)
        self.body_lbl.setText(body_html)
        if m1:
            has_match = True

        if hasattr(self, "trans_lbl") and self.raw_trans:
            tr_html, m2 = self._apply_highlight(self.raw_trans, q)
            self.trans_lbl.setText(f"<span style='color:{C_TER}; font-weight:600;'>{tr_prefix}</span>{tr_html}")
            if m2:
                has_match = True

        return has_match

    @staticmethod
    def _apply_highlight(text: str, query: str) -> Tuple[str, bool]:
        if not query or not text:
            return _html.escape(text), False

        pattern = re.compile(re.escape(query), re.IGNORECASE)
        matches = list(pattern.finditer(text))
        if not matches:
            return _html.escape(text), False

        last_idx = 0
        pieces = []
        for m in matches:
            start, end = m.span()
            pieces.append(_html.escape(text[last_idx:start]))
            matched_text = _html.escape(text[start:end])
            pieces.append(
                f"<span style='background:#FFE699; color:#1F1D1A; padding:0 3px; border-radius:3px; font-weight:700;'>{matched_text}</span>"
            )
            last_idx = end
        pieces.append(_html.escape(text[last_idx:]))
        return "".join(pieces), True


class _ClickableLabel(QLabel):
    def __init__(self, on_click, *a, **kw):
        super().__init__(*a, **kw)
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, e):
        super().enterEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.show()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.hide()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._on_click()


class _SlideThumbWidget(QWidget):
    """Responsive HiDPI rounded slide thumbnail that never clips horizontally at any window width."""

    def __init__(self, img_path: str, on_click: Callable, missing_text: str = "图片缺失", parent=None):
        super().__init__(parent)
        self._img_path = img_path
        self._cb = on_click
        self._missing_text = missing_text
        self._src_pm = QPixmap(img_path) if (img_path and Path(img_path).exists()) else QPixmap()
        self._cached_key = None
        self._cached_pm = None
        self.setFixedHeight(204)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._cb()

    def paintEvent(self, e):
        w, h = self.width(), self.height()
        if w <= 4 or h <= 4:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._src_pm.isNull():
            dpr = max(2.0, float(self.devicePixelRatioF()))
            key = (w, h, round(dpr, 2))
            if self._cached_key != key:
                self._cached_pm = _rounded_pixmap(self._src_pm, w, h, 8.0, dpr=dpr, crop=True)
                self._cached_key = key
            p.drawPixmap(0, 0, self._cached_pm)
        else:
            r = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            p.setBrush(QColor(C.bg_sunken))
            p.setPen(QPen(QColor(C.line_subtle), 1.0))
            p.drawRoundedRect(r, 8.0, 8.0)
            draw_crisp_text(
                p,
                r,
                Qt.AlignmentFlag.AlignCenter,
                self._missing_text,
                crisp_font(12, bold=False),
                QColor(C.ink_tertiary),
            )


_WinCaptionButton = WinCaptionButton


# ---------------------------------------------------------------- list item
class _MeetingListItemWidget(QWidget):
    def __init__(self, title: str, meta: str, has_ai: bool, pinned: bool = False):
        super().__init__()
        self.setAutoFillBackground(False)
        self._is_selected = False
        self._raw_title = title
        self._has_ai = has_ai

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 12, 10)
        lay.setSpacing(4)

        row = QHBoxLayout()
        row.setSpacing(6)

        # 1. Title Label with generous height so descenders (g, p, y) are never clipped
        self.lbl_title = _label(title, 13, C_TEXT, 600)
        self.lbl_title.setMinimumHeight(24)
        self.lbl_title.setStyleSheet(self.lbl_title.styleSheet() + "padding-bottom: 2px;")
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.addWidget(self.lbl_title, 1)

        self._badge: Optional[QLabel] = None
        if pinned:
            b = QLabel("Pinned" if is_english() else "置顶", self)
            b.setFixedHeight(18)
            b.setAlignment(Qt.AlignmentFlag.AlignCenter)
            b.setStyleSheet(
                f"background:{C.accent_tint}; color:{C.accent}; border-radius:9px;"
                f" padding:0 7px; font-family:{FONT}; font-size:10px; font-weight:600;"
            )
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
            self._badge = b
        lay.addLayout(row)

        m = _label(meta, 11.5, C.ink_tertiary)
        m.setMinimumHeight(18)
        m.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay.addWidget(m)

    def set_title(self, title: str):
        self._raw_title = title
        self._update_elide()

    def _update_elide(self):
        # Measure actual badge width so title always elides cleanly with '...' and >=8px gap
        badge_w = (self._badge.sizeHint().width() + 10) if self._badge is not None else 0
        avail_w = max(24, self.width() - 32 - badge_w)
        fm = self.lbl_title.fontMetrics()
        elided = fm.elidedText(self._raw_title, Qt.TextElideMode.ElideRight, avail_w)
        if self.lbl_title.text() != elided:
            self.lbl_title.setText(elided)

    def showEvent(self, e):
        super().showEvent(e)
        self._update_elide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_elide()

    def set_selected(self, selected: bool):
        if self._is_selected != bool(selected):
            self._is_selected = bool(selected)
            self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if getattr(self, "_is_selected", False):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            # Subtle hairline lift border around selected sidebar card
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(15, 23, 42, 18), 1.0))
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), float(R.sm), float(R.sm))
            # Crisp Cobalt active bar
            p.setBrush(QColor(C.accent))
            p.setPen(Qt.PenStyle.NoPen)
            h = float(self.height())
            p.drawRoundedRect(QRectF(5.0, (h - 22.0) / 2.0, 3.0, 22.0), 1.5, 1.5)


# ---------------------------------------------------------------- dialog
class _BottomFadeOverlay(QWidget):
    """Mouse-transparent bottom gradient fade mask so scrolled lists never hard-slice text."""

    def __init__(self, target_color: QColor, height: int = 28, parent=None):
        super().__init__(parent)
        self._col = QColor(target_color)
        self._fade_h = height
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(height)

    def paintEvent(self, e):
        p = QPainter(self)
        grad = QLinearGradient(0, 0, 0, self.height())
        c0 = QColor(self._col)
        c0.setAlpha(0)
        c1 = QColor(self._col)
        c1.setAlpha(235)
        c2 = QColor(self._col)
        c2.setAlpha(255)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(0.68, c1)
        grad.setColorAt(1.0, c2)
        p.fillRect(self.rect(), grad)


class HistoryDialog(QDialog):
    _backfill_tr_ready = Signal(str, float)
    _bg_toast_requested = Signal(str)
    _bg_import_completed = Signal(str)
    _bg_import_progress = Signal(int, str)
    _minutes_stream_sig = Signal(str, str, str)
    _minutes_stage_sig = Signal(str, str, str)
    _ask_ai_done = Signal(str, bool, str)
    _ask_ai_chunk = Signal(str, str)
    _ask_sugg_ready = Signal(str, str, str)

    def __init__(self, parent=None, focus_session_id: Optional[str] = None, on_start_recording: Optional[Callable] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle(tr("hist_win_title"))
        self.resize(1140, 750)
        self.setMinimumSize(940, 580)

        self._drag_pos = QPoint()
        self._on_start_recording_cb = on_start_recording
        self.history_items: List[Dict] = load_history()
        self._current: Optional[Dict] = None
        self._ai_mtime = 0.0
        self._auto_gen_inflight: set[str] = set()
        self._transcript_cards: List[_TranscriptSegmentCard] = []
        self._transcript_scroll: Optional[QScrollArea] = None
        self._last_active_card: Optional[_TranscriptSegmentCard] = None
        self._ai_search_cache: Dict[str, Tuple[float, str]] = {}
        self._minutes_editing: bool = False
        self._active_stream_buffers: Dict[str, str] = {}
        self._active_stream_stages: Dict[str, str] = {}
        self._live_min_browser: Optional[_AutoHeightBrowser] = None
        self._live_min_tag: Optional[QLabel] = None
        self._live_min_session_id: str = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._on_toast_timeout)
        self._copy_min_timer = QTimer(self)
        self._copy_min_timer.setSingleShot(True)
        self._copy_min_timer.timeout.connect(self._restore_copy_btn_label)
        self._backfill_tr_ready.connect(self._on_backfill_tr_ready)
        self._bg_toast_requested.connect(self._show_toast)
        self._bg_import_completed.connect(self._on_import_completed)
        self._bg_import_progress.connect(self._on_import_progress)
        self._minutes_stream_sig.connect(self.on_minutes_stream_chunk)
        self._minutes_stage_sig.connect(self.on_minutes_stage_changed)
        self._ask_ai_done.connect(self._on_ask_ai_done)
        self._ask_ai_chunk.connect(self._on_ask_ai_chunk)
        self._ask_sugg_ready.connect(self._on_ask_sugg_ready)
        self._ask_ai_state: Dict[str, Dict] = {}
        self._ask_ai_cache: Dict[str, Dict] = {}
        self._ask_ai_pending: Dict[str, str] = {}
        self._ask_ai_stream_buf: Dict[str, str] = {}
        self._ask_ai_errors: Dict[str, str] = {}
        self._ask_stream_browser = None
        self._ask_stream_hdr_lbl = None
        self._ask_stream_sid: str = ""
        self._ask_drawer_open: bool = False
        self._pre_drawer_width: Optional[int] = None
        self._import_progress_dlg: Optional[WinProgressDialog] = None

        self._build_ui()
        self._side_fade = _BottomFadeOverlay(C_SIDEBAR, height=32, parent=self.list_widget)
        self._stack_fade = _BottomFadeOverlay(C_CANVAS, height=34, parent=self.stack)
        self.list_widget.verticalScrollBar().valueChanged.connect(lambda _v: self._sync_fade_overlays())
        self.list_widget.verticalScrollBar().rangeChanged.connect(lambda _a, _b: self._sync_fade_overlays())
        self._floating_toast = _FloatingToast(self)
        self._load_list(focus_session_id)
        register_language_listener(self._on_external_lang_changed)

        self._watch = QTimer(self)
        self._watch.timeout.connect(self._check_ai_minutes)
        self._watch.start(1500)

        scr = QApplication.primaryScreen()
        if scr:
            g = scr.availableGeometry()
            self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)

    def closeEvent(self, e):
        unregister_language_listener(self._on_external_lang_changed)
        if hasattr(self, "_watch"):
            self._watch.stop()
        if hasattr(self, "audio_player"):
            self.audio_player.release_audio()
        super().closeEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        remove_win11_border(self)
        if hasattr(self, "search_input"):
            self.search_input.clearFocus()
        if hasattr(self, "list_widget"):
            self.list_widget.setFocus()
        self._sync_fade_overlays()

    def _sync_fade_overlays(self):
        if hasattr(self, "_side_fade") and hasattr(self, "list_widget"):
            lw = self.list_widget
            vbar = lw.verticalScrollBar()
            need_side = vbar.maximum() > 0 and vbar.value() < vbar.maximum() - 4
            if need_side:
                self._side_fade.setGeometry(0, max(0, lw.height() - self._side_fade.height()), lw.width(), self._side_fade.height())
                self._side_fade.show()
                self._side_fade.raise_()
            else:
                self._side_fade.hide()
        if hasattr(self, "_stack_fade") and hasattr(self, "stack"):
            st = self.stack
            cur_w = st.currentWidget()
            # Minutes tab (index 0) uses a closed-border doc_card with internal scrolling -> hide outer fade mask
            if st.currentIndex() == 0 or not isinstance(cur_w, QScrollArea):
                self._stack_fade.hide()
            else:
                vbar = cur_w.verticalScrollBar()
                need_stack = vbar.maximum() > 0 and vbar.value() < vbar.maximum() - 4
                if need_stack:
                    self._stack_fade.setGeometry(0, max(0, st.height() - self._stack_fade.height()), st.width(), self._stack_fade.height())
                    self._stack_fade.show()
                    self._stack_fade.raise_()
                else:
                    self._stack_fade.hide()

    # ---------------------------------------------------------- UI build
    def _make_vol_icon(self, muted: bool = False):
        return make_menu_icon("volume_mute" if muted else "volume", C_TER if muted else C_SUB, size=16)

    def _build_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------- Sidebar
        side = QWidget()
        side.setFixedWidth(SIDEBAR_W)
        side.setAutoFillBackground(False)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 12, 12, 12)
        sl.setSpacing(10)

        # Brand masthead row (aligns left sidebar top horizon with right window caption strip)
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(2, 0, 2, 2)
        brand_row.setSpacing(7)
        brand_dot = QLabel()
        brand_dot.setFixedSize(18, 18)
        try:
            from PySide6.QtGui import QGuiApplication
            from meeting_copilot.ui.brand_icon import make_app_icon
            scr = QGuiApplication.primaryScreen()
            dpr = max(2.0, float(scr.devicePixelRatio())) if scr else 2.0
            pm = make_app_icon(int(round(18 * dpr)))
            pm.setDevicePixelRatio(dpr)
            brand_dot.setPixmap(pm)
        except Exception:
            brand_dot.setStyleSheet(f"background:{C.accent}; border-radius:5px;")
        brand_row.addWidget(brand_dot)
        brand_lbl = _label("MeetingSense", 13.5, C_TEXT, 700)
        brand_row.addWidget(brand_lbl)
        brand_row.addStretch()
        sl.addLayout(brand_row)

        # Primary Action Bar: + 开始录制 and 📁 导入音视频
        action_row = QHBoxLayout()
        action_row.setSpacing(8)

        self.btn_record_new = QPushButton(tr("hist_btn_record"))
        self.btn_record_new.setFixedHeight(34)
        self.btn_record_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_record_new.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12.5px; font-weight:600; padding:0 8px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_record_new.clicked.connect(self._on_start_recording_clicked)
        action_row.addWidget(self.btn_record_new, 1)

        self.btn_import_media = QPushButton(tr("hist_btn_import"))
        self.btn_import_media.setFixedHeight(34)
        self.btn_import_media.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_media.setIcon(self._make_import_icon())
        self.btn_import_media.setIconSize(QSize(18, 14))
        self.btn_import_media.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12.5px; font-weight:500; padding:0 10px;}}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
        )
        self.btn_import_media.clicked.connect(self._import_media_file)
        action_row.addWidget(self.btn_import_media, 1)
        sl.addLayout(action_row)

        # Segmented Nav Switcher: 会议记录 vs 团队声纹库 (subtle contrast trough)
        nav_wrap = QFrame()
        nav_wrap.setStyleSheet(f"QFrame{{background:#EAECEF; border:1px solid #E2E6EC; border-radius:{R.sm}px;}}")
        nav_l = QHBoxLayout(nav_wrap)
        nav_l.setContentsMargins(3, 3, 3, 3)
        nav_l.setSpacing(2)
        self.nav_group = QButtonGroup(self)
        self.btn_nav_meetings = QPushButton(tr("hist_nav_meetings"))
        self.btn_nav_meetings.setCheckable(True)
        self.btn_nav_meetings.setChecked(True)
        self.btn_nav_meetings.setFixedHeight(27)
        self.btn_nav_meetings.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:1px solid transparent; border-radius:6px;"
            f" font-family:{FONT}; font-size:12px; font-weight:500;}}"
            f"QPushButton:hover:!checked{{background:rgba(15,23,42,0.04); color:{C_TEXT};}}"
            f"QPushButton:checked{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid rgba(15,23,42,0.07); font-weight:600;}}"
        )
        self.btn_nav_speakers = QPushButton(tr("hist_nav_speakers"))
        self.btn_nav_speakers.setCheckable(True)
        self.btn_nav_speakers.setFixedHeight(27)
        self.btn_nav_speakers.setStyleSheet(self.btn_nav_meetings.styleSheet())
        self.nav_group.addButton(self.btn_nav_meetings, 0)
        self.nav_group.addButton(self.btn_nav_speakers, 1)
        nav_l.addWidget(self.btn_nav_meetings, 1)
        nav_l.addWidget(self.btn_nav_speakers, 1)
        self.nav_group.idClicked.connect(self._on_nav_switched)
        sl.addWidget(nav_wrap)

        # Apple Notes / Linear style search bar with crisp Lucide search icon
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("hist_search_ph"))
        self.search_input.setFixedHeight(32)
        try:
            self.search_input.addAction(
                make_menu_icon("search", C.ink_tertiary, size=14),
                QLineEdit.ActionPosition.LeadingPosition,
            )
        except Exception:
            pass
        self.search_input.setStyleSheet(
            f"QLineEdit{{font-family:{FONT_UI}; font-size:{T.ui.size}px; color:{C.ink_primary};"
            f" background:{C.bg_surface}; border:1px solid {C.line_strong};"
            f" border-radius:{R.sm}px; padding:5px 10px 5px 4px;"
            f" selection-background-color:{C.accent_tint}; selection-color:{C.ink_primary};}}"
            f"QLineEdit:focus{{border:1.5px solid {C.accent};}}"
            f"QLineEdit:disabled{{color:{C.ink_disabled}; background:{C.bg_canvas};}}"
        )
        self.search_input.textChanged.connect(self._on_search_query_changed)
        sl.addWidget(self.search_input)

        self.list_widget = QListWidget()
        self.list_widget.setFrameShape(QFrame.Shape.NoFrame)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._list_menu)
        self.list_widget.setStyleSheet(
            "QListWidget{background:transparent; border:none; outline:none; padding-right:6px;}"
            f"QListWidget::item{{border:none; border-radius:{R.sm}px; margin:2px 2px 2px 4px; padding:0; background:transparent;}}"
            f"QListWidget::item:hover:!selected{{background:rgba(0, 0, 0, 0.04);}}"
            f"QListWidget::item:selected{{background:{C.bg_surface}; border-radius:{R.sm}px;}}"
            "QScrollBar:vertical{background:transparent; width:5px; margin-right:2px;}"
            f"QScrollBar::handle:vertical{{background:{C.line_strong}; border-radius:2.5px;}}"
            "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
        )
        self.list_widget.currentItemChanged.connect(self._on_item_changed)
        sl.addWidget(self.list_widget, 1)

        foot_sep = QFrame()
        foot_sep.setFixedHeight(1)
        foot_sep.setStyleSheet(f"background:{C.line_subtle};")
        sl.addWidget(foot_sep)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 4, 2, 0)
        foot.setSpacing(6)
        self.lbl_count = _label("", 11, C_SUB)
        foot.addWidget(self.lbl_count)
        foot.addStretch()
        self.btn_sys_tools = QPushButton("Settings" if is_english() else "设置")
        self.btn_sys_tools.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sys_tools.setToolTip("Settings, Offline Mode, Storage Cleanup & Logs" if is_english() else "设置、纯离线模式、空间清理与诊断日志")
        self.btn_sys_tools.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:11px; padding:2px 6px; border-radius:4px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C.accent};}}"
        )
        self.btn_sys_tools.clicked.connect(self._open_about_and_tools)
        foot.addWidget(self.btn_sys_tools)

        self.btn_clear = QPushButton(tr("hist_clear_all"))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:11px; padding:2px 6px; border-radius:4px;}}"
            f"QPushButton:hover{{color:{C.rec};}}"
        )
        self.btn_clear.clicked.connect(self._clear_history)
        foot.addWidget(self.btn_clear)
        sl.addLayout(foot)
        root.addWidget(side)

        # Crisp full-height 1px vertical divider between sidebar and main workspace
        side_div = QFrame()
        side_div.setFixedWidth(1)
        side_div.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        root.addWidget(side_div)

        # ---------- Right Content Column (Windows Caption Strip + Content Stack)
        right_shell = QWidget()
        right_shell.setAutoFillBackground(False)
        rsl = QVBoxLayout(right_shell)
        rsl.setContentsMargins(0, 0, 0, 0)
        rsl.setSpacing(0)

        caption_bar = QHBoxLayout()
        caption_bar.setContentsMargins(0, 6, 12, 0)
        caption_bar.setSpacing(6)
        caption_bar.addStretch()

        # Compact ZH / EN live language toggle pill (unified with StartRecordingDialog) + 1px divider
        self.btn_lang_switch = QPushButton(tr("lang_toggle_btn"))
        self.btn_lang_switch.setFixedSize(40, 24)
        self.btn_lang_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lang_switch.setToolTip(tr("lang_toggle_tip"))
        self.btn_lang_switch.setStyleSheet(
            f"QPushButton{{background:{C.bg_sunken}; color:{C.ink_secondary}; border:1px solid {C.line_subtle};"
            f" border-radius:6px; font-family:{FONT}; font-size:11px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.accent_tint}; color:{C.accent}; border-color:rgba(37,99,235,0.35);}}"
        )
        self.btn_lang_switch.clicked.connect(self._toggle_ui_language)
        caption_bar.addWidget(self.btn_lang_switch)

        cap_sep = QFrame()
        cap_sep.setFixedSize(1, 14)
        cap_sep.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        caption_bar.addWidget(cap_sep)

        for kind, tip, slot in (
            ("min", tr("minimize"), self.showMinimized),
            ("max", tr("maximize"), self._toggle_max),
            ("close", tr("close"), self.close),
        ):
            cb = _WinCaptionButton(kind, tip, is_maximized_fn=self.isMaximized if kind == "max" else None)
            cb.clicked.connect(slot)
            if kind == "max":
                self._win_max_btn = cb
            caption_bar.addWidget(cb)
        rsl.addLayout(caption_bar)

        content = QWidget()
        content.setAutoFillBackground(False)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(32, 8, 27, 18)
        cl.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 5, 0)
        head.setSpacing(8)
        self.lbl_title = _label("", 19, C_TEXT, 700, wrap=False)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_title.setFixedHeight(30)
        self.lbl_title.setMinimumWidth(120)
        head.addWidget(self.lbl_title, 1)

        _hdr_icon_css = (
            f"QPushButton{{background:transparent; color:{C_SUB}; border:1px solid transparent; border-radius:{R.sm}px;"
            f" padding:0;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.line_subtle};}}"
        )
        # Title rename & pin live in the sidebar right-click menu (keeps header clean)

        btn_bar = QHBoxLayout()
        btn_bar.setSpacing(6)

        _exp_label = tr("hist_export").replace("▾", "").replace("⌄", "").replace(" v", "").strip()
        self.btn_export = _pill_button(_exp_label, primary=False)
        self.btn_export.setFixedHeight(30)
        self.btn_export.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.btn_export.setIcon(make_menu_icon("chevron_down", C.ink_secondary, size=13, pad_left=3))
        self.btn_export.setIconSize(QSize(16, 13))
        self.btn_export.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12px; font-weight:600; padding:0 10px 0 13px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.ink_tertiary};}}"
        )
        self.btn_export.clicked.connect(self._show_export_menu)
        btn_bar.addWidget(self.btn_export)

        self.btn_copy = _pill_button(tr("hist_copy_min"))
        self.btn_copy.setFixedHeight(30)
        self.btn_copy.setIcon(make_menu_icon("copy", C.ink_secondary, size=13, pad_right=4))
        self.btn_copy.setIconSize(QSize(17, 13))
        self.btn_copy.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12px; font-weight:500; padding:0 12px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.ink_tertiary};}}"
        )
        self.btn_copy.clicked.connect(self._copy_minutes)
        btn_bar.addWidget(self.btn_copy)

        self.btn_ask_drawer = _pill_button("Ask AI" if is_english() else "AI 追问")
        self.btn_ask_drawer.setCheckable(True)
        self.btn_ask_drawer.setFixedHeight(30)
        self.btn_ask_drawer.setIcon(make_menu_icon("sparkles", C.accent, size=13, pad_right=4))
        self.btn_ask_drawer.setIconSize(QSize(17, 13))
        self.btn_ask_drawer.setToolTip(
            "Open local AI Q&A drawer beside the meeting" if is_english() else "展开右侧本地 AI 追问抽屉（可对照纪要/逐字稿连续追问）"
        )
        self.btn_ask_drawer.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12px; font-weight:600; padding:0 12px;}}"
            f"QPushButton:hover{{background:{C.accent_tint}; color:{C.accent}; border-color:rgba(37,99,235,0.35);}}"
            f"QPushButton:checked{{background:{C.accent_tint}; color:{C.accent}; border:1px solid rgba(37,99,235,0.40);}}"
            f"QPushButton:disabled{{background:{C.bg_canvas}; color:{C.ink_disabled}; border-color:{C.line_subtle};}}"
        )
        self.btn_ask_drawer.clicked.connect(lambda checked: self._toggle_ask_drawer(bool(checked)))
        btn_bar.addWidget(self.btn_ask_drawer)

        head.addLayout(btn_bar)

        cl.addLayout(head)
        cl.addSpacing(4)

        self.lbl_meta = _label("", 12, C_SUB)
        cl.addWidget(self.lbl_meta)
        cl.addSpacing(14)

        # Segmented control
        seg_wrap = QFrame()
        seg_wrap.setStyleSheet(f"QFrame{{background:{C.bg_sunken}; border-radius:{R.sm}px;}}")
        seg_l = QHBoxLayout(seg_wrap)
        seg_l.setContentsMargins(3, 3, 3, 3)
        seg_l.setSpacing(2)
        self.seg_group = QButtonGroup(self)
        self.seg_buttons: List[QPushButton] = []
        for i, name in enumerate((tr("hist_tab_min"), tr("hist_tab_trans"), tr("hist_tab_slides"))):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(28)
            b.setMinimumWidth(88)
            b.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            b.setStyleSheet(
                f"QPushButton{{background:transparent; color:{C_SUB}; border:1px solid transparent; border-radius:7px;"
                f" font-family:{FONT}; font-size:12px; font-weight:500; padding:0 16px;}}"
                f"QPushButton:hover:!checked{{background:rgba(15,23,42,0.04); color:{C_TEXT};}}"
                f"QPushButton:checked{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid rgba(15,23,42,0.07); font-weight:600;}}"
            )
            self.seg_group.addButton(b, i)
            self.seg_buttons.append(b)
            seg_l.addWidget(b)
        self.seg_group.idClicked.connect(self._switch_tab)
        seg_row = QHBoxLayout()
        seg_row.addWidget(seg_wrap)
        seg_row.addStretch()
        cl.addLayout(seg_row)
        cl.addSpacing(12)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C_SEP};")
        cl.addWidget(sep)
        cl.addSpacing(4)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget{background:transparent;}")
        cl.addWidget(self.stack, 1)
        self.seg_buttons[0].setChecked(True)

        cl.addSpacing(14)

        # Bottom Interactive Audio Playback Bar (right-aligned with scroll content right rail)
        self.audio_player = _AudioPlayerBar(self)
        self.audio_player.position_changed.connect(self._on_audio_position_changed)
        self.audio_player.watch_video_requested.connect(self._open_video_player)
        player_wrap = QHBoxLayout()
        player_wrap.setContentsMargins(0, 0, 5, 0)
        player_wrap.setSpacing(0)
        player_wrap.addWidget(self.audio_player, 1)
        cl.addLayout(player_wrap)

        # Empty-state overlay page (with custom Apple vector illustration)
        self.empty_page = QWidget()
        el = QVBoxLayout(self.empty_page)
        el.addStretch()
        illus_row = QHBoxLayout()
        illus_row.addStretch()
        illus_row.addWidget(_AppleIllustration("mic", size=92))
        illus_row.addStretch()
        el.addLayout(illus_row)
        el.addSpacing(12)
        en_empty = is_english()
        self.lbl_empty_title = _label("No meetings recorded yet" if en_empty else "还没有会议记录", 19, C_TEXT, 700)
        self.lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_desc = _label(
            "Click the floating orb on the right edge to start recording. AI minutes and audio replay will appear here."
            if en_empty else
            "点击桌面右侧悬浮球即可开始录制，结束后智能纪要与原声回放会出现在这里。",
            13,
            C_SUB,
        )
        self.lbl_empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.lbl_empty_title)
        el.addSpacing(6)
        el.addWidget(self.lbl_empty_desc)
        el.addStretch()

        content.setMinimumWidth(460)
        self._ask_drawer_div = QFrame()
        self._ask_drawer_div.setFixedWidth(1)
        self._ask_drawer_div.setStyleSheet(f"background:{C.line_subtle}; border:none;")
        self._ask_drawer_div.hide()

        self._ask_drawer = self._build_ask_drawer()
        self._ask_drawer.hide()

        meeting_split_wrap = QWidget()
        meeting_split_wrap.setAutoFillBackground(False)
        msl = QHBoxLayout(meeting_split_wrap)
        msl.setContentsMargins(0, 0, 0, 0)
        msl.setSpacing(0)
        msl.addWidget(content, 1)
        msl.addWidget(self._ask_drawer_div)
        msl.addWidget(self._ask_drawer)

        self.global_speakers_page = self._build_global_speakers_page()
        self.content_stack = QStackedWidget()
        self.content_stack.addWidget(meeting_split_wrap)         # 0: Meeting details + collapsible right AI drawer
        self.content_stack.addWidget(self.empty_page)            # 1: No meetings empty state
        self.content_stack.addWidget(self.global_speakers_page)  # 2: Global Team Voiceprint Library
        rsl.addWidget(self.content_stack, 1)
        root.addWidget(right_shell, 1)
        apply_crisp_font_strategy(self)

    # ---------------------------------------------------------- search & list
    def _on_search_query_changed(self, text: str):
        query = text.strip()
        cur_id = self._current.get("session_id") if self._current else None
        self._load_list(cur_id)
        self._filter_transcript_search(query)

    def _filter_transcript_search(self, query: str):
        if not self._transcript_cards:
            return

        total_matches = 0
        first_match_card = None

        for card in self._transcript_cards:
            matched = card.highlight_search(query)
            if matched:
                total_matches += 1
                if first_match_card is None:
                    first_match_card = card

        n_cards = len(self._transcript_cards)
        en = is_english()
        if query and total_matches > 0:
            self.seg_buttons[1].setText(f"Transcript ({total_matches} hits)" if en else f"逐字稿 ({total_matches} 处匹配)")
            if self.stack.currentIndex() == 1 and first_match_card and self._transcript_scroll:
                self._transcript_scroll.ensureWidgetVisible(first_match_card, 0, 70)
        else:
            self.seg_buttons[1].setText(tr("hist_tab_trans_n", n=n_cards) if n_cards else tr("hist_tab_trans"))

    def _get_cached_ai_minutes_text(self, data: Dict) -> str:
        p = ai_minutes_path(data)
        if not p or not p.exists():
            return ""
        key = str(p)
        try:
            mt = p.stat().st_mtime
        except Exception:
            return ""
        cached = self._ai_search_cache.get(key)
        if cached and cached[0] == mt:
            return cached[1]
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            txt = ""
        self._ai_search_cache[key] = (mt, txt)
        return txt

    def _matches_fulltext_search(self, data: Dict, title_str: str, query_lower: str) -> bool:
        if not query_lower:
            return True
        if query_lower in title_str.lower():
            return True
        if query_lower in str(data.get("folder") or "").lower():
            return True
        for t in (data.get("transcripts") or []):
            if (
                query_lower in str(t.get("text") or "").lower()
                or query_lower in str(t.get("translation") or "").lower()
                or query_lower in str(t.get("speaker") or "").lower()
            ):
                return True
        for sl in (data.get("slides") or []):
            if query_lower in str(sl.get("ocr_text") or "").lower():
                return True
        for bm in (data.get("bookmarks") or []):
            if query_lower in str(bm.get("note") or "").lower() or query_lower in str(bm.get("speaker") or "").lower():
                return True
        ai_txt = self._get_cached_ai_minutes_text(data)
        if ai_txt and query_lower in ai_txt.lower():
            return True
        return False

    def _load_list(self, focus_session_id: Optional[str] = None, reload: bool = False):
        if reload:
            self.history_items = load_history()
        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()

            query = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
            n = len(self.history_items)
            self.lbl_count.setText(tr("hist_count", n=n) if n else "")
            if not n:
                self.content_stack.setCurrentIndex(1)
                return
            self.content_stack.setCurrentIndex(0)

            # Sort pinned meetings first while keeping original chronological order within groups
            indexed_items = list(enumerate(self.history_items))
            indexed_items.sort(key=lambda pair: (0 if pair[1].get("pinned") else 1, pair[0]))

            last_group = None
            focus_item = None
            first_item = None
            en = is_english()
            for idx, data in indexed_items:
                title_str = derive_meeting_title(data)
                if query and not self._matches_fulltext_search(data, title_str, query):
                    continue

                is_pinned = bool(data.get("pinned"))
                grp = ("Pinned" if en else "已置顶") if is_pinned else _group_label(str(data.get("date", "")))
                if grp != last_group:
                    hdr = QListWidgetItem(grp)
                    hdr.setFlags(Qt.ItemFlag.NoItemFlags)
                    hdr.setForeground(QBrush(QColor(C_SUB)))
                    f = QFont("Microsoft YaHei UI")
                    f.setPixelSize(11)
                    f.setBold(True)
                    hdr.setFont(f)
                    hdr.setSizeHint(QSize(0, 28 if last_group is None else 34))
                    hdr.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
                    self.list_widget.addItem(hdr)
                    last_group = grp

                date = str(data.get("date", ""))
                dur_disp = fmt_duration_i18n(str(data.get("duration", "")))
                meta_bits = [date[11:16] if len(date) >= 16 else date, dur_disp]
                fld = str(data.get("folder") or "").strip()
                if fld:
                    meta_bits.append(fld)
                if data.get("slides_count"):
                    sc = data.get("slides_count")
                    meta_bits.append((f"{sc} slide" if sc == 1 else f"{sc} slides") if en else f"{sc} 页板书")
                has_valid_content = has_meaningful_meeting_content(
                    clean_transcripts(data.get("transcripts") or []),
                    data.get("slides") or [],
                )
                min_content, _ = load_meeting_minutes_content(data, auto_generate=False)
                w = _MeetingListItemWidget(
                    title_str,
                    "  ·  ".join(b for b in meta_bits if b),
                    bool(has_valid_content and min_content),
                    pinned=is_pinned,
                )
                it = QListWidgetItem()
                sid_key = str(data.get("session_id") or f"__idx:{idx}")
                it.setData(Qt.ItemDataRole.UserRole, sid_key)
                it.setSizeHint(QSize(0, 64))
                self.list_widget.addItem(it)
                self.list_widget.setItemWidget(it, w)
                first_item = first_item or it
                if focus_session_id and data.get("session_id") == focus_session_id:
                    focus_item = it
        finally:
            self.list_widget.blockSignals(False)

        if focus_item or first_item:
            target_it = focus_item or first_item
            self.list_widget.setCurrentItem(target_it)
            w_it = self.list_widget.itemWidget(target_it)
            if isinstance(w_it, _MeetingListItemWidget):
                w_it.set_selected(True)
        else:
            self._current = None
            self.content_stack.setCurrentIndex(1)
        self.update()

    def _find_item_by_key(self, key) -> Optional[Tuple[int, Dict]]:
        if key is None:
            return None
        skey = str(key)
        if skey.startswith("__idx:"):
            try:
                i = int(skey[6:])
                if 0 <= i < len(self.history_items):
                    return i, self.history_items[i]
            except ValueError:
                return None
        for i, d in enumerate(self.history_items):
            if str(d.get("session_id") or "") == skey:
                return i, d
        return None

    def _on_item_changed(self, cur: QListWidgetItem, prev: Optional[QListWidgetItem]):
        if prev is not None:
            w_prev = self.list_widget.itemWidget(prev)
            if isinstance(w_prev, _MeetingListItemWidget):
                w_prev.set_selected(False)
        if cur is not None:
            w_cur = self.list_widget.itemWidget(cur)
            if isinstance(w_cur, _MeetingListItemWidget):
                w_cur.set_selected(True)
        if cur is None:
            return
        found = self._find_item_by_key(cur.data(Qt.ItemDataRole.UserRole))
        if not found:
            return
        if hasattr(self, "btn_nav_meetings") and hasattr(self, "content_stack") and self.content_stack.currentIndex() == 2:
            self.btn_nav_meetings.setChecked(True)
            self.content_stack.setCurrentIndex(0)
        self._show_meeting(found[1])

    def _list_menu(self, pos):
        it = self.list_widget.itemAt(pos)
        if not it or it.data(Qt.ItemDataRole.UserRole) is None:
            return
        found = self._find_item_by_key(it.data(Qt.ItemDataRole.UserRole))
        if not found:
            return
        idx, target_data = found
        from meeting_copilot.ui.popup_menu import FlagshipPopupMenu

        en = is_english()
        is_pinned = bool(target_data.get("pinned"))

        def _do_delete():
            confirmed, del_disk = self._confirm(
                tr("hist_del_title"),
                tr("hist_del_msg"),
                show_disk_option=True,
            )
            if confirmed:
                sid = str(target_data.get("session_id") or "")
                if del_disk:
                    self._delete_session_disk_files(target_data)
                is_current = (
                    self._current is target_data
                    or (sid and self._current is not None and sid == str(self._current.get("session_id") or ""))
                )
                if is_current:
                    self.audio_player.stop_playback()
                    self._current = None
                if sid:
                    self._ask_ai_state.pop(sid, None)
                    self._ask_ai_cache.pop(sid, None)
                    self._ask_ai_pending.pop(sid, None)
                    self._ask_ai_stream_buf.pop(sid, None)
                    self._ask_ai_errors.pop(sid, None)
                    remove_history_items({sid})
                    self.history_items = load_history()
                elif 0 <= idx < len(self.history_items):
                    self.history_items.pop(idx)
                    self._save_history()
                next_focus = str(self._current.get("session_id") or "") if self._current else None
                self._load_list(next_focus)
                if del_disk:
                    self._show_toast("Permanently deleted from list & disk" if en else "已从列表及磁盘彻底物理删除")
                else:
                    self._show_toast("Removed from list" if en else "已从列表中移除")

        menu = FlagshipPopupMenu(self, min_width=206)
        menu.add_item(
            ("Unpin Meeting" if is_pinned else "Pin to Top") if en else ("取消置顶" if is_pinned else "置顶会议"),
            "pin",
            lambda: self._toggle_pin_meeting(target_data),
        )
        menu.add_item(
            "Set Folder..." if en else "设置分类文件夹...",
            "folder_tag",
            lambda: self._set_meeting_folder(target_data),
        )
        menu.add_item(
            "Rename Title..." if en else "修改会议标题...",
            "edit",
            lambda: self._rename_meeting_title(target_data),
        )
        menu.add_separator()
        menu.add_item(tr("hist_menu_folder"), "folder_open", lambda: self._open_folder(target_data))
        menu.add_item(tr("hist_menu_delete"), "trash", _do_delete, variant="danger")
        self._active_popup_menu = menu
        menu.popup_at(self.list_widget.mapToGlobal(pos))

    def _refresh_meta_label(self, data: Dict):
        groups = clean_transcripts(data.get("transcripts") or [])
        d_str = _friendly_date(str(data.get("date", "")))
        dur_str = fmt_duration_i18n(str(data.get("duration", "-")))
        spk_cnt = len({g["speaker"] for g in groups})
        total_chars = sum(len(str(g.get("text") or "")) for g in groups)
        en = is_english()

        parts = [d_str]
        if dur_str and dur_str != "-":
            parts.append(dur_str)
        if spk_cnt > 0:
            parts.append(f"{spk_cnt} speaker{'s' if spk_cnt != 1 else ''}" if en else f"{spk_cnt} 位发言人")
        if total_chars > 0:
            parts.append(f"{total_chars:,} chars" if en else f"{total_chars:,} 字")
        meta_text = "  ·  ".join(parts)
        self.lbl_meta.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_meta.setText(meta_text)

    # ---------------------------------------------------------- detail
    def _show_meeting(self, data: Dict):
        self._current = data
        self._last_active_card = None
        slides = data.get("slides") or []
        groups = clean_transcripts(data.get("transcripts") or [])
        self._groups = groups

        self.lbl_title.setText(derive_meeting_title(data))
        self.lbl_title.setToolTip(self.lbl_title.text())
        self._refresh_meta_label(data)

        has_valid_content = has_meaningful_meeting_content(groups, slides)
        min_content, min_kind = load_meeting_minutes_content(data, auto_generate=False)
        cur_stage = self._active_stream_stages.get(str(data.get("session_id") or "")) or str(data.get("minutes_stage") or "")
        is_already_streaming = cur_stage in ("streaming_fast", "fast_ready", "streaming_full")
        if has_valid_content and not min_content and not is_already_streaming:
            sid_gen = str(data.get("session_id") or "")
            sdir_str = str(data.get("session_dir") or "")
            sdir_p = Path(sdir_str) if sdir_str else None
            if (not sdir_p or not sdir_p.exists()) and sid_gen:
                from meeting_copilot.config import RECORDINGS_DIR
                sdir_p = RECORDINGS_DIR / sid_gen
            inflight_key = sid_gen or (str(sdir_p.resolve()) if sdir_p else "")
            if sdir_p and sdir_p.exists() and inflight_key and inflight_key not in self._auto_gen_inflight:
                self._auto_gen_inflight.add(inflight_key)
                from meeting_copilot.agent_bridge.antigravity_bridge import auto_generate_and_save_minutes

                def _bg_auto_gen():
                    try:
                        auto_generate_and_save_minutes(
                            session_dir=sdir_p,
                            session_id=sid_gen,
                            started_at=str(data.get("date", "")),
                            duration_str=str(data.get("duration", "")),
                            transcripts=data.get("transcripts") or [],
                            slides=slides,
                            slides_pdf_path=data.get("slides_pdf_path"),
                        )
                    except Exception:
                        pass
                    finally:
                        self._auto_gen_inflight.discard(inflight_key)

                threading.Thread(target=_bg_auto_gen, daemon=True).start()
        has_minutes = bool(has_valid_content and min_content)
        self.btn_export.setEnabled(has_minutes)
        self.btn_copy.setEnabled(has_minutes)
        if hasattr(self, "btn_ask_drawer"):
            self.btn_ask_drawer.setEnabled(bool(has_valid_content))

        if hasattr(self, "btn_pdf"):
            pdf = data.get("slides_pdf_path")
            self.btn_pdf.setEnabled(bool(pdf and Path(str(pdf)).exists()) or bool(slides))
        self.seg_buttons[0].setText(tr("hist_tab_min"))
        self.seg_buttons[1].setText(tr("hist_tab_trans_n", n=len(groups)) if groups else tr("hist_tab_trans"))
        self.seg_buttons[2].setText(tr("hist_tab_slides_n", n=len(slides)) if slides else tr("hist_tab_slides"))
        self._sync_seg_button_widths()

        # Load session audio into bottom player bar & build speaker segment color timeline
        sdir = data.get("session_dir")
        wav_path = Path(str(sdir)) / "raw_audio.wav" if sdir else None
        if not wav_path or not wav_path.exists():
            raw_p = data.get("raw_audio_path")
            wav_path = Path(str(raw_p)) if raw_p else None
        if not wav_path or not wav_path.exists():
            sid = data.get("session_id")
            if sid:
                from meeting_copilot.config import RECORDINGS_DIR
                cand_wav = RECORDINGS_DIR / str(sid) / "raw_audio.wav"
                if cand_wav.exists():
                    wav_path = cand_wav

        color_map: Dict[str, Tuple[str, str]] = {}
        timeline_segs: List[Tuple[float, float, str]] = []
        max_end = 10.0
        for g in groups:
            spk = str(g["speaker"])
            cp = color_map.setdefault(spk, _speaker_color_pair(len(color_map)))
            s_t = float(g.get("start", 0) or 0)
            e_t = max(s_t + 1.5, float(g.get("end", s_t + 3.0) or (s_t + 3.0)))
            max_end = max(max_end, e_t)
            timeline_segs.append((s_t, e_t, cp[0]))

        self.audio_player.load_session_audio(wav_path, timeline_segs, fallback_duration=max_end)
        self.audio_player.set_video_available(bool(self._resolve_session_video(data)))
        self._minutes_editing = False
        if hasattr(self, "btn_pin_meeting"):
            is_p = bool(data.get("pinned"))
            self.btn_pin_meeting.setIcon(self._make_hdr_icon("pin", C.accent if is_p else C_SUB))
            self.btn_pin_meeting.setStyleSheet(
                f"QPushButton{{background:{C.accent_tint if is_p else 'transparent'};"
                f" border:1px solid {('rgba(37, 99, 235, 0.25)' if is_p else 'transparent')};"
                f" border-radius:{R.sm}px; padding:0;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.line_subtle};}}"
            )

        cur_page = max(0, self.stack.currentIndex())
        while self.stack.count():
            w = self.stack.widget(0)
            w.hide()
            self.stack.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        p_min = self._build_minutes_page(data, groups, slides)
        p_trans = self._build_transcript_page(groups)
        p_slides = self._build_slides_page(slides)
        for pg in (p_trans, p_slides):
            if isinstance(pg, QScrollArea):
                pg.verticalScrollBar().valueChanged.connect(lambda _v: self._sync_fade_overlays())
                pg.verticalScrollBar().rangeChanged.connect(lambda _a, _b: self._sync_fade_overlays())
        self.stack.addWidget(p_min)
        self.stack.addWidget(p_trans)
        self.stack.addWidget(p_slides)
        self.stack.setCurrentIndex(min(cur_page, 2))
        self.seg_buttons[min(cur_page, 2)].setChecked(True)
        QTimer.singleShot(0, self._sync_fade_overlays)
        self.update()

        if hasattr(self, "search_input") and self.search_input.text().strip():
            self._filter_transcript_search(self.search_input.text().strip())

        p = self._ai_file(data)
        self._ai_mtime = p.stat().st_mtime if p and p.exists() else 0.0
        self._refresh_ask_drawer()

    # ----- 纪要
    def _build_minutes_page(self, data: Dict, groups: List[Dict], slides: List[Dict]) -> QWidget:
        has_valid = has_meaningful_meeting_content(groups, slides)
        if not groups and not slides:
            empty_wrap = QWidget()
            el = QVBoxLayout(empty_wrap)
            el.setContentsMargins(0, 36, 0, 36)
            el.addStretch()
            ir = QHBoxLayout()
            ir.addStretch()
            ir.addWidget(_AppleIllustration("waveform", size=84))
            ir.addStretch()
            el.addLayout(ir)
            el.addSpacing(10)
            en_e = is_english()
            t1 = _label("No speech or slides detected in this session" if en_e else "本场会议未检测到有效发言或板书内容", 16, C_TEXT, 600)
            t1.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t2 = _label("Not enough voice or visual content was captured to generate meeting minutes." if en_e else "未识别到足够的有效语音或演示画面，因此未生成会议纪要。", 13, C_SUB)
            t2.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(t1)
            el.addSpacing(6)
            el.addWidget(t2)
            el.addStretch()
            return empty_wrap

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 12, 0, 24)
        lay.setSpacing(12)

        # 1. Highlight Bookmarks Strip (only shown when bookmarks exist)
        bookmarks = data.get("bookmarks") or []
        if bookmarks:
            bm_frame = QFrame()
            bm_frame.setFixedHeight(44)
            bm_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            bm_frame.setStyleSheet(
                f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
            )
            bm_lay = QHBoxLayout(bm_frame)
            bm_lay.setContentsMargins(16, 0, 16, 0)
            bm_lay.setSpacing(8)
            bm_ic = QLabel()
            bm_ic.setFixedSize(14, 14)
            bm_ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bm_ic.setPixmap(make_menu_pixmap("star", C.accent, size=13))
            bm_ic.setStyleSheet("background:transparent; border:none;")
            bm_lay.addWidget(bm_ic)
            bm_lbl = QLabel("Highlights" if is_english() else "会议重点")
            bm_lbl.setStyleSheet(
                f"QLabel{{background:transparent; border:none; color:{C.ink_secondary};"
                f" font-family:{FONT}; font-size:12px; font-weight:600;}}"
            )
            bm_lay.addWidget(bm_lbl)

            vsep = QFrame()
            vsep.setFixedSize(1, 14)
            vsep.setStyleSheet(f"background:{C.line_subtle}; border:none;")
            bm_lay.addWidget(vsep)

            for bm in bookmarks[:8]:
                ts_val = float(bm.get("timestamp_sec") or 0.0)
                ts_s = str(bm.get("time_str") or fmt_ts(ts_val))
                raw_note = str(bm.get("note") or "").strip()
                if raw_note in ("重点标记", "Highlight", ""):
                    chip_txt = f"{ts_s} · " + ("Highlight" if is_english() else "重点")
                else:
                    chip_txt = f"{ts_s} · {raw_note[:20]}"
                chip = QPushButton(chip_txt)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setFixedHeight(26)
                chip.setStyleSheet(
                    f"QPushButton{{background:{C.bg_sunken}; color:{C.ink_primary}; border:1px solid {C.line_subtle};"
                    f" border-radius:13px; font-family:{FONT}; font-size:11.5px; font-weight:500; padding:0 11px;}}"
                    f"QPushButton:hover{{background:{C.accent_tint}; color:{C.accent}; border-color:rgba(37, 99, 235, 0.30);}}"
                )
                chip.clicked.connect(lambda _=False, t=ts_val: self.audio_player.play_from(t, None))
                bm_lay.addWidget(chip)
            bm_lay.addStretch()
            lay.addWidget(bm_frame)

        # 2. Unified Executive Summary Document Card (Toolbar cleanly integrated into card header)
        sid_cur = str(data.get("session_id") or "")
        cur_stage = self._active_stream_stages.get(sid_cur) or str(data.get("minutes_stage") or "")
        stream_buf = self._active_stream_buffers.get(sid_cur, "")
        is_streaming_now = cur_stage in ("streaming_fast", "streaming_full") or bool(stream_buf)
        min_content, min_kind = load_meeting_minutes_content(data, auto_generate=False) if has_valid else (None, "")
        fast_md = load_fast_minutes(data) if has_valid else None
        ai_full_md = load_ai_minutes(data) if has_valid else None
        has_dual_versions = bool(
            fast_md
            and ai_full_md
            and fast_md.strip() != ai_full_md.strip()
            and cur_stage not in ("streaming_fast", "streaming_full")
        )

        self._live_min_browser = None
        self._live_min_tag = None
        self._live_min_session_id = sid_cur

        if min_content or (has_valid and is_streaming_now):
            en = is_english()
            chevron_p = (Path(__file__).resolve().parent / "resources" / "chevron_down.png").as_posix()

            doc_card = QFrame()
            doc_card.setObjectName("doc_card")
            doc_card.setStyleSheet(
                f"QFrame#doc_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle};"
                f" border-radius:{R.md}px;}}"
            )
            doc_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            doc_card.setMinimumHeight(104)
            dcl = QVBoxLayout(doc_card)
            dcl.setContentsMargins(0, 0, 0, 2)
            dcl.setSpacing(0)

            # Integrated sleek card header bar (uniform 28px controls, crisp vector icons, zero clipping at 940px)
            hdr_wrap = QWidget()
            hdr_wrap.setFixedHeight(50)
            hdr_wrap.setStyleSheet("background:transparent;")
            src = QHBoxLayout(hdr_wrap)
            src.setContentsMargins(16, 0, 14, 0)
            src.setSpacing(6)

            if cur_stage == "streaming_fast":
                badge_text = "Fast Brief..." if en else "极速速览生成中..."
            elif cur_stage in ("fast_ready", "streaming_full"):
                badge_text = "Fast Brief · Polishing..." if en else "极速速览 · 完整版生成中..."
            elif min_kind == "ai":
                badge_text = "AI Summary" if en else "本地大模型纪要"
            else:
                badge_text = "Auto Summary" if en else "自动结构化纪要"

            tag_ic = QLabel()
            tag_ic.setFixedSize(15, 15)
            tag_ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tag_ic.setPixmap(make_menu_pixmap("sparkles", C.accent, size=14))
            tag_ic.setStyleSheet("background:transparent; border:none;")
            src.addWidget(tag_ic)

            tag = QLabel(badge_text)
            tag.setMinimumWidth(0)
            tag.setStyleSheet(
                f"QLabel{{background:transparent; border:none; color:{C.ink_secondary};"
                f" font-family:{FONT}; font-size:12.5px; font-weight:600;}}"
            )
            src.addWidget(tag)
            self._live_min_tag = tag

            # Compact「速览 | 完整」toggle pill when both fast brief and full minutes are available
            btn_view_fast = None
            btn_view_full = None
            if has_dual_versions:
                vt_wrap = QFrame()
                vt_wrap.setFixedHeight(26)
                vt_wrap.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                vt_wrap.setStyleSheet(f"QFrame{{background:{C.bg_sunken}; border-radius:6px; border:none;}}")
                vt_l = QHBoxLayout(vt_wrap)
                vt_l.setContentsMargins(2, 2, 2, 2)
                vt_l.setSpacing(2)
                _vt_css = (
                    f"QPushButton{{background:transparent; color:{C.ink_secondary}; border:none; border-radius:4px;"
                    f" font-family:{FONT}; font-size:11.5px; font-weight:500; padding:0 8px;}}"
                    f"QPushButton:checked{{background:{C.bg_surface}; color:{C.ink_primary}; font-weight:600;}}"
                    f"QPushButton:hover:!checked{{color:{C.ink_primary};}}"
                )
                btn_view_fast = QPushButton("Brief" if en else "速览")
                btn_view_full = QPushButton("Full" if en else "完整")
                for b_v in (btn_view_fast, btn_view_full):
                    b_v.setCheckable(True)
                    b_v.setFixedHeight(22)
                    b_v.setCursor(Qt.CursorShape.PointingHandCursor)
                    b_v.setStyleSheet(_vt_css)
                    vt_l.addWidget(b_v)
                btn_view_full.setChecked(True)
                src.addWidget(vt_wrap)

            src.addStretch()

            tpl_combo = QComboBox()
            tpl_combo.setFixedHeight(28)
            tpl_combo.setMinimumWidth(118)
            tpl_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            tpl_combo.setCursor(Qt.CursorShape.PointingHandCursor)
            tpl_combo.setStyleSheet(
                f"QComboBox{{background:{C.bg_canvas}; color:{C.ink_primary}; border:1px solid {C.line_subtle};"
                f" border-radius:6px; padding:0 24px 0 9px; font-family:{FONT}; font-size:12px; font-weight:500;}}"
                f"QComboBox:hover{{background:{C.bg_hover}; border-color:{C.line_strong};}}"
                f"QComboBox::drop-down{{subcontrol-origin:padding; subcontrol-position:top right; border:none; width:20px; background:transparent;}}"
                f"QComboBox::down-arrow{{image:url('{chevron_p}'); width:10px; height:10px;}}"
                f"QComboBox QAbstractItemView{{background:{C.bg_surface}; color:{C.ink_primary};"
                f" selection-background-color:{C.accent_tint}; selection-color:{C.accent};"
                f" border:1px solid {C.line_strong}; border-radius:{R.sm}px; padding:4px; outline:none;}}"
                f"QComboBox QAbstractItemView::item{{min-height:26px; padding:3px 8px; border-radius:4px;}}"
            )
            cur_tpl = str(data.get("template_id") or "general")
            sel_tpl_idx = 0
            for idx_t, (tid, tlabel) in enumerate(get_minutes_template_options(en)):
                tpl_combo.addItem(tlabel, tid)
                if tid == cur_tpl:
                    sel_tpl_idx = idx_t
            tpl_combo.setCurrentIndex(sel_tpl_idx)
            src.addWidget(tpl_combo)

            _bar_btn_css = (
                f"QPushButton{{background:{C.bg_surface}; color:{C.ink_secondary}; border:1px solid {C.line_subtle};"
                f" border-radius:6px; font-family:{FONT}; font-size:12px; font-weight:500; padding:0 9px;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; color:{C.ink_primary}; border-color:{C.line_strong};}}"
                f"QPushButton:disabled{{color:{C.ink_disabled}; background:{C.bg_canvas};}}"
            )

            if min_kind == "ai" or is_streaming_now:
                btn_regen = QPushButton("Regenerate" if en else "重新生成")
            else:
                btn_regen = QPushButton("AI Enhance" if en else "AI 深化")
            btn_regen.setIcon(make_menu_icon("refresh", C_SUB, size=13, pad_right=4))
            btn_regen.setIconSize(QSize(17, 13))
            btn_regen.setFixedHeight(28)
            btn_regen.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_regen.setStyleSheet(_bar_btn_css)
            btn_regen.clicked.connect(lambda _=False, cb=tpl_combo: self._request_agent_summary(None, template_id=cb.currentData()))
            src.addWidget(btn_regen)

            btn_edit_min = QPushButton("Edit" if en else "编辑")
            btn_edit_min.setIcon(make_menu_icon("edit", C_SUB, size=13, pad_right=4))
            btn_edit_min.setIconSize(QSize(17, 13))
            btn_edit_min.setFixedHeight(28)
            btn_edit_min.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_edit_min.setStyleSheet(_bar_btn_css)
            src.addWidget(btn_edit_min)

            dcl.addWidget(hdr_wrap)

            # Subtle hairline divider between card header and Markdown body
            hdr_sep = QFrame()
            hdr_sep.setFixedHeight(1)
            hdr_sep.setStyleSheet(f"background:{C.line_subtle}; border:none;")
            dcl.addWidget(hdr_sep)

            # Document body container
            body_wrap = QWidget()
            body_wrap.setStyleSheet("background:transparent;")
            body_l = QVBoxLayout(body_wrap)
            body_l.setContentsMargins(22, 16, 22, 20)
            body_l.setSpacing(10)

            init_display_md = (
                (stream_buf + " ▍")
                if stream_buf
                else (
                    min_content
                    if min_content
                    else (
                        "Generating ultra-fast 200-word summary..."
                        if en
                        else "正在极速提炼 200~300 字会议速览，请稍候..."
                    )
                )
            )
            tb = _AutoHeightBrowser()
            tb.anchorClicked.connect(self._on_rich_anchor_clicked)
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(14)
            tb.document().setDefaultFont(f)
            tb.document().setDocumentMargin(2)
            tb.setHtml(_md_to_html(init_display_md))
            tb.setStyleSheet(
                f"QTextBrowser{{background:transparent; color:{C_TEXT}; border:none; padding:0;"
                f" selection-background-color:{C.accent_tint};}}"
            )
            body_l.addWidget(tb)
            tb._sync_height()
            self._live_min_browser = tb

            ed_wrap = QWidget()
            ed_lay = QVBoxLayout(ed_wrap)
            ed_lay.setContentsMargins(0, 0, 0, 0)
            ed_lay.setSpacing(8)
            min_editor = QTextEdit()
            min_editor.setPlainText(min_content or stream_buf or "")
            min_editor.setMinimumHeight(340)
            min_editor.setStyleSheet(
                f"QTextEdit{{background:{C.bg_canvas}; color:{C_TEXT}; border:1px solid {C.line_strong};"
                f" border-radius:{R.sm}px; padding:10px; font-family:{FONT}; font-size:13.5px; line-height:150%;}}"
            )
            ed_lay.addWidget(min_editor)
            ed_btns = QHBoxLayout()
            ed_btns.addStretch()
            btn_ed_cancel = _pill_button(tr("cancel"))
            btn_ed_cancel.setFixedHeight(28)
            btn_ed_save = _pill_button("Save Minutes" if en else "保存纪要", primary=True)
            btn_ed_save.setFixedHeight(28)
            ed_btns.addWidget(btn_ed_cancel)
            ed_btns.addWidget(btn_ed_save)
            ed_lay.addLayout(ed_btns)
            ed_wrap.hide()
            body_l.addWidget(ed_wrap)
            body_scroll = _scroll(body_wrap)
            # Inset scrollbar 3px from doc_card right border so outer 1px stroke stays crisp and continuous
            body_scroll.setStyleSheet(
                "QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}"
                "QScrollBar:vertical{background:transparent; width:8px; margin:4px 3px 4px 0;}"
                "QScrollBar::handle:vertical{background:rgba(148,163,184,0.45); border-radius:2.5px; min-height:32px;}"
                "QScrollBar::handle:vertical:hover{background:rgba(100,116,139,0.75);}"
                "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
                "QScrollBar::add-page, QScrollBar::sub-page{background:transparent;}"
            )
            # Inner bottom fade mask inside doc_card (shown ONLY when more content exists below)
            doc_fade = _BottomFadeOverlay(QColor(C.bg_surface), height=28, parent=body_scroll.viewport())
            def _sync_doc_fade(_ev=None, sa=body_scroll, fd=doc_fade):
                vp = sa.viewport()
                vb = sa.verticalScrollBar()
                need = vb.maximum() > 0 and vb.value() < vb.maximum() - 4
                if need:
                    fd.setGeometry(0, max(0, vp.height() - fd.height()), vp.width(), fd.height())
                    fd.show()
                    fd.raise_()
                else:
                    fd.hide()
            orig_vp_resize = body_scroll.viewport().resizeEvent
            def _vp_resize(ev, orig=orig_vp_resize, sync_fn=_sync_doc_fade):
                if orig:
                    orig(ev)
                sync_fn()
            body_scroll.viewport().resizeEvent = _vp_resize
            body_scroll.verticalScrollBar().valueChanged.connect(lambda _v: _sync_doc_fade())
            body_scroll.verticalScrollBar().rangeChanged.connect(lambda _a, _b: _sync_doc_fade())
            QTimer.singleShot(0, _sync_doc_fade)
            dcl.addWidget(body_scroll, 1)

            if btn_view_fast is not None and btn_view_full is not None:
                def _show_fast_v():
                    btn_view_fast.setChecked(True)
                    btn_view_full.setChecked(False)
                    if fast_md:
                        tb.setHtml(_md_to_html(fast_md))
                        tb._sync_height()
                def _show_full_v():
                    btn_view_full.setChecked(True)
                    btn_view_fast.setChecked(False)
                    if ai_full_md:
                        tb.setHtml(_md_to_html(ai_full_md))
                        tb._sync_height()
                btn_view_fast.clicked.connect(_show_fast_v)
                btn_view_full.clicked.connect(_show_full_v)

            min_md_ref = [min_content or ""]

            def _enter_edit():
                self._minutes_editing = True
                tb.hide()
                doc_card.setMinimumHeight(420)
                doc_card.setMaximumHeight(16777215)
                ed_wrap.show()
                btn_edit_min.setEnabled(False)

            def _cancel_edit():
                self._minutes_editing = False
                ed_wrap.hide()
                doc_card.setMinimumHeight(0)
                tb.show()
                tb._sync_height()
                btn_edit_min.setEnabled(True)

            def _save_edit():
                new_md_text = min_editor.toPlainText().strip()
                if self._save_edited_minutes_markdown(data, new_md_text):
                    self._minutes_editing = False
                    min_md_ref[0] = new_md_text
                    tb.setHtml(_md_to_html(new_md_text))
                    ed_wrap.hide()
                    doc_card.setMinimumHeight(0)
                    tb.show()
                    tb._sync_height()
                    btn_edit_min.setEnabled(True)
                    self._show_toast("Minutes saved" if is_english() else "会议纪要已保存")

            btn_edit_min.clicked.connect(_enter_edit)
            btn_ed_cancel.clicked.connect(_cancel_edit)
            btn_ed_save.clicked.connect(_save_edit)
            if cur_stage in ("streaming_fast", "fast_ready", "streaming_full"):
                lay.addWidget(self._build_minutes_stage_bar(cur_stage, en))
            lay.addWidget(doc_card, 1)
            lay.setContentsMargins(0, 12, 5, 2)
            return inner
        else:
            # Short / single-utterance session: Present an elegant "Key Highlights" card instead of desert blankness
            sid_cur = str(data.get("session_id") or "")
            sdir_cur = str(data.get("session_dir") or "")
            inflight_key = sid_cur or (str(Path(sdir_cur).resolve()) if sdir_cur else "")
            en_sc = is_english()
            is_generating = bool(has_valid and inflight_key and inflight_key in self._auto_gen_inflight)
            if is_generating:
                lay.addWidget(self._build_minutes_stage_bar("loading_llm", en_sc))

            short_card = QFrame()
            short_card.setObjectName("short_card")
            short_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            short_card.setStyleSheet(
                f"QFrame#short_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle};"
                f" border-radius:{R.md}px;}}"
            )
            scl = QVBoxLayout(short_card)
            scl.setContentsMargins(24, 20, 24, 22)
            scl.setSpacing(14)

            tag_row = QHBoxLayout()
            tag_row.setSpacing(8)
            tag_pill = QFrame()
            tag_pill.setFixedHeight(26)
            tag_pill.setStyleSheet(f"QFrame{{background:{C.accent_tint}; border-radius:{R.xs}px; border:none;}}")
            tpl_l = QHBoxLayout(tag_pill)
            tpl_l.setContentsMargins(9, 0, 10, 0)
            tpl_l.setSpacing(5)
            sp_ic = QLabel()
            sp_ic.setFixedSize(13, 13)
            sp_ic.setPixmap(make_menu_pixmap("sparkles", C.accent, size=12))
            sp_ic.setStyleSheet("background:transparent; border:none;")
            tpl_l.addWidget(sp_ic, 0, Qt.AlignmentFlag.AlignVCenter)
            t_tag = _label(
                ("Generating AI Minutes" if is_generating else "Quick Overview")
                if en_sc else
                ("正在提炼智能纪要" if is_generating else "实时感知速览"),
                11.5,
                C.accent,
                600,
            )
            tpl_l.addWidget(t_tag, 0, Qt.AlignmentFlag.AlignVCenter)
            tag_row.addWidget(tag_pill)
            desc_txt = (
                ("Generating structured AI minutes in background; will refresh automatically" if is_generating else "Concise session synced cleanly")
                if en_sc else
                ("正在后台生成结构化会议纪要，完成后将自动刷新" if is_generating else "本场会议内容精炼，已完整同步")
            )
            tag_desc = _label(desc_txt, 12.5, C_SUB)
            tag_row.addWidget(tag_desc)
            tag_row.addStretch()
            scl.addLayout(tag_row)

            # Preview the short transcript entries (or slide OCR excerpts if slides-only)
            preview_box = QVBoxLayout()
            preview_box.setSpacing(10)
            if groups:
                for g in groups[:5]:
                    p_row = QVBoxLayout()
                    p_row.setSpacing(4)
                    meta_row = QHBoxLayout()
                    meta_row.setSpacing(8)
                    spk_lbl = _label(display_speaker_name(str(g.get("speaker", "发言人 1"))), 12, C_TEXT, 600)
                    ts_lbl = _label(fmt_ts(float(g.get("start", 0))), 11.5, C_SUB)
                    meta_row.addWidget(spk_lbl)
                    meta_row.addWidget(ts_lbl)
                    meta_row.addStretch()
                    p_row.addLayout(meta_row)

                    txt_lbl = _label(str(g.get("text", "")), 13.5, C_TEXT, wrap=True)
                    txt_lbl.setStyleSheet(txt_lbl.styleSheet() + "line-height:140%;")
                    p_row.addWidget(txt_lbl)

                    if g.get("translation"):
                        tr_lbl = _label(str(g.get("translation")), 12.5, C_SUB, wrap=True)
                        p_row.addWidget(tr_lbl)
                    preview_box.addLayout(p_row)
            else:
                for sl in slides[:3]:
                    ocr_txt = str(sl.get("ocr_text", "") or "").strip()
                    if not ocr_txt:
                        continue
                    p_row = QVBoxLayout()
                    p_row.setSpacing(4)
                    sl_prefix = "Slide" if en_sc else "板书"
                    sl_lbl = _label(
                        f"{sl_prefix} #{sl.get('slide_index', 1)} · {fmt_ts(float(sl.get('timestamp_sec') or 0))}",
                        12,
                        C_TEXT,
                        600,
                    )
                    p_row.addWidget(sl_lbl)
                    ocr_lbl = _label(ocr_txt[:180], 13, C_SUB, wrap=True)
                    p_row.addWidget(ocr_lbl)
                    preview_box.addLayout(p_row)

            scl.addLayout(preview_box)
            scl.addSpacing(6)

            # Direct action button to jump to full transcripts or slides tab
            btn_row = QHBoxLayout()
            if groups:
                go_trans = _pill_button(
                    "View Full Transcript & Speakers →" if en_sc else "查看完整逐字稿与发言分析 →",
                    primary=True,
                )
                go_trans.clicked.connect(lambda: self._switch_tab(1))
            else:
                go_trans = _pill_button(
                    "View All Captured Slides →" if en_sc else "查看完整板书抓拍 →",
                    primary=True,
                )
                go_trans.clicked.connect(lambda: self._switch_tab(2))
            btn_row.addWidget(go_trans)
            btn_row.addStretch()
            scl.addLayout(btn_row)

            lay.addWidget(short_card)
            lay.addStretch(1)

        lay.addSpacing(12)
        return _scroll(inner)

    @staticmethod
    def _safe_set_btn_text(btn: Optional[QPushButton], text: str):
        if btn is None:
            return
        try:
            btn.setText(text)
        except RuntimeError:
            pass

    def _copy_markdown_minutes(self, markdown: str, btn: QPushButton):
        en = is_english()
        QApplication.clipboard().setText(markdown)
        btn.setText("Copied ✓" if en else "✓ 已复制")
        reset_lbl = "Copy Markdown" if en else "复制 Markdown 纪要"
        QTimer.singleShot(1600, lambda b=btn, lbl=reset_lbl: HistoryDialog._safe_set_btn_text(b, lbl))

    # ----- 逐字稿 (Interactive Synchronized Transcript Cards)
    def _build_transcript_page(self, groups: List[Dict]) -> QWidget:
        self._transcript_cards = []
        self._last_active_card = None
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 10, 8, 24)
        lay.setSpacing(8)

        if not groups:
            lay.addStretch()
            ir = QHBoxLayout()
            ir.addStretch()
            ir.addWidget(_AppleIllustration("waveform", size=80))
            ir.addStretch()
            lay.addLayout(ir)
            lay.addSpacing(8)
            e = _label("No speech detected in this meeting." if is_english() else "本场未识别到有效语音。", 14, C_SUB, 500)
            e.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(e)
            lay.addStretch()
            sa = _scroll(inner)
            self._transcript_scroll = sa
            return sa

        color_map: Dict[str, Tuple[str, str]] = {}
        avatar_cache: Dict[Tuple[str, str], QPixmap] = {}
        for g in groups:
            spk = str(g["speaker"])
            cp = color_map.setdefault(spk, _speaker_color_pair(len(color_map)))
            av_p = str(g.get("avatar_path") or "")
            cache_key = (spk, av_p)
            av_pm = avatar_cache.get(cache_key)
            if av_pm is None:
                if av_p and Path(av_p).exists():
                    av_pm = _rounded_pixmap(QPixmap(av_p), 36, 36, 18.0)
                else:
                    av_pm = _initial_avatar(spk, 36, cp)
                avatar_cache[cache_key] = av_pm

            card = _TranscriptSegmentCard(
                group=g,
                color_pair=cp,
                avatar_pm=av_pm,
                on_play_click=lambda st, ed: self.audio_player.play_from(st, ed),
                on_rename_click=self._prompt_rename_speaker,
                on_edit_click=self._edit_transcript_group,
                on_reassign_click=self._reassign_transcript_group_speaker,
                on_delete_click=self._delete_transcript_group,
                parent=inner,
            )
            self._transcript_cards.append(card)
            lay.addWidget(card)

        lay.addStretch()
        sa = _scroll(inner)
        self._transcript_scroll = sa
        if self._current:
            self._check_and_backfill_translations(self._current)
        return sa

    def _on_backfill_tr_ready(self, session_id: str, seg_start: float):
        """GUI-thread slot updating grouped transcript cards when background backfill completes."""
        if not self._current or str(self._current.get("session_id") or "") != session_id:
            return
        groups = clean_transcripts(self._current.get("transcripts") or [])
        for g in groups:
            tr = str(g.get("translation") or "").strip()
            if not tr:
                continue
            g_st = float(g.get("start", 0.0) or 0.0)
            g_ed = float(g.get("end", g_st) or g_st)
            if (g_st - 0.15) <= seg_start <= (g_ed + 0.15):
                for card in self._transcript_cards:
                    if abs(card.start_sec - g_st) <= 0.15:
                        card.update_translation(tr)
                        break
                break

    def _check_and_backfill_translations(self, data: Dict[str, object]):
        """
        Background auto-healing: if any English segment lacks Chinese translation,
        asynchronously translates it and updates both live UI and stored files on completion.
        """
        transcripts = data.get("transcripts") or []
        try:
            from meeting_copilot.core.asr_engine import needs_auto_translation, translate_for_target
        except Exception:
            return

        target_lang = get_language()
        missing_indices = []
        prev_ctx = ""
        for idx, seg in enumerate(transcripts):
            txt = str(seg.get("text", "")).strip()
            if needs_auto_translation(txt, target_lang):
                if not str(seg.get("translation", "")).strip():
                    missing_indices.append((idx, txt, prev_ctx))
                prev_ctx = ((prev_ctx + " " + txt).strip())[-240:]

        if not missing_indices:
            return

        cur_id = str(data.get("session_id") or "")
        inflight_tr = self.__dict__.setdefault("_backfill_tr_inflight", set())
        tr_key = cur_id or str(id(data))
        if tr_key in inflight_tr:
            return
        inflight_tr.add(tr_key)

        def _worker():
            filled: Dict[int, str] = {}
            try:
                for idx, txt, ctx in missing_indices:
                    try:
                        tr_val = translate_for_target(txt, target_lang=target_lang, prev_context=ctx)
                        if tr_val:
                            transcripts[idx]["translation"] = tr_val
                            filled[idx] = tr_val
                            seg_st = float(transcripts[idx].get("start", 0.0) or 0.0)
                            try:
                                self._backfill_tr_ready.emit(cur_id, seg_st)
                            except RuntimeError:
                                return
                    except Exception:
                        pass

                if filled:
                    try:
                        def _merge_translations(entry: Dict) -> Dict:
                            cur_t = list(entry.get("transcripts") or [])
                            for i, zh_val in filled.items():
                                if 0 <= i < len(cur_t):
                                    seg_copy = dict(cur_t[i])
                                    if not str(seg_copy.get("translation") or "").strip():
                                        seg_copy["translation"] = zh_val
                                    cur_t[i] = seg_copy
                            return {**entry, "transcripts": cur_t}

                        if cur_id:
                            update_history_item(cur_id, _merge_translations)
                        else:
                            from meeting_copilot.config import save_history, load_history
                            hist = load_history()
                            for h_item in hist:
                                if h_item.get("session_id") == data.get("session_id"):
                                    h_item["transcripts"] = _merge_translations(h_item)["transcripts"]
                                    break
                            save_history(hist)

                        s_dir = data.get("session_dir")
                        if s_dir and Path(s_dir).exists():
                            from meeting_copilot.agent_bridge.antigravity_bridge import build_meeting_markdown
                            from meeting_copilot.config import _atomic_write_text
                            md_path = Path(s_dir) / "meeting_minutes.md"
                            if md_path.exists():
                                new_md = build_meeting_markdown(
                                    session_id=cur_id,
                                    title=str(data.get("title", "会议纪要")),
                                    started_at=str(data.get("date", "")),
                                    ended_at=str(data.get("date", "")),
                                    duration_str=str(data.get("duration", "")),
                                    transcripts=transcripts,
                                    slides=data.get("slides") or [],
                                    slides_pdf_path=str(data.get("slides_pdf_path") or ""),
                                )
                                _atomic_write_text(md_path, new_md)
                    except Exception as e:
                        print(f"[HistoryDialog] Backfill persistence error: {e}")
            finally:
                inflight_tr.discard(tr_key)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_audio_position_changed(self, cur_sec: float):
        """Highlights the transcript card matching `cur_sec` and scrolls it into view on card change."""
        if not self._transcript_cards:
            return
        active_card: Optional[_TranscriptSegmentCard] = None
        for card in self._transcript_cards:
            if (card.start_sec - 0.25) <= cur_sec <= (card.end_sec + 0.35):
                active_card = card
                break
        if active_card is None:
            # Find the most recent segment that started before cur_sec (within 2.0s gap)
            for card in reversed(self._transcript_cards):
                if card.start_sec <= cur_sec and (cur_sec - card.end_sec) <= 2.0:
                    active_card = card
                    break

        for card in self._transcript_cards:
            is_match = card is active_card
            if card._is_active != is_match:
                card.set_playing_active(is_match)

        card_changed = active_card is not self._last_active_card
        self._last_active_card = active_card

        if active_card is not None:
            self.audio_player.set_active_speaker_badge(active_card.speaker, active_card.color_hex)
            if card_changed and self._transcript_scroll is not None and self.stack.currentIndex() == 1:
                self._transcript_scroll.ensureWidgetVisible(active_card, 0, 70)
        else:
            self.audio_player.set_active_speaker_badge(None)

    def _prompt_rename_speaker(self, old_name: str, avatar_pm: QPixmap, avatar_path: Optional[str] = None):
        """Renames a speaker across the current meeting and extracts disk WAV voiceprint and photo in background."""
        if not self._current:
            return
        dlg = _AppleRenameSpeakerDialog(self, old_name, avatar_pm, avatar_path=avatar_path)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_name = dlg.get_name()
            new_avatar = dlg.get_avatar_path() or avatar_path
            should_enroll = dlg.should_enroll()
            if new_name and (new_name != old_name or new_avatar != avatar_path):
                all_t = self._current.get("transcripts") or []
                old_segs = [dict(t) for t in all_t if t.get("speaker") == old_name]
                for t in all_t:
                    if t.get("speaker") == old_name:
                        t["speaker"] = new_name
                        if new_avatar:
                            t["avatar_path"] = new_avatar

                sdir = self._current.get("session_dir")
                wav_path = Path(str(sdir)) / "raw_audio.wav" if sdir else None
                if not wav_path or not wav_path.exists():
                    raw_p = self._current.get("raw_audio_path")
                    wav_path = Path(str(raw_p)) if raw_p else None

                sid = str(self._current.get("session_id") or "")
                if sid:
                    def _apply_rename(entry: Dict) -> Dict:
                        updated_t = []
                        for seg in entry.get("transcripts") or []:
                            seg_copy = dict(seg)
                            if seg_copy.get("speaker") == old_name:
                                seg_copy["speaker"] = new_name
                                if new_avatar:
                                    seg_copy["avatar_path"] = new_avatar
                            updated_t.append(seg_copy)
                        return {**entry, "transcripts": updated_t}

                    update_history_item(sid, _apply_rename)
                else:
                    self._save_history()

                # Also sync ai_minutes.md so action-item owners & speaker stances update immediately
                try:
                    if sync_speaker_rename_in_ai_minutes(self._current, old_name, new_name):
                        p_ai = self._ai_file(self._current)
                        if p_ai and p_ai.exists():
                            self._ai_mtime = p_ai.stat().st_mtime
                            self._ai_search_cache.pop(str(p_ai), None)
                except Exception as e:
                    print(f"[HistoryDialog] Sync ai_minutes speaker rename error: {e}")

                # Also update meeting_minutes.md on disk if it exists
                if sdir and Path(sdir).exists():
                    try:
                        from meeting_copilot.agent_bridge.antigravity_bridge import build_meeting_markdown
                        from meeting_copilot.config import _atomic_write_text
                        md_p = Path(sdir) / "meeting_minutes.md"
                        new_md = build_meeting_markdown(
                            session_id=sid,
                            title=str(self._current.get("title", "会议纪要")),
                            started_at=str(self._current.get("date", "")),
                            ended_at=str(self._current.get("date", "")),
                            duration_str=str(self._current.get("duration", "")),
                            transcripts=all_t,
                            slides=self._current.get("slides") or [],
                            slides_pdf_path=str(self._current.get("slides_pdf_path") or ""),
                        )
                        _atomic_write_text(md_p, new_md)
                    except Exception as e:
                        print(f"[HistoryDialog] Update minutes markdown error: {e}")

                if should_enroll:
                    def _bg_enroll():
                        try:
                            from meeting_copilot.core.speaker_matcher import SpeakerMatcher
                            from meeting_copilot.config import SPEAKERS_FILE
                            sm = SpeakerMatcher(SPEAKERS_FILE)
                            sm.rename_speaker(
                                old_name,
                                new_name,
                                wav_path=wav_path,
                                segments=old_segs,
                                custom_avatar_path=new_avatar,
                                source_session=sid,
                            )
                        except Exception as e:
                            print(f"[HistoryDialog] Background speaker rename & enroll error: {e}")

                    threading.Thread(target=_bg_enroll, daemon=True).start()

                self._show_meeting(self._current)
                self._switch_tab(1)

    # ----- 板书
    def _build_slides_page(self, slides: List[Dict]) -> QWidget:
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 14, 0, 24)
        lay.setSpacing(12)
        if not slides:
            lay.addStretch()
            ir = QHBoxLayout()
            ir.addStretch()
            ir.addWidget(_AppleIllustration("slides", size=84))
            ir.addStretch()
            lay.addLayout(ir)
            lay.addSpacing(10)
            e = _label(
                "No slides or whiteboard snapshots captured\nPoint the camera at a whiteboard or screen to auto-capture with OCR."
                if is_english()
                else "本场未抓拍到板书或 PPT\n摄像头对准白板或投影时会自动识别文字并抓拍归档。",
                13, C_SUB
            )
            e.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(e)
            lay.addStretch()
            return _scroll(inner)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(18)
        cols = 2
        en = is_english()
        for i, sl in enumerate(slides):
            card = QFrame()
            card.setObjectName("slide")
            card.setStyleSheet(
                f"QFrame#slide{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
                f"QFrame#slide:hover{{border:1px solid {C_BLUE};}}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 12, 12, 12)
            cl.setSpacing(9)
            img_p = str(sl.get("image_path", ""))
            ts_val = float(sl.get("timestamp_sec", 0))
            s_idx = sl.get("slide_index", i + 1)
            slide_title = f"Slide {s_idx}  ·  {fmt_ts(ts_val)}" if en else f"第 {s_idx} 页  ·  {fmt_ts(ts_val)}"
            ocr_full = str(sl.get("ocr_text", ""))

            thumb = _SlideThumbWidget(
                img_path=img_p,
                on_click=lambda p=img_p, t=slide_title, o=ocr_full: self._preview_slide(p, t, o),
                missing_text="Image missing" if en else "图片缺失",
                parent=card,
            )
            thumb.setToolTip("Click to enlarge slide & OCR text" if en else "点击放大预览板书与识别文字")
            cl.addWidget(thumb)

            hdr_r = QHBoxLayout()
            hdr_r.addWidget(_label(slide_title, 12.5, C_TEXT, 600))
            hdr_r.addStretch()
            btn_jump = QPushButton("Play audio" if en else "听此时录音")
            btn_jump.setIcon(make_menu_icon("play", C_BLUE, size=10, pad_right=3))
            btn_jump.setIconSize(QSize(13, 10))
            btn_jump.setFixedHeight(24)
            btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_jump.setStyleSheet(
                f"QPushButton{{background:transparent; color:{C_BLUE}; border:none; border-radius:6px;"
                f" font-family:{FONT}; font-size:11.5px; font-weight:600; padding:0 8px;}}"
                f"QPushButton:hover{{background:{C.accent_tint};}}"
            )
            btn_jump.clicked.connect(lambda _, t=ts_val: self.audio_player.play_from(max(0.0, t - 2.0), None))
            hdr_r.addWidget(btn_jump)
            cl.addLayout(hdr_r)

            ocr = " ".join(ocr_full.split())
            snippet = _label(ocr[:68] + ("…" if len(ocr) > 68 else ""), 11.5, C_TER, wrap=True)
            snippet.setFixedHeight(34)
            snippet.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            snippet.setToolTip(ocr_full)
            cl.addWidget(snippet)
            grid.addWidget(card, i // cols, i % cols)
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        lay.addLayout(grid)
        lay.addSpacing(16)
        return _scroll(inner)

    def _preview_slide(self, img_path: str, title: str, ocr_text: str):
        if img_path and Path(img_path).exists():
            dlg = _AppleSlideLightbox(self, img_path, title, ocr_text)
            dlg.exec()

    def _restore_copy_btn_label(self):
        if not hasattr(self, "btn_copy"):
            return
        cur_tab = self.stack.currentIndex() if hasattr(self, "stack") else 0
        en = is_english()
        if cur_tab == 1:
            lbl = "Copy Transcript" if en else "复制逐字稿"
        elif cur_tab == 2:
            lbl = "Copy OCR Text" if en else "复制板书文字"
        else:
            lbl = tr("hist_copy_min")
        self._safe_set_btn_text(self.btn_copy, lbl)

    def _switch_tab(self, i):
        if isinstance(i, str):
            mapping = {"minutes": 0, "transcripts": 1, "slides": 2, "speakers": 3}
            i = mapping.get(i, 0)
        if 0 <= i < len(self.seg_buttons):
            self.seg_buttons[i].setChecked(True)
            self.stack.setCurrentIndex(i)
            self._sync_fade_overlays()
            self._restore_copy_btn_label()

    # ----- 发言人与声纹库 (Speakers & Voiceprints)
    def _build_speakers_page(self, data: Optional[Dict]) -> QWidget:
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 10, 8, 16)
        lay.setSpacing(14)

        # 1. Header Banner
        header = QFrame()
        header.setStyleSheet(
            f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
        )
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 14, 18, 14)
        hl.setSpacing(14)

        hl_left = QVBoxLayout()
        hl_left.setSpacing(3)
        hl_left.addWidget(_label("团队发言人与声纹库", 15, C_TEXT, 700))
        hl_left.addWidget(_label(
            "在此管理已注册的发言人姓名与相片。录入声纹与相片后，后续会议中将自动识别出其姓名并呈现对应头像。",
            11, C_SUB, wrap=True,
        ))
        hl.addLayout(hl_left, 1)

        btn_add = QPushButton("+ 手动录入发言人")
        btn_add.setFixedHeight(32)
        btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add.setStyleSheet(qss.button("primary", R.sm))
        btn_add.clicked.connect(self._prompt_add_speaker_manual)
        hl.addWidget(btn_add)
        lay.addWidget(header)

        # 2. Enrolled Speakers List
        if hasattr(self, "btn_speakers_mic"):
            self.btn_speakers_mic.setText("Record Mic" if is_english() else "麦克风直录")
        from meeting_copilot.core.speaker_matcher import SpeakerMatcher
        from meeting_copilot.config import SPEAKERS_FILE
        sm = SpeakerMatcher(SPEAKERS_FILE, lazy_model=True)
        enrolled_list = sm.list_enrolled_speakers()

        sec_title = _label(f"已录入成员 ({len(enrolled_list)})", 13, C_TEXT, 600)
        lay.addWidget(sec_title)

        if not enrolled_list:
            empty_frame = QFrame()
            empty_frame.setStyleSheet(
                f"QFrame{{background:{C.bg_surface}; border:1px dashed {C.line_strong}; border-radius:{R.md}px;}}"
            )
            el = QVBoxLayout(empty_frame)
            el.setContentsMargins(20, 36, 20, 36)
            el.setSpacing(8)
            el.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(_AppleIllustration("waveform", size=60))
            el.addWidget(_label("暂未录入团队发言人", 14, C_TEXT, 600))
            el.addWidget(_label(
                "您可以在「逐字稿」页面中点击发言人旁边的「重命名」进行录入，\n也可以点击上方「+ 手动录入发言人」导入音频样本与相片。",
                12, C_SUB, wrap=True,
            ))
            lay.addWidget(empty_frame)
        else:
            for spk in enrolled_list:
                card = self._create_speaker_library_card(spk, sm)
                lay.addWidget(card)

        lay.addSpacing(16)
        return _scroll(inner)

    def _create_speaker_library_card(self, spk: Dict, sm: "SpeakerMatcher") -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            f"QFrame{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
            f"QFrame:hover{{border-color:{C.line_strong};}}"
        )
        cl = QHBoxLayout(card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(14)

        # Avatar
        av_p = spk.get("avatar_path")
        av_lbl = QLabel()
        av_lbl.setFixedSize(46, 46)
        if av_p and Path(str(av_p)).exists():
            av_lbl.setPixmap(_rounded_pixmap(QPixmap(str(av_p)), 46, 46, 23.0))
        else:
            av_lbl.setPixmap(_initial_avatar(str(spk.get("name", "友")), 46, ("#2563EB", "#60A5FA")))
        cl.addWidget(av_lbl)

        # Info
        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        name_lbl = _label(str(spk.get("name")), 14, C_TEXT, 700)
        info_col.addWidget(name_lbl)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(6)
        en = is_english()
        if spk.get("has_embedding"):
            b_voice = _label("● CAM++ 192-d Voiceprint" if en else "● 192维 CAM++ 声纹", 11, C.success)
            b_voice.setStyleSheet(
                f"background:#EAF6ED; color:{C.success}; border-radius:6px; padding:2px 8px; font-weight:600;"
            )
            badge_row.addWidget(b_voice)
        else:
            b_voice = _label("○ Voiceprint pending" if en else "○ 声纹待捕获", 11, C_SUB)
            b_voice.setStyleSheet(
                f"background:{C.bg_sunken}; color:{C_SUB}; border-radius:6px; padding:2px 8px; font-weight:500;"
            )
            badge_row.addWidget(b_voice)

        if spk.get("has_face"):
            b_face = _label("● SFace Linked" if en else "● SFace 人脸已关联", 11, C_BLUE)
            b_face.setStyleSheet(
                f"background:#E8F2FF; color:{C_BLUE}; border-radius:6px; padding:2px 8px; font-weight:600;"
            )
            badge_row.addWidget(b_face)
        elif spk.get("avatar_path"):
            b_face = _label("● Photo saved" if en else "● 相片已保存", 11, C_SUB)
            b_face.setStyleSheet(
                f"background:{C.bg_sunken}; color:{C_SUB}; border-radius:6px; padding:2px 8px; font-weight:500;"
            )
            badge_row.addWidget(b_face)

        en_at = str(spk.get("enrolled_at") or "")
        if en_at:
            m_lbl = _label(f"Enrolled {en_at[:16]}" if en else f"录入于 {en_at[:16]}", 11, C_SUB)
            badge_row.addWidget(m_lbl)
        badge_row.addStretch()
        info_col.addLayout(badge_row)
        cl.addLayout(info_col, 1)

        # Action Buttons (Matched height, radius, padding, cohesive outline craft)
        b_edit = QPushButton("Edit" if en else "编辑")
        b_edit.setFixedHeight(30)
        b_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        b_edit.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
            f" border-radius:6px; font-family:{FONT}; font-size:12px; font-weight:500; padding:0 12px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.ink_tertiary};}}"
        )
        b_edit.clicked.connect(lambda _, s=spk: self._prompt_edit_speaker_library(s))
        cl.addWidget(b_edit)

        b_del = QPushButton("Delete" if en else "删除")
        b_del.setFixedHeight(30)
        b_del.setCursor(Qt.CursorShape.PointingHandCursor)
        b_del.setStyleSheet(
            f"QPushButton{{background:#FFF6F6; color:{C.rec}; border:1px solid #F3C8C6;"
            f" border-radius:6px; font-family:{FONT}; font-size:12px; font-weight:500; padding:0 12px;}}"
            f"QPushButton:hover{{background:#FDEBEC; border-color:{C.rec};}}"
        )
        b_del.clicked.connect(lambda _, s=spk: self._prompt_delete_speaker_library(s))
        cl.addWidget(b_del)

        return card

    def _prompt_add_speaker_manual(self):
        dlg = WinSpeakerManualEnrollDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            name = data["name"]
            avatar_p = data.get("avatar_path")
            audio_p = data.get("audio_path")
            from meeting_copilot.core.speaker_matcher import SpeakerMatcher, load_speakers_db, save_speakers_db
            from meeting_copilot.config import SPEAKERS_FILE
            sm = SpeakerMatcher(SPEAKERS_FILE)
            emb = None
            if audio_p and Path(audio_p).exists():
                s, sr = sm._load_wav_mono(Path(audio_p))
                if s is not None and len(s) >= int(sr * 0.35):
                    emb = sm.extract_embedding(s, sr)
            if emb is not None:
                sm.enroll_speaker(name, emb, avatar_path=avatar_p)
            else:
                db = load_speakers_db(sm.speakers_db_path)
                saved_av = sm.save_avatar_to_library(name, avatar_p) if avatar_p else None
                face_feat = None
                if saved_av:
                    try:
                        from meeting_copilot.core.visual_extractor import extract_face_feature_from_image
                        face_feat = extract_face_feature_from_image(Path(saved_av))
                    except Exception:
                        pass
                import datetime
                db[name] = {
                    "name": name,
                    "embedding": [],
                    "avatar_path": saved_av,
                    "face_feature": face_feat,
                    "enrolled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                save_speakers_db(sm.speakers_db_path, db)

            self._refresh_global_speakers()
            if self._current and self.content_stack.currentIndex() == 0:
                self._show_meeting(self._current)
            en = is_english()
            self._show_toast(f"Enrolled speaker '{name}'" if en else f"已录入发言人「{name}」")

    def _prompt_edit_speaker_library(self, spk: Dict):
        dlg = WinSpeakerManualEnrollDialog(self, edit_speaker=spk)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            new_name = data["name"]
            new_avatar = data.get("avatar_path")
            audio_p = data.get("audio_path")
            from meeting_copilot.core.speaker_matcher import SpeakerMatcher
            from meeting_copilot.config import SPEAKERS_FILE
            sm = SpeakerMatcher(SPEAKERS_FILE)
            emb = None
            if audio_p and Path(audio_p).exists():
                s, sr = sm._load_wav_mono(Path(audio_p))
                if s is not None and len(s) >= int(sr * 0.35):
                    emb = sm.extract_embedding(s, sr)
            if emb is not None:
                sm.enroll_speaker(new_name, emb, avatar_path=new_avatar)
                if spk["name"] != new_name:
                    sm.delete_enrolled_speaker(spk["name"])
            else:
                sm.update_enrolled_speaker(spk["name"], new_name, new_avatar)
            self._refresh_global_speakers()
            if self._current and self.content_stack.currentIndex() == 0:
                self._show_meeting(self._current)
            en = is_english()
            self._show_toast(f"Updated speaker '{new_name}'" if en else f"已更新发言人「{new_name}」")

    def _prompt_delete_speaker_library(self, spk: Dict):
        name = spk.get("name", "")
        en = is_english()
        dlg = WinConfirmDialog(
            self,
            title="Delete Speaker Profile" if en else "删除发言人档案",
            message=(
                f"Remove '{name}' from the Team Voiceprint Library?\nAutomatic recognition for this speaker will stop."
                if en else
                f"确定要从团队发言人库中删除「{name}」吗？\n删除后系统将不再自动识别该发言人及其相片。"
            ),
            confirm_text=tr("confirm_delete"),
            danger=True,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            from meeting_copilot.core.speaker_matcher import SpeakerMatcher
            from meeting_copilot.config import SPEAKERS_FILE
            sm = SpeakerMatcher(SPEAKERS_FILE, lazy_model=True)
            sm.delete_enrolled_speaker(name)
            self._refresh_global_speakers()
            if self._current and self.content_stack.currentIndex() == 0:
                self._show_meeting(self._current)
            self._show_toast(f"Deleted speaker '{name}'" if en else f"已删除发言人「{name}」")

    # ---------------------------------------------------------- actions
    @staticmethod
    def _ai_file(data: Optional[Dict]) -> Optional[Path]:
        if not data:
            return None
        return ai_minutes_path(data)

    # ---------------------------------------------------------- Batch 3: Editing, Video, Pin & Folder
    def _resolve_session_video(self, data: Optional[Dict]) -> Optional[Path]:
        if not data:
            return None
        for key in ("final_video_path",):
            vp = data.get(key)
            if vp:
                p_vp = Path(str(vp))
                if p_vp.is_file() and p_vp.stat().st_size > 1024:
                    return p_vp
        sdir = data.get("session_dir")
        if sdir:
            sd_p = Path(str(sdir))
            for fname in ("meeting_final.mp4", "raw_camera.mp4", "meeting.mp4"):
                cand = sd_p / fname
                if cand.is_file() and cand.stat().st_size > 1024:
                    return cand
        sid = data.get("session_id")
        if sid:
            from meeting_copilot.config import RECORDINGS_DIR
            for fname in ("meeting_final.mp4", "raw_camera.mp4", "meeting.mp4"):
                cand = RECORDINGS_DIR / str(sid) / fname
                if cand.is_file() and cand.stat().st_size > 1024:
                    return cand
        return None

    def _open_video_player(self):
        vp = self._resolve_session_video(self._current)
        if not vp:
            self._show_toast("No video file found" if is_english() else "未找到本场会议录像文件")
            return
        self.audio_player.pause_playback()
        title = derive_meeting_title(self._current) if self._current else ""
        dlg = _VideoPlaybackDialog(vp, title=title, parent=self)
        dlg.exec()

    @staticmethod
    def _make_hdr_icon(kind: str, color_hex: str = C_SUB):
        from meeting_copilot.ui.popup_menu import make_menu_icon
        return make_menu_icon(kind, color_hex, size=15)

    def _rename_current_meeting_title(self):
        if self._current:
            self._rename_meeting_title(self._current)

    def _rename_meeting_title(self, target_data: Optional[Dict]):
        if not target_data:
            return
        en = is_english()
        cur_t = derive_meeting_title(target_data)
        new_t, ok = WinInputDialog.get_text(
            self,
            "Rename Meeting" if en else "修改会议标题",
            "Enter a new title for this meeting:" if en else "输入新的会议标题：",
            text=cur_t,
            placeholder="Meeting title..." if en else "请输入会议标题...",
        )
        new_t = (new_t or "").strip()
        if not ok or not new_t or new_t == cur_t:
            return
        target_data["custom_title"] = new_t
        target_data["title"] = new_t
        sid = str(target_data.get("session_id") or "")
        if sid:
            update_history_item(sid, lambda d, t=new_t: {**d, "custom_title": t, "title": t})
        else:
            self._save_history()
        if self._current is target_data or (sid and self._current and sid == str(self._current.get("session_id") or "")):
            self._current["custom_title"] = new_t
            self._current["title"] = new_t
            self.lbl_title.setText(new_t)
            self.lbl_title.setToolTip(new_t)
        self._load_list(focus_session_id=sid or None)
        self._show_toast("Title updated" if en else "会议标题已更新")

    def _toggle_pin_meeting(self, target_data: Optional[Dict]):
        if not target_data:
            return
        en = is_english()
        new_pinned = not bool(target_data.get("pinned"))
        target_data["pinned"] = new_pinned
        sid = str(target_data.get("session_id") or "")
        if sid:
            update_history_item(sid, lambda d, p=new_pinned: {**d, "pinned": p})
        else:
            self._save_history()
        cur_sid = str(self._current.get("session_id") or "") if self._current else ""
        is_cur = (self._current is target_data) or (bool(sid) and sid == cur_sid)
        if is_cur and self._current is not None:
            self._current["pinned"] = new_pinned
        keep_focus = cur_sid or sid or None
        self._load_list(focus_session_id=keep_focus)
        if is_cur and hasattr(self, "btn_pin_meeting"):
            self.btn_pin_meeting.setIcon(self._make_hdr_icon("pin", C.accent if new_pinned else C_SUB))
            self.btn_pin_meeting.setStyleSheet(
                f"QPushButton{{background:{C.accent_tint if new_pinned else 'transparent'};"
                f" border:1px solid {C.accent if new_pinned else 'transparent'}; border-radius:{R.sm}px;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.line_subtle};}}"
            )
            self.btn_pin_meeting.setToolTip(
                ("Unpin Meeting" if new_pinned else "Pin to Top")
                if en else
                ("取消置顶" if new_pinned else "置顶会议")
            )
        self._show_toast(
            ("Pinned to top" if new_pinned else "Unpinned") if en else ("已置顶会议" if new_pinned else "已取消置顶")
        )

    def _set_meeting_folder(self, target_data: Optional[Dict]):
        if not target_data:
            return
        en = is_english()
        cur_f = str(target_data.get("folder") or "").strip()
        existing = sorted({str(d.get("folder") or "").strip() for d in self.history_items if str(d.get("folder") or "").strip()})
        choices = [""] + existing
        if cur_f and cur_f not in choices:
            choices.append(cur_f)
        new_f, ok = WinInputDialog.get_choice(
            self,
            "Set Folder / Category" if en else "设置分类文件夹",
            "Select or enter folder name (leave empty to clear):" if en else "选择或输入分类名称（留空则清除分类）：",
            items=choices,
            current=cur_f,
            editable=True,
            allow_empty=True,
        )
        if not ok:
            return
        clean_f = (new_f or "").strip()[:30]
        target_data["folder"] = clean_f
        sid = str(target_data.get("session_id") or "")
        if sid:
            update_history_item(sid, lambda d, fl=clean_f: {**d, "folder": fl})
        else:
            self._save_history()
        if self._current is target_data or (sid and self._current and sid == str(self._current.get("session_id") or "")):
            self._current["folder"] = clean_f
        self._load_list(focus_session_id=sid or None)
        self._show_toast(
            (f"Moved to folder '{clean_f}'" if clean_f else "Folder cleared")
            if en else
            (f"已归入分类「{clean_f}」" if clean_f else "已清除分类")
        )

    def _save_edited_minutes_markdown(self, data: Dict, new_md: str) -> bool:
        if not data or not new_md:
            return False
        p = ai_minutes_path(data)
        if not p:
            return False
        try:
            from meeting_copilot.config import _atomic_write_text
            _atomic_write_text(p, new_md)
            self._ai_mtime = p.stat().st_mtime if p.exists() else 0.0
            self._ai_search_cache.pop(str(p), None)
            # Update derived title if user hasn't set a custom_title
            if not str(data.get("custom_title") or "").strip():
                for line in new_md.splitlines():
                    if line.startswith("# "):
                        from meeting_copilot.agent_bridge.antigravity_bridge import _clean_meeting_title
                        t_h1 = _clean_meeting_title(line[2:].strip(), 64)
                        if t_h1:
                            data["title"] = t_h1
                            sid = str(data.get("session_id") or "")
                            if sid:
                                update_history_item(sid, lambda d, t=t_h1: {**d, "title": t})
                                self._sync_sidebar_item_title(sid, t_h1)
                            self.lbl_title.setText(t_h1)
                            self.lbl_title.setToolTip(t_h1)
                        break
            return True
        except Exception as e:
            print(f"[HistoryDialog] Save edited minutes error: {e}")
            return False

    def _persist_transcripts_change(self, updated_transcripts: List[Dict]):
        if not self._current:
            return
        self._current["transcripts"] = updated_transcripts
        sid = str(self._current.get("session_id") or "")
        if sid:
            update_history_item(sid, lambda d, trs=updated_transcripts: {**d, "transcripts": list(trs)})
        else:
            self._save_history()
        sdir = self._current.get("session_dir")
        if sdir and Path(str(sdir)).exists():
            try:
                from meeting_copilot.config import _atomic_write_text
                md_p = Path(str(sdir)) / "meeting_minutes.md"
                new_md = build_meeting_markdown(
                    session_id=sid,
                    title=derive_meeting_title(self._current),
                    started_at=str(self._current.get("date", "")),
                    ended_at=str(self._current.get("date", "")),
                    duration_str=str(self._current.get("duration", "")),
                    transcripts=updated_transcripts,
                    slides=self._current.get("slides") or [],
                    slides_pdf_path=str(self._current.get("slides_pdf_path") or ""),
                )
                _atomic_write_text(md_p, new_md)
            except Exception as e:
                print(f"[HistoryDialog] Persist transcripts markdown error: {e}")
        self._show_meeting(self._current)
        self._switch_tab(1)

    def _resolve_group_raw_indices(self, group: Dict, all_t: List[Dict]) -> List[int]:
        raw_idxs = [int(i) for i in (group.get("raw_indices") or []) if 0 <= int(i) < len(all_t)]
        if raw_idxs:
            return raw_idxs
        st = float(group.get("start", 0) or 0)
        ed = float(group.get("end", st) or st)
        spk = str(group.get("speaker") or "")
        matched = [
            i for i, seg in enumerate(all_t)
            if str(seg.get("speaker") or "") == spk
            and (st - 0.1) <= float(seg.get("start", 0) or 0) <= (ed + 0.1)
        ]
        return matched

    def _edit_transcript_group(self, group: Dict):
        if not self._current:
            return
        all_t = [dict(t) for t in (self._current.get("transcripts") or [])]
        idxs = self._resolve_group_raw_indices(group, all_t)
        if not idxs:
            return
        en = is_english()
        cur_txt = str(group.get("text") or "")
        new_txt, ok = WinInputDialog.get_multiline(
            self,
            "Edit Transcript" if en else "编辑逐字稿",
            "Modify the transcript text for this segment:" if en else "修改本段逐字稿文字（Ctrl+Enter 快速保存）：",
            text=cur_txt,
        )
        new_txt = (new_txt or "").strip()
        if not ok or not new_txt or new_txt == cur_txt:
            return
        # Collapse merged group cleanly into its first raw segment so edits stick without duplication
        first_idx = idxs[0]
        all_t[first_idx]["text"] = new_txt
        all_t[first_idx]["end"] = max(float(all_t[i].get("end", 0) or 0) for i in idxs)
        for drop_i in sorted(idxs[1:], reverse=True):
            all_t.pop(drop_i)
        self._persist_transcripts_change(all_t)
        self._show_toast("Transcript updated" if en else "逐字稿已更新")

    def _delete_transcript_group(self, group: Dict):
        if not self._current:
            return
        all_t = [dict(t) for t in (self._current.get("transcripts") or [])]
        idxs = self._resolve_group_raw_indices(group, all_t)
        if not idxs:
            return
        en = is_english()
        ok, _ = self._confirm(
            "Delete this transcript line?" if en else "删除这条逐字稿？",
            "This removes the selected sentence from this meeting record." if en else "将从当前会议记录中删除该条发言文本。",
            show_disk_option=False,
        )
        if not ok:
            return
        for drop_i in sorted(idxs, reverse=True):
            all_t.pop(drop_i)
        self._persist_transcripts_change(all_t)
        self._show_toast("Line deleted" if en else "已删除该条逐字稿")

    def _reassign_transcript_group_speaker(self, group: Dict):
        if not self._current:
            return
        all_t = [dict(t) for t in (self._current.get("transcripts") or [])]
        idxs = self._resolve_group_raw_indices(group, all_t)
        if not idxs:
            return
        en = is_english()
        cur_spk = str(group.get("speaker") or "发言人 1")
        # Build speaker candidate list (current meeting speakers + enrolled DB speakers)
        spk_avatar_map: Dict[str, str] = {}
        cands: List[str] = []
        for seg in all_t:
            sn = str(seg.get("speaker") or "").strip()
            if sn:
                if sn not in cands:
                    cands.append(sn)
                if seg.get("avatar_path") and sn not in spk_avatar_map:
                    spk_avatar_map[sn] = str(seg["avatar_path"])
        try:
            from meeting_copilot.core.speaker_matcher import load_speakers_db
            from meeting_copilot.config import SPEAKERS_FILE
            db = load_speakers_db(SPEAKERS_FILE)
            for sn, info in db.items():
                if sn not in cands:
                    cands.append(sn)
                if info.get("avatar_path") and sn not in spk_avatar_map:
                    spk_avatar_map[sn] = str(info["avatar_path"])
        except Exception:
            pass
        if cur_spk not in cands:
            cands.insert(0, cur_spk)

        new_spk, ok = WinInputDialog.get_choice(
            self,
            "Reassign Speaker (Single Line)" if en else "单句修改发言人",
            "Assign this line to speaker (select or type new name):" if en else "将该句归属给发言人（可下拉选择或直接输入姓名）：",
            items=cands,
            current=cur_spk,
            editable=True,
        )
        new_spk = (new_spk or "").strip()
        if not ok or not new_spk or new_spk == cur_spk:
            return
        new_av = spk_avatar_map.get(new_spk)
        for i in idxs:
            all_t[i]["speaker"] = new_spk
            if new_av:
                all_t[i]["avatar_path"] = new_av
            elif all_t[i].get("avatar_path") == group.get("avatar_path"):
                all_t[i]["avatar_path"] = None
        self._persist_transcripts_change(all_t)
        self._show_toast(
            f"Reassigned line to {new_spk}" if en else f"已将本句发言人修改为「{new_spk}」"
        )

    def _check_ai_minutes(self):
        if getattr(self, "_minutes_editing", False):
            return
        p = self._ai_file(self._current)
        if not p or not self._current:
            return
        mt = p.stat().st_mtime if p.exists() else 0.0
        if mt != self._ai_mtime:
            self._ai_mtime = mt
            self._ai_search_cache.pop(str(p), None)
            ai_md = load_ai_minutes(self._current)
            sid = str(self._current.get("session_id") or "")
            new_title = None
            if ai_md and not str(self._current.get("custom_title") or "").strip():
                from meeting_copilot.agent_bridge.antigravity_bridge import _clean_meeting_title
                for line in ai_md.splitlines():
                    if line.startswith("# "):
                        new_title = _clean_meeting_title(line[2:].strip(), 64)
                        self._current["title"] = new_title
                        if sid:
                            update_history_item(sid, lambda d, t=new_title: {**d, "title": t})
                        else:
                            self._save_history()
                        break

            # Update title, current sidebar widget, and minutes page IN-PLACE
            # without destroying or stopping active audio playback.
            title_str = derive_meeting_title(self._current)
            self.lbl_title.setText(title_str)
            self.lbl_title.setToolTip(title_str)
            if sid:
                self._sync_sidebar_item_title(sid, title_str)

            groups = clean_transcripts(self._current.get("transcripts") or [])
            slides = self._current.get("slides") or []
            has_valid_content = has_meaningful_meeting_content(groups, slides)
            min_content, _ = load_meeting_minutes_content(self._current, auto_generate=False)
            has_minutes = bool(has_valid_content and min_content)
            if hasattr(self, "btn_export"):
                self.btn_export.setEnabled(has_minutes)
            if hasattr(self, "btn_copy"):
                self.btn_copy.setEnabled(has_minutes)

            cur_it = self.list_widget.currentItem()
            if cur_it is not None:
                en_now = is_english()
                date = str(self._current.get("date", ""))
                dur_disp = fmt_duration_i18n(str(self._current.get("duration", "")))
                meta_bits = [date[11:16] if len(date) >= 16 else date, dur_disp]
                fld = str(self._current.get("folder") or "").strip()
                if fld:
                    meta_bits.append(fld)
                if self._current.get("slides_count"):
                    sc = self._current.get("slides_count")
                    meta_bits.append((f"{sc} slide" if sc == 1 else f"{sc} slides") if en_now else f"{sc} 页板书")
                new_w = _MeetingListItemWidget(
                    title_str,
                    "  ·  ".join(b for b in meta_bits if b),
                    bool(has_valid_content and ai_md),
                    pinned=bool(self._current.get("pinned")),
                )
                new_w.set_selected(True)
                self.list_widget.setItemWidget(cur_it, new_w)

            if self.stack.count() >= 1:
                cur_idx = self.stack.currentIndex()
                old_min = self.stack.widget(0)
                if old_min is not None:
                    old_min.hide()
                    self.stack.removeWidget(old_min)
                    old_min.setParent(None)
                    old_min.deleteLater()
                self.stack.insertWidget(0, self._build_minutes_page(self._current, groups, slides))
                self.stack.setCurrentIndex(cur_idx)
                self._refresh_meta_label(self._current)

    def _build_minutes_stage_bar(self, stage: str, en: bool) -> QFrame:
        """Compact 4-stage pipeline progress strip shown during post-session LLM generation."""
        bar = QFrame()
        bar.setObjectName("stage_bar")
        bar.setFixedHeight(42)
        bar.setStyleSheet(
            f"QFrame#stage_bar{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.md}px;}}"
        )
        hl = QHBoxLayout(bar)
        hl.setContentsMargins(14, 0, 14, 0)
        hl.setSpacing(8)

        stage_to_idx = {
            "loading_llm": 1,
            "streaming_fast": 2,
            "fast_ready": 3,
            "streaming_full": 3,
            "full_ready": 4,
        }
        cur_i = stage_to_idx.get(stage, 1)
        steps = (
            ["Audio & Speakers", "Load Local LLM", "Fast Brief", "Full Minutes"]
            if en else
            ["声纹精修", "加载本地模型", "极速速览", "完整纪要"]
        )
        for idx_s, label in enumerate(steps):
            if idx_s > 0:
                arrow = QLabel()
                arrow.setFixedSize(12, 12)
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                arrow.setPixmap(make_menu_pixmap("chevron_right", C.ink_disabled, size=11))
                arrow.setStyleSheet("background:transparent; border:none;")
                hl.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)

            done = idx_s < cur_i
            active = idx_s == cur_i

            step_pill = QFrame()
            step_pill.setFixedHeight(26)
            sp_l = QHBoxLayout(step_pill)
            sp_l.setContentsMargins(10 if active else 4, 0, 10 if active else 4, 0)
            sp_l.setSpacing(5)

            if active:
                step_pill.setStyleSheet(
                    f"QFrame{{background:{C.accent_tint}; border:1px solid rgba(37,99,235,0.20); border-radius:13px;}}"
                )
                dot = QLabel()
                dot.setFixedSize(6, 6)
                dot.setStyleSheet(f"background:{C.accent}; border-radius:3px; border:none;")
                sp_l.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
                txt = QLabel(label)
                txt.setFont(crisp_font(12, bold=True))
                txt.setStyleSheet(f"color:{C.accent}; background:transparent; border:none;")
                sp_l.addWidget(txt, 0, Qt.AlignmentFlag.AlignVCenter)
            elif done:
                step_pill.setStyleSheet("QFrame{background:transparent; border:none;}")
                chk = QLabel()
                chk.setFixedSize(14, 14)
                chk.setAlignment(Qt.AlignmentFlag.AlignCenter)
                chk.setPixmap(make_menu_pixmap("check", C.success, size=12))
                chk.setStyleSheet("background:transparent; border:none;")
                sp_l.addWidget(chk, 0, Qt.AlignmentFlag.AlignVCenter)
                txt = QLabel(label)
                txt.setFont(crisp_font(12, bold=False))
                txt.setStyleSheet(f"color:{C.ink_secondary}; background:transparent; border:none;")
                sp_l.addWidget(txt, 0, Qt.AlignmentFlag.AlignVCenter)
            else:
                step_pill.setStyleSheet("QFrame{background:transparent; border:none;}")
                dot = QLabel()
                dot.setFixedSize(6, 6)
                dot.setStyleSheet(f"background:transparent; border:1.2px solid {C.ink_disabled}; border-radius:3px;")
                sp_l.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
                txt = QLabel(label)
                txt.setFont(crisp_font(12, bold=False))
                txt.setStyleSheet(f"color:{C.ink_tertiary}; background:transparent; border:none;")
                sp_l.addWidget(txt, 0, Qt.AlignmentFlag.AlignVCenter)

            hl.addWidget(step_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        hl.addStretch()
        return bar

    def _on_rich_anchor_clicked(self, url: QUrl):
        """Handles clickable [MM:SS] seek:// anchors and external http(s) links."""
        scheme = (url.scheme() or "").lower()
        if scheme == "seek":
            raw_ts = (url.host() or "") + (url.path() or "")
            raw_ts = raw_ts.strip("/")
            parts = [p for p in raw_ts.split(":") if p.isdigit()]
            try:
                if len(parts) == 2:
                    sec = int(parts[0]) * 60 + int(parts[1])
                elif len(parts) == 3:
                    sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
                else:
                    return
                if hasattr(self, "audio_player"):
                    self.audio_player.seek_to(float(sec))
                    self.audio_player.play_from(float(sec))
            except Exception:
                pass
            return
        if scheme in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)

    def _meeting_suggested_prompts(self, data: Optional[Dict], en: bool) -> List[Tuple[str, str]]:
        """Meeting-specific suggested questions: cached LLM suggestions first, else instant heuristics
        derived from this meeting's minutes topics, action table, named speakers, template and slides."""
        lang_key = "en" if en else "zh"
        if data:
            cached = data.get("qa_suggestions")
            if isinstance(cached, list) and data.get("qa_suggestions_lang") == lang_key:
                got = [
                    (str(x.get("label")), str(x.get("q")))
                    for x in cached
                    if isinstance(x, dict) and x.get("label") and x.get("q")
                ]
                if len(got) >= 2:
                    return got[:3]
        if not data:
            return self._ask_quick_prompts(en)

        try:
            md, _ = load_meeting_minutes_content(data, auto_generate=False)
        except Exception:
            md = ""
        md = str(md or "")
        out: List[Tuple[str, str]] = []
        seen: set = set()

        def _add(label: str, q: str):
            k = label.strip()
            if k and k not in seen and len(out) < 3:
                seen.add(k)
                out.append((label, q))

        # 1) Topics from minutes (### headings or bold "议题一：xxx" bullets)
        skip_words = ("速览", "待办", "行动", "结论", "风险", "概况", "立场", "Summary", "Action", "Overview", "Risk")
        prefix_re = re.compile(
            r"^(?:议题|话题|模块|主题|专题|Topic|Module|Issue|Agenda)\s*[一二三四五六七八九十\d]*\s*[：:、.]\s*",
            re.IGNORECASE,
        )
        topics: List[str] = []
        for line in md.splitlines():
            s = line.strip()
            is_h3 = bool(re.match(r"^#{3,4}\s+", s))
            body = re.sub(r"^#{3,4}\s+", "", s)
            body = re.sub(r"^[-*•]\s+", "", body)
            bm = re.match(r"^\*\*(.+?)\*\*", body)
            cand = bm.group(1) if bm else (body if is_h3 else "")
            if not cand:
                continue
            had_prefix = bool(prefix_re.match(cand))
            if not (is_h3 or had_prefix):
                continue
            t = prefix_re.sub("", cand)
            t = re.sub(r"\[\d{1,2}:\d{2}(?::\d{2})?\]", "", t)
            t = re.sub(r"[`*【】]", "", t).strip(" ：:，,。.；;")
            t = re.sub(r"[（(][^）)]*[）)]", "", t).strip()
            max_len = 34 if en else 14
            if len(t) > max_len:
                cut = re.split(r"——|—|[：:，,；;、｜|]| - ", t)[0].strip()
                t = cut if 3 <= len(cut) <= max_len else t[: max_len - 1].rstrip() + "…"
            if len(t) < 3 or any(w.lower() in t.lower() for w in skip_words):
                continue
            if t not in topics:
                topics.append(t)
        for ti, t in enumerate(topics[:2]):
            if en:
                if ti == 0:
                    _add(f"How was \u201c{t}\u201d discussed?",
                         f"Explain in detail how the meeting discussed \u201c{t}\u201d: viewpoints, rationale and open issues, with [MM:SS] anchors.")
                else:
                    _add(f"Outcome of \u201c{t}\u201d?",
                         f"What was concluded about \u201c{t}\u201d, what is still undecided, and what are the next steps?")
            else:
                if ti == 0:
                    _add(f"「{t}」具体怎么讨论的？",
                         f"请详细展开本场会议中关于「{t}」的讨论：各方观点、理由和遗留问题，并标注时间锚点。")
                else:
                    _add(f"「{t}」最后有什么结论？",
                         f"关于「{t}」，本场会议最终得出了什么结论？还有哪些未定事项和下一步安排？")

        # 2) Template-specific question
        tid = str(data.get("template_id") or "general")
        tmpl_q = {
            "interview": (("Candidate strengths & risks", "What are the candidate's biggest strengths and risks? Cite concrete answers."),
                          ("候选人亮点和风险？", "候选人最突出的亮点和最大的风险分别是什么？请引用具体回答佐证。")),
            "lecture": (("Recap key concepts", "Recap the core concepts of this talk in 3 sentences, then give one practical example."),
                        ("用 3 句话复述核心知识点", "请用 3 句话复述本次分享的核心知识点，并各举一个实际应用例子。")),
            "client": (("Client's key concerns", "What does the client care about most, and what concerns or objections did they raise?"),
                       ("客户最关心什么？", "客户最关心的诉求是什么？提出了哪些顾虑或异议？我们是如何回应的？")),
            "weekly": (("Schedule risks", "Which items are at risk of slipping, and who is blocking them?"),
                       ("哪些事项有延期风险？", "本次周会中哪些事项存在延期风险？卡点在哪里、需要谁来推进？")),
            "tech_review": (("Unverified tech risks", "Which technical risks remain unverified, and what tests are needed?"),
                            ("还有哪些技术风险未验证？", "这个方案还有哪些技术风险尚未验证？需要补做哪些测试或压测？")),
            "executive": (("Decisions needing sign-off", "Which decisions still need leadership sign-off?"),
                          ("哪些决策还需拍板？", "本场会议有哪些事项仍需领导层拍板确认？")),
        }.get(tid)
        if tmpl_q:
            lab, q = tmpl_q[0] if en else tmpl_q[1]
            _add(lab, q)

        # 3) Action-item table present
        if re.search(r"\|.*(负责人|责任人|Owner).*\|", md):
            _add("Items missing owner/deadline" if en else "哪些待办还缺负责人或时间？",
                 "Which action items still lack a clear owner or deadline?" if en
                 else "本场会议的待办里，哪些还没有明确负责人或截止时间？请逐条列出。")

        # 4) Named (renamed) speakers
        names: List[str] = []
        for g in (self._groups or []):
            n = str(g.get("speaker") or "").strip()
            if n and not re.match(r"^(发言人|说话人|Speaker)\s*\d+$", n, re.IGNORECASE) and n not in names:
                names.append(n)
        if len(names) >= 2:
            a, b = names[0][:8], names[1][:8]
            _add(f"{a} vs {b}: viewpoints" if en else f"{a}和{b}的观点有何不同？",
                 f"What were {a}'s and {b}'s main viewpoints, and where did they disagree?" if en
                 else f"{a}和{b}的主要观点分别是什么？在哪些问题上存在分歧？")

        # 5) Slides with OCR text
        if any(str(s.get("ocr_text") or "").strip() for s in (data.get("slides") or [])):
            _add("Key info on the slides" if en else "板书里有哪些关键信息？",
                 "Summarize the key information captured on the slides/whiteboard and how it relates to the discussion." if en
                 else "请梳理板书/PPT 中的关键信息，并说明它们与讨论内容的对应关系。")

        for lab, q in self._ask_quick_prompts(en):
            _add(lab, q)
        return out[:3]

    def _maybe_request_llm_suggestions(self, data: Optional[Dict], en: bool):
        """If the local LLM is already loaded, refine suggestions in background (never cold-starts)."""
        if not data:
            return
        sid = str(data.get("session_id") or "")
        lang_key = "en" if en else "zh"
        if not sid or data.get("qa_suggestions_lang") == lang_key:
            return
        inflight = self.__dict__.setdefault("_ask_sugg_inflight", set())
        if sid in inflight:
            return
        try:
            from meeting_copilot.agent_bridge.antigravity_bridge import is_local_llama_running
            if not is_local_llama_running():
                return
        except Exception:
            return
        if sid in self._ask_ai_pending:
            return
        inflight.add(sid)
        title_s = derive_meeting_title(data)
        groups = list(self._groups or [])
        try:
            md, _ = load_meeting_minutes_content(data, auto_generate=False)
        except Exception:
            md = ""

        def _bg():
            sugg: List[Dict[str, str]] = []
            try:
                try:
                    from meeting_copilot.agent_bridge.antigravity_bridge import suggest_meeting_questions_local_llm
                    sugg = suggest_meeting_questions_local_llm(title_s, str(md or ""), groups, language=lang_key)
                except Exception:
                    sugg = []
                if sugg:
                    try:
                        update_history_item(sid, lambda d, s=sugg: {**d, "qa_suggestions": s, "qa_suggestions_lang": lang_key})
                    except Exception:
                        pass
                try:
                    self._ask_sugg_ready.emit(sid, json.dumps(sugg, ensure_ascii=False), lang_key)
                except RuntimeError:
                    pass
            finally:
                inflight.discard(sid)

        threading.Thread(target=_bg, daemon=True, name="AskSuggestLLM").start()

    @Slot(str, str, str)
    def _on_ask_sugg_ready(self, sid: str, payload: str, lang_key: str):
        self.__dict__.setdefault("_ask_sugg_inflight", set()).discard(sid)
        try:
            sugg = json.loads(payload) if payload else []
        except Exception:
            sugg = []
        if not sugg:
            return
        for item in self.history_items:
            if str(item.get("session_id") or "") == sid:
                item["qa_suggestions"] = sugg
                item["qa_suggestions_lang"] = lang_key
        if self._current is not None and str(self._current.get("session_id") or "") == sid:
            self._current["qa_suggestions"] = sugg
            self._current["qa_suggestions_lang"] = lang_key
            if self._ask_drawer_open and not self._get_session_qa_history(self._current) and sid not in self._ask_ai_pending:
                self._refresh_ask_drawer()

    def _ask_quick_prompts(self, en: bool) -> List[Tuple[str, str]]:
        if en:
            return [
                ("Action items & owners", "List every action item, owner, and deadline discussed in this meeting."),
                ("Risks & open questions", "Summarize key risks, disagreements, and unresolved open questions."),
                ("Draft follow-up email", "Draft a concise, professional follow-up email summarizing this meeting's outcomes and next steps."),
            ]
        return [
            ("提炼待办与负责人", "请按「事项 / 负责人 / 截止时间」列出本场会议所有待办事项，并标注时间锚点。"),
            ("总结分歧与风险", "请提炼本场会议中存在争议、风险或尚未敲定的遗留问题。"),
            ("生成对外跟进邮件", "请基于本场会议结论，起草一封简洁专业的会后跟进邮件。"),
        ]

    def _build_ask_drawer(self) -> QFrame:
        """Feishu/Notion-style right-side collapsible local AI Q&A drawer."""
        en = is_english()
        drawer = QFrame()
        drawer.setObjectName("ask_ai_drawer")
        drawer.setFixedWidth(356)
        drawer.setStyleSheet(f"QFrame#ask_ai_drawer{{background:{C.bg_surface}; border:none;}}")

        dl = QVBoxLayout(drawer)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        # ---- Header
        hdr = QFrame()
        hdr.setFixedHeight(48)
        hdr.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:none; border-bottom:1px solid {C.line_subtle};}}")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(16, 0, 10, 0)
        hl.setSpacing(7)

        ic = QLabel()
        ic.setFixedSize(16, 16)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic.setPixmap(make_menu_pixmap("sparkles", C.accent, size=14))
        ic.setStyleSheet("background:transparent; border:none;")
        hl.addWidget(ic)

        self._ask_hdr_title = _label("Ask AI" if en else "AI 追问", 13.5, C_TEXT, 700, wrap=False)
        hl.addWidget(self._ask_hdr_title)

        hl.addStretch()

        _icon_btn_css = (
            "QPushButton{background:transparent; border:none; border-radius:6px;}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
            "QPushButton:disabled{opacity:0.4;}"
        )
        self._btn_ask_clear = QPushButton("")
        self._btn_ask_clear.setFixedSize(28, 28)
        self._btn_ask_clear.setIcon(make_menu_icon("trash", C.ink_tertiary, size=14))
        self._btn_ask_clear.setIconSize(QSize(14, 14))
        self._btn_ask_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ask_clear.setToolTip("Clear Q&A history for this meeting" if en else "清空本场追问记录")
        self._btn_ask_clear.setStyleSheet(_icon_btn_css)
        self._btn_ask_clear.clicked.connect(self._clear_ask_drawer_history)
        hl.addWidget(self._btn_ask_clear)

        self._btn_ask_close = QPushButton("")
        self._btn_ask_close.setFixedSize(28, 28)
        self._btn_ask_close.setIcon(make_menu_icon("x", C.ink_secondary, size=14))
        self._btn_ask_close.setIconSize(QSize(14, 14))
        self._btn_ask_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ask_close.setToolTip("Close panel" if en else "收起追问面板")
        self._btn_ask_close.setStyleSheet(_icon_btn_css)
        self._btn_ask_close.clicked.connect(lambda: self._toggle_ask_drawer(False))
        hl.addWidget(self._btn_ask_close)
        dl.addWidget(hdr)

        # ---- Scrollable conversation stream
        self._ask_scroll = QScrollArea()
        self._ask_scroll.setWidgetResizable(True)
        self._ask_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._ask_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._ask_scroll.setStyleSheet(
            f"QScrollArea{{background:{C.bg_canvas}; border:none;}}"
            "QScrollBar:vertical{width:5px; background:transparent; margin:4px 2px;}"
            "QScrollBar::handle:vertical{background:rgba(148,163,184,0.45); border-radius:2.5px; min-height:24px;}"
            "QScrollBar::handle:vertical:hover{background:rgba(100,116,139,0.75);}"
            "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
        )
        self._ask_stream_host = QWidget()
        self._ask_stream_host.setMaximumWidth(352)
        self._ask_stream_host.setStyleSheet(f"background:{C.bg_canvas};")
        self._ask_messages_layout = QVBoxLayout(self._ask_stream_host)
        self._ask_messages_layout.setContentsMargins(14, 14, 14, 14)
        self._ask_messages_layout.setSpacing(12)
        self._ask_messages_layout.addStretch()
        self._ask_scroll.setWidget(self._ask_stream_host)
        dl.addWidget(self._ask_scroll, 1)

        # ---- Fixed Footer Input Bar
        foot = QFrame()
        foot.setStyleSheet(f"QFrame{{background:{C.bg_surface}; border:none; border-top:1px solid {C.line_subtle};}}")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(12, 10, 12, 12)
        fl.setSpacing(8)

        self._ask_input = QLineEdit()
        self._ask_input.setFixedHeight(34)
        self._ask_input.setPlaceholderText(
            "Ask a follow-up, press Enter..." if en else "追问本场会议内容，回车发送..."
        )
        self._ask_input.setStyleSheet(
            f"QLineEdit{{background:{C.bg_sunken}; color:{C.ink_primary}; border:1px solid {C.line_subtle};"
            f" border-radius:8px; padding:0 11px; font-family:{FONT}; font-size:12.5px;}}"
            f"QLineEdit:focus{{border-color:{C.accent}; background:{C.bg_surface};}}"
            f"QLineEdit:disabled{{background:{C.bg_canvas}; color:{C.ink_disabled}; border-color:{C.line_subtle};}}"
        )
        self._ask_input.returnPressed.connect(lambda: self._submit_ask_drawer_question())

        self._btn_ask_send = _pill_button("Send" if en else "发送", primary=True)
        self._btn_ask_send.setFixedHeight(34)
        self._btn_ask_send.clicked.connect(lambda: self._submit_ask_drawer_question())

        fl.addWidget(self._ask_input, 1)
        fl.addWidget(self._btn_ask_send)
        dl.addWidget(foot)
        return drawer

    def _refresh_ask_drawer_labels(self):
        en = is_english()
        if hasattr(self, "_ask_hdr_title"):
            self._ask_hdr_title.setText("Ask AI" if en else "AI 追问")
        if hasattr(self, "_btn_ask_clear"):
            self._btn_ask_clear.setToolTip("Clear Q&A history for this meeting" if en else "清空本场追问记录")
        if hasattr(self, "_btn_ask_close"):
            self._btn_ask_close.setToolTip("Close panel" if en else "收起追问面板")
        if hasattr(self, "_ask_input"):
            self._ask_input.setPlaceholderText(
                "Ask a follow-up, press Enter..." if en else "追问本场会议内容，回车发送..."
            )
        if hasattr(self, "_btn_ask_send"):
            self._btn_ask_send.setText("Send" if en else "发送")

    def _toggle_ask_drawer(self, force: Optional[bool] = None):
        target = (not self._ask_drawer_open) if force is None else bool(force)
        if target == self._ask_drawer_open:
            if hasattr(self, "btn_ask_drawer"):
                self.btn_ask_drawer.setChecked(target)
            return
        self._ask_drawer_open = target
        if hasattr(self, "btn_ask_drawer"):
            self.btn_ask_drawer.setChecked(target)
        if hasattr(self, "_ask_drawer_div"):
            self._ask_drawer_div.setVisible(target)
        if hasattr(self, "_ask_drawer"):
            self._ask_drawer.setVisible(target)

        # Gently widen window when opening drawer if not maximized and currently narrow
        if not self.isMaximized():
            scr = QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr else None
            drawer_w = 357
            if target:
                if self.width() < 1260:
                    self._pre_drawer_width = self.width()
                    new_w = self.width() + drawer_w
                    if avail:
                        new_w = min(new_w, avail.width() - 32)
                    self.resize(new_w, self.height())
                    if avail and (self.x() + self.width() > avail.right() - 8):
                        self.move(max(avail.left() + 8, avail.right() - self.width() - 8), self.y())
                else:
                    self._pre_drawer_width = None
            elif self._pre_drawer_width is not None:
                restore_w = max(self.minimumWidth(), self._pre_drawer_width)
                self._pre_drawer_width = None
                self.resize(restore_w, self.height())

        if target:
            self._refresh_ask_drawer()
            QTimer.singleShot(40, lambda: self._ask_input.setFocus() if hasattr(self, "_ask_input") else None)
        QTimer.singleShot(0, self._sync_fade_overlays)

    def _get_session_qa_history(self, data: Optional[Dict]) -> List[Dict[str, str]]:
        if not data:
            return []
        raw = data.get("qa_history")
        if not isinstance(raw, list):
            return []
        cleaned: List[Dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("role") in ("user", "assistant") and str(item.get("content") or "").strip():
                cleaned.append({
                    "role": str(item["role"]),
                    "content": str(item["content"]),
                    "ts": str(item.get("ts") or ""),
                })
        return cleaned

    def _persist_session_qa_history(self, session_id: str, qa_list: List[Dict[str, str]]):
        copied = [dict(x) for x in qa_list]
        if self._current and str(self._current.get("session_id") or "") == session_id:
            self._current["qa_history"] = copied
        for item in self.history_items:
            if str(item.get("session_id") or "") == session_id:
                item["qa_history"] = copied
                break
        if session_id:
            try:
                update_history_item(session_id, lambda d, qh=copied: {**d, "qa_history": qh})
            except Exception as e:
                print(f"[HistoryDialog] Persist qa_history error: {e}")

    def _refresh_ask_drawer(self):
        if not hasattr(self, "_ask_messages_layout"):
            return
        en = is_english()
        data = self._current
        sid = str(data.get("session_id") or data.get("session_dir") or "") if data else ""
        qa_list = self._get_session_qa_history(data)
        pending_q = self._ask_ai_pending.get(sid, "")
        err_msg = self._ask_ai_errors.get(sid, "")
        is_pending = bool(pending_q)

        # Reset active streaming widget references before rebuilding
        self._ask_stream_browser = None
        self._ask_stream_hdr_lbl = None
        self._ask_stream_sid = ""

        # Clear existing items
        lay = self._ask_messages_layout
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if hasattr(self, "_btn_ask_clear"):
            self._btn_ask_clear.setEnabled(bool(qa_list) and not is_pending)
        if hasattr(self, "_ask_input"):
            self._ask_input.setEnabled(bool(data) and not is_pending)
        if hasattr(self, "_btn_ask_send"):
            self._btn_ask_send.setEnabled(bool(data) and not is_pending)

        if not qa_list and not is_pending and not err_msg:
            # Clean empty-state welcome + stacked quick prompt cards
            lay.addSpacing(18)
            badge = QLabel()
            badge.setFixedSize(40, 40)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setPixmap(make_menu_pixmap("sparkles", C.accent, size=20))
            badge.setStyleSheet(f"background:{C.accent_tint}; border-radius:20px; border:none;")
            b_row = QHBoxLayout()
            b_row.addStretch()
            b_row.addWidget(badge)
            b_row.addStretch()
            empty_wrap = QWidget()
            empty_wrap.setStyleSheet("background:transparent;")
            ewl = QVBoxLayout(empty_wrap)
            ewl.setContentsMargins(6, 4, 6, 4)
            ewl.setSpacing(8)
            ewl.addLayout(b_row)

            t_lbl = _label("Ask anything about this meeting" if en else "围绕本场会议随时追问", 14, C_TEXT, 600)
            t_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t_lbl.setMaximumWidth(308)
            s_lbl = _label(
                "Answers are grounded in this meeting's minutes, transcript & slides. History is saved automatically."
                if en else
                "基于本场纪要、逐字稿与板书作答，\n支持多轮追问，记录自动保存。",
                12,
                C_SUB,
            )
            s_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            s_lbl.setMaximumWidth(308)
            ewl.addWidget(t_lbl)
            ewl.addWidget(s_lbl)
            ewl.addSpacing(10)

            prompt_css = (
                f"QPushButton{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_subtle};"
                f" border-radius:9px; padding:9px 12px; text-align:left; font-family:{FONT}; font-size:12.5px; font-weight:500;}}"
                f"QPushButton:hover{{background:{C.accent_tint}; color:{C.accent}; border-color:rgba(37,99,235,0.28);}}"
            )
            self._maybe_request_llm_suggestions(data, en)
            for chip_lbl, chip_q in self._meeting_suggested_prompts(data, en):
                pb = QPushButton(re.sub(r"(?<!&)&(?!&)", "&&", chip_lbl))
                pb.setCursor(Qt.CursorShape.PointingHandCursor)
                pb.setIcon(make_menu_icon("sparkles", C.accent, size=13, pad_right=4))
                pb.setIconSize(QSize(17, 13))
                pb.setStyleSheet(prompt_css)
                pb.clicked.connect(lambda _=False, q=chip_q: self._submit_ask_drawer_question(q))
                ewl.addWidget(pb)
            lay.addWidget(empty_wrap)
            lay.addStretch()
            return

        last_user_q = ""
        for idx, msg in enumerate(qa_list):
            role = msg.get("role", "")
            content_m = msg.get("content", "")
            ts_m = msg.get("ts", "")
            if role == "user":
                last_user_q = content_m
                row_w = QWidget()
                row_w.setStyleSheet("background:transparent;")
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(24, 0, 0, 0)
                rl.setSpacing(0)
                rl.addStretch()

                bub = QFrame()
                bub.setMaximumWidth(276)
                bub.setStyleSheet(
                    f"QFrame{{background:{C.accent_tint}; border:1px solid rgba(37,99,235,0.16);"
                    f" border-top-left-radius:12px; border-top-right-radius:12px;"
                    f" border-bottom-left-radius:12px; border-bottom-right-radius:3px;}}"
                )
                bl = QVBoxLayout(bub)
                bl.setContentsMargins(11, 8, 11, 8)
                bl.setSpacing(3)
                ql = QLabel(content_m)
                ql.setWordWrap(True)
                ql.setMaximumWidth(252)
                ql.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                ql.setStyleSheet(f"color:{C_TEXT}; font-family:{FONT}; font-size:12.5px; background:transparent; border:none;")
                bl.addWidget(ql)
                if ts_m:
                    tl = QLabel(ts_m)
                    tl.setAlignment(Qt.AlignmentFlag.AlignRight)
                    tl.setStyleSheet(f"color:{C.ink_tertiary}; font-family:{FONT}; font-size:10px; background:transparent; border:none;")
                    bl.addWidget(tl)
                rl.addWidget(bub)
                lay.addWidget(row_w)
            elif role == "assistant":
                card = QFrame()
                card.setObjectName(f"ask_ai_msg_{idx}")
                card.setMaximumWidth(322)
                card.setStyleSheet(
                    f"QFrame#ask_ai_msg_{idx}{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:10px;}}"
                )
                cl = QVBoxLayout(card)
                cl.setContentsMargins(12, 10, 12, 8)
                cl.setSpacing(6)

                browser = _AutoHeightBrowser(min_height=28)
                browser.setMaximumWidth(296)
                browser.anchorClicked.connect(self._on_rich_anchor_clicked)
                bf = QFont("Microsoft YaHei UI")
                bf.setPixelSize(12.5)
                browser.document().setDefaultFont(bf)
                browser.document().setDocumentMargin(1)
                browser.document().setTextWidth(292.0)
                browser.setStyleSheet(
                    f"QTextBrowser{{background:transparent; color:{C_TEXT}; border:none; padding:0;"
                    f" selection-background-color:{C.accent_tint};}}"
                )
                browser.setHtml(_md_to_html(content_m))
                browser._sync_height()
                cl.addWidget(browser)

                act_row = QHBoxLayout()
                act_row.setContentsMargins(0, 2, 0, 0)
                act_row.setSpacing(6)
                if ts_m:
                    t_lbl = QLabel(ts_m)
                    t_lbl.setStyleSheet(f"color:{C.ink_tertiary}; font-family:{FONT}; font-size:10.5px; background:transparent; border:none;")
                    act_row.addWidget(t_lbl)
                act_row.addStretch()

                mini_btn_css = (
                    f"QPushButton{{background:transparent; color:{C.ink_secondary}; border:1px solid transparent;"
                    f" border-radius:5px; padding:2px 7px; font-family:{FONT}; font-size:11px; font-weight:500;}}"
                    f"QPushButton:hover{{background:{C.bg_hover}; color:{C.ink_primary}; border-color:{C.line_subtle};}}"
                )
                b_copy = QPushButton("Copy" if en else "复制")
                b_copy.setFixedHeight(22)
                b_copy.setCursor(Qt.CursorShape.PointingHandCursor)
                b_copy.setIcon(make_menu_icon("copy", C.ink_secondary, size=11, pad_right=2))
                b_copy.setIconSize(QSize(13, 11))
                b_copy.setStyleSheet(mini_btn_css)
                b_copy.clicked.connect(lambda _=False, txt=content_m: (
                    QApplication.clipboard().setText(txt),
                    self._show_toast("Answer copied" if en else "已复制 AI 回答"),
                ))
                act_row.addWidget(b_copy)

                b_append = QPushButton("Append to Minutes" if en else "追加到纪要")
                b_append.setFixedHeight(22)
                b_append.setCursor(Qt.CursorShape.PointingHandCursor)
                b_append.setIcon(make_menu_icon("file_text", C.accent, size=11, pad_right=2))
                b_append.setIconSize(QSize(13, 11))
                b_append.setStyleSheet(
                    f"QPushButton{{background:transparent; color:{C.accent}; border:1px solid transparent;"
                    f" border-radius:5px; padding:2px 7px; font-family:{FONT}; font-size:11px; font-weight:500;}}"
                    f"QPushButton:hover{{background:{C.accent_tint}; border-color:rgba(37,99,235,0.22);}}"
                )
                b_append.clicked.connect(
                    lambda _=False, q_ref=last_user_q, a_ref=content_m: self._append_ask_answer_to_minutes(q_ref, a_ref)
                )
                act_row.addWidget(b_append)
                cl.addLayout(act_row)
                lay.addWidget(card)

        if is_pending:
            stream_md = self._ask_ai_stream_buf.get(sid, "")
            think_card = QFrame()
            think_card.setObjectName("ask_ai_stream_card")
            think_card.setMaximumWidth(322)
            think_card.setStyleSheet(
                f"QFrame#ask_ai_stream_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:10px;}}"
            )
            tcl = QVBoxLayout(think_card)
            tcl.setContentsMargins(12, 10, 12, 10)
            tcl.setSpacing(6)

            hdr_row = QHBoxLayout()
            hdr_row.setContentsMargins(0, 0, 0, 0)
            hdr_row.setSpacing(6)
            sp = QLabel()
            sp.setFixedSize(14, 14)
            sp.setPixmap(make_menu_pixmap("sparkles", C.accent, size=13))
            sp.setStyleSheet("background:transparent; border:none;")
            hdr_row.addWidget(sp)
            t_msg = _label(
                ("Generating..." if stream_md else "Thinking with local AI...")
                if en else
                ("正在生成回答..." if stream_md else "正在结合会议记录思考中..."),
                11.5,
                C.accent if stream_md else C.ink_secondary,
                600 if stream_md else 500,
            )
            hdr_row.addWidget(t_msg, 1)
            tcl.addLayout(hdr_row)

            s_browser = _AutoHeightBrowser(min_height=24)
            s_browser.setMaximumWidth(296)
            s_browser.anchorClicked.connect(self._on_rich_anchor_clicked)
            bf = QFont("Microsoft YaHei UI")
            bf.setPixelSize(12.5)
            s_browser.document().setDefaultFont(bf)
            s_browser.document().setDocumentMargin(1)
            s_browser.document().setTextWidth(292.0)
            s_browser.setStyleSheet(
                f"QTextBrowser{{background:transparent; color:{C_TEXT}; border:none; padding:0;"
                f" selection-background-color:{C.accent_tint};}}"
            )
            if stream_md:
                s_browser.setHtml(_md_to_html(stream_md))
                s_browser._sync_height()
            else:
                s_browser.hide()
            tcl.addWidget(s_browser)

            self._ask_stream_browser = s_browser
            self._ask_stream_hdr_lbl = t_msg
            self._ask_stream_sid = sid
            lay.addWidget(think_card)
        elif err_msg:
            err_card = QFrame()
            err_card.setStyleSheet(
                f"QFrame{{background:#FEF2F2; border:1px solid #FECACA; border-radius:10px;}}"
            )
            el = QVBoxLayout(err_card)
            el.setContentsMargins(12, 9, 12, 9)
            el.addWidget(_label(err_msg, 12, C.rec, 500))
            lay.addWidget(err_card)

        lay.addStretch()
        QTimer.singleShot(30, self._scroll_ask_drawer_bottom)

    def _scroll_ask_drawer_bottom(self):
        if hasattr(self, "_ask_scroll"):
            vb = self._ask_scroll.verticalScrollBar()
            vb.setValue(vb.maximum())

    def _submit_ask_drawer_question(self, q_text: Optional[str] = None):
        if not self._current:
            return
        data = self._current
        sid = str(data.get("session_id") or data.get("session_dir") or "")
        if not sid or sid in self._ask_ai_pending:
            return
        q = (q_text if q_text is not None else self._ask_input.text()).strip()
        if not q:
            return

        # Clear input immediately for natural chat feel
        self._ask_input.clear()
        self._ask_ai_errors.pop(sid, None)

        prior_history = self._get_session_qa_history(data)
        now_hm = datetime.now().strftime("%H:%M")
        updated_history = list(prior_history) + [{"role": "user", "content": q, "ts": now_hm}]
        self._persist_session_qa_history(sid, updated_history)
        self._ask_ai_pending[sid] = q
        self._ask_ai_stream_buf[sid] = ""
        self._refresh_ask_drawer()

        title_s = derive_meeting_title(data)
        lang_s = get_language()
        groups = list(self._groups or clean_transcripts(data.get("transcripts") or []))
        slides = list(data.get("slides") or [])
        min_content, _ = load_meeting_minutes_content(data, auto_generate=False)

        def _on_stream_delta(partial_md: str):
            try:
                self._ask_ai_chunk.emit(sid, str(partial_md))
            except RuntimeError:
                pass

        def _bg_ask():
            try:
                from meeting_copilot.agent_bridge.antigravity_bridge import ask_meeting_local_llm
                ok, ans = ask_meeting_local_llm(
                    question=q,
                    title=title_s,
                    transcripts=groups,
                    slides=slides,
                    minutes_md=str(min_content or ""),
                    language=lang_s,
                    chat_history=prior_history,
                    on_delta=_on_stream_delta,
                )
            except Exception as exc:
                ok, ans = False, (f"Local AI request failed: {exc}" if lang_s == "en" else f"本地 AI 追问失败：{exc}")
            try:
                self._ask_ai_done.emit(sid, bool(ok), str(ans))
            except RuntimeError:
                pass

        threading.Thread(target=_bg_ask, daemon=True, name="AskMeetingLLM").start()

    @Slot(str, str)
    def _on_ask_ai_chunk(self, session_id: str, partial_md: str):
        if session_id not in self._ask_ai_pending:
            return
        self._ask_ai_stream_buf[session_id] = partial_md
        if (
            self._ask_stream_sid == session_id
            and self._ask_stream_browser is not None
        ):
            try:
                if self._ask_stream_hdr_lbl is not None:
                    en = is_english()
                    self._ask_stream_hdr_lbl.setText("Generating..." if en else "正在生成回答...")
                    self._ask_stream_hdr_lbl.setStyleSheet(
                        f"color:{C.accent}; font-family:{FONT}; font-size:11.5px; font-weight:600; background:transparent; border:none;"
                    )
                if self._ask_stream_browser.isHidden():
                    self._ask_stream_browser.show()
                self._ask_stream_browser.setHtml(_md_to_html(partial_md))
                self._ask_stream_browser._sync_height()
                self._scroll_ask_drawer_bottom()
            except RuntimeError:
                self._ask_stream_browser = None
                self._ask_stream_hdr_lbl = None

    @Slot(str, bool, str)
    def _on_ask_ai_done(self, session_id: str, ok: bool, answer_md: str):
        pending_q = self._ask_ai_pending.pop(session_id, None)
        self._ask_ai_stream_buf.pop(session_id, None)
        target_data = None
        if self._current and str(self._current.get("session_id") or self._current.get("session_dir") or "") == session_id:
            target_data = self._current
        else:
            for it in self.history_items:
                if str(it.get("session_id") or it.get("session_dir") or "") == session_id:
                    target_data = it
                    break

        if ok:
            self._ask_ai_errors.pop(session_id, None)
            hist = self._get_session_qa_history(target_data)
            # Only append assistant reply if matching user turn still exists (guard against mid-flight clear)
            if hist and hist[-1].get("role") == "user":
                now_hm = datetime.now().strftime("%H:%M")
                hist.append({"role": "assistant", "content": str(answer_md), "ts": now_hm})
                self._persist_session_qa_history(session_id, hist)
        else:
            self._ask_ai_errors[session_id] = str(answer_md)
            # Roll back unanswered trailing user turn so retries never leave consecutive user turns
            hist = self._get_session_qa_history(target_data)
            if hist and hist[-1].get("role") == "user" and (not pending_q or hist[-1].get("content") == pending_q):
                hist.pop()
                self._persist_session_qa_history(session_id, hist)

        if self._current and str(self._current.get("session_id") or self._current.get("session_dir") or "") == session_id:
            self._refresh_ask_drawer()

    def refresh_session_from_disk(self, session_id: str):
        """Refreshes background-updated media (MP4/PDF) & deferred translations for an open meeting in-place."""
        if not session_id:
            return
        fresh_list = load_history()
        fresh_item = next((d for d in fresh_list if str(d.get("session_id") or "") == session_id), None)
        if not fresh_item:
            return
        for idx, it in enumerate(self.history_items):
            if str(it.get("session_id") or "") == session_id:
                self.history_items[idx] = fresh_item
                break
        if not self._current or str(self._current.get("session_id") or "") != session_id:
            return
        self._current.update({
            k: fresh_item[k]
            for k in ("final_video_path", "slides_pdf_path", "transcripts", "minutes_md_path")
            if k in fresh_item
        })
        if hasattr(self, "audio_player"):
            self.audio_player.set_video_available(bool(self._resolve_session_video(self._current)))
        if hasattr(self, "btn_pdf"):
            pdf = self._current.get("slides_pdf_path")
            slides = self._current.get("slides") or []
            self.btn_pdf.setEnabled(bool(pdf and Path(str(pdf)).exists()) or bool(slides))
        # Refresh transcript cards in-place if new translations arrived
        groups = clean_transcripts(self._current.get("transcripts") or [])
        self._groups = groups
        for card in self._transcript_cards:
            for g in groups:
                if abs(float(g.get("start", -1.0) or -1.0) - card.start_sec) < 0.25:
                    tr_txt = str(g.get("translation") or "").strip()
                    if tr_txt and hasattr(card, "set_translation"):
                        card.set_translation(tr_txt)
                    break

    def _append_ask_answer_to_minutes(self, question: str, answer_md: str):
        if not self._current or not answer_md.strip():
            return
        en = is_english()
        cur_md, _ = load_meeting_minutes_content(self._current, auto_generate=False)
        base_md = (cur_md or "").rstrip()
        q_clean = (question or "").strip()
        heading = f"## {'AI Follow-up Note' if en else 'AI 追问补充'}"
        q_line = f"**Q:** {q_clean}\n\n" if q_clean else ""
        addition = f"\n\n---\n\n{heading}\n\n{q_line}{answer_md.strip()}\n"
        new_md = (base_md + addition) if base_md else addition.lstrip()
        if self._save_edited_minutes_markdown(self._current, new_md):
            self._rebuild_minutes_tab_inplace()
            self._show_toast("Appended to minutes" if en else "已追加到会议纪要")
        else:
            self._show_toast("Failed to append to minutes" if en else "追加到纪要失败")

    def _clear_ask_drawer_history(self):
        if not self._current:
            return
        sid = str(self._current.get("session_id") or self._current.get("session_dir") or "")
        if not sid or sid in self._ask_ai_pending:
            return
        en = is_english()
        confirmed, _ = self._confirm(
            "Clear Q&A History" if en else "清空追问记录",
            "Clear all saved AI Q&A messages for this meeting?" if en else "确定清空本场会议已保存的所有 AI 追问记录吗？",
        )
        if not confirmed:
            return
        self._ask_ai_errors.pop(sid, None)
        self._persist_session_qa_history(sid, [])
        self._refresh_ask_drawer()
        self._show_toast("Q&A history cleared" if en else "已清空本场追问记录")

    def _rebuild_minutes_tab_inplace(self):
        """Rebuilds only tab 0 (minutes page) without touching audio playback or active tab."""
        if not self._current or self.stack.count() < 1:
            return
        groups = clean_transcripts(self._current.get("transcripts") or [])
        slides = self._current.get("slides") or []
        cur_idx = self.stack.currentIndex()
        old_min = self.stack.widget(0)
        if old_min is not None:
            old_min.hide()
            self.stack.removeWidget(old_min)
            old_min.setParent(None)
            old_min.deleteLater()
        self.stack.insertWidget(0, self._build_minutes_page(self._current, groups, slides))
        self.stack.setCurrentIndex(cur_idx)
        self._refresh_meta_label(self._current)

    def _sync_sidebar_item_title(self, session_id: str, new_title: str):
        """Synchronizes a meeting's updated title into both history_items and its left sidebar row."""
        if not session_id or not new_title:
            return
        for h_item in self.history_items:
            if str(h_item.get("session_id") or "") == session_id:
                if not str(h_item.get("custom_title") or "").strip():
                    h_item["title"] = new_title
                break
        if hasattr(self, "list_widget"):
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                if it and str(it.data(Qt.ItemDataRole.UserRole) or "") == session_id:
                    w = self.list_widget.itemWidget(it)
                    if isinstance(w, _MeetingListItemWidget):
                        w.set_title(new_title)
                    break

    @Slot(str, str, str)
    def on_minutes_stream_chunk(self, session_id: str, stage: str, accumulated_md: str):
        """Live typewriter update inside the minutes document card while Stage 1 or template regen streams."""
        if not session_id:
            return
        self._active_stream_buffers[session_id] = accumulated_md
        if not self._current or str(self._current.get("session_id") or "") != session_id:
            return
        if getattr(self, "_minutes_editing", False):
            return
        # Update title live as soon as the first `# Heading` line completes
        if not str(self._current.get("custom_title") or "").strip():
            lines = accumulated_md.splitlines()
            if len(lines) >= 2 and lines[0].startswith("# "):
                from meeting_copilot.agent_bridge.antigravity_bridge import _clean_meeting_title
                live_t = _clean_meeting_title(lines[0][2:].strip(), 64)
                if live_t and live_t != self.lbl_title.text():
                    self._current["title"] = live_t
                    self.lbl_title.setText(live_t)
                    self.lbl_title.setToolTip(live_t)
                    self._sync_sidebar_item_title(session_id, live_t)
        if self._live_min_browser is not None and self._live_min_session_id == session_id:
            try:
                self._live_min_browser.setHtml(_md_to_html(accumulated_md + " ▍"))
                self._live_min_browser._sync_height()
            except RuntimeError:
                self._live_min_browser = None
                self._rebuild_minutes_tab_inplace()
        else:
            self._rebuild_minutes_tab_inplace()

    @Slot(str, str, str)
    def on_minutes_stage_changed(self, session_id: str, stage: str, template_id: str):
        """Handles two-stage lifecycle transitions: streaming_fast -> fast_ready -> streaming_full -> full_ready."""
        if not session_id:
            return
        en = is_english()
        if stage in ("full_ready", "empty", "error"):
            self._active_stream_stages.pop(session_id, None)
            self._active_stream_buffers.pop(session_id, None)
        else:
            self._active_stream_stages[session_id] = stage
            if stage == "fast_ready":
                self._active_stream_buffers.pop(session_id, None)

        if not self._current or str(self._current.get("session_id") or "") != session_id:
            return
        self._current["minutes_stage"] = stage
        if template_id:
            self._current["template_id"] = template_id

        if getattr(self, "_minutes_editing", False):
            if stage == "full_ready":
                self._show_toast(
                    "Full summary ready in background — exit edit mode to view."
                    if en else "完整版纪要已在后台生成完毕，退出编辑后即可查看"
                )
            return

        if stage == "streaming_fast":
            if self._live_min_tag is not None and self._live_min_session_id == session_id:
                try:
                    self._live_min_tag.setText(
                        "Streaming Fast Brief..." if en else "极速速览生成中..."
                    )
                except RuntimeError:
                    pass
            elif self._live_min_browser is None:
                self._rebuild_minutes_tab_inplace()
        elif stage in ("fast_ready", "streaming_full"):
            # Refresh cleanly to remove typing cursor & show "后台生成完整版中..."
            self._rebuild_minutes_tab_inplace()
            if hasattr(self, "btn_export"):
                self.btn_export.setEnabled(True)
            if hasattr(self, "btn_copy"):
                self.btn_copy.setEnabled(True)
        elif stage == "full_ready":
            p = self._ai_file(self._current)
            if p and p.exists():
                self._ai_mtime = p.stat().st_mtime
                self._ai_search_cache.pop(str(p), None)
                if not str(self._current.get("custom_title") or "").strip():
                    try:
                        from meeting_copilot.agent_bridge.antigravity_bridge import _clean_meeting_title
                        for ln in p.read_text(encoding="utf-8").splitlines():
                            if ln.startswith("# "):
                                fin_t = _clean_meeting_title(ln[2:].strip(), 64)
                                if fin_t:
                                    self._current["title"] = fin_t
                                    self.lbl_title.setText(fin_t)
                                    self.lbl_title.setToolTip(fin_t)
                                    self._sync_sidebar_item_title(session_id, fin_t)
                                break
                    except Exception:
                        pass
            self._rebuild_minutes_tab_inplace()
            if hasattr(self, "btn_export"):
                self.btn_export.setEnabled(True)
            if hasattr(self, "btn_copy"):
                self.btn_copy.setEnabled(True)
            self._show_toast("Full meeting summary ready" if en else "完整版会议纪要已就绪")

    def _request_agent_summary(self, hint: Optional[QLabel], template_id: Optional[str] = None):
        if not self._current:
            return
        from meeting_copilot.agent_bridge.antigravity_bridge import auto_generate_and_save_minutes
        from meeting_copilot.config import load_settings, save_settings

        sdir = Path(str(self._current.get("session_dir", "")))
        sid = str(self._current.get("session_id", ""))
        started = str(self._current.get("date", ""))
        dur = str(self._current.get("duration", ""))
        trans = self._current.get("transcripts") or []
        slides = self._current.get("slides") or []
        pdf = self._current.get("slides_pdf_path")
        tpl_id = str(template_id or self._current.get("template_id") or "general")

        # Persist user's chosen template as default for future meetings
        try:
            st_cfg = load_settings()
            if st_cfg.get("default_minutes_template") != tpl_id:
                st_cfg["default_minutes_template"] = tpl_id
                save_settings(st_cfg)
        except Exception:
            pass

        # Cancel any prior background Stage-2 generation for this session before starting fresh
        cancel_ev = begin_session_minutes_job(sid)
        self._current["template_id"] = tpl_id
        self._active_stream_stages[sid] = "streaming_fast"
        self._active_stream_buffers[sid] = ""
        if self._live_min_browser is None or self._live_min_session_id != sid:
            self._rebuild_minutes_tab_inplace()
        elif self._live_min_tag is not None:
            try:
                en_now = is_english()
                self._live_min_tag.setText(
                    "Generating with selected template..." if en_now else "正在按所选模板流式生成..."
                )
            except RuntimeError:
                pass

        if sdir.exists():
            lang_cur = get_language()

            def _safe_emit_stream(acc: str):
                try:
                    self._minutes_stream_sig.emit(sid, "full", acc)
                except RuntimeError:
                    cancel_ev.set()

            def _safe_emit_stage(st_val: str):
                try:
                    self._minutes_stage_sig.emit(sid, st_val, tpl_id)
                except RuntimeError:
                    pass

            def _run_gen():
                try:
                    res = auto_generate_and_save_minutes(
                        session_dir=sdir,
                        session_id=sid,
                        started_at=started,
                        duration_str=dur,
                        transcripts=trans,
                        slides=slides,
                        slides_pdf_path=pdf,
                        language=lang_cur,
                        template_id=tpl_id,
                        on_delta=_safe_emit_stream,
                        cancel_event=cancel_ev,
                    )
                    if not cancel_ev.is_set():
                        _safe_emit_stage("full_ready" if res else "error")
                except Exception as e:
                    print(f"[HistoryDialog] Template streaming regen error: {e}")
                    if not cancel_ev.is_set():
                        _safe_emit_stage("error")

            threading.Thread(target=_run_gen, daemon=True).start()

    def _on_toast_timeout(self):
        if self._current is not None:
            self._refresh_meta_label(self._current)

    def _copy_prompt(self, hint: Optional[QLabel]):
        if not self._current:
            return
        QApplication.clipboard().setText(build_agent_prompt(self._current))
        msg = "✓ 已复制，粘贴到 Antigravity 对话框发送，生成后这里会自动显示"
        if hint is not None:
            hint.setText(msg)
        else:
            self._show_toast("已复制提炼提示词")

    @Slot(str)
    def _show_toast(self, msg: str, timeout_ms: int = 3000):
        if hasattr(self, "_floating_toast"):
            self._floating_toast.show_message(msg, timeout_ms)

    def _sanitize_title_for_file(self, raw_title: Optional[str]) -> str:
        t = re.sub(r'[\\/*?:"<>|]', "", str(raw_title or "会议纪要")).strip()
        return t or "会议纪要"

    def _show_export_menu(self):
        if not self._current:
            return
        from meeting_copilot.ui.popup_menu import FlagshipPopupMenu

        menu = FlagshipPopupMenu(self, min_width=242)
        menu.add_item(tr("hist_export_md"), "file_md", self._export_markdown)
        menu.add_item(tr("hist_export_docx"), "file_doc", self._export_docx, variant="accent")
        menu.add_item(tr("hist_export_html"), "file_html", self._export_html)
        menu.add_item(tr("hist_export_txt"), "file_txt", self._export_txt)
        menu.add_item(tr("hist_export_pdf"), "file_pdf", self._export_pdf)
        menu.add_separator()
        menu.add_item(tr("hist_export_copy"), "copy", self._copy_minutes)
        menu.add_item(tr("hist_export_dir"), "folder", self._open_folder)
        self._active_popup_menu = menu
        menu.popup_at(self.btn_export.mapToGlobal(QPoint(0, self.btn_export.height() + 4)))

    def _export_docx(self):
        if not self._current:
            return
        cur = dict(self._current)
        title = self._sanitize_title_for_file(cur.get("title"))
        date_str = str(cur.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_{date_str}.docx" if date_str else f"{title}.docx"
        path, _ = QFileDialog.getSaveFileName(self, tr("hist_export_docx_dialog"), def_name, "Word (*.docx)")
        if not path:
            return

        min_content, _ = load_meeting_minutes_content(cur, auto_generate=False)
        content = min_content or ""
        if not content:
            p = cur.get("minutes_md_path")
            if p and Path(p).exists():
                try:
                    content = Path(p).read_text(encoding="utf-8")
                except Exception:
                    content = ""
        if not content:
            content = build_meeting_markdown(
                session_id=str(cur.get("session_id", "")),
                title=str(cur.get("title", "会议纪要")),
                started_at=str(cur.get("date", "")),
                ended_at=str(cur.get("date", "")),
                duration_str=str(cur.get("duration", "")),
                transcripts=cur.get("transcripts") or [],
                slides=cur.get("slides") or [],
            )

        out_p = Path(path)
        slides = list(cur.get("slides") or [])
        lang_cur = get_language()
        raw_title = str(cur.get("title") or "会议纪要")
        started_at = str(cur.get("date") or "")
        duration_str = str(cur.get("duration") or "")

        def _bg_export():
            try:
                from meeting_copilot.core.docx_generator import export_minutes_to_docx
                export_minutes_to_docx(
                    title=raw_title,
                    started_at=started_at,
                    duration_str=duration_str,
                    minutes_markdown=content,
                    slides=slides,
                    output_path=out_p,
                    language=lang_cur,
                )
                try:
                    self._bg_toast_requested.emit(f"{tr('hist_export_docx_ok')}：{out_p.name}")
                except RuntimeError:
                    pass
            except Exception as e:
                try:
                    self._bg_toast_requested.emit(f"{tr('hist_export_docx_fail')}: {str(e)[:40]}")
                except RuntimeError:
                    pass

        threading.Thread(target=_bg_export, daemon=True).start()

    def _export_markdown(self):
        if not self._current:
            return
        en = is_english()
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_{date_str}.md" if date_str else f"{title}.md"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Markdown Summary" if en else "导出 Markdown 纪要",
            def_name,
            "Markdown (*.md)",
        )
        if not path:
            return
        min_content, _ = load_meeting_minutes_content(self._current, auto_generate=False)
        content = min_content or ""
        if not content:
            p = self._current.get("minutes_md_path")
            if p and Path(p).exists():
                try:
                    content = Path(p).read_text(encoding="utf-8")
                except Exception:
                    content = ""
        if not content:
            d = self._current
            content = build_meeting_markdown(
                session_id=str(d.get("session_id", "")),
                title=str(d.get("title", "Meeting Summary" if en else "会议纪要")),
                started_at=str(d.get("date", "")),
                ended_at=str(d.get("date", "")),
                duration_str=str(d.get("duration", "0s" if en else "0秒")),
                transcripts=d.get("transcripts") or [],
                slides=d.get("slides") or [],
                slides_pdf_path=d.get("slides_pdf_path"),
            )
        try:
            Path(path).write_text(content, encoding="utf-8")
            self._show_toast(
                f"Exported Markdown: {Path(path).name}" if en else f"已导出 Markdown 至: {Path(path).name}"
            )
        except Exception as e:
            self._show_toast(f"Export failed: {e}" if en else f"导出失败: {e}")

    def _export_html(self):
        if not self._current:
            return
        en = is_english()
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_{date_str}.html" if date_str else f"{title}.html"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Standalone HTML Report" if en else "导出独立 HTML 会议报告",
            def_name,
            "HTML (*.html)" if en else "HTML 网页 (*.html)",
        )
        if not path:
            return
        try:
            html_doc = build_standalone_meeting_html(self._current)
            Path(path).write_text(html_doc, encoding="utf-8")
            self._show_toast(
                f"Exported HTML report: {Path(path).name}" if en else f"已导出 HTML 报告至: {Path(path).name}"
            )
        except Exception as e:
            self._show_toast(f"Export failed: {e}" if en else f"导出失败: {e}")

    def _export_txt(self):
        if not self._current:
            return
        en = is_english()
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        suffix = "Transcript" if en else "逐字稿"
        def_name = f"{title}_{suffix}_{date_str}.txt" if date_str else f"{title}_{suffix}.txt"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Plain Text Transcript" if en else "导出纯文本逐字稿",
            def_name,
            "Text Document (*.txt)" if en else "文本文档 (*.txt)",
        )
        if not path:
            return
        spk_cnt = len(set(s.get("speaker", "") for s in self._current.get("transcripts", []) if s.get("speaker")))
        if en:
            lines = [
                f"Title: {self._current.get('title', 'Meeting Summary')}",
                f"Date: {self._current.get('date', '')}",
                f"Duration: {fmt_duration_i18n(str(self._current.get('duration', '')))}",
                f"Speakers: {spk_cnt}",
                f"Slides: {self._current.get('slides_count', 0)}",
                "=" * 60,
                "",
                "[Transcript]",
                "",
            ]
        else:
            lines = [
                f"会议标题: {self._current.get('title', '会议纪要')}",
                f"会议时间: {self._current.get('date', '')}",
                f"会议时长: {self._current.get('duration', '')}",
                f"识别发言人: {spk_cnt} 人",
                f"板书数量: {self._current.get('slides_count', 0)} 页",
                "=" * 60,
                "",
                "【逐字稿发言记录】",
                "",
            ]
        trans = clean_transcripts(self._current.get("transcripts") or [])
        if trans:
            for s in trans:
                st = fmt_ts(float(s.get("start", 0)))
                sp = display_speaker_name(str(s.get("speaker") or "发言人 1"))
                tx = s.get("text", "")
                lines.append(f"[{st}] {sp}: {tx}" if en else f"[{st}] {sp}：{tx}")
                tr_txt = s.get("translation", "")
                if tr_txt:
                    lines.append(f"       (EN) {tr_txt}" if en else f"       (译文) {tr_txt}")
                lines.append("")
        else:
            lines.append("(No speech detected in this meeting)" if en else "（本场会议未检测到有效语音发言）")
        try:
            Path(path).write_text("\n".join(lines), encoding="utf-8")
            self._show_toast(
                f"Exported transcript: {Path(path).name}" if en else f"已导出纯文本逐字稿至: {Path(path).name}"
            )
        except Exception as e:
            self._show_toast(f"Export failed: {e}" if en else f"导出失败: {e}")

    def _export_pdf(self):
        if not self._current:
            return
        en = is_english()
        pdf_path = self._current.get("slides_pdf_path")
        if not pdf_path or not Path(str(pdf_path)).exists():
            slides = self._current.get("slides") or []
            if not slides:
                self._show_toast(
                    "No slides or whiteboards captured for PDF export"
                    if en else
                    "本场会议暂无板书/白板截图，无法生成 PDF"
                )
                return
            sdir = self._current.get("session_dir")
            if sdir and Path(sdir).exists():
                new_pdf = Path(sdir) / "slides_and_whiteboards.pdf"
                try:
                    generate_slides_pdf(slides, new_pdf, self._current.get("title", "Meeting Slides" if en else "会议板书"))
                    pdf_path = str(new_pdf)
                    self._current["slides_pdf_path"] = pdf_path
                except Exception as e:
                    self._show_toast(f"Failed to generate PDF: {e}" if en else f"生成 PDF 失败: {e}")
                    return
        title = self._sanitize_title_for_file(self._current.get("title"))
        def_name = f"{title}_Slides.pdf" if en else f"{title}_板书汇编.pdf"
        target, _ = QFileDialog.getSaveFileName(
            self,
            "Save Slides PDF" if en else "另存板书 PDF",
            def_name,
            "PDF Document (*.pdf)" if en else "PDF 文档 (*.pdf)",
        )
        if target and pdf_path and Path(pdf_path).exists():
            try:
                shutil.copy2(str(pdf_path), str(target))
                self._show_toast(
                    f"Saved PDF: {Path(target).name}" if en else f"已另存 PDF 至: {Path(target).name}"
                )
            except Exception as e:
                self._show_toast(f"Save failed: {e}" if en else f"另存失败: {e}")

    def _copy_minutes(self):
        if not self._current:
            return
        cur_tab = self.stack.currentIndex() if hasattr(self, "stack") else 0
        text_to_copy = ""
        if cur_tab == 1:
            groups = clean_transcripts(self._current.get("transcripts") or [])
            lines = []
            for g in groups:
                spk = display_speaker_name(str(g.get("speaker", "发言人 1")))
                ts = fmt_ts(float(g.get("start", 0) or 0))
                txt = str(g.get("text", "") or "").strip()
                if txt:
                    lines.append(f"[{ts}] {spk}: {txt}")
            text_to_copy = "\n".join(lines)
        elif cur_tab == 2:
            slides = self._current.get("slides") or []
            lines = []
            for idx_s, sl in enumerate(slides, 1):
                ocr = str(sl.get("ocr_text", "") or "").strip()
                if ocr:
                    lines.append(f"--- Slide {sl.get('slide_index', idx_s)} ---\n{ocr}")
            text_to_copy = "\n\n".join(lines)
        else:
            md, _ = load_meeting_minutes_content(self._current, auto_generate=False)
            if not md:
                p = self._current.get("minutes_md_path")
                md = Path(p).read_text(encoding="utf-8") if p and Path(p).exists() else ""
            text_to_copy = md or ""
        QApplication.clipboard().setText(text_to_copy)
        self.btn_copy.setText("Copied ✓" if is_english() else "已复制 ✓")
        self._copy_min_timer.start(1600)

    def _open_pdf(self):
        if self._current:
            self._open_path(self._current.get("slides_pdf_path"))

    def _open_folder(self, data: Optional[Dict] = None):
        data = data if isinstance(data, dict) else self._current
        folder = data.get("session_dir") if data else None
        if not folder or not Path(str(folder)).exists():
            sid = data.get("session_id") if data else None
            if sid:
                from meeting_copilot.config import RECORDINGS_DIR
                cand = RECORDINGS_DIR / str(sid)
                if cand.exists():
                    folder = str(cand)
        if folder and Path(folder).exists():
            subprocess.Popen(["explorer", str(Path(folder).resolve())])

    @staticmethod
    def _open_path(p):
        if p and Path(str(p)).exists():
            os.startfile(str(Path(str(p)).resolve()))

    def _confirm(self, title: str, text: str, show_disk_option: bool = False) -> Tuple[bool, bool]:
        dlg = _AppleConfirmDialog(
            self, title, text, confirm_text=tr("confirm_delete"), danger=True, show_disk_option=show_disk_option
        )
        ok = (dlg.exec() == QDialog.DialogCode.Accepted)
        del_disk = dlg.delete_from_disk() if ok else False
        return ok, del_disk

    def _delete_session_disk_files(self, data: Dict) -> bool:
        """Permanently purges recording folder inside RECORDINGS_DIR only (path-traversal guarded)."""
        if not data:
            return False
        import shutil
        from meeting_copilot.config import RECORDINGS_DIR, is_path_within_recordings
        sid = str(data.get("session_id") or "").strip()
        sdir = data.get("session_dir")
        deleted = False
        paths_to_clean = []
        if sid:
            cand = RECORDINGS_DIR / sid
            if cand.exists() and is_path_within_recordings(cand):
                paths_to_clean.append(cand.resolve())
        if sdir:
            p_sdir = Path(str(sdir))
            if p_sdir.exists() and is_path_within_recordings(p_sdir):
                res_sdir = p_sdir.resolve()
                if res_sdir not in paths_to_clean:
                    paths_to_clean.append(res_sdir)
        for p in paths_to_clean:
            if not is_path_within_recordings(p):
                print(f"[MeetingSense] Refused unsafe disk purge outside recordings dir: {p}")
                continue
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                    deleted = True
                elif p.is_file():
                    p.unlink(missing_ok=True)
                    deleted = True
            except Exception as e:
                print(f"[MeetingSense] Disk purge error for {p}: {e}")
        return deleted

    def _save_history(self):
        save_history(self.history_items)

    def _clear_history(self):
        if not self.history_items:
            return
        en = is_english()
        confirmed, del_disk = self._confirm(
            tr("hist_clear_title"),
            tr("hist_clear_msg"),
            show_disk_option=True,
        )
        if confirmed:
            self.audio_player.stop_playback()
            if del_disk:
                for item in list(self.history_items):
                    self._delete_session_disk_files(item)
            sids = {str(d.get("session_id")) for d in self.history_items if d.get("session_id")}
            self.history_items = []
            if sids:
                remove_history_items(sids)
            else:
                self._save_history()
            self._current = None
            self._load_list()
            if del_disk:
                self._show_toast(
                    "Cleared list and permanently deleted all disk files"
                    if en else
                    "已清空列表并彻底删除全部磁盘文件"
                )
            else:
                self._show_toast("Meeting list cleared" if en else "已清空会议列表")

    def _toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    # ---------------------------------------------------------- window chrome
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 60:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if e.buttons() == Qt.MouseButton.LeftButton and not self._drag_pos.isNull() and not self.isMaximized():
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()

    def enterEvent(self, e):
        super().enterEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.show()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        for b in getattr(self, "_hover_btns", ()):
            b.hide()

    def mouseReleaseEvent(self, e):
        self._drag_pos = QPoint()

    def mouseDoubleClickEvent(self, e):
        if e.position().y() <= 60:
            self._toggle_max()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_fade_overlays()
        if hasattr(self, "_floating_toast") and self._floating_toast.isVisible():
            x = SIDEBAR_W + max(20, (self.width() - SIDEBAR_W - self._floating_toast.width()) // 2)
            y = max(40, self.height() - 116)
            self._floating_toast.move(x, y)


    # ---------------------------------------------------------- P0 Navigation & Voiceprint Library
    def _on_start_recording_clicked(self):
        if callable(getattr(self, "_on_start_recording_cb", None)):
            self._on_start_recording_cb()
        else:
            try:
                from meeting_copilot.ui.start_dialog import StartRecordingDialog
                dlg = StartRecordingDialog(parent=self)
                dlg.exec()
            except Exception as e:
                self._show_toast(
                    f"Failed to start recording: {e}" if is_english() else f"启动录制失败: {e}"
                )

    def _make_import_icon(self):
        return make_menu_icon("upload", C.ink_secondary, size=14, pad_right=4)

    def _sync_seg_button_widths(self):
        from PySide6.QtGui import QFontMetrics
        bold_font = QFont(self.font())
        bold_font.setPixelSize(12)
        bold_font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(bold_font)
        for b in self.seg_buttons:
            w = max(88, fm.horizontalAdvance(b.text()) + 36)
            b.setMinimumWidth(w)
            b.updateGeometry()

    def _set_sidebar_meetings_active_style(self, active: bool):
        if active:
            self.list_widget.setStyleSheet(
                "QListWidget{background:transparent; border:none; outline:none; padding-right:6px;}"
                f"QListWidget::item{{border:none; border-radius:{R.sm}px; margin:2px 2px 2px 4px; padding:0; background:transparent;}}"
                f"QListWidget::item:hover:!selected{{background:rgba(0, 0, 0, 0.04);}}"
                f"QListWidget::item:selected{{background:{C.bg_surface}; border-radius:{R.sm}px;}}"
                "QScrollBar:vertical{background:transparent; width:5px; margin-right:2px;}"
                f"QScrollBar::handle:vertical{{background:{C.line_strong}; border-radius:2.5px;}}"
                "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
            )
            cur = self.list_widget.currentItem()
            if cur is not None:
                w = self.list_widget.itemWidget(cur)
                if isinstance(w, _MeetingListItemWidget):
                    w.set_selected(True)
        else:
            # Visually deactivate meetings list highlight when viewing Voiceprints so only one nav context is active
            self.list_widget.setStyleSheet(
                "QListWidget{background:transparent; border:none; outline:none; padding-right:6px;}"
                f"QListWidget::item{{border:none; border-radius:{R.sm}px; margin:2px 2px 2px 4px; padding:0; background:transparent;}}"
                f"QListWidget::item:hover{{background:rgba(0, 0, 0, 0.04);}}"
                "QScrollBar:vertical{background:transparent; width:5px; margin-right:2px;}"
                f"QScrollBar::handle:vertical{{background:{C.line_strong}; border-radius:2.5px;}}"
                "QScrollBar::add-line, QScrollBar::sub-line{height:0;}"
            )
            for i in range(self.list_widget.count()):
                w = self.list_widget.itemWidget(self.list_widget.item(i))
                if isinstance(w, _MeetingListItemWidget):
                    w.set_selected(False)

    def _on_nav_switched(self, nav_id: int):
        if nav_id == 0:
            # Switch back to meetings
            if hasattr(self, "btn_nav_meetings"):
                self.btn_nav_meetings.setChecked(True)
            self._set_sidebar_meetings_active_style(True)
            n = len(self.history_items)
            self.content_stack.setCurrentIndex(0 if n > 0 else 1)
        else:
            # Switch to global team voiceprint library
            if hasattr(self, "btn_nav_speakers"):
                self.btn_nav_speakers.setChecked(True)
            self._set_sidebar_meetings_active_style(False)
            self._refresh_global_speakers()
            self.content_stack.setCurrentIndex(2)

    def _toggle_ui_language(self):
        new_lang = "en" if get_language() == "zh" else "zh"
        set_language(new_lang, persist=True, notify=True)

    def _on_external_lang_changed(self, _lang: str):
        QTimer.singleShot(0, self.refresh_language)

    def refresh_language(self):
        self.setWindowTitle(tr("hist_win_title"))
        self.btn_record_new.setText(tr("hist_btn_record"))
        self.btn_import_media.setText(tr("hist_btn_import"))
        self.btn_nav_meetings.setText(tr("hist_nav_meetings"))
        self.btn_nav_speakers.setText(tr("hist_nav_speakers"))
        self.search_input.setPlaceholderText(tr("hist_search_ph"))
        self.btn_clear.setText(tr("hist_clear_all"))
        if hasattr(self, "btn_sys_tools"):
            self.btn_sys_tools.setText("Settings" if is_english() else "设置")
            self.btn_sys_tools.setToolTip("Settings, Offline Mode, Storage Cleanup & Logs" if is_english() else "设置、纯离线模式、空间清理与诊断日志")
        self.btn_lang_switch.setText(tr("lang_toggle_btn"))
        self.btn_lang_switch.setToolTip(tr("lang_toggle_tip"))
        self.btn_export.setText(tr("hist_export").replace("▾", "").replace("⌄", "").replace(" v", "").strip())
        self.btn_copy.setText(tr("hist_copy_min"))
        if hasattr(self, "btn_ask_drawer"):
            self.btn_ask_drawer.setText("Ask AI" if is_english() else "AI 追问")
            self.btn_ask_drawer.setToolTip(
                "Open local AI Q&A drawer beside the meeting" if is_english() else "展开右侧本地 AI 追问抽屉（可对照纪要/逐字稿连续追问）"
            )
            self._refresh_ask_drawer_labels()
            self._refresh_ask_drawer()
        if hasattr(self, "lbl_speakers_title"):
            self.lbl_speakers_title.setText(tr("hist_speakers_title"))
            self.lbl_speakers_sub.setText(tr("hist_speakers_sub"))
            self.btn_speakers_add.setText(tr("hist_speakers_add"))
        if hasattr(self, "audio_player"):
            self.audio_player.refresh_language()
        cur_sid = str(self._current.get("session_id") or "") if self._current else None
        was_speakers = (self.content_stack.currentIndex() == 2)
        self._load_list(cur_sid)
        if was_speakers:
            self.btn_nav_speakers.setChecked(True)
            self._set_sidebar_meetings_active_style(False)
            self._refresh_global_speakers()
            self.content_stack.setCurrentIndex(2)
        self.update()

    def _build_global_speakers_page(self) -> QWidget:
        container = QWidget()
        container.setAutoFillBackground(False)
        cl = QVBoxLayout(container)
        cl.setContentsMargins(36, 16, 36, 24)
        cl.setSpacing(16)

        # Header
        head = QHBoxLayout()
        head.setSpacing(12)
        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        self.lbl_speakers_title = _label(tr("hist_speakers_title"), 20, C_TEXT, 700)
        self.lbl_speakers_sub = _label(tr("hist_speakers_sub"), 12.5, C_SUB, wrap=False)
        self.lbl_speakers_sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_speakers_sub.setFixedHeight(20)
        self.lbl_speakers_sub.setMinimumWidth(0)
        info_col.addWidget(self.lbl_speakers_title)
        info_col.addWidget(self.lbl_speakers_sub)
        head.addLayout(info_col, 1)

        self.btn_speakers_mic = QPushButton("Record Mic" if is_english() else "麦克风直录")
        self.btn_speakers_mic.setFixedHeight(34)
        self.btn_speakers_mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_speakers_mic.setIcon(make_menu_icon("record", C.ink_primary, size=14, pad_right=4))
        self.btn_speakers_mic.setIconSize(QSize(18, 14))
        self.btn_speakers_mic.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:8px;"
            f" font-family:{FONT}; font-size:12.5px; font-weight:500; padding:0 14px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.ink_tertiary};}}"
        )
        self.btn_speakers_mic.clicked.connect(self._prompt_record_speaker_mic)
        head.addWidget(self.btn_speakers_mic)

        self.btn_speakers_add = QPushButton(tr("hist_speakers_add"))
        self.btn_speakers_add.setFixedHeight(34)
        self.btn_speakers_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_speakers_add.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:8px;"
            f" font-family:{FONT}; font-size:12.5px; font-weight:600; padding:0 14px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_speakers_add.clicked.connect(self._prompt_add_speaker_manual)
        head.addWidget(self.btn_speakers_add)
        cl.addLayout(head)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{C_SEP};")
        cl.addWidget(sep)

        self.global_speakers_scroll_host = QWidget()
        self.global_speakers_scroll_host.setAutoFillBackground(False)
        self.global_speakers_layout = QVBoxLayout(self.global_speakers_scroll_host)
        self.global_speakers_layout.setContentsMargins(0, 8, 0, 16)
        self.global_speakers_layout.setSpacing(12)

        scroll = _scroll(self.global_speakers_scroll_host)
        cl.addWidget(scroll, 1)
        return container

    def _refresh_global_speakers(self):
        if not hasattr(self, "global_speakers_layout"):
            return
        # Clear existing cleanly (hide + detach immediately to prevent ghosting/overlap on language switch)
        while self.global_speakers_layout.count():
            item = self.global_speakers_layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if hasattr(self, "btn_speakers_mic"):
            self.btn_speakers_mic.setText("Record Mic" if is_english() else "麦克风直录")
        from meeting_copilot.core.speaker_matcher import SpeakerMatcher
        from meeting_copilot.config import SPEAKERS_FILE
        sm = SpeakerMatcher(SPEAKERS_FILE, lazy_model=True)
        enrolled_list = sm.list_enrolled_speakers()

        sec_title = _label(tr("hist_speakers_count", n=len(enrolled_list)), 13.5, C_TEXT, 600)
        self.global_speakers_layout.addWidget(sec_title)

        # Show top action buttons ONLY when speakers exist so empty state has a single clear primary CTA
        has_enrolled = bool(enrolled_list)
        if hasattr(self, "btn_speakers_mic"):
            self.btn_speakers_mic.setVisible(has_enrolled)
        if hasattr(self, "btn_speakers_add"):
            self.btn_speakers_add.setVisible(has_enrolled)

        if not enrolled_list:
            en_sp = is_english()
            empty_frame = QFrame()
            empty_frame.setObjectName("speakers_empty_card")
            empty_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            empty_frame.setMinimumHeight(280)
            empty_frame.setStyleSheet(
                f"QFrame#speakers_empty_card{{background:#F8FAFC; border:1px solid {C.line_subtle}; border-radius:{R.lg}px;}}"
            )
            el = QVBoxLayout(empty_frame)
            el.setContentsMargins(40, 48, 40, 56)
            el.setSpacing(12)
            el.setAlignment(Qt.AlignmentFlag.AlignCenter)

            # Layered soft cobalt halo behind waveform emblem
            halo = QFrame()
            halo.setFixedSize(92, 92)
            halo.setStyleSheet("QFrame{background:#EFF6FF; border:1px solid #DBEAFE; border-radius:46px;}")
            hl_c = QVBoxLayout(halo)
            hl_c.setContentsMargins(0, 0, 0, 0)
            hl_c.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl_c.addWidget(_AppleIllustration("waveform", size=60))
            el.addWidget(halo, 0, Qt.AlignmentFlag.AlignHCenter)

            el.addSpacing(4)
            e_title = _label(tr("hist_speakers_empty_title"), 16.5, C_TEXT, 700)
            e_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(e_title, 0, Qt.AlignmentFlag.AlignHCenter)

            e_desc = _label(tr("hist_speakers_empty_desc"), 13, C_SUB, wrap=True)
            e_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            e_desc.setFixedWidth(440)
            e_desc.setStyleSheet(e_desc.styleSheet() + " line-height: 165%;")
            el.addWidget(e_desc, 0, Qt.AlignmentFlag.AlignHCenter)

            # Minimal 3-step onboarding hint strip
            steps_txt = (
                "1. Record 6s voice  ·  2. Bind face photo  ·  3. Auto-label in every meeting"
                if en_sp else
                "1. 录制 6 秒人声  ·  2. 绑定成员头像  ·  3. 后续会议自动精准分人"
            )
            steps_lbl = _label(steps_txt, 12, C_TER, 500)
            steps_lbl.setStyleSheet(
                f"background:{C.bg_surface}; color:{C_SUB}; border:1px solid {C.line_subtle};"
                f" border-radius:14px; padding:5px 16px; font-family:{FONT}; font-size:12px;"
            )
            el.addSpacing(2)
            el.addWidget(steps_lbl, 0, Qt.AlignmentFlag.AlignHCenter)

            el.addSpacing(10)
            cta_row = QHBoxLayout()
            cta_row.setSpacing(10)
            cta_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

            btn_empty_mic = QPushButton("Record via Microphone" if en_sp else "麦克风直录声纹")
            btn_empty_mic.setIcon(make_menu_icon("record", "#FFFFFF", size=14, pad_right=4))
            btn_empty_mic.setIconSize(QSize(18, 14))
            btn_empty_mic.setFixedHeight(36)
            btn_empty_mic.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_empty_mic.setStyleSheet(
                f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:8px;"
                f" font-family:{FONT}; font-size:13px; font-weight:600; padding:0 18px;}}"
                f"QPushButton:hover{{background:{C.accent_hover};}}"
            )
            btn_empty_mic.clicked.connect(self._prompt_record_speaker_mic)
            cta_row.addWidget(btn_empty_mic)

            btn_empty_add = QPushButton("Import Audio && Photo" if en_sp else "手动导入音频与照片")
            btn_empty_add.setIcon(make_menu_icon("user_plus", C.ink_secondary, size=14, pad_right=4))
            btn_empty_add.setIconSize(QSize(18, 14))
            btn_empty_add.setFixedHeight(36)
            btn_empty_add.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_empty_add.setStyleSheet(
                f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:8px;"
                f" font-family:{FONT}; font-size:13px; font-weight:500; padding:0 16px;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; border-color:{C.ink_tertiary};}}"
            )
            btn_empty_add.clicked.connect(self._prompt_add_speaker_manual)
            cta_row.addWidget(btn_empty_add)

            el.addLayout(cta_row)
            self.global_speakers_layout.addWidget(empty_frame, 1)
        else:
            for spk in enrolled_list:
                card = self._create_speaker_library_card(spk, sm)
                self.global_speakers_layout.addWidget(card)
            self.global_speakers_layout.addStretch()

    def _open_about_and_tools(self):
        try:
            from meeting_copilot.ui.oem_dialogs import AboutAndToolsDialog
            AboutAndToolsDialog(self).exec()
        except Exception as e:
            self._show_toast(
                f"Failed to open settings: {e}" if is_english() else f"打开设置失败: {e}"
            )

    def _prompt_record_speaker_mic(self):
        from meeting_copilot.ui.oem_dialogs import MicVoiceprintEnrollDialog
        dlg = MicVoiceprintEnrollDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.enrolled_name:
            self._refresh_global_speakers()
            en = is_english()
            self._show_toast(
                f"✓ Enrolled '{dlg.enrolled_name}' via microphone"
                if en else
                f"✓ 已通过麦克风成功录入「{dlg.enrolled_name}」声纹"
            )

    @staticmethod
    def _extract_slides_from_video_file(
        video_path: Path,
        slides_dir: Path,
        cancel_event: threading.Event,
        sample_interval_sec: float = 6.0,
        max_slides: int = 25,
    ) -> List[Dict]:
        """Extracts deduplicated PPT/whiteboard slides from an imported video file using NPU OCR + ROI crop."""
        slides_out: List[Dict] = []
        try:
            import cv2
            from meeting_copilot.core.visual_extractor import (
                AsyncVisionAnalyzer,
                compute_effective_text_roi,
                crop_and_dewarp_slide_region,
                cv2_imwrite_unicode,
            )
            cap = cv2.VideoCapture(str(video_path))
            if not cap.isOpened():
                return []
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if fps <= 0.1 or total_frames <= 0:
                    return []
                slides_dir.mkdir(parents=True, exist_ok=True)
                va = AsyncVisionAnalyzer(slides_dir=slides_dir, avatars_dir=slides_dir.parent / "avatars")
                va._ensure_ocr()
                step_frames = max(1, int(round(fps * sample_interval_sec)))
                last_texts: List[str] = []
                idx_frame = 0
                while idx_frame < total_frames and len(slides_out) < max_slides and not cancel_event.is_set():
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx_frame)
                    ok, frame = cap.read()
                    ts_sec = round(idx_frame / fps, 1)
                    idx_frame += step_frames
                    if not ok or frame is None:
                        continue
                    txt, _, boxes = va._extract_text_and_boxes_robust(frame, is_camera=False, fast_mode=True)
                    if not boxes or len(txt.strip()) < 15:
                        continue
                    roi = compute_effective_text_roi(frame, boxes, enable_dewarp=False, auto_mode=True)
                    if not va._is_valid_auto_slide_roi(roi, is_camera=False):
                        continue
                    if any(va._text_similarity(txt, prev_t) >= 0.72 for prev_t in last_texts[-5:]):
                        continue
                    sl_idx = len(slides_out) + 1
                    sl_path = slides_dir / f"slide_{sl_idx:03d}_{int(ts_sec)}s.jpg"
                    if cv2_imwrite_unicode(sl_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 92]):
                        slides_out.append({
                            "slide_index": sl_idx,
                            "timestamp_sec": ts_sec,
                            "image_path": str(sl_path.resolve()),
                            "ocr_text": txt,
                        })
                        last_texts.append(txt)
            finally:
                cap.release()
        except Exception as e:
            print(f"[HistoryDialog] Imported video slide extraction skipped: {e}")
        return slides_out

    @Slot(int, str)
    def _on_import_progress(self, pct: int, label: str):
        dlg = getattr(self, "_import_progress_dlg", None)
        if dlg is None:
            return
        if pct < 0 or pct >= 100:
            try:
                dlg.close()
            except Exception:
                pass
            self._import_progress_dlg = None
            return
        try:
            dlg.setLabelText(label)
            dlg.setValue(max(0, min(99, int(pct))))
        except RuntimeError:
            self._import_progress_dlg = None

    # ---------------------------------------------------------- P0 Media File Import Pipeline
    def _import_media_file(self):
        en = is_english()
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Audio/Video as Meeting" if en else "选择音视频文件导入为会议",
            "",
            (
                "Media Files (*.mp3 *.wav *.m4a *.aac *.flac *.mp4 *.mkv *.mov *.avi);;All Files (*.*)"
                if en else
                "音视频文件 (*.mp3 *.wav *.m4a *.aac *.flac *.mp4 *.mkv *.mov *.avi);;全部文件 (*.*)"
            ),
        )
        if not file_path:
            return
        p = Path(file_path)
        if not p.is_file():
            return

        from datetime import datetime
        import shutil, json, subprocess
        from meeting_copilot.config import RECORDINGS_DIR, add_history_entry, is_path_within_recordings

        cur_lang = get_language()
        is_en_lang = cur_lang.startswith("en")
        now_dt = datetime.now()
        sid = f"meeting_{now_dt.strftime('%Y%m%d_%H%M%S')}"
        sdir = RECORDINGS_DIR / sid
        sdir.mkdir(parents=True, exist_ok=True)
        target_wav = sdir / "raw_audio.wav"
        ffmpeg_bin = get_ffmpeg_path()
        no_win = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

        cancel_ev = threading.Event()
        prog = WinProgressDialog(
            self,
            title="Importing Meeting Media" if is_en_lang else "正在导入会议音视频",
            label_text="Converting audio track..." if is_en_lang else "正在提取并转换音轨...",
            cancel_text="Cancel" if is_en_lang else "取消",
        )
        prog.setWindowModality(Qt.WindowModality.NonModal)
        prog.setValue(5)
        prog.canceled.connect(cancel_ev.set)
        prog.show()
        self._import_progress_dlg = prog

        def _bg_import():
            history_saved = False
            try:
                import wave
                # 1. Convert to 16kHz mono WAV via LGPL ffmpeg (CREATE_NO_WINDOW — zero black console flash)
                cmd = [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", str(p),
                    "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
                    str(target_wav),
                ]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, creationflags=no_win)
                if cancel_ev.is_set():
                    if is_path_within_recordings(sdir):
                        shutil.rmtree(sdir, ignore_errors=True)
                    self._bg_import_progress.emit(-1, "")
                    self._bg_toast_requested.emit("Import canceled" if is_en_lang else "已取消导入")
                    return

                self._bg_import_progress.emit(25, "Copying video & extracting slides..." if is_en_lang else "正在复制录像并提取 PPT 画面...")

                dur_sec = 0.0
                try:
                    with wave.open(str(target_wav), "rb") as wf:
                        fr = wf.getframerate() or 16000
                        dur_sec = wf.getnframes() / float(fr)
                except Exception:
                    pass
                dur_str = fmt_ts(dur_sec)

                is_video = p.suffix.lower() in (".mp4", ".mkv", ".mov", ".avi")
                slides_list: List[Dict] = []
                saved_video_path = None
                if is_video:
                    dst_vid = sdir / "meeting.mp4"
                    shutil.copy2(p, dst_vid)
                    saved_video_path = str(dst_vid.resolve())
                    slides_list = self._extract_slides_from_video_file(dst_vid, sdir / "slides", cancel_ev)

                if cancel_ev.is_set():
                    if is_path_within_recordings(sdir):
                        shutil.rmtree(sdir, ignore_errors=True)
                    self._bg_import_progress.emit(-1, "")
                    self._bg_toast_requested.emit("Import canceled" if is_en_lang else "已取消导入")
                    return

                self._bg_import_progress.emit(55, "Transcribing & identifying speakers..." if is_en_lang else "正在语音转写与发言人识别...")

                init_item = {
                    "session_id": sid,
                    "title": p.stem,
                    "date": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "duration": dur_str,
                    "duration_sec": dur_sec,
                    "slides_count": len(slides_list),
                    "session_dir": str(sdir.resolve()),
                    "raw_audio_path": str(target_wav.resolve()),
                    "final_video_path": saved_video_path,
                    "transcripts": [],
                    "slides": slides_list,
                    "bookmarks": [],
                }

                # 2. Silero-VAD + ASR + Speaker Diarization via unified pipeline (honoring current UI language)
                from meeting_copilot.core.asr_engine import refine_full_session_transcripts
                from meeting_copilot.core.speaker_matcher import SpeakerMatcher
                from meeting_copilot.config import SPEAKERS_FILE

                sm = SpeakerMatcher(SPEAKERS_FILE)
                try:
                    raw_segments = refine_full_session_transcripts(
                        target_wav,
                        speaker_matcher=sm,
                        slides=slides_list,
                        language=cur_lang,
                    ) or []
                except TypeError:
                    raw_segments = refine_full_session_transcripts(
                        target_wav,
                        speaker_matcher=sm,
                        slides=slides_list,
                    ) or []

                if cancel_ev.is_set():
                    if is_path_within_recordings(sdir):
                        shutil.rmtree(sdir, ignore_errors=True)
                    self._bg_import_progress.emit(-1, "")
                    self._bg_toast_requested.emit("Import canceled" if is_en_lang else "已取消导入")
                    return

                init_item["transcripts"] = raw_segments

                # Atomic metadata & history save
                (sdir / "metadata.json").write_text(json.dumps(init_item, ensure_ascii=False, indent=2), encoding="utf-8")
                add_history_entry(init_item)
                history_saved = True

                try:
                    self._bg_import_progress.emit(82, "Generating AI meeting minutes..." if is_en_lang else "正在生成智能会议纪要...")
                except RuntimeError:
                    pass

                # 4. Generate AI minutes in the exact active UI language
                try:
                    from meeting_copilot.agent_bridge.antigravity_bridge import auto_generate_and_save_minutes
                    auto_generate_and_save_minutes(
                        session_dir=sdir,
                        session_id=sid,
                        started_at=init_item["date"],
                        duration_str=dur_str,
                        transcripts=raw_segments,
                        slides=slides_list,
                        language=cur_lang,
                    )
                except Exception:
                    pass

                try:
                    self._bg_import_progress.emit(100, "")
                    self._bg_import_completed.emit(sid)
                except RuntimeError:
                    pass
            except Exception as e:
                import traceback
                traceback.print_exc()
                if not history_saved and is_path_within_recordings(sdir):
                    shutil.rmtree(sdir, ignore_errors=True)
                try:
                    self._bg_import_progress.emit(-1, "")
                    self._bg_toast_requested.emit(
                        f"Import failed: {str(e)[:40]}" if is_en_lang else f"导入失败: {str(e)[:30]}"
                    )
                except RuntimeError:
                    pass

        threading.Thread(target=_bg_import, daemon=True, name="MediaImport").start()

    @Slot(str)
    def _on_import_completed(self, sid: str):
        self.history_items = load_history()
        self._load_list(focus_session_id=sid)
        self._show_toast(
            "✓ Media imported & transcribed!" if is_english() else "✓ 会议音视频导入并转写成功！"
        )

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        rad = 0.0 if self.isMaximized() else RADIUS
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.setClipPath(path)
        p.fillRect(self.rect(), C_CANVAS)
        p.fillRect(QRectF(0, 0, SIDEBAR_W, self.height()), C_SIDEBAR)
        p.setPen(QPen(QColor(C.line_subtle), 1))
        p.drawLine(SIDEBAR_W, 0, SIDEBAR_W, self.height())
        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(15, 23, 42, 28), 1.0))
        p.drawRoundedRect(r, rad, rad)
