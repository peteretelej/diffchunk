"""Extract source coordinates and metadata from one unfiltered patch snapshot."""

import codecs
import hashlib
import re
from dataclasses import dataclass
from typing import Literal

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


def _decode(data: bytes, requested: str) -> tuple[str, ExtractionSettings]:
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
                return data.decode("utf-8"), ExtractionSettings("utf-8", "auto")
            except UnicodeDecodeError:
                detection = chardet.detect(data, exclude_encodings=["utf-7"])
                detected = detection.get("encoding")
                if not detected or detection.get("confidence", 0) <= 0.7:
                    raise ValueError("Cannot determine patch encoding") from None
                requested = detected
    try:
        encoding = codecs.lookup(requested).name
        if encoding == "utf-7":
            raise ValueError("UTF-7 patch encoding is unsupported")
        text = data.decode(encoding).removeprefix("\ufeff")
        text.encode("utf-8")
    except (UnicodeError, LookupError):
        raise ValueError("Cannot decode patch with the selected encoding") from None
    return text, ExtractionSettings(encoding, "auto" if auto else "explicit")


_QUOTED_PATH = re.compile(r'"(?:[^"\\]|\\(?:[abfnrtv"\\]|[0-3][0-7]{2}))*"')
_ESCAPE = re.compile(r"(?:\\[0-3][0-7]{2})+|\\.")
_ESCAPES = dict(zip('abfnrtv"\\', '\a\b\f\n\r\t\v"\\'))


def _path(raw: str, git: bool) -> str:
    if raw.startswith('"'):
        if not _QUOTED_PATH.fullmatch(raw):
            raise ValueError("Invalid quoted patch path")

        def unescape(match: re.Match[str]) -> str:
            value = match[0]
            if value[1].isdigit():
                octets = bytes(int(code, 8) for code in value[1:].split("\\"))
                try:
                    return octets.decode("utf-8")
                except UnicodeDecodeError:
                    raise ValueError("Undecodable quoted patch path") from None
            return _ESCAPES[value[1]]

        raw = _ESCAPE.sub(unescape, raw[1:-1])
    elif git and any(char in raw for char in '"\\\a\b\f\n\r\t\v'):
        raise ValueError("Invalid unquoted Git path")
    if not raw or "\0" in raw:
        raise ValueError("Invalid patch path")
    return raw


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


def _pairs(raw: str, separator: str) -> set[tuple[str | None, str | None]]:
    candidates: set[tuple[str | None, str | None]] = set()
    start = 0
    while (split := raw.find(separator, start)) != -1:
        # A filename ending in " and" can share a space with the separator.
        start = split + 1
        try:
            old = _side_path(raw[:split], "a/", True)
            new = _side_path(raw[split + len(separator) :], "b/", True)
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


def _hunk(
    lines: list[str], i: int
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
    while old < old_end or new < new_end:
        if i == len(lines):
            raise ValueError("Short hunk body")
        line = lines[i]
        prefix = line[:1]
        if line == _NO_NEWLINE and previous_body:
            previous_body = False
        elif prefix in (" ", "-", "+"):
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
        else:
            raise ValueError("Malformed or short hunk body")
        i += 1
    if i < len(lines) and lines[i] == _NO_NEWLINE and previous_body:
        i += 1
    finish_block()
    if not blocks:
        raise ValueError("Text hunk has no additions or deletions")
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


def _section(lines: list[str], i: int, ordinal: int) -> tuple[int, SectionFacts]:
    git = lines[i].startswith("diff --git ")
    candidates: set[tuple[str | None, str | None]] = set()
    if git:
        candidates = {
            (old, new)
            for old, new in _pairs(lines[i][len("diff --git ") :], " ")
            if old is not None and new is not None
        }
        i += 1
    modes: dict[str, str] = {}
    extended: dict[str, str] = {}
    index_mode: str | None = None
    index_labels: tuple[str, str] | None = None
    similarity: int | None = None
    markers: tuple[str | None, str | None] | None = None
    binary_paths: set[tuple[str | None, str | None]] = set()
    binary = False
    edits: list[EditBlock] = []
    last_ends: tuple[int, int] | None = None
    nonempty_old = nonempty_new = False
    absent_side_gap = False

    while i < len(lines):
        line = lines[i]
        if line.startswith("diff "):
            break
        if line.startswith("--- "):
            if markers is not None or last_ends is not None or binary:
                if git:
                    raise ValueError("Missing Git section boundary or overlong hunk")
                break
            if i + 1 == len(lines) or not lines[i + 1].startswith("+++ "):
                raise ValueError("Unpaired unified file markers")
            markers = (
                _marker_path(line[4:], "a/", git),
                _marker_path(lines[i + 1][4:], "b/", git),
            )
            i += 2
            continue
        if line.startswith("@@") and markers is not None and not binary:
            i, blocks, starts, ends = _hunk(lines, i)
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
            if name in extended:
                raise ValueError("Repeated Git path metadata")
            extended[name] = _path(path, True)
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            binary_paths = _pairs(line[len("Binary files ") : -len(" differ")], " and ")
            binary = True
        elif line == "GIT binary patch":
            binary = True
            i += 1
            i = _binary_body(lines, i)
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

    if git:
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

    if old_path is None and new_path is None:
        raise ValueError("Section has no source paths")
    if last_ends is None and not binary and not (git and kind != "modify"):
        raise ValueError("Section has no recognized changes")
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
            and not _identifies_empty_file(index_labels, added)
        ):
            kind, reason = "unsupported", "unconfirmed_empty_file"
    return i, SectionFacts(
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


def _present_pair(
    pair: tuple[str | None, str | None], added: bool, deleted: bool
) -> tuple[str | None, str | None]:
    return None if added else pair[0], None if deleted else pair[1]


def _binary_body(lines: list[str], i: int) -> int:
    blocks = 0
    while i < len(lines) and re.fullmatch(r"(?:literal|delta) [0-9]+", lines[i]):
        blocks += 1
        i += 1
        start = i
        while i < len(lines) and lines[i] and not lines[i].startswith("diff "):
            if not re.fullmatch(r"[A-Za-z][!-~]+", lines[i]):
                raise ValueError("Malformed Git binary patch body")
            i += 1
        if i == start:
            raise ValueError("Empty Git binary patch body")
        if i < len(lines) and lines[i] == "":
            i += 1
    if not blocks:
        raise ValueError("Missing Git binary patch body")
    return i


def extract_comparison(data: bytes, encoding: str = "auto") -> ComparisonFacts:
    """Parse the exact bytes independently of the live view and its filters."""
    text, settings = _decode(data, encoding)
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()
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

    sections: list[SectionFacts] = []
    while i < len(lines):
        if not lines[i].startswith(("diff --git ", "--- ")):
            raise ValueError("Unrecognized or unsupported comparison section boundary")
        i, section = _section(lines, i, len(sections) + 1)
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
