import pytest

from jolink_runtime.launch.log_cursor import LogCursors
from jolink_runtime.adapters.java.log_manager import read_log_tail_snapshot


def reader(tmp_path, limit=128):
    path = tmp_path / "app.log"
    path.write_bytes(b"old\n")
    cursors = LogCursors()
    def read(cursor=None, **options):
        return cursors.read(path, source="application", tail=2, cursor=cursor, limit=limit,
                            initial=lambda: read_log_tail_snapshot(str(path), 2), **options)
    return path, read


def test_cursor_consumes_only_returned_multibyte_output(tmp_path):
    path, read = reader(tmp_path, 64)
    cursor = read()["next_cursor"]
    content = ("中文😀" * 20 + "\nnext\nlast\n").encode()
    with path.open("ab") as handle:
        handle.write(content)
    output = []
    for _ in range(100):
        result = read(cursor)
        cursor = result["next_cursor"]
        output.extend(result["lines"])
        if not result["has_more"]:
            break
    assert "".join(output) == content.decode()
    assert read(cursor)["lines"] == []


def test_cursor_waits_for_incomplete_utf8_and_detects_truncate(tmp_path):
    path, read = reader(tmp_path)
    cursor = read()["next_cursor"]
    with path.open("ab") as handle:
        handle.write("中".encode()[:2])
    result = read(cursor)
    assert result["lines"] == []
    with path.open("ab") as handle:
        handle.write("中".encode()[2:] + b"\n")
    result = read(result["next_cursor"])
    assert result["lines"] == ["中\n"]
    path.write_bytes(b"new\n")
    reset = read(result["next_cursor"])
    assert reset["cursor_reset_reason"] == "log_truncated_or_rewritten"
    assert reset["lines"] == ["new\n"]


def test_cursor_rejects_unknown_and_redacts_fragments(tmp_path):
    path, read = reader(tmp_path, 64)
    with pytest.raises(ValueError):
        read("not-a-session-token")
    cursor = read()["next_cursor"]
    with path.open("ab") as handle:
        handle.write(b"password=" + b"s" * 60 + b"\n")
    result = read(cursor, redact=lambda line: "<redacted>\n" if "password" in line else line)
    while result["has_more"]:
        assert "ssss" not in "".join(result["lines"])
        result = read(result["next_cursor"], redact=lambda line: line)
    assert "ssss" not in "".join(result["lines"])


def test_initial_tail_preserves_incomplete_character_for_next_read(tmp_path):
    path, read = reader(tmp_path)
    path.write_bytes(b"hello " + "中".encode()[:2])
    first = read()
    assert "".join(first["lines"]) == "hello "
    with path.open("ab") as handle:
        handle.write("中".encode()[2:] + b"\n")
    assert read(first["next_cursor"])["lines"] == ["中\n"]
