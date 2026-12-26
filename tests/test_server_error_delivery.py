"""Tests for the server's ToolError boundary and registered wire schemas.

mcp 2.x masks unexpected tool exceptions server-side, so the tools layer's
ValueError text (the agent-facing error contract) must survive via the
ToolError boundary wrapper in src/server.py. Client-side, a ToolError reaches
the caller as `Error executing tool <name>: <message>`.
"""

import asyncio
from pathlib import Path

import pytest
from mcp.client._memory import InMemoryTransport
from mcp.client.session import ClientSession
from mcp.server.mcpserver.exceptions import ToolError

from src.server import load_diff
from src.server import mcp as server

MISSING_DIFF = str(Path(__file__).parent / "test_data" / "does-not-exist.diff")
MISSING_MESSAGE = (
    f"Diff file not found: {MISSING_DIFF}. "
    "Verify the file exists and the path is absolute."
)
WORKING_DIFF = str(Path(__file__).parent / "test_data" / "minimal_working.diff")


def test_tools_registered():
    names = sorted(tool.name for tool in asyncio.run(server.list_tools()))
    assert names == [
        "find_chunks_for_files",
        "get_chunk",
        "get_file_diff",
        "get_file_diffs",
        "list_chunks",
        "load_diff",
        "lookup_patch",
        "unload_diff",
    ]


def test_missing_diff_surfaces_as_tool_error_with_documented_client_form():
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(server.call_tool("load_diff", {"absolute_file_path": MISSING_DIFF}))
    assert str(excinfo.value) == f"Error executing tool load_diff: {MISSING_MESSAGE}"


def test_boundary_wraps_value_error_with_identical_message():
    with pytest.raises(ToolError) as excinfo:
        load_diff(absolute_file_path=MISSING_DIFF)
    assert str(excinfo.value) == MISSING_MESSAGE


def test_wire_round_trip_delivers_tool_error_with_documented_client_form():
    """A real client over an in-memory transport sees the error contract end-to-end."""

    async def collect():
        async with (
            InMemoryTransport(server) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            await session.call_tool("load_diff", {"absolute_file_path": WORKING_DIFF})
            result = await session.call_tool(
                "get_file_diff",
                {"absolute_file_path": WORKING_DIFF, "file_path": "missing.txt"},
            )
            await session.call_tool("unload_diff", {"absolute_file_path": WORKING_DIFF})
            return result

    result = asyncio.run(collect())
    assert result.is_error is True
    assert result.content[0].text == (
        "Error executing tool get_file_diff: "
        "No file matching 'missing.txt' found in diff. "
        "Available files: file1.txt. "
        "Use find_chunks_for_files to search by pattern."
    )


def test_load_diff_wire_schema_preserved():
    registered = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    schema = registered["load_diff"].input_schema

    assert schema["properties"]["absolute_file_path"]["description"] == (
        "Absolute path to the diff file to load"
    )
    assert schema["properties"]["max_chunk_lines"]["description"] == (
        "Maximum lines per chunk"
    )
    assert schema["properties"]["max_chunk_lines"]["default"] == 1000
    assert schema["required"] == ["absolute_file_path"]
