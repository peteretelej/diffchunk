"""Git record boundaries in live previews and verified section reads."""

import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from src import server
from src.cli import main
from src.server import lookup_patch
from src.tools import DiffChunkTools

HEADER = b"diff --git a/x b/x\n--- a/x\n+++ b/x\n"
MIXED = Path(__file__).parent / "test_data" / "mixed_encoding" / "mixed.patch"


def test_git_records_survive_every_view_and_forced_splits(tmp_path, monkeypatch):
    patch = tmp_path / "bare.diff"
    body = (
        "@@ -1,4 +1,4 @@\n def bare():\r    x = 1\n-    return 1\n+    return 2\n"
        " \n---old\rpart\n+++new\rrest\u2028tail\u0085end\v\f"
    )
    patch.write_bytes(HEADER + body.encode())
    path = str(patch)
    tools = DiffChunkTools()
    expected = HEADER.decode() + body
    assert tools.get_chunk(path, 1, False) == expected
    assert tools.get_file_diff(path, "x") == expected
    assert tools.get_file_diffs(path, ["x"])["files"] == [
        {"path": "x", "diff": expected, "lines": 10}
    ]
    details = tools.list_chunks(path)["chunks"][0]["file_details"]
    assert details == [{"path": "x", "lines": 10, "added": 2, "removed": 2}]
    for limit in (4, 5, 7, 10):
        tools.load_diff(path, max_chunk_lines=limit)
        chunks = tools.list_chunks(path)["chunks"]
        for key in ("added", "removed"):
            assert sum(c["file_details"][0][key] for c in chunks) == 2
        for mode in ("raw", "annotated", "compact"):
            parts = [
                tools.get_chunk(path, n, False, mode) for n in range(1, len(chunks) + 1)
            ]
            if mode == "raw":
                assert "\n".join(p.removeprefix(HEADER.decode()) for p in parts) == body
                continue
            rendered = "\n".join(parts)
            assert "   1  def bare():\r    x = 1" in rendered
            assert "   2 +    return 2" in rendered
            assert "   4 +++new\rrest\u2028tail\u0085end\v\f" in rendered
            assert ("    ---old\rpart" in rendered) == (mode == "annotated")
    tools.load_diff(path, context_lines=0)
    reduced = tools.get_chunk(path, 1, False, "annotated")
    assert "   2 +    return 2" in reduced and "   4 +++new\rrest" in reduced
    assert "def bare" not in reduced and "---old\rpart" in reduced

    monkeypatch.setenv("DIFFCHUNK_MAX_OUTPUT_BYTES", "20")
    assert tools.get_chunk(path, 1, False) == "[TRUNCATED]"
    monkeypatch.setenv("DIFFCHUNK_MAX_OUTPUT_BYTES", "500")
    patch.write_bytes(HEADER + b"@@ -1 +1 @@\n-old\n+new\rrest" + "界".encode() * 512)
    for mode in ("raw", "annotated", "compact"):
        clipped = tools.get_chunk(path, 1, False, mode)
        assert len(clipped.encode()) <= 500 and "[TRUNCATED]" in clipped
        assert "new\rrest" in clipped and "\ufffd" not in clipped
    assert tools.get_file_diff(path, "x").endswith("界" * 512)


def test_git_labels_are_never_decoded_from_display_substitutions(tmp_path):
    patch = tmp_path / "paths.diff"
    patch.write_bytes(HEADER.replace(b"/x", b"/\xff") + b"@@ -1 +1 @@\n-a\n+b\n")
    tools = DiffChunkTools()
    label = repr(b"\xff")
    assert tools.list_chunks(str(patch))["chunks"][0]["files"] == [label]
    assert tools.get_file_diff(str(patch), label).endswith("+b")
    assert label in tools.get_chunk(str(patch), 1, False, "annotated")
    exact = json.loads(lookup_patch(str(patch), paths="git"))["result"]["sections"][0]
    assert exact["old"]["status"] == exact["new"]["status"] == "unresolved"
    patch.write_bytes(
        b'diff --git "a/\\303\\251 " "b/\\303\\251 "\n'
        b'--- "a/\\303\\251 "\n+++ "b/\\303\\251 "\n@@ -1 +1 @@\n-a\n+b\n'
    )
    tools = DiffChunkTools()
    assert tools.get_file_diff(str(patch), "é ").endswith("+b")
    assert tools.get_file_diffs(str(patch), ["é "])["files"][0]["path"] == "é "


