# diffchunk

**MCP server for navigating large diff files.**

[![CI](https://github.com/peteretelej/diffchunk/actions/workflows/ci.yml/badge.svg)](https://github.com/peteretelej/diffchunk/actions/workflows/ci.yml) [![PyPI version](https://img.shields.io/pypi/v/diffchunk.svg)](https://pypi.org/project/diffchunk/) [![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

A Git diff can be too large for your AI assistant to read in one go.
diffchunk splits the diff into chunks and lists the files in each.
Your assistant can jump straight to a file or review changes one chunk at a time.

## Quick Start

The server requires Python 3.11 or newer. Your project can use any language.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and add diffchunk to your AI assistant's Model Context Protocol (MCP) configuration.

```json
{
  "mcpServers": {
    "diffchunk": {
      "command": "uvx",
      "args": ["--from", "diffchunk", "diffchunk-mcp"]
    }
  }
}
```

In a Git repository, ask your assistant to review your branch.

> Use diffchunk to compare my branch with main. Which changes might break existing API clients?

Your assistant runs Git to create a diff and passes its absolute path to diffchunk.
By default, diffchunk [skips generated files and trivial changes](docs/mcp.md#filter-changes).

Prefer the terminal? See the [command-line guide](docs/cli.md).

## Examples

- "Create a diff of my uncommitted changes and review it."
- "Use diffchunk to show me all database migrations that need to be run."
- "Use diffchunk to analyze the diff at /tmp/changes.diff and find any bugs."

## Documentation

- [MCP tools and configuration](docs/mcp.md)
- [Guides, reference and troubleshooting](docs/README.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE)
