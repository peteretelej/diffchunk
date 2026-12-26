"""CLI integration tests for main.py entry point."""

import json
import platform
import queue
import subprocess
import sys
import threading
import time
from importlib.metadata import version
from pathlib import Path

import pytest

READY_BANNER = "Server ready - waiting for MCP client connection"
ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "src.main", *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=15,
    )


@pytest.mark.parametrize(
    "operation",
    [
        None,
        "info",
        "summary",
        "list",
        "chunk",
        "find",
        "file",
        "files",
        "lookup",
        "index",
    ],
)
def test_one_shot_help(operation):
    args = ["cli", operation, "--help"] if operation else ["cli"]
    run = _run_cli(*args)
    assert run.returncode == 0
    assert b"usage:" in run.stdout
    assert b"diffchunk-mcp cli" in run.stdout
    if operation is not None:
        assert f"cli {operation}".encode() in run.stdout
    assert run.stderr == b""


def test_one_shot_info_help_and_module_boundary():
    from src.comparison import ASCII_SUPERSET_CODECS, SUPPORTED_CODECS

    run = _run_cli("cli", "info")
    assert run.returncode == 0 and run.stderr == b""
    assert run.stdout.endswith(b"\n") and run.stdout.count(b"\n") == 1
    payload = json.loads(run.stdout)
    assert payload == {
        "response_version": 1,
        "operation": "info",
        "result": {
            "package_version": version("diffchunk"),
            "operations": [
                "info",
                "summary",
                "list",
                "chunk",
                "find",
                "file",
                "files",
                "lookup",
                "index",
            ],
            "response_version": 1,
            "readable_formats": [2],
            "writable_formats": [2],
            "parser_compatibility": 3,
            "path_semantics": ["git", "literal", "unknown"],
            "git_object_formats": ["sha1", "sha256", "unknown"],
            "projections": ["inventory", "detail", "bytes", "agreement", "text"],
            "encodings": sorted(SUPPORTED_CODECS),
            "content_encodings": sorted(ASCII_SUPERSET_CODECS),
        },
    }
    res = payload["result"]
    assert len(res["content_encodings"]) == 35
    for codec in ("utf-8", "cp1252", "shift_jis", "utf-16-le", "utf-32-le"):
        assert codec in res["encodings"]
    for transport in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        assert transport not in res["content_encodings"]
    boundary = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from src.main import main; sys.argv = ['diffchunk-mcp', 'cli', 'info']; assert main() == 0; assert 'src.server' not in sys.modules",
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert boundary.returncode == 0, boundary.stderr
    assert boundary.stderr == b""
    for op, expected_flags in [
        ("info", [b"--file", b"--expect-id", b"--verify-patch"]),
        ("index", [b"--paths", b"--git-object-format"]),
        (
            "lookup",
            [
                b"--paths",
                b"--git-object-format",
                b"--bytes",
                b"--check-sources",
                b"--section-text",
                b"--content-encoding",
                b"--old-encoding",
                b"--new-encoding",
                b"--old-file",
                b"--old-absent",
                b"--new-file",
                b"--new-absent",
            ],
        ),
    ]:
        help_run = _run_cli("cli", op, "--help")
        assert help_run.returncode == 0 and help_run.stderr == b""
        assert b"--evidence" not in help_run.stdout
        for flag in expected_flags:
            assert flag in help_run.stdout, (op, flag)
    for bad in [
        ["cli", "info", "--evidence"],
        ["cli", "lookup", "--evidence", "--file", "f", "--inventory"],
        ["cli", "index", "--patch", "p", "--out", "o", "--pa", "git"],
        ["cli", "index", "--patch", "p", "--out", "o", "--paths", "invalid"],
        [
            "cli",
            "index",
            "--patch",
            "p",
            "--out",
            "o",
            "--paths",
            "git",
            "--git-object-format",
            "unknown",
        ],
        ["cli", "lookup", "--patch", "p", "--paths", "invalid", "--inventory"],
    ]:
        usage = _run_cli(*bad)
        assert usage.returncode == 2 and usage.stdout == b""
        assert b"error:" in usage.stderr and b"Server ready" not in usage.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["cli", "unknown"],
        ["cli", "list"],
        ["cli", "chunk", "--patch", "unused"],
        ["cli", "files", "--patch", "unused"],
        ["cli", "info", "--patch", "unused"],
        ["cli", "index", "--patch", "unused"],
        ["cli", "lookup", "--inventory"],
        ["cli", "lookup", "--patch", "unused", "--file", "unused", "--inventory"],
        ["cli", "list", "--patch", "unused", "--number", "1"],
        ["cli", "list", "--patch", "unused", "--skip-trivial", "--no-skip-trivial"],
        ["cli", "chunk", "--number", "abc", "--patch", "unused"],
        ["--", "cli", "info"],
    ],
)
def test_one_shot_usage_errors(args):
    run = _run_cli(*args)
    assert run.returncode == 2
    assert run.stdout == b""
    assert b"error:" in run.stderr and b"Server ready" not in run.stderr


