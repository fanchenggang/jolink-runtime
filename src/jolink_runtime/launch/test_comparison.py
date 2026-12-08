"""Compare observed framework outcomes without rerunning either checkout."""

def comparison_record(attempt, project, result):
    outcomes = {}
    ranks = {"skipped": 0, "passed": 1, "failed": 2}
    for name, state in result.outcomes:
        if name not in outcomes or ranks[state] > ranks[outcomes[name]]:
            outcomes[name] = state
    return {"version": 1, "test_run_id": attempt.test_run_id, "outcomes": outcomes,
            "selection": list(attempt.tests), "framework": result.framework,
            "project_path": str(project.module_root), "build_jdk": str(project.build_jdk.home),
            "test_jvm": list(result.test_jvms),
            "test_count": result.tests}


def compare_runs(before, after):
    left, right = before["outcomes"], after["outcomes"]
    both = left.keys() & right.keys()
    return {
        "ok": True,
        "new_failures": sorted(k for k in both if left[k] != "failed" and right[k] == "failed"),
        "still_failing": sorted(k for k in both if left[k] == right[k] == "failed"),
        "recovered": sorted(k for k in both if left[k] == "failed" and right[k] == "passed"),
        "failed_then_skipped": sorted(k for k in both if left[k] == "failed" and right[k] == "skipped"),
        "only_before": {k: left[k] for k in sorted(left.keys() - right.keys())},
        "only_after": {k: right[k] for k in sorted(right.keys() - left.keys())},
        "differences": {k: {"before": before.get(k), "after": after.get(k)}
                        for k in ("selection", "framework", "build_jdk", "test_jvm", "project_path", "test_count")
                        if before.get(k) != after.get(k)},
    }
