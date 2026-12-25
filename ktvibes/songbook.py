"""Songbook numbers: each prepared song keeps one number for life, like a noraebang book."""
import json
import os
from pathlib import Path
import uuid

FIRST = 10001

def is_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)

def write_json(path: Path, data, *, indent: int | None = None) -> None:
    """Atomically write JSON with a unique temp file so concurrent writers never collide."""
    temporary = path.with_name(f"{path.stem}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

def read(meta_path: Path):
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None

def numbers(cache: Path) -> dict[int, str]:
    """Songbook number -> video id, for every song that has one."""
    found = {}
    for meta_path in cache.glob("*/meta.json"):
        meta = read(meta_path)
        if meta and is_number(meta.get("number")):
            found[meta["number"]] = meta_path.parent.name
    return found

def assign(cache: Path, meta: dict) -> int:
    """Give `meta` the next free number unless it already has one; the caller saves it."""
    if not is_number(meta.get("number")):
        meta["number"] = max(numbers(cache), default=FIRST - 1) + 1
    return meta["number"]

def find(cache: Path, number: int):
    """(video id, meta) for a songbook number, or None."""
    video_id = numbers(cache).get(number)
    if not video_id:
        return None
    meta = read(cache / video_id / "meta.json")
    return (video_id, meta) if meta and meta.get("artist") and meta.get("title") else None

def backfill(cache: Path, prepared) -> None:
    """Number prepared songs that predate the songbook, oldest first. Their timestamps are kept,
    since a song's meta.json time is when it was prepared."""
    paths = sorted(cache.glob("*/meta.json"), key=lambda p: p.stat().st_mtime)
    next_number = max(numbers(cache), default=FIRST - 1) + 1
    for meta_path in paths:
        meta = read(meta_path)
        if not meta or is_number(meta.get("number")) or not (meta.get("artist") and meta.get("title")) or not prepared(meta_path.parent):
            continue
        stat = meta_path.stat()
        meta["number"] = next_number
        next_number += 1
        write_json(meta_path, meta, indent=2)
        os.utime(meta_path, (stat.st_atime, stat.st_mtime))
