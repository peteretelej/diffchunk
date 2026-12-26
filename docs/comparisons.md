# Save and reopen a comparison

Save a comparison when several processes need the same changed line numbers, section byte spans or repeatable source checks.
The saved format 2 file contains paths, byte spans, edit ranges and metadata. Keep the patch separately if you need diff text, original section bytes (`--bytes`), strictly decoded section text (`--section-text`) or source-side verification (`--check-sources`).

For a single query, [look up changed lines directly](cli.md#find-changed-lines).
For full details on path semantics, Git object formats, `--bytes`, `--section-text` and `--check-sources`, see [Lookup reference](reference/lookup.md).

## Save the comparison

Start with the [CLI installation](cli.md#start-with-the-changed-files).
Run the following in a POSIX shell in your repository. Use a private directory and fresh filenames.
Git overwrites an existing patch. diffchunk refuses to overwrite a saved comparison.

```sh
# Pin both revisions and save the comparison only if Git succeeds
new=$(git rev-parse HEAD) &&
old=$(git merge-base main "$new") &&
git diff --full-index --no-ext-diff --no-textconv --find-renames \
  --output=changes.diff "$old" "$new" &&
diffchunk-mcp cli index --patch changes.diff --out comparison.json \
  --paths git --git-object-format sha1 \
  --repository example/project --old-revision "$old" --new-revision "$new"
```

Pass `--paths git` for standard `git diff` output (omitting `--paths` defaults to `unknown`, keeping ambiguous `a/`/`b/` labels unresolved). Pass `--git-object-format sha1` (or `sha256` for SHA-256 repositories) when you want full Git object-ID classification.
Replace `example/project` with your repository name. If you already have a patch, you can index it directly and leave out any repository or revision you can't establish.

```sh
# Use this instead of the Git example for an existing Git patch
diffchunk-mcp cli index --patch changes.diff --out comparison.json --paths git
```

Keep the JSON receipt. Give each reader the file and the receipt's `result.snapshot_id`.
After the writer exits, you can move the file and inspect or query its metadata without the patch, a checkout or a running server.

## Inspect a saved comparison

Replace `SNAPSHOT_ID` with the value from the receipt.

```sh
# Check the saved identity and compare the patch bytes with the saved digest
diffchunk-mcp cli info --file comparison.json --expect-id SNAPSHOT_ID --verify-patch changes.diff
```

- `--expect-id` checks that you opened the intended comparison.
- `--verify-patch` reads and hashes the supplied patch on this invocation. Without it, `patch_verified` is false, even if an earlier check succeeded.

Both options work with `info --file` and `lookup --file`.
Neither proves which repository or commits produced the patch.

## Read the edits, bytes and source agreement

```sh
# Find section IDs, spans and paths in the saved file
diffchunk-mcp cli lookup --file comparison.json --expect-id SNAPSHOT_ID --inventory

# Query both names of a renamed file in a single call
diffchunk-mcp cli lookup --file comparison.json --expect-id SNAPSHOT_ID \
  --path old.py --path new.py

# Deliver bounded original bytes for section 1 (requires --expect-id and --verify-patch)
diffchunk-mcp cli lookup --bytes --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1

# Strictly decode hunk text for section 1 (add --content-encoding for non-UTF-8 sections)
diffchunk-mcp cli lookup --section-text --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1

# Check section 1 against explicit source files (requires --expect-id and --verify-patch)
diffchunk-mcp cli lookup --check-sources --file comparison.json --expect-id SNAPSHOT_ID \
  --verify-patch changes.diff --section-id 1 --old-file old.py --new-file new.py
```

Check [coverage and pagination](reference/lookup.md#coverage) before relying on the results.
A rename that matches both paths appears once.

For a replacement at line 11, read line 11 from each side's own path and revision.
For a deletion, the new range is null.

```sh
# In the original repository, use the commit IDs captured above
git show "$old:old.py"
git show "$new:new.py"
```

## Keep or remove the files

A reader validates the saved file on each call. It only reads the original patch if you request verification, `--bytes`, `--section-text` or `--check-sources`.
Keep both files private. Names and repository details can be sensitive.

You control where the files live and when to delete them. An upgrade or uninstall leaves them in place.
Saved format 1 files and stale format 2 files written with `parser_compatibility: 2` are not accepted; opening one fails without modifying the file, and you must regenerate a format 2 (`parser_compatibility: 3`) file from the original patch with `diffchunk-mcp cli index`.
If a reader [can't open a saved file](troubleshooting.md#saved-comparison-errors), you may need the patch to create a new one.
