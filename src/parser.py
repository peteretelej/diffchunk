"""Diff file parsing functionality."""

import fnmatch
import re
from collections.abc import Iterator

from .comparison import GIT_SIGNATURE_VERSION, auto_codec, navigation_paths

_FILE_HEADER = re.compile(r"^diff --git ", re.MULTILINE)
HUNK_HEADER = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$", re.MULTILINE
)
_INVALID_UTF8 = re.compile(r"[\udc80-\udcff]+")


def _display_bytes(match: re.Match[str]) -> str:
    raw = match.group().encode("utf-8", errors="surrogateescape")
    return f"[undecodable UTF-8: {raw.hex(' ')}]"


def _restore_blank_context(section: str) -> str:
    """Git diff.suppressBlankEmpty omits the prefix on blank context records."""
    if "\n\n" not in section and not section.endswith("\n"):
        return section
    lines = section.split("\n")
    old = new = 0
    for index, line in enumerate(lines):
        if match := HUNK_HEADER.match(line):
            old, new = int(match[2] or 1), int(match[4] or 1)
        elif line.startswith("-"):
            old -= 1
        elif line.startswith("+"):
            new -= 1
        elif line.startswith(" ") or (not line and old > 0 and new > 0):
            lines[index] = line or " "
            old -= 1
            new -= 1
    return "\n".join(lines)


