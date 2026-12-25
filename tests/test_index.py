"""Caller-owned comparison publication and independent readers."""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src import comparison, index, lookup
from src.cli import main

DATA = Path(__file__).parent / "test_data"


def section(
    name, body="@@ -1 +1 @@\n-distinctive deleted text\n+distinctive added text\n"
):
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{body}"


@pytest.fixture
def invoke(capsysbinary):
    def run(operation, *args, error=None):
        status = main([operation, *map(str, args)])
        output = capsysbinary.readouterr()
        if error:
            assert status == 1 and not output.out
            assert error.encode() in output.err, output.err
            return None
        assert status == 0 and not output.err, output.err
        result = json.loads(output.out)
        assert result["response_version"] == 1 and result["operation"] == operation
        return result["result"]

    return run


@pytest.fixture
def patch(tmp_path):
    path = tmp_path / "patch.diff"
    path.write_bytes(section("one").encode())
    return path


def test_literal_relative_tilde_and_home_are_distinct(tmp_path, monkeypatch, invoke):
    home = tmp_path / "home"
    local = tmp_path / "~"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for directory, name in [(home, "home"), (local, "local")]:
        directory.mkdir()
        (directory / "p").write_bytes(section(name).encode())

    for prefix, name in [("~/", "home"), ("./~/", "local")]:
        path, dest = prefix + "p", prefix + "s"
        direct = invoke("lookup", "--patch", path, "--inventory")
        assert direct["sections"][0]["new_path"] == name
        receipt = invoke("index", "--patch", path, "--out", dest)
        assert receipt["snapshot_id"] == direct["snapshot_id"]
        info = invoke("info", "--file", dest, "--verify-patch", path)
        assert info["patch_verified"] and info["snapshot_id"] == direct["snapshot_id"]
        assert (
            invoke("lookup", "--file", dest, "--verify-patch", path, "--inventory")
            == direct
        )
    invoke("info", "--file", "./~/s", "--verify-patch", "~/p", error="Patch digest")


@pytest.mark.parametrize("suffix", ["", section("next")], ids=["eof", "next-section"])
def test_truncated_mode_and_content_change(tmp_path, invoke, suffix):
    patch = tmp_path / "truncated.diff"
    patch.write_bytes(
        (
            "diff --git a/x b/x\nold mode 100644\nnew mode 100755\n"
            "index 3936cee6..61c741bf\n" + suffix
        ).encode()
    )
    dest = tmp_path / "comparison.json"
    error = "Git index metadata indicates missing edits"
    invoke("lookup", "--patch", patch, "--path", "x", error=error)
    invoke("index", "--patch", patch, "--out", dest, error=error)
    assert not dest.exists()


def test_mode_only_and_mode_with_content_changes(tmp_path, invoke):
    patch = tmp_path / "mode.diff"
    patch.write_bytes(
        b"diff --git a/x b/x\nold mode 100644\nnew mode 100755\nindex 3936cee6..3936cee6\n"
        b"diff --git a/y b/y\nold mode 100644\nnew mode 100755\nindex 3936cee6..61c741bf\n"
        b"--- a/y\n+++ b/y\n@@ -1 +1 @@\n-old\n+new\n"
        b"diff --git a/z b/z\nold mode 100644\nnew mode 100755\nindex 3936cee6..61c741bf\n"
        b"Binary files a/z and b/z differ\n"
    )
    dest = tmp_path / "comparison.json"
    invoke("index", "--patch", patch, "--out", dest)
    for source in [("--patch", patch), ("--file", dest)]:
        result = invoke("lookup", *source, "--path", "x", "--path", "y", "--path", "z")
        mode, text, binary = result["sections"]
        assert mode["kind"] == "mode" and mode["edits"] == []
        assert text["kind"] == "modify" and len(text["edits"]) == 1
        assert binary["reason"] == "binary" and binary["edits"] is None


def test_omitted_deletion_body_preserves_inventory(tmp_path, invoke):
    patch = tmp_path / "irreversible.diff"
    patch.write_bytes(
        (
            section("one")
            + "diff --git a/gone b/gone\ndeleted file mode 100644\nindex 3be1f41..0000000\n"
            + section("three")
        ).encode()
    )
    dest = tmp_path / "comparison.json"
    receipt = invoke("index", "--patch", patch, "--out", dest)
    assert receipt["counts"] == {"sections": 3, "edit_blocks": 2, "omissions": 1}
    info = invoke("info", "--file", dest)
    assert info["omissions_by_reason"] == {"unconfirmed_empty_file": 1}
    for source in [("--patch", patch), ("--file", dest)]:
        result = invoke("lookup", *source, "--path", "gone")
        assert result["scope"] == {"sections": 3, "omissions": 1, "complete": False}
        assert result["omissions"] == [
            {"section_id": 2, "reason": "unconfirmed_empty_file"}
        ]
        (gone,) = result["sections"]
        assert (gone["id"], gone["old_path"], gone["new_path"]) == (2, "gone", None)
        assert gone["coordinate_status"] == "unavailable" and gone["edits"] is None


def test_overlapping_binary_path_separator(tmp_path, invoke):
    patch = tmp_path / "binary.diff"
    patch.write_bytes(
        (
            section("one")
            + "diff --git a/x and b/x and\nBinary files a/x and and b/x and differ\n"
            + section("three")
        ).encode()
    )
    dest = tmp_path / "comparison.json"
    invoke("index", "--patch", patch, "--out", dest)
    for source in [("--patch", patch), ("--file", dest)]:
        result = invoke(
            "lookup", *source, "--path", "one", "--path", "x and", "--path", "three"
        )
        assert result["scope"] == {"sections": 3, "omissions": 0, "complete": True}
        one, binary, three = result["sections"]
        assert one["edits"] == three["edits"] and one["edits"]
        assert binary["id"] == 2 and binary["old_path"] == binary["new_path"] == "x and"
        assert (
            binary["binary"]
            and binary["reason"] == "binary"
            and binary["edits"] is None
        )


