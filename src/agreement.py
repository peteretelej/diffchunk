"""Check one verified diff section against caller-supplied complete source sides."""

import hashlib
import os
import stat
from dataclasses import dataclass
from typing import Literal

from .comparison import ComparisonEvidence, GitLabel, HunkEvidence, SectionEvidence

SideStatus = Literal["present", "absent", "unavailable"]
TransformationStatus = Literal["agreement", "mismatch", "insufficient_evidence"]
BlobStatus = Literal["match", "mismatch", "unavailable"]

_EMPTY_BLOBS = {
    "sha1": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    "sha256": "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
}


@dataclass(frozen=True)
class SuppliedSide:
    status: SideStatus
    content: bytes | None = None
    reason: str | None = None


@dataclass(frozen=True)
class SideSummary:
    status: SideStatus
    byte_length: int | None
    sha256: str | None
    reason: str | None


@dataclass(frozen=True)
class TransformationResult:
    status: TransformationStatus
    reason: str | None = None


@dataclass(frozen=True)
class GitBlobResult:
    status: BlobStatus
    algorithm: Literal["sha1", "sha256"] | None = None
    expected: str | None = None
    actual: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class SectionAgreement:
    section_id: int
    old_side: SideSummary
    new_side: SideSummary
    transformation: TransformationResult
    old_blob: GitBlobResult
    new_blob: GitBlobResult


def supplied_present(content: bytes) -> SuppliedSide:
    if not isinstance(content, bytes):
        raise TypeError("Supplied source content must be bytes")
    return SuppliedSide("present", content, None)


def supplied_absent() -> SuppliedSide:
    return SuppliedSide("absent", None, None)


def supplied_unavailable(reason: str) -> SuppliedSide:
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Unavailability reason must be a non-empty string")
    return SuppliedSide("unavailable", None, reason)


