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


def _reassemble_bytes(pages, expected_snapshot_id):
    """Reassemble sections from paged bytes responses while checking every invariant."""
    sections = {}
    section_order = []
    missing_ids = []
    omissions = []
    gaps = []
    for page in pages:
        assert page["projection"] == "bytes"
        assert page["snapshot_id"] == expected_snapshot_id
        assert page["patch_verified"] is True
        for frag in page["sections"]:
            raw_piece = base64.b64decode(frag["bytes_base64"], validate=True)
            assert len(raw_piece) == frag["byte_length"] and frag["byte_length"] >= 1
            sid = frag["id"]
            if sid not in sections:
                assert frag["byte_offset"] == 0
                sections[sid] = {
                    "meta": {
                        "id": sid,
                        "start": frag["start"],
                        "total_bytes": frag["total_bytes"],
                        "sha256": frag["sha256"],
                        "kind": frag["kind"],
                        "coordinate_status": frag["coordinate_status"],
                        "text_status": frag["text_status"],
                        "reason": frag["reason"],
                    },
                    "buf": bytearray(raw_piece),
                    "final": frag["section_final"],
                }
                section_order.append(sid)
            else:
                entry = sections[sid]
                assert not entry["final"]
                assert frag["byte_offset"] == len(entry["buf"])
                for key in (
                    "start",
                    "total_bytes",
                    "sha256",
                    "kind",
                    "coordinate_status",
                    "text_status",
                    "reason",
                ):
                    assert frag[key] == entry["meta"][key]
                entry["buf"].extend(raw_piece)
                entry["final"] = frag["section_final"]
        missing_ids.extend(page["missing_section_ids"])
        omissions.extend(page["omissions"])
        gaps.extend(page["gaps"])
    assert section_order == sorted(section_order)
    for sid, entry in sections.items():
        assert entry["final"] is True
        assembled = bytes(entry["buf"])
        assert len(assembled) == entry["meta"]["total_bytes"]
        assert hashlib.sha256(assembled).hexdigest() == entry["meta"]["sha256"]
    return sections, missing_ids, omissions, gaps


def _follow_bytes(run, patch, *flags, budget=20000):
    pages = []
    seen_tokens = set()
    token = None
    while True:
        call_flags = [*flags, "--max-bytes", str(budget)]
        if token is not None:
            call_flags.extend(["--continuation", token])
        page, raw = run(patch, *call_flags)
        assert len(raw) <= budget
        pages.append(page)
        token = page["continuation"]
        if page["delivery_complete"]:
            assert token is None
            return pages
        assert token and token not in seen_tokens
        seen_tokens.add(token)


