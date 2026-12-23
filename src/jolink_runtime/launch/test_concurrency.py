"""Select independent build workers under the session lock."""

from .gradle_probe import gradle_build_root
from .maven_reactor import maven_build_root


def _roots(attempt):
    for path in (attempt.project_path, *(module for module, _ in attempt.groups)):
        if attempt.build_system != "gradle" and (path / "pom.xml").is_file():
            yield maven_build_root(path)
        else:
            yield gradle_build_root(path) or path


def select_worker(manager, attempt):
    from .fast_test_manager import FastTestManager, FastTestManagerError

    idle = []
    roots = None
    for worker in manager.workers():
        active = worker._active
        if active is None or active.done.is_set():
            idle.append(worker)
            continue
        if roots is None:
            roots = tuple(_roots(attempt))
        if any(a.is_relative_to(b) or b.is_relative_to(a) for b in _roots(active) for a in roots):
            raise FastTestManagerError(
                "TEST_ALREADY_RUNNING", "Another Fast Test attempt is active for this build.",
                context={"test_run_id": active.test_run_id},
            )
    for worker in idle:
        if getattr(worker._project, "project_root", None) == attempt.project_path:
            return worker
    if idle:
        return idle[0]
    # Each simultaneous build owns its compiler, cancellation and subprocesses.
    # Keep a single session-wide history and use idle workers for later requests.
    worker = FastTestManager()
    worker._lock = manager._lock
    worker._history = manager._history
    manager._peers.append(worker)
    return worker


def find_attempt(manager, run_id):
    for worker in (manager, *getattr(manager, "_peers", ())):
        for attempt in (worker._active, getattr(worker, "_last", None)):
            if attempt is not None and attempt.test_run_id == run_id:
                return attempt
    return None