def test_one_shot_operation_errors_and_text(tmp_path):
    missing = _run_cli("cli", "list", "--patch", str(tmp_path / "missing.diff"))
    assert missing.returncode == 1 and not missing.stdout
    assert b"Diff file not found" in missing.stderr
    assert b"Traceback" not in missing.stderr
    patch = "tests/test_data/minimal_working.diff"
    for flags, reason in [
        (["--context-lines", "-1"], b"context_lines must be"),
        (["--max-chunk-lines", "0"], b"max_chunk_lines must be"),
        (["--max-chunk-bytes", "0"], b"max_chunk_bytes must be"),
    ]:
        run = _run_cli("cli", "list", "--patch", patch, *flags)
        assert run.returncode == 1 and not run.stdout
        assert reason in run.stderr
    raw = _run_cli("cli", "file", "--patch", patch, "--path", "file1.txt", "--text")
    assert raw.returncode == 0 and raw.stderr == b""
    assert (
        raw.stdout.startswith(b"diff --git") and b"-old line\n+new line" in raw.stdout
    )
    assert raw.stdout.endswith(b"\n")


def _start_stderr_collector(process: subprocess.Popen) -> queue.Queue:
    """Collect server stderr lines on a daemon thread until EOF."""
    line_queue: queue.Queue = queue.Queue()

    def _reader() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            line_queue.put(line)
        line_queue.put(None)  # EOF sentinel

    threading.Thread(target=_reader, daemon=True).start()
    return line_queue


def _wait_for_ready(line_queue: queue.Queue, timeout: float = 15.0) -> str:
    """Collect stderr until the readiness banner arrives; fail on timeout."""
    collected: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            item = line_queue.get(timeout=remaining)
        except queue.Empty:
            break
        if item is None:
            break
        collected.append(item)
        if READY_BANNER in item:
            return "".join(collected)
    pytest.fail(
        f"Server did not report ready within {timeout}s. stderr: {''.join(collected)!r}"
    )


def _drain_stderr(line_queue: queue.Queue, timeout: float = 3.0) -> str:
    """Collect remaining stderr lines until EOF or the deadline passes."""
    collected: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            item = line_queue.get(timeout=remaining)
        except queue.Empty:
            break
        if item is None:
            break
        collected.append(item)
    return "".join(collected)


