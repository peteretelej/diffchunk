"""Extract exact section evidence and source coordinates from one unfiltered patch."""

import codecs
import hashlib
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

PARSER_COMPATIBILITY = 2

SectionKind = Literal["add", "delete", "modify", "rename", "copy", "mode"]
PathSemantics = Literal["git", "literal", "unknown"]
GitObjectFormat = Literal["sha1", "sha256", "unknown"]
Terminator = Literal["lf", "crlf", "none"]
Operation = Literal["context", "remove", "add"]
GapKind = Literal["bom", "preamble", "signature", "unassigned"]

EMPTY_BLOBS: dict[Literal["sha1", "sha256"], str] = {
    "sha1": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    "sha256": "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
}

SUPPORTED_CODECS: dict[str, tuple[int, bytes | None]] = {
    "utf-8": (1, codecs.BOM_UTF8),
    "ascii": (1, None),
    "iso8859-1": (1, None),
    "utf-16-le": (2, codecs.BOM_UTF16_LE),
    "utf-16-be": (2, codecs.BOM_UTF16_BE),
    "utf-32-le": (4, codecs.BOM_UTF32_LE),
    "utf-32-be": (4, codecs.BOM_UTF32_BE),
}

ASCII_COMPATIBLE_CODECS = frozenset({"utf-8", "ascii", "iso8859-1"})


@dataclass(frozen=True)
class LineRange:
    start_line: int
    end_line: int


@dataclass(frozen=True)
class EditBlock:
    old: LineRange | None
    new: LineRange | None


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int


@dataclass(frozen=True)
class PatchGap:
    span: ByteRange
    kind: GapKind


@dataclass(frozen=True)
class PathLabel:
    raw: str
    decoded: str | None


@dataclass(frozen=True)
class PathEvidence:
    present: bool
    status: Literal["resolved", "absent", "unresolved"]
    path: str | None
    reason: str | None
    labels: tuple[PathLabel, ...]


@dataclass(frozen=True)
class GitLabel:
    raw: str
    status: Literal["full", "absent", "abbreviated", "unavailable"]
    algorithm: Literal["sha1", "sha256"] | None
    reason: str | None


@dataclass(frozen=True)
class EvidenceSettings:
    encoding: str
    decoding_policy: Literal["auto", "explicit"]
    paths: PathSemantics
    git_object_format: GitObjectFormat


@dataclass(frozen=True)
class SectionEvidence:
    id: int
    span: ByteRange
    sha256: str
    kind: SectionKind
    old: PathEvidence
    new: PathEvidence
    old_mode: str | None
    new_mode: str | None
    binary: bool
    old_label: GitLabel | None
    new_label: GitLabel | None
    coordinate_status: Literal["available", "unavailable"]
    reason: str | None
    edits: tuple[EditBlock, ...] | None

    @property
    def unsupported(self) -> bool:
        return self.reason is not None and self.reason != "binary"


@dataclass(frozen=True)
class HunkEvent:
    operation: Operation
    payload: ByteRange
    terminator: Terminator
    annotation: ByteRange | None
    no_newline_old: bool
    no_newline_new: bool
    source: ByteRange | None
    source_reason: str | None


@dataclass(frozen=True)
class HunkEvidence:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    events: tuple[HunkEvent, ...]


@dataclass(frozen=True)
class EvidenceFacts:
    patch_length: int
    patch_sha256: str
    parser_compatibility: int
    settings: EvidenceSettings
    sections: tuple[SectionEvidence, ...]
    gaps: tuple[PatchGap, ...]

    @property
    def omissions(self) -> int:
        return sum(section.unsupported for section in self.sections)

    @property
    def unresolved_sides(self) -> int:
        return sum(
            side.status == "unresolved"
            for section in self.sections
            for side in (section.old, section.new)
        )

    @property
    def unassigned_gaps(self) -> int:
        return sum(gap.kind == "unassigned" for gap in self.gaps)

    @property
    def complete(self) -> bool:
        return (
            self.omissions == 0
            and self.unresolved_sides == 0
            and self.unassigned_gaps == 0
        )


@dataclass(frozen=True)
class ComparisonEvidence:
    facts: EvidenceFacts
    data: bytes
    hunks: tuple[tuple[HunkEvidence, ...], ...]

    def section_bytes(self, section: SectionEvidence) -> bytes:
        return self.data[section.span.start : section.span.end]

    def source_bytes(self, event: HunkEvent) -> bytes | None:
        if event.source is None:
            return None
        return self.data[event.source.start : event.source.end]


@dataclass(frozen=True)
class _PhysicalLine:
    span: ByteRange
    first_character_end: int
    terminator: Terminator


