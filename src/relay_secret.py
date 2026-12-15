"""Secure password storage for the GUI Options dialog.

The config file itself never contains the password. On Windows the password is
encrypted with DPAPI (``CryptProtectData``) under the current user account and
stored in a sibling file (``git-relay.toml.secret``), so it survives restarts
without ever being written in plain text. Other systems keep the password in
memory only.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

SECRET_SUFFIX = ".secret"
# Extra DPAPI entropy: a blob copied from another application's data cannot be
# decrypted as a git-relay password.
_ENTROPY = b"git-relay password v1"
_DESCRIPTION = "git-relay relay password"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def secret_path(config_path: Path) -> Path:
    """Return the encrypted-password file that belongs to a config file."""
    config_path = Path(config_path)
    return config_path.with_name(config_path.name + SECRET_SUFFIX)


def is_available() -> bool:
    """True when the platform can store the password encrypted on disk."""
    return os.name == "nt"


if os.name == "nt":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_DataBlob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_DataBlob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _run(data: bytes, protect: bool) -> bytes:
        """Encrypt or decrypt one blob with DPAPI."""
        source = ctypes.create_string_buffer(data, len(data))
        entropy = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
        source_blob = _DataBlob(len(data), ctypes.cast(
            source, ctypes.POINTER(ctypes.c_char)))
        entropy_blob = _DataBlob(len(_ENTROPY), ctypes.cast(
            entropy, ctypes.POINTER(ctypes.c_char)))
        output = _DataBlob()
        if protect:
            ok = _crypt32.CryptProtectData(
                ctypes.byref(source_blob), _DESCRIPTION,
                ctypes.byref(entropy_blob), None, None,
                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        else:
            ok = _crypt32.CryptUnprotectData(
                ctypes.byref(source_blob), None, ctypes.byref(entropy_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        if not ok:
            raise OSError(ctypes.get_last_error(), "DPAPI call failed")
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            _kernel32.LocalFree(output.pbData)


def save_password(config_path: Path, password: str) -> bool:
    """Store the password encrypted, or remove the stored one when empty.

    Returns True when the stored state matches the request. On platforms
    without DPAPI nothing is written and False is returned.
    """
    path = secret_path(config_path)
    if os.name != "nt":
        return not password
    try:
        if not password:
            path.unlink(missing_ok=True)
            return True
        blob = _run(password.encode("utf-8"), protect=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)
        return True
    except (OSError, ValueError):
        return False


def load_password(config_path: Path) -> str:
    """Return the stored password, or "" when none is stored or it is unreadable."""
    if os.name != "nt":
        return ""
    path = secret_path(config_path)
    try:
        return _run(path.read_bytes(), protect=False).decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