class TestCLIIntegration:
    """Test CLI entry point functionality."""

    def test_cli_help_display(self):
        """Test CLI displays help correctly."""
        result = subprocess.run(
            [sys.executable, "-m", "src.main", "--help"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0
        assert "diffchunk MCP server" in result.stdout
        assert "Examples:" in result.stdout
        assert "MCP Client Configuration:" in result.stdout

    def test_cli_version_display(self):
        """Test CLI displays version correctly."""
        result = subprocess.run(
            [sys.executable, "-m", "src.main", "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "diffchunk" in result.stdout

    def test_cli_invalid_arguments(self):
        """Test CLI handles invalid arguments gracefully."""
        result = subprocess.run(
            [sys.executable, "-m", "src.main", "--invalid-arg"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode != 0
        assert "unrecognized arguments" in result.stderr

    def test_cli_server_startup_basic(self):
        """Test CLI server can start without immediate errors."""
        # Start server in background
        process = subprocess.Popen(
            [sys.executable, "-m", "src.main"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            text=True,
        )

        try:
            # Wait until the server signals readiness on stderr
            stderr_text = _wait_for_ready(_start_stderr_collector(process))

            # The process should still be running (waiting for MCP input)
            return_code = process.poll()
            if return_code is not None:
                stdout = process.stdout.read() if process.stdout else ""
                pytest.fail(
                    f"Server exited with code {return_code}. stderr: {stderr_text}, stdout: {stdout}"
                )

            # Server should be running and waiting for input
            assert process.poll() is None, (
                "Server should be running and waiting for input"
            )

        finally:
            # Clean shutdown
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    @pytest.mark.skipif(
        platform.system() == "Windows",
        reason="Signal handling unreliable on Windows CI",
    )
    def test_cli_keyboard_interrupt_handling(self):
        """Test CLI handles KeyboardInterrupt gracefully."""
        process = subprocess.Popen(
            [sys.executable, "-m", "src.main"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            text=True,
        )
        collector = _start_stderr_collector(process)

        try:
            # Wait until the server signals readiness, then interrupt
            _wait_for_ready(collector)

            # Send interrupt signal
            process.send_signal(subprocess.signal.SIGINT)

            # Wait for graceful shutdown
            process.wait(timeout=3)
            stderr = _drain_stderr(collector)

            # Should exit cleanly with code 0 (KeyboardInterrupt exits with 0)
            assert process.returncode == 0
            assert "Server shutdown requested" in stderr

        except subprocess.TimeoutExpired:
            pytest.fail("Server did not shutdown gracefully on KeyboardInterrupt")
        finally:
            # Clean shutdown even when readiness fails (mirrors the basic test)
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def test_cli_server_startup_messages(self):
        """Test CLI displays expected startup messages."""
        process = subprocess.Popen(
            [sys.executable, "-m", "src.main"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            text=True,
        )

        collector = _start_stderr_collector(process)

        try:
            # Wait until the server signals readiness on stderr
            stderr = _wait_for_ready(collector)

            # Terminate and collect any remaining output
            process.terminate()
            process.wait(timeout=5)
            stderr += _drain_stderr(collector)

            # Check startup messages
            assert "Starting diffchunk MCP server" in stderr
            assert READY_BANNER in stderr

        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            # Clean shutdown even when readiness fails (mirrors the basic test)
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def test_cli_module_import_success(self):
        """Test that the main module can be imported without errors."""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from src.main import main; print('Import successful')",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert result.returncode == 0
        assert "Import successful" in result.stdout


def _git_blob(content: bytes, algorithm: str = "sha1") -> str:
    import hashlib

    return hashlib.new(
        algorithm, f"blob {len(content)}\0".encode("ascii") + content
    ).hexdigest()


def test_cli_check_sources_direct_saved_acceptance_and_privacy(tmp_path):
    old_secret = b"SECRET_OLD_PREFIX_9182\nold_body_token\nSECRET_TAIL_7731\n"
    new_secret = b"SECRET_OLD_PREFIX_9182\nnew_body_token\nSECRET_TAIL_7731\n"
    old_blob = _git_blob(old_secret, "sha1")
    new_blob = _git_blob(new_secret, "sha1")
    patch_bytes = (
        f"diff --git a/app.py b/app.py\n"
        f"index {old_blob}..{new_blob} 100644\n"
        f"--- a/app.py\n"
        f"+++ b/app.py\n"
        f"@@ -2 +2 @@\n"
        f"-old_body_token\n"
        f"+new_body_token\n"
    ).encode()

    patch_path = tmp_path / "change.diff"
    patch_path.write_bytes(patch_bytes)
    old_path = tmp_path / "old.py"
    new_path = tmp_path / "new.py"
    old_path.write_bytes(old_secret)
    new_path.write_bytes(new_secret)

    # Index to format 2 saved evidence, then relocate the saved file.
    saved_initial = tmp_path / "evidence.json"
    idx = _run_cli(
        "cli",
        "index",
        "--patch",
        str(patch_path),
        "--out",
        str(saved_initial),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
    )
    assert idx.returncode == 0 and idx.stderr == b""
    snapshot_id = json.loads(idx.stdout)["result"]["snapshot_id"]

    relocated_dir = tmp_path / "relocated"
    relocated_dir.mkdir()
    saved_relocated = relocated_dir / "moved.json"
    saved_initial.rename(saved_relocated)

    # Direct vs relocated saved replay must produce identical responses; repeated same ID is one selection.
    direct = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(patch_path),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
    )
    assert direct.returncode == 0 and direct.stderr == b""
    assert direct.stdout.endswith(b"\n") and direct.stdout.count(b"\n") == 1

    saved = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(saved_relocated),
        "--verify-patch",
        str(patch_path),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
    )
    assert saved.returncode == 0 and saved.stderr == b""
    assert saved.stdout == direct.stdout

    body = json.loads(direct.stdout)
    assert body["response_version"] == 1
    assert body["operation"] == "lookup"
    result = body["result"]
    assert result["projection"] == "agreement"
    assert result["snapshot_id"] == snapshot_id
    assert result["patch_verified"] is True
    assert result["transformation"] == {"status": "agreement", "reason": None}
    assert result["git_blobs"]["old"]["status"] == "match"
    assert result["git_blobs"]["new"]["status"] == "match"
    assert result["sides"]["old"]["byte_length"] == len(old_secret)
    assert result["sides"]["new"]["byte_length"] == len(new_secret)

    # No aggregate verification boolean, no source bodies, no revision identity claims.
    for forbidden_key in ("verified", "agreed", "ok", "passed", "revision_verified"):
        assert forbidden_key not in result
    saved_text = saved_relocated.read_text(encoding="utf-8")
    stdout_text = direct.stdout.decode("utf-8")
    for secret in ("SECRET_OLD_PREFIX_9182", "SECRET_TAIL_7731", str(old_path)):
        assert secret not in stdout_text
        assert secret not in saved_text

    # Exact --max-bytes budget enforcement (compact and --text), including trailing newline.
    exact_len = len(direct.stdout)
    at_limit = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(patch_path),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
        "--max-bytes",
        str(exact_len),
    )
    assert at_limit.returncode == 0 and at_limit.stdout == direct.stdout

    under_limit = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(patch_path),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
        "--max-bytes",
        str(exact_len - 1),
    )
    assert under_limit.returncode == 1 and under_limit.stdout == b""
    assert b"Byte budget" in under_limit.stderr

    text_run = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(patch_path),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
        "--text",
    )
    assert text_run.returncode == 0 and text_run.stdout.endswith(b"\n")
    assert len(text_run.stdout) > exact_len
    assert json.loads(text_run.stdout) == body
    text_under = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(patch_path),
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
        "--text",
        "--max-bytes",
        str(len(text_run.stdout) - 1),
    )
    assert text_under.returncode == 1 and text_under.stdout == b""

    # One-sided stale input returns exit 0 with mismatch + conflicting blob.
    stale_old = tmp_path / "stale_old.py"
    stale_old.write_bytes(old_secret.replace(b"old_body_token", b"STALE_BODY_TOK"))
    stale_run = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(saved_relocated),
        "--verify-patch",
        str(patch_path),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(stale_old),
        "--new-file",
        str(new_path),
    )
    assert stale_run.returncode == 0 and stale_run.stderr == b""
    stale_res = json.loads(stale_run.stdout)["result"]
    assert stale_res["transformation"]["status"] == "mismatch"
    assert stale_res["git_blobs"]["old"]["status"] == "mismatch"
    assert stale_res["git_blobs"]["new"]["status"] == "match"

    # Matching two-sided unrelated alteration keeps transformation agreement + blob mismatches.
    both_old = tmp_path / "both_old.py"
    both_new = tmp_path / "both_new.py"
    both_old.write_bytes(old_secret.replace(b"9182", b"9999"))
    both_new.write_bytes(new_secret.replace(b"9182", b"9999"))
    both_run = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(saved_relocated),
        "--verify-patch",
        str(patch_path),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(both_old),
        "--new-file",
        str(both_new),
    )
    assert both_run.returncode == 0 and both_run.stderr == b""
    both_res = json.loads(both_run.stdout)["result"]
    assert both_res["transformation"]["status"] == "agreement"
    assert both_res["git_blobs"]["old"]["status"] == "mismatch"
    assert both_res["git_blobs"]["new"]["status"] == "mismatch"

    # Altering original patch fails before agreement output.
    altered_patch = tmp_path / "altered.diff"
    altered_patch.write_bytes(patch_bytes + b"\n")
    altered_run = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(saved_relocated),
        "--verify-patch",
        str(altered_patch),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
    )
    assert altered_run.returncode == 1 and altered_run.stdout == b""
    assert b"Patch digest does not match" in altered_run.stderr

    # Removing original patch fails before agreement output.
    patch_path.unlink()
    removed_run = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(saved_relocated),
        "--verify-patch",
        str(patch_path),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_path),
        "--new-file",
        str(new_path),
    )
    assert removed_run.returncode == 1 and removed_run.stdout == b""
    assert removed_run.stderr


