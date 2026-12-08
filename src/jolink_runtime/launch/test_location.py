"""Resolve editor locations using the JDT syntax tree and framework discovery."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .fast_test_manager import FastTestManagerError
from .test_execution import run_test_executions


def location_project(root, raw_file):
    root = Path(root).resolve(strict=True)
    file = (root / raw_file).resolve(strict=True)
    if not file.is_relative_to(root) or file.suffix != ".java" or not file.is_file():
        raise ValueError("test_file must identify a Java source inside project_path.")
    for directory in file.parents:
        if directory == root or any((directory / build).is_file() for build in
                                    ("pom.xml", "build.gradle", "build.gradle.kts")):
            return directory, file


def resolve_test_location(project, attempt, runner):
    file, line = attempt.location
    if not any(file.is_relative_to(Path(root).resolve()) for root in project.compiler.test_source_roots):
        raise FastTestManagerError("TEST_FILE_OUTSIDE_TEST_ROOTS", "The selected file is outside the module's test source roots.")
    declarations = project.compiler.test_location(file, line)
    classes = tuple(name for name in declarations["types"]
                    if (project.compiler.test_output_directory / (name.replace(".", "/") + ".class")).is_file())
    discovered = ()
    if classes:
        discovery = replace(attempt, tests=classes, operation="discover", parent=attempt)
        with TemporaryDirectory(dir=project.session_root, prefix="test-location-") as directory:
            result, _, _ = run_test_executions(runner, project, discovery, Path(directory) / "discover")
        discovered = result.discovered_tests
    choices = sorted({row["selector"] for row in discovered if "#" in row["selector"]
                      and row["selector"].partition("#")[0] in classes})
    matches = set(declarations["methods"]).intersection(choices)
    if len(matches) != 1 or len(set(declarations["methods"])) != 1:
        raise FastTestManagerError("TEST_LOCATION_NOT_RUNNABLE",
            "Select a line in a single discoverable test method.",
            context={"file": str(file), "line": line, "module": str(project.module_root), "runnable_tests": choices})
    attempt.tests = (matches.pop(),)
