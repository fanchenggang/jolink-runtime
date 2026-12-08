"""Real MCP: full failure selection, history and isolated reruns."""

import os
import json
from pathlib import Path

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("framework", ["junit4", "junit5", "testng"])
@pytest.mark.parametrize("major", [8,17,21])
def test_history_and_rerun_more_than_eight_failures(tmp_path, framework, major):
    require_real_mcp_java_e2e()
    java = os.environ.get(f"JOLINK_TEST_JAVA{major}_HOME")
    if not java:
        pytest.skip(f"JDK {major} not configured")
    dependency, annotation, assertion = {
        "junit4": ("junit:junit:4.13.2", "org.junit.Test", "org.junit.Assert"),
        "junit5": ("org.junit.jupiter:junit-jupiter:5.10.2", "org.junit.jupiter.api.Test", "org.junit.jupiter.api.Assertions"),
        "testng": ("org.testng:testng:7.11.0", "org.testng.annotations.Test", "org.testng.Assert"),
    }[framework]
    if framework == "testng" and major == 8:
        dependency = "org.testng:testng:7.5"
    group, artifact, version = dependency.split(":")
    (tmp_path / "pom.xml").write_text(f'''<project><modelVersion>4.0.0</modelVersion>
      <groupId>example</groupId><artifactId>enhancements</artifactId><version>1</version>
      <properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding><maven.compiler.source>{major}</maven.compiler.source><maven.compiler.target>{major}</maven.compiler.target></properties>
      <dependencies><dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId><version>{version}</version><scope>test</scope></dependency></dependencies></project>''')
    source = tmp_path / "src/test/java/example/ManyTest.java"
    source.parent.mkdir(parents=True)
    text = "package example; public class ManyTest {" + "".join(
        f"@{annotation} public void fails{i}() {{ touched(); {assertion}.assertTrue(false); }}" for i in range(70))
    text += f"@{annotation} public void passes() {{ touched(); {assertion}.assertTrue(true); }}"
    text += 'private static void touched() {try {new java.io.File("executed.marker").createNewFile();}catch(Exception e){throw new RuntimeException(e);}}}'
    source.write_text(text)
    env = {**os.environ, "JAVA_HOME": java, "PATH": str(Path(java) / "bin") + os.pathsep + os.environ["PATH"]}

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(**args):
                    return dict((await session.call_tool("java_fast_test", args)).structuredContent)

                async def finish(payload):
                    with anyio.fail_after(240):
                        while payload.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
                            await anyio.sleep(.2)
                            payload = await call(action="result", test_run_id=payload["test_run_id"])
                    return await call(action="result", test_run_id=payload["test_run_id"])

                first = await finish(await call(project_path=str(tmp_path), tests=["example.ManyTest"], execution_timeout=30))
                (tmp_path / "result.json").write_text(json.dumps(first, indent=2))
                assert first.get("ok") is True, first
                assert first["tests"] == 71 and first["failed_count"] == 70, first
                assert len(first["failed_tests"]) == 8 and len(first["failed_selectors"]) == 70, first
                assert not first["rerun_incomplete"], first
                # Only disposable fixture source is changed; user projects are untouched.
                source.write_text(text.replace("assertTrue(false)", "assertTrue(true)"))
                rerun = await finish(await call(action="rerun_failed", test_run_id=first["test_run_id"]))
                assert rerun["passed"] and rerun["tests"] == 70, rerun
                assert rerun["rerun_of"] == first["test_run_id"] and rerun["execution_timeout"] == 30
                assert len((await call(action="history"))["runs"]) == 2
                assert (await call(action="rerun_failed", test_run_id=rerun["test_run_id"]))["error_code"] == "TEST_NO_FAILURES"
                assert (await call(action="result", test_run_id=first["test_run_id"]))["failed_count"] == 70
                marker = tmp_path / "executed.marker"
                assert marker.is_file()
                marker.unlink()
                discovered = await finish(await call(action="discover", project_path=str(tmp_path), package_prefix="example"))
                assert discovered.get("ok") is True, discovered
                assert discovered["total_count"] == 71, discovered
                assert discovered["compiled_source_count"] == 0, discovered
                assert not marker.exists(), "Discovery executed a test method"
                page = await call(action="result", test_run_id=discovered["test_run_id"], offset=10, limit=2)
                assert len(page["discovered_tests"]) == 2 and page["next_offset"] == 12, page
                waited = dict((await session.call_tool("java_status", {"action": "wait", "test_run_id": first["test_run_id"]})).structuredContent)
                assert waited["failed_count"] == 70 and waited["task_pending"] is False, waited

    anyio.run(scenario)
