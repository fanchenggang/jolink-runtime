"""Real MCP: a Java 21 project with a JDK 17 Maven Runner, then explicit recovery."""

import http.client
import json
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

import anyio
import pytest
from java_support import open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_application_java_home import call
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import run


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("named", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name != "nt", reason="Windows IDEA registration and legacy path length"))])
def test_jdk_conflict_failure_recovery_reuse_restart_and_reopen(tmp_path, named):
    require_real_mcp_java_e2e()
    jdk17 = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    jdk21 = os.environ.get("JOLINK_TEST_JAVA21_HOME")
    if not jdk17 or not jdk21:
        pytest.skip("set JOLINK_TEST_JAVA17_HOME and JOLINK_TEST_JAVA21_HOME")
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    pom.write_text(pom.read_text().replace("<properties>", "<properties><maven.compiler.release>21</maven.compiler.release>"))
    idea = root / ".idea/workspace.xml"
    xml = ET.parse(idea)
    runner = ET.SubElement(xml.getroot(), "component", name="MavenRunner")
    ET.SubElement(runner, "option", name="jreName", value="stale17" if named else jdk17)
    xml.write(idea, encoding="unicode")
    original_idea = idea.read_bytes()
    env = {**os.environ, "JAVA_HOME": jdk17,
           "PATH": str(Path(jdk17) / "bin") + os.pathsep + os.environ["PATH"],
           "MAVEN_ARGS": os.environ.get("MAVEN_ARGS", "")}
    overrides = {"build_java_home": jdk21, "java_home": jdk21}
    if named:
        env.update(APPDATA=str(tmp_path / "ide"), JAVA21_HOME=jdk21)
        table = tmp_path / "ide/JetBrains/options/jdk.table.xml"
        table.parent.mkdir(parents=True)
        table.write_text(f'<application><jdk><name value="stale17"/><homePath value="{jdk17}"/></jdk></application>')
        (root / ".idea/misc.xml").write_text(
            '<project><component name="ProjectRootManager" project-jdk-name="stale17"/></project>')
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        package = "example.management.subscription.promotion.infrastructure.fallback"
        name = "RemoteMembershipManualGrantServiceFallbackImplementationFactory"
        extra = root / "src/main/java" / package.replace(".", "/") / (name + ".java")
        extra.parent.mkdir(parents=True)
        extra.write_text(f"package {package}; public class {name} {{}}")
    evidence = []

    def response():
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/")
            result = connection.getresponse()
            assert result.status == 200
            return result.read().decode()
        finally:
            connection.close()

    def conflict(result):
        assert result["error_code"] == "FAST_COMPILE_JDK_INCOMPATIBLE", result
        details = result["jdk_compatibility"]
        assert details["target_level"] == 21 and details["build_javac_major"] == 17, result
        assert Path(details["build_java_home"]).resolve() == Path(jdk17).resolve()
        assert details["build_jdk_source"] == "idea_explicit_jdk"
        assert "build_java_home" in result["suggested_next_step"]

    async def scenario():
        try:
            for reopened in (False, True):
                with (tmp_path / f"mcp-{reopened}.log").open("w+", encoding="utf-8") as log:
                    async with open_mcp_session(log, environment=env) as session:
                        async def launch(**options):
                            result = await call(session, "java_application", action="launch",
                                                project_path=str(root), main_class="example.App",
                                                ready_port=port, jdwp_port=reserve_local_port(), **options)
                            evidence.append(result)
                            return result

                        try:
                            if named:
                                automatic = await run(session, root, ["ReadyTest"], timeout=30)
                                assert automatic.get("passed"), automatic
                                assert automatic["phase_ms"]["git"] < 5000
                                assert Path(automatic["preparation"]["build_java_home"]) == Path(jdk21)
                                assert automatic["preparation"]["model"] == ("disk" if reopened else "probe")
                            elif not reopened:
                                failed = await run(session, root, ["example.ReadyTest"])
                                evidence.append(failed)
                                conflict(failed)
                                failed_launch = await launch()
                                conflict(failed_launch["launch_error"])
                            tested = await run(session, root, ["example.ReadyTest"], **overrides)
                            evidence.append(tested)
                            assert tested.get("passed") is True, tested
                            if named:
                                assert tested["preparation"]["model"] == "memory", tested
                                assert tested["total_ms"] < 15000, tested
                            if reopened:
                                assert tested["compiled_source_count"] == 0, tested
                            else:
                                reused = await run(session, root, ["example.ReadyTest"], **overrides)
                                evidence.append(reused)
                                assert reused.get("passed") and reused["compiled_source_count"] == 0, reused
                            launched = await launch(**({} if named and not reopened else overrides))
                            assert launched.get("launch_phase") == "runtime_active", launched
                            assert response() == "A"
                            if reopened:
                                assert launched["probe_cache_reused"], launched
                            else:
                                source.write_text(source.read_text().replace("return Character.toString", 'return "changed-"+Character.toString'))
                                changed = await run(session, root, ["example.ReadyTest"], **overrides)
                                evidence.append(changed)
                                assert changed.get("passed") is False and changed.get("failed_count") == 1, changed
                                test = root / "src/test/java/example/ReadyTest.java"
                                test.write_text(test.read_text().replace('System.getProperty("expected")', '"changed-"+System.getProperty("expected")'))
                                fixed = await run(session, root, ["example.ReadyTest"], **overrides)
                                evidence.append(fixed)
                                assert fixed.get("passed") is True, fixed
                                reloaded = await call(session, "java_application", action="restart")
                                evidence.append(reloaded)
                                assert reloaded.get("applied") is True, reloaded
                                assert response() == "changed-A"
                                restarted = await call(session, "java_application", action="restart", hotswap=False)
                                evidence.append(restarted)
                                assert restarted.get("applied") and restarted.get("apply_method") == "restart", restarted
                                assert response() == "changed-A"
                                # Restore fixture semantics before testing persistence across MCP processes.
                                source.write_text(source.read_text().replace('return "changed-"+Character.toString', "return Character.toString"))
                                test.write_text(test.read_text().replace('"changed-"+System.getProperty("expected")', 'System.getProperty("expected")'))
                                assert (await run(session, root, ["example.ReadyTest"], **overrides)).get("passed")
                                assert (await call(session, "java_application", action="restart")).get("applied")
                                assert response() == "A"
                        finally:
                            await call(session, "java_application", action="stop")
            assert idea.read_bytes() == original_idea
        finally:
            (tmp_path / "results.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    anyio.run(scenario)
