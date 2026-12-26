"""MCP tools implementation for diffchunk."""

import fnmatch
import hashlib
import json
import logging
import os
import shutil
import stat
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, NamedTuple

from .chunker import DEFAULT_MAX_CHUNK_BYTES, DiffChunker, EmptyDiffError
from .formatter import format_chunk
from .models import DiffSession, FormatMode, byte_size

logger = logging.getLogger("diffchunk")

DEFAULT_MAX_OUTPUT_BYTES = 19_000
_MAX_INDEX_BYTES = 16 * 1024 * 1024
# Recognize caller paths without choosing a directory for temporary files.
_GIT_BASH_TMP_PREFIX = "/tmp/"  # nosec B108
_FileIndex = dict[str, list[str]]


class _FileKey(NamedTuple):
    path: str
    digest: bytes


@dataclass(frozen=True)
class _LoadOptions:
    max_chunk_bytes: int
    max_chunk_lines: int = 1000
    skip_trivial: bool = True
    skip_generated: bool = True
    include_patterns: str | None = None
    exclude_patterns: str | None = None
    context_lines: int | None = None


def _index_fits(index: _FileIndex) -> bool:
    # Counting both sides of a rename overestimates retention safely.
    size = sys.getsizeof(index, _MAX_INDEX_BYTES + 1)
    if size > _MAX_INDEX_BYTES:
        return False
    for name, parts in index.items():
        size += sys.getsizeof(name) + sys.getsizeof(parts)
        size += sum(map(sys.getsizeof, parts))
        if size > _MAX_INDEX_BYTES:
            return False
    return True


def _resolve_max_chunk_bytes(explicit: int | None) -> int:
    """Resolve the per-chunk byte budget: param > env var > default."""
    if explicit is not None:
        if not isinstance(explicit, int) or explicit <= 0:
            raise ValueError("max_chunk_bytes must be a positive integer")
        return explicit
    env_value = os.environ.get("DIFFCHUNK_MAX_CHUNK_BYTES")
    if env_value:
        try:
            value = int(env_value)
        except ValueError:
            raise ValueError(
                f"DIFFCHUNK_MAX_CHUNK_BYTES must be a positive integer, got: {env_value}"
            )
        if value <= 0:
            raise ValueError("DIFFCHUNK_MAX_CHUNK_BYTES must be a positive integer")
        return value
    return DEFAULT_MAX_CHUNK_BYTES


def resolve_load_options(
    max_chunk_lines: int = 1000,
    skip_trivial: bool = True,
    skip_generated: bool = True,
    include_patterns: str | None = None,
    exclude_patterns: str | None = None,
    context_lines: int | None = None,
    max_chunk_bytes: int | None = None,
) -> _LoadOptions:
    if not isinstance(max_chunk_lines, int) or max_chunk_lines <= 0:
        raise ValueError("max_chunk_lines must be a positive integer")

    max_chunk_bytes = _resolve_max_chunk_bytes(max_chunk_bytes)

    if context_lines is not None and (
        not isinstance(context_lines, int) or context_lines < 0
    ):
        raise ValueError("context_lines must be a non-negative integer or None")

    return _LoadOptions(
        max_chunk_lines=max_chunk_lines,
        skip_trivial=skip_trivial,
        skip_generated=skip_generated,
        include_patterns=include_patterns,
        exclude_patterns=exclude_patterns,
        context_lines=context_lines,
        max_chunk_bytes=max_chunk_bytes,
    )


def _resolve_max_output_bytes() -> int:
    """Resolve the get_chunk output guard limit: env var > default."""
    env_value = os.environ.get("DIFFCHUNK_MAX_OUTPUT_BYTES")
    if env_value:
        try:
            value = int(env_value)
        except ValueError:
            raise ValueError(
                f"DIFFCHUNK_MAX_OUTPUT_BYTES must be a positive integer, got: {env_value}"
            )
        if value <= 0:
            raise ValueError("DIFFCHUNK_MAX_OUTPUT_BYTES must be a positive integer")
        return value
    return DEFAULT_MAX_OUTPUT_BYTES


