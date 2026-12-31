"""The Main PC's folders for the apps' folder picker (E-14): names of folders only, one level at a time, from the user's
own folders and the local drives. No file is named, nothing is opened, and no link or network path is followed."""

import asyncio
import ctypes
import os
import re
import winreg
from pathlib import Path

from clark.common.text import printable
from clark.kernel.db import Db
from clark.ui_api import ops

LIMIT = 500  # folders one answer names
REMOTE = 4  # GetDriveTypeW's DRIVE_REMOTE
_SHELL = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"  # OneDrive moves some of them
_KNOWN = {
    "Desktop": "Desktop",
    "Documents": "Personal",
    "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "Pictures": "My Pictures",
}


class Folder(ops.Args):
    path: str | None = None  # none: the starting places


def _user_folders() -> list[tuple[str, str]]:
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL) as key:
            for name, value in _KNOWN.items():
                try:
                    out.append((name, os.path.expandvars(str(winreg.QueryValueEx(key, value)[0]))))
                except OSError:  # this one is not set
                    continue
    except OSError:
        pass
    return [*out, ("Home folder", str(Path.home()))]


def _local(path: str) -> bool:
    """On a drive of this computer: a mapped network drive would hang, or leave the computer."""
    return bool(re.match(r"[A-Za-z]:[\\/]", path)) and ctypes.windll.kernel32.GetDriveTypeW(path[:2] + "\\") != REMOTE


def _linked(path: Path) -> bool:
    return any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))


def places() -> dict:
    found = [(n, p) for n, p in _user_folders() if _local(p) and os.path.isdir(p)]
    drives = [d for d in os.listdrives() if _local(d) and os.path.isdir(d)]
    rows = [*found, *((d.rstrip("\\"), d) for d in drives)]
    return {"path": None, "parent": None, "folders": [{"name": n, "path": p} for n, p in rows]}


def listing(path: str) -> dict:
    """The folders in `path`; OpError for a path the picker does not open."""
    if "\0" in path or not _local(path) or ".." in re.split(r"[\\/]", path):
        raise ops.OpError("invalid", "Only a full path on a local drive, such as C:\\Users, can be opened.")
    here = Path(path)
    try:
        if _linked(here):
            raise ops.OpError("refused", f"{printable(path, newlines=False)} is a link, and links are not followed.")
        with os.scandir(here) as entries:
            # Windows hides the system's own folders, and so does the picker
            names = [
                e.name
                for e in entries
                if e.is_dir(follow_symlinks=False)
                and not (e.is_symlink() or e.is_junction())
                and e.stat(follow_symlinks=False).st_file_attributes & 0x6 == 0  # hidden, system
            ]
    except PermissionError:
        raise ops.OpError("refused", "Windows denies access to this folder.") from None
    except OSError:
        raise ops.OpError("not_found", f"{printable(path, newlines=False)} is not a folder that can be read.") from None
    names.sort(key=str.casefold)
    return {
        "path": str(here),
        "parent": None if here.parent == here else str(here.parent),
        "folders": [{"name": n, "path": str(here / n)} for n in names[:LIMIT]],
        "more": len(names) > LIMIT,
    }


@ops.op("folders.list", Folder, wakes=False)
async def folders_list(db: Db, args: Folder, caller: ops.Caller) -> dict:
    return await asyncio.to_thread(places if args.path is None else lambda: listing(args.path or ""))
