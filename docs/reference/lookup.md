# Lookup reference

Use `lookup` to get original patch sections, exact changed line ranges, bounded original section bytes, strictly decoded section text and source-side agreement checks.
Chunk filters, context settings and chunk numbers have no effect here.

## Select sections

Choose one source and one projection.

| Source | Reads |
| --- | --- |
| `--patch FILE` | A Git patch or unified diff. Parses the bytes on each request |
| `--file FILE` | A [saved format 2 comparison](../comparisons.md). Reads stored metadata (and verifies `--verify-patch` when requested) |

| Selection / Projection | Returns |
| --- | --- |
| `--inventory` | All sections in patch order without edit blocks (`projection: "inventory"`) |
| `--path NAME`, `--section-id N` or both | Details and edit blocks for sections matching any selector (`projection: "detail"`) |
| `--bytes --section-id N ...` | Bounded Base64 fragments of original patch bytes (`projection: "bytes"`) |
| `--section-text --section-id N` | Bounded strictly decoded hunk lines for one section (`projection: "text"`) |
| `--check-sources --section-id N` | Transformation and Git blob checks against caller-supplied sides (`projection: "agreement"`) |

```sh
# Find the original section IDs and byte spans
diffchunk-mcp cli lookup --patch changes.diff --paths git --inventory

# Request two names and one section, even if their matches overlap
diffchunk-mcp cli lookup --patch changes.diff --paths git --path old.py --path new.py --section-id 3

# Deliver bounded original section bytes
diffchunk-mcp cli lookup --bytes --patch changes.diff --paths git --expect-id SNAPSHOT_ID --section-id 1 --max-bytes 20000

# Strictly decode hunk text for one section (with optional per-section encoding override)
diffchunk-mcp cli lookup --section-text --patch changes.diff --paths git --expect-id SNAPSHOT_ID --section-id 1 --content-encoding cp1252

# Check one section against explicit caller-supplied source files
diffchunk-mcp cli lookup --check-sources --patch changes.diff --paths git --git-object-format sha1 \
  --expect-id SNAPSHOT_ID --section-id 1 --old-file old.py --new-file new.py
```

Paths are case-sensitive and literal. Either side of a rename matches once its path is resolved.
Quote spaces and wildcard characters so the shell passes them through unchanged.

Section IDs start at 1 within a comparison. Multiple sections for one path keep distinct IDs.
Repeat selectors as needed. Duplicate selectors count once, in first-seen order within each type.
Results follow patch order and include each matching section once.

## Path semantics and Git object formats

For `index --patch` and `lookup --patch`, specify how patch labels should be interpreted:

- `--paths git|literal|unknown` (default `unknown`):
  - `git` strips conventional `a/` and `b/` prefixes from `diff --git` headers and markers.
  - `literal` treats every label literally without stripping prefixes (use this for `--no-prefix` or `--no-index` diffs of literal `a/` and `b/` directories).
  - `unknown` keeps ambiguous prefixed labels unresolved (`status: "unresolved"`, `reason: "unknown_path_semantics"`), while unprefixed `rename`/`copy` metadata and plain unified markers still resolve when compatible.
- `--git-object-format sha1|sha256` (optional, works independently of `--paths`; omitted records `unknown`):
  - Declares the Git object format for classifying `index` header labels. Full 64-digit SHA-256 labels classify automatically unless `sha1` is declared; full 40-digit SHA-1 labels require `--git-object-format sha1` to confirm empty files or verify SHA-1 Git blobs.

Identical patch bytes prepared under different path semantics, Git object formats or decoding policies always produce distinct version 2 snapshot IDs, even when resolved path names coincide. Provenance options never drive path or object-format interpretation.

## Section fields

Each entry in `result.sections` (for `inventory` and `detail`) describes one patch section.