def test_cli_check_sources_abbreviated_misleading_path_and_saved_encoding_replay(
    tmp_path,
):
    old = b"old\n"
    new = b"new\n"
    old_blob = _git_blob(old, "sha1")
    new_blob = _git_blob(new, "sha1")

    # Misleading header path matches an existing file in tmp_path, but omitted source is never fetched.
    decoy = tmp_path / "decoy.txt"
    decoy.write_bytes(b"DECOY_BODY_MUST_NOT_BE_READ\n")
    abbr_patch = tmp_path / "abbr.diff"
    abbr_patch.write_bytes(
        (
            f"diff --git a/decoy.txt b/decoy.txt\n"
            f"index {old_blob[:7]}..{new_blob[:7]} 100644\n"
            f"--- a/decoy.txt\n+++ b/decoy.txt\n"
            f"@@ -1 +1 @@\n-old\n+new\n"
        ).encode()
    )
    inv = _run_cli(
        "cli", "lookup", "--patch", str(abbr_patch), "--paths", "git", "--inventory"
    )
    assert inv.returncode == 0
    abbr_id = json.loads(inv.stdout)["result"]["snapshot_id"]

    # Run from tmp_path where decoy.txt exists; omit source flags.
    omitted = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.main",
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(abbr_patch),
            "--paths",
            "git",
            "--expect-id",
            abbr_id,
            "--section-id",
            "1",
        ],
        cwd=tmp_path,
        env={**dict(subprocess.os.environ), "PYTHONPATH": str(ROOT)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert omitted.returncode == 0 and omitted.stderr == b""
    omitted_res = json.loads(omitted.stdout)["result"]
    assert omitted_res["sides"]["old"] == {
        "status": "unavailable",
        "byte_length": None,
        "sha256": None,
        "reason": "not_supplied",
    }
    assert omitted_res["sides"]["new"] == {
        "status": "unavailable",
        "byte_length": None,
        "sha256": None,
        "reason": "not_supplied",
    }
    assert omitted_res["transformation"]["status"] == "insufficient_evidence"
    assert b"DECOY_BODY_MUST_NOT_BE_READ" not in omitted.stdout

    # Supplying files with abbreviated IDs preserves independent text agreement.
    old_f = tmp_path / "o.txt"
    new_f = tmp_path / "n.txt"
    old_f.write_bytes(old)
    new_f.write_bytes(new)
    abbr_ok = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--patch",
        str(abbr_patch),
        "--paths",
        "git",
        "--expect-id",
        abbr_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_f),
        "--new-file",
        str(new_f),
    )
    assert abbr_ok.returncode == 0 and abbr_ok.stderr == b""
    abbr_res = json.loads(abbr_ok.stdout)["result"]
    assert abbr_res["transformation"] == {"status": "agreement", "reason": None}
    assert abbr_res["git_blobs"]["old"]["status"] == "unavailable"
    assert abbr_res["git_blobs"]["old"]["reason"] == "abbreviated_git_object_label"

    # Saved replay of auto-selected UTF-16 BOM preserves original auto policy and
    # independent blob comparison even when text is unavailable.
    utf16_text = (
        f"diff --git a/u.txt b/u.txt\n"
        f"index {old_blob}..{new_blob} 100644\n"
        f"--- a/u.txt\n+++ b/u.txt\n"
        f"@@ -1 +1 @@\n-old\n+new\n"
    )
    utf16_patch = tmp_path / "utf16.diff"
    utf16_patch.write_bytes(utf16_text.encode("utf-16"))
    utf16_saved = tmp_path / "utf16.json"
    idx_u16 = _run_cli(
        "cli",
        "index",
        "--patch",
        str(utf16_patch),
        "--out",
        str(utf16_saved),
        "--git-object-format",
        "sha1",
    )
    assert idx_u16.returncode == 0
    u16_id = json.loads(idx_u16.stdout)["result"]["snapshot_id"]
    u16_chk = _run_cli(
        "cli",
        "lookup",
        "--check-sources",
        "--file",
        str(utf16_saved),
        "--verify-patch",
        str(utf16_patch),
        "--expect-id",
        u16_id,
        "--section-id",
        "1",
        "--old-file",
        str(old_f),
        "--new-file",
        str(new_f),
    )
    assert u16_chk.returncode == 0 and u16_chk.stderr == b""
    u16_res = json.loads(u16_chk.stdout)["result"]
    assert u16_res["settings"] == {
        "encoding": u16_res["settings"]["encoding"],
        "decoding_policy": "auto",
        "paths": "unknown",
        "git_object_format": "sha1",
    }
    assert u16_res["settings"]["encoding"] in ("utf-16-le", "utf-16-be")
    assert u16_res["transformation"] == {
        "status": "insufficient_evidence",
        "reason": "unproven_source_encoding",
    }
    assert u16_res["git_blobs"]["old"]["status"] == "match"
    assert u16_res["git_blobs"]["new"]["status"] == "match"


