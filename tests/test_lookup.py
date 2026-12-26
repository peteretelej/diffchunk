"""Exact patch lookup, bounded pagination, and original byte delivery."""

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
            assert error.encode() in output.err, output.err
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
    inventory, _ = run(aliases, "--paths", "git", "--inventory")
    assert [record["id"] for record in inventory["sections"]] == [1, 2, 3, 4, 5]
    assert all("edits" not in record for record in inventory["sections"])
    assert "evidence_version" not in inventory
    result, _ = run(
        aliases,
        "--paths",
        "git",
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
    assert result["uncertain_paths"] == []
    assert result["missing_section_ids"] == [15]
    assert result["totals"] == {
        "matched_sections": 4,
        "requested_paths": 6,
        "requested_section_ids": 2,
        "missing_paths": 2,
        "uncertain_paths": 0,
        "missing_section_ids": 1,
    }
    rename = result["sections"][0]
    assert (rename["old"]["path"], rename["new"]["path"]) == ("old name", "new name")
    assert rename["edits"] == [
        {
            "old": {"start_line": 11, "end_line": 11},
            "new": {"start_line": 21, "end_line": 21},
        }
    ]
    upper, _ = run(aliases, "--paths", "git", "--path", "New Name")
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
    inventory, _ = run(patch, "--paths", "git", "--inventory")
    assert [record["id"] for record in inventory["sections"]] == [1, 2, 3]
    assert inventory["scope"] == {
        "sections": 3,
        "omissions": 1,
        "unresolved_sides": 0,
        "excluded_gaps": 0,
        "unassigned_gaps": 0,
        "complete": False,
    }
    flags = (
        "--paths",
        "git",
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
    assert result["sections"][0]["kind"] == "modify"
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
        patch,
        "--paths",
        "git",
        "--section-id",
        "1",
        "--section-id",
        "2",
        "--section-id",
        "3",
    )
    assert result["scope"]["complete"] and not result["omissions"]
    binary, mode, deleted = result["sections"]
    assert binary["binary"] and binary["edits"] is None and binary["reason"] == "binary"
    assert mode["coordinate_status"] == "available" and mode["edits"] == []
    assert deleted["new"]["path"] is None and not deleted["new"]["present"]
    assert deleted["edits"] == [{"old": {"start_line": 1, "end_line": 1}, "new": None}]


def test_empty_and_invalid_selection(tmp_path, run):
    patch = tmp_path / "empty.diff"
    patch.write_bytes(b"")
    result, output = run(patch, "--inventory")
    assert result["scope"] == {
        "sections": 0,
        "omissions": 0,
        "unresolved_sides": 0,
        "excluded_gaps": 0,
        "unassigned_gaps": 0,
        "complete": True,
    }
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
    original, _ = run(aliases, "--paths", "git", "--inventory")
    same, _ = run(aliases, "--paths", "git", "--path", "old name")
    assert same["snapshot_id"] == original["snapshot_id"]
    assert original["patch_sha256"] == hashlib.sha256(aliases.read_bytes()).hexdigest()
    assert original["provenance"] == dict.fromkeys(
        ("repository", "old_revision", "new_revision", "comparison_settings")
    )
    packed = tmp_path / "relocated.diff"
    packed.write_bytes(aliases.read_bytes())
    assert run(packed, "--paths", "git", "--inventory")[0] == original
    for args in [
        ("--repository", "example"),
        ("--old-revision", "abc"),
        ("--new-revision", "def"),
        ("--comparison-settings", "{}"),
        ("--encoding", "utf8"),
        ("--git-object-format", "sha1"),
    ]:
        result, _ = run(aliases, "--paths", "git", "--inventory", *args)
        assert result["snapshot_id"] != original["snapshot_id"]
        assert result["patch_sha256"] == original["patch_sha256"]
    first, _ = run(
        aliases,
        "--paths",
        "git",
        "--inventory",
        "--comparison-settings",
        '{"z":0,"x":{"a":null}}',
        "--encoding",
        "utf8",
    )
    second, _ = run(
        aliases,
        "--paths",
        "git",
        "--inventory",
        "--comparison-settings",
        '{"x":{"a":null},"z":0}',
        "--encoding",
        "utf-8",
    )
    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["settings"] == {
        "encoding": "utf-8",
        "decoding_policy": "explicit",
        "paths": "git",
        "git_object_format": "unknown",
    }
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
    assert (
        run(packed, "--paths", "git", "--inventory")[0]["snapshot_id"]
        != (original["snapshot_id"])
    )


def test_same_name_identity_separation_defaults_and_standalone_git_format(
    tmp_path, run
):
    rename = tmp_path / "rename.diff"
    rename.write_bytes(
        b"diff --git a/old name b/new name\n"
        b"similarity index 100%\n"
        b"rename from old name\n"
        b"rename to new name\n"
    )
    git_res, _ = run(rename, "--paths", "git", "--inventory")
    default_res, _ = run(rename, "--inventory")
    unknown_res, _ = run(rename, "--paths", "unknown", "--inventory")
    assert default_res == unknown_res
    assert git_res["sections"][0]["old"]["path"] == "old name"
    assert unknown_res["sections"][0]["old"]["path"] == "old name"
    assert git_res["snapshot_id"] != unknown_res["snapshot_id"]

    # Provenance never drives path or object-format interpretation.
    prov_unknown, _ = run(
        rename,
        "--comparison-settings",
        '{"paths":"git","git_object_format":"sha1"}',
        "--inventory",
    )
    assert prov_unknown["settings"]["paths"] == "unknown"
    assert prov_unknown["settings"]["git_object_format"] == "unknown"
    assert prov_unknown["snapshot_id"] != git_res["snapshot_id"]

    # Same bytes under conventional git vs literal vs default unknown.
    readme = tmp_path / "readme.diff"
    readme.write_bytes(section("README.md").encode())
    g, _ = run(readme, "--paths", "git", "--inventory")
    lit, _ = run(readme, "--paths", "literal", "--inventory")
    unk, _ = run(readme, "--inventory")
    assert len({g["snapshot_id"], lit["snapshot_id"], unk["snapshot_id"]}) == 3
    assert g["sections"][0]["old"]["path"] == "README.md"
    assert lit["sections"][0]["old"]["path"] == "a/README.md"
    assert unk["sections"][0]["old"]["status"] == "unresolved"
    assert unk["sections"][0]["old"]["path"] is None
    assert unk["sections"][0]["old"]["reason"] == "unknown_path_semantics"
    assert unk["sections"][0]["old"]["labels"] == [
        {"raw": "a/README.md", "decoded": "a/README.md"}
    ]

    # Object format works independently of --paths and controls 40-hex empty-blob confirmation.
    empty_sha1 = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    empty_add = tmp_path / "empty_add.diff"
    empty_add.write_bytes(
        f"diff --git a/f b/f\nnew file mode 100644\nindex {'0' * 40}..{empty_sha1}\n".encode()
    )
    s_sha1_unk_paths, _ = run(
        empty_add, "--git-object-format", "sha1", "--section-id", "1"
    )
    assert s_sha1_unk_paths["settings"]["paths"] == "unknown"
    assert s_sha1_unk_paths["settings"]["git_object_format"] == "sha1"
    assert s_sha1_unk_paths["sections"][0]["kind"] == "add"
    assert s_sha1_unk_paths["sections"][0]["edits"] == []
    assert s_sha1_unk_paths["scope"]["omissions"] == 0
    assert s_sha1_unk_paths["scope"]["unresolved_sides"] == 1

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
    assert (
        s_sha1["sections"][0]["kind"] == "add" and s_sha1["sections"][0]["edits"] == []
    )
    assert s_sha1["scope"]["complete"] is True
    assert s_sha256["sections"][0]["kind"] == "add"
    assert s_sha256["sections"][0]["reason"] == "unconfirmed_empty_file"
    assert s_sha256["sections"][0]["coordinate_status"] == "unavailable"
    assert s_unk["sections"][0]["kind"] == "add"
    assert s_unk["sections"][0]["reason"] == "unconfirmed_empty_file"

    # Direct lookup honors --expect-id before emitting results and rejects --verify-patch.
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


def test_selection_known_uncertain_possible_and_definite_miss(tmp_path, run):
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
    unconfirmed = (
        b"diff --git a/empty.bin b/empty.bin\n"
        b"new file mode 100644\n"
        b"index 0000000..aaaaaaa\n"
    )
    binary = (
        b"diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n"
    )
    signature = b"-- \n2.46.0\n\n"
    patch = tmp_path / "complex.diff"
    patch.write_bytes(
        preamble + added + b"\n" + mixed_unresolved + unconfirmed + binary + signature
    )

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
    omitted = res["sections"][1]
    assert (
        omitted["id"] == 3
        and omitted["kind"] == "add"
        and omitted["coordinate_status"] == "unavailable"
        and omitted["reason"] == "unconfirmed_empty_file"
        and omitted["edits"] is None
    )
    bin_rec = res["sections"][2]
    assert (
        bin_rec["id"] == 4 and bin_rec["binary"] is True and bin_rec["kind"] == "modify"
    )
    assert bin_rec["reason"] == "binary" and bin_rec["edits"] is None
    assert res["omissions"] == [{"section_id": 3, "reason": "unconfirmed_empty_file"}]
    assert [g["kind"] for g in res["gaps"]] == ["preamble", "unassigned", "signature"]
    assert all(set(g) == {"span", "kind"} for g in res["gaps"])
    assert res["scope"] == {
        "sections": 4,
        "omissions": 1,
        "unresolved_sides": 1,
        "excluded_gaps": 2,
        "unassigned_gaps": 1,
        "complete": False,
    }
    assert res["delivery_complete"] is True and res["continuation"] is None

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
        "complete": True,
    }


