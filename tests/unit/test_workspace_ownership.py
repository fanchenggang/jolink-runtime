"""Concurrent sessions own separate mutable outputs, including on Windows."""

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore
from jolink_runtime.launch.workspace_ownership import worker_uses_workspace


def worker(args):
    return SimpleNamespace(info={"name": "java.exe"}, cmdline=lambda: args)


def claim(store, project, identity=1):
    return store.claim(project_root=project, module_root=project, identity={"version": identity})


@pytest.mark.parametrize("identity", [1, 2])
def test_live_workspace_never_reopened_or_removed(tmp_path, identity):
    store = JdtWorkspaceStore(tmp_path / "cache")
    first = claim(store, tmp_path)
    marker = first.root / "workspace" / "builder.state"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"live")
    first.mark_initialized()
    second = claim(store, tmp_path, identity)
    try:
        assert second.root != first.root and not second.reusable
        assert marker.read_bytes() == b"live"
        second.reset_for_full()
        assert marker.read_bytes() == b"live"
    finally:
        first.release(clean=True)
        second.release(clean=False)
    reopened = claim(store, tmp_path)
    try:
        assert reopened.root == first.root and reopened.reusable
    finally:
        reopened.release(clean=True)


def test_other_process_lock_and_exit_recovery(tmp_path):
    script = '''
import sys
from pathlib import Path
from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore
p=Path(sys.argv[1])
lease=JdtWorkspaceStore(p/'cache').claim(project_root=p,module_root=p,identity={'version':1})
(lease.root/'workspace').mkdir(parents=True)
lease.mark_initialized()
print(str(lease.root),flush=True)
sys.stdin.readline()
# Deliberately exit without release: OS ownership must not become a stale lock.
'''
    child = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        primary = Path(child.stdout.readline().strip())
        assert primary.is_dir()
        store = JdtWorkspaceStore(tmp_path / "cache")
        other = claim(store, tmp_path, 2)
        try:
            assert other.root != primary
            assert json.loads((primary / "state.json").read_text())["identity"] == {"version": 1}
        finally:
            other.release(clean=False)
        child.communicate("exit\n", timeout=10)
        recovered = claim(store, tmp_path)
        try:
            assert recovered.root == primary and recovered.reusable
        finally:
            recovered.release(clean=True)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)


def test_legacy_worker_is_not_touched_without_a_python_lease(tmp_path, monkeypatch):
    store = JdtWorkspaceStore(tmp_path / "cache")
    first = claim(store, tmp_path)
    marker = first.root / "configuration" / ".tmp2.instance"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"worker owns this")
    first.release(clean=False)
    monkeypatch.setattr("jolink_runtime.launch.workspace_ownership.psutil.process_iter", lambda attrs: [
        worker(["java", "-data", str(first.root / "workspace"),
                "-application", "net.jolink.runtime.jdt.worker"])])
    other = claim(store, tmp_path, 2)
    try:
        assert other.root != first.root
        assert marker.read_bytes() == b"worker owns this"
    finally:
        other.release(clean=False)


def test_only_exact_worker_workspace_matches(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    root.mkdir()
    monkeypatch.setattr("jolink_runtime.launch.workspace_ownership.psutil.process_iter", lambda attrs: [
        worker(["java", "-data", str(root / "workspace"), "unrelated.App"]),
        worker(["java", "-data", str(root / "workspace-other"),
                "net.jolink.runtime.jdt.worker"])])
    assert not worker_uses_workspace(root)


def test_state_write_failure_releases_ownership(tmp_path, monkeypatch):
    store = JdtWorkspaceStore(tmp_path / "cache")
    first = claim(store, tmp_path)
    (first.root / "workspace").mkdir(parents=True)
    first.mark_initialized()
    def fail(**kw):
        raise OSError("disk full")
    monkeypatch.setattr(first, "_write_state", fail)
    with pytest.raises(OSError, match="disk full"):
        first.release(clean=True)
    second = claim(store, tmp_path)
    try:
        assert second.root == first.root
    finally:
        second.release(clean=True)


def test_fast_test_initialization_failure_closes_worker_then_releases_slot(tmp_path, monkeypatch):
    from jolink_runtime.launch.fast_test_manager import FastTestManager

    store = JdtWorkspaceStore(tmp_path / "cache")
    lease = claim(store, tmp_path)
    closed = []
    compiler = SimpleNamespace(close=lambda: closed.append(True))
    world = SimpleNamespace(configuration_stamps={}, compilation_configuration={"options": {}},
                            compile_environment={}, backend_selection={},
                            project_root=tmp_path, module_root=tmp_path, modules=(),
                            target_java_home=tmp_path, build_system="maven")
    manager = FastTestManager()
    monkeypatch.setattr(manager._cache, "model_snapshot", lambda world: {})
    monkeypatch.setattr("jolink_runtime.launch.runtime_preparation.prepared_runtime", lambda *a, **k: (None, None))
    monkeypatch.setattr("jolink_runtime.launch.fast_test_manager.open_compile_session", lambda *a, **k: (lease, compiler))
    def fail(*a, **k):
        raise RuntimeError("initial build failed")
    monkeypatch.setattr("jolink_runtime.launch.fast_test_manager.initialize_compile_session", fail)
    try:
        with pytest.raises(RuntimeError, match="initial build failed"):
            manager._start_build_world(attempt=SimpleNamespace(require_not_cancelled=lambda: None, compile_details={}),
                                       world=world, build_jdk=SimpleNamespace(home=tmp_path))
        assert closed == [True]
        again = claim(store, tmp_path)
        try:
            assert again.root == lease.root
        finally:
            again.release(clean=False)
    finally:
        manager.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows handles can deny delete sharing")
def test_replace_workspace_file_after_reader_closes(tmp_path, monkeypatch):
    from jolink_runtime.launch import jdt_workspace_store as store

    target = tmp_path / "state.json"
    temporary = tmp_path / "new.tmp"
    target.write_bytes(b"old")
    temporary.write_bytes(b"new")
    with target.open("rb") as reader:
        def release_reader(_delay):
            assert reader.read() == b"old"
            reader.close()
        monkeypatch.setattr(store.time, "sleep", release_reader)
        store.replace_workspace_file(temporary, target)
        assert reader.closed
    assert target.read_bytes() == b"new"
