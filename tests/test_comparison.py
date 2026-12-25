import hashlib
from pathlib import Path

import pytest

from src.comparison import (
    ASCII_SUPERSET_CODECS,
    SUPPORTED_CODECS,
    TRANSPORT_CODECS,
    ByteRange,
    EditBlock,
    EvidenceSettings,
    LineRange,
    event_content_span,
    extract_evidence,
    replay_evidence,
    resolve_content_codec,
)

DATA = Path(__file__).parent / "test_data"


def patch(name, body="@@ -1 +1 @@\n-old\n+new\n"):
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{body}"


def evidence(raw, **settings):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return extract_evidence(raw, **settings)


def extract(text, **settings):
    settings.setdefault("paths", "git")
    return evidence(text, **settings).facts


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
    assert facts.parser_compatibility == 3
    assert facts.omissions == 0
    assert [(s.id, s.kind, s.old.path, s.new.path) for s in facts.sections] == [
        (1, "rename", "old.py", "new.py"),
        (2, "modify", "new.py", "new.py"),
        (3, "modify", "New.py", "New.py"),
        (4, "modify", " [ab]* b/x ", " [ab]* b/x "),
    ]
    assert facts.sections[0].edits == (block(11, 11, 11, 11), block(13, 13))
    assert facts.sections[0].old_mode == facts.sections[0].new_mode == "100644"


