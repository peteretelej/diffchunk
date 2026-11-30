"""Tests for Windows Git Bash /tmp path resolution and the accessor retrofit on legacy read tools."""

import logging
import os
import shutil

import pytest

from src import tools as tools_module
from src.tools import DiffChunkTools

GITBASH_DIFF = """\
diff --git a/report.txt b/report.txt
index aaa111..bbb222 100644
--- a/report.txt
+++ b/report.txt
@@ -1,2 +1,3 @@
 line one
+line two added
 line three
"""

DECOY_DIFF = """\
diff --git a/decoy.txt b/decoy.txt
index ccc333..ddd444 100644
--- a/decoy.txt
+++ b/decoy.txt
@@ -1,1 +1,2 @@
+decoy addition
 decoy context
"""


@pytest.fixture
def tools():
    return DiffChunkTools()


@pytest.fixture
def sample_diff_path(tmp_path):
    path = tmp_path / "sample.diff"
    path.write_text(GITBASH_DIFF, encoding="utf-8")
    return str(path)


@pytest.fixture
def windows_env(tmp_path, monkeypatch):
    """Simulate the Windows /tmp branch: TEMP root present, no bash on PATH."""
    monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    return tmp_path


LEGACY_READS = [
    ("list_chunks", lambda t, p: t.list_chunks(p)),
    ("get_chunk", lambda t, p: t.get_chunk(p, 1)),
    ("find_chunks_for_files", lambda t, p: t.find_chunks_for_files(p, "*.txt")),
    ("get_file_diff", lambda t, p: t.get_file_diff(p, "report.txt")),
]


class TestWindowsTmpResolution:
    def test_tmp_request_resolves_to_temp_dir(
        self, tools, tmp_path, monkeypatch, caplog
    ):
        """A Git Bash /tmp request loads the file living under %TEMP%."""
        (tmp_path / "gitbash.diff").write_text(GITBASH_DIFF, encoding="utf-8")
        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setenv("TMP", str(tmp_path / "not-here"))

        with caplog.at_level(logging.INFO, logger="diffchunk"):
            chunks = tools.list_chunks("/tmp/gitbash.diff")["chunks"]

        assert chunks[0]["files"] == ["report.txt"]
        assert "Mapped Git Bash /tmp path /tmp/gitbash.diff" in caplog.text

    def test_tmp_request_maps_full_remainder(self, tools, tmp_path, monkeypatch):
        """The remainder after /tmp/ is mapped in full, never basename-only."""
        (tmp_path / "a" / "b").mkdir(parents=True)
        (tmp_path / "a" / "b" / "gitbash.diff").write_text(
            GITBASH_DIFF, encoding="utf-8"
        )
        (tmp_path / "gitbash.diff").write_text(DECOY_DIFF, encoding="utf-8")
        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.delenv("TMP", raising=False)

        chunks = tools.list_chunks("/tmp/a/b/gitbash.diff")["chunks"]

        assert chunks[0]["files"] == ["report.txt"]

    def test_tmp_request_resolves_via_bash_root(self, tools, tmp_path, monkeypatch):
        """With no TEMP/TMP candidates, the MSYS2 root from bash on PATH is probed."""
        msys_tmp = tmp_path / "git-install" / "tmp"
        msys_tmp.mkdir(parents=True)
        (msys_tmp / "gitbash.diff").write_text(GITBASH_DIFF, encoding="utf-8")
        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        monkeypatch.delenv("TEMP", raising=False)
        monkeypatch.delenv("TMP", raising=False)
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name: (
                str(tmp_path / "git-install" / "bin" / "bash.exe")
                if name == "bash"
                else None
            ),
        )

        chunks = tools.list_chunks("/tmp/gitbash.diff")["chunks"]

        assert chunks[0]["files"] == ["report.txt"]

    def test_on_windows_predicate_follows_platform(self):
        """The predicate stays wired to the real platform on every CI runner."""
        assert tools_module._on_windows() == (os.name == "nt")

    def test_probe_ignores_posix_and_non_tmp_paths(self, monkeypatch):
        """The probe is inert on POSIX and for non-/tmp requests."""
        monkeypatch.setattr(tools_module, "_on_windows", lambda: False)
        assert tools_module._map_windows_tmp_path("/tmp/x.diff") is None

        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        assert tools_module._map_windows_tmp_path("C:\\tmp\\x.diff") is None
        assert tools_module._map_windows_tmp_path("relative/x.diff") is None


