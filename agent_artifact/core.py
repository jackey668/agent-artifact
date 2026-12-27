"""Portable artifact manifests with fail-closed path and digest checks."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Iterable

SCHEMA = "agent-artifact/v1"
MAX_FILES = 10_000
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
CHUNK = 1024 * 1024
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{n}" for prefix in ("COM", "LPT") for n in "123456789¹²³"
}
_REPARSE_POINT = 0x400


class ArtifactError(ValueError):
    """Invalid manifest, unsafe path, or unstable input."""


def canonical(value: object) -> bytes:
    """The canonical UTF-8 encoding used for manifest identity."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def pretty(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, indent=2, allow_nan=False)


def portable_path(value: str) -> str:
    """Accept an explicit portable POSIX-style relative path, not a glob."""
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ArtifactError("invalid relative path")
    if unicodedata.normalize("NFC", value) != value:
        raise ArtifactError("path must use NFC Unicode")
    parts = value.split("/")
    for part in parts:
        if (part in ("", ".", "..") or part.endswith((".", " "))
                or len(part.encode("utf-8", errors="surrogatepass")) > 255
                or any(ch in '<>:"\\|?*' or unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in part)
                or part.split(".", 1)[0].rstrip(" ").upper() in _DEVICES):
            raise ArtifactError(f"unsafe relative path: {value!r}")
    return value


