"""Persistent compiler and Maven resources through fresh stdio servers."""
import http.client
import os

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
def test_filtered_resource_and_idle_reopen(tmp_path):
    require_real_mcp_java_e2e()
    root, app, pom, source, port = project_fixture(tmp_path, "maven", False)
    pom.write_text(pom.read_text().replace("<resource>", "<resource><filtering>true</filtering>"))
    resource = app / "resourcesA/value.txt"
    environment = dict(os.environ, MAVEN_ARGS="--offline", JOLINK_TEST_IDLE_SECONDS="3",
                       JOLINK_PERFORMANCE_DB=str(tmp_path / "perf.db"))
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")',
                    'new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("want")))'))

    async def scenario():
        for reopening in (False, True):
            with (tmp_path / f"server-{reopening}.log").open("w+") as log:
                async with open_mcp_session(log, environment=environment) as session:
                    async def check(want, model):
                        (app / "want").write_text(want)
                        r = await call_workflow(session, "java_fast_test", {
                            "action": "run", "project_path": str(app), "tests": ["example.ReadyTest"], "timeout": 30})
                        print(want, r.get("preparation"), r.get("compiled_source_count"), flush=True)
                        assert r.get("passed") and r.get("tests") == 1, r
                        assert r["preparation"]["model"] in model.split("|"), r
                        return r

                    async def application(action, want):
                        args = {"action": action, "timeout": 30}
                        if action == "launch":
                            args.update(project_path=str(root), launch_name="Preparation",
                                        ready_port=port, jdwp_port=reserve_local_port())
                        r = await call_workflow(session, "java_application", args)
                        assert r.get("ok", True), r
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        try:
                            conn.request("GET", "/")
                            assert conn.getresponse().read().decode() == want, r
                        finally:
                            conn.close()
                        print(action, want, r.get("probe_cache_reused"), r.get("compiled_source_count"), flush=True)
                        return r

                    if not reopening:
                        await check("A", "probe")
                        resource.touch()
                        assert (await check("A", "memory"))["compiled_source_count"] == 0
                        resource.write_text("B")
                        assert (await check("B", "memory"))["preparation"]["resource_refresh_count"] == 1
                        await anyio.sleep(4)
                        assert (await check("B", "disk"))["preparation"]["workspace"] == "reopened"
                        await application("launch", "B")
                        resource.write_text("C")
                        updated = await application("restart", "C")
                        assert updated["probe_cache_reused"] and updated["compiled_source_count"] == 0
                        assert (await check("C", "disk|memory"))["compiled_source_count"] == 0
                        source.write_text(source.read_text().replace("s.read())", 's.read())+"!"'))
                        await application("restart", "C!")
                        assert (await check("C!", "disk|memory"))["compiled_source_count"] == 1
                    else:
                        await check("C!", "disk")
                        assert (await application("launch", "C!"))["probe_cache_reused"]
                        original = source.read_text()
                        source.write_text(original.replace("return Character", "return BadSymbol"))
                        failure = await call_workflow(session, "java_fast_test", {
                            "action": "run", "project_path": str(app), "tests": ["example.ReadyTest"], "timeout": 30})
                        assert failure.get("ok") is False and "COMPILE" in failure["error_code"], failure
                        failure = await call_workflow(session, "java_application", {"action": "restart", "timeout": 30})
                        assert failure.get("ok") is False or failure.get("stage") == "failed", failure
                        source.write_text(original)
                        await application("restart", "C!")
                        await check("C!", "memory|disk")
                        resource.write_text("$" + "{expected}")
                        await application("restart", "A!")
                        await check("A!", "probe")
                    await call_workflow(session, "java_application", {"action": "stop"})

    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
def test_unrelated_reactor_edit_reuses_models(tmp_path):
    require_real_mcp_java_e2e()
    root, app, pom, _, port = project_fixture(tmp_path, "maven", True)
    pom.write_text(pom.read_text().replace("</modules>", "<module>other</module></modules>"))
    sibling = root / "other/pom.xml"
    sibling.parent.mkdir()
    sibling.write_text((root / "lib/pom.xml").read_text().replace("artifactId>lib<", "artifactId>other<"))
    env = dict(os.environ, MAVEN_ARGS="--offline", JOLINK_PERFORMANCE_DB=str(tmp_path / "perf.db"))

    async def scenario():
        with (tmp_path / "reactor.log").open("w+") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def run_test(model):
                    r = await call_workflow(session, "java_fast_test", dict(action="run", project_path=str(app),
                        tests=["example.ReadyTest"], timeout=30))
                    assert r.get("passed") and r["preparation"]["model"] == model, r

                async def launch(action):
                    args = dict(action=action, timeout=30)
                    if action == "launch":
                        args.update(project_path=str(root), launch_name="Preparation",
                                    ready_port=port, jdwp_port=reserve_local_port())
                    r = await call_workflow(session, "java_application", args)
                    assert r.get("ok", True), r
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/")
                        assert conn.getresponse().read() == b"A", r
                    finally:
                        conn.close()
                    return r

                await run_test("probe")
                await launch("launch")
                sibling.write_text(sibling.read_text().replace("</project>",
                    "<description>unrelated project</description></project>"))
                await run_test("memory")
                restarted = await launch("restart")
                assert restarted.get("compiled_source_count") == 0, restarted
                await call_workflow(session, "java_application", {"action": "stop"})
                assert (await launch("launch"))["probe_cache_reused"]
                await call_workflow(session, "java_application", {"action": "stop"})

    anyio.run(scenario)
