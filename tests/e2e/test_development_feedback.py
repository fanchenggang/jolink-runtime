"""Exercise the public MCP against Java 21 projects under a Java 17 host."""
import os
import shutil
import subprocess
from pathlib import Path
import subprocess
from urllib.request import urlopen

import anyio
import pytest

from java_support import open_mcp_session, reserve_local_port, temporary_stderr
from java_support import call_workflow
from test_build_configuration_mcp import project_fixture
from test_fast_test_workflows_mcp import invoke, complete
from test_test_execution_config import environment


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_project_jdk_selection_and_feedback(tmp_path, system):
    env = environment(tmp_path)
    if not os.environ.get("JOLINK_TEST_JAVA21_HOME"):
        pytest.skip("set JOLINK_TEST_JAVA21_HOME")
    env["JAVA21_HOME"] = os.environ["JOLINK_TEST_JAVA21_HOME"]
    env["GRADLE_ARGS"] = "--offline"
    root, _, build, source, port = project_fixture(tmp_path, system, False)
    if system == "maven":
        build.write_text(build.read_text().replace("<properties>", "<properties><maven.compiler.release>21</maven.compiler.release>"))
    else:
        build.write_text(build.read_text().replace("Compatibility='8'", "Compatibility='21'"))
    # Both JVMs must actually be able to run classes targeting Java 21.
    original = source.read_text()
    options = dict(project_path=str(root))
    selected = dict(**options, tests=["ReadyTest#resource"])
    async def call(session, tool, **args):
        return await call_workflow(session, tool, args)

    async def scenario():
        for reopened in (False, True):
            with temporary_stderr() as stderr:
                async with open_mcp_session(stderr, environment=env) as session:
                    result = await complete(session, **selected)
                    assert result.get("passed") and result["tests"] == 1, repr(result)
                    assert Path(result["preparation"]["build_java_home"]).samefile(env["JAVA21_HOME"])
                    assert result["preparation"]["resolved_selectors"]["ReadyTest#resource"] == "example.ReadyTest#resource"
                    assert result.get("slow_tests"), result
                    if reopened:
                        assert result["preparation"]["model"] == "disk" and result["compiled_source_count"] == 0, result
                    else:
                        rerun = await complete(session, **selected)
                        assert rerun["preparation"]["model"] == "memory" and rerun["compiled_source_count"] == 0
                        impact = await invoke(session, action="affected", **options, source_files=[str(source.relative_to(root))])
                        assert any(row["selector"] == "example.ReadyTest" and row["recently_run"]
                                   for row in impact["recommended_tests"]), impact
                    async def report():
                        return await invoke(session, action="verification_report", test_run_id=result["test_run_id"])
                    evidence = await report()
                    assert evidence["source_check"]["status"] == "unchanged", evidence
                    assert evidence["native"]["status"] == "not_provided"
                    try:
                        launch = await call(session, "java_application", **options, action="launch", main_class="example.App",
                                            ready_port=port, jdwp_port=reserve_local_port())
                        assert launch.get("launch_phase") == "runtime_active", repr(launch)
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"A"
                        if reopened:
                            assert launch["probe_cache_reused"], launch
                            await call(session, "java_application", action="stop")
                            java = env["JAVA21_HOME"]
                            native_env = {**env, "JAVA_HOME": java, "PATH": str(Path(java)/"bin") + os.pathsep + env["PATH"]}
                            if system == "maven":
                                cmd = [shutil.which("mvn.cmd" if os.name == "nt" else "mvn"),
                                       "-B", "-o", "-s", env.get("JOLINK_TEST_MAVEN_SETTINGS") or str(root/"custom-settings.xml"),
                                       "-Dtest=example.ReadyTest", "test"]
                                xml = "target/surefire-reports/TEST-example.ReadyTest.xml"
                            else:
                                cmd = [env["JOLINK_FAST_TEST_GRADLE"], "--offline", "test", "--tests", "example.ReadyTest"]
                                xml = "build/test-results/test/TEST-example.ReadyTest.xml"
                            native = subprocess.run(cmd, cwd=root, env=native_env, capture_output=True, timeout=180)
                            assert native.returncode == 0, (native.stdout[-2200:], native.stderr[-800:])
                            checked = await invoke(session, action="verification_report", test_run_id=result["test_run_id"],
                                                   native_reports=[xml])
                            assert checked["native"]["status"] == "observed", checked
                            assert checked["native"]["tests"] == 1 and not checked["native"]["failures"], checked
                            continue
                        source.write_text(original.replace("return Character.toString", 'return "changed-"+Character.toString'))
                        evidence = await report()
                        assert evidence["source_check"]["status"] == "changed", evidence
                        failed = await complete(session, **selected)
                        assert failed.get("failed_count") == 1, repr(failed)
                        assert failed["rerun_action"]["arguments"]["test_run_id"] == failed["test_run_id"]
                        restarted = await call(session, "java_application", action="restart", hotswap=False)
                        assert restarted["applied"] and restarted["apply_method"] == "restart", restarted
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"changed-A"
                        source.write_text(original)
                        fixed = await complete(session, action="rerun_failed", test_run_id=failed["test_run_id"])
                        assert fixed.get("passed"), repr(fixed)
                        comparison = await invoke(session, action="compare", baseline=failed["test_run_id"], current=fixed["test_run_id"])
                        assert comparison["recovered"] and comparison["duration_changes_ms"], comparison
                        restored = await call(session, "java_application", action="restart", hotswap=False)
                        assert restored["applied"], restored
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"A"
                    finally:
                        await call(session, "java_application", action="stop")
    try:
        anyio.run(scenario)
    finally:
        source.write_text(original)
