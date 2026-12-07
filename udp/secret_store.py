"""Passwords and keys in settings.json are stored encrypted on Windows (DPAPI: tied to your Windows account,
so another user of the PC – or someone who copies the file to another PC – can't read them).

In memory the app works with the plain values; only the file on disk holds "dpapi:…". Old plain values are
read as they are and get encrypted on the next save. If decrypting fails (the file came from another PC or
account), the value is empty and has to be typed again – nothing crashes.
On other systems (tests on Linux) values are stored as they are."""
from __future__ import annotations

import base64
import sys

PREFIX = "dpapi:"


class _DPAPI:
    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
        self.ct, self.Blob = ctypes, Blob
        c32 = ctypes.WinDLL("crypt32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        args = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                wintypes.DWORD, ctypes.POINTER(Blob)]
        self.protect_f = c32.CryptProtectData
        self.protect_f.argtypes, self.protect_f.restype = args, wintypes.BOOL
        self.unprotect_f = c32.CryptUnprotectData
        self.unprotect_f.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p] + args[2:]
        self.unprotect_f.restype = wintypes.BOOL
        self.free = k32.LocalFree
        self.free.argtypes, self.free.restype = [ctypes.c_void_p], ctypes.c_void_p

    def _call(self, fn, data: bytes, *mid) -> bytes:
        ct = self.ct
        buf = ct.create_string_buffer(data, len(data))
        inp = self.Blob(len(data), ct.cast(buf, ct.POINTER(ct.c_char)))
        out = self.Blob()
        if not fn(ct.byref(inp), *mid, None, None, None, 0x1, ct.byref(out)):   # 0x1 = no UI
            raise OSError(ct.get_last_error(), "DPAPI failed")
        try:
            return ct.string_at(out.pbData, out.cbData)
        finally:
            self.free(ct.cast(out.pbData, ct.c_void_p))

    def encrypt(self, data: bytes) -> bytes:
        return self._call(self.protect_f, data, "Universal Downloader Pro")

    def decrypt(self, data: bytes) -> bytes:
        return self._call(self.unprotect_f, data, None)


_backend = None


def backend():
    """The encryption in use (None = values stay as they are)."""
    global _backend
    if _backend is None:
        _backend = False
        if sys.platform == "win32":
            try:
                _backend = _DPAPI()
            except Exception:  # noqa: BLE001
                _backend = False
    return _backend or None


def protect(value: str) -> str:
    if not value or value.startswith(PREFIX):
        return value
    b = backend()
    if b is None:
        return value
    try:
        return PREFIX + base64.b64encode(b.encrypt(value.encode("utf-8"))).decode("ascii")
    except Exception:  # noqa: BLE001 – never lose a setting over this: keep it as it was
        import logging
        logging.getLogger(__name__).warning("DPAPI encryption failed – a secret is stored unencrypted (G15)")
        return value


def unprotect(value: str) -> str:
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return value
    b = backend()
    if b is None:
        return ""
    try:
        return b.decrypt(base64.b64decode(value[len(PREFIX):])).decode("utf-8")
    except Exception:  # noqa: BLE001 – another PC / Windows account: has to be typed again
        return ""


def works() -> str:
    """For the self-test."""
    b = backend()
    if b is None:
        return "not used on this system"
    if unprotect(protect("check ✓")) != "check ✓":
        raise RuntimeError("encrypt / decrypt round trip failed")
    return "Windows DPAPI"
