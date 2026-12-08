"""Conditional stops and line stepping using the existing suspension lifecycle."""

import struct
import time
import uuid
from datetime import datetime, timezone

from ...core.models import RuntimeAction, RuntimeResult
from .jdwp_client import Cmd, EventKind, SuspendPolicy, JDWPError, JDWPCommandOutcomeUnknown


class DebugControl:
    def __init__(self, runtime):
        self.runtime = runtime
        self.hits = {}
        self.deadline = 0

    def begin(self, timeout):
        self.hits.clear()
        self.deadline = time.monotonic() + max(timeout, .1)

    def filter_breakpoint(self, breakpoint_id, result, wait_control=None):
        runtime = self.runtime
        definition = runtime._breakpoints[breakpoint_id]
        count = self.hits[breakpoint_id] = self.hits.get(breakpoint_id, 0) + 1
        action = RuntimeAction(action="evaluate", suspension_id=result.data["suspension_id"],
                               timeout=max(.1, self.deadline - time.monotonic()))
        if count >= definition.get("hit_count", 1):
            condition = definition.get("condition")
            if not condition:
                return result
            jdwp = runtime._connect()
            cleanup = runtime._disarm_debug_requests(jdwp, wait_label="condition")
            if cleanup is not None:
                return cleanup
            action.expression = condition
            evaluation = runtime.evaluate(action)
            if not evaluation.ok:
                evaluation.data = {**result.data, **evaluation.data, "condition": condition, "hit_count": count}
                return evaluation
            value = evaluation.data["result"]
            if value["type"] != "boolean":
                return RuntimeResult(ok=False, error="Breakpoint condition must return boolean", data={
                    **result.data, "error_code": "CONDITION_NOT_BOOLEAN", "condition_result": value})
            if value["value"] is True:
                result.data.update(condition=condition, hit_count=count)
                return result
            if time.monotonic() < self.deadline and not runtime._wait_cancelled(wait_control):
                armed = runtime._arm_debug_requests(jdwp, runtime._accepted_event_kinds(), wait_control)
                if armed is not None:
                    return armed
        resumed = runtime.resume(action)
        return None if resumed.ok else resumed

    def step(self, action, wait_control=None):
        runtime = self.runtime
        jdwp = None
        request = None
        result = None
        try:
            snapshot = runtime._require_suspension(action)
            if snapshot.suspend_policy != SuspendPolicy.EVENT_THREAD:
                return RuntimeResult(ok=False, error="Step requires an event-thread suspension",
                                     data={"error_code": "STEP_REQUIRES_EVENT_THREAD", **runtime._snapshot_context(snapshot)})
            jdwp = runtime._connect()
            mode = getattr(action, "step_mode", "over")
            depth = {"into": 0, "over": 1, "out": 2}[mode]
            modifiers = [b"\x0a" + jdwp.ids.pack_obj(snapshot.thread_id) + struct.pack(">ii", 1, depth)]
            for pattern in getattr(action, "step_excludes", ()):
                raw = pattern.encode("utf-8")
                modifiers.append(b"\x06" + struct.pack(">I", len(raw)) + raw)
            error, data = jdwp._command(Cmd.EVENT, 1, struct.pack(">BBI", EventKind.SINGLE_STEP, SuspendPolicy.EVENT_THREAD, len(modifiers)) + b"".join(modifiers),
                                        outcome_unknown_operation="EventRequest.Set(SINGLE_STEP)")
            jdwp._raise_rejected(error, command_set=Cmd.EVENT, command=1, operation="EventRequest.Set(SINGLE_STEP)")
            request = struct.unpack(">I", data)[0]
            if runtime._wait_cancelled(wait_control):
                return runtime._cancelled_wait_result("step", wait_control)
            result = runtime.resume(action)
            if not result.ok:
                return result
            if wait_control is not None:
                wait_control.mark_armed()
            deadline = time.monotonic() + max(.1, action.timeout)
            while time.monotonic() < deadline:
                if runtime._wait_cancelled(wait_control):
                    return runtime._cancelled_wait_result("step", wait_control)
                composite = jdwp.wait_for_event(min(.2, max(.001, deadline - time.monotonic())))
                if composite is None:
                    continue
                if runtime._wait_cancelled(wait_control):
                    runtime._settle_cancelled_composite(jdwp, composite, wait_control, wait_label="step")
                    return runtime._cancelled_wait_result("step", wait_control)
                for event in composite.get("events", []):
                    if event["kind"] in {EventKind.VM_DEATH, EventKind.VM_DISCONNECTED}:
                        return RuntimeResult(ok=False, error="Target VM exited during step", data={"error_code": "target_vm_exited"})
                    if event["kind"] == EventKind.SINGLE_STEP and event["request_id"] == request:
                        from .jdwp_adapter import SuspensionSnapshot
                        runtime._suspension_generation += 1
                        now = datetime.now(timezone.utc).isoformat()
                        current = SuspensionSnapshot(
                            suspension_id="susp_" + uuid.uuid4().hex[:12], generation=runtime._suspension_generation,
                            request_id=0, thread_id=event["thread_id"], location=event["location"],
                            observed_at=now, created_at=now, jdwp_request_id=request,
                            event_kind="step", event_type="step", suspend_policy=SuspendPolicy.EVENT_THREAD,
                            event=event, waiter_id=wait_control.waiter_id if wait_control else "",
                            wait_generation=wait_control.wait_generation if wait_control else 0,
                            suspended_thread_ids=(event["thread_id"],))
                        runtime._active_suspension = current
                        return RuntimeResult(data={"status": "step_complete", "step_mode": mode,
                            **runtime._snapshot_context(current), "invalidated_suspension_id": action.suspension_id,
                            "location": runtime._describe_location(jdwp, current.location),
                            "thread": {"name": runtime._thread_name(jdwp, current.thread_id)}})
                runtime._resume_ignored_suspending_event(jdwp, "step", composite)
            return runtime._debug_event_timeout("step", action.timeout)
        except (JDWPError, OSError, RuntimeError) as error:
            if isinstance(error, JDWPCommandOutcomeUnknown):
                runtime._disconnect()
                runtime._invalidate_suspension()
            return RuntimeResult(ok=False, error=str(error), data={"error_code": "STEP_FAILED"})
        finally:
            if request is not None:
                try:
                    error, _ = jdwp.command(Cmd.EVENT, 2, struct.pack(">BI", EventKind.SINGLE_STEP, request))
                    jdwp._raise_rejected(error, command_set=Cmd.EVENT, command=2, operation="EventRequest.Clear(SINGLE_STEP)")
                    jdwp.command(Cmd.VM, 1)  # Flush late events before handing ownership back.
                    for composite in jdwp.drain_events():
                        runtime._resume_ignored_suspending_event(jdwp, "step_disarm", composite)
                except (JDWPError, OSError):
                    runtime._disconnect()
                    runtime._invalidate_suspension()
                    return RuntimeResult(ok=False, error="Single-step cleanup failed; debugger disconnected", data={"error_code": "STEP_CLEANUP_FAILED", "valid_while_suspended": False})
