"""Windows DPAPI tabanlı belirteç şifreleme ve gizli veri koruması."""

from __future__ import annotations

import base64
import ctypes
import logging
import sys

logger = logging.getLogger(__name__)

_DPAPI_PREFIX = "dpapi:"
_B64_PREFIX = "b64:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class SecretProtectionError(RuntimeError):
    """Windows DPAPI şifrelemesi başarısız olduğunda fırlatılan hata."""


if sys.platform == "win32":
    import ctypes.wintypes as _wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", _wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        _wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        _wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = _wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(_wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        _wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = _wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _dpapi_protect(raw: bytes) -> bytes:
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "ZenLiveSecret",
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError(f"CryptProtectData başarısız (hata={ctypes.get_last_error()})")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            if blob_out.pbData:
                _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))

    def _dpapi_unprotect(raw: bytes) -> bytes:
        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError(f"CryptUnprotectData başarısız (hata={ctypes.get_last_error()})")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            if blob_out.pbData:
                _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def protect_secret(plaintext: str) -> str:
    """Hassas belirteçleri Windows DPAPI ile korur; Windows'ta başarısız olursa hata fırlatır."""
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")
    if sys.platform == "win32":
        try:
            encrypted = _dpapi_protect(raw)
            return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")
        except Exception as exc:  # pragma: no cover - DPAPI ortam hatası
            logger.error("Windows DPAPI şifreleme başarısız: %s", exc)
            raise SecretProtectionError(f"Windows DPAPI ile sır şifrelenemedi: {exc}") from exc
    return _B64_PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect_secret(ciphertext: str) -> str:
    """`protect_secret` ile saklanmış değeri çözer; çözülemezse boş metin döner."""
    if not ciphertext:
        return ""
    if ciphertext.startswith(_DPAPI_PREFIX):
        if sys.platform != "win32":
            logger.warning("DPAPI verisi Windows dışı platformda çözülemez.")
            return ""
        try:
            blob = base64.b64decode(ciphertext[len(_DPAPI_PREFIX):].encode("ascii"))
            return _dpapi_unprotect(blob).decode("utf-8")
        except Exception as exc:
            logger.warning("DPAPI şifre çözme başarısız: %s", exc)
            return ""
    if ciphertext.startswith(_B64_PREFIX):
        try:
            raw = base64.b64decode(ciphertext[len(_B64_PREFIX):].encode("ascii"))
            return raw.decode("utf-8")
        except Exception as exc:
            logger.warning("Base64 gizli veri çözülemedi: %s", exc)
            return ""
    return ciphertext
