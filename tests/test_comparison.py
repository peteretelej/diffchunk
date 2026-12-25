import hashlib
from pathlib import Path

import pytest

from src.comparison import EditBlock, LineRange, extract_comparison

DATA = Path(__file__).parent / "test_data"


def patch(name, body="@@ -1 +1 @@\n-old\n+new\n"):
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{body}"


def extract(text):
    return extract_comparison(text.encode("utf-8"))


def block(old_start=None, old_end=None, new_start=None, new_end=None):
    return EditBlock(
        LineRange(old_start, old_end) if old_start is not None else None,
        LineRange(new_start, new_end) if new_start is not None else None,
    )


def test_rename_and_repeated_literal_paths():
    text = (
        "diff --git a/old.py b/new.py\n"
        "similarity index 80%\nrename from old.py\nrename to new.py\n"
        "index old..new 100644\n--- a/old.py\n+++ b/new.py\n"
        "@@ -10,5 +10,4 @@\n keep\n-old\n+new\n keep\n-delete\n keep\n"
        + patch("new.py")
        + patch("New.py")
        + patch(" [ab]* b/x ")
    )
    facts = extract(text)
    assert facts.patch_sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert facts.parser_compatibility == 1
    assert facts.omissions == 0
    assert [(s.id, s.kind, s.old_path, s.new_path) for s in facts.sections] == [
        (1, "rename", "old.py", "new.py"),
        (2, "modify", "new.py", "new.py"),
        (3, "modify", "New.py", "New.py"),
        (4, "modify", " [ab]* b/x ", " [ab]* b/x "),
    ]
    assert facts.sections[0].edits == [block(11, 11, 11, 11), block(13, 13)]
    assert facts.sections[0].old_mode == facts.sections[0].new_mode == "100644"


