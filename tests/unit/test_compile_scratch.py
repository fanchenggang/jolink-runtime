from types import SimpleNamespace

import pytest

from jolink_runtime.launch.fast_test import FastTestError
from jolink_runtime.launch.fast_test_manager import FastTestManager, FastTestManagerError
from jolink_runtime.launch.test_selection import expand_class_patterns


def test_globs_do_not_inherit_an_unrelated_reactor_child(tmp_path):
    manager = FastTestManager()
    try:
        old = SimpleNamespace(project_root=tmp_path, module_root=tmp_path / "other")
        assert not manager._test_selection_in_module(old, ["*Test"])
        assert not manager._test_selection_in_module(old, [])
        providers = [{"kind": "surefire"}, {"kind": "failsafe"}]
        assert manager._plugin_kinds(providers, ["*Test", "*IT"]) == {"surefire", "failsafe"}
    finally:
        manager.close()


def test_globs_respect_packages_nested_classes_and_methods(tmp_path):
    for filename in ["BillingTest", "a/BillingTest", "a/BillingTest$Inner",
                     "a/b/BillingTwoTest", "a/b/SomeHelper", "b/OtherTest"]:
        path = tmp_path / (filename + ".class")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    result, matched = expand_class_patterns(tmp_path, ["a.**.Billing*Test", "a/Billing?est.java",
                                                       "BillingTest#exact", "b.Other*#one"])
    assert result == ("a.BillingTest", "a.b.BillingTwoTest", "BillingTest#exact", "b.OtherTest#one")
    assert matched["a/Billing?est.java"] == ["a.BillingTest"]
    assert expand_class_patterns(tmp_path, ["Billing*Test"])[0][0] == "BillingTest"
    with pytest.raises(FastTestError) as missing:
        expand_class_patterns(tmp_path, ["Billing*Test", "OtherMissing*"])
    assert missing.value.context["missing_selectors"] == ["OtherMissing*"]
    with pytest.raises(FastTestError, match="class names only"):
        expand_class_patterns(tmp_path, ["BillingTest#*"])


@pytest.mark.parametrize("options", [
    {"env": {"bad=key": "value"}}, {"system_properties": {"": "bad"}},
    {"env": {"name": "bad\0value"}}, {"system_properties": {"name": "bad\0value"}},
])
def test_invalid_jvm_overrides_do_not_start_build(tmp_path, options):
    manager = FastTestManager()
    try:
        with pytest.raises(FastTestManagerError, match="Invalid environment"):
            manager.start(project_path=tmp_path, source_files=[], tests=["Test"], **options)
        assert manager.status()["status"] == "idle"
    finally:
        manager.close()
