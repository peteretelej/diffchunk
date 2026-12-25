# MCP tools and configuration

Start with the [MCP client configuration](../README.md#quick-start).
Your assistant needs access to Git to create a patch, or you can give it an existing diff.
Use an absolute path on the machine running the server, such as `/tmp/changes.diff` or `C:\work\changes.diff`.
The server also expands `~` to your home directory.

## Review a diff

The read tools load the diff on first use. Call `load_diff` first only if you want to change the defaults.

| To do this | Use |
| --- | --- |
| List files, line counts and estimated tokens per chunk | `list_chunks` |
| Find chunks containing files such as `*.py` | `find_chunks_for_files` |
| Read one numbered chunk | `get_chunk` |
| Read a file's complete diff, even across chunks | `get_file_diff` |
| Read several files or patterns at once | `get_file_diffs` |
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