def _apply_output_guard(output: str) -> str:
    """Truncate oversized output at a whole-character boundary with a marker."""
    limit = _resolve_max_output_bytes()
    encoded = output.encode("utf-8")
    if len(encoded) <= limit:
        return output
    # Hold back enough bytes for the truncation notice so the total stays <= limit
    reserve = 256
    shown = encoded[: max(limit - reserve, 0)].decode("utf-8", errors="ignore")
    shown_bytes = len(shown.encode("utf-8"))
    marker = (
        f"\n\n[TRUNCATED] Output was {len(encoded)} bytes; showing first {shown_bytes} "
        f'bytes (limit {limit}). Retry with format="compact", or re-load the diff '
        f"with a smaller max_chunk_bytes.]"
    )
    if len(marker) > limit:
        if limit < len("[TRUNCATED]"):
            raise ValueError(
                "DIFFCHUNK_MAX_OUTPUT_BYTES is too small for a truncation marker"
            )
        return "[TRUNCATED]"
    return shown + marker


def _on_windows() -> bool:
    """Platform predicate for the Windows-only /tmp branch.

    A module function so tests can inject it; patching os.name globally
    would flip pathlib internals inside the test runner itself.
    """
    return os.name == "nt"


def _is_windows_tmp_request(absolute_file_path: str) -> bool:
    """True for POSIX-absolute /tmp requests on Windows (the Git Bash pattern)."""
    return _on_windows() and absolute_file_path.replace("\\", "/").startswith(
        _GIT_BASH_TMP_PREFIX
    )


def _map_windows_tmp_path(absolute_file_path: str) -> str | None:
    """Resolve a Git Bash /tmp request onto an existing Windows temp location.

    Git Bash agents pass POSIX-absolute /tmp paths whose files actually live
    under %TEMP%, %TMP%, or the Git-for-Windows/MSYS2 root's tmp directory.
    The remainder after /tmp/ is mapped in full, so /tmp/a/b/foo.diff only
    ever resolves to <root>/a/b/foo.diff, never a same-named file elsewhere.
    Returns None when the request is not a Windows /tmp path or no candidate
    exists (POSIX never enters this probe).
    """
    if not _is_windows_tmp_request(absolute_file_path):
        return None
    remainder = absolute_file_path[len(_GIT_BASH_TMP_PREFIX) :]
    roots: list[str] = []
    for env_name in ("TEMP", "TMP"):
        value = os.environ.get(env_name)
        if value and value not in roots:
            roots.append(value)
    bash = shutil.which("bash")
    if bash:
        # <root>\bin\bash.exe -> <root>\tmp (Git for Windows / MSYS2 layout)
        roots.append(os.path.join(os.path.dirname(os.path.dirname(bash)), "tmp"))
    for root in roots:
        candidate = os.path.join(root, *[p for p in remainder.split("/") if p])
        if os.path.exists(candidate):
            return candidate
    return None


def _diff_not_found_message(absolute_file_path: str) -> str:
    """Not-found error text, with a cygpath hint for Windows /tmp requests."""
    message = (
        f"Diff file not found: {absolute_file_path}. "
        "Verify the file exists and the path is absolute."
    )
    if _is_windows_tmp_request(absolute_file_path):
        message += (
            f" On Git Bash for Windows, run `cygpath -w {absolute_file_path}` "
            "to get the real Windows path, or copy the file using a Windows path."
        )
    return message


