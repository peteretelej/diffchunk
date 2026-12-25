"""Extract source coordinates and metadata from one unfiltered patch snapshot."""

import codecs
import hashlib
import itertools
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal

import chardet

PARSER_COMPATIBILITY = 1

SectionKind = Literal[
    "add", "delete", "modify", "rename", "copy", "mode", "unsupported"
]


@dataclass(frozen=True)
class LineRange:
    start_line: int
    end_line: int


@dataclass(frozen=True)
class EditBlock:
    old: LineRange | None
    new: LineRange | None


@dataclass(frozen=True)
class SectionFacts:
    id: int
    kind: SectionKind
    old_path: str | None
    new_path: str | None
    old_mode: str | None
    new_mode: str | None
    binary: bool
    coordinate_status: Literal["available", "unavailable"]
    reason: str | None
    edits: list[EditBlock] | None


@dataclass(frozen=True)
class ExtractionSettings:
    encoding: str
    decoding_policy: Literal["auto", "explicit"]


@dataclass(frozen=True)
class ComparisonFacts:
    patch_sha256: str
    parser_compatibility: int
    settings: ExtractionSettings
    sections: list[SectionFacts]
    omissions: int


EVIDENCE_PARSER_COMPATIBILITY = 2

PathSemantics = Literal["git", "literal", "unknown"]
GitObjectFormat = Literal["sha1", "sha256", "unknown"]
Terminator = Literal["lf", "crlf", "none"]
Operation = Literal["context", "remove", "add"]


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int


@dataclass(frozen=True)
class PatchGap:
    span: ByteRange
    kind: Literal["bom", "preamble", "signature", "unassigned"]
    reason: str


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
    line_encoding: str
    bom_length: int
    framing: Literal["ascii-compatible", "decoded"]
    paths: PathSemantics
    git_object_format: GitObjectFormat


@dataclass(frozen=True)
class SectionEvidence:
    id: int
    span: ByteRange
    sha256: str
    kind: SectionKind
    change_kind: SectionKind
    old: PathEvidence
    new: PathEvidence
    old_mode: str | None
    new_mode: str | None
    binary: bool
    old_label: GitLabel | None
    new_label: GitLabel | None
    coordinate_status: Literal["available", "unavailable"]
    text_status: Literal["available", "unavailable"]
    reason: str | None
    edits: tuple[EditBlock, ...] | None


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
        return sum(section.kind == "unsupported" for section in self.sections)

    @property
    def extraction_complete(self) -> bool:
        return self.omissions == 0 and self.bytes_complete

    @property
    def paths_complete(self) -> bool:
        return self.bytes_complete and all(
            side.status != "unresolved"
            for section in self.sections
            for side in (section.old, section.new)
        )

    @property
    def bytes_complete(self) -> bool:
        return all(gap.kind != "unassigned" for gap in self.gaps)

    @property
    def complete(self) -> bool:
        return self.extraction_complete and self.paths_complete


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
    valid: bool = True


@dataclass(frozen=True)
class _EvidenceInput:
    data: bytes
    settings: EvidenceSettings
    lines: list[_PhysicalLine]

    def span(self, start: int, end: int) -> ByteRange:
        return ByteRange(self.lines[start].span.start, self.lines[end - 1].span.end)


def _encoding(data: bytes, requested: str) -> ExtractionSettings:
    auto = requested == "auto"
    if auto:
        if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            requested = "utf-32"
        elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            requested = "utf-16"
        elif data.startswith(codecs.BOM_UTF8):
            requested = "utf-8-sig"
        else:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                detection = chardet.detect(data, exclude_encodings=["utf-7"])
                detected = detection.get("encoding")
                if not detected or detection.get("confidence", 0) <= 0.7:
                    raise ValueError("Cannot determine patch encoding") from None
                requested = detected
            else:
                requested = "utf-8"
    try:
        encoding = codecs.lookup(requested).name
    except LookupError:
        raise ValueError("Cannot decode patch with the selected encoding") from None
    if encoding == "utf-7":
        raise ValueError("UTF-7 patch encoding is unsupported")
    return ExtractionSettings(encoding, "auto" if auto else "explicit")


def _decode(data: bytes, requested: str) -> tuple[str, ExtractionSettings]:
    settings = _encoding(data, requested)
    try:
        text = data.decode(settings.encoding).removeprefix("\ufeff")
        text.encode("utf-8")
    except (UnicodeError, LookupError):
        raise ValueError("Cannot decode patch with the selected encoding") from None
    return text, settings


_BOMS = {
    "utf-8": codecs.BOM_UTF8,
    "utf-16-le": codecs.BOM_UTF16_LE,
    "utf-16-be": codecs.BOM_UTF16_BE,
    "utf-32-le": codecs.BOM_UTF32_LE,
    "utf-32-be": codecs.BOM_UTF32_BE,
}


def _line_encoding(data: bytes, encoding: str) -> tuple[str, int, int]:
    if encoding == "utf-8-sig":
        encoding = "utf-8"
    if encoding in ("utf-16", "utf-32"):
        if data.startswith(_BOMS[f"{encoding}-le"]):
            encoding += "-le"
        elif data.startswith(_BOMS[f"{encoding}-be"]):
            encoding += "-be"
        else:
            encoding += "-le" if sys.byteorder == "little" else "-be"
    bom = _BOMS.get(encoding)
    bom_length = len(bom) if bom and data.startswith(bom) else 0
    width = (
        4
        if encoding.startswith("utf-32-")
        else 2
        if encoding.startswith("utf-16-")
        else 1
    )
    return encoding, bom_length, width


