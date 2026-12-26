# MCP tools and configuration

Start with the [MCP client configuration](../README.md#quick-start).
Your assistant needs access to Git to create a patch, or you can give it an existing diff.
Use an absolute path on the machine running the server, such as `/tmp/changes.diff` or `C:\work\changes.diff`.
The server also expands `~` to your home directory.

## Review a diff

Chunk and file tools load the diff on first use. Call `load_diff` first only if you want to change the defaults.

| To do this | Use |
| --- | --- |
| List files, line counts and estimated tokens per chunk | `list_chunks` |
| Find chunks containing files such as `*.py` | `find_chunks_for_files` |
| Read one numbered chunk | `get_chunk` |
| Read a file's complete diff, even across chunks | `get_file_diff` |
| Read several files or patterns at once | `get_file_diffs` |
| List original sections or decode one section by ID | `lookup_patch` |
| Change filters, context or chunk sizes | `load_diff` |
| Release the memory used by a diff | `unload_diff` |

For example, your assistant can make these MCP calls to look for changes in a directory.

```python
# Check file_details for paths and added and removed line counts
list_chunks("/tmp/changes.diff")

# Find the chunks that contain changes under src/
find_chunks_for_files("/tmp/changes.diff", "src/*")

# If chunk 1 matches, show both sides of its changes with new-file line numbers
get_chunk("/tmp/changes.diff", 1, format="annotated")
```

Chunk and file previews count Git lines by line feeds. They display CRLF as LF and preserve lone carriage returns within a line. The list drops paired `a/` and `b/` prefixes and keeps other labels such as `old/app.py` and `new/app.py` intact. Copy the listed spelling, including any trailing spaces or quoted byte escapes such as `b'fil\xe9.txt'`. These are navigation labels. Use exact lookup when path identity matters.

## Read exact section text

Previews use UTF-8 by default and honor a patch byte order mark. A marker such as `[undecodable UTF-8: 81]` shows bytes the preview could not decode. Use `lookup_patch` to choose an encoding for a section or read the exact Git line numbers on both sides. This tool reads the unfiltered patch independently of loaded chunks.

```python
# First read result.snapshot_id and the section IDs in result.sections
lookup_patch("/tmp/changes.diff")

# Use the returned ID and the known source encoding for each side
lookup_patch(
    "/tmp/changes.diff",
    section_id=2,
    expect_id=snapshot_id,
    old_encoding="cp1252",
    new_encoding="utf-8",
)
```

Use `content_encoding` for a single codec or supply both side encodings. Leave them out for the preparation default. Check each line's `status` and `reason`. A successful decode does not establish the intended encoding.

Each response uses the [CLI lookup envelope and line fields](reference/lookup.md#decoded-section-text). The default `max_bytes` is 20000. While `result.delivery_complete` is false, repeat the call with `result.continuation` as `continuation`, keeping the other arguments unchanged. If a whole item cannot fit, increase the limit and restart.

Keep `paths="unknown"` unless you know the convention. Choose `"git"` for conventional prefixes or `"literal"` for exact labels. Whole-patch `encoding` defaults to `"auto"` and `git_object_format` to `"unknown"`. Repeat any preparation settings for text calls. For saved comparisons, original bytes or source agreement, use [the CLI](reference/lookup.md).

## Read whole files

```python
# A path or pattern must match one file in the filtered list
get_file_diff("/tmp/changes.diff", "src/main.py")

# A batch can match several files per pattern
get_file_diffs("/tmp/changes.diff", ["src/*.py", "tests/*"], max_bytes=20000)
```

File searches ignore case. A batch searches the original patch if at least one chunk remains, so it can include files outside the filtered list.
Check `not_found` for unmatched names and `omitted` for whole files that didn't fit.

## Filter changes

By default, diffchunk skips generated files and trivial changes, keeps all context and splits chunks at 1000 lines or around 12000 bytes.

```python
# Keep two lines around each change in Python and JavaScript files outside tests/
load_diff(
    "/tmp/changes.diff",
    include_patterns="*.py,*.js",
    exclude_patterns="tests/*",
    context_lines=2,
)
```

Separate patterns with commas. Spaces are part of each pattern, including spaces next to a comma. Empty entries are ignored.

Use `context_lines=0` to keep only changes. Set `skip_generated=False` to include lock files or `skip_trivial=False` to include changes such as a rename without edits.

`get_chunk` uses `raw` by default. Choose `annotated` for both sides with new-file line numbers or `compact` for context and additions only.
Use `include_context=False` to omit the chunk heading.
For exact line ranges on both sides, [look up the edits in the original patch](cli.md#find-changed-lines).

## Manage memory

Read the `diffchunk://current` resource to see loaded diffs.
The server checks the file contents on every read and reuses chunks for unchanged files.
Loaded chunks stay in memory until you unload the path or stop the server.

```python
# Free all cached versions of this diff
unload_diff("/tmp/changes.diff")
```

Unloading an unknown path returns `unloaded: false`. The next read loads the file again.

## Faster startup

If your client starts slowly with `uvx`, install diffchunk once.

```sh
# Install with uv
uv tool install diffchunk

# Or use pip
pip install diffchunk
```

Make sure your client can find `diffchunk-mcp` on its `PATH`. Replace the `uvx` entry with this configuration.

```json
{
  "mcpServers": {
    "diffchunk": {
      "command": "diffchunk-mcp"
    }
  }
}
```

See [tool parameters and results](design.md#tools), [compatibility guarantees](design.md#stability-contract) and [troubleshooting](troubleshooting.md).
