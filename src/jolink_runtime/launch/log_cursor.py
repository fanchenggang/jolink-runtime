"""Bounded, session-owned cursors for logs selected by the runtime."""

import codecs
import hashlib
import os
import threading
import uuid
from collections import OrderedDict


class LogCursors:
    def __init__(self):
        self._records = OrderedDict()
        self._lock = threading.Lock()

    def _save(self, value):
        token = uuid.uuid4().hex
        with self._lock:
            self._records[token] = value
            while len(self._records) > 256:
                self._records.popitem(last=False)
        return token

    @staticmethod
    def _anchor(handle, offset):
        handle.seek(max(0, offset - 64))
        return hashlib.sha256(handle.read(min(64, offset))).digest()

    def read(self, path, *, source, tail, cursor=None, encoding="utf-8", limit=256 * 1024,
             initial=None, redact=None):
        with open(path, "rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = (os.path.abspath(path), stat.st_dev, stat.st_ino, source)
            with self._lock:
                old = self._records.get(cursor) if cursor else None
            reset = None
            if cursor:
                if old is None:
                    raise ValueError("Log cursor is invalid, expired, or belongs to another MCP session.")
                if old[0][-1] != source:
                    raise ValueError("Log cursor belongs to a different log source.")
                if old[0] != identity:
                    reset = "log_replaced"
                elif stat.st_size < old[1] or self._anchor(handle, old[1]) != old[2]:
                    reset = "log_truncated_or_rewritten"
            if cursor is None:
                result = initial()
                if "error" in result:
                    return result
                offset = result["snapshot_size_bytes"]
                # Tail preserves newest complete text; a writer may have stopped
                # in the middle of a UTF-8/locale character. Re-read that suffix
                # next time instead of advancing past bytes not yet decodable.
                handle.seek(max(0, offset - 8))
                decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
                decoder.decode(handle.read(min(8, offset)), final=False)
                pending, _ = decoder.getstate()
                if pending:
                    offset -= len(pending)
                    if redact is None and result["lines"] and result["lines"][-1].endswith("\ufffd"):
                        result["lines"][-1] = result["lines"][-1][:-1]
                        result["returned_bytes"] -= 3
                handle.seek(max(0, offset - 1))
                partial = offset > 0 and handle.read(1) != b"\n"
            else:
                offset = 0 if reset else old[1]
                partial = False if reset else old[3]
                handle.seek(offset)
                raw = handle.read(min(max(4, limit // 4), stat.st_size - offset))
                pieces = raw.splitlines(keepends=True)
                raw = b"".join(pieces[:max(1, tail)])
                decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
                decoded = decoder.decode(raw, final=False)
                pending, _ = decoder.getstate()
                consumed = len(raw) - len(pending)
                lines = decoded.splitlines(keepends=True)
                next_partial = partial if not consumed else not decoded.endswith("\n")
                if redact is not None:
                    lines = ["<redacted partial build log line>\n"
                             if (index == 0 and partial) or (index == len(lines) - 1 and next_partial)
                             else redact(line) for index, line in enumerate(lines)]
                offset += consumed
                partial = next_partial
                result = {"lines": lines, "returned_lines": len(lines),
                          "returned_bytes": sum(len(line.encode("utf-8")) for line in lines),
                          "snapshot_size_bytes": stat.st_size, "scanned_bytes": len(raw),
                          "truncated": offset < stat.st_size, "has_more": offset < stat.st_size,
                          "partial_line": partial, "source": source}
                if reset:
                    result["cursor_reset_reason"] = reset
            result["next_cursor"] = self._save((identity, offset, self._anchor(handle, offset), partial))
            return result
