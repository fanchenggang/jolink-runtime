"""MCP evidence for container/dynamic failures, eviction, deadlines and waits."""
import os
from pathlib import Path

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
def test_special_failures_and_task_lifecycle(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ["JOLINK_TEST_JAVA17_HOME"]
    (tmp_path / "pom.xml").write_text('''<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>edges</artifactId><version>1</version>
<properties><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.10.2</version><scope>test</scope></dependency>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies></project>''')
    root = tmp_path / "src/test/java"
    root.mkdir(parents=True)
    cases = root / "CasesTest.java"
    cases.write_text('''import org.junit.jupiter.api.*;import org.junit.jupiter.params.*;import org.junit.jupiter.params.provider.*;
public class CasesTest {
 @ParameterizedTest @ValueSource(ints={1,2,3}) void parameters(int n) {Assertions.assertTrue(false);}
 @TestFactory java.util.List<DynamicTest> factory() {return java.util.Arrays.asList(DynamicTest.dynamicTest("instance",()->Assertions.assertTrue(false)));}
 @Test void pass() {}
 @Test void slow() throws Exception {Thread.sleep(30000);}
}''')
    container = root / "ContainerTest.java"
    container.write_text('''import org.junit.jupiter.api.*; public class ContainerTest {
 @BeforeAll static void start() {Assertions.assertTrue(false);} @Test void child() {}
}''')
    overloaded = root / "OverloadedTest.java"
    overloaded.write_text('''import org.junit.jupiter.api.*; public class OverloadedTest {
 @Test void same() {Assertions.assertTrue(false);} @Test void same(TestInfo info) {}
}''')
    broken4 = root / "Broken4Test.java"
    broken4.write_text('public class Broken4Test {@org.junit.Test private void invalid() {}}')

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log) as session:
                async def call(tool="java_fast_test", **args):
                    return dict((await session.call_tool(tool, args)).structuredContent)
                async def finish(value):
                    with anyio.fail_after(180):
                        while value.get("status") in {"starting","bootstrapping","compiling","running"}:
                            value = await call("java_status",action="wait",test_run_id=value["test_run_id"])
                    return await call(action="result",test_run_id=value["test_run_id"])
                async def run(selectors, **options):
                    return await finish(await call(project_path=str(tmp_path),tests=selectors,java_home=java,build_java_home=java,**options))
                discovered = await finish(await call(action="discover",project_path=str(tmp_path),java_home=java,build_java_home=java))
                assert discovered["ok"], discovered
                assert any(i["selector"] == "CasesTest#factory" and i["kind"] == "container" for i in discovered["discovered_tests"])
                first = await run(["CasesTest#parameters","CasesTest#factory","ContainerTest","OverloadedTest","Broken4Test"])
                assert first["ok"] and not first["passed"], first
                expected = {"CasesTest#parameters","CasesTest#factory","ContainerTest","OverloadedTest","Broken4Test"}
                assert set(first["failed_selectors"]) == expected, first
                assert set(first["rerun_expanded_selectors"]) == expected, first
                for file in (cases,container,overloaded):
                    file.write_text(file.read_text().replace("assertTrue(false)","assertTrue(true)"))
                broken4.write_text(broken4.read_text().replace("private void", "public void"))
                rerun = await finish(await call(action="rerun_failed",test_run_id=first["test_run_id"]))
                assert rerun["passed"] and rerun["tests"] == 8, rerun
                timed = await run(["CasesTest#slow"],execution_timeout=.5)
                assert timed["error_code"] == "TEST_TIMEOUT", timed
                assert (await call(action="rerun_failed",test_run_id=timed["test_run_id"]))["error_code"] == "TEST_RERUN_UNAVAILABLE"
                pending = await call(project_path=str(tmp_path),tests=["CasesTest#slow"],java_home=java,build_java_home=java,execution_timeout=30,timeout=0)
                run_id = pending["test_run_id"]
                assert (await call(action="rerun_failed",test_run_id=run_id))["error_code"] == "TEST_NOT_FINISHED"
                with anyio.move_on_after(.2) as abandoned:
                    await call("java_status",action="wait",test_run_id=run_id,timeout=30)
                assert abandoned.cancel_called
                assert (await call(action="result",test_run_id=run_id))["status"] != "cancelled"
                waited = []
                async def wait():
                    waited.append(await call("java_status",action="wait",test_run_id=run_id,timeout=30))
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(wait)
                    await anyio.sleep(.2)
                    with anyio.fail_after(3):
                        assert (await call("java_status",action="status"))["ok"]
                        cancelled = await call(action="cancel",test_run_id=run_id)
                        assert cancelled["ok"], cancelled
                assert waited[0]["status"] == "cancelled", waited
                for _ in range(20):
                    assert (await run(["CasesTest#pass"]))["passed"]
                history = await call(action="history",project_path=str(tmp_path))
                assert len(history["runs"]) == 20
                assert (await call(action="result",test_run_id=first["test_run_id"]))["error_code"] == "TEST_RUN_NOT_FOUND"
    anyio.run(scenario)
