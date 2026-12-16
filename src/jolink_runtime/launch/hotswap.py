"""Apply loaded definitions and defer disk-backed classes in managed launches."""

from ..adapters.java.jdwp_client import Cmd, JDWPCommandOutcomeUnknown


def apply_definitions(runtime, jdwp, compiler, prepared, paths):
    files = []
    for relative in paths:
        path, file = compiler.class_file(relative)
        name = path.removesuffix(".class").replace("/", ".")
        files.append((name, "L" + name.replace(".", "/") + ";", file))
    process = runtime._proc.current
    managed = bool(prepared.jvm_plan is not None and process and process.owned and not process.jar_path
                   and compiler.output_directory in prepared.jvm_plan.classpath
                   and not any(str(arg).startswith("-Djava.system.class.loader=") for arg in prepared.jvm_plan.jvm_args))
    packages_by_root = getattr(prepared.jvm_plan, "runtime_module_packages", {})
    loader = None
    if managed:
        main = jdwp.classes_by_signature("L" + prepared.jvm_plan.main_class.replace(".", "/") + ";")
        if len(main) == 1:
            loader = jdwp.reference_type_class_loader(main[0].reference_type_id)
        managed = loader is not None and runtime._object_class_signature(jdwp, loader) in {
            "Ljdk/internal/loader/ClassLoaders$AppClassLoader;", "Lsun/misc/Launcher$AppClassLoader;"}
    paused = False
    try:
        if managed:
            error, _ = jdwp._command(Cmd.VM, 8, outcome_unknown_operation="VirtualMachine.Suspend for apply")
            jdwp._raise_rejected(error, command_set=Cmd.VM, command=8, operation="VirtualMachine.Suspend")
            paused = True
        definitions, names, signatures, deferred = {}, set(), set(), set()
        for name, signature, file in files:
            loaded = jdwp.classes_by_signature(signature)
            if len(loaded) > 1:
                return "AMBIGUOUS_CLASS_LOADER", names, signatures, deferred
            if not loaded:
                packages = packages_by_root.get(file.parents[name.count(".")])
                if packages is not None and name.rpartition(".")[0] not in packages:
                    return "MODULE_PACKAGES_CHANGED", names, signatures, deferred
                if packages is None and process and process.owned and not (
                    managed and any(file.is_relative_to(entry) for entry in prepared.jvm_plan.classpath if entry.is_dir())
                ):
                    return "CLASS_NOT_LOADED", names, signatures, deferred
                deferred.add(name)
                continue
            if managed and jdwp.reference_type_class_loader(loaded[0].reference_type_id) != loader:
                return "CUSTOM_CLASS_LOADER", names, signatures, deferred
            definitions[loaded[0].reference_type_id] = file.read_bytes()
            names.add(name)
            signatures.add(signature)
        if definitions:
            jdwp.redefine_classes(definitions)
        return None, names, signatures, deferred
    finally:
        if paused:
            error, _ = jdwp._command(Cmd.VM, 9, outcome_unknown_operation="VirtualMachine.Resume after apply")
            if error:
                raise JDWPCommandOutcomeUnknown(packet_id=0, command_set=Cmd.VM, command=9,
                    operation="VirtualMachine.Resume after apply", cause=RuntimeError(f"resume error {error}"))
