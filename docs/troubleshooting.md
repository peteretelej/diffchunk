# Troubleshooting

## No changes

First check that your patch contains the changes you expected.
Chunk and file navigation looks for Git sections starting with `diff --git `.
Copy a label from the chunk list. For example, a header with `old/x` and `new/x` keeps both labels.
For a plain unified diff or an ambiguous Git label, use [lookup](reference/lookup.md) or [lookup_patch](mcp.md#read-exact-section-text) and select the section by ID.

Generated files and sections without nonblank edits may all be filtered out.
Try again with the filters disabled.

```sh
# Include lock files, whitespace changes and renames without edits
diffchunk-mcp cli list --patch changes.diff --no-skip-generated --no-skip-trivial --text
```

For MCP, set `skip_generated=False` and `skip_trivial=False` on `load_diff`.
An empty list includes `empty: true` and a `reason`. Single chunk and file reads fail on an empty list.
See [empty results](design.md#empty-results) for the response from each tool.

## File not found

- For the MCP server, pass an absolute path to the patch. Check that the server can read it.
- For the CLI, check the working directory if you used a relative path.
- For a file *inside* the patch, copy the name from the chunk list or inventory. Exact lookup treats case and wildcard characters literally. For standard Git patches (`a/` and `b/` prefixes), pass `--paths git` to `cli lookup` or `cli index` so `--path` matches resolved repository names.

## Incomplete output

| Symptom | What to do |
| --- | --- |
| A chunk ends with `[TRUNCATED]` | Reduce `max_chunk_lines` or `max_chunk_bytes` and list chunks again. Use `compact` only if you can skip deletions |
| A batch reports `truncated: true` | Request paths in `omitted` separately or raise the batch byte limit |
| A lookup reports `delivery_complete: false` | [Continue the same query](reference/lookup.md#pagination) |
| The next edit won't fit on a page | Raise `--max-bytes` and start again without a continuation |
| A continuation is invalid | Restore the original query options and patch bytes, or restart the lookup |

## Unconfirmed empty files

A header without a body can mean an empty file, an incomplete patch or an omitted deletion.
For an addition or deletion, diffchunk needs full Git object IDs to confirm that the file was empty.
For SHA-1 repositories (40-digit object IDs), also pass `--git-object-format sha1` to `cli index` or `cli lookup --patch` (SHA-256 64-digit IDs classify automatically).
Otherwise the section stays in the inventory with reason `unconfirmed_empty_file`.

Regenerate the patch with full IDs and declare the Git object format on SHA-1 repositories. Avoid `-D` (`--irreversible-delete`), which drops deletion bodies.

```sh
# Write a fresh patch with complete object IDs and index it for a SHA-1 repository
git diff --full-index --output=complete.diff main...HEAD
diffchunk-mcp cli index --patch complete.diff --out comparison.json --paths git --git-object-format sha1
```

## Lookup rejects a patch

Lookup checks section boundaries, file names and line counts before reporting coordinates.
Regenerate a malformed or incomplete patch. In default `auto` mode, exact comparisons detect UTF-32/UTF-16 BOMs or parse raw Git patches byte-first in `utf-8` mode, accepting mixed-encoding non-UTF-8 hunk bodies and `@@` trailers (marking affected sections `text_decodability: "undecodable"`). Pass `--encoding` with one of the curated stateless codecs listed by `diffchunk-mcp cli info` (35 ASCII-superset codecs plus whole-patch UTF-16/UTF-32 transports) when opening a uniform non-UTF-8 patch without a BOM. To read non-UTF-8 sections in a mixed-encoding patch without re-encoding the whole file, use `cli lookup --section-text` with `--content-encoding` (or paired `--old-encoding` and `--new-encoding`).

## Saved comparison errors

- **Output exists.** Choose a new path in an existing directory. The filesystem must support hard links. Even a dangling symbolic link prevents replacement.
- **Missing receipt.** If the writer stopped after creating the file, inspect it before retrying. A crash can also leave a temporary `.diffchunk-` file.
- **Wrong identity or changed bytes.** Check the saved ID and original patch. Create a new comparison if the patch, settings or repository details changed.
- **Incompatible or damaged file.** Check [format and parser support](reference/cli.md#capabilities). Use a compatible reader or rebuild from the original patch. diffchunk never rebuilds automatically.

```sh
# Inspect the saved ID, version, settings and counts
diffchunk-mcp cli info --file comparison.json
```