def _physical_lines(
    data: bytes, codec: str, start: int, width: int, allow_bad_utf8: bool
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
        valid = True
        try:
            text = data[start:content_end].decode(codec)
        except UnicodeDecodeError:
            indicator = data[start : start + 1]
            if not allow_bad_utf8 or indicator not in (b" ", b"-", b"+"):
                raise ValueError("Cannot decode physical patch line") from None
            # Only the counted hunk grammar may consume this undecodable record.
            text = indicator.decode("ascii")
            valid = False
        lines.append(text)
        extents.append(
            _PhysicalLine(ByteRange(start, end), start + width, terminator, valid)
        )
        start = end
    return lines, extents


def _incremental_lines(
    data: bytes, codec: str
) -> tuple[list[str], list[_PhysicalLine]]:
    lines: list[str] = []
    extents: list[_PhysicalLine] = []
    characters: list[str] = []
    start = first_end = last_end = 0
    physical_cr = False
    try:
        b"".decode(codec)
        lf, cr = "\n".encode(codec), "\r".encode(codec)
        if len(lf) != 1 or len(cr) != 1:
            raise ValueError("Patch encoding does not preserve physical LF framing")
        decoder = codecs.getincrementaldecoder(codec)(errors="strict")
        for end, octet in enumerate(data, 1):
            character = decoder.decode(bytes((octet,)))
            if not character:
                continue
            if len(character) != 1:
                raise ValueError(
                    "Patch encoding has ambiguous character byte boundaries"
                )
            if "\ud800" <= character <= "\udfff":
                raise ValueError("Patch encoding produced a non-Unicode scalar")
            if character == "\n":
                if data[last_end:end] != lf:
                    raise ValueError(
                        "Patch encoding does not preserve physical LF framing"
                    )
                if physical_cr:
                    characters.pop()
                lines.append("".join(characters))
                extents.append(
                    _PhysicalLine(
                        ByteRange(start, end),
                        first_end,
                        "crlf" if physical_cr else "lf",
                    )
                )
                characters.clear()
                start = first_end = end
            else:
                if not characters:
                    first_end = end
                characters.append(character)
            physical_cr = character == "\r" and data[last_end:end] == cr
            last_end = end
        if decoder.decode(b"", final=True) or last_end != len(data):
            raise ValueError("Patch encoding has ambiguous final byte boundaries")
        if characters:
            lines.append("".join(characters))
            extents.append(_PhysicalLine(ByteRange(start, last_end), first_end, "none"))
    except (UnicodeError, LookupError):
        raise ValueError("Cannot map patch bytes with the selected encoding") from None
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


def _path(raw: str, git: bool) -> str:
    try:
        return _path_octets(raw, git).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Undecodable quoted patch path") from None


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


def _side_path(raw: str, prefix: str, git: bool) -> str | None:
    if raw == "/dev/null":
        return None
    path = _path(raw, git)
    if git:
        if not path.startswith(prefix) or len(path) == len(prefix):
            raise ValueError("Invalid Git side path")
        return path[len(prefix) :]
    return path


def _marker_path(raw: str, prefix: str, git: bool) -> str | None:
    # The tab is a separator; ordinary spaces in paths are meaningful.
    return _side_path(raw.split("\t", 1)[0], prefix, git)


def _pair_splits(raw: str, separator: str) -> Iterator[tuple[str, str]]:
    start = 0
    while (split := raw.find(separator, start)) != -1:
        # A filename ending in " and" can share a space with the separator.
        start = split + 1
        yield raw[:split], raw[split + len(separator) :]


def _pairs(raw: str, separator: str) -> set[tuple[str | None, str | None]]:
    candidates: set[tuple[str | None, str | None]] = set()
    for left, right in _pair_splits(raw, separator):
        try:
            old = _side_path(left, "a/", True)
            new = _side_path(right, "b/", True)
        except ValueError:
            continue
        candidates.add((old, new))
    if not candidates:
        raise ValueError("Unrecognized Git path pair")
    return candidates


_HUNK = re.compile(
    r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?:[ \t].*)?"
)
_NO_NEWLINE = "\\ No newline at end of file"


@dataclass(frozen=True)
class _CountedHunk:
    starts: tuple[int, int]
    counts: tuple[int, int]
    events: list[tuple[Operation, int, int | None]]


_OPERATIONS: dict[str, Operation] = {" ": "context", "-": "remove", "+": "add"}


def _hunk_evidence(
    patch: _EvidenceInput,
    hunks: list[_CountedHunk],
    start: int,
    end: int,
    *,
    gitlink: bool,
) -> tuple[tuple[HunkEvidence, ...], bool]:
    body_lines = {index for hunk in hunks for _, index, _ in hunk.events}
    undecodable = any(not patch.lines[index].valid for index in body_lines)
    framing_reason = None
    if patch.settings.framing == "decoded":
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
            elif not line.valid:
                source_reason = "undecodable_hunk_payload"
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
    return tuple(result), undecodable


