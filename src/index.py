"""Publish and read metadata-only format 2 comparisons."""

import hashlib
import itertools
import os
import re
import tempfile
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, TypeVar

from .comparison import (
    PARSER_COMPATIBILITY,
    SUPPORTED_CODECS,
    ByteRange,
    EditBlock,
    EvidenceFacts,
    EvidenceSettings,
    GapKind,
    GitLabel,
    GitObjectFormat,
    LineRange,
    PatchGap,
    PathEvidence,
    PathLabel,
    PathSemantics,
    SectionEvidence,
    SectionKind,
    TextDecodability,
    classify_git_label,
    is_known_empty_file,
    replay_evidence,
)
from .lookup import (
    EvidenceComparison,
    Provenance,
    VerifiedEvidence,
    canonical_json,
    evidence_scope,
    read_local_bytes,
    strict_json,
)

FORMAT = "diffchunk-comparison"
FORMAT_VERSION = 2

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_MODE_RE = re.compile(r"[0-7]{6}")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_UNRESOLVED_REASONS = frozenset(
    {
        "unknown_path_semantics",
        "invalid_prefix",
        "ambiguous_paths",
        "conflicting_paths",
        "undecodable_path",
    }
)


def _checksum(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _counts(facts: EvidenceFacts) -> dict[str, int]:
    return {
        "sections": len(facts.sections),
        "edit_blocks": sum(len(section.edits or ()) for section in facts.sections),
        "omissions": facts.omissions,
        "unresolved_sides": facts.unresolved_sides,
        "gaps": len(facts.gaps),
        "unassigned_gaps": facts.unassigned_gaps,
    }


def _receipt(comparison: EvidenceComparison) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "parser_compatibility": comparison.facts.parser_compatibility,
        "snapshot_id": comparison.snapshot_id,
        "patch_sha256": comparison.facts.patch_sha256,
        "patch_length": comparison.facts.patch_length,
        "counts": _counts(comparison.facts),
    }


def _publish_atomic(content: bytes, destination: str) -> None:
    if not destination.strip():
        raise ValueError("Output path must be non-empty")
    destination = os.path.expanduser(destination)
    parent = Path(os.path.dirname(destination) or ".").resolve(strict=True)

    # A closed staging file can be linked on Windows as well as Unix. The
    # destination is never resolved or replaced, even when it is a symlink.
    staging_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=parent, prefix=".diffchunk-", delete=False
        ) as staging:
            staging_path = staging.name
            staging.write(content)
            staging.flush()
        try:
            os.link(staging_path, destination)
        except FileExistsError:
            raise ValueError("Comparison output already exists") from None
        except OSError as exc:
            raise ValueError(
                f"Cannot atomically publish new comparison: {exc}"
            ) from None
    finally:
        if staging_path is not None:
            os.unlink(staging_path)


def publish(comparison: EvidenceComparison, destination: str) -> dict[str, Any]:
    receipt = _receipt(comparison)
    payload = {
        **receipt,
        "facts": asdict(comparison.facts),
        "provenance": asdict(comparison.provenance),
    }
    content = canonical_json({**payload, "integrity": _checksum(payload)})
    _publish_atomic(content, destination)
    return receipt


def _object(value: Any, context: str, *fields: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise ValueError(f"Invalid {context} fields in saved comparison")
    return value


def _range(value: Any) -> LineRange | None:
    if value is None:
        return None
    record = _object(value, "line range", "start_line", "end_line")
    start, end = record["start_line"], record["end_line"]
    if type(start) is not int or type(end) is not int or not 0 < start <= end:
        raise ValueError("Invalid line range in saved comparison")
    return LineRange(start, end)


def _byte_range(value: Any, context: str, patch_length: int) -> ByteRange:
    record = _object(value, context, "start", "end")
    start, end = record["start"], record["end"]
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= patch_length
    ):
        raise ValueError(f"Invalid {context} in saved comparison")
    return ByteRange(start, end)