def read_supplied_side(file_path: str | None, absent: bool) -> SuppliedSide:
    """Read one explicitly supplied side once in binary mode without path discovery."""
    if file_path is not None and absent:
        raise ValueError("Cannot combine a source file with absence on the same side")
    if absent:
        return supplied_absent()
    if file_path is None:
        return supplied_unavailable("not_supplied")
    if not isinstance(file_path, str) or not file_path.strip() or "\0" in file_path:
        return supplied_unavailable("invalid_source_path")

    expanded = os.path.expanduser(file_path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(expanded, flags)
    except FileNotFoundError:
        return supplied_unavailable("source_not_found")
    except IsADirectoryError:
        return supplied_unavailable("source_not_regular_file")
    except PermissionError:
        if os.path.isdir(expanded):
            return supplied_unavailable("source_not_regular_file")
        return supplied_unavailable("source_unreadable")
    except OSError:
        return supplied_unavailable("source_unreadable")

    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return supplied_unavailable("source_not_regular_file")
            return supplied_present(handle.read())
    except OSError:
        return supplied_unavailable("source_unreadable")


def _summarize_side(side: SuppliedSide) -> SideSummary:
    if not isinstance(side, SuppliedSide):
        raise TypeError("Expected SuppliedSide")
    if side.status == "present":
        if not isinstance(side.content, bytes):
            raise ValueError("Present side requires bytes content")
        return SideSummary(
            "present",
            len(side.content),
            hashlib.sha256(side.content).hexdigest(),
            None,
        )
    if side.content is not None:
        raise ValueError("Absent or unavailable side must not carry content")
    if side.status == "absent":
        return SideSummary("absent", None, None, None)
    if side.status == "unavailable":
        return SideSummary(
            "unavailable", None, None, side.reason or "source_side_unavailable"
        )
    raise ValueError(f"Unsupported side status: {side.status}")


def git_blob_digest(content: bytes, algorithm: Literal["sha1", "sha256"]) -> str:
    """Compute a standard Git blob digest over exact raw content bytes."""
    if not isinstance(content, bytes):
        raise TypeError("Git blob content must be bytes")
    if algorithm not in ("sha1", "sha256"):
        raise ValueError(f"Unsupported Git blob algorithm: {algorithm}")
    hasher = hashlib.new(algorithm)
    hasher.update(f"blob {len(content)}\0".encode("ascii"))
    hasher.update(content)
    return hasher.hexdigest()


def check_git_blob(label: GitLabel | None, side: SuppliedSide) -> GitBlobResult:
    """Compare one side's full Git blob label directly against exact supplied bytes."""
    if label is None:
        return GitBlobResult(
            "unavailable", None, None, None, "missing_git_object_label"
        )
    if label.status != "full" or label.algorithm not in ("sha1", "sha256"):
        return GitBlobResult(
            "unavailable",
            None,
            None,
            None,
            label.reason or f"git_label_{label.status}",
        )
    expected = label.raw.lower()
    if side.status == "absent":
        return GitBlobResult(
            "unavailable", label.algorithm, expected, None, "source_side_absent"
        )
    if side.status != "present" or side.content is None:
        return GitBlobResult(
            "unavailable",
            label.algorithm,
            expected,
            None,
            side.reason or "source_side_unavailable",
        )
    try:
        actual = git_blob_digest(side.content, label.algorithm)
    except ValueError:
        return GitBlobResult(
            "unavailable",
            label.algorithm,
            expected,
            None,
            "unsupported_digest_algorithm",
        )
    if actual == expected:
        return GitBlobResult("match", label.algorithm, expected, actual, None)
    return GitBlobResult(
        "mismatch", label.algorithm, expected, actual, "blob_digest_mismatch"
    )


def _split_lf_lines(content: bytes) -> list[bytes]:
    if not content:
        return []
    lines: list[bytes] = []
    start = 0
    length = len(content)
    while start < length:
        lf = content.find(b"\n", start)
        if lf == -1:
            lines.append(content[start:])
            break
        lines.append(content[start : lf + 1])
        start = lf + 1
    return lines


def _is_known_empty(section: SectionEvidence) -> bool:
    added = section.change_kind == "add"
    absent, present = (
        (section.old_label, section.new_label)
        if added
        else (section.new_label, section.old_label)
    )
    return (
        absent is not None
        and present is not None
        and absent.status == "absent"
        and present.status == "full"
        and present.algorithm is not None
        and present.algorithm == absent.algorithm
        and present.raw.lower() == _EMPTY_BLOBS[present.algorithm]
    )


def _check_presence_contradiction(
    section: SectionEvidence, old: SuppliedSide, new: SuppliedSide
) -> TransformationResult | None:
    old_bad: str | None = None
    if old.status == "present" and not section.old.present:
        old_bad = "old_side_unexpectedly_present"
    elif old.status == "absent" and section.old.present:
        old_bad = "old_side_unexpectedly_absent"

    new_bad: str | None = None
    if new.status == "present" and not section.new.present:
        new_bad = "new_side_unexpectedly_present"
    elif new.status == "absent" and section.new.present:
        new_bad = "new_side_unexpectedly_absent"

    if old_bad is not None and new_bad is not None:
        return TransformationResult("mismatch", "side_presence_mismatch")
    if old_bad is not None:
        return TransformationResult("mismatch", old_bad)
    if new_bad is not None:
        return TransformationResult("mismatch", new_bad)
    return None


def _check_hunks(
    evidence: ComparisonEvidence,
    section_hunks: tuple[HunkEvidence, ...],
    old_content: bytes | None,
    new_content: bytes | None,
) -> TransformationResult:
    old_lines = None if old_content is None else _split_lf_lines(old_content)
    new_lines = None if new_content is None else _split_lf_lines(new_content)
    old_pos = 0
    new_pos = 0

    for hunk in section_hunks:
        if (
            hunk.old_start < 1
            or hunk.new_start < 1
            or hunk.old_count < 0
            or hunk.new_count < 0
        ):
            return TransformationResult("mismatch", "hunk_out_of_bounds")
        target_old = hunk.old_start - 1
        target_new = hunk.new_start - 1

        if old_lines is None:
            assert new_lines is not None
            if hunk.old_count != 0 or target_old != 0:
                return TransformationResult("mismatch", "hunk_out_of_bounds")
            if target_new != new_pos:
                return TransformationResult("mismatch", "unchanged_region_mismatch")
            if target_new + hunk.new_count > len(new_lines):
                return TransformationResult("mismatch", "hunk_out_of_bounds")
        elif new_lines is None:
            if hunk.new_count != 0 or target_new != 0:
                return TransformationResult("mismatch", "hunk_out_of_bounds")
            if target_old != old_pos:
                return TransformationResult("mismatch", "unchanged_region_mismatch")
            if target_old + hunk.old_count > len(old_lines):
                return TransformationResult("mismatch", "hunk_out_of_bounds")
        else:
            if (
                target_old < old_pos
                or target_new < new_pos
                or target_old + hunk.old_count > len(old_lines)
                or target_new + hunk.new_count > len(new_lines)
            ):
                return TransformationResult("mismatch", "hunk_out_of_bounds")
            if (target_old - old_pos) != (target_new - new_pos) or (
                old_lines[old_pos:target_old] != new_lines[new_pos:target_new]
            ):
                return TransformationResult("mismatch", "unchanged_region_mismatch")
            old_pos = target_old
            new_pos = target_new

        consumed_old = 0
        consumed_new = 0
        for event in hunk.events:
            expected_bytes = evidence.source_bytes(event)
            if expected_bytes is None:
                return TransformationResult(
                    "insufficient_evidence",
                    event.source_reason or "unavailable_source_bytes",
                )
            if event.operation == "context":
                if (
                    old_lines is None
                    or new_lines is None
                    or consumed_old >= hunk.old_count
                    or consumed_new >= hunk.new_count
                ):
                    return TransformationResult("mismatch", "hunk_out_of_bounds")
                if (
                    old_lines[old_pos] != expected_bytes
                    or new_lines[new_pos] != expected_bytes
                ):
                    return TransformationResult("mismatch", "hunk_content_mismatch")
                old_pos += 1
                new_pos += 1
                consumed_old += 1
                consumed_new += 1
                if (event.no_newline_old and old_pos != len(old_lines)) or (
                    event.no_newline_new and new_pos != len(new_lines)
                ):
                    return TransformationResult("mismatch", "no_newline_not_at_eof")
            elif event.operation == "remove":
                if old_lines is None or consumed_old >= hunk.old_count:
                    return TransformationResult("mismatch", "hunk_out_of_bounds")
                if old_lines[old_pos] != expected_bytes:
                    return TransformationResult("mismatch", "hunk_content_mismatch")
                old_pos += 1
                consumed_old += 1
                if event.no_newline_old and old_pos != len(old_lines):
                    return TransformationResult("mismatch", "no_newline_not_at_eof")
            elif event.operation == "add":
                if new_lines is None or consumed_new >= hunk.new_count:
                    return TransformationResult("mismatch", "hunk_out_of_bounds")
                if new_lines[new_pos] != expected_bytes:
                    return TransformationResult("mismatch", "hunk_content_mismatch")
                new_pos += 1
                consumed_new += 1
                if event.no_newline_new and new_pos != len(new_lines):
                    return TransformationResult("mismatch", "no_newline_not_at_eof")
            else:
                return TransformationResult(
                    "insufficient_evidence", "unsupported_hunk_event"
                )
        if consumed_old != hunk.old_count or consumed_new != hunk.new_count:
            return TransformationResult("mismatch", "hunk_out_of_bounds")

    if old_lines is None:
        assert new_lines is not None
        if new_pos != len(new_lines):
            return TransformationResult("mismatch", "trailing_content_mismatch")
    elif new_lines is None:
        if old_pos != len(old_lines):
            return TransformationResult("mismatch", "trailing_content_mismatch")
    elif old_lines[old_pos:] != new_lines[new_pos:]:
        return TransformationResult("mismatch", "trailing_content_mismatch")

    return TransformationResult("agreement", None)


def _check_transformation(
    evidence: ComparisonEvidence,
    section: SectionEvidence,
    section_hunks: tuple[HunkEvidence, ...],
    old: SuppliedSide,
    new: SuppliedSide,
) -> TransformationResult:
    contradiction = _check_presence_contradiction(section, old, new)
    if contradiction is not None:
        return contradiction

    if section.reason is not None:
        return TransformationResult("insufficient_evidence", section.reason)
    if section.text_status != "available" or section.edits is None:
        return TransformationResult("insufficient_evidence", "missing_edit_evidence")

    if section_hunks:
        for hunk in section_hunks:
            for event in hunk.events:
                if event.source is None:
                    return TransformationResult(
                        "insufficient_evidence",
                        event.source_reason or "unavailable_source_bytes",
                    )
    elif (
        section.edits
        or section.change_kind == "modify"
        or section.change_kind in ("add", "delete")
        and not _is_known_empty(section)
    ):
        return TransformationResult("insufficient_evidence", "missing_edit_evidence")

    if old.status == "unavailable" and new.status == "unavailable":
        return TransformationResult("insufficient_evidence", "source_sides_unavailable")
    if old.status == "unavailable":
        return TransformationResult("insufficient_evidence", "old_side_unavailable")
    if new.status == "unavailable":
        return TransformationResult("insufficient_evidence", "new_side_unavailable")

    if not section_hunks:
        if section.change_kind == "add":
            if new.content != b"":
                return TransformationResult("mismatch", "expected_empty_new_file")
            return TransformationResult("agreement", None)
        if section.change_kind == "delete":
            if old.content != b"":
                return TransformationResult("mismatch", "expected_empty_old_file")
            return TransformationResult("agreement", None)
        if section.change_kind in ("rename", "copy", "mode"):
            if old.content != new.content:
                return TransformationResult("mismatch", "unchanged_content_mismatch")
            return TransformationResult("agreement", None)
        return TransformationResult("insufficient_evidence", "missing_edit_evidence")

    return _check_hunks(evidence, section_hunks, old.content, new.content)


def check_section_agreement(
    evidence: ComparisonEvidence,
    section_id: int,
    old: SuppliedSide,
    new: SuppliedSide,
) -> SectionAgreement:
    """Evaluate one verified section against two explicitly supplied sides."""
    sections = evidence.facts.sections
    if type(section_id) is not int or not 1 <= section_id <= len(sections):
        raise ValueError(f"Unknown section ID: {section_id}")
    if len(evidence.hunks) != len(sections):
        raise ValueError("Comparison evidence hunks do not match sections")

    old_summary = _summarize_side(old)
    new_summary = _summarize_side(new)
    section = sections[section_id - 1]
    section_hunks = evidence.hunks[section_id - 1]

    transformation = _check_transformation(evidence, section, section_hunks, old, new)
    old_blob = check_git_blob(section.old_label, old)
    new_blob = check_git_blob(section.new_label, new)
    return SectionAgreement(
        section.id,
        old_summary,
        new_summary,
        transformation,
        old_blob,
        new_blob,
    )
