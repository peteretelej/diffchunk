# diffchunk MCP Server Design

## Overview

MCP server that chunks large diff files for efficient LLM navigation. Uses file-based state management with auto-loading tools.

## Architecture

```
Diff File → Canonicalize Path → Hash Content → Cache Check → Parse → Filter → Chunk → Index → Tools
```

The server uses the MCP SDK's `MCPServer` with module-level sync functions registered through a `_register_tool` helper that wraps `mcp.tool()` (not a class). Resources use `@mcp.resource()`. Error handling has an explicit boundary: `ValueError` raised in the tools layer is caught by the registration wrapper and re-raised as `ToolError` at the server layer; the server delivers the message to clients as `Error executing tool <name>: <message>`. Non-ToolError exceptions are masked server-side by the SDK. All tools carry `readOnlyHint=True` except `unload_diff`, which mutates session state and carries `readOnlyHint=False`; all tools set `structured_output=False` (to prevent `outputSchema` generation).

## Comparison extraction

The internal comparison reader in `src/comparison.py` takes one patch byte snapshot and an encoding choice. It computes SHA-256 over those exact bytes and returns typed facts with parser compatibility version 1, the effective encoding and decoding policy, and sections in original patch order. Automatic decoding prefers a recognized byte order mark, then strict UTF-8, then confident encoding detection. Explicit encoding uses strict decoding. UTF-7 is excluded. The reader recognizes physical LF and CRLF lines and decodes Git's quoted paths and UTF-8 octal escapes. Ambiguous paths or invalid input raise an error.

Each section has a comparison-local identifier, nullable old and new paths and modes, change kind, binary status, and coordinates or an unavailability reason. Original edit blocks report inclusive one-based ranges independently on each side. Context and hunk boundaries terminate edit blocks, while a no-newline marker consumes no coordinates. Every text hunk must satisfy its declared lengths and contain an addition or deletion. Text additions and deletions with an absent file side must cover the surviving side continuously from line one. Reporting available coordinates requires a hunk when paired file markers are present and actual edits when Git similarity metadata indicates non-identical content. A known zero-edit change has an empty edit list. Binary sections and unsupported Git commit-pointer (gitlink) changes have unavailable text coordinates. Gitlinks stay in the inventory and contribute to its omission count. Malformed and unrecognized section boundaries fail the entire extraction. Only truly empty input produces an empty inventory.

Git can omit the body of a nonempty deletion with `-D`. For a header-only addition or deletion, the reader recognizes the full Git SHA-1 or SHA-256 empty-blob ID paired with the corresponding all-zero absent ID. Other labels remain opaque and never establish revision provenance. Without that evidence, the reader preserves the known side, path and mode as an unsupported section with unavailable coordinates, reason `unconfirmed_empty_file` and one omission. Abbreviated IDs alone cannot establish that a file was empty. Producers must supply complete patches because a cutoff can be indistinguishable from a genuine metadata-only change.

Comparison facts contain no patch bodies and are independent of the live chunker. The existing live navigation parser remains permissive and supports filtering, context reduction, chunk budgets, continuation formatting and case-insensitive file matching. Comparison extraction instead uses the original patch section order, case-sensitive literal paths and validated edit lengths. Repeated sections retain separate identities even when their names coincide.

### Internal section evidence

The internal evidence reader shares the counted section and hunk grammar with comparison extraction. Its separate parser compatibility version 2 records the canonical codec, automatic or explicit selection, effective line codec and byte order, consumed byte order mark, framing capability, and declared path and Git object format settings. The comparison holds one immutable patch buffer. Metadata holds its byte length and SHA-256 and each section's ordinal, half-open byte extent and SHA-256. Hunk events and raw bytes are transient and excluded from serialized metadata. One reader-owned semantic validator (`validate_evidence_facts`) checks both freshly extracted and reopened typed evidence. Deterministic replay (`replay_evidence`) feeds recorded canonical encoding, byte-order, BOM and framing settings back to the reader while preserving the recorded automatic or explicit policy without rerunning encoding detection.

The caller declares conventional Git prefixes, literal names or unknown conventions. Identical bytes can come from a conventional Git comparison or a prefix-free comparison of files in literal `a/` and `b/` directories. Pair, marker and binary labels retain their spelling separately from resolved paths. Unprefixed rename and copy metadata and plain unified markers can provide independent names. With unknown prefixes, each complete rename or copy name must be compatible with the surviving labels on its side. If both names have support, a single pair candidate must support both. Ambiguous splits, conflicting labels, invalid prefixes and undecodable quoted octets leave affected names unresolved. A present side can still have modes and coordinates. An unquoted `/dev/null` is an absence marker only where the marker grammar defines it. Comparable full labels use the declared SHA-1 format or compatible SHA-256 width and known Git blob type. Both comparable labels, including the full absent-side sentinel, are needed to establish a bodyless empty addition or deletion. Label classification and path settings do not verify revision provenance.

