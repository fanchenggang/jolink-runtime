"""Capture a retained task before waiting outside the MCP call lock."""

from .application_wait import ApplicationWait, application_waiter


def task_waiter(runtime, arguments):
    if "test_run_id" in arguments:
        manager = runtime._fast_tests
        run_id = arguments["test_run_id"]
        with manager._lock:
            from .test_concurrency import find_attempt
            attempt = find_attempt(manager, run_id)
            if attempt is not None and not attempt.done.is_set():
                from .test_output import read_test_output
                def result():
                    with manager._lock:
                        detail = attempt.snapshot()
                    return {**detail, **read_test_output(attempt.output_logs, completed=attempt.done.is_set())}
                return ApplicationWait(lambda: not attempt.done.is_set(),
                                       result)
            detail = manager.result(run_id)
        return ApplicationWait(lambda: False, lambda: detail)
    if "reload_id" in arguments:
        waiter = runtime._jdt_reload_service.restart_waiter({"ok": True, "reload_id": arguments["reload_id"]})
    else:
        waiter = application_waiter(runtime, "launch", {"ok": True, "attempt_id": arguments["attempt_id"]})
    if waiter is None:
        raise ValueError("The requested task is no longer retained in this MCP session.")
    return waiter