def test_cli_check_sources_rejections(tmp_path):
    patch_path = tmp_path / "two.diff"
    patch_path.write_bytes(
        b"diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n"
        b"diff --git a/c.txt b/c.txt\n--- a/c.txt\n+++ b/c.txt\n@@ -1 +1 @@\n-c\n+d\n"
    )
    saved_v2 = tmp_path / "v2.json"
    idx2 = _run_cli(
        "cli",
        "index",
        "--patch",
        str(patch_path),
        "--out",
        str(saved_v2),
        "--paths",
        "git",
    )
    assert idx2.returncode == 0
    snap_id = json.loads(idx2.stdout)["result"]["snapshot_id"]

    # Mutually exclusive flags exit 2 (argparse usage error).
    for usage_args in [
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--old-file",
            "x",
            "--old-absent",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--new-file",
            "x",
            "--new-absent",
        ],
    ]:
        res = _run_cli(*usage_args)
        assert res.returncode == 2 and res.stdout == b""

    # Operation-level rejections exit 1 with empty stdout.
    bad_invocations = [
        # Source flags outside --check-sources.
        [
            "cli",
            "lookup",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--inventory",
            "--old-absent",
        ],
        [
            "cli",
            "lookup",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--inventory",
            "--new-file",
            "x",
        ],
        # Incompatible projections and continuation.
        [
            "cli",
            "lookup",
            "--check-sources",
            "--bytes",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--inventory",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--path",
            "a.txt",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--continuation",
            "tok",
        ],
        # Multiple distinct section IDs and unknown section ID.
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--section-id",
            "2",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "99",
        ],
        # Missing/wrong identity, missing verify-patch, and mismatched default unknown paths ID.
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            "0" * 64,
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--check-sources",
            "--file",
            str(saved_v2),
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
    ]
    for args in bad_invocations:
        res = _run_cli(*args)
        assert res.returncode == 1 and res.stdout == b"", (
            args,
            res.returncode,
            res.stderr,
        )
        assert b"Error:" in res.stderr


