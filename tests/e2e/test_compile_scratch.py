"""Public compile and scratch workflows against a real local compiler and JVM."""

import os
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, temporary_stderr
from test_build_configuration_mcp import project_fixture


async def task(session, tool, **arguments):
    result = dict((await session.call_tool(tool, arguments)).structuredContent)
    with anyio.fail_after(180):
        while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
            result = dict((await session.call_tool("java_status", {
                "action": "wait", "test_run_id": result["test_run_id"], "timeout": 30,
            })).structuredContent)
    print(tool, result.get("operation"), result.get("status"), result.get("total_ms"),
          result.get("compiled_source_count"), result.get("preparation", {}).get("model"), flush=True)
    return result


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_main_scope_and_reopen(tmp_path, system):
    require_real_mcp_java_e2e()
    root, app, config, source, port = project_fixture(tmp_path, system, system == "maven")
    args = {"project_path": str(app), "java_home": os.environ["JAVA_HOME"]}
    broken = app / "src/test/java/example/BrokenTest.java"
    broken.write_text("package example; class BrokenTest { int x = ; }")

    async def scenario():
        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=dict(os.environ)) as session:
                cold = await task(session, "java_compile", **args, timeout=0)
                assert cold.get("main_compile_ok") and "test_compile_ok" not in cold, cold
                warm = await task(session, "java_compile", **args)
                assert warm.get("compiled_source_count") == 0 and warm["ok"], warm
                original = source.read_text()
                source.write_text(original + "\ninvalid syntax")
                failed = await task(session, "java_compile", **args)
                assert not failed["ok"] and failed["diagnostics"], failed
                source.write_text(original.replace("return Character", "return \"changed\" + Character"))
                fixed = await task(session, "java_compile", **args)
                assert fixed["ok"] and fixed["compiled_source_count"] >= 1, fixed
            async with open_mcp_session(stderr, environment=dict(os.environ)) as session:
                reopened = await task(session, "java_compile", **args)
                assert reopened["ok"] and reopened["compiled_source_count"] == 0, reopened
                assert reopened["preparation"]["model"] == "disk", reopened
                failed = await task(session, "java_compile", **args, scope="test")
                assert not failed["ok"] and failed["diagnostics"], failed
                broken.unlink()
                fixed = await task(session, "java_compile", **args, scope="test")
                assert fixed.get("test_compile_ok"), fixed
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_tools_share_latest_sources_and_isolate_jvms(tmp_path, system):
    require_real_mcp_java_e2e()
    root, app, config, source, port = project_fixture(tmp_path, system, False)
    base = {"project_path": str(app), "java_home": os.environ["JAVA_HOME"]}
    probe = tmp_path / "Check.java"
    probe.write_text("""package probes;
public class Check {
 public static void main(String[] args) throws Exception {
  System.out.println(example.App.value() + ":" + System.getenv("JO_TEST_ENV") + ":" +
                     System.getProperty("jo.test") + ":" + args[0]);
 }
}""")
    extra = app / "src/test/java/example/ExtraTest.java"
    extra.write_text("""package example;
public class ExtraTest {
 @org.junit.Test public void isolated() {
  org.junit.Assert.assertEquals("ok", System.getenv("JO_TEST_ENV"));
  org.junit.Assert.assertEquals("override", System.getProperty("jo.test"));
  org.junit.Assert.assertEquals("override", System.getProperty("expected"));
  org.junit.Assert.fail("fix me");
 }
}""")
    options = {"env": {"JO_TEST_ENV": "ok"}, "system_properties": {"jo.test": "override", "expected": "override"}}

    def response():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as request:
            return request.read()

    async def scenario():
        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=dict(os.environ)) as session:
                tools = {tool.name for tool in (await session.list_tools()).tools}
                assert {"java_compile", "java_scratch", "java_fast_test"} <= tools
                failed = await task(session, "java_fast_test", **base, **options, tests=["example.**.Ext*Test"])
                assert failed.get("failed_count") == 1 and failed["matched_classes"]["example.**.Ext*Test"] == ["example.ExtraTest"], failed
                extra.write_text(extra.read_text().replace('org.junit.Assert.fail("fix me");', ''))
                rerun = await task(session, "java_fast_test", action="rerun_failed", test_run_id=failed["test_run_id"])
                assert rerun.get("passed") and rerun["tests"] == 1, rerun
                clean = await task(session, "java_fast_test", **base, tests=["Rea?yTest", "example.ReadyTest"])
                assert clean.get("passed") and clean["tests"] == 1, clean
                missing = await task(session, "java_fast_test", **base, tests=["Missing*Test", "ReadyTest"])
                assert missing["error_code"] == "TEST_SELECTOR_NOT_FOUND", missing
                grouped = await task(session, "java_fast_test", action="run_grouped", **base, **options,
                                     groups=[{"project_path": ".", "tests": ["Ext*Test"]}])
                assert grouped.get("passed") and grouped["tests"] == 1, grouped
                scratch = dict(base, source_file=str(probe), args=["two words"])
                output = await task(session, "java_scratch", **scratch, **options)
                assert output.get("exit_code") == 0 and "A:ok:override:two words" in output["output"], output
                assert output["compiled_source_count"] == 0 and output["preparation"]["model"] == "memory", output
                assert not list(root.rglob("Check.class")) and not (tmp_path / "Check.class").exists()
                launch = await call_workflow(session, "java_application", dict(
                    base, action="launch", main_class="example.App", ready_port=port))
                try:
                    assert launch["ok"] and response() == b"A", launch
                    source.write_text(source.read_text().replace("return Character", 'return "B" + Character'))
                    latest = await task(session, "java_scratch", **scratch, classpath="main")
                    assert latest["ok"] and "BA:null:null:two words" in latest["output"], latest
                    assert response() == b"A"
                    update = await call_workflow(session, "java_application", {"action": "restart", "hotswap": False})
                    assert update["ok"] and response() == b"BA", update
                    check = await task(session, "java_fast_test", **base, tests=["Ready*"], system_properties={"expected": "BA"})
                    assert check.get("passed"), check
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
                probe.write_text("class Check { broken symbol }")
                error = await task(session, "java_scratch", **scratch)
                assert error["error_code"] == "SCRATCH_COMPILE_FAILED" and "Check.java" in error["output"], error
                probe.write_text("class Check {public static void main(String[] a){System.exit(7);}}")
                error = await task(session, "java_scratch", **scratch)
                assert error["error_code"] == "SCRATCH_RUN_FAILED" and error["exit_code"] == 7, error
                probe.write_text("class Check {public static void main(String[] a) throws Exception {Thread.sleep(20000);}}")
                error = await task(session, "java_scratch", **scratch, execution_timeout=2)
                assert error["error_code"] == "SCRATCH_TIMEOUT", error
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_maven_grouped_and_dependency_compile(tmp_path):
    require_real_mcp_java_e2e()
    root, app, config, source, _ = project_fixture(tmp_path, "maven", True)
    lib = root / "lib"
    library = lib / "src/main/java/example/Library.java"
    test = lib / "src/test/java/example/LibraryTest.java"
    test.parent.mkdir(parents=True)
    test.write_text("""package example;
public class LibraryTest {
 @org.junit.Test public void initial() {
  org.junit.Assert.assertEquals(42, Library.VALUE);
  org.junit.Assert.assertEquals("yes", System.getenv("GROUPED_CHECK"));
 }
}""")
    probe = tmp_path / "UseLibrary.java"
    probe.write_text("""import example.Library;
class UseLibrary {public static void main(String[] args) {System.out.println("value=" + Library.VALUE);}}""")
    options = {"java_home": os.environ["JAVA_HOME"]}

    async def scenario():
        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=dict(os.environ)) as session:
                result = await task(session, "java_fast_test", action="run_grouped", project_path=str(root),
                                    groups=[{"project_path": "lib", "tests": ["Library*"]},
                                            {"project_path": "app", "tests": ["example.**.Ready*"]}],
                                    env={"GROUPED_CHECK": "yes"}, **options)
                assert result.get("passed") and result["tests"] == 2 and len(result["groups"]) == 2, result
                args = dict(options, project_path=str(app))
                first = await task(session, "java_compile", **args)
                assert first["ok"], first
                library.write_text(library.read_text().replace("42", "43"))
                refreshed = await task(session, "java_scratch", **args, classpath="main", source_file=str(probe))
                assert refreshed["ok"] and "value=43" in refreshed["output"], refreshed
                assert refreshed["compiled_source_count"] >= 1, refreshed
                probe.write_text("class UseLibrary { public static void main(String[] args) {} }")
                result = await task(session, "java_scratch", **args, classpath="main", source_file=str(probe))
                assert result["ok"] and result["exit_code"] == 0, result
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_first_test_after_scratch_and_cancel(tmp_path):
    require_real_mcp_java_e2e()
    root, app, _, source, port = project_fixture(tmp_path, "maven", False)
    tests = app / "src/test"
    saved = tmp_path / "saved-tests"
    tests.rename(saved)
    probe = tmp_path / "Check.java"
    probe.write_text("""public class Check {
 public static void main(String[] args) throws Exception {System.out.println(example.App.value());}
}""")
    args = {"project_path": str(app), "java_home": os.environ["JAVA_HOME"]}

    async def scenario():
        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=dict(os.environ)) as session:
                first = await task(session, "java_scratch", **args, source_file=str(probe))
                assert first["ok"] and "A" in first["output"], first
                slow = probe.read_text().replace("System.out.println", "Thread.sleep(30000); System.out.println")
                probe.write_text(slow)
                pending = (await session.call_tool("java_scratch", dict(
                    args, source_file=str(probe), timeout=0))).structuredContent
                run = pending["test_run_id"]
                assert pending["next_action"]["arguments"]["test_run_id"] == run
                cancelled = (await session.call_tool("java_fast_test", {
                    "action": "cancel", "test_run_id": run})).structuredContent
                assert cancelled["ok"], cancelled
                settled = (await session.call_tool("java_status", {
                    "action": "wait", "test_run_id": run})).structuredContent
                assert settled["status"] == "cancelled", settled
                saved.rename(tests)
                result = await task(session, "java_fast_test", **args, tests=["Ready*Test"])
                assert result.get("passed") and result["tests"] == 1, result
                assert result["preparation"]["model"] == "memory", result
                launch = await call_workflow(session, "java_application", dict(
                    args, action="launch", main_class="example.App", ready_port=port))
                try:
                    assert launch["ok"], launch
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"A"
                    source.write_text(source.read_text().replace("return Character", 'return "new" + Character'))
                    update = await call_workflow(session, "java_application", {"action": "restart"})
                    assert update["ok"], update
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"newA"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
    anyio.run(scenario)
