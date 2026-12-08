"""Exercise the public file/line, comparison, grouped-run and wait contracts."""
import os

import anyio
import pytest
from java_support import open_mcp_session, temporary_stderr, require_real_mcp_java_e2e
from test_build_configuration_mcp import project_fixture


async def invoke(session, tool="java_fast_test", **arguments):
    return dict((await session.call_tool(tool, arguments)).structuredContent)


async def complete(session, **arguments):
    result = await invoke(session, **arguments, timeout=0)
    assert "test_run_id" in result, result
    with anyio.fail_after(180):
        while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
            action = result.get("next_action")
            if action:
                assert action["arguments"]["test_run_id"] == result["test_run_id"], result
            result = await invoke(session, "java_status", action="wait", test_run_id=result["test_run_id"], timeout=30)
    return await invoke(session, action="result", test_run_id=result["test_run_id"])


@pytest.mark.mcp_java_e2e
def test_real_location_comparison_and_export(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ["JOLINK_TEST_JAVA17_HOME"]
    source = tmp_path / "src/test/java/example/LocationTest.java"
    source.parent.mkdir(parents=True)
    source.write_text("""package example;
import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
class LocationTest {
  int helper() { return 1; }
  @Nested class Inside {
    @ParameterizedTest @ValueSource(ints={1,2}) void values(int x) {
      Assertions.assertTrue(x < 2);
    }
  }
  @Test void other() {}
}
""")
    (tmp_path / "pom.xml").write_text("""<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>
      <artifactId>locations</artifactId><version>1</version><properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding><maven.compiler.source>17</maven.compiler.source>
      <maven.compiler.target>17</maven.compiler.target></properties><dependencies><dependency><groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId><version>5.10.2</version><scope>test</scope></dependency></dependencies></project>""")
    args = dict(project_path=str(tmp_path), java_home=java)
    location = dict(**args, test_file=str(source.relative_to(tmp_path)))
    original = source.read_bytes()

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log, environment=dict(os.environ)) as session:
                helper = await complete(session, **location, line=6)
                assert helper["error_code"] == "TEST_LOCATION_NOT_RUNNABLE", repr(helper)
                assert "example.LocationTest#other" in helper["runnable_tests"]
                first = await complete(session, **location, line=9)
                assert first["ok"] and first["tests"] == 2 and first["failed_count"] == 1, first
                assert first["resolved_location"]["selector"] == "example.LocationTest$Inside#values"
                assert first["resolved_location"]["method_name"] == "values"
                assert first["resolved_location"]["class_name"] == "example.LocationTest$Inside"
                old = (await invoke(session, action="comparison_record", test_run_id=first["test_run_id"]))["record"]
                source.write_bytes(original.replace(b"x < 2", b"x <= 2"))
                fixed = await complete(session, **args, tests=["example.LocationTest"])
                assert fixed["passed"] and fixed["tests"] == 3, fixed
                current = (await invoke(session, action="comparison_record", test_run_id=fixed["test_run_id"]))["record"]
                diff = await invoke(session, action="compare", baseline=first["test_run_id"], current=fixed["test_run_id"])
                assert len(diff["recovered"]) == 1 and len(diff["only_after"]) == 1, diff
                assert "selection" in diff["differences"] and not diff["new_failures"]
            async with open_mcp_session(log, environment=dict(os.environ)) as session:
                assert await invoke(session, action="compare", baseline=old, current=current) == diff
    try:
        anyio.run(scenario)
    finally:
        source.write_bytes(original)


@pytest.mark.mcp_java_e2e
def test_grouped_real_reactor(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ["JOLINK_TEST_JAVA17_HOME"]
    root, app, _, _, _ = project_fixture(tmp_path, "maven", True)
    lib_test = root / "lib/src/test/java/example/OtherTest.java"
    lib_test.parent.mkdir(parents=True)
    lib_test.write_text("package example; public class OtherTest { @org.junit.Test public void check() {org.junit.Assert.fail();} }")
    args = dict(action="run_grouped", project_path=str(root), java_home=java)
    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log, environment=dict(os.environ)) as session:
                for selection in (dict(tests=["example.OtherTest", "example.ReadyTest"]),
                                  dict(groups=[dict(project_path="lib", tests=["example.OtherTest"]),
                                               dict(project_path=str(app), tests=["example.ReadyTest"])])):
                    result = await complete(session, **args, **selection)
                    assert result["ok"] and not result["passed"], result
                    assert (result["tests"], result["passed_count"], result["failed_count"]) == (2, 1, 1)
                    assert result["selected_test_count"] == len(result["groups"]) == 2
                    record = (await invoke(session, action="comparison_record", test_run_id=result["test_run_id"]))["record"]
                    assert record["outcomes"] == {"lib::example.OtherTest#check": "failed", "app::example.ReadyTest#resource": "passed"}
                rerun = await complete(session, action="rerun_failed", test_run_id=result["test_run_id"])
                assert rerun["tests"] == 1 and rerun["failed_count"] == 1, rerun
                assert len(rerun["groups"]) == 1 and rerun["rerun_of"] == result["test_run_id"]
    anyio.run(scenario)