@dataclass(frozen=True)
class _EvidenceInput:
    data: bytes
    settings: EvidenceSettings
    lines: list[_PhysicalLine]

    def span(self, start: int, end: int) -> ByteRange:
        return ByteRange(self.lines[start].span.start, self.lines[end - 1].span.end)


def _auto_codec(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF32_LE):
        return "utf-32-le"
    if data.startswith(codecs.BOM_UTF32_BE):
        return "utf-32-be"
    if data.startswith(codecs.BOM_UTF16_LE):
        return "utf-16-le"
    if data.startswith(codecs.BOM_UTF16_BE):
        return "utf-16-be"
    return "utf-8"


def _resolve_encoding(
    data: bytes, requested: str
) -> tuple[str, Literal["auto", "explicit"]]:
    if requested == "auto":
        return _auto_codec(data), "auto"
    try:
        name = codecs.lookup(requested).name
    except LookupError:
        raise ValueError("Cannot decode patch with the selected encoding") from None
    if name == "utf-7":
        raise ValueError("UTF-7 patch encoding is unsupported")
    if name == "utf-8-sig":
        name = "utf-8"
    elif name in ("utf-16", "utf-32"):
        le_bom = SUPPORTED_CODECS[f"{name}-le"][1]
        be_bom = SUPPORTED_CODECS[f"{name}-be"][1]
        if le_bom is not None and data.startswith(le_bom):
            name = f"{name}-le"
        elif be_bom is not None and data.startswith(be_bom):
            name = f"{name}-be"
        else:
            name = f"{name}-le" if sys.byteorder == "little" else f"{name}-be"
    if name not in SUPPORTED_CODECS:
        raise ValueError(
            "Unsupported patch encoding for exact comparison; use UTF-8, UTF-16, UTF-32, ASCII, or ISO-8859-1"
        )
    return name, "explicit"


def _physical_lines(
    data: bytes, codec: str, start: int, width: int
) -> tuple[list[str], list[_PhysicalLine]]:
    lines: list[str] = []
    extents: list[_PhysicalLine] = []
    lf = "\n".encode(codec)
    cr = "\r".encode(codec)
    while start < len(data):
        newline = data.find(lf, start)
        while newline != -1 and (newline - start) % width:
            newline = data.find(lf, newline + 1)
        end = len(data) if newline < 0 else newline + width
        terminator: Terminator = "none" if newline < 0 else "lf"
        content_end = end if newline < 0 else newline
        if newline >= start + width and data[newline - width : newline] == cr:
            terminator = "crlf"
            content_end -= width
        try:
            text = data[start:content_end].decode(codec)
        except UnicodeDecodeError:
            raise ValueError("Cannot decode patch with the selected encoding") from None
        lines.append(text)
        extents.append(_PhysicalLine(ByteRange(start, end), start + width, terminator))
        start = end
    return lines, extents


_QUOTED_PATH = re.compile(r'"(?:[^"\\]|\\(?:[abfnrtv"\\]|[0-3][0-7]{2}))*"')
_ESCAPE = re.compile(r"(?:\\[0-3][0-7]{2})+|\\.")
_ESCAPES = dict(zip('abfnrtv"\\', '\a\b\f\n\r\t\v"\\'))


def _path_octets(raw: str, git: bool) -> bytes:
    if raw.startswith('"'):
        if not _QUOTED_PATH.fullmatch(raw):
            raise ValueError("Invalid quoted patch path")
        pieces: list[bytes] = []
        end = 1
        for match in _ESCAPE.finditer(raw, 1, len(raw) - 1):
            pieces.append(raw[end : match.start()].encode("utf-8"))
            value = match[0]
            if value[1].isdigit():
                pieces.append(bytes(int(code, 8) for code in value[1:].split("\\")))
            else:
                pieces.append(_ESCAPES[value[1]].encode("ascii"))
            end = match.end()
        pieces.append(raw[end:-1].encode("utf-8"))
        path = b"".join(pieces)
    else:
        if git and any(char in raw for char in '"\\\a\b\f\n\r\t\v'):
            raise ValueError("Invalid unquoted Git path")
        path = raw.encode("utf-8")
    if not path or b"\0" in path:
        raise ValueError("Invalid patch path")
    return path


@dataclass(frozen=True)
class _Label:
    spelling: PathLabel
    octets: bytes | None


_LabelPair = tuple[_Label, _Label]


def _label(raw: str, git: bool, marker: bool = False) -> _Label:
    if marker and raw == "/dev/null":
        return _Label(PathLabel(raw, raw), None)
    path = _path_octets(raw, git)
    try:
        decoded = path.decode("utf-8")
    except UnicodeDecodeError:
        decoded = None
    return _Label(PathLabel(raw, decoded), path)


