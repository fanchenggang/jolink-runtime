"""Public test operations which need no application or debugger state."""

from .fast_test_manager import FastTestManagerError
from pathlib import Path


def dispatch_test_operation(manager, arguments):
    try:
        action = arguments.get("action", "run")
        if action == "performance":
            from .performance import performance
            return performance(arguments.get("project_path"), arguments.get("limit", 10))
        if action == "affected":
            from .test_impact import affected
            return affected(manager, arguments)
        if action == "verification_report":
            from .verification_report import verification_report
            return verification_report(manager, arguments)
        if action in {"comparison_record", "compare"}:
            if action == "comparison_record":
                return {"ok": True, "record": manager.comparison_record(arguments["test_run_id"])}
            from .test_comparison import compare_runs
            def resolve(value):
                return manager.comparison_record(value) if isinstance(value, str) else value
            return compare_runs(resolve(arguments["baseline"]), resolve(arguments["current"]))
        overrides = {key: arguments[key] for key in ("env", "system_properties") if key in arguments}
        if action in {"compile", "scratch", "run", "run_grouped"}:
            from .test_location import location_project
            root = Path(arguments["project_path"]).resolve(strict=True)
            source_files = tuple(str(root / file) for file in arguments.get("source_files", ()))
            location = None
            if "test_file" in arguments:
                root, file = location_project(root, arguments["test_file"])
                location = (file, arguments["line"])
            groups = {}
            for group in arguments.get("groups", ()):
                module = (root / group["project_path"]).resolve(strict=True)
                if not module.is_dir():
                    raise ValueError("Each group must identify a module directory.")
                groups.setdefault(module, []).extend(group["tests"])
            return manager.start(project_path=root, tests=arguments.get("tests", ()),
                source_files=source_files, groups=tuple((m, tuple(dict.fromkeys(t))) for m, t in groups.items()),
                location=location, operation=action, short_wait_seconds=0, **overrides,
                scope=arguments.get("scope", "main") if action == "compile" else arguments.get("classpath", "test"),
                scratch={k: arguments[k] for k in ("source_file", "main_class", "args") if k in arguments},
                timeout_seconds=arguments.get("execution_timeout", 300),
                **{key: arguments[key] for key in ("java_home", "build_java_home", "maven_home", "maven_settings", "build_system", "test_task") if key in arguments})
        if arguments["action"] == "discover":
            return manager.start(project_path=Path(arguments["project_path"]), tests=(), source_files=(),
                operation="discover", **overrides, discovery_offset=arguments.get("offset", 0), discovery_limit=arguments.get("limit", 100), package_prefix=arguments.get("package_prefix", ""), class_name=arguments.get("class_name", ""),
                timeout_seconds=arguments.get("execution_timeout", 300), short_wait_seconds=0,
                **{key: arguments[key] for key in ("java_home", "build_java_home", "maven_home", "maven_settings", "build_system", "test_task") if key in arguments})
        if arguments["action"] == "result":
            return manager.result(arguments["test_run_id"], offset=arguments.get("offset", 0), limit=arguments.get("limit", 100))
        if arguments["action"] == "history":
            return manager.history(arguments.get("project_path", ""))
        if arguments["action"] == "rerun_failed":
            return manager.rerun_failed(arguments["test_run_id"],
                                       execution_timeout=arguments.get("execution_timeout"))
        raise FastTestManagerError("INVALID_ARGUMENT", "Unknown test operation.")
    except (FastTestManagerError, OSError, ValueError) as error:
        return {"ok": False, "error": str(error),
                "error_code": getattr(error, "error_code", "INVALID_ARGUMENT"),
                **getattr(error, "context", {})}