def test_quoted_names_and_git_show_preamble():
    facts = extract(
        "commit abc\nAuthor: Example <a@example.org>\nDate: today\n\n    message\n\n"
        'diff --git "a/fil\\303\\251\\t\\"\\\\" "b/fil\\303\\251\\t\\"\\\\"\n'
        '--- "a/fil\\303\\251\\t\\"\\\\"\n+++ "b/fil\\303\\251\\t\\"\\\\"\n'
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    assert facts.sections[0].old_path == facts.sections[0].new_path == 'filé\t"\\'


def test_plain_unified_pairs_and_timestamps():
    facts = extract(
        "--- original path\t2024-02-01\n+++ new path\t2024-02-02\n"
        "@@ -2 +4 @@\n-old\n+new\n"
        "--- /dev/null\n+++ a/second\n@@ -0,0 +1 @@\n+added\n"
    )
    first, second = facts.sections
    assert (first.old_path, first.new_path, first.edits) == (
        "original path",
        "new path",
        [block(2, 2, 4, 4)],
    )
    assert (second.kind, second.old_path, second.new_path, second.edits) == (
        "add",
        None,
        "a/second",
        [block(new_start=1, new_end=1)],
    )


def test_metadata_and_unfiltered_inventory():
    empty_blob = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    text = (
        "diff --git a/mode b/mode\nold mode 100644\nnew mode 100755\n"
        f"diff --git a/empty b/empty\nnew file mode 100644\nindex {'0' * 40}..{empty_blob}\n"
        f"diff --git a/gone b/gone\ndeleted file mode 100755\nindex {empty_blob}..{'0' * 40}\n"
        "diff --git a/orig b/target\nsimilarity index 100%\ncopy from orig\ncopy to target\n"
        "diff --git a/r b/s\nsimilarity index 100%\nrename from r\nrename to s\n"
        "diff --git a/pic b/pic\nBinary files a/pic and b/pic differ\n"
        "diff --git a/bl b/bl\nnew file mode 100644\nGIT binary patch\nliteral 1\nA00000\n\n"
        "diff --git a/created b/created\nnew file mode 100644\n--- /dev/null\n+++ b/created\n@@ -0,0 +1 @@\n+x\n"
        "diff --git a/deleted b/deleted\ndeleted file mode 100644\n--- a/deleted\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
        + patch("package-lock.json")
        + patch("white", "@@ -1 +1 @@\n- \n+  \n")
    )
    sections = extract(text).sections
    assert [s.kind for s in sections] == [
        "mode",
        "add",
        "delete",
        "copy",
        "rename",
        "modify",
        "add",
        "add",
        "delete",
        "modify",
        "modify",
    ]
    assert [s.edits for s in sections[:5]] == [[]] * 5
    assert (sections[0].old_mode, sections[0].new_mode) == ("100644", "100755")
    assert (sections[1].old_path, sections[1].old_mode, sections[1].new_path) == (
        None,
        None,
        "empty",
    )
    assert (sections[2].new_path, sections[2].new_mode, sections[2].old_path) == (
        None,
        None,
        "gone",
    )
    assert (sections[3].old_path, sections[3].new_path) == ("orig", "target")
    for section in sections[5:7]:
        assert section.binary and section.coordinate_status == "unavailable"
        assert section.reason == "binary" and section.edits is None
    assert sections[7].edits == [block(new_start=1, new_end=1)]
    assert sections[8].edits == [block(1, 1)]
    assert sections[9].edits == sections[10].edits == [block(1, 1, 1, 1)]
    assert extract(text).omissions == 0


@pytest.mark.parametrize(
    "metadata",
    [
        "new file mode 100644\nindex 000..aaa\n",
        "deleted file mode 100755\nindex aaa..000\n",
        "new file mode 100644\n",
        "deleted file mode 100755\n",
        "deleted file mode 100644\nindex e69de29..0000000\n",
        f"new file mode 100644\nindex {'0' * 40}..3be1f41f05ae639a9d8b07acdf4489c52594bbed\n",
    ],
)
def test_bodyless_add_delete_needs_evidence_of_empty_file(metadata):
    facts = extract("diff --git a/x b/x\n" + metadata)
    (record,) = facts.sections
    assert facts.omissions == 1 and record.kind == "unsupported"
    assert record.coordinate_status == "unavailable" and record.edits is None
    assert record.reason == "unconfirmed_empty_file"


def test_empty_file_in_sha256_repository():
    empty_blob = "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"
    facts = extract(
        "diff --git a/gone b/gone\ndeleted file mode 100644\n"
        f"index {empty_blob}..{'0' * 64}\n"
    )
    (gone,) = facts.sections
    assert gone.kind == "delete" and gone.edits == [] and facts.omissions == 0


def test_unsupported_section_between_valid_sections():
    facts = extract(
        patch("one")
        + "diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        "@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n" + patch("three")
    )
    assert facts.omissions == 1
    one, two, three = facts.sections
    assert (one.id, three.id, one.edits, three.edits) == (
        1,
        3,
        [block(1, 1, 1, 1)],
        [block(1, 1, 1, 1)],
    )
    assert (two.id, two.kind, two.old_path, two.new_path) == (
        2,
        "unsupported",
        "lib",
        "lib",
    )
    assert two.old_mode == two.new_mode == "160000"
    assert (
        two.coordinate_status == "unavailable" and two.reason == "unsupported_gitlink"
    )
    assert two.edits is None


def test_hunks_independent_of_display_budgets(tmp_path):
    from src.tools import DiffChunkTools

    split = patch(
        "file.txt",
        "@@ -0,0 +1,12 @@\n" + "".join(f"+added-{number:02}\n" for number in range(12)),
    )
    mixed = patch(
        "file.txt",
        "@@ -10,5 +20,6 @@ first\n lead\n-a\n+b\n"
        " mid\n---c\n+++d\n-e\n\\ No newline at end of file\n+f\n+more\n"
        "@@ -40 +50 @@ second\n-g\n+h",
    )
    split_path = tmp_path / "split.diff"
    split_path.write_bytes(split.encode())
    assert DiffChunkTools().load_diff(str(split_path), max_chunk_lines=8)["chunks"] > 1
    facts = extract_comparison(split_path.read_bytes())
    assert (facts.sections[0].old_path, facts.sections[0].new_path) == (
        "file.txt",
        "file.txt",
    )
    assert facts.sections[0].edits == [block(new_start=1, new_end=12)]
    expected = [block(11, 11, 21, 21), block(13, 14, 23, 25), block(40, 40, 50, 50)]
    path = tmp_path / "mixed.diff"
    path.write_bytes(mixed.encode())
    for budget in (80, 12000):
        tools = DiffChunkTools()
        tools.load_diff(str(path), max_chunk_lines=8, max_chunk_bytes=budget)
        assert extract_comparison(path.read_bytes()).sections[0].edits == expected
    tools.load_diff(str(path), include_patterns="*.md")
    assert tools.list_chunks(str(path))["empty"]
    assert extract_comparison(path.read_bytes()).sections[0].edits == expected
    assert extract(patch("f", "@@ -3 +2,0 @@\n-x\n")).sections[0].edits == [block(3, 3)]


def test_react_deletion_oracle():
    section = extract_comparison(
        (DATA / "react_18.0_to_18.3.diff").read_bytes()
    ).sections[1]
    assert (section.id, section.kind, section.old_path, section.new_path) == (
        2,
        "delete",
        ".github/ISSUE_TEMPLATE/react_18.md",
        None,
    )
    assert section.edits == [block(1, 11)]


@pytest.mark.parametrize(
    "header,body",
    [
        ("--- /dev/null\n+++ b/x\n", "@@ -0,0 +5 @@\n+x\n"),
        ("--- a/x\n+++ /dev/null\n", "@@ -5 +0,0 @@\n-x\n"),
        (
            "--- /dev/null\n+++ b/x\n",
            "@@ -0,0 +1 @@\n+x\n@@ -0,0 +3 @@\n+y\n",
        ),
        (
            "--- a/x\n+++ /dev/null\n",
            "@@ -1 +0,0 @@\n-x\n@@ -3 +0,0 @@\n-y\n",
        ),
    ],
)
@pytest.mark.parametrize("git_section", [False, True], ids=["plain", "git"])
def test_absent_side_rejects_surviving_coordinate_gaps(header, body, git_section):
    if git_section:
        mode = "new file" if header.startswith("--- /dev/null") else "deleted file"
        header = f"diff --git a/x b/x\n{mode} mode 100644\n" + header
    with pytest.raises(ValueError):
        extract(header + body)


def test_absent_side_accepts_contiguous_hunks():
    facts = extract(
        "diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/x\n"
        "@@ -0,0 +1 @@\n+x\n@@ -0,0 +2 @@\n+y\n"
        "diff --git a/y b/y\ndeleted file mode 100644\n--- a/y\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-x\n@@ -2 +0,0 @@\n-y\n"
    )
    assert facts.sections[0].edits == [
        block(new_start=1, new_end=1),
        block(new_start=2, new_end=2),
    ]
    assert facts.sections[1].edits == [block(1, 1), block(2, 2)]


@pytest.mark.parametrize(
    "truncated",
    [
        "diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/x\n",
        "diff --git a/x b/x\ndeleted file mode 100644\n--- a/x\n+++ /dev/null\n",
        "diff --git a/x b/y\nrename from x\nrename to y\n--- a/x\n+++ b/y\n",
        "diff --git a/x b/y\ncopy from x\ncopy to y\n--- a/x\n+++ b/y\n",
        "diff --git a/x b/x\nold mode 100644\nnew mode 100755\n--- a/x\n+++ b/x\n",
        "diff --git a/x b/y\nrename from x\nrename to y\nindex 1234567..abcdef0\n",
        "diff --git a/x b/y\ncopy from x\ncopy to y\nindex 1234567..abcdef0\n",
        "diff --git a/x b/y\nsimilarity index 80%\nrename from x\nrename to y\n",
        "diff --git a/x b/y\nsimilarity index 0%\ncopy from x\ncopy to y\n",
        "diff --git a/x b/x\ndissimilarity index 80%\nold mode 100644\nnew mode 100755\n",
        (
            "diff --git a/x b/y\nsimilarity index 80%\nrename from x\nrename to y\n"
            "--- a/x\n+++ b/y\n@@ -1 +1 @@\n context\n"
        ),
    ],
)
@pytest.mark.parametrize("suffix", ["", patch("next")], ids=["eof", "next-section"])
def test_truncated_section_is_rejected(truncated, suffix):
    with pytest.raises(ValueError):
        extract(truncated + suffix)


def test_nonidentical_binary_and_text_copies():
    facts = extract(
        "diff --git a/x b/y\nsimilarity index 80%\nrename from x\nrename to y\n"
        "Binary files a/x and b/y differ\n"
        "diff --git a/x b/z\nsimilarity index 80%\ncopy from x\ncopy to z\n"
        "--- a/x\n+++ b/z\n@@ -5 +7 @@\n-old\n+new\n"
    )
    binary, text = facts.sections
    assert binary.kind == "rename" and binary.reason == "binary"
    assert binary.edits is None and binary.coordinate_status == "unavailable"
    assert text.kind == "copy" and text.edits == [block(5, 5, 7, 7)]
    assert facts.omissions == 0


@pytest.mark.parametrize(
    "encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-32", "latin-1"]
)
def test_encodings_physical_lines(encoding):
    text = patch("filé.txt", "@@ -1 +1 @@\n-old\fword\n+new\x85word")
    raw = text.replace("\n", "\r\n").encode(encoding)
    facts = extract_comparison(raw, encoding=encoding)
    assert facts.sections[0].old_path == facts.sections[0].new_path == "filé.txt"
    assert facts.sections[0].edits == [block(1, 1, 1, 1)]
    assert facts.patch_sha256 == hashlib.sha256(raw).hexdigest()
    if encoding != "latin-1":
        assert extract_comparison(raw).sections == facts.sections


