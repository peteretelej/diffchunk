"""CLI integration tests for main.py entry point."""

import platform
import queue
import subprocess
import sys
import threading
import time

import pytest

READY_BANNER = "Server ready - waiting for MCP client connection"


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
