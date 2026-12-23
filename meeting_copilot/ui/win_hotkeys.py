# -*- coding: utf-8 -*-
"""
Zero-Dependency Windows Global Hotkey Manager (Win32 RegisterHotKey)
Replaces LGPL pynput with native ctypes user32 RegisterHotKey + Qt nativeEventFilter.
Default shortcuts (active when app is running):
  - Ctrl+Alt+P : Pause / Resume meeting recording
  - Ctrl+Alt+S : Manual Whiteboard / Screen PPT snapshot
  - Ctrl+Alt+M : Mark Highlight Bookmark at current timestamp
"""

import ctypes
import sys
from typing import Callable, Dict, Optional, Tuple
from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000

if sys.platform == "win32":
    from ctypes import wintypes as _wintypes
    _user32 = ctypes.windll.user32
    _user32.RegisterHotKey.argtypes = [_wintypes.HWND, ctypes.c_int, _wintypes.UINT, _wintypes.UINT]
    _user32.RegisterHotKey.restype = _wintypes.BOOL
    _user32.UnregisterHotKey.argtypes = [_wintypes.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = _wintypes.BOOL


class GlobalHotkeyManager(QAbstractNativeEventFilter):
    """Registers system-wide Windows hotkeys cleanly and unregisters them on shutdown."""

    def __init__(self):
        super().__init__()
        self._callbacks: Dict[int, Callable[[], None]] = {}
        self._registered_ids: set[int] = set()
        self._next_id: int = 9100
        self._installed: bool = False

    def register(self, modifiers: int, vk: int, callback: Callable[[], None]) -> Optional[int]:
        """Registers a Win32 hotkey. Returns hotkey_id on success, or None if unavailable."""
        if sys.platform != "win32":
            return None
        hk_id = self._next_id
        self._next_id += 1
        try:
            ok = ctypes.windll.user32.RegisterHotKey(None, hk_id, modifiers | MOD_NOREPEAT, vk)
            if ok:
                self._callbacks[hk_id] = callback
                self._registered_ids.add(hk_id)
                return hk_id
        except Exception:
            pass
        return None

    def register_defaults(
        self,
        on_pause: Callable[[], None],
        on_snap: Callable[[], None],
        on_bookmark: Callable[[], None],
    ) -> Dict[str, Optional[int]]:
        """Registers Ctrl+Alt+P (pause), Ctrl+Alt+S (snap), Ctrl+Alt+M (bookmark)."""
        mods = MOD_CONTROL | MOD_ALT
        return {
            "pause": self.register(mods, ord("P"), on_pause),
            "snap": self.register(mods, ord("S"), on_snap),
            "bookmark": self.register(mods, ord("M"), on_bookmark),
        }

    def install(self, app) -> None:
        if app is not None and not self._installed:
            try:
                app.installNativeEventFilter(self)
                self._installed = True
            except Exception:
                pass

    def unregister_all(self, app=None) -> None:
        if app is not None and self._installed:
            try:
                app.removeNativeEventFilter(self)
            except Exception:
                pass
            self._installed = False
        if sys.platform == "win32":
            for hk_id in list(self._registered_ids):
                try:
                    ctypes.windll.user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
        self._registered_ids.clear()
        self._callbacks.clear()

    def nativeEventFilter(self, eventType, message) -> Tuple[bool, int]:
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    hk_id = int(msg.wParam)
                    cb = self._callbacks.get(hk_id)
                    if cb is not None:
                        cb()
                        return True, 0
            except Exception:
                pass
        return False, 0