def _path_evidence(value: Any, paths_setting: PathSemantics) -> PathEvidence:
    record = _object(
        value, "path evidence", "present", "status", "path", "reason", "labels"
    )
    present = record["present"]
    status_raw = record["status"]
    path = record["path"]
    reason = record["reason"]
    raw_labels = record["labels"]
    if type(present) is not bool or not isinstance(raw_labels, list) or not raw_labels:
        raise ValueError("Invalid path evidence fields in saved comparison")

    labels_list: list[PathLabel] = []
    for item in raw_labels:
        entry = _object(item, "path label", "raw", "decoded")
        raw, decoded = entry["raw"], entry["decoded"]
        if not isinstance(raw, str) or not raw or "\0" in raw:
            raise ValueError("Invalid raw path label in saved comparison")
        if decoded is not None and (
            not isinstance(decoded, str) or not decoded or "\0" in decoded
        ):
            raise ValueError("Invalid decoded path label in saved comparison")
        labels_list.append(PathLabel(raw, decoded))
    labels = tuple(labels_list)
    if len(set(labels)) != len(labels):
        raise ValueError("Duplicate path labels in saved comparison")

    status: Literal["resolved", "absent", "unresolved"]
    if not present:
        if status_raw != "absent" or path is not None or reason is not None:
            raise ValueError("Inconsistent absent side in saved comparison")
        status = "absent"
    elif status_raw == "resolved":
        if not isinstance(path, str) or not path or "\0" in path or reason is not None:
            raise ValueError("Inconsistent resolved side in saved comparison")
        status = "resolved"
    elif status_raw == "unresolved":
        if (
            path is not None
            or not isinstance(reason, str)
            or reason not in _UNRESOLVED_REASONS
        ):
            raise ValueError("Inconsistent unresolved side in saved comparison")
        if reason == "unknown_path_semantics" and paths_setting != "unknown":
            raise ValueError("Invalid unknown-path reason in saved comparison")
        if reason == "invalid_prefix" and paths_setting != "git":
            raise ValueError("Invalid prefix reason in saved comparison")
        status = "unresolved"
    else:
        raise ValueError("Invalid side status in saved comparison")
    return PathEvidence(present, status, path, reason, labels)


def _git_label(
    value: Any,
    declared: GitObjectFormat,
    present: bool,
    mode: str | None,
) -> GitLabel | None:
    if value is None:
        return None
    record = _object(value, "Git object label", "raw", "status", "algorithm", "reason")
    raw = record["raw"]
    if not isinstance(raw, str) or not raw or any(char in raw for char in " .\0\n\r"):
        raise ValueError("Invalid Git object label in saved comparison")
    expected = classify_git_label(raw, declared, present, mode)
    if (
        record["status"] != expected.status
        or record["algorithm"] != expected.algorithm
        or record["reason"] != expected.reason
    ):
        raise ValueError("Git object label classification mismatch in saved comparison")
    return expected


_T = TypeVar("_T", bound=str)
_SECTION_KINDS: dict[str, SectionKind] = {
    "add": "add",
    "delete": "delete",
    "modify": "modify",
    "rename": "rename",
    "copy": "copy",
    "mode": "mode",
}
_GAP_KINDS: dict[str, GapKind] = {
    "bom": "bom",
    "preamble": "preamble",
    "signature": "signature",
    "unassigned": "unassigned",
}
_DECODING_POLICIES: dict[str, Literal["auto", "explicit"]] = {
    "auto": "auto",
    "explicit": "explicit",
}
_PATH_SEMANTICS_MAP: dict[str, PathSemantics] = {
    "git": "git",
    "literal": "literal",
    "unknown": "unknown",
}
_GIT_OBJECT_FORMATS_MAP: dict[str, GitObjectFormat] = {
    "sha1": "sha1",
    "sha256": "sha256",
    "unknown": "unknown",
}
_TEXT_DECODABILITIES: dict[str, TextDecodability] = {
    "decodable": "decodable",
    "undecodable": "undecodable",
    "not_applicable": "not_applicable",
}


def _literal(value: Any, allowed: dict[str, _T], context: str) -> _T:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"Invalid {context} in saved comparison")
    return allowed[value]