Physical line records account for every original byte, including LF, CRLF or a missing terminator. The reader maps UTF-8, UTF-16, UTF-32 and Latin-1 using their byte or code-unit boundaries. Other supported codecs must provide unique character and physical line boundaries through decoding. Section extents exclude recognized byte order marks, Git show preambles and bounded Git-generated mail signatures. Unassigned blank spans are accounted for separately and make the corresponding scope incomplete. A bounded gitlink or explicitly UTF-8 hunk with an undecodable payload retains its ordinal, change kind and available facts, with an omission reason. A recognized binary section has no text coordinates and contributes no omission. For Git binary patches, the reader checks encoded record widths, the Git base85 alphabet and block terminators to establish the extent. Unknown section boundaries, malformed structure, unrecognized trailers, nonempty input without any established section, and ambiguous byte mappings fail the comparison.

Hunk events keep normalized one-based starts and counts, including the insertion position for a zero count. Each context, removal and addition stores the range following its indicator, the physical terminator, and any separate no-newline annotation. Source-byte ranges require the original raw patch bytes, ASCII-compatible indicators and unambiguous LF structural framing. A carriage return in a body record before its framing LF belongs to the source. A no-newline annotation excludes only that LF and ends the affected side at that line. The reader rejects later events or coordinates beyond that side's end. Structural CRLF can indicate transport conversion. A transcoded patch without a proven raw-source mapping, inconsistent structural framing, or a body record without framing LF leaves its exact patch extent available and its source mapping unavailable. Gitlink events retain the patch payload ranges of their synthetic commit records and report source mapping as unavailable.

## Saved comparison lifecycle

The one-shot CLI can publish comparison facts to a caller-selected local file. `src/index.py` owns the metadata-only private format (`diffchunk-comparison`, version 1 for legacy comparison facts and opt-in version 2 for patch evidence). Both versions use canonical compact UTF-8 JSON with the format header, raw patch digest, parser compatibility, provenance, effective extraction settings, ordered facts, counts and logical snapshot ID, plus an integrity SHA-256 over the canonical payload excluding `integrity`. Version 2 uses a distinct snapshot identity domain/version (`diffchunk-evidence`, version 2), records `patch_length`, section spans/digests, side-level `PathEvidence`, paired `GitLabel`s and classified `PatchGap`s, and excludes all transient hunk events and raw patch bytes. The index layer validates strict JSON shape, canonical bytes, integrity and header/receipt consistency, and delegates semantic invariants for format 2 to `validate_evidence_facts` (while keeping the format 1 validator intact). Neither hash provides authentication or verifies caller claims about revisions.

The writer reads the patch snapshot and extracts facts before staging. A randomly named, exclusively created staging file in the destination directory is flushed and closed, then hard-linked to the literal destination name. This publishes only a complete file and rejects every existing destination, including dangling symbolic links. The staging file is removed on ordinary completion or failure. Publishing and emitting the receipt are separate operations; a failure after publication preserves the finished comparison and `info --file` (or `info --evidence --file` for format 2) can identify it. There is no replacement path or background cleanup. Caller-selected files remain under caller control.

The saved reader reads the requested file once. It needs neither the original patch nor an active MCP process. Optional patch verification reads and hashes the explicitly supplied patch file once without extracting it for historical metadata operations (`info` and metadata-only `lookup`). For body-dependent evidence operations (`require_body=True`), the verified input path requires both `--expect-id` and the original patch, checks the raw digest on that single regular-file buffer, replays extraction once with `replay_evidence` using the recorded settings without rerunning detection, and compares all replayed facts and receipt fields against the stored metadata before use. The file is never reopened after verification. The same query evaluator serves direct and saved facts; version 2 query bindings and cursors independently bind operation, projection, response/evidence/parser contracts, snapshot ID, effective settings, normalized selection, expected identity constraint, verification state, text mode, byte budget and position. `info --file` and `info --evidence --file` use the same validated readers as `lookup`. Saved comparisons carry a historic identity and have no automatic refresh. Unknown revision or repository provenance remains unknown.