def test_quoted_names_and_git_show_preamble():
    facts = extract(
        "commit abc\nAuthor: Example <a@example.org>\nDate: today\n\n    message\n\n"
        'diff --git "a/fil\\303\\251\\t\\"\\\\" "b/fil\\303\\251\\t\\"\\\\"\n'
        '--- "a/fil\\303\\251\\t\\"\\\\"\n+++ "b/fil\\303\\251\\t\\"\\\\"\n'
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    assert facts.sections[0].old.path == facts.sections[0].new.path == 'filé\t"\\'
    assert [gap.kind for gap in facts.gaps] == ["preamble"]


def test_plain_unified_pairs_and_timestamps():
    facts = extract(
        "--- original path\t2024-02-01\n+++ new path\t2024-02-02\n"
        "@@ -2 +4 @@\n-old\n+new\n"
        "--- /dev/null\n+++ a/second\n@@ -0,0 +1 @@\n+added\n"
    )
    first, second = facts.sections
    assert (first.old.path, first.new.path, first.edits) == (
        "original path",
        "new path",
        (block(2, 2, 4, 4),),
    )
    assert (second.kind, second.old.path, second.new.path, second.edits) == (
        "add",
        None,
        "a/second",
        (block(new_start=1, new_end=1),),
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
    facts = extract(text, git_object_format="sha1")
    sections = facts.sections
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
    assert [s.edits for s in sections[:5]] == [()] * 5
    assert (sections[0].old_mode, sections[0].new_mode) == ("100644", "100755")
    assert (sections[1].old.path, sections[1].old_mode, sections[1].new.path) == (
        None,
        None,
        "empty",
    )
    assert (sections[2].new.path, sections[2].new_mode, sections[2].old.path) == (
        None,
        None,
        "gone",
    )
    assert (sections[3].old.path, sections[3].new.path) == ("orig", "target")
    for section in sections[5:7]:
        assert section.binary and section.coordinate_status == "unavailable"
        assert section.reason == "binary" and section.edits is None
        assert not section.unsupported
    assert sections[7].edits == (block(new_start=1, new_end=1),)
    assert sections[8].edits == (block(1, 1),)
    assert sections[9].edits == sections[10].edits == (block(1, 1, 1, 1),)
    assert facts.omissions == 0 and facts.complete


@pytest.mark.parametrize(
    "metadata,expected_kind",
    [
        ("new file mode 100644\nindex 000..aaa\n", "add"),
        ("deleted file mode 100755\nindex aaa..000\n", "delete"),
        ("new file mode 100644\n", "add"),
        ("deleted file mode 100755\n", "delete"),
        ("deleted file mode 100644\nindex e69de29..0000000\n", "delete"),
        (
            f"new file mode 100644\nindex {'0' * 40}..3be1f41f05ae639a9d8b07acdf4489c52594bbed\n",
            "add",
        ),
    ],
)
def test_bodyless_add_delete_needs_evidence_of_empty_file(metadata, expected_kind):
    facts = extract("diff --git a/x b/x\n" + metadata, git_object_format="sha1")
    (record,) = facts.sections
    assert facts.omissions == 1 and record.kind == expected_kind
    assert record.unsupported
    assert record.coordinate_status == "unavailable" and record.edits is None
    assert record.reason == "unconfirmed_empty_file"


def test_empty_file_in_sha256_repository():
    empty_blob = "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"
    facts = extract(
        "diff --git a/gone b/gone\ndeleted file mode 100644\n"
        f"index {empty_blob}..{'0' * 64}\n"
    )
    (gone,) = facts.sections
    assert gone.kind == "delete" and gone.edits == () and facts.omissions == 0


def test_unsupported_section_between_valid_sections():
    facts = extract(
        patch("one")
        + "diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        "@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n" + patch("three")
    )
    assert facts.omissions == 1 and not facts.complete
    one, two, three = facts.sections
    assert (one.id, three.id, one.edits, three.edits) == (
        1,
        3,
        (block(1, 1, 1, 1),),
        (block(1, 1, 1, 1),),
    )
    assert (two.id, two.kind, two.old.path, two.new.path) == (
        2,
        "modify",
        "lib",
        "lib",
    )
    assert two.old_mode == two.new_mode == "160000"
    assert (
        two.coordinate_status == "unavailable"
        and two.reason == "unsupported_gitlink"
        and two.unsupported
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
        " mid\n---c\n+++d\n-e\n+f\n+more\n"
        "@@ -40 +50 @@ second\n-g\n\\ No newline at end of file\n+h",
    )
    split_path = tmp_path / "split.diff"
    split_path.write_bytes(split.encode())
    assert DiffChunkTools().load_diff(str(split_path), max_chunk_lines=8)["chunks"] > 1
    facts = extract_evidence(split_path.read_bytes(), paths="git").facts
    assert (facts.sections[0].old.path, facts.sections[0].new.path) == (
        "file.txt",
        "file.txt",
    )
    assert facts.sections[0].edits == (block(new_start=1, new_end=12),)
    expected = (block(11, 11, 21, 21), block(13, 14, 23, 25), block(40, 40, 50, 50))
    path = tmp_path / "mixed.diff"
    path.write_bytes(mixed.encode())
    for budget in (80, 12000):
        tools = DiffChunkTools()
        tools.load_diff(str(path), max_chunk_lines=8, max_chunk_bytes=budget)
        assert (
            extract_evidence(path.read_bytes(), paths="git").facts.sections[0].edits
            == expected
        )
    tools.load_diff(str(path), include_patterns="*.md")
    assert tools.list_chunks(str(path))["empty"]
    assert (
        extract_evidence(path.read_bytes(), paths="git").facts.sections[0].edits
        == expected
    )
    assert extract(patch("f", "@@ -3 +2,0 @@\n-x\n")).sections[0].edits == (
        block(3, 3),
    )


def test_react_deletion_oracle():
    section = extract_evidence(
        (DATA / "react_18.0_to_18.3.diff").read_bytes(), paths="git"
    ).facts.sections[1]
    assert (section.id, section.kind, section.old.path, section.new.path) == (
        2,
        "delete",
        ".github/ISSUE_TEMPLATE/react_18.md",
        None,
    )
    assert section.edits == (block(1, 11),)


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
    assert facts.sections[0].edits == (
        block(new_start=1, new_end=1),
        block(new_start=2, new_end=2),
    )
    assert facts.sections[1].edits == (block(1, 1), block(2, 2))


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
    assert text.kind == "copy" and text.edits == (block(5, 5, 7, 7),)
    assert facts.omissions == 0


@pytest.mark.parametrize(
    "encoding",
    [
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-be",
        "utf-32",
        "utf-32-be",
        "ascii",
        "latin-1",
    ],
)
def test_evidence_physical_byte_coverage_and_deterministic_codecs(encoding):
    name = "file.txt" if encoding in ("ascii", "latin-1") else "filé.txt"
    first = patch(name, "@@ -1 +1 @@\n-old\fword\n+new\rword\n")
    second = patch(name, "@@ -1 +1 @@\n-x\n+y")
    raw = (first + second).encode(encoding)
    result = evidence(raw, encoding=encoding, paths="git")
    first_record, second_record = result.facts.sections
    codec = result.facts.settings.encoding
    assert result.section_bytes(first_record) == first.encode(codec)
    assert result.section_bytes(second_record) == second.encode(codec)
    assert first_record.span.end == second_record.span.start
    assert second_record.span.end == len(raw)
    assert first_record.old.path == second_record.new.path == name
    assert (
        first_record.text_decodability == second_record.text_decodability == "decodable"
    )
    assert first_record.id == 1 and second_record.id == 2
    prefix = raw[: first_record.span.start]
    assert [
        (gap.kind, raw[gap.span.start : gap.span.end]) for gap in result.facts.gaps
    ] == ([("bom", prefix)] if prefix else [])
    final = result.hunks[1][0].events[-1]
    assert final.terminator == "none" and result.source_bytes(final) is None
    if encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-32", "ascii"):
        automatic = evidence(raw, paths="git")
        assert automatic.facts.sections == result.facts.sections
        assert automatic.facts.settings.decoding_policy == "auto"
        assert automatic.facts.settings.encoding == (
            "utf-8" if encoding == "ascii" else codec
        )
    assert replay_evidence(raw, result.facts.settings).facts == result.facts


def test_latin1_fixture_bom_fixture_and_unsupported_codecs():
    latin = extract_evidence(
        (DATA / "minimal_latin1.diff").read_bytes(), encoding="latin-1", paths="git"
    ).facts
    assert latin.sections[0].old.status == latin.sections[0].new.status == "unresolved"
    assert (
        latin.sections[0].old.reason
        == latin.sections[0].new.reason
        == "undecodable_path"
    )
    assert latin.sections[0].old.labels[0].raw == r"a/fil\xe9.txt"
    assert latin.sections[0].old.labels[0].decoded is None
    assert latin.sections[0].edits == (block(2, 2, 2, 2),)
    assert latin.sections[0].text_decodability == "decodable"
    assert latin.settings == EvidenceSettings("iso8859-1", "explicit", "git", "unknown")
    bom = extract_evidence((DATA / "minimal_bom.diff").read_bytes(), paths="git").facts
    assert bom.sections[0].edits == (block(2, 2, 2, 2),)
    assert bom.gaps[0].kind == "bom" and bom.gaps[0].span == ByteRange(0, 3)

    assert extract_evidence(b"").facts.sections == ()
    assert extract_evidence(b"").facts.complete

    with pytest.raises(ValueError, match="UTF-7"):
        evidence(b"", encoding="utf_7")
    for unsupported in (
        "iso2022_jp",
        "hz",
        "cp037",
        "cp500",
        "unicode_escape",
        "raw_unicode_escape",
        "hex",
    ):
        with pytest.raises(ValueError, match="Unsupported patch encoding"):
            evidence(patch("x").encode("utf-8"), encoding=unsupported)
    # Invalid UTF-8 hunk body succeeds under auto as undecodable while failing explicit utf-8.
    bad_utf8 = patch("bad", "@@ -1 +1 @@\n-\xff\n+new\n").encode("latin-1")
    auto_bad = evidence(bad_utf8, encoding="auto", paths="git")
    assert auto_bad.facts.sections[0].coordinate_status == "available"
    assert auto_bad.facts.sections[0].text_decodability == "undecodable"
    assert auto_bad.facts.sections[0].edits == (block(1, 1, 1, 1),)
    with pytest.raises(ValueError, match="Cannot decode patch"):
        evidence(bad_utf8, encoding="utf-8", paths="git")
    # Replay refuses mismatched auto codec.
    with pytest.raises(ValueError, match="Recorded auto encoding"):
        replay_evidence(
            patch("x").encode("utf-8"),
            EvidenceSettings("utf-16-le", "auto", "git", "unknown"),
        )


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
    assert result.facts.parser_compatibility == 3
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
    assert result.facts.unresolved_sides == (2 if paths == "unknown" else 0)
    assert result.facts.complete == (paths != "unknown")
    assert not result.facts.gaps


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


def test_evidence_exclusions_gaps_and_neighbors():
    good = patch("same").encode()
    quote = (
        b'diff --git "a/na\\377" "b/na\\377"\n'
        b'--- "a/na\\377"\n+++ "b/na\\377"\n@@ -1 +1 @@\n-old\n+new\n'
    )
    gitlink = (
        b"diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        b"@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
    )
    unconfirmed = b"diff --git a/empty b/empty\nnew file mode 100644\nindex 000..aaa\n"
    preamble = b"commit abc\nAuthor: Diffchunk\n\n    message\n\n"
    signature = b"-- \n2.46.0.windows.1\n\n"
    raw = preamble + good + unconfirmed + b"\n" + quote + gitlink + good + signature
    result = evidence(raw, encoding="utf-8", paths="git")
    sections = result.facts.sections
    assert [record.id for record in sections] == list(range(1, 6))
    assert [result.section_bytes(record) for record in sections] == [
        good,
        unconfirmed,
        quote,
        gitlink,
        good,
    ]
    assert [
        (gap.kind, raw[gap.span.start : gap.span.end]) for gap in result.facts.gaps
    ] == [("preamble", preamble), ("unassigned", b"\n"), ("signature", signature)]
    assert result.facts.omissions == 2
    assert result.facts.unresolved_sides == 2
    assert result.facts.unassigned_gaps == 1
    assert not result.facts.complete
    assert sections[1].kind == "add" and sections[1].reason == "unconfirmed_empty_file"
    assert sections[1].coordinate_status == "unavailable" and sections[1].unsupported
    assert sections[2].old.status == "unresolved" and sections[2].old.present
    assert sections[2].old.reason == "undecodable_path"
    assert sections[2].old.labels[0].raw == r'"a/na\377"'
    assert sections[2].edits == (block(1, 1, 1, 1),)
    assert result.source_bytes(result.hunks[2][0].events[0]) == b"old\n"
    assert sections[3].kind == "modify" and sections[3].reason == "unsupported_gitlink"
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
    assert result.facts.omissions == 0 and result.facts.unresolved_sides == 2
    assert not result.facts.complete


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
    assert result.facts.omissions == 0 and result.facts.complete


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
    assert record.kind == "add"
    if reason:
        assert record.reason == "unconfirmed_empty_file"
        assert record.coordinate_status == "unavailable"
        assert record.unsupported and record.edits is None
    else:
        assert record.reason is None
        assert record.coordinate_status == "available"
        assert not record.unsupported and record.edits == ()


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
        b"diff --git a/x b/x\n",
        b"diff --git a/x b/x\nnew file mode 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
        b"diff --cc a/x\n@@@ -1 -1 +1 @@@\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n+b\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n+b\n+extra\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +0,0 @@\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n same\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0 +1 @@\n-a\n+b\n",
        b"diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/x\n@@ -5,0 +1 @@\n+b\n",
        b"diff --git a/x b/x\nold mode 100644\nnew mode 100755\nindex old..new 100644\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n",
        b"diff --git a/x b/x\nold mode 100644\nnew mode 100755\nindex old..new\n",
        b"diff --git a/x b/y\nrename from x\nrename to y\nsimilarity index 80%\n",
        b"diff --git a/x b/x\n--- /dev/null\n+++ b/x\n@@ -0,0 +2 @@\n+new\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n@@ -1 +1 @@\n-c\n+d\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n--- y\n+++ z\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n\\ No newline at end of file\n-a\n+b\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n\\ No newline at end of file\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n\\ malformed\n+b\n",
    ],
)
def test_evidence_rejects_structural_contradictions_between_neighbors(bad):
    with pytest.raises(ValueError):
        evidence(patch("one").encode() + bad + patch("three").encode(), paths="git")


