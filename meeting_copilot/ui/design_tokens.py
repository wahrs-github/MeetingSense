# -*- coding: utf-8 -*-
"""
MeetingSense 设计令牌 (Design Tokens) —— "Quiet Studio"
单一事实来源，规则详见项目根目录 DESIGN.md。

用法:
    from meeting_copilot.ui.design_tokens import C, G, T, S, R, M, qss, speaker_color
    label.setStyleSheet(f"color:{C.ink_primary}; font-size:{T.body.size}px;")
    btn.setStyleSheet(qss.button("primary"))

约束: 组件内禁止出现裸色值 / 裸字号 / 裸圆角，一律引用本模块。
"""

from dataclasses import dataclass
from typing import Tuple


# ------------------------------------------------------------------ colors
@dataclass(frozen=True)
class _Light:
    """浅色主题：纪要窗口、对话框（Architectural Gallery Light 高精度冷灰浅色）。"""
    bg_canvas: str = "#FFFFFF"
    bg_surface: str = "#FFFFFF"
    bg_sunken: str = "#F4F5F7"
    bg_hover: str = "#ECEEF2"

    line_subtle: str = "#E6E8EC"
    line_strong: str = "#D5D9E0"

    ink_primary: str = "#1F2329"
    ink_secondary: str = "#5F6368"
    ink_tertiary: str = "#6B7280"
    ink_disabled: str = "#9AA0A6"

    accent: str = "#2563EB"
    accent_hover: str = "#1D4ED8"
    accent_pressed: str = "#1E40AF"
    accent_tint: str = "#EFF6FF"
    accent_on: str = "#FFFFFF"

    rec: str = "#E11D48"
    rec_tint: str = "#FFE4E6"
    success: str = "#16A34A"
    success_tint: str = "#DCFCE7"
    warning: str = "#D97706"
    warning_tint: str = "#FEF3C7"


@dataclass(frozen=True)
class _Glass:
    """纯净冷白悬浮玻璃浮层：会中字幕条、悬浮球、画中画（与主窗口全域统一）。"""
    bg: str = "rgba(255, 255, 255, 0.96)"
    bg_opaque: str = "rgba(255, 255, 255, 0.99)"   # 高对比模式
    border: str = "rgba(15, 23, 42, 0.10)"
    text: str = "#1F2329"
    text_dim: str = "#5F6368"
    chip: str = "#F1F5F9"
    chip_hover: str = "#E2E8F0"
    accent: str = "#2563EB"
    rec: str = "#E11D48"
    success: str = "#16A34A"
    warning: str = "#D97706"


C = _Light()
G = _Glass()

# 发言人色板（同明度同饱和度，Studio 色谱顺序循环）: (主色, 浅色渐变端)
SPEAKER_COLORS: Tuple[Tuple[str, str], ...] = (
    ("#2563EB", "#60A5FA"),  # 靛蓝
    ("#D97706", "#FBBF24"),  # 琥珀
    ("#16A34A", "#4ADE80"),  # 翡翠绿
    ("#BE185D", "#F472B6"),  # 玫瑰品红
    ("#0284C7", "#38BDF8"),  # 天青
    ("#7C3AED", "#A78BFA"),  # 紫罗兰
)


def speaker_color(index: int) -> Tuple[str, str]:
    """按发言人序号取色，循环使用。"""
    return SPEAKER_COLORS[abs(int(index)) % len(SPEAKER_COLORS)]


def speaker_avatar_chars(name: str) -> str:
    """
    Returns clean avatar initials for both Chinese and English names:
    - '发言人 2' / 'Speaker 2' -> '2'
    - 'Alex Chen' -> 'AC', 'Sarah' -> 'S'
    - '张伟' -> '伟'
    """
    import re
    clean = str(name or "").strip()
    if not clean:
        return "1"
    m = re.fullmatch(r"(?:发言人|speaker)\s*(\d+)", clean, flags=re.IGNORECASE)
    if m:
        return m.group(1)
    # Contains CJK characters -> idiomatic last character (given name)
    cjk = [ch for ch in clean if "\u4e00" <= ch <= "\u9fff"]
    if cjk:
        return cjk[-1]
    # Latin / alphanumeric words -> uppercase 1-2 initials
    words = [w for w in re.split(r"[\s._-]+", clean) if w]
    if len(words) >= 2:
        return (words[0][0] + words[-1][0]).upper()
    return clean[0].upper()


