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


def test_one_shot_info_and_module_boundary():
    run = _run_cli("cli", "info")
    assert run.returncode == 0 and run.stderr == b""
    assert json.loads(run.stdout) == {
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
            "readable_formats": [1],
            "writable_formats": [1],
            "parser_compatibility": 1,
        },
    }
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


def test_evidence_discovery_help_and_module_boundary():
    run = _run_cli("cli", "info", "--evidence")
    assert run.returncode == 0 and run.stderr == b""
    assert run.stdout.endswith(b"\n") and run.stdout.count(b"\n") == 1
    assert json.loads(run.stdout) == {
        "response_version": 1,
        "operation": "info",
        "result": {
            "package_version": version("diffchunk"),
            "operations": ["info", "index", "lookup"],
            "response_version": 1,
            "evidence_version": 1,
            "readable_formats": [2],
            "writable_formats": [2],
            "parser_compatibility": 2,
            "path_semantics": ["git", "literal", "unknown"],
            "git_object_formats": ["sha1", "sha256", "unknown"],
            "projections": ["inventory", "detail", "bytes"],
        },
    }
    boundary = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from src.main import main; sys.argv = ['diffchunk-mcp', 'cli', 'info', '--evidence']; assert main() == 0; assert 'src.server' not in sys.modules",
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
        ("info", [b"--evidence"]),
        ("index", [b"--paths", b"--git-object-format"]),
        ("lookup", [b"--evidence", b"--paths", b"--git-object-format", b"--bytes"]),
    ]:
        help_run = _run_cli("cli", op, "--help")
        assert help_run.returncode == 0 and help_run.stderr == b""
        for flag in expected_flags:
            assert flag in help_run.stdout, (op, flag)
    for bad in [
        ["cli", "info", "--evid"],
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
