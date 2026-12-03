"""SHA-256 of what a read opened, so an audit can show the file is unchanged.

A note or a table is one file. A DICOM series is a folder: its hash covers every
file in it, by its path inside the folder, so a renamed, added or removed slice
changes it too. A file's hash is kept while its size and modification time stay
the same, so a series read many times in one question is hashed once.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

_CHUNK = 1 << 20
_lock = threading.Lock()
_cache: dict[tuple[str, int, int], str] = {}


def of_path(path: Path) -> str | None:
    """The hash of a file, or of every file in a folder; None if it is neither."""
    if path.is_file():
        return _file(path)

    if not path.is_dir():
        return None

    combined = hashlib.sha256()

    for item in sorted(found for found in path.rglob("*") if found.is_file()):
        relative = item.relative_to(path).as_posix()
        combined.update(f"{relative}\0{_file(item)}\n".encode())

    return combined.hexdigest()


def of_value(value: object) -> str:
    """The hash of a value as JSON with sorted keys, such as what a tool printed."""
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _file(path: Path) -> str:
    status = path.stat()
    key = (str(path.resolve()), status.st_size, status.st_mtime_ns)

    with _lock:
        known = _cache.get(key)

    if known is not None:
        return known

    hashed = hashlib.sha256()

    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            hashed.update(chunk)

    found = hashed.hexdigest()

    with _lock:
        _cache[key] = found

    return found