def _hunk(
    lines: list[str], i: int, hunks: list[_CountedHunk] | None = None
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
        if hunks is not None:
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
            if hunks is not None:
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
    if hunks is not None:
        hunks.append(_CountedHunk(starts, (old_count, new_count), events))
    return i, blocks, starts, ends


_MODE = re.compile(r"(old mode|new mode|new file mode|deleted file mode) ([0-7]{6})")
_INDEX = re.compile(r"index ([^ .]+)\.\.([^ .]+)(?: ([0-7]{6}))?")
_SIMILARITY = re.compile(r"(similarity|dissimilarity) index ([0-9]{1,2}|100)%")


def _identifies_empty_file(labels: tuple[str, str] | None, added: bool) -> bool:
    if labels is None:
        return False
    absent, present = labels if added else labels[::-1]
    # Only the full Git empty-blob IDs distinguish an empty file from a missing body.
    return present in (
        "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
        "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
    ) and absent == "0" * len(present)


_EMPTY_BLOBS = {
    "sha1": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    "sha256": "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
}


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


def _evidence_empty_file(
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
        and present.raw.lower() == _EMPTY_BLOBS[present.algorithm]
    )


def _section(
    lines: list[str],
    i: int,
    ordinal: int,
    patch: _EvidenceInput | None = None,
) -> tuple[int, SectionFacts | SectionEvidence, tuple[HunkEvidence, ...]]:
    start = i
    hunks: list[_CountedHunk] | None = [] if patch is not None else None
    git = lines[i].startswith("diff --git ")
    candidates: set[tuple[str | None, str | None]] = set()
    evidence_pairs: list[_LabelPair] = []
    if git:
        pair_text = lines[i][len("diff --git ") :]
        if patch is None:
            candidates = {
                (old, new)
                for old, new in _pairs(pair_text, " ")
                if old is not None and new is not None
            }
        else:
            evidence_pairs = _label_pairs(pair_text, " ")
        i += 1
    modes: dict[str, str] = {}
    extended: dict[str, str] = {}
    evidence_extended: dict[str, _Label] = {}
    index_mode: str | None = None
    index_labels: tuple[str, str] | None = None
    similarity: int | None = None
    markers: tuple[str | None, str | None] | None = None
    evidence_markers: _LabelPair | None = None
    binary_paths: set[tuple[str | None, str | None]] = set()
    evidence_binary: list[_LabelPair] = []
    binary = False
    edits: list[EditBlock] = []
    last_ends: tuple[int, int] | None = None
    nonempty_old = nonempty_new = False
    absent_side_gap = False

    while i < len(lines):
        line = lines[i]
        if line.startswith("diff "):
            break
        if patch is not None:
            if not patch.lines[i].valid:
                raise ValueError("Cannot decode structural patch line")
            if line in ("", "-- "):
                break
        if line.startswith("--- "):
            if markers is not None or last_ends is not None or binary:
                if git:
                    raise ValueError("Missing Git section boundary or overlong hunk")
                break
            if i + 1 == len(lines) or not lines[i + 1].startswith("+++ "):
                raise ValueError("Unpaired unified file markers")
            if patch is None:
                markers = (
                    _marker_path(line[4:], "a/", git),
                    _marker_path(lines[i + 1][4:], "b/", git),
                )
            else:
                if not patch.lines[i + 1].valid:
                    raise ValueError("Cannot decode structural patch line")
                old_marker = _label(line[4:].split("\t", 1)[0], git, marker=True)
                new_marker = _label(
                    lines[i + 1][4:].split("\t", 1)[0], git, marker=True
                )
                evidence_markers = old_marker, new_marker
                markers = (
                    old_marker.spelling.raw if old_marker.octets is not None else None,
                    new_marker.spelling.raw if new_marker.octets is not None else None,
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
                markers[0] is None and starts[1] != previous_ends[1]
            ) or (markers[1] is None and starts[0] != previous_ends[0])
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
            if name in extended or name in evidence_extended:
                raise ValueError("Repeated Git path metadata")
            if patch is None:
                extended[name] = _path(path, True)
            else:
                evidence_extended[name] = _label(path, True)
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            labels = line[len("Binary files ") : -len(" differ")]
            if patch is None:
                binary_paths = _pairs(labels, " and ")
            else:
                evidence_binary = _label_pairs(labels, " and ", marker=True)
            binary = True
        elif line == "GIT binary patch":
            binary = True
            i += 1
            i = _binary_body(lines, i, strict=patch is not None)
            break
        else:
            raise ValueError("Unrecognized Git section metadata")
        i += 1

    kind: SectionKind = "modify"
    old_mode = modes.get("old mode", modes.get("deleted file mode", index_mode))
    new_mode = modes.get("new mode", modes.get("new file mode", index_mode))
    added = "new file mode" in modes or (markers is not None and markers[0] is None)
    deleted = "deleted file mode" in modes or (
        markers is not None and markers[1] is None
    )
    if binary_paths:
        absent = {(old is None, new is None) for old, new in binary_paths}
        if len(absent) == 1:
            missing_old, missing_new = next(iter(absent))
            added |= missing_old
            deleted |= missing_new
    if evidence_binary:
        evidence_binary = [
            (old, new)
            for old, new in evidence_binary
            if (not added or old.octets is None) and (not deleted or new.octets is None)
        ]
        original = {(old.octets, new.octets) for old, new in evidence_pairs}
        original_old = {old for old, _ in original}
        original_new = {new for _, new in original}
        matching_binary = [
            (old, new)
            for old, new in evidence_binary
            if (old.octets, new.octets) in original
            or (old.octets is None and new.octets in original_new)
            or (new.octets is None and old.octets in original_old)
        ]
        if matching_binary:
            evidence_binary = matching_binary
        presence = {
            (old.octets is None, new.octets is None) for old, new in evidence_binary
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
        added != (markers[0] is None) or deleted != (markers[1] is None)
    ):
        raise ValueError("Conflicting absent-side markers")
    if (added and nonempty_old) or (deleted and nonempty_new):
        raise ValueError("Hunk has nonempty coordinates on an absent side")
    if patch is not None and absent_side_gap:
        raise ValueError("Hunk coordinates have a gap in an addition or deletion")
    if index_mode is not None and any(mode != index_mode for mode in modes.values()):
        raise ValueError("Conflicting Git modes")
    if ("old mode" in modes) != ("new mode" in modes):
        raise ValueError("Unpaired Git mode change")

    if extended:
        operation = "rename" if "rename from" in extended else "copy"
        if (
            set(extended) != {f"{operation} from", f"{operation} to"}
            or added
            or deleted
        ):
            raise ValueError("Unpaired or conflicting Git path metadata")
        pair = (extended[f"{operation} from"], extended[f"{operation} to"])
        if pair[0] == pair[1]:
            raise ValueError("Git rename or copy has identical paths")
        candidates.intersection_update({pair})
        kind = "rename" if operation == "rename" else "copy"

    extended_labels: _LabelPair | None = None
    if evidence_extended:
        operation = "rename" if "rename from" in evidence_extended else "copy"
        old_key, new_key = f"{operation} from", f"{operation} to"
        if set(evidence_extended) != {old_key, new_key} or added or deleted:
            raise ValueError("Unpaired or conflicting Git path metadata")
        extended_labels = evidence_extended[old_key], evidence_extended[new_key]
        if extended_labels[0].octets == extended_labels[1].octets:
            raise ValueError("Git rename or copy has identical paths")
        kind = "rename" if operation == "rename" else "copy"

    old = new = None
    if patch is not None:
        old, new = _evidence_paths(
            evidence_pairs,
            evidence_markers,
            evidence_binary,
            extended_labels,
            patch.settings.paths,
            added,
            deleted,
        )
        old_path, new_path = old.path, new.path
    elif git:
        if (
            added
            or deleted
            or (not extended and markers is None and not binary_paths and not binary)
        ):
            candidates = {pair for pair in candidates if pair[0] == pair[1]}
        if markers is not None:
            candidates = {
                pair
                for pair in candidates
                if _present_pair(pair, added, deleted) == markers
            }
        if binary_paths:
            candidates = {
                pair
                for pair in candidates
                if _present_pair(pair, added, deleted) in binary_paths
            }
        if len(candidates) != 1:
            raise ValueError("Ambiguous or conflicting Git section paths")
        old_path, new_path = _present_pair(next(iter(candidates)), added, deleted)
    elif markers is not None:
        old_path, new_path = markers
    else:
        raise ValueError("Unrecognized comparison section")

    if added:
        kind, old_mode = "add", None
    elif deleted:
        kind, new_mode = "delete", None
    elif kind == "modify" and old_mode != new_mode and not edits and not binary:
        kind = "mode"

    if patch is None and old_path is None and new_path is None:
        raise ValueError("Section has no source paths")
    if last_ends is None and not binary and not (git and kind != "modify"):
        raise ValueError("Section has no recognized changes")
    change_kind = kind
    old_label = new_label = None
    if patch is not None and index_labels is not None:
        declared = patch.settings.git_object_format
        old_label = classify_git_label(index_labels[0], declared, not added, old_mode)
        new_label = classify_git_label(index_labels[1], declared, not deleted, new_mode)
    reason = None
    if "160000" in (old_mode, new_mode):
        kind, reason = "unsupported", "unsupported_gitlink"
    elif binary:
        reason = "binary"
    else:
        if absent_side_gap:
            raise ValueError("Hunk coordinates have a gap in an addition or deletion")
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
            and not (
                _identifies_empty_file(index_labels, added)
                if patch is None
                else _evidence_empty_file(old_label, new_label, added)
            )
        ):
            kind, reason = "unsupported", "unconfirmed_empty_file"
    if patch is not None:
        assert old is not None and new is not None and hunks is not None
        events, undecodable = _hunk_evidence(
            patch, hunks, start, i, gitlink=reason == "unsupported_gitlink"
        )
        coordinate_status: Literal["available", "unavailable"] = (
            "available" if reason is None else "unavailable"
        )
        if undecodable and reason is None:
            kind, reason = "unsupported", "undecodable_hunk_payload"
        span = patch.span(start, i)
        section = SectionEvidence(
            ordinal,
            span,
            hashlib.sha256(memoryview(patch.data)[span.start : span.end]).hexdigest(),
            kind,
            change_kind,
            old,
            new,
            old_mode,
            new_mode,
            binary,
            old_label,
            new_label,
            coordinate_status,
            "available" if reason is None else "unavailable",
            reason,
            tuple(edits) if coordinate_status == "available" else None,
        )
        return i, section, events
    facts = SectionFacts(
        ordinal,
        kind,
        old_path,
        new_path,
        old_mode,
        new_mode,
        binary,
        "unavailable" if reason else "available",
        reason,
        None if reason else edits,
    )
    return i, facts, ()