def test_discovery_and_private_receipt(patch, tmp_path, invoke):
    info = invoke("info")
    assert {"index", "info", "lookup"} <= set(info["operations"])
    assert info["response_version"] == info["parser_compatibility"] == 1
    assert info["readable_formats"] == info["writable_formats"] == [1]
    dest = tmp_path / "comparison.json"
    receipt = invoke(
        "index",
        "--patch",
        patch,
        "--out",
        dest,
        "--comparison-settings",
        '{"detail":"' + "x" * 3000 + '"}',
    )
    assert receipt["format_version"] == receipt["parser_compatibility"] == 1
    assert receipt["patch_sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
    assert receipt["counts"] == {"sections": 1, "edit_blocks": 1, "omissions": 0}
    assert len(json.dumps(receipt)) < 600
    raw = dest.read_bytes()
    assert (
        b"distinctive deleted text" not in raw and b"distinctive added text" not in raw
    )
    assert b"diff --git" not in raw and b"patch.diff" not in raw
    info = invoke("info", "--file", dest)
    assert all(info[key] == value for key, value in receipt.items())
    assert info["provenance"]["comparison_settings"] == {"detail": "x" * 3000}
    assert not info["patch_verified"]
    assert dest.read_bytes() == raw


def test_saved_without_patch_or_extractor(tmp_path, monkeypatch, invoke):
    path = tmp_path / "original.diff"
    path.write_bytes(
        (
            "diff --git a/old.py b/new.py\nrename from old.py\nrename to new.py\n"
            "--- a/old.py\n+++ b/new.py\n@@ -10,5 +10,4 @@\n keep\n-old\n+new\n keep\n-delete\n keep\n"
            + section("new.py")
            + section("new.py")
            + section("split", "@@ -0,0 +1,12 @@\n" + "+added\n" * 12)
            + "diff --git a/gone b/gone\ndeleted file mode 100644\n--- a/gone\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
            + "diff --git a/pic b/pic\nBinary files a/pic and b/pic differ\n"
            + "diff --git a/mode b/mode\nold mode 100644\nnew mode 100755\n"
            + "diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+new\n"
        ).encode()
    )
    provenance = [
        "--repository",
        "example/project",
        "--old-revision",
        "base",
        "--new-revision",
        "head",
        "--encoding",
        "utf8",
    ]
    dest = tmp_path / "record.json"
    receipt = invoke("index", "--patch", path, "--out", dest, *provenance)
    flags = [
        ["--inventory"],
        ["--inventory", "--text"],
        [
            "--path",
            "new.py",
            "--path",
            "old.py",
            "--section-id",
            "4",
            "--path",
            "gone",
            "--path",
            "pic",
            "--path",
            "mode",
            "--path",
            "new",
            "--path",
            "missing",
        ],
    ]
    direct = [invoke("lookup", "--patch", path, *provenance, *query) for query in flags]
    relocated = dest.rename(tmp_path / "moved.json")
    relocated_patch = path.rename(tmp_path / "moved.diff")

    def forbidden(*args, **kwargs):
        pytest.fail("A saved query must never extract patch facts")

    monkeypatch.setattr(lookup, "extract_comparison", forbidden)
    for query, expected in zip(flags, direct):
        assert (
            invoke(
                "lookup",
                "--file",
                relocated,
                "--expect-id",
                receipt["snapshot_id"],
                "--verify-patch",
                relocated_patch,
                *query,
            )
            == expected
        )
        assert invoke("lookup", "--file", relocated, *query) == {
            **expected,
            "patch_verified": False,
        }
    assert invoke("info", "--file", relocated, "--verify-patch", relocated_patch)[
        "patch_verified"
    ]
    relocated_patch.unlink()
    assert (
        invoke("lookup", "--file", relocated, "--inventory")["sections"]
        == direct[0]["sections"]
    )
    invoke(
        "info",
        "--file",
        relocated,
        "--verify-patch",
        relocated_patch,
        error="No such file",
    )


def test_react_saved_deletion(tmp_path, invoke):
    patch = DATA / "react_18.0_to_18.3.diff"
    dest = tmp_path / "react.json"
    invoke("index", "--patch", patch, "--out", dest)
    flags = ["--path", ".github/ISSUE_TEMPLATE/react_18.md"]
    direct = invoke("lookup", "--patch", patch, *flags)
    saved = invoke("lookup", "--file", dest, *flags)
    assert saved == {**direct, "patch_verified": False}
    assert saved["sections"][0]["edits"] == [
        {"old": {"start_line": 1, "end_line": 11}, "new": None}
    ]
    assert invoke("lookup", "--file", dest, "--inventory")["scope"] == direct["scope"]


def test_saved_unsupported_and_large_pages(tmp_path, invoke):
    patch = tmp_path / "mixed.diff"
    patch.write_bytes(
        (
            section(
                "one", "".join(f"@@ -{i} +{i} @@\n-old\n+new\n" for i in range(1, 301))
            )
            + "diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
            + section("three")
        ).encode()
    )
    dest = tmp_path / "prepared.json"
    receipt = invoke("index", "--patch", patch, "--out", dest)
    assert receipt["counts"] == {"sections": 3, "edit_blocks": 301, "omissions": 1}
    info = invoke("info", "--file", dest)
    assert info["scope"] == {"sections": 3, "omissions": 1, "complete": False}
    assert info["omissions_by_reason"] == {"unsupported_gitlink": 1}
    inventory = invoke("lookup", "--file", dest, "--inventory")
    assert [s["id"] for s in inventory["sections"]] == [1, 2, 3]
    assert inventory == {
        **invoke("lookup", "--patch", patch, "--inventory"),
        "patch_verified": False,
    }
    selection = [
        "--section-id",
        "1",
        "--path",
        "lib",
        "--section-id",
        "2",
        "--section-id",
        "3",
        "--path",
        "missing",
    ]
    flags = [*selection, "--max-bytes", "1700"]
    constraints = ["--expect-id", receipt["snapshot_id"], "--verify-patch", patch]
    page = invoke("lookup", "--file", dest, *flags, *constraints)
    token = page["continuation"]
    assert token
    for changed in (
        ["--expect-id", receipt["snapshot_id"]],
        ["--verify-patch", patch],
        [],
    ):
        invoke(
            "lookup",
            "--file",
            dest,
            *flags,
            *changed,
            "--continuation",
            token,
            error="Invalid continuation",
        )
    direct = invoke("lookup", "--patch", patch, *selection, "--max-bytes", "1000000")
    edits, misses, omissions, ids = [], [], [], []
    while True:
        for section_record in page["sections"]:
            if section_record["id"] == 1:
                assert section_record["edit_offset"] == len(edits)
                edits.extend(section_record["edits"])
            else:
                ids.append(section_record["id"])
        misses.extend(page["missing_paths"])
        omissions.extend(page["omissions"])
        if page["delivery_complete"]:
            assert not page["scope"]["complete"]
            break
        page = invoke(
            "lookup",
            "--file",
            dest,
            *flags,
            *constraints,
            "--continuation",
            page["continuation"],
        )
    assert edits == direct["sections"][0]["edits"]
    assert ids == [2, 3] and misses == ["missing"]
    assert omissions == [{"section_id": 2, "reason": "unsupported_gitlink"}]


@pytest.mark.parametrize("operation,extra", [("info", []), ("lookup", ["--inventory"])])
def test_identity_verification_and_stale_bytes(
    patch, tmp_path, invoke, operation, extra
):
    dest = tmp_path / "prepared.json"
    receipt = invoke("index", "--patch", patch, "--out", dest)
    saved = invoke(operation, "--file", dest, *extra)
    assert saved["provenance"] == dict.fromkeys(
        ("repository", "old_revision", "new_revision", "comparison_settings")
    )
    assert not saved["patch_verified"]
    for i, flags in enumerate(
        (
            ("--repository", "other"),
            ("--old-revision", "other"),
            ("--new-revision", "other"),
            ("--encoding", "utf8"),
        )
    ):
        other = tmp_path / f"other{i}.json"
        different = invoke("index", "--patch", patch, "--out", other, *flags)
        assert different["snapshot_id"] != receipt["snapshot_id"]
        invoke(
            operation,
            "--file",
            other,
            *extra,
            "--expect-id",
            receipt["snapshot_id"],
            error="Expected snapshot ID",
        )
    before = patch.stat()
    patch.write_bytes(patch.read_bytes().replace(b"deleted", b"DELETED"))
    os.utime(patch, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (
        patch.stat().st_size == before.st_size
        and patch.stat().st_mtime_ns == before.st_mtime_ns
    )
    invoke(
        operation, "--file", dest, *extra, "--verify-patch", patch, error="Patch digest"
    )
    assert invoke(operation, "--file", dest, *extra) == saved


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


@pytest.mark.parametrize("operation,extra", [("info", []), ("lookup", ["--inventory"])])
def test_reject_invalid_storage(patch, tmp_path, invoke, operation, extra):
    dest = tmp_path / "prepared.json"
    invoke("index", "--patch", patch, "--out", dest)
    original = dest.read_bytes()
    for bad in (
        original[:-1],
        original + b"\n",
        original.replace(b'"omissions":0', b'"omissions":0,"omissions":0', 1),
        original.replace(b'"one"', b'"two"', 1),
    ):
        dest.write_bytes(bad)
        invoke(
            operation,
            "--file",
            dest,
            *extra,
            error="saved comparison"
            if bad != original.replace(b'"one"', b'"two"', 1)
            else "integrity mismatch",
        )
    mutations = [
        (("format_version",), 2, "Unsupported saved comparison format"),
        (("format_version",), True, "Unsupported saved comparison format"),
        (("parser_compatibility",), 2, "Unsupported parser compatibility"),
        (("facts", "parser_compatibility"), True, "Unsupported parser compatibility"),
        (("facts", "sections", 0, "id"), True, "section ID"),
        (("facts", "sections", 0, "old_path"), 7, "section path"),
        (("facts", "sections", 0, "new_path"), None, "section sides"),
        (
            ("facts", "sections", 0, "coordinate_status"),
            "unavailable",
            "coordinate outcome",
        ),
        (("facts", "sections", 0, "binary"), 0, "binary flag"),
        (
            ("facts", "sections", 0, "edits", 0, "old", "start_line"),
            False,
            "line range",
        ),
        (("facts", "omissions"), 1, "omission count"),
        (("counts", "edit_blocks"), True, "Invalid counts"),
        (("facts", "sections", 0, "edits", 0, "old", "end_line"), 0, "line range"),
        (("snapshot_id",), "0" * 64, "identity mismatch"),
    ]
    for path, value, error in mutations:
        record = json.loads(original)
        current = record
        for key in path[:-1]:
            current = current[key]
        current[path[-1]] = value
        record.pop("integrity")
        record["integrity"] = hashlib.sha256(canonical(record)).hexdigest()
        dest.write_bytes(canonical(record))
        invoke(operation, "--file", dest, *extra, error=error)


def test_publication_collision_and_failure(patch, tmp_path, monkeypatch, invoke):
    dest = tmp_path / "prepared.json"
    original = patch.read_bytes()
    invoke("index", "--patch", patch, "--out", patch, error="already exists")
    assert patch.read_bytes() == original
    dest.write_bytes(b"existing")
    invoke("index", "--patch", patch, "--out", dest, error="already exists")
    assert dest.read_bytes() == b"existing"
    dest.unlink()
    malformed = tmp_path / "malformed.diff"
    malformed.write_bytes(b"not a patch")
    invoke("index", "--patch", malformed, "--out", dest, error="Unrecognized")
    assert not dest.exists()

    def interrupted(*args, **kwargs):
        raise OSError("simulated publication failure")

    monkeypatch.setattr(os, "link", interrupted)
    invoke(
        "index", "--patch", patch, "--out", dest, error="simulated publication failure"
    )
    assert not dest.exists() and not list(tmp_path.glob(".diffchunk-*"))


def test_empty_comparison(tmp_path, invoke):
    patch = tmp_path / "empty.diff"
    patch.write_bytes(b"")
    dest = tmp_path / "empty.json"
    receipt = invoke("index", "--patch", patch, "--out", dest)
    assert receipt["counts"] == {"sections": 0, "omissions": 0, "edit_blocks": 0}
    info = invoke("info", "--file", dest)
    assert info["scope"]["complete"] and info["omissions_by_reason"] == {}
    saved = invoke("lookup", "--file", dest, "--inventory")
    assert saved["sections"] == [] and saved["delivery_complete"]


def test_concurrent_publication_and_fresh_reader(patch, tmp_path):
    dest = tmp_path / "prepared.json"

    def run(*flags):
        return subprocess.run(
            [sys.executable, "-m", "src.main", "cli", *map(str, flags)],
            check=False,
            capture_output=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=30,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda _: run("index", "--patch", patch, "--out", dest), range(2)
            )
        )
    assert sorted(result.returncode for result in results) == [0, 1]
    winner = next(result for result in results if result.returncode == 0)
    loser = next(result for result in results if result.returncode == 1)
    assert not loser.stdout and b"already exists" in loser.stderr
    receipt = json.loads(winner.stdout)["result"]
    relocated = dest.rename(tmp_path / "relocated.json")
    patch.unlink()
    response = run(
        "lookup",
        "--file",
        relocated,
        "--expect-id",
        receipt["snapshot_id"],
        "--inventory",
    )
    assert response.returncode == 0 and not response.stderr
    assert (
        json.loads(response.stdout)["result"]["snapshot_id"] == receipt["snapshot_id"]
    )
    assert not list(tmp_path.glob(".diffchunk-*"))


def test_source_and_verification_flags(patch, tmp_path, invoke):
    dest = tmp_path / "prepared.json"
    invoke("index", "--patch", patch, "--out", dest)
    for flag, value in [("--verify-patch", patch), ("--expect-id", "id")]:
        invoke("info", flag, value, error="require --file")
        invoke(
            "lookup",
            "--patch",
            patch,
            "--inventory",
            flag,
            value,
            error="require --file",
        )
    for flag, value in [
        ("--encoding", "auto"),
        ("--repository", "r"),
        ("--old-revision", "o"),
        ("--new-revision", "n"),
        ("--comparison-settings", "{}"),
    ]:
        invoke(
            "lookup",
            "--file",
            dest,
            "--inventory",
            flag,
            value,
            error="require --patch",
        )


# Frozen format 1 fixture captured from the unchanged installed diffchunk-mcp 1.1.0 launcher:
# - Command: diffchunk-mcp cli index --patch legacy.diff --out legacy.json
#   --repository example/legacy --old-revision base110 --new-revision head110
#   --comparison-settings '{"mode":"legacy"}'
# - Resumed lookup: diffchunk-mcp cli lookup --file legacy.json
#   --expect-id 59d929722a1fdbb6629925e9b53e02b99edfdb730f6828a21ce88fdf7376e1cc
#   --verify-patch legacy.diff --path old.py --path app.py --path absent.py
#   --section-id 3 --max-bytes 1350 (compact JSON output, no --text)
LEGACY_110_PATCH = (
    b"diff --git a/old.py b/new.py\n"
    b"similarity index 75%\n"
    b"rename from old.py\n"
    b"rename to new.py\n"
    b"--- a/old.py\n"
    b"+++ b/new.py\n"
    b"@@ -10,5 +10,4 @@\n"
    b" keep\n"
    b"-old\n"
    b"+new\n"
    b" mid\n"
    b"-drop\n"
    b" end\n"
    b"diff --git a/app.py b/app.py\n"
    b"--- a/app.py\n"
    b"+++ b/app.py\n"
    b"@@ -1 +1 @@\n"
    b"-a\n"
    b"+b\n"
    b"diff --git a/gone.py b/gone.py\n"
    b"deleted file mode 100644\n"
    b"--- a/gone.py\n"
    b"+++ /dev/null\n"
    b"@@ -1 +0,0 @@\n"
    b"-bye\n"
)
LEGACY_110_SNAPSHOT_ID = (
    "59d929722a1fdbb6629925e9b53e02b99edfdb730f6828a21ce88fdf7376e1cc"
)
LEGACY_110_SAVED = (
    b'{"counts":{"edit_blocks":4,"omissions":0,"sections":3},"facts":{"omissions":0,'
    b'"parser_compatibility":1,"patch_sha256":"830027cbe659bfa3624c251385477b2a966f340cbb8b3b9db372b4898514db97",'
    b'"sections":[{"binary":false,"coordinate_status":"available","edits":['
    b'{"new":{"end_line":11,"start_line":11},"old":{"end_line":11,"start_line":11}},'
    b'{"new":null,"old":{"end_line":13,"start_line":13}}],"id":1,"kind":"rename",'
    b'"new_mode":null,"new_path":"new.py","old_mode":null,"old_path":"old.py","reason":null},'
    b'{"binary":false,"coordinate_status":"available","edits":['
    b'{"new":{"end_line":1,"start_line":1},"old":{"end_line":1,"start_line":1}}],'
    b'"id":2,"kind":"modify","new_mode":null,"new_path":"app.py","old_mode":null,"old_path":"app.py","reason":null},'
    b'{"binary":false,"coordinate_status":"available","edits":['
    b'{"new":null,"old":{"end_line":1,"start_line":1}}],"id":3,"kind":"delete",'
    b'"new_mode":null,"new_path":null,"old_mode":"100644","old_path":"gone.py","reason":null}],'
    b'"settings":{"decoding_policy":"auto","encoding":"utf-8"}},"format":"diffchunk-comparison",'
    b'"format_version":1,"integrity":"431716dc7f6677da9f24cbf77b6b49f3ee3b4e7a6e97dcdcdf9a4e1050e6eaf1",'
    b'"parser_compatibility":1,"patch_sha256":"830027cbe659bfa3624c251385477b2a966f340cbb8b3b9db372b4898514db97",'
    b'"provenance":{"comparison_settings":{"mode":"legacy"},"new_revision":"head110",'
    b'"old_revision":"base110","repository":"example/legacy"},'
    b'"snapshot_id":"59d929722a1fdbb6629925e9b53e02b99edfdb730f6828a21ce88fdf7376e1cc"}'
)
LEGACY_110_TOKEN = (
    "WzEsIjYzZjRhYjVhNjMzZjFiNDgzNjgyZTE1MThlMzk1YzI2MjMxZjkzNDUxZGQ3ZmIxNDhkODNmNWVhYzU2YTIzYmUiLDJd"
    ".885bb06766ba24535eace8c9545aeb9b593fcadbed987e9d46ad52d6dfb7492d"
)
LEGACY_110_RESUMED_PAGE = (
    b'{"response_version":1,"operation":"lookup","result":{'
    b'"snapshot_id":"59d929722a1fdbb6629925e9b53e02b99edfdb730f6828a21ce88fdf7376e1cc",'
    b'"patch_sha256":"830027cbe659bfa3624c251385477b2a966f340cbb8b3b9db372b4898514db97",'
    b'"patch_verified":true,"parser_compatibility":1,'
    b'"provenance":{"repository":"example/legacy","old_revision":"base110",'
    b'"new_revision":"head110","comparison_settings":{"mode":"legacy"}},'
    b'"settings":{"encoding":"utf-8","decoding_policy":"auto"},"projection":"detail",'
    b'"scope":{"sections":3,"omissions":0,"complete":true},'
    b'"totals":{"matched_sections":3,"requested_paths":3,"requested_section_ids":1,'
    b'"missing_paths":1,"missing_section_ids":0},"sections":['
    b'{"id":2,"kind":"modify","old_path":"app.py","new_path":"app.py","old_mode":null,'
    b'"new_mode":null,"binary":false,"coordinate_status":"available","reason":null,'
    b'"edits":[{"old":{"start_line":1,"end_line":1},"new":{"start_line":1,"end_line":1}}],'
    b'"edit_offset":0,"section_final":true},'
    b'{"id":3,"kind":"delete","old_path":"gone.py","new_path":null,"old_mode":"100644",'
    b'"new_mode":null,"binary":false,"coordinate_status":"available","reason":null,'
    b'"edits":[{"old":{"start_line":1,"end_line":1},"new":null}],"edit_offset":0,"section_final":true}],'
    b'"missing_paths":["absent.py"],"missing_section_ids":[],"omissions":[],'
    b'"delivery_complete":true,"continuation":null}}\n'
)


def test_legacy_110_frozen_snapshot_and_cursor_compatibility(
    tmp_path, capsysbinary, invoke
):
    patch = tmp_path / "legacy.diff"
    saved = tmp_path / "legacy.json"
    patch.write_bytes(LEGACY_110_PATCH)
    saved.write_bytes(LEGACY_110_SAVED)

    # Candidate reads 1.1.0 saved file and resumes the exact 1.1.0 continuation token byte-for-byte.
    info = invoke("info", "--file", saved, "--expect-id", LEGACY_110_SNAPSHOT_ID)
    assert info["format_version"] == 1 and info["snapshot_id"] == LEGACY_110_SNAPSHOT_ID
    assert info["patch_verified"] is False

    status = main(
        [
            "lookup",
            "--file",
            str(saved),
            "--expect-id",
            LEGACY_110_SNAPSHOT_ID,
            "--verify-patch",
            str(patch),
            "--path",
            "old.py",
            "--path",
            "app.py",
            "--path",
            "absent.py",
            "--section-id",
            "3",
            "--max-bytes",
            "1350",
            "--continuation",
            LEGACY_110_TOKEN,
        ]
    )
    output = capsysbinary.readouterr()
    assert status == 0 and not output.err
    assert output.out == LEGACY_110_RESUMED_PAGE

    # Crossed versions are rejected with actionable messages, and legacy still works after format 2 creation.
    invoke("info", "--evidence", "--file", saved, error="format version 1")
    invoke(
        "lookup", "--evidence", "--file", saved, "--inventory", error="format version 1"
    )
    ev_dest = tmp_path / "evidence.json"
    ev_receipt = invoke("index", "--patch", patch, "--out", ev_dest, "--paths", "git")
    assert ev_receipt["format_version"] == 2
    assert ev_receipt["snapshot_id"] != LEGACY_110_SNAPSHOT_ID
    invoke("info", "--file", ev_dest, error="requires --evidence")
    invoke("lookup", "--file", ev_dest, "--inventory", error="requires --evidence")
    assert (
        invoke("info", "--file", saved, "--expect-id", LEGACY_110_SNAPSHOT_ID)[
            "snapshot_id"
        ]
        == LEGACY_110_SNAPSHOT_ID
    )


def test_evidence_saved_lifecycle_parity_relocation_and_body_exclusion(
    tmp_path, monkeypatch, invoke
):
    patch = tmp_path / "rich.diff"
    patch.write_bytes(
        b"commit abcdef0\nAuthor: Diffchunk <a@example.org>\n\n    msg\n\n"
        b"diff --git a/old.py b/new.py\nrename from old.py\nrename to new.py\n"
        b"--- a/old.py\n+++ b/new.py\n@@ -10,4 +10,3 @@\n keep\n-secret removed body\n+secret added body\n-gone\n keep\n\n"
        b"diff --git a/pic.png b/pic.png\nBinary files a/pic.png and b/pic.png differ\n"
        b"diff --git a/lib b/lib\nindex 111..222 160000\n--- a/lib\n+++ b/lib\n"
        b"@@ -1 +1 @@\n-Subproject commit 111\n+Subproject commit 222\n"
        b"-- \n2.46.0\n\n"
    )
    dest = tmp_path / "evidence.json"
    prep = [
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--repository",
        "example/project",
        "--old-revision",
        "base",
        "--new-revision",
        "head",
        "--comparison-settings",
        '{"flag":true}',
    ]
    receipt = invoke("index", "--patch", patch, "--out", dest, *prep)
    assert receipt["format"] == "diffchunk-comparison"
    assert receipt["format_version"] == 2 and receipt["parser_compatibility"] == 2
    assert receipt["patch_length"] == len(patch.read_bytes())
    assert receipt["counts"] == {
        "sections": 3,
        "edit_blocks": 1,
        "omissions": 1,
        "unresolved_sides": 0,
        "gaps": 3,
        "unassigned_gaps": 1,
    }
    raw_saved = dest.read_bytes()
    for secret in (
        b"secret removed body",
        b"secret added body",
        b"diff --git",
        b"Subproject commit",
        b"rich.diff",
        b"evidence.json",
    ):
        assert secret not in raw_saved

    # Direct vs verified saved parity (inventory, detail, text).
    for query in [
        ["--inventory"],
        ["--inventory", "--text"],
        [
            "--path",
            "old.py",
            "--path",
            "pic.png",
            "--section-id",
            "3",
            "--path",
            "miss",
        ],
    ]:
        direct = invoke("lookup", "--patch", patch, *prep, *query)
        verified = invoke(
            "lookup",
            "--evidence",
            "--file",
            dest,
            "--expect-id",
            receipt["snapshot_id"],
            "--verify-patch",
            patch,
            *query,
        )
        assert verified == direct
        historical = invoke(
            "lookup",
            "--evidence",
            "--file",
            dest,
            "--expect-id",
            receipt["snapshot_id"],
            *query,
        )
        assert historical == {**direct, "patch_verified": False}

    # Relocate and remove original patch: historical inspection and lookup never call extractor.
    moved = dest.rename(tmp_path / "relocated.json")
    patch.unlink()

    def forbidden(*args, **kwargs):
        pytest.fail("Historical saved evidence must not extract or replay patch bytes")

    monkeypatch.setattr(comparison, "extract_evidence", forbidden)
    monkeypatch.setattr(comparison, "replay_evidence", forbidden)
    monkeypatch.setattr(index, "replay_evidence", forbidden)
    info = invoke(
        "info", "--evidence", "--file", moved, "--expect-id", receipt["snapshot_id"]
    )
    assert info["patch_verified"] is False
    assert info["omissions_by_reason"] == {"unsupported_gitlink": 1}
    assert info["gaps_by_kind"] == {"preamble": 1, "unassigned": 1, "signature": 1}
    assert (
        info["scope"]["bytes_complete"] is False and info["scope"]["complete"] is False
    )
    hist_inv = invoke(
        "lookup",
        "--evidence",
        "--file",
        moved,
        "--expect-id",
        receipt["snapshot_id"],
        "--inventory",
    )
    assert [s["id"] for s in hist_inv["sections"]] == [1, 2, 3]
    assert hist_inv["patch_verified"] is False


def test_evidence_fresh_process_continuation_and_stale_patch(tmp_path):
    patch = tmp_path / "proc.diff"
    patch.write_bytes("".join(section(f"file{i}") for i in range(6)).encode())
    dest = tmp_path / "ev.json"

    def run(*flags):
        return subprocess.run(
            [sys.executable, "-m", "src.main", "cli", *map(str, flags)],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=15,
        )

    rec_run = run("index", "--patch", patch, "--out", dest, "--paths", "git")
    assert rec_run.returncode == 0 and not rec_run.stderr
    sid = json.loads(rec_run.stdout)["result"]["snapshot_id"]

    page1_run = run(
        "lookup",
        "--evidence",
        "--file",
        dest,
        "--expect-id",
        sid,
        "--verify-patch",
        patch,
        "--inventory",
        "--max-bytes",
        "1800",
    )
    assert page1_run.returncode == 0 and not page1_run.stderr
    page1 = json.loads(page1_run.stdout)["result"]
    token = page1["continuation"]
    assert token

    # Changing verification or expected ID on resume fails.
    for dropped in [
        ["--expect-id", sid],
        ["--verify-patch", patch],
        [],
    ]:
        bad = run(
            "lookup",
            "--evidence",
            "--file",
            dest,
            *dropped,
            "--inventory",
            "--max-bytes",
            "1800",
            "--continuation",
            token,
        )
        assert bad.returncode == 1 and b"Invalid continuation" in bad.stderr

    # Same-size, same-mtime edit breaks verified resume.
    before = patch.stat()
    original_bytes = patch.read_bytes()
    patch.write_bytes(original_bytes.replace(b"deleted", b"DELETED", 1))
    os.utime(patch, ns=(before.st_atime_ns, before.st_mtime_ns))
    stale = run(
        "lookup",
        "--evidence",
        "--file",
        dest,
        "--expect-id",
        sid,
        "--verify-patch",
        patch,
        "--inventory",
        "--max-bytes",
        "1800",
        "--continuation",
        token,
    )
    assert stale.returncode == 1 and b"Patch digest" in stale.stderr

    # Restore patch and finish across fresh processes.
    patch.write_bytes(original_bytes)
    ids = [s["id"] for s in page1["sections"]]
    while token:
        nxt = run(
            "lookup",
            "--evidence",
            "--file",
            dest,
            "--expect-id",
            sid,
            "--verify-patch",
            patch,
            "--inventory",
            "--max-bytes",
            "1800",
            "--continuation",
            token,
        )
        assert nxt.returncode == 0 and not nxt.stderr
        body = json.loads(nxt.stdout)["result"]
        ids.extend(s["id"] for s in body["sections"])
        token = body["continuation"]
    assert ids == [1, 2, 3, 4, 5, 6]


def test_evidence_empty_and_option_incompatibilities(patch, tmp_path, invoke):
    empty_patch = tmp_path / "empty.diff"
    empty_patch.write_bytes(b"")
    empty_dest = tmp_path / "empty_ev.json"
    rec = invoke("index", "--patch", empty_patch, "--out", empty_dest, "--paths", "git")
    assert rec["counts"] == {
        "sections": 0,
        "edit_blocks": 0,
        "omissions": 0,
        "unresolved_sides": 0,
        "gaps": 0,
        "unassigned_gaps": 0,
    }
    info = invoke("info", "--evidence", "--file", empty_dest)
    assert info["scope"]["complete"] is True and info["gaps_by_kind"] == {}
    saved = invoke("lookup", "--evidence", "--file", empty_dest, "--inventory")
    assert (
        saved["sections"] == [] and saved["gaps"] == [] and saved["delivery_complete"]
    )

    ev_dest = tmp_path / "ev.json"
    invoke("index", "--patch", patch, "--out", ev_dest, "--paths", "git")
    invoke(
        "index",
        "--patch",
        patch,
        "--out",
        tmp_path / "fail.json",
        "--git-object-format",
        "sha1",
        error="--git-object-format requires --paths",
    )
    invoke(
        "lookup",
        "--patch",
        patch,
        "--git-object-format",
        "sha1",
        "--inventory",
        error="--git-object-format requires --paths",
    )
    invoke(
        "lookup",
        "--patch",
        patch,
        "--evidence",
        "--inventory",
        error="--evidence requires --file",
    )
    invoke(
        "lookup",
        "--patch",
        patch,
        "--evidence",
        "--paths",
        "git",
        "--inventory",
        error="--evidence requires --file",
    )
    invoke("info", "--evidence", "--expect-id", "0" * 64, error="require --file")
    for flag, value in [
        ("--paths", "git"),
        ("--git-object-format", "sha1"),
        ("--encoding", "utf-8"),
        ("--repository", "r"),
    ]:
        invoke(
            "lookup",
            "--evidence",
            "--file",
            ev_dest,
            "--inventory",
            flag,
            value,
            error="require --patch",
        )


@pytest.mark.parametrize("case", ["utf8-bom", "utf16-bom", "shift-jis-auto"])
def test_evidence_auto_bom_and_non_utf8_relocation_and_replay(
    tmp_path, monkeypatch, invoke, case
):
    if case == "utf8-bom":
        raw = b"\xef\xbb\xbf" + section("café").encode("utf-8")
    elif case == "utf16-bom":
        raw = section("café").encode("utf-16")
    else:
        body = (
            "@@ -1,8 +1,8 @@\n"
            + "-日本語のテキストファイルの内容を変更しました\n" * 8
            + "+新しい日本語のテキストファイルの内容です\n" * 8
        )
        raw = section("名前.txt", body).encode("shift_jis")

    patch = tmp_path / f"{case}.diff"
    patch.write_bytes(raw)
    dest = tmp_path / f"{case}.json"
    receipt = invoke("index", "--patch", patch, "--out", dest, "--paths", "git")
    moved = dest.rename(tmp_path / f"{case}-moved.json")
    moved_patch = patch.rename(tmp_path / f"{case}-moved.diff")

    info = invoke(
        "info",
        "--evidence",
        "--file",
        moved,
        "--expect-id",
        receipt["snapshot_id"],
        "--verify-patch",
        moved_patch,
    )
    assert info["settings"]["decoding_policy"] == "auto"
    assert info["patch_verified"] is True

    # Body-dependent replay must not rerun chardet and must keep decoding_policy == "auto".
    def forbid_detect(*args, **kwargs):
        pytest.fail("Replay must never rerun chardet auto-detection")

    monkeypatch.setattr(comparison.chardet, "detect", forbid_detect)
    verified = index.read_saved_evidence(
        str(moved),
        receipt["snapshot_id"],
        str(moved_patch),
        require_body=True,
    )
    assert verified.patch_verified is True
    assert verified.patch_bytes == raw
    assert verified.evidence is not None
    assert verified.evidence.facts == verified.comparison.facts
    assert verified.evidence.facts.settings.decoding_policy == "auto"
    assert verified.evidence.section_bytes(verified.evidence.facts.sections[0])

    # Missing expected_id or verify_patch fails on body-dependent reads.
    with pytest.raises(ValueError, match="Expected snapshot ID is required"):
        index.read_saved_evidence(str(moved), None, str(moved_patch), require_body=True)
    with pytest.raises(ValueError, match="Original patch is required"):
        index.read_saved_evidence(
            str(moved), receipt["snapshot_id"], None, require_body=True
        )


def _rehash_evidence(record):
    facts = record["facts"]
    prov = record["provenance"]
    record["snapshot_id"] = hashlib.sha256(
        canonical(
            {
                "domain": "diffchunk-evidence",
                "facts": facts,
                "identity_version": 2,
                "provenance": prov,
            }
        )
    ).hexdigest()
    record.pop("integrity", None)
    record["integrity"] = hashlib.sha256(canonical(record)).hexdigest()
    return canonical(record)


def test_evidence_rejects_corrupt_and_inconsistent_rechecksummed_records(
    patch, tmp_path, invoke
):
    dest = tmp_path / "ev.json"
    invoke("index", "--patch", patch, "--out", dest, "--paths", "git")
    original = dest.read_bytes()

    for bad, err in [
        (original[:-1], "Malformed or noncanonical"),
        (original + b"\n", "Malformed or noncanonical"),
        (
            original.replace(b'"gaps":0', b'"gaps":0,"gaps":0', 1),
            "Malformed or noncanonical",
        ),
        (original.replace(b'"one"', b'"two"', 1), "integrity mismatch"),
    ]:
        dest.write_bytes(bad)
        invoke("info", "--evidence", "--file", dest, error=err)

    def mutate(fn, err):
        record = json.loads(original)
        fn(record)
        dest.write_bytes(_rehash_evidence(record))
        invoke("info", "--evidence", "--file", dest, error=err)

    mutate(
        lambda r: r.__setitem__("format_version", True), "Unsupported saved evidence"
    )
    mutate(
        lambda r: r["facts"].__setitem__("patch_length", True),
        "Invalid evidence facts",
    )
    mutate(
        lambda r: r["facts"]["settings"].__setitem__("bom_length", True),
        "Invalid evidence settings",
    )
    mutate(
        lambda r: r["facts"]["settings"].__setitem__("encoding", "utf-7"),
        "patch encoding",
    )
    mutate(
        lambda r: r["facts"]["settings"].__setitem__("encoding", "utf8"),
        "patch encoding",
    )
    mutate(
        lambda r: r["facts"]["settings"].__setitem__("framing", "decoded"),
        "framing capability",
    )
    mutate(
        lambda r: r["facts"]["sections"][0].__setitem__("id", True),
        "section evidence fields",
    )
    mutate(
        lambda r: r["facts"]["sections"][0]["old"].__setitem__("present", False),
        "absent side",
    )
    mutate(
        lambda r: r["facts"]["sections"][0]["old"].update(
            {"status": "unresolved", "path": None, "reason": "unknown_path_semantics"}
        ),
        "unknown-path reason",
    )
    mutate(
        lambda r: r["facts"]["sections"][0]["old"]["labels"].append(
            r["facts"]["sections"][0]["old"]["labels"][0]
        ),
        "path labels",
    )
    mutate(
        lambda r: r["facts"]["sections"][0].update(
            {
                "old_label": {
                    "raw": "111",
                    "status": "full",
                    "algorithm": "sha1",
                    "reason": None,
                },
                "new_label": {
                    "raw": "222",
                    "status": "abbreviated",
                    "algorithm": None,
                    "reason": "abbreviated_git_object_label",
                },
            }
        ),
        "classification mismatch",
    )
    mutate(
        lambda r: r["facts"]["sections"][0].__setitem__("binary", True),
        "binary section",
    )
    mutate(
        lambda r: r["facts"]["sections"][0].__setitem__("edits", []),
        "Modify section requires edits",
    )
    mutate(
        lambda r: r["facts"]["sections"][0]["edits"][0]["old"].__setitem__(
            "start_line", True
        ),
        "line range",
    )
    mutate(
        lambda r: r["facts"]["sections"][0]["span"].__setitem__(
            "end", r["facts"]["patch_length"] - 1
        ),
        "Incomplete byte coverage",
    )
    mutate(
        lambda r: r["counts"].__setitem__("gaps", True),
        "Invalid counts",
    )
    # Wrong snapshot_id with valid integrity checksum.
    wrong_id = json.loads(original)
    wrong_id["snapshot_id"] = "0" * 64
    wrong_id.pop("integrity")
    wrong_id["integrity"] = hashlib.sha256(canonical(wrong_id)).hexdigest()
    dest.write_bytes(canonical(wrong_id))
    invoke("info", "--evidence", "--file", dest, error="identity mismatch")


def test_evidence_tampered_valid_fact_digest_only_vs_expect_id_and_replay(
    patch, tmp_path, invoke
):
    dest = tmp_path / "ev.json"
    original_receipt = invoke(
        "index", "--patch", patch, "--out", dest, "--paths", "git"
    )
    original_id = original_receipt["snapshot_id"]

    # Edit the saved fact in a structurally valid way (line 1 -> line 2), keeping patch_sha256 intact,
    # and recalculate snapshot_id and integrity.
    record = json.loads(dest.read_bytes())
    record["facts"]["sections"][0]["edits"][0]["old"] = {"start_line": 2, "end_line": 2}
    record["facts"]["sections"][0]["edits"][0]["new"] = {"start_line": 2, "end_line": 2}
    dest.write_bytes(_rehash_evidence(record))
    tampered_id = record["snapshot_id"]
    assert tampered_id != original_id

    # Digest-only verification passes without --expect-id (patch_verified checks raw digest only).
    info = invoke("info", "--evidence", "--file", dest, "--verify-patch", patch)
    assert info["patch_verified"] is True and info["snapshot_id"] == tampered_id
    looked = invoke(
        "lookup", "--evidence", "--file", dest, "--verify-patch", patch, "--inventory"
    )
    assert looked["patch_verified"] is True and looked["snapshot_id"] == tampered_id

    # Original expected ID rejects the tampered file.
    invoke(
        "info",
        "--evidence",
        "--file",
        dest,
        "--expect-id",
        original_id,
        "--verify-patch",
        patch,
        error="Expected snapshot ID",
    )
    invoke(
        "lookup",
        "--evidence",
        "--file",
        dest,
        "--expect-id",
        original_id,
        "--verify-patch",
        patch,
        "--inventory",
        error="Expected snapshot ID",
    )

    # Body-dependent verification replays from the verified buffer and rejects differing facts even with tampered_id.
    with pytest.raises(ValueError, match="Replayed patch facts do not match"):
        index.read_saved_evidence(str(dest), tampered_id, str(patch), require_body=True)

    # CLI --bytes also rejects the internally consistent tampered index even when --expect-id matches tampered_id.
    invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        dest,
        "--expect-id",
        tampered_id,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        error="Replayed patch facts do not match",
    )


