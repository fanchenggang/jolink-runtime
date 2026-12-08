"""MCP regression for failed input selection and retrying the returned arguments."""
from pathlib import Path
from urllib.request import urlopen
from xml.etree import ElementTree as ET

import anyio
import pytest
from java_support import open_mcp_session, reserve_local_port, temporary_stderr
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, native_tests, run


@pytest.mark.mcp_java_e2e
def test_reactor_jdk_and_selector_recovery(tmp_path):
    env = environment(tmp_path)
    root, app, _, _, port = project_fixture(tmp_path, "maven", True)
    java = env["JAVA_HOME"]
    known = {"java_home": java, "build_java_home": java}
    selection = ["ReadyTest#resource"]
    other = root / "lib/src/test/java/other/ReadyTest.java"
    other.parent.mkdir(parents=True)
    other.write_text("package other; public class ReadyTest {}")
    launch = dict(action="launch", project_path=str(root), main_class="example.App",
                  ready_port=port, jdwp_port=reserve_local_port())

    async def scenario():
        with temporary_stderr() as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                idea = root / ".idea/workspace.xml"
                original = idea.read_bytes()
                tree = ET.fromstring(original)
                runner = ET.SubElement(tree, "component", name="MavenRunner")
                ET.SubElement(runner, "option", name="jreName", value="unregistered-fixture-sdk")
                try:
                    idea.write_bytes(ET.tostring(tree))
                    unresolved = await run(session, root, selection)
                    assert unresolved["configured_reference"] == "unregistered-fixture-sdk"
                    assert unresolved["jdk_candidates"] == [] and unresolved["discovery_reason"]
                    unavailable = await call(session, "java_application", **launch)
                    assert unavailable["launch_error"]["configured_reference"] == "unregistered-fixture-sdk"
                finally:
                    idea.write_bytes(original)
                missing = str(tmp_path / "absent-jdk")
                failed = await run(session, root, selection, java_home=java, build_java_home=missing)
                assert failed["error_code"] == "FAST_TEST_BUILD_JDK_UNAVAILABLE", failed
                assert failed["jdk_candidates"][0]["reason"] == "home_not_found"
                assert failed["jdk_argument"] == "build_java_home"
                assert Path(failed["jdk_candidates"][0]["home"]) == Path(missing)
                _assert_retry(failed, root, selection, java, missing)

                runtime_override = await run(session, root, selection, java_home=missing)
                assert runtime_override["jdk_argument"] == "java_home"
                assert runtime_override["retry_arguments"]["java_home"] == missing

                failed_launch = await call(session, "java_application", **launch,
                                           java_home=java, build_java_home=missing)
                assert failed_launch["launch_error"]["jdk_candidates"][0]["reason"] == "home_not_found", failed_launch
                try:
                    ambiguous = await run(session, root, selection, **known)
                    assert "retry_arguments" not in ambiguous
                    assert {row["selector"] for row in ambiguous["selector_matches"][selection[0]]} == {
                        "example.ReadyTest#resource", "other.ReadyTest#resource"}
                finally:
                    other.unlink()

                for target in (root, app):
                    failed = await run(session, target, selection, **known)
                    _assert_retry(failed, app, ["example.ReadyTest#resource"], java, java)
                    retry = dict(failed["retry_arguments"])
                    passed = await run(session, retry.pop("project_path"), retry.pop("tests"), **retry)
                    assert passed["passed"] and passed["passed_count"] == 1, passed
                try:
                    result = await call(session, "java_application", **launch, **known)
                    assert result["launch_phase"] == "runtime_active", result
                    with urlopen(f"http://127.0.0.1:{port}", timeout=5) as reply:
                        assert reply.read() == b"A"
                    result = await call(session, "java_application", action="restart", hotswap=False)
                    assert result["applied"] and result["apply_method"] == "restart", result
                    with urlopen(f"http://127.0.0.1:{port}", timeout=5) as reply:
                        assert reply.read() == b"A"
                finally:
                    await call(session, "java_application", action="stop")

    anyio.run(scenario)
    native_tests(root, env, ["test"], ["-Dtest=example.ReadyTest", "-Dsurefire.failIfNoSpecifiedTests=false"])


def _assert_retry(result, module, tests, java, build):
    args = result["retry_arguments"]
    assert Path(args["project_path"]) == module
    assert args["tests"] == tests
    assert (args["java_home"], args["build_java_home"]) == (java, build)