def test_evidence_rejects_nonempty_without_sections():
    assert evidence(b"").facts.complete and not evidence(b"").facts.sections
    for raw in (
        b"\n",
        b"\xef\xbb\xbf",
        b"arbitrary input\n",
        b"commit abc\n",
        b"--- one\n",
    ):
        with pytest.raises(ValueError):
            evidence(raw)


def test_mixed_encoding_fixture_byte_first_extraction():
    fixture_dir = DATA / "mixed_encoding"
    raw = (fixture_dir / "mixed.patch").read_bytes()
    assert len(raw) == 542
    result = extract_evidence(raw, paths="literal", git_object_format="sha1")
    facts = result.facts
    assert facts.parser_compatibility == 3
    assert facts.settings == EvidenceSettings("utf-8", "auto", "literal", "sha1")
    assert facts.complete is True
    assert facts.omissions == 0
    assert facts.unresolved_sides == 0
    assert not facts.gaps

    sections = facts.sections
    assert [s.id for s in sections] == [1, 2, 3]
    assert [s.kind for s in sections] == ["modify", "modify", "modify"]
    assert [(s.old.path, s.new.path) for s in sections] == [
        ("old/a.txt", "new/a.txt"),
        ("old/b.txt", "new/b.txt"),
        ("old/c.txt", "new/c.txt"),
    ]
    assert [s.text_decodability for s in sections] == [
        "decodable",
        "undecodable",
        "undecodable",
    ]
    assert all(
        s.coordinate_status == "available" and s.edits == (block(1, 1, 1, 1),)
        for s in sections
    )
    assert sections[0].span.start == 0
    assert sections[0].span.end == sections[1].span.start
    assert sections[1].span.end == sections[2].span.start
    assert sections[2].span.end == len(raw)
    for sec in sections:
        assert sec.sha256 == hashlib.sha256(result.section_bytes(sec)).hexdigest()

    expected_new_bytes = [
        (fixture_dir / "new" / name).read_bytes()
        for name in ("a.txt", "b.txt", "c.txt")
    ]
    for idx, expected_new in enumerate(expected_new_bytes):
        events = result.hunks[idx][0].events
        assert [result.source_bytes(ev) for ev in events] == [b"old\n", expected_new]

    assert replay_evidence(raw, facts.settings).facts == facts