Bare `cli info` preserves the pinned format 1 / parser compatibility 1 discovery payload; `cli info --evidence` advertises the versioned evidence contract, parser compatibility 2, readable and writable format 2, path semantics, Git object formats and supported projections (`inventory`, `detail`, `bytes`, `agreement`) under the same `response_version: 1` envelope. Readers reject crossed or unsupported formats and parser versions with actionable errors. An upgrade or downgrade never mutates the caller's file. Keep the original patch to prepare a new comparison when the desired reader or interpretation changes. The MCP server does not open, retain or clean up saved comparisons. Reading a saved comparison still decodes and validates its metadata on each invocation, avoiding patch I/O and extraction unless the caller explicitly requests verification or body-dependent replay.

### Original section byte delivery

`lookup_evidence_bytes` in `src/lookup.py` serves the `bytes` projection on the verified single-buffer `VerifiedEvidence` path without ever reopening the input patch. It requires `--expect-id`, one or more positive `--section-id` selectors (rejecting `--inventory` and `--path`) and rechecks expected identity, verification state and rederived fact equivalence before slicing. Output items are ordered as selected section fragments in patch order, `missing_section_ids` in normalized request order, then `omissions` and `gaps` in original order. Each fragment slices `memoryview(patch_bytes)` within the section's exact half-open span, encodes only that slice as standard Base64, and reports `id`, `start`, `total_bytes`, `sha256`, `kind`, `coordinate_status`, `text_status`, `reason`, `byte_offset`, `byte_length`, `section_final` and `bytes_base64`.

Version 2 bytes cursors bind the same `evidence_query_binding` hash (with `projection: "bytes"`) together with an `[item_index, byte_offset]` pair, requiring zero byte offset on indivisible outcomes (`missing_section_id`, `omission`, `gap`), rejecting zero-progress or out-of-extent positions (including exact section boundaries where the pager must advance to `(item_index + 1, 0)`), and re-validating canonical encoding before slicing. Pagination measures actual emitted bytes through the shared CLI encoder (including Base64 expansion, UTF-8, `--text` indentation, envelope, cursor and final newline). It bounds whole-item probes with cheap Base64 length lower bounds so large remainders are never encoded to choose a small page, probes whether a tokenless complete final response fits when an intermediate response cannot, and binary-searches partial raw byte lengths directly from the remaining budget slack.

### Complete source-side agreement

`src/agreement.py` evaluates one verified section's transient `HunkEvidence` and classified `GitLabel`s against two explicitly supplied sides (`present` bytes, `absent`, or `unavailable` with reason), with no path discovery, repository access, or second patch parse. `lookup_evidence_agreement` in `src/lookup.py` serves `cli lookup --check-sources` (`projection: "agreement"`) on the same single-buffer `VerifiedEvidence` path as `--bytes`, validating the single distinct `--section-id`, `--expect-id`, immutable patch digest, deterministic replay equivalence, and rejection of `--continuation`, `--inventory`, `--path`, `--bytes`, and unknown section IDs before reading any caller-supplied source file.

Supplied regular files are opened once in nonblocking binary mode (`S_ISREG` verified on the open descriptor); zero-byte files are `present`, omitted sides are `unavailable` (`not_supplied`), and unreadable paths become `unavailable` with a concrete reason rather than an operational error. Responses report only snapshot metadata, section metadata, supplied side summaries (`status`, `byte_length`, `sha256`, `reason`), `transformation`, and per-side `git_blobs` (`old` and `new`) through the shared `--max-bytes`-bounded encoder with no continuation, no source bodies, no supplied filesystem paths, and no aggregate verification boolean (`patch_verified` remains limited to patch bytes).

Transformation checking gives explicit presence contradictions highest precedence (`mismatch` even when the other side or text evidence is unavailable). Eligible sections split source bytes strictly at `0x0A` (LF) without stripping CR or normalizing whitespace, consume Phase 1's pre-adjusted `source_bytes(event)` spans at normalized hunk starts without offset search, require exact equality across all unchanged prefixes, intervening spans, and tails, verify no-newline assertions against end-of-file, require complete coverage for additions and deletions, verify empty bytes for known-empty bodyless changes, and require complete byte equality for pure rename/copy/mode changes. Any missing edit evidence, unsupported section kind, decoded framing, non-LF structural framing, or unterminated body record yields `insufficient_evidence`. Git blob identity checking consumes Phase 1's `GitLabel` classification directly and hashes raw supplied bytes as `blob <len>\0<content>` via `hashlib.new`, preserving independent per-side results across transformation failures or unavailability. Raw-file hashing does not account for Git clean/smudge filters, and callers remain responsible for trusted source acquisition and revision or tree conclusions.