| Field | Meaning |
| --- | --- |
| `id` | Original one-based section number |
| `span` | Half-open byte range `{"start": N, "end": M}` in the original patch |
| `sha256` | SHA-256 digest of the exact original section bytes |
| `kind` | `add`, `delete`, `modify`, `rename`, `copy` or `mode` |
| `old`, `new` | Per-side path evidence: `present`, `status` (`resolved`, `absent` or `unresolved`), authoritative `path`, `reason` and raw/decoded `labels` |
| `old_mode`, `new_mode` | File modes, or null if unknown |
| `binary` | Whether binary content changed |
| `old_label`, `new_label` | Classified Git object labels (`raw`, `status`, `algorithm`, `reason`), or null |
| `coordinate_status`, `reason` | `available` with a null reason, or `unavailable` with the cause (`binary`, `unsupported_gitlink`, `unconfirmed_empty_file`) |
| `text_decodability` | `decodable`, `undecodable` or `not_applicable` under the comparison's preparation `settings.encoding` |
| `edits` | Detail only. Ordered edit blocks, `[]` for zero edits, or null for unavailable coordinates |
| `edit_offset`, `section_final` | Detail only. Index of the first edit on this page, starting at 0, and whether this section is finished |

For example, this edit replaces old lines 11 and 12 with one new line.

```json
{
  "old": {"start_line": 11, "end_line": 12},
  "new": {"start_line": 11, "end_line": 11}
}
```

Ranges start at 1 and include both endpoints. Read each side against its own path and revision.
An insertion has a null `old` range. A deletion has a null `new` range.

## Coverage

Check these fields separately.

| Field in `result` | What it tells you |
| --- | --- |
| `scope` | Concrete whole-patch counts (`sections`, `omissions`, `unresolved_sides`, `excluded_gaps`, `unassigned_gaps`) and `complete` (true only when `omissions`, `unresolved_sides` and `unassigned_gaps` are all 0) |
| `totals` | Matched sections and counts of requested, missing and uncertain selectors after deduplication |
| `missing_paths` | Requested paths with no proven matches and no unresolved-side uncertainty |
| `uncertain_paths` | When any present side in the patch is unresolved, every requested `--path` is conservatively reported here with `matched_sections`, `unresolved_sections` and `unresolved_sides` |
| `missing_section_ids` | Requested section IDs not present in the patch |
| `omissions` | Unsupported sections (`reason` other than `null` or `"binary"`) with their IDs and reasons, including sections outside the selection |
| `gaps` | Non-section byte spans (`span` and `kind`: `bom`, `preamble`, `signature` or `unassigned`) |
| `delivery_complete` | Whether you've received the last page of this query (can be true while `scope.complete` is false) |