def test_latin1_fixture_and_empty():
    latin = extract_comparison(
        (DATA / "minimal_latin1.diff").read_bytes(), encoding="latin-1"
    )
    assert latin.sections[0].old_path == latin.sections[0].new_path == "filé.txt"
    assert latin.settings.encoding == "iso8859-1"
    assert latin.settings.decoding_policy == "explicit"
    assert extract_comparison((DATA / "minimal_bom.diff").read_bytes()).sections[
        0
    ].edits == [block(2, 2, 2, 2)]
    assert extract_comparison(b"").sections == []
    with pytest.raises(ValueError):
        extract_comparison(b"", encoding="utf_7")


@pytest.mark.parametrize(
    "bad",
    [
        "diff --git a/x b/y b/z\nold mode 100644\nnew mode 100755\n",
        "diff --git a/x b/x\n",
        "diff --git a/x b/x\n--- a/y\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
        "diff --git a/x b/x\nnew file mode 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
        "diff --cc a/x\n@@@ -1 -1 +1 @@@\n",
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n+b\n",
        patch("x", "@@ -1 +1 @@\n-a\n+b\n+extra\n"),
        patch("x", "@@ -0,0 +0,0 @@\n"),
        patch("x", "@@ -1 +1 @@\n unchanged\n"),
        patch("x", "@@ -1 +1 @@\n-old\n+new\n@@ -5 +5 @@\n unchanged\n"),
        patch("x", "@@ -0 +1 @@\n-a\n+b\n"),
        "diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/x\n@@ -5,0 +1 @@\n+b\n",
        "diff --git a/x b/x\nold mode 100644\nnew mode 100755\nindex old..new 100644\n",
        patch("x", "@@ -1 +1 @@\n-a\n+b\n--- x\n+++ y\n@@ -2 +2 @@\n-a\n+b\n"),
        patch("x", "@@ -1 +1 @@\n\\ No newline at end of file\n-a\n+b\n"),
        patch(
            "x",
            "@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n\\ No newline at end of file\n",
        ),
        patch("x", "@@ -1 +1 @@\n-a\n\\ malformed\n+b\n"),
        'diff --git "a/bad\\377" "b/bad\\377"\nold mode 100644\nnew mode 100755\n',
    ],
)
def test_bad_section_between_valid_sections_is_rejected(bad):
    with pytest.raises(ValueError):
        extract(patch("one") + bad + patch("three"))


