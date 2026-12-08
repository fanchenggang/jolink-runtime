"""Explicit module/scope processor inputs, persisted with the source index."""

import hashlib
import json
from .file_scan import scan_files
from pathlib import Path


class ProcessorInputs:
    def __init__(self, scopes=()):
        self.scopes = tuple(scopes)
        self.files = {}
        self.fingerprints = {}
        self.dirty = set()

    def restore(self, state):
        self.files = state.get("files", {})
        self.fingerprints = state.get("fingerprints", {})
        self.dirty = set(state.get("dirty", ()))

    def snapshot(self):
        return {"files": self.files, "fingerprints": self.fingerprints, "dirty": sorted(self.dirty)}

    def _file(self, path, metadata=None):
        path = Path(path)
        key = str(path)
        try:
            stat = metadata if metadata is not None else path.stat()
        except FileNotFoundError:
            self.files[key] = {"stamp": None, "digest": "missing"}
            return "missing"
        stamp = [stat.st_mtime_ns, stat.st_size]
        previous = self.files.get(key)
        if previous is None or previous["stamp"] != stamp:
            raw = path.read_bytes()
            self.files[key] = {"stamp": stamp, "digest": hashlib.sha256(raw).hexdigest()}
        return self.files[key]["digest"]

    def refresh(self):
        configs = {}
        for scope in self.scopes:
            root = Path(scope["module_root"])
            config = root / ".jolink.json"
            if root not in configs:
                signature = self._file(config)
                previous = self.files[str(config)]
                if signature == "missing":
                    configs[root] = {}
                else:
                    if "config" not in previous:
                        value = json.loads(config.read_text(encoding="utf-8"))
                        if not isinstance(value, dict):
                            raise ValueError(f"Expected a JSON object in {config}")
                        inputs = value.get("processor_inputs", {})
                        if not isinstance(inputs, dict) or any(k not in {"main", "test"} for k in inputs):
                            raise ValueError(f"Invalid processor_inputs in {config}")
                        for paths in inputs.values():
                            if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
                                raise ValueError(f"Processor input paths must be non-empty strings: {config}")
                        previous["config"] = inputs
                    configs[root] = previous["config"]
            values = {".jolink.json": self.files[str(config)]["digest"]}
            for raw in configs[root].get(scope["scope"], ()):
                path = (root / raw).expanduser().resolve(strict=False)
                if path.is_dir():
                    values[str(path)] = "directory"
                    for child, metadata in scan_files(path):
                        values[str(child)] = self._file(child, metadata)
                else:
                    values[str(path)] = self._file(path)
            fingerprint = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
            key = scope["name"]
            if key in self.fingerprints and fingerprint != self.fingerprints[key]:
                self.dirty.add(key)
            self.fingerprints[key] = fingerprint
        return self.dirty

    def changed_sources(self, sources):
        dirty = self.refresh()
        roots = [Path(root) for scope in self.scopes if scope["name"] in dirty for root in scope["source_roots"]]
        return {source for source in sources if any(source.is_relative_to(root) for root in roots)}

    def built(self):
        self.dirty.clear()
