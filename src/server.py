"""MCP server implementation for diffchunk."""

import functools
import json
import logging
import os
import sys
from collections.abc import Callable
from importlib.metadata import version
from typing import Annotated, Any, TypeVar, cast

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .comparison import GitObjectFormat, PathSemantics
from .lookup import (
    RESPONSE_VERSION,
    Provenance,
    encode_response,
    lookup,
    lookup_text,
    normalize_selection,
    read_evidence,
)
from .tools import DiffChunkTools

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("diffchunk")

mcp = MCPServer("diffchunk", version=version("diffchunk"))
tools = DiffChunkTools()

F = TypeVar("F", bound=Callable[..., str])


def _register_tool(annotations: ToolAnnotations) -> Callable[[F], F]:
    """Register a tool, surfacing tools-layer ValueError text as ToolError (2.x masks other exceptions server-side)."""

    def apply(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> str:
            try:
                return func(*args, **kwargs)
            except ValueError as e:
                raise ToolError(str(e)) from e

        registered = cast(
            F, mcp.tool(annotations=annotations, structured_output=False)(wrapper)
        )
        return registered

    return apply


@mcp.resource("diffchunk://current")
def current_overview() -> str:
    """Overview of all currently loaded diff files."""
    return json.dumps(tools.get_current_overview(), indent=2)


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def load_diff(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file to load")
    ],
    max_chunk_lines: Annotated[
        int, Field(description="Maximum lines per chunk")
    ] = 1000,
    max_chunk_bytes: Annotated[
        int | None,
        Field(
            description="Maximum UTF-8 bytes per chunk (default: 12000, env DIFFCHUNK_MAX_CHUNK_BYTES)"
        ),
    ] = None,
    skip_trivial: Annotated[
        bool, Field(description="Skip whitespace-only changes")
    ] = True,
    skip_generated: Annotated[
        bool, Field(description="Skip generated files and build artifacts")
    ] = True,
    include_patterns: Annotated[
        str | None,
        Field(description="Comma-separated glob patterns for files to include"),
    ] = None,
    exclude_patterns: Annotated[
        str | None,
        Field(description="Comma-separated glob patterns for files to exclude"),
    ] = None,
    context_lines: Annotated[
        int | None,
        Field(
            description="Number of context lines around each change (default: keep all from diff file)"
        ),
    ] = None,
) -> str:
    """Parse and load a diff file with custom chunking settings. Use this tool ONLY when you need non-default settings (custom chunk sizes, filtering patterns). Otherwise, use list_chunks, get_chunk, or find_chunks_for_files which auto-load with optimal defaults. CRITICAL: You must use an absolute directory path - relative paths will fail. The diff file will be too large for direct reading, so you MUST use diffchunk tools for navigation. When using tracking documents for analysis, remember to clean up tracking state before presenting final results. The response includes a `files_excluded` count showing how many files were removed by exclude_patterns. Chunk byte size can be tuned with `max_chunk_bytes` (default 12000 bytes per chunk, or the `DIFFCHUNK_MAX_CHUNK_BYTES` environment variable)."""
    logger.info("load_diff: %s", os.path.basename(absolute_file_path))
    logger.debug("load_diff full path: %s", absolute_file_path)
    result = tools.load_diff(
        absolute_file_path=absolute_file_path,
        max_chunk_lines=max_chunk_lines,
        max_chunk_bytes=max_chunk_bytes,
        skip_trivial=skip_trivial,
        skip_generated=skip_generated,
        include_patterns=include_patterns,
        exclude_patterns=exclude_patterns,
        context_lines=context_lines,
    )
    return json.dumps(result, indent=2)


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def lookup_patch(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the original patch")
    ],
    section_id: Annotated[
        int | None, Field(strict=True, description="One section ID from the inventory")
    ] = None,
    expect_id: str | None = None,
    content_encoding: str | None = None,
    old_encoding: str | None = None,
    new_encoding: str | None = None,
    paths: PathSemantics = "unknown",
    encoding: str = "auto",
    git_object_format: GitObjectFormat = "unknown",
    max_bytes: Annotated[int, Field(strict=True)] = 20000,
    continuation: str | None = None,
) -> str:
    """Inventory the original unfiltered patch, then read exact lines by section ID.

    Start with just the patch path. Pass result.snapshot_id as expect_id and
    one section_id for text, Git line numbers, byte spans and decoding status.
    Use content_encoding or paired old_encoding and new_encoding for that section.
    Strict Python codecs apply. Successful decoding cannot prove author intent.
    Keep every argument unchanged when resuming with result.continuation.
    Use paths="git" only for known a/ and b/ prefixes, or "literal" for intact labels.
    """
    inventory = section_id is None
    if inventory and any(
        value is not None for value in (content_encoding, old_encoding, new_encoding)
    ):
        raise ValueError("Content encodings require section_id")
    if not inventory and not expect_id:
        raise ValueError("Section text requires expect_id from the inventory")
    selection = normalize_selection(
        inventory,
        [],
        [] if section_id is None else [section_id],
        text_projection=not inventory,
    )
    path, _ = tools.canonical_path(absolute_file_path)
    try:
        verified = read_evidence(
            path, encoding, paths, git_object_format, Provenance(), expect_id
        )
    except OSError as e:
        raise ValueError(f"Cannot access file {absolute_file_path}: {e}") from e

    def encode(result: dict[str, Any]) -> bytes:
        return encode_response("lookup", result, False)

    if inventory:
        page = lookup(
            verified,
            selection,
            response_version=RESPONSE_VERSION,
            text=False,
            max_bytes=max_bytes,
            continuation=continuation,
            encode_response=encode,
            expected_id=expect_id,
        )
    else:
        page = lookup_text(
            verified,
            selection,
            content_encoding=content_encoding,
            old_encoding=old_encoding,
            new_encoding=new_encoding,
            response_version=RESPONSE_VERSION,
            text=False,
            max_bytes=max_bytes,
            continuation=continuation,
            encode_response=encode,
            expected_id=expect_id,
        )
    return page.decode("utf-8")


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def list_chunks(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file")
    ],
) -> str:
    """Get an overview of all chunks in a diff file with file mappings and summaries. Auto-loads the diff file with optimal defaults if not already loaded. Use this as your first step to understand the scope and structure of changes before diving into specific chunks. CRITICAL: You must use an absolute directory path - relative paths will fail. DO NOT attempt to read the diff file directly as it will exceed context limits. This tool provides the roadmap for systematic chunk-by-chunk analysis. If using tracking documents to resume analysis, use this to orient yourself to remaining work. Each chunk includes a `token_count` estimate, and the response includes `total_token_count` for context-budget planning. Each `file_details` entry also carries `added`/`removed` line counts for per-file change stats. Scan `file_details` to orient on which files changed before fetching chunks."""
    logger.info("list_chunks: %s", os.path.basename(absolute_file_path))
    logger.debug("list_chunks full path: %s", absolute_file_path)
    result = tools.list_chunks(absolute_file_path=absolute_file_path)
    return json.dumps(result, indent=2)


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def get_chunk(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file")
    ],
    chunk_number: Annotated[
        int, Field(description="The chunk number to retrieve (1-indexed)")
    ],
    include_context: Annotated[
        bool, Field(description="Include chunk header with metadata")
    ] = True,
    format: Annotated[
        str,
        Field(
            description="Output format: 'raw' (default, standard diff), 'annotated' (line numbers, new/old hunk separation), 'compact' (line numbers, new hunks only)"
        ),
    ] = "raw",
) -> str:
    """Retrieve a numbered Git patch preview. Lone carriage returns are data. For [undecodable UTF-8: ...] bytes use lookup_patch with a declared content encoding. Auto-loads the diff file if not already loaded. Use this for systematic analysis of changes chunk-by-chunk, or to examine specific chunks identified via list_chunks or find_chunks_for_files. CRITICAL: You must use an absolute directory path - relative paths will fail. DO NOT read diff files directly - they exceed LLM context windows. This tool provides manageable portions of large diffs. Track your progress through chunks when doing comprehensive analysis and clean up tracking documents before final results. Output larger than a safe byte limit (default 19000 bytes, env DIFFCHUNK_MAX_OUTPUT_BYTES) is truncated at a character boundary with an inline [TRUNCATED] marker naming retry options."""
    logger.info(
        "get_chunk: %s chunk=%d", os.path.basename(absolute_file_path), chunk_number
    )
    logger.debug("get_chunk full path: %s", absolute_file_path)
    result = tools.get_chunk(
        absolute_file_path=absolute_file_path,
        chunk_number=chunk_number,
        include_context=include_context,
        format=format,
    )
    return result


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def find_chunks_for_files(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file")
    ],
    pattern: Annotated[
        str,
        Field(
            description="Glob pattern to match file paths (e.g., '*.py', '*test*', 'src/*')"
        ),
    ],
) -> str:
    """Locate chunks containing files that match a specific glob pattern. Auto-loads the diff file if not already loaded. Essential for targeted analysis when you need to focus on specific file types, directories, or naming patterns (e.g., '*.py' for Python files, '*test*' for test files, 'src/*' for source directory). Returns chunk numbers which you then examine using get_chunk. CRITICAL: You must use an absolute directory path - relative paths will fail. DO NOT attempt direct file reading. Use this for efficient navigation to relevant changes instead of processing entire large diffs sequentially. On small diffs the `file_details` in list_chunks output usually suffices; this tool earns its cost on large diffs with many chunks."""
    logger.info(
        "find_chunks_for_files: %s pattern=%s",
        os.path.basename(absolute_file_path),
        pattern,
    )
    logger.debug("find_chunks_for_files full path: %s", absolute_file_path)
    result = tools.find_chunks_for_files(
        absolute_file_path=absolute_file_path,
        pattern=pattern,
    )
    return json.dumps(result)


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def get_file_diff(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file")
    ],
    file_path: Annotated[
        str,
        Field(
            description="Exact file path or glob pattern matching a single file within the diff (e.g., 'src/main.py', '*.config')"
        ),
    ],
) -> str:
    """Extract the complete diff for a single file from a loaded diff. Returns the diff --git header and all hunks for that file. Use this when you need changes for one specific file without fetching the entire chunk. Auto-loads the diff file if not already loaded. Supports exact file paths or glob patterns that match exactly one file. Per-file line counts are in each list_chunks chunk's file_details output field (not a parameter); use them to decide whether to use this tool or get_chunk. CRITICAL: You must use an absolute directory path - relative paths will fail."""
    logger.info(
        "get_file_diff: %s file=%s", os.path.basename(absolute_file_path), file_path
    )
    logger.debug("get_file_diff full path: %s", absolute_file_path)
    result = tools.get_file_diff(
        absolute_file_path=absolute_file_path,
        file_path=file_path,
    )
    return result