@pytest.mark.parametrize(
    "bad", ["arbitrary nonempty input", "\n", "commit abc\n", "--- one\n"]
)
def test_unrecognized_nonempty_input_is_rejected(bad):
    with pytest.raises(ValueError):
        extract(bad)


# Identical output from a revision diff and a no-index, no-prefix diff.
README_PATCH = (
    b"diff --git a/README.md b/README.md\n"
    b"index 9c85095b3fa585506fd2252ef9460c4de3c160bd..19a2ad41d78524fbb96f2e87fdb704d4243979d0 100644\n"
    b"--- a/README.md\n"
    b"+++ b/README.md\n"
    b"@@ -35,7 +35,7 @@ Add to your MCP client configuration:\n"
    b'   "mcpServers": {\n'
    b'     "diffchunk": {\n'
    b'       "command": "uvx",\n'
    b'-      "args": ["--python", ">=3.11", "--from", "diffchunk", "diffchunk-mcp"]\n'
    b'+      "args": ["--from", "diffchunk", "diffchunk-mcp"]\n'
    b"     }\n"
    b"   }\n"
    b" }\n"
    b"@@ -47,7 +47,7 @@ Add to your MCP client configuration:\n"
    b" \n"
    b" ```bash\n"
    b" # Install with uv (adds diffchunk-mcp to PATH)\n"
    b'-uv tool install --python ">=3.11" diffchunk\n'
    b"+uv tool install diffchunk\n"
    b" \n"
    b" # Or install with pip\n"
    b" pip install diffchunk\n"
)


def evidence(raw, **settings):
    from src.comparison import extract_evidence

    return extract_evidence(raw, **settings)


@pytest.mark.parametrize(
    "paths,names",
    [
        ("git", ("README.md", "README.md")),
        ("literal", ("a/README.md", "b/README.md")),
        ("unknown", (None, None)),
    ],
)
def test_evidence_readme_producer_collision(paths, names):
    result = evidence(README_PATCH, paths=paths)
    (record,) = result.facts.sections
    assert result.facts.patch_length == len(README_PATCH) == 667
    assert result.facts.patch_sha256 == (
        "bf60650d89f140f68537d7dee683ba8cf0b6dceedad9940712a7c19814a440be"
    )
    assert result.facts.parser_compatibility == 2
    assert result.facts.settings.paths == paths
    assert (record.old.path, record.new.path) == names
    assert record.old.present and record.new.present and record.kind == "modify"
    assert (
        record.old.status
        == record.new.status
        == ("unresolved" if paths == "unknown" else "resolved")
    )
    assert record.id == 1
    assert record.edits == (block(38, 38, 38, 38), block(50, 50, 50, 50))
    assert record.span.start == 0 and record.span.end == 667
    assert record.sha256 == result.facts.patch_sha256
    assert result.section_bytes(record) == README_PATCH
    assert result.section_bytes(record).endswith(b"\n")
    assert result.facts.paths_complete == (paths != "unknown")
    assert result.facts.extraction_complete and result.facts.bytes_complete
    assert not result.facts.gaps
    assert extract_comparison(README_PATCH).sections[0].old_path == "README.md"


