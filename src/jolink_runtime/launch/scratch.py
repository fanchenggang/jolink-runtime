"""Compile one external source into disposable output and supervise its main JVM."""

import os
import tempfile
import time
from pathlib import Path

from .contracts import BuildOperationSpec
from .java_command import JavaCommandMaterializer, argument_file_command, supports_argument_file, windows_command_too_long
from .java_source_layout import source_relative_path
from .test_output import TestOutputLog, read_test_output
from .toolchain import java_executable_path


def execute_scratch(project, attempt, supervisor):
    source = Path(attempt.scratch["source_file"])
    layout = source_relative_path(source.read_bytes(), source.name, "utf-8") or Path(source.name)
    name = attempt.scratch.get("main_class") or ".".join(layout.with_suffix("").parts)
    if name.startswith(("-", "@")):
        return {"ok": False, "error_code": "INVALID_ARGUMENT", "error": "Expected a Java class name."}
    java = java_executable_path(attempt.java_home) if attempt.java_home else project.test_java_executable
    javac = java.with_name("javac.exe" if os.name == "nt" else "javac")
    if not javac.is_file():
        return {"ok": False, "error_code": "SCRATCH_JDK_REQUIRED", "error": "Select a java_home containing javac."}

    compiler = project.compiler
    roots = [compiler.output_directory, *project.runtime_classpath]
    if attempt.scope == "test":
        roots.insert(0, compiler.test_output_directory)
        outputs = getattr(project.test_post, "test_outputs", {})
        roots = [outputs.get(p, p) for p in roots]
    roots = tuple(dict.fromkeys(roots))
    with tempfile.TemporaryDirectory(prefix="jolink-scratch-") as tmp:
        directory = Path(tmp)
        cp = os.pathsep.join(map(str, roots))
        if os.name == "nt" and windows_command_too_long([cp]):
            jar = directory / "classpath.jar"
            JavaCommandMaterializer._write_pathing_jar(jar, roots)
            cp = str(jar)
        args = attempt.scratch.get("args", ())
        props = [f"-D{key}={value}" for key, value in attempt.system_properties.items()]
        commands = (
            ("javac", (str(javac), "-proc:none", "-encoding", "UTF-8", "-classpath", cp,
                       "-d", tmp, str(source))),
            ("java", (str(java), "-Dfile.encoding=UTF-8", *props, "-classpath", tmp + os.pathsep + cp, name, *args)),
        )
        deadline = time.monotonic() + attempt.timeout_seconds
        logs = []
        result = {"main_class": name}
        for stage, command in commands:
            attempt.require_not_cancelled()
            if os.name == "nt" and windows_command_too_long(command) and supports_argument_file(java):
                command = argument_file_command(command, directory / (stage + ".args"))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result.update(ok=False, stage=stage, error_code="SCRATCH_TIMEOUT")
                break
            log = TestOutputLog(directory / (stage + ".log"), stage, "utf-8")
            logs.append(log)
            env = dict(project.runner_environment)
            if stage == "java":
                env.update(attempt.env)
            started = time.monotonic()
            operation = supervisor.run(BuildOperationSpec(
                argv=command, cwd=project.module_root, environment=env, output_capture=log.path,
                timeout_seconds=remaining, max_output_bytes=4 * 1024 * 1024,
                operation_name="scratch_" + stage), owner=attempt.owner)
            result[stage + "_ms"] = round((time.monotonic() - started) * 1000, 1)
            attempt.require_not_cancelled()
            result.update(ok=operation.succeeded, stage=stage, exit_code=operation.return_code)
            if not operation.succeeded:
                result["error_code"] = ("SCRATCH_TIMEOUT" if operation.timed_out else
                                        "SCRATCH_OUTPUT_LIMIT" if operation.output_limit_exceeded else
                                        "SCRATCH_COMPILE_FAILED" if stage == "javac" else "SCRATCH_RUN_FAILED")
                break
        result.update(read_test_output(logs, completed=True))
        result.pop("log_files", None)
        return result
