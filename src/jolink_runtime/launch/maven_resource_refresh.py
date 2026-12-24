"""Refresh existing one-to-one Maven resources without reconstructing a reactor."""

import hashlib
from pathlib import Path
import time
from uuid import uuid4

from .source_selection import SourceSelection


def _mapping(source, sets):
    matches = []
    for spec in sets:
        root = Path(spec["directory"])
        if source.is_relative_to(root) and SourceSelection(spec).accepts(source.relative_to(root).as_posix()):
            matches.append(spec)
    if len(matches) != 1 or "prepared" not in matches[0]:
        return None
    spec, = matches
    relative = source.relative_to(spec["directory"])
    for other in sets:
        if (other is not spec and other.get("prepared") == spec["prepared"]
                and (Path(other["directory"]) / relative).is_file()
                and SourceSelection(other).accepts(relative.as_posix())):
            return None
    return spec, relative


def refresh_resources(before, current, sets, metrics=None):
    """Only update outputs already published by Maven. Membership changes,
    filtering expressions and plugin-owned transformations require Maven.
    """
    if not before or before.keys() != current.keys() or not sets:
        return False
    started = time.monotonic()
    changes = {key for key, stamp in current.items() if before[key] != stamp}
    writes = {}
    count = 0
    for key in tuple(changes):
        stamp = current[key]
        if not isinstance(stamp, dict) or not isinstance(before[key], dict):
            continue
        source = Path(key)
        mapping = _mapping(source, sets)
        if not mapping:
            continue
        spec, relative = mapping
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != stamp["sha256"]:
            return False
        if spec["filtering"] and (b"\x00" in data or b"${" in data or b"@" in data):
            return False
        for name in ("prepared", "output"):
            dest = Path(spec[name]) / relative
            # Other sessions can already have published the new bytes.
            if (str(dest) not in current or not isinstance(current[str(dest)], list)
                    or dest.is_symlink() or dest.resolve() != dest or dest in writes):
                return False
            existing = dest.read_bytes()
            if existing != data:
                if hashlib.sha256(existing).hexdigest() != before[key]["sha256"]:
                    return False
                writes[dest] = data
            changes.discard(str(dest))
        changes.discard(key)
        count += 1
    if changes or not count:
        return False
    for dest, data in writes.items():
        # Readers should see one complete resource, including during restart.
        temp = dest.with_name("." + uuid4().hex + ".tmp")
        try:
            temp.write_bytes(data)
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
        stat = dest.stat()
        current[str(dest)] = [stat.st_mtime_ns, stat.st_size]
    before.update(current)
    if metrics is not None:
        metrics.update(resource_refresh_count=count,
                       resource_refresh_ms=round((time.monotonic() - started) * 1000, 2))
    return True
