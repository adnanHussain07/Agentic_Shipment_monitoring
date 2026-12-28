"""Files and folders that only the account that made them can open."""

import ctypes
import os
import stat
import subprocess
import sys
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path


class NotPrivate(RuntimeError):
    """Another account can read or change it, or that couldn't be ruled out."""


if sys.platform == "win32":
    _OWNER, _ACCESS, _PROTECTED = 0x1, 0x4, 0x80000000

    @lru_cache
    def _user() -> str:
        whoami = Path(os.environ["SYSTEMROOT"]) / "System32" / "whoami.exe"
        # note: the sid, because a name can be ambiguous
        line = subprocess.run(  # noqa: S603
            [str(whoami), "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
        return line.strip().rsplit(",", 1)[1].strip('"')

    def _security() -> ctypes.WinDLL:
        return ctypes.WinDLL("advapi32", use_last_error=True)

    def _descriptor(text: str) -> ctypes.c_void_p:
        found = ctypes.c_void_p()
        if not _security().ConvertStringSecurityDescriptorToSecurityDescriptorW(
            text, 1, ctypes.byref(found), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return found

    def _text(descriptor: object, parts: int) -> str:
        text = ctypes.c_wchar_p()
        if not _security().ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, parts, ctypes.byref(text), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return text.value or ""

    def _wanted(path: Path) -> str:
        # note: P means nothing is inherited. what is made inside a folder gets the same access
        inherit = "OICI" if path.is_dir() else ""
        return f"D:P(A;{inherit};FA;;;{_user()})"

    def _restrict(path: Path) -> None:
        # note: the whole list at once. icacls keeps entries that the folder passed on unmarked
        if not _security().SetFileSecurityW(
            str(path), wintypes.DWORD(_ACCESS | _PROTECTED), _descriptor(_wanted(path))
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def _is_private(path: Path) -> bool:
        found, size = ctypes.create_string_buffer(65536), wintypes.DWORD()
        if not _security().GetFileSecurityW(
            str(path), _OWNER | _ACCESS, found, len(found), ctypes.byref(size)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        # note: windows has short names for some accounts, so both sides go through it
        ours = {_text(_descriptor(f"O:{sid}"), _OWNER) for sid in (_user(), "BA")}
        now, wanted = _text(found, _ACCESS), _text(_descriptor(_wanted(path)), _ACCESS)
        # note: the owner can always change the access. files made as admin belong to the group
        return (
            _text(found, _OWNER) in ours
            and now.startswith("D:P")
            and now[now.find("(") :] == wanted[wanted.find("(") :]
        )

else:

    def _restrict(path: Path) -> None:
        path.chmod(0o700 if path.is_dir() else 0o600)

    def _is_private(path: Path) -> bool:
        found = path.stat()
        return found.st_uid == os.geteuid() and not stat.S_IMODE(found.st_mode) & 0o077


def check_private(path: Path) -> None:
    try:
        private = _is_private(path)
    except (OSError, subprocess.SubprocessError, LookupError) as exc:
        raise NotPrivate(path.name) from exc
    if not private:
        raise NotPrivate(path.name)


def make_private(path: Path) -> None:
    """Sets the access and reads it back, some drives accept a change and ignore it."""
    try:
        _restrict(path)
    except (OSError, subprocess.SubprocessError, LookupError) as exc:
        raise NotPrivate(path.name) from exc
    check_private(path)
