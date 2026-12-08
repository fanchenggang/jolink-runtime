"""Stale JDT outputs must be removed before a fresh workspace is created."""

import os
from pathlib import Path

import pytest

from jolink_runtime.launch.jdt_workspace_store import (
    JdtWorkspaceStore,
    JdtWorkspaceStoreError,
)


def claim(store, project, identity=1):
    return store.claim(
        project_root=project, module_root=project, identity={"version": identity}
    )


def long_output(root):
    path = root / "workspace" / "module_test" / "bin"
    while len(str(path)) < 260:
        path /= "long_package_name"
    path /= "AccountRiskRegressionTest.class"
    extended = Path("\\\\?\\" + str(path))
    extended.parent.mkdir(parents=True)
    extended.write_bytes(b"stale class")
    return extended


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH regression")
@pytest.mark.parametrize("operation", ["missing_state", "changed_identity", "reset"])
def test_rebuild_removes_long_windows_output(tmp_path, operation):
    store = JdtWorkspaceStore(tmp_path / "cache")
    lease = claim(store, tmp_path)
    output = long_output(lease.root)
    if operation != "missing_state":
        lease.mark_initialized()
        lease.release(clean=True)
    if operation == "reset":
        lease = claim(store, tmp_path)
        assert lease.reusable
        lease.reset_for_full()
    else:
        lease.release(clean=False)
        lease = claim(store, tmp_path, identity=2)
    assert not lease.reusable
    assert not output.exists()
    # This is the operation that previously raised WinError 183.
    lease.root.mkdir(parents=True, exist_ok=False)


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH regression")
def test_matching_workspace_preserves_long_windows_output(tmp_path):
    store = JdtWorkspaceStore(tmp_path / "cache")
    lease = claim(store, tmp_path)
    output = long_output(lease.root)
    lease.mark_initialized()
    lease.release(clean=True)
    reused = claim(store, tmp_path)
    assert reused.reusable
    assert output.read_bytes() == b"stale class"
    reused.reset_for_full()


@pytest.mark.parametrize("operation", ["claim", "reset"])
@pytest.mark.parametrize("error_type", [PermissionError, FileNotFoundError])
def test_cleanup_error_is_not_hidden(tmp_path, monkeypatch, operation, error_type):
    store = JdtWorkspaceStore(tmp_path / "cache")
    lease = claim(store, tmp_path)
    lease.root.mkdir(parents=True)
    cause = error_type("cannot remove a workspace child")
    if operation == "claim":
        lease.release(clean=False)

    def fail(*args, **kwargs):
        raise cause

    monkeypatch.setattr("jolink_runtime.launch.jdt_workspace_store.shutil.rmtree", fail)
    with pytest.raises(JdtWorkspaceStoreError) as raised:
        if operation == "claim":
            claim(store, tmp_path)
        else:
            lease.reset_for_full()
    assert raised.value.error_code == "JDT_WORKSPACE_CLEANUP_FAILED"
    assert raised.value.__cause__ is cause
    assert str(lease.root) in str(raised.value)


def test_missing_workspace_can_be_claimed_and_reset(tmp_path):
    lease = claim(JdtWorkspaceStore(tmp_path / "cache"), tmp_path)
    lease.reset_for_full()
    assert not lease.reusable
    assert not lease.root.exists()