@pytest.mark.parametrize("operation", ["rename", "copy"])
def test_metadata_disambiguates_names_without_hiding_other_changes(tmp_path, operation):
    patch = tmp_path / "metadata.diff"
    patch.write_bytes(
        (
            f"diff --git a/old name b/new name\nsimilarity index 100%\n"
            f"{operation} from old name\n{operation} to new name\n"
        ).encode()
        + b"diff --git old/f new/f\nnew file mode 100644\nindex 0000000..e69de29\n"
        + b"diff --git old/g new/g\nBinary files old/g and /dev/null differ\n"
        + b"diff --git old/h new/h\ndeleted file mode 100644\nindex e69de29..0000000\n"
        + b"diff --git old/i new/i\nBinary files /dev/null and new/i differ\n"
        + HEADER
        + b"@@ -1 +1 @@\n-a\n+b\n"
    )
    tools = DiffChunkTools()
    path = str(patch)
    assert tools.get_file_diff(path, "x").endswith("+b")
    tools.load_diff(
        path, skip_trivial=False, exclude_patterns="old/f,new/g,new/h,old/i"
    )
    files = ["old name", "new name", "new/f", "old/g", "old/h", "new/i", "x"]
    assert tools.list_chunks(path)["chunks"][0]["files"] == files
    assert tools.get_file_diff(path, "old name") == tools.get_file_diff(
        path, "new name"
    )
    assert [f["path"] for f in tools.get_file_diffs(path, ["*"])["files"]] == [
        files[0],
        *files[2:],
    ]
    headings = [
        line
        for line in tools.get_chunk(path, 1, False, "annotated").split("\n")
        if line.startswith("## ")
    ]
    assert headings == [f"## File: '{label}'" for label in files[1:]]


def test_navigation_preserves_significant_spaces(tmp_path, monkeypatch, capsysbinary):
    patch = tmp_path / "spaces.diff"
    patch.write_bytes(
        b"".join(
            (
                f'diff --git "a/{label}" "b/{label}"\n--- "a/{label}"\n+++ "b/{label}"\n'
                f"@@ -1 +1 @@\n-old\n+new{i}\n"
            ).encode()
            for i, label in enumerate(("x", "x ", " ", " x"))
        )
    )
    path = str(patch)
    tools = DiffChunkTools()
    tools.load_diff(path, max_chunk_lines=6)
    for i, name in enumerate(("x", "x ", "' '", " x")):
        assert tools.find_chunks_for_files(path, name) == [i + 1]
        assert tools.get_file_diff(path, name.upper()).endswith(f"+new{i}")
        assert tools.get_file_diffs(path, [name.upper()])["files"][0]["path"] == name

    monkeypatch.setattr(server, "tools", tools)
    for option, patterns, expected in (
        ("include_patterns", "x ", ["x "]),
        ("exclude_patterns", "x ", ["x", "' '", " x"]),
        ("include_patterns", "x ,, x", ["x ", " x"]),
        ("exclude_patterns", "x ,, x", ["x", "' '"]),
    ):
        server.load_diff(path, **{option: patterns})
        assert json.loads(server.list_chunks(path))["chunks"][0]["files"] == expected
        flag = "--" + option.replace("_", "-")
        assert main(["list", "--patch", path, flag, patterns]) == 0
        listed = json.loads(capsysbinary.readouterr().out)["result"]
        assert listed["chunks"][0]["files"] == expected


def test_prefix_like_text_does_not_prove_a_header_split(tmp_path, capsysbinary):
    patch = tmp_path / "prefix.diff"
    path = str(patch)
    header = b"diff --git a/something b/x dst/x\nnew file mode 100644\n"
    patch.write_bytes(header + b"index 0000000..e69de29\n")
    with pytest.raises(ToolError, match="Ambiguous Git paths"):
        server.load_diff(path, skip_trivial=False, include_patterns="dst/*")
    assert (
        main(
            [
                "list",
                "--patch",
                path,
                "--no-skip-trivial",
                "--include-patterns",
                "dst/*",
            ]
        )
        == 1
    )
    response = capsysbinary.readouterr()
    assert not response.out and b"Ambiguous Git paths" in response.err
    section = json.loads(lookup_patch(path))["result"]["sections"][0]
    assert section["new"]["status"] == "unresolved"

    patch.write_bytes(header + b"--- /dev/null\n+++ dst/x\n@@ -0,0 +1 @@\n+new\n")
    tools = DiffChunkTools()
    tools.load_diff(path, include_patterns="dst/*")
    assert tools.list_chunks(path)["chunks"][0]["files"] == ["dst/x"]


