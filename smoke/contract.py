"""Check installed command-line navigation, format 2 comparisons, and the server's stdio contract."""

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

# Authentic format 1 saved comparison produced by diffchunk 1.1.0.
LEGACY_FORMAT_1_SAVED = (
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


def _clean_env():
    env = os.environ.copy()
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "DIFFCHUNK_MAX_CHUNK_BYTES",
        "DIFFCHUNK_MAX_OUTPUT_BYTES",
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

    def invoke_raw(operation, *args):
        return _run_cli(launcher, directory, env, operation, *args, status=0)

    info = invoke("info")
    assert info["package_version"] == version("diffchunk"), info
    assert info["response_version"] == 1, info
    assert "evidence_version" not in info, info
    assert info["parser_compatibility"] == 2, info
    assert info["readable_formats"] == [2] and info["writable_formats"] == [2], info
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
    assert {"git", "literal", "unknown"} <= set(info["path_semantics"]), info
    assert {"sha1", "sha256", "unknown"} <= set(info["git_object_formats"]), info
    assert {"inventory", "detail", "bytes", "agreement"} <= set(info["projections"]), (
        info
    )
    print(
        "Candidate capabilities:"
        f" package={info['package_version']}"
        f" response={info['response_version']}"
        f" parser={info['parser_compatibility']}"
        f" formats={info['readable_formats']}/{info['writable_formats']}"
        f" projections={info['projections']}",
        flush=True,
    )
    assert b"usage:" in invoke("lookup", status=2)
    assert b"--evidence" in invoke("info", "--evidence", status=2)

    # Live navigation commands stay intact.
    rename_patch = directory / "rename.diff"
    rename_patch.write_bytes(RENAME_PATCH)
    listed = invoke("list", "--patch", rename_patch)
    (chunk,) = listed["chunks"]
    assert chunk["files"] == ["old.py", "new.py"], chunk
    assert chunk["file_details"] == [
        {"path": "new.py", "lines": 13, "added": 1, "removed": 2}
    ], chunk
    assert "-obsolete" in invoke("chunk", "--patch", rename_patch, "--number", "1")

    # Unified format 2 comparison, bytes pagination, and source agreement checks.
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
    assert "evidence_version" not in direct_inv, direct_inv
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

    # Default --paths is unknown, standalone --git-object-format works, and literal keeps prefixes.
    default_inv = invoke(
        "lookup", "--patch", patch, "--git-object-format", "sha1", "--inventory"
    )
    assert default_inv["settings"]["paths"] == "unknown", default_inv
    assert default_inv["settings"]["git_object_format"] == "sha1", default_inv
    assert default_inv["sections"][0]["old"]["status"] == "unresolved", default_inv
    literal_inv = invoke(
        "lookup", "--patch", patch, "--paths", "literal", "--inventory"
    )
    assert (
        len(
            {
                direct_inv["snapshot_id"],
                default_inv["snapshot_id"],
                literal_inv["snapshot_id"],
            }
        )
        == 3
    )
    assert literal_inv["settings"]["paths"] == "literal", literal_inv
    assert literal_inv["settings"]["git_object_format"] == "unknown", literal_inv
    assert [
        (s["id"], s["old"]["path"], s["new"]["path"]) for s in literal_inv["sections"]
    ] == [
        (1, "a/pkg/app.py", "b/pkg/app.py"),
        (2, "a/pkg/app.py", "b/pkg/app.py"),
    ], literal_inv

    destination = directory / "comparison.json"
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

    moved = directory / "moved-comparison.json"
    destination.rename(moved)
    saved = ["--file", moved, "--expect-id", receipt["snapshot_id"]]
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
        "info", "--file", moved, "--expect-id", wrong_id, status=1
    )
    assert b"snapshot ID" in invoke(
        "lookup",
        "--bytes",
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
    with ThreadPoolExecutor(max_workers=2) as pool:
        inv_future = pool.submit(invoke, "lookup", *saved, "--inventory")
        det_future = pool.submit(invoke, "lookup", *saved, "--path", "pkg/app.py")
        hist_inv = inv_future.result()
        hist_detail = det_future.result()
    assert hist_inv == {**direct_inv, "patch_verified": False}, hist_inv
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

    # Authentic format 1 saved file is rejected with regeneration guidance without mutation.
    legacy_file = directory / "legacy-v1.json"
    legacy_file.write_bytes(LEGACY_FORMAT_1_SAVED)
    info_err = invoke("info", "--file", legacy_file, status=1)
    assert b"format version 1" in info_err and b"cli index" in info_err, info_err
    lookup_err = invoke("lookup", "--file", legacy_file, "--inventory", status=1)
    assert b"format version 1" in lookup_err and b"cli index" in lookup_err, lookup_err
    assert legacy_file.read_bytes() == LEGACY_FORMAT_1_SAVED

    print(
        f"Installed CLI passed capabilities, live navigation, format 2 comparisons ({pages} reassembled byte pages, source agreement, stale control, post-removal bounds) and format 1 rejection.",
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
    asyncio.run(main(str(launcher)))