def test_bytes_arbitrary_slices_repeated_names_terminators_and_exclusions(
    tmp_path, run
):
    preamble = b"commit 0123456789abcdef\nAuthor: Test <t@example.org>\n\n    secret preamble\n\n"
    sec1 = (
        b"diff --git a/dup.txt b/dup.txt\n"
        b"--- a/dup.txt\n+++ b/dup.txt\n"
        b"@@ -1 +1 @@\n-first version\n+first updated\n"
    )
    sec2 = (
        b"diff --git a/dup.txt b/dup.txt\r\n"
        b"--- a/dup.txt\r\n+++ b/dup.txt\r\n"
        b"@@ -1,2 +1,2 @@\r\n"
        b"-crlf line\r\n+crlf new\r\n"
        b" mixed end\n"
        b"\\ No newline at end of file\n"
    )
    unrequested = (
        b"diff --git a/unrequested.txt b/unrequested.txt\n"
        b"--- a/unrequested.txt\n+++ b/unrequested.txt\n"
        b"@@ -1 +1 @@\n-DO_NOT_LEAK_UNREQUESTED\n+SECRET_NEIGHBOR\n"
    )
    bad_middle = (
        b"diff --git a/bad.bin b/bad.bin\n"
        b"--- a/bad.bin\n+++ b/bad.bin\n"
        b"@@ -1 +1 @@\n-\xff\xfe\xfd\n+ok\n"
    )
    gitlink = (
        b"diff --git a/sub b/sub\n"
        b"index 1111111..2222222 160000\n"
        b"--- a/sub\n+++ b/sub\n"
        b"@@ -1 +1 @@\n-Subproject commit 1111111\n+Subproject commit 2222222\n"
    )
    binary = (
        b"diff --git a/img.bin b/img.bin\nBinary files a/img.bin and b/img.bin differ\n"
    )
    no_eol_last = (
        b"diff --git a/noeol.txt b/noeol.txt\n"
        b"--- a/noeol.txt\n+++ b/noeol.txt\n"
        b"@@ -1 +1 @@\n-old\n+no trailing eol"
    )
    # Use a patch with preamble + signature separately (since signature needs trailing newline)
    sig = b"-- \n2.46.0\n\n"
    full = preamble + sec1 + sec2 + unrequested + bad_middle + gitlink + binary + sig
    patch = tmp_path / "rich_bytes.diff"
    patch.write_bytes(full)

    inv, _ = run(patch, "--paths", "git", "--encoding", "utf-8", "--inventory")
    sid = inv["snapshot_id"]

    # Outer IDs around bounded bad middle + mixed order + duplicate + missing IDs; exclude unrequested section 3.
    flags = [
        "--bytes",
        "--paths",
        "git",
        "--encoding",
        "utf-8",
        "--expect-id",
        sid,
        "--section-id",
        "6",
        "--section-id",
        "2",
        "--section-id",
        "99",
        "--section-id",
        "2",
        "--section-id",
        "1",
        "--section-id",
        "5",
        "--section-id",
        "88",
        "--section-id",
        "99",
    ]
    pages = _follow_bytes(run, patch, *flags, budget=20000)
    assert len(pages) == 1
    sections, missing_ids, omissions, gaps = _reassemble_bytes(pages, sid)
    assert list(sections.keys()) == [1, 2, 5, 6]
    assert bytes(sections[1]["buf"]) == sec1
    assert bytes(sections[2]["buf"]) == sec2
    assert bytes(sections[5]["buf"]) == gitlink
    assert bytes(sections[6]["buf"]) == binary
    assert sections[5]["meta"]["kind"] == "unsupported"
    assert sections[5]["meta"]["reason"] == "unsupported_gitlink"
    assert sections[6]["meta"]["reason"] == "binary"
    assert missing_ids == [99, 88]
    assert omissions == [
        {"section_id": 4, "reason": "undecodable_hunk_payload"},
        {"section_id": 5, "reason": "unsupported_gitlink"},
    ]
    assert [g["kind"] for g in gaps] == ["preamble", "signature"]
    # Delivery finished, but extraction is still incomplete due to omissions.
    assert pages[-1]["delivery_complete"] is True
    assert pages[-1]["scope"]["extraction_complete"] is False
    assert pages[-1]["scope"]["complete"] is False

    # Verify unrequested body, preamble, and signature bytes are absent from stdout.
    _, raw_out = run(patch, *flags)
    for forbidden_bytes in (
        b"DO_NOT_LEAK_UNREQUESTED",
        b"SECRET_NEIGHBOR",
        b"secret preamble",
        b"2.46.0",
    ):
        assert forbidden_bytes not in raw_out
        assert base64.b64encode(forbidden_bytes) not in raw_out

    # Selecting the bounded unsupported undecodable UTF-8 section directly delivers its exact original bytes with reason.
    bad_pages = _follow_bytes(
        run,
        patch,
        "--bytes",
        "--paths",
        "git",
        "--encoding",
        "utf-8",
        "--expect-id",
        sid,
        "--section-id",
        "4",
        budget=20000,
    )
    bad_sections, _, _, _ = _reassemble_bytes(bad_pages, sid)
    assert bytes(bad_sections[4]["buf"]) == bad_middle
    assert bad_sections[4]["meta"]["kind"] == "unsupported"
    assert bad_sections[4]["meta"]["reason"] == "undecodable_hunk_payload"
    assert bad_sections[4]["meta"]["text_status"] == "unavailable"
    assert bad_sections[4]["meta"]["coordinate_status"] == "available"

    # Missing final newline at EOF preserved byte-for-byte.
    noeol_patch = tmp_path / "noeol.diff"
    noeol_patch.write_bytes(no_eol_last)
    noeol_inv, _ = run(noeol_patch, "--paths", "git", "--inventory")
    noeol_pages = _follow_bytes(
        run,
        noeol_patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        noeol_inv["snapshot_id"],
        "--section-id",
        "1",
    )
    noeol_secs, _, _, _ = _reassemble_bytes(noeol_pages, noeol_inv["snapshot_id"])
    assert bytes(noeol_secs[1]["buf"]) == no_eol_last
    assert noeol_pages[-1]["scope"]["extraction_complete"] is True

    # Accounted preamble + signature alone do NOT make extraction incomplete.
    clean_patch = tmp_path / "clean_gaps.diff"
    clean_patch.write_bytes(preamble + sec1 + sig)
    clean_inv, _ = run(clean_patch, "--paths", "git", "--inventory")
    clean_pages = _follow_bytes(
        run,
        clean_patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        clean_inv["snapshot_id"],
        "--section-id",
        "1",
    )
    clean_secs, _, clean_omissions, clean_gaps = _reassemble_bytes(
        clean_pages, clean_inv["snapshot_id"]
    )
    assert bytes(clean_secs[1]["buf"]) == sec1
    assert clean_omissions == []
    assert [g["kind"] for g in clean_gaps] == ["preamble", "signature"]
    assert clean_pages[-1]["scope"]["extraction_complete"] is True
    assert clean_pages[-1]["scope"]["bytes_complete"] is True
    assert clean_pages[-1]["scope"]["complete"] is True


