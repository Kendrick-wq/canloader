"""Read optional PLC login defaults protected by the local Windows account."""

import base64
import ctypes
from ctypes import wintypes
from ipaddress import IPv4Address
import json
import logging
import os


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def decrypt_for_user(encrypted):
    source_buffer = (ctypes.c_ubyte * len(encrypted)).from_buffer_copy(encrypted)
    source = DataBlob(len(encrypted), source_buffer)
    result = DataBlob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    unprotect = crypt.CryptUnprotectData
    unprotect.argtypes = (ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob))
    unprotect.restype = wintypes.BOOL
    if not unprotect(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel = ctypes.WinDLL("kernel32")
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(result.data, result.size).decode("utf-8")
    finally:
        ctypes.memset(result.data, 0, result.size)
        kernel.LocalFree(result.data)


def load_debug_login(path):
    if os.name != "nt":
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
        address = str(IPv4Address(saved["address"]))
        password = decrypt_for_user(base64.b64decode(saved["protected_password"], validate=True))
        if not password or len(password) > 256 or not password.isprintable():
            raise ValueError("invalid debug password")
        return address, password
    except FileNotFoundError:
        return None
    except (KeyError, OSError, TypeError, ValueError):
        logging.warning("Couldn't load the local PLC debug login.")
        return None
