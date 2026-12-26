# Contributing to diffchunk

## Setup

Use Python 3.11 or newer. The repository pins 3.11 to test the minimum supported version.

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh  # Linux/macOS
# OR: powershell -c "irm https://astral.sh/uv/install.ps1 | iex"  # Windows

# Clone and setup
git clone https://github.com/peteretelej/diffchunk.git
cd diffchunk
uv sync

# Verify setup
uv run pytest
```

## Development

### Code Quality

```bash
# Run tests
uv run pytest

# Format and lint
uv run ruff check
uv run ruff format

# Type check
uv run mypy src/

# Setup pre-push hook
cp scripts/pre-push .git/hooks/pre-push
chmod +x .git/hooks/pre-push
```

### Testing

```bash
# All tests
uv run pytest

# Specific suites
uv run pytest tests/test_integration.py -v
uv run pytest tests/test_mcp_components.py -v

# MCP server
uv run python -m src.main
```

### Installed-wheel checks

From the repository root, use [Smokepod 1.4.0](https://github.com/peteretelej/smokepod/releases/tag/v1.4.0) for your platform. Pass the executable path, including the `.exe` suffix on Windows.

```sh
uv run --locked --python 3.11 python -I smoke/run.py --smokepod /path/to/smokepod
```

The runner builds a wheel, installs it with locked runtime dependencies in a temporary environment, and exercises the installed `diffchunk-mcp` outside the checkout. The Smokepod suite covers the seven session tools. The companion client (`smoke/contract.py`) checks initialization, discovery of all eight tools, Git record boundaries, mixed-encoding `lookup_patch` calls, and the `diffchunk://current` resource before loading a diff, after loading it, and after unloading it. It also prints the installed launcher path and observed public capabilities, checks unified CLI capabilities (`cli info`, including `parser_compatibility` 3, `projections`, `encodings`, and `content_encodings`), live navigation, format 2 indexing and relocation, default `unknown` and `literal`/`git` path semantics, bounded `--bytes` pagination and reassembly, bounded `--section-text` pagination and continuation binding, mixed-encoding (UTF-8, Windows-1252, Shift-JIS) direct/saved/`--bytes`/`--check-sources`/`--section-text` workflows, `--check-sources` agreement with full Git blob IDs and a same-size stale control, changed-patch and wrong-snapshot rejection, post-removal concurrent metadata reads and bounds, and clean non-mutating rejection of both stale `parser_compatibility: 2` and format 1 saved files.

On pull requests, CI runs the reviewed checks from the base revision against the candidate wheel. When the checks change, CI also runs the proposed checks. Keep the published-wheel verification procedure below separate from local candidate wheel checks.

### MCP Integration Testing

```json
// Add to ~/.config/claude-desktop/claude_desktop_config.json
{
  "mcpServers": {
    "diffchunk-dev": {
      "command": "uv",
      "args": ["run", "python", "-m", "src.main"],
      "cwd": "/absolute/path/to/diffchunk"
    }
  }
}
```

## Releases

### Process

```bash
# 1. Update version in pyproject.toml
# 2. Commit and tag
git add .
git commit -m "Prepare release v0.1.1"
git tag v0.1.1
git push origin main v0.1.1
```

GitHub Actions automatically builds and publishes to PyPI.

### Verify the published wheel

After a release, verify the actual artifact before recording that an installation supports reusable comparisons. A successful local wheel check or matching package version alone does not establish which published artifact was installed.