def _paths(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    # Directory prefixes matter too: A/x and a/y collide on some filesystems.
    prefixes: dict[str, str] = {}
    for value in values:
        value = portable_path(value)
        if len(result) >= MAX_FILES:
            raise ArtifactError("too many files")
        key = value.casefold()
        if key in seen:
            raise ArtifactError(f"duplicate or case-folding path collision: {value!r}")
        parts = value.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            prior = prefixes.setdefault(prefix.casefold(), prefix)
            if prior != prefix:
                raise ArtifactError(f"case-folding directory collision: {prefix!r}")
        seen.add(key)
        result.append(value)
    if not result:
        raise ArtifactError("select at least one file")
    for value in result:
        parts = value.split("/")
        if any("/".join(parts[:i]).casefold() in seen for i in range(1, len(parts))):
            raise ArtifactError(f"path is both a file and a directory: {value!r}")
    return sorted(result)


def _safe_type(info: os.stat_result, directory: bool = False) -> bool:
    return ((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and not (getattr(info, "st_file_attributes", 0) & _REPARSE_POINT))


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextlib.contextmanager
def _open_windows_file(path: Path):
    """Open the final component itself with a Win32 handle, not its target.

    Windows path lstat can report cached timestamps while fstat queries the
    opened file. Avoid comparing those different metadata sources. Inspect
    reparse attributes and regular-file type on the opened handle itself.
    Parent directories still require the documented cooperative-root policy.
    """
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation", wintypes.FILETIME),
            ("access", wintypes.FILETIME),
            ("write", wintypes.FILETIME),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                          wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    get_info = kernel.GetFileInformationByHandle
    get_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(FileInformation))
    get_info.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # GENERIC_READ, FILE_SHARE_READ: refuse concurrent write/delete handles.
    # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT: do not follow the final link.
    handle = open_file(str(path), 0x80000000, 0x1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = FileInformation()
        if not get_info(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & (_REPARSE_POINT | 0x10):  # FILE_ATTRIBUTE_DIRECTORY
            raise ArtifactError("not a regular non-reparse file")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        handle = None  # fd now owns the Win32 handle
        try:
            actual = os.fstat(fd)
            if not _safe_type(actual):
                raise ArtifactError("not a regular non-reparse file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                yield stream, actual
        finally:
            os.close(fd)
    finally:
        if handle is not None:
            close(handle)


@contextlib.contextmanager
def _open_relative(root: Path, path: str):
    """Open only regular files; POSIX uses descriptor-relative no-follow opens.

    On Windows the final component is opened with a no-follow native handle;
    other platforms use lstat and identity checks. A cooperative local root
    is required in both cases: this is not a sandbox.
    """
    parts = path.split("/")
    dir_flags = getattr(os, "O_DIRECTORY", 0)
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if dir_flags and no_follow and os.open in os.supports_dir_fd:
        with contextlib.ExitStack() as stack:
            fd = os.open(root, os.O_RDONLY | dir_flags | no_follow)
            stack.callback(os.close, fd)
            if not _safe_type(os.fstat(fd), directory=True):
                raise ArtifactError("root is not a directory")
            for part in parts[:-1]:
                fd = os.open(part, os.O_RDONLY | dir_flags | no_follow, dir_fd=fd)
                stack.callback(os.close, fd)
                if not _safe_type(os.fstat(fd), directory=True):
                    raise ArtifactError(f"unsafe directory in {path!r}")
            selected = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            if not _safe_type(selected):
                raise ArtifactError(f"not a regular file: {path!r}")
            # Nonblocking prevents hanging if a selected file races into a FIFO.
            file_fd = os.open(parts[-1], os.O_RDONLY | no_follow | getattr(os, "O_NONBLOCK", 0),
                              dir_fd=fd)
            stack.callback(os.close, file_fd)
            info = os.fstat(file_fd)
            if not _safe_type(info) or _signature(info) != _signature(selected):
                raise ArtifactError(f"file changed before open: {path!r}")
            with os.fdopen(file_fd, "rb", closefd=False) as stream:
                yield stream, info
    else:
        current = root
        root_info = current.lstat()
        if not _safe_type(root_info, directory=True):
            raise ArtifactError("root is not a real directory")
        for part in parts[:-1]:
            current = current / part
            if not _safe_type(current.lstat(), directory=True):
                raise ArtifactError(f"unsafe directory in {path!r}")
        current = current / parts[-1]
        info = current.lstat()
        if not _safe_type(info):
            raise ArtifactError(f"not a regular file: {path!r}")
        if os.name == "nt":
            with _open_windows_file(current) as opened:
                yield opened
            return
        with current.open("rb") as stream:
            actual = os.fstat(stream.fileno())
            if not _safe_type(actual) or _signature(actual) != _signature(info):
                raise ArtifactError(f"file changed before open: {path!r}")
            yield stream, actual


def _root(value: str | os.PathLike[str]) -> Path:
    root = Path(os.path.abspath(value))
    try:
        if not _safe_type(root.lstat(), directory=True):
            raise ArtifactError("root must be a real directory, not a link or reparse point")
    except OSError as exc:
        raise ArtifactError("cannot inspect root directory") from exc
    return root


def hash_file(root: str | os.PathLike[str], relative: str) -> dict:
    """Return the size and SHA-256 for a selected regular file."""
    path = portable_path(relative)
    base = _root(root)
    try:
        with _open_relative(base, path) as (stream, before):
            digest = hashlib.sha256()
            size = 0
            for chunk in iter(lambda: stream.read(CHUNK), b""):
                size += len(chunk)
                digest.update(chunk)
            after = os.fstat(stream.fileno())
            if _signature(before) != _signature(after) or size != before.st_size:
                raise ArtifactError(f"file changed while reading: {path!r}")
        return {"path": path, "size": size, "sha256": digest.hexdigest()}
    except OSError as exc:
        raise ArtifactError(f"cannot safely read {path!r}: {exc.strerror or type(exc).__name__}") from exc


def _hex(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _metadata(label: object, parent: object) -> None:
    if (label is not None and (not isinstance(label, str) or not label.strip()
                              or len(label.encode("utf-8", errors="surrogatepass")) > 256
                              or any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in label))):
        raise ArtifactError("label must be nonblank, at most 256 UTF-8 bytes, with no control characters")
    if parent is not None and not _hex(parent):
        raise ArtifactError("parent must be a lowercase SHA-256 digest")


def _identity(payload: dict) -> str:
    return hashlib.sha256(canonical(payload)).hexdigest()


def create_manifest(root: str | os.PathLike[str], paths: Iterable[str], *,
                    label: str | None = None, parent: str | None = None) -> dict:
    """Hash the selected files; unselected files are intentionally excluded."""
    _metadata(label, parent)
    base = _root(root)
    records = [hash_file(base, path) for path in _paths(paths)]
    payload = {"schema": SCHEMA, "label": label, "parent": parent, "files": records}
    manifest = {**payload, "manifest_id": _identity(payload)}
    validate_manifest(manifest)
    return manifest


def validate_manifest(value: object) -> dict:
    """Validate schema and self-consistency, not an author's identity."""
    if (not isinstance(value, dict) or set(value) != {"schema", "label", "parent", "files", "manifest_id"}
            or value["schema"] != SCHEMA):
        raise ArtifactError("unknown or malformed manifest schema")
    _metadata(value["label"], value["parent"])
    files = value["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ArtifactError("files must be a bounded nonempty list")
    for row in files:
        if (not isinstance(row, dict) or set(row) != {"path", "size", "sha256"}
                or not isinstance(row["path"], str) or type(row["size"]) is not int
                or row["size"] < 0 or not _hex(row["sha256"])):
            raise ArtifactError("invalid file record")
    if [row["path"] for row in files] != _paths(row["path"] for row in files):
        raise ArtifactError("file records must use canonical path order")
    expected = _identity({key: val for key, val in value.items() if key != "manifest_id"})
    if not _hex(value["manifest_id"]) or value["manifest_id"] != expected:
        raise ArtifactError("manifest identity does not match its payload")
    if len(pretty(value).encode("ascii")) + 1 > MAX_MANIFEST_BYTES:
        raise ArtifactError("manifest exceeds size limit")
    return value


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ArtifactError(f"invalid JSON constant: {value}")


def read_manifest(path: str | os.PathLike[str]) -> dict:
    """Bounded strict JSON reader."""
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ArtifactError("manifest exceeds size limit")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
    except ArtifactError:
        raise
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise ArtifactError(f"cannot read manifest: {type(exc).__name__}") from exc
    return validate_manifest(value)


def verify_manifest(root: str | os.PathLike[str], manifest: dict) -> dict:
    """Check each declared file. Undeclared files do not affect this verdict."""
    value = validate_manifest(manifest)
    base = _root(root)
    findings = []
    for record in value["files"]:
        try:
            actual = hash_file(base, record["path"])
            state = "ok" if actual == record else "changed"
            findings.append({"path": record["path"], "status": state,
                             "actual_size": actual["size"], "actual_sha256": actual["sha256"]})
        except ArtifactError as exc:
            findings.append({"path": record["path"], "status": "unreadable", "reason": str(exc)})
    return {"manifest_id": value["manifest_id"], "verified": all(
        item["status"] == "ok" for item in findings), "files": findings}


def diff_manifests(old: dict, new: dict) -> dict:
    """Describe added, removed and byte-changed paths, plus direct parent link."""
    old, new = validate_manifest(old), validate_manifest(new)
    a = {row["path"]: row for row in old["files"]}
    b = {row["path"]: row for row in new["files"]}
    shared = sorted(set(a) & set(b))
    return {"old_id": old["manifest_id"], "new_id": new["manifest_id"],
            "parent_matches": new["parent"] == old["manifest_id"],
            "added": [b[path] for path in sorted(set(b) - set(a))],
            "removed": [a[path] for path in sorted(set(a) - set(b))],
            "changed": [{"path": path, "before": a[path], "after": b[path]}
                        for path in shared if a[path] != b[path]],
            "unchanged": [path for path in shared if a[path] == b[path]]}
