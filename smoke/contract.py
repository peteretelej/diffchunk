"""Check discovery and resource state through the installed server's stdio interface."""

import asyncio
import json
import sys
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
        server = StdioServerParameters(command=launcher, cwd=directory)
        async with (
            stdio_client(server) as (reader, writer),
            ClientSession(reader, writer, read_timeout_seconds=30) as session,
        ):
            await check_discovery(session)
            await check_resources(session, Path(directory).resolve())
    print("Installed server passed initialization, tool discovery and resource checks.")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
