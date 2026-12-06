"""Przenoszenie dat pliku z oryginału na wynik – żeby sortowanie po dacie w Eksploratorze
wyglądało tak samo jak przy oryginałach.

- data modyfikacji: os.utime (wszystkie systemy),
- data utworzenia: tylko Windows, przez SetFileTime (Python nie ma na to funkcji).
"""

from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime, timezone

log = logging.getLogger("gyvt.filetimes")


def source_times(path: str | os.PathLike) -> tuple[float, float | None]:
    """(data modyfikacji, data utworzenia albo None, jeśli system jej nie podaje)."""
    st = os.stat(path)
    created = getattr(st, "st_birthtime", None)
    if created is None and sys.platform == "win32":
        created = st.st_ctime  # na Windows st_ctime = data utworzenia
    return st.st_mtime, created


def copy_times(src: str | os.PathLike, dst: str | os.PathLike) -> None:
    mtime, created = source_times(src)
    os.utime(dst, (time.time(), mtime))
    if created is not None and sys.platform == "win32":
        if not _set_creation_time_windows(dst, created):
            log.debug("Nie udało się ustawić daty utworzenia: %s", dst)


def iso_utc(ts: float) -> str:
    """Format znacznika creation_time w MP4/MKV."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _set_creation_time_windows(path: str | os.PathLike, ts: float) -> bool:
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create_file.restype = wintypes.HANDLE
        set_file_time = kernel32.SetFileTime
        set_file_time.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                                  ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
        set_file_time.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]

        FILE_WRITE_ATTRIBUTES = 0x0100
        SHARE_ALL = 0x1 | 0x2 | 0x4
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
        invalid = ctypes.c_void_p(-1).value

        handle = create_file(str(path), FILE_WRITE_ATTRIBUTES, SHARE_ALL, None, OPEN_EXISTING,
                             FILE_FLAG_BACKUP_SEMANTICS, None)
        if not handle or handle == invalid:
            return False
        try:
            ft = int(ts * 10_000_000) + 116_444_736_000_000_000  # od 1601-01-01 w setkach ns
            created = wintypes.FILETIME(ft & 0xFFFFFFFF, ft >> 32)
            return bool(set_file_time(handle, ctypes.byref(created), None, None))
        finally:
            close_handle(handle)
    except Exception:  # nigdy nie przerywaj kodowania z powodu daty
        log.exception("SetFileTime nie powiódł się")
        return False
