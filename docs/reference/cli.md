# CLI reference

See [Review a diff from the command line](../cli.md) for installation and examples.

```sh
# Check the installed version and available commands
diffchunk-mcp cli info
diffchunk-mcp cli --help

# Append --help to any command for its options
diffchunk-mcp cli lookup --help
```

## Commands

Use absolute or relative paths for local files. A leading `~` expands to your home directory.
Use paths *inside* the patch for `--path` and `--pattern`.

| Command | Input | Result |
| --- | --- | --- |
| `info` | None | Installed capabilities |
| `summary` | `--patch FILE` | Chunk, file and line counts |
| `list` | `--patch FILE` | Files, added and removed lines, and estimated tokens per chunk |
| `find` | `--patch FILE --pattern GLOB` | Matching chunk numbers, starting at 1 |
| `chunk` | `--patch FILE --number N` | One chunk of diff text |
| `file` | `--patch FILE --path NAME` | Complete diff for one matching file |
| `files` | `--patch FILE --path NAME` | Whole file diffs. Repeat `--path` for more names or patterns |
| [`lookup`](lookup.md) | `--patch FILE` or `--file FILE` plus a selection | Original sections or changed line ranges |
| [`index`](../comparisons.md) | `--patch FILE --out NEW_FILE` | Saved comparison and a receipt |
| [`info`](../comparisons.md#inspect-a-saved-comparison) | `--file FILE` | Saved comparison details |

## Filters and chunk sizes

These options apply to `summary`, `list`, `find`, `chunk`, `file` and `files`.
Each invocation loads the patch again.

| Option | Default | Effect |
| --- | --- | --- |
| `--max-chunk-lines N` | 1000 | Split large chunks, even within a block of changes |
| `--max-chunk-bytes N` | `DIFFCHUNK_MAX_CHUNK_BYTES` or 12000 | Split at hunk boundaries. A single hunk can exceed this size |
| `--skip-trivial` / `--no-skip-trivial` | Skip | Hide or include sections without nonblank changes |
| `--skip-generated` / `--no-skip-generated` | Skip | Hide or include generated files such as lock files |
| `--include-patterns GLOBS` | All paths | Keep matching paths |
| `--exclude-patterns GLOBS` | None | Drop matching paths, even if included |
| `--context-lines N` | All context | Keep up to N lines around each change. Use 0 for changes only |

Pass multiple patterns as one comma-separated argument. Spaces are part of each pattern, including spaces next to a comma. Empty entries are ignored.

```sh
# Count Python and JavaScript changes outside the tests directory
diffchunk-mcp cli summary --patch changes.diff --include-patterns '*.py,*.js' --exclude-patterns 'tests/*'
```

## File matching

- `find` matches file patterns without regard to case.
- `file` tries an exact path, then a case-insensitive path, then a case-insensitive wildcard pattern. Exactly one file in the filtered list must match.
- `files` follows the same matching order for each request. Patterns can match multiple files. If any chunks remain, the batch can also include files excluded from the list.

Both file commands return original sections, including their full context.
An [empty result](../troubleshooting.md#no-changes) can still mean the command succeeded.

## Output limits

| Command | What the limit counts | When the result is too large |
| --- | --- | --- |
| `chunk` | Formatted text, including its heading. `DIFFCHUNK_MAX_OUTPUT_BYTES` defaults to 19000 bytes | Look for `[TRUNCATED]` and retry with smaller chunks |
| `files` | The `result.files` array. `--max-bytes` defaults to 20000 | Stops before the first file that won't fit. Check `omitted` and `truncated` |
| `lookup` | The entire response. `--max-bytes` defaults to 20000 | [Continue with the next page](lookup.md#pagination) |

For `chunk`, choose `--format raw` (default), `annotated` (line numbers and both sides) or `compact` (context and additions).
Use `--no-include-context` to drop the chunk heading. Use `--context-lines` to change the surrounding code.

## JSON and exit codes

By default, each successful operation writes one UTF-8 JSON object and a newline to standard output.
In this example, the search matched chunks 1 and 2.

```json
{"response_version":1,"operation":"find","result":[1,2]}
```

The six navigation commands return the corresponding [MCP tool result](../design.md#tools) in `result`.
Add `--text` after the command for plain diff text from `chunk` or `file`, or indented JSON from other commands.

| Exit code | Meaning |
| --- | --- |
| 0 | Success or help |
| 1 | Operation failed, such as a missing patch or an invalid continuation |
| 2 | Invalid command syntax, such as a missing required argument |

Errors go to standard error. In scripts, check the exit code before reading JSON.

## Capabilities

Run `info` without a file to check the installed `package_version` and comparison capabilities.
Before using a saved comparison, check these fields in `result`.

| Field | Current value |
| --- | --- |
| `operations` | Includes `info`, `index`, `lookup` and all six live navigation commands |
| `response_version` | 1 |
| `parser_compatibility` | 3 |
| `writable_formats` | `[2]` |
| `readable_formats` | `[2]` |
| `path_semantics` | `["git", "literal", "unknown"]` |
| `git_object_formats` | `["sha1", "sha256", "unknown"]` |
| `projections` | `["inventory", "detail", "bytes", "agreement", "text"]` |
| `encodings` | Sorted list of 39 curated stateless codecs (35 ASCII-superset codecs plus UTF-16/UTF-32 transports) |
| `content_encodings` | Sorted list of 35 curated ASCII-superset codecs accepted by `--section-text` overrides |

Saved comparison format 1 is retired, and format 2 files written with stale `parser_compatibility: 2` are no longer accepted. Opening either fails without modifying the file; regenerate a format 2 (`parser_compatibility: 3`) file from the original patch with `diffchunk-mcp cli index`. See [Lookup reference](lookup.md).

When launching from another process, use the full path to the executable, close standard input, capture both output streams and set a timeout.
Treat timeouts and unexpected responses as failures. You can still use a working MCP client to read the original patch.
