"""Phase 75 – a key that works anywhere in Windows (Ctrl+Alt+T → Copy text from the screen), with Windows' own
RegisterHotKey. The message arrives in the app's message queue and is read by a Qt native-event filter. When another
program already owns the key, registering fails – the app says so once and the key works only inside the app.
Not Windows: nothing is registered (the key still works inside the app)."""
from __future__ import annotations

import sys

from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
HOTKEY_ID = 0x5544          # ("UD")


class GlobalHotkey(QAbstractNativeEventFilter):
    def __init__(self, callback, vk: int = ord("T"), mods: int = MOD_CONTROL | MOD_ALT):
        super().__init__()
        self.callback = callback
        self.vk, self.mods = vk, mods
        self.ok = False

    def register(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            self.ok = bool(ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID, self.mods | MOD_NOREPEAT, self.vk))
        except Exception:  # noqa: BLE001
            self.ok = False
        return self.ok

    def unregister(self) -> None:
        if self.ok and sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID)
            except Exception:  # noqa: BLE001
                pass
        self.ok = False

    def nativeEventFilter(self, event_type, message):
        if self.ok and event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.callback()
                    return True, 0
            except Exception:  # noqa: BLE001
                pass
        return False, 0