def _parse_settings(value: Any) -> EvidenceSettings:
    record = _object(
        value,
        "evidence settings",
        "encoding",
        "decoding_policy",
        "paths",
        "git_object_format",
    )
    encoding = record["encoding"]
    if not isinstance(encoding, str) or encoding not in SUPPORTED_CODECS:
        raise ValueError("Invalid patch encoding in saved comparison")
    return EvidenceSettings(
        encoding,
        _literal(record["decoding_policy"], _DECODING_POLICIES, "decoding policy"),
        _literal(record["paths"], _PATH_SEMANTICS_MAP, "path semantics"),
        _literal(
            record["git_object_format"], _GIT_OBJECT_FORMATS_MAP, "Git object format"
        ),
    )


def _section(
    value: Any, ordinal: int, settings: EvidenceSettings, patch_length: int
) -> SectionEvidence:
    record = _object(
        value,
        "section evidence",
        "id",
        "span",
        "sha256",
        "kind",
        "old",
        "new",
        "old_mode",
        "new_mode",
        "binary",
        "old_label",
        "new_label",
        "coordinate_status",
        "reason",
        "text_decodability",
        "edits",
    )
    if type(record["id"]) is not int or record["id"] != ordinal:
        raise ValueError("Invalid section ID in saved comparison")
    span = _byte_range(record["span"], "section span", patch_length)
    sha256 = record["sha256"]
    if not isinstance(sha256, str) or _DIGEST_RE.fullmatch(sha256) is None:
        raise ValueError("Invalid section digest in saved comparison")
    kind = _literal(record["kind"], _SECTION_KINDS, "section kind")
    old = _path_evidence(record["old"], settings.paths)
    new = _path_evidence(record["new"], settings.paths)
    if not old.present and not new.present:
        raise ValueError("Section has no present sides in saved comparison")
    if (kind == "add") != (not old.present and new.present) or (kind == "delete") != (
        old.present and not new.present
    ):
        raise ValueError("Inconsistent section side presence and kind")
    if (
        kind in ("rename", "copy")
        and old.status == "resolved"
        and new.status == "resolved"
        and old.path == new.path
    ):
        raise ValueError("Invalid rename or copy with identical resolved paths")

    old_mode, new_mode = record["old_mode"], record["new_mode"]
    for side, mode in ((old, old_mode), (new, new_mode)):
        if mode is not None and (
            not side.present
            or not isinstance(mode, str)
            or _MODE_RE.fullmatch(mode) is None
        ):
            raise ValueError("Invalid section mode in saved comparison")
    if old.present and new.present and (old_mode is None) != (new_mode is None):
        raise ValueError("Unpaired two-sided modes in saved comparison")

    binary = record["binary"]
    if type(binary) is not bool:
        raise ValueError("Invalid binary flag in saved comparison")

    if (record["old_label"] is None) != (record["new_label"] is None):
        raise ValueError("Unpaired Git object labels in saved comparison")
    old_label = _git_label(
        record["old_label"], settings.git_object_format, old.present, old_mode
    )
    new_label = _git_label(
        record["new_label"], settings.git_object_format, new.present, new_mode
    )

    reason_raw = record["reason"]
    if reason_raw is not None and not isinstance(reason_raw, str):
        raise ValueError("Invalid section reason in saved comparison")

    if kind == "mode" and (
        old_mode is None or new_mode is None or old_mode == new_mode or binary
    ):
        raise ValueError("Invalid mode-only section in saved comparison")

    expected_reason: str | None
    if "160000" in (old_mode, new_mode):
        expected_reason = "unsupported_gitlink"
    elif binary:
        expected_reason = "binary"
    elif reason_raw == "unconfirmed_empty_file":
        present_mode = new_mode if kind == "add" else old_mode
        if (
            kind not in ("add", "delete")
            or present_mode is None
            or is_known_empty_file(old_label, new_label, kind == "add")
        ):
            raise ValueError(
                "Invalid unconfirmed empty-file section in saved comparison"
            )
        expected_reason = "unconfirmed_empty_file"
    else:
        expected_reason = None

    coordinate_status: Literal["available", "unavailable"] = (
        "available" if expected_reason is None else "unavailable"
    )
    if (
        reason_raw != expected_reason
        or record["coordinate_status"] != coordinate_status
    ):
        raise ValueError("Invalid coordinate outcome in saved comparison")

    edits: tuple[EditBlock, ...] | None
    if coordinate_status == "unavailable":
        if record["edits"] is not None:
            raise ValueError("Unavailable section contains edits in saved comparison")
        edits = None
    else:
        if not isinstance(record["edits"], list):
            raise ValueError("Available section requires edits in saved comparison")
        blocks: list[EditBlock] = []
        ends = [0, 0]
        sides = (old, new)
        for item in record["edits"]:
            block = _object(item, "edit block", "old", "new")
            old_rng, new_rng = _range(block["old"]), _range(block["new"])
            if old_rng is None and new_rng is None:
                raise ValueError("Empty edit block in saved comparison")
            for side_index, line_span in enumerate((old_rng, new_rng)):
                if line_span is None:
                    continue
                side = sides[side_index]
                other = sides[1 - side_index]
                if not side.present or line_span.start_line <= ends[side_index]:
                    raise ValueError(
                        "Invalid edit order or absent side in saved comparison"
                    )
                if not other.present and line_span.start_line != ends[side_index] + 1:
                    raise ValueError("Gap in added or deleted file edits")
                ends[side_index] = line_span.end_line
            blocks.append(EditBlock(old_rng, new_rng))
        edits = tuple(blocks)
        if kind == "mode" and edits:
            raise ValueError("Invalid mode-only section in saved comparison")
        if kind == "modify" and not edits:
            raise ValueError("Modify section requires edits in saved comparison")
        if (
            kind in ("add", "delete")
            and not edits
            and not is_known_empty_file(old_label, new_label, kind == "add")
        ):
            raise ValueError("Empty add or delete lacks empty-blob evidence")
        if (
            kind in ("mode", "rename", "copy")
            and not edits
            and old_label is not None
            and new_label is not None
            and old_label.raw != new_label.raw
        ):
            raise ValueError(
                "Zero-edit mode, rename, or copy section has differing Git labels"
            )

    text_decodability = _literal(
        record["text_decodability"], _TEXT_DECODABILITIES, "text decodability"
    )
    if coordinate_status == "unavailable" or not edits:
        if text_decodability != "not_applicable":
            raise ValueError("Invalid text decodability in saved comparison")
    elif settings.decoding_policy == "explicit" or settings.encoding != "utf-8":
        if text_decodability != "decodable":
            raise ValueError("Invalid text decodability in saved comparison")
    elif text_decodability == "not_applicable":
        raise ValueError("Invalid text decodability in saved comparison")

    return SectionEvidence(
        ordinal,
        span,
        sha256,
        kind,
        old,
        new,
        old_mode,
        new_mode,
        binary,
        old_label,
        new_label,
        coordinate_status,
        expected_reason,
        text_decodability,
        edits,
    )


