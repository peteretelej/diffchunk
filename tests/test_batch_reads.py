"""Tests for get_file_diffs, unload_diff, the shared session accessor, and per-file added/removed counts."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from src.tools import DiffChunkTools

HEADER = (
    "diff --git a/file.txt b/file.txt\n"
    "index abc123..def456 100644\n"
    "--- a/file.txt\n"
    "+++ b/file.txt\n"
)

# Hand-computed stats:
#   src/main.py:    added 3, removed 2, 13 non-empty lines
#   src/Utils.py:   added 1, removed 1, 8 non-empty lines
#   docs/readme.md: added 1, removed 0, 7 non-empty lines
BATCH_DIFF = """\
diff --git a/src/main.py b/src/main.py
index 1111111..2222222 100644
--- a/src/main.py
+++ b/src/main.py
@@ -1,3 +1,3 @@
 context line
+added line one
+added line two
-removed line one
-removed line two
@@ -10,1 +11,2 @@
+added line three
 context after
diff --git a/src/Utils.py b/src/Utils.py
index 3333333..4444444 100644
--- a/src/Utils.py
+++ b/src/Utils.py
@@ -1,2 +1,2 @@
-old line a
+new line a
 context keep
diff --git a/docs/readme.md b/docs/readme.md
index 5555555..6666666 100644
--- a/docs/readme.md
+++ b/docs/readme.md
@@ -1,1 +1,2 @@
+doc addition
 doc context