def test_git_mail_signature_is_not_a_removal(tmp_path):
    patch = tmp_path / "mail.diff"
    path = str(patch)
    tools = DiffChunkTools()
    signature = b"-- \n2.46.0.windows.1\n\n"
    patch.write_bytes(HEADER + b"@@ -1 +1 @@\n- \n+  \n" + signature)
    assert tools.load_diff(path)["empty"]
    patch.write_bytes(HEADER + b"@@ -1 +1 @@\n-- \n+b\n" + signature)
    assert tools.list_chunks(path)["chunks"][0]["file_details"][0]["removed"] == 1
    assert tools.get_chunk(path, 1, False, "annotated").count("-- ") == 1
    assert tools.get_file_diff(path, "x").endswith("-- \n+b")


def test_suppressed_blank_context_keeps_git_positions(tmp_path):
    patch = tmp_path / "blank.diff"
    patch.write_bytes(
        HEADER + b"@@ -1,2 +1,2 @@\n\n-a\n+b\n" + HEADER + b"@@ -8 +8 @@\n-c\n+d\n"
    )
    tools = DiffChunkTools()
    path = str(patch)
    for limit in (5, 100):
        chunks = tools.load_diff(path, max_chunk_lines=limit)["chunks"]
        result = "\n".join(
            tools.get_chunk(path, i, False, "compact") for i in range(1, chunks + 1)
        )
        assert "   2 +b" in result and "   8 +d" in result
        assert result.count("## File: 'x'") == chunks + (limit == 100)
    assert tools.list_chunks(path)["chunks"][0]["lines"] == 13


def test_line_endings_and_content_marks(tmp_path):
    path = tmp_path / "endings.patch"
    path.write_bytes(
        b"\xef\xbb\xbf"
        + HEADER
        + b"@@ -1,3 +1,3 @@\n \xef\xbb\xbf\r\n return 2\r\n-return 1\r\n"
        + b"+return 2\r\n\\ No newline at end of file\n"
    )
    view = DiffChunkTools().get_chunk(str(path), 1, False, "compact")
    assert view.endswith("   1  \ufeff\n   2  return 2\n   3 +return 2\r")
    snapshot = json.loads(lookup_patch(str(path)))["result"]["snapshot_id"]
    page = json.loads(lookup_patch(str(path), section_id=1, expect_id=snapshot))[
        "result"
    ]
    lines = page["hunks"][0]["lines"]
    assert [(l["text"], l["terminator"]) for l in lines] == [
        ("\ufeff", "crlf"),
        ("return 2", "crlf"),
        ("return 1", "crlf"),
        ("return 2\r", "none"),
    ]


def test_literal_labels_filters_and_uncertain_identity(tmp_path):
    tools = DiffChunkTools()
    path = str(MIXED)
    raw = tools.get_chunk(path, 1, False)
    assert "café" in raw and "[undecodable UTF-8: 93 fa 96]" in raw
    assert "\ufffd" not in raw
    assert tools.find_chunks_for_files(path, "new/*.txt") == [1]
    assert tools.get_file_diff(path, "old/c.txt") == tools.get_file_diff(
        path, "new/c.txt"
    )
    assert len(tools.get_file_diffs(path, ["*"])["files"]) == 3
    assert "## File: 'new/c.txt'" in tools.get_chunk(path, 1, False, "annotated")
    tools.load_diff(path, include_patterns="new/b.txt")
    assert tools.find_chunks_for_files(path, "new/c.txt") == []
    assert "price" in tools.get_chunk(path, 1, False)
    empty = tools.load_diff(path, exclude_patterns="old/*")
    assert empty["empty"] and empty["files_excluded"] == 3
    assert "filtered" in empty["reason"]
    assert json.loads(lookup_patch(path))["result"]["scope"]["unresolved_sides"] == 6

    patch = tmp_path / "space.diff"
    patch.write_bytes(
        b"diff --git old/a b/c new/a b/c\n--- old/a b/c\t\n+++ new/a b/c\t\n@@ -1 +1 @@\n-x\n+y\n"
    )
    assert tools.get_file_diff(str(patch), "new/a b/c").endswith("+y")
    assert "## File: 'new/a b/c'" in tools.get_chunk(str(patch), 1, False, "compact")
    patch.write_bytes(b"diff --git old/a b new/c\nold mode 100644\nnew mode 100755\n")
    with pytest.raises(ValueError, match="Ambiguous Git paths"):
        tools.list_chunks(str(patch))
    assert (
        json.loads(lookup_patch(str(patch)))["result"]["sections"][0]["new"]["status"]
        == "unresolved"
    )


