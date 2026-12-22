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

`cli info` returns the installed `package_version`, `response_version`, supported `operations`, `readable_formats`, `writable_formats`, and `parser_compatibility`. The current saved comparison format is version 1. Empty format lists indicate that saved comparisons are unavailable. The parser compatibility version identifies support for comparison lookup and is null when that capability is unavailable. Check the reported capabilities before selecting a command.

### Exact comparison lookup

`lookup` reads the original patch without live-view filters, context reduction or chunk limits. It reports original section identities and changed-line coordinates, independent of the chunk numbering. It has no dependency on an active server or checkout.

```bash
diffchunk-mcp cli lookup --patch changes.diff --inventory
diffchunk-mcp cli lookup --patch changes.diff --path old.py --path new.py --section-id 3
diffchunk-mcp cli lookup --patch changes.diff --inventory --repository example/project --old-revision BASE --new-revision HEAD
```

Select either `--inventory` or a detail batch with at least one `--path NAME` or `--section-id N`. Paths are case-sensitive, literal names from either side of the patch, including spaces and wildcard characters. Quote names when required by your shell. Section IDs are positive, one-based ordinals within this comparison. Results are in original patch order, with each matched section returned once even if several selectors match it. Repeated sections for one file retain distinct IDs. Repeated selectors are deduplicated in first-occurrence order within each selector type.

The result includes `snapshot_id`, a SHA-256 identifier for the logical comparison, and `patch_sha256`, the digest of the exact bytes parsed. The direct lookup sets `patch_verified` to true because it hashes and parses those bytes in the same invocation. The `parser_compatibility` and `settings` fields identify the parser and effective encoding policy. Supply `--encoding NAME` to select an encoding explicitly (default `auto`). Optional `--repository`, `--old-revision`, `--new-revision` and `--comparison-settings` (a JSON object) populate `provenance`. Each absent value is null. For a merge-base comparison, use the resolved merge base as the old revision. Provenance is supplied by the caller and cannot be verified from the patch alone. Snapshot identity binds the raw digest, provenance, extraction settings and ordered facts, so moving a patch file does not change its identity.

| Record field | Meaning |
| --- | --- |
| `id` | Comparison-local section ordinal |
| `kind` | `add`, `delete`, `modify`, `rename`, `copy`, `mode` or `unsupported` |
| `old_path`, `new_path` | Original side names, null on an absent side |
| `old_mode`, `new_mode` | File modes, null if unavailable |
| `binary` | Binary content change indicator |
| `coordinate_status`, `reason` | `available` (null reason) or `unavailable` with a reason such as `binary` or `unsupported_gitlink` |
| `edits` | Detail only. An ordered list of whole edit blocks with nullable `old` and `new` ranges. Each range uses inclusive one-based `start_line` and `end_line`. Empty list means known zero edits, null means unavailable coordinates. |
| `edit_offset`, `section_final` | Detail only. Zero-based edit offset of this record fragment, and whether it delivers the section's last block. |

For each edit, use the old path and old revision for its old range, and the new path and new revision for its new range. An edit may contribute changed lines to only one side. Inventory records contain no edits.

`scope` reports the total `sections`, unsupported `omissions` and `complete` status across the supplied patch. A binary section remains in scope even when text coordinates are unavailable. Unsupported Git commit-pointer changes remain in the inventory and report omissions by section ID and reason. `totals` gives matched sections and requested and missing counts for the normalized selectors. The `missing_paths`, `missing_section_ids` and `omissions` arrays carry the actual outcomes once across the page sequence. Scope completeness only describes the supplied bytes.

Generate a complete patch with `git diff --full-index` and avoid `-D` (`--irreversible-delete`), which omits deletion bodies. A header-only addition or deletion can also occur when a patch is cut off before its file markers. Diffchunk reports zero edits for such a section only when the full Git object IDs identify an empty file and an absent side. Abbreviated or missing IDs leave the section in the inventory as `unsupported` with reason `unconfirmed_empty_file` and count as an omission. A reader cannot detect lost content when a producer emits bytes identical to a complete patch.