def _pair_splits(raw: str, separator: str) -> Iterator[tuple[str, str]]:
    start = 0
    while (split := raw.find(separator, start)) != -1:
        # A filename ending in " and" can share a space with the separator.
        start = split + 1
        yield raw[:split], raw[split + len(separator) :]


def _label_pairs(raw: str, separator: str, marker: bool = False) -> list[_LabelPair]:
    pairs = []
    for left, right in _pair_splits(raw, separator):
        try:
            pairs.append((_label(left, True, marker), _label(right, True, marker)))
        except ValueError:
            continue
    if not pairs:
        raise ValueError("Unrecognized Git path pair")
    return pairs


def _compatible_unknown_prefix(label: bytes | None, path: bytes | None) -> bool:
    # Git can prepend an arbitrary string to a complete path.
    return label is not None and path is not None and label.endswith(path)


def _resolved_side(
    groups: list[list[_Label]],
    extended: _Label | None,
    prefix: bytes,
    paths: PathSemantics,
    present: bool,
    conflict: bool,
) -> PathEvidence:
    labels = tuple(
        dict.fromkeys(
            [label.spelling for group in groups for label in group]
            + ([extended.spelling] if extended is not None else [])
        )
    )
    if not present:
        return PathEvidence(False, "absent", None, None, labels)
    choices = set.intersection(*({label.octets for label in group} for group in groups))
    reason = None
    path = None
    if conflict or not choices:
        reason = "conflicting_paths"
    elif paths == "unknown":
        extended_path = extended.octets if extended is not None else None
        if extended_path is not None and not any(
            _compatible_unknown_prefix(choice, extended_path) for choice in choices
        ):
            reason = "conflicting_paths"
        elif len(choices) == 1 and any(
            label.octets in choices and label.spelling.decoded is None
            for group in groups
            for label in group
        ):
            reason = "undecodable_path"
        elif extended_path is None:
            reason = "ambiguous_paths" if len(choices) > 1 else "unknown_path_semantics"
        else:
            path = extended_path
    else:
        if paths == "git":
            valid_choices: set[bytes | None] = {
                choice[len(prefix) :]
                for choice in choices
                if choice is not None
                and choice.startswith(prefix)
                and len(choice) > len(prefix)
            }
            if not valid_choices:
                reason = "invalid_prefix"
            choices = valid_choices
        if reason is None and extended is not None:
            choices.intersection_update({extended.octets})
        if reason is None:
            if len(choices) == 1:
                path = next(iter(choices))
            else:
                reason = "ambiguous_paths" if choices else "conflicting_paths"
    if path is not None:
        try:
            return PathEvidence(True, "resolved", path.decode("utf-8"), None, labels)
        except UnicodeDecodeError:
            reason = "undecodable_path"
    return PathEvidence(True, "unresolved", None, reason, labels)


def _evidence_paths(
    pair: list[_LabelPair],
    markers: _LabelPair | None,
    binary: list[_LabelPair],
    extended: _LabelPair | None,
    paths: PathSemantics,
    added: bool,
    deleted: bool,
) -> tuple[PathEvidence, PathEvidence]:
    if not pair:
        if markers is None:
            raise ValueError("Unrecognized comparison section")
        return (
            _resolved_side([[markers[0]]], None, b"", "literal", not added, False),
            _resolved_side([[markers[1]]], None, b"", "literal", not deleted, False),
        )

    def present_pair(labels: _LabelPair) -> tuple[bytes | None, bytes | None]:
        return None if added else labels[0].octets, None if deleted else labels[
            1
        ].octets

    def interpreted(labels: _LabelPair) -> tuple[bytes | None, bytes | None]:
        old, new = present_pair(labels)
        if paths == "git":
            old = old[2:] if old and old.startswith(b"a/") and len(old) > 2 else None
            new = new[2:] if new and new.startswith(b"b/") and len(new) > 2 else None
        return old, new

    paired_conflict = False
    if markers is not None:
        expected = (markers[0].octets, markers[1].octets)
        matching = [labels for labels in pair if present_pair(labels) == expected]
        if matching:
            pair = matching
        else:
            paired_conflict = any(
                present_pair(labels)[0] == expected[0] for labels in pair
            ) and any(present_pair(labels)[1] == expected[1] for labels in pair)
    if binary:
        alternatives = {(old.octets, new.octets) for old, new in binary}
        matching = [labels for labels in pair if present_pair(labels) in alternatives]
        if matching:
            pair = matching
            accepted = {present_pair(labels) for labels in pair}
            binary = [
                labels
                for labels in binary
                if (labels[0].octets, labels[1].octets) in accepted
            ]
        else:
            binary_old = {old for old, _ in alternatives}
            binary_new = {new for _, new in alternatives}
            paired_conflict = any(
                present_pair(labels)[0] in binary_old for labels in pair
            ) and any(present_pair(labels)[1] in binary_new for labels in pair)
    if extended is not None:
        expected = (extended[0].octets, extended[1].octets)

        def matches_extended(labels: _LabelPair) -> tuple[bool, bool]:
            old, new = interpreted(labels)
            if paths == "unknown":
                return (
                    _compatible_unknown_prefix(old, expected[0]),
                    _compatible_unknown_prefix(new, expected[1]),
                )
            return old == expected[0], new == expected[1]

        matching = [labels for labels in pair if all(matches_extended(labels))]
        if not matching:
            paired_conflict |= any(
                matches_extended(labels)[0] for labels in pair
            ) and any(matches_extended(labels)[1] for labels in pair)
        elif paths != "unknown":
            pair = matching
    if paths == "git":
        matching = [
            labels
            for labels in pair
            if (added or interpreted(labels)[0] is not None)
            and (deleted or interpreted(labels)[1] is not None)
        ]
        if matching:
            pair = matching
            if binary:
                accepted = {present_pair(labels) for labels in pair}
                binary = [
                    labels
                    for labels in binary
                    if (labels[0].octets, labels[1].octets) in accepted
                ] or binary

    def resolve(side: Literal[0, 1], prefix: bytes, present: bool) -> PathEvidence:
        groups = [[labels[side] for labels in pair]]
        if markers is not None:
            groups.append([markers[side]])
        if binary:
            groups.append([labels[side] for labels in binary])
        return _resolved_side(
            groups,
            extended[side] if extended else None,
            prefix,
            paths,
            present,
            paired_conflict,
        )

    return resolve(0, b"a/", not added), resolve(1, b"b/", not deleted)


