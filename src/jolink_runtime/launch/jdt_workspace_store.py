"""Small local-file store for reusable product JDT workspaces."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from . import compile_observation as observation
from ..core.diagnostic_logging import log_diagnostic
from .workspace_ownership import try_workspace_lock, worker_uses_workspace

logger = logging.getLogger(__name__)


class JdtWorkspaceStoreError(RuntimeError):
    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def jolink_cache_root() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    elif os.environ.get("XDG_CACHE_HOME"):
        base = Path(os.environ["XDG_CACHE_HOME"])
    else:
        base = Path.home() / ".cache"
    return base / "jolink-runtime"


def _remove_workspace(root: Path) -> None:
    # JDT can write class files beyond MAX_PATH even when Windows long paths
    # are disabled for Python. Use extended paths for the entire removal walk.
    path = os.path.abspath(root)
    if os.name == "nt" and not path.startswith("\\\\?\\"):
        path = (
            "\\\\?\\UNC\\" + path[2:]
            if path.startswith("\\\\")
            else "\\\\?\\" + path
        )
    try:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            # An absent root is normal on first use. A missing child while the
            # root remains is a cleanup failure, not permission to reuse it.
            if os.path.lexists(path):
                raise
    except OSError as exc:
        raise JdtWorkspaceStoreError(
            "JDT_WORKSPACE_CLEANUP_FAILED",
            f"Cannot remove the stale JDT workspace {root}: {exc}",
        ) from exc


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _fingerprint(value: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _changed_fields(previous: dict, current: dict, prefix: str = "") -> list[str]:
    """Report setting names only; do not log processor options or other values."""
    changed = []
    missing = object()
    for key in sorted(set(previous) | set(current)):
        before, after = previous.get(key, missing), current.get(key, missing)
        if before == after:
            continue
        name = prefix + key
        if isinstance(before, dict) and isinstance(after, dict):
            changed.extend(_changed_fields(before, after, name + "."))
        else:
            changed.append(name)
    return changed


def replace_workspace_file(temporary: Path, target: Path) -> None:
    """Publish one complete file when a short-lived Windows reader releases it."""
    for delay in (0.02, 0.05, 0.1):
        try:
            temporary.replace(target)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in {5, 32}:
                raise
            time.sleep(delay)
    temporary.replace(target)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as stream:
            stream.write(_canonical_json(value) + b"\n")
            stream.flush()
        replace_workspace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class JdtWorkspaceLease:
    _SCHEMA = "jolink.jdt-workspace-state.v1"

    def __init__(
        self,
        *,
        root: Path,
        state_file: Path,
        identity: dict[str, Any],
        reusable: bool,
        ownership=None,
        fingerprint: str | None = None,
        reason: str | None = None,
    ) -> None:
        self.root = root
        self.state_file = state_file
        self.identity = dict(identity)
        self.identity_fingerprint = fingerprint or _fingerprint(self.identity)
        self.reason = reason
        self.slot = self.busy_slots = 0
        self.reusable = bool(reusable)
        self._initialized = reusable
        self._released = False
        self._ownership = ownership

    def _write_state(self, *, clean_shutdown: bool) -> None:
        _atomic_json(
            self.state_file,
            {
                "schema": self._SCHEMA,
                "identity_fingerprint": self.identity_fingerprint,
                "identity": self.identity,
                "clean_shutdown": bool(clean_shutdown),
                "updated_at": time.time(),
            },
        )

    def reset_for_full(self) -> None:
        with observation.measure("workspace_cleanup"):
            _remove_workspace(self.root)
        self.reusable = False
        self._initialized = False

    def mark_initialized(self) -> None:
        if not self.root.is_dir():
            raise JdtWorkspaceStoreError(
                "JDT_WORKSPACE_UNAVAILABLE",
                "The local JDT workspace is unavailable.",
            )
        self._write_state(clean_shutdown=False)
        self._initialized = True

    def mark_dirty(self) -> None:
        if self._initialized and self.root.is_dir():
            self._write_state(clean_shutdown=False)

    def checkpoint(self) -> None:
        if not self._initialized or not self.root.is_dir():
            raise JdtWorkspaceStoreError(
                "JDT_WORKSPACE_UNAVAILABLE",
                "The local JDT workspace is unavailable.",
            )
        self._write_state(clean_shutdown=True)

    def release(self, *, clean: bool) -> None:
        if self._released:
            return
        self._released = True
        try:
            if self._initialized and self.root.is_dir():
                self._write_state(clean_shutdown=clean)
        finally:
            if self._ownership is not None:
                self._ownership.close()
                self._ownership = None


def windows_workspace_root(kind: str) -> Path:
    # Keep Java package names intact. The workspace key already identifies
    # the project and module, so a second project hash is unnecessary.
    return jolink_cache_root().parent / "jl" / kind


class JdtWorkspaceStore:
    def __init__(self, root: Path | None = None) -> None:
        if root is not None:
            self.root = root.expanduser().resolve(strict=False)
        elif os.name == "nt":
            self.root = windows_workspace_root("app")
        else:
            self.root = jolink_cache_root() / "jdt-workspaces"

    def workspace_root(self, project_root: Path, module_root: Path) -> Path:
        project_key = hashlib.sha256(
            (
                os.path.normcase(str(project_root.resolve(strict=False)))
                + "\0"
                + os.path.normcase(str(module_root.resolve(strict=False)))
            ).encode("utf-8", errors="surrogateescape")
        ).hexdigest()[:24]
        return self.root / project_key

    def source_index(self, project_root: Path, module_root: Path) -> dict:
        saved = self._read_json(self.workspace_root(project_root, module_root) / "source-index.json")
        return saved.get("sources", {}) if saved.get("source_layout") == "package-v1" else {}

    def claim(
        self,
        *,
        project_root: Path,
        module_root: Path,
        identity: dict[str, Any],
    ) -> JdtWorkspaceLease:
        project_key = self.workspace_root(project_root, module_root).name
        # Lock outside the removable directory. Parallel MCP sessions must not
        # delete or reopen another live Worker's mutable Eclipse state.
        fingerprint = _fingerprint(identity)
        busy = 0
        slot = 0
        while True:
            root = self.root / (project_key if slot == 0 else f"{project_key}-{slot}")
            ownership = self._try_claim(root)
            if ownership is not None:
                break
            busy += 1
            slot += 1
        try:
            state = self._read_json(root / "state.json")
            if not self._matches(root, state, fingerprint):
                # A previous concurrent session may have left the matching
                # compiler in another slot. Never inspect a live slot's state.
                for other in self.root.glob(project_key + "-[0-9]*"):
                    suffix = other.name[len(project_key) + 1:]
                    if not suffix.isdecimal() or int(suffix) <= slot or not other.is_dir():
                        continue
                    lock = self._try_claim(other)
                    if lock is None:
                        busy += 1
                        continue
                    try:
                        saved = self._read_json(other / "state.json")
                        if self._matches(other, saved, fingerprint):
                            ownership.close()
                            root, state, ownership, slot = other, saved, lock, int(suffix)
                            break
                    finally:
                        if lock is not ownership:
                            lock.close()
            lease = self._claim_owned(root, identity, ownership, state, fingerprint)
            lease.slot, lease.busy_slots = slot, busy
            return lease
        except BaseException:
            ownership.close()
            raise

    @staticmethod
    def _try_claim(root):
        lock = try_workspace_lock(root.with_name(root.name + ".lease"))
        if lock is not None:
            try:
                if not worker_uses_workspace(root):
                    return lock
            except BaseException:
                lock.close()
                raise
            lock.close()
        return None

    @staticmethod
    def _matches(root, state, fingerprint):
        return (state.get("schema") == JdtWorkspaceLease._SCHEMA
                and state.get("identity_fingerprint") == fingerprint
                and (root / "workspace").is_dir())

    def _claim_owned(self, root, identity, ownership, state, identity_fingerprint):
        state_file = root / "state.json"
        reusable = self._matches(root, state, identity_fingerprint)
        if reusable:
            reason = "identity_matched"
        elif not state:
            reason = "state_unavailable"
        elif state.get("schema") != JdtWorkspaceLease._SCHEMA:
            reason = "schema_changed"
        elif state.get("identity_fingerprint") != identity_fingerprint:
            reason = "identity_changed"
        else:
            reason = "workspace_missing"
        previous_fields = state.get("identity")
        if not isinstance(previous_fields, dict):
            previous_fields = {}
        log_diagnostic(
            logger, logging.INFO,
            "jdt.workspace.claim workspace=%r reusable=%s reason=%s "
            "previous_identity=%s current_identity=%s changed_identity_fields=%s",
            str(root), reusable, reason, state.get("identity_fingerprint"), identity_fingerprint,
            lambda: json.dumps(_changed_fields(previous_fields, identity), ensure_ascii=True),
        )
        observation.workspace_claimed(reusable, reason)
        if not reusable:
            with observation.measure("workspace_cleanup"):
                _remove_workspace(root)
        lease = JdtWorkspaceLease(
            root=root,
            state_file=state_file,
            identity=identity,
            reusable=reusable,
            ownership=ownership,
            fingerprint=identity_fingerprint,
            reason=reason,
        )
        return lease

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}


__all__ = [
    "JdtWorkspaceLease",
    "JdtWorkspaceStore",
    "JdtWorkspaceStoreError",
    "jolink_cache_root",
]
