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
diffchunk-mcp cli info --evidence
diffchunk-mcp cli index --patch changes.diff --out evidence.json --paths git --git-object-format sha1
diffchunk-mcp cli info --evidence --file evidence.json
diffchunk-mcp cli lookup --patch changes.diff --paths git --inventory
diffchunk-mcp cli lookup --evidence --file evidence.json --expect-id SNAPSHOT_ID --verify-patch changes.diff --path new.py
```

`cli info --evidence` reports `evidence_version` (currently `1`), `parser_compatibility` (`2`), `readable_formats` (`[2]`), `writable_formats` (`[2]`), supported `path_semantics` (`git`, `literal`, `unknown`), `git_object_formats` (`sha1`, `sha256`, `unknown`) and `projections` (`inventory`, `detail`).

For `cli index --patch P --out F` and direct `cli lookup --patch P`, `--paths git|literal|unknown` selects evidence preparation (format 2 and parser compatibility 2). Optional `--git-object-format sha1|sha256` requires `--paths`; omitting it records `unknown`. Omitting `--paths` keeps legacy format 1 behavior. Existing `--encoding` and provenance options (`--repository`, `--old-revision`, `--new-revision`, `--comparison-settings`) work unchanged, and provenance never drives path or object-format interpretation. Identical patch bytes prepared under different path semantics, Git object formats or decoding policies always produce distinct version 2 logical snapshot IDs, even when resolved path names coincide.

For saved format 2 files, pass `--evidence` to `cli info --evidence --file F` and `cli lookup --evidence --file F`. Passing format 2 to legacy commands without `--evidence`, passing format 1 with `--evidence`, supplying preparation flags (`--paths`, `--git-object-format`, `--encoding` or provenance) with `--file`, passing `--evidence` with `--patch`, or passing `--git-object-format` without `--paths` fails with an actionable error. Direct evidence `lookup --patch P --paths ...` accepts `--expect-id` (verified before emitting any output) and rejects `--verify-patch` because the direct patch is already the original input. Saved evidence `info` and `lookup` accept `--expect-id` and `--verify-patch` independently.

Verification boundaries are distinct:

- Historical saved reads without `--verify-patch` inspect metadata without reading the original patch and report `patch_verified: false`.
- Metadata-only `cli info --evidence --file F --verify-patch P` and `cli lookup --evidence --file F --verify-patch P` read and hash `P` once (including on resumed pages) to check the raw patch length and SHA-256 digest only. Their `patch_verified: true` does not prove fact derivation from `P`.
- `--expect-id` is an independent constraint pinning the caller-known logical snapshot identity (binding raw digest, length, settings, provenance, ordered sections and gaps).
- Neither file checksums nor caller-supplied provenance authenticate data or verify repository revisions.

Each evidence section keeps `old` and `new` side evidence (`present`, `status`, authoritative `path`, `reason` and raw/decoded `labels`) separate from each other, plus exact half-open byte `span`, section `sha256`, `kind`, `change_kind`, modes, paired Git `old_label`/`new_label`, `coordinate_status`, `text_status`, `reason` and detail `edits`. Absent sides never match `--path`. Only proven resolved matches and directly selected `--section-id` values appear in `sections`. When any present side is `unresolved`, every requested `--path` is conservatively reported once in `uncertain_paths` (with `matched_sections`, `unresolved_sections` and `unresolved_sides`), even when proven matches coexist. `missing_paths` lists only requested paths with neither proven matches nor unresolved uncertainty.

Evidence responses keep three completeness concepts separate:

- `scope.extraction_complete` reports whether all sections are supported (`omissions == 0`) and all bytes are accounted for (`bytes_complete`). Recognized binary sections are not omissions; bounded unsupported sections (such as gitlinks, unconfirmed empty files or explicit UTF-8 undecodable hunk payloads) preserve available partial facts and appear in `omissions`.
- `scope.paths_complete` reports whether all present sides have resolved authoritative paths and all bytes are accounted for.
- `scope.bytes_complete` reports whether there are no `unassigned` blank spans outside sections (`excluded_gaps` for BOM, Git show preamble and Git mail signature are accounted excluded regions). `scope.complete` requires all three.
- `delivery_complete` reports pagination status only and becomes `true` on the final page (with `continuation: null`) even when `scope.complete` is `false`.

Evidence lookup pages matched records in patch order, then `missing_paths`, `uncertain_paths` and `missing_section_ids` in normalized request order, then `omissions` and classified `gaps` in original order. Version 2 continuation tokens bind operation, projection, response/evidence/parser contracts, snapshot ID, effective settings, normalized selection, expected-ID constraint, verification state, text mode, byte budget and position. Legacy version 1 tokens remain valid only on legacy queries.

Saved format 2 files use the same canonical UTF-8 JSON, integrity checksum, no-replacement hard-link publication and `info --evidence --file` recovery model as format 1. They contain only validated metadata and caller provenance, never patch bodies, source text or filesystem locations, and can be relocated freely after preparation. Older readers (such as Diffchunk 1.1.0) lack `--evidence` and `--paths` and reject format 2 files. Diffchunk never rewrites or silently migrates saved comparisons; keep the original patch to prepare a fresh comparison when switching formats or interpretations, and manage file retention and removal in the calling workflow.