class DiffChunkTools:
    """MCP tools for diff chunk navigation."""

    def __init__(self) -> None:
        self.sessions: dict[_FileKey, DiffSession] = {}
        self._index: tuple[_FileKey, _FileIndex] | None = None
        self._pending: dict[object, str] = {}
        self._tmp_aliases: dict[str, set[str]] = {}
        # Sync tools dispatch on worker threads (mcp anyio.to_thread), so
        # every sessions read/iterate/mutate holds this lock.
        self._sessions_lock = threading.Lock()
        self.chunker = DiffChunker()

    def canonical_path(self, absolute_file_path: str) -> tuple[str, str | None]:
        """Return the real path and any Git Bash alias used to reach it."""
        path = os.path.realpath(os.path.expanduser(absolute_file_path))
        if not os.path.exists(path):
            mapped = _map_windows_tmp_path(absolute_file_path)
            if mapped is not None:
                return os.path.realpath(mapped), os.path.normpath(absolute_file_path)
        return path, None

    def _read_bytes(self, path: str, requested: str) -> bytes:
        try:
            with open(path, "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError(f"Path is not a file: {path}")
                return f.read()
        except OSError as e:
            if not os.path.exists(path) and _is_windows_tmp_request(requested):
                raise ValueError(_diff_not_found_message(requested))
            raise ValueError(f"Cannot access file {requested}: {e}")

    def _get_session(
        self,
        absolute_file_path: str,
        *,
        options: _LoadOptions | None = None,
        with_files: bool = False,
    ) -> tuple[DiffSession, _FileIndex]:
        """Resolve the filtered view and any requested originals from one read."""
        path, alias = self.canonical_path(absolute_file_path)
        explicit_load = options is not None
        if explicit_load:
            if not os.path.exists(path):
                raise ValueError(_diff_not_found_message(absolute_file_path))
            if not os.path.isfile(path):
                raise ValueError(f"Path is not a file: {path}")
            if not os.access(path, os.R_OK):
                raise ValueError(f"Cannot read file: {path}")

        # Unload cancels publication without holding the registry lock during I/O.
        ticket = object()
        with self._sessions_lock:
            self._pending[ticket] = path
            if alias is not None:
                self._tmp_aliases.setdefault(path, set()).add(alias)
        try:
            data = self._read_bytes(path, absolute_file_path)
            key = _FileKey(path, hashlib.sha256(data).digest())
            with self._sessions_lock:
                session = None if explicit_load else self.sessions.get(key)
                if session is not None:
                    if not with_files or session.empty_reason is not None:
                        return session, {}
                    if self._index is not None and self._index[0] == key:
                        return session, self._index[1]

            try:
                sections = list(self.chunker.parser.parse_sections(data))
            except ValueError as e:
                raise ValueError(f"Failed to parse diff: {e}") from e
            if session is None:
                if options is None:
                    options = _LoadOptions(_resolve_max_chunk_bytes(None))
                if alias is not None:
                    logger.info("Mapped Git Bash /tmp path %s", absolute_file_path)
                session = self._chunk_sections(path, sections, options)

            index: _FileIndex = {}
            cacheable = session.empty_reason is None and len(data) <= _MAX_INDEX_BYTES
            if with_files or cacheable:
                for files, content in sections:
                    for name in files:
                        index.setdefault(name, []).append(content)
            cacheable = cacheable and _index_fits(index)

            with self._sessions_lock:
                if ticket not in self._pending:
                    raise ValueError(
                        f"No diff session available for {absolute_file_path} after reload"
                    )
                if explicit_load:
                    self.sessions[key] = session
                else:
                    session = self.sessions.setdefault(key, session)
                self._index = (key, index) if cacheable else None
            return session, index
        finally:
            with self._sessions_lock:
                self._pending.pop(ticket, None)
                if (
                    alias is not None
                    and path not in self._pending.values()
                    and not any(key.path == path for key in self.sessions)
                ):
                    self._tmp_aliases.pop(path, None)

    def _chunk_sections(
        self,
        resolved_file_path: str,
        sections: list[tuple[list[str], str]],
        options: _LoadOptions,
    ) -> DiffSession:
        def patterns(value: str | None) -> list[str] | None:
            return [p for p in value.split(",") if p] if value else None

        session = DiffSession(resolved_file_path)
        start = time.monotonic()
        try:
            self.chunker.chunk_diff(
                session,
                sections,
                max_chunk_lines=options.max_chunk_lines,
                skip_trivial=options.skip_trivial,
                skip_generated=options.skip_generated,
                include_patterns=patterns(options.include_patterns),
                exclude_patterns=patterns(options.exclude_patterns),
                context_lines=options.context_lines,
                max_chunk_bytes=options.max_chunk_bytes,
            )
        except EmptyDiffError as e:
            session.empty_reason = e.reason

        logger.info(
            "Loading diff: %s (max_chunk_lines=%d, max_chunk_bytes=%d) - %d chunks, %d files in %.2fs",
            os.path.basename(resolved_file_path),
            options.max_chunk_lines,
            options.max_chunk_bytes,
            session.stats.chunks_count,
            session.stats.total_files,
            time.monotonic() - start,
        )
        logger.debug("Full diff path: %s", resolved_file_path)
        return session

    def load_diff(
        self,
        absolute_file_path: str,
        max_chunk_lines: int = 1000,
        skip_trivial: bool = True,
        skip_generated: bool = True,
        include_patterns: str | None = None,
        exclude_patterns: str | None = None,
        context_lines: int | None = None,
        max_chunk_bytes: int | None = None,
    ) -> dict[str, Any]:
        """Load and parse a diff file into chunks."""
        # Validate inputs
        if (
            not absolute_file_path
            or not isinstance(absolute_file_path, str)
            or not absolute_file_path.strip()
        ):
            raise ValueError("absolute_file_path must be a non-empty string")

        options = resolve_load_options(
            max_chunk_lines=max_chunk_lines,
            skip_trivial=skip_trivial,
            skip_generated=skip_generated,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
            context_lines=context_lines,
            max_chunk_bytes=max_chunk_bytes,
        )

        session, _ = self._get_session(absolute_file_path, options=options)
        result = {
            "chunks": session.stats.chunks_count,
            "files": session.stats.total_files,
            "total_lines": session.stats.total_lines,
            "file_path": absolute_file_path,
            "files_excluded": session.stats.files_excluded,
        }
        if session.empty_reason is not None:
            result["empty"] = True
            result["reason"] = session.empty_reason
        return result

    def list_chunks(
        self, absolute_file_path: str, *, options: _LoadOptions | None = None
    ) -> dict[str, Any]:
        """List all chunks with their metadata."""
        session, _ = self._get_session(absolute_file_path, options=options)

        if session.empty_reason is not None:
            return {
                "chunks": [],
                # This counts text tokens.
                "total_token_count": 0,  # nosec B105
                "empty": True,
                "reason": session.empty_reason,
            }

        chunk_infos = session.list_chunk_infos()

        chunks = [
            {
                "chunk": info.chunk_number,
                "files": info.files,
                "file_details": info.file_details,
                "lines": info.line_count,
                "token_count": info.token_count,
                "summary": info.summary,
                "parent_file": info.parent_file,
                "sub_chunk_index": info.sub_chunk_index,
            }
            for info in chunk_infos
        ]

        total_token_count = sum(info.token_count for info in chunk_infos)

        return {
            "chunks": chunks,
            "total_token_count": total_token_count,
        }

    def get_chunk(
        self,
        absolute_file_path: str,
        chunk_number: int,
        include_context: bool = True,
        format: str = "raw",
        *,
        options: _LoadOptions | None = None,
    ) -> str:
        """Get the content of a specific chunk."""
        session, _ = self._get_session(absolute_file_path, options=options)

        if session.empty_reason is not None:
            raise ValueError(
                f"Chunk {chunk_number} not available - the diff is empty or all changes were filtered out ({session.empty_reason})."
            )

        if not isinstance(chunk_number, int) or chunk_number <= 0:
            raise ValueError("chunk_number must be a positive integer")

        try:
            mode = FormatMode(format)
        except ValueError:
            valid = ", ".join(f"'{m.value}'" for m in FormatMode)
            raise ValueError(f"Invalid format '{format}'. Must be one of: {valid}")

        chunk = session.get_chunk(chunk_number)
        if not chunk:
            total_chunks = len(session.chunks)
            raise ValueError(
                f"Chunk {chunk_number} does not exist. The diff has {total_chunks} chunks (1-{total_chunks}). Use list_chunks to see what each chunk contains."
            )

        content = chunk.content
        if mode != FormatMode.RAW:
            content = format_chunk(
                content, mode, chunk.section_paths, chunk.continuation
            )

        if include_context:
            header = f"=== Chunk {chunk.number} of {len(session.chunks)} ===\n"
            header += f"Files: {', '.join(chunk.files)}\n"
            header += f"Lines: {chunk.line_count}\n"
            header += "=" * 50 + "\n"
            output = header + content
        else:
            output = content

        return _apply_output_guard(output)

    def find_chunks_for_files(
        self,
        absolute_file_path: str,
        pattern: str,
        *,
        options: _LoadOptions | None = None,
    ) -> list[int]:
        """Find chunks containing files matching the given pattern."""
        session, _ = self._get_session(absolute_file_path, options=options)

        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError(
                "Pattern must be a non-empty string. Use '*' to match all files, '*.py' for Python files, or 'src/*' for a directory."
            )

        matching_chunks = session.find_chunks_for_files(pattern)

        return matching_chunks

    def get_file_diff(
        self,
        absolute_file_path: str,
        file_path: str,
        *,
        options: _LoadOptions | None = None,
    ) -> str:
        """Extract the diff for a single file from a loaded diff."""
        session, sections = self._get_session(
            absolute_file_path, options=options, with_files=True
        )

        if session.empty_reason is not None:
            raise ValueError(
                f"No files in the diff - it is empty or fully filtered ({session.empty_reason})."
            )

        if not isinstance(file_path, str) or not file_path.strip():
            raise ValueError("file_path must be a non-empty string")

        all_files = list(session.file_to_chunks.keys())

        # Try exact match first, then case-insensitive, then glob
        matches = [f for f in all_files if f == file_path]
        if not matches:
            matches = [f for f in all_files if f.lower() == file_path.lower()]
        if not matches:
            matches = [
                f for f in all_files if fnmatch.fnmatch(f.lower(), file_path.lower())
            ]

        if not matches:
            available = ", ".join(sorted(all_files)[:20])
            suffix = "..." if len(all_files) > 20 else ""
            raise ValueError(
                f"No file matching '{file_path}' found in diff. "
                f"Available files: {available}{suffix}. Use find_chunks_for_files to search by pattern."
            )

        if len(matches) > 1:
            matched_list = ", ".join(sorted(matches))
            raise ValueError(
                f"Pattern '{file_path}' matches {len(matches)} files: {matched_list}. "
                f"Use a more specific path or exact filename."
            )

        target_file = matches[0]

        parts = sections.get(target_file)
        if not parts:
            raise ValueError(f"File '{target_file}' not found in diff content")

        return "\n\n".join(parts)

    def get_file_diffs(
        self,
        absolute_file_path: str,
        file_paths: list[str],
        max_bytes: int = 20_000,
        *,
        options: _LoadOptions | None = None,
    ) -> dict[str, Any]:
        """Extract the diffs for multiple files in one parse pass."""
        if not isinstance(file_paths, list) or not file_paths:
            raise ValueError("file_paths must be a non-empty list of non-empty strings")
        for request in file_paths:
            if not isinstance(request, str) or not request.strip():
                raise ValueError(
                    "file_paths must be a non-empty list of non-empty strings"
                )

        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")

        session, sections = self._get_session(
            absolute_file_path, options=options, with_files=True
        )

        if session.empty_reason is not None:
            return {
                "files": [],
                "not_found": list(file_paths),
                "omitted": [],
                "truncated": False,
                "bytes": 0,
                "empty": True,
                "reason": session.empty_reason,
            }

        all_files = list(sections)
        resolved: list[str] = []
        not_found: list[str] = []
        entry_index: dict[str, int] = {}
        resolved_views: list[list[str]] = []
        delivered: set[int] = set()
        for request in file_paths:
            matches = [f for f in all_files if f == request]
            glob_matched = False
            if not matches:
                matches = [f for f in all_files if f.lower() == request.lower()]
            if not matches:
                matches = [
                    f for f in all_files if fnmatch.fnmatch(f.lower(), request.lower())
                ]
                glob_matched = True
            if not matches:
                not_found.append(request)
                continue
            for match in matches:
                if match in entry_index:
                    if not glob_matched:
                        # An explicitly requested path always carries its
                        # complete section list, so a request arriving after
                        # a wildcard widens its existing entry instead of
                        # deduping to a partial one; wildcard delivery of a
                        # shared section stays once
                        resolved_views[entry_index[match]] = sections[match]
                    continue
                if glob_matched:
                    # One parser section covers every name of a rename, and
                    # the parser yields the same content object for each; a
                    # wildcard delivers each section once, under the first
                    # name that carries it, so a name whose sections were all
                    # delivered already drops instead of eating the byte cap
                    view = [
                        section
                        for section in sections[match]
                        if id(section) not in delivered
                    ]
                    if not view:
                        continue
                    delivered.update(id(section) for section in view)
                else:
                    view = sections[match]
                entry_index[match] = len(resolved)
                resolved.append(match)
                resolved_views.append(view)

        # Add whole files in resolution order until the byte cap stops addition
        files_result: list[dict[str, Any]] = []
        omitted: list[str] = []
        truncated = False
        for target, view in zip(resolved, resolved_views):
            diff = "\n\n".join(view)
            files_result.append(
                {
                    "path": target,
                    "diff": diff,
                    "lines": self.chunker.parser.count_lines(diff),
                }
            )
            if byte_size(json.dumps(files_result)) > max_bytes:
                files_result.pop()
                omitted = resolved[len(files_result) :]
                truncated = True
                break

        return {
            "files": files_result,
            "not_found": not_found,
            "omitted": omitted,
            "truncated": truncated,
            "bytes": byte_size(json.dumps(files_result)),
        }

    def unload_diff(self, absolute_file_path: str) -> dict[str, Any]:
        """Remove a loaded session; a never-loaded path is a no-op success.

        Evict every version of the canonical path, including deleted files.
        """
        canonical_path, _ = self.canonical_path(absolute_file_path)
        with self._sessions_lock:
            paths = {canonical_path}
            if _is_windows_tmp_request(absolute_file_path):
                # A native file can now shadow a previously mapped Git Bash path.
                alias = os.path.normpath(absolute_file_path)
                paths.update(
                    path for path, names in self._tmp_aliases.items() if alias in names
                )
            for path in paths:
                self._tmp_aliases.pop(path, None)
            for ticket, path in list(self._pending.items()):
                if path in paths:
                    del self._pending[ticket]
            if self._index is not None and self._index[0].path in paths:
                self._index = None
            stale_keys = [key for key in self.sessions if key.path in paths]
            for key in stale_keys:
                del self.sessions[key]
            remaining_sessions = len(self.sessions)
        return {
            "unloaded": bool(stale_keys),
            "file_path": absolute_file_path,
            "remaining_sessions": remaining_sessions,
        }

    def get_current_overview(self) -> dict[str, Any]:
        """Get overview of all loaded diffs."""
        with self._sessions_lock:
            if not self.sessions:
                return {"loaded": False, "message": "No diffs currently loaded"}

            overviews = []
            for session in self.sessions.values():
                overviews.append(
                    {
                        "file_path": session.file_path,
                        "chunks": session.stats.chunks_count,
                        "files": session.stats.total_files,
                        "total_lines": session.stats.total_lines,
                    }
                )
            total_sessions = len(self.sessions)

        return {
            "loaded": True,
            "total_sessions": total_sessions,
            "sessions": overviews,
        }
