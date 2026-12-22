"""Check installed command-line navigation and the server's stdio contract."""

import asyncio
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


def check_cli(launcher, directory):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("DIFFCHUNK_MAX_CHUNK_BYTES", None)
    env.pop("DIFFCHUNK_MAX_OUTPUT_BYTES", None)

    def invoke(operation, *args, status=0):
        run = subprocess.run(
            [launcher, "cli", operation, *args],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert run.returncode == status, (operation, run.returncode, run.stderr)
        if status:
            assert not run.stdout and run.stderr, run
            return run.stderr
        assert not run.stderr, run.stderr
        assert run.stdout.endswith(b"\n") and run.stdout.count(b"\n") == 1, run.stdout
        response = json.loads(run.stdout.decode("utf-8"))
        assert response["response_version"] == 1, response
        assert response["operation"] == operation, response
        return response["result"]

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