@pytest.mark.parametrize(
    "codec,raw,expected",
    [
        ("shift_jis", "8160", "\u301c"),
        ("cp932", "8160", "\uff5e"),
        ("shift_jis", "8740", None),
        ("cp932", "8740", "\u2460"),
        ("windows-1252", "80", "\u20ac"),
        ("windows-1252", "81", None),
        ("gbk", "80", None),
        ("utf-8", "efbbbf", "\ufeff"),
        ("utf-8", "efbfbd", "\ufffd"),
        ("utf-8", "ff", None),
        ("cp1252", "93fa967b8cea", "\u201c\xfa\u2013{\u0152\xea"),
    ],
)
def test_strict_codec_results_match_direct_and_saved_cli(
    tmp_path, capsysbinary, codec, raw, expected
):
    patch = tmp_path / "one.patch"
    patch.write_bytes(HEADER + b"@@ -1 +1 @@\n-old\n+" + bytes.fromhex(raw) + b"\n")
    saved = str(tmp_path / "saved.json")
    path = str(patch)
    assert main(["index", "--patch", path, "--out", saved]) == 0
    snapshot = json.loads(capsysbinary.readouterr().out)["result"]["snapshot_id"]
    wire = lookup_patch(path, section_id=1, expect_id=snapshot, content_encoding=codec)
    for args in (["--patch", path], ["--file", saved, "--verify-patch", path]):
        assert (
            main(
                [
                    "lookup",
                    *args,
                    "--section-text",
                    "--section-id",
                    "1",
                    "--expect-id",
                    snapshot,
                    "--content-encoding",
                    codec,
                ]
            )
            == 0
        )
        assert capsysbinary.readouterr().out == wire.encode()
    line = json.loads(wire)["result"]["hunks"][0]["lines"][1]
    assert line["text"] == expected
    assert line["status"] == ("undecodable" if expected is None else "decoded")
    assert line["reason"] == ("undecodable_bytes" if expected is None else None)


def test_split_decoding_binds_continuation_and_source(tmp_path, capsysbinary):
    patch = tmp_path / "split.diff"
    path = str(patch)
    patch.write_bytes(
        HEADER
        + b"@@ -1,21 +1,21 @@\n"
        + b" \x81\x60\n" * 20
        + b"-\x81\x60\n+\x87\x40\n"
    )
    snapshot = json.loads(lookup_patch(path))["result"]["snapshot_id"]
    args = {
        "section_id": 1,
        "expect_id": snapshot,
        "old_encoding": "shift_jis",
        "new_encoding": "cp932",
        "max_bytes": 3200,
    }
    cursor = None
    lines = []
    while True:
        wire = lookup_patch(path, **args, continuation=cursor)
        assert len(wire.encode()) <= 3200
        flags = ["--continuation", cursor] if cursor else []
        assert (
            main(
                [
                    "lookup",
                    "--patch",
                    path,
                    "--section-text",
                    "--section-id",
                    "1",
                    "--expect-id",
                    snapshot,
                    "--old-encoding",
                    "shift_jis",
                    "--new-encoding",
                    "cp932",
                    "--max-bytes",
                    "3200",
                    *flags,
                ]
            )
            == 0
        )
        assert capsysbinary.readouterr().out == wire.encode()
        page = json.loads(wire)["result"]
        lines.extend(page["hunks"][0]["lines"])
        if page["delivery_complete"]:
            assert cursor and page["continuation"] is None
            break
        cursor = page["continuation"]
    assert len(lines) == 22
    assert all(line["reason"] == "ambiguous_context_encoding" for line in lines[:-2])
    assert [line["text"] for line in lines[-2:]] == ["\u301c", "\u2460"]
    with pytest.raises(ToolError, match="Invalid continuation"):
        lookup_patch(path, **(args | {"old_encoding": "cp932"}), continuation=cursor)
    with pytest.raises(ToolError, match="require section_id"):
        lookup_patch(path, content_encoding="utf-8")
    with pytest.raises(ToolError, match="requires expect_id"):
        lookup_patch(path, section_id=1)
    patch.write_bytes(patch.read_bytes().replace(b"\x87\x40", b"\x81\x60"))
    with pytest.raises(ToolError, match="snapshot ID"):
        lookup_patch(path, **args, continuation=cursor)