def _facts(value: Any) -> EvidenceFacts:
    record = _object(
        value,
        "evidence facts",
        "patch_length",
        "patch_sha256",
        "parser_compatibility",
        "settings",
        "sections",
        "gaps",
    )
    patch_length = record["patch_length"]
    patch_sha256 = record["patch_sha256"]
    if type(patch_length) is not int or patch_length < 0:
        raise ValueError("Invalid patch length in saved comparison")
    if not isinstance(patch_sha256, str) or _DIGEST_RE.fullmatch(patch_sha256) is None:
        raise ValueError("Invalid patch digest in saved comparison")
    if (
        type(record["parser_compatibility"]) is not int
        or record["parser_compatibility"] != PARSER_COMPATIBILITY
    ):
        raise ValueError("Unsupported parser compatibility in saved comparison")
    settings = _parse_settings(record["settings"])
    if type(record["sections"]) is not list or type(record["gaps"]) is not list:
        raise ValueError("Invalid sections or gaps list in saved comparison")

    if patch_length == 0:
        if (
            patch_sha256 != _EMPTY_SHA256
            or record["sections"]
            or record["gaps"]
            or (settings.decoding_policy == "auto" and settings.encoding != "utf-8")
        ):
            raise ValueError("Inconsistent empty comparison in saved comparison")
        return EvidenceFacts(0, patch_sha256, PARSER_COMPATIBILITY, settings, (), ())

    if patch_sha256 == _EMPTY_SHA256 or not record["sections"]:
        raise ValueError("Nonempty comparison requires sections and non-empty digest")

    sections = tuple(
        _section(item, ordinal, settings, patch_length)
        for ordinal, item in enumerate(record["sections"], 1)
    )
    for previous, current in itertools.pairwise(sections):
        if previous.span.end > current.span.start:
            raise ValueError(
                "Overlapping or unordered section spans in saved comparison"
            )

    gaps_list: list[PatchGap] = []
    for item in record["gaps"]:
        entry = _object(item, "patch gap", "span", "kind")
        gaps_list.append(
            PatchGap(
                _byte_range(entry["span"], "gap span", patch_length),
                _literal(entry["kind"], _GAP_KINDS, "patch gap kind"),
            )
        )
    gaps = tuple(gaps_list)
    for previous_gap, current_gap in itertools.pairwise(gaps):
        if previous_gap.span.end > current_gap.span.start:
            raise ValueError("Overlapping or unordered gap spans in saved comparison")
        if (
            previous_gap.kind == "unassigned"
            and current_gap.kind == "unassigned"
            and previous_gap.span.end == current_gap.span.start
        ):
            raise ValueError("Adjacent unassigned gaps in saved comparison")

    _, expected_bom = SUPPORTED_CODECS[settings.encoding]
    bom_gaps = [gap for gap in gaps if gap.kind == "bom"]
    bom_end = 0
    if bom_gaps:
        if (
            expected_bom is None
            or len(bom_gaps) != 1
            or gaps[0] != bom_gaps[0]
            or bom_gaps[0].span != ByteRange(0, len(expected_bom))
        ):
            raise ValueError("Inconsistent BOM gap accounting in saved comparison")
        bom_end = len(expected_bom)
    elif settings.decoding_policy == "auto" and settings.encoding != "utf-8":
        raise ValueError(
            "Auto non-UTF-8 encoding requires a BOM gap in saved comparison"
        )

    preamble_gaps = [gap for gap in gaps if gap.kind == "preamble"]
    if len(preamble_gaps) > 1 or (
        preamble_gaps and preamble_gaps[0].span.start != bom_end
    ):
        raise ValueError("Inconsistent preamble gap in saved comparison")

    signature_gaps = [gap for gap in gaps if gap.kind == "signature"]
    if len(signature_gaps) > 1 or (
        signature_gaps
        and (
            signature_gaps[0].span.end != patch_length
            or signature_gaps[0].span.start < sections[-1].span.end
        )
    ):
        raise ValueError("Inconsistent signature gap in saved comparison")

    spans = sorted(
        [section.span for section in sections] + [gap.span for gap in gaps],
        key=lambda item: (item.start, item.end),
    )
    if spans[0].start != 0 or spans[-1].end != patch_length:
        raise ValueError("Incomplete byte coverage in saved comparison")
    for first_span, next_span in itertools.pairwise(spans):
        if first_span.end != next_span.start:
            raise ValueError(
                "Noncontiguous or overlapping byte coverage in saved comparison"
            )

    return EvidenceFacts(
        patch_length, patch_sha256, PARSER_COMPATIBILITY, settings, sections, gaps
    )


