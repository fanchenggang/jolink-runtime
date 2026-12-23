"""Conservative build JVM hints. The native Probe remains authoritative."""
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .toolchain import JavaToolchainCandidate


def _level(value):
    match = re.fullmatch(r"(?:1\.)?(\d{1,2})", value.strip())
    if match and 8 <= int(match[1]) <= 26:
        return int(match[1])


def _maven(project):
    # Only follow local parent declarations, never resolve remote POMs here.
    path = project / "pom.xml"
    seen, properties, compiler = set(), {}, {}
    while path.is_file() and path not in seen and len(seen) < 16:
        seen.add(path)
        root = ET.parse(path).getroot()
        for item in root.findall("./{*}properties/*"):
            properties.setdefault(item.tag.split("}")[-1], (item.text or "").strip())
        for plugin in root.findall("./{*}build/{*}plugins/{*}plugin"):
            if plugin.findtext("{*}artifactId") == "maven-compiler-plugin":
                for item in plugin.findall("./{*}configuration/*"):
                    compiler.setdefault(item.tag.split("}")[-1], (item.text or "").strip())
        parent = root.find("{*}parent")
        if parent is None:
            break
        relative = parent.findtext("{*}relativePath", "../pom.xml").strip()
        if not relative or Path(relative).is_absolute() or ":" in relative:
            break
        path = (path.parent / relative).resolve()
        if path.is_dir():
            path /= "pom.xml"
    for name in ("release", "target", "source", "java.version"):
        value = compiler.get(name, properties.get("maven.compiler." + name, "")) if name != "java.version" else properties.get(name, "")
        if value:
            for _ in range(4):
                if not value.startswith("${") or not value.endswith("}"):
                    break
                value = properties.get(value[2:-1], "")
            return _level(value)


def language_level(project, system):
    try:
        if system == "maven":
            return _maven(project)
        for name in ("build.gradle", "build.gradle.kts"):
            script = project / name
            if script.is_file():
                text = re.sub(r"/\*.*?\*/|//[^\n]*", "", script.read_text(encoding="utf8"), flags=re.S)
                matches = re.findall(r"""(?:JavaLanguageVersion\.of\(|(?:options\.)?release(?:\.set\(|\s*=)|(?:target|source)Compatibility\s*=)\s*(?:JavaVersion\.VERSION_|["'])?(\d+)\b""", text)
                if len(set(matches)) == 1:
                    return _level(matches[0])
    except (OSError, UnicodeError, ET.ParseError, ValueError):
        return None


def build_candidates(candidates, preferences, project, system):
    """Prefer the target only when the implicit launcher is absent or too old."""
    # A path or JAVA_HOME is a deliberate override. An IDEA SDK name may
    # simply be stale after switching branches or updating a parent POM.
    reference = preferences.maven_runner_jdk_name
    if reference and (reference == "#JAVA_HOME" or Path(reference).expanduser().is_absolute()):
        return candidates
    if (reference or preferences.project_jdk_name) and (
        not candidates or getattr(candidates[0], "source", "") not in {"idea_named_jdk", "idea_project_jdk"}
    ):
        return candidates
    level = language_level(project, system)
    if not level or (candidates and (candidates[0].major_version or 0) >= level):
        return candidates
    homes = [p for group in preferences.jdk_homes_by_name.values() for p in group]
    for key in (f"JAVA{level}_HOME", f"JAVA_{level}_HOME", f"JDK_{level}_HOME"):
        if os.environ.get(key):
            homes.append(Path(os.environ[key]))
    for candidate in candidates:
        if candidate.has_compiler:
            homes.extend(sorted(candidate.home.parent.glob("jdk*")))
    from .jdt_compile_session import select_target_system_home, JdtCompileError
    try:
        target = select_target_system_home(homes, level)
    except JdtCompileError:
        return candidates
    jdk = JavaToolchainCandidate.from_home(target, "project_language_level")
    return (jdk, *[c for c in candidates if c.home != jdk.home]) if jdk.has_compiler else candidates