`--max-bytes N` is a positive limit on the complete emitted UTF-8 response, including the envelope, final newline and continuation token (default 20000). It also applies to indented JSON with `--text`. If `delivery_complete` is false, pass the returned `continuation` to a new invocation with the same patch bytes, provenance, effective extraction settings, normalized selectors, budget and output mode. A detail section can span pages at whole edit blocks. Join its fragments by `id` and `edit_offset`. The last page sets `delivery_complete` to true and `continuation` to null, even if source scope is incomplete. The token is versioned and checked for corruption and query changes. It is intended for local continuation and is unauthenticated.

Invalid selectors, uncertain encoding, malformed comparison sections, invalid continuation or a budget too small for the next complete unit produce an operation error on stderr. Increase the budget and restart the lookup if a page cannot fit. The comparison reader is stricter than the live navigation parser to avoid guessing source coordinates.

### Saved comparisons

Prepare a caller-owned metadata file once, then reopen it from independent commands or processes. The original patch can be moved or removed after preparation.

```bash
diffchunk-mcp cli index --patch changes.diff --out comparison.json --repository example/project --old-revision BASE --new-revision HEAD
diffchunk-mcp cli info --file comparison.json
diffchunk-mcp cli lookup --file comparison.json --inventory
diffchunk-mcp cli lookup --file comparison.json --path old.py --path new.py --section-id 3
diffchunk-mcp cli lookup --file comparison.json --path new.py --expect-id SNAPSHOT_ID --verify-patch changes.diff
```

The `index` command accepts the same provenance and encoding options as direct patch lookup. It reads the original bytes once, extracts and validates facts, and publishes a complete new file. Relative and absolute input and output paths are supported. The receipt contains `format`, `format_version`, `parser_compatibility`, `snapshot_id`, `patch_sha256` and `counts` (`sections`, `edit_blocks`, `omissions`). Keep the receipt's snapshot ID with the calling workflow. The binary or unsupported outcome of a section is preserved, including its reason. Only unsupported sections count as omissions.

`--out` must name a new file in an existing directory on a filesystem supporting atomic hard-link creation. If it already exists (including a symbolic link), preparation fails without replacing it. The command stages content in the destination directory, closes it and publishes atomically. Ordinary pre-publication failures leave no destination. A crash may leave a `.diffchunk-` staging file. If publication succeeds but the process exits before delivering the receipt, inspect the destination with `info --file` and reconcile its identity before retrying. A new preparation always needs a new destination, even when only the patch bytes, provenance or effective encoding have changed.

`info --file` reports the receipt fields, effective `settings`, `provenance`, `scope`, `omissions_by_reason` and `patch_verified`, without returning individual sections or edit blocks. `lookup --file` supports the same selectors, projections, budgets, text output and continuation as direct lookup. Both accept optional `--expect-id` and `--verify-patch`. The expected ID constrains the comparison's bytes, settings, provenance and facts. Byte verification reads and hashes the actual supplied patch on every request, including resumed requests, without extracting its contents. Without it, results describe the historical bytes from preparation and report `patch_verified: false`. Keep verification and expected-ID constraints consistent when continuing a saved query. Direct lookup and bare `info` do not accept these constraints. Saved queries do not accept provenance or encoding overrides.

Finite decimal settings must round-trip to the JSON numbers supported by the implementation. A value that would lose significant digits or underflow is rejected. Use a string for provenance values requiring arbitrary decimal precision.

The saved file contains only metadata, caller-supplied provenance and source facts. It excludes patch bodies, source text and live session state, but its names and provenance may still be sensitive. Store it in a private directory and control access to that directory, especially on systems with inherited file permissions. The private file format is versioned independently of the public JSON response and the package. Integrity checks detect accidental corruption and incompatible or inconsistent files are rejected. The checksum and snapshot ID provide no authentication. An older reader may lack the command or reject a newer format or parser version. Check `cli info` before use and keep the original patch if you need to prepare a fresh comparison using a compatible build. Diffchunk never silently rebuilds a saved comparison. The caller owns file retention, relocation and removal, including across upgrades or uninstallation.

