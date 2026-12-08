"""Two real MCP hosts must not reopen or delete each other's JDT state."""

import http.client
import json
import os
from contextlib import asynccontextmanager

import anyio
import pytest
from java_support import open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import native_tests, run


@pytest.mark.mcp_java_e2e
def test_two_hosts_tests_launch_restart_and_reopen(tmp_path):
    require_real_mcp_java_e2e()
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    other_port = reserve_local_port()
    # Isolated fixture only; never edit an active user's business checkout.
    source.write_text(source.read_text().replace(str(port), "Integer.parseInt(args[0])"))
    pom.write_text(pom.read_text().replace("source>8<", "source>21<").replace("target>8<", "target>21<"))
    test_source = root / "src/test/java/example/ReadyTest.java"
    original_source, original_test = source.read_text(), test_source.read_text()
    env = {**os.environ, "LOCALAPPDATA": str(tmp_path / "cache"),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "JOLINK_LOG_LEVEL": "INFO"}
    evidence = []

    @asynccontextmanager
    async def host(label):
        with (tmp_path / f"{label}.log").open("w+", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    yield session
                finally:
                    await call(session, "java_application", action="stop")

    async def tested(session, step, passed=True, reused=False):
        result = await run(session, root, ["example.ReadyTest"])
        evidence.append({"step": step, **result})
        assert result.get("passed") is passed, result
        if reused:
            assert result["compiled_source_count"] == 0, result
        return result

    async def launch(session, number, step):
        result = await call(session, "java_application", action="launch",
                            project_path=str(root), main_class="example.App",
                            app_args=[str(number)], ready_port=number, jdwp_port=reserve_local_port())
        evidence.append({"step": step, **result})
        assert result.get("launch_phase") == "runtime_active", result

    def response(number):
        connection = http.client.HTTPConnection("127.0.0.1", number, timeout=5)
        try:
            connection.request("GET", "/")
            result = connection.getresponse()
            assert result.status == 200
            return result.read().decode()
        finally:
            connection.close()

    async def scenario():
        try:
            async with host("first") as first:
                await tested(first, "first-cold")
                await tested(first, "first-no-change", reused=True)
                await launch(first, port, "first-launch")
                assert response(port) == "A"
                # Different compiler identity while both first Workers remain live.
                pom.write_text(pom.read_text().replace("<version>3.13.0</version>",
                    "<version>3.13.0</version><configuration><parameters>true</parameters></configuration>"))
                async with host("second") as second:
                    await tested(second, "second-changed-identity")
                    await launch(second, other_port, "second-launch-changed-identity")
                    assert response(port) == response(other_port) == "A"
                    source.write_text(original_source.replace("return Character.toString", 'return "changed-"+Character.toString'))
                    await tested(second, "incremental-test-failure", passed=False)
                    test_source.write_text(original_test.replace('System.getProperty("expected")', '"changed-"+System.getProperty("expected")'))
                    await tested(second, "incremental-test-recovery")
                    for hotswap in (True, False):
                        result = await call(second, "java_application", action="restart", hotswap=hotswap)
                        evidence.append({"step": "second-hotswap" if hotswap else "second-restart", **result})
                        assert result.get("applied") is True, result
                        assert response(other_port) == "changed-A"
                        assert response(port) == "A", "another host's running application must remain unchanged"
                    await tested(first, "first-reprobe-with-second-live")
                    result = await call(first, "java_application", action="restart", hotswap=False)
                    evidence.append({"step": "first-restart-with-second-live", **result})
                    assert result.get("applied") is True, result
                    assert response(port) == response(other_port) == "changed-A"
            async with host("reopened") as reopened:
                await tested(reopened, "persistent-reopen", reused=True)
                await launch(reopened, port, "persistent-launch")
                assert response(port) == "changed-A"
            native_tests(root, env, ["compile", "test"], [])
            evidence.append({"step": "native-maven", "passed": True})
        finally:
            (tmp_path / "results.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
            print(f"MCP evidence: {tmp_path}")

    anyio.run(scenario)