def test_saved_bytes_single_read_auto_replay_and_incompatibilities(
    tmp_path, monkeypatch, invoke
):
    # Deterministic single-read replacement proof for saved --bytes.
    raw = section("kept.py", "@@ -1 +1 @@\n-ORIGINAL_SAVED\n+KEPT_SAVED\n").encode()
    replacement = section(
        "kept.py", "@@ -1 +1 @@\n-REPLACED_SAVED\n+BAD_SAVED!\n"
    ).encode()
    patch = tmp_path / "saved_race.diff"
    patch.write_bytes(raw)
    saved = tmp_path / "saved_race.json"
    receipt = invoke("index", "--patch", patch, "--out", saved, "--paths", "git")
    sid = receipt["snapshot_id"]

    real_read = index.read_local_bytes
    patch_reads = []

    def replacing_read(path):
        data = real_read(path)
        if Path(path) == patch:
            patch_reads.append(path)
            patch.write_bytes(replacement)
        return data

    monkeypatch.setattr(index, "read_local_bytes", replacing_read)
    res = invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        saved,
        "--expect-id",
        sid,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
    )
    assert len(patch_reads) == 1
    import base64

    assert base64.b64decode(res["sections"][0]["bytes_base64"], validate=True) == raw
    monkeypatch.undo()
    patch.write_bytes(raw)

    # Saved --bytes rejects missing --evidence, missing --expect-id, missing --verify-patch,
    # saved preparation overrides, and format 1 files.
    invoke(
        "lookup",
        "--bytes",
        "--file",
        saved,
        "--expect-id",
        sid,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        error="--bytes with --file requires --evidence",
    )
    invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        error="--bytes requires --expect-id",
    )
    invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        saved,
        "--expect-id",
        sid,
        "--section-id",
        "1",
        error="--bytes with --file requires --verify-patch",
    )
    invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        saved,
        "--expect-id",
        sid,
        "--verify-patch",
        patch,
        "--paths",
        "git",
        "--section-id",
        "1",
        error="Preparation options require --patch",
    )
    legacy = tmp_path / "legacy_v1.json"
    legacy_rec = invoke("index", "--patch", patch, "--out", legacy)
    invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        legacy,
        "--expect-id",
        legacy_rec["snapshot_id"],
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        error="format version 1",
    )

    # Automatic decoding replay of BOM and detected non-UTF-8 fixtures via CLI --bytes without chardet.
    for case, case_raw in [
        ("utf8-bom", b"\xef\xbb\xbf" + section("café").encode("utf-8")),
        ("utf16-bom", section("café").encode("utf-16")),
        (
            "sjis",
            section(
                "名前.txt",
                "@@ -1,8 +1,8 @@\n"
                + "-日本語のテキストファイルの内容を変更しました\n" * 8
                + "+新しい日本語のテキストファイルの内容です\n" * 8,
            ).encode("shift_jis"),
        ),
    ]:
        p = tmp_path / f"{case}_b.diff"
        f = tmp_path / f"{case}_b.json"
        p.write_bytes(case_raw)
        rec = invoke("index", "--patch", p, "--out", f, "--paths", "git")

        def forbid_detect(*args, **kwargs):
            pytest.fail("Saved --bytes replay must never rerun chardet")

        monkeypatch.setattr(comparison.chardet, "detect", forbid_detect)
        out = invoke(
            "lookup",
            "--bytes",
            "--evidence",
            "--file",
            f,
            "--expect-id",
            rec["snapshot_id"],
            "--verify-patch",
            p,
            "--section-id",
            "1",
            "--max-bytes",
            "20000",
        )
        assert out["settings"]["decoding_policy"] == "auto"
        frag = out["sections"][0]
        assert (
            base64.b64decode(frag["bytes_base64"], validate=True)
            == (case_raw[frag["start"] : frag["start"] + frag["total_bytes"]])
        )
        monkeypatch.undo()