def test_cli_section_text_direct_saved_parity_and_pretty_text(tmp_path):
    fixture = ROOT / "tests" / "test_data" / "mixed_encoding" / "mixed.patch"
    patch_bytes = fixture.read_bytes()
    patch_path = tmp_path / "mixed.patch"
    patch_path.write_bytes(patch_bytes)

    saved_initial = tmp_path / "mixed.json"
    idx = _run_cli(
        "cli",
        "index",
        "--patch",
        str(patch_path),
        "--out",
        str(saved_initial),
        "--paths",
        "literal",
    )
    assert idx.returncode == 0 and idx.stderr == b""
    snapshot_id = json.loads(idx.stdout)["result"]["snapshot_id"]

    moved_dir = tmp_path / "moved"
    moved_dir.mkdir()
    saved_moved = moved_dir / "relocated.json"
    saved_initial.rename(saved_moved)

    for section_id, extra_flags, expected_text in [
        ("1", [], "café"),
        ("2", ["--content-encoding", "cp1252"], "“price €”"),
        ("3", ["--content-encoding", "shift_jis"], "日本語"),
        ("2", ["--content-encoding", "cp1252", "--text"], "“price €”"),
    ]:
        direct = _run_cli(
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "literal",
            "--expect-id",
            snapshot_id,
            "--section-id",
            section_id,
            *extra_flags,
        )
        assert direct.returncode == 0 and direct.stderr == b"", direct.stderr
        saved = _run_cli(
            "cli",
            "lookup",
            "--section-text",
            "--file",
            str(saved_moved),
            "--verify-patch",
            str(patch_path),
            "--expect-id",
            snapshot_id,
            "--section-id",
            section_id,
            *extra_flags,
        )
        assert saved.returncode == 0 and saved.stderr == b"", saved.stderr
        assert saved.stdout == direct.stdout
        if "--text" in extra_flags:
            assert direct.stdout.count(b"\n") > 1
        else:
            assert direct.stdout.count(b"\n") == 1
        body = json.loads(direct.stdout)
        assert body["result"]["projection"] == "text"
        assert body["result"]["hunks"][0]["lines"][1]["text"] == expected_text

    # Same-size altered patch fails closed on digest mismatch before decoding.
    altered_bytes = patch_bytes.replace(b"-old\n", b"-OLD\n", 1)
    assert len(altered_bytes) == len(patch_bytes)
    altered_patch = tmp_path / "same_size_altered.patch"
    altered_patch.write_bytes(altered_bytes)
    altered = _run_cli(
        "cli",
        "lookup",
        "--section-text",
        "--file",
        str(saved_moved),
        "--verify-patch",
        str(altered_patch),
        "--expect-id",
        snapshot_id,
        "--section-id",
        "1",
    )
    assert altered.returncode == 1 and altered.stdout == b""
    assert b"Patch digest does not match" in altered.stderr