def test_evidence_counted_records_and_literal_terminal_cr():
    raw = patch(
        "f",
        "@@ -1,3 +1,3 @@\n same\r\n--- fake\n+++ fake\n"
        "-old\r\n\\ No newline at end of file\n+new\r\n",
    ).encode()
    result = evidence(raw, paths="git")
    ((hunk,),) = result.hunks
    assert (hunk.old_start, hunk.old_count, hunk.new_start, hunk.new_count) == (
        1,
        3,
        1,
        3,
    )
    assert [event.operation for event in hunk.events] == [
        "context",
        "remove",
        "add",
        "remove",
        "add",
    ]
    assert [result.source_bytes(event) for event in hunk.events] == [
        b"same\r\n",
        b"-- fake\n",
        b"++ fake\n",
        b"old\r",
        b"new\r\n",
    ]
    removal = hunk.events[-2]
    assert removal.terminator == "crlf"
    assert removal.no_newline_old and not removal.no_newline_new
    assert removal.annotation is not None
    assert (
        raw[removal.annotation.start : removal.annotation.end]
        == b"\\ No newline at end of file\n"
    )
    assert raw[removal.payload.start : removal.payload.end] == b"old\r\n"


@pytest.mark.parametrize(
    "body",
    [
        "@@ -1,2 +1 @@\n-old\n\\ No newline at end of file\n-more\n+new\n",
        "@@ -1,2 +1,2 @@\n same\n\\ No newline at end of file\n-old\n+new\n",
        "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n@@ -2 +2 @@\n-more\n+then\n",
        "@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n@@ -2 +2 @@\n-more\n+then\n",
        "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n@@ -2,0 +2 @@\n+then\n",
    ],
)
def test_evidence_rejects_lines_beyond_no_newline_marker(body):
    raw = patch("f", body).encode()
    assert extract_comparison(raw).sections[0].coordinate_status == "available"
    with pytest.raises(ValueError, match="no-newline marker"):
        evidence(raw, paths="git")


@pytest.mark.parametrize(
    "body, final_source_line",
    [
        ("-old\n\\ No newline at end of file\n+new\n@@ -1,0 +2 @@\n+then\n", b"old"),
        ("+new\n\\ No newline at end of file\n-old\n@@ -2 +1,0 @@\n-then\n", b"new"),
    ],
)
def test_evidence_allows_other_side_to_continue_after_no_newline_marker(
    body, final_source_line
):
    raw = patch("f", "@@ -1 +1 @@\n" + body).encode()
    result = evidence(raw, paths="git")
    ((first, second),) = result.hunks
    final_line = first.events[0]
    assert final_line.no_newline_old == (final_line.operation == "remove")
    assert final_line.no_newline_new == (final_line.operation == "add")
    assert result.source_bytes(final_line) == final_source_line
    assert result.source_bytes(second.events[0]) == b"then\n"


@pytest.mark.parametrize(
    "encoding",
    [
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-be",
        "utf-32",
        "utf-32-be",
        "latin-1",
        "cp1252",
        "shift_jis",
    ],
)
def test_evidence_physical_byte_coverage(encoding):
    name = "filé" if encoding != "shift_jis" else "名前"
    first = patch(name, "@@ -1 +1 @@\n-old\fword\n+new\rword\n")
    second = patch(name, "@@ -1 +1 @@\n-x\n+y")
    raw = (first + second).encode(encoding)
    result = evidence(raw, encoding=encoding, paths="git")
    first_record, second_record = result.facts.sections
    width_codec = result.facts.settings.line_encoding
    assert result.section_bytes(first_record) == first.encode(width_codec)
    assert result.section_bytes(second_record) == second.encode(width_codec)
    assert first_record.span.end == second_record.span.start
    assert second_record.span.end == len(raw)
    assert first_record.old.path == second_record.new.path == name
    assert first_record.id == 1 and second_record.id == 2
    prefix = raw[: first_record.span.start]
    assert [
        (gap.kind, raw[gap.span.start : gap.span.end]) for gap in result.facts.gaps
    ] == ([("bom", prefix)] if prefix else [])
    final = result.hunks[1][0].events[-1]
    assert final.terminator == "none" and result.source_bytes(final) is None
    if encoding in ("utf-8-sig", "utf-16", "utf-32"):
        automatic = evidence(raw, paths="git")
        assert automatic.facts.sections == result.facts.sections
        assert automatic.facts.settings.decoding_policy == "auto"
        assert automatic.facts.settings.line_encoding == width_codec


