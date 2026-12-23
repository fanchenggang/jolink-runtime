"""Concurrent MCP runs and local performance records across server restarts."""

import os

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, temporary_stderr
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
def test_parallel_independent_builds_and_persistent_metrics(tmp_path):
    require_real_mcp_java_e2e()
    first, app, *_ = project_fixture(tmp_path / "one", "maven", True)
    second, *_ = project_fixture(tmp_path / "two", "maven", False)
    db = tmp_path / "perf.sqlite3"
    env = dict(os.environ, JOLINK_PERFORMANCE_DB=str(db))
    slow = app / "src/test/java/example/HoldTest.java"
    slow.write_text("""package example;
public class HoldTest {
 @org.junit.Test public void hold() throws Exception {Thread.sleep(90000);}
}""")
    base = {"project_path": str(second), "tests": ["ReadyTest"], "java_home": env["JAVA_HOME"]}

    async def scenario():
        async def fast(**args):
            return dict((await session.call_tool("java_fast_test", args)).structuredContent)

        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                held = await fast(project_path=str(app), tests=["HoldTest"], timeout=0)
                run_id = held["test_run_id"]
                other = await fast(**base, timeout=0)
                other_id = other["test_run_id"]
                assert run_id != other_id and other["ok"], other
                conflict = await fast(project_path=str(first / "lib"), tests=["OtherTest"], timeout=0)
                assert conflict["error_code"] == "TEST_ALREADY_RUNNING" and conflict["test_run_id"] == run_id
                with anyio.fail_after(120):
                    while True:
                        state = dict((await session.call_tool("java_status", {
                            "action": "wait", "test_run_id": other_id, "timeout": 10})).structuredContent)
                        if state.get("status") not in {"starting", "compiling", "bootstrapping", "running"}:
                            break
                assert state.get("passed"), state
                assert (await fast(action="result", test_run_id=run_id))["status"] in {
                    "bootstrapping", "running", "compiling"}
                assert (await fast(action="cancel", test_run_id=run_id))["ok"]
                stopped = dict((await session.call_tool("java_status", {
                    "action": "wait", "test_run_id": run_id, "timeout": 30})).structuredContent)
                assert stopped["status"] == "cancelled", stopped
                warm = await call_workflow(session, "java_fast_test", base)
                assert warm.get("passed") and warm["preparation"]["model"] == "memory", warm
                assert (await fast(action="result", test_run_id=other_id))["passed"]
                assert len((await fast(action="history"))["runs"]) == 3
            async with open_mcp_session(stderr, environment=env) as session:
                report = await fast(action="performance", project_path=str(second), limit=1)
                assert report["record_count"] == 2 and len(report["recent"]) == 1, report
                assert report["completed_tests"]["memory_hit_rate"] == 0.5, report
                assert report["recent"][0]["test_run_id"] == warm["test_run_id"]
                all_runs = await fast(action="performance")
                assert all_runs["record_count"] == 3 and all_runs["completed_tests"]["count"] == 2
                assert len((await fast(action="history"))["runs"]) == 0
    anyio.run(scenario)