_HUNK = re.compile(
    r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?:[ \t].*)?"
)
_NO_NEWLINE = "\\ No newline at end of file"
_OPERATIONS: dict[str, Operation] = {" ": "context", "-": "remove", "+": "add"}


@dataclass(frozen=True)
class _CountedHunk:
    starts: tuple[int, int]
    counts: tuple[int, int]
    events: list[tuple[Operation, int, int | None]]


def _hunk_evidence(
    patch: _EvidenceInput,
    hunks: list[_CountedHunk],
    start: int,
    end: int,
    *,
    gitlink: bool,
) -> tuple[HunkEvidence, ...]:
    body_lines = {index for hunk in hunks for _, index, _ in hunk.events}
    framing_reason = None
    if patch.settings.encoding not in ASCII_COMPATIBLE_CODECS:
        framing_reason = "unproven_source_encoding"
    elif any(
        patch.lines[index].terminator != "lf"
        for index in range(start, end)
        if index not in body_lines
    ):
        framing_reason = "uncertain_patch_framing"

    result = []
    old_eof = new_eof = None
    for hunk in hunks:
        old_start, new_start = hunk.starts
        old_count, new_count = hunk.counts
        if (old_eof is not None and old_start != old_eof) or (
            new_eof is not None and new_start != new_eof
        ):
            raise ValueError("Hunk coordinates extend beyond a no-newline marker")
        events = []
        for operation, index, annotation in hunk.events:
            consumes_old, consumes_new = operation != "add", operation != "remove"
            if (consumes_old and old_eof is not None) or (
                consumes_new and new_eof is not None
            ):
                raise ValueError("Hunk body extends beyond a no-newline marker")
            no_newline_old = annotation is not None and consumes_old
            no_newline_new = annotation is not None and consumes_new
            if no_newline_old:
                old_eof = old_start + old_count
            if no_newline_new:
                new_eof = new_start + new_count
            line = patch.lines[index]
            payload = ByteRange(line.first_character_end, line.span.end)
            source_reason = framing_reason
            if gitlink:
                source_reason = "unsupported_gitlink"
            elif line.terminator == "none":
                source_reason = "missing_body_lf"
            # A CR immediately before the framing LF can belong to the source.
            source = (
                ByteRange(payload.start, payload.end - (annotation is not None))
                if source_reason is None
                else None
            )
            events.append(
                HunkEvent(
                    operation,
                    payload,
                    line.terminator,
                    patch.lines[annotation].span if annotation is not None else None,
                    no_newline_old,
                    no_newline_new,
                    source,
                    source_reason,
                )
            )
        result.append(
            HunkEvidence(
                old_start,
                old_count,
                new_start,
                new_count,
                tuple(events),
            )
        )
    return tuple(result)


