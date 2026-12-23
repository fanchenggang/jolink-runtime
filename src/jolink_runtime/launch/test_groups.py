"""Run selected module groups serially under one cancellable task."""

import time
from dataclasses import replace
from pathlib import Path


def _module_runs(manager, parent):
    groups = parent.groups
    if not groups:
        # Let the native reactor probe identify the module and its effective test roots.
        child = replace(parent, operation="run", parent=parent, preparation={}, phase_ms={})
        manager._execute_attempt(child)
        matches = child.result.get("selector_matches", {})
        if (child.result.get("error_code") != "FAST_TEST_MODULE_AMBIGUOUS"
                or any(len(matches.get(selector, ())) != 1 for selector in parent.tests)):
            yield child
            return
        resolved = {}
        for selector in parent.tests:
            match, = matches[selector]
            resolved.setdefault(match["project_path"], []).append(match["selector"])
        groups = resolved.items()

    for index, (module, tests) in enumerate(groups, start=1):
        parent.require_not_cancelled()
        child = replace(parent, project_path=Path(module), tests=tuple(tests), operation="run",
                        parent=parent, preparation={}, phase_ms={}, groups=(), output_logs=(), comparison=None,
                        compiled_source_count=0, started_monotonic=time.monotonic(),
                        test_run_id=f"{parent.test_run_id}-g{index}")
        manager._execute_attempt(child)
        yield child


def run_grouped(manager, parent):
    parent.state = "running"
    totals = dict.fromkeys(("tests", "passed_count", "failed_count", "skipped_count"), 0)
    rows = []
    parent.compiled_source_count = 0
    comparison = {"version": 1, "test_run_id": parent.test_run_id, "project_path": str(parent.project_path),
                  "selection": [], "outcomes": {}, "framework": [], "build_jdk": [], "test_jvm": []}
    for child in _module_runs(manager, parent):
        parent.require_not_cancelled()
        record = child.comparison
        module = Path(record["project_path"]) if record else child.project_path
        row = {**child.result, "module": str(module), "selection": list(child.tests),
               "preparation": child.preparation, "phase_ms": child.phase_ms,
               "total_ms": round((time.monotonic() - child.started_monotonic) * 1000, 1)}
        rows.append(row)
        parent.output_logs += child.output_logs
        if child.compiled_source_count is None or parent.compiled_source_count is None:
            parent.compiled_source_count = None
        else:
            parent.compiled_source_count += child.compiled_source_count
        for key in totals:
            totals[key] += row.get(key, 0)
        if record:
            label = module.relative_to(parent.project_path).as_posix() if module.is_relative_to(parent.project_path) else str(module)
            comparison["selection"].extend(f"{label}::{name}" for name in record["selection"])
            comparison["outcomes"].update({f"{label}::{key}": state for key, state in record["outcomes"].items()})
            for key in ("framework", "build_jdk", "test_jvm"):
                comparison[key].append([label, record[key]])
    completed = all(row["ok"] for row in rows)
    parent.state = "completed" if completed else "failed"
    parent.result = {"ok": completed, "passed": completed and all(row["passed"] for row in rows),
                     "groups": rows, **totals}
    if completed:
        parent.comparison = {**comparison, "test_count": totals["tests"]}
    elif len(rows) == 1:
        parent.result.update({k: v for k, v in rows[0].items() if k in
                              ("error_code", "error", "selector_matches", "retry_arguments")})
    else:
        parent.result.update(error_code="TEST_GROUP_FAILED", error="Inspect individual module results.")
