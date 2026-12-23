"""On-demand verification evidence for the retained selection only."""
from dataclasses import dataclass
import xml.etree.ElementTree as ET

from .file_scan import scan_files
from .test_impact import git_output


@dataclass(frozen=True)
class SourceBaseline:
    roots: tuple
    stamps: dict


def capture_sources(compiler):
    # The compiler already captured this inventory for the compiled bytes.
    # Share one baseline between unchanged runs, without rereading the sources.
    if not hasattr(compiler, "_source_stamps") or not hasattr(compiler, "workspace_source_roots"):
        return None
    baseline = getattr(compiler, "_verification_baseline", None)
    if baseline is None:
        baseline = SourceBaseline(tuple(compiler.workspace_source_roots()), compiler._source_stamps.copy())
        compiler._verification_baseline = baseline
    return baseline


def revision(root):
    if not any((directory / ".git").exists() for directory in (root, *root.parents)):
        return None
    try:
        return git_output(root, "rev-parse", "--verify", "HEAD").decode().strip()
    except ValueError:
        return None


def _source_changes(baseline):
    if baseline is None:
        return {"status": "unknown"}
    changed, seen = set(), set()
    for root in baseline.roots:
        for path, stat in scan_files(root, ".java"):
            seen.add(path)
            if (stat.st_mtime_ns, stat.st_size) != baseline.stamps.get(path):
                changed.add(path)
    changed.update(baseline.stamps.keys() - seen)
    return {"status": "changed" if changed else "unchanged", "changed_count": len(changed),
            "paths": sorted(map(str, changed))[:20], "basis": "Java source paths, sizes and modification times"}


def _native(root, paths, started):
    if not paths:
        return {"status": "not_provided"}
    counts = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    files, older = set(), []
    for name in paths:
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or path.suffix.lower() != ".xml" or not path.is_file():
            raise ValueError("Expected a JUnit XML file inside the run project.")
        if path in files:
            continue
        files.add(path)
        if path.stat().st_mtime < started:
            older.append(str(path.relative_to(root)))
        try:
            element = ET.parse(path).getroot()
        except ET.ParseError as error:
            raise ValueError("Invalid JUnit XML report.") from error
        suites = [node for node in element.iter("testsuite") if node.find("testsuite") is None]
        if not suites:
            raise ValueError("No JUnit testsuite found in report.")
        for suite in suites:
            for key in counts:
                value = int(suite.attrib.get(key, 0))
                if value < 0:
                    raise ValueError("Invalid JUnit count.")
                counts[key] += value
    return {"status": "older_than_run" if older else "observed", "files": len(files),
            "older_files": older, **counts, "scope": "Supplied XML only. Build exit status and revision are not established."}


def verification_report(manager, arguments):
    run_id = arguments["test_run_id"]
    with manager._lock:
        from .test_concurrency import find_attempt
        record = manager._history.get(run_id)
        attempt = find_attempt(manager, run_id)
    if record is None:
        from .fast_test_manager import FastTestManagerError
        raise FastTestManagerError("TEST_NOT_FINISHED" if attempt and not attempt.done.is_set()
                                   else "TEST_RUN_NOT_FOUND", "A retained, finished run is required.")
    root = record.options["project_path"]
    current = revision(root)
    try:
        branch = git_output(root, "branch", "--show-current").decode().strip() if current else None
    except ValueError:
        branch = None
    summary = record.summary
    return {"ok": True, "test_run_id": run_id, "project_path": str(root),
            "current_branch": branch, "current_head": current, "head_at_test": record.head,
            "selection": (record.comparison or {}).get("selection", []),
            "fast_test": {k: summary[k] for k in ("status", "passed", "tests", "passed_count", "failed_count",
                          "skipped_count", "error_code", "total_ms", "slow_tests") if k in summary},
            "source_check": _source_changes(record.baseline),
            "native": _native(root, arguments.get("native_reports"), record.started_at),
            "scope": "Selected tests only. Resources, build configuration and other modules require separate verification."}