def _provenance(value: Any) -> Provenance:
    record = _object(
        value,
        "provenance",
        "repository",
        "old_revision",
        "new_revision",
        "comparison_settings",
    )
    for key in ("repository", "old_revision", "new_revision"):
        item = record[key]
        if item is not None and (not isinstance(item, str) or not item.strip()):
            raise ValueError("Invalid provenance in saved comparison")
    if record["comparison_settings"] is not None and not isinstance(
        record["comparison_settings"], dict
    ):
        raise ValueError("Invalid comparison settings in saved comparison")
    return Provenance(**record)


def read_saved(
    path: str,
    expected_id: str | None,
    verify_patch: str | None,
    *,
    require_body: bool = False,
) -> VerifiedEvidence:
    content = read_local_bytes(path)
    try:
        record = strict_json(content)
        if canonical_json(record) != content:
            raise ValueError
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("Malformed or noncanonical saved comparison") from None
    if (
        isinstance(record, dict)
        and record.get("format") == FORMAT
        and type(record.get("format_version")) is int
        and record.get("format_version") == 1
    ):
        raise ValueError(
            "Unsupported saved comparison format version 1; regenerate a format 2 file from the original patch with 'diffchunk-mcp cli index --patch <patch> --out <file>'"
        )
    payload = _object(
        record,
        "header",
        "format",
        "format_version",
        "parser_compatibility",
        "snapshot_id",
        "patch_sha256",
        "patch_length",
        "counts",
        "facts",
        "provenance",
        "integrity",
    )
    if (
        payload["format"] != FORMAT
        or type(payload["format_version"]) is not int
        or payload["format_version"] != FORMAT_VERSION
    ):
        raise ValueError("Unsupported saved comparison format")
    compat = payload["parser_compatibility"]
    if type(compat) is not int:
        raise ValueError("Unsupported parser compatibility in saved comparison")
    if compat != PARSER_COMPATIBILITY:
        raise ValueError(
            f"Unsupported parser compatibility {compat} in saved comparison; "
            "regenerate with 'diffchunk-mcp cli index --patch <patch> --out <file>'"
        )
    if payload.pop("integrity") != _checksum(payload):
        raise ValueError("Saved comparison integrity mismatch")
    comparison = EvidenceComparison(
        _facts(payload["facts"]), _provenance(payload["provenance"])
    )
    receipt = _receipt(comparison)
    counts = _object(
        payload["counts"],
        "counts",
        "sections",
        "edit_blocks",
        "omissions",
        "unresolved_sides",
        "gaps",
        "unassigned_gaps",
    )
    if (
        any(type(count) is not int for count in counts.values())
        or counts != receipt["counts"]
    ):
        raise ValueError("Invalid counts in saved comparison")
    if (
        payload["patch_sha256"] != receipt["patch_sha256"]
        or type(payload["patch_length"]) is not int
        or payload["patch_length"] != receipt["patch_length"]
        or payload["snapshot_id"] != receipt["snapshot_id"]
    ):
        raise ValueError("Saved comparison identity mismatch")
    if require_body and expected_id is None:
        raise ValueError(
            "Expected snapshot ID is required for body-dependent operations"
        )
    if expected_id is not None and expected_id != receipt["snapshot_id"]:
        raise ValueError("Expected snapshot ID does not match saved comparison")
    if require_body and verify_patch is None:
        raise ValueError("Original patch is required for body-dependent operations")
    if verify_patch is not None:
        patch_bytes = read_local_bytes(verify_patch)
        if (
            len(patch_bytes) != comparison.facts.patch_length
            or hashlib.sha256(patch_bytes).hexdigest() != comparison.facts.patch_sha256
        ):
            raise ValueError("Patch digest does not match saved comparison")
        if require_body:
            replayed = replay_evidence(patch_bytes, comparison.facts.settings)
            replayed_comparison = EvidenceComparison(
                replayed.facts, comparison.provenance
            )
            if (
                replayed.facts != comparison.facts
                or _receipt(replayed_comparison) != receipt
            ):
                raise ValueError("Replayed patch facts do not match saved comparison")
            return VerifiedEvidence(comparison, True, patch_bytes, replayed)
        return VerifiedEvidence(comparison, True, patch_bytes, None)
    return VerifiedEvidence(comparison, False, None, None)


def inspect_saved(verified: VerifiedEvidence) -> dict[str, Any]:
    comparison = verified.comparison
    facts = comparison.facts
    return {
        **_receipt(comparison),
        "patch_verified": verified.patch_verified,
        "provenance": asdict(comparison.provenance),
        "settings": asdict(facts.settings),
        "scope": evidence_scope(facts),
        "omissions_by_reason": dict(
            Counter(section.reason for section in facts.sections if section.unsupported)
        ),
        "gaps_by_kind": dict(Counter(gap.kind for gap in facts.gaps)),
    }
