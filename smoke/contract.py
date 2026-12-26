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
    "lookup_patch": {
        "section_id": NULLABLE_INTEGER,
        "expect_id": NULLABLE_STRING,
        "content_encoding": NULLABLE_STRING,
        "old_encoding": NULLABLE_STRING,
        "new_encoding": NULLABLE_STRING,
        "paths": {
            "type": "string",
            "enum": ["git", "literal", "unknown"],
            "default": "unknown",
        },
        "encoding": {"type": "string", "default": "auto"},
        "git_object_format": {
            "type": "string",
            "enum": ["sha1", "sha256", "unknown"],
            "default": "unknown",
        },
        "max_bytes": {"type": "integer", "default": 20000},
        "continuation": NULLABLE_STRING,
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
CR_PATCH = (
    b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n"
    b" def bare():\r    x = 1\n-    return 1\n+    return 2\rrest\n"
)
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


# Authentic format 2 (parser_compatibility 2) saved comparison produced by diffchunk 1.1.1.
LEGACY_FORMAT_2_V2_PATCH = b"diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"
LEGACY_FORMAT_2_V2_SNAPSHOT_ID = (
    "ba1d4bce0974b1cca662ab45a384e9cee01bb2fc2d3f615f10c5690eb1f95660"
)
LEGACY_FORMAT_2_V2_SAVED = (
    b'{"counts":{"edit_blocks":1,"gaps":0,"omissions":0,"sections":1,"unassigned_gaps":0,"unresolved_sides":0},'
    b'"facts":{"gaps":[],"parser_compatibility":2,"patch_length":77,'
    b'"patch_sha256":"7e73f55e768e2ff0e72a114b4bb4c2cd2c18c68e03dc600c9f567b9792bd5656",'
    b'"sections":[{"binary":false,"coordinate_status":"available","edits":['
    b'{"new":{"end_line":1,"start_line":1},"old":{"end_line":1,"start_line":1}}],'
    b'"id":1,"kind":"modify","new":{"labels":[{"decoded":"b/app.py","raw":"b/app.py"}],'
    b'"path":"app.py","present":true,"reason":null,"status":"resolved"},'
    b'"new_label":null,"new_mode":null,'
    b'"old":{"labels":[{"decoded":"a/app.py","raw":"a/app.py"}],'
    b'"path":"app.py","present":true,"reason":null,"status":"resolved"},'
    b'"old_label":null,"old_mode":null,"reason":null,'
    b'"sha256":"7e73f55e768e2ff0e72a114b4bb4c2cd2c18c68e03dc600c9f567b9792bd5656",'
    b'"span":{"end":77,"start":0}}],'
    b'"settings":{"decoding_policy":"auto","encoding":"utf-8","git_object_format":"unknown","paths":"git"}},'
    b'"format":"diffchunk-comparison","format_version":2,'
    b'"integrity":"96ac9a0096be9db48512e0bca1cc0afb62f7ba19edee49d578a6d089c4badf6d",'
    b'"parser_compatibility":2,"patch_length":77,'
    b'"patch_sha256":"7e73f55e768e2ff0e72a114b4bb4c2cd2c18c68e03dc600c9f567b9792bd5656",'
    b'"provenance":{"comparison_settings":null,"new_revision":"head111",'
    b'"old_revision":"base111","repository":"example/v111"},'
    b'"snapshot_id":"ba1d4bce0974b1cca662ab45a384e9cee01bb2fc2d3f615f10c5690eb1f95660"}'
)

# Inline copy of tests/test_data/mixed_encoding/ (UTF-8, Windows-1252, Shift-JIS) so
# smoke/contract.py has zero runtime dependency on the source checkout.
MIXED_PATCH = (
    b"diff --git old/a.txt new/a.txt\n"
    b"index 3367afdbbf91e638efe983616377c60477cc6612..572eb43fe8e34fb87d01c69e01151ff696022924 100644\n"
    b"--- old/a.txt\n"
    b"+++ new/a.txt\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+caf\xc3\xa9\n"
    b"diff --git old/b.txt new/b.txt\n"
    b"index 3367afdbbf91e638efe983616377c60477cc6612..c8c22b19ddc598544c30f96e3eac334ba5e829c3 100644\n"
    b"--- old/b.txt\n"
    b"+++ new/b.txt\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+\x93price \x80\x94\n"
    b"diff --git old/c.txt new/c.txt\n"
    b"index 3367afdbbf91e638efe983616377c60477cc6612..05009d66e4e68b57af9d5bc4cc77aad17ebd0bb7 100644\n"
    b"--- old/c.txt\n"
    b"+++ new/c.txt\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+\x93\xfa\x96{\x8c\xea\n"
)
MIXED_PATCH_SHA256 = "3d5b6a4009932c76564baa3c2da026a55e1a71297eebfa2adc04105de13b517d"
MIXED_OLD_SOURCES = {
    "a.txt": b"old\n",
    "b.txt": b"old\n",
    "c.txt": b"old\n",
}
MIXED_NEW_SOURCES = {
    "a.txt": b"caf\xc3\xa9\n",
    "b.txt": b"\x93price \x80\x94\n",
    "c.txt": b"\x93\xfa\x96{\x8c\xea\n",
}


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
    assert info["parser_compatibility"] == 3, info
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
    assert {"inventory", "detail", "bytes", "agreement", "text"} <= set(
        info["projections"]
    ), info
    assert {"utf-8", "cp1252", "shift_jis", "utf-16-le", "utf-32-le"} <= set(
        info["encodings"]
    ), info
    assert {"utf-8", "cp1252", "shift_jis"} <= set(info["content_encodings"]), info
    assert (
        "utf-16-le" not in info["content_encodings"]
        and "utf-7" not in info["encodings"]
    ), info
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

    cr_patch = directory / "embedded-cr.diff"
    cr_patch.write_bytes(CR_PATCH)
    for mode in ("raw", "annotated", "compact"):
        content = invoke(
            "chunk", "--patch", cr_patch, "--number", "1", "--format", mode
        )
        expected = (
            "+    return 2\rrest" if mode == "raw" else "   2 +    return 2\rrest"
        )
        assert expected in content, content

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
    assert direct_inv["parser_compatibility"] == 3, direct_inv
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
    assert sec1["text_decodability"] == "decodable", sec1
    assert sec2["text_decodability"] == "decodable", sec2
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
        "parser_compatibility": 3,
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

    # Multi-page --section-text pagination and continuation encoding-binding check.
    full_text_raw, full_text = invoke_raw(
        "lookup",
        "--section-text",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
    )
    assert full_text["projection"] == "text", full_text
    assert full_text["delivery_complete"] is True, full_text
    text_max_bytes = len(full_text_raw) - 250
    text_token = None
    first_text_token = None
    collected_lines = []
    text_pages = 0
    while True:
        args = [
            "--section-text",
            *saved,
            "--verify-patch",
            patch,
            "--section-id",
            "1",
            "--max-bytes",
            str(text_max_bytes),
        ]
        if text_token is not None:
            args.extend(["--continuation", text_token])
        raw_text_page, text_page = invoke_raw("lookup", *args)
        assert len(raw_text_page) <= text_max_bytes, (
            len(raw_text_page),
            text_max_bytes,
        )
        assert text_page["projection"] == "text", text_page
        assert text_page["snapshot_id"] == receipt["snapshot_id"], text_page
        text_pages += 1
        for hunk in text_page["hunks"]:
            assert hunk["line_offset"] == len(collected_lines), hunk
            collected_lines.extend(hunk["lines"])
        if text_page["delivery_complete"]:
            assert text_page["continuation"] is None, text_page
            break
        assert (
            isinstance(text_page["continuation"], str) and text_page["continuation"]
        ), text_page
        if first_text_token is None:
            first_text_token = text_page["continuation"]
        text_token = text_page["continuation"]
    assert text_pages >= 2 and first_text_token is not None, text_pages
    assert collected_lines == full_text["hunks"][0]["lines"], collected_lines
    assert b"continuation" in invoke(
        "lookup",
        "--section-text",
        *saved,
        "--verify-patch",
        patch,
        "--section-id",
        "1",
        "--max-bytes",
        str(text_max_bytes),
        "--content-encoding",
        "cp1252",
        "--continuation",
        first_text_token,
        status=1,
    )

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

    # Mixed-encoding workflow (UTF-8, Windows-1252, Shift-JIS) with zero checkout dependency.
    assert hashlib.sha256(MIXED_PATCH).hexdigest() == MIXED_PATCH_SHA256
    mixed_patch = directory / "mixed.patch"
    mixed_patch.write_bytes(MIXED_PATCH)
    mixed_old_dir = directory / "mixed-old"
    mixed_new_dir = directory / "mixed-new"
    mixed_old_dir.mkdir()
    mixed_new_dir.mkdir()
    for name, content in MIXED_OLD_SOURCES.items():
        (mixed_old_dir / name).write_bytes(content)
    for name, content in MIXED_NEW_SOURCES.items():
        (mixed_new_dir / name).write_bytes(content)

    mixed_prep = ["--paths", "literal", "--git-object-format", "sha1"]
    mixed_saved_file = directory / "mixed-comparison.json"
    mixed_receipt = invoke(
        "index", "--patch", mixed_patch, "--out", mixed_saved_file, *mixed_prep
    )
    assert mixed_receipt["parser_compatibility"] == 3, mixed_receipt
    assert mixed_receipt["patch_sha256"] == MIXED_PATCH_SHA256, mixed_receipt
    assert mixed_receipt["counts"]["sections"] == 3, mixed_receipt

    mixed_saved = [
        "--file",
        mixed_saved_file,
        "--expect-id",
        mixed_receipt["snapshot_id"],
    ]
    mixed_direct_inv = invoke(
        "lookup", "--patch", mixed_patch, *mixed_prep, "--inventory"
    )
    mixed_saved_inv = invoke(
        "lookup", *mixed_saved, "--verify-patch", mixed_patch, "--inventory"
    )
    assert mixed_saved_inv == mixed_direct_inv, mixed_saved_inv
    assert mixed_direct_inv["parser_compatibility"] == 3, mixed_direct_inv
    assert [
        (s["id"], s["kind"], s["old"]["path"], s["new"]["path"], s["text_decodability"])
        for s in mixed_direct_inv["sections"]
    ] == [
        (1, "modify", "old/a.txt", "new/a.txt", "decodable"),
        (2, "modify", "old/b.txt", "new/b.txt", "undecodable"),
        (3, "modify", "old/c.txt", "new/c.txt", "undecodable"),
    ], mixed_direct_inv["sections"]
    mixed_saved_bytes = mixed_saved_file.read_bytes()
    for body_marker in (b"caf\xc3\xa9", b"\x93price", b"\x93\xfa", b"@@ -1", b"-old"):
        assert body_marker not in mixed_saved_bytes, body_marker

    for section, filename in zip(
        mixed_direct_inv["sections"], ("a.txt", "b.txt", "c.txt"), strict=True
    ):
        sid = str(section["id"])
        expected_bytes = MIXED_PATCH[section["span"]["start"] : section["span"]["end"]]
        bytes_res = invoke(
            "lookup",
            "--bytes",
            *mixed_saved,
            "--verify-patch",
            mixed_patch,
            "--section-id",
            sid,
        )
        assert bytes_res["delivery_complete"] is True, bytes_res
        (frag,) = bytes_res["sections"]
        assert base64.b64decode(frag["bytes_base64"], validate=True) == expected_bytes
        assert frag["sha256"] == section["sha256"], frag

        agree = invoke(
            "lookup",
            "--check-sources",
            *mixed_saved,
            "--verify-patch",
            mixed_patch,
            "--section-id",
            sid,
            "--old-file",
            mixed_old_dir / filename,
            "--new-file",
            mixed_new_dir / filename,
        )
        assert agree["transformation"] == {
            "status": "agreement",
            "reason": None,
        }, agree
        assert agree["git_blobs"]["old"]["status"] == "match", agree
        assert agree["git_blobs"]["new"]["status"] == "match", agree

    def check_section_text(section_id, *extra_args):
        direct_raw, _ = invoke_raw(
            "lookup",
            "--section-text",
            "--patch",
            mixed_patch,
            *mixed_prep,
            "--expect-id",
            mixed_receipt["snapshot_id"],
            "--section-id",
            str(section_id),
            *extra_args,
        )
        saved_raw, saved_res = invoke_raw(
            "lookup",
            "--section-text",
            *mixed_saved,
            "--verify-patch",
            mixed_patch,
            "--section-id",
            str(section_id),
            *extra_args,
        )
        assert saved_raw == direct_raw, (section_id, extra_args)
        assert saved_res["projection"] == "text", saved_res
        return saved_res

    sec1_default = check_section_text(1)
    assert sec1_default["hunks"][0]["lines"][1]["status"] == "decoded", sec1_default
    assert sec1_default["hunks"][0]["lines"][1]["text"] == "caf\u00e9", sec1_default

    sec2_default = check_section_text(2)
    sec2_add = sec2_default["hunks"][0]["lines"][1]
    assert (
        sec2_add["status"] == "undecodable"
        and sec2_add["text"] is None
        and sec2_add["reason"] == "undecodable_bytes"
    ), sec2_add
    sec2_cp1252 = check_section_text(2, "--content-encoding", "cp1252")
    assert sec2_cp1252["hunks"][0]["lines"][1]["status"] == "decoded", sec2_cp1252
    assert sec2_cp1252["hunks"][0]["lines"][1]["text"] == "\u201cprice \u20ac\u201d", (
        sec2_cp1252
    )

    sec3_default = check_section_text(3)
    sec3_add = sec3_default["hunks"][0]["lines"][1]
    assert (
        sec3_add["status"] == "undecodable"
        and sec3_add["text"] is None
        and sec3_add["reason"] == "undecodable_bytes"
    ), sec3_add
    sec3_sjis = check_section_text(3, "--content-encoding", "shift_jis")
    assert sec3_sjis["hunks"][0]["lines"][1]["status"] == "decoded", sec3_sjis
    assert sec3_sjis["hunks"][0]["lines"][1]["text"] == "\u65e5\u672c\u8a9e", sec3_sjis

    # Authentic format 1 and stale parser_compatibility 2 saved files are rejected without mutation.
    legacy_file = directory / "legacy-v1.json"
    legacy_file.write_bytes(LEGACY_FORMAT_1_SAVED)
    info_err = invoke("info", "--file", legacy_file, status=1)
    assert b"format version 1" in info_err and b"cli index" in info_err, info_err
    lookup_err = invoke("lookup", "--file", legacy_file, "--inventory", status=1)
    assert b"format version 1" in lookup_err and b"cli index" in lookup_err, lookup_err
    assert legacy_file.read_bytes() == LEGACY_FORMAT_1_SAVED

    legacy_v2_file = directory / "legacy-v2.json"
    legacy_v2_file.write_bytes(LEGACY_FORMAT_2_V2_SAVED)
    legacy_v2_patch = directory / "legacy-v2.diff"
    legacy_v2_patch.write_bytes(LEGACY_FORMAT_2_V2_PATCH)
    v2_body_args = [
        "--file",
        legacy_v2_file,
        "--expect-id",
        LEGACY_FORMAT_2_V2_SNAPSHOT_ID,
        "--verify-patch",
        legacy_v2_patch,
        "--section-id",
        "1",
    ]
    for op, args in (
        ("info", ("--file", legacy_v2_file)),
        ("lookup", ("--file", legacy_v2_file, "--inventory")),
        ("lookup", ("--bytes", *v2_body_args)),
        ("lookup", ("--check-sources", *v2_body_args)),
        ("lookup", ("--section-text", *v2_body_args)),
    ):
        err = invoke(op, *args, status=1)
        assert b"Unsupported parser compatibility" in err and b"cli index" in err, (
            op,
            args,
            err,
        )
    assert legacy_v2_file.read_bytes() == LEGACY_FORMAT_2_V2_SAVED

    print(
        f"Installed CLI passed capabilities, live navigation, format 2 (parser 3) comparisons "
        f"({pages} reassembled byte pages, {text_pages} section-text pages, mixed-encoding UTF-8/cp1252/Shift-JIS workflows, "
        f"source agreement, stale control, post-removal bounds) and stale v2 + format 1 rejection.",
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


async def check_patch_reads(session, directory):
    path = directory / "changes.patch"
    arguments = {"absolute_file_path": str(path)}

    async def read(tool, **options):
        response = await session.call_tool(tool, arguments | options)
        assert not response.is_error, response.content
        return response.content[0].text

    path.write_bytes(CR_PATCH)
    raw = await read("get_chunk", chunk_number=1, include_context=False)
    assert raw == path.read_bytes().decode().removesuffix("\n"), raw
    assert await read("get_file_diff", file_path="x") == raw
    batch = json.loads(await read("get_file_diffs", file_paths=["x"]))
    assert batch["files"] == [{"path": "x", "diff": raw, "lines": 7}], batch
    for mode in ("annotated", "compact"):
        result = await read("get_chunk", chunk_number=1, format=mode)
        assert "   2 +    return 2\rrest" in result, result

    path.write_bytes(MIXED_PATCH)
    raw = await read("get_chunk", chunk_number=1)
    assert "new/c.txt" in raw and "[undecodable UTF-8:" in raw and "\ufffd" not in raw
    options = {"paths": "literal", "git_object_format": "sha1"}
    inventory = json.loads(await read("lookup_patch", **options))["result"]
    assert inventory["patch_sha256"] == MIXED_PATCH_SHA256
    assert inventory["scope"]["sections"] == 3 and inventory["scope"]["complete"]
    for section, codec, expected in [
        (1, "utf-8", "café"),
        (2, "cp1252", "“price €”"),
        (3, "shift_jis", "日本語"),
    ]:
        page = json.loads(
            await read(
                "lookup_patch",
                **options,
                expect_id=inventory["snapshot_id"],
                section_id=section,
                old_encoding="utf-8",
                new_encoding=codec,
            )
        )["result"]
        assert page["delivery_complete"] and page["patch_verified"], page
        lines = page["hunks"][0]["lines"]
        assert [line["text"] for line in lines] == ["old", expected], lines
    await read("unload_diff")
    print("Installed MCP passed Git record, file, batch and mixed section checks.")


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
            await check_patch_reads(session, Path(directory).resolve())
    print("Installed server passed initialization, tool discovery and resource checks.")


if __name__ == "__main__":
    launcher = Path(sys.argv[1]).resolve(strict=True)
    print(f"Installed launcher: {launcher}", flush=True)
    with TemporaryDirectory() as directory:
        check_cli(launcher, Path(directory).resolve())
    asyncio.run(main(str(launcher)))