def test_non_utf8_hunk_bodies_trailers_and_misleading_payloads():
    before = patch("before.txt").encode("utf-8")
    middle = (
        b"diff --git a/mid.txt b/mid.txt\n"
        b"--- a/mid.txt\n+++ b/mid.txt\n"
        b"@@ -1,4 +1,5 @@ def \x93func_\x80():\n"
        b" ctx_\x93\x94\n"
        b"-\x93old\x80\n"
        b"+\x95\\shift_jis_trail\n"
        b"+diff --git a/fake b/fake\n"
        b" @@ -1 +1 @@\n"
        b"-old2\n"
        b"+--- a/fake\n"
    )
    after = patch("after.txt").encode("utf-8")
    raw = before + middle + after
    result = extract_evidence(raw, paths="git")
    s1, s2, s3 = result.facts.sections
    assert [s.id for s in (s1, s2, s3)] == [1, 2, 3]
    assert [s.text_decodability for s in (s1, s2, s3)] == [
        "decodable",
        "undecodable",
        "decodable",
    ]
    assert result.section_bytes(s1) == before
    assert result.section_bytes(s2) == middle
    assert result.section_bytes(s3) == after
    assert s2.edits == (block(2, 2, 2, 3), block(4, 4, 5, 5))
    assert [result.source_bytes(ev) for ev in result.hunks[1][0].events] == [
        b"ctx_\x93\x94\n",
        b"\x93old\x80\n",
        b"\x95\\shift_jis_trail\n",
        b"diff --git a/fake b/fake\n",
        b"@@ -1 +1 @@\n",
        b"old2\n",
        b"--- a/fake\n",
    ]

    # Pure UTF-8 hunk body with non-UTF-8 @@ function-context trailer stays decodable.
    trailer_only = (
        b"diff --git a/ctx.py b/ctx.py\n"
        b"--- a/ctx.py\n+++ b/ctx.py\n"
        b"@@ -1 +1 @@ fn_\x93\x80\n"
        b"-old\n+new\n"
    )
    res_trailer = extract_evidence(trailer_only, paths="git")
    assert res_trailer.facts.sections[0].text_decodability == "decodable"

    # Truncated trailing UTF-8 multibyte sequence at line end is undecodable.
    truncated_utf8 = (
        b"diff --git a/t.txt b/t.txt\n"
        b"--- a/t.txt\n+++ b/t.txt\n"
        b"@@ -1 +1 @@\n-old\n+abc\xc3\n"
    )
    assert (
        extract_evidence(truncated_utf8, paths="git")
        .facts.sections[0]
        .text_decodability
        == "undecodable"
    )

    # Non-UTF-8 bytes in git show preamble and marker timestamps are tolerated under auto.
    preamble_raw = (
        b"commit abcdef\nAuthor: Ren\xe9 <r@example.org>\n\n    caf\xe9\n\n"
        b"--- a/plain.txt\t2026-\x93\n+++ b/plain.txt\t2026-\x94\n"
        b"@@ -1 +1 @@\n-old\n+new\n"
    )
    res_pre = extract_evidence(preamble_raw, paths="literal")
    assert res_pre.facts.gaps[0].kind == "preamble"
    assert res_pre.facts.sections[0].text_decodability == "decodable"
    with pytest.raises(ValueError, match="Cannot decode patch"):
        extract_evidence(preamble_raw, encoding="utf-8", paths="literal")


