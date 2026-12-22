# diffchunk

[![CI](https://github.com/peteretelej/diffchunk/actions/workflows/ci.yml/badge.svg)](https://github.com/peteretelej/diffchunk/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/diffchunk.svg)](https://pypi.org/project/diffchunk/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)

MCP server that enables LLMs to navigate large diff files efficiently. Instead of reading entire diffs sequentially, LLMs can jump directly to relevant changes using pattern-based navigation.

## Problem

Large diffs exceed LLM context limits and waste tokens on irrelevant changes. A 50k+ line diff can't be processed directly and manual splitting loses file relationships.

## Solution

MCP server with 7 navigation tools:

- `load_diff` - Parse diff file with custom settings (optional)
- `list_chunks` - Show chunk overview with file mappings and per-file line counts (auto-loads)
- `get_chunk` - Retrieve specific chunk content (auto-loads)
- `find_chunks_for_files` - Locate chunks by file patterns (auto-loads)
- `get_file_diff` - Extract the complete diff for a single file (auto-loads)
- `get_file_diffs` - Extract diffs for multiple files in one call (auto-loads)
- `unload_diff` - Remove a loaded diff from memory

## Setup

Diffchunk requires Python 3.11 or newer. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) to run the server with `uvx`. The server's Python version is independent of the project you review.

Add to your MCP client configuration:

```json
{
  "mcpServers": {
    "diffchunk": {
      "command": "uvx",
      "args": ["--python", ">=3.11", "--from", "diffchunk", "diffchunk-mcp"]
    }
  }
}
```

### Faster Startup

`uvx` has a slow cold start, especially on Windows. Install `diffchunk` once so your MCP client runs `diffchunk-mcp` directly instead of going through `uvx`:

```bash
# Install with uv (adds diffchunk-mcp to PATH)
uv tool install --python ">=3.11" diffchunk

# Or install with pip
pip install diffchunk
```

Then update your MCP client configuration to call `diffchunk-mcp` directly:

```json
{
  "mcpServers": {
    "diffchunk": {
      "command": "diffchunk-mcp"
    }
  }
}
```

## Command-line navigation

The installed `diffchunk-mcp` executable also supports one-shot commands against a local patch. Each command exits when it has produced its result. Run `diffchunk-mcp` without arguments to start the MCP server.

```bash
diffchunk-mcp cli info
diffchunk-mcp cli summary --patch changes.diff
diffchunk-mcp cli list --patch changes.diff
diffchunk-mcp cli chunk --patch changes.diff --number 1 --format annotated
diffchunk-mcp cli find --patch changes.diff --pattern '*.py'
diffchunk-mcp cli file --patch changes.diff --path src/main.py
diffchunk-mcp cli files --patch changes.diff --path '*.py' --path README.md --max-bytes 20000
```

Run `diffchunk-mcp cli --help` for available commands and append `--help` to any command for its options. Patch paths may be absolute or relative to your working directory, and `~` expands to your home directory. File names and patterns refer to paths in the patch. Matching follows the corresponding MCP tool, including case-insensitive and glob matching. A single-file read must match one file in the current filtered view. A batch can also return files filtered out of a non-empty view.

Each live command accepts these load options:

| Option | Default |
| --- | --- |
| `--max-chunk-lines N` | 1000 |
| `--max-chunk-bytes N` | `DIFFCHUNK_MAX_CHUNK_BYTES`, or 12000 if unset |
| `--skip-trivial` / `--no-skip-trivial` | Skip trivial changes |
| `--skip-generated` / `--no-skip-generated` | Skip generated files |
| `--include-patterns GLOBS` | All paths (comma-separated patterns) |
| `--exclude-patterns GLOBS` | No extra exclusions (comma-separated patterns) |
| `--context-lines N` | Keep all patch context (`0` keeps only changes) |

Chunk numbers belong to the live view produced by the given patch and options. Use the same patch bytes and options when listing and retrieving chunks across invocations. `chunk --format` accepts `raw` (default), `annotated` and `compact`. `--no-include-context` omits the chunk heading. The chunk output guard uses `DIFFCHUNK_MAX_OUTPUT_BYTES` (default 19000) and reports `[TRUNCATED]` when applied. For `files`, the separate `--max-bytes` limit (default 20000) applies to the files payload, which contains whole files only and names omitted paths. These limits apply to the existing tool results inside the CLI response.

Successful commands write one compact UTF-8 JSON object followed by a newline to stdout:

```json
{"response_version":1,"operation":"find","result":[1,2]}
```

The result carries the corresponding tool's native structured value or diff string. Add `--text` after the operation to display a readable result (plain diff for strings, indented JSON for structured responses). Exit status `0` means success or help, `2` means invalid command usage and `1` means an operation failed. Errors report a diagnostic on stderr. An empty or fully filtered patch can produce a successful empty result; requesting an individual chunk or file from that view produces an error.

`cli info` returns the installed `package_version`, supported `operations`, `readable_formats`, `writable_formats`, and `parser_compatibility`. The format lists are empty and parser compatibility is null when reusable comparison features are unavailable. Check the reported capabilities before selecting a command.

## Usage

Your AI assistant can now handle massive changesets that previously caused failures in Cline, Roocode, Cursor, and other tools.

### Using with AI Assistant

Once configured, your AI assistant can analyze large commits, branches, or diffs using diffchunk.

Here are some example use cases:

**Branch comparisons:**

- _"Review all changes in develop not in the main branch for any bugs"_
- _"Tell me about all the changes I have yet to merge"_
- _"What new features were added to the staging branch?"_
- _"Summarize all changes to this repo in the last 2 weeks"_

**Code review:**

- _"Use diffchunk to check my feature branch for security vulnerabilities"_
- _"Use diffchunk to find any breaking changes before I merge to production"_
- _"Use diffchunk to review this large refactor for potential issues"_

**Change analysis:**

- _"Use diffchunk to show me all database migrations that need to be run"_
- _"Use diffchunk to find what API changes might affect our mobile app"_
- _"Use diffchunk to analyze all new dependencies added recently"_

**Direct file analysis:**

- _"Use diffchunk to analyze the diff at /tmp/changes.diff and find any bugs"_
- _"Create a diff of my uncommitted changes and review it"_
- _"Compare my local branch with origin and highlight conflicts"_

### Tip: AI Assistant Rules

Add to your AI assistant's custom instructions for automatic usage:

```
When reviewing large changesets or git commits, use diffchunk to handle large diff files.
Create temporary diff files and tracking files as needed and clean up after analysis.
```

## How It Works

When you ask your AI assistant to analyze changes, it uses diffchunk's tools strategically:

1. **Creates the diff file** (e.g., `git diff main..develop > /tmp/changes.diff`) based on your question
2. **Uses `list_chunks`** to get an overview of the diff structure and total scope, including per-file line counts (with added/removed splits) via `file_details`
3. **Uses `find_chunks_for_files`** to locate relevant sections when you ask about specific file types
4. **Uses `get_file_diffs`** to fetch the diffs for several files in one call, or `get_file_diff` for one specific file, without loading an entire chunk
5. **Uses `get_chunk`** to examine specific sections without loading the entire diff into context
6. **Tracks progress systematically** through large changesets, analyzing chunk by chunk
7. **Uses `unload_diff`** to release loaded diffs when finished, and **cleans up temporary files** after completing the analysis

This lets your AI assistant handle massive diffs that would normally crash other tools, while providing thorough analysis without losing context.

### Tool Usage Patterns

**Overview first:**

```python
list_chunks("/tmp/changes.diff")
# -> 5 chunks across 12 files, 3,847 total lines, ~15,420 tokens
# Each chunk includes token_count and file_details with per-file line counts
# plus added/removed splits; the response includes total_token_count
```

**Target specific files:**

```python
find_chunks_for_files("/tmp/changes.diff", "*.py")
# → [1, 3, 5] - Python file chunks

get_chunk("/tmp/changes.diff", 1)
# → Content of first Python chunk
```

**Single-file diff:**

```python
get_file_diff("/tmp/changes.diff", "src/main.py")
# → Complete diff for src/main.py (header + all hunks)

# Glob patterns work when they match exactly one file
get_file_diff("/tmp/changes.diff", "*.config")
# → Complete diff for the single matching config file
```

**Batch file diffs:**

```python
get_file_diffs("/tmp/changes.diff", ["src/main.py", "*.config", "tests/*"])
# → {"files": [{"path": ..., "diff": ..., "lines": ...}, ...],
#    "not_found": [...], "omitted": [...], "truncated": false, "bytes": 12345}
# One parse pass serves the whole batch; globs may match multiple files and
# duplicates are returned once. Files are returned whole - when the byte cap
# (max_bytes, default 20000) stops addition, `omitted` names the dropped
# files and `truncated` is true.
```

**Freeing memory:**

```python
unload_diff("/tmp/changes.diff")
# → {"unloaded": true, "file_path": "/tmp/changes.diff", "remaining_sessions": 0}
# Unloading a path that was never loaded succeeds with "unloaded": false;
# tools auto-load the diff again on next access.
```

**Systematic analysis:**

```python
# Process each chunk in sequence
get_chunk("/tmp/changes.diff", 1)
get_chunk("/tmp/changes.diff", 2)
# ... continue through all chunks
```

## Configuration

### Path Requirements

- **Absolute paths only**: `/home/user/project/changes.diff`
- **Cross-platform**: Windows (`C:\path`) and Unix (`/path`)
- **Home expansion**: `~/project/changes.diff`

### Auto-Loading Defaults

Tools auto-load with optimized settings:

- `max_chunk_lines`: 1000
- `max_chunk_bytes`: 12000 (env `DIFFCHUNK_MAX_CHUNK_BYTES`)
- `skip_trivial`: true (whitespace-only)
- `skip_generated`: true (lock files, build artifacts)

`get_chunk` output is additionally capped at 19,000 bytes (env `DIFFCHUNK_MAX_OUTPUT_BYTES`) with an inline `[TRUNCATED]` marker.

### Custom Settings

Use `load_diff` for non-default behavior:

```python
load_diff(
    "/tmp/large.diff",
    max_chunk_lines=2000,
    include_patterns="*.py,*.js",
    exclude_patterns="*test*",
    context_lines=2,
)
```

### Empty Diffs

Loading an empty diff, or one whose changes are all filtered out, succeeds and reports emptiness instead of raising an error:

```python
load_diff("/tmp/empty.diff")
# → {"chunks": 0, "files": 0, "total_lines": 0, "file_path": "...",
#    "files_excluded": 0, "empty": true,
#    "reason": "Diff file parsed successfully but contains no changes"}

list_chunks("/tmp/empty.diff")
# → {"chunks": [], "total_token_count": 0, "empty": true, "reason": "..."}

get_file_diffs("/tmp/empty.diff", ["src/main.py"])
# → {"files": [], "not_found": ["src/main.py"], "omitted": [],
#    "truncated": false, "bytes": 0, "empty": true, "reason": "..."}
```

`get_chunk` and `get_file_diff` on an empty session raise a clear error naming the situation ("the diff is empty or all changes were filtered out") instead of the generic not-found message. Non-empty diffs behave exactly as before and never carry the `empty` or `reason` fields.

### Format Options

Use the `format` parameter on `get_chunk` to transform output for LLM consumption:

```python
# Default - raw diff output
get_chunk("/tmp/changes.diff", 1, format="raw")

# Annotated - structured with line numbers, file headers, hunk separation
get_chunk("/tmp/changes.diff", 1, format="annotated")

# Compact - token-efficient, only new hunks (context + added lines)
get_chunk("/tmp/changes.diff", 1, format="compact")
```

**Annotated format** adds `## File:` headers, `__new hunk__`/`__old hunk__` sections with new-file line numbers, and function context from `@@` headers.

**Compact format** shows only what was added or kept, omitting removed lines and `__old hunk__` sections entirely. Useful when you only need to see the final state.

### Context Reduction

Use `context_lines` on `load_diff` to reduce context lines per hunk at load time:

```python
# Keep only 2 lines of context around each change
load_diff("/tmp/large.diff", context_lines=2)

# Keep only changes, no context
load_diff("/tmp/large.diff", context_lines=0)
```

This composes with `format` - context is reduced at load time, then formatting is applied at display time.

## Supported Formats

- Git diff output (`git diff`, `git show`)
- Unified diff format (`diff -u`)
- Multiple files in single diff
- Binary file change indicators

## Performance

Each lookup reads the diff and checks its contents, even if the file size and modification time are unchanged. The server reuses loaded chunks and keeps one index of original file sections for repeated file reads. It skips caching the index if the diff or estimated index size exceeds 16 MiB.

The limit applies only to that index. Loaded chunks stay in memory until you call `unload_diff` for their path or stop the server.

## Stability and Versioning

diffchunk is stable (`Development Status :: 5 - Production/Stable`) and follows semantic versioning. CI tests the release floor on Python 3.11. Starting with 1.0.0, the following surface is locked:

- **Tool names**: `load_diff`, `list_chunks`, `get_chunk`, `find_chunks_for_files`, `get_file_diff`, `get_file_diffs`, `unload_diff`
- **Parameter names**: including `load_diff`'s optional parameters (`max_chunk_lines`, `max_chunk_bytes`, `skip_trivial`, `skip_generated`, `include_patterns`, `exclude_patterns`, `context_lines`) and `get_chunk`'s `format`
- **Environment variables**: `DIFFCHUNK_MAX_CHUNK_BYTES` and `DIFFCHUNK_MAX_OUTPUT_BYTES`
- **Output shapes**: JSON result structures, including the structured empty-diff results (`empty`/`reason` fields), the `get_file_diffs` batch envelope (`files`, `not_found`, `omitted`, `truncated`, `bytes`), and the `unload_diff` result (`unloaded`, `file_path`, `remaining_sessions`)
- **Error strings**: tools-layer error text, including delivery by the server as `Error executing tool <name>: <message>`

Semver policy: any change to the locked surface is breaking and ships in a major version; additive surface (new tools or new optional parameters) ships in a minor version; fixes ship in patch versions.

Maintenance note: this repository's dependabot config excludes major-version updates, so a security fix that ships only as a major arrives via a manual, owner-run version bump.

See [Design](docs/design.md) for the design-level statement of this contract.

## Documentation

- [Design](docs/design.md) - Architecture and implementation details
- [Contributing](CONTRIBUTING.md) - Contributing guidelines and development setup

## License

[MIT](./LICENSE)
