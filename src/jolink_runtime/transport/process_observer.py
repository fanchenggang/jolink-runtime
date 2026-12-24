"""Keep stdio owned by the MCP server and observe its exit from the launcher."""

from collections import deque
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time

from ..core.diagnostic_logging import (
    configure_private_diagnostic_logging, diagnostic_log_level, redact_diagnostic_line,
)

_MARKER = b"jolink.observer "
_observed = False


def trace_stage(stage):
    if _observed:
        _send({"stage": stage})


def trace_operation(tool, action, run_id=None):
    if not _observed:
        return
    fields = {"tool": tool, "action": action}
    if isinstance(run_id, str) and re.fullmatch(r"test_[0-9a-f]{12}", run_id):
        fields["test_run_id"] = run_id
    _send(fields)


def _send(fields):
    try:
        sys.stderr.write(_MARKER.decode("ascii") + json.dumps(fields) + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def serve_observed():
    global _observed
    from .stdio import serve
    _observed = True
    _send({"mcp_pid": os.getpid()})
    import faulthandler
    if not faulthandler.is_enabled():
        faulthandler.enable()
    trace_stage("initializing")
    serve()
    trace_stage("closed")
    _send({"closed": True})


def observe_server():
    executable = sys.executable
    env = os.environ.copy()
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        # Start the actual interpreter, with its venv, rather than monitoring a redirector.
        env["__PYVENV_LAUNCHER__"] = sys.executable
        executable = sys._base_executable
    command = [executable, "-c",
               "from jolink_runtime.transport.process_observer import serve_observed; serve_observed()"]
    child = subprocess.Popen(command, stderr=subprocess.PIPE, env=env)
    return _observe(child)


def _observe(child):
    started = time.time()
    clock = time.monotonic()
    stage = "starting"
    last_at = None
    tail = deque(maxlen=12)
    fault = []
    last = {}
    closed = False
    server_pid = child.pid

    def drain():
        nonlocal last, closed, server_pid, stage, last_at
        partial = False
        while chunk := child.stderr.readline(8192):
            if chunk.startswith(_MARKER) and not partial:
                try:
                    fields = json.loads(chunk[len(_MARKER):])
                except ValueError:
                    fields = None
                if isinstance(fields, dict) and fields.keys() == {"mcp_pid"} and isinstance(fields["mcp_pid"], int):
                    server_pid = fields["mcp_pid"]
                    continue
                if isinstance(fields, dict) and fields.keys() == {"stage"}:
                    stage = fields["stage"]
                    continue
                if isinstance(fields, dict) and fields.keys() == {"closed"}:
                    closed = fields["closed"] is True
                    continue
                if isinstance(fields, dict) and {"tool", "action"} <= fields.keys():
                    last_at = time.time()
                    last = fields
                    continue
            try:
                sys.stderr.buffer.write(chunk)
                sys.stderr.buffer.flush()
            except (OSError, ValueError):
                pass  # The host may have closed its stderr before the server exits.
            complete = chunk.endswith(b"\n") or len(chunk) < 8192
            if complete and not partial:
                line = redact_diagnostic_line(chunk.decode("utf-8", "replace").rstrip())[:512]
                tail.append(line)
                # The end of a faulthandler dump often only shows the idle event
                # loop. Preserve the actual fault and its current-thread frames.
                if line.startswith(("Windows fatal exception:", "Fatal Python error:")):
                    fault[:] = [line]
                elif fault and line.startswith("Current thread "):
                    # faulthandler can list other threads before the faulting one.
                    fault[1:] = [line]
                elif fault and len(fault) < 32 and line.startswith(("Thread 0x", "  File ")):
                    fault.append(line)
            elif not partial:
                tail.append("<long stderr line omitted>")
            partial = not complete

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    previous = None
    if os.name != "nt":
        previous = signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    try:
        code = child.wait()
    except BaseException:
        child.terminate()
        raise
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    reader.join(timeout=1)
    if not reader.is_alive():
        child.stderr.close()
    level = diagnostic_log_level()
    if (code or not closed) and level <= logging.CRITICAL:
        configure_private_diagnostic_logging()
        logging.getLogger(__name__).log(
            max(logging.ERROR, level),
            "mcp.process.exit %s", json.dumps({"mcp_pid": server_pid, "exit_code": code,
                                              "started_at": started, "stage": stage,
                                              "uptime_ms": round((time.monotonic() - clock) * 1000),
                                              "last_operation_at": last_at,
                                              "exit_code_hex": f"0x{code & 0xffffffff:08X}",
                                              "last_operation": last, "stderr_tail": list(tail),
                                              "fault_frames": fault, "python_version": sys.version.split()[0]}),
        )
    return code if code >= 0 else 128 - code