"""

LAST_LINES = {
    "src/main.py": " context after",
    "src/Utils.py": " context keep",
    "docs/readme.md": " doc context",
}


def write_diff(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return str(path)


@pytest.fixture
def tools():
    return DiffChunkTools()


@pytest.fixture
def batch_diff_path(tmp_path):
    path = tmp_path / "batch.diff"
    path.write_text(BATCH_DIFF, encoding="utf-8")
    return str(path)


class TestBatchResolution:
    def test_exact_path_joins_multiple_hunks(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["src/main.py"])

        assert result["not_found"] == []
        assert result["omitted"] == []
        assert result["truncated"] is False
        files = result["files"]
        assert [f["path"] for f in files] == ["src/main.py"]
        diff = files[0]["diff"]
        assert diff.startswith("diff --git a/src/main.py b/src/main.py")
        assert "@@ -1,3 +1,3 @@" in diff
        assert "@@ -10,1 +11,2 @@" in diff
        assert "src/Utils.py" not in diff
        assert files[0]["lines"] == 13

    def test_case_insensitive_match(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["SRC/UTILS.PY"])

        assert [f["path"] for f in result["files"]] == ["src/Utils.py"]
        assert result["not_found"] == []

    def test_glob_single_match(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["*.md"])

        assert [f["path"] for f in result["files"]] == ["docs/readme.md"]

    def test_glob_multi_match(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["src/*"])

        assert [f["path"] for f in result["files"]] == [
            "src/main.py",
            "src/Utils.py",
        ]

    def test_order_requested_and_dedupe(self, tools, batch_diff_path):
        result = tools.get_file_diffs(
            batch_diff_path, ["docs/readme.md", "SRC/MAIN.PY", "*.md", "src/*"]
        )

        paths = [f["path"] for f in result["files"]]
        assert paths == ["docs/readme.md", "src/main.py", "src/Utils.py"]
        assert len(paths) == len(set(paths))

    def test_single_parse_pass_for_whole_batch(
        self, tools, batch_diff_path, monkeypatch
    ):
        """A load and repeated single and batch reads share one parse."""
        parser = tools.chunker.parser
        parse = Mock(wraps=parser.parse_sections)
        monkeypatch.setattr(parser, "parse_sections", parse)

        read = Mock(wraps=tools._read_bytes)
        monkeypatch.setattr(tools, "_read_bytes", read)
        tools.load_diff(batch_diff_path)
        paths = ["src/main.py", "src/Utils.py", "docs/readme.md"]
        single = tools.get_file_diff(batch_diff_path, paths[0])
        for _ in range(2):
            files = tools.get_file_diffs(batch_diff_path, paths)["files"]
            assert [file["path"] for file in files] == paths
            assert files[0]["diff"] == single
        parse.assert_called_once()
        assert read.call_count == 4


class TestBatchValidation:
    def test_empty_file_paths_rejected(self, tools, batch_diff_path):
        with pytest.raises(ValueError, match="non-empty list"):
            tools.get_file_diffs(batch_diff_path, [])

    def test_non_list_file_paths_rejected(self, tools, batch_diff_path):
        with pytest.raises(ValueError, match="non-empty list"):
            tools.get_file_diffs(batch_diff_path, "src/main.py")

    def test_empty_string_entry_rejected(self, tools, batch_diff_path):
        with pytest.raises(ValueError, match="non-empty strings"):
            tools.get_file_diffs(batch_diff_path, ["src/main.py", ""])

    def test_invalid_max_bytes_rejected(self, tools, batch_diff_path):
        with pytest.raises(ValueError, match="max_bytes must be a positive integer"):
            tools.get_file_diffs(batch_diff_path, ["src/main.py"], max_bytes=0)


class TestBatchNotFoundAndCap:
    def test_not_found_paths_reported(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["src/main.py", "missing.py"])

        assert result["not_found"] == ["missing.py"]
        assert [f["path"] for f in result["files"]] == ["src/main.py"]
        assert result["truncated"] is False

    def test_byte_cap_omits_whole_files(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["*"], max_bytes=400)

        assert result["truncated"] is True
        assert result["bytes"] <= 400
        included = [f["path"] for f in result["files"]]
        assert len(included) >= 1
        # Dropped files are named honestly, in resolution order
        assert result["omitted"] == [
            p
            for p in ["src/main.py", "src/Utils.py", "docs/readme.md"]
            if p not in included
        ]
        # File granularity: every included diff is complete, never cut mid-content
        for entry in result["files"]:
            assert entry["diff"].startswith("diff --git ")
            assert entry["diff"].endswith(LAST_LINES[entry["path"]])

    def test_default_cap_fits_all(self, tools, batch_diff_path):
        result = tools.get_file_diffs(
            batch_diff_path, ["src/main.py", "src/Utils.py", "docs/readme.md"]
        )

        assert result["truncated"] is False
        assert result["omitted"] == []
        assert len(result["files"]) == 3

    def test_bytes_matches_payload(self, tools, batch_diff_path):
        result = tools.get_file_diffs(batch_diff_path, ["src/main.py"])

        assert result["bytes"] == len(json.dumps(result["files"]).encode("utf-8"))


class TestUnload:
    def test_unload_loaded_session(self, tools, batch_diff_path):
        tools.load_diff(batch_diff_path)
        assert len(tools.sessions) == 1

        result = tools.unload_diff(batch_diff_path)

        assert result["unloaded"] is True
        assert result["remaining_sessions"] == 0
        assert len(tools.sessions) == 0

    def test_unload_never_loaded_is_success(self, tools, batch_diff_path):
        result = tools.unload_diff(batch_diff_path)

        assert result["unloaded"] is False
        assert result["remaining_sessions"] == 0

    def test_unload_then_auto_reload(self, tools, batch_diff_path):
        tools.load_diff(batch_diff_path)
        tools.unload_diff(batch_diff_path)

        result = tools.get_file_diffs(batch_diff_path, ["src/main.py"])

        assert [f["path"] for f in result["files"]] == ["src/main.py"]
        assert tools.unload_diff(batch_diff_path)["unloaded"] is True

    def test_unload_after_file_changed_evicts(self, tools, tmp_path):
        """A stale content-hash key still evicts; next access reloads."""
        path = write_diff(tmp_path, "changing.diff", BATCH_DIFF)
        tools.load_diff(path)
        write_diff(tmp_path, "changing.diff", BATCH_DIFF + "@@ -20,1 +21,1 @@\n+tail\n")

        result = tools.unload_diff(path)

        assert result["unloaded"] is True
        assert result["remaining_sessions"] == 0
        assert len(tools.sessions) == 0

        # The accessor's reload-on-miss semantics are preserved
        reloaded = tools.get_file_diffs(path, ["src/main.py"])
        assert [f["path"] for f in reloaded["files"]] == ["src/main.py"]
        assert len(tools.sessions) == 1

    def test_unload_deleted_file_evicts_honestly(self, tools, tmp_path):
        """A deleted diff file is evicted, not reported as never-loaded."""
        path = write_diff(tmp_path, "vanishing.diff", BATCH_DIFF)
        tools.load_diff(path)
        (tmp_path / "vanishing.diff").unlink()

        result = tools.unload_diff(path)

        assert result["unloaded"] is True
        assert result["remaining_sessions"] == 0
        assert len(tools.sessions) == 0


class TestSnapshots:
    def test_same_size_replacement(self, tools, batch_diff_path):
        path = Path(batch_diff_path)
        tools.load_diff(batch_diff_path)
        original = path.stat()
        path.write_bytes(path.read_bytes().replace(b"added line", b"other line"))
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))

        result = tools.get_file_diffs(batch_diff_path, ["src/main.py"])
        assert "+other line one" in result["files"][0]["diff"]
        assert "+other line one" in tools.get_chunk(batch_diff_path, 1)

    def test_replacement_during_load(self, tools, batch_diff_path, monkeypatch):
        path = Path(batch_diff_path)
        parser = tools.chunker.parser
        parse = parser.parse_sections

        def replacing(data):
            yield from parse(data)
            path.write_text(BATCH_DIFF.replace("main.py", "next.py"), encoding="utf-8")

        monkeypatch.setattr(parser, "parse_sections", replacing)
        first = tools.get_file_diff(batch_diff_path, "src/main.py")
        assert first.startswith("diff --git a/src/main.py")
        assert tools.find_chunks_for_files(batch_diff_path, "src/main.py") == []
        assert tools.get_file_diff(batch_diff_path, "src/next.py").startswith(
            "diff --git a/src/next.py"
        )

    def test_unload_during_parse(self, tools, batch_diff_path, monkeypatch):
        parser = tools.chunker.parser
        parse = parser.parse_sections
        started, resume = Event(), Event()

        def paused(data):
            started.set()
            assert resume.wait(5)
            return parse(data)

        tools.load_diff(batch_diff_path)
        monkeypatch.setattr(parser, "parse_sections", paused)
        with ThreadPoolExecutor(max_workers=1) as pool:
            load = pool.submit(tools.load_diff, batch_diff_path)
            try:
                assert started.wait(5)
                assert tools.unload_diff(batch_diff_path)["unloaded"]
            finally:
                resume.set()
            with pytest.raises(ValueError) as error:
                load.result(timeout=5)
        assert (
            str(error.value)
            == f"No diff session available for {batch_diff_path} after reload"
        )
        assert not tools.get_current_overview()["loaded"]
        assert tools._index is None

    def test_eviction_preserves_session_filters(self, tools, batch_diff_path, tmp_path):
        tools.load_diff(batch_diff_path, include_patterns="*.py", context_lines=0)
        other = write_diff(tmp_path, "other.diff", BATCH_DIFF)
        tools.load_diff(other)
        assert "context after" not in tools.get_chunk(batch_diff_path, 1)
        assert "context after" in tools.get_file_diff(batch_diff_path, "src/main.py")
        with pytest.raises(ValueError, match="No file matching"):
            tools.get_file_diff(batch_diff_path, "docs/readme.md")
        batch = tools.get_file_diffs(batch_diff_path, ["docs/readme.md"])
        assert "+doc addition" in batch["files"][0]["diff"]
        assert tools.unload_diff(other)["remaining_sessions"] == 1
        assert tools._index is not None
        tools.unload_diff(batch_diff_path)
        assert tools._index is None

    @pytest.mark.parametrize("budget", [1, len(BATCH_DIFF.encode()) + 100])
    def test_over_budget_reparses_once_per_file_request(
        self, tools, batch_diff_path, budget, monkeypatch
    ):
        monkeypatch.setattr("src.tools._MAX_INDEX_BYTES", budget)
        parser = tools.chunker.parser
        parse = Mock(wraps=parser.parse_sections)
        monkeypatch.setattr(parser, "parse_sections", parse)
        paths = ["src/main.py", "src/Utils.py"]
        files = tools.get_file_diffs(batch_diff_path, paths)["files"]
        assert [file["path"] for file in files] == paths
        tools.get_chunk(batch_diff_path, 1)
        assert parse.call_count == 1
        assert tools.get_file_diff(batch_diff_path, paths[0]) == files[0]["diff"]
        assert parse.call_count == 2
        assert tools._index is None


class TestFileChangeCounts:
    def test_file_details_added_removed_counts(self, tools, batch_diff_path):
        tools.load_diff(batch_diff_path)
        chunks = tools.list_chunks(batch_diff_path)["chunks"]

        assert len(chunks) == 1
        details = {d["path"]: d for d in chunks[0]["file_details"]}
        assert details["src/main.py"] == {
            "path": "src/main.py",
            "lines": 13,
            "added": 3,
            "removed": 2,
        }
        assert details["src/Utils.py"] == {
            "path": "src/Utils.py",
            "lines": 8,
            "added": 1,
            "removed": 1,
        }
        assert details["docs/readme.md"] == {
            "path": "docs/readme.md",
            "lines": 7,
            "added": 1,
            "removed": 0,
        }

    def test_split_sub_chunks_carry_added_removed(self, tools, tmp_path):
        """Split sub-chunks count +/- per hunk; headers never count."""
        body = (
            "@@ -1,1 +1,6 @@\n"
            + "\n".join(f"+add {'x' * 55}" for _ in range(5))
            + "\n keep\n"
            + "@@ -20,1 +21,6 @@\n"
            + "\n".join(f"+more {'y' * 53}" for _ in range(5))
            + "\n keep\n"
        )
        path = write_diff(tmp_path, "big.diff", HEADER + body)

        tools.load_diff(path, max_chunk_bytes=500)
        chunks = tools.list_chunks(path)["chunks"]

        assert len(chunks) >= 2
        for chunk in chunks:
            details = chunk["file_details"]
            assert len(details) == 1
            assert details[0]["path"] == "file.txt"
            assert details[0]["added"] == 5
            assert details[0]["removed"] == 0


class TestEmptySessionBatch:
    def test_batch_on_empty_session(self, tmp_path):
        path = tmp_path / "empty.diff"
        path.write_text("", encoding="utf-8")

        result = DiffChunkTools().get_file_diffs(str(path), ["a.py", "b.py"])

        assert result["files"] == []
        assert result["not_found"] == ["a.py", "b.py"]
        assert result["omitted"] == []
        assert result["truncated"] is False
        assert result["empty"] is True
        assert "no changes" in result["reason"]


RENAME_DIFF = """\
diff --git a/legacy_service.py b/modern_service.py
similarity index 82%
rename from legacy_service.py
rename to modern_service.py
@@ -1,2 +1,3 @@
 existing line