@pytest.mark.parametrize(
    "bad",
    [
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n\x93bad\n+new\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n\n+new\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1 @@\n-a\n",
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n+extra\n",
        b'diff --git "a/bad\\999" "b/bad\\999"\n--- "a/bad\\999"\n+++ "b/bad\\999"\n@@ -1 +1 @@\n-a\n+b\n',
        b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@junk\n-a\n+b\n",
        b"diff --git a/x b/x\nindex \xff\xff..1234567 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
    ],
)
def test_byte_first_structural_fail_closed_controls(bad):
    with pytest.raises(ValueError):
        extract_evidence(bad, paths="git")


def test_curated_codec_registry_and_resolve_content_codec():
    import codecs

    assert len(ASCII_SUPERSET_CODECS) == 35
    assert len(TRANSPORT_CODECS) == 4
    assert len(SUPPORTED_CODECS) == 39
    assert set(SUPPORTED_CODECS) == set(ASCII_SUPERSET_CODECS) | set(TRANSPORT_CODECS)
    for name in SUPPORTED_CODECS:
        assert codecs.lookup(name).name == name

    assert resolve_content_codec("utf8") == "utf-8"
    assert resolve_content_codec("utf-8-sig") == "utf-8"
    assert resolve_content_codec("latin-1") == "iso8859-1"
    assert resolve_content_codec("windows-1252") == "cp1252"
    assert resolve_content_codec("shift-jis") == "shift_jis"
    assert resolve_content_codec("koi8_r") == "koi8-r"

    with pytest.raises(ValueError, match="UTF-7"):
        resolve_content_codec("utf-7")
    for bad in ("", "   ", "utf-8\x00", "no_such_codec_xyz"):
        with pytest.raises(ValueError, match="Unknown content encoding"):
            resolve_content_codec(bad)
    for rejected in (
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "utf-32",
        "utf-32-le",
        "utf-32-be",
        "iso2022_jp",
        "hz",
        "cp037",
        "cp500",
        "unicode_escape",
        "raw_unicode_escape",
        "hex",
    ):
        with pytest.raises(ValueError, match="Unsupported content encoding"):
            resolve_content_codec(rejected)
    with pytest.raises(ValueError, match="Cannot decode patch"):
        extract_evidence(b"", encoding="   ")
    with pytest.raises(ValueError, match="Cannot decode patch"):
        extract_evidence(b"", encoding="utf-8\x00")