def _hunk(
    lines: list[str], i: int, hunks: list[_CountedHunk]
) -> tuple[int, list[EditBlock], tuple[int, int], tuple[int, int]]:
    match = _HUNK.fullmatch(lines[i])
    if not match:
        raise ValueError("Malformed or unsupported hunk header")
    old, old_count, new, new_count = (int(value or 1) for value in match.groups())
    if (old_count and old == 0) or (new_count and new == 0):
        raise ValueError("Hunk consumes nonpositive source coordinates")
    old_start = old if old_count else old + 1
    new_start = new if new_count else new + 1
    old_end, new_end = old + old_count, new + new_count
    starts = (old_start, new_start)
    ends = (old_end if old_count else old_start, new_end if new_count else new_start)
    blocks: list[EditBlock] = []
    run_old = run_new = None

    def finish_block() -> None:
        nonlocal run_old, run_new
        if run_old is not None or run_new is not None:
            blocks.append(
                EditBlock(
                    LineRange(run_old, old - 1) if run_old is not None else None,
                    LineRange(run_new, new - 1) if run_new is not None else None,
                )
            )
        run_old = run_new = None

    i += 1
    previous_body = False
    events: list[tuple[Operation, int, int | None]] = []

    def annotate() -> None:
        operation, index, _ = events[-1]
        events[-1] = (operation, index, i)

    while old < old_end or new < new_end:
        if i == len(lines):
            raise ValueError("Short hunk body")
        line = lines[i]
        prefix = line[:1]
        if line == _NO_NEWLINE and previous_body:
            previous_body = False
            annotate()
        elif prefix in _OPERATIONS:
            if (prefix != "+" and old >= old_end) or (prefix != "-" and new >= new_end):
                raise ValueError("Hunk exceeds its declared length")
            if prefix == " ":
                finish_block()
                old += 1
                new += 1
            elif prefix == "-":
                if run_old is None:
                    run_old = old
                old += 1
            else:
                if run_new is None:
                    run_new = new
                new += 1
            previous_body = True
            events.append((_OPERATIONS[prefix], i, None))
        else:
            raise ValueError("Malformed or short hunk body")
        i += 1
    if i < len(lines) and lines[i] == _NO_NEWLINE and previous_body:
        annotate()
        i += 1
    finish_block()
    if not blocks:
        raise ValueError("Text hunk has no additions or deletions")
    hunks.append(_CountedHunk(starts, (old_count, new_count), events))
    return i, blocks, starts, ends


_MODE = re.compile(r"(old mode|new mode|new file mode|deleted file mode) ([0-7]{6})")
_INDEX = re.compile(r"index ([^ .]+)\.\.([^ .]+)(?: ([0-7]{6}))?")
_SIMILARITY = re.compile(r"(similarity|dissimilarity) index ([0-9]{1,2}|100)%")


def classify_git_label(
    label: str,
    declared: GitObjectFormat,
    present: bool,
    mode: str | None,
) -> GitLabel:
    if not re.fullmatch(r"[0-9a-fA-F]+", label):
        return GitLabel(label, "unavailable", None, "invalid_git_object_label")
    digits = len(label)
    if digits > 64 or (declared == "sha1" and digits > 40):
        return GitLabel(label, "unavailable", None, "git_object_format_conflict")
    algorithm: Literal["sha1", "sha256"] | None = None
    if digits == 64:
        algorithm = "sha256"
    elif digits == 40 and declared == "sha1":
        algorithm = "sha1"
    zero = not label.strip("0")
    if not present:
        if zero:
            return GitLabel(label, "absent", algorithm, "absent_side")
        return GitLabel(label, "unavailable", None, "nonzero_absent_side")
    if zero:
        return GitLabel(label, "unavailable", None, "zero_object_id")
    if algorithm is None:
        if digits == 40 and declared == "unknown":
            return GitLabel(label, "unavailable", None, "unknown_git_object_format")
        return GitLabel(label, "abbreviated", None, "abbreviated_git_object_label")
    if mode not in ("100644", "100755", "120000"):
        reason = (
            "non_blob_git_object"
            if mode in ("160000", "040000")
            else "unknown_git_object_type"
        )
        return GitLabel(label, "unavailable", None, reason)
    return GitLabel(label, "full", algorithm, None)


def is_known_empty_file(
    old: GitLabel | None, new: GitLabel | None, added: bool
) -> bool:
    absent, present = (old, new) if added else (new, old)
    return (
        absent is not None
        and present is not None
        and absent.status == "absent"
        and present.status == "full"
        and present.algorithm is not None
        and present.algorithm == absent.algorithm
        and present.raw.lower() == EMPTY_BLOBS[present.algorithm]
    )


_GIT_BASE85_RECORD = re.compile(r"[A-Za-z][0-9A-Za-z!#$%&()*+;<=>?@^_`{|}~-]{5,65}")


