"""Main entry point for diffchunk MCP server."""

import argparse
import asyncio
import sys
from importlib.metadata import version


def main() -> int:
    """Main entry point for the MCP server."""
    arguments = sys.argv[1:]
    if arguments[:1] == ["cli"]:
        from .cli import main as cli_main

        return cli_main(arguments[1:])

    parser = argparse.ArgumentParser(
        description="diffchunk MCP server for navigating large diff files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  diffchunk-mcp                    # Start MCP server
  diffchunk-mcp --help            # Show this help
  diffchunk-mcp cli --help        # Show one-shot diff navigation commands

MCP Client Configuration:
  {
    "mcpServers": {
      "diffchunk": {
        "command": "diffchunk-mcp"
      }
    }
  }
        """,
    )
    parser.add_argument(
        "--version", action="version", version=f"diffchunk {version('diffchunk')}"
    )

    parser.parse_args(arguments)
    if arguments:
        parser.error("unrecognized arguments: " + " ".join(arguments))

    try:
        from .server import mcp

        print(
            f"Starting diffchunk MCP server v{version('diffchunk')}...",
            file=sys.stderr,
            flush=True,
        )
        print(
            "Server ready - waiting for MCP client connection",
            file=sys.stderr,
            flush=True,
        )
        mcp.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Server shutdown requested", file=sys.stderr)
        return 0
    except Exception as e:  # noqa: BLE001 - report any startup failure and exit non-zero
        print(f"Error starting diffchunk MCP server: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