class DiffParser:
    """Parser for unified diff files."""

    def parse_sections(self, data: bytes) -> Iterator[tuple[list[str], str]]:
        """Yield previews in patch order, including both names of a rename."""
        text = self.decode(data)
        if "\n-- \n" in text and text.endswith("\n"):
            body, _, version = text.rpartition("\n-- \n")
            if GIT_SIGNATURE_VERSION.fullmatch(
                version.rstrip("\n").encode("utf-8", "surrogateescape")
            ):
                text = body + "\n"
        sections = _FILE_HEADER.split(text)
        for part in sections[1:]:
            section = "diff --git " + part.removesuffix("\n")
            names = navigation_paths(section)
            section = _restore_blank_context(section)
            yield names, _INVALID_UTF8.sub(_display_bytes, section)

    @staticmethod
    def decode(data: bytes) -> str:
        """Only LF frames a Git record. A no-newline marker leaves its CR as data."""
        codec = auto_codec(data)
        text = data.decode(
            codec, errors="surrogateescape" if codec == "utf-8" else "strict"
        )
        text = text.removeprefix("\ufeff")
        if "\r\n" in text:
            text = re.sub(r"\r\n(?!\\ No newline at end of file(?:\n|$))", "\n", text)
        return text

    @staticmethod
    def _changes(content: str, header_lines: int | None = None) -> Iterator[str]:
        if header_lines is None:
            header = HUNK_HEADER.search(content)
            if header is None:
                return
            start = header.end() + 1
        else:
            start = 0
            for _ in range(header_lines):
                start = content.index("\n", start) + 1
        for line in content[start:].split("\n"):
            if line.startswith(("+", "-")):
                yield line

    def is_trivial_change(self, content: str) -> bool:
        return not any(line[1:].strip() for line in self._changes(content))

    def count_changes(
        self, content: str, header_lines: int | None = None
    ) -> tuple[int, int]:
        added = removed = 0
        for line in self._changes(content, header_lines):
            if line.startswith("+"):
                added += 1
            else:
                removed += 1
        return added, removed

    def is_generated_file(self, files: list[str]) -> bool:
        """Check if files are likely generated/build artifacts."""
        generated_patterns = [
            ".lock",
            ".min.js",
            ".min.css",
            ".map",
            "package-lock.json",
            "yarn.lock",
            "Pipfile.lock",
            ".pyc",
            ".pyo",
            "__pycache__",
            "node_modules/",
            "dist/",
            "build/",
            ".git/",
            ".DS_Store",
            "Thumbs.db",
        ]

        for file_path in files:
            file_lower = file_path.lower()
            for pattern in generated_patterns:
                if pattern in file_lower:
                    return True
        return False

    def should_include_file(
        self,
        files: list[str],
        include_patterns: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
    ) -> bool:
        """Check if files should be included based on patterns."""

        # Check exclude patterns first
        if exclude_patterns:
            for file_path in files:
                for pattern in exclude_patterns:
                    if fnmatch.fnmatch(file_path, pattern):
                        return False

        # Check include patterns
        if include_patterns:
            for file_path in files:
                for pattern in include_patterns:
                    if fnmatch.fnmatch(file_path, pattern):
                        return True
            return False  # No matches found

        return True  # Include by default if no patterns specified

    @staticmethod
    def reduce_context(content: str, context_lines: int) -> str:
        """Reduce context lines in a diff file section to the specified count.

        Args:
            content: Raw diff content for a single file section (including diff --git header).
            context_lines: Number of context lines to keep around each change.

        Returns:
            Modified diff content with reduced context.
        """
        lines = content.rstrip("\n").split("\n")

        # Separate file header from hunks
        header_lines: list[str] = []
        hunks: list[tuple[str, list[str]]] = []  # (hunk_header, body_lines)

        in_hunk = False
        current_hunk_header = ""
        current_hunk_body: list[str] = []

        for line in lines:
            if HUNK_HEADER.match(line):
                # Save previous hunk if any
                if in_hunk:
                    hunks.append((current_hunk_header, current_hunk_body))
                in_hunk = True
                current_hunk_header = line
                current_hunk_body = []
            elif in_hunk:
                current_hunk_body.append(line)
            else:
                header_lines.append(line)

        # Save last hunk
        if in_hunk:
            hunks.append((current_hunk_header, current_hunk_body))

        if not hunks:
            return content

        # Process each hunk: classify lines and mark which to keep
        # First, collect all classified lines across all hunks for potential merging
        classified_hunks: list[
            tuple[str, list[tuple[str, str]]]
        ] = []  # (header, [(type, text)])

        for hunk_header, body in hunks:
            classified: list[tuple[str, str]] = []
            for line in body:
                if line.startswith("+"):
                    classified.append(("add", line))
                elif line.startswith("-"):
                    classified.append(("remove", line))
                elif line == "\\ No newline at end of file":
                    classified.append(("meta", line))
                else:
                    classified.append(("context", line))
            classified_hunks.append((hunk_header, classified))

        # Process each hunk: mark context lines within distance of changes
        reduced_hunks: list[tuple[str, list[tuple[str, str, bool]]]] = []

        for hunk_header, classified in classified_hunks:
            # Find indices of change lines (add/remove)
            change_indices: set[int] = set()
            for i, (line_type, _) in enumerate(classified):
                if line_type in ("add", "remove"):
                    change_indices.add(i)

            # Mark context lines within context_lines distance of any change
            keep: set[int] = set()
            for idx in change_indices:
                keep.add(idx)
                for d in range(1, context_lines + 1):
                    if idx - d >= 0:
                        keep.add(idx - d)
                    if idx + d < len(classified):
                        keep.add(idx + d)

            # Also keep meta lines adjacent to kept lines
            for i, (line_type, _) in enumerate(classified):
                # Keep if adjacent to a kept line
                if line_type == "meta" and ((i - 1 in keep) or (i + 1 in keep)):
                    keep.add(i)

            marked = [
                (line_type, text, i in keep)
                for i, (line_type, text) in enumerate(classified)
            ]
            reduced_hunks.append((hunk_header, marked))

        # Build output hunks with only kept lines, recalculating headers
        output_hunks: list[str] = []

        for hunk_header, marked in reduced_hunks:
            m = HUNK_HEADER.match(hunk_header)
            if not m:
                continue
            orig_old_start = int(m.group(1))
            orig_new_start = int(m.group(3))
            trailing_context = m.group(5)  # e.g. " def authenticate"

            # Filter to kept lines only
            kept_lines = [(lt, text) for lt, text, keep_flag in marked if keep_flag]

            if not kept_lines:
                continue

            # Walk all marked lines, track old/new position,
            # for kept lines record their position.
            positions: list[
                tuple[str, str, int, int]
            ] = []  # (type, text, old_pos, new_pos)

            old_pos = orig_old_start + (m.group(2) == "0")
            new_pos = orig_new_start + (m.group(4) == "0")

            for line_type, text, keep_flag in marked:
                if keep_flag:
                    positions.append((line_type, text, old_pos, new_pos))
                # Advance positions
                if line_type == "context":
                    old_pos += 1
                    new_pos += 1
                elif line_type == "add":
                    new_pos += 1
                elif line_type == "remove":
                    old_pos += 1
                # meta lines don't advance positions

            if not positions:
                continue

            # Split positions into contiguous sub-hunks.
            # Two consecutive kept lines are "contiguous" if there are no gaps
            # (no dropped context lines between them).
            # We detect gaps by checking if position jumps.
            sub_hunks: list[list[tuple[str, str, int, int]]] = []
            current_sub: list[tuple[str, str, int, int]] = [positions[0]]

            for i in range(1, len(positions)):
                prev_type, _, prev_old, prev_new = positions[i - 1]
                _curr_type, _, curr_old, curr_new = positions[i]

                # Expected next positions
                exp_old = prev_old + (1 if prev_type in ("context", "remove") else 0)
                exp_new = prev_new + (1 if prev_type in ("context", "add") else 0)

                if curr_old == exp_old and curr_new == exp_new:
                    current_sub.append(positions[i])
                else:
                    sub_hunks.append(current_sub)
                    current_sub = [positions[i]]

            sub_hunks.append(current_sub)

            # Generate hunk output for each sub-hunk
            for sub in sub_hunks:
                sub_old_start = sub[0][2]
                sub_new_start = sub[0][3]

                sub_old_count = sum(
                    1 for lt, _, _, _ in sub if lt in ("context", "remove")
                )
                sub_new_count = sum(
                    1 for lt, _, _, _ in sub if lt in ("context", "add")
                )

                sub_old_start -= sub_old_count == 0
                sub_new_start -= sub_new_count == 0

                # Build header - use trailing context from the original header
                # only for the first sub-hunk
                ctx_text = trailing_context if sub is sub_hunks[0] else ""
                new_header = f"@@ -{sub_old_start},{sub_old_count} +{sub_new_start},{sub_new_count} @@{ctx_text}"

                hunk_lines = [new_header]
                for lt, text, _, _ in sub:
                    hunk_lines.append(text)
                output_hunks.append("\n".join(hunk_lines))

        if not output_hunks:
            # No hunks survived - return just the header
            return "\n".join(header_lines)

        return "\n".join(header_lines) + "\n" + "\n".join(output_hunks)

    def count_lines(self, content: str) -> int:
        """Count patch records, including blank context lines with a space prefix."""
        return sum(bool(line) for line in content.split("\n"))