#### Example consumer flow

1. On each installation, run `diffchunk-mcp cli --help`, `diffchunk-mcp cli info` and `diffchunk-mcp cli lookup --help`. Require successful JSON discovery with response version 1, parser compatibility 1, `info`, `index` and `lookup` in `operations`, and support for writing or reading format 1 as appropriate. Use an absolute path to the installed executable when running from multiple processes. Close stdin, capture stdout and stderr, and impose a timeout on each invocation. Treat unexpected statuses, responses and timeouts as failures. If discovery fails, a known working live MCP or CLI workflow can still navigate the original patch independently.
2. Prepare a pinned Git comparison. For example, in a shell with `main` and `HEAD` resolving to the intended commits, capture concrete revisions and generate the patch using Git. Keep the comparison directory private. The following commands use a POSIX-style shell.

   ```sh
   old=$(git merge-base main HEAD)
   new=$(git rev-parse HEAD)
   git diff --full-index --no-ext-diff --no-textconv --find-renames "$old" "$new" > changes.diff
   diffchunk-mcp cli index --patch changes.diff --out comparison.json \
     --repository example/project --old-revision "$old" --new-revision "$new"
   ```

   Retain the JSON receipt, including `result.snapshot_id` (represented by `SNAPSHOT_ID` below). Use null provenance by leaving the corresponding flags out when revisions or repository identity are unknown. The patch digest and receipt do not verify the supplied Git revisions.
3. Before leaving the preparer's context, optionally verify the saved comparison against the actual patch bytes. Move the metadata to any caller-selected location after the writer exits; the readers need only that file and the retained receipt. In this example `/absolute/path/` denotes an existing local directory and `SNAPSHOT_ID` should be replaced with the receipt's value.

   ```sh
   diffchunk-mcp cli info --file comparison.json --expect-id SNAPSHOT_ID --verify-patch changes.diff
   mv comparison.json /absolute/path/comparison.json
   diffchunk-mcp cli info --file /absolute/path/comparison.json --expect-id SNAPSHOT_ID
   diffchunk-mcp cli lookup --file /absolute/path/comparison.json --expect-id SNAPSHOT_ID --inventory
   diffchunk-mcp cli lookup --file /absolute/path/comparison.json --expect-id SNAPSHOT_ID \
     --path old.py --path new.py --section-id 3 --max-bytes 20000
   ```

   Inspect `result.patch_verified` on every response. It is false on the historical saved reads above that omit `--verify-patch`. Inventory names and IDs identify candidate detail selections. Missing selectors did not match a section; omissions identify inventory sections whose extraction is unsupported. Use `scope.complete` for extraction coverage and `delivery_complete` for pagination. When delivery is incomplete, repeat the exact lookup with `--continuation TOKEN` (the returned value) until delivery is complete. Retain the same identity, selectors, verification, mode and byte budget, and bound each invocation's wait. `--text` is available for interactive display; JSON is the machine-readable default.
4. For a rename with `old_path: "old.py"`, `new_path: "new.py"` and a replacement at old and new line 11, retrieve the old source from `git show "$old:old.py"` and the new source from `git show "$new:new.py"`. Use each inclusive range with its own file and revision. For a pure deletion, the edit's new range is null. Unknown revision provenance requires separately establishing the right source. To view the actual patch text, use `diffchunk-mcp cli file --patch changes.diff --path new.py` or locate an annotated chunk using `cli list` and `cli chunk`. Keep the original patch if text or byte verification will be needed later.

The metadata file saves fresh readers from re-reading and extracting the patch, but each invocation still starts a process and validates the metadata. Smaller coordinate responses can reduce the bytes a client needs to consume; process launches, page counts and elapsed time depend on the patch and query. Remove the files when the calling workflow no longer needs them.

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