1. From the [PyPI release JSON API](https://docs.pypi.org/api/json/), obtain the `urls` entry for the exact released wheel file (endpoint `https://pypi.org/pypi/diffchunk/<version>/json`). Record its `filename`, download URL and `digests.sha256`. Download that exact file in a private temporary directory, and compare its SHA-256 to the recorded digest before installing (for example `sha256sum WHEEL` on Linux, `shasum -a 256 WHEEL` on macOS or `Get-FileHash -Algorithm SHA256 -LiteralPath WHEEL` on Windows). Reject any mismatch.
2. Create a fresh isolated environment with the intended interpreter and install the verified local wheel file by absolute path in that environment, using `uv venv --python 3.11 /absolute/path/venv` and `uv pip install --python /absolute/path/venv/bin/python /absolute/path/WHEEL` (on Windows, the interpreter is `venv\Scripts\python.exe`). Record the platform, interpreter version and path, installed distribution version, wheel filename and SHA-256, and full launcher path (`venv/bin/diffchunk-mcp` or `venv\Scripts\diffchunk-mcp.exe`).
3. From outside the checkout, invoke that launcher for `cli info` with stdin closed, captured output and a bounded wait. Record the discovery response and require package version matching the tested release, response version 1, the required operations, readable and writable format 2, parser compatibility 3, path semantics, Git object formats, projections (including `text`), `encodings` and `content_encodings`. A fallback to server startup, timeout, malformed response, missing command or incompatible version fails verification.
4. Replay the installed consumer and server companion from the intended source revision using that environment's interpreter. The companion creates its own isolated working directories, closes stdin for CLI calls and limits waits. For example, using absolute paths from a directory outside the checkout:

   ```sh
   /absolute/path/venv/bin/python -I /absolute/path/diffchunk/smoke/contract.py /absolute/path/venv/bin/diffchunk-mcp
   ```

   On Windows use the two corresponding `Scripts` executables. Impose an outer timeout of 90 seconds, as the local runner does. The companion checks live navigation, format 2 indexing, receipt and digest verification, relocation after writer exit with the patch gone, concurrent fresh readers, bounded `--bytes` reassembly, bounded `--section-text` pagination, mixed-encoding (UTF-8, Windows-1252, Shift-JIS) workflows, `--check-sources` agreement and stale controls, wrong identities, and non-mutating rejection of stale `parser_compatibility: 2` and format 1 saved files. Require successful exit and record the outcome along with the discovered capabilities. Only the checks against this verified installed wheel establish its observed compatibility.

### Checklist

- [ ] Tests pass
- [ ] Version updated in `pyproject.toml`
- [ ] Documentation updated

## Maintenance

### Dependencies

Dependabot skips major version updates for uv dependencies. Check for fixes that require a major upgrade when reviewing dependencies.

```bash
# Monthly updates
uv tree --outdated
uv add package@latest

# Security updates (immediate)
uv add vulnerable-package@latest
uv run pytest
```

### Performance Monitoring

- Test execution: <30 seconds
- Large diff processing: <10 seconds for 100k+ lines
- Memory usage: reasonable for large diffs

### CI/CD

**Workflows:**
- `ci.yml` - Tests on PRs and main
- `release.yml` - Publishes on version tags
- `security.yml` - Weekly security scans

**Required Secrets:**
- `CODECOV_TOKEN` - Code coverage
- `PYPI_API_TOKEN` - PyPI publishing

## Project Structure

```
src/
├── main.py           # CLI entry point
├── server.py         # MCP server
├── tools.py          # MCP tools
├── models.py         # Data models
├── parser.py         # Diff parsing
└── chunker.py        # Chunking logic

tests/
├── test_data/        # Real diff files
├── test_integration.py
└── test_mcp_components.py
```

## Contributing Workflow

1. Fork repository
2. Create feature branch: `git checkout -b feature-name`
3. Make changes and test: `uv run pytest`
4. Check quality: `uv run ruff check && uv run ruff format`
5. Submit pull request

## Troubleshooting

**Common Issues:**
- Use `uv run` for all commands
- Verify absolute file paths exist
- Check file permissions for diff files

**Path Issues:**
```bash
# Check file exists
ls -la /path/to/file.diff

# Use absolute paths
list_chunks("/absolute/path.diff")  # ✓
list_chunks("./relative.diff")      # ✗
```