def test_bytes_fresh_process_direct_saved_17_sections_and_stale_resume(tmp_path):
    import base64

    # 17 sections including repeated filenames, bounded bad middle (section 9), and gitlink (section 10).
    sec_bytes = []
    for idx in range(1, 18):
        if idx == 9:
            body = (
                b"diff --git a/bad_mid.bin b/bad_mid.bin\n"
                b"--- a/bad_mid.bin\n+++ b/bad_mid.bin\n"
                b"@@ -1 +1 @@\n-\xff\xfe\n+fixed\n"
            )
        elif idx == 10:
            body = (
                b"diff --git a/submod b/submod\n"
                b"index 1111111..2222222 160000\n"
                b"--- a/submod\n+++ b/submod\n"
                b"@@ -1 +1 @@\n-Subproject commit 1111111\n+Subproject commit 2222222\n"
            )
        else:
            name = "repeated.py" if idx in (2, 7, 14) else f"file_{idx:02d}.py"
            body = (
                f"diff --git a/{name} b/{name}\n"
                f"--- a/{name}\n+++ b/{name}\n"
                f"@@ -1 +1 @@\n-old_{idx:02d}_payload\n+new_{idx:02d}_payload\n"
            ).encode()
        sec_bytes.append(body)

    full_patch = b"".join(sec_bytes)
    patch = tmp_path / "seventeen.diff"
    patch.write_bytes(full_patch)
    saved = tmp_path / "seventeen.json"

    def run_proc(*flags):
        return subprocess.run(
            [sys.executable, "-m", "src.main", "cli", *map(str, flags)],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=15,
        )

    rec_proc = run_proc(
        "index",
        "--patch",
        patch,
        "--out",
        saved,
        "--paths",
        "git",
        "--encoding",
        "utf-8",
    )
    assert rec_proc.returncode == 0 and not rec_proc.stderr
    sid = json.loads(rec_proc.stdout)["result"]["snapshot_id"]

    # Relocate both saved metadata and original patch to a separate directory.
    reloc_dir = tmp_path / "relocated"
    reloc_dir.mkdir()
    reloc_saved = saved.rename(reloc_dir / "moved.json")
    reloc_patch = patch.rename(reloc_dir / "moved.diff")

    # Request all 17 IDs with duplicates and out-of-order IDs across a multi-page budget.
    id_flags = []
    for n in [17, 1, 2, 2, 10, 9, 3, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 16, 7, 99]:
        id_flags.extend(["--section-id", str(n)])

    def follow_proc(base_flags, budget):
        assembled = {}
        missing = []
        omissions = []
        token = None
        pages = 0
        while True:
            cmd = [*base_flags, *id_flags, "--max-bytes", str(budget)]
            if token is not None:
                cmd.extend(["--continuation", token])
            proc = run_proc(*cmd)
            assert proc.returncode == 0 and not proc.stderr, proc.stderr
            assert proc.stdout.endswith(b"\n") and len(proc.stdout) <= budget
            res = json.loads(proc.stdout)["result"]
            assert res["snapshot_id"] == sid and res["patch_verified"] is True
            pages += 1
            for frag in res["sections"]:
                piece = base64.b64decode(frag["bytes_base64"], validate=True)
                assert len(piece) == frag["byte_length"]
                fid = frag["id"]
                if fid not in assembled:
                    assert frag["byte_offset"] == 0
                    assembled[fid] = [bytearray(piece), frag]
                else:
                    assert not assembled[fid][1]["section_final"]
                    assert frag["byte_offset"] == len(assembled[fid][0])
                    assembled[fid][0].extend(piece)
                    assembled[fid][1] = frag
            missing.extend(res["missing_section_ids"])
            omissions.extend(res["omissions"])
            token = res["continuation"]
            if res["delivery_complete"]:
                assert token is None
                assert res["scope"]["extraction_complete"] is False
                break
            assert token
        return pages, assembled, missing, omissions

    direct_pages, direct_secs, direct_miss, direct_om = follow_proc(
        [
            "lookup",
            "--bytes",
            "--patch",
            reloc_patch,
            "--paths",
            "git",
            "--encoding",
            "utf-8",
            "--expect-id",
            sid,
        ],
        budget=1800,
    )
    saved_pages, saved_secs, saved_miss, saved_om = follow_proc(
        [
            "lookup",
            "--bytes",
            "--evidence",
            "--file",
            reloc_saved,
            "--expect-id",
            sid,
            "--verify-patch",
            reloc_patch,
        ],
        budget=1800,
    )
    assert direct_pages >= 4 and saved_pages == direct_pages
    assert direct_miss == [99] and saved_miss == [99]
    assert (
        direct_om
        == saved_om
        == [
            {"section_id": 9, "reason": "undecodable_hunk_payload"},
            {"section_id": 10, "reason": "unsupported_gitlink"},
        ]
    )
    for idx, expected in enumerate(sec_bytes, 1):
        for store in (direct_secs, saved_secs):
            buf, last_frag = store[idx]
            assert last_frag["section_final"] is True
            assert bytes(buf) == expected
            assert len(buf) == last_frag["total_bytes"]
            assert hashlib.sha256(bytes(buf)).hexdigest() == last_frag["sha256"]

    # Same-size stale patch breaks resume with empty stdout and no body leakage.
    first_proc = run_proc(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        reloc_saved,
        "--expect-id",
        sid,
        "--verify-patch",
        reloc_patch,
        "--section-id",
        "1",
        "--section-id",
        "2",
        "--max-bytes",
        "1500",
    )
    assert first_proc.returncode == 0
    resume_token = json.loads(first_proc.stdout)["result"]["continuation"]
    assert resume_token
    before = reloc_patch.stat()
    reloc_patch.write_bytes(full_patch.replace(b"old_01_payload", b"OLD_01_PAYLOAD", 1))
    os.utime(reloc_patch, ns=(before.st_atime_ns, before.st_mtime_ns))
    stale_proc = run_proc(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        reloc_saved,
        "--expect-id",
        sid,
        "--verify-patch",
        reloc_patch,
        "--section-id",
        "1",
        "--section-id",
        "2",
        "--max-bytes",
        "1500",
        "--continuation",
        resume_token,
    )
    assert stale_proc.returncode == 1 and stale_proc.stdout == b""
    assert b"Patch digest" in stale_proc.stderr
    assert b"OLD_01_PAYLOAD" not in stale_proc.stderr
    assert b"new_01_payload" not in stale_proc.stderr

    # Remove original patch: bytes read fails cleanly, historical metadata stays readable.
    reloc_patch.unlink()
    missing_proc = run_proc(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        reloc_saved,
        "--expect-id",
        sid,
        "--verify-patch",
        reloc_patch,
        "--section-id",
        "1",
    )
    assert missing_proc.returncode == 1 and missing_proc.stdout == b""
    hist_info = run_proc(
        "info", "--evidence", "--file", reloc_saved, "--expect-id", sid
    )
    assert hist_info.returncode == 0 and not hist_info.stderr
    assert json.loads(hist_info.stdout)["result"]["patch_verified"] is False
    hist_inv = run_proc(
        "lookup",
        "--evidence",
        "--file",
        reloc_saved,
        "--expect-id",
        sid,
        "--inventory",
    )
    assert hist_inv.returncode == 0 and not hist_inv.stderr
    assert len(json.loads(hist_inv.stdout)["result"]["sections"]) == 17
