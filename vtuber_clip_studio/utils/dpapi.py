"""Windows DPAPI wrapper for securely storing local secrets such as API keys."""

from __future__ import annotations

import base64
import ctypes
import sys

if sys.platform == "win32":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _CRYPTPROTECT_UI_FORBIDDEN = 0x01
    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _bytes_to_blob(data: bytes) -> tuple["_DATA_BLOB", ctypes.Array[ctypes.c_char]]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using Windows DPAPI (or base64 fallback off-Windows)."""
    if not plaintext:
        return ""
    raw = plaintext.encode("utf-8")
    if sys.platform != "win32":
        return "plain:" + base64.b64encode(raw).decode("ascii")

    in_blob, _buf = _bytes_to_blob(raw)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "VtuberClipStudio",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)
    return "dpapi:" + base64.b64encode(encrypted).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a secret string produced by :func:`encrypt_secret`."""
    if not ciphertext:
        return ""
    if ciphertext.startswith("plain:"):
        try:
            return base64.b64decode(ciphertext[6:].encode("ascii")).decode("utf-8")
        except Exception as exc:
            raise ValueError("Invalid encoded secret") from exc

    if not ciphertext.startswith("dpapi:"):
        raise ValueError("Unsupported encrypted secret format")

    if sys.platform != "win32":
        raise ValueError("DPAPI secret cannot be decrypted on a non-Windows platform")

    try:
        encrypted = base64.b64decode(ciphertext[6:].encode("ascii"), validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 DPAPI payload") from exc

    in_blob, _buf = _bytes_to_blob(encrypted)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ValueError("Windows DPAPI CryptUnprotectData failed")
    try:
        raw = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Decrypted secret is not valid UTF-8") from exc