# ------------------------------------------------------------- typography
FONT_UI = '"Inter", "Noto Sans SC", "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", sans-serif'
FONT_DISPLAY = '"Inter", "Noto Sans SC", "SF Pro Display", "Segoe UI Variable Display", "Segoe UI Semibold", "Microsoft YaHei UI", sans-serif'
FONT_MONO = '"JetBrains Mono", "Cascadia Code", "Cascadia Mono", "Consolas", monospace'


@dataclass(frozen=True)
class _Type:
    size: float
    weight: int
    line: float  # 行高倍数


@dataclass(frozen=True)
class _Typography:
    display: _Type = _Type(28, 700, 1.25)
    title: _Type = _Type(21, 700, 1.30)
    heading: _Type = _Type(16, 650, 1.35)
    subheading: _Type = _Type(14, 600, 1.40)
    body: _Type = _Type(13.5, 400, 1.70)
    ui: _Type = _Type(13, 500, 1.40)
    caption: _Type = _Type(12, 400, 1.40)
    micro: _Type = _Type(11, 500, 1.30)
    subtitle_live: _Type = _Type(20, 600, 1.45)
    subtitle_trans: _Type = _Type(15, 400, 1.40)


T = _Typography()


# ----------------------------------------------------------------- spacing
@dataclass(frozen=True)
class _Spacing:
    s1: int = 4
    s2: int = 8
    s3: int = 12
    s4: int = 16
    s5: int = 20
    s6: int = 24
    s8: int = 32
    s10: int = 40
    s12: int = 48


S = _Spacing()


# ------------------------------------------------------------------ radius
@dataclass(frozen=True)
class _Radius:
    xs: int = 6
    sm: int = 8
    md: int = 12
    lg: int = 16
    xl: int = 22
    pill: int = 999


R = _Radius()


# ------------------------------------------------------------------ motion
@dataclass(frozen=True)
class _Motion:
    fast: int = 120
    base: int = 200
    slow: int = 320
    pulse: int = 1600

    reduce: bool = False  # 由设置项 reduce_motion 覆盖


M = _Motion()


def duration(ms: int, reduce_motion: bool = False) -> int:
    """遵循“减少动效”开关的动画时长。"""
    return 0 if reduce_motion else ms


# ------------------------------------------------------------------ shadow
# (blur, y_offset, rgba) —— 自绘浮层时按层叠加半透明圆角矩形模拟
ELEVATION = {
    "e1": (2, 1, (31, 29, 26, 15)),
    "e2": (24, 8, (31, 29, 26, 31)),
    "e3": (48, 16, (0, 0, 0, 71)),
}