Absent sides never match `--path`. Recognized binary sections have unavailable text coordinates and still count as covered (not omissions).
Git submodule pointers (`unsupported_gitlink`) and [unconfirmed empty files](../troubleshooting.md#unconfirmed-empty-files) count as omissions.
BOMs, Git show preambles and bounded Git mail signatures count as `excluded_gaps`; blank spans between sections count as `unassigned_gaps` and make `scope.complete` false.
Coverage describes the bytes you supplied. It cannot establish that the patch producer included every change.

## Pagination

`--max-bytes` defaults to 20000 and must be positive. It covers the entire UTF-8 response, including the JSON wrapper, continuation token, final newline and any `--text` indentation.

1. Read `sections`, missing/uncertain selectors, omissions and gaps on every page. Inventory and detail queries page matched sections in patch order, then `missing_paths`, `uncertain_paths` and `missing_section_ids` in normalized request order, then `omissions` and `gaps` in original order.
2. If `delivery_complete` is false, repeat the query with the returned `continuation` value in place of `TOKEN`.
3. Join section fragments by `id` in `edit_offset` order until `section_final` is true. Detail pages split only between whole edits.
4. Stop when `delivery_complete` is true and `continuation` is null. Check `scope.complete` separately.

```sh
# Resume the inventory query above
diffchunk-mcp cli lookup --patch changes.diff --paths git --inventory --continuation TOKEN
```

Keep the comparison, preparation settings, selectors, verification options, byte limit and output mode unchanged.
Version 2 continuation tokens bind the operation, projection, response/parser contracts, snapshot ID, effective settings, normalized selection, expected-ID constraint, verification state, text mode, byte budget and position. Legacy format 1 tokens are rejected.
Tokens detect corruption and query changes. They do not authenticate the caller.
If an item won't fit, increase the limit and restart from the first page.

## Bounded original section bytes

`cli lookup --bytes` delivers only the exact original bytes of selected sections (`projection: "bytes"`), excluding unrequested bodies, BOMs, preambles, mail signatures and unassigned gaps. It requires `--expect-id`, one or more positive `--section-id` values, and original patch bytes on every call (direct `--patch` or saved `--file` plus `--verify-patch`). It rejects `--inventory`, `--path`, `--check-sources`, `--section-text`, missing `--expect-id`, missing original bytes and saved preparation overrides.

Duplicate `--section-id` values are deduplicated in first-occurrence order; matched sections are emitted in patch order, followed by `missing_section_ids` in normalized request order, then `omissions` and `gaps` in original order. Unsupported sections still deliver their exact original bytes along with their `kind`, `coordinate_status` and `reason`.

Each entry in `sections` is a contiguous fragment carrying `id`, original patch byte `start`, complete section `total_bytes`, complete section `sha256`, `kind`, `coordinate_status`, `reason`, section-relative `byte_offset`, decoded `byte_length`, per-section finality (`section_final`) and standard Base64 (`bytes_base64`). Raw bytes are split before Base64 encoding so even a single long line or multibyte code unit can span pages within `--max-bytes`.

```sh
# Read original section bytes from a saved comparison and resume across pages
diffchunk-mcp cli lookup --bytes --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1 --max-bytes 20000
diffchunk-mcp cli lookup --bytes --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1 --max-bytes 20000 --continuation TOKEN
```

To reassemble sections safely across pages:

1. Retain the expected `snapshot_id` from discovery or indexing and pass `--expect-id` on every call.
2. Repeat every query constraint verbatim on each `--continuation` call. Reject any response whose `snapshot_id`, `patch_sha256`, `patch_verified` or per-section metadata (`start`, `total_bytes`, `sha256`) changes across pages.
3. Base64-decode each fragment's `bytes_base64` independently and verify that `len(decoded) == byte_length` and `byte_length > 0`.
4. For each section ID, require the first fragment to start at `byte_offset == 0` and each subsequent fragment to start at the exact cumulative decoded byte count (rejecting any offset gap, overlap or fragment after `section_final: true`).
5. Once `section_final` is `true`, verify that the concatenated byte length equals `total_bytes` and its SHA-256 matches `sha256`.
6. Keep `section_final`, `delivery_complete` and `scope.complete` distinct.

## Checking caller-supplied source sides

`cli lookup --check-sources` evaluates one distinct `--section-id` (`projection: "agreement"`) against complete source files or absence assertions supplied explicitly by the caller. Like `--bytes`, it requires `--expect-id` and original patch bytes on every call (direct `--patch`, or saved `--file` plus `--verify-patch`, which replays extraction deterministically). Repeating the same positive `--section-id` normalizes to one selection. It rejects `--inventory`, `--path`, `--bytes`, `--section-text`, `--continuation`, multiple distinct section IDs, unknown section IDs, wrong snapshot IDs and absent or altered patches before reading any supplied source.

Supply each side independently with mutually exclusive `--old-file PATH` / `--old-absent` and `--new-file PATH` / `--new-absent`. Source options are rejected outside `--check-sources`. Diffchunk never derives a filesystem path from patch labels, fetches repository objects or discloses source text in responses or saved metadata. Each supplied side is reported under `sides.old` and `sides.new` with `status` (`present`, `absent` or `unavailable`), raw `byte_length`, `sha256` (for read regular files, including zero-byte files) and `reason` (`not_supplied`, `invalid_source_path`, `source_not_found`, `source_not_regular_file` or `source_unreadable` when unavailable).

```sh
# Check a saved section against explicit old and new files (or --old-absent / --new-absent)
diffchunk-mcp cli lookup --check-sources --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1 --old-file old.py --new-file new.py
diffchunk-mcp cli lookup --check-sources --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1 --old-absent --new-file added.py
```

The response is one atomic UTF-8 JSON object bounded by `--max-bytes` (including `--text` indentation and the trailing newline); an insufficient budget fails on stderr with no partial verdict. A completed check that finds a mismatch or insufficient evidence returns exit status `0` with structured findings rather than an operational error. Two independent verdicts are reported with no aggregate verification boolean, while `patch_verified` stays limited to the patch bytes:

- `transformation` (`agreement`, `mismatch` or `insufficient_evidence` with `reason`): checks declared side presence first, so an explicit presence contradiction (`old_side_unexpectedly_present`, `old_side_unexpectedly_absent`, `new_side_unexpectedly_present`, `new_side_unexpectedly_absent` or `side_presence_mismatch`) always reports `mismatch` even when the other side or text evidence is unavailable. For eligible sections with both sides established, it checks exact LF-split source bytes (preserving CR, CRLF and missing final newlines without normalization or offset search) across unchanged prefixes, intervening spans, hunks and tails; requires complete coverage on additions and deletions; requires zero bytes on bodyless known-empty changes; and requires byte-for-byte equality on pure rename, copy or mode changes. Mismatch reasons include `hunk_out_of_bounds`, `unchanged_region_mismatch`, `hunk_content_mismatch`, `no_newline_not_at_eof`, `trailing_content_mismatch`, `expected_empty_old_file`, `expected_empty_new_file` and `unchanged_content_mismatch`. Unproven or unsupported inputs yield `insufficient_evidence` (such as `binary`, `unsupported_gitlink`, `unconfirmed_empty_file`, `unproven_source_encoding`, `uncertain_patch_framing`, `missing_body_lf`, `missing_edit_evidence`, `source_sides_unavailable`, `old_side_unavailable` or `new_side_unavailable`). A resolved pathname is not required when side presence and bytes are independently established.
- `git_blobs.old` and `git_blobs.new` (`match`, `mismatch` or `unavailable` with `algorithm`, `expected`, `actual` and `reason`): independently hash each supplied present side as a standard Git blob (`"blob <byte-length>\0" + raw_bytes`) using SHA-1 (requires `--git-object-format sha1`) or SHA-256 (64-digit label compatible with declared format). Missing, ambiguous, absent-sentinel, abbreviated, non-blob (such as `160000` gitlinks), malformed or platform-unsupported digests report `unavailable` with a concrete reason without suppressing the other side or the transformation verdict. Individual blob findings are preserved even when text verification is unavailable or contradictory, and transformation agreement is preserved alongside blob mismatches (for example when identical unrelated bytes change on both sides).

Git blob checks hash the exact raw bytes supplied by the caller. In repositories using Git clean/smudge filters, CRLF conversion (`autocrlf` / `text`) or `ident` expansion, working-tree bytes can differ from the filtered blob stored in Git's object database; supply the exact blob bytes (for example via `git cat-file blob`) when comparing against Git index labels. Diffchunk does not verify revision provenance, filesystem modes, clean/smudge filter configuration or whole-tree coverage; the caller remains responsible for trusted source acquisition and any conclusion about commits or trees.

## Decoded section text

`cli lookup --section-text` delivers bounded, strictly decoded hunk lines for one distinct `--section-id` (`projection: "text"`). Like `--bytes` and `--check-sources`, it requires `--expect-id` and original patch bytes on every call (direct `--patch`, or saved `--file` plus `--verify-patch`, which replays extraction deterministically). Repeating the same positive `--section-id` deduplicates to one selection. It rejects `--inventory`, `--path`, `--bytes`, `--check-sources`, multiple distinct section IDs, unknown section IDs, wrong snapshot IDs and absent or altered patches. Unlike inventory, detail and bytes responses, `--section-text` is scoped to one section and omits patch-wide `scope`, `omissions` and `gaps`.

Choose how hunk bytes are decoded at read time (encoding override flags are rejected outside `--section-text` and on UTF-16/UTF-32 transport patches):

- Default (no override): decodes all lines with the comparison's preparation `settings.encoding` (`decoding.mode: "default"`).
- `--content-encoding NAME`: decodes all lines in the section with one curated ASCII-superset codec from `cli info`'s `content_encodings` (`decoding.mode: "uniform"`).
- `--old-encoding OLD --new-encoding NEW`: paired override for sections that transcode between two ASCII-superset codecs (`decoding.mode: "split"`). Supplying only one side or combining either flag with `--content-encoding` fails.

```sh
# Decode a Windows-1252 section from a mixed-encoding saved comparison
diffchunk-mcp cli lookup --section-text --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 2 --content-encoding cp1252

# Decode a section whose old side is Windows-1252 and new side is UTF-8
diffchunk-mcp cli lookup --section-text --patch changes.diff --paths git \
  --expect-id SNAPSHOT_ID --section-id 3 --old-encoding cp1252 --new-encoding utf-8
```

Decoding is always strict and never substitutes replacement characters (`\ufffd`). Each entry in `result.hunks` reports `hunk_index` (one-based), `old_start`, `old_count`, `new_start`, `new_count` (where `old_start`/`new_start` on zero-count hunks are normalized 1-based insertion positions), `line_offset`, `hunk_final` and `lines`. Each entry in `lines` has:

| Field | Meaning |
| --- | --- |
| `operation` | `context`, `remove` or `add` |
| `old_line`, `new_line` | One-based line numbers on each side (`null` on the absent side for `add`/`remove`) |
| `status` | `decoded` or `undecodable` under the active read-time `decoding` |
| `text` | Decoded line string without line terminator, or `null` when `status` is `undecodable` |
| `reason` | `null` when decoded, `undecodable_bytes` on strict decode failure, or `ambiguous_context_encoding` in `split` mode when old and new decodings of a context line differ |
| `span` | Half-open raw content byte range `{"start": N, "end": M}` in the original patch (`start == end` for empty diff lines) |
| `terminator` | Source-line terminator: `lf`, `crlf`, or `none` when a no-newline marker applies |
| `no_newline_old`, `no_newline_new` | Booleans indicating whether a `\ No newline at end of file` marker applies to each side |

`section.text_decodability` in the response always reflects the comparison's preparation `settings.encoding` regardless of read-time encoding overrides, while each line's `status` reflects the read-time `decoding`. For non-text sections (`coordinate_status: "unavailable"` or `text_decodability: "not_applicable"`, such as binary sections, `unsupported_gitlink`, `unconfirmed_empty_file`, or pure rename/copy/mode sections without hunks), `--section-text` returns `hunks: []` and `delivery_complete: true`.

Responses are bounded by `--max-bytes` and split between whole hunk lines. Version 2 continuation tokens for `--section-text` bind `decoding` alongside the snapshot ID, settings, selection, verification state, text mode and byte budget; changing `--content-encoding`, `--old-encoding` or `--new-encoding` across pages invalidates the token.

### Interpreting decoded text

[The MCP tool](../mcp.md#read-exact-section-text) and CLI use the same strict Python codecs. Compare the reported `decoding` and per-line status. A matching patch digest verifies bytes. It cannot establish the author’s encoding. A wrong declaration can still produce valid text, and other runtimes can use different mappings for the same name.

| Bytes (hex) | Python codec | Result |
| --- | --- | --- |
| `81 60` | `shift_jis` / `cp932` | U+301C / U+FF5E |
| `87 40` | `shift_jis` / `cp932` | undecodable / U+2460 |
| `80` | `cp1252` / `gbk` | U+20AC / undecodable |
| `81` | `cp1252` | undecodable |
| `ef bb bf` in hunk content | `utf-8` | U+FEFF |

A byte order mark at the start of the patch is separate from hunk content. Use original bytes when comparing with a reader that removes marks, normalizes line endings or uses a different codec. Treat unresolved encoding choices as uncertain.

## Comparison identity and encodings

Both `index` and `lookup --patch` accept the following options. Saved queries use the stored values and reject preparation overrides.

| Option | Meaning |
| --- | --- |
| `--encoding NAME` | Decode explicitly with one of the 39 curated stateless codecs reported by `cli info` `encodings` (35 ASCII-superset codecs plus `utf-16`, `utf-16-le`, `utf-16-be`, `utf-32`, `utf-32-le`, `utf-32-be`, plus `utf-8-sig` and standard Python aliases). Default `auto` selects UTF-32/UTF-16 from BOM or parses raw patches byte-first in `utf-8` mode, accepting mixed-encoding hunk bodies and `@@` trailers while marking non-UTF-8 sections `text_decodability: "undecodable"` |
| `--paths MODE` | Path interpretation: `git`, `literal` or `unknown` (default `unknown`) |
| `--git-object-format FMT` | Declared Git object format: `sha1` or `sha256` (omitted records `unknown`) |
| `--repository NAME` | Repository that produced the patch |
| `--old-revision REV` | Old commit. For a branch comparison use the resolved merge base |
| `--new-revision REV` | New commit |
| `--comparison-settings JSON` | JSON object describing how you generated the patch |

`settings` reports `encoding`, `decoding_policy`, `paths` and `git_object_format`.
`provenance` records the other four values as supplied, with null for each missing value.
Use strings for exact decimals if JSON numbers would lose precision. Explicit `--encoding` fails cleanly on invalid bytes for that codec, and unsupported encodings (including UTF-7) are rejected without heuristic guessing.

- `patch_sha256` and `patch_length` identify the exact patch bytes. Direct lookup sets `patch_verified` to true and accepts `--expect-id` (rejecting `--verify-patch`).
- `snapshot_id` covers patch bytes, effective settings, provenance, ordered sections (including `text_decodability`) and gaps. Moving a file leaves the ID unchanged.
- `parser_compatibility` identifies the comparison parser version (currently `3`). See [installed capabilities](cli.md#capabilities).

## Saved results and format 1 retirement

The `index` receipt contains `format`, `format_version` (`2`), `parser_compatibility` (`3`), `snapshot_id`, `patch_sha256`, `patch_length` and `counts` (`sections`, `edit_blocks`, `omissions`, `unresolved_sides`, `gaps`, `unassigned_gaps`).

`info --file` adds `settings`, `provenance`, `scope`, `omissions_by_reason`, `gaps_by_kind` and `patch_verified`. Use `lookup --file` for sections, edits, bytes, decoded section text and source checks. Verification boundaries are distinct:

- Historical saved reads without `--verify-patch` inspect metadata without reading the original patch and report `patch_verified: false`.
- Metadata-only `info --file F --verify-patch P` and `lookup --file F --verify-patch P` read and hash `P` once to verify raw length and SHA-256 only.
- Body-dependent `lookup --bytes`, `lookup --section-text` and `lookup --check-sources` require `--expect-id` and original patch bytes on every call; saved reads verify the digest once on that single buffer, replay extraction deterministically with the recorded settings and reject any mismatch between stored and rederived facts before slicing, decoding or checking sources.

**Format 1 retirement and stale `parser_compatibility: 2` files:** Format 1 saved comparisons, format 1 continuation tokens, and stale format 2 files created with `parser_compatibility: 2` are not accepted. Opening one fails with an error instructing you to regenerate a format 2 (`parser_compatibility: 3`) file from the original patch using `diffchunk-mcp cli index --patch <patch> --out <file>`, without modifying the input file. Diffchunk never migrates saved comparisons in place.

Checksums and snapshot IDs detect accidental corruption and identity mismatches. Neither authenticates the file's author or verifies repository revisions.
