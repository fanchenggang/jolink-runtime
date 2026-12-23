"""Session-local test records, without retaining compiler or process objects."""

from copy import deepcopy
from dataclasses import dataclass

from .test_output import read_test_output


def discovery_page(items, offset=0, limit=100):
    return {"discovered_tests": list(items[offset:offset + limit]), "total_count": len(items),
            "offset": offset, "next_offset": offset + limit if offset + limit < len(items) else None}


@dataclass(frozen=True)
class RetainedTestRun:
    summary: dict
    detail: dict
    options: dict
    logs: tuple
    discoveries: tuple = ()
    comparison: dict | None = None
    baseline: object = None
    head: str | None = None
    started_at: float = 0

    @classmethod
    def capture(cls, attempt):
        options = {name: getattr(attempt, name) for name in (
            "project_path", "build_system", "java_home", "build_java_home",
            "maven_home", "maven_settings", "bootstrap_timeout_seconds",
        )}
        options["test_task"] = getattr(attempt, "test_task", "")
        options["timeout_seconds"] = attempt.timeout_seconds
        for key in ("env", "system_properties"):
            if attempt.operation in {"run", "run_grouped"} and (value := getattr(attempt, key, None)):
                options[key] = dict(value)
        return cls(deepcopy(attempt.summary()), deepcopy(attempt.snapshot()),
                   options, tuple(attempt.output_logs), tuple(attempt.discovered_tests), deepcopy(attempt.comparison),
                   attempt.baseline, attempt.head, attempt.started_at)

    def result(self, offset=0, limit=100):
        return {**deepcopy(self.detail), **read_test_output(self.logs, completed=True),
                **(discovery_page(self.discoveries, offset, limit) if self.detail.get("operation") == "discover" else {})}