def _present_pair(
    pair: tuple[str | None, str | None], added: bool, deleted: bool
) -> tuple[str | None, str | None]:
    return None if added else pair[0], None if deleted else pair[1]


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


def _binary_body(lines: list[str], i: int, *, strict: bool) -> int:
    blocks = 0
    while i < len(lines) and re.fullmatch(r"(?:literal|delta) [0-9]+", lines[i]):
        blocks += 1
        if strict and blocks > 2:
            raise ValueError("Too many blocks in Git binary patch")
        i += 1
        start = i
        while i < len(lines) and lines[i] and not lines[i].startswith("diff "):
            valid = (
                _valid_binary_record(lines[i])
                if strict
                else re.fullmatch(r"[A-Za-z][!-~]+", lines[i]) is not None
            )
            if not valid:
                raise ValueError("Malformed Git binary patch body")
            i += 1
        if i == start:
            raise ValueError("Empty Git binary patch body")
        if i < len(lines) and lines[i] == "":
            i += 1
        elif strict:
            raise ValueError("Missing blank terminator in Git binary patch")
    if not blocks:
        raise ValueError("Missing Git binary patch body")
    return i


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


def extract_comparison(data: bytes, encoding: str = "auto") -> ComparisonFacts:
    """Parse the exact bytes independently of the live view and its filters."""
    text, settings = _decode(data, encoding)
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()
    i = _preamble_end(lines)

    sections: list[SectionFacts] = []
    while i < len(lines):
        if not lines[i].startswith(("diff --git ", "--- ")):
            raise ValueError("Unrecognized or unsupported comparison section boundary")
        i, section, _ = _section(lines, i, len(sections) + 1)
        assert isinstance(section, SectionFacts)
        sections.append(section)
    if data and not sections:
        raise ValueError("Nonempty input has no comparison sections")
    return ComparisonFacts(
        hashlib.sha256(data).hexdigest(),
        PARSER_COMPATIBILITY,
        settings,
        sections,
        sum(section.kind == "unsupported" for section in sections),
    )


