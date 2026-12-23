"""Fast, local regressions for test selection, observation and reporting."""
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from jolink_runtime.launch.configuration_inputs import changed_inputs
from jolink_runtime.launch.fast_test_cache import FastTestCache
from jolink_runtime.launch.idea_environment import IdeaBuildPreferences
from jolink_runtime.launch.project_jdk import language_level, build_candidates
from jolink_runtime.launch.test_impact import affected
from jolink_runtime.launch.test_selection import resolve_short_selectors
from jolink_runtime.launch.fast_test_manager import FastTestManagerError
from jolink_runtime.launch.verification_report import _native, capture_sources, _source_changes


def test_maven_parent_gradle_and_explicit_choices(tmp_path):
    module = tmp_path / "app"
    module.mkdir()
    (module / "pom.xml").write_text("<project><parent/></project>")
    (tmp_path / "pom.xml").write_text("<project><properties><java.version>21</java.version>"
        "<maven.compiler.release>${java.version}</maven.compiler.release></properties></project>")
    assert language_level(module, "maven") == 21
    (module / "build.gradle.kts").write_text("// JavaLanguageVersion.of(8)\njava.toolchain.languageVersion.set(JavaLanguageVersion.of(21))")
    assert language_level(module, "gradle") == 21
    choices = (SimpleNamespace(major_version=17),)
    assert build_candidates(choices, IdeaBuildPreferences(maven_runner_jdk_name="17"), module, "maven") is choices
    assert build_candidates(choices, IdeaBuildPreferences(project_jdk_name="17"), module, "maven") is choices


def test_missing_ambiguous_and_nested_selection(tmp_path):
    project = SimpleNamespace(compiler=SimpleNamespace(test_output_directory=tmp_path), module_root=tmp_path)
    attempt = SimpleNamespace(tests=("Example$Nested#works",), preparation={})
    with pytest.raises(FastTestManagerError) as absent:
        resolve_short_selectors(project, attempt)
    assert absent.value.error_code == "TEST_SELECTOR_NOT_FOUND"
    for package in ("left", "right"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "Example$Nested.class").touch()
    with pytest.raises(FastTestManagerError) as error:
        resolve_short_selectors(project, attempt)
    assert error.value.error_code == "TEST_SELECTOR_AMBIGUOUS"
    assert len(error.value.context["selector_matches"][attempt.tests[0]]) == 2
    (tmp_path / "right/Example$Nested.class").unlink()
    resolve_short_selectors(project, attempt)
    assert attempt.tests == ("left.Example$Nested#works",)


def test_cache_miss_lists_only_changed_paths(tmp_path):
    source = tmp_path / "input"
    source.write_text("private contents")
    snapshot = {"preparation_inputs": [str(source)], "preparation_stamps": {str(source): [0, 0]}}
    details = {}
    assert FastTestCache.snapshot_miss_reason(tmp_path, "maven", snapshot, details=details) == "preparation_inputs_changed"
    assert details["changed_inputs"] == [{"path": str(source), "change": "modified"}]
    assert "private" not in str(details)
    assert changed_inputs({}, {str(i):"value" for i in range(9)})["more_changes"]


def test_impact_git_worktree_range_and_scope(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=tests", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init")
    source = tmp_path / "Feature.java"
    source.write_text("class Feature {}")
    tests = tmp_path / "mod/src/test/java/sample"
    tests.mkdir(parents=True)
    (tests / "ExampleTest.java").write_text("package sample; class ExampleTest { Feature value; }")
    (tests / "OtherTest.java").write_text("package sample; class OtherTest { /* Feature */ }")
    git("add", ".")
    git("commit", "-m", "fixture")
    manager = SimpleNamespace(_lock=threading.RLock(), _history={}, _project=None)
    def check(**opts):
        return affected(manager, {"project_path": str(tmp_path), **opts})["recommended_tests"]
    assert not check()
    source.write_text("class Feature { int i; }")
    expected = check()
    assert [row["selector"] for row in expected] == ["sample.ExampleTest"]
    git("commit", "-am", "change")
    assert check(changes="HEAD~1..HEAD") == expected
    new = tests / "NewTest.java"
    new.write_text("package sample; class NewTest {}")
    assert check()[0]["reasons"] == ["changed_test"]
    with pytest.raises(ValueError):
        check(source_files=["../Outside.java"])


def test_retained_baseline_and_native_reports(tmp_path):
    source = tmp_path / "One.java"
    source.touch()
    compiler = SimpleNamespace(workspace_source_roots=lambda: (tmp_path,),
        _source_stamps={source:(source.stat().st_mtime_ns, 0)})
    baseline = capture_sources(compiler)
    assert capture_sources(compiler) is baseline
    assert _source_changes(baseline)["status"] == "unchanged"
    source.unlink()
    (tmp_path / "Two.java").touch()
    assert _source_changes(baseline)["changed_count"] == 2
    xml = tmp_path / "TEST-one.xml"
    xml.write_text('<testsuite tests="2" failures="1"/>')
    assert _native(tmp_path, [xml.name, xml.name], 0)["tests"] == 2
    assert _native(tmp_path, [xml.name], xml.stat().st_mtime+2)["status"] == "older_than_run"
    with pytest.raises(ValueError):
        _native(tmp_path, [str(Path(__file__))], 0)


def test_discover_protocol_error_keeps_stdio_alive():
    packets = [
        {"id":1, "method":"initialize", "params":{"protocolVersion":"2024-11-05", "capabilities":{},
         "clientInfo":{"name":"smoke","version":"1"}}},
        {"method":"notifications/initialized"}, {"id":2, "method":"server/discover"},
        {"id":3, "method":"tools/list"},
    ]
    import anyio
    from mcp import types
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from mcp.shared.message import SessionMessage
    import tempfile

    async def scenario():
        params = StdioServerParameters(command=sys.executable, args=["-m", "jolink_runtime.transport.stdio"])
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
            async with stdio_client(params, errlog=stderr) as (receive, send):
                with anyio.fail_after(45):
                    replies = {}
                    for packet in packets:
                        message = types.JSONRPCMessage.model_validate(dict(packet, jsonrpc="2.0"))
                        await send.send(SessionMessage(message))
                        if "id" in packet:
                            reply = (await receive.receive()).message.root
                            replies[reply.id] = reply
                    assert replies[2].error.code == -32601
                    assert len(replies[3].result["tools"]) == 6
            stderr.seek(0)
            assert "validation errors for ClientRequest" not in stderr.read()

    anyio.run(scenario)
