"""Diff chunking functionality."""

from .models import DiffChunk, DiffSession, HunkContinuation, byte_size
from .parser import DiffParser

DEFAULT_MAX_CHUNK_BYTES = 12_000


class EmptyDiffError(ValueError):
    """A diff parsed successfully but contains no chunks.

    Raised when the parser yields no changes, or when filters remove
    every change. Carries a human-readable `reason`.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DiffChunker:
    """Chunks diff content into manageable pieces."""

    def __init__(
        self,
        max_chunk_lines: int = 1000,
        max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
    ):
        self.max_chunk_lines = max_chunk_lines
        self.max_chunk_bytes = max_chunk_bytes
        self.parser = DiffParser()

    def chunk_diff(
        self,
        session: DiffSession,
        file_changes: list[tuple[list[str], str]],
        skip_trivial: bool = True,
        skip_generated: bool = True,
        include_patterns: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
        max_chunk_lines: int | None = None,
        context_lines: int | None = None,
        max_chunk_bytes: int | None = None,
    ) -> None:
        """Chunk a diff file into the session."""
        if max_chunk_lines is None:
            max_chunk_lines = self.max_chunk_lines
        elif not isinstance(max_chunk_lines, int) or max_chunk_lines <= 0:
            raise ValueError("max_chunk_lines must be a positive integer")
        if max_chunk_bytes is None:
            max_chunk_bytes = self.max_chunk_bytes
        elif not isinstance(max_chunk_bytes, int) or max_chunk_bytes <= 0:
            raise ValueError("max_chunk_bytes must be a positive integer")
        chunk_number = 1
        current_chunk_lines = 0
        current_chunk_content: list[str] = []
        current_chunk_bytes = 0
        current_chunk_files: list[str] = []
        current_chunk_file_line_counts: dict[str, int] = {}
        current_chunk_file_changes: dict[str, tuple[int, int]] = {}

        if not file_changes:
            raise EmptyDiffError(
                "Diff file parsed successfully but contains no changes"
            )

        files_excluded_count = 0

        for files, content in file_changes:
            if context_lines is not None:
                content = self.parser.reduce_context(content, context_lines)
            # Apply filters
            if skip_trivial and self.parser.is_trivial_change(content):
                continue

            if skip_generated and self.parser.is_generated_file(files):
                continue

            if not self.parser.should_include_file(
                files, include_patterns, exclude_patterns
            ):
                files_excluded_count += 1
                continue

            content_lines = self.parser.count_lines(content)
            content_bytes = byte_size(content)

            # Use the b/ path (last file) as the canonical name
            file_name = files[-1]

            # Check if this file needs to be split (either budget exceeded)
            if content_lines > max_chunk_lines or content_bytes > max_chunk_bytes:
                # Save current chunk if it has content
                if current_chunk_content:
                    self._save_chunk(
                        session,
                        chunk_number,
                        current_chunk_content,
                        current_chunk_files,
                        current_chunk_lines,
                        file_line_counts=current_chunk_file_line_counts,
                        file_changes=current_chunk_file_changes,
                    )
                    chunk_number += 1
                    current_chunk_content = []
                    current_chunk_files = []
                    current_chunk_lines = 0
                    current_chunk_bytes = 0
                    current_chunk_file_line_counts = {}
                    current_chunk_file_changes = {}

                # Split the large file
                file_chunks = self._split_large_file(
                    content, content_lines, max_chunk_lines, max_chunk_bytes
                )
                parent_file = files[0] if len(files) == 1 else f"{len(files)} files"

                for sub_index, (sub_content, sub_lines, continuation) in enumerate(
                    file_chunks, 1
                ):
                    sub_file_line_counts = {file_name: sub_lines}
                    sub_added, sub_removed = self.parser.count_changes(sub_content)
                    sub_file_changes = {file_name: (sub_added, sub_removed)}
                    self._save_chunk(
                        session,
                        chunk_number,
                        [sub_content],
                        files,
                        sub_lines,
                        parent_file=parent_file,
                        sub_chunk_index=sub_index if len(file_chunks) > 1 else None,
                        file_line_counts=sub_file_line_counts,
                        file_changes=sub_file_changes,
                        continuation=continuation,
                    )
                    chunk_number += 1
            else:
                # Check if we need to start a new chunk. Joined content is
                # "\n\n".join(parts), so adding one part adds 2 bytes per
                # existing part for the separators.
                candidate_bytes = (
                    current_chunk_bytes + content_bytes + 2 * len(current_chunk_content)
                )
                if current_chunk_content and (
                    current_chunk_lines + content_lines > max_chunk_lines
                    or candidate_bytes > max_chunk_bytes
                ):
                    # Save current chunk
                    self._save_chunk(
                        session,
                        chunk_number,
                        current_chunk_content,
                        current_chunk_files,
                        current_chunk_lines,
                        file_line_counts=current_chunk_file_line_counts,
                        file_changes=current_chunk_file_changes,
                    )

                    # Start new chunk
                    chunk_number += 1
                    current_chunk_content = []
                    current_chunk_files = []
                    current_chunk_lines = 0
                    current_chunk_bytes = 0
                    current_chunk_file_line_counts = {}
                    current_chunk_file_changes = {}

                # Add to current chunk
                current_chunk_content.append(content)
                current_chunk_files.extend(files)
                current_chunk_lines += content_lines
                current_chunk_bytes += content_bytes
                prev_lines = current_chunk_file_line_counts.get(file_name, 0)
                current_chunk_file_line_counts[file_name] = prev_lines + content_lines
                prev_added, prev_removed = current_chunk_file_changes.get(
                    file_name, (0, 0)
                )
                file_added, file_removed = self.parser.count_changes(content)
                current_chunk_file_changes[file_name] = (
                    prev_added + file_added,
                    prev_removed + file_removed,
                )

        # Save final chunk if it has content
        if current_chunk_content:
            self._save_chunk(
                session,
                chunk_number,
                current_chunk_content,
                current_chunk_files,
                current_chunk_lines,
                file_line_counts=current_chunk_file_line_counts,
                file_changes=current_chunk_file_changes,
            )

        # Update session statistics
        session.update_stats()
        session.stats.files_excluded = files_excluded_count

        if not session.chunks:
            reason = "No chunks created - all changes may have been filtered out"
            if files_excluded_count > 0:
                reason += f" ({files_excluded_count} files excluded by include/exclude patterns)"
            raise EmptyDiffError(reason)

    def _save_chunk(
        self,
        session: DiffSession,
        chunk_number: int,
        content_list: list[str],
        files: list[str],
        line_count: int,
        parent_file: str | None = None,
        sub_chunk_index: int | None = None,
        file_line_counts: dict[str, int] | None = None,
        file_changes: dict[str, tuple[int, int]] | None = None,
        continuation: HunkContinuation | None = None,
    ) -> None:
        """Save a chunk to the session."""
        # Remove duplicates from files while preserving order
        unique_files = []
        seen = set()
        for file_path in files:
            if file_path not in seen:
                unique_files.append(file_path)
                seen.add(file_path)

        chunk = DiffChunk(
            number=chunk_number,
            content="\n\n".join(content_list),
            files=unique_files,
            line_count=line_count,
            parent_file=parent_file,
            sub_chunk_index=sub_chunk_index,
            file_line_counts=file_line_counts or {},
            file_change_counts=file_changes or {},
            continuation=continuation,
        )

        session.add_chunk(chunk)

    def _split_large_file(
        self,
        content: str,
        file_line_count: int,
        max_chunk_lines: int,
        max_chunk_bytes: int,
    ) -> list[tuple[str, int, HunkContinuation | None]]:
        """Prefer hunk boundaries, keeping the raw file header in every part."""
        lines = content.split("\n")
        hunk_pattern = self.parser.hunk_header_pattern
        for start, line in enumerate(lines):
            if hunk_pattern.match(line):
                break
        else:
            return [(content, file_line_count, None)]

        header = lines[:start]
        header_bytes = byte_size("\n".join(header)) + 1
        target = max(max_chunk_lines * 0.8, 200)
        hunk_start = start
        body_lines = body_bytes = 0
        continuation: HunkContinuation | None = None
        chunks: list[tuple[str, int, HunkContinuation | None]] = []

        def save(end: int) -> None:
            part = header + lines[start:end]
            count = sum(1 for entry in part if entry.strip())
            chunks.append(("\n".join(part), count, continuation))

        for i in range(start, len(lines)):
            line = lines[i]
            if line.startswith("@@ ") and hunk_pattern.match(line):
                if i > start and (
                    body_lines + len(header) >= target
                    or body_bytes + header_bytes >= max_chunk_bytes
                ):
                    save(i)
                    start = i
                    body_lines = body_bytes = 0
                hunk_start = i
                if i == start:
                    continuation = None

            if line.strip():
                body_lines += 1
            body_bytes += byte_size(line) + 1

            at_line_limit = body_lines + len(header) >= max_chunk_lines
            if not at_line_limit and body_bytes + header_bytes < max_chunk_bytes:
                continue

            if hunk_start > start:
                save(hunk_start)
                start = hunk_start
                continuation = None
                remaining = lines[start : i + 1]
                body_lines = sum(1 for entry in remaining if entry.strip())
                body_bytes = sum(byte_size(entry) + 1 for entry in remaining)
            elif at_line_limit:
                # Only the hard line limit may cut through a hunk. Carry both
                # positions separately so raw chunks and their counts stay intact.
                save(i + 1)
                old_offset = continuation.old_offset if continuation else 0
                new_offset = continuation.new_offset if continuation else 0
                for entry in lines[start : i + 1]:
                    if entry.startswith(("-", " ")):
                        old_offset += 1
                    if entry.startswith(("+", " ")):
                        new_offset += 1
                continuation = HunkContinuation(
                    len(header), lines[hunk_start], old_offset, new_offset
                )
                start = i + 1
                body_lines = body_bytes = 0

        if start < len(lines):
            save(len(lines))
        return chunks