class TestWindowsTmpHintFallback:
    def test_unresolvable_tmp_request_appends_cygpath_hint(self, tools, windows_env):
        """Auto-load tools surface the cygpath hint, never a raw cache key."""
        with pytest.raises(ValueError) as excinfo:
            tools.list_chunks("/tmp/missing.diff")

        message = str(excinfo.value)
        assert "Diff file not found: /tmp/missing.diff" in message
        assert "cygpath -w /tmp/missing.diff" in message
        assert "#" not in message

    def test_unresolvable_tmp_request_hint_on_explicit_load(self, tools, windows_env):
        """load_diff raises the not-found message with the cygpath hint."""
        with pytest.raises(ValueError) as excinfo:
            tools.load_diff("/tmp/missing.diff")

        assert "cygpath -w /tmp/missing.diff" in str(excinfo.value)

    def test_non_tmp_missing_path_keeps_plain_error(self, tools, windows_env):
        """Non-/tmp Windows paths are unaffected by the /tmp probe."""
        with pytest.raises(ValueError) as excinfo:
            tools.load_diff("C:\\diffs\\elsewhere.diff")

        message = str(excinfo.value)
        assert "Diff file not found" in message
        assert "cygpath" not in message

    def test_posix_platform_missing_tmp_request_keeps_plain_error(
        self, tools, monkeypatch
    ):
        """With the Windows branch off, /tmp errors keep their original text."""
        monkeypatch.setattr(tools_module, "_on_windows", lambda: False)

        with pytest.raises(ValueError) as excinfo:
            tools.load_diff("/tmp/definitely-missing-diffchunk-check.diff")

        message = str(excinfo.value)
        assert "Diff file not found" in message
        assert "cygpath" not in message


class TestGitBashPatternReplay:
    def test_report_pattern_resolves_end_to_end(self, tools, tmp_path, monkeypatch):
        """The report's pattern: /tmp path requested, file actually under TEMP."""
        (tmp_path / "work.diff").write_text(GITBASH_DIFF, encoding="utf-8")
        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setenv("TMP", str(tmp_path))

        chunks = tools.list_chunks("/tmp/work.diff")["chunks"]
        assert chunks[0]["files"] == ["report.txt"]
        assert "line two added" in tools.get_chunk("/tmp/work.diff", 1)
        assert tools.find_chunks_for_files("/tmp/work.diff", "*.txt") == [1]
        assert tools.unload_diff("/tmp/work.diff")["unloaded"] is True

    def test_hash_sibling_not_evicted_by_target_unload(
        self, tools, tmp_path, monkeypatch
    ):
        """Unloading /tmp/report.diff leaves a '#' sibling's session alone."""
        (tmp_path / "report.diff").write_text(GITBASH_DIFF, encoding="utf-8")
        (tmp_path / "report.diff#copy.diff").write_text(DECOY_DIFF, encoding="utf-8")
        monkeypatch.setattr(tools_module, "_on_windows", lambda: True)
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setenv("TMP", str(tmp_path))

        tools.load_diff("/tmp/report.diff")
        tools.load_diff("/tmp/report.diff#copy.diff")
        assert len(tools.sessions) == 2

        result = tools.unload_diff("/tmp/report.diff")

        assert result["unloaded"] is True
        assert result["remaining_sessions"] == 1
        assert len(tools.sessions) == 1
        chunks = tools.list_chunks("/tmp/report.diff#copy.diff")["chunks"]
        assert chunks[0]["files"] == ["decoy.txt"]


class TestAccessorRetrofit:
    @pytest.mark.parametrize(("tool_name", "invoke"), LEGACY_READS)
    def test_divergent_key_reloads_instead_of_keyerror(
        self, tools, sample_diff_path, monkeypatch, tool_name, invoke
    ):
        """The 4 legacy read tools reload on diverged keys instead of raising KeyError."""
        tools.load_diff(sample_diff_path)
        monkeypatch.setattr(tools, "_get_file_key", lambda p: "divergent-key")

        result = invoke(tools, sample_diff_path)

        assert "divergent-key" in tools.sessions
        if tool_name == "list_chunks":
            assert result["chunks"][0]["files"] == ["report.txt"]
        elif tool_name == "get_chunk":
            assert "line two added" in result
        elif tool_name == "find_chunks_for_files":
            assert result == [1]
        else:
            assert "diff --git a/report.txt b/report.txt" in result

    @pytest.mark.parametrize(("tool_name", "invoke"), LEGACY_READS)
    def test_persistent_miss_raises_sanitized_error(
        self, tools, sample_diff_path, monkeypatch, tool_name, invoke
    ):
        """Raw cache keys never reach error text on persistent key divergence."""
        tools.load_diff(sample_diff_path)
        calls = {"n": 0}

        def unstable(path):
            calls["n"] += 1
            return f"unstable-key-{calls['n']}"

        monkeypatch.setattr(tools, "_get_file_key", unstable)

        with pytest.raises(ValueError) as excinfo:
            invoke(tools, sample_diff_path)

        message = str(excinfo.value)
        assert sample_diff_path in message
        assert "#" not in message
        assert "unstable-key" not in message
