"""Explain a failed selection using only the modules and test roots reported by the build."""

import os
from pathlib import Path

from .java_source_layout import source_relative_path


def selection_hints(module_roots, arguments):
    tests = arguments.get("tests", [])
    matches = {test: [] for test in tests}
    wanted = {}
    for test in tests:
        owner = test.partition("#")[0].partition("$")[0]
        if owner:
            wanted.setdefault(owner.rsplit(".", 1)[-1] + ".java", []).append((owner, test))

    complete_modules = []
    eligible_modules = 0
    for module, roots in module_roots.items():
        found = {test: set() for test in tests}
        for root in roots:
            for directory, _, files in os.walk(root):
                for name in wanted.keys() & files:
                    source = Path(directory) / name
                    try:
                        relative = source_relative_path(source.read_bytes(), name, "utf-8")
                    except OSError:
                        continue
                    if relative is None:
                        continue
                    full_name = ".".join(relative.with_suffix("").parts)
                    for owner, test in wanted[name]:
                        if "." not in owner or owner == full_name:
                            found[test].add(full_name + test[len(owner):])
        for test, selectors in found.items():
            matches[test].extend({"project_path": str(module), "selector": value}
                                 for value in sorted(selectors))
        if tests and all(found.values()):
            eligible_modules += 1
        if tests and all(len(values) == 1 for values in found.values()):
            complete_modules.append({**arguments, "project_path": str(module),
                                     "tests": [next(iter(found[test])) for test in tests]})

    hints = {"selector_matches": matches}
    if eligible_modules == 1 and complete_modules and complete_modules[0] != arguments:
        hints["retry_arguments"] = complete_modules[0]
    return hints
