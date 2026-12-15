# -*- coding: utf-8 -*-
"""
Windows 11 DWM Window Styling Utilities
Removes the ugly Windows 11 automatic gray rectangular window border (DWMWA_BORDER_COLOR)
and non-client shadow from custom shaped translucent PySide6 widgets.
"""

import sys


def _resolve_native_hwnd(widget):
    """Return a 64-bit safe wintypes.HWND for realized/top-level widgets, or None."""
    if sys.platform != "win32" or widget is None:
        return None
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and app.platformName() == "offscreen":
            return None
        if not widget.isWindow():
            return None
        from ctypes import wintypes
        hwnd_val = int(widget.winId())
        if not hwnd_val:
            return None
        return wintypes.HWND(hwnd_val)
    except Exception:
        return None


def remove_win11_border(widget) -> None:
    """
    Completely removes Windows 11 DWM 1px rectangular border and shadow halo
    around frameless translucent widgets (like the floating ball and pills).
    """
    hwnd = _resolve_native_hwnd(widget)
    if hwnd is None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        # 1. Disable Non-Client Rendering policy
        DWMWA_NCRENDERING_POLICY = 2
        DWMNCRP_DISABLED = 1
        policy = ctypes.c_int(DWMNCRP_DISABLED)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_NCRENDERING_POLICY, ctypes.byref(policy), ctypes.sizeof(policy)
        )

        # 2. Set Windows 11 Corner Preference to DO NOT ROUND (1) so OS doesn't draw a rounded box
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_DONOTROUND = 1
        corner_pref = ctypes.c_int(DWMWCP_DONOTROUND)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref)
        )

        # 3. Set Windows 11 Border Color to DWMWA_COLOR_NONE (0xFFFFFFFE)
        DWMWA_BORDER_COLOR = 34
        DWMWA_COLOR_NONE = 0xFFFFFFFE
        border_col = ctypes.c_uint(DWMWA_COLOR_NONE)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border_col), ctypes.sizeof(border_col)
        )
    except Exception:
        pass


def enable_click_through(widget) -> None:
    """Enables OS-level mouse click-through (WS_EX_TRANSPARENT) on Windows."""
    hwnd = _resolve_native_hwnd(widget)
    if hwnd is None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_LAYERED = 0x00080000

        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        user32.SetWindowLongW.restype = wintypes.LONG

        cur_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, cur_style | WS_EX_TRANSPARENT | WS_EX_LAYERED)
    except Exception:
        pass
