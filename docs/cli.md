# Review a diff from the command line

Use `diffchunk-mcp cli` to read a local patch without an MCP client.
Each command prints one result and exits. Running `diffchunk-mcp` on its own starts the server.

## Start with the changed files

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use Python 3.11 or newer.
In a feature branch, choose an unused filename for the patch.

```sh
# Install the command once
uv tool install diffchunk

# Save the changes since your branch split from main
git diff --full-index --output=changes.diff main...HEAD

# List the files in each chunk and the lines added and removed
diffchunk-mcp cli list --patch changes.diff --text
```

Already have a Git patch? Pass its path to `--patch`.
Use `--text` for readable output or leave it off for compact JSON.

Previews split Git lines at LF, display CRLF as LF and keep embedded carriage returns. They use UTF-8 unless a patch byte order mark selects a different encoding. If you see `[undecodable UTF-8: ...]`, use [section text](reference/lookup.md#decoded-section-text) with the known source encoding. For literal labels such as `new/src/main.py`, keep the prefix shown in the list. Copy trailing spaces and quoted byte escapes exactly when selecting a file.

## Read a file

Pick a path from the list. Use the name as it appears in the patch, even if you run the command outside the repository.

```sh
# Read the full diff for one file, including changes split across chunks
diffchunk-mcp cli file --patch changes.diff --path src/main.py --text

# Read several files at once. Quote patterns so your shell leaves them intact
diffchunk-mcp cli files --patch changes.diff --path '*.py' --path README.md --text
```

Check `result.omitted` for files that didn't fit. Request them in a smaller batch
or raise `--max-bytes` if a single file exceeds the limit.

## Read a chunk

```sh
# Find the chunk numbers for Python files
diffchunk-mcp cli find --patch changes.diff --pattern '*.py'

# If the result includes 1, read that chunk with line numbers
diffchunk-mcp cli chunk --patch changes.diff --number 1 --format annotated --text
```

Chunk numbers depend on the patch and filters. If you change either, run the search again.
Repeat the same options when you read a chunk.

```sh
# Keep two lines of context around each change
diffchunk-mcp cli list --patch changes.diff --context-lines 2 --text
diffchunk-mcp cli chunk --patch changes.diff --context-lines 2 --number 1 --text
```

## Find changed lines

Use `lookup` for the exact line ranges on each side of a change.
It reads the original patch, including sections the chunk filters skipped.

```sh
# List original sections, then get the edits for the first section
diffchunk-mcp cli lookup --patch changes.diff --paths git --inventory --text
diffchunk-mcp cli lookup --patch changes.diff --paths git --section-id 1 --text
```

- [Save a comparison](comparisons.md) to look up lines later without the patch.
- [CLI reference](reference/cli.md) covers commands, filters, limits and exit codes.
- [Lookup reference](reference/lookup.md) explains line ranges, missing paths and pagination.
- [Troubleshooting](troubleshooting.md) covers empty and incomplete results.
