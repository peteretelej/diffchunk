"""One-shot command results compared with the live tools contract."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.tools import DiffChunkTools

ROOT = Path(__file__).resolve().parents[1]


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-m", "src.main", "cli", *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=15,
    )


def result(operation, *args):
    run = invoke(operation, *args)
    assert run.returncode == 0, run.stderr
    assert run.stderr == b""
    assert run.stdout.endswith(b"\n") and run.stdout.count(b"\n") == 1
    response = json.loads(run.stdout.decode("utf-8"))
    assert response == {
        "response_version": 1,
        "operation": operation,
        "result": response["result"],
    }
    return response["result"]


@pytest.fixture
def patch(tmp_path, monkeypatch):
    monkeypatch.delenv("DIFFCHUNK_MAX_CHUNK_BYTES", raising=False)
    monkeypatch.delenv("DIFFCHUNK_MAX_OUTPUT_BYTES", raising=False)
    path = tmp_path / "café changes.diff"
    parts = []
    for name, change in [
        ("café.py", "-old\n+new café"),
        ("other.py", "-before\n+after"),
        ("package-lock.json", "-old\n+new"),
        ("trivial.txt", "- \n+  "),
    ]:
        parts.append(
            f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -1,3 +1,3 @@\n leading\n{change}\n trailing\n"
        )
    path.write_text("".join(parts), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    ("flags", "options"),
    [
        ([], {}),
        (
            ["--no-skip-trivial", "--no-skip-generated", "--max-chunk-lines", "6"],
            {"skip_trivial": False, "skip_generated": False, "max_chunk_lines": 6},
        ),
        (
            [
                "--include-patterns",
                "*.py,*.json",
                "--exclude-patterns",
                "other*",
                "--context-lines",
                "0",
                "--max-chunk-bytes",
                "80",
                "--skip-generated",
                "--skip-trivial",
            ],
            {
                "include_patterns": "*.py,*.json",
                "exclude_patterns": "other*",
                "context_lines": 0,
                "max_chunk_bytes": 80,
                "skip_generated": True,
                "skip_trivial": True,
            },
        ),
    ],
)
def test_live_operations_match_tools(patch, flags, options):
    tools = DiffChunkTools()
    summary = tools.load_diff(patch, **options)
    base = ["--patch", patch, *flags]
    assert result("summary", *base) == summary
    assert result("list", *base) == tools.list_chunks(patch)
    assert result("find", *base, "--pattern", "*.PY") == tools.find_chunks_for_files(
        patch, "*.PY"
    )
    assert result("file", *base, "--path", "CAFÉ.PY") == tools.get_file_diff(
        patch, "CAFÉ.PY"
    )
    assert result("files", *base, "--path", "*.py", "--path", "package-lock.json") == (
        tools.get_file_diffs(patch, ["*.py", "package-lock.json"])
    )
    for mode in ["raw", "annotated", "compact"]:
        assert result(
            "chunk", *base, "--number", "1", "--format", mode, "--no-include-context"
        ) == tools.get_chunk(patch, 1, include_context=False, format=mode)
    assert result("chunk", *base, "--number", "1") == tools.get_chunk(patch, 1)


@pytest.mark.parametrize("filtered", [False, True])
def test_empty_results_and_errors(tmp_path, patch, filtered):
    if not filtered:
        empty = tmp_path / "empty.diff"
        empty.write_bytes(b"")
        patch = str(empty)
    options = {"include_patterns": "*.never"} if filtered else {}
    flags = ["--include-patterns", "*.never"] if filtered else []
    tools = DiffChunkTools()
    base = ["--patch", patch, *flags]
    assert result("summary", *base) == tools.load_diff(patch, **options)
    assert result("list", *base) == tools.list_chunks(patch)
    assert result("find", *base, "--pattern", "*") == []
    assert result("files", *base, "--path", "*.py") == tools.get_file_diffs(
        patch, ["*.py"]
    )
    for command, reason in [
        (["chunk", *base, "--number", "1"], b"empty or all changes were filtered out"),
        (["file", *base, "--path", "café.py"], b"empty or fully filtered"),
    ]:
        run = invoke(*command)
        assert run.returncode == 1 and not run.stdout
        assert reason in run.stderr
        assert b"Traceback" not in run.stderr


def test_budgets_and_relative_path(patch, monkeypatch):
    monkeypatch.setenv("DIFFCHUNK_MAX_CHUNK_BYTES", "80")
    monkeypatch.setenv("DIFFCHUNK_MAX_OUTPUT_BYTES", "256")
    tools = DiffChunkTools()
    tools.load_diff(patch)
    assert result("list", "--patch", patch) == tools.list_chunks(patch)
    assert result("chunk", "--patch", patch, "--number", "1") == tools.get_chunk(
        patch, 1
    )
    tools.load_diff(patch, max_chunk_bytes=12000)
    expected = tools.get_chunk(patch, 1)
    assert "[TRUNCATED]" in expected
    assert (
        result("chunk", "--patch", patch, "--number", "1", "--max-chunk-bytes", "12000")
        == expected
    )
    expected = tools.get_file_diffs(patch, ["*.py", "absent"], max_bytes=10)
    assert expected["truncated"] and expected["omitted"]
    assert (
        result(
            "files",
            "--patch",
            patch,
            "--path",
            "*.py",
            "--path",
            "absent",
            "--max-bytes",
            "10",
        )
        == expected
    )
    relative = "tests/test_data/minimal_working.diff"
    assert result(
        "file", "--patch", relative, "--path", "file*.txt"
    ) == DiffChunkTools().get_file_diff(str(ROOT / relative), "file*.txt")


def test_relative_patch_uses_native_path_resolution(
    tmp_path, monkeypatch, capsysbinary
):
    from src.cli import main

    target = tmp_path / "target"
    (target / "child").mkdir(parents=True)
    for directory, name in [(tmp_path, "decoy.txt"), (target, "actual.txt")]:
        (directory / "changes.diff").write_text(
            f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            "@@ -1 +1 @@\n-old\n+new\n",
            encoding="utf-8",
        )

    if sys.platform == "win32":
        absolute = target / "changes.diff"
        relative = f"{tmp_path.drive}target/changes.diff"
    else:
        (tmp_path / "link").symlink_to(target / "child", target_is_directory=True)
        relative = "link/../changes.diff"
        absolute = tmp_path / relative

    monkeypatch.chdir(tmp_path)
    for path in [str(absolute), relative]:
        assert main(["list", "--patch", path]) == 0
        response = json.loads(capsysbinary.readouterr().out)
        assert response["result"]["chunks"][0]["files"] == ["actual.txt"]


def test_single_snapshot_on_non_summary_operation(patch, monkeypatch, capsysbinary):
    from src.cli import main

    original = DiffChunkTools._read_bytes
    reads = []

    def read_then_replace(self, path, requested):
        data = original(self, path, requested)
        reads.append(path)
        Path(path).write_bytes(b"")
        return data

    expected = DiffChunkTools().load_diff(patch, context_lines=0)
    monkeypatch.setattr(DiffChunkTools, "_read_bytes", read_then_replace)
    assert main(["list", "--patch", patch, "--context-lines", "0"]) == 0
    response = json.loads(capsysbinary.readouterr().out)
    assert len(reads) == 1
    assert len(response["result"]["chunks"]) == expected["chunks"] > 0
