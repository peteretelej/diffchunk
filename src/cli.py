"""One-shot diff navigation without starting the MCP server."""

import argparse
import json
import os
import sys
from importlib.metadata import version
from typing import Any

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
}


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
            parents=[] if operation == "info" else [live],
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
    return parser


def _live_result(args: argparse.Namespace) -> Any:
    if not args.patch.strip():
        raise ValueError("absolute_file_path must be a non-empty string")
    patch = os.path.expanduser(args.patch)
    if not os.path.isabs(patch) and not (
        os.name == "nt" and patch.startswith(("/", "\\"))
    ):
        patch = os.path.abspath(patch)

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
        "readable_formats": [],
        "writable_formats": [],
        "parser_compatibility": None,
    }


def main(argv: list[str]) -> int:
    """Run one command, writing a success response or an error diagnostic."""
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    try:
        result = _info() if args.operation == "info" else _live_result(args)
        if args.text and isinstance(result, str):
            output = result
        else:
            response = {
                "response_version": RESPONSE_VERSION,
                "operation": args.operation,
                "result": result,
            }
            output = json.dumps(
                response,
                ensure_ascii=False,
                indent=2 if args.text else None,
                separators=None if args.text else (",", ":"),
            )
        sys.stdout.buffer.write(output.encode("utf-8") + b"\n")
    except Exception as e:  # noqa: BLE001 - report operation failures at the CLI boundary
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0
