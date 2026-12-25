# Lookup reference

Use `lookup` to get original patch sections and changed line numbers.
Chunk filters, context settings and chunk numbers have no effect here.

## Select sections

Choose one source and one selection.

| Source | Reads |
| --- | --- |
| `--patch FILE` | A Git patch or unified diff. Parses the bytes on each request |
| `--file FILE` | A [saved comparison](../comparisons.md). Reads the stored metadata |

| Selection | Returns |
| --- | --- |
| `--inventory` | All sections in patch order, without edit blocks |
| `--path NAME`, `--section-id N` or both | Details for sections matching any selector |

```sh
# Find the original section IDs
diffchunk-mcp cli lookup --patch changes.diff --inventory

# Request two names and one section, even if their matches overlap
diffchunk-mcp cli lookup --patch changes.diff --path old.py --path new.py --section-id 3
```

Paths are case-sensitive and literal. Either side of a rename matches.
Quote spaces and wildcard characters so the shell passes them through unchanged.

Section IDs start at 1 within a comparison. Multiple sections for one path keep distinct IDs.
Repeat either selector as needed. Duplicate selectors count once, in first-seen order within each type.
Results follow patch order and include each matching section once.

## Section fields

Each entry in `result.sections` describes one patch section.

| Field | Meaning |
| --- | --- |
| `id` | Original section number |
| `kind` | `add`, `delete`, `modify`, `rename`, `copy`, `mode` or `unsupported` |
| `old_path`, `new_path` | Paths on each side. An absent side is null |
| `old_mode`, `new_mode` | File modes, or null if unknown |
| `binary` | Whether binary content changed |
| `coordinate_status`, `reason` | `available` with a null reason, or `unavailable` with the cause |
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
| `scope` | Total `sections` and unsupported `omissions` across the entire patch. `complete` means no unsupported sections |
| `totals` | Matched sections and counts of requested and missing paths and IDs after deduplication |
| `missing_paths`, `missing_section_ids` | Selectors that matched nothing |
| `omissions` | Unsupported sections with their IDs and reasons, including sections outside the selection |
| `delivery_complete` | Whether you've received the last page of this query |

