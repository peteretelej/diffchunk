"""Exact patch lookup and its complete-output byte budget."""

import base64
import hashlib
import json
from pathlib import Path

import pytest

from src.cli import main
from src.lookup import normalize_selection

DATA = Path(__file__).resolve().parent / "test_data"


def section(name, hunk="@@ -1 +1 @@\n-old\n+new\n"):
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{hunk}"


@pytest.fixture
def run(capsysbinary):
    def invoke(patch, *flags, error=None):
        status = main(["lookup", "--patch", str(patch), *flags])
        output = capsysbinary.readouterr()
        if error:
            assert status == 1 and not output.out
            assert error.encode() in output.err
            return None
        assert status == 0 and not output.err, output.err
        assert output.out.endswith(b"\n")
        envelope = json.loads(output.out)
        assert envelope["response_version"] == 1 and envelope["operation"] == "lookup"
        return envelope["result"], output.out

    return invoke


@pytest.fixture
def aliases(tmp_path):
    patch = tmp_path / "aliases.diff"
    patch.write_bytes(
        (
            "diff --git a/old name b/new name\nrename from old name\nrename to new name\n"
            "--- a/old name\n+++ b/new name\n@@ -11 +21 @@\n-old\n+new\n"
            + section("new name")
            + section("New Name")
            + section("literal[?]*")
            + section(" leading ")
        ).encode()
    )
    return patch


def test_exact_aliases_and_inventory(aliases, run):
    inventory, _ = run(aliases, "--inventory")
    assert [record["id"] for record in inventory["sections"]] == [1, 2, 3, 4, 5]
    assert all("edits" not in record for record in inventory["sections"])
    result, _ = run(
        aliases,
        "--path",
        "new name",
        "--path",
        "old name",
        "--path",
        "new name",
        "--path",
        "literal[?]*",
        "--path",
        " leading ",
        "--path",
        "NEW NAME",
        "--path",
        "NEW NAME",
        "--path",
        "*",
        "--section-id",
        "1",
        "--section-id",
        "1",
        "--section-id",
        "15",
        "--section-id",
        "15",
    )
    assert [record["id"] for record in result["sections"]] == [1, 2, 4, 5]
    assert result["snapshot_id"] == inventory["snapshot_id"]
    assert result["missing_paths"] == ["NEW NAME", "*"]
    assert result["missing_section_ids"] == [15]
    assert result["totals"] == {
        "matched_sections": 4,
        "requested_paths": 6,
        "requested_section_ids": 2,
        "missing_paths": 2,
        "missing_section_ids": 1,
    }
    rename = result["sections"][0]
    assert (rename["old_path"], rename["new_path"]) == ("old name", "new name")
    assert rename["edits"] == [
        {
            "old": {"start_line": 11, "end_line": 11},
            "new": {"start_line": 21, "end_line": 21},
        }
    ]
    upper, _ = run(aliases, "--path", "New Name")
    assert [record["id"] for record in upper["sections"]] == [3]


