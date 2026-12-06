"""Diff chunking functionality."""

import re

from .models import DiffChunk, DiffSession, byte_size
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

        try:
            file_changes = list(self.parser.parse_diff_file(session.file_path))
        except ValueError as e:
            raise ValueError(f"Failed to parse diff: {e}")

        if context_lines is not None:
            file_changes = [
                (files, self.parser.reduce_context(content, context_lines))
                for files, content in file_changes
            ]

        if not file_changes:
            raise EmptyDiffError(
                "Diff file parsed successfully but contains no changes"
            )

        files_excluded_count = 0

        for files, content in file_changes:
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
            file_added, file_removed = self.parser.count_changes(content)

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
                    files, content, content_lines, max_chunk_lines, max_chunk_bytes
                )
                parent_file = files[0] if len(files) == 1 else f"{len(files)} files"

                for sub_index, (sub_files, sub_content, sub_lines) in enumerate(
                    file_chunks, 1
                ):
                    sub_file_line_counts = {file_name: sub_lines}
                    sub_added, sub_removed = self.parser.count_changes(sub_content)
                    sub_file_changes = {file_name: (sub_added, sub_removed)}
                    self._save_chunk(
                        session,
                        chunk_number,
                        [sub_content],
                        sub_files,
                        sub_lines,
                        parent_file=parent_file,
                        sub_chunk_index=sub_index if len(file_chunks) > 1 else None,
                        file_line_counts=sub_file_line_counts,
                        file_changes=sub_file_changes,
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
        )

        session.add_chunk(chunk)

    def _split_large_file(
        self,
        files: list[str],
        content: str,
        file_line_count: int,
        max_chunk_lines: int,
        max_chunk_bytes: int,
    ) -> list[tuple[list[str], str, int]]:
        """Split a large file's diff content at hunk boundaries."""
        if file_line_count <= max_chunk_lines and byte_size(content) <= max_chunk_bytes:
            return [(files, content, file_line_count)]

        # Pattern to match hunk headers like @@ -1,4 +1,6 @@
        hunk_pattern = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$")

        lines = content.split("\n")
        chunks = []
        current_chunk_lines: list[str] = []
        current_chunk_line_count = 0
        # Running UTF-8 byte estimate: one byte per "\n" join separator per line
        current_chunk_bytes = 0

        # Keep track of file header (diff --git, index, +++, ---)
        file_header_lines: list[str] = []
        in_header = True
        header_bytes: int | None = None
        # Set once a single hunk overflows the byte budget with no internal
        # boundary: that hunk stays whole, so skip further byte re-scan until
        # the next split.
        byte_overflow_whole_hunk = False

        # Be very aggressive about staying under the limits
        target_chunk_size = max(
            max_chunk_lines * 0.8, 200
        )  # 80% of limit or 200 lines minimum

        for i, line in enumerate(lines):
            if in_header:
                # Collect file header lines until we reach the first hunk
                if hunk_pattern.match(line):
                    in_header = False
                    header_bytes = byte_size("\n".join(file_header_lines)) + 1
                else:
                    file_header_lines.append(line)
                    continue

            # Check if this is a hunk header and we should split
            is_hunk_header = hunk_pattern.match(line)
            total_size = current_chunk_line_count + len(file_header_lines)

            # Much more aggressive splitting criteria. The byte condition
            # keeps an over-budget hunk (never split mid-hunk) as its own
            # sub-chunk instead of gluing the next hunk onto it.
            should_split = (
                is_hunk_header
                and current_chunk_lines
                and (
                    total_size >= target_chunk_size
                    or current_chunk_bytes + (header_bytes or 0) >= max_chunk_bytes
                )
            )

            if should_split:
                # Save current chunk
                chunk_content = "\n".join(file_header_lines + current_chunk_lines)
                actual_lines = len(
                    [
                        line
                        for line in (file_header_lines + current_chunk_lines)
                        if line.strip()
                    ]
                )
                chunks.append((files, chunk_content, actual_lines))

                # Start new chunk with file header
                current_chunk_lines = []
                current_chunk_line_count = 0
                current_chunk_bytes = 0
                byte_overflow_whole_hunk = False

            current_chunk_lines.append(line)
            if line.strip():  # Count non-empty lines
                current_chunk_line_count += 1
            current_chunk_bytes += byte_size(line) + 1

            # STRICT enforcement: split immediately if we exceed limit
            if current_chunk_line_count + len(file_header_lines) >= max_chunk_lines:
                # Find the last hunk header in current chunk to split there
                last_hunk_idx = None
                for j in range(len(current_chunk_lines) - 1, -1, -1):
                    if hunk_pattern.match(current_chunk_lines[j]):
                        last_hunk_idx = j
                        break

                if last_hunk_idx is not None and last_hunk_idx > 0:
                    # Split at the last hunk boundary
                    split_content = current_chunk_lines[:last_hunk_idx]
                    chunk_content = "\n".join(file_header_lines + split_content)
                    actual_lines = len(
                        [
                            line
                            for line in (file_header_lines + split_content)
                            if line.strip()
                        ]
                    )
                    chunks.append((files, chunk_content, actual_lines))

                    # Continue with remaining content
                    current_chunk_lines = current_chunk_lines[last_hunk_idx:]
                    current_chunk_line_count = len(
                        [line for line in current_chunk_lines if line.strip()]
                    )
                    current_chunk_bytes = sum(
                        byte_size(line) + 1 for line in current_chunk_lines
                    )
                    byte_overflow_whole_hunk = False
                else:
                    # No hunk boundary found, force split anyway
                    chunk_content = "\n".join(file_header_lines + current_chunk_lines)
                    actual_lines = len(
                        [
                            line
                            for line in (file_header_lines + current_chunk_lines)
                            if line.strip()
                        ]
                    )
                    chunks.append((files, chunk_content, actual_lines))

                    # Start fresh
                    current_chunk_lines = []
                    current_chunk_line_count = 0
                    current_chunk_bytes = 0
                    byte_overflow_whole_hunk = False

            # Byte budget enforcement: split at the last hunk boundary when
            # over budget, never mid-hunk. A hunk with no internal boundary
            # stays whole (the output guard owns its oversized output).
            if (
                not byte_overflow_whole_hunk
                and current_chunk_bytes + (header_bytes or 0) >= max_chunk_bytes
            ):
                last_hunk_idx = None
                for j in range(len(current_chunk_lines) - 1, -1, -1):
                    if hunk_pattern.match(current_chunk_lines[j]):
                        last_hunk_idx = j
                        break

                if last_hunk_idx is not None and last_hunk_idx > 0:
                    split_content = current_chunk_lines[:last_hunk_idx]
                    chunk_content = "\n".join(file_header_lines + split_content)
                    actual_lines = len(
                        [
                            line
                            for line in (file_header_lines + split_content)
                            if line.strip()
                        ]
                    )
                    chunks.append((files, chunk_content, actual_lines))

                    current_chunk_lines = current_chunk_lines[last_hunk_idx:]
                    current_chunk_line_count = len(
                        [line for line in current_chunk_lines if line.strip()]
                    )
                    current_chunk_bytes = sum(
                        byte_size(line) + 1 for line in current_chunk_lines
                    )
                else:
                    # Single hunk over budget: stays whole
                    byte_overflow_whole_hunk = True

        # Save final chunk
        if current_chunk_lines:
            chunk_content = "\n".join(file_header_lines + current_chunk_lines)
            actual_lines = len(
                [
                    line
                    for line in (file_header_lines + current_chunk_lines)
                    if line.strip()
                ]
            )
            chunks.append((files, chunk_content, actual_lines))

        return chunks if chunks else [(files, content, file_line_count)]
