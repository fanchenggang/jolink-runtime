"""Read-only Java test recommendations. No build tools or application launches."""
import os
import re
import subprocess
from pathlib import Path

from .java_source_layout import source_relative_path


def git_output(root, *args):
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            # Never inherit the MCP transport. Git for Windows can block on
            # the pipe while the server is waiting for its next request.
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Git could not read this project or revision. Check changes or pass source_files.") from exc


def _changes(root, changes, files):
    if files:
        if changes:
            raise ValueError("Choose source_files or changes.")
        return [(root / name).resolve() for name in files]
    changes = changes or "working_tree"
    if changes == "working_tree":
        try:
            git_output(root, "rev-parse", "--verify", "HEAD")
        except ValueError:
            data = git_output(root, "ls-files", "-z", "--cached", "--", ".")
        else:
            data = git_output(root, "diff", "--relative", "--no-ext-diff", "--no-renames", "--name-only", "-z", "HEAD", "--", ".")
        data += git_output(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    else:
        refs = changes.split("..")
        if len(refs) != 2 or not all(refs):
            raise ValueError("Use working_tree or base..head.")
        commits = [git_output(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
                   for ref in refs]
        data = git_output(root, "diff", "--relative", "--no-ext-diff", "--no-renames", "--name-only", "-z", *commits, "--", ".")
    return [(root / os.fsdecode(p)).resolve() for p in data.split(b"\0") if p]


def _test_roots(root, project):
    if project and project.project_root == root and project.module_root == root:
        for directory in project.compiler.test_source_roots:
            directory = Path(directory).resolve()
            if directory.is_relative_to(root):
                yield root, directory
    for directory, folders, _ in os.walk(root):
        folders[:] = [name for name in folders if name not in {
            "target", "build", "out", "node_modules", "vendor", ".gradle", ".git", ".idea", ".venv"
        }]
        if "src" in folders:
            module = Path(directory)
            yield module, module / "src/test/java"
            yield module, module / "src/integrationTest/java"


def affected(manager, arguments):
    root = Path(arguments["project_path"]).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("project_path must be a directory.")
    files = set(_changes(root, arguments.get("changes"), arguments.get("source_files")))
    if any(not file.is_relative_to(root) for file in files):
        raise ValueError("Changed files must be inside project_path.")
    names = {p.stem for p in files if p.suffix == ".java"}
    with manager._lock:
        recent = {(record.comparison["project_path"], s.partition("#")[0])
                  for record in manager._history.values() if record.comparison
                  for s in record.comparison["selection"]}
        project = next((w._project for w in (manager, *getattr(manager, "_peers", ()))
                        if w._project and w._project.project_root == root), None)
    rows, visited = [], set()
    unreadable = 0
    for module, directory in _test_roots(root, project) if names else ():
        if directory in visited or not directory.is_dir() or not directory.resolve().is_relative_to(root):
            continue
        visited.add(directory)
        for path in directory.rglob("*.java"):
            if not path.resolve().is_relative_to(root):
                continue
            try:
                data = path.read_bytes()
                text = data.decode("utf-8-sig")
            except (OSError, UnicodeError):
                unreadable += 1
                continue
            text = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', " ", text, flags=re.S)
            if not re.search(r"(@(?:[\w.]+\.)?(?:Test|ParameterizedTest|TestFactory|RepeatedTest)\b|extends\s+TestCase\b)", text) and not path.stem.endswith(("Test", "Tests", "IT")):
                continue
            evidence = []
            if path.resolve() in files:
                evidence.append("changed_test")
            if any(path.stem == name + suffix for name in names for suffix in ("Test", "Tests", "IT")):
                evidence.append("same_class_name")
            refs = names.intersection(re.findall(r"[\w$]+", text)) - {path.stem}
            if refs:
                evidence.append("source_reference")
            if not evidence:
                continue
            relative = source_relative_path(data, path.name, "utf-8")
            if relative is None:
                continue
            selector = ".".join(relative.with_suffix("").parts)
            rows.append({"selector": selector, "project_path": str(module), "reasons": evidence,
                         "references": sorted(refs), "recently_run": (str(module), selector) in recent})
    rows.sort(key=lambda r: ("changed_test" not in r["reasons"], -len(r["reasons"]),
                             not r["recently_run"], r["project_path"], r["selector"]))
    offset, limit = arguments.get("offset", 0), arguments.get("limit", 100)
    return {"ok": True, "changed_count": len(files), "unreadable_test_sources": unreadable,
            "recommended_tests": rows[offset:offset+limit], "total_count": len(rows),
            "next_offset": offset+limit if offset+limit < len(rows) else None,
            "coverage": "Source-name and lexical reference suggestions in the checkout. Indirect dependencies, resources and runtime wiring may require more tests."}
