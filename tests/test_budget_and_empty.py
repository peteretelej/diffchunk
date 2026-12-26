"""Byte-budget chunking, get_chunk output guard, and structured empty results."""

import pytest

from src.formatter import _parse_file_sections
from src.tools import DiffChunkTools

HEADER = (
    "diff --git a/file.txt b/file.txt\n"
    "index abc123..def456 100644\n"
    "--- a/file.txt\n"
    "+++ b/file.txt\n"
)


def write_diff(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(HEADER + body, encoding="utf-8")
    return str(path)


def multi_hunk_body(hunk_count, lines_per_hunk, filler="a" * 60):
    parts = []
    for h in range(hunk_count):
        parts.append(f"@@ -{h * lines_per_hunk + 1} +{h * lines_per_hunk + 1} @@")
        for i in range(lines_per_hunk):
            parts.append(f"+hunk {h} line {i} {filler}")
    return "\n".join(parts) + "\n"


def single_hunk_body(line_count, filler="b" * 70):
    lines = [f"+{filler} {i}" for i in range(line_count)]
    return "@@ -1 +1 @@\n" + "\n".join(lines) + "\n"


@pytest.fixture
def tools():
    return DiffChunkTools()


@pytest.fixture
def budget_env(monkeypatch):
    monkeypatch.delenv("DIFFCHUNK_MAX_CHUNK_BYTES", raising=False)
    monkeypatch.delenv("DIFFCHUNK_MAX_OUTPUT_BYTES", raising=False)
    return monkeypatch


@pytest.mark.parametrize("output_format", ["annotated", "compact"])
def test_split_hunk_preserves_additions(tools, budget_env, tmp_path, output_format):
    additions = [f"+added-{number:02}" for number in range(12)]
    body = "@@ -0,0 +1,12 @@\n" + "\n".join(additions) + "\n"
    path = write_diff(tmp_path, "split.diff", body)
    count = tools.load_diff(path, max_chunk_lines=8)["chunks"]
    assert count > 1
    rendered = "\n".join(
        tools.get_chunk(path, number, include_context=False, format=output_format)
        for number in range(1, count + 1)
    )
    assert [line for line in rendered.splitlines() if "+added-" in line] == [
        f"{number:>4} {line}" for number, line in enumerate(additions, 1)
    ]


@pytest.mark.parametrize("max_bytes", [80, 12_000])
def test_continuation_positions_and_raw_content(tools, budget_env, tmp_path, max_bytes):
    body = (
        "@@ -10,5 +20,6 @@ first\n lead\n-a\n+b\n"
        " mid\n---c\n+++d\n-e\n\\ No newline at end of file\n+f\n+more\n"
        "@@ -40 +50 @@ second\n-g\n+h"
    )
    path = write_diff(tmp_path, "mixed.diff", body)
    loaded = tools.load_diff(path, max_chunk_lines=8, max_chunk_bytes=max_bytes)
    assert loaded["chunks"] == 4
    raw = [tools.get_chunk(path, i, include_context=False) for i in range(1, 5)]
    assert all(part.startswith(HEADER) for part in raw)
    assert "\n".join(part.removeprefix(HEADER) for part in raw) == body

    second = next(iter(tools.sessions.values())).chunks[1]
    (section,) = _parse_file_sections(
        second.content, second.section_paths, second.continuation
    )
    (hunk,) = section.hunks
    assert [(line.old_line, line.new_line) for line in hunk.lines] == [
        (12, 22),
        (13, None),
        (None, 23),
        (14, None),
    ]
    assert tools.get_chunk(path, 2, include_context=False, format="annotated") == (
        "## File: 'file.txt'\n__new hunk__ | first\n  22  mid\n  23 +++d\n"
        "__old hunk__ | first\n     mid\n    ---c\n    -e"
    )
    assert tools.get_chunk(path, 3, include_context=False, format="compact") == (
        "## File: 'file.txt'\n__new hunk__ | first\n  24 +f\n  25 +more"
    )
    assert tools.get_chunk(path, 4, include_context=False, format="compact") == (
        "## File: 'file.txt'\n__new hunk__ | second\n  50 +h"
    )


class TestByteBudget:
    def test_chunks_respect_byte_budget(self, tools, budget_env, tmp_path):
        """Chunks never exceed the byte budget; splits stay at hunk boundaries."""
        path = write_diff(tmp_path, "multi.diff", multi_hunk_body(8, 40))

        result = tools.load_diff(path)
        assert result["chunks"] >= 2

        session = next(iter(tools.sessions.values()))
        sizes = [len(chunk.content.encode("utf-8")) for chunk in session.chunks]
        assert all(size <= 12_000 for size in sizes)

        # No mid-hunk splits: every chunk repeats the file header and the
        # hunks across chunks account for all 8 hunk headers exactly once
        hunk_headers = 0
        for chunk in session.chunks:
            assert chunk.content.startswith("diff --git a/file.txt")
            assert "@@ " in chunk.content
            hunk_headers += chunk.content.count("@@ -")
        assert hunk_headers == 8

    def test_over_budget_single_hunk_stays_whole(self, tools, budget_env, tmp_path):
        """A single hunk larger than the byte budget is never split mid-hunk."""
        body = single_hunk_body(300)
        path = write_diff(tmp_path, "single.diff", body)

        result = tools.load_diff(path)
        assert result["chunks"] == 1

        chunk = next(iter(tools.sessions.values())).chunks[0]
        # The hunk survives whole (parser strips the trailing newline)
        assert (
            len(chunk.content.encode("utf-8"))
            >= len((HEADER + body).encode("utf-8")) - 1
        )
        assert len(chunk.content.encode("utf-8")) > 12_000
        assert chunk.content.endswith(" 299")

    def test_budget_resolution_param_env_default(self, tools, budget_env, tmp_path):
        """Resolution precedence: explicit param > env var > 12000 default."""
        path = write_diff(tmp_path, "precedence.diff", multi_hunk_body(8, 40))

        default_result = tools.load_diff(path)

        budget_env.setenv("DIFFCHUNK_MAX_CHUNK_BYTES", "8000")
        fresh_env = DiffChunkTools()
        env_result = fresh_env.load_diff(path)
        assert env_result["chunks"] > default_result["chunks"]

        fresh_param = DiffChunkTools()
        param_result = fresh_param.load_diff(path, max_chunk_bytes=4000)
        assert param_result["chunks"] > env_result["chunks"]

    def test_invalid_max_chunk_bytes_rejected(self, tools, budget_env, tmp_path):
        path = write_diff(tmp_path, "small.diff", multi_hunk_body(1, 2))
        with pytest.raises(
            ValueError, match="max_chunk_bytes must be a positive integer"
        ):
            tools.load_diff(path, max_chunk_bytes=0)


class TestOutputGuard:
    def test_oversized_output_truncated_with_marker(self, tools, budget_env, tmp_path):
        """get_chunk output over the guard limit carries the truncation marker."""
        path = write_diff(tmp_path, "single.diff", single_hunk_body(300))

        raw = tools.get_chunk(path, 1)
        assert len(raw.encode("utf-8")) <= 19_000
        assert "[TRUNCATED]" in raw
        assert 'format="compact"' in raw
        assert "max_chunk_bytes" in raw

    def test_annotated_replay_over_20kb_guarded(self, tools, budget_env, tmp_path):
        """Replay of the production max case: annotated output >20 KB pre-fix.

        Raw chunk content exceeds the 12,000-byte budget as one whole hunk,
        so pre-fix annotated formatting would have produced >20 KB; the guard
        must keep the served output under 20,000 bytes with a marker.
        """
        path = write_diff(tmp_path, "replay.diff", single_hunk_body(300))
        result = tools.load_diff(path)
        assert result["chunks"] == 1
        chunk = next(iter(tools.sessions.values())).chunks[0]
        assert len(chunk.content.encode("utf-8")) > 12_000

        result = tools.get_chunk(path, 1, format="annotated")
        assert len(result.encode("utf-8")) < 20_000
        assert "[TRUNCATED]" in result

    def test_small_output_untouched(self, tools, budget_env, tmp_path):
        """Output under the guard limit is returned verbatim, no marker."""
        path = write_diff(tmp_path, "small.diff", multi_hunk_body(1, 2))

        result = tools.get_chunk(path, 1)
        assert "[TRUNCATED]" not in result
        assert result.startswith("=== Chunk 1 of 1 ===")


class TestEmptyDiffResults:
    def test_empty_diff_load_returns_structured_result(self, tools, tmp_path):
        """An empty diff loads as a structured success, not an error."""
        path = tmp_path / "empty.diff"
        path.write_text("")

        result = tools.load_diff(str(path))
        assert result["chunks"] == 0
        assert result["files"] == 0
        assert result["total_lines"] == 0
        assert result["empty"] is True
        assert "no changes" in result["reason"]

    def test_empty_diff_list_chunks_via_autoload(self, tmp_path):
        """list_chunks auto-load on an empty diff reports emptiness."""
        path = tmp_path / "empty.diff"
        path.write_text("")

        result = DiffChunkTools().list_chunks(str(path))
        assert result["chunks"] == []
        assert result["total_token_count"] == 0
        assert result["empty"] is True
        assert "no changes" in result["reason"]

    def test_filtered_diff_reports_excluded_count(self, tools, tmp_path):
        """Fully-filtered diffs report emptiness with the excluded count."""
        path = write_diff(tmp_path, "py_only.diff", multi_hunk_body(1, 2))

        result = tools.load_diff(path, include_patterns="*.md")
        assert result["empty"] is True
        assert result["chunks"] == 0
        assert result["files_excluded"] == 1
        assert "filtered out" in result["reason"]
        assert "1 files excluded" in result["reason"]

    def test_get_chunk_on_empty_session_clear_error(self, tmp_path):
        path = tmp_path / "empty.diff"
        path.write_text("")

        with pytest.raises(ValueError, match="empty or all changes were filtered out"):
            DiffChunkTools().get_chunk(str(path), 1)

    def test_get_file_diff_on_empty_session_clear_error(self, tmp_path):
        path = tmp_path / "empty.diff"
        path.write_text("")

        with pytest.raises(ValueError, match="empty or fully filtered"):
            DiffChunkTools().get_file_diff(str(path), "file.txt")

    def test_non_empty_result_has_no_empty_fields(self, tools, budget_env, tmp_path):
        """Non-empty behavior is unchanged: no empty/reason keys appear."""
        path = write_diff(tmp_path, "small.diff", multi_hunk_body(1, 2))

        result = tools.load_diff(path)
        assert result["chunks"] == 1
        assert "empty" not in result
        assert "reason" not in result

        listing = tools.list_chunks(path)
        assert "empty" not in listing
        assert "reason" not in listing