@pytest.mark.parametrize("encoding_case", ["utf-8-sig", "utf-16", "utf-32", "latin-1"])
def test_bytes_preserves_encoded_section_bytes(tmp_path, run, encoding_case):
    text_body = (
        "diff --git a/café.txt b/café.txt\n"
        "--- a/café.txt\n+++ b/café.txt\n"
        "@@ -1 +1 @@\n"
        f"-{'naïve-' * 40}\n"
        f"+{'résumé-' * 40}\n"
    )
    raw = text_body.encode(encoding_case)
    patch = tmp_path / f"{encoding_case}.diff"
    patch.write_bytes(raw)
    prep = ["--paths", "git"]
    if encoding_case == "latin-1":
        prep.extend(["--encoding", "latin-1"])
    inv, _ = run(patch, *prep, "--inventory")
    sid = inv["snapshot_id"]
    span = inv["sections"][0]["span"]
    expected_slice = raw[span["start"] : span["end"]]

    # Force multi-page splitting across multi-byte code units (UTF-8/16/32).
    pages = _follow_bytes(
        run,
        patch,
        "--bytes",
        *prep,
        "--expect-id",
        sid,
        "--section-id",
        "1",
        budget=1450,
    )
    assert len(pages) >= 2
    sections, _, _, gaps = _reassemble_bytes(pages, sid)
    assert bytes(sections[1]["buf"]) == expected_slice
    if encoding_case in ("utf-8-sig", "utf-16", "utf-32"):
        assert gaps[0]["kind"] == "bom"
        assert span["start"] == gaps[0]["span"]["end"]


@pytest.mark.parametrize("text", [False, True])
def test_bytes_long_line_budgets_and_shorter_final_page(tmp_path, run, text):
    # Single very long line with multi-byte UTF-8 characters spanning multiple pages.
    long_line = ("é" * 600 + "X") * 3
    raw_sec = (
        f"diff --git a/long.txt b/long.txt\n"
        f"--- a/long.txt\n+++ b/long.txt\n"
        f"@@ -1 +1 @@\n-old\n+{long_line}\n"
    ).encode()
    patch = tmp_path / "long_line.diff"
    patch.write_bytes(raw_sec)
    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]
    base_flags = [
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        *(("--text",) if text else ()),
    ]

    # Oversized budget delivers in one page; exact budget matches byte-for-byte.
    complete, complete_raw = run(patch, *base_flags, "--max-bytes", "100000")
    assert complete["delivery_complete"] is True
    assert complete["sections"][0]["section_final"] is True
    assert (
        run(patch, *base_flags, "--max-bytes", str(len(complete_raw)))[1]
        == complete_raw
    )

    # Narrow budget splits the single long line across several pages.
    narrow = 2200 if text else 1500
    pages = _follow_bytes(run, patch, *base_flags, budget=narrow)
    assert len(pages) >= 4
    assert any(not p["sections"][0]["section_final"] for p in pages[:-1])
    assert pages[-1]["sections"][-1]["section_final"] is True
    sections, _, _, _ = _reassemble_bytes(pages, sid)
    assert bytes(sections[1]["buf"]) == raw_sec
    run(patch, *base_flags, "--max-bytes", "1000", error="Byte budget")

    # Shorter final page: a small section fits at exact complete size even when
    # a partial response with continuation token would exceed that budget.
    tiny = tmp_path / "tiny.diff"
    tiny_bytes = section("t.py").encode("utf-8")
    tiny.write_bytes(tiny_bytes)
    tiny_inv, _ = run(tiny, "--paths", "git", "--inventory")
    tiny_flags = [
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        tiny_inv["snapshot_id"],
        "--section-id",
        "1",
        *(("--text",) if text else ()),
    ]
    _, tiny_raw = run(tiny, *tiny_flags, "--max-bytes", "20000")
    assert run(tiny, *tiny_flags, "--max-bytes", str(len(tiny_raw)))[1] == tiny_raw
    run(
        tiny,
        *tiny_flags,
        "--max-bytes",
        str(len(tiny_raw) - 1),
        error="Byte budget",
    )


