"""Focused checks for independent workspaces, reactor selection and shared tools."""

from pathlib import Path
from types import SimpleNamespace

from jolink_runtime.launch.configuration_inputs import (
    build_configuration_stamps, compare_configuration, preparation_stamps, scope_maven_stamps,
)
from jolink_runtime.launch.jdt_workspace_store import JdtWorkspaceStore
from jolink_runtime.launch.maven_resource_refresh import refresh_resources
from jolink_runtime.launch.toolchain import JavaToolchainCandidate, JavaToolchainResolver, probe_java_candidates


def test_reuse_secondary_slot_instead_of_removing_primary(tmp_path):
    store = JdtWorkspaceStore(tmp_path / "slots")

    def claim(version):
        return store.claim(project_root=tmp_path, module_root=tmp_path, identity={"id": version})

    first, second = claim(1), claim(2)
    assert first.slot == 0 and second.slot == second.busy_slots == 1
    for lease in (first, second):
        (lease.root / "workspace").mkdir(parents=True)
        lease.mark_initialized()
        lease.release(clean=True)
    reused = claim(2)
    assert reused.reusable and reused.root == second.root and not reused.busy_slots
    reused.release(clean=True)
    still_present = claim(1)
    assert still_present.reusable and still_present.root == first.root
    still_present.release(clean=True)


def test_reactor_keeps_parents_and_selected_module_sensitive(tmp_path):
    root = tmp_path / "pom.xml"
    root.write_text("<project><modules><module>app</module><module>other</module></modules></project>")
    app, sibling = tmp_path / "app", tmp_path / "other"
    for directory in [app, sibling]:
        directory.mkdir()
        (directory / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>")

    def stamps():
        return build_configuration_stamps(app, "maven", ())

    old = scope_maven_stamps(stamps(), app, [{"module_root": str(app)}])
    assert old[str(sibling / "pom.xml")].startswith("leaf:")
    (sibling / "pom.xml").write_text("<project><artifactId>demo</artifactId><description>changed</description></project>")
    assert compare_configuration(old, stamps())
    (sibling / "pom.xml").write_text("<project><artifactId>new</artifactId></project>")
    assert not compare_configuration(old, stamps())
    (sibling / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>")
    (app / "pom.xml").write_text("<project><artifactId>demo</artifactId><description>changed</description></project>")
    assert not compare_configuration(old, stamps())


def test_resource_delta_never_publishes_partial_selection(tmp_path):
    src, native, prepared = [tmp_path / d for d in ("in", "classes", "prepared")]
    for folder in (src, native, prepared):
        folder.mkdir()
        for name in ("a", "b"):
            (folder / name).write_bytes(b"old")
    sets = [{"directory": str(src), "prepared": str(prepared), "output": str(native), "filtering": True}]

    def scan(before=None):
        return preparation_stamps([native, prepared], resource_sets=sets, baseline=before)

    before = scan()
    (src / "a").touch()
    assert before == scan(before)
    (src / "a").write_bytes(b"one")
    (src / "b").write_bytes(b"$" + b"{needs.maven}")
    assert not refresh_resources(before, scan(before), sets)
    assert (native / "a").read_bytes() == b"old"
    (src / "b").write_bytes(b"two")
    assert refresh_resources(before, scan(before), sets)
    assert before == scan(before)
    for folder in (native, prepared):
        assert (folder / "a").read_bytes() == b"one"
        assert (folder / "b").read_bytes() == b"two"
    (src / "a").unlink()
    assert not refresh_resources(before, scan(before), sets)


def test_shared_jdk_version_invalidates_on_javac_replacement(tmp_path, monkeypatch):
    for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
        monkeypatch.delenv(name, raising=False)
    jdk = tmp_path / "jdk"
    (jdk / "bin").mkdir(parents=True)
    (jdk / "release").write_text('JAVA_VERSION="21"')
    candidate = JavaToolchainCandidate.from_home(jdk, "explicit")
    for program in (candidate.java_executable, candidate.javac_executable):
        program.touch()
        program.chmod(0o755)
    seen = []

    def run(spec):
        seen.append(Path(spec.argv[0]))
        with spec.output_capture.open("ab") as stream:
            stream.write(b'openjdk version "21.0.1"\njavac 21.0.1\n')
        return SimpleNamespace(succeeded=True)

    def probe(folder):
        cwd = tmp_path / folder
        cwd.mkdir()
        selected, rejected = probe_java_candidates(JavaToolchainResolver(), [candidate],
            cwd=cwd, log=cwd / "log", run_operation=run, for_build=True, operation_prefix="test")
        assert selected and not rejected

    probe("one")
    probe("two")
    assert seen == [candidate.java_executable, candidate.javac_executable]
    candidate.javac_executable.write_bytes(b"replacement")
    probe("three")
    assert seen[-1] == candidate.javac_executable and len(seen) == 3


def test_grouped_measurements_are_path_free(tmp_path, monkeypatch):
    from jolink_runtime.launch import performance
    from jolink_runtime.launch.fast_test_manager import TestAttempt
    from jolink_runtime.launch.process_supervisor import AttemptToken

    db = tmp_path / "measurements.db"
    monkeypatch.setenv("JOLINK_PERFORMANCE_DB", str(db))
    item = TestAttempt("sample", 1, AttemptToken("sample", 1), tmp_path, (), (), 30)
    item.operation, item.state = "run_grouped", "completed"
    item.result = {"passed": True, "groups": [
        {"preparation": {"model": "disk", "workspace": "reopened", "workspace_slot": 1}},
        {"preparation": {"model": "probe", "reason": "preparation_inputs_changed",
                         "changed_inputs": [{"path": "sensitive-name", "change": "modified"}]}}]}
    performance.record_performance(item)
    report = performance.performance()
    assert report["group_models"] == {"disk": 1, "probe": 1}
    assert report["recent"][0]["groups"][1]["changed_inputs"] == {"modified": 1}
    assert b"sensitive-name" not in db.read_bytes()