## Stability Contract

Since 1.0.0, diffchunk follows semantic versioning for the MCP server.
The following changes require a major release.

- Changing any of the seven [tool names](mcp.md#review-a-diff), parameter names or defaults
- Changing result shapes, including [empty results](#empty-results) and the `diffchunk://current` resource
- Changing the `DIFFCHUNK_MAX_CHUNK_BYTES` or `DIFFCHUNK_MAX_OUTPUT_BYTES` environment variables
- Changing error messages or how the server delivers them to clients

New tools and optional parameters ship in minor releases. Fixes ship in patch releases.
The [CLI response and saved file formats](reference/cli.md#capabilities) have their own versions.

## Tools

### load_diff (Optional)

```python
def load_diff(
    absolute_file_path: str,
    max_chunk_lines: int = 1000,
    max_chunk_bytes: Optional[int] = None,
    skip_trivial: bool = True,
    skip_generated: bool = True,
    include_patterns: Optional[str] = None,
    exclude_patterns: Optional[str] = None,
    context_lines: Optional[int] = None,
) -> Dict[str, Any]
```

**Returns:** `{"chunks": int, "files": int, "total_lines": int, "file_path": str, "files_excluded": int}`

### Budget parameters

- `max_chunk_bytes` on `load_diff` caps each chunk's UTF-8 byte size (default 12000; env `DIFFCHUNK_MAX_CHUNK_BYTES`). Oversized files split at hunk boundaries; a single hunk over budget stays whole.
- `get_chunk` output is guarded at 19000 bytes (env `DIFFCHUNK_MAX_OUTPUT_BYTES`) with an inline `[TRUNCATED]` marker naming retry options.

### Empty results

An empty diff (or one whose changes are all filtered out) loads as a success with zero chunks; it is not an error. `DiffSession.empty_reason` holds the reason string when the session is empty.

- `load_diff` adds `"empty": true` and `"reason": str` to its result: `{"chunks": 0, "files": 0, "total_lines": 0, "file_path": str, "files_excluded": int, "empty": true, "reason": str}`
- `list_chunks` returns `{"chunks": [], "total_token_count": 0, "empty": true, "reason": str}`
- `get_file_diffs` returns `{"files": [], "not_found": [requested paths], "omitted": [], "truncated": false, "bytes": 0, "empty": true, "reason": str}`
- `get_chunk` raises `ValueError` naming the empty situation ("the diff is empty or all changes were filtered out") instead of the chunk-not-found message
- `get_file_diff` raises `ValueError` ("no files in the diff - it is empty or fully filtered") instead of the no-match message

Non-empty diffs are unchanged and never carry `empty`/`reason` fields.

### list_chunks (Auto-loading)

```python
def list_chunks(absolute_file_path: str) -> Dict[str, Any]
```

**Returns:** Dictionary with `chunks` (array of chunk metadata with files, line counts, token counts, summaries, and `file_details`) and `total_token_count` (sum of all chunk token counts)

```json
{
  "chunks": [
    {
      "chunk": 1,
      "files": ["src/main.py", "src/utils.py"],
      "file_details": [
        {"path": "src/main.py", "lines": 120, "added": 30, "removed": 12},
        {"path": "src/utils.py", "lines": 45, "added": 10, "removed": 0}
      ],
      "lines": 165,
      "token_count": 412,
      "summary": "2 files, 165 lines",
      "parent_file": null,
      "sub_chunk_index": null
    }
  ],
  "total_token_count": 412
}
```

Each chunk entry always carries `parent_file` and `sub_chunk_index` (`null` except for sub-chunks of an oversized file). Each `file_details` entry carries `path`, `lines` (non-empty line total), and `added`/`removed` counts from diff body lines (`+`/`-`); hunk headers and file metadata count toward neither.

### get_chunk (Auto-loading)

```python
def get_chunk(
    absolute_file_path: str, 
    chunk_number: int, 
    include_context: bool = True,
    format: str = "raw",
) -> str
```

**Returns:** Formatted diff chunk content

### find_chunks_for_files (Auto-loading)

```python
def find_chunks_for_files(absolute_file_path: str, pattern: str) -> List[int]
```

**Returns:** Array of chunk numbers matching glob pattern

### get_file_diff (Auto-loading)

```python
def get_file_diff(absolute_file_path: str, file_path: str) -> str
```

**Parameters:**
- `file_path` – Exact path or glob pattern that matches exactly one file in the diff. Must be a non-empty, non-whitespace string.

**Returns:** Formatted string with the `diff --git` header and all hunks for the specified file.
Raises `ValueError` if `file_path` is empty or whitespace-only, or if the pattern matches zero or more than one file.

### get_file_diffs (Auto-loading)

```python
def get_file_diffs(
    absolute_file_path: str,
    file_paths: List[str],
    max_bytes: int = 20000,
) -> Dict[str, Any]
```

**Parameters:**
- `file_paths` – Non-empty list of file paths or glob patterns; globs may match multiple files.
- `max_bytes` – Maximum UTF-8 bytes for the returned `files` payload (default 20000).

**Returns:** Dictionary with:

- `files` – `[{"path": str, "diff": str, "lines": int}, ...]` in requested order (deduped). `diff` is the complete `diff --git` section, joined across sections when a file has several; files are never truncated mid-content. An explicitly requested path always carries its complete section list, even when a wildcard earlier in the same request delivered part of it under a different entry; wildcards still deliver each shared section once. For a rename matched by a wildcard, the entry is reported under the first name that carries its content (the pre-rename side); `list_chunks` reports the post-rename side as the canonical file name.
- `not_found` – Requested paths that matched nothing.
- `omitted` – Found-but-dropped paths when the byte cap stopped addition (whole files only). `truncated` is true iff `omitted` is non-empty.
- `bytes` – Encoded size of the returned `files` payload.

One index of original sections serves the entire batch, including files excluded from the chunk view. An empty session still returns the empty batch result. Raises `ValueError` when `file_paths` is not a non-empty list of non-empty strings or `max_bytes` is not a positive integer.

### unload_diff

```python
def unload_diff(absolute_file_path: str) -> Dict[str, Any]
```

**Returns:** `{"unloaded": bool, "file_path": str, "remaining_sessions": int}`

Removes every session for the canonical path and its cached file index, even if the file has been deleted. Reads already in progress cannot repopulate the removed entries. Unloading a path that was never loaded succeeds with `unloaded: false`. Tools auto-load again on next access. Sessions have no expiry. Registered with `readOnlyHint=False` since it mutates server session state.

### get_current_overview

```python
def get_current_overview() -> Dict[str, Any]
```

**Returns:** Overview of all loaded diff sessions

`get_current_overview` is not a callable tool; it is the handler behind the `diffchunk://current` resource (see Resources). Empty state returns `{"loaded": false, "message": "No diffs currently loaded"}`; with sessions loaded it returns `{"loaded": true, "total_sessions": int, "sessions": [{"file_path": str, "chunks": int, "files": int, "total_lines": int}, ...]}`.

## Data Models

```python
@dataclass
class DiffChunk:
    number: int
    content: str
    files: List[str]
    line_count: int
    parent_file: str | None = None  # For large file sub-chunks
    sub_chunk_index: int | None = None  # Sub-chunk position
    file_line_counts: Dict[str, int] = field(
        default_factory=dict
    )  # Per-file line counts
    file_change_counts: Dict[str, tuple[int, int]] = field(
        default_factory=dict
    )  # Per-file (added, removed)
    continuation: HunkContinuation | None = None


@dataclass
class ChunkInfo:
    chunk_number: int
    files: List[str]
    line_count: int
    summary: str
    token_count: int = 0  # Estimated token count (len(content) // 4)
    parent_file: str | None = None
    sub_chunk_index: int | None = None
    file_details: List[Dict[str, Any]] = field(
        default_factory=list
    )  # [{"path": str, "lines": int, "added": int, "removed": int}]


@dataclass
class DiffSession:
    file_path: str
    chunks: List[DiffChunk]
    file_to_chunks: Dict[str, List[int]]  # file_path -> chunk_numbers
    stats: DiffStats


@dataclass
class DiffStats:
    total_files: int
    total_lines: int
    chunks_count: int
```

## Implementation Details

### State Management

Each lookup reads the file once. The canonical path and full SHA-256 digest of those bytes identify a session. On a miss the parser consumes those same bytes. An explicit `load_diff` replaces the chunk view for that key with the requested filters, context and chunk limits.

The server retains at most one index mapping names to original sections in patch order. A rename contributes both names. A single-file lookup first matches against the filtered chunk view. A batch matches against the originals. Evicting the index leaves the chunk view intact. The next file lookup rebuilds the index from the verified bytes.

### Chunking Strategy

1. **Target Size:** 80% of `max_chunk_lines` (default 1000) for buffer
2. **Boundaries:** Prefer file boundaries, split at hunk headers if needed
3. **Large Files:** Prefer `@@ ... @@` boundaries. The line limit can force a split inside a hunk.
4. **Sub-chunks:** Track the parent file and part number. For a continuation, the formatter uses the original hunk header and the old and new line offsets. Raw text and counts stay unchanged.
5. **Context:** Preserve diff headers in each chunk

### Path Handling

- **Required:** Absolute paths only
- **Canonicalization:** `os.path.realpath()` for unique keys
- **Cross-platform:** Windows and Unix path support
- **Home expansion:** `~` supported

### Error Handling

- File existence validation
- Diff format verification
- Graceful handling of malformed sections
- Actionable error messages that guide LLMs to self-correct
- `ValueError` raised in the tools layer is translated to `ToolError` at the server boundary (the `_register_tool` wrapper) and delivered to clients as `Error executing tool <name>: <message>`

## Project Structure

```
src/
├── main.py           # CLI entry point
├── server.py         # MCP server (MCPServer registrations, ToolError boundary)
├── tools.py          # MCP tools (DiffChunkTools)
├── models.py         # Data models (DiffStats, FormatMode, etc.)
├── parser.py         # Diff parsing (DiffParser) and context reduction
├── chunker.py        # Chunking logic (DiffChunker)
└── formatter.py      # Output formatting (annotated, compact)
```

## Resources

- `diffchunk://current` - Overview of loaded diffs via `@mcp.resource("diffchunk://current")` decorator

### File Matching

- Pattern matching (glob) is case-insensitive, matching macOS/Windows filesystem behavior
- `find_chunks_for_files`, `get_file_diff`, and `get_file_diffs` use case-insensitive comparison; `get_file_diffs` applies the same exact → case-insensitive → glob chain per requested path, with globs allowed to match multiple files

## Format Options

### FormatMode Enum

```python
class FormatMode(str, Enum):
    RAW = "raw"  # Default - unmodified diff output
    ANNOTATED = "annotated"  # Structured with line numbers and hunk separation
    COMPACT = "compact"  # Token-efficient, new hunks only
```

`FormatMode` inherits from `str, Enum` so values compare directly with strings.

### `format` Parameter on `get_chunk`

The `format` parameter is a display-time parameter on `get_chunk`. It transforms output for rendering but stored data always remains raw.

```python
def get_chunk(
    absolute_file_path: str,
    chunk_number: int,
    include_context: bool = True,
    format: str = "raw",
) -> str
```

- `"raw"` (default) - returns the original diff content, identical to pre-feature behavior
- `"annotated"` - structured output with `## File:` headers, `__new hunk__`/`__old hunk__` separation, new-file line numbers, and function context from `@@` headers
- `"compact"` - token-efficient output showing only new hunks (context + added lines), omitting removed lines and `__old hunk__` sections

Invalid format values raise `ValueError` listing valid options.

### `context_lines` Parameter on `load_diff`

A load-time parameter that reduces context lines per hunk before chunking. Implemented via `DiffParser.reduce_context()`.

```python
def load_diff(
    absolute_file_path: str,
    ...,
    context_lines: Optional[int] = None,
) -> Dict[str, Any]
```

- `None` (default) - keeps all context lines from the original diff
- `0` - keeps only added/removed lines, no context
- `N` - keeps up to N context lines before and after each change

Overlapping context windows between nearby changes preserve shared context lines. Hunk headers are recalculated after reduction. Negative values raise `ValueError`.

### `files_excluded` in `DiffStats`

```python
@dataclass
class DiffStats:
    total_files: int
    total_lines: int
    chunks_count: int
    files_excluded: int = 0
```

When `exclude_patterns` is used with `load_diff`, the `files_excluded` count reports how many files were removed by the patterns. This count is included in the `load_diff` response.

### Feature Composition

`format` and `context_lines` compose correctly: `context_lines` reduces context at load time (stored in the session), then `format` transforms the already-reduced content at display time. Both can be used alongside `exclude_patterns`.

## Performance

- Target: <1 second for 100k+ line diffs
- Skip index retention if input bytes or the estimated size of the index exceed 16 MiB. The estimate includes the dictionary, names, lists and section strings and counts shared rename sections twice.
- The index budget excludes loaded chunks and temporary memory used while parsing.
- File-based input (no parameter size limits)
