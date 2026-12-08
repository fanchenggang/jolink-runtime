"""Process ownership for mutable JDT workspaces (not immutable build models)."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import psutil


def try_workspace_lock(path: Path):
    """Hold an OS lock until the returned stream is closed; never unlink it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return stream
    except OSError as error:
        stream.close()
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            return None
        raise


def worker_uses_workspace(root: Path) -> bool:
    """Protect pre-lock Workers and Workers surviving their MCP process."""
    if not root.exists():
        return False
    expected = os.path.normcase(os.path.abspath(root / "workspace"))
    for process in psutil.process_iter(["name"]):
        try:
            if (process.info["name"] or "").lower() not in {"java", "java.exe", "javaw.exe"}:
                continue
            args = process.cmdline()
            if "net.jolink.runtime.jdt.worker" not in args or "-data" not in args:
                continue
            index = args.index("-data") + 1
            if index < len(args) and os.path.normcase(os.path.abspath(args[index])) == expected:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False
