from types import SimpleNamespace

import pytest

from jolink_runtime.launch.hotswap import apply_definitions
from jolink_runtime.adapters.java.jdwp_client import JDWPCommandOutcomeUnknown


@pytest.mark.parametrize("outcome", ["success", "ambiguous", "unknown"])
def test_final_classification_and_redefine_share_balanced_vm_pause(tmp_path, outcome):
    output = tmp_path / "classes"
    output.mkdir()
    for name in ("Live", "Lazy"):
        (output / (name + ".class")).write_bytes(name.encode())
    compiler = SimpleNamespace(output_directory=output, class_file=lambda relative: (relative, output / relative))
    plan = SimpleNamespace(main_class="Main", classpath=(output,), jvm_args=())
    runtime = SimpleNamespace(_proc=SimpleNamespace(current=SimpleNamespace(owned=True, jar_path=None)),
                              _object_class_signature=lambda *args: "Ljdk/internal/loader/ClassLoaders$AppClassLoader;")
    events = []
    class Wire:
        paused = False
        def classes_by_signature(self, signature):
            if signature == "LMain;": return [SimpleNamespace(reference_type_id=0)]
            assert self.paused, "Final classification must occur after VM.Suspend"
            events.append(signature)
            if signature == "LLazy;": return []
            return [SimpleNamespace(reference_type_id=i) for i in range(2 if outcome == "ambiguous" else 1)]
        def reference_type_class_loader(self, _): return 9
        def _command(self, command_set, command, **kwargs):
            events.append(command)
            self.paused = command == 8
            return 0, b""
        def _raise_rejected(self, *args, **kwargs): pass
        def redefine_classes(self, definitions):
            assert self.paused
            events.append("redefine")
            assert list(definitions.values()) == [b"Live"]
            if outcome == "unknown":
                raise JDWPCommandOutcomeUnknown(packet_id=1, command_set=1, command=18,
                    operation="RedefineClasses", cause=TimeoutError())
    wire = Wire()
    def apply():
        return apply_definitions(runtime, wire, compiler, SimpleNamespace(jvm_plan=plan), ["Live.class", "Lazy.class"])
    if outcome == "unknown":
        with pytest.raises(JDWPCommandOutcomeUnknown): apply()
    else:
        reason, names, signatures, deferred = apply()
        if outcome == "success":
            assert reason is None and names == {"Live"} and deferred == {"Lazy"}
        else:
            assert reason == "AMBIGUOUS_CLASS_LOADER" and "redefine" not in events
    assert events[0] == 8 and events[-1] == 9
    assert events.count(8) == events.count(9) == 1
    assert events.count("redefine") <= 1 and not wire.paused
