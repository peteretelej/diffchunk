"""One-shot diff navigation without starting the MCP server."""

import argparse
import json
import os
import sys
from importlib.metadata import version
from typing import Any

from .comparison import PARSER_COMPATIBILITY
from .index import FORMAT_VERSION, inspect_saved, publish, read_saved
from .lookup import (
    Comparison,
    lookup,
    normalize_selection,
    parse_provenance,
    read_comparison,
)
from .models import FormatMode
from .tools import DiffChunkTools, resolve_load_options

RESPONSE_VERSION = 1
_OPERATIONS = {
    "info": "Report installed capabilities",
    "summary": "Summarize a patch with the selected load options",
    "list": "List chunk metadata",
    "chunk": "Retrieve one numbered chunk",
    "find": "Find chunks containing matching file paths",
    "file": "Retrieve the complete diff for one matching file",
    "files": "Retrieve complete diffs for matching files within a byte budget",
    "lookup": "Query exact source coordinates and original patch inventory",
    "index": "Prepare a new metadata-only comparison file",
}


def _add_preparation_options(command: argparse.ArgumentParser) -> None:
    command.add_argument("--encoding", help="Patch encoding (default auto)")
    command.add_argument("--repository", help="Caller-supplied repository identity")
    command.add_argument("--old-revision", help="Caller-supplied old revision")
    command.add_argument("--new-revision", help="Caller-supplied new revision")
    command.add_argument("--comparison-settings", help="Caller-supplied JSON object")


def _add_verification_options(command: argparse.ArgumentParser) -> None:
    command.add_argument("--expect-id", help="Require the specified snapshot ID")
    command.add_argument("--verify-patch", help="Verify the digest of this local patch")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="diffchunk-mcp cli", allow_abbrev=False)
    subcommands = parser.add_subparsers(dest="operation", required=True)

    live = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    live.add_argument("--patch", required=True, help="Local patch file path")
    live.add_argument(
        "--max-chunk-lines", type=int, help="Chunk line limit (default 1000)"
    )
    live.add_argument(
        "--max-chunk-bytes",
        type=int,
        help="Chunk byte limit (default 12000 or environment)",
    )
    for name in ("trivial", "generated"):
        switches = live.add_mutually_exclusive_group()
        switches.add_argument(
            f"--skip-{name}", action="store_true", help=f"Skip {name} changes (default)"
        )
        switches.add_argument(
            f"--no-skip-{name}",
            dest=f"skip_{name}",
            action="store_false",
            help=f"Include {name} changes",
        )
    live.add_argument(
        "--include-patterns", help="Comma-separated file patterns to include"
    )
    live.add_argument(
        "--exclude-patterns", help="Comma-separated file patterns to exclude"
    )
    live.add_argument(
        "--context-lines", type=int, help="Context lines around changes (default all)"
    )

    commands = {}
    for operation, description in _OPERATIONS.items():
        command = subcommands.add_parser(
            operation,
            help=description,
            description=description,
            parents=[] if operation in {"info", "lookup", "index"} else [live],
            allow_abbrev=False,
        )
        command.add_argument(
            "--text", action="store_true", help="Display readable output"
        )
        commands[operation] = command

    chunk = commands["chunk"]
    chunk.add_argument(
        "--number", type=int, required=True, help="One-based chunk number"
    )
    chunk.add_argument(
        "--format", choices=[mode.value for mode in FormatMode], default="raw"
    )
    chunk.add_argument(
        "--no-include-context",
        dest="include_context",
        action="store_false",
        help="Omit the chunk heading",
    )
    commands["find"].add_argument("--pattern", required=True, help="File glob pattern")
    commands["file"].add_argument(
        "--path", required=True, help="File name or unique glob"
    )
    commands["files"].add_argument(
        "--path", action="append", required=True, help="File name or glob (repeatable)"
    )
    commands["files"].add_argument(
        "--max-bytes",
        type=int,
        default=20000,
        help="Files payload byte limit (default 20000)",
    )
    info = commands["info"]
    info.add_argument("--file", help="Inspect a saved comparison file")
    _add_verification_options(info)
    index = commands["index"]
    index.add_argument("--patch", required=True, help="Local patch file path")
    index.add_argument("--out", required=True, help="New comparison file path")
    _add_preparation_options(index)
    lookup_command = commands["lookup"]
    source = lookup_command.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", help="Local patch file path")
    source.add_argument("--file", help="Saved comparison file path")
    _add_preparation_options(lookup_command)
    _add_verification_options(lookup_command)
    lookup_command.add_argument(
        "--inventory", action="store_true", help="List original sections"
    )
    lookup_command.add_argument(
        "--path", action="append", default=[], help="Exact old or new path (repeatable)"
    )
    lookup_command.add_argument(
        "--section-id",
        action="append",
        type=int,
        default=[],
        help="One-based section ID (repeatable)",
    )
    lookup_command.add_argument(
        "--max-bytes",
        type=int,
        default=20000,
        help="Complete output byte limit (default 20000)",
    )
    lookup_command.add_argument("--continuation", help="Resume an incomplete lookup")
    return parser


