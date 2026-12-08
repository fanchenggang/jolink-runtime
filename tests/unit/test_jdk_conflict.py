"""Keep explicit JDK choices, but expose enough evidence to correct a conflict."""

from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from jolink_runtime.launch.fast_test_manager import FastTestManager
from jolink_runtime.launch.maven import MavenBuildSystemAdapter, MavenResolutionError
from jolink_runtime.launch.project_launcher import ProjectLaunchPipeline
from test_fast_test_result import attempt


@pytest.mark.parametrize("build,runtime", [(17, 17), (21, 17), (17, 21), (None, 21)])
def test_jdk_conflict_reports_target_selected_homes_and_sources(tmp_path, build, runtime):
    def jdk(version, source):
        return SimpleNamespace(home=tmp_path / f"jdk-{version}", source=source,
                               major_version=version, compiler_major_version=version)

    project = ET.fromstring("<project><properties><maven.compiler.release>21</maven.compiler.release></properties></project>")
    with pytest.raises(MavenResolutionError) as caught:
        MavenBuildSystemAdapter()._compiler_model(
            project, build_jdk=jdk(build, "idea_named_jdk"),
            runtime_jdk=jdk(runtime, "JAVA_HOME"))
    error = caught.value
    assert error.error_code == "FAST_COMPILE_JDK_INCOMPATIBLE"
    details = error.context["jdk_compatibility"]
    assert details["target_level"] == details["source_level"] == details["release_level"] == 21
    assert details["build_javac_major"] == build
    assert details["runtime_java_major"] == runtime
    assert details["build_java_home"] == str(tmp_path / f"jdk-{build}")
    assert details["build_jdk_source"] == "idea_named_jdk"
    assert details["runtime_jdk_source"] == "JAVA_HOME"
    assert "Java 21" in str(error) and details["build_java_home"] in str(error)
    assert "build_java_home" in error.suggested_next_step and "java_home" in error.suggested_next_step
    assert FastTestManager._error_next_step(error) == error.suggested_next_step
    launch_error = ProjectLaunchPipeline._maven_failure(error)
    assert launch_error.context == error.context
    assert launch_error.suggested_next_step == error.suggested_next_step


def test_fast_test_run_returns_jdk_details_without_expanding_periodic_status(tmp_path):
    current = attempt(tmp_path, state="failed", result={
        "ok": False, "passed": False, "error_code": "FAST_COMPILE_JDK_INCOMPATIBLE",
        "error": "Compiler target Java 21; build javac 17",
        "jdk_compatibility": {"target_level": 21, "build_javac_major": 17},
        "suggested_next_step": "Retry with build_java_home and java_home for JDK 21",
    })
    response = current.run_response()
    assert response == current.snapshot()
    assert response["jdk_compatibility"]["build_javac_major"] == 17
    assert "build_java_home" in response["suggested_next_step"]
    assert "jdk_compatibility" not in current.summary()
    assert current.summary()["next_action"]["arguments"]["action"] == "result"
