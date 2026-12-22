"""Publish and read versioned, metadata-only comparisons."""

import codecs
import hashlib
import os
import re
import tempfile
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from .comparison import (
    PARSER_COMPATIBILITY,
    ComparisonFacts,
    EditBlock,
    ExtractionSettings,
    LineRange,
    SectionFacts,
)
from .lookup import (
    Comparison,
    Provenance,
    canonical_json,
    read_local_bytes,
    strict_json,
)

FORMAT = "diffchunk-comparison"
FORMAT_VERSION = 1


def _checksum(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _counts(facts: ComparisonFacts) -> dict[str, int]:
    return {
        "sections": len(facts.sections),
        "edit_blocks": sum(len(section.edits or []) for section in facts.sections),
        "omissions": facts.omissions,
    }


def _receipt(comparison: Comparison) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "parser_compatibility": comparison.facts.parser_compatibility,
        "snapshot_id": comparison.snapshot_id,
        "patch_sha256": comparison.facts.patch_sha256,
        "counts": _counts(comparison.facts),
    }


def publish(comparison: Comparison, destination: str) -> dict[str, Any]:
    if not destination.strip():
        raise ValueError("Output path must be non-empty")
    destination = os.path.expanduser(destination)
    parent = Path(os.path.dirname(destination) or ".").resolve(strict=True)
    receipt = _receipt(comparison)
    payload = {
        **receipt,
        "facts": asdict(comparison.facts),
        "provenance": asdict(comparison.provenance),
    }
    content = canonical_json({**payload, "integrity": _checksum(payload)})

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
    return receipt