@pytest.mark.parametrize(
    "codec,sample",
    [
        ("cp1252", "“price €”"),
        ("shift_jis", "日本語表能"),
        ("cp932", "日本語表能"),
        ("euc_jp", "日本語"),
        ("euc_kr", "한국어"),
        ("gbk", "中文测试"),
        ("gb18030", "中文测试"),
        ("big5", "繁體中文"),
        ("koi8-r", "Привет"),
        ("iso8859-15", "café €"),
        ("utf-8", "café 日本語"),
        ("utf-8-sig", "café"),
        ("utf-16-le", "café"),
        ("utf-16-be", "café"),
        ("utf-32-le", "café"),
        ("utf-32-be", "café"),
    ],
)
def test_curated_codecs_explicit_extraction_and_source_boundaries(codec, sample):
    text = (
        "diff --git a/doc.txt b/doc.txt\n"
        "--- a/doc.txt\n+++ b/doc.txt\n"
        f"@@ -1,2 +1,3 @@\n keep\r\n-old\r\n\\ No newline at end of file\n+{sample}\n+tail"
    )
    raw = text.encode(codec)
    result = extract_evidence(raw, encoding=codec, paths="git")
    (sec,) = result.facts.sections
    canonical_codec = result.facts.settings.encoding
    assert sec.text_decodability == "decodable"
    assert sec.edits == (block(2, 2, 2, 3),)
    ctx_ev, remove_ev, add_ev, tail_ev = result.hunks[0][0].events
    width = SUPPORTED_CODECS[canonical_codec][0]
    for ev, expected_text in [
        (ctx_ev, "keep"),
        (remove_ev, "old\r"),
        (add_ev, sample),
        (tail_ev, "tail"),
    ]:
        span = event_content_span(ev, width)
        assert raw[span.start : span.end].decode(canonical_codec) == expected_text
    if canonical_codec in ASCII_SUPERSET_CODECS:
        assert result.source_bytes(ctx_ev) == b"keep\r\n"
        assert result.source_bytes(remove_ev) == b"old\r"
        assert result.source_bytes(add_ev) == (sample + "\n").encode(canonical_codec)
        assert result.source_bytes(tail_ev) is None
        assert tail_ev.source_reason == "missing_body_lf"
    else:
        for ev in (ctx_ev, remove_ev, add_ev, tail_ev):
            assert result.source_bytes(ev) is None
        assert remove_ev.source_reason == "unproven_source_encoding"
        assert add_ev.source_reason == "unproven_source_encoding"
    assert replay_evidence(raw, result.facts.settings).facts == result.facts