_GIT_SHOW_COMMIT = re.compile(r"commit [0-9a-fA-F]{3,64}(?: \(.*\))?")
_GIT_SIGNATURE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9]+)*")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_MODE_RE = re.compile(r"[0-7]{6}")
_CHANGE_KINDS = ("add", "delete", "modify", "rename", "copy", "mode")
_SECTION_KINDS = (*_CHANGE_KINDS, "unsupported")
_UNRESOLVED_REASONS = (
    "unknown_path_semantics",
    "invalid_prefix",
    "ambiguous_paths",
    "conflicting_paths",
    "undecodable_path",
)
_GAP_REASONS = {
    "bom": "encoding_signature",
    "preamble": "git_show_preamble",
    "signature": "git_mail_signature",
    "unassigned": "blank_outside_section",
}
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _validate_codec(name: Any, context: str) -> None:
    if not isinstance(name, str) or name == "utf-7":
        raise ValueError(f"Invalid {context} in evidence")
    try:
        if codecs.lookup(name).name != name:
            raise LookupError
        b"".decode(name)
    except (LookupError, UnicodeError):
        raise ValueError(f"Invalid {context} in evidence") from None


def _validate_evidence_settings(
    settings: EvidenceSettings, patch_length: int | None = None
) -> None:
    if not isinstance(settings, EvidenceSettings):
        raise TypeError("Invalid evidence settings")
    _validate_codec(settings.encoding, "patch encoding")
    _validate_codec(settings.line_encoding, "line encoding")
    if settings.decoding_policy not in ("auto", "explicit"):
        raise ValueError("Invalid decoding policy in evidence")
    if settings.paths not in ("git", "literal", "unknown"):
        raise ValueError("Invalid path semantics in evidence")
    if settings.git_object_format not in ("sha1", "sha256", "unknown"):
        raise ValueError("Invalid Git object format in evidence")
    expected_line: tuple[str, ...]
    if settings.encoding == "utf-8-sig":
        expected_line = ("utf-8",)
    elif settings.encoding in ("utf-16", "utf-32"):
        expected_line = (f"{settings.encoding}-le", f"{settings.encoding}-be")
    else:
        expected_line = (settings.encoding,)
    if settings.line_encoding not in expected_line:
        raise ValueError("Inconsistent line encoding in evidence")
    bom = _BOMS.get(settings.line_encoding)
    allowed_boms = (0, len(bom)) if bom is not None else (0,)
    if type(settings.bom_length) is not int or settings.bom_length not in allowed_boms:
        raise ValueError("Invalid BOM length in evidence")
    if patch_length is not None and settings.bom_length > patch_length:
        raise ValueError("BOM length exceeds patch length in evidence")
    expected_framing: Literal["ascii-compatible", "decoded"] = (
        "ascii-compatible"
        if settings.line_encoding in ("utf-8", "iso8859-1", "ascii")
        else "decoded"
    )
    if settings.framing != expected_framing:
        raise ValueError("Invalid framing capability in evidence")
    if expected_framing == "decoded" and not settings.line_encoding.startswith(
        ("utf-16-", "utf-32-")
    ):
        try:
            lf = "\n".encode(settings.line_encoding)
            cr = "\r".encode(settings.line_encoding)
        except (LookupError, UnicodeError):
            raise ValueError("Invalid line encoding in evidence") from None
        if len(lf) != 1 or len(cr) != 1:
            raise ValueError("Patch encoding does not preserve physical LF framing")


def _validate_path_evidence(side: PathEvidence, paths_setting: PathSemantics) -> None:
    if not isinstance(side, PathEvidence):
        raise TypeError("Invalid path evidence")
    if type(side.present) is not bool:
        raise ValueError("Invalid side presence in evidence")
    if side.status not in ("resolved", "absent", "unresolved"):
        raise ValueError("Invalid side status in evidence")
    if (
        not isinstance(side.labels, tuple)
        or not side.labels
        or len(set(side.labels)) != len(side.labels)
    ):
        raise ValueError("Invalid path labels in evidence")
    for label in side.labels:
        if (
            not isinstance(label, PathLabel)
            or not isinstance(label.raw, str)
            or not label.raw
            or "\0" in label.raw
        ):
            raise ValueError("Invalid raw path label in evidence")
        if label.decoded is not None and (
            not isinstance(label.decoded, str)
            or not label.decoded
            or "\0" in label.decoded
        ):
            raise ValueError("Invalid decoded path label in evidence")
    if not side.present:
        if side.status != "absent" or side.path is not None or side.reason is not None:
            raise ValueError("Inconsistent absent side in evidence")
    elif side.status == "resolved":
        if (
            not isinstance(side.path, str)
            or not side.path
            or "\0" in side.path
            or side.reason is not None
        ):
            raise ValueError("Inconsistent resolved side in evidence")
    elif side.status == "unresolved":
        if side.path is not None or side.reason not in _UNRESOLVED_REASONS:
            raise ValueError("Inconsistent unresolved side in evidence")
        if side.reason == "unknown_path_semantics" and paths_setting != "unknown":
            raise ValueError("Invalid unknown-path reason in evidence")
        if side.reason == "invalid_prefix" and paths_setting != "git":
            raise ValueError("Invalid prefix reason in evidence")
    else:
        raise ValueError("Inconsistent present side status in evidence")