@_register_tool(ToolAnnotations(readOnlyHint=True))  # type: ignore[call-arg]
def get_file_diffs(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file")
    ],
    file_paths: Annotated[
        list[str],
        Field(
            description="File paths or glob patterns to extract (e.g. ['src/main.py', '*.config']); globs may match multiple files"
        ),
    ],
    max_bytes: Annotated[
        int,
        Field(
            description="Maximum UTF-8 bytes for the returned file diffs (default: 20000); files beyond the cap are named in `omitted`"
        ),
    ] = 20000,
) -> str:
    """Extract the complete diffs for several files in a single call. One parse pass over the diff file serves the whole batch, so fetching many files here costs one parse instead of one get_file_diff call per file. Each requested path resolves exact, case-insensitive, or glob (globs may match multiple files); matched files are returned whole, never truncated mid-content, and when the byte cap stops addition the remaining found files are named in `omitted` with `truncated: true`. Auto-loads the diff file if not already loaded. get_file_diff remains the single-file tool."""
    logger.info(
        "get_file_diffs: %s files=%d",
        os.path.basename(absolute_file_path),
        len(file_paths),
    )
    logger.debug("get_file_diffs full path: %s", absolute_file_path)
    result = tools.get_file_diffs(
        absolute_file_path=absolute_file_path,
        file_paths=file_paths,
        max_bytes=max_bytes,
    )
    return json.dumps(result, indent=2)


@_register_tool(ToolAnnotations(readOnlyHint=False))  # type: ignore[call-arg]
def unload_diff(
    absolute_file_path: Annotated[
        str, Field(description="Absolute path to the diff file to unload")
    ],
) -> str:
    """Remove a loaded diff session from the server cache to free memory. Unloading a path that was never loaded (or is already unloaded) succeeds with `unloaded: false`; tools auto-load the diff again on next access. Use it after finishing work on large diffs, or when the underlying file changed and you want the next call to load a fresh copy."""
    logger.info("unload_diff: %s", os.path.basename(absolute_file_path))
    logger.debug("unload_diff full path: %s", absolute_file_path)
    result = tools.unload_diff(absolute_file_path=absolute_file_path)
    return json.dumps(result, indent=2)
