"""Windows MCP without WMI or PROCESSOR_* still selects its private Worker JDK."""

import http.client
import json
import os
import sys

import anyio
import pytest
from java_support import REPOSITORY_ROOT, require_real_mcp_java_e2e, reserve_local_port
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import run


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name != "nt", reason="Windows architecture detection")
def test_empty_windows_machine_tests_launch_restart_and_reopen(tmp_path):
    require_real_mcp_java_e2e()
    root, _, _, source, port = project_fixture(tmp_path, "maven", False)
    test_source = root / "src/test/java/example/ReadyTest.java"
    # Reproduce the platform.machine() failure before importing the MCP server,
    # including its background runtime preparation. Do not patch product code.
    script = """
import os, platform
os.environ.pop('PROCESSOR_ARCHITECTURE', None)
os.environ.pop('PROCESSOR_ARCHITEW6432', None)
os.environ.pop('JOLINK_WORKER_JAVA_HOME', None)
def unavailable(*args):
    raise OSError('WMI unavailable in this MCP host')
platform._wmi_query = unavailable
platform._uname_cache = None
assert platform.system() == 'Windows' and platform.machine() == ''
from jolink_runtime.transport.stdio import serve
serve()
"""
    parameters = StdioServerParameters(
        command=sys.executable, args=["-c", script],
        cwd=REPOSITORY_ROOT, env=dict(os.environ),
    )
    evidence = []

    def response():
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/")
            result = connection.getresponse()
            assert result.status == 200
            return result.read().decode()
        finally:
            connection.close()

    async def scenario():
        try:
            for reopened in (False, True):
                with (tmp_path / f"mcp-{reopened}.log").open("w+", encoding="utf-8") as log:
                    async with (
                        stdio_client(parameters, errlog=log) as (read, write),
                        ClientSession(read, write) as session,
                    ):
                        await session.initialize()
                        try:
                            tested = await run(session, root, ["example.ReadyTest"])
                            evidence.append({"step": "reopen-test" if reopened else "cold-test", **tested})
                            assert tested.get("passed") is True, tested
                            if reopened:
                                assert tested["compiled_source_count"] == 0, tested
                            else:
                                reused = await run(session, root, ["example.ReadyTest"])
                                evidence.append({"step": "reuse-test", **reused})
                                assert reused.get("passed") and reused["compiled_source_count"] == 0, reused
                            launched = await call(session, "java_application", action="launch",
                                                  project_path=str(root), main_class="example.App",
                                                  ready_port=port, jdwp_port=reserve_local_port())
                            evidence.append({"step": "reopen-launch" if reopened else "launch", **launched})
                            assert launched.get("launch_phase") == "runtime_active", launched
                            assert response() == ("changed-A" if reopened else "A")
                            if not reopened:
                                source.write_text(source.read_text().replace(
                                    "return Character.toString", 'return "changed-"+Character.toString'))
                                failed = await run(session, root, ["example.ReadyTest"])
                                evidence.append({"step": "incremental-test-failure", **failed})
                                assert failed.get("passed") is False and failed.get("failed_count") == 1, failed
                                test_source.write_text(test_source.read_text().replace(
                                    'System.getProperty("expected")', '"changed-"+System.getProperty("expected")'))
                                fixed = await run(session, root, ["example.ReadyTest"])
                                evidence.append({"step": "incremental-test-recovery", **fixed})
                                assert fixed.get("passed") is True, fixed
                                for hotswap in (True, False):
                                    restarted = await call(session, "java_application", action="restart", hotswap=hotswap)
                                    evidence.append({"step": "hotswap" if hotswap else "restart", **restarted})
                                    assert restarted.get("applied") is True, restarted
                                    assert response() == "changed-A"
                        finally:
                            await call(session, "java_application", action="stop")
        finally:
            (tmp_path / "results.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
            print(f"MCP evidence: {tmp_path}")

    anyio.run(scenario)
