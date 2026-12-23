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


def class_pattern(selector):
    return "*" in selector or "?" in selector


def module_selectors(selectors):
    """Select the supplied module directory for globs, expanded only after compilation."""
    return () if any(map(class_pattern, selectors)) else selectors


def compiled_classes(root):
    return sorted(path.relative_to(root).as_posix()[:-6].replace("/", ".")
                  for path in root.rglob("*.class") if path.name not in {"package-info.class", "module-info.class"})


def expand_class_patterns(root, selectors):
    """Expand class globs in the selected module. Never silently drop an unmatched pattern."""
    from .fast_test import FastTestError
    from .source_selection import ant_pattern

    classes = compiled_classes(root)
    matched = {}
    expanded = []
    for selector in selectors:
        if not class_pattern(selector):
            expanded.append(selector)
            continue
        owner, sep, method = selector.partition("#")
        if class_pattern(method):
            raise FastTestError("TEST_PATTERN_INVALID", "Wildcards are supported on class names only.")
        path = owner.removesuffix(".java").removesuffix(".class").replace(".", "/")
        pattern = ant_pattern(path if "/" in path else "**/" + path)
        names = [name for name in classes if ("$" not in name or "$" in owner)
                 and pattern.fullmatch(name.replace(".", "/"))]
        matched[selector] = names
        expanded.extend(name + sep + method for name in names)
    if missing := [key for key, names in matched.items() if not names]:
        raise FastTestError("TEST_SELECTOR_NOT_FOUND", "No compiled classes match one or more patterns.",
                            context={"missing_selectors": missing, "matched_classes": matched})
    return tuple(dict.fromkeys(expanded)), matched


def short_selectors(tests):
    return [s for s in tests if "." not in s.partition("#")[0]]


def resolve_short_selectors(project, attempt):
    """Resolve the requested class names against this build's test output."""
    short = short_selectors(attempt.tests)
    if not short:
        return
    root = project.compiler.test_output_directory
    names = {s.partition("#")[0] + ".class" for s in short}
    candidates = {name: set() for name in names}
    compiler = project.compiler
    if hasattr(compiler, "indexed_sources"):
        filenames = {name.split("$", 1)[0].removesuffix(".class") + ".java" for name in names}
        for source, (relative, _) in compiler.indexed_sources(filenames):
            if not any(Path(source).is_relative_to(r) for r in compiler.test_source_roots):
                continue
            relative = relative.split("/src/", 1)[-1].removeprefix("test-src/")
            package = Path(relative).parent
            for name in names:
                if (package / name).stem.partition("$")[0] == Path(source).stem and (root / package / name).is_file():
                    candidates[name].add(".".join((package / name).with_suffix("").parts))
    # Native backends and generated sources may have no JDT source mapping.
    for directory, _, files in (() if all(candidates.values()) else os.walk(root)):
        for name in names.intersection(files):
            path = (Path(directory) / name).relative_to(root)
            candidates[name].add(".".join(path.with_suffix("").parts))
    matches = {}
    for selector in short:
        owner, sep, method = selector.partition("#")
        matches[selector] = [
            {"project_path": str(project.module_root), "selector": qualified + sep + method}
            for qualified in sorted(candidates[owner + ".class"])
        ]
    ambiguous = [s for s in short if len(matches[s]) > 1]
    missing = [s for s in short if not matches[s]]
    if ambiguous or missing:
        from .fast_test_manager import FastTestManagerError
        raise FastTestManagerError(
            "TEST_SELECTOR_AMBIGUOUS" if ambiguous else "TEST_SELECTOR_NOT_FOUND",
            "Choose a qualified test class from selector_matches or check the test module.",
            context={"selector_matches": matches, "missing_selectors": missing})
    resolved = {key: values[0]["selector"] for key, values in matches.items()}
    attempt.tests = tuple(dict.fromkeys(resolved.get(s, s) for s in attempt.tests))
    attempt.preparation["resolved_selectors"] = resolved