def _validate_section_evidence(
    section: SectionEvidence,
    ordinal: int,
    settings: EvidenceSettings,
    patch_length: int,
) -> None:
    if not isinstance(section, SectionEvidence):
        raise TypeError("Invalid section in evidence")
    if type(section.id) is not int or section.id != ordinal:
        raise ValueError("Invalid section ID in evidence")
    if (
        not isinstance(section.span, ByteRange)
        or type(section.span.start) is not int
        or type(section.span.end) is not int
        or not 0 <= section.span.start < section.span.end <= patch_length
    ):
        raise ValueError("Invalid section byte span in evidence")
    if (
        not isinstance(section.sha256, str)
        or _DIGEST_RE.fullmatch(section.sha256) is None
    ):
        raise ValueError("Invalid section digest in evidence")
    if section.kind not in _SECTION_KINDS or section.change_kind not in _CHANGE_KINDS:
        raise ValueError("Invalid section kind in evidence")
    if section.kind != "unsupported" and section.kind != section.change_kind:
        raise ValueError("Inconsistent section kind and change kind in evidence")

    _validate_path_evidence(section.old, settings.paths)
    _validate_path_evidence(section.new, settings.paths)
    if not section.old.present and not section.new.present:
        raise ValueError("Section has no present sides in evidence")
    if (section.change_kind == "add") != (
        not section.old.present and section.new.present
    ) or (section.change_kind == "delete") != (
        section.old.present and not section.new.present
    ):
        raise ValueError("Inconsistent section side presence and change kind")
    if (
        section.change_kind in ("rename", "copy")
        and section.old.status == "resolved"
        and section.new.status == "resolved"
        and section.old.path == section.new.path
    ):
        raise ValueError("Invalid rename or copy with identical resolved paths")

    for side, mode in (
        (section.old, section.old_mode),
        (section.new, section.new_mode),
    ):
        if mode is not None and (
            not side.present
            or not isinstance(mode, str)
            or _MODE_RE.fullmatch(mode) is None
        ):
            raise ValueError("Invalid section mode in evidence")
    if type(section.binary) is not bool:
        raise ValueError("Invalid binary flag in evidence")

    if (section.old_label is None) != (section.new_label is None):
        raise ValueError("Unpaired Git object labels in evidence")
    if section.old_label is not None and section.new_label is not None:
        for label, side, mode in (
            (section.old_label, section.old, section.old_mode),
            (section.new_label, section.new, section.new_mode),
        ):
            if (
                not isinstance(label, GitLabel)
                or not isinstance(label.raw, str)
                or not label.raw
                or any(char in label.raw for char in " .\0\n\r")
            ):
                raise ValueError("Invalid Git object label in evidence")
            expected = classify_git_label(
                label.raw, settings.git_object_format, side.present, mode
            )
            if label != expected:
                raise ValueError("Git object label classification mismatch in evidence")

    if section.coordinate_status not in ("available", "unavailable"):
        raise ValueError("Invalid coordinate status in evidence")
    if section.text_status not in ("available", "unavailable"):
        raise ValueError("Invalid text status in evidence")
    if "160000" in (section.old_mode, section.new_mode):
        if (
            section.kind != "unsupported"
            or section.reason != "unsupported_gitlink"
            or section.coordinate_status != "unavailable"
            or section.text_status != "unavailable"
        ):
            raise ValueError("Invalid gitlink section in evidence")
    elif section.binary:
        if (
            section.kind != section.change_kind
            or section.change_kind == "mode"
            or section.reason != "binary"
            or section.coordinate_status != "unavailable"
            or section.text_status != "unavailable"
        ):
            raise ValueError("Invalid binary section in evidence")
    elif section.reason == "unconfirmed_empty_file":
        present_mode = (
            section.new_mode if section.change_kind == "add" else section.old_mode
        )
        if (
            section.kind != "unsupported"
            or section.change_kind not in ("add", "delete")
            or section.coordinate_status != "unavailable"
            or section.text_status != "unavailable"
            or present_mode is None
            or _evidence_empty_file(
                section.old_label, section.new_label, section.change_kind == "add"
            )
        ):
            raise ValueError("Invalid unconfirmed empty-file section in evidence")
    elif section.reason == "undecodable_hunk_payload":
        if (
            section.kind != "unsupported"
            or section.change_kind == "mode"
            or section.coordinate_status != "available"
            or section.text_status != "unavailable"
            or settings.line_encoding != "utf-8"
            or settings.decoding_policy != "explicit"
        ):
            raise ValueError("Invalid undecodable hunk section in evidence")
    elif section.reason is None:
        if (
            section.kind != section.change_kind
            or section.coordinate_status != "available"
            or section.text_status != "available"
        ):
            raise ValueError("Invalid available section state in evidence")
    else:
        raise ValueError("Invalid section reason in evidence")

    if section.coordinate_status == "unavailable":
        if section.edits is not None:
            raise ValueError("Unavailable section contains edits in evidence")
    else:
        if not isinstance(section.edits, tuple):
            raise ValueError("Available section requires edits in evidence")
        ends = [0, 0]
        sides = (section.old, section.new)
        for edit in section.edits:
            if not isinstance(edit, EditBlock) or (
                edit.old is None and edit.new is None
            ):
                raise ValueError("Invalid edit block in evidence")
            for side_index, span in enumerate((edit.old, edit.new)):
                if span is None:
                    continue
                if (
                    not isinstance(span, LineRange)
                    or type(span.start_line) is not int
                    or type(span.end_line) is not int
                    or not 0 < span.start_line <= span.end_line
                ):
                    raise ValueError("Invalid line range in evidence")
                side = sides[side_index]
                other = sides[1 - side_index]
                if not side.present or span.start_line <= ends[side_index]:
                    raise ValueError("Invalid edit order or absent side in evidence")
                if not other.present and span.start_line != ends[side_index] + 1:
                    raise ValueError("Gap in added or deleted file edits in evidence")
                ends[side_index] = span.end_line
        if section.reason == "undecodable_hunk_payload" and not section.edits:
            raise ValueError("Undecodable hunk section requires edits in evidence")
        if section.change_kind == "mode":
            if (
                section.edits
                or section.old_mode is None
                or section.new_mode is None
                or section.old_mode == section.new_mode
            ):
                raise ValueError("Invalid mode-only section in evidence")
        elif section.change_kind == "modify" and not section.edits:
            raise ValueError("Modify section requires edits in evidence")
        elif section.change_kind in ("add", "delete") and not section.edits:
            if not _evidence_empty_file(
                section.old_label, section.new_label, section.change_kind == "add"
            ):
                raise ValueError("Empty add or delete lacks empty-blob evidence")
        elif (
            section.change_kind in ("rename", "copy")
            and not section.edits
            and section.old_label is not None
            and section.new_label is not None
            and section.old_label.raw != section.new_label.raw
        ):
            raise ValueError("Zero-edit rename or copy has differing Git labels")


