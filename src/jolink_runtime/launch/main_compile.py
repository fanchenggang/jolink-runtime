"""Use application preparation and its persistent compiler without launching a JVM."""

from dataclasses import replace
from pathlib import Path

from .gradle_backend import verify_gradle_backend
from .jdt_compilation import accept_compile_session, open_compile_session
from .jdt_compile_session import JdtCompileError
from .jdt_launch_service import JdtLaunchService
from .jdt_workspace_store import JdtWorkspaceStore
from .maven_test_post import MavenTestPost
from .project_launcher import ProjectLaunchPipeline, ProjectLaunchRequest
from .runtime_preparation import prepared_runtime
from .toolchain import JavaToolchainResolver


class _CompileContext:
    """Project preparation belongs to this task, independent of any application."""

    def __init__(self, attempt, supervisor):
        self.attempt = attempt
        self.supervisor = supervisor

    def check_cancelled(self, _value=None):
        self.attempt.require_not_cancelled()

    transition = set_intent = set_build_plan = set_jvm_launch_plan = check_cancelled

    def run_operation(self, spec):
        self.check_cancelled()
        result = self.supervisor.run(spec, owner=self.attempt.owner)
        self.check_cancelled()
        return result


def prepare_main(manager, attempt):
    options = {key: Path(value).expanduser().resolve() for key in
               ("java_home", "build_java_home", "maven_home", "maven_settings")
               if (value := getattr(attempt, key))}
    if "java_home" in options:
        options.setdefault("build_java_home", options["java_home"])
    request = ProjectLaunchRequest(project_path=attempt.project_path, launch_name=None,
                                   jdwp_port=0, ready_port=0, startup_wait_timeout_seconds=0,
                                   build_system=attempt.build_system, compile_only=True, **options)
    current = manager._project
    if current and current.main_preparation and current.compiler.ready and current.main_request == request:
        if JdtLaunchService.configuration_rejection(current.main_preparation, request=request) is None:
            attempt.preparation["model"] = "memory"
            return current
    manager._drop_project()
    attempt.state = "bootstrapping"
    pipeline = ProjectLaunchPipeline()
    context = _CompileContext(attempt, manager._supervisor)
    directory = pipeline.create_attempt_directory(attempt.test_run_id)
    try:
        prepared = pipeline.prepare(context, request, attempt_directory=directory)
        attempt.preparation["model"] = "disk" if prepared.probe_cache_reused else "probe"

        def start(model):
            active = (prepared if model is prepared.gradle_model
                      else pipeline.native_gradle_launch(prepared, model))
            return _open_main(manager, attempt, context, pipeline, request, active)

        if prepared.gradle_model is not None:
            return verify_gradle_backend(prepared.gradle_model, start, context.check_cancelled)
        return start(None)
    except BaseException:
        pipeline.cleanup_attempt_directory(directory)
        raise


def _open_main(manager, attempt, context, pipeline, request, prepared):
    from .fast_test_manager import _FastTestProject

    plan = prepared.jdt_build_world_plan
    config = plan.compilation_configuration
    candidate = worker = None
    if not (config.get("maven_native") or config.get("gradle_native")):
        candidate, worker = prepared_runtime((prepared.build_jdk.home,), check_request=context.check_cancelled)
    workspace, compiler = open_compile_session(
        config, store=JdtWorkspaceStore(), project_root=plan.project_root, module_root=plan.module_root,
        candidate=candidate, worker_java=worker, resource_modules=plan.modules,
        build_java_home=prepared.build_jdk.home)

    def finish(full):
        if not full.compile_ok:
            raise JdtCompileError("JDT_COMPILE_FAILED" if workspace.reusable else "JDT_STARTUP_COMPILE_FAILED",
                                  "Main compilation failed.", context={"error_count": full.error_count,
                                  "diagnostics": list(full.diagnostics), "main_compile_ok": False})
        post = MavenTestPost.for_launch(prepared, compiler)
        if post:
            post.update_application(full, context.run_operation)
        context.check_cancelled()
        accept_compile_session(compiler, workspace)
        pipeline.save_cache(prepared, request)
        runtime = JdtLaunchService.runtime_plan(prepared, compiler, compiler.output_directory, post)
        return _FastTestProject(
            build_system=prepared.build_system, project_root=plan.project_root, module_root=plan.module_root,
            build_jdk=prepared.build_jdk, test_java_executable=runtime.java_executable,
            test_framework=None, test_working_directory=plan.module_root,
            runner_environment=JavaToolchainResolver.maven_environment(prepared.runtime_jdk),
            runner_jvm_arguments=(), compiler=compiler, runtime_classpath=runtime.classpath,
            upstream_source_roots=(), runner_support_provenance={}, session_root=workspace.root,
            workspace_lease=workspace, main_preparation=replace(prepared, gradle_model=None),
            main_request=request, main_post=post, skipped_compiler_checks=plan.skipped_compiler_checks,
            skipped_build_steps=plan.skipped_build_steps)

    try:
        return manager._run_compiler_initialization_transaction(
            attempt=attempt, compiler=compiler, finish=finish, reuse_workspace=workspace.reusable,
            probe_refreshed=not prepared.probe_cache_reused, run_operation=context.run_operation)
    except BaseException:
        workspace.release(clean=False)
        raise
