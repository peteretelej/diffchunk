"""Check installed command-line navigation and the server's stdio contract."""

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

LEGACY_LAUNCHER_ENV = "DIFFCHUNK_SMOKE_LEGACY_LAUNCHER"

STRING = {"type": "string"}
BOOLEAN_TRUE = {"type": "boolean", "default": True}
NULLABLE_INTEGER = {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None}
NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}

# Every tool also requires absolute_file_path.
PARAMETERS = {
    "load_diff": {
        "max_chunk_lines": {"type": "integer", "default": 1000},
        "max_chunk_bytes": NULLABLE_INTEGER,
        "skip_trivial": BOOLEAN_TRUE,
        "skip_generated": BOOLEAN_TRUE,
        "include_patterns": NULLABLE_STRING,
        "exclude_patterns": NULLABLE_STRING,
        "context_lines": NULLABLE_INTEGER,
    },
    "list_chunks": {},
    "get_chunk": {
        "chunk_number": {"type": "integer"},
        "include_context": BOOLEAN_TRUE,
        "format": {"type": "string", "default": "raw"},
    },
    "find_chunks_for_files": {"pattern": STRING},
    "get_file_diff": {"file_path": STRING},
    "get_file_diffs": {
        "file_paths": {"type": "array", "items": STRING},
        "max_bytes": {"type": "integer", "default": 20000},
    },
    "unload_diff": {},
}

CURRENT = "diffchunk://current"
EMPTY = {"loaded": False, "message": "No diffs currently loaded"}

RENAME_PATCH = b"""diff --git a/old.py b/new.py
similarity index 75%
rename from old.py
rename to new.py
--- a/old.py
+++ b/new.py
@@ -10,5 +10,4 @@
 keep
-old
+new
 between
-obsolete
 end
"""


def _git_blob_sha1(data):
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


EVIDENCE_OLD_SOURCE = (
    b"source_header = 'SOURCE_ONLY_MARKER_KEEP'\n"
    b"line2 = 'unchanged-two'\n"
    b"line3 = 'unchanged-three'\n"
    b"line4 = 'unchanged-four'\n"
    b"ctx_before = 'before-hunk'\n"
    + b"payload = '"
    + b"old-segment-" * 18
    + b"PATCH_BODY_MARKER_ALPHA'\n"
    + b"ctx_after = 'after-hunk'\n"
    + b"tail = 'SOURCE_TAIL_MARKER'\n"
)
EVIDENCE_NEW_SOURCE = (
    b"source_header = 'SOURCE_ONLY_MARKER_KEEP'\n"
    b"line2 = 'unchanged-two'\n"
    b"line3 = 'unchanged-three'\n"
    b"line4 = 'unchanged-four'\n"
    b"ctx_before = 'before-hunk'\n"
    + b"payload = '"
    + b"new-segment-" * 18
    + b"PATCH_BODY_MARKER_ALPHA'\n"
    + b"ctx_after = 'after-hunk'\n"
    + b"tail = 'SOURCE_TAIL_MARKER'\n"
)
EVIDENCE_STALE_NEW_SOURCE = EVIDENCE_NEW_SOURCE.replace(
    b"SOURCE_TAIL_MARKER", b"STALE_TAIL_CONTROL"
)
EVIDENCE_OLD_BLOB = _git_blob_sha1(EVIDENCE_OLD_SOURCE)
EVIDENCE_NEW_BLOB = _git_blob_sha1(EVIDENCE_NEW_SOURCE)
EVIDENCE_STALE_BLOB = _git_blob_sha1(EVIDENCE_STALE_NEW_SOURCE)

EVIDENCE_SECTION_1 = (
    b"diff --git a/pkg/app.py b/pkg/app.py\n"
    + f"index {EVIDENCE_OLD_BLOB}..{EVIDENCE_NEW_BLOB} 100644\n".encode("ascii")
    + b"--- a/pkg/app.py\n"
    + b"+++ b/pkg/app.py\n"
    + b"@@ -5,3 +5,3 @@\n"
    + b" ctx_before = 'before-hunk'\n"
    + b"-payload = '"
    + b"old-segment-" * 18
    + b"PATCH_BODY_MARKER_ALPHA'\n"
    + b"+payload = '"
    + b"new-segment-" * 18
    + b"PATCH_BODY_MARKER_ALPHA'\n"
    + b" ctx_after = 'after-hunk'\n"
)
EVIDENCE_SECTION_2 = (
    b"diff --git a/pkg/app.py b/pkg/app.py\n"
    b"--- a/pkg/app.py\n"
    b"+++ b/pkg/app.py\n"
    b"@@ -20,2 +20,2 @@\n"
    b"-second = 'PATCH_BODY_MARKER_BETA_OLD'\n"
    b"+second = 'PATCH_BODY_MARKER_BETA_NEW'\n"
    b" keep_second = True\n"
)
EVIDENCE_PATCH = EVIDENCE_SECTION_1 + EVIDENCE_SECTION_2

