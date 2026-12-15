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
from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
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
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from meeting_copilot.agent_bridge.antigravity_bridge import (
    ai_minutes_path,
    build_agent_prompt,
    build_meeting_markdown,
    build_standalone_meeting_html,
    clean_transcripts,
    derive_meeting_title,
    fmt_ts,
    get_minutes_template_options,
    has_meaningful_meeting_content,
    load_ai_minutes,
    load_meeting_minutes_content,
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
from meeting_copilot.ui.design_tokens import (
    C,
    FONT_MONO,
    FONT_UI,
    R,
    SPEAKER_COLORS,
    T,
    qss,
)

# ---------------------------------------------------------------- palette ("Quiet Studio" + Apple Blue)
FONT = FONT_UI
C_TEXT = C.ink_primary
C_SUB = C.ink_secondary
C_TER = C.ink_tertiary
C_SEP = C.line_subtle
C_BLUE = C.accent
C_SIDEBAR = QColor("#EFECE5")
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
        mode = (
            Qt.AspectRatioMode.KeepAspectRatioByExpanding
            if crop
            else Qt.AspectRatioMode.KeepAspectRatio
        )
        scaled = src.scaled(tw, th, mode, Qt.TransformationMode.SmoothTransformation)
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
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(int(s * 0.40))
    f.setBold(True)
    p.setFont(f)
    clean_name = name.strip()
    if clean_name.startswith("发言人"):
        ch = clean_name.replace("发言人", "").strip() or "1"
    else:
        ch = clean_name[-1:] if clean_name else "发"
    p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, ch)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def _inline_md(s: str) -> str:
    import html as _h
    import re as _re
    s = _h.escape(s)
    s = _re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = _re.sub(
        r"`(.+?)`",
        f"<span style='background:{C.bg_sunken}; color:{C.accent}; border-radius:4px; font-weight:600;'>&nbsp;\\1&nbsp;</span>",
        s,
    )
    # Highlight time anchors like [01:23] as subtle monospace badges
    s = _re.sub(
        r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]",
        f"<span style='background:{C.accent_tint}; color:{C.accent}; font-family:Consolas,monospace; font-size:11.5px; font-weight:600;'>&nbsp;\\1&nbsp;</span>",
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
                # Topic / sub-section card header (table cell guarantees crisp padding in QTextBrowser)
                out.append(
                    f"<table width='100%' cellspacing='0' cellpadding='0' style='margin-top:14px; margin-bottom:8px;'>"
                    f"<tr>"
                    f"<td width='3' style='background:{C.line_strong};'></td>"
                    f"<td style='background:{C.bg_sunken}; padding:7px 14px;'>"
                    f"<span style='font-size:13.5px; font-weight:700; color:{C.ink_primary};'>{_inline_md(clean_header)}</span>"
                    f"</td></tr></table>"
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
                    bg = C.bg_sunken if r_i == 0 else ("#FAF8F4" if r_i % 2 == 1 else C.bg_surface)
                    html_tbl += f"<tr style='background:{bg};'>"
                    for c in cells:
                        w = "700" if r_i == 0 else "400"
                        col = C_TEXT
                        c_fmt = _inline_md(c)
                        if any(tag in c for tag in ["进行中", "待跟进", "待办"]):
                            c_fmt = f"<span style='background:{C.accent_tint}; color:{C.accent}; border-radius:4px; padding:2px 6px; font-size:11px; font-weight:600;'>{c_fmt}</span>"
                        elif any(tag in c for tag in ["已完成", "正常", "已就绪"]):
                            c_fmt = f"<span style='background:{C.success_tint}; color:{C.success}; border-radius:4px; padding:2px 6px; font-size:11px; font-weight:600;'>{c_fmt}</span>"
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
                f"<p style='margin:8px 0; padding:8px 14px; background:{C.bg_sunken}; border-left:3px solid {C_BLUE};"
                f" border-radius:4px; color:{C_SUB}; font-size:13px; line-height:150%;'>{_inline_md(st.lstrip('> '))}</p>"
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
    b = QPushButton(text)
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
        "QScrollBar:vertical{background:transparent; width:8px; margin:4px 0;}"
        f"QScrollBar::handle:vertical{{background:{C.line_strong}; border-radius:4px; min-height:30px;}}"
        f"QScrollBar::handle:vertical:hover{{background:{C.ink_tertiary};}}"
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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.document().documentLayout().documentSizeChanged.connect(self._sync_height)

    def sizeHint(self) -> QSize:
        doc_h = int(self.document().size().height()) + 28
        return QSize(self.width() if self.width() > 0 else 420, max(doc_h, 240))

    def minimumSizeHint(self) -> QSize:
        doc_h = int(self.document().size().height()) + 28
        return QSize(180, max(doc_h, 240))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.oldSize().width() != e.size().width():
            self._sync_height()

    def _sync_height(self):
        doc_h = int(self.document().size().height()) + 28
        target_h = max(doc_h, 240)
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
        if e.oldSize().width() != e.size().width():
            QTimer.singleShot(0, self._sync_height)


class _FloatingToast(QFrame):
    """Modern floating pill notification at the top caption area of HistoryDialog, decoupled from lbl_meta."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FloatingToast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            f"QFrame#FloatingToast{{background:rgba(24, 24, 27, 0.92); color:#FFFFFF; border-radius:{R.md}px;"
            f" border:1px solid rgba(255, 255, 255, 0.14);}}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 9, 18, 9)
        lay.setSpacing(8)
        self.lbl = QLabel()
        self.lbl.setStyleSheet(
            f"color:#FFFFFF; font-family:{FONT}; font-size:12.5px; font-weight:600;"
            f" background:transparent; border:none; padding:0px;"
        )
        lay.addWidget(self.lbl)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, msg: str, timeout_ms: int = 3000):
        self.lbl.setText(f"✓  {msg}")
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


# ---------------------------------------------------------------- Windows 11 Fluent Secondary Dialogs
class WinConfirmDialog(QDialog):
    """Windows 11 Fluent Modal Alert with optional permanent disk purge selection."""

    def __init__(
        self,
        parent,
        title: str,
        message: str,
        confirm_text: str = "删除",
        danger: bool = True,
        show_disk_option: bool = False,
    ):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(450, 260 if show_disk_option else 216)
        self._drag_pos = QPoint()
        self._base_message = message
        self._danger = danger

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 14, 16, 18)
        lay.setSpacing(10)

        # Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        cap.addStretch()
        btn_close = WinCaptionButton("close", "关闭", parent=self)
        btn_close.clicked.connect(self.reject)
        cap.addWidget(btn_close)
        lay.addLayout(cap)

        # Body Row with Illustration & Message
        body = QHBoxLayout()
        body.setSpacing(16)
        body.setContentsMargins(8, 0, 8, 2)

        icon_lbl = _AppleIllustration("sparkle" if not danger else "mic", size=48)
        body.addWidget(icon_lbl)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(6)
        t = _label(title, 15, C_TEXT, 700)
        txt_col.addWidget(t)
        self.lbl_msg = _label(message, 12, C_SUB, wrap=True)
        txt_col.addWidget(self.lbl_msg)

        if show_disk_option:
            self.chk_delete_disk = QCheckBox("同时彻底删除磁盘原始文件（释放空间）")
            self.chk_delete_disk.setStyleSheet(
                f"QCheckBox{{font-family:{FONT_UI}; font-size:12px; color:{C.ink_secondary}; spacing:8px; margin-top:4px;}}"
                f"QCheckBox:hover{{color:{C.rec};}}"
                f"QCheckBox::indicator{{width:16px; height:16px; border:1.5px solid {C.line_strong}; border-radius:4px; background:{C.bg_surface};}}"
                f"QCheckBox::indicator:hover{{border-color:{C.rec};}}"
                f"QCheckBox::indicator:checked{{background:{C.rec}; border-color:{C.rec}; image:none;}}"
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

        b_cancel = QPushButton("取消")
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(84)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        self.b_ok = QPushButton(confirm_text)
        self.b_ok.setFixedHeight(34)
        self.b_ok.setFixedWidth(146)
        self.b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_ok.setStyleSheet(qss.button("danger" if danger else "primary", R.sm))
        self.b_ok.clicked.connect(self.accept)
        btns.addWidget(self.b_ok)

        lay.addLayout(btns)

    def _on_disk_option_toggled(self, checked: bool):
        if checked:
            self.lbl_msg.setText("⚠️ 原始录音 (.wav)、录像 (.mp4)、板书集锦 (.pdf) 与纪要将从磁盘物理粉碎删除，不可恢复！")
            self.lbl_msg.setStyleSheet(f"color:{C.rec}; font-size:12px; font-weight:600; line-height:130%;")
            self.b_ok.setText("彻底删除磁盘文件")
        else:
            self.lbl_msg.setText(self._base_message)
            self.lbl_msg.setStyleSheet(f"color:{C_SUB}; font-size:12px; font-weight:400; line-height:130%;")
            self.b_ok.setText("确认删除")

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
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 38:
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
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setBrush(QColor(C.bg_surface))
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawRoundedRect(r, float(R.lg), float(R.lg))


class WinRenameSpeakerDialog(QDialog):
    """Windows 11 Fluent Modal Sheet for renaming a speaker & enrolling their voiceprint and photo."""

    def __init__(self, parent, old_name: str, avatar_pixmap: QPixmap, avatar_path: Optional[str] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(430, 316)
        self._drag_pos = QPoint()
        self._current_avatar_path = avatar_path
        self._chosen_avatar_path = None
        self._avatar_pixmap = avatar_pixmap

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 14, 18, 20)
        lay.setSpacing(12)

        # Header Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        title_lbl = _label("编辑发言人与声纹头像", 14, C_TEXT, 700)
        cap.addWidget(title_lbl)
        cap.addStretch()
        btn_close = WinCaptionButton("close", "关闭", parent=self)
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
        self.av_lbl.setPixmap(_rounded_pixmap(avatar_pixmap, 54, 54, 27.0))
        self.av_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        av_col.addWidget(self.av_lbl)

        btn_pick_img = QPushButton("更换相片")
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
        t = _label(f"绑定「{old_name}」的真实姓名与相片", 13, C_TEXT, 600)
        txt_col.addWidget(t)
        sub = _label("系统将自动提取该发言人的声纹特征并保存对应相片。后续会议无需手动标记，将自动识别出真实姓名并显示该头像。", 11, C_SUB, wrap=True)
        txt_col.addWidget(sub)
        body.addLayout(txt_col, 1)
        lay.addLayout(body)

        # Input
        self.edit = QLineEdit(old_name)
        self.edit.selectAll()
        self.edit.setFixedHeight(34)
        self.edit.setPlaceholderText("输入发言人真实姓名或称呼（如：张总、李工）...")
        self.edit.setStyleSheet(qss.input(R.sm))
        self.edit.returnPressed.connect(self.accept)
        lay.addWidget(self.edit)

        # Checkbox: Remember into speaker library
        from PySide6.QtWidgets import QCheckBox
        self.cb_enroll = QCheckBox("存入团队发言人库，下次会议自动识别姓名与相片")
        self.cb_enroll.setChecked(True)
        self.cb_enroll.setStyleSheet(
            f"QCheckBox{{color:{C_TEXT}; font-family:{FONT}; font-size:12px; font-weight:500; spacing:8px;}}"
            f"QCheckBox::indicator{{width:16px; height:16px; border-radius:4px; border:1px solid {C.line_strong}; background:{C.bg_surface};}}"
            f"QCheckBox::indicator:checked{{background:{C_BLUE}; border-color:{C_BLUE}; image:none;}}"
        )
        lay.addWidget(self.cb_enroll)

        lay.addStretch()

        # Action Buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton("取消")
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(80)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        b_ok = QPushButton("保存并记住声纹")
        b_ok.setFixedHeight(34)
        b_ok.setFixedWidth(140)
        b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        b_ok.setStyleSheet(qss.button("primary", R.sm))
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_ok)

        lay.addLayout(btns)

    def _on_pick_avatar(self):
        from PySide6.QtWidgets import QFileDialog
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "选择发言人相片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)",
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
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 38:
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
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setBrush(QColor(C.bg_surface))
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawRoundedRect(r, float(R.lg), float(R.lg))


class WinSpeakerManualEnrollDialog(QDialog):
    """Windows 11 Fluent Modal Sheet for manually enrolling a team speaker with photo & audio sample."""

    def __init__(self, parent, edit_speaker: Optional[Dict] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(450, 370)
        self._drag_pos = QPoint()
        self._edit_speaker = edit_speaker
        self._chosen_avatar_path = edit_speaker.get("avatar_path") if edit_speaker else None
        self._chosen_audio_path = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 14, 18, 20)
        lay.setSpacing(12)

        # Header Caption Bar
        cap = QHBoxLayout()
        cap.setSpacing(0)
        cap.setContentsMargins(0, 0, 0, 0)
        title_text = "编辑发言人档案" if edit_speaker else "录入新团队发言人"
        title_lbl = _label(title_text, 14, C_TEXT, 700)
        cap.addWidget(title_lbl)
        cap.addStretch()
        btn_close = WinCaptionButton("close", "关闭", parent=self)
        btn_close.clicked.connect(self.reject)
        cap.addWidget(btn_close)
        lay.addLayout(cap)

        # Body: Avatar + Form
        body = QHBoxLayout()
        body.setSpacing(16)

        # Avatar Column
        av_col = QVBoxLayout()
        av_col.setSpacing(4)
        av_col.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.av_lbl = QLabel()
        self.av_lbl.setFixedSize(60, 60)
        init_pm = None
        if self._chosen_avatar_path and Path(self._chosen_avatar_path).exists():
            init_pm = _rounded_pixmap(QPixmap(self._chosen_avatar_path), 60, 60, 30.0)
        else:
            init_pm = _initial_avatar("友", 60, (C_BLUE, "#FFFFFF"))
        self.av_lbl.setPixmap(init_pm)
        av_col.addWidget(self.av_lbl)

        btn_pick_img = QPushButton("选择相片")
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

        t_lbl = _label("发言人姓名", 12, C_TEXT, 600)
        form_col.addWidget(t_lbl)
        init_name = edit_speaker.get("name", "") if edit_speaker else ""
        self.edit_name = QLineEdit(init_name)
        self.edit_name.setFixedHeight(34)
        self.edit_name.setPlaceholderText("例如：张总、王工、李敏...")
        self.edit_name.setStyleSheet(qss.input(R.sm))
        form_col.addWidget(self.edit_name)

        # Audio sample selection
        form_col.addSpacing(4)
        aud_lbl = _label("音频样本 (可选，用于提取声纹)", 12, C_TEXT, 600)
        form_col.addWidget(aud_lbl)

        aud_row = QHBoxLayout()
        aud_row.setSpacing(8)
        self.lbl_audio = _label("未导入音频（可保存后在会议中自动绑定）", 11, C_SUB)
        if edit_speaker and edit_speaker.get("has_embedding"):
            self.lbl_audio.setText("✓ 已提取 CAM++ 声纹特征")
            self.lbl_audio.setStyleSheet(f"color:{C.success}; font-weight:600;")
        aud_row.addWidget(self.lbl_audio, 1)

        btn_pick_aud = QPushButton("选择音频...")
        btn_pick_aud.setFixedHeight(28)
        btn_pick_aud.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick_aud.setStyleSheet(qss.button("secondary", R.xs))
        btn_pick_aud.clicked.connect(self._on_pick_audio)
        aud_row.addWidget(btn_pick_aud)
        form_col.addLayout(aud_row)

        body.addLayout(form_col, 1)
        lay.addLayout(body)

        lay.addSpacing(6)
        tip = _label(
            "提示：录入后，下次无论开启新会议还是回顾录音，系统都将通过声纹与人脸特征自动匹配此发言人。",
            11, C_SUB, wrap=True,
        )
        lay.addWidget(tip)

        lay.addStretch()

        # Action Buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch()

        b_cancel = QPushButton("取消")
        b_cancel.setFixedHeight(34)
        b_cancel.setFixedWidth(80)
        b_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cancel.setStyleSheet(qss.button("secondary", R.sm))
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)

        b_ok = QPushButton("保存发言人档案")
        b_ok.setFixedHeight(34)
        b_ok.setFixedWidth(136)
        b_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        b_ok.setStyleSheet(qss.button("primary", R.sm))
        b_ok.clicked.connect(self._on_save)
        btns.addWidget(b_ok)

        lay.addLayout(btns)

    def _on_pick_avatar(self):
        from PySide6.QtWidgets import QFileDialog
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "选择发言人相片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)",
        )
        if fn and Path(fn).exists():
            self._chosen_avatar_path = fn
            pm = QPixmap(fn)
            if not pm.isNull():
                self.av_lbl.setPixmap(_rounded_pixmap(pm, 60, 60, 30.0))

    def _on_pick_audio(self):
        from PySide6.QtWidgets import QFileDialog
        fn, _ = QFileDialog.getOpenFileName(
            self,
            "选择发言人语音样本",
            "",
            "音频文件 (*.wav *.mp3 *.m4a *.aac *.flac);;所有文件 (*.*)",
        )
        if fn and Path(fn).exists():
            self._chosen_audio_path = fn
            self.lbl_audio.setText(f"✓ 已选择: {Path(fn).name[:20]}")
            self.lbl_audio.setStyleSheet(f"color:{C.success}; font-weight:600;")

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
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 38:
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
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setBrush(QColor(C.bg_surface))
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawRoundedRect(r, float(R.lg), float(R.lg))


class WinSlideLightbox(QDialog):
    """Windows 11 Fluent Lightbox Modal for viewing captured whiteboard / slide images."""

    def __init__(self, parent, img_path: str, title: str, ocr_text: str):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(860, 600)
        self.img_path = img_path
        self._drag_pos = QPoint()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 12, 16, 18)
        lay.setSpacing(12)

        # Header with Windows Caption Controls
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        hdr.addWidget(_label(title, 15, C_TEXT, 700))
        hdr.addStretch()

        btn_ext = _pill_button("在系统照片中打开")
        btn_ext.clicked.connect(lambda: os.startfile(str(Path(img_path).resolve())) if Path(img_path).exists() else None)
        hdr.addWidget(btn_ext)

        self._btn_max = WinCaptionButton("max", "最大化 / 还原", is_maximized_fn=self.isFullScreen, parent=self)
        self._btn_max.clicked.connect(self._toggle_fullscreen)
        hdr.addWidget(self._btn_max)

        btn_close = WinCaptionButton("close", "关闭", parent=self)
        btn_close.clicked.connect(self.accept)
        hdr.addWidget(btn_close)
        lay.addLayout(hdr)

        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if Path(img_path).exists():
            pm = QPixmap(img_path)
            img_lbl.setPixmap(_rounded_pixmap(pm, 800, 440, 8.0))
        lay.addWidget(img_lbl, 1)

        if ocr_text.strip():
            ocr_box = QFrame()
            ocr_box.setStyleSheet(f"QFrame{{background:{C.bg_sunken}; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;}}")
            ol = QHBoxLayout(ocr_box)
            ol.setContentsMargins(14, 10, 14, 10)
            txt = _label(f"<b>OCR 识别文本：</b>{_html.escape(ocr_text[:160])}", 12, C_SUB, wrap=True)
            txt.setTextFormat(Qt.TextFormat.RichText)
            ol.addWidget(txt, 1)
            btn_cp = _pill_button("复制文字")
            btn_cp.clicked.connect(lambda: QApplication.clipboard().setText(ocr_text))
            ol.addWidget(btn_cp)
            lay.addWidget(ocr_box)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._btn_max.update()
        remove_win11_border(self)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 46:
            self._toggle_fullscreen()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 46:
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
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        p.setBrush(QColor(C.bg_surface))
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawRoundedRect(r, float(R.lg), float(R.lg))


# Backward compatibility aliases
_AppleConfirmDialog = WinConfirmDialog
_AppleRenameSpeakerDialog = WinRenameSpeakerDialog
_AppleSlideLightbox = WinSlideLightbox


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
        pad = 10.0
        usable_w = max(1.0, w - 2 * pad)
        cy = h / 2.0
        track_h = 6.0 if not self._hovered else 7.5

        # 1. Background Track
        track_rect = QRectF(pad, cy - track_h / 2.0, usable_w, track_h)
        p.setBrush(QColor(C.line_subtle))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        # 2. Colored Speaker Segment Markers along the track
        for s_start, s_end, col_hex in self.segments:
            r1 = max(0.0, min(1.0, s_start / self.duration_sec))
            r2 = max(r1, min(1.0, s_end / self.duration_sec))
            sx = pad + r1 * usable_w
            sw = max(3.0, (r2 - r1) * usable_w)
            seg_col = QColor(col_hex)
            seg_col.setAlpha(95)
            p.setBrush(seg_col)
            p.drawRoundedRect(QRectF(sx, cy - track_h / 2.0, sw, track_h), 2.0, 2.0)

        # 3. Played Progress Fill (Apple Blue gradient)
        progress_ratio = max(0.0, min(1.0, self.current_sec / self.duration_sec))
        fill_w = progress_ratio * usable_w
        if fill_w > 0.5:
            p.setBrush(QColor(C.accent))
            p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, fill_w, track_h), track_h / 2.0, track_h / 2.0)

        # 4. Playhead Knob
        knob_x = pad + fill_w
        knob_r = 7.5 if (self._hovered or self._dragging) else 6.5
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(QColor(C.accent), 2.2))
        p.drawEllipse(QPoint(int(knob_x), int(cy)), int(knob_r), int(knob_r))


class _AudioPlayerBar(QFrame):
    """
    Bottom Audio Player Dock for synchronized transcript playback.
    Emits `position_changed(sec)` at ~12Hz during playback so transcript cards highlight & auto-scroll.
    """
    position_changed = Signal(float)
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
        col = QColor(C_SUB)
        p.setPen(QPen(col, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if forward:
            p.drawArc(QRectF(9.0, 9.0, 26.0, 26.0), 90 * 16, -275 * 16)
            # Arrowhead at top pointing right
            p.drawLine(QPointF(21.0, 5.5), QPointF(26.5, 9.2))
            p.drawLine(QPointF(26.5, 9.2), QPointF(21.5, 13.0))
        else:
            p.drawArc(QRectF(9.0, 9.0, 26.0, 26.0), 90 * 16, 275 * 16)
            # Arrowhead at top pointing left
            p.drawLine(QPointF(23.0, 5.5), QPointF(17.5, 9.2))
            p.drawLine(QPointF(17.5, 9.2), QPointF(22.5, 13.0))
        p.setPen(col)
        f = QFont("Segoe UI", 13, QFont.Weight.Bold)
        p.setFont(f)
        p.drawText(QRectF(9.0, 12.0, 26.0, 22.0), Qt.AlignmentFlag.AlignCenter, "5")
        p.end()
        pm.setDevicePixelRatio(2.0)
        return QIcon(pm)

    def _build_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(12)

        # 1. Rewind -5s button (crisp vector skip icon)
        self.btn_back = QPushButton("")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setFixedSize(36, 30)
        self.btn_back.setToolTip("快退 5 秒")
        self.btn_back.setIcon(self._make_skip_icon(forward=False))
        self.btn_back.setIconSize(QSize(22, 22))
        self.btn_back.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; border-radius:8px;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_TEXT};}}"
        )
        self.btn_back.clicked.connect(lambda: self.seek_to(self.current_sec - 5.0))
        lay.addWidget(self.btn_back)

        # 2. Play / Pause Circular Button
        self.btn_play = QPushButton("▶")
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.setFixedSize(38, 38)
        self.btn_play.setToolTip("播放 / 暂停会议录音")
        self.btn_play.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:19px;"
            " font-size:14px; font-weight:bold; padding-left:2px;}"
            f"QPushButton:hover{{background:{C.accent_hover};}} QPushButton:pressed{{background:{C.accent_pressed};}}"
            f"QPushButton:disabled{{background:{C.line_strong}; color:{C.bg_surface};}}"
        )
        self.btn_play.clicked.connect(self.toggle_play)
        lay.addWidget(self.btn_play)

        # 3. Forward +5s button (crisp vector skip icon)
        self.btn_fwd = QPushButton("")
        self.btn_fwd.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fwd.setFixedSize(36, 30)
        self.btn_fwd.setToolTip("快进 5 秒")
        self.btn_fwd.setIcon(self._make_skip_icon(forward=True))
        self.btn_fwd.setIconSize(QSize(22, 22))
        self.btn_fwd.setStyleSheet(self.btn_back.styleSheet())
        self.btn_fwd.clicked.connect(lambda: self.seek_to(self.current_sec + 5.0))
        lay.addWidget(self.btn_fwd)

        # 4. Current Time Label (Clean sans-serif typography, zero dotted/slashed zeros)
        self.lbl_cur = _label("00:00", 12, C_TEXT, 600)
        self.lbl_cur.setStyleSheet(self.lbl_cur.styleSheet() + "font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif;")
        self.lbl_cur.setFixedWidth(46)
        self.lbl_cur.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.lbl_cur)

        # 5. Interactive Scrubber with Speaker Color Markers
        self.scrubber = _AppleTimelineScrubber(self)
        self.scrubber.scrub_preview.connect(lambda s: self.lbl_cur.setText(fmt_ts(s)))
        self.scrubber.seek_requested.connect(self.seek_to)
        lay.addWidget(self.scrubber, 1)

        # 6. Total Duration Label
        self.lbl_total = _label("00:00", 12, C_SUB, 500)
        self.lbl_total.setStyleSheet(self.lbl_total.styleSheet() + "font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif;")
        self.lbl_total.setFixedWidth(46)
        lay.addWidget(self.lbl_total)

        # 7. Active Speaker / Status Badge (clean, borderless typography indicator)
        self.lbl_speaker_now = _label(tr("hist_player_hint"), 11.5, C.ink_tertiary, 500)
        self.lbl_speaker_now.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_speaker_now.setStyleSheet(
            f"background:transparent; color:{C.ink_tertiary}; padding:2px 6px;"
            f" font-family:{FONT}; font-size:11.5px; font-weight:500;"
        )
        lay.addWidget(self.lbl_speaker_now)

        # 8. Playback Speed Pill Button
        self.btn_speed = QPushButton("1.0x")
        self.btn_speed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_speed.setFixedSize(46, 26)
        self.btn_speed.setToolTip("Playback speed" if is_english() else "切换回放倍速")
        self.btn_speed.setStyleSheet(
            f"QPushButton{{background:{C.bg_sunken}; color:{C_TEXT}; border:1px solid {C.line_subtle}; border-radius:{R.sm}px;"
            f" font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif; font-size:11.5px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.bg_hover}; color:{C_BLUE};}}"
        )
        self.btn_speed.clicked.connect(self._cycle_speed)
        lay.addWidget(self.btn_speed)
        self.refresh_language()

    def refresh_language(self):
        en = is_english()
        self.btn_back.setToolTip("Rewind 5s" if en else "快退 5 秒")
        self.btn_play.setToolTip("Play / Pause audio" if en else "播放 / 暂停会议录音")
        self.btn_fwd.setToolTip("Forward 5s" if en else "快进 5 秒")
        self.btn_speed.setToolTip("Playback speed" if en else "切换回放倍速")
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
            self.lbl_speaker_now.setText("正在加载音频...")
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
                            samples = samples.reshape(-1, n_ch).mean(axis=1)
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
            # Keep native hardware sample rate so audio drivers don't reject 1.25x/1.5x rates
            sd.play(play_samples, samplerate=self._sample_rate)
            self._play_offset_sec = start_sec
            self._play_wall_t0 = time.perf_counter()
            self._segment_end_sec = end_sec
            self.is_playing = True
            self.btn_play.setText("⏸")
            self.btn_play.setStyleSheet(
                f"QPushButton{{background:{C_BLUE}; color:{C.accent_on}; border:none; border-radius:19px;"
                " font-size:13px; font-weight:bold;}"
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
        self.btn_play.setText("▶")
        self.btn_play.setStyleSheet(
            f"QPushButton{{background:{C_BLUE}; color:{C.accent_on}; border:none; border-radius:19px;"
            " font-size:14px; font-weight:bold; padding-left:2px;}"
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
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("tcard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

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

        btn_ren = QPushButton("Rename" if en else "重命名")
        btn_ren.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ren.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:11px; padding:0 4px;}}"
            f"QPushButton:hover{{color:{C_BLUE}; text-decoration:underline;}}"
        )
        btn_ren.setToolTip(f"Edit '{disp_spk}' name & photo" if en else f"编辑「{self.speaker}」姓名与相片")
        btn_ren.clicked.connect(lambda: on_rename_click(self.speaker, self.avatar_pm, self.avatar_path))
        h_row.addWidget(btn_ren)
        h_row.addStretch()
        col.addLayout(h_row)

        self.body_lbl = _label(_html.escape(self.raw_text).replace("\n", "<br>"), 14, C_TEXT, wrap=True)
        self.body_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.body_lbl.setStyleSheet(self.body_lbl.styleSheet() + "line-height:155%;")
        col.addWidget(self.body_lbl)

        self.trans_lbl = None
        if self.raw_trans:
            self.trans_lbl = _label(
                f"<span style='color:{C_TER}; font-weight:600;'>译：</span>{_html.escape(self.raw_trans)}",
                12.5,
                C_SUB,
                wrap=True,
            )
            self.trans_lbl.setTextFormat(Qt.TextFormat.RichText)
            self.trans_lbl.setStyleSheet(
                self.trans_lbl.styleSheet()
                + f"background:{C.bg_sunken}; border-left:2px solid {C.line_strong}; border-radius:{R.xs}px; padding:5px 10px; margin-top:2px;"
            )
            col.addWidget(self.trans_lbl)

        lay.addLayout(col, 1)
        self.set_playing_active(False)

    def update_translation(self, trans_text: str):
        """Live updates or creates translation badge on this card without full layout rebuild."""
        zh = (trans_text or "").strip()
        if not zh:
            return
        self.raw_trans = zh
        if self.trans_lbl is not None:
            self.trans_lbl.setText(
                f"<span style='color:{C_TER}; font-weight:600;'>译：</span>{_html.escape(zh)}"
            )
            self.trans_lbl.show()
        else:
            self.trans_lbl = _label(
                f"<span style='color:{C_TER}; font-weight:600;'>译：</span>{_html.escape(zh)}",
                12.5,
                C_SUB,
                wrap=True,
            )
            self.trans_lbl.setTextFormat(Qt.TextFormat.RichText)
            self.trans_lbl.setStyleSheet(
                self.trans_lbl.styleSheet()
                + f"background:{C.bg_sunken}; border-left:2px solid {C.line_strong}; border-radius:{R.xs}px; padding:5px 10px; margin-top:2px;"
            )
            self._col.addWidget(self.trans_lbl)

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
        if not q:
            self.body_lbl.setText(_html.escape(self.raw_text).replace("\n", "<br>"))
            if hasattr(self, "trans_lbl") and self.raw_trans:
                self.trans_lbl.setText(
                    f"<span style='color:{C_TER}; font-weight:600;'>译：</span>{_html.escape(self.raw_trans)}"
                )
            return False

        has_match = False
        body_html, m1 = self._apply_highlight(self.raw_text, q)
        self.body_lbl.setText(body_html)
        if m1:
            has_match = True

        if hasattr(self, "trans_lbl") and self.raw_trans:
            tr_html, m2 = self._apply_highlight(self.raw_trans, q)
            self.trans_lbl.setText(f"<span style='color:{C_TER}; font-weight:600;'>译：</span>{tr_html}")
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

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._on_click()


_WinCaptionButton = WinCaptionButton


# ---------------------------------------------------------------- list item
class _MeetingListItemWidget(QWidget):
    def __init__(self, title: str, meta: str, has_ai: bool):
        super().__init__()
        self.setAutoFillBackground(False)
        self._is_selected = False
        self._raw_title = title
        self._has_ai = has_ai

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 12, 10)
        lay.setSpacing(4)

        row = QHBoxLayout()
        row.setSpacing(8)

        # 1. Title Label with generous height so descenders (g, p, y) are never clipped
        self.lbl_title = _label(title, 13, C_TEXT, 600)
        self.lbl_title.setMinimumHeight(24)
        self.lbl_title.setStyleSheet(self.lbl_title.styleSheet() + "padding-bottom: 2px;")
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.addWidget(self.lbl_title, 1)

        self._badge: Optional[QLabel] = None
        if has_ai:
            badge = _label("AI Summary" if is_english() else "AI 纪要", 10, C.accent, 600)
            badge.setStyleSheet(
                badge.styleSheet()
                + f"background:{C.accent_tint}; border-radius:4px; padding:1px 6px;"
            )
            badge.setFixedHeight(18)
            badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._badge = badge
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addLayout(row)

        m = _label(meta, 11.5, C.ink_tertiary)
        m.setMinimumHeight(18)
        m.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay.addWidget(m)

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
            p.setBrush(QColor(C.accent))
            p.setPen(Qt.PenStyle.NoPen)
            h = float(self.height())
            p.drawRoundedRect(QRectF(5.0, (h - 22.0) / 2.0, 3.0, 22.0), 1.5, 1.5)


# ---------------------------------------------------------------- dialog
class HistoryDialog(QDialog):
    _backfill_tr_ready = Signal(str, float)
    _bg_toast_requested = Signal(str)
    _bg_import_completed = Signal(str)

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
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._on_toast_timeout)
        self._copy_min_timer = QTimer(self)
        self._copy_min_timer.setSingleShot(True)
        self._copy_min_timer.timeout.connect(lambda: self._safe_set_btn_text(self.btn_copy, tr("hist_copy_min")))
        self._backfill_tr_ready.connect(self._on_backfill_tr_ready)
        self._bg_toast_requested.connect(self._show_toast)
        self._bg_import_completed.connect(self._on_import_completed)

        self._build_ui()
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

    # ---------------------------------------------------------- UI build
    def _build_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------- Sidebar
        side = QWidget()
        side.setFixedWidth(SIDEBAR_W)
        side.setAutoFillBackground(False)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 20, 12, 12)
        sl.setSpacing(10)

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
        self.btn_import_media.setIconSize(QSize(14, 14))
        self.btn_import_media.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12.5px; font-weight:500; padding:0 10px;}}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
        )
        self.btn_import_media.clicked.connect(self._import_media_file)
        action_row.addWidget(self.btn_import_media, 1)
        sl.addLayout(action_row)

        # Segmented Nav Switcher: 会议记录 vs 团队声纹库
        nav_wrap = QFrame()
        nav_wrap.setStyleSheet(f"QFrame{{background:{C.bg_sunken}; border-radius:{R.sm}px;}}")
        nav_l = QHBoxLayout(nav_wrap)
        nav_l.setContentsMargins(3, 3, 3, 3)
        nav_l.setSpacing(2)
        self.nav_group = QButtonGroup(self)
        self.btn_nav_meetings = QPushButton(tr("hist_nav_meetings"))
        self.btn_nav_meetings.setCheckable(True)
        self.btn_nav_meetings.setChecked(True)
        self.btn_nav_meetings.setFixedHeight(27)
        self.btn_nav_meetings.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_TEXT}; border:none; border-radius:6px;"
            f" font-family:{FONT}; font-size:12px; font-weight:500;}}"
            f"QPushButton:hover:!checked{{background:{C.bg_hover};}}"
            f"QPushButton:checked{{background:{C.bg_surface}; font-weight:600;}}"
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

        # Apple Notes style search bar (clean, non-aggressive, no automatic focus steal)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("hist_search_ph"))
        self.search_input.setFixedHeight(32)
        self.search_input.setStyleSheet(
            f"QLineEdit{{font-family:{FONT_UI}; font-size:{T.ui.size}px; color:{C.ink_primary};"
            f" background:{C.bg_surface}; border:1px solid {C.line_strong};"
            f" border-radius:{R.sm}px; padding:6px 12px;"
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
        foot_sep.setStyleSheet("background:#DED9D0;")
        sl.addWidget(foot_sep)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 4, 2, 0)
        self.lbl_count = _label("", 11, C_SUB)
        foot.addWidget(self.lbl_count)
        foot.addStretch()
        self.btn_clear = QPushButton(tr("hist_clear_all"))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setStyleSheet(
            f"QPushButton{{background:transparent; color:{C_SUB}; border:none; font-family:{FONT}; font-size:11px; padding:2px 6px;}}"
            f"QPushButton:hover{{color:{C.rec};}}"
        )
        self.btn_clear.clicked.connect(self._clear_history)
        foot.addWidget(self.btn_clear)
        sl.addLayout(foot)
        root.addWidget(side)

        # ---------- Right Content Column (Windows Caption Strip + Content Stack)
        right_shell = QWidget()
        right_shell.setAutoFillBackground(False)
        rsl = QVBoxLayout(right_shell)
        rsl.setContentsMargins(0, 0, 0, 0)
        rsl.setSpacing(0)

        caption_bar = QHBoxLayout()
        caption_bar.setContentsMargins(0, 8, 12, 0)
        caption_bar.setSpacing(6)
        caption_bar.addStretch()

        # Compact ZH / EN live language toggle button in caption bar
        self.btn_lang_switch = QPushButton(tr("lang_toggle_btn"))
        self.btn_lang_switch.setFixedSize(42, 24)
        self.btn_lang_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lang_switch.setToolTip(tr("lang_toggle_tip"))
        self.btn_lang_switch.setStyleSheet(
            f"QPushButton{{background:{C.bg_sunken}; color:{C.ink_secondary}; border:1px solid {C.line_subtle};"
            f" border-radius:6px; font-family:{FONT}; font-size:11px; font-weight:600;}}"
            f"QPushButton:hover{{background:{C.accent_tint}; color:{C.accent}; border-color:{C.accent};}}"
        )
        self.btn_lang_switch.clicked.connect(self._toggle_ui_language)
        caption_bar.addWidget(self.btn_lang_switch)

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
        cl.setContentsMargins(34, 4, 32, 18)
        cl.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.lbl_title = _label("", 19, C_TEXT, 700, wrap=True)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.lbl_title.setMinimumWidth(220)
        head.addWidget(self.lbl_title, 1)

        btn_bar = QHBoxLayout()
        btn_bar.setSpacing(6)

        self.btn_export = _pill_button(tr("hist_export"), primary=True)
        self.btn_export.setFixedHeight(30)
        self.btn_export.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12px; font-weight:600; padding:0 12px;}}"
            f"QPushButton:hover{{background:{C.accent_hover};}}"
        )
        self.btn_export.clicked.connect(self._show_export_menu)
        btn_bar.addWidget(self.btn_export)

        self.btn_copy = _pill_button(tr("hist_copy_min"))
        self.btn_copy.setFixedHeight(30)
        self.btn_copy.setStyleSheet(
            f"QPushButton{{background:{C.bg_surface}; color:{C_TEXT}; border:1px solid {C.line_strong}; border-radius:{R.sm}px;"
            f" font-family:{FONT}; font-size:12px; font-weight:500; padding:0 14px;}}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
        )
        self.btn_copy.clicked.connect(self._copy_minutes)
        btn_bar.addWidget(self.btn_copy)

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
                f"QPushButton{{background:transparent; color:{C_TEXT}; border:none; border-radius:7px;"
                f" font-family:{FONT}; font-size:12px; font-weight:500; padding:0 16px;}}"
                f"QPushButton:hover:!checked{{background:{C.bg_hover};}}"
                f"QPushButton:checked{{background:{C.bg_surface}; font-weight:600;}}"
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

        # Bottom Interactive Audio Playback Bar (synchronized with Transcripts!)
        self.audio_player = _AudioPlayerBar(self)
        self.audio_player.position_changed.connect(self._on_audio_position_changed)
        cl.addWidget(self.audio_player)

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
        e1 = _label("还没有会议记录", 19, C_TEXT, 700)
        e1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e2 = _label("点击桌面右侧悬浮球即可开始录制，结束后智能纪要与原声回放会出现在这里。", 13, C_SUB)
        e2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(e1)
        el.addSpacing(6)
        el.addWidget(e2)
        el.addStretch()

        self.global_speakers_page = self._build_global_speakers_page()
        self.content_stack = QStackedWidget()
        self.content_stack.addWidget(content)                    # 0: Meeting details
        self.content_stack.addWidget(self.empty_page)                 # 1: No meetings empty state
        self.content_stack.addWidget(self.global_speakers_page)       # 2: Global Team Voiceprint Library
        rsl.addWidget(self.content_stack, 1)
        root.addWidget(right_shell, 1)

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
        if query and total_matches > 0:
            self.seg_buttons[1].setText(f"逐字稿 ({total_matches} 处匹配)")
            if self.stack.currentIndex() == 1 and first_match_card and self._transcript_scroll:
                self._transcript_scroll.ensureWidgetVisible(first_match_card, 0, 70)
        else:
            self.seg_buttons[1].setText(f"逐字稿 {n_cards}" if n_cards else "逐字稿")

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

            last_group = None
            focus_item = None
            first_item = None
            for idx, data in enumerate(self.history_items):
                title_str = derive_meeting_title(data)
                if query:
                    trans_blob = " ".join(str(t.get("text", "")) for t in (data.get("transcripts") or []))
                    if query not in title_str.lower() and query not in trans_blob.lower():
                        continue

                grp = _group_label(str(data.get("date", "")))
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
                if data.get("slides_count"):
                    sc = data.get("slides_count")
                    meta_bits.append(f"{sc} slides" if is_english() else f"{sc} 页板书")
                has_valid_content = has_meaningful_meeting_content(
                    clean_transcripts(data.get("transcripts") or []),
                    data.get("slides") or [],
                )
                min_content, _ = load_meeting_minutes_content(data, auto_generate=False)
                w = _MeetingListItemWidget(
                    title_str,
                    "  ·  ".join(b for b in meta_bits if b),
                    bool(has_valid_content and min_content),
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
        menu = QMenu(self)
        remove_win11_border(menu)
        menu.setStyleSheet(
            f"QMenu{{background:{C.bg_surface}; border:1px solid {C.line_strong}; border-radius:{R.md}px; padding:5px;}}"
            f"QMenu::item{{padding:7px 18px; border-radius:{R.xs}px; color:{C_TEXT}; font-family:{FONT}; font-size:12px;}}"
            f"QMenu::item:selected{{background:{C_BLUE}; color:{C.accent_on};}}"
        )
        a_folder = menu.addAction(tr("hist_menu_folder"))
        a_del = menu.addAction(tr("hist_menu_delete"))
        act = menu.exec(self.list_widget.mapToGlobal(pos))
        if act == a_folder:
            self._open_folder(target_data)
        elif act == a_del:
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
                    remove_history_items({sid})
                    self.history_items = load_history()
                elif 0 <= idx < len(self.history_items):
                    self.history_items.pop(idx)
                    self._save_history()
                next_focus = str(self._current.get("session_id") or "") if self._current else None
                self._load_list(next_focus)
                if del_disk:
                    self._show_toast("已从列表及磁盘彻底物理删除")
                else:
                    self._show_toast("已从列表中移除")

    def _refresh_meta_label(self, data: Dict):
        slides = data.get("slides") or []
        groups = clean_transcripts(data.get("transcripts") or [])
        d_str = _html.escape(_friendly_date(str(data.get("date", ""))))
        dur_str = _html.escape(fmt_duration_i18n(str(data.get("duration", "-"))))
        spk_cnt = len(groups)
        sld_cnt = len(slides)
        en = is_english()

        spk_txt = f"{spk_cnt} segments" if en else f"{spk_cnt} 段发言"
        sld_txt = f"{sld_cnt} slides" if en else f"{sld_cnt} 页板书"
        dur_txt = f"Duration {dur_str}" if en else f"时长 {dur_str}"
        spk_badge = (
            f"<span style='background:{C.accent_tint}; color:{C_BLUE}; border-radius:6px; font-size:11.5px; font-weight:600;'>&nbsp;&nbsp;{spk_txt}&nbsp;&nbsp;</span>"
            if spk_cnt > 0 else
            f"<span style='background:{C.bg_sunken}; color:{C_SUB}; border-radius:6px; font-size:11.5px; font-weight:500;'>&nbsp;&nbsp;{spk_txt}&nbsp;&nbsp;</span>"
        )
        sld_badge = (
            f"<span style='background:{C.bg_sunken}; color:{C.ink_primary}; border-radius:6px; font-size:11.5px; font-weight:600;'>&nbsp;&nbsp;{sld_txt}&nbsp;&nbsp;</span>"
            if sld_cnt > 0 else
            f"<span style='background:{C.bg_sunken}; color:{C_SUB}; border-radius:6px; font-size:11.5px; font-weight:500;'>&nbsp;&nbsp;{sld_txt}&nbsp;&nbsp;</span>"
        )
        html_meta = (
            f"<span style='color:{C_SUB}; font-size:12px; font-weight:500;'>{d_str}</span>"
            f" &nbsp;·&nbsp; "
            f"<span style='background:{C.bg_sunken}; color:{C_SUB}; border-radius:6px; font-size:11.5px; font-weight:600;'>&nbsp;&nbsp;{dur_txt}&nbsp;&nbsp;</span>"
            f" &nbsp; {spk_badge} &nbsp; {sld_badge}"
        )
        self.lbl_meta.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_meta.setText(html_meta)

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
        if has_valid_content and not min_content:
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

        cur_page = max(0, self.stack.currentIndex())
        while self.stack.count():
            w = self.stack.widget(0)
            w.hide()
            self.stack.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        self.stack.addWidget(self._build_minutes_page(data, groups, slides))
        self.stack.addWidget(self._build_transcript_page(groups))
        self.stack.addWidget(self._build_slides_page(slides))
        self.stack.setCurrentIndex(min(cur_page, 2))
        self.seg_buttons[min(cur_page, 2)].setChecked(True)
        self.update()

        if hasattr(self, "search_input") and self.search_input.text().strip():
            self._filter_transcript_search(self.search_input.text().strip())

        p = self._ai_file(data)
        self._ai_mtime = p.stat().st_mtime if p and p.exists() else 0.0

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
            t1 = _label("本场会议未检测到有效发言或板书内容", 16, C_TEXT, 600)
            t1.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t2 = _label("未识别到足够的有效语音或演示画面，因此未生成会议纪要。", 13, C_SUB)
            t2.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(t1)
            el.addSpacing(6)
            el.addWidget(t2)
            el.addStretch()
            return empty_wrap

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 10, 16, 16)
        lay.setSpacing(14)

        # 1. Executive Metrics Ribbon (Compact single bar replacing the 4 hollow cards)
        total_chars = sum(len(str(g["text"])) for g in groups)
        speakers = len({g["speaker"] for g in groups})
        ribbon = _MetricsRibbon(
            duration=str(data.get("duration", "-")),
            speakers=speakers or 0,
            total_chars=total_chars,
            slides_count=len(slides),
            parent=inner,
        )
        lay.addWidget(ribbon)

        # 2. Executive Summary Card (Always show minutes directly, never block behind CTA)
        min_content, min_kind = load_meeting_minutes_content(data, auto_generate=False) if has_valid else (None, "")
        if min_content:
            src = QHBoxLayout()
            src.setSpacing(10)
            tpl_combo = QComboBox()
            tpl_combo.setFixedHeight(28)
            tpl_combo.setMinimumWidth(138)
            tpl_combo.setStyleSheet(
                f"QComboBox{{background:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
                f" border-radius:{R.sm}px; padding:2px 10px; font-family:{FONT}; font-size:12px;}}"
                f"QComboBox::drop-down{{border:none; width:20px;}}"
                f"QComboBox QAbstractItemView{{background:{C.bg_surface}; color:{C.ink_primary};"
                f" selection-background-color:{C.accent_tint}; selection-color:{C.accent}; border:1px solid {C.line_strong};}}"
            )
            cur_tpl = str(data.get("template_id") or "general")
            sel_tpl_idx = 0
            for idx_t, (tid, tlabel) in enumerate(get_minutes_template_options(is_english())):
                tpl_combo.addItem(tlabel, tid)
                if tid == cur_tpl:
                    sel_tpl_idx = idx_t
            tpl_combo.setCurrentIndex(sel_tpl_idx)

            if min_kind == "ai":
                tag = _label(tr("hist_ai_badge"), 11.5, C.accent, 600)
                tag.setStyleSheet(
                    tag.styleSheet() + f"background:{C.accent_tint}; border-radius:{R.xs}px; padding:3px 10px;"
                )
                src.addWidget(tag)
                src.addStretch()
                src.addWidget(tpl_combo)

                regen = _pill_button(tr("hist_regen"))
                regen.setFixedHeight(28)
                regen.clicked.connect(lambda _=False, cb=tpl_combo: self._request_agent_summary(None, template_id=cb.currentData()))
                src.addWidget(regen)
            else:
                tag = _label(tr("hist_auto_badge"), 11.5, C.accent, 600)
                tag.setStyleSheet(
                    tag.styleSheet() + f"background:{C.accent_tint}; border-radius:{R.xs}px; padding:3px 10px;"
                )
                src.addWidget(tag)
                src.addStretch()
                src.addWidget(tpl_combo)

                deepen = _pill_button(tr("hist_deepen"))
                deepen.setFixedHeight(28)
                deepen.clicked.connect(lambda _=False, cb=tpl_combo: self._request_agent_summary(None, template_id=cb.currentData()))
                src.addWidget(deepen)

            lay.addLayout(src)

            # Elegant document card container
            doc_card = QFrame()
            doc_card.setObjectName("doc_card")
            doc_card.setStyleSheet(
                f"QFrame#doc_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle};"
                f" border-radius:{R.md}px; padding:18px 22px;}}"
            )
            doc_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            dcl = QVBoxLayout(doc_card)
            dcl.setContentsMargins(0, 0, 0, 0)

            tb = _AutoHeightBrowser()
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(14)
            tb.document().setDefaultFont(f)
            tb.document().setDocumentMargin(4)
            tb.setHtml(_md_to_html(min_content))
            tb.setStyleSheet(
                f"QTextBrowser{{background:transparent; color:{C_TEXT}; border:none; padding:4px;"
                f" selection-background-color:{C.accent_tint};}}"
            )
            dcl.addWidget(tb)
            tb._sync_height()
            lay.addWidget(doc_card)
        else:
            # Short / single-utterance session: Present an elegant "Key Highlights" card instead of desert blankness
            short_card = QFrame()
            short_card.setObjectName("short_card")
            short_card.setStyleSheet(
                f"QFrame#short_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle};"
                f" border-radius:{R.md}px; padding:22px 26px;}}"
            )
            scl = QVBoxLayout(short_card)
            scl.setContentsMargins(0, 0, 0, 0)
            scl.setSpacing(14)

            tag_row = QHBoxLayout()
            tag_row.setSpacing(8)
            sid_cur = str(data.get("session_id") or "")
            sdir_cur = str(data.get("session_dir") or "")
            inflight_key = sid_cur or (str(Path(sdir_cur).resolve()) if sdir_cur else "")
            is_generating = bool(has_valid and inflight_key and inflight_key in self._auto_gen_inflight)
            t_tag = _label("✦ 正在提炼智能纪要" if is_generating else "✦ 实时感知速览", 11.5, C.accent, 600)
            t_tag.setStyleSheet(
                t_tag.styleSheet() + f"background:{C.accent_tint}; border-radius:{R.xs}px; padding:3px 10px;"
            )
            tag_row.addWidget(t_tag)
            desc_txt = "正在后台生成结构化会议纪要，完成后将自动刷新" if is_generating else "本场会议内容精炼，已完整同步"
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
                    spk_lbl = _label(str(g.get("speaker", "发言人")), 12, C_TEXT, 600)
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
                    sl_lbl = _label(
                        f"板书 #{sl.get('slide_index', 1)} · {fmt_ts(float(sl.get('timestamp_sec') or 0))}",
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
                go_trans = _pill_button("查看完整逐字稿与发言分析 →", primary=True)
                go_trans.clicked.connect(lambda: self._switch_tab(1))
            else:
                go_trans = _pill_button("查看完整板书抓拍 →", primary=True)
                go_trans.clicked.connect(lambda: self._switch_tab(2))
            btn_row.addWidget(go_trans)
            btn_row.addStretch()
            scl.addLayout(btn_row)

            lay.addWidget(short_card)

        lay.addSpacing(16)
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
        QApplication.clipboard().setText(markdown)
        btn.setText("✓ 已复制")
        QTimer.singleShot(1600, lambda b=btn: HistoryDialog._safe_set_btn_text(b, "复制 Markdown 纪要"))

    # ----- 逐字稿 (Interactive Synchronized Transcript Cards)
    def _build_transcript_page(self, groups: List[Dict]) -> QWidget:
        self._transcript_cards = []
        self._last_active_card = None
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 10, 16, 16)
        lay.setSpacing(8)

        if not groups:
            lay.addStretch()
            ir = QHBoxLayout()
            ir.addStretch()
            ir.addWidget(_AppleIllustration("waveform", size=80))
            ir.addStretch()
            lay.addLayout(ir)
            lay.addSpacing(8)
            e = _label("本场未识别到有效语音。", 14, C_SUB, 500)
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

        def _worker():
            filled: Dict[int, str] = {}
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
        lay.setContentsMargins(0, 14, 16, 20)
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
            cl.setContentsMargins(10, 10, 10, 12)
            cl.setSpacing(8)
            img_p = str(sl.get("image_path", ""))
            ts_val = float(sl.get("timestamp_sec", 0))
            s_idx = sl.get("slide_index", i + 1)
            slide_title = f"Slide {s_idx}  ·  {fmt_ts(ts_val)}" if en else f"第 {s_idx} 页  ·  {fmt_ts(ts_val)}"
            ocr_full = str(sl.get("ocr_text", ""))

            thumb = _ClickableLabel(
                lambda p=img_p, t=slide_title, o=ocr_full: self._preview_slide(p, t, o)
            )
            thumb.setToolTip("Click to enlarge slide & OCR text" if en else "点击放大预览板书与识别文字")
            thumb.setFixedHeight(190)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if img_p and Path(img_p).exists():
                thumb.setPixmap(_rounded_pixmap(QPixmap(img_p), 340, 190, 10, crop=True))
            else:
                thumb.setText("Image missing" if en else "图片缺失")
            cl.addWidget(thumb)

            hdr_r = QHBoxLayout()
            hdr_r.addWidget(_label(slide_title, 12, C_TEXT, 600))
            hdr_r.addStretch()
            btn_jump = QPushButton("▶ Play audio" if en else "▶ 听此时录音")
            btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_jump.setStyleSheet(
                f"QPushButton{{background:transparent; color:{C_BLUE}; border:none; font-family:{FONT}; font-size:11px; font-weight:600;}}"
                "QPushButton:hover{text-decoration:underline;}"
            )
            btn_jump.clicked.connect(lambda _, t=ts_val: self.audio_player.play_from(max(0.0, t - 2.0), None))
            hdr_r.addWidget(btn_jump)
            cl.addLayout(hdr_r)

            ocr = " ".join(ocr_full.split())
            snippet = _label(ocr[:90] + ("…" if len(ocr) > 90 else ""), 12, C_SUB, wrap=True)
            snippet.setToolTip(ocr_full)
            cl.addWidget(snippet)
            cl.addStretch()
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

    def _switch_tab(self, i):
        if isinstance(i, str):
            mapping = {"minutes": 0, "transcripts": 1, "slides": 2, "speakers": 3}
            i = mapping.get(i, 0)
        if 0 <= i < len(self.seg_buttons):
            self.seg_buttons[i].setChecked(True)
            self.stack.setCurrentIndex(i)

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
            av_lbl.setPixmap(_initial_avatar(str(spk.get("name", "友")), 46, (C_BLUE, "#FFFFFF")))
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

            self._show_meeting(self._current)
            self._switch_tab(3)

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
            self._show_meeting(self._current)
            self._switch_tab(3)

    def _prompt_delete_speaker_library(self, spk: Dict):
        name = spk.get("name", "")
        dlg = WinConfirmDialog(
            self,
            title="删除发言人档案",
            message=f"确定要从团队发言人库中删除「{name}」吗？\n删除后系统将不再自动识别该发言人及其相片。",
            confirm_text="删除",
            danger=True,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            from meeting_copilot.core.speaker_matcher import SpeakerMatcher
            from meeting_copilot.config import SPEAKERS_FILE
            sm = SpeakerMatcher(SPEAKERS_FILE, lazy_model=True)
            sm.delete_enrolled_speaker(name)
            self._show_meeting(self._current)
            self._switch_tab(3)

    # ---------------------------------------------------------- actions
    @staticmethod
    def _ai_file(data: Optional[Dict]) -> Optional[Path]:
        if not data:
            return None
        return ai_minutes_path(data)

    def _check_ai_minutes(self):
        p = self._ai_file(self._current)
        if not p or not self._current:
            return
        mt = p.stat().st_mtime if p.exists() else 0.0
        if mt != self._ai_mtime:
            self._ai_mtime = mt
            ai_md = load_ai_minutes(self._current)
            sid = str(self._current.get("session_id") or "")
            new_title = None
            if ai_md:
                for line in ai_md.splitlines():
                    if line.startswith("# "):
                        new_title = line[2:].strip()[:40]
                        self._current["title"] = new_title
                        if sid:
                            update_history_item(sid, lambda d, t=new_title: {**d, "title": t})
                        else:
                            self._save_history()
                        break

            # Update title, current sidebar widget badge, and minutes page IN-PLACE
            # without destroying or stopping active audio playback.
            title_str = derive_meeting_title(self._current)
            self.lbl_title.setText(title_str)
            self.lbl_title.setToolTip(title_str)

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
                date = str(self._current.get("date", ""))
                meta_bits = [date[11:16] if len(date) >= 16 else date, str(self._current.get("duration", ""))]
                if self._current.get("slides_count"):
                    meta_bits.append(f"{self._current.get('slides_count')} 页板书")
                self.list_widget.setItemWidget(
                    cur_it,
                    _MeetingListItemWidget(
                        title_str,
                        "  ·  ".join(b for b in meta_bits if b),
                        bool(has_valid_content and ai_md),
                    ),
                )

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

    def _request_agent_summary(self, hint: Optional[QLabel], template_id: Optional[str] = None):
        if not self._current:
            return
        from meeting_copilot.agent_bridge.antigravity_bridge import auto_generate_and_save_minutes

        sdir = Path(str(self._current.get("session_dir", "")))
        sid = str(self._current.get("session_id", ""))
        started = str(self._current.get("date", ""))
        dur = str(self._current.get("duration", ""))
        trans = self._current.get("transcripts") or []
        slides = self._current.get("slides") or []
        pdf = self._current.get("slides_pdf_path")
        tpl_id = str(template_id or self._current.get("template_id") or "general")

        if not hasattr(self, "_auto_gen_inflight"):
            self._auto_gen_inflight = set()
        if sid and sid in self._auto_gen_inflight:
            self._show_toast(tr("hist_tpl_busy"))
            return

        self._current["template_id"] = tpl_id
        msg = (
            "⏳ Generating summary with local Qwen4 LLM (Vulkan GPU)..."
            if is_english()
            else "⏳ 正在调用本地 Qwen4 大模型 (Vulkan GPU) 提炼会议纪要，请稍候..."
        )
        if hint is not None:
            hint.setText(msg)
        else:
            self.lbl_meta.setText(msg)

        if sdir.exists():
            if sid:
                self._auto_gen_inflight.add(sid)
            lang_cur = get_language()

            def _run_gen():
                try:
                    auto_generate_and_save_minutes(
                        session_dir=sdir,
                        session_id=sid,
                        started_at=started,
                        duration_str=dur,
                        transcripts=trans,
                        slides=slides,
                        slides_pdf_path=pdf,
                        language=lang_cur,
                        template_id=tpl_id,
                    )
                finally:
                    if sid:
                        self._auto_gen_inflight.discard(sid)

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
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu{{background-color:{C.bg_surface}; color:{C.ink_primary}; border:1px solid {C.line_strong};"
            f" border-radius:{R.md}px; padding:6px; font-family:{FONT}; font-size:12px;}}"
            f"QMenu::item{{padding:7px 24px 7px 14px; border-radius:{R.xs}px; margin:1px 4px;}}"
            f"QMenu::item:selected{{background-color:{C.accent_tint}; color:{C.accent};}}"
            f"QMenu::item:disabled{{color:{C.ink_disabled};}}"
            f"QMenu::separator{{height:1px; background:{C.line_subtle}; margin:4px 8px;}}"
        )
        act_md = menu.addAction(tr("hist_export_md"))
        act_md.triggered.connect(self._export_markdown)

        act_docx = menu.addAction(tr("hist_export_docx"))
        act_docx.triggered.connect(self._export_docx)

        act_html = menu.addAction(tr("hist_export_html"))
        act_html.triggered.connect(self._export_html)

        act_txt = menu.addAction(tr("hist_export_txt"))
        act_txt.triggered.connect(self._export_txt)

        act_pdf = menu.addAction(tr("hist_export_pdf"))
        act_pdf.triggered.connect(self._export_pdf)

        menu.addSeparator()

        act_copy_all = menu.addAction(tr("hist_export_copy"))
        act_copy_all.triggered.connect(self._copy_minutes)

        act_open_dir = menu.addAction(tr("hist_export_dir"))
        act_open_dir.triggered.connect(self._open_folder)

        menu.exec(self.btn_export.mapToGlobal(QPoint(0, self.btn_export.height() + 4)))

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
                self._bg_toast_requested.emit(f"{tr('hist_export_docx_ok')}：{out_p.name}")
            except Exception as e:
                self._bg_toast_requested.emit(f"{tr('hist_export_docx_fail')}: {str(e)[:40]}")

        threading.Thread(target=_bg_export, daemon=True).start()

    def _export_markdown(self):
        if not self._current:
            return
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_{date_str}.md" if date_str else f"{title}.md"
        path, _ = QFileDialog.getSaveFileName(self, "导出 Markdown 纪要", def_name, "Markdown (*.md)")
        if not path:
            return
        min_content, _ = load_meeting_minutes_content(self._current)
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
                title=str(d.get("title", "会议纪要")),
                started_at=str(d.get("date", "")),
                ended_at=str(d.get("date", "")),
                duration_str=str(d.get("duration", "0秒")),
                transcripts=d.get("transcripts") or [],
                slides=d.get("slides") or [],
                slides_pdf_path=d.get("slides_pdf_path"),
            )
        try:
            Path(path).write_text(content, encoding="utf-8")
            self._show_toast(f"已导出 Markdown 至: {Path(path).name}")
        except Exception as e:
            self._show_toast(f"导出失败: {e}")

    def _export_html(self):
        if not self._current:
            return
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_{date_str}.html" if date_str else f"{title}.html"
        path, _ = QFileDialog.getSaveFileName(self, "导出独立 HTML 会议报告", def_name, "HTML 网页 (*.html)")
        if not path:
            return
        try:
            html_doc = build_standalone_meeting_html(self._current)
            Path(path).write_text(html_doc, encoding="utf-8")
            self._show_toast(f"已导出 HTML 报告至: {Path(path).name}")
        except Exception as e:
            self._show_toast(f"导出失败: {e}")

    def _export_txt(self):
        if not self._current:
            return
        title = self._sanitize_title_for_file(self._current.get("title"))
        date_str = str(self._current.get("date", "")).replace(":", "-").replace(" ", "_")[:16]
        def_name = f"{title}_逐字稿_{date_str}.txt" if date_str else f"{title}_逐字稿.txt"
        path, _ = QFileDialog.getSaveFileName(self, "导出纯文本逐字稿", def_name, "文本文档 (*.txt)")
        if not path:
            return
        lines = [
            f"会议标题: {self._current.get('title', '会议纪要')}",
            f"会议时间: {self._current.get('date', '')}",
            f"会议时长: {self._current.get('duration', '')}",
            f"识别发言人: {len(set(s.get('speaker', '') for s in self._current.get('transcripts', []) if s.get('speaker')))} 人",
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
                sp = s.get("speaker", "发言人")
                tx = s.get("text", "")
                lines.append(f"[{st}] {sp}：{tx}")
                tr = s.get("translation", "")
                if tr:
                    lines.append(f"       (译文) {tr}")
                lines.append("")
        else:
            lines.append("（本场会议未检测到有效语音发言）")
        try:
            Path(path).write_text("\n".join(lines), encoding="utf-8")
            self._show_toast(f"已导出纯文本逐字稿至: {Path(path).name}")
        except Exception as e:
            self._show_toast(f"导出失败: {e}")

    def _export_pdf(self):
        if not self._current:
            return
        pdf_path = self._current.get("slides_pdf_path")
        if not pdf_path or not Path(str(pdf_path)).exists():
            slides = self._current.get("slides") or []
            if not slides:
                self._show_toast("本场会议暂无板书/白板截图，无法生成 PDF")
                return
            sdir = self._current.get("session_dir")
            if sdir and Path(sdir).exists():
                new_pdf = Path(sdir) / "slides_and_whiteboards.pdf"
                try:
                    generate_slides_pdf(slides, new_pdf, self._current.get("title", "会议板书"))
                    pdf_path = str(new_pdf)
                    self._current["slides_pdf_path"] = pdf_path
                except Exception as e:
                    self._show_toast(f"生成 PDF 失败: {e}")
                    return
        title = self._sanitize_title_for_file(self._current.get("title"))
        def_name = f"{title}_板书汇编.pdf"
        target, _ = QFileDialog.getSaveFileName(self, "另存板书 PDF", def_name, "PDF 文档 (*.pdf)")
        if target and pdf_path and Path(pdf_path).exists():
            try:
                shutil.copy2(str(pdf_path), str(target))
                self._show_toast(f"已另存 PDF 至: {Path(target).name}")
            except Exception as e:
                self._show_toast(f"另存失败: {e}")

    def _copy_minutes(self):
        if not self._current:
            return
        md, _ = load_meeting_minutes_content(self._current)
        if not md:
            p = self._current.get("minutes_md_path")
            md = Path(p).read_text(encoding="utf-8") if p and Path(p).exists() else ""
        QApplication.clipboard().setText(md or "")
        self.btn_copy.setText("已复制 ✓")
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
        dlg = _AppleConfirmDialog(self, title, text, confirm_text="确认删除", danger=True, show_disk_option=show_disk_option)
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
        confirmed, del_disk = self._confirm(
            "清空全部会议记录？",
            "仅清空列表，录音、录像与纪要文件仍安全保留在磁盘上。",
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
                self._show_toast("已清空列表并彻底粉碎删除全部磁盘文件")
            else:
                self._show_toast("已清空会议列表")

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

    def mouseReleaseEvent(self, e):
        self._drag_pos = QPoint()

    def mouseDoubleClickEvent(self, e):
        if e.position().y() <= 60:
            self._toggle_max()

    def resizeEvent(self, e):
        super().resizeEvent(e)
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
                self._show_toast(f"启动录制失败: {e}")

    def _make_import_icon(self):
        from PySide6.QtGui import QIcon
        pm = QPixmap(28, 28)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(C.ink_secondary), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Clean minimalist folder-import vector glyph
        path = QPainterPath()
        path.moveTo(4.0, 8.0)
        path.lineTo(11.0, 8.0)
        path.lineTo(13.5, 11.0)
        path.lineTo(24.0, 11.0)
        path.lineTo(24.0, 22.0)
        path.lineTo(4.0, 22.0)
        path.closeSubpath()
        p.drawPath(path)
        p.end()
        pm.setDevicePixelRatio(2.0)
        return QIcon(pm)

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
            self._set_sidebar_meetings_active_style(True)
            n = len(self.history_items)
            self.content_stack.setCurrentIndex(0 if n > 0 else 1)
        else:
            # Switch to global team voiceprint library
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
        self.btn_lang_switch.setText(tr("lang_toggle_btn"))
        self.btn_lang_switch.setToolTip(tr("lang_toggle_tip"))
        self.btn_export.setText(tr("hist_export"))
        self.btn_copy.setText(tr("hist_copy_min"))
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
        self.lbl_speakers_sub = _label(tr("hist_speakers_sub"), 12.5, C_SUB)
        info_col.addWidget(self.lbl_speakers_title)
        info_col.addWidget(self.lbl_speakers_sub)
        head.addLayout(info_col, 1)

        self.btn_speakers_add = QPushButton(tr("hist_speakers_add"))
        self.btn_speakers_add.setFixedHeight(34)
        self.btn_speakers_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_speakers_add.setStyleSheet(
            f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:{R.sm}px;"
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
        self.global_speakers_layout.setContentsMargins(0, 8, 16, 16)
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

        from meeting_copilot.core.speaker_matcher import SpeakerMatcher
        from meeting_copilot.config import SPEAKERS_FILE
        sm = SpeakerMatcher(SPEAKERS_FILE, lazy_model=True)
        enrolled_list = sm.list_enrolled_speakers()

        sec_title = _label(tr("hist_speakers_count", n=len(enrolled_list)), 13.5, C_TEXT, 600)
        self.global_speakers_layout.addWidget(sec_title)

        if not enrolled_list:
            empty_frame = QFrame()
            empty_frame.setObjectName("speakers_empty_card")
            empty_frame.setStyleSheet(
                f"QFrame#speakers_empty_card{{background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{R.lg}px;}}"
            )
            el = QVBoxLayout(empty_frame)
            el.setContentsMargins(40, 56, 40, 56)
            el.setSpacing(12)
            el.setAlignment(Qt.AlignmentFlag.AlignCenter)

            illus = _AppleIllustration("waveform", size=72)
            el.addWidget(illus, 0, Qt.AlignmentFlag.AlignHCenter)

            el.addSpacing(4)
            e_title = _label(tr("hist_speakers_empty_title"), 16, C_TEXT, 700)
            e_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            el.addWidget(e_title, 0, Qt.AlignmentFlag.AlignHCenter)

            e_desc = _label(
                tr("hist_speakers_empty_desc"),
                13, C_SUB, wrap=True
            )
            e_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            e_desc.setFixedWidth(440)
            e_desc.setStyleSheet(e_desc.styleSheet() + " line-height: 165%;")
            el.addWidget(e_desc, 0, Qt.AlignmentFlag.AlignHCenter)

            el.addSpacing(8)
            btn_empty_add = QPushButton(tr("hist_speakers_empty_btn"))
            btn_empty_add.setFixedHeight(36)
            btn_empty_add.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_empty_add.setStyleSheet(
                f"QPushButton{{background:{C.accent}; color:{C.accent_on}; border:none; border-radius:{R.sm}px;"
                f" font-family:{FONT}; font-size:13px; font-weight:600; padding:0 20px;}}"
                f"QPushButton:hover{{background:{C.accent_hover};}}"
            )
            btn_empty_add.clicked.connect(self._prompt_add_speaker_manual)
            el.addWidget(btn_empty_add, 0, Qt.AlignmentFlag.AlignHCenter)

            self.global_speakers_layout.addWidget(empty_frame)
        else:
            for spk in enrolled_list:
                card = self._create_speaker_library_card(spk, sm)
                self.global_speakers_layout.addWidget(card)

        self.global_speakers_layout.addStretch()

    # ---------------------------------------------------------- P0 Media File Import Pipeline
    def _import_media_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择音视频文件导入为会议",
            "",
            "音视频文件 (*.mp3 *.wav *.m4a *.aac *.flac *.mp4 *.mkv *.mov *.avi);;全部文件 (*.*)",
        )
        if not file_path:
            return
        p = Path(file_path)
        if not p.is_file():
            return

        from datetime import datetime
        import shutil, json, subprocess
        from meeting_copilot.config import RECORDINGS_DIR, save_history, load_history

        now_dt = datetime.now()
        sid = f"meeting_{now_dt.strftime('%Y%m%d_%H%M%S')}"
        sdir = RECORDINGS_DIR / sid
        sdir.mkdir(parents=True, exist_ok=True)
        target_wav = sdir / "raw_audio.wav"
        ffmpeg_bin = get_ffmpeg_path()

        self._show_toast("正在导入并转换音视频文件...")

        def _bg_import():
            try:
                import wave
                # 1. Convert to 16kHz mono WAV via ffmpeg
                cmd = [
                    ffmpeg_bin, "-y", "-i", str(p),
                    "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
                    str(target_wav)
                ]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

                # Duration (via stdlib wave, no soundfile dependency)
                dur_sec = 0.0
                try:
                    with wave.open(str(target_wav), "rb") as wf:
                        fr = wf.getframerate() or 16000
                        dur_sec = wf.getnframes() / float(fr)
                except Exception:
                    pass
                dur_str = fmt_ts(dur_sec)

                # Copy original video if video
                if p.suffix.lower() in [".mp4", ".mkv", ".mov", ".avi"]:
                    shutil.copy2(p, sdir / "meeting.mp4")

                init_item = {
                    "session_id": sid,
                    "title": p.stem,
                    "date": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "duration": dur_str,
                    "duration_sec": dur_sec,
                    "session_dir": str(sdir),
                    "raw_audio_path": str(target_wav),
                    "transcripts": [],
                    "slides": [],
                }

                # 2. Silero-VAD + ASR + Speaker Diarization via unified pipeline
                from meeting_copilot.core.asr_engine import refine_full_session_transcripts
                from meeting_copilot.core.speaker_matcher import SpeakerMatcher
                from meeting_copilot.config import SPEAKERS_FILE

                sm = SpeakerMatcher(SPEAKERS_FILE)
                raw_segments = refine_full_session_transcripts(
                    target_wav,
                    speaker_matcher=sm,
                    slides=[],
                ) or []
                init_item["transcripts"] = raw_segments
                slides_list = []

                # Save metadata & history
                (sdir / "metadata.json").write_text(json.dumps(init_item, ensure_ascii=False, indent=2), encoding="utf-8")
                cur_hist = load_history()
                cur_hist.insert(0, init_item)
                save_history(cur_hist)

                # 4. Generate AI minutes
                try:
                    from meeting_copilot.agent_bridge.antigravity_bridge import auto_generate_and_save_minutes
                    auto_generate_and_save_minutes(
                        session_dir=sdir,
                        session_id=sid,
                        started_at=init_item["date"],
                        duration_str=dur_str,
                        transcripts=raw_segments,
                        slides=slides_list
                    )
                except Exception:
                    pass

                self._bg_import_completed.emit(sid)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self._bg_toast_requested.emit(f"导入失败: {str(e)[:30]}")

        threading.Thread(target=_bg_import, daemon=True).start()

    @Slot(str)
    def _on_import_completed(self, sid: str):
        self.history_items = load_history()
        self._load_list(focus_session_id=sid)
        self._show_toast("✓ 会议音视频导入并转写成功！")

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
        p.setPen(QPen(QColor(C.line_strong), 1.0))
        p.drawRoundedRect(r, rad, rad)