def validate_evidence_facts(facts: EvidenceFacts) -> None:
    """Validate all semantic invariants of extracted or reopened evidence facts."""
    if not isinstance(facts, EvidenceFacts):
        raise TypeError("Invalid evidence facts")
    if type(facts.patch_length) is not int or facts.patch_length < 0:
        raise ValueError("Invalid patch length in evidence")
    if (
        not isinstance(facts.patch_sha256, str)
        or _DIGEST_RE.fullmatch(facts.patch_sha256) is None
    ):
        raise ValueError("Invalid patch digest in evidence")
    if (
        type(facts.parser_compatibility) is not int
        or facts.parser_compatibility != EVIDENCE_PARSER_COMPATIBILITY
    ):
        raise ValueError("Unsupported parser compatibility in evidence")
    _validate_evidence_settings(facts.settings, facts.patch_length)
    if not isinstance(facts.sections, tuple) or not isinstance(facts.gaps, tuple):
        raise TypeError("Invalid sections or gaps collection in evidence")
    if facts.patch_length == 0:
        if (
            facts.patch_sha256 != _EMPTY_SHA256
            or facts.sections
            or facts.gaps
            or facts.settings.bom_length != 0
        ):
            raise ValueError("Inconsistent empty comparison evidence")
        return
    if not facts.sections:
        raise ValueError("Nonempty comparison evidence requires at least one section")

    for ordinal, section in enumerate(facts.sections, 1):
        _validate_section_evidence(section, ordinal, facts.settings, facts.patch_length)
    for previous, current in itertools.pairwise(facts.sections):
        if previous.span.end > current.span.start:
            raise ValueError("Overlapping or unordered section spans in evidence")

    for gap in facts.gaps:
        if (
            not isinstance(gap, PatchGap)
            or not isinstance(gap.span, ByteRange)
            or type(gap.span.start) is not int
            or type(gap.span.end) is not int
            or not 0 <= gap.span.start < gap.span.end <= facts.patch_length
            or gap.kind not in _GAP_REASONS
            or gap.reason != _GAP_REASONS[gap.kind]
        ):
            raise ValueError("Invalid patch gap in evidence")
    for previous_gap, current_gap in itertools.pairwise(facts.gaps):
        if previous_gap.span.end > current_gap.span.start:
            raise ValueError("Overlapping or unordered gap spans in evidence")
        if (
            previous_gap.kind == "unassigned"
            and current_gap.kind == "unassigned"
            and previous_gap.span.end == current_gap.span.start
        ):
            raise ValueError("Adjacent unassigned gaps in evidence")

    bom_gaps = [gap for gap in facts.gaps if gap.kind == "bom"]
    if facts.settings.bom_length > 0:
        if (
            len(bom_gaps) != 1
            or facts.gaps[0] != bom_gaps[0]
            or bom_gaps[0].span != ByteRange(0, facts.settings.bom_length)
        ):
            raise ValueError("Inconsistent BOM gap accounting in evidence")
    elif bom_gaps:
        raise ValueError("Unexpected BOM gap in evidence")

    preamble_gaps = [gap for gap in facts.gaps if gap.kind == "preamble"]
    if len(preamble_gaps) > 1 or (
        preamble_gaps and preamble_gaps[0].span.start != facts.settings.bom_length
    ):
        raise ValueError("Inconsistent preamble gap in evidence")

    signature_gaps = [gap for gap in facts.gaps if gap.kind == "signature"]
    if len(signature_gaps) > 1 or (
        signature_gaps
        and (
            signature_gaps[0].span.end != facts.patch_length
            or signature_gaps[0].span.start < facts.sections[-1].span.end
        )
    ):
        raise ValueError("Inconsistent signature gap in evidence")

    spans = sorted(
        [section.span for section in facts.sections] + [gap.span for gap in facts.gaps],
        key=lambda item: (item.start, item.end),
    )
    if spans[0].start != 0 or spans[-1].end != facts.patch_length:
        raise ValueError("Incomplete byte coverage in evidence")
    for first_span, next_span in itertools.pairwise(spans):
        if first_span.end != next_span.start:
            raise ValueError("Noncontiguous or overlapping byte coverage in evidence")