def test_evidence_exclusions_and_bad_neighbors():
    good = patch("same").encode()
    bad = patch("bad", "@@ -1 +1 @@\n-\xff\n+new\n").encode("latin-1")
    quote = (
        b'diff --git "a/na\\377" "b/na\\377"\n'
        b'--- "a/na\\377"\n+++ "b/na\\377"\n@@ -1 +1 @@\n-old\n+new\n'
    )
    gitlink = (
        b"diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        b"@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
    )
    preamble = b"commit abc\nAuthor: Diffchunk\n\n    message\n\n"
    signature = b"-- \n2.46.0.windows.1\n\n"
    raw = preamble + good + bad + b"\n" + quote + gitlink + good + signature
    result = evidence(raw, encoding="utf-8", paths="git")
    sections = result.facts.sections
    assert [record.id for record in sections] == list(range(1, 6))
    assert [result.section_bytes(record) for record in sections] == [
        good,
        bad,
        quote,
        gitlink,
        good,
    ]
    assert [
        (gap.kind, raw[gap.span.start : gap.span.end]) for gap in result.facts.gaps
    ] == [("preamble", preamble), ("unassigned", b"\n"), ("signature", signature)]
    assert all(gap.reason for gap in result.facts.gaps)
    assert not result.facts.paths_complete
    assert not result.facts.extraction_complete
    assert not result.facts.bytes_complete
    assert result.facts.omissions == 2
    assert sections[1].old.path == "bad" and sections[1].new.present
    assert sections[1].reason == "undecodable_hunk_payload"
    assert sections[1].change_kind == "modify"
    assert sections[1].edits == (block(1, 1, 1, 1),)
    assert sections[1].coordinate_status == "available"
    assert sections[1].text_status == "unavailable"
    assert result.source_bytes(result.hunks[1][0].events[0]) is None
    assert sections[2].old.status == "unresolved" and sections[2].old.present
    assert sections[2].old.reason == "undecodable_path"
    assert sections[2].old.labels[0].raw == r'"a/na\377"'
    assert sections[2].edits == (block(1, 1, 1, 1),)
    assert result.source_bytes(result.hunks[2][0].events[0]) == b"old\n"
    assert sections[3].reason == "unsupported_gitlink"
    gitlink_events = result.hunks[3][0].events
    assert [result.source_bytes(event) for event in gitlink_events] == [None, None]
    assert [event.source_reason for event in gitlink_events] == [
        "unsupported_gitlink"
    ] * 2
    assert [
        raw[event.payload.start : event.payload.end] for event in gitlink_events
    ] == [
        b"Subproject commit 111\n",
        b"Subproject commit 222\n",
    ]
    with pytest.raises(ValueError):
        extract_comparison(raw, encoding="utf-8")


@pytest.mark.parametrize(
    "trailer", [b"-- \n", b"-- \nmy disclaimer\n", b"random gap\n"]
)
def test_evidence_refuses_uncertain_trailer(trailer):
    with pytest.raises(ValueError):
        evidence(patch("x").encode() + trailer, paths="git")


def test_evidence_retains_coordinates_when_transport_is_uncertain():
    plain = patch("x").encode()
    for raw in (plain.replace(b"\n", b"\r\n"), plain.replace(b"@@\n", b"@@\r\n")):
        result = evidence(raw, paths="git")
        (record,) = result.facts.sections
        assert record.edits == (block(1, 1, 1, 1),)
        assert result.section_bytes(record) == raw
        assert all(
            result.source_bytes(event) is None for event in result.hunks[0][0].events
        )
        assert all(
            event.source_reason == "uncertain_patch_framing"
            for event in result.hunks[0][0].events
        )


@pytest.mark.parametrize(
    "paths,header,markers,names,reasons",
    [
        ("git", "a/a/é b/b/名", "a/a/é\n+++ b/b/名", ("a/é", "b/名"), (None, None)),
        (
            "literal",
            "a/a/é b/b/名",
            "a/a/é\n+++ b/b/名",
            ("a/a/é", "b/b/名"),
            (None, None),
        ),
        ("git", "old/z b/y", "old/z\n+++ b/y", (None, "y"), ("invalid_prefix", None)),
        (
            "unknown",
            "old/z new/y",
            "old/z\n+++ new/y",
            (None, None),
            ("unknown_path_semantics",) * 2,
        ),
        ("git", "a/x b/y", "a/z\n+++ b/y", (None, "y"), ("conflicting_paths", None)),
        (
            "literal",
            "a/x b/y",
            "a/x\n+++ b/z",
            ("a/x", None),
            (None, "conflicting_paths"),
        ),
        (
            "unknown",
            "a/x b/y",
            "a/x\n+++ b/z",
            (None, None),
            ("unknown_path_semantics", "conflicting_paths"),
        ),
        (
            "git",
            r'"a/fi\303\251 " "b/fi\303\251 "',
            r'"a/fi\303\251 "' + "\n+++ " + r'"b/fi\303\251 "',
            ("fié ", "fié "),
            (None, None),
        ),
    ],
)
def test_evidence_paths_by_side(paths, header, markers, names, reasons):
    raw = f"diff --git {header}\n--- {markers}\n@@ -1 +2 @@\n-a\n+b\n".encode()
    result = evidence(raw, paths=paths)
    (record,) = result.facts.sections
    assert record.kind == "modify"
    assert (record.old.path, record.new.path) == names
    assert (record.old.reason, record.new.reason) == reasons
    assert record.old.present and record.new.present
    assert record.edits == (block(1, 1, 2, 2),)
    assert result.section_bytes(record) == raw


def test_evidence_ambiguous_names_keep_modes_and_exact_bytes():
    raw = b"diff --git a/x b/y b/z\nold mode 100644\nnew mode 100755\n"
    result = evidence(raw, paths="git")
    (record,) = result.facts.sections
    assert record.old.reason == record.new.reason == "ambiguous_paths"
    assert record.old.present and record.new.present
    assert (record.kind, record.old_mode, record.new_mode) == (
        "mode",
        "100644",
        "100755",
    )
    assert record.edits == ()
    assert result.section_bytes(record) == raw
    assert result.facts.extraction_complete and not result.facts.paths_complete
    with pytest.raises(ValueError):
        extract_comparison(raw)