CROSS_VERSION_PATCH = b"".join(
    (
        f"diff --git a/src/mod_{i:02d}_section.py b/src/mod_{i:02d}_section.py\n"
        f"--- a/src/mod_{i:02d}_section.py\n"
        f"+++ b/src/mod_{i:02d}_section.py\n"
        f"@@ -1,3 +1,3 @@\n"
        f" head_{i}\n"
        f"-before_{i}\n"
        f"+after_{i}\n"
        f" tail_{i}\n"
    ).encode("ascii")
    for i in range(1, 6)
)


def _clean_env():
    env = os.environ.copy()
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "DIFFCHUNK_MAX_CHUNK_BYTES",
        "DIFFCHUNK_MAX_OUTPUT_BYTES",
        LEGACY_LAUNCHER_ENV,
    ):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _run_cli(launcher, directory, env, operation, *args, status=0):
    run = subprocess.run(
        [launcher, "cli", operation, *args],
        cwd=directory,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert run.returncode == status, (launcher, operation, run.returncode, run.stderr)
    if status:
        assert not run.stdout and run.stderr, run
        return run.stderr, None
    assert not run.stderr, run.stderr
    assert run.stdout.endswith(b"\n") and run.stdout.count(b"\n") == 1, run.stdout
    response = json.loads(run.stdout.decode("utf-8"))
    assert response["response_version"] == 1, response
    assert response["operation"] == operation, response
    return run.stdout, response["result"]


def check_cli(launcher, directory):
    env = _clean_env()

    def invoke(operation, *args, status=0):
        raw, result = _run_cli(
            launcher, directory, env, operation, *args, status=status
        )
        return raw if status else result

    info = invoke("info")
    assert info["package_version"] == version("diffchunk"), info
    assert info["response_version"] == 1, info
    assert info["parser_compatibility"] == 1, info
    assert 1 in info["readable_formats"] and 1 in info["writable_formats"], info
    assert {
        "info",
        "index",
        "lookup",
        "summary",
        "list",
        "chunk",
        "find",
        "file",
        "files",
    } <= set(info["operations"]), info
    print(
        "Candidate legacy capabilities:"
        f" package={info['package_version']}"
        f" response={info['response_version']}"
        f" parser={info['parser_compatibility']}"
        f" readable={info['readable_formats']}"
        f" writable={info['writable_formats']}",
        flush=True,
    )
    assert b"usage:" in invoke("lookup", status=2)

    patch = directory / "rename.diff"
    patch.write_bytes(RENAME_PATCH)
    listed = invoke("list", "--patch", patch)
    (chunk,) = listed["chunks"]
    assert chunk["files"] == ["old.py", "new.py"], chunk
    assert chunk["file_details"] == [
        {"path": "new.py", "lines": 13, "added": 1, "removed": 2}
    ], chunk
    assert "-obsolete" in invoke("chunk", "--patch", patch, "--number", "1")

    provenance = {
        "repository": "example/project",
        "old_revision": "base",
        "new_revision": "head",
        "comparison_settings": {"rename_detection": True},
    }
    preparation = [
        "--repository",
        provenance["repository"],
        "--old-revision",
        provenance["old_revision"],
        "--new-revision",
        provenance["new_revision"],
        "--comparison-settings",
        json.dumps(provenance["comparison_settings"]),
    ]
    selectors = ["--path", "old.py", "--path", "new.py"]
    direct = invoke("lookup", "--patch", patch, *preparation, *selectors)
    scope = {"sections": 1, "omissions": 0, "complete": True}
    section = {
        "id": 1,
        "kind": "rename",
        "old_path": "old.py",
        "new_path": "new.py",
        "old_mode": None,
        "new_mode": None,
        "binary": False,
        "coordinate_status": "available",
        "reason": None,
    }
    detail = {
        **section,
        "edits": [
            {
                "old": {"start_line": 11, "end_line": 11},
                "new": {"start_line": 11, "end_line": 11},
            },
            {"old": {"start_line": 13, "end_line": 13}, "new": None},
        ],
        "edit_offset": 0,
        "section_final": True,
    }
    assert direct["sections"] == [detail], direct
    assert direct["patch_verified"] is True, direct
    assert direct["provenance"] == provenance, direct
    assert direct["scope"] == scope, direct
    assert direct["delivery_complete"] is True and direct["continuation"] is None, (
        direct
    )
    assert direct["totals"] == {
        "matched_sections": 1,
        "requested_paths": 2,
        "requested_section_ids": 0,
        "missing_paths": 0,
        "missing_section_ids": 0,
    }, direct
    assert (
        direct["missing_paths"]
        == direct["missing_section_ids"]
        == direct["omissions"]
        == []
    ), direct

    destination = directory / "comparison.json"
    receipt = invoke("index", "--patch", patch, "--out", destination, *preparation)
    assert receipt == {
        "format": "diffchunk-comparison",
        "format_version": 1,
        "parser_compatibility": 1,
        "snapshot_id": direct["snapshot_id"],
        "patch_sha256": hashlib.sha256(RENAME_PATCH).hexdigest(),
        "counts": {"sections": 1, "edit_blocks": 2, "omissions": 0},
    }, receipt
    assert direct["patch_sha256"] == receipt["patch_sha256"], direct
    saved = ["--file", destination, "--expect-id", receipt["snapshot_id"]]
    verified = invoke("lookup", *saved, "--verify-patch", patch, *selectors)
    assert verified == direct, verified
    patch.write_bytes(RENAME_PATCH.replace(b"obsolete", b"modified"))
    assert patch.stat().st_size == len(RENAME_PATCH)
    assert b"digest" in invoke(
        "lookup", *saved, "--verify-patch", patch, *selectors, status=1
    )

    moved = directory / "moved.json"
    destination.rename(moved)
    patch.unlink()
    saved = ["--file", moved, "--expect-id", receipt["snapshot_id"]]
    inspected = invoke("info", *saved)
    assert all(inspected[key] == value for key, value in receipt.items()), inspected
    assert inspected["provenance"] == provenance and inspected["scope"] == scope, (
        inspected
    )
    assert inspected["patch_verified"] is False, inspected
    assert b"snapshot ID" in invoke(
        "info", "--file", moved, "--expect-id", "0" * 64, status=1
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        inventory_future = pool.submit(invoke, "lookup", *saved, "--inventory")
        detail_future = pool.submit(invoke, "lookup", *saved, *selectors)
        inventory = inventory_future.result()
        historical = detail_future.result()
    assert historical == {**direct, "patch_verified": False}, historical
    assert inventory["sections"] == [section], inventory
    assert inventory["snapshot_id"] == receipt["snapshot_id"], inventory
    assert inventory["scope"] == scope and inventory["patch_verified"] is False, (
        inventory
    )
    assert (
        inventory["delivery_complete"] is True and inventory["continuation"] is None
    ), inventory
    assert (
        inventory["totals"]["matched_sections"] == 1 and not inventory["omissions"]
    ), inventory
    for data in [
        moved.read_bytes(),
        json.dumps(inspected).encode(),
        json.dumps(historical).encode(),
        json.dumps(inventory).encode(),
    ]:
        for marker in (
            b"diff --git",
            b"@@ -10",
            b"obsolete",
            b'"between"',
            b'"keep"',
            b'"end"',
        ):
            assert marker not in data, marker
    print(
        "Installed CLI passed capabilities, live navigation and independent saved comparison checks.",
        flush=True,
    )


def check_evidence_cli(launcher, directory):
    env = _clean_env()

    def invoke(operation, *args, status=0):
        raw, result = _run_cli(
            launcher, directory, env, operation, *args, status=status
        )
        return raw if status else result

    def invoke_raw(operation, *args):
        return _run_cli(launcher, directory, env, operation, *args, status=0)

    info = invoke("info", "--evidence")
    assert info["package_version"] == version("diffchunk"), info
    assert info["response_version"] == 1, info
    assert info["evidence_version"] == 1, info
    assert info["parser_compatibility"] == 2, info
    assert info["readable_formats"] == [2] and info["writable_formats"] == [2], info
    assert {"info", "index", "lookup"} <= set(info["operations"]), info
    assert {"git", "literal", "unknown"} <= set(info["path_semantics"]), info
    assert {"sha1", "sha256", "unknown"} <= set(info["git_object_formats"]), info
    assert {"inventory", "detail", "bytes", "agreement"} <= set(info["projections"]), (
        info
    )
    print(
        "Candidate evidence capabilities:"
        f" evidence={info['evidence_version']}"
        f" parser={info['parser_compatibility']}"
        f" formats={info['readable_formats']}/{info['writable_formats']}"
        f" projections={info['projections']}",
        flush=True,
    )

    patch = directory / "evidence.diff"
    patch.write_bytes(EVIDENCE_PATCH)
    old_src = directory / "old_src.py"
    new_src = directory / "new_src.py"
    stale_src = directory / "stale_src.py"
    old_src.write_bytes(EVIDENCE_OLD_SOURCE)
    new_src.write_bytes(EVIDENCE_NEW_SOURCE)
    stale_src.write_bytes(EVIDENCE_STALE_NEW_SOURCE)
    assert len(EVIDENCE_STALE_NEW_SOURCE) == len(EVIDENCE_NEW_SOURCE)

    provenance = {
        "repository": "example/project",
        "old_revision": "base",
        "new_revision": "head",
        "comparison_settings": {"paths": "git"},
    }
    git_prep = [
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        "--repository",
        provenance["repository"],
        "--old-revision",
        provenance["old_revision"],
        "--new-revision",
        provenance["new_revision"],
        "--comparison-settings",
        json.dumps(provenance["comparison_settings"]),
    ]

    sec1_sha256 = hashlib.sha256(EVIDENCE_SECTION_1).hexdigest()
    sec2_sha256 = hashlib.sha256(EVIDENCE_SECTION_2).hexdigest()
    patch_sha256 = hashlib.sha256(EVIDENCE_PATCH).hexdigest()

    direct_inv = invoke("lookup", "--patch", patch, *git_prep, "--inventory")
    assert direct_inv["evidence_version"] == 1, direct_inv
    assert direct_inv["parser_compatibility"] == 2, direct_inv
    assert direct_inv["projection"] == "inventory", direct_inv
    assert direct_inv["patch_verified"] is True, direct_inv
    assert direct_inv["patch_length"] == len(EVIDENCE_PATCH), direct_inv
    assert direct_inv["patch_sha256"] == patch_sha256, direct_inv
    assert direct_inv["scope"] == {
        "sections": 2,
        "omissions": 0,
        "unresolved_sides": 0,
        "excluded_gaps": 0,
        "unassigned_gaps": 0,
        "extraction_complete": True,
        "paths_complete": True,
        "bytes_complete": True,
        "complete": True,
    }, direct_inv
    sec1, sec2 = direct_inv["sections"]
    assert sec1["id"] == 1 and sec2["id"] == 2, direct_inv["sections"]
    assert sec1["span"] == {"start": 0, "end": len(EVIDENCE_SECTION_1)}, sec1
    assert sec2["span"] == {
        "start": len(EVIDENCE_SECTION_1),
        "end": len(EVIDENCE_PATCH),
    }, sec2
    assert sec1["sha256"] == sec1_sha256 and sec2["sha256"] == sec2_sha256, (
        sec1,
        sec2,
    )
    assert sec1["old"]["path"] == "pkg/app.py" and sec1["new"]["path"] == "pkg/app.py"
    assert sec2["old"]["path"] == "pkg/app.py" and sec2["new"]["path"] == "pkg/app.py"
    assert sec1["old_label"] == {
        "raw": EVIDENCE_OLD_BLOB,
        "status": "full",
        "algorithm": "sha1",
        "reason": None,
    }, sec1
    assert sec1["new_label"] == {
        "raw": EVIDENCE_NEW_BLOB,
        "status": "full",
        "algorithm": "sha1",
        "reason": None,
    }, sec1

    direct_detail = invoke(
        "lookup", "--patch", patch, *git_prep, "--path", "pkg/app.py"
    )
    assert direct_detail["projection"] == "detail", direct_detail
    assert [s["id"] for s in direct_detail["sections"]] == [1, 2], direct_detail
    assert direct_detail["sections"][0]["edits"] == [
        {
            "old": {"start_line": 6, "end_line": 6},
            "new": {"start_line": 6, "end_line": 6},
        }
    ], direct_detail
    assert direct_detail["sections"][1]["edits"] == [
        {
            "old": {"start_line": 20, "end_line": 20},
            "new": {"start_line": 20, "end_line": 20},
        }
    ], direct_detail

    literal_inv = invoke(
        "lookup", "--patch", patch, "--paths", "literal", "--inventory"
    )
    assert literal_inv["snapshot_id"] != direct_inv["snapshot_id"], literal_inv
    assert literal_inv["settings"]["paths"] == "literal", literal_inv
    assert literal_inv["settings"]["git_object_format"] == "unknown", literal_inv
    assert [
        (s["id"], s["old"]["path"], s["new"]["path"]) for s in literal_inv["sections"]
    ] == [
        (1, "a/pkg/app.py", "b/pkg/app.py"),
        (2, "a/pkg/app.py", "b/pkg/app.py"),
    ], literal_inv

    destination = directory / "evidence.json"
    receipt = invoke("index", "--patch", patch, "--out", destination, *git_prep)
    assert receipt == {
        "format": "diffchunk-comparison",
        "format_version": 2,
        "parser_compatibility": 2,
        "snapshot_id": direct_inv["snapshot_id"],
        "patch_sha256": patch_sha256,
        "patch_length": len(EVIDENCE_PATCH),
        "counts": {
            "sections": 2,
            "edit_blocks": 2,
            "omissions": 0,
            "unresolved_sides": 0,
            "gaps": 0,
            "unassigned_gaps": 0,
        },
    }, receipt

    moved = directory / "moved-evidence.json"
    destination.rename(moved)
    saved = ["--evidence", "--file", moved, "--expect-id", receipt["snapshot_id"]]
    saved_inv = invoke("lookup", *saved, "--verify-patch", patch, "--inventory")
    assert saved_inv == direct_inv, saved_inv
    saved_detail = invoke(
        "lookup", *saved, "--verify-patch", patch, "--path", "pkg/app.py"
    )
    assert saved_detail == direct_detail, saved_detail

    direct_bytes_raw, direct_bytes = invoke_raw(
        "lookup",
        "--bytes",
        "--patch",
        patch,
        *git_prep,
        "--expect-id",
        receipt["snapshot_id"],
        "--section-id",
        "1",
    )
    assert direct_bytes["projection"] == "bytes", direct_bytes
    assert direct_bytes["delivery_complete"] is True, direct_bytes
    (direct_frag,) = direct_bytes["sections"]
    assert (
        base64.b64decode(direct_frag["bytes_base64"], validate=True)
        == EVIDENCE_SECTION_1
    )

    # Cap below the single-page encoded size so section 1 splits across multiple fragments.
    max_bytes = len(direct_bytes_raw) - 550
    token = None
    reassembled = bytearray()
    finalized = False
    pages = 0
    while True:
        args = [
            "--bytes",
            *saved,
            "--verify-patch",
            patch,
            "--section-id",
            "1",
            "--max-bytes",
            str(max_bytes),
        ]
        if token is not None:
            args.extend(["--continuation", token])
        raw_page, page = invoke_raw("lookup", *args)
        assert len(raw_page) <= max_bytes, (len(raw_page), max_bytes)
        assert page["projection"] == "bytes", page
        assert page["snapshot_id"] == receipt["snapshot_id"], page
        assert page["patch_sha256"] == patch_sha256, page
        assert page["patch_verified"] is True, page
        pages += 1
        for frag in page["sections"]:
            assert not finalized, frag
            assert frag["id"] == 1 and frag["start"] == 0, frag
            assert frag["total_bytes"] == len(EVIDENCE_SECTION_1), frag
            assert frag["sha256"] == sec1_sha256, frag
            assert frag["byte_offset"] == len(reassembled), frag
            decoded = base64.b64decode(frag["bytes_base64"], validate=True)
            assert len(decoded) == frag["byte_length"] > 0, frag
            reassembled.extend(decoded)
            finalized = frag["section_final"]
        if page["delivery_complete"]:
            assert page["continuation"] is None, page
            break
        assert isinstance(page["continuation"], str) and page["continuation"], page
        token = page["continuation"]
    assert pages >= 3 and finalized, (pages, finalized)
    assert bytes(reassembled) == EVIDENCE_SECTION_1
    assert hashlib.sha256(reassembled).hexdigest() == sec1_sha256

    agreement = invoke(
        "lookup",
        "--check-sources",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
    )
    direct_agreement = invoke(
        "lookup",
        "--check-sources",
        "--patch",
        patch,
        *git_prep,
        "--expect-id",
        receipt["snapshot_id"],
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
    )
    assert agreement == direct_agreement, agreement
    assert agreement["projection"] == "agreement", agreement
    assert agreement["patch_verified"] is True, agreement
    assert agreement["transformation"] == {
        "status": "agreement",
        "reason": None,
    }, agreement
    assert agreement["git_blobs"] == {
        "old": {
            "status": "match",
            "algorithm": "sha1",
            "expected": EVIDENCE_OLD_BLOB,
            "actual": EVIDENCE_OLD_BLOB,
            "reason": None,
        },
        "new": {
            "status": "match",
            "algorithm": "sha1",
            "expected": EVIDENCE_NEW_BLOB,
            "actual": EVIDENCE_NEW_BLOB,
            "reason": None,
        },
    }, agreement

    stale = invoke(
        "lookup",
        "--check-sources",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        stale_src,
    )
    assert stale["transformation"] == {
        "status": "mismatch",
        "reason": "trailing_content_mismatch",
    }, stale
    assert stale["git_blobs"]["old"]["status"] == "match", stale
    assert stale["git_blobs"]["new"] == {
        "status": "mismatch",
        "algorithm": "sha1",
        "expected": EVIDENCE_NEW_BLOB,
        "actual": EVIDENCE_STALE_BLOB,
        "reason": "blob_digest_mismatch",
    }, stale

    wrong_id = "0" * 64
    assert b"snapshot ID" in invoke(
        "info", "--evidence", "--file", moved, "--expect-id", wrong_id, status=1
    )
    assert b"snapshot ID" in invoke(
        "lookup",
        "--bytes",
        "--evidence",
        "--file",
        moved,
        "--expect-id",
        wrong_id,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        status=1,
    )
    assert b"snapshot ID" in invoke(
        "lookup",
        "--check-sources",
        "--evidence",
        "--file",
        moved,
        "--expect-id",
        wrong_id,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
        status=1,
    )

    patch.write_bytes(
        EVIDENCE_PATCH.replace(
            b"PATCH_BODY_MARKER_BETA_OLD", b"PATCH_BODY_MARKER_BETA_ALT"
        )
    )
    assert patch.stat().st_size == len(EVIDENCE_PATCH)
    assert b"digest" in invoke(
        "lookup", *saved, "--verify-patch", patch, "--inventory", status=1
    )
    assert b"digest" in invoke(
        "lookup",
        "--bytes",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        status=1,
    )
    assert b"digest" in invoke(
        "lookup",
        "--check-sources",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
        status=1,
    )

    patch.unlink()
    inspected = invoke("info", *saved)
    assert all(inspected[key] == value for key, value in receipt.items()), inspected
    assert inspected["patch_verified"] is False, inspected
    hist_inv = invoke("lookup", *saved, "--inventory")
    assert hist_inv == {**direct_inv, "patch_verified": False}, hist_inv
    hist_detail = invoke("lookup", *saved, "--path", "pkg/app.py")
    assert hist_detail == {**direct_detail, "patch_verified": False}, hist_detail

    invoke("lookup", "--bytes", *saved, "--section-id", "1", status=1)
    invoke(
        "lookup",
        "--bytes",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        status=1,
    )
    invoke(
        "lookup",
        "--check-sources",
        *saved,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
        status=1,
    )
    invoke(
        "lookup",
        "--check-sources",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--old-file",
        old_src,
        "--new-file",
        new_src,
        status=1,
    )

    for data in [
        moved.read_bytes(),
        json.dumps(inspected).encode(),
        json.dumps(hist_inv).encode(),
        json.dumps(hist_detail).encode(),
        json.dumps(agreement).encode(),
        json.dumps(stale).encode(),
    ]:
        for marker in (
            b"diff --git",
            b"@@ -5",
            b"PATCH_BODY_MARKER_ALPHA",
            b"PATCH_BODY_MARKER_BETA",
            b"SOURCE_ONLY_MARKER_KEEP",
            b"SOURCE_TAIL_MARKER",
            b"STALE_TAIL_CONTROL",
            b"old-segment-",
            b"new-segment-",
        ):
            assert marker not in data, marker

    print(
        f"Installed CLI passed versioned evidence checks ({pages} reassembled byte pages, source agreement, stale control and post-removal bounds).",
        flush=True,
    )


def check_cross_version(launcher, directory):
    raw_legacy = os.environ.get(LEGACY_LAUNCHER_ENV)
    if raw_legacy is None:
        return
    assert raw_legacy and Path(raw_legacy).is_absolute(), (
        f"{LEGACY_LAUNCHER_ENV} must be an absolute path: {raw_legacy!r}"
    )
    legacy = Path(raw_legacy).resolve(strict=True)
    assert legacy.is_file(), legacy
    assert legacy != launcher and not os.path.samefile(launcher, legacy), (
        launcher,
        legacy,
    )

    env = _clean_env()

    def invoke(target, operation, *args, status=0):
        raw, result = _run_cli(target, directory, env, operation, *args, status=status)
        return raw if status else result

    def invoke_raw(target, operation, *args):
        return _run_cli(target, directory, env, operation, *args, status=0)

    legacy_info = invoke(legacy, "info")
    assert legacy_info["package_version"] == "1.1.0", legacy_info
    assert legacy_info["response_version"] == 1, legacy_info
    assert legacy_info["parser_compatibility"] == 1, legacy_info
    assert legacy_info["readable_formats"] == [1], legacy_info
    assert legacy_info["writable_formats"] == [1], legacy_info
    assert {"info", "index", "lookup"} <= set(legacy_info["operations"]), legacy_info
    evidence_reject = invoke(legacy, "info", "--evidence", status=2)
    assert b"--evidence" in evidence_reject, evidence_reject
    print(
        f"Legacy reference launcher: {legacy}"
        f" (package={legacy_info['package_version']}"
        f" response={legacy_info['response_version']}"
        f" parser={legacy_info['parser_compatibility']}"
        f" formats={legacy_info['readable_formats']}/{legacy_info['writable_formats']})",
        flush=True,
    )

    patch = directory / "cross.diff"
    patch.write_bytes(CROSS_VERSION_PATCH)
    old_v1_file = directory / "legacy-v1.json"
    cand_v1_file = directory / "candidate-v1.json"
    cand_v2_file = directory / "candidate-v2.json"

    prep = [
        "--repository",
        "example/project",
        "--old-revision",
        "base",
        "--new-revision",
        "head",
    ]
    old_receipt = invoke(legacy, "index", "--patch", patch, "--out", old_v1_file, *prep)
    assert old_receipt["format_version"] == 1, old_receipt
    assert old_receipt["parser_compatibility"] == 1, old_receipt
    assert old_receipt["counts"]["sections"] == 5, old_receipt
    old_v1_bytes = old_v1_file.read_bytes()

    base_query = [
        "--file",
        old_v1_file,
        "--expect-id",
        old_receipt["snapshot_id"],
        "--verify-patch",
        patch,
        "--inventory",
    ]
    full_raw, full_page = invoke_raw(legacy, "lookup", *base_query)
    assert full_page["delivery_complete"] is True and len(full_page["sections"]) == 5
    max_bytes = len(full_raw) - 520
    paged_query = [*base_query, "--max-bytes", str(max_bytes)]

    first_raw, first_page = invoke_raw(legacy, "lookup", *paged_query)
    assert len(first_raw) <= max_bytes, (len(first_raw), max_bytes)
    assert first_page["delivery_complete"] is False, first_page
    assert isinstance(first_page["continuation"], str) and first_page["continuation"]

    seen_sections = list(first_page["sections"])
    old_token = first_page["continuation"]
    cand_token = first_page["continuation"]
    resumed_pages = 0
    while old_token is not None:
        old_raw, old_page = invoke_raw(
            legacy, "lookup", *paged_query, "--continuation", old_token
        )
        cand_raw, cand_page = invoke_raw(
            launcher, "lookup", *paged_query, "--continuation", cand_token
        )
        assert len(old_raw) <= max_bytes and len(cand_raw) <= max_bytes
        assert cand_page == old_page, (cand_page, old_page)
        assert cand_raw == old_raw
        seen_sections.extend(cand_page["sections"])
        resumed_pages += 1
        old_token = old_page["continuation"]
        cand_token = cand_page["continuation"]
    assert resumed_pages >= 2, resumed_pages
    assert seen_sections == full_page["sections"]
    assert old_v1_file.read_bytes() == old_v1_bytes

    cand_v1_receipt = invoke(
        launcher, "index", "--patch", patch, "--out", cand_v1_file, *prep
    )
    assert cand_v1_receipt == old_receipt, cand_v1_receipt
    cand_v1_bytes = cand_v1_file.read_bytes()
    old_inspected = invoke(
        legacy,
        "info",
        "--file",
        cand_v1_file,
        "--expect-id",
        cand_v1_receipt["snapshot_id"],
        "--verify-patch",
        patch,
    )
    assert old_inspected["snapshot_id"] == cand_v1_receipt["snapshot_id"]
    assert old_inspected["patch_verified"] is True
    old_opened = invoke(
        legacy,
        "lookup",
        "--file",
        cand_v1_file,
        "--expect-id",
        cand_v1_receipt["snapshot_id"],
        "--inventory",
    )
    assert old_opened["delivery_complete"] is True
    assert old_opened["sections"] == full_page["sections"]
    assert cand_v1_file.read_bytes() == cand_v1_bytes

    cand_v2_receipt = invoke(
        launcher,
        "index",
        "--patch",
        patch,
        "--out",
        cand_v2_file,
        "--paths",
        "git",
        "--git-object-format",
        "sha1",
        *prep,
    )
    assert cand_v2_receipt["format_version"] == 2, cand_v2_receipt
    assert cand_v2_receipt["parser_compatibility"] == 2, cand_v2_receipt
    cand_v2_bytes = cand_v2_file.read_bytes()
    info_err = invoke(legacy, "info", "--file", cand_v2_file, status=1)
    assert b"Error:" in info_err and b"saved comparison" in info_err, info_err
    lookup_err = invoke(
        legacy, "lookup", "--file", cand_v2_file, "--inventory", status=1
    )
    assert b"Error:" in lookup_err and b"saved comparison" in lookup_err, lookup_err
    assert cand_v2_file.read_bytes() == cand_v2_bytes

    print(
        f"Cross-version legacy reference checks passed ({resumed_pages + 1} v1 pages matched oracle, candidate v1 accepted, candidate v2 rejected without mutation).",
        flush=True,
    )


async def check_discovery(session):
    info = await session.initialize()
    assert info.server_info.name == "diffchunk", info.server_info
    assert info.server_info.version == version("diffchunk"), info.server_info
    assert info.protocol_version == "2025-11-25", info.protocol_version

    listed = await session.list_tools()
    names = sorted(tool.name for tool in listed.tools)
    assert listed.next_cursor is None and names == sorted(PARAMETERS), names
    for tool in listed.tools:
        schema = tool.input_schema
        expected = {"absolute_file_path": STRING, **PARAMETERS[tool.name]}
        properties = {
            name: {k: v for k, v in prop.items() if k not in ("title", "description")}
            for name, prop in schema["properties"].items()
        }
        assert schema["type"] == "object", tool.name
        assert json.dumps(properties, sort_keys=True) == json.dumps(
            expected, sort_keys=True
        ), (tool.name, properties)
        required = {name for name, prop in expected.items() if "default" not in prop}
        assert set(schema["required"]) == required, (tool.name, schema["required"])
        read_only = tool.name != "unload_diff"
        assert tool.annotations.read_only_hint is read_only, tool.name
        assert "output_schema" not in tool.model_fields_set, tool.name


async def read_current(session):
    response = await session.read_resource(CURRENT)
    (content,) = response.contents
    assert str(content.uri) == CURRENT, content.uri
    return json.loads(content.text)


async def check_resources(session, directory):
    listed = await session.list_resources()
    assert listed.next_cursor is None and [str(r.uri) for r in listed.resources] == [
        CURRENT
    ], listed
    state = await read_current(session)
    assert state == EMPTY, state

    path = directory / "example.diff"
    diff = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-old\n+new\n"
    path.write_text(diff, encoding="utf-8")
    arguments = {"absolute_file_path": str(path)}
    loaded = await session.call_tool("load_diff", arguments)
    assert not loaded.is_error, loaded.content
    state = await read_current(session)
    assert state == {
        "loaded": True,
        "total_sessions": 1,
        "sessions": [
            {"file_path": str(path), "chunks": 1, "files": 1, "total_lines": 6}
        ],
    }, state
    unloaded = await session.call_tool("unload_diff", arguments)
    assert not unloaded.is_error, unloaded.content
    state = await read_current(session)
    assert state == EMPTY, state


async def main(launcher):
    with TemporaryDirectory() as directory:
        server = StdioServerParameters(
            command=launcher, cwd=directory, env={"PYTHONNOUSERSITE": "1"}
        )
        async with (
            stdio_client(server) as (reader, writer),
            ClientSession(reader, writer, read_timeout_seconds=30) as session,
        ):
            await check_discovery(session)
            await check_resources(session, Path(directory).resolve())
    print("Installed server passed initialization, tool discovery and resource checks.")


if __name__ == "__main__":
    launcher = Path(sys.argv[1]).resolve(strict=True)
    print(f"Installed launcher: {launcher}", flush=True)
    with TemporaryDirectory() as directory:
        check_cli(launcher, Path(directory).resolve())
    with TemporaryDirectory() as directory:
        check_evidence_cli(launcher, Path(directory).resolve())
    with TemporaryDirectory() as directory:
        check_cross_version(launcher, Path(directory).resolve())
    asyncio.run(main(str(launcher)))