def _extract_evidence_with_settings(
    data: bytes, settings: EvidenceSettings
) -> ComparisonEvidence:
    codec = settings.line_encoding
    bom_length = settings.bom_length
    width = (
        4 if codec.startswith("utf-32-") else 2 if codec.startswith("utf-16-") else 1
    )
    ascii_compatible = settings.framing == "ascii-compatible"
    if width > 1 or ascii_compatible:
        lines, extents = _physical_lines(
            data,
            codec,
            bom_length,
            width,
            codec == "utf-8" and settings.decoding_policy == "explicit",
        )
    else:
        lines, extents = _incremental_lines(data, codec)
    patch = _EvidenceInput(data, settings, extents)
    gaps: list[PatchGap] = []
    if bom_length:
        gaps.append(PatchGap(ByteRange(0, bom_length), "bom", "encoding_signature"))
    i = _preamble_end(lines) if lines and _GIT_SHOW_COMMIT.fullmatch(lines[0]) else 0
    if i:
        gaps.append(PatchGap(patch.span(0, i), "preamble", "git_show_preamble"))

    sections: list[SectionEvidence] = []
    hunks: list[tuple[HunkEvidence, ...]] = []
    while i < len(lines):
        if lines[i] == "":
            start = i
            while i < len(lines) and lines[i] == "":
                i += 1
            gaps.append(
                PatchGap(patch.span(start, i), "unassigned", "blank_outside_section")
            )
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
            gaps.append(
                PatchGap(patch.span(i, len(lines)), "signature", "git_mail_signature")
            )
            break
        if not extents[i].valid or not lines[i].startswith(("diff --git ", "--- ")):
            raise ValueError("Unrecognized or unsupported comparison section boundary")
        i, section, events = _section(lines, i, len(sections) + 1, patch)
        assert isinstance(section, SectionEvidence)
        sections.append(section)
        hunks.append(events)
    if data and not sections:
        raise ValueError("Nonempty input has no comparison sections")
    facts = EvidenceFacts(
        len(data),
        hashlib.sha256(data).hexdigest(),
        EVIDENCE_PARSER_COMPATIBILITY,
        settings,
        tuple(sections),
        tuple(gaps),
    )
    validate_evidence_facts(facts)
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
    selection = _encoding(data, encoding)
    codec, bom_length, _ = _line_encoding(data, selection.encoding)
    ascii_compatible = codec in ("utf-8", "iso8859-1", "ascii")
    settings = EvidenceSettings(
        selection.encoding,
        selection.decoding_policy,
        codec,
        bom_length,
        "ascii-compatible" if ascii_compatible else "decoded",
        paths,
        git_object_format,
    )
    return _extract_evidence_with_settings(data, settings)


def replay_evidence(data: bytes, settings: EvidenceSettings) -> ComparisonEvidence:
    """Re-extract evidence deterministically from recorded settings without re-detection."""
    if not isinstance(data, bytes):
        raise TypeError("Patch evidence requires immutable bytes")
    _validate_evidence_settings(settings, len(data))

    if settings.encoding in ("utf-16", "utf-32"):
        le_bom = _BOMS[f"{settings.encoding}-le"]
        be_bom = _BOMS[f"{settings.encoding}-be"]
        if data.startswith(le_bom):
            if settings.line_encoding != f"{settings.encoding}-le" or (
                settings.bom_length != len(le_bom)
            ):
                raise ValueError("Recorded encoding recipe does not match patch BOM")
        elif data.startswith(be_bom):
            if settings.line_encoding != f"{settings.encoding}-be" or (
                settings.bom_length != len(be_bom)
            ):
                raise ValueError("Recorded encoding recipe does not match patch BOM")
        elif settings.bom_length != 0:
            raise ValueError("Recorded BOM length does not match patch bytes")
    else:
        bom = _BOMS.get(settings.line_encoding)
        expected_bom = len(bom) if bom is not None and data.startswith(bom) else 0
        if settings.bom_length != expected_bom:
            raise ValueError("Recorded BOM length does not match patch bytes")

    if settings.decoding_policy == "auto":
        if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            if settings.encoding != "utf-32":
                raise ValueError("Recorded auto encoding does not match UTF-32 BOM")
        elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            if settings.encoding != "utf-16":
                raise ValueError("Recorded auto encoding does not match UTF-16 BOM")
        elif data.startswith(codecs.BOM_UTF8):
            if settings.encoding != "utf-8-sig":
                raise ValueError("Recorded auto encoding does not match UTF-8 BOM")
        elif settings.encoding != "utf-8":
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                raise ValueError(
                    "Recorded auto non-UTF-8 encoding is irreproducible for UTF-8 patch"
                )

    return _extract_evidence_with_settings(data, settings)