def test_bytes_body_then_paged_missing_omissions_and_gaps(tmp_path, run):
    # Build a patch with 1 requested section, 1 missing ID, and many omissions + unassigned gaps
    # so disclosures spill past the body fragment across multiple pages.
    parts = [section("target.py").encode()]
    for i in range(12):
        parts.append(b"\n")
        parts.append(
            f"diff --git a/sub{i} b/sub{i}\n"
            f"index 1111111..2222222 160000\n"
            f"--- a/sub{i}\n+++ b/sub{i}\n"
            f"@@ -1 +1 @@\n-Subproject commit 1111111\n+Subproject commit 2222222\n".encode()
        )
    raw = b"".join(parts)
    patch = tmp_path / "disclosures.diff"
    patch.write_bytes(raw)
    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]
    flags = [
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--section-id",
        "999",
    ]
    pages = _follow_bytes(run, patch, *flags, budget=1500)
    assert len(pages) >= 3
    # The page that finishes section 1 has section_final=True while delivery_complete=False.
    final_body_page = next(
        p for p in pages if any(s["section_final"] for s in p["sections"])
    )
    assert final_body_page["delivery_complete"] is False
    assert final_body_page["continuation"] is not None
    # Later pages carry disclosures only (no duplicate sections).
    assert pages[-1]["sections"] == []
    assert pages[-1]["delivery_complete"] is True
    assert pages[-1]["scope"]["extraction_complete"] is False
    sections, missing_ids, omissions, gaps = _reassemble_bytes(pages, sid)
    assert bytes(sections[1]["buf"]) == parts[0]
    assert missing_ids == [999]
    assert len(omissions) == 12
    assert len(gaps) == 12


def test_bytes_cursor_validation_boundary_corruption_and_selector_errors(tmp_path, run):
    patch = tmp_path / "cursor_bytes.diff"
    sec1 = section("a.py", "@@ -1 +1 @@\n-old\n+" + ("x" * 600) + "\n").encode()
    sec2 = section("b.py").encode()
    patch.write_bytes(sec1 + b"\n" + sec2)
    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]
    flags = [
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--section-id",
        "2",
        "--section-id",
        "99",
        "--max-bytes",
        "1500",
    ]
    page1, _ = run(patch, *flags)
    token = page1["continuation"]
    assert token

    # Mutating query constraints, projection, output controls, or patch rejects resume.
    for changed in [
        [
            "--bytes",
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--section-id",
            "1",
            "--section-id",
            "2",
            "--max-bytes",
            "1500",
        ],
        [
            "--bytes",
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--section-id",
            "1",
            "--section-id",
            "2",
            "--section-id",
            "99",
            "--max-bytes",
            "1501",
        ],
        [*flags, "--text"],
        [
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--section-id",
            "1",
            "--section-id",
            "2",
            "--section-id",
            "99",
            "--max-bytes",
            "1500",
        ],
    ]:
        run(patch, *changed, "--continuation", token, error="Invalid continuation")

    # Craft corrupt or impossible positions including exact section boundary and non-zero offset on indivisible items.
    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    assert cursor[0] == 2
    sec1_len = len(sec1)
    for bad_pos in (
        [0, 0],  # zero progress at start
        [0, -1],  # negative offset
        [0, sec1_len],  # exact extent end (must advance to [1, 0])
        [0, sec1_len + 1],  # past extent end
        [2, 1],  # non-zero offset on missing_section_id (item index 2)
        [3, 1],  # non-zero offset on gap (item index 3)
        [4, 0],  # item index == len(items)
        [-1, 0],  # negative item index
        [True, 0],  # bool item index
        [0, True],  # bool byte offset
        [0, 1.5],  # float byte offset
        1,  # scalar unit position from inventory/detail
    ):
        data = json.dumps(
            [cursor[0], cursor[1], bad_pos], separators=(",", ":")
        ).encode()
        bad_token = (
            base64.urlsafe_b64encode(data).decode()
            + "."
            + hashlib.sha256(data).hexdigest()
        )
        run(patch, *flags, "--continuation", bad_token, error="Invalid continuation")

    # Conflicting selectors and missing required options fail cleanly.
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--inventory",
        error="--bytes requires one or more --section-id",
    )
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--path",
        "a.py",
        error="--bytes requires one or more --section-id",
    )
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--path",
        "a.py",
        error="--bytes requires one or more --section-id",
    )
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        error="--bytes requires one or more --section-id",
    )
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--section-id",
        "1",
        error="--bytes requires --expect-id",
    )
    run(
        patch,
        "--bytes",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        error="--bytes with --patch requires --paths",
    )
    run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        "0" * 64,
        "--section-id",
        "1",
        error="Expected snapshot ID",
    )

    # Uncertain frame fails cleanly without leaking section bytes.
    bad_frame = tmp_path / "uncertain.diff"
    bad_frame.write_bytes(sec1 + b"NOT A VALID SECTION OR TRAILER\n")
    run(
        bad_frame,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        error="Unexpected patch section content",
    )


