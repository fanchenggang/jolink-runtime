import json

from jolink_runtime.launch.processor_inputs import ProcessorInputs


def test_scoped_inputs_add_delete_restore_and_noop_reads(tmp_path, monkeypatch):
    main = tmp_path / "src/main/java/App.java"
    test = tmp_path / "src/test/java/AppTest.java"
    for path in (main, test):
        path.parent.mkdir(parents=True)
        path.write_text("fixture")
    config = tmp_path / ".jolink.json"
    config.write_text(json.dumps({"processor_inputs": {"main": ["input.txt"], "test": ["test-inputs"]}}))
    inputs = ProcessorInputs([{"module_root": str(tmp_path), "name": scope, "scope": scope,
                               "source_roots": [str(path.parent)]} for scope, path in (("main", main), ("test", test))])
    assert not inputs.changed_sources([main, test])
    (tmp_path / "input.txt").write_text("alpha")
    assert inputs.changed_sources([main, test]) == {main}
    inputs.built()
    reopened = ProcessorInputs(inputs.scopes)
    reopened.restore(json.loads(json.dumps(inputs.snapshot())))
    original = type(main).read_bytes
    def unexpected(path):
        raise AssertionError(f"No-op read: {path}")
    with monkeypatch.context() as patch:
        patch.setattr(type(main), "read_bytes", unexpected)
        assert not reopened.changed_sources([main, test])
    (tmp_path / "input.txt").unlink()
    assert reopened.changed_sources([main, test]) == {main}
    reopened.built()
    folder = tmp_path / "test-inputs"
    folder.mkdir()
    (folder / "config").write_text("test")
    assert reopened.changed_sources([main, test]) == {test}