+added after rename
"""

# Rename section plus a follow-up section touching only the new path
RENAME_FOLLOWUP_DIFF = (
    RENAME_DIFF
    + """\
diff --git a/modern_service.py b/modern_service.py
index 5555555..6666666 100644
--- a/modern_service.py
+++ b/modern_service.py
@@ -3,1 +3,2 @@
 context after rename
+follow-up change
"""
)


class TestBatchRenameParity:
    """Batch resolution covers the same file universe as get_file_diff."""

    @pytest.fixture
    def rename_diff_path(self, tmp_path):
        return write_diff(tmp_path, "rename.diff", RENAME_DIFF)

    @pytest.fixture
    def rename_followup_diff_path(self, tmp_path):
        return write_diff(tmp_path, "rename_followup.diff", RENAME_FOLLOWUP_DIFF)

    def test_batch_resolves_rename_a_side(self, tools, rename_diff_path):
        result = tools.get_file_diffs(rename_diff_path, ["legacy_service.py"])

        assert result["not_found"] == []
        assert [f["path"] for f in result["files"]] == ["legacy_service.py"]
        diff = result["files"][0]["diff"]
        assert diff.startswith("diff --git a/legacy_service.py b/modern_service.py")
        assert "@@ -1,2 +1,3 @@" in diff

    def test_batch_matches_single_read_for_same_request(self, tools, rename_diff_path):
        """A rename a-side returns the same content from both tools."""
        batched = tools.get_file_diffs(rename_diff_path, ["legacy_service.py"])
        single = tools.get_file_diff(rename_diff_path, "legacy_service.py")

        assert batched["files"][0]["diff"] == single

    def test_wildcard_coalesces_rename_sides(self, tools, rename_diff_path):
        """A wildcard matching both rename sides returns the diff once."""
        result = tools.get_file_diffs(rename_diff_path, ["*.py"])

        assert result["not_found"] == []
        assert result["omitted"] == []
        assert result["truncated"] is False
        assert [f["path"] for f in result["files"]] == ["legacy_service.py"]
        assert result["files"][0]["diff"].startswith(
            "diff --git a/legacy_service.py b/modern_service.py"
        )
        assert "@@ -1,2 +1,3 @@" in result["files"][0]["diff"]

    def test_explicit_after_wildcard_returns_complete_entry(
        self, tools, rename_followup_diff_path
    ):
        """A path explicitly requested after a wildcard carries every section."""
        result = tools.get_file_diffs(
            rename_followup_diff_path, ["*.py", "modern_service.py"]
        )

        assert result["not_found"] == []
        assert result["omitted"] == []
        assert result["truncated"] is False
        assert [f["path"] for f in result["files"]] == [
            "legacy_service.py",
            "modern_service.py",
        ]
        modern = result["files"][1]["diff"]
        assert "@@ -1,2 +1,3 @@" in modern
        assert "follow-up change" in modern

    def test_wildcard_after_explicit_keeps_explicit_complete(
        self, tools, rename_followup_diff_path
    ):
        """A wildcard following an explicit request adds the remaining path once."""
        result = tools.get_file_diffs(
            rename_followup_diff_path, ["modern_service.py", "*.py"]
        )

        assert result["not_found"] == []
        assert [f["path"] for f in result["files"]] == [
            "modern_service.py",
            "legacy_service.py",
        ]
        assert "@@ -1,2 +1,3 @@" in result["files"][0]["diff"]
        assert "follow-up change" in result["files"][0]["diff"]
        assert "@@ -1,2 +1,3 @@" in result["files"][1]["diff"]

    def test_batch_resolves_both_rename_sides(self, tools, rename_diff_path):
        result = tools.get_file_diffs(
            rename_diff_path, ["legacy_service.py", "modern_service.py"]
        )

        assert result["not_found"] == []
        paths = [f["path"] for f in result["files"]]
        assert paths == ["legacy_service.py", "modern_service.py"]
        for entry in result["files"]:
            assert entry["diff"] == tools.get_file_diff(rename_diff_path, entry["path"])
        assert result["truncated"] is False
        assert result["omitted"] == []


# Rename diff whose b-side name gains a second section of its own: the
# shared rename section S1 indexes under both names while the follow-up
# section S2 lands only on modern_service.py, so the per-name section
# lists diverge ([S1] vs [S1, S2])
RENAME_SECOND_SECTION_DIFF = """\
diff --git a/legacy_service.py b/modern_service.py
similarity index 82%
rename from legacy_service.py
rename to modern_service.py
@@ -1,2 +1,3 @@
 existing line