# --------------------------------------------------------------------- qss
class _Qss:
    """常用组件 QSS 生成器，避免各文件重复拼接长字符串。"""

    @staticmethod
    def button(variant: str = "secondary", radius: int = R.sm) -> str:
        base = (
            f"font-family:{FONT_UI}; font-size:{T.ui.size}px; font-weight:{T.ui.weight};"
            f" border-radius:{radius}px; padding:7px 16px; min-height:20px;"
        )
        if variant == "primary":
            return (
                f"QPushButton{{{base} background:{C.accent}; color:{C.accent_on}; border:none;}}"
                f"QPushButton:hover{{background:{C.accent_hover};}}"
                f"QPushButton:pressed{{background:{C.accent_pressed};}}"
                f"QPushButton:focus{{outline:none; border:2px solid {C.accent_tint};}}"
                f"QPushButton:disabled{{background:rgba(0,0,0,0.04); color:{C.ink_disabled}; border:1px solid {C.line_subtle};}}"
            )
        if variant == "ghost":
            return (
                f"QPushButton{{{base} background:transparent; color:{C.ink_secondary}; border:none;}}"
                f"QPushButton:hover{{background:{C.bg_hover}; color:{C.ink_primary};}}"
                f"QPushButton:pressed{{background:{C.line_subtle};}}"
                f"QPushButton:disabled{{color:{C.ink_disabled}; border:none;}}"
            )
        if variant == "danger":
            return (
                f"QPushButton{{{base} background:transparent; color:{C.rec}; border:1px solid {C.line_strong};}}"
                f"QPushButton:hover{{background:{C.rec_tint}; border-color:{C.rec};}}"
                f"QPushButton:pressed{{background:{C.rec}; color:{C.accent_on};}}"
                f"QPushButton:disabled{{color:{C.ink_disabled}; border:1px solid {C.line_subtle};}}"
            )
        # secondary
        return (
            f"QPushButton{{{base} background:{C.bg_surface}; color:{C.ink_primary};"
            f" border:1px solid {C.line_strong};}}"
            f"QPushButton:hover{{background:{C.bg_hover};}}"
            f"QPushButton:pressed{{background:{C.line_subtle};}}"
            f"QPushButton:disabled{{background:rgba(0,0,0,0.04); color:{C.ink_disabled}; border:1px solid {C.line_subtle};}}"
        )

    @staticmethod
    def input(radius: int = R.sm) -> str:
        return (
            f"QLineEdit{{font-family:{FONT_UI}; font-size:{T.ui.size}px; color:{C.ink_primary};"
            f" background:{C.bg_surface}; border:1px solid {C.line_strong};"
            f" border-radius:{radius}px; padding:7px 12px;"
            f" selection-background-color:{C.accent_tint}; selection-color:{C.ink_primary};}}"
            f"QLineEdit:focus{{border:1px solid {C.accent};}}"
            f"QLineEdit:disabled{{color:{C.ink_disabled}; background:{C.bg_canvas};}}"
        )

    @staticmethod
    def label(kind: str = "body", color: str = C.ink_primary) -> str:
        t = getattr(T, kind)
        family = FONT_MONO if kind == "mono" else (FONT_DISPLAY if kind in ("display", "title", "heading") else FONT_UI)
        return (
            f"color:{color}; font-family:{family}; font-size:{t.size}px;"
            f" font-weight:{t.weight}; background:transparent;"
        )

    @staticmethod
    def card(radius: int = R.md, hover: bool = False) -> str:
        s = (
            f"background:{C.bg_surface}; border:1px solid {C.line_subtle}; border-radius:{radius}px;"
        )
        if hover:
            s += f" QFrame:hover{{border-color:{C.line_strong};}}"
        return s

    @staticmethod
    def chip(fg: str = C.accent, bg: str = C.accent_tint) -> str:
        return (
            f"color:{fg}; background:{bg}; border-radius:{R.pill}px; padding:2px 10px;"
            f" font-family:{FONT_UI}; font-size:{T.micro.size}px; font-weight:{T.micro.weight};"
        )

    @staticmethod
    def glass_panel(radius: int = R.xl) -> str:
        return (
            f"background:{G.bg}; border:1px solid {G.border}; border-radius:{radius}px;"
            f" color:{G.text};"
        )


qss = _Qss()


# ------------------------------------------------------- global application
def global_stylesheet() -> str:
    """应用级基础样式（字体、Tooltip、6px 极简细滚动条、焦点）。"""
    return (
        f"QToolTip{{background:{C.ink_primary}; color:{C.bg_surface}; border:none;"
        f" border-radius:{R.xs}px; padding:5px 9px; font-family:{FONT_UI}; font-size:{T.caption.size}px;}}"
        f"QScrollBar:vertical{{background:transparent; width:6px; margin:0px;}}"
        f"QScrollBar::handle:vertical{{background:{C.line_strong}; border-radius:3px; min-height:36px;}}"
        f"QScrollBar::handle:vertical:hover{{background:{C.ink_tertiary};}}"
        f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{{height:0;}}"
        f"QScrollBar:horizontal{{background:transparent; height:6px; margin:0px;}}"
        f"QScrollBar::handle:horizontal{{background:{C.line_strong}; border-radius:3px; min-width:36px;}}"
        f"QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal{{width:0;}}"
    )


def apply_global_style(app) -> None:
    """在 QApplication 创建后调用一次。"""
    try:
        from PySide6.QtGui import QFont

        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(int(T.ui.size))
        f.setStyleStrategy(
            QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.NoSubpixelAntialias
        )
        app.setFont(f)
    except Exception:
        pass
    existing = app.styleSheet() or ""
    app.setStyleSheet(existing + global_stylesheet())