def _valid_binary_record(record: str) -> bool:
    if not _GIT_BASE85_RECORD.fullmatch(record):
        return False
    indicator = record[0]
    size = (
        ord(indicator) - ord("A") + 1
        if indicator <= "Z"
        else ord(indicator) - ord("a") + 27
    )
    return len(record) - 1 == 5 * ((size + 3) // 4)


def _binary_body(lines: list[str], i: int) -> int:
    blocks = 0
    while i < len(lines) and re.fullmatch(r"(?:literal|delta) [0-9]+", lines[i]):
        blocks += 1
        if blocks > 2:
            raise ValueError("Too many blocks in Git binary patch")
        i += 1
        start = i
        while i < len(lines) and lines[i] and not lines[i].startswith("diff "):
            if not _valid_binary_record(lines[i]):
                raise ValueError("Malformed Git binary patch body")
            i += 1
        if i == start:
            raise ValueError("Empty Git binary patch body")
        if i < len(lines) and lines[i] == "":
            i += 1
        else:
            raise ValueError("Missing blank terminator in Git binary patch")
    if not blocks:
        raise ValueError("Missing Git binary patch body")
    return i


def _section(
    lines: list[str], i: int, ordinal: int, patch: _EvidenceInput
) -> tuple[int, SectionEvidence, tuple[HunkEvidence, ...]]:
    start = i
    hunks: list[_CountedHunk] = []
    git = lines[i].startswith("diff --git ")
    pairs: list[_LabelPair] = []
    if git:
        pairs = _label_pairs(lines[i][len("diff --git ") :], " ")
        i += 1
    modes: dict[str, str] = {}
    extended: dict[str, _Label] = {}
    index_mode: str | None = None
    index_labels: tuple[str, str] | None = None
    similarity: int | None = None
    markers: _LabelPair | None = None
    binary_pairs: list[_LabelPair] = []
    binary = False
    edits: list[EditBlock] = []
    last_ends: tuple[int, int] | None = None
    nonempty_old = nonempty_new = False
    absent_side_gap = False

    while i < len(lines):
        line = lines[i]
        if line.startswith("diff ") or line in ("", "-- "):
            break
        if line.startswith("--- "):
            if markers is not None or last_ends is not None or binary:
                if git:
                    raise ValueError("Missing Git section boundary or overlong hunk")
                break
            if i + 1 == len(lines) or not lines[i + 1].startswith("+++ "):
                raise ValueError("Unpaired unified file markers")
            markers = (
                _label(line[4:].split("\t", 1)[0], git, marker=True),
                _label(lines[i + 1][4:].split("\t", 1)[0], git, marker=True),
            )
            i += 2
            continue
        if line.startswith("@@") and markers is not None and not binary:
            i, blocks, starts, ends = _hunk(lines, i, hunks)
            if last_ends is not None and (
                starts[0] < last_ends[0] or starts[1] < last_ends[1]
            ):
                raise ValueError("Overlapping or out-of-order hunks")
            previous_ends = last_ends or (1, 1)
            absent_side_gap |= (
                markers[0].octets is None and starts[1] != previous_ends[1]
            ) or (markers[1].octets is None and starts[0] != previous_ends[0])
            nonempty_old |= starts[0] != 1 or ends[0] != 1
            nonempty_new |= starts[1] != 1 or ends[1] != 1
            last_ends = ends
            edits.extend(blocks)
            continue
        if not git or markers is not None or last_ends is not None or binary:
            raise ValueError("Unexpected patch section content")
        mode = _MODE.fullmatch(line)
        index = _INDEX.fullmatch(line)
        similarity_match = _SIMILARITY.fullmatch(line)
        if mode:
            if mode[1] in modes:
                raise ValueError("Repeated Git mode")
            modes[mode[1]] = mode[2]
        elif index:
            if index_labels is not None:
                raise ValueError("Repeated Git index metadata")
            index_labels = index[1], index[2]
            index_mode = index[3]
        elif similarity_match:
            if similarity is not None:
                raise ValueError("Repeated Git similarity metadata")
            similarity = int(similarity_match[2])
            if similarity_match[1] == "dissimilarity":
                similarity = 100 - similarity
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            operation, direction, path = line.split(" ", 2)
            name = f"{operation} {direction}"
            if name in extended:
                raise ValueError("Repeated Git path metadata")
            extended[name] = _label(path, True)
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            labels = line[len("Binary files ") : -len(" differ")]
            binary_pairs = _label_pairs(labels, " and ", marker=True)
            binary = True
        elif line == "GIT binary patch":
            binary = True
            i = _binary_body(lines, i + 1)
            break
        else:
            raise ValueError("Unrecognized Git section metadata")
        i += 1

    kind: SectionKind = "modify"
    old_mode = modes.get("old mode", modes.get("deleted file mode", index_mode))
    new_mode = modes.get("new mode", modes.get("new file mode", index_mode))
    added = "new file mode" in modes or (
        markers is not None and markers[0].octets is None
    )
    deleted = "deleted file mode" in modes or (
        markers is not None and markers[1].octets is None
    )
    if binary_pairs:
        binary_pairs = [
            (old_lbl, new_lbl)
            for old_lbl, new_lbl in binary_pairs
            if (not added or old_lbl.octets is None)
            and (not deleted or new_lbl.octets is None)
        ]
        original = {(old_lbl.octets, new_lbl.octets) for old_lbl, new_lbl in pairs}
        original_old = {old_lbl for old_lbl, _ in original}
        original_new = {new_lbl for _, new_lbl in original}
        matching_binary = [
            (old_lbl, new_lbl)
            for old_lbl, new_lbl in binary_pairs
            if (old_lbl.octets, new_lbl.octets) in original
            or (old_lbl.octets is None and new_lbl.octets in original_new)
            or (new_lbl.octets is None and old_lbl.octets in original_old)
        ]
        if matching_binary:
            binary_pairs = matching_binary
        presence = {
            (old_lbl.octets is None, new_lbl.octets is None)
            for old_lbl, new_lbl in binary_pairs
        }
        if len(presence) != 1:
            raise ValueError("Uncertain or conflicting binary side presence")
        added, deleted = next(iter(presence))
    if (
        (added and deleted)
        or (added and "old mode" in modes)
        or (deleted and "new mode" in modes)
    ):
        raise ValueError("Conflicting absent-side metadata")
    if markers is not None and (
        added != (markers[0].octets is None) or deleted != (markers[1].octets is None)
    ):
        raise ValueError("Conflicting absent-side markers")
    if (added and nonempty_old) or (deleted and nonempty_new):
        raise ValueError("Hunk has nonempty coordinates on an absent side")
    if absent_side_gap:
        raise ValueError("Hunk coordinates have a gap in an addition or deletion")
    if index_mode is not None and any(mode != index_mode for mode in modes.values()):
        raise ValueError("Conflicting Git modes")
    if ("old mode" in modes) != ("new mode" in modes):
        raise ValueError("Unpaired Git mode change")

    extended_labels: _LabelPair | None = None
    if extended:
        operation = "rename" if "rename from" in extended else "copy"
        old_key, new_key = f"{operation} from", f"{operation} to"
        if set(extended) != {old_key, new_key} or added or deleted:
            raise ValueError("Unpaired or conflicting Git path metadata")
        extended_labels = extended[old_key], extended[new_key]
        if extended_labels[0].octets == extended_labels[1].octets:
            raise ValueError("Git rename or copy has identical paths")
        kind = "rename" if operation == "rename" else "copy"

    old, new = _evidence_paths(
        pairs,
        markers,
        binary_pairs,
        extended_labels,
        patch.settings.paths,
        added,
        deleted,
    )

    if added:
        kind, old_mode = "add", None
    elif deleted:
        kind, new_mode = "delete", None
    elif kind == "modify" and old_mode != new_mode and not edits and not binary:
        kind = "mode"

    if last_ends is None and not binary and not (git and kind != "modify"):
        raise ValueError("Section has no recognized changes")

    old_label = new_label = None
    if index_labels is not None:
        declared = patch.settings.git_object_format
        old_label = classify_git_label(index_labels[0], declared, not added, old_mode)
        new_label = classify_git_label(index_labels[1], declared, not deleted, new_mode)

    reason = None
    if "160000" in (old_mode, new_mode):
        reason = "unsupported_gitlink"
    elif binary:
        reason = "binary"
    else:
        if markers is not None and last_ends is None:
            raise ValueError("Text section has file markers but no hunks")
        if similarity is not None and similarity < 100 and not edits:
            raise ValueError("Git similarity metadata indicates missing edits")
        if (
            not edits
            and not (added or deleted)
            and index_labels is not None
            and index_labels[0] != index_labels[1]
        ):
            raise ValueError("Git index metadata indicates missing edits")
        if (
            (added or deleted)
            and not edits
            and not is_known_empty_file(old_label, new_label, added)
        ):
            reason = "unconfirmed_empty_file"

    events = _hunk_evidence(
        patch, hunks, start, i, gitlink=reason == "unsupported_gitlink"
    )
    coordinate_status: Literal["available", "unavailable"] = (
        "available" if reason is None else "unavailable"
    )
    span = patch.span(start, i)
    section = SectionEvidence(
        ordinal,
        span,
        hashlib.sha256(memoryview(patch.data)[span.start : span.end]).hexdigest(),
        kind,
        old,
        new,
        old_mode,
        new_mode,
        binary,
        old_label,
        new_label,
        coordinate_status,
        reason,
        tuple(edits) if coordinate_status == "available" else None,
    )
    return i, section, events


def _preamble_end(lines: list[str]) -> int:
    i = 0
    if lines and lines[0].startswith("commit "):
        i += 1
        while i < len(lines) and (
            not lines[i]
            or lines[i].startswith(
                (
                    "Author: ",
                    "Date: ",
                    "Merge: ",
                    "Commit: ",
                    "AuthorDate: ",
                    "CommitDate: ",
                    "    ",
                )
            )
        ):
            i += 1
        if i == len(lines):
            raise ValueError("Git show preamble has no patch")
    return i


_GIT_SHOW_COMMIT = re.compile(r"commit [0-9a-fA-F]{3,64}(?: \(.*\))?")
_GIT_SIGNATURE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9]+)*")


