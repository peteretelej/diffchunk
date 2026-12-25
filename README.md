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

Ask your assistant to review a pull request.

> Review this PR against main.

Your assistant can create the diff with Git and use diffchunk to read it one file at a time.
By default, diffchunk [skips generated files and trivial changes](docs/mcp.md#filter-changes).

Prefer the terminal? See the [command-line guide](docs/cli.md).

## Examples

`diffchunk` helps your AI assistant work with large Git diffs and changesets. It automatically splits diffs into smaller chunks, indexes them by file and estimates their token counts. Your assistant can then explore thousands of lines of changes without having to fit them all into its context window.

**Preparing a release**

> Review all changes since our last release. Put together a changelog, identify breaking changes and flag anything that needs special attention during deployment.

**Understanding a codebase**

> Review everything that's gone into this repo over the last three months. Group related changes together and walk me through how the project has evolved.

**Picking up where you left off**

> I've been away for two weeks. Catch me up on everything that's changed in this repo, particularly anything that affects the authentication work I'm doing.

**Reviewing a refactor**

> Go through this entire refactor and separate the mechanical changes from actual changes in behavior. Show me anything that might have changed unintentionally.

## Documentation

- [MCP tools and configuration](docs/mcp.md)
- [Guides, reference and troubleshooting](docs/README.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE)
