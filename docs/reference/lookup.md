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