def _live_result(args: argparse.Namespace) -> Any:
    if not args.patch.strip():
        raise ValueError("absolute_file_path must be a non-empty string")
    patch = os.path.expanduser(args.patch)

    load_args = {
        key: value
        for key, value in vars(args).items()
        if key
        in {
            "max_chunk_lines",
            "max_chunk_bytes",
            "skip_trivial",
            "skip_generated",
            "include_patterns",
            "exclude_patterns",
            "context_lines",
        }
    }
    tools = DiffChunkTools()
    if args.operation == "summary":
        return tools.load_diff(patch, **load_args)

    options = resolve_load_options(**load_args)
    if args.operation == "list":
        return tools.list_chunks(patch, options=options)
    if args.operation == "chunk":
        return tools.get_chunk(
            patch, args.number, args.include_context, args.format, options=options
        )
    if args.operation == "find":
        return tools.find_chunks_for_files(patch, args.pattern, options=options)
    if args.operation == "file":
        return tools.get_file_diff(patch, args.path, options=options)
    if args.operation == "files":
        return tools.get_file_diffs(patch, args.path, args.max_bytes, options=options)
    raise ValueError(f"Unknown live operation: {args.operation}")


def _info() -> dict[str, Any]:
    return {
        "package_version": version("diffchunk"),
        "operations": list(_OPERATIONS),
        "response_version": RESPONSE_VERSION,
        "readable_formats": [FORMAT_VERSION],
        "writable_formats": [FORMAT_VERSION],
        "parser_compatibility": PARSER_COMPATIBILITY,
    }


def _encode_response(operation: str, result: Any, text: bool) -> bytes:
    if text and isinstance(result, str):
        output = result
    else:
        output = json.dumps(
            {
                "response_version": RESPONSE_VERSION,
                "operation": operation,
                "result": result,
            },
            ensure_ascii=False,
            indent=2 if text else None,
            separators=None if text else (",", ":"),
        )
    return output.encode("utf-8") + b"\n"


def _prepare(args: argparse.Namespace) -> Comparison:
    provenance = parse_provenance(
        args.repository, args.old_revision, args.new_revision, args.comparison_settings
    )
    return read_comparison(
        args.patch, args.encoding if args.encoding is not None else "auto", provenance
    )


def _saved(args: argparse.Namespace) -> Comparison:
    return read_saved(args.file, args.expect_id, args.verify_patch)


def _reject_verification(args: argparse.Namespace) -> None:
    if args.expect_id is not None or args.verify_patch is not None:
        raise ValueError("--expect-id and --verify-patch require --file")


def _lookup_response(args: argparse.Namespace) -> bytes:
    selection = normalize_selection(args.inventory, args.path, args.section_id)
    if args.file is None:
        _reject_verification(args)
        comparison = _prepare(args)
    else:
        if any(
            getattr(args, field) is not None
            for field in (
                "encoding",
                "repository",
                "old_revision",
                "new_revision",
                "comparison_settings",
            )
        ):
            raise ValueError("Preparation options require --patch")
        comparison = _saved(args)
    return lookup(
        comparison,
        selection,
        response_version=RESPONSE_VERSION,
        text=args.text,
        max_bytes=args.max_bytes,
        continuation=args.continuation,
        encode_response=lambda result: _encode_response(
            args.operation, result, args.text
        ),
        patch_verified=args.file is None or args.verify_patch is not None,
        expected_id=args.expect_id,
    )


def main(argv: list[str]) -> int:
    """Run one command, writing a success response or an error diagnostic."""
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    try:
        if args.operation == "lookup":
            output = _lookup_response(args)
        else:
            if args.operation == "info":
                if args.file is None:
                    _reject_verification(args)
                    result = _info()
                else:
                    result = inspect_saved(_saved(args), args.verify_patch is not None)
            elif args.operation == "index":
                result = publish(_prepare(args), args.out)
            else:
                result = _live_result(args)
            output = _encode_response(args.operation, result, args.text)
        sys.stdout.buffer.write(output)
    except Exception as e:  # noqa: BLE001 - report operation failures at the CLI boundary
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0