def test_bytes_direct_single_read_buffer_and_public_fixture(tmp_path, monkeypatch, run):
    import src.lookup as lookup_mod

    patch = tmp_path / "race.diff"
    original = section(
        "orig.py", "@@ -1 +1 @@\n-ORIGINAL_BYTES\n+KEPT_BYTES\n"
    ).encode()
    replacement = section(
        "orig.py", "@@ -1 +1 @@\n-MUTATED_BYTES!\n+LEAK_BYTES\n"
    ).encode()
    patch.write_bytes(original)
    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]

    real_read = lookup_mod.read_local_bytes
    reads = []

    def replacing_read(path):
        data = real_read(path)
        reads.append(path)
        if Path(path) == patch:
            patch.write_bytes(replacement)
        return data

    monkeypatch.setattr(lookup_mod, "read_local_bytes", replacing_read)
    result, _ = run(
        patch, "--bytes", "--paths", "git", "--expect-id", sid, "--section-id", "1"
    )
    assert len(reads) == 1
    decoded = base64.b64decode(result["sections"][0]["bytes_base64"], validate=True)
    assert decoded == original
    assert b"MUTATED_BYTES" not in decoded

    # Public fixture check.
    monkeypatch.undo()
    public = DATA / "react_18.0_to_18.3.diff"
    pub_bytes = public.read_bytes()
    pub_inv, _ = run(public, "--paths", "git", "--inventory", "--max-bytes", "200000")
    pub_sid = pub_inv["snapshot_id"]
    target = pub_inv["sections"][0]
    pub_pages = _follow_bytes(
        run,
        public,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        pub_sid,
        "--section-id",
        str(target["id"]),
        budget=2500,
    )
    pub_secs, _, _, _ = _reassemble_bytes(pub_pages, pub_sid)
    assert (
        bytes(pub_secs[target["id"]]["buf"])
        == pub_bytes[target["span"]["start"] : target["span"]["end"]]
    )


def test_bytes_large_remainder_does_not_encode_full_section(tmp_path, run):
    # A 1 MiB single-line section with a tiny budget must slice only a bounded prefix.
    big = (
        b"diff --git a/huge.txt b/huge.txt\n"
        b"--- a/huge.txt\n+++ b/huge.txt\n"
        b"@@ -1 +1 @@\n-a\n+" + (b"Z" * (1024 * 1024)) + b"\n"
    )
    patch = tmp_path / "huge.diff"
    patch.write_bytes(big)
    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]
    page1, raw1 = run(
        patch,
        "--bytes",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--max-bytes",
        "1500",
    )
    assert len(raw1) <= 1500
    assert page1["delivery_complete"] is False
    frag = page1["sections"][0]
    assert frag["byte_offset"] == 0 and 0 < frag["byte_length"] < 1200
    assert frag["total_bytes"] == len(big)
    assert frag["section_final"] is False
    decoded = base64.b64decode(frag["bytes_base64"], validate=True)
    assert decoded == big[: frag["byte_length"]]
