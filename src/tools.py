"""MCP tools implementation for diffchunk."""

import fnmatch
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from typing import Any

from .chunker import DEFAULT_MAX_CHUNK_BYTES, DiffChunker, EmptyDiffError
from .formatter import format_chunk
from .models import DiffSession, FormatMode, byte_size

logger = logging.getLogger("diffchunk")

DEFAULT_MAX_OUTPUT_BYTES = 19_000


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
    return shown + marker


def _on_windows() -> bool:
    """Platform predicate for the Windows-only /tmp branch.

    A module function so tests can inject it; patching os.name globally
    would flip pathlib internals inside the test runner itself.
    """
    return os.name == "nt"


def _is_windows_tmp_request(absolute_file_path: str) -> bool:
    """True for POSIX-absolute /tmp requests on Windows (the Git Bash pattern)."""
    return _on_windows() and absolute_file_path.replace("\\", "/").startswith("/tmp/")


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
    remainder = absolute_file_path[len("/tmp/") :]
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

    def __init__(self):
        self.sessions: dict[str, DiffSession] = {}  # file_key -> session
        # Sync tools dispatch on worker threads (mcp anyio.to_thread), so
        # every sessions read/iterate/mutate holds this lock.
        self._sessions_lock = threading.Lock()
        self.chunker = DiffChunker()

    def _canonical_path(self, absolute_file_path: str) -> str:
        """Canonicalize a path without requiring the file to exist.

        Git Bash /tmp requests map to their Windows location so the key
        stays stable across resolution changes.
        """
        canonical_path = os.path.realpath(os.path.expanduser(absolute_file_path))
        if not os.path.exists(canonical_path):
            mapped = _map_windows_tmp_path(absolute_file_path)
            if mapped is not None:
                canonical_path = os.path.realpath(mapped)
        return canonical_path

    def _get_file_key(self, absolute_file_path: str) -> str:
        """Generate unique key from canonical path + content hash."""
        canonical_path = self._canonical_path(absolute_file_path)

        # Read file content and compute hash
        try:
            with open(canonical_path, "rb") as f:
                content_hash = hashlib.sha256(f.read()).hexdigest()[:16]  # Short hash
        except OSError as e:
            if not os.path.exists(canonical_path) and _is_windows_tmp_request(
                absolute_file_path
            ):
                raise ValueError(_diff_not_found_message(absolute_file_path))
            raise ValueError(f"Cannot access file {absolute_file_path}: {e}")

        return f"{canonical_path}#{content_hash}"

    def _get_session(self, absolute_file_path: str) -> DiffSession:
        """Resolve a loaded session, reloading once on a cache miss.

        Single reload-on-miss implementation for the package: tools resolve
        sessions through this accessor instead of direct sessions indexing.
        """
        key = self._get_file_key(absolute_file_path)
        with self._sessions_lock:
            session = self.sessions.get(key)
        if session is None:
            self._load_diff_internal(absolute_file_path)
            key = self._get_file_key(absolute_file_path)  # Refresh after load
            with self._sessions_lock:
                session = self.sessions.get(key)
        if session is None:
            raise ValueError(
                f"No diff session available for {absolute_file_path} after reload"
            )
        return session

    def _load_diff_internal(
        self,
        absolute_file_path: str,
        max_chunk_lines: int = 1000,
        skip_trivial: bool = True,
        skip_generated: bool = True,
        include_patterns: str | None = None,
        exclude_patterns: str | None = None,
        context_lines: int | None = None,
        max_chunk_bytes: int | None = None,
    ) -> DiffSession:
        """Internal method to load and parse a diff file."""
        # Validate inputs
        if (
            not absolute_file_path
            or not isinstance(absolute_file_path, str)
            or not absolute_file_path.strip()
        ):
            raise ValueError("absolute_file_path must be a non-empty string")

        if not isinstance(max_chunk_lines, int) or max_chunk_lines <= 0:
            raise ValueError("max_chunk_lines must be a positive integer")

        resolved_max_chunk_bytes = _resolve_max_chunk_bytes(max_chunk_bytes)

        if context_lines is not None and (
            not isinstance(context_lines, int) or context_lines < 0
        ):
            raise ValueError("context_lines must be a non-negative integer or None")

        # Canonicalize path
        resolved_file_path = os.path.realpath(os.path.expanduser(absolute_file_path))

        # Validate file exists and is readable
        if os.path.exists(resolved_file_path) and not os.path.isfile(
            resolved_file_path
        ):
            raise ValueError(f"Path is not a file: {resolved_file_path}")

        if not os.path.exists(resolved_file_path):
            mapped = _map_windows_tmp_path(absolute_file_path)
            if mapped is not None:
                resolved_file_path = os.path.realpath(mapped)
                logger.info(
                    "Mapped Git Bash /tmp path %s to Windows path %s",
                    absolute_file_path,
                    resolved_file_path,
                )
            else:
                raise ValueError(_diff_not_found_message(absolute_file_path))

        if not os.access(resolved_file_path, os.R_OK):
            raise ValueError(f"Cannot read file: {resolved_file_path}")

        # Parse patterns
        include_list = None
        exclude_list = None

        if include_patterns:
            include_list = [p.strip() for p in include_patterns.split(",") if p.strip()]

        if exclude_patterns:
            exclude_list = [p.strip() for p in exclude_patterns.split(",") if p.strip()]

        # Create new session
        session = DiffSession(resolved_file_path)

        # Chunk the diff
        start = time.monotonic()
        empty_reason: str | None = None
        try:
            self.chunker.chunk_diff(
                session,
                max_chunk_lines=max_chunk_lines,
                skip_trivial=skip_trivial,
                skip_generated=skip_generated,
                include_patterns=include_list,
                exclude_patterns=exclude_list,
                context_lines=context_lines,
                max_chunk_bytes=resolved_max_chunk_bytes,
            )
        except EmptyDiffError as e:
            empty_reason = e.reason
        elapsed = time.monotonic() - start

        if empty_reason is not None:
            logger.info(
                "Loading diff: %s (max_chunk_lines=%d, max_chunk_bytes=%d) - empty (%s) in %.2fs",
                os.path.basename(resolved_file_path),
                max_chunk_lines,
                resolved_max_chunk_bytes,
                empty_reason,
                elapsed,
            )
        else:
            logger.info(
                "Loading diff: %s (max_chunk_lines=%d, max_chunk_bytes=%d) - %d chunks, %d files in %.2fs",
                os.path.basename(resolved_file_path),
                max_chunk_lines,
                resolved_max_chunk_bytes,
                session.stats.chunks_count,
                session.stats.total_files,
                elapsed,
            )
        logger.debug("Full diff path: %s", resolved_file_path)

        # Store session (empty diffs store an empty session successfully)
        session.empty_reason = empty_reason
        file_key = self._get_file_key(absolute_file_path)
        with self._sessions_lock:
            self.sessions[file_key] = session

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
        session = self._load_diff_internal(
            absolute_file_path=absolute_file_path,
            max_chunk_lines=max_chunk_lines,
            skip_trivial=skip_trivial,
            skip_generated=skip_generated,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
            context_lines=context_lines,
            max_chunk_bytes=max_chunk_bytes,
        )

        # Return overview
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

    def list_chunks(self, absolute_file_path: str) -> dict[str, Any]:
        """List all chunks with their metadata."""
        session = self._get_session(absolute_file_path)

        if session.empty_reason is not None:
            return {
                "chunks": [],
                "total_token_count": 0,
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
    ) -> str:
        """Get the content of a specific chunk."""
        session = self._get_session(absolute_file_path)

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
            content = format_chunk(content, mode, chunk.files)

        if include_context:
            header = f"=== Chunk {chunk.number} of {len(session.chunks)} ===\n"
            header += f"Files: {', '.join(chunk.files)}\n"
            header += f"Lines: {chunk.line_count}\n"
            header += "=" * 50 + "\n"
            output = header + content
        else:
            output = content

        return _apply_output_guard(output)

    def find_chunks_for_files(self, absolute_file_path: str, pattern: str) -> list[int]:
        """Find chunks containing files matching the given pattern."""
        session = self._get_session(absolute_file_path)

        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError(
                "Pattern must be a non-empty string. Use '*' to match all files, '*.py' for Python files, or 'src/*' for a directory."
            )

        matching_chunks = session.find_chunks_for_files(pattern.strip())

        return matching_chunks

    def get_file_diff(self, absolute_file_path: str, file_path: str) -> str:
        """Extract the diff for a single file from a loaded diff."""
        session = self._get_session(absolute_file_path)

        if session.empty_reason is not None:
            raise ValueError(
                f"No files in the diff - it is empty or fully filtered ({session.empty_reason})."
            )

        if not isinstance(file_path, str) or not file_path.strip():
            raise ValueError("file_path must be a non-empty string")

        file_path = file_path.strip()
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

        # Re-parse the diff file and extract only the target file's content
        parts = []
        for files, content in self.chunker.parser.parse_diff_file(session.file_path):
            if target_file in files:
                parts.append(content)

        if not parts:
            raise ValueError(f"File '{target_file}' not found in diff content")

        return "\n\n".join(parts)

    def get_file_diffs(
        self,
        absolute_file_path: str,
        file_paths: list[str],
        max_bytes: int = 20_000,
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

        session = self._get_session(absolute_file_path)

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

        # One parse pass over the diff file serves every requested path;
        # sections are indexed under every name they carry so a rename's
        # a-side path resolves to the same content get_file_diff returns
        sections: dict[str, list[str]] = {}
        for files, content in self.chunker.parser.parse_diff_file(session.file_path):
            for name in files:
                sections.setdefault(name, []).append(content)

        all_files = list(sections.keys())
        resolved: list[str] = []
        not_found: list[str] = []
        entry_index: dict[str, int] = {}
        resolved_views: list[list[str]] = []
        delivered: set[int] = set()
        for request in file_paths:
            request = request.strip()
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

        Evicts every session whose key's path portion (before the final
        '#') matches the path's canonical form, so a diff file that
        changed since load (stale content-hash key) is unloaded, and a
        deleted file is evicted honestly on POSIX instead of missed.
        """
        canonical_path = self._canonical_path(absolute_file_path)
        with self._sessions_lock:
            stale_keys = [
                key for key in self.sessions if key.rpartition("#")[0] == canonical_path
            ]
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