@pytest.mark.parametrize("kind", ["rename", "copy"])
def test_evidence_extended_labels_and_independent_settings(kind):
    metadata = f"similarity index 100%\n{kind} from old name\n{kind} to new name\n"
    raw = (f"diff --git a/old name b/new name\n{metadata}").encode()
    git = evidence(raw, paths="git")
    unknown = evidence(raw, paths="unknown")
    assert git.facts.settings != unknown.facts.settings
    (git_record,) = git.facts.sections
    (record,) = unknown.facts.sections
    assert (record.kind, record.old.path, record.new.path) == (
        kind,
        "old name",
        "new name",
    )
    assert (git_record.kind, git_record.old.path, git_record.new.path) == (
        kind,
        "old name",
        "new name",
    )
    for prefixed in (b"custom/old", b"custom:old"):
        custom = evidence(raw.replace(b"a/old", prefixed), paths="unknown")
        assert custom.facts.sections[0].old.path == "old name"
    for paths in ("git", "unknown"):
        conflicting = evidence(raw.replace(b"a/old", b"a/wrong"), paths=paths)
        assert conflicting.facts.sections[0].old.reason == "conflicting_paths"
        assert conflicting.facts.sections[0].new.path == "new name"
    literal = evidence(raw, paths="literal")
    assert literal.facts.sections[0].old.reason == "conflicting_paths"
    assert literal.facts.sections[0].new.reason == "conflicting_paths"


def test_evidence_unknown_path_names_require_a_compatible_pair():
    raw = (
        b"diff --git a/moved b/prefix file suffix\n"
        b"rename from prefix file\nrename to prefix file suffix\n"
    )
    (section,) = evidence(raw, paths="unknown").facts.sections
    assert section.old.reason == section.new.reason == "conflicting_paths"


def test_evidence_plain_markers_and_literal_dev_null():
    plain = (
        b'--- /dev/null\n+++ "/dev/null"\t2026-01-01\n@@ -0,0 +1 @@\n+added\n'
        b"--- a/literal\n+++ b/literal\n@@ -4 +4 @@\n-old\n+new\n"
    )
    result = evidence(plain, paths="unknown")
    added, modified = result.facts.sections
    assert added.kind == "add"
    assert (
        not added.old.present
        and added.old.status == "absent"
        and added.old.path is None
    )
    assert added.new.present and added.new.path == "/dev/null"
    assert added.edits == (block(new_start=1, new_end=1),)
    assert (modified.old.path, modified.new.path) == ("a/literal", "b/literal")
    assert result.hunks[0][0].old_start == 1 and result.hunks[0][0].old_count == 0
    mode = evidence(
        b"diff --git /dev/null other\nold mode 100644\nnew mode 100755\n",
        paths="literal",
    )
    assert mode.facts.sections[0].old.path == "/dev/null"
    assert mode.facts.sections[0].old.present
    move = evidence(
        b"diff --git /dev/null other\nrename from /dev/null\nrename to other\n",
        paths="literal",
    )
    assert move.facts.sections[0].old.path == "/dev/null"


def test_evidence_binary_absence_and_literal_name():
    raw = (
        b"diff --git a/pic b/pic and notes\n"
        b"Binary files /dev/null and b/pic and notes differ\n"
        b'diff --git "/dev/null" other\nBinary files "/dev/null" and other differ\n'
    )
    result = evidence(raw, paths="literal")
    added, changed = result.facts.sections
    assert (added.kind, added.old.present, added.new.path) == (
        "add",
        False,
        "b/pic and notes",
    )
    assert (
        changed.kind == "modify"
        and changed.old.present
        and changed.old.path == "/dev/null"
    )
    assert all(
        record.binary and record.coordinate_status == "unavailable"
        for record in (added, changed)
    )
    assert result.facts.extraction_complete and result.facts.omissions == 0


GIT_BINARY_PATCH = (
    b"diff --git a/old.bin b/new.bin\n"
    b"index f82ef2be0a9ab0bae54e0aa0268635d2ecf91335..3bd6b44a5799df015a5d2d566da695efe1633943 100644\n"
    b"GIT binary patch\n"
    b"literal 81\n"
    b"zcmWIW_w)7f_VV;_cXM@dc5-yEx3jgewz9M^H#0RcHZnBO*VEO}*3#5aS5s9{R#H@u\n"
    b"kmy?x|mXeeZ7ZVi`77`TT=i}w!=HldFXJchyW@2Oj0JKjGsQ>@~\n\n"
    b"literal 80\n"
    b"zcmZQzWMXDvWn<^y<l^Sx<>MC+6cQE@6%&_`l#-T_m6KOcR8m$^Ra4i{)Y8_`)zddH\n"
    b"jG%_|ZH8Z!cw6eCbwX=6{baHlab#wRd^z!!c_45Y+O{WZ5\n\n"
)


