"""Caller-owned comparison publication and independent readers."""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src import lookup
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
