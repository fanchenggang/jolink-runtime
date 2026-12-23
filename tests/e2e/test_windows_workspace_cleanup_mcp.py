"""Long stale JDT outputs must not prevent Fast Test or application launch."""

import http.client
import json
import os
import sys
from pathlib import Path

import anyio
import pytest
from java_support import REPOSITORY_ROOT, require_real_mcp_java_e2e, reserve_local_port
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import native_tests, run


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH regression")
def test_long_stale_outputs_tests_launch_restart_and_reopen(tmp_path):
    require_real_mcp_java_e2e()
    root, _, _, source, port = project_fixture(tmp_path, "maven", False)
    test_source = root / "src/test/java/example/ReadyTest.java"
    original_source, original_test = source.read_text(), test_source.read_text()
    # Model an interrupted compilation: JDT wrote a long output, but the lease
    # never acquired valid state.json. Both real entry points must remove it.
    script = r'''
import sys
from pathlib import Path
from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore
original_claim = JdtWorkspaceStore.claim
seeded = set()
def claim(self, **kwargs):
    lease = original_claim(self, **kwargs)
    if not lease.reusable and lease.root not in seeded:
        seeded.add(lease.root)
        output = lease.root / "workspace" / "module_test" / "bin"
        while len(str(output)) < 260:
            output /= "long_package_name"
        output /= "AccountRiskRegressionTest.class"
        extended = Path("\\\\?\\" + str(output))
        extended.parent.mkdir(parents=True)
        extended.write_bytes(b"stale class")
        print("LONG_PATH_SEEDED " + str(lease.root), file=sys.stderr, flush=True)
        lease = original_claim(self, **kwargs)
    return lease
JdtWorkspaceStore.claim = claim
from jolink_runtime.transport.stdio import serve
serve()
'''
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
                                source.write_text(original_source.replace(
                                    "return Character.toString", 'return "changed-"+Character.toString'))
                                failed = await run(session, root, ["example.ReadyTest"])
                                evidence.append({"step": "incremental-test-failure", **failed})
                                assert failed.get("passed") is False and failed.get("failed_count") == 1, failed
                                test_source.write_text(original_test.replace(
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
            seeded_paths = [
                line.split("LONG_PATH_SEEDED ", 1)[1]
                for line in (tmp_path / "mcp-False.log").read_text(encoding="utf-8").splitlines()
                if "LONG_PATH_SEEDED " in line
            ]
            assert any(Path(path).parent.name == "fm" for path in seeded_paths), seeded_paths
            assert any(Path(path).parent.name == "app" for path in seeded_paths), seeded_paths
            native_tests(root, dict(os.environ), ["compile", "test"], [])
            evidence.append({"step": "native-maven-compile-test", "passed": True})
        finally:
            source.write_text(original_source)
            test_source.write_text(original_test)
            (tmp_path / "results.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
            print(f"MCP evidence: {tmp_path}")

    anyio.run(scenario)
