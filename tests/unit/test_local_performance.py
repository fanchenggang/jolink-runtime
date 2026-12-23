"""Local metrics, isolated cancellation and effective JDK choice."""

import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from jolink_runtime.launch import performance
from jolink_runtime.launch.fast_test_manager import FastTestManager, FastTestManagerError, TestAttempt as Attempt
from jolink_runtime.launch.idea_environment import IdeaBuildPreferences, same_build_preferences
from jolink_runtime.launch.process_supervisor import AttemptToken
from jolink_runtime.launch.test_impact import git_output
from jolink_runtime.launch.task_wait import task_waiter


def test_git_does_not_consume_mcp_input(tmp_path, monkeypatch):
    def command(args, **options):
        assert options["stdin"] is subprocess.DEVNULL
        return b"abc"
    monkeypatch.setattr(subprocess, "check_output", command)
    assert git_output(tmp_path, "rev-parse", "HEAD") == b"abc"


def test_local_metrics_scope_retention_and_no_payload(tmp_path, monkeypatch):
    db = tmp_path / "history.db"
    monkeypatch.setenv("JOLINK_PERFORMANCE_DB", str(db))
    monkeypatch.setattr(performance, "_LIMIT", 4)
    assert performance.performance()["record_count"] == 0
    for i, model in enumerate(["memory", "memory", "disk", "probe", None]):
        item = Attempt(str(i), i, AttemptToken(str(i), i), tmp_path / ("private" if i < 4 else "other"),
                       (), ("PrivateTest",), 30, env={"VALUE": "private-env"},
                       system_properties={"secret": "private-value"})
        item.state = "completed" if model else "failed"
        item.result = {"passed": i != 2, "output": "hidden-output"} if model else {"error_code": "FAIL"}
        item.preparation.update(model=model, build_java_home="private-jdk")
        item.phase_ms["git"] = i
        item.total_ms = 100 * i
        performance.record_performance(item)
    all_runs = performance.performance()
    assert all_runs["record_count"] == 4
    assert all_runs["errors"] == {"FAIL": 1}
    result = performance.performance(tmp_path / "private", limit=1)
    assert result["record_count"] == 3 and result["recent"][0]["test_run_id"] == "3"
    assert result["completed_tests"]["memory_hit_rate"] == 0.3333
    assert result["completed_tests"]["median_ms"] == {"git": 2, "total": 200}
    data = db.read_bytes()
    for forbidden in (b"private", b"PrivateTest", b"hidden-output", os.fsencode(tmp_path)):
        assert forbidden not in data


def test_jdk_aliases_only_reuse_the_resolved_home(tmp_path):
    jdk = tmp_path / "jdk"
    (jdk / "bin").mkdir(parents=True)
    for tool in ("java", "javac"):
        (jdk / "bin" / (tool + (".exe" if os.name == "nt" else ""))).touch()
    (jdk / "release").write_text('JAVA_VERSION="21"')
    env = IdeaBuildPreferences(project_jdk_name="sdk21", jdk_homes_by_name={"sdk21": (jdk,)})
    auto = env.cache_values()
    explicit = dict(auto, maven_runner_jdk_name=str(jdk))
    for old, new in [(auto, explicit), (explicit, auto)]:
        assert same_build_preferences(old, new, "maven", tmp_path, jdk)
        assert not same_build_preferences(old, new, "maven", tmp_path, tmp_path / "different")
        assert not same_build_preferences(old, dict(new, active_profiles=["prod"]), "maven", tmp_path, jdk)


def test_parallel_workers_are_addressed_individually(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLINK_PERFORMANCE_DB", str(tmp_path / "stats.db"))
    gates = {name: threading.Event() for name in ("a", "b")}
    def execute(self, attempt):
        assert gates[attempt.project_path.name].wait(10)
        attempt.state = "completed"
        attempt.result = {"ok": True, "passed": True}
    monkeypatch.setattr(FastTestManager, "_execute_attempt", execute)
    manager = FastTestManager()
    runtime = SimpleNamespace(_fast_tests=manager)
    def start(name):
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        return manager.start(project_path=root, source_files=(), tests=["Test"], short_wait_seconds=0)["test_run_id"]
    try:
        first, second = start("a"), start("b")
        assert set(manager.status()["active_test_run_ids"]) == {first, second}
        with pytest.raises(FastTestManagerError) as conflict:
            start("b")
        assert conflict.value.context["test_run_id"] == second
        wait = task_waiter(runtime, {"test_run_id": second})
        assert wait.pending()
        assert manager.cancel(second)["test_run_id"] == second
        peer = manager.workers()[1]._active
        gates["b"].set()
        assert peer.done.wait(5)
        assert not wait.pending() and wait.result()["status"] == "cancelled"
        assert manager.status()["test_run_id"] == first
        assert not manager.result(first)["cancel_requested"]
    finally:
        for gate in gates.values():
            gate.set()
        assert manager.close()