A binary section has no text coordinates and still counts as covered.
Git submodule pointers (`unsupported_gitlink`) and [unconfirmed empty files](../troubleshooting.md#unconfirmed-empty-files) count as omissions.
Coverage describes the bytes you supplied. It cannot establish that the patch producer included every change.

## Pagination

`--max-bytes` defaults to 20000 and must be positive. It covers the entire UTF-8 response, including the JSON wrapper, continuation token, final newline and any `--text` indentation.

1. Read `sections`, missing selectors and omissions on every page. Each missing selector and omission appears once across all pages.
2. If `delivery_complete` is false, repeat the query with the returned `continuation` value in place of `TOKEN`.
3. Join section fragments by `id` in `edit_offset` order until `section_final` is true. Pages split only between whole edits.
4. Stop when `delivery_complete` is true and `continuation` is null. Check `scope.complete` separately.

```sh
# Resume the inventory query above
diffchunk-mcp cli lookup --patch changes.diff --inventory --continuation TOKEN
```

Keep the comparison, selectors, order, verification options, byte limit and output mode unchanged.
Tokens detect corruption and query changes. They do not authenticate the caller.
If an item won't fit, increase the limit and restart from the first page.

## Comparison identity

Both `index` and `lookup --patch` accept the following options. Saved queries use the stored values.

| Option | Meaning |
| --- | --- |
| `--encoding NAME` | Decode the patch explicitly. The default is `auto` |
| `--repository NAME` | Repository that produced the patch |
| `--old-revision REV` | Old commit. For a branch comparison use the resolved merge base |
| `--new-revision REV` | New commit |
| `--comparison-settings JSON` | JSON object describing how you generated the patch |

`settings` reports the effective encoding and decoding policy.
`provenance` records the other four values as supplied, with null for each missing value.
Use strings for exact decimals if JSON numbers would lose precision.

- `patch_sha256` identifies the exact patch bytes. Direct lookup sets `patch_verified` to true.
- `snapshot_id` also covers provenance, parser settings and ordered section data. Moving a file leaves the ID unchanged.
- `parser_compatibility` identifies the comparison parser version. See [installed capabilities](cli.md#capabilities).

## Saved results

The `index` receipt contains `format`, `format_version`, `parser_compatibility`, `snapshot_id`, `patch_sha256` and `counts` for `sections`, `edit_blocks` and `omissions`.

`info --file` adds `settings`, `provenance`, `scope`, `omissions_by_reason` and `patch_verified`. Use `lookup --file` for individual sections and edits.
Only these two saved reads accept [verification options](../comparisons.md#inspect-a-saved-comparison).

The private file format, public JSON response and package have separate versions.
Checksums detect accidental corruption. Neither a checksum nor a snapshot ID authenticates the file's author.

## Versioned patch evidence

Consumers that need explicit path semantics, section byte spans, gap accounting or Git object-format handling can opt into the versioned evidence workflow without changing legacy defaults. Bare `diffchunk-mcp cli info` continues to report format 1 and parser compatibility 1. Discover evidence capabilities under the same `response_version: 1` envelope with `cli info --evidence`:

```sh
# Discover evidence capabilities (fails with exit 2 on older installations lacking --evidence)
diffchunk-mcp cli info --evidence

# Prepare a format 2 evidence index with explicit path and Git object-format declarations
diffchunk-mcp cli index --patch changes.diff --out evidence.json --paths git --git-object-format sha1

# Inspect or query saved format 2 metadata without the original patch (reports patch_verified: false)
diffchunk-mcp cli info --evidence --file evidence.json --expect-id SNAPSHOT_ID
diffchunk-mcp cli lookup --evidence --file evidence.json --expect-id SNAPSHOT_ID --inventory

# Direct and saved-with-verification reads
diffchunk-mcp cli lookup --patch changes.diff --paths git --git-object-format sha1 --inventory
diffchunk-mcp cli lookup --patch changes.diff --paths literal --inventory
diffchunk-mcp cli lookup --evidence --file evidence.json --expect-id SNAPSHOT_ID --verify-patch changes.diff --path new.py

# Bounded original section bytes and continuation reassembly under --max-bytes
diffchunk-mcp cli lookup --bytes --patch changes.diff --paths git --git-object-format sha1 --expect-id SNAPSHOT_ID --section-id 1 --max-bytes 20000
diffchunk-mcp cli lookup --bytes --evidence --file evidence.json --expect-id SNAPSHOT_ID --verify-patch changes.diff --section-id 1 --max-bytes 20000
diffchunk-mcp cli lookup --bytes --evidence --file evidence.json --expect-id SNAPSHOT_ID --verify-patch changes.diff --section-id 1 --max-bytes 20000 --continuation TOKEN

# Source-side transformation and full Git blob ID checks
diffchunk-mcp cli lookup --check-sources --patch changes.diff --paths git --git-object-format sha1 --expect-id SNAPSHOT_ID --section-id 1 --old-file old.py --new-file new.py
diffchunk-mcp cli lookup --check-sources --evidence --file evidence.json --expect-id SNAPSHOT_ID --verify-patch changes.diff --section-id 1 --old-absent --new-file added.py
```

`cli info --evidence` reports `evidence_version` (currently `1`), `parser_compatibility` (`2`), `readable_formats` (`[2]`), `writable_formats` (`[2]`), supported `path_semantics` (`git`, `literal`, `unknown`), `git_object_formats` (`sha1`, `sha256`, `unknown`) and `projections` (`inventory`, `detail`, `bytes`, `agreement`).

For `cli index --patch P --out F` and direct `cli lookup --patch P`, `--paths git|literal|unknown` selects evidence preparation (format 2 and parser compatibility 2). Optional `--git-object-format sha1|sha256` requires `--paths`; omitting it records `unknown`. Omitting `--paths` keeps legacy format 1 behavior. Existing `--encoding` and provenance options (`--repository`, `--old-revision`, `--new-revision`, `--comparison-settings`) work unchanged, and provenance never drives path or object-format interpretation. Identical patch bytes prepared under different path semantics, Git object formats or decoding policies always produce distinct version 2 logical snapshot IDs, even when resolved path names coincide.

For saved format 2 files, pass `--evidence` to `cli info --evidence --file F` and `cli lookup --evidence --file F`. Passing format 2 to legacy commands without `--evidence`, passing format 1 with `--evidence`, supplying preparation flags (`--paths`, `--git-object-format`, `--encoding` or provenance) with `--file`, passing `--evidence` with `--patch`, or passing `--git-object-format` without `--paths` fails with an actionable error. Direct evidence `lookup --patch P --paths ...` accepts `--expect-id` (verified before emitting any output) and rejects `--verify-patch` because the direct patch is already the original input. Saved evidence `info` and `lookup` accept `--expect-id` and `--verify-patch` independently.

Verification boundaries are distinct:

- Historical saved reads without `--verify-patch` inspect metadata without reading the original patch and report `patch_verified: false`.
- Metadata-only `cli info --evidence --file F --verify-patch P` and `cli lookup --evidence --file F --verify-patch P` read and hash `P` once (including on resumed pages) to check the raw patch length and SHA-256 digest only. Their `patch_verified: true` does not prove fact derivation from `P`.
- Body-dependent `cli lookup --bytes` requires `--expect-id`, one or more positive `--section-id` values, and original patch bytes on every call (direct `--patch P --paths ...` with matching preparation settings, or saved `--evidence --file F --verify-patch P`). Saved `--bytes` reads verify the raw patch digest once on that single buffer, replay extraction using the recorded codec and framing without rerunning encoding detection, and reject any difference between stored and rederived facts before slicing.
- `--expect-id` is an independent constraint pinning the caller-known logical snapshot identity (binding raw digest, length, settings, provenance, ordered sections and gaps).
- Neither file checksums nor caller-supplied provenance authenticate data or verify repository revisions.

Each evidence section keeps `old` and `new` side evidence (`present`, `status`, authoritative `path`, `reason` and raw/decoded `labels`) separate from each other, plus exact half-open byte `span`, section `sha256`, `kind`, `change_kind`, modes, paired Git `old_label`/`new_label`, `coordinate_status`, `text_status`, `reason` and detail `edits`. Absent sides never match `--path`. Only proven resolved matches and directly selected `--section-id` values appear in `sections`. When any present side is `unresolved`, every requested `--path` is conservatively reported once in `uncertain_paths` (with `matched_sections`, `unresolved_sections` and `unresolved_sides`), even when proven matches coexist. `missing_paths` lists only requested paths with neither proven matches nor unresolved uncertainty.

Evidence responses keep three completeness concepts separate:

- `scope.extraction_complete` reports whether all sections are supported (`omissions == 0`) and all bytes are accounted for (`bytes_complete`). Recognized binary sections are not omissions; bounded unsupported sections (such as gitlinks, unconfirmed empty files or explicit UTF-8 undecodable hunk payloads) preserve available partial facts and appear in `omissions`.
- `scope.paths_complete` reports whether all present sides have resolved authoritative paths and all bytes are accounted for.
- `scope.bytes_complete` reports whether there are no `unassigned` blank spans outside sections (`excluded_gaps` for BOM, Git show preamble and Git mail signature are accounted excluded regions). `scope.complete` requires all three.
- `delivery_complete` reports pagination status only and becomes `true` on the final page (with `continuation: null`) even when `scope.complete` is `false`.

Evidence lookup pages matched records in patch order, then `missing_paths`, `uncertain_paths` and `missing_section_ids` in normalized request order, then `omissions` and classified `gaps` in original order. Version 2 continuation tokens bind operation, projection, response/evidence/parser contracts, snapshot ID, effective settings, normalized selection, expected-ID constraint, verification state, text mode, byte budget and position. Legacy version 1 tokens remain valid only on legacy queries.

### Bounded original section bytes and reassembly

`cli lookup --bytes` delivers only the exact original bytes of selected sections (`projection: "bytes"`), excluding unrequested bodies, BOMs, preambles, mail signatures and unassigned gaps. It rejects `--inventory`, `--path`, missing `--expect-id`, missing original bytes, legacy format 1 files and saved preparation overrides. Duplicate `--section-id` values are deduplicated in first-occurrence order; matched sections are emitted in patch order, followed by `missing_section_ids` in normalized request order, then `omissions` and `gaps` in original order. Bounded unsupported sections (such as gitlinks, unconfirmed empty files or explicit UTF-8 undecodable hunks) still deliver their exact original bytes along with their `kind`, `coordinate_status`, `text_status` and `reason`, and stay visible in `omissions` and `scope`.

Each entry in `sections` is a contiguous fragment carrying `id`, original patch byte `start`, complete section `total_bytes`, complete section `sha256`, `kind`, `coordinate_status`, `text_status`, `reason`, section-relative `byte_offset`, decoded `byte_length`, per-section finality (`section_final`) and standard Base64 (`bytes_base64`). Raw bytes are split before Base64 encoding so even a single long line or multibyte code unit can span pages within `--max-bytes` (which counts the complete UTF-8 response, including Base64 expansion, envelope, continuation token, `--text` indentation and final newline).

To reassemble sections safely across pages:

1. Retain the expected `snapshot_id` from discovery or indexing and pass `--expect-id` on every call.
2. Repeat every query constraint verbatim on each `--continuation` call: the exact source (`--patch` plus preparation settings, or `--evidence --file` plus `--verify-patch`), `--section-id` set, `--max-bytes` and `--text` mode. Reject any response whose `snapshot_id`, `patch_sha256`, `patch_verified` or per-section metadata (`start`, `total_bytes`, `sha256`) changes across pages.
3. Base64-decode each fragment's `bytes_base64` independently and verify that `len(decoded) == byte_length` and `byte_length > 0`.
4. For each section ID, require the first fragment to start at `byte_offset == 0` and each subsequent fragment to start at the exact cumulative decoded byte count (rejecting any offset gap, overlap or fragment after `section_final: true`).
5. Once `section_final` is `true`, verify that the concatenated byte length equals `total_bytes` and its SHA-256 matches `sha256`.
6. Keep three completion flags distinct: `section_final` marks the last byte of one section (more missing IDs, omissions or gaps may still follow on subsequent pages); `delivery_complete: true` (with `continuation: null`) marks the end of pagination for this query; `scope.extraction_complete` and `scope.complete` describe coverage of the whole patch and can remain `false` even after `delivery_complete` is `true`.

### Checking caller-supplied source sides

`cli lookup --check-sources` evaluates one distinct `--section-id` (`projection: "agreement"`) against complete source files or absence assertions supplied explicitly by the caller. Like `--bytes`, it requires `--expect-id` and original patch bytes on every call (either direct `--patch P --paths ...` with matching preparation settings, or saved `--evidence --file F --verify-patch P`, which replays extraction deterministically without rerunning encoding detection). Repeating the same positive `--section-id` normalizes to one selection. It rejects `--inventory`, `--path`, `--bytes`, `--continuation`, multiple distinct section IDs, unknown section IDs, wrong snapshot IDs and absent or altered patches before reading any supplied source.

Supply each side independently with mutually exclusive `--old-file PATH` / `--old-absent` and `--new-file PATH` / `--new-absent`. Source options are rejected outside `--check-sources`. Diffchunk never derives a filesystem path from patch labels, fetches repository objects or discloses source text in responses or saved metadata. Each supplied side is reported under `sides.old` and `sides.new` with `status` (`present`, `absent` or `unavailable`), raw `byte_length`, `sha256` (for read regular files, including zero-byte files) and `reason` (`not_supplied`, `invalid_source_path`, `source_not_found`, `source_not_regular_file` or `source_unreadable` when unavailable).

The response is one atomic UTF-8 JSON object bounded by `--max-bytes` (including `--text` indentation and the trailing newline); an insufficient budget fails on stderr with no partial verdict. A completed check that finds a mismatch or insufficient evidence returns exit status `0` with structured findings rather than an operational error. Two independent verdicts are reported with no aggregate verification boolean, while `patch_verified` stays limited to the patch bytes:

- `transformation` (`agreement`, `mismatch` or `insufficient_evidence` with `reason`): checks declared side presence first, so an explicit presence contradiction (`old_side_unexpectedly_present`, `old_side_unexpectedly_absent`, `new_side_unexpectedly_present`, `new_side_unexpectedly_absent` or `side_presence_mismatch`) always reports `mismatch` even when the other side or text evidence is unavailable. For eligible sections with both sides established, it checks exact LF-split source bytes (preserving CR, CRLF and missing final newlines without normalization or offset search) across unchanged prefixes, intervening spans, hunks and tails; requires complete coverage on additions and deletions; requires zero bytes on bodyless known-empty changes; and requires byte-for-byte equality on pure rename, copy or mode changes. Mismatch reasons include `hunk_out_of_bounds`, `unchanged_region_mismatch`, `hunk_content_mismatch`, `no_newline_not_at_eof`, `trailing_content_mismatch`, `expected_empty_old_file`, `expected_empty_new_file` and `unchanged_content_mismatch`. Unproven or unsupported inputs yield `insufficient_evidence` (such as `binary`, `unsupported_gitlink`, `unconfirmed_empty_file`, `undecodable_hunk_payload`, `unproven_source_encoding`, `uncertain_patch_framing`, `missing_body_lf`, `missing_edit_evidence`, `source_sides_unavailable`, `old_side_unavailable` or `new_side_unavailable`). A resolved pathname is not required when side presence and bytes are independently established.
- `git_blobs.old` and `git_blobs.new` (`match`, `mismatch` or `unavailable` with `algorithm`, `expected`, `actual` and `reason`): independently hash each supplied present side as a standard Git blob (`"blob <byte-length>\0" + raw_bytes`) using SHA-1 (requires declared `--git-object-format sha1`) or SHA-256 (64-digit label compatible with declared format). Missing, ambiguous, absent-sentinel, abbreviated, non-blob (such as `160000` gitlinks), malformed or platform-unsupported digests report `unavailable` with a concrete reason without suppressing the other side or the transformation verdict. Individual blob findings are preserved even when text verification is unavailable or contradictory, and transformation agreement is preserved alongside blob mismatches (for example when identical unrelated bytes change on both sides).

Git blob checks hash the exact raw bytes supplied by the caller. In repositories using Git clean/smudge filters, CRLF conversion (`autocrlf` / `text`), or `ident` expansion, working-tree bytes can differ from the filtered blob stored in Git's object database; supply the exact blob bytes (for example via `git cat-file blob`) when comparing against Git index labels. Diffchunk does not verify revision provenance, filesystem modes, clean/smudge filter configuration, or whole-tree coverage; the caller remains responsible for trusted source acquisition and any conclusion about commits or trees.

Saved format 2 files use the same canonical UTF-8 JSON, integrity checksum, no-replacement hard-link publication and `info --evidence --file` recovery model as format 1. They contain only validated metadata and caller provenance, never patch bodies, source text or filesystem locations, and can be relocated freely after preparation. After the original patch is moved or deleted, historical metadata inspection (`info --evidence --file` and metadata `lookup --evidence --file` without `--verify-patch`) still succeeds with `patch_verified: false`, while body-dependent `--bytes` and `--check-sources` fail because they require verified original patch bytes on every call.

Capability discovery and limits:

- **Older installations**: Older readers (such as Diffchunk 1.1.0) reject `cli info --evidence` with usage exit status `2` and reject saved format 2 files passed to `cli info --file` or `cli lookup --file` with exit status `1` without modifying the file. Always check `cli info --evidence` (requiring `response_version: 1`, `parser_compatibility: 2`, format `2` in `readable_formats`/`writable_formats`, and the needed `projections`) before invoking evidence commands, and stop or fall back to legacy format 1 when unsupported.
- **No silent migration**: Diffchunk never rewrites or migrates saved comparisons across formats or interpretations. Keep the original patch to prepare a fresh comparison when switching formats, path semantics, or Git object formats, and manage file retention and removal in the calling workflow.
- **Caller responsibilities**: Diffchunk operates strictly on the patch bytes and explicit source files supplied to each command. It does not discover filesystem paths from patch labels, access repositories, verify Git revision provenance, account for Git clean/smudge or CRLF filters, authenticate checksums or snapshot IDs, or prove whole-tree coverage. The caller owns trusted input selection, revision provenance, and any conclusions about commits or trees.