def test_scope_omissions_and_binary(tmp_path, run):
    patch = tmp_path / "omitted.diff"
    patch.write_bytes(
        (
            section("one")
            + "diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
            "@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
            + section("three")
        ).encode()
    )
    inventory, _ = run(patch, "--inventory")
    assert [record["id"] for record in inventory["sections"]] == [1, 2, 3]
    assert inventory["scope"] == {"sections": 3, "omissions": 1, "complete": False}
    flags = (
        "--path",
        "lib",
        "--section-id",
        "2",
        "--path",
        "absent",
        "--path",
        "absent",
    )
    result, _ = run(patch, *flags)
    assert result["totals"]["matched_sections"] == 1
    assert result["sections"][0]["edits"] is None
    assert result["sections"][0]["reason"] == "unsupported_gitlink"
    assert result["missing_paths"] == ["absent"]
    assert result["omissions"] == [{"section_id": 2, "reason": "unsupported_gitlink"}]
    assert result["delivery_complete"] and not result["scope"]["complete"]
    patch.write_bytes(
        b"diff --git a/img b/img\nBinary files a/img and b/img differ\n"
        b"diff --git a/mode b/mode\nold mode 100644\nnew mode 100755\n"
        b"diff --git a/deleted b/deleted\ndeleted file mode 100644\n--- a/deleted\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )
    result, _ = run(
        patch, "--section-id", "1", "--section-id", "2", "--section-id", "3"
    )
    assert result["scope"]["complete"] and not result["omissions"]
    binary, mode, deleted = result["sections"]
    assert binary["binary"] and binary["edits"] is None and binary["reason"] == "binary"
    assert mode["coordinate_status"] == "available" and mode["edits"] == []
    assert deleted["new_path"] is None and deleted["edits"] == [
        {"old": {"start_line": 1, "end_line": 1}, "new": None}
    ]


def test_empty_and_invalid_selection(tmp_path, run):
    patch = tmp_path / "empty.diff"
    patch.write_bytes(b"")
    result, output = run(patch, "--inventory")
    assert result["scope"] == {"sections": 0, "omissions": 0, "complete": True}
    assert result["sections"] == [] and result["delivery_complete"]
    assert run(patch, "--inventory", "--max-bytes", str(len(output)))[1] == output
    run(patch, "--inventory", "--max-bytes", str(len(output) - 1), error="Byte budget")
    run(patch, "--inventory", "--max-bytes", "0", error="positive integer")
    run(patch, error="Select either")
    run(patch, "--inventory", "--path", "x", error="Select either")
    run(patch, "--section-id", "0", error="positive integers")
    run(patch, "--path", "", error="non-empty literal")
    with pytest.raises(ValueError, match="positive integers"):
        normalize_selection(False, [], [True])
    with pytest.raises(ValueError, match="positive integers"):
        normalize_selection(False, [], [1.0])


def test_identity_and_effective_settings(aliases, tmp_path, run):
    original, _ = run(aliases, "--inventory")
    same, _ = run(aliases, "--path", "old name")
    assert same["snapshot_id"] == original["snapshot_id"]
    assert original["patch_sha256"] == hashlib.sha256(aliases.read_bytes()).hexdigest()
    assert original["provenance"] == dict.fromkeys(
        ("repository", "old_revision", "new_revision", "comparison_settings")
    )
    packed = tmp_path / "relocated.diff"
    packed.write_bytes(aliases.read_bytes())
    assert run(packed, "--inventory")[0] == original
    for args in [
        ("--repository", "example"),
        ("--old-revision", "abc"),
        ("--new-revision", "def"),
        ("--comparison-settings", "{}"),
        ("--encoding", "utf8"),
    ]:
        result, _ = run(aliases, "--inventory", *args)
        assert result["snapshot_id"] != original["snapshot_id"]
        assert result["patch_sha256"] == original["patch_sha256"]
    first, _ = run(
        aliases,
        "--inventory",
        "--comparison-settings",
        '{"z":0,"x":{"a":null}}',
        "--encoding",
        "utf8",
    )
    second, _ = run(
        aliases,
        "--inventory",
        "--comparison-settings",
        '{"x":{"a":null},"z":0}',
        "--encoding",
        "utf-8",
    )
    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["settings"] == {"encoding": "utf-8", "decoding_policy": "explicit"}
    for invalid in (
        "[]",
        '{"x":{"a":1,"a":2}}',
        '{"x":NaN}',
        '{"x":1e999}',
        '{"x":1e-999}',
        '{"x":0.1234567890123456789}',
        '{"x":"\\ud800"}',
    ):
        run(
            aliases,
            "--inventory",
            "--comparison-settings",
            invalid,
            error="Invalid comparison settings",
        )
    packed.write_bytes(aliases.read_bytes().replace(b"\n", b"\r\n"))
    assert run(packed, "--inventory")[0]["snapshot_id"] != original["snapshot_id"]


@pytest.mark.parametrize("text", [False, True])
def test_exact_output_boundary(tmp_path, run, text):
    patch = tmp_path / "unicode.diff"
    patch.write_bytes(section("café").encode())
    flags = ("--path", "café", *(("--text",) if text else ()))
    result, raw = run(patch, *flags)
    assert result["delivery_complete"]
    assert len(raw.decode()) < len(raw)
    assert run(patch, *flags, "--max-bytes", str(len(raw)))[1] == raw
    run(patch, *flags, "--max-bytes", str(len(raw) - 1), error="Byte budget")


@pytest.mark.parametrize("text,count", [(False, 100), (True, 30)])
def test_complete_page_can_be_smaller_than_partial_page(tmp_path, run, text, count):
    patch = tmp_path / "empty.diff"
    patch.write_bytes(b"")
    flags = ["--text"] if text else []
    for number in range(1, count + 1):
        flags.extend(("--section-id", str(number)))
    complete, raw = run(patch, *flags)
    assert run(patch, *flags, "--max-bytes", str(len(raw)))[1] == raw

    flags.extend(("--max-bytes", str(len(raw) - 1)))
    first, _ = run(patch, *flags)
    assert not first["delivery_complete"]
    last, _ = run(patch, *flags, "--continuation", first["continuation"])
    assert last["delivery_complete"] and last["continuation"] is None
    assert (
        first["missing_section_ids"] + last["missing_section_ids"]
        == complete["missing_section_ids"]
    )


@pytest.mark.parametrize("text", [False, True])
@pytest.mark.parametrize("inventory", [False, True])
def test_reassemble_pages(tmp_path, run, text, inventory):
    patch = tmp_path / "large.diff"
    hunk = "".join(f"@@ -{i} +{i} @@\n-old\n+new\n" for i in range(1, 301))
    patch.write_bytes(
        (
            section("many-é", hunk)
            + "diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
            "@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
            + "".join(section(f"other-{i}") for i in range(12))
        ).encode()
    )
    if inventory:
        flags = ["--inventory"]
    else:
        flags = [
            "--path",
            "many-é",
            "--path",
            "lib",
            "--section-id",
            "2",
            "--section-id",
            "3",
        ]
        for index in range(40):
            flags.extend(
                ("--path", f"missing-é-{index}", "--section-id", str(100 + index))
            )
    if text:
        flags.append("--text")
    complete, _ = run(patch, *flags, "--max-bytes", "1000000")
    budget = 2800 if text else 1700
    page_flags = [*flags, "--max-bytes", str(budget)]
    page, raw = run(patch, *page_flags)
    assert not page["delivery_complete"] and len(raw) <= budget
    assert run(patch, *page_flags)[1] == raw
    assembled = []
    missing_paths, missing_ids, omissions = [], [], []
    tokens = set()
    while True:
        for record in page["sections"]:
            if inventory or record["edit_offset"] == 0:
                assembled.append(record)
            else:
                previous = assembled[-1]
                assert not previous["section_final"] and previous["id"] == record["id"]
                assert len(previous["edits"]) == record["edit_offset"]
                previous["edits"].extend(record["edits"])
                previous["section_final"] = record["section_final"]
        missing_paths.extend(page["missing_paths"])
        missing_ids.extend(page["missing_section_ids"])
        omissions.extend(page["omissions"])
        assert (
            page["snapshot_id"] == complete["snapshot_id"]
            and page["totals"] == complete["totals"]
        )
        assert not page["scope"]["complete"]
        token = page["continuation"]
        if page["delivery_complete"]:
            assert token is None
            break
        assert token and token not in tokens
        tokens.add(token)
        page, raw = run(patch, *page_flags, "--continuation", token)
        assert len(raw) <= budget
    assert assembled == complete["sections"]
    assert missing_paths == complete["missing_paths"]
    assert missing_ids == complete["missing_section_ids"]
    assert omissions == complete["omissions"]


def test_continuation_binding(aliases, run):
    flags = ("--inventory", "--max-bytes", "1300")
    result, _ = run(aliases, *flags)
    token = result["continuation"]
    assert token
    for changed in [
        ("--inventory", "--max-bytes", "1301"),
        (*flags, "--text"),
        (*flags, "--repository", "elsewhere"),
        (*flags, "--encoding", "utf-8"),
        ("--path", "old name", "--max-bytes", "1300"),
    ]:
        run(aliases, *changed, "--continuation", token, error="Invalid continuation")
    for malformed in (
        "",
        "bad",
        token[:-1],
        token[:-1] + ("1" if token[-1] == "0" else "0"),
    ):
        run(aliases, *flags, "--continuation", malformed, error="Invalid continuation")
    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    for position in (0, 1000, True, 1.0):
        data = json.dumps(
            [cursor[0], cursor[1], position], separators=(",", ":")
        ).encode()
        malformed = (
            base64.urlsafe_b64encode(data).decode()
            + "."
            + hashlib.sha256(data).hexdigest()
        )
        run(aliases, *flags, "--continuation", malformed, error="Invalid continuation")
    aliases.write_bytes(aliases.read_bytes().replace(b"-old", b"-OLD"))
    run(aliases, *flags, "--continuation", token, error="Invalid continuation")


def test_continuation_normalizes_repeated_selectors(tmp_path, run):
    patch = tmp_path / "many.diff"
    patch.write_bytes("".join(section(str(i)) for i in range(12)).encode())
    flags = [
        "--path",
        "0",
        "--path",
        "1",
        "--path",
        "2",
        "--section-id",
        "4",
        "--section-id",
        "5",
        "--max-bytes",
        "1400",
    ]
    first, _ = run(patch, *flags)
    assert first["continuation"]
    following, raw = run(patch, *flags, "--continuation", first["continuation"])
    assert (
        run(
            patch,
            *flags,
            "--path",
            "0",
            "--section-id",
            "4",
            "--continuation",
            first["continuation"],
        )[1]
        == raw
    )
    assert following["sections"]
    run(
        patch,
        *flags,
        "--path",
        "extra",
        "--continuation",
        first["continuation"],
        error="Invalid continuation",
    )


def test_real_patch_deletion(run):
    result, _ = run(
        DATA / "react_18.0_to_18.3.diff", "--path", ".github/ISSUE_TEMPLATE/react_18.md"
    )
    section = result["sections"][0]
    assert section["new_path"] is None
    assert section["edits"] == [{"old": {"start_line": 1, "end_line": 11}, "new": None}]


def test_evidence_same_name_identity_separation_and_settings(tmp_path, run):
    rename = tmp_path / "rename.diff"
    rename.write_bytes(
        b"diff --git a/old name b/new name\n"
        b"similarity index 100%\n"
        b"rename from old name\n"
        b"rename to new name\n"
    )
    git_res, _ = run(rename, "--paths", "git", "--inventory")
    unknown_res, _ = run(rename, "--paths", "unknown", "--inventory")
    assert git_res["sections"][0]["old"]["path"] == "old name"
    assert unknown_res["sections"][0]["old"]["path"] == "old name"
    assert git_res["sections"][0]["new"]["path"] == "new name"
    assert unknown_res["sections"][0]["new"]["path"] == "new name"
    assert git_res["snapshot_id"] != unknown_res["snapshot_id"]

    # Provenance never drives path or object-format interpretation.
    prov_unknown, _ = run(
        rename,
        "--paths",
        "unknown",
        "--comparison-settings",
        '{"paths":"git","git_object_format":"sha1"}',
        "--inventory",
    )
    assert prov_unknown["settings"]["paths"] == "unknown"
    assert prov_unknown["settings"]["git_object_format"] == "unknown"
    assert prov_unknown["snapshot_id"] != git_res["snapshot_id"]

    # Same bytes under conventional git vs literal vs unknown.
    readme = tmp_path / "readme.diff"
    readme.write_bytes(section("README.md").encode())
    g, _ = run(readme, "--paths", "git", "--inventory")
    lit, _ = run(readme, "--paths", "literal", "--inventory")
    unk, _ = run(readme, "--paths", "unknown", "--inventory")
    assert len({g["snapshot_id"], lit["snapshot_id"], unk["snapshot_id"]}) == 3
    assert g["sections"][0]["old"]["path"] == "README.md"
    assert lit["sections"][0]["old"]["path"] == "a/README.md"
    assert unk["sections"][0]["old"]["status"] == "unresolved"
    assert unk["sections"][0]["old"]["path"] is None
    assert unk["sections"][0]["old"]["reason"] == "unknown_path_semantics"
    assert unk["sections"][0]["old"]["labels"] == [
        {"raw": "a/README.md", "decoded": "a/README.md"}
    ]

    # Object format declaration separates identities and controls 40-hex empty-blob confirmation.
    empty_sha1 = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    empty_add = tmp_path / "empty_add.diff"
    empty_add.write_bytes(
        f"diff --git a/f b/f\nnew file mode 100644\nindex {'0' * 40}..{empty_sha1}\n".encode()
    )
    s_sha1, _ = run(
        empty_add, "--paths", "git", "--git-object-format", "sha1", "--section-id", "1"
    )
    s_sha256, _ = run(
        empty_add,
        "--paths",
        "git",
        "--git-object-format",
        "sha256",
        "--section-id",
        "1",
    )
    s_unk, _ = run(empty_add, "--paths", "git", "--section-id", "1")
    assert (
        len({s_sha1["snapshot_id"], s_sha256["snapshot_id"], s_unk["snapshot_id"]}) == 3
    )
    assert s_sha1["sections"][0]["kind"] == "add"
    assert s_sha1["sections"][0]["edits"] == []
    assert s_sha1["scope"]["extraction_complete"]
    assert s_sha256["sections"][0]["kind"] == "unsupported"
    assert s_sha256["sections"][0]["reason"] == "unconfirmed_empty_file"
    assert s_unk["sections"][0]["kind"] == "unsupported"
    assert s_unk["sections"][0]["reason"] == "unconfirmed_empty_file"

    # Direct evidence honors --expect-id before emitting results and rejects --verify-patch.
    ok, _ = run(
        readme, "--paths", "git", "--expect-id", g["snapshot_id"], "--inventory"
    )
    assert ok["snapshot_id"] == g["snapshot_id"] and ok["patch_verified"] is True
    run(
        readme,
        "--paths",
        "git",
        "--expect-id",
        "0" * 64,
        "--inventory",
        error="Expected snapshot ID",
    )
    run(
        readme,
        "--paths",
        "git",
        "--verify-patch",
        str(readme),
        "--inventory",
        error="requires --file",
    )


def test_evidence_selection_known_uncertain_possible_and_definite_miss(tmp_path, run):
    # Patch with: resolved add (absent old side), unresolved conflicting side alongside resolved side,
    # bounded unsupported undecodable UTF-8 hunk preserving partial facts, recognized binary, and gaps.
    preamble = b"commit abcdef0\nAuthor: Example <a@example.org>\n\n    msg\n\n"
    added = (
        b"diff --git a/known.py b/known.py\n"
        b"new file mode 100644\n"
        b"--- /dev/null\n+++ b/known.py\n"
        b"@@ -0,0 +1 @@\n+hello\n"
    )
    mixed_unresolved = (
        b"diff --git a/resolved.py b/other.py\n"
        b"--- a/resolved.py\n+++ b/conflict.py\n"
        b"@@ -1 +1 @@\n-a\n+b\n"
    )
    bad_utf8 = (
        b"diff --git a/bad.bin b/bad.bin\n"
        b"--- a/bad.bin\n+++ b/bad.bin\n"
        b"@@ -2 +2 @@\n-\xff\n+ok\n"
    )
    binary = (
        b"diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n"
    )
    signature = b"-- \n2.46.0\n\n"
    patch = tmp_path / "complex.diff"
    patch.write_bytes(
        preamble + added + b"\n" + mixed_unresolved + bad_utf8 + binary + signature
    )

    # Query known match + possible-only query + absent-side literal /dev/null + direct IDs.
    res, _ = run(
        patch,
        "--paths",
        "git",
        "--encoding",
        "utf-8",
        "--path",
        "known.py",
        "--path",
        "possible.py",
        "--path",
        "/dev/null",
        "--section-id",
        "3",
        "--section-id",
        "4",
        "--section-id",
        "99",
    )
    assert [s["id"] for s in res["sections"]] == [1, 3, 4]
    # Known match coexists with uncertainty; possible-only and /dev/null are uncertain, not definite misses.
    assert res["missing_paths"] == []
    assert res["uncertain_paths"] == [
        {
            "path": "known.py",
            "matched_sections": 1,
            "unresolved_sections": 1,
            "unresolved_sides": 1,
        },
        {
            "path": "possible.py",
            "matched_sections": 0,
            "unresolved_sections": 1,
            "unresolved_sides": 1,
        },
        {
            "path": "/dev/null",
            "matched_sections": 0,
            "unresolved_sections": 1,
            "unresolved_sides": 1,
        },
    ]
    assert res["missing_section_ids"] == [99]
    # Bounded unsupported undecodable record preserves partial facts (edits, paths, change_kind) and counts as omission.
    bad = res["sections"][1]
    assert (
        bad["id"] == 3
        and bad["kind"] == "unsupported"
        and bad["change_kind"] == "modify"
    )
    assert (
        bad["coordinate_status"] == "available" and bad["text_status"] == "unavailable"
    )
    assert bad["reason"] == "undecodable_hunk_payload"
    assert bad["edits"] == [
        {
            "old": {"start_line": 2, "end_line": 2},
            "new": {"start_line": 2, "end_line": 2},
        }
    ]
    # Recognized binary is NOT an omission.
    bin_rec = res["sections"][2]
    assert (
        bin_rec["id"] == 4 and bin_rec["binary"] is True and bin_rec["kind"] == "modify"
    )
    assert bin_rec["reason"] == "binary" and bin_rec["edits"] is None
    assert res["omissions"] == [{"section_id": 3, "reason": "undecodable_hunk_payload"}]
    assert [g["kind"] for g in res["gaps"]] == ["preamble", "unassigned", "signature"]
    assert res["scope"] == {
        "sections": 4,
        "omissions": 1,
        "unresolved_sides": 1,
        "excluded_gaps": 2,
        "unassigned_gaps": 1,
        "extraction_complete": False,
        "paths_complete": False,
        "bytes_complete": False,
        "complete": False,
    }
    assert res["delivery_complete"] is True and res["continuation"] is None

    # Patch with all resolved sides produces definite misses (and absent /dev/null never matches).
    clean = tmp_path / "clean.diff"
    clean.write_bytes(preamble + added + binary + signature)
    clean_res, _ = run(
        clean,
        "--paths",
        "git",
        "--path",
        "known.py",
        "--path",
        "definitely_missing.py",
        "--path",
        "/dev/null",
    )
    assert [s["id"] for s in clean_res["sections"]] == [1]
    assert clean_res["missing_paths"] == ["definitely_missing.py", "/dev/null"]
    assert clean_res["uncertain_paths"] == []
    assert clean_res["scope"] == {
        "sections": 2,
        "omissions": 0,
        "unresolved_sides": 0,
        "excluded_gaps": 2,
        "unassigned_gaps": 0,
        "extraction_complete": True,
        "paths_complete": True,
        "bytes_complete": True,
        "complete": True,
    }


@pytest.mark.parametrize("text", [False, True])
def test_evidence_paging_reassembly_and_shorter_final_page(tmp_path, run, text):
    hunk = "".join(f"@@ -{i} +{i} @@\n-old\n+new\n" for i in range(1, 25))
    preamble = b"commit abcdef1\nAuthor: Example <a@example.org>\n\n    msg\n\n"
    patch = tmp_path / "paged.diff"
    patch.write_bytes(
        preamble
        + section("many-é", hunk).encode()
        + b"\n"
        + b"diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        b"@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
        + b"diff --git a/x b/y\n--- a/x\n+++ b/z\n@@ -1 +1 @@\n-a\n+b\n"
        + b"-- \n2.46.0\n\n"
    )
    flags = [
        "--paths",
        "git",
        "--path",
        "many-é",
        "--path",
        "maybe-é",
        "--section-id",
        "2",
        "--section-id",
        "99",
    ]
    if text:
        flags.append("--text")
    complete, complete_raw = run(patch, *flags, "--max-bytes", "1000000")
    assert run(patch, *flags, "--max-bytes", str(len(complete_raw)))[1] == complete_raw
    # Shorter final page fits at exact size even when a partial page with cursor would exceed it.
    empty = tmp_path / "empty.diff"
    empty.write_bytes(b"")
    id_flags = ["--paths", "git", *(("--text",) if text else ())]
    for number in range(1, (30 if text else 80) + 1):
        id_flags.extend(("--section-id", str(number)))
    id_complete, id_raw = run(empty, *id_flags)
    assert run(empty, *id_flags, "--max-bytes", str(len(id_raw)))[1] == id_raw
    id_first, _ = run(empty, *id_flags, "--max-bytes", str(len(id_raw) - 1))
    assert not id_first["delivery_complete"] and id_first["continuation"]
    id_last, _ = run(
        empty,
        *id_flags,
        "--max-bytes",
        str(len(id_raw) - 1),
        "--continuation",
        id_first["continuation"],
    )
    assert id_last["delivery_complete"] and id_last["continuation"] is None
    assert (
        id_first["missing_section_ids"] + id_last["missing_section_ids"]
        == id_complete["missing_section_ids"]
    )

    budget = 3400 if text else 2400
    page, raw = run(patch, *flags, "--max-bytes", str(budget))
    assert not page["delivery_complete"] and len(raw) <= budget
    assembled = []
    missing_paths, uncertain_paths, missing_ids, omissions, gaps = [], [], [], [], []
    seen_tokens = set()
    while True:
        for record in page["sections"]:
            if record["edit_offset"] == 0:
                assembled.append(record)
            else:
                prev = assembled[-1]
                assert not prev["section_final"] and prev["id"] == record["id"]
                assert len(prev["edits"]) == record["edit_offset"]
                prev["edits"].extend(record["edits"])
                prev["section_final"] = record["section_final"]
        missing_paths.extend(page["missing_paths"])
        uncertain_paths.extend(page["uncertain_paths"])
        missing_ids.extend(page["missing_section_ids"])
        omissions.extend(page["omissions"])
        gaps.extend(page["gaps"])
        assert page["snapshot_id"] == complete["snapshot_id"]
        assert page["totals"] == complete["totals"]
        assert page["scope"] == complete["scope"]
        token = page["continuation"]
        if page["delivery_complete"]:
            assert token is None and not page["scope"]["complete"]
            break
        assert token and token not in seen_tokens
        seen_tokens.add(token)
        page, raw = run(
            patch, *flags, "--max-bytes", str(budget), "--continuation", token
        )
        assert len(raw) <= budget
    assert assembled == complete["sections"]
    assert missing_paths == complete["missing_paths"]
    assert uncertain_paths == complete["uncertain_paths"]
    assert missing_ids == complete["missing_section_ids"]
    assert omissions == complete["omissions"]
    assert gaps == complete["gaps"]
    # Budget too small for the first unit fails cleanly.
    run(patch, *flags, "--max-bytes", "50", error="Byte budget")


def test_evidence_continuation_binding_and_version_isolation(tmp_path, run):
    patch = tmp_path / "bind.diff"
    patch.write_bytes("".join(section(f"f{i}") for i in range(6)).encode())
    base_res, _ = run(patch, "--paths", "git", "--inventory")
    sid = base_res["snapshot_id"]
    flags = [
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--inventory",
        "--max-bytes",
        "1800",
    ]
    first, _ = run(patch, *flags)
    token = first["continuation"]
    assert token

    # Reject changed query controls, settings, verification, provenance, encoding, budget, text.
    for changed in [
        ["--paths", "git", "--inventory", "--max-bytes", "1800"],  # dropped --expect-id
        ["--paths", "git", "--expect-id", sid, "--inventory", "--max-bytes", "1801"],
        [*flags, "--text"],
        [
            "--paths",
            "git",
            "--repository",
            "other",
            "--inventory",
            "--max-bytes",
            "1800",
        ],
        ["--paths", "git", "--encoding", "utf-8", "--inventory", "--max-bytes", "1800"],
        ["--paths", "literal", "--inventory", "--max-bytes", "1800"],
        ["--paths", "unknown", "--inventory", "--max-bytes", "1800"],
        [
            "--paths",
            "git",
            "--git-object-format",
            "sha1",
            "--inventory",
            "--max-bytes",
            "1800",
        ],
        [
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--path",
            "f0",
            "--max-bytes",
            "1800",
        ],
    ]:
        run(patch, *changed, "--continuation", token, error="Invalid continuation")

    # Cross-version cursor isolation: v2 token rejected on legacy v1 query, v1 token rejected on v2 query.
    legacy_first, _ = run(patch, "--inventory", "--max-bytes", "1300")
    legacy_token = legacy_first["continuation"]
    assert legacy_token
    run(
        patch,
        "--inventory",
        "--max-bytes",
        "1300",
        "--continuation",
        token,
        error="Invalid continuation",
    )
    run(
        patch,
        *flags,
        "--continuation",
        legacy_token,
        error="Invalid continuation",
    )

    # Malformed position / bool position / checksum / same-size patch edit rejected.
    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    assert cursor[0] == 2
    for bad_pos in (0, 999, True, 1.5):
        data = json.dumps(
            [cursor[0], cursor[1], bad_pos], separators=(",", ":")
        ).encode()
        bad_token = (
            base64.urlsafe_b64encode(data).decode()
            + "."
            + hashlib.sha256(data).hexdigest()
        )
        run(patch, *flags, "--continuation", bad_token, error="Invalid continuation")
    patch.write_bytes(patch.read_bytes().replace(b"-old", b"-OLD", 1))
    run(
        patch,
        "--paths",
        "git",
        "--inventory",
        "--max-bytes",
        "1800",
        "--continuation",
        token,
        error="Invalid continuation",
    )