def test_cli_section_text_rejection_matrix(tmp_path):
    patch_path = tmp_path / "two.patch"
    patch_path.write_bytes(
        b"diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n"
        b"diff --git a/c.txt b/c.txt\n--- a/c.txt\n+++ b/c.txt\n@@ -1 +1 @@\n-c\n+d\n"
    )
    saved = tmp_path / "two.json"
    idx = _run_cli(
        "cli",
        "index",
        "--patch",
        str(patch_path),
        "--out",
        str(saved),
        "--paths",
        "git",
    )
    assert idx.returncode == 0
    snap_id = json.loads(idx.stdout)["result"]["snapshot_id"]

    bad_invocations = [
        # Missing --expect-id or --verify-patch.
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--file",
            str(saved),
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
        # Incompatible projections and selectors.
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--inventory",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--path",
            "a.txt",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--bytes",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--check-sources",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--old-absent",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--new-file",
            "unused",
        ],
        # Multiple distinct section IDs and unknown section ID.
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--section-id",
            "2",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "99",
        ],
        # Encoding flags outside --section-text.
        [
            "cli",
            "lookup",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--inventory",
            "--content-encoding",
            "cp1252",
        ],
        [
            "cli",
            "lookup",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--inventory",
            "--old-encoding",
            "cp1252",
        ],
        [
            "cli",
            "lookup",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--inventory",
            "--new-encoding",
            "utf-8",
        ],
        # Conflicting or unpaired encoding flags with --section-text.
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--content-encoding",
            "cp1252",
            "--old-encoding",
            "cp1252",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--content-encoding",
            "cp1252",
            "--new-encoding",
            "utf-8",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--old-encoding",
            "cp1252",
        ],
        [
            "cli",
            "lookup",
            "--section-text",
            "--patch",
            str(patch_path),
            "--paths",
            "git",
            "--expect-id",
            snap_id,
            "--section-id",
            "1",
            "--new-encoding",
            "utf-8",
        ],
    ]
    for bad_codec in (
        "utf-7",
        "iso2022_jp",
        "raw_unicode_escape",
        "cp037",
        "utf-16-le",
    ):
        bad_invocations.append(
            [
                "cli",
                "lookup",
                "--section-text",
                "--patch",
                str(patch_path),
                "--paths",
                "git",
                "--expect-id",
                snap_id,
                "--section-id",
                "1",
                "--content-encoding",
                bad_codec,
            ]
        )
        bad_invocations.append(
            [
                "cli",
                "lookup",
                "--section-text",
                "--patch",
                str(patch_path),
                "--paths",
                "git",
                "--expect-id",
                snap_id,
                "--section-id",
                "1",
                "--old-encoding",
                bad_codec,
                "--new-encoding",
                "utf-8",
            ]
        )

    for args in bad_invocations:
        res = _run_cli(*args)
        assert res.returncode == 1 and res.stdout == b"", (
            args,
            res.returncode,
            res.stderr,
        )
        assert b"Error:" in res.stderr
