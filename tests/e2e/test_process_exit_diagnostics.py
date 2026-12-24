"""Observe real, test-owned subprocess exits independently of the broken transport."""
import json
import os
import subprocess
import sys

import pytest

from jolink_runtime.launch.jdt_compile_session import JdtCompileError, JdtWorkerClient
from java_support import REPOSITORY_ROOT


def test_worker_exit_has_command_code_and_redacted_tail(tmp_path):
    log = tmp_path / "worker.stderr.log"
    script = ("import sys; sys.stdin.readline(); "
              "print('Authorization: Bearer private-value', file=sys.stderr); "
              "print('worker diagnostic', file=sys.stderr); sys.exit(31)")
    stream = log.open("w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-c", script], text=True, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=stream)
    client = JdtWorkerClient(proc, stream, timeout=10)
    try:
        with pytest.raises(JdtCompileError) as failure:
            client.command("BUILD\tFULL\tprivate-payload")
        details = failure.value.context["worker_exit"]
        assert (details["worker_pid"], details["exit_code"], details["operation"]) == (proc.pid, 31, "BUILD")
        assert details["mcp_pid"] == os.getpid()
        assert "worker diagnostic" in details["stderr_tail"]
        assert "private-" not in json.dumps(details)
    finally:
        client.close()


def test_stdio_host_retains_last_operation_on_abrupt_exit(tmp_path):
    cache = str(tmp_path)
    env = {**os.environ, "LOCALAPPDATA": cache, "XDG_CACHE_HOME": cache, "JOLINK_LOG_LEVEL": "WARNING"}
    script = """
import json, os
import jolink_runtime.server.mcp_server as api
from jolink_runtime.transport import process_observer
original = api.trace_operation
def abort_after_validated_request(tool, action, run_id=None):
    original(tool, action, run_id)
    import sys
    print('token=private-value', file=sys.stderr, flush=True)
    print('Windows fatal exception: access violation', file=sys.stderr, flush=True)
    print('Thread 0x02:', file=sys.stderr, flush=True)
    for i in range(36):
        print('  File "waiting.py", line 12 in poll', file=sys.stderr, flush=True)
    print('Current thread 0x01:', file=sys.stderr, flush=True)
    print('  File "reader.py", line 20 in read', file=sys.stderr, flush=True)
    for i in range(18):
        print('  File "loop.py", line 12 in poll', file=sys.stderr, flush=True)
    print('controlled test exit', file=sys.stderr, flush=True)
    os._exit(37)
api.trace_operation = abort_after_validated_request
process_observer.serve_observed()
"""
    # Use the production observer around a real MCP server with one controlled fault.
    host = ("import os,sys,subprocess; from jolink_runtime.transport.process_observer import _observe; "
            "p=subprocess.Popen([sys.executable,'-c',sys.argv[1]],stderr=subprocess.PIPE,"
            "env=os.environ); sys.exit(_observe(p))")
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                                     "clientInfo": {"name": "exit-test", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/call", "params": {"name": "java_status", "arguments": {"action": "status"}}},
    ]
    data = "".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests)
    proc = subprocess.run([sys.executable, "-c", host, script], cwd=REPOSITORY_ROOT, env=env,
                          input=data, capture_output=True, text=True, timeout=45)
    assert proc.returncode == 37, proc.stderr
    assert json.loads(proc.stdout.splitlines()[0])["id"] == 1
    records = (tmp_path / "jolink-runtime/logs/mcp.log").read_text(encoding="utf-8").splitlines()
    detail = json.loads(next(line.split("mcp.process.exit ", 1)[1] for line in records if "mcp.process.exit " in line))
    assert detail["exit_code"] == 37 and detail["mcp_pid"] > 0
    assert detail["last_operation"] == {"tool": "java_status", "action": "status"}
    assert "controlled test exit" in detail["stderr_tail"]
    assert "private-value" not in str(detail)
    assert "reader.py" in detail["fault_frames"][2]
    assert "reader.py" not in str(detail["stderr_tail"])