def test_evidence_bounds_binary_patch_between_text_neighbors():
    before, after = patch("before").encode(), patch("after").encode()
    result = evidence(before + GIT_BINARY_PATCH + after, paths="git")
    assert [result.section_bytes(section) for section in result.facts.sections] == [
        before,
        GIT_BINARY_PATCH,
        after,
    ]
    binary = result.facts.sections[1]
    assert binary.binary and binary.reason == "binary"
    assert result.facts.complete


@pytest.mark.parametrize(
    "ending",
    [b"trailer\n\n", b"F00000\n\n", b"A0000:\n\n", b"", b"\nliteral 1\nA00000\n\n"],
)
def test_evidence_rejects_malformed_binary_record_or_framing(ending):
    raw = GIT_BINARY_PATCH[:-1] + ending
    assert extract_comparison(raw).sections[0].binary
    with pytest.raises(ValueError, match="Git binary patch"):
        evidence(raw, paths="git")


@pytest.mark.parametrize(
    "declared,algorithm,reason",
    [
        ("sha1", "sha1", None),
        ("unknown", "unknown", "unknown_git_object_format"),
        ("sha256", "unknown", "abbreviated_git_object_label"),
    ],
)
def test_evidence_sha1_empty_requires_declaration(declared, algorithm, reason):
    empty = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    raw = (
        f"diff --git a/f b/f\nnew file mode 100644\nindex {'0' * 40}..{empty}\n"
    ).encode()
    result = evidence(raw, paths="git", git_object_format=declared)
    (record,) = result.facts.sections
    assert record.old_label is not None and record.new_label is not None
    assert record.old_label.status == "absent"
    assert (record.new_label.algorithm or "unknown") == algorithm
    assert record.new_label.reason == reason
    assert record.new_label.raw == empty
    if reason:
        assert (
            record.kind == "unsupported" and record.reason == "unconfirmed_empty_file"
        )
        assert record.change_kind == "add"
    else:
        assert record.kind == "add" and record.edits == ()
    assert extract_comparison(raw).sections[0].kind == "add"


def test_evidence_sha256_empty_and_unavailable_object_formats():
    empty = "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"
    head = "diff --git a/f b/f\ndeleted file mode 100644\n"
    raw = (head + f"index {empty}..{'0' * 64}\n").encode()
    (inferred,) = evidence(raw, paths="git").facts.sections
    (conflict,) = evidence(raw, paths="git", git_object_format="sha1").facts.sections
    (partial,) = evidence(
        (head + f"index {empty}..0000000\n").encode(), paths="git"
    ).facts.sections
    assert inferred.kind == "delete" and inferred.edits == ()
    assert inferred.old_label and inferred.old_label.algorithm == "sha256"
    assert conflict.reason == partial.reason == "unconfirmed_empty_file"
    assert (
        conflict.old_label and conflict.old_label.reason == "git_object_format_conflict"
    )
    assert partial.old_label and partial.old_label.status == "full"
    assert partial.new_label and partial.new_label.algorithm is None
    gitlink = evidence(
        (
            f"diff --git a/lib b/lib\nindex {empty}..{'1' * 64} 160000\n"
            "--- a/lib\n+++ b/lib\n@@ -1 +1 @@\n-old\n+new\n"
        ).encode(),
        paths="git",
    ).facts.sections[0]
    assert gitlink.old_label and gitlink.old_label.reason == "non_blob_git_object"
    assert gitlink.reason == "unsupported_gitlink"


@pytest.mark.parametrize(
    "bad",
    [
        b"diff --git a/x b/x\nnew file mode 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n+b\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n+b\n+extra\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n same\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n",
        b"diff --git a/x b/x\nold mode 100644\nnew mode 100755\nindex old..new\n",
        b"diff --git a/x b/y\nrename from x\nrename to y\nsimilarity index 80%\n",
        b"diff --git a/x b/x\n--- /dev/null\n+++ b/x\n@@ -0,0 +2 @@\n+new\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n@@ -1 +1 @@\n-c\n+d\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n--- y\n+++ z\n",
    ],
)
def test_evidence_rejects_structural_contradictions_between_neighbors(bad):
    with pytest.raises(ValueError):
        evidence(patch("one").encode() + bad + patch("three").encode(), paths="git")


def test_evidence_rejects_nonphysical_ambiguous_and_nonempty_without_sections():
    assert evidence(b"").facts.complete and not evidence(b"").facts.sections
    for raw in (b"\n", b"\xef\xbb\xbf", b"arbitrary input\n", b"commit abc\n"):
        with pytest.raises(ValueError):
            evidence(raw)
    with pytest.raises(ValueError, match="physical LF"):
        evidence(patch("x").replace("\n", "\\n").encode(), encoding="unicode_escape")
    with pytest.raises(ValueError, match="UTF-7"):
        evidence(b"", encoding="utf_7")