def _object(value: Any, context: str, *fields: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise ValueError(f"Invalid {context} fields in saved comparison")
    return value


def _digest_string(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _range(value: Any) -> LineRange | None:
    if value is None:
        return None
    record = _object(value, "line range", "start_line", "end_line")
    start, end = record["start_line"], record["end_line"]
    if type(start) is not int or type(end) is not int or not 0 < start <= end:
        raise ValueError("Invalid line range in saved comparison")
    return LineRange(start, end)


def _section(value: Any, ordinal: int) -> SectionFacts:
    record = _object(
        value,
        "section",
        "id",
        "kind",
        "old_path",
        "new_path",
        "old_mode",
        "new_mode",
        "binary",
        "coordinate_status",
        "reason",
        "edits",
    )
    if type(record["id"]) is not int or record["id"] != ordinal:
        raise ValueError("Invalid section ID in saved comparison")
    kind = record["kind"]
    if kind not in ("add", "delete", "modify", "rename", "copy", "mode", "unsupported"):
        raise ValueError("Invalid section kind in saved comparison")
    paths = (record["old_path"], record["new_path"])
    modes = (record["old_mode"], record["new_mode"])
    for path, mode in zip(paths, modes):
        if path is not None and (not isinstance(path, str) or not path or "\0" in path):
            raise ValueError("Invalid section path in saved comparison")
        if mode is not None and (
            path is None
            or not isinstance(mode, str)
            or not re.fullmatch(r"[0-7]{6}", mode)
        ):
            raise ValueError("Invalid section mode in saved comparison")
    if paths == (None, None) or (
        kind != "unsupported"
        and (
            (paths[0] is None) != (kind == "add")
            or (paths[1] is None) != (kind == "delete")
        )
    ):
        raise ValueError("Invalid section sides in saved comparison")
    if kind in ("rename", "copy") and paths[0] == paths[1]:
        raise ValueError("Invalid rename or copy in saved comparison")
    if type(record["binary"]) is not bool:
        raise ValueError("Invalid binary flag in saved comparison")
    reason: str | None
    if "160000" in modes:
        if kind != "unsupported":
            raise ValueError("Invalid gitlink section in saved comparison")
        reason = "unsupported_gitlink"
    elif kind == "unsupported":
        if None not in paths or not any(modes) or record["binary"]:
            raise ValueError("Invalid unsupported section in saved comparison")
        reason = "unconfirmed_empty_file"
    else:
        reason = "binary" if record["binary"] else None
    status: Literal["available", "unavailable"] = (
        "unavailable" if reason else "available"
    )
    if record["reason"] != reason or record["coordinate_status"] != status:
        raise ValueError("Invalid coordinate outcome in saved comparison")

    edits = None
    if reason:
        if record["edits"] is not None:
            raise ValueError("Unavailable section contains edits")
    else:
        if not isinstance(record["edits"], list):
            raise ValueError("Available section requires edits")
        edits = []
        ends = [0, 0]
        for edit in record["edits"]:
            block = _object(edit, "edit block", "old", "new")
            old, new = _range(block["old"]), _range(block["new"])
            if old is None and new is None:
                raise ValueError("Empty edit block in saved comparison")
            for side, span in enumerate((old, new)):
                if span is None:
                    continue
                if paths[side] is None or span.start_line <= ends[side]:
                    raise ValueError(
                        "Invalid edit order or absent side in saved comparison"
                    )
                if None in paths and span.start_line != ends[side] + 1:
                    raise ValueError("Gap in added or deleted file edits")
                ends[side] = span.end_line
            edits.append(EditBlock(old, new))
    if kind == "mode" and (edits != [] or modes[0] == modes[1]):
        raise ValueError("Invalid mode-only section in saved comparison")
    return SectionFacts(
        ordinal, kind, *paths, *modes, record["binary"], status, reason, edits
    )


def _facts(value: Any) -> ComparisonFacts:
    record = _object(
        value,
        "facts",
        "patch_sha256",
        "parser_compatibility",
        "settings",
        "sections",
        "omissions",
    )
    if not _digest_string(record["patch_sha256"]):
        raise ValueError("Invalid patch digest in saved comparison")
    if (
        type(record["parser_compatibility"]) is not int
        or record["parser_compatibility"] != PARSER_COMPATIBILITY
    ):
        raise ValueError("Unsupported parser compatibility in saved comparison")
    settings = _object(
        record["settings"], "extraction settings", "encoding", "decoding_policy"
    )
    encoding, policy = settings["encoding"], settings["decoding_policy"]
    if (
        not isinstance(encoding, str)
        or encoding == "utf-7"
        or policy not in ("auto", "explicit")
    ):
        raise ValueError("Invalid extraction settings in saved comparison")
    try:
        if codecs.lookup(encoding).name != encoding:
            raise LookupError
        b"".decode(encoding)
    except (LookupError, UnicodeError):
        raise ValueError("Invalid patch encoding in saved comparison") from None
    if not isinstance(record["sections"], list):
        raise TypeError("Invalid section list in saved comparison")
    sections = [_section(section, i) for i, section in enumerate(record["sections"], 1)]
    if (record["patch_sha256"] == hashlib.sha256(b"").hexdigest()) != (not sections):
        raise ValueError("Inconsistent empty comparison")
    omissions = sum(section.kind == "unsupported" for section in sections)
    if type(record["omissions"]) is not int or record["omissions"] != omissions:
        raise ValueError("Invalid omission count in saved comparison")
    return ComparisonFacts(
        record["patch_sha256"],
        PARSER_COMPATIBILITY,
        ExtractionSettings(encoding, policy),
        sections,
        omissions,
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
    path: str, expected_id: str | None, verify_patch: str | None
) -> Comparison:
    content = read_local_bytes(path)
    try:
        record = strict_json(content)
        if canonical_json(record) != content:
            raise ValueError
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("Malformed or noncanonical saved comparison") from None
    payload = _object(
        record,
        "header",
        "format",
        "format_version",
        "parser_compatibility",
        "snapshot_id",
        "patch_sha256",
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
    if (
        type(payload["parser_compatibility"]) is not int
        or payload["parser_compatibility"] != PARSER_COMPATIBILITY
    ):
        raise ValueError("Unsupported parser compatibility in saved comparison")
    if payload.pop("integrity") != _checksum(payload):
        raise ValueError("Saved comparison integrity mismatch")
    comparison = Comparison(
        _facts(payload["facts"]), _provenance(payload["provenance"])
    )
    receipt = _receipt(comparison)
    counts = _object(
        payload["counts"], "counts", "sections", "edit_blocks", "omissions"
    )
    if (
        any(type(count) is not int for count in counts.values())
        or counts != receipt["counts"]
    ):
        raise ValueError("Invalid counts in saved comparison")
    if (
        payload["patch_sha256"] != receipt["patch_sha256"]
        or payload["snapshot_id"] != receipt["snapshot_id"]
    ):
        raise ValueError("Saved comparison identity mismatch")
    if expected_id is not None and expected_id != receipt["snapshot_id"]:
        raise ValueError("Expected snapshot ID does not match saved comparison")
    if (
        verify_patch is not None
        and hashlib.sha256(read_local_bytes(verify_patch)).hexdigest()
        != comparison.facts.patch_sha256
    ):
        raise ValueError("Patch digest does not match saved comparison")
    return comparison


def inspect_saved(comparison: Comparison, patch_verified: bool) -> dict[str, Any]:
    facts = comparison.facts
    return {
        **_receipt(comparison),
        "patch_verified": patch_verified,
        "provenance": asdict(comparison.provenance),
        "settings": asdict(facts.settings),
        "scope": {
            "sections": len(facts.sections),
            "omissions": facts.omissions,
            "complete": facts.omissions == 0,
        },
        "omissions_by_reason": dict(
            Counter(
                section.reason
                for section in facts.sections
                if section.kind == "unsupported"
            )
        ),
    }
