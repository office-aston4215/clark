"""File operations under a list of allowed folders (D-DG, D-EU), one implementation for Core's file tools, the
file_watch trigger and this device app's answers to `FileRequest`. Every path is resolved first (symlinks, junctions,
`..`, `\\\\?\\` and 8.3 names), then must lie inside a listed folder. `answer` runs one operation and returns its result
as data (the keys the phone's `PhoneFiles` gives too), never raising for a refusal or an OS error. An existing file is
replaced only with its current sha256; delete goes to the Recycle Bin when the drive has one."""

import ctypes
import fnmatch
import hashlib
import os
import shutil
from collections.abc import Callable
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path

FILE_READ_PAGE = 100_000  # characters per read page; contracts/device/file_cases.json gives it to the phone's test


class Refused(ValueError):
    """An operation refused before it changed anything; `code` names why (the tool result's code)."""

    def __init__(self, text: str, code: str = "refused"):
        super().__init__(text)
        self.code = code


class PathRefused(Refused):
    """A path outside the allowed folders, or one the root rules keep (D-DQ)."""

    def __init__(self, text: str):
        super().__init__(text, "path_refused")


def _long(path: str) -> str:
    """`path` with 8.3 names expanded; the part that does not exist yet is kept as written."""
    head, tail = path, []
    while head and not os.path.exists(head):
        parent, name = os.path.split(head)
        if parent == head:
            return path
        head, tail = parent, [name, *tail]
    buf = ctypes.create_unicode_buffer(32768)
    if head and ctypes.windll.kernel32.GetLongPathNameW(head, buf, len(buf)):
        head = buf.value
    return os.path.join(head, *tail)


def _resolve(path: str) -> Path:
    try:
        real = os.path.realpath(path)
        for prefix in ("\\\\?\\UNC\\", "\\\\?\\"):  # the extended-length prefix is not part of the name
            if real.startswith(prefix):
                real = ("\\\\" if "UNC" in prefix else "") + real[len(prefix) :]
                break
        return Path(_long(os.path.realpath(real)))
    except OSError:  # an unreachable network path (WinError 64): nothing there to follow, so the plain absolute path
        return Path(os.path.abspath(path))


def inside(path: str, roots: list[str]) -> Path:
    """The resolved `path`, if it lies in one of `roots` (drive roots included); else `PathRefused`."""
    resolved = _resolve(path)
    for root in roots:
        try:
            folder = os.path.normcase(_resolve(root))
            if os.path.commonpath([os.path.normcase(resolved), folder]) == folder:
                return resolved
        except ValueError:  # another drive, or an absolute and a relative path
            continue
    raise PathRefused(f"{path} is outside permissions.paths")


def under_as_written(path: str, root: str) -> bool:
    """`path` is `root` or below it, compared as written, not resolved (a device's folders cannot be resolved on this
    computer, and the database cannot resolve at all): `/` read as `\\`, lowered, never with a `..` segment, a
    prefix only on a segment boundary, an empty root (`''`, `\\`) holds nothing. A junction or 8.3 alias of `root` is
    refused. SQL `path_under` is its twin (`lower`, as here)."""
    p, r = path.replace("/", "\\").lower(), root.replace("/", "\\").lower().rstrip("\\")
    return bool(r) and ".." not in p.split("\\") and (p + "\\").startswith(r + "\\")


FO_DELETE = 3
FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x4, 0x10, 0x40, 0x400


class _QueryInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]


