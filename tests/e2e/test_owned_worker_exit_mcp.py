"""An idle Worker that disappears between MCP calls still leaves exit evidence."""
import json
import re
from urllib.request import urlopen

import anyio
import psutil
import pytest
from java_support import open_mcp_session, temporary_stderr, reserve_local_port
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, run


@pytest.mark.mcp_java_e2e
def test_owned_workers_report_exit_in_both_workflows(tmp_path):
    env = environment(tmp_path)
    env["JOLINK_LOG_LEVEL"] = "INFO"
    log = tmp_path / "cache/jolink-runtime/logs/mcp.log"
    root, _, _, _, port = project_fixture(tmp_path, "maven", False)
    java = env["JAVA_HOME"]

    async def kill_fixture_worker():
        text = log.read_text(encoding="utf-8")
        pid = int(re.findall(r"jdt\.build\.started .*?worker_pid=(\d+)", text)[-1])
        proc = psutil.Process(pid)
        assert proc in psutil.Process().children(recursive=True)
        assert proc.name().lower() in ("java.exe", "java")
        assert "-data" in proc.cmdline()
        proc.kill()
        with anyio.fail_after(10):
            while True:
                records = [json.loads(line.split("jdt.worker.stream_closed ", 1)[1]) for line in
                           log.read_text(encoding="utf-8").splitlines() if "jdt.worker.stream_closed " in line]
                if any(r["worker_pid"] == pid and r["exit_code"] not in (0, None) and r["operation"] for r in records):
                    break
                await anyio.sleep(.1)

    async def scenario():
        with temporary_stderr() as out:
            async with open_mcp_session(out, environment=env) as session:
                assert (await run(session, root, ["example.ReadyTest"], java_home=java))["passed"]
                await kill_fixture_worker()
                assert (await run(session, root, ["example.ReadyTest"], java_home=java))["passed"]
                try:
                    args = dict(project_path=str(root), main_class="example.App", ready_port=port,
                                jdwp_port=reserve_local_port(), java_home=java, build_java_home=java)
                    assert (await call(session, "java_application", action="launch", **args))["launch_phase"] == "runtime_active"
                    await kill_fixture_worker()
                    with urlopen(f"http://127.0.0.1:{port}", timeout=5) as reply:
                        assert reply.read() == b"A"
                    restarted = await call(session, "java_application", action="restart", hotswap=False)
                    assert restarted["applied"], restarted
                    with urlopen(f"http://127.0.0.1:{port}", timeout=5) as reply:
                        assert reply.read() == b"A"
                finally:
                    await call(session, "java_application", action="stop")

    anyio.run(scenario)