def test_raw_path_octets_no_latin1_double_encoding():
    utf8_path_patch = (
        "diff --git a/café.txt b/café.txt\n"
        "--- a/café.txt\n+++ b/café.txt\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    ).encode()
    for enc in ("auto", "latin-1", "cp1252"):
        res = extract_evidence(utf8_path_patch, encoding=enc, paths="git")
        (sec,) = res.facts.sections
        assert sec.old.status == sec.new.status == "resolved"
        assert sec.old.path == sec.new.path == "café.txt"
        assert sec.old.labels[0].raw == "a/café.txt"

    raw_non_utf8_path = (
        b"diff --git a/fil\xe9.txt b/fil\xe9.txt\n"
        b"--- a/fil\xe9.txt\n+++ b/fil\xe9.txt\n"
        b"@@ -1 +1 @@\n-old\n+new\n"
    )
    for enc in ("auto", "latin-1"):
        res = extract_evidence(raw_non_utf8_path, encoding=enc, paths="git")
        (sec,) = res.facts.sections
        assert sec.old.status == sec.new.status == "unresolved"
        assert sec.old.reason == sec.new.reason == "undecodable_path"
        assert sec.old.labels[0].raw == r"a/fil\xe9.txt"
        assert sec.old.labels[0].decoded is None
        assert sec.edits == (block(1, 1, 1, 1),)


def test_text_decodability_not_applicable_sections():
    empty_blob = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    raw = (
        b"diff --git a/mode b/mode\nold mode 100644\nnew mode 100755\n"
        + f"diff --git a/empty b/empty\nnew file mode 100644\nindex {'0' * 40}..{empty_blob}\n".encode()
        + f"diff --git a/gone b/gone\ndeleted file mode 100644\nindex {empty_blob}..{'0' * 40}\n".encode()
        + b"diff --git a/r1 b/r2\nsimilarity index 100%\nrename from r1\nrename to r2\n"
        + b"diff --git a/c1 b/c2\nsimilarity index 100%\ncopy from c1\ncopy to c2\n"
        + b"diff --git a/u b/u\nnew file mode 100644\nindex 0000000..aaaaaaa\n"
        + b"diff --git a/pic b/pic\nBinary files a/pic and b/pic differ\n"
        + b"diff --git a/bl b/bl\nnew file mode 100644\nGIT binary patch\nliteral 1\nA00000\n\n"
        + b"diff --git a/sub b/sub\nindex 111..222 160000\n--- a/sub\n+++ b/sub\n"
        + b"@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
    )
    for enc in ("auto", "utf-8"):
        facts = extract_evidence(
            raw, encoding=enc, paths="git", git_object_format="sha1"
        ).facts
        assert len(facts.sections) == 9
        assert all(s.text_decodability == "not_applicable" for s in facts.sections)