def _extract_with_settings(
    data: bytes, settings: EvidenceSettings
) -> ComparisonEvidence:
    width, bom = SUPPORTED_CODECS[settings.encoding]
    bom_length = len(bom) if bom is not None and data.startswith(bom) else 0
    lines, extents = _physical_lines(data, settings.encoding, bom_length, width)
    patch = _EvidenceInput(data, settings, extents)
    gaps: list[PatchGap] = []
    if bom_length:
        gaps.append(PatchGap(ByteRange(0, bom_length), "bom"))
    i = _preamble_end(lines) if lines and _GIT_SHOW_COMMIT.fullmatch(lines[0]) else 0
    if i:
        gaps.append(PatchGap(patch.span(0, i), "preamble"))

    sections: list[SectionEvidence] = []
    hunks: list[tuple[HunkEvidence, ...]] = []
    while i < len(lines):
        if lines[i] == "":
            start = i
            while i < len(lines) and lines[i] == "":
                i += 1
            gaps.append(PatchGap(patch.span(start, i), "unassigned"))
            continue
        if sections and lines[i] == "-- ":
            if (
                i + 1 >= len(lines)
                or not _GIT_SIGNATURE_VERSION.fullmatch(lines[i + 1])
                or any(lines[i + 2 :])
                or extents[i].terminator == "none"
                or extents[i + 1].terminator != extents[i].terminator
            ):
                raise ValueError("Uncertain comparison trailer")
            gaps.append(PatchGap(patch.span(i, len(lines)), "signature"))
            break
        if not lines[i].startswith(("diff --git ", "--- ")):
            raise ValueError("Unrecognized or unsupported comparison section boundary")
        i, section, events = _section(lines, i, len(sections) + 1, patch)
        sections.append(section)
        hunks.append(events)
    if data and not sections:
        raise ValueError("Nonempty input has no comparison sections")
    facts = EvidenceFacts(
        len(data),
        hashlib.sha256(data).hexdigest(),
        PARSER_COMPATIBILITY,
        settings,
        tuple(sections),
        tuple(gaps),
    )
    return ComparisonEvidence(facts, data, tuple(hunks))