+added after rename
diff --git a/modern_service.py b/modern_service.py
index 2222222..3333333 100644
--- a/modern_service.py
+++ b/modern_service.py
@@ -4,2 +5,3 @@
 context three
+second addition
 context four
"""


class TestBatchRenameSectionDedupe:
    """Wildcard dedupe tracks individual sections, not per-name lists."""

    @pytest.fixture
    def rename_second_diff_path(self, tmp_path):
        return write_diff(
            tmp_path, "rename_second_section.diff", RENAME_SECOND_SECTION_DIFF
        )

    def test_wildcard_dedupes_shared_section_when_lists_diverge(
        self, tools, rename_second_diff_path
    ):
        """A wildcard delivers S1 once (a-side) and S2 once (b-side)."""
        result = tools.get_file_diffs(rename_second_diff_path, ["*.py"])

        assert result["not_found"] == []
        assert result["omitted"] == []
        assert result["truncated"] is False
        entries = result["files"]
        assert [entry["path"] for entry in entries] == [
            "legacy_service.py",
            "modern_service.py",
        ]
        # S1 rides the a-side entry alone, with no b-side sections attached
        assert entries[0]["diff"].startswith(
            "diff --git a/legacy_service.py b/modern_service.py"
        )
        assert "second addition" not in entries[0]["diff"]
        # S2 rides the b-side entry alone, with no repeat of S1 content
        assert entries[1]["diff"].startswith(
            "diff --git a/modern_service.py b/modern_service.py"
        )
        assert "added after rename" not in entries[1]["diff"]
        assert "second addition" in entries[1]["diff"]
        # No duplicated S1 across the whole response
        joined = entries[0]["diff"] + entries[1]["diff"]
        assert joined.count("existing line") == 1
        assert joined.count("added after rename") == 1

    def test_exact_request_of_both_names_keeps_full_sections(
        self, tools, rename_second_diff_path
    ):
        """Explicitly requesting both rename sides bypasses wildcard dedupe."""
        result = tools.get_file_diffs(
            rename_second_diff_path, ["legacy_service.py", "modern_service.py"]
        )

        assert result["not_found"] == []
        paths = [entry["path"] for entry in result["files"]]
        assert paths == ["legacy_service.py", "modern_service.py"]
        for entry in result["files"]:
            assert entry["diff"] == tools.get_file_diff(
                rename_second_diff_path, entry["path"]
            )
        # The b-side entry carries its whole section list, S1 and S2
        assert "second addition" in result["files"][1]["diff"]
        assert result["truncated"] is False
        assert result["omitted"] == []


MULTI_SECTION_DIFF = """\
diff --git a/app_config.py b/app_config.py
index 1111111..2222222 100644
--- a/app_config.py
+++ b/app_config.py
@@ -1,2 +1,3 @@
 context one
