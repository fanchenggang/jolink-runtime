"""Bounded, local performance observations. Never persist test payloads."""

from collections import Counter
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
from statistics import median

from .jdt_workspace_store import jolink_cache_root

_LIMIT = 1000


def _path():
    return Path(os.environ.get("JOLINK_PERFORMANCE_DB") or jolink_cache_root() / "performance.sqlite3")


def _project(path):
    name = os.path.normcase(str(Path(path).expanduser().resolve()))
    return hashlib.sha256(os.fsencode(name)).hexdigest()


def record_performance(attempt):
    """Called once per top-level attempt, outside the session lock."""
    result = attempt.result or {}
    data = {
        "test_run_id": attempt.test_run_id, "finished_at": attempt.finished_at,
        "operation": "rerun_failed" if attempt.rerun_of else attempt.operation,
        "status": attempt.state, "model": attempt.preparation.get("model"),
        "reason": attempt.preparation.get("reason"), "phase_ms": attempt.phase_ms,
        "compiled_source_count": attempt.compiled_source_count,
    }
    for key in ("total_ms", "runner_ms", "compile_ms", "bootstrap_ms", "freshness_ms", "source_scan_ms"):
        if (value := getattr(attempt, key)) is not None:
            data[key] = value
    for key in ("passed", "tests", "error_code", "javac_ms", "java_ms"):
        if key in result:
            data[key] = result[key]
    for key in ("probe_ms", "worker_start_ms", "initial_compile_ms", "workspace_ms"):
        if key in attempt.preparation:
            data[key] = attempt.preparation[key]
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, project TEXT, data TEXT)")
            db.execute("INSERT INTO runs(project, data) VALUES (?, ?)",
                       (_project(attempt.project_path), json.dumps(data)))
            db.execute("DELETE FROM runs WHERE id <= last_insert_rowid() - ?", (_LIMIT,))
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        logging.getLogger(__name__).warning("Could not save local performance record: %s", error)


def _summary(rows):
    timings = {}
    for row in rows:
        for name, value in {**row, **{k + "_ms": v for k, v in row["phase_ms"].items()}}.items():
            if name.endswith("_ms") and isinstance(value, (int, float)):
                timings.setdefault(name, []).append(value)
    return {"count": len(rows), "median_ms": {
        k.removesuffix("_ms"): round(median(v), 2) for k, v in timings.items()
    }}


def performance(project_path=None, limit=10):
    path = _path()
    rows = []
    if path.exists():
        try:
            where, params = (" WHERE project = ?", (_project(project_path),)) if project_path else ("", ())
            with closing(sqlite3.connect(path, timeout=0.25)) as db:
                rows = [json.loads(data) for data, in db.execute(
                    "SELECT data FROM runs" + where + " ORDER BY id DESC", params)]
        except (sqlite3.Error, ValueError) as error:
            return {"ok": False, "error_code": "PERFORMANCE_READ_FAILED", "error": str(error)}
    completed = [r for r in rows if r["operation"] in {"run", "rerun_failed"} and r["status"] == "completed"]
    models = Counter(r["model"] for r in completed if r["model"])
    count = sum(models.values())
    return {"ok": True, "retention_limit": _LIMIT, "record_count": len(rows),
            "operations": {name: _summary([r for r in rows if r["operation"] == name])
                           for name in sorted({r["operation"] for r in rows})},
            "errors": dict(Counter(r["error_code"] for r in rows if r.get("error_code"))),
            "completed_tests": {**_summary(completed),
                "memory_hit_rate": round(models["memory"] / count, 4) if count else None,
                "by_model": {m: _summary([r for r in completed if r["model"] == m]) for m in models},
                "probe_reasons": dict(Counter(r["reason"] for r in completed if r["model"] == "probe" and r["reason"]))},
            "recent": rows[:limit]}