def extract_evidence(
    data: bytes,
    encoding: str = "auto",
    paths: PathSemantics = "unknown",
    git_object_format: GitObjectFormat = "unknown",
) -> ComparisonEvidence:
    """Read exact section extents and the counted grammar's transient source evidence."""
    if paths not in ("git", "literal", "unknown"):
        raise ValueError("Unsupported patch path semantics")
    if git_object_format not in ("sha1", "sha256", "unknown"):
        raise ValueError("Unsupported Git object format")
    if not isinstance(data, bytes):
        raise TypeError("Patch evidence requires immutable bytes")
    codec, policy = _resolve_encoding(data, encoding)
    settings = EvidenceSettings(codec, policy, paths, git_object_format)
    return _extract_with_settings(data, settings)


def replay_evidence(data: bytes, settings: EvidenceSettings) -> ComparisonEvidence:
    """Re-extract evidence deterministically from recorded settings."""
    if not isinstance(data, bytes):
        raise TypeError("Patch evidence requires immutable bytes")
    if (
        not isinstance(settings, EvidenceSettings)
        or settings.encoding not in SUPPORTED_CODECS
        or settings.decoding_policy not in ("auto", "explicit")
        or settings.paths not in ("git", "literal", "unknown")
        or settings.git_object_format not in ("sha1", "sha256", "unknown")
    ):
        raise ValueError("Invalid evidence settings")
    if settings.decoding_policy == "auto" and settings.encoding != _auto_codec(data):
        raise ValueError("Recorded auto encoding does not match patch bytes")
    return _extract_with_settings(data, settings)