+first addition
 context two
diff --git a/app_config.py b/app_config.py
index 2222222..3333333 100644
--- a/app_config.py
+++ b/app_config.py
@@ -4,2 +5,3 @@
 context three
+second addition
 context four
"""


class TestMultiSectionFileCounts:
    def test_lines_accumulate_across_sections(self, tools, tmp_path):
        """file_details.lines measures the whole file, like added/removed do."""
        path = write_diff(tmp_path, "multi_section.diff", MULTI_SECTION_DIFF)

        tools.load_diff(path)
        chunks = tools.list_chunks(path)["chunks"]

        assert len(chunks) == 1
        details = {d["path"]: d for d in chunks[0]["file_details"]}
        assert details["app_config.py"] == {
            "path": "app_config.py",
            "lines": 16,
            "added": 2,
            "removed": 0,
        }

    def test_lines_consistent_with_chunk_total(self, tools, tmp_path):
        """Per-file lines sum to the chunk's counted lines on one parse."""
        path = write_diff(tmp_path, "multi_section.diff", MULTI_SECTION_DIFF)

        tools.load_diff(path)
        chunk = tools.list_chunks(path)["chunks"][0]
        section_lines = [
            tools.chunker.parser.count_lines(content)
            for _, content in tools.chunker.parser.parse_sections(
                Path(path).read_bytes()
            )
        ]

        assert sum(d["lines"] for d in chunk["file_details"]) == chunk["lines"]
        assert chunk["lines"] == sum(section_lines)