@pytest.mark.parametrize("text", [False, True])
def test_exact_output_boundary_and_paging_reassembly(tmp_path, run, text):
    uni = tmp_path / "unicode.diff"
    uni.write_bytes(section("café").encode())
    uni_flags = ("--paths", "git", "--path", "café", *(("--text",) if text else ()))
    uni_res, uni_raw = run(uni, *uni_flags)
    assert uni_res["delivery_complete"] and len(uni_raw.decode()) < len(uni_raw)
    assert run(uni, *uni_flags, "--max-bytes", str(len(uni_raw)))[1] == uni_raw
    run(uni, *uni_flags, "--max-bytes", str(len(uni_raw) - 1), error="Byte budget")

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
    run(patch, *flags, "--max-bytes", "50", error="Byte budget")


def test_continuation_binding_normalization_and_v1_rejection(tmp_path, run):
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

    for changed in [
        ["--paths", "git", "--inventory", "--max-bytes", "1800"],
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

    # Crafted v1 cursor version and invalid positions are rejected.
    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    assert cursor[0] == 2
    for version_num, bad_pos in [
        (1, cursor[2]),
        (2, 0),
        (2, 999),
        (2, True),
        (2, 1.5),
    ]:
        data = json.dumps(
            [version_num, cursor[1], bad_pos], separators=(",", ":")
        ).encode()
        bad_token = (
            base64.urlsafe_b64encode(data).decode()
            + "."
            + hashlib.sha256(data).hexdigest()
        )
        run(patch, *flags, "--continuation", bad_token, error="Invalid continuation")

    # Selector deduplication produces identical binding.
    sel_flags = [
        "--paths",
        "git",
        "--path",
        "f0",
        "--path",
        "f1",
        "--path",
        "f2",
        "--section-id",
        "4",
        "--section-id",
        "5",
        "--max-bytes",
        "1800",
    ]
    sel_first, _ = run(patch, *sel_flags)
    assert sel_first["continuation"]
    _, next_raw = run(patch, *sel_flags, "--continuation", sel_first["continuation"])
    assert (
        run(
            patch,
            *sel_flags,
            "--path",
            "f0",
            "--section-id",
            "4",
            "--continuation",
            sel_first["continuation"],
        )[1]
        == next_raw
    )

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


def test_real_patch_deletion(run):
    result, _ = run(
        DATA / "react_18.0_to_18.3.diff",
        "--paths",
        "git",
        "--path",
        ".github/ISSUE_TEMPLATE/react_18.md",
    )
    sec = result["sections"][0]
    assert sec["new"]["path"] is None and not sec["new"]["present"]
    assert sec["edits"] == [{"old": {"start_line": 1, "end_line": 11}, "new": None}]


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
                    "reason",
                ):
                    assert frag[key] == entry["meta"][key]
                entry["buf"].extend(raw_piece)
                entry["final"] = frag["section_final"]
        missing_ids.extend(page["missing_section_ids"])
        omissions.extend(page["omissions"])
        gaps.extend(page["gaps"])
    assert section_order == sorted(section_order)
    for entry in sections.values():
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
    unconfirmed = (
        b"diff --git a/empty.bin b/empty.bin\n"
        b"new file mode 100644\n"
        b"index 0000000..aaaaaaa\n"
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
    sig = b"-- \n2.46.0\n\n"
    full = preamble + sec1 + sec2 + unrequested + unconfirmed + gitlink + binary + sig
    patch = tmp_path / "rich_bytes.diff"
    patch.write_bytes(full)

    inv, _ = run(patch, "--paths", "git", "--encoding", "utf-8", "--inventory")
    sid = inv["snapshot_id"]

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
    assert sections[5]["meta"]["kind"] == "modify"
    assert sections[5]["meta"]["reason"] == "unsupported_gitlink"
    assert sections[6]["meta"]["reason"] == "binary"
    assert missing_ids == [99, 88]
    assert omissions == [
        {"section_id": 4, "reason": "unconfirmed_empty_file"},
        {"section_id": 5, "reason": "unsupported_gitlink"},
    ]
    assert [g["kind"] for g in gaps] == ["preamble", "signature"]
    assert pages[-1]["delivery_complete"] is True
    assert pages[-1]["scope"]["omissions"] == 2
    assert pages[-1]["scope"]["complete"] is False

    _, raw_out = run(patch, *flags)
    for forbidden_bytes in (
        b"DO_NOT_LEAK_UNREQUESTED",
        b"SECRET_NEIGHBOR",
        b"secret preamble",
        b"2.46.0",
    ):
        assert forbidden_bytes not in raw_out
        assert base64.b64encode(forbidden_bytes) not in raw_out

    # Selecting the unconfirmed empty section directly delivers its exact original bytes.
    om_pages = _follow_bytes(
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
    om_sections, _, _, _ = _reassemble_bytes(om_pages, sid)
    assert bytes(om_sections[4]["buf"]) == unconfirmed
    assert om_sections[4]["meta"]["kind"] == "add"
    assert om_sections[4]["meta"]["reason"] == "unconfirmed_empty_file"
    assert om_sections[4]["meta"]["coordinate_status"] == "unavailable"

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
    assert noeol_pages[-1]["scope"]["complete"] is True

    # Accounted preamble + signature alone do NOT make scope incomplete.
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

    complete, complete_raw = run(patch, *base_flags, "--max-bytes", "100000")
    assert complete["delivery_complete"] is True
    assert complete["sections"][0]["section_final"] is True
    assert (
        run(patch, *base_flags, "--max-bytes", str(len(complete_raw)))[1]
        == complete_raw
    )

    narrow = 2200 if text else 1500
    pages = _follow_bytes(run, patch, *base_flags, budget=narrow)
    assert len(pages) >= 4
    assert any(not p["sections"][0]["section_final"] for p in pages[:-1])
    assert pages[-1]["sections"][-1]["section_final"] is True
    sections, _, _, _ = _reassemble_bytes(pages, sid)
    assert bytes(sections[1]["buf"]) == raw_sec
    run(patch, *base_flags, "--max-bytes", "900", error="Byte budget")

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
    final_body_page = next(
        p for p in pages if any(s["section_final"] for s in p["sections"])
    )
    assert final_body_page["delivery_complete"] is False
    assert final_body_page["continuation"] is not None
    assert pages[-1]["sections"] == []
    assert pages[-1]["delivery_complete"] is True
    assert pages[-1]["scope"]["omissions"] == 12
    assert pages[-1]["scope"]["complete"] is False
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

    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    assert cursor[0] == 2
    sec1_len = len(sec1)
    for bad_pos in (
        [0, 0],
        [0, -1],
        [0, sec1_len],
        [0, sec1_len + 1],
        [2, 1],
        [3, 1],
        [4, 0],
        [-1, 0],
        [True, 0],
        [0, True],
        [0, 1.5],
        1,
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

    # --bytes works without --paths (defaulting to unknown), so using git sid mismatches.
    unk_inv, _ = run(patch, "--inventory")
    ok_unk, _ = run(
        patch,
        "--bytes",
        "--expect-id",
        unk_inv["snapshot_id"],
        "--section-id",
        "1",
    )
    assert ok_unk["settings"]["paths"] == "unknown"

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
        error="Expected snapshot ID",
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


def _follow_section_text(run, patch, *flags, budget=20000):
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


def _reassemble_section_text(pages, expected_snapshot_id, expected_decoding):
    hunks = []
    for page in pages:
        assert page["projection"] == "text"
        assert page["snapshot_id"] == expected_snapshot_id
        assert page["patch_verified"] is True
        assert page["decoding"] == expected_decoding
        for hunk in page["hunks"]:
            if hunk["line_offset"] == 0:
                hunks.append({**hunk, "lines": list(hunk["lines"])})
            else:
                prev = hunks[-1]
                assert not prev["hunk_final"]
                assert prev["hunk_index"] == hunk["hunk_index"]
                assert len(prev["lines"]) == hunk["line_offset"]
                prev["lines"].extend(hunk["lines"])
                prev["hunk_final"] = hunk["hunk_final"]
    assert all(h["hunk_final"] is True for h in hunks)
    return hunks


def test_section_text_mixed_encoding_fixture_and_uniform_overrides(run):
    patch = DATA / "mixed_encoding" / "mixed.patch"
    raw_patch = patch.read_bytes()
    inv, _ = run(patch, "--paths", "literal", "--inventory")
    sid = inv["snapshot_id"]
    assert [s["text_decodability"] for s in inv["sections"]] == [
        "decodable",
        "undecodable",
        "undecodable",
    ]

    # Section 1 (UTF-8) decodes cleanly under default mode.
    sec1, raw_out1 = run(
        patch,
        "--section-text",
        "--paths",
        "literal",
        "--expect-id",
        sid,
        "--section-id",
        "1",
    )
    assert "\ufffd" not in raw_out1.decode("utf-8")
    assert sec1["projection"] == "text"
    assert sec1["decoding"] == {
        "mode": "default",
        "old_encoding": "utf-8",
        "new_encoding": "utf-8",
    }
    assert sec1["section"]["text_decodability"] == "decodable"
    assert sec1["delivery_complete"] is True and sec1["continuation"] is None
    assert len(sec1["hunks"]) == 1
    h1 = sec1["hunks"][0]
    assert h1["hunk_index"] == 1 and h1["line_offset"] == 0 and h1["hunk_final"] is True
    assert [
        (
            ln["operation"],
            ln["old_line"],
            ln["new_line"],
            ln["status"],
            ln["text"],
            ln["reason"],
        )
        for ln in h1["lines"]
    ] == [
        ("remove", 1, None, "decoded", "old", None),
        ("add", None, 1, "decoded", "café", None),
    ]
    for ln, expected_bytes in zip(h1["lines"], (b"old", "café".encode()), strict=True):
        assert raw_patch[ln["span"]["start"] : ln["span"]["end"]] == expected_bytes
        assert ln["terminator"] == "lf"
        assert ln["no_newline_old"] is False and ln["no_newline_new"] is False

    # Sections 2 and 3 flag non-UTF-8 added lines as undecodable with exact spans, zero U+FFFD.
    for section_id, expected_added in (
        (2, "“price €”".encode("cp1252")),
        (3, "日本語".encode("shift_jis")),
    ):
        res, raw_out = run(
            patch,
            "--section-text",
            "--paths",
            "literal",
            "--expect-id",
            sid,
            "--section-id",
            str(section_id),
        )
        assert "\ufffd" not in raw_out.decode("utf-8")
        assert res["section"]["text_decodability"] == "undecodable"
        lines = res["hunks"][0]["lines"]
        assert lines[0]["status"] == "decoded" and lines[0]["text"] == "old"
        assert lines[1]["operation"] == "add"
        assert lines[1]["old_line"] is None and lines[1]["new_line"] == 1
        assert lines[1]["status"] == "undecodable"
        assert lines[1]["text"] is None
        assert lines[1]["reason"] == "undecodable_bytes"
        assert (
            raw_patch[lines[1]["span"]["start"] : lines[1]["span"]["end"]]
            == expected_added
        )

    # Uniform --content-encoding decodes sections 2 and 3 while keeping section.text_decodability anchored.
    sec2_cp, _ = run(
        patch,
        "--section-text",
        "--paths",
        "literal",
        "--expect-id",
        sid,
        "--section-id",
        "2",
        "--content-encoding",
        "windows-1252",
    )
    assert sec2_cp["decoding"] == {
        "mode": "uniform",
        "old_encoding": "cp1252",
        "new_encoding": "cp1252",
    }
    assert sec2_cp["section"]["text_decodability"] == "undecodable"
    assert sec2_cp["hunks"][0]["lines"][1]["status"] == "decoded"
    assert sec2_cp["hunks"][0]["lines"][1]["text"] == "“price €”"

    sec3_sjis, _ = run(
        patch,
        "--section-text",
        "--paths",
        "literal",
        "--expect-id",
        sid,
        "--section-id",
        "3",
        "--content-encoding",
        "shift_jis",
    )
    assert sec3_sjis["decoding"] == {
        "mode": "uniform",
        "old_encoding": "shift_jis",
        "new_encoding": "shift_jis",
    }
    assert sec3_sjis["section"]["text_decodability"] == "undecodable"
    assert sec3_sjis["hunks"][0]["lines"][1]["status"] == "decoded"
    assert sec3_sjis["hunks"][0]["lines"][1]["text"] == "日本語"


def test_section_text_split_encodings_and_context_ambiguity(tmp_path, run):
    # cp1252 -> utf-8 with ASCII context, non-UTF-8 context, and old/new changes.
    cp_to_utf8 = tmp_path / "cp_to_utf8.patch"
    cp_to_utf8.write_bytes(
        b"diff --git a/doc.txt b/doc.txt\n"
        b"--- a/doc.txt\n+++ b/doc.txt\n"
        b"@@ -1,3 +1,3 @@\n"
        b" ascii context\n"
        b"-" + "“price €”".encode("cp1252") + b"\n"
        b"+" + "“price €”".encode() + b"\n"
        b" \x93ctx\n"
    )
    inv, _ = run(cp_to_utf8, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]

    split_utf8, _ = run(
        cp_to_utf8,
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--old-encoding",
        "cp1252",
        "--new-encoding",
        "utf-8",
    )
    assert split_utf8["decoding"] == {
        "mode": "split",
        "old_encoding": "cp1252",
        "new_encoding": "utf-8",
    }
    lines = split_utf8["hunks"][0]["lines"]
    assert [
        (ln["operation"], ln["status"], ln["text"], ln["reason"]) for ln in lines
    ] == [
        ("context", "decoded", "ascii context", None),
        ("remove", "decoded", "“price €”", None),
        ("add", "decoded", "“price €”", None),
        ("context", "undecodable", None, "undecodable_bytes"),
    ]

    # cp1252 vs iso8859-1 both strictly decode 0x93 to different code points -> ambiguous_context_encoding.
    split_ambig, _ = run(
        cp_to_utf8,
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        "--old-encoding",
        "cp1252",
        "--new-encoding",
        "iso8859-1",
    )
    ambig_lines = split_ambig["hunks"][0]["lines"]
    assert (
        ambig_lines[0]["status"] == "decoded"
        and ambig_lines[0]["text"] == "ascii context"
    )
    assert ambig_lines[3]["status"] == "undecodable"
    assert ambig_lines[3]["text"] is None
    assert ambig_lines[3]["reason"] == "ambiguous_context_encoding"

    # shift_jis -> utf-8 split decoding.
    sjis_to_utf8 = tmp_path / "sjis_to_utf8.patch"
    sjis_to_utf8.write_bytes(
        b"diff --git a/jp.txt b/jp.txt\n"
        b"--- a/jp.txt\n+++ b/jp.txt\n"
        b"@@ -1,3 +1,3 @@\n"
        b" header\n"
        b"-" + "日本語".encode("shift_jis") + b"\n"
        b"+" + "日本語".encode() + b"\n"
        b" " + "東京".encode("shift_jis") + b"\n"
    )
    sjis_inv, _ = run(sjis_to_utf8, "--paths", "git", "--inventory")
    sjis_res, _ = run(
        sjis_to_utf8,
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        sjis_inv["snapshot_id"],
        "--section-id",
        "1",
        "--old-encoding",
        "shift_jis",
        "--new-encoding",
        "utf-8",
    )
    assert [
        (ln["operation"], ln["status"], ln["text"], ln["reason"])
        for ln in sjis_res["hunks"][0]["lines"]
    ] == [
        ("context", "decoded", "header", None),
        ("remove", "decoded", "日本語", None),
        ("add", "decoded", "日本語", None),
        ("context", "undecodable", None, "undecodable_bytes"),
    ]


def test_section_text_terminators_empty_spans_and_no_newline(tmp_path, run):
    p1 = tmp_path / "annotated.patch"
    p1_bytes = (
        b"diff --git a/endings.txt b/endings.txt\n"
        b"--- a/endings.txt\n+++ b/endings.txt\n"
        b"@@ -1,4 +1,4 @@\n"
        b" ctx_lf\n"
        b"-rem_crlf\r\n"
        b"+\n"
        b" \n"
        b"-old_no_nl\n"
        b"\\ No newline at end of file\n"
        b"+foo\r\n"
        b"\\ No newline at end of file\n"
    )
    p1.write_bytes(p1_bytes)
    inv1, _ = run(p1, "--paths", "git", "--inventory")
    res1, _ = run(
        p1,
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        inv1["snapshot_id"],
        "--section-id",
        "1",
    )
    lines1 = res1["hunks"][0]["lines"]
    assert [
        (
            ln["operation"],
            ln["old_line"],
            ln["new_line"],
            ln["text"],
            ln["terminator"],
            ln["no_newline_old"],
            ln["no_newline_new"],
        )
        for ln in lines1
    ] == [
        ("context", 1, 1, "ctx_lf", "lf", False, False),
        ("remove", 2, None, "rem_crlf", "crlf", False, False),
        ("add", None, 2, "", "lf", False, False),
        ("context", 3, 3, "", "lf", False, False),
        ("remove", 4, None, "old_no_nl", "none", True, False),
        ("add", None, 4, "foo\r", "none", False, True),
    ]
    assert lines1[2]["span"]["start"] == lines1[2]["span"]["end"]
    assert lines1[3]["span"]["start"] == lines1[3]["span"]["end"]
    assert (
        p1_bytes[lines1[1]["span"]["start"] : lines1[1]["span"]["end"]] == b"rem_crlf"
    )
    assert p1_bytes[lines1[5]["span"]["start"] : lines1[5]["span"]["end"]] == b"foo\r"

    p2 = tmp_path / "unterminated_eof.patch"
    p2_bytes = (
        b"diff --git a/eof.txt b/eof.txt\n"
        b"--- a/eof.txt\n+++ b/eof.txt\n"
        b"@@ -1 +1 @@\n"
        b"-old\n"
        b"+eof_no_nl"
    )
    p2.write_bytes(p2_bytes)
    inv2, _ = run(p2, "--paths", "git", "--inventory")
    res2, _ = run(
        p2,
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        inv2["snapshot_id"],
        "--section-id",
        "1",
    )
    eof_line = res2["hunks"][0]["lines"][1]
    assert eof_line["text"] == "eof_no_nl"
    assert eof_line["terminator"] == "none"
    assert eof_line["no_newline_old"] is False and eof_line["no_newline_new"] is False
    assert p2_bytes[eof_line["span"]["start"] : eof_line["span"]["end"]] == b"eof_no_nl"


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
def test_section_text_utf16_utf32_transport_and_override_rejection(
    tmp_path, run, codec
):
    text_patch = (
        "diff --git a/uni.txt b/uni.txt\n"
        "--- a/uni.txt\n+++ b/uni.txt\n"
        "@@ -1,2 +1,3 @@\n"
        "-café\r\n"
        "+\n"
        "+日本語\n"
        "-old\n"
        "\\ No newline at end of file\n"
        "+bar\r\n"
        "\\ No newline at end of file\n"
    )
    raw = text_patch.encode(codec)
    patch = tmp_path / f"{codec}.patch"
    patch.write_bytes(raw)
    inv, _ = run(patch, "--paths", "git", "--encoding", codec, "--inventory")
    sid = inv["snapshot_id"]

    res, _ = run(
        patch,
        "--section-text",
        "--paths",
        "git",
        "--encoding",
        codec,
        "--expect-id",
        sid,
        "--section-id",
        "1",
    )
    assert res["decoding"] == {
        "mode": "default",
        "old_encoding": codec,
        "new_encoding": codec,
    }
    lines = res["hunks"][0]["lines"]
    assert [
        (ln["text"], ln["terminator"], ln["no_newline_old"], ln["no_newline_new"])
        for ln in lines
    ] == [
        ("café", "crlf", False, False),
        ("", "lf", False, False),
        ("日本語", "lf", False, False),
        ("old", "none", True, False),
        ("bar\r", "none", False, True),
    ]
    assert lines[1]["span"]["start"] == lines[1]["span"]["end"]
    assert (
        raw[lines[0]["span"]["start"] : lines[0]["span"]["end"]].decode(codec) == "café"
    )
    assert (
        raw[lines[2]["span"]["start"] : lines[2]["span"]["end"]].decode(codec)
        == "日本語"
    )
    assert (
        raw[lines[4]["span"]["start"] : lines[4]["span"]["end"]].decode(codec)
        == "bar\r"
    )

    for extra in (
        ("--content-encoding", "utf-8"),
        ("--old-encoding", "utf-8", "--new-encoding", "utf-8"),
    ):
        run(
            patch,
            "--section-text",
            "--paths",
            "git",
            "--encoding",
            codec,
            "--expect-id",
            sid,
            "--section-id",
            "1",
            *extra,
            error="Per-section encoding overrides are not supported for UTF-16 or UTF-32 transport patches",
        )


def test_section_text_non_text_sections_and_programmatic_guards(tmp_path, run):
    from dataclasses import replace

    from src.comparison import EMPTY_BLOBS
    from src.lookup import Selection, lookup_text, parse_provenance, read_evidence

    empty_sha1 = EMPTY_BLOBS["sha1"]
    patch = tmp_path / "non_text.patch"
    patch.write_bytes(
        (
            "diff --git a/img.bin b/img.bin\nBinary files a/img.bin and b/img.bin differ\n"
            "diff --git a/sub b/sub\nindex 1111111..2222222 160000\n--- a/sub\n+++ b/sub\n"
            "@@ -1 +1 @@\n-Subproject commit 1111111\n+Subproject commit 2222222\n"
            "diff --git a/unconf.txt b/unconf.txt\nnew file mode 100644\nindex 0000000..aaaaaaa\n"
            f"diff --git a/empty_add.txt b/empty_add.txt\nnew file mode 100644\nindex {'0' * 40}..{empty_sha1}\n"
            f"diff --git a/empty_del.txt b/empty_del.txt\ndeleted file mode 100644\nindex {empty_sha1}..{'0' * 40}\n"
            "diff --git a/old.txt b/new.txt\nsimilarity index 100%\nrename from old.txt\nrename to new.txt\n"
            "diff --git a/src.txt b/dst.txt\nsimilarity index 100%\ncopy from src.txt\ncopy to dst.txt\n"
            "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"
        ).encode()
    )
    inv, _ = run(patch, "--paths", "git", "--git-object-format", "sha1", "--inventory")
    sid = inv["snapshot_id"]
    assert len(inv["sections"]) == 8

    for section_id in range(1, 9):
        res, raw_out = run(
            patch,
            "--section-text",
            "--paths",
            "git",
            "--git-object-format",
            "sha1",
            "--expect-id",
            sid,
            "--section-id",
            str(section_id),
        )
        assert res["section"]["text_decodability"] == "not_applicable"
        assert res["hunks"] == []
        assert res["delivery_complete"] is True
        assert res["continuation"] is None
        assert b"Subproject commit" not in raw_out

        run(
            patch,
            "--section-text",
            "--paths",
            "git",
            "--git-object-format",
            "sha1",
            "--expect-id",
            sid,
            "--section-id",
            str(section_id),
            "--continuation",
            "invalid.token",
            error="Invalid continuation",
        )

    # Programmatic fail-closed guards on direct lookup_text callers bypassing normalize_selection.
    text_patch = tmp_path / "one.patch"
    text_patch.write_bytes(section("a.txt").encode())
    verified = read_evidence(
        str(text_patch),
        "auto",
        "git",
        "unknown",
        parse_provenance(None, None, None, None),
    )
    snap_id = verified.comparison.snapshot_id

    def enc(d: dict) -> bytes:
        return json.dumps(d).encode() + b"\n"

    with pytest.raises(ValueError, match="Unknown section ID"):
        lookup_text(
            verified,
            Selection(False, (), (True,)),  # type: ignore[arg-type]
            response_version=1,
            text=False,
            max_bytes=20000,
            continuation=None,
            encode_response=enc,
            expected_id=snap_id,
        )

    assert verified.evidence is not None
    bad_len_verified = replace(verified, evidence=replace(verified.evidence, hunks=()))
    with pytest.raises(
        ValueError, match="Comparison evidence hunks do not match sections"
    ):
        lookup_text(
            bad_len_verified,
            Selection(False, (), (1,)),
            response_version=1,
            text=False,
            max_bytes=20000,
            continuation=None,
            encode_response=enc,
            expected_id=snap_id,
        )

    missing_hunk_verified = replace(
        verified, evidence=replace(verified.evidence, hunks=((),))
    )
    with pytest.raises(ValueError, match="Missing hunk evidence for section"):
        lookup_text(
            missing_hunk_verified,
            Selection(False, (), (1,)),
            response_version=1,
            text=False,
            max_bytes=20000,
            continuation=None,
            encode_response=enc,
            expected_id=snap_id,
        )


@pytest.mark.parametrize("text", [False, True])
def test_section_text_pagination_reassembly_and_cursor_binding(tmp_path, run, text):
    from dataclasses import asdict

    from src.lookup import Selection, _digest, parse_provenance, read_evidence

    hunks_bytes = b"".join(
        f"@@ -{i * 10},2 +{i * 10},2 @@\n".encode()
        + f" context line {i}\n".encode()
        + f"-old line {i} ".encode()
        + b"\x93price \x80\x94\n"
        + f"+new line {i} café\n".encode()
        for i in range(1, 7)
    )
    sec1 = (
        b"diff --git a/multi.txt b/multi.txt\n--- a/multi.txt\n+++ b/multi.txt\n"
        + hunks_bytes
    )
    sec2 = section("other.txt").encode()
    patch = tmp_path / "paged_text.patch"
    patch.write_bytes(sec1 + sec2)

    inv, _ = run(patch, "--paths", "git", "--inventory")
    sid = inv["snapshot_id"]
    base_flags = [
        "--section-text",
        "--paths",
        "git",
        "--expect-id",
        sid,
        "--section-id",
        "1",
        *(("--text",) if text else ()),
    ]

    complete, complete_raw = run(patch, *base_flags, "--max-bytes", "200000")
    assert complete["delivery_complete"] is True
    assert len(complete["hunks"]) == 6
    assert (
        run(patch, *base_flags, "--max-bytes", str(len(complete_raw)))[1]
        == complete_raw
    )
    # Exact boundary below complete size triggers pagination cleanly (final-page tokenless fit).
    split_first, split_raw = run(
        patch, *base_flags, "--max-bytes", str(len(complete_raw) - 1)
    )
    assert len(split_raw) <= len(complete_raw) - 1
    assert split_first["delivery_complete"] is False and split_first["continuation"]
    split_last, _ = run(
        patch,
        *base_flags,
        "--max-bytes",
        str(len(complete_raw) - 1),
        "--continuation",
        split_first["continuation"],
    )
    assert (
        split_last["delivery_complete"] is True and split_last["continuation"] is None
    )
    assert (
        _reassemble_section_text([split_first, split_last], sid, complete["decoding"])
        == complete["hunks"]
    )

    budget = 3400 if text else 1750
    pages = _follow_section_text(run, patch, *base_flags, budget=budget)
    assert len(pages) >= 3
    assert any(not hunk["hunk_final"] for page in pages[:-1] for hunk in page["hunks"])
    reassembled = _reassemble_section_text(pages, sid, complete["decoding"])
    assert reassembled == complete["hunks"]
    run(patch, *base_flags, "--max-bytes", "100", error="Byte budget")

    token = pages[0]["continuation"]
    assert token

    # Changing any query parameter invalidates the continuation.
    for changed in [
        [*base_flags, "--content-encoding", "cp1252", "--max-bytes", str(budget)],
        [
            *base_flags,
            "--old-encoding",
            "cp1252",
            "--new-encoding",
            "utf-8",
            "--max-bytes",
            str(budget),
        ],
        [
            "--section-text",
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--section-id",
            "2",
            *(("--text",) if text else ()),
            "--max-bytes",
            str(budget),
        ],
        [*base_flags, "--max-bytes", str(budget + 1)],
        [
            "--section-text",
            "--paths",
            "git",
            "--expect-id",
            sid,
            "--section-id",
            "1",
            *([] if text else ["--text"]),
            "--max-bytes",
            str(budget),
        ],
    ]:
        run(patch, *changed, "--continuation", token, error="Invalid continuation")

    # Retired CURSOR_VERSION=1 and invalid positions fail closed.
    encoded, _ = token.split(".")
    cursor = json.loads(base64.urlsafe_b64decode(encoded))
    assert cursor[0] == 2
    for ver, pos in (
        (1, cursor[2]),
        (2, 0),
        (2, 18),
        (2, 999),
        (2, True),
        (2, 1.5),
    ):
        data = json.dumps([ver, cursor[1], pos], separators=(",", ":")).encode()
        bad = (
            base64.urlsafe_b64encode(data).decode()
            + "."
            + hashlib.sha256(data).hexdigest()
        )
        run(
            patch,
            *base_flags,
            "--max-bytes",
            str(budget),
            "--continuation",
            bad,
            error="Invalid continuation",
        )

    # Forged CURSOR_VERSION=2 token whose binding hashed parser_compatibility=2 fails closed.
    verified = read_evidence(
        str(patch), "auto", "git", "unknown", parse_provenance(None, None, None, None)
    )
    forged_binding = _digest(
        {
            "binding_version": 2,
            "operation": "lookup",
            "projection": "text",
            "response_version": 1,
            "parser_compatibility": 2,
            "snapshot_id": sid,
            "settings": asdict(verified.comparison.facts.settings),
            "selection": asdict(Selection(False, (), (1,))),
            "expected_id": sid,
            "patch_verified": True,
            "text": text,
            "max_bytes": budget,
            "decoding": complete["decoding"],
        }
    )
    forged_data = json.dumps(
        [2, forged_binding, cursor[2]], separators=(",", ":")
    ).encode()
    forged_token = (
        base64.urlsafe_b64encode(forged_data).decode()
        + "."
        + hashlib.sha256(forged_data).hexdigest()
    )
    run(
        patch,
        *base_flags,
        "--max-bytes",
        str(budget),
        "--continuation",
        forged_token,
        error="Invalid continuation",
    )

    # Mutating patch bytes fails closed before continuation reuse.
    patch.write_bytes(
        patch.read_bytes().replace(b"context line 1", b"CONTEXT LINE 1", 1)
    )
    run(
        patch,
        *base_flags,
        "--max-bytes",
        str(budget),
        "--continuation",
        token,
        error="Expected snapshot ID",
    )