class _FileOp(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _bin_items(path: Path) -> int | None:
    """The item count of the Recycle Bin for the path's drive; None when the drive has no bin (the shell would delete
    without a word otherwise)."""
    info = _QueryInfo(ctypes.sizeof(_QueryInfo))
    if ctypes.windll.shell32.SHQueryRecycleBinW(os.path.splitdrive(str(path))[0] + "\\", ctypes.byref(info)) != 0:
        return None
    return info.i64NumItems


def recycle(path: Path) -> str:
    """How `path` went: "recycled", "unconfirmed" (gone, but the bin count did not rise: perhaps too large for it, so
    deleted permanently), or deleted permanently: "no_bin", "shell_error" (any other refusal). A failed permanent delete
    raises OSError."""
    before = _bin_items(path)
    if before is None:
        _remove(path)
        return "no_bin"
    # no dialog can appear: the shell deletes an item the bin cannot take (D-DQ)
    flags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    op = _FileOp(None, FO_DELETE, str(path) + "\0", None, flags, False, None, None)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code != 0 or path.exists():  # any other refusal: owner ruling, still deleted permanently
        _remove(path)
        return "shell_error"
    after = _bin_items(path)
    # best effort: another process may change the bin at the same moment
    return "recycled" if after is not None and after > before else "unconfirmed"


def _remove(path: Path) -> None:
    """Delete for good; if that fails, say what is left."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            os.remove(path)
    except OSError as e:
        raise OSError(f"{path} could not be deleted ({e}); it is still there, at least in part.") from None


def _is_root(path: Path, roots: list[str]) -> bool:
    """True for an allowed folder itself or a drive root: those are never deleted or moved."""
    return path.parent == path or any(os.path.normcase(path) == os.path.normcase(_resolve(r)) for r in roots)


def _holds_root(path: Path, roots: list[str]) -> bool:
    """True when an allowed folder lies inside `path`: deleting or moving `path` would take it along."""
    return any(
        os.path.normcase(path) != os.path.normcase(r := _resolve(root))
        and os.path.normcase(r).startswith(os.path.normcase(path) + os.sep)
        for root in roots
    )


def _has_reparse_point(path: Path) -> bool:
    """True when the folder or anything under it is a junction or symlink (FILE_ATTRIBUTE_REPARSE_POINT)."""
    paths = [path] + [Path(b, n) for b, dirs, files in os.walk(path) for n in dirs + files]
    return any(os.lstat(p).st_file_attributes & 0x400 for p in paths)


def page(path: Path, offset: int) -> tuple[str, int | None]:
    """Up to FILE_READ_PAGE characters from `offset`, and the next offset (None at the end of the file)."""
    if offset < 0:
        raise ValueError("offset cannot be negative")
    with path.open(encoding="utf-8", errors="replace") as f:
        # characters, not bytes, so the skip reads in chunks (bounded memory) instead of seeking
        for skip in range(offset, 0, -1_000_000):
            want = min(skip, 1_000_000)
            if len(f.read(want)) < want:  # past the end: nothing more to skip (a huge offset must not loop)
                break
        text = f.read(FILE_READ_PAGE)
        more = bool(f.read(1))
    return text, offset + len(text) if more else None


def page_offset(a: dict) -> int:
    try:
        return int(a.get("offset") or 0)
    except (TypeError, ValueError):
        raise ValueError("offset must be a whole number") from None


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def name_match(name: str, glob: str) -> bool:
    """fnmatch on one name: case-folded on Windows (`fnmatch` applies `normcase`), as on the phone."""
    return fnmatch.fnmatch(name, glob)


def _read(path: Path, a: dict, roots: list[str]) -> dict:
    offset = page_offset(a)
    if offset == 0:  # a whole file is read once: the hash is of the very bytes the text comes from
        limit = 4 * FILE_READ_PAGE  # a character is at most 4 bytes, and an invalid byte is one character
        with path.open("rb") as f:
            raw = f.read(limit + 1)
        if len(raw) <= limit:
            text = raw.decode("utf-8", errors="replace")
            if len(text) <= FILE_READ_PAGE:
                return {"text": text, "next": None, "sha256": hashlib.sha256(raw).hexdigest()}
    text, next_offset = page(path, offset)
    return {"text": text, "next": next_offset, "sha256": None}


def _write(path: Path, a: dict, roots: list[str]) -> dict:
    content, append, expected = a["content"], a.get("append") is True, a.get("expected_sha256")
    if not isinstance(content, str) or not isinstance(expected, str | None):
        raise TypeError("content and expected_sha256 must be text")
    data = content.encode("utf-8")  # first: a content that cannot be encoded must not touch the file
    if path.exists():
        if expected is None and not append:  # owner decision Q6: no silent overwrite on any device
            raise Refused(f"{path} already exists; give expected_sha256 from file_read to replace it.", "exists")
        if append or expected is None:
            with path.open(
                "r+b" if expected is not None else "ab"
            ) as f:  # one open: no gap between the check and the write
                if expected is not None:
                    if hashlib.sha256(f.read()).hexdigest() != expected.lower():
                        raise Refused(
                            f"{path} changed since it was read (its sha256 differs); read it again.", "changed"
                        )
                    f.seek(0, os.SEEK_END)
                f.write(data)
        else:  # written whole beside the file, then renamed over it: a failed write leaves the old file
            # Accepted: the rename gives the file a new identity (the folder's inherited ACL and attributes, no
            # alternate data streams or hard links kept) and needs the right to create files in the folder.
            tmp = path.with_name(f".clark-{os.urandom(6).hex()}.tmp")
            try:
                with tmp.open("xb") as f:
                    f.write(data)
                if (
                    _digest(path) != expected.lower()
                ):  # read just before the replace: no wider a window than the open-then-write one was
                    raise Refused(f"{path} changed since it was read (its sha256 differs); read it again.", "changed")
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    elif expected is not None:
        raise Refused(f"{path} no longer exists.", "changed")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as f:
                f.write(data)
        except FileExistsError:
            raise Refused(
                f"{path} already exists; give expected_sha256 from file_read to replace it.", "exists"
            ) from None
    return {"path": str(path), "chars": len(content), "sha256": _digest(path)}


def _list(path: Path, a: dict, roots: list[str]) -> dict:
    pattern = a.get("glob") or "*"
    pp = Path(pattern)
    if pp.drive or pp.root or pp.is_absolute() or ".." in pp.parts:
        raise ValueError("the glob must be relative and without '..'")
    try:
        found = list(path.glob(pattern))
    except (NotImplementedError, ValueError) as e:
        raise ValueError(f"the glob must be relative and without '..' ({e})") from None
    entries = []
    for p in found:
        try:
            inside(str(p), roots)  # a junction inside the folder must not lead out
            st = p.stat()
        except (PathRefused, OSError):  # outside, or gone since the listing
            continue
        folder = p.is_dir()
        entries.append(
            {
                "name": p.relative_to(path).as_posix(),
                "dir": folder,
                "size": None if folder else st.st_size,
                "modified": datetime.fromtimestamp(int(st.st_mtime), UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
    return {"entries": sorted(entries, key=lambda e: e["name"])}


def _search(path: Path, a: dict, roots: list[str]) -> dict:
    glob = a["glob"]
    if not isinstance(glob, str) or not glob or "/" in glob or "\\" in glob:
        raise ValueError("the glob names files, without a folder")
    hits, todo = [], [str(path)]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:  # what an entry is comes with the listing: no stat of its own
                for e in entries:
                    if name_match(e.name, glob):
                        hits.append(e.path)
                    # a junction or link may lead out of the folder: never entered
                    if e.is_dir(follow_symlinks=False) and not e.is_junction():
                        todo.append(e.path)
        except OSError:  # a folder that cannot be listed is passed over
            continue
    return {"matches": sorted(hits)}


def _copy(src: Path, dst: Path, a: dict, roots: list[str]) -> dict:
    if dst.exists() or dst.is_symlink():
        raise Refused(f"{dst} already exists; nothing was copied.", "exists")
    if src.is_dir() and os.path.normcase(dst).startswith(os.path.normcase(src) + os.sep):  # it would copy into itself
        raise Refused(f"{dst} is inside {src}; a folder is not copied into itself.")
    if src.is_dir() and _has_reparse_point(src):  # the copy would take in what the link points to
        raise Refused(f"{src} contains a junction or link; it is not copied.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return {"src": str(src), "dst": str(dst)}


def _move(src: Path, dst: Path, a: dict, roots: list[str]) -> dict:
    if _is_root(src, roots):
        raise PathRefused(f"{src} is an allowed folder itself and is not moved")
    if _holds_root(src, roots):
        raise PathRefused(f"{src} holds an allowed folder and is not moved")
    if dst.exists():
        raise Refused(f"{dst} already exists; nothing was moved.", "exists")
    if src.is_dir() and _has_reparse_point(src):  # a cross-volume move would copy what the link points to
        raise OSError(f"{src} contains a junction or link; it is not moved.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(src, dst)
    return {"src": str(src), "dst": str(dst)}


def _mkdir(path: Path, a: dict, roots: list[str]) -> dict:
    if path.is_file():
        raise Refused(f"{path} is a file.", "exists")
    path.mkdir(parents=True, exist_ok=True)
    return {"path": str(path)}


def _delete(path: Path, a: dict, roots: list[str]) -> dict:
    if _is_root(path, roots):
        raise PathRefused(f"{path} is an allowed folder itself and is not deleted")
    if _holds_root(path, roots):
        raise PathRefused(f"{path} holds an allowed folder and is not deleted")
    return {"path": str(path), "outcome": recycle(path)}


# op: (the arguments naming paths, the function given those paths resolved, then the arguments and the roots)
OPS: dict[str, tuple[tuple[str, ...], Callable[..., dict]]] = {
    "read": (("path",), _read),
    "write": (("path",), _write),
    "list": (("path",), _list),
    "search": (("path",), _search),
    "copy": (("src", "dst"), _copy),
    "move": (("src", "dst"), _move),
    "mkdir": (("path",), _mkdir),
    "delete": (("path",), _delete),
}


def answer(op: str, args: dict, roots: list[str]) -> tuple[bool, dict, str | None]:
    """Runs one operation: (True, its data, None), or (False, {"error": text}, code) for a refusal or an OS error."""
    keys, run = OPS[op]
    try:
        return True, run(*(inside(args[k], roots) for k in keys), args, roots), None
    except KeyError as e:
        return False, {"error": f"Missing argument {e}."}, "invalid_arguments"
    except Refused as e:
        return False, {"error": str(e)}, e.code
    except (ValueError, TypeError) as e:
        return False, {"error": str(e)}, "invalid_arguments"
    except Exception as e:  # noqa: BLE001  OSError, and anything unforeseen (RecursionError...): an answer is always data
        return False, {"error": str(e) or type(e).__name__}, "os_error"
