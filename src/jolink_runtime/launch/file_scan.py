"""One directory walk and metadata read per file, without a second cache."""

import os
from pathlib import Path


def scan_files(root, suffix=None):
    pending = [Path(root)]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
                    elif (suffix is None or entry.name.endswith(suffix)) and entry.is_file():
                        try:
                            metadata = entry.stat()
                        except FileNotFoundError:
                            continue
                        path = Path(entry.path)
                        yield (path.resolve(strict=False) if entry.is_symlink() else path), metadata
        except FileNotFoundError:
            continue
