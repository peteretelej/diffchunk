"""Comparison identity, exact selection, bounded delivery, and source checks."""

import base64
import hashlib
import json
import os
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from .agreement import check_section_agreement, read_supplied_side
from .comparison import (
    SUPPORTED_CODECS,
    TRANSPORT_CODECS,
    ComparisonEvidence,
    EvidenceFacts,
    EvidenceSettings,
    GitObjectFormat,
    Operation,
    PathSemantics,
    SectionEvidence,
    Terminator,
    event_content_span,
    extract_evidence,
    resolve_content_codec,
)

RESPONSE_VERSION = 1
IDENTITY_VERSION = 2
CURSOR_VERSION = 2


def encode_response(operation: str, result: Any, text: bool) -> bytes:
    if text and isinstance(result, str):
        output = result
    else:
        output = json.dumps(
            {
                "response_version": RESPONSE_VERSION,
                "operation": operation,
                "result": result,
            },
            ensure_ascii=False,
            indent=2 if text else None,
            separators=None if text else (",", ":"),
        )
    return output.encode("utf-8") + b"\n"


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def strict_json(data: str | bytes) -> Any:
    def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def parse_float(spelling: str) -> float:
        value = float(spelling)
        try:
            if Decimal(spelling) == Decimal(str(value)):
                return value
        except InvalidOperation:
            pass
        raise ValueError("JSON number cannot be represented without loss")

    value = json.loads(data, object_pairs_hook=object_pairs, parse_float=parse_float)
    # Reject non-finite numbers and strings that cannot encode as UTF-8.
    canonical_json(value)
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


@dataclass(frozen=True)
class Provenance:
    repository: str | None = None
    old_revision: str | None = None
    new_revision: str | None = None
    comparison_settings: dict[str, Any] | None = None


def parse_provenance(
    repository: str | None,
    old_revision: str | None,
    new_revision: str | None,
    comparison_settings: str | None,
) -> Provenance:
    for value in (repository, old_revision, new_revision):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("Provenance identifiers must be non-empty strings")
    settings = None
    if comparison_settings is not None:
        try:
            settings = json.loads(canonical_json(strict_json(comparison_settings)))
        except (ValueError, RecursionError):
            raise ValueError("Invalid comparison settings JSON object") from None
        if not isinstance(settings, dict):
            raise ValueError("Invalid comparison settings JSON object")
    provenance = Provenance(repository, old_revision, new_revision, settings)
    canonical_json(asdict(provenance))
    return provenance


@dataclass(frozen=True)
class EvidenceComparison:
    facts: EvidenceFacts
    provenance: Provenance

    @property
    def snapshot_id(self) -> str:
        return _digest(
            {
                "domain": "diffchunk-evidence",
                "identity_version": IDENTITY_VERSION,
                "facts": asdict(self.facts),
                "provenance": asdict(self.provenance),
            }
        )


@dataclass(frozen=True)
class VerifiedEvidence:
    comparison: EvidenceComparison
    patch_verified: bool
    patch_bytes: bytes | None = None
    evidence: ComparisonEvidence | None = None


def read_evidence(
    path: str,
    encoding: str,
    paths: PathSemantics,
    git_object_format: GitObjectFormat,
    provenance: Provenance,
    expected_id: str | None = None,
) -> VerifiedEvidence:
    data = read_local_bytes(path)
    extracted = extract_evidence(data, encoding, paths, git_object_format)
    comparison = EvidenceComparison(extracted.facts, provenance)
    if expected_id is not None and expected_id != comparison.snapshot_id:
        raise ValueError("Expected snapshot ID does not match comparison")
    return VerifiedEvidence(
        comparison=comparison,
        patch_verified=True,
        patch_bytes=data,
        evidence=extracted,
    )


def read_local_bytes(path: str) -> bytes:
    if not path.strip():
        raise ValueError("File path must be non-empty")
    # Nonblocking open allows rejecting a named pipe without waiting for a writer.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(os.path.expanduser(path), flags), "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("Expected a regular local file")
        return file.read()


@dataclass(frozen=True)
class Selection:
    inventory: bool
    paths: tuple[str, ...]
    section_ids: tuple[int, ...]


def normalize_selection(
    inventory: bool,
    paths: list[str],
    section_ids: list[int],
    *,
    bytes_projection: bool = False,
    agreement_projection: bool = False,
    text_projection: bool = False,
) -> Selection:
    if sum((bytes_projection, agreement_projection, text_projection)) > 1:
        raise ValueError("Cannot combine --bytes, --check-sources, and --section-text")
    if agreement_projection:
        if inventory or paths or not section_ids:
            raise ValueError(
                "--check-sources requires exactly one distinct --section-id and cannot be combined with --inventory or --path"
            )
    elif text_projection:
        if inventory or paths or not section_ids:
            raise ValueError(
                "--section-text requires exactly one distinct --section-id and cannot be combined with --inventory or --path"
            )
    elif bytes_projection:
        if inventory or paths or not section_ids:
            raise ValueError(
                "--bytes requires one or more --section-id values and cannot be combined with --inventory or --path"
            )
    elif inventory == bool(paths or section_ids):
        raise ValueError("Select either --inventory or --path/--section-id")
    if any(not isinstance(path, str) or not path or "\0" in path for path in paths):
        raise ValueError("Paths must be non-empty literal names")
    if any(type(value) is not int or value < 1 for value in section_ids):
        raise ValueError("Section IDs must be positive integers")
    unique_ids = tuple(dict.fromkeys(section_ids))
    if agreement_projection and len(unique_ids) != 1:
        raise ValueError("--check-sources requires exactly one distinct --section-id")
    if text_projection and len(unique_ids) != 1:
        raise ValueError("--section-text requires exactly one distinct --section-id")
    return Selection(inventory, tuple(dict.fromkeys(paths)), unique_ids)


def _encode_cursor(binding: str, position: Any) -> str:
    data = canonical_json([CURSOR_VERSION, binding, position])
    return (
        base64.urlsafe_b64encode(data).decode("ascii")
        + "."
        + hashlib.sha256(data).hexdigest()
    )


def _decode_cursor_payload(token: str, binding: str) -> Any:
    try:
        encoded, checksum = token.split(".")
        data = base64.b64decode(encoded, altchars=b"-_", validate=True)
        if checksum != hashlib.sha256(data).hexdigest():
            raise ValueError
        cursor = strict_json(data)
        if (
            not isinstance(cursor, list)
            or len(cursor) != 3
            or type(cursor[0]) is not int
            or cursor[0] != CURSOR_VERSION
            or cursor[1] != binding
            or token != _encode_cursor(binding, cursor[2])
        ):
            raise ValueError
        return cursor[2]
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("Invalid continuation for this comparison and query") from None


def _decode_unit_cursor(token: str, binding: str, length: int) -> int:
    position = _decode_cursor_payload(token, binding)
    if type(position) is not int or not 0 < position < length:
        raise ValueError("Invalid continuation for this comparison and query")
    return position


def _decode_bytes_cursor(
    token: str,
    binding: str,
    items: list[tuple[str, int]],
    sections: tuple[SectionEvidence, ...],
) -> tuple[int, int]:
    position = _decode_cursor_payload(token, binding)
    if (
        not isinstance(position, list)
        or len(position) != 2
        or type(position[0]) is not int
        or type(position[1]) is not int
    ):
        raise ValueError("Invalid continuation for this comparison and query")
    item_index, byte_offset = position
    if (
        not 0 <= item_index < len(items)
        or (item_index == 0 and byte_offset == 0)
        or byte_offset < 0
    ):
        raise ValueError("Invalid continuation for this comparison and query")
    kind, sub_index = items[item_index]
    if kind == "section":
        section = sections[sub_index]
        if byte_offset >= section.span.end - section.span.start:
            raise ValueError("Invalid continuation for this comparison and query")
    elif byte_offset != 0:
        raise ValueError("Invalid continuation for this comparison and query")
    return item_index, byte_offset


def _paginate_units(
    start: int,
    total_units: int,
    max_bytes: int,
    cursor_length: Callable[[int], int],
    render: Callable[[int], bytes],
) -> bytes:
    # Probe geometrically, then bisect the last interval. The final page may be
    # shorter than a partial page because it has no continuation token.
    if start == total_units:
        output = render(start)
        if len(output) <= max_bytes:
            return output
    else:
        low = start
        high = start + 1
        best = None
        while True:
            candidate = render(high)
            if len(candidate) > max_bytes:
                break
            best, low = candidate, high
            if high == total_units:
                return candidate
            high = min(total_units, start + 2 * (high - start))
        # Finishing saves at most the ASCII cursor length. Each further unit
        # adds at least one JSON byte, even when section_final becomes true.
        remaining = total_units - high
        if remaining and len(candidate) + remaining <= max_bytes + cursor_length(high):
            final = render(total_units)
            if len(final) <= max_bytes:
                return final
        while high - low > 1:
            middle = (low + high) // 2
            candidate = render(middle)
            if len(candidate) <= max_bytes:
                best, low = candidate, middle
            else:
                high = middle
        if best is not None:
            return best
    raise ValueError(
        "Byte budget cannot fit the next lookup page; increase --max-bytes"
    )


def evidence_scope(facts: EvidenceFacts) -> dict[str, Any]:
    unassigned = facts.unassigned_gaps
    return {
        "sections": len(facts.sections),
        "omissions": facts.omissions,
        "unresolved_sides": facts.unresolved_sides,
        "excluded_gaps": len(facts.gaps) - unassigned,
        "unassigned_gaps": unassigned,
        "complete": facts.complete,
    }


@dataclass(frozen=True)
class EvidenceSelection:
    sections: tuple[SectionEvidence, ...]
    missing_paths: tuple[str, ...]
    uncertain_paths: tuple[dict[str, Any], ...]
    missing_section_ids: tuple[int, ...]
    omissions: tuple[dict[str, Any], ...]


def select_evidence(facts: EvidenceFacts, selection: Selection) -> EvidenceSelection:
    paths = set(selection.paths)
    ids = set(selection.section_ids)
    matched_counts: dict[str, int] = {path: 0 for path in selection.paths}
    found_ids: set[int] = set()
    selected: list[SectionEvidence] = []
    omissions: list[dict[str, Any]] = []
    unresolved_sections = 0
    unresolved_sides = 0

    for section in facts.sections:
        resolved_names = {
            side.path
            for side in (section.old, section.new)
            if side.status == "resolved" and side.path is not None
        }
        section_unresolved = sum(
            side.status == "unresolved" for side in (section.old, section.new)
        )
        if section_unresolved:
            unresolved_sections += 1
            unresolved_sides += section_unresolved
        matched_here = resolved_names & paths
        for name in matched_here:
            matched_counts[name] += 1
        if selection.inventory or section.id in ids or matched_here:
            selected.append(section)
            found_ids.add(section.id)
        if section.unsupported:
            omissions.append({"section_id": section.id, "reason": section.reason})

    missing_paths: list[str] = []
    uncertain_paths: list[dict[str, Any]] = []
    for path in selection.paths:
        if unresolved_sides:
            uncertain_paths.append(
                {
                    "path": path,
                    "matched_sections": matched_counts[path],
                    "unresolved_sections": unresolved_sections,
                    "unresolved_sides": unresolved_sides,
                }
            )
        elif matched_counts[path] == 0:
            missing_paths.append(path)
    missing_ids = [id_ for id_ in selection.section_ids if id_ not in found_ids]
    return EvidenceSelection(
        tuple(selected),
        tuple(missing_paths),
        tuple(uncertain_paths),
        tuple(missing_ids),
        tuple(omissions),
    )


def _query_binding(
    comparison: EvidenceComparison,
    selection: Selection,
    *,
    operation: str,
    projection: str,
    response_version: int,
    text: bool,
    max_bytes: int,
    patch_verified: bool,
    expected_id: str | None,
    decoding: dict[str, str] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "binding_version": CURSOR_VERSION,
        "operation": operation,
        "projection": projection,
        "response_version": response_version,
        "parser_compatibility": comparison.facts.parser_compatibility,
        "snapshot_id": comparison.snapshot_id,
        "settings": asdict(comparison.facts.settings),
        "selection": asdict(selection),
        "expected_id": expected_id,
        "patch_verified": patch_verified,
        "text": text,
        "max_bytes": max_bytes,
    }
    if decoding is not None:
        payload["decoding"] = decoding
    return _digest(payload)


def _response_envelope(verified: VerifiedEvidence, projection: str) -> dict[str, Any]:
    comparison = verified.comparison
    facts = comparison.facts
    return {
        "snapshot_id": comparison.snapshot_id,
        "patch_sha256": facts.patch_sha256,
        "patch_length": facts.patch_length,
        "patch_verified": verified.patch_verified,
        "parser_compatibility": facts.parser_compatibility,
        "provenance": asdict(comparison.provenance),
        "settings": asdict(facts.settings),
        "projection": projection,
    }


def _require_verified_body(
    verified: VerifiedEvidence, expected_id: str | None, operation_label: str
) -> tuple[bytes, ComparisonEvidence]:
    comparison = verified.comparison
    facts = comparison.facts
    if expected_id is None or expected_id != comparison.snapshot_id:
        raise ValueError("Expected snapshot ID does not match comparison")
    if (
        not verified.patch_verified
        or verified.patch_bytes is None
        or verified.evidence is None
    ):
        raise ValueError(
            f"Verified original patch bytes are required for {operation_label}"
        )
    patch_bytes = verified.patch_bytes
    if (
        verified.evidence.data is not patch_bytes
        and verified.evidence.data != patch_bytes
    ):
        raise ValueError("Verified patch buffer does not match extracted evidence")
    if verified.evidence.facts != facts or len(patch_bytes) != facts.patch_length:
        raise ValueError("Replayed patch facts do not match comparison")
    return patch_bytes, verified.evidence


def _section_metadata(section: SectionEvidence) -> dict[str, Any]:
    return {
        "id": section.id,
        "span": asdict(section.span),
        "sha256": section.sha256,
        "kind": section.kind,
        "old": asdict(section.old),
        "new": asdict(section.new),
        "old_mode": section.old_mode,
        "new_mode": section.new_mode,
        "binary": section.binary,
        "old_label": asdict(section.old_label)
        if section.old_label is not None
        else None,
        "new_label": asdict(section.new_label)
        if section.new_label is not None
        else None,
        "coordinate_status": section.coordinate_status,
        "reason": section.reason,
        "text_decodability": section.text_decodability,
    }


def lookup(
    verified: VerifiedEvidence,
    selection: Selection,
    *,
    operation: str = "lookup",
    response_version: int,
    text: bool,
    max_bytes: int,
    continuation: str | None,
    encode_response: Callable[[dict[str, Any]], bytes],
    expected_id: str | None = None,
) -> bytes:
    """Deliver a paged inventory or detail comparison response."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")

    comparison = verified.comparison
    facts = comparison.facts
    projection = "inventory" if selection.inventory else "detail"
    chosen = select_evidence(facts, selection)
    gaps = [asdict(gap) for gap in facts.gaps]

    units: list[tuple[str, int, int]] = []
    for index, section in enumerate(chosen.sections):
        count = 1 if selection.inventory or not section.edits else len(section.edits)
        units.extend(("section", index, offset) for offset in range(count))
    units.extend(
        ("missing_path", index, 0) for index in range(len(chosen.missing_paths))
    )
    units.extend(
        ("uncertain_path", index, 0) for index in range(len(chosen.uncertain_paths))
    )
    units.extend(
        ("missing_section_id", index, 0)
        for index in range(len(chosen.missing_section_ids))
    )
    units.extend(("omission", index, 0) for index in range(len(chosen.omissions)))
    units.extend(("gap", index, 0) for index in range(len(gaps)))

    binding = _query_binding(
        comparison,
        selection,
        operation=operation,
        projection=projection,
        response_version=response_version,
        text=text,
        max_bytes=max_bytes,
        patch_verified=verified.patch_verified,
        expected_id=expected_id,
    )
    start = (
        0
        if continuation is None
        else _decode_unit_cursor(continuation, binding, len(units))
    )
    common = {
        **_response_envelope(verified, projection),
        "scope": evidence_scope(facts),
        "totals": {
            "matched_sections": len(chosen.sections),
            "requested_paths": len(selection.paths),
            "requested_section_ids": len(selection.section_ids),
            "missing_paths": len(chosen.missing_paths),
            "uncertain_paths": len(chosen.uncertain_paths),
            "missing_section_ids": len(chosen.missing_section_ids),
        },
    }

    def render(end: int) -> bytes:
        sections: list[dict[str, Any]] = []
        page_missing_paths: list[str] = []
        page_uncertain_paths: list[dict[str, Any]] = []
        page_missing_ids: list[int] = []
        page_omissions: list[dict[str, Any]] = []
        page_gaps: list[dict[str, Any]] = []
        for kind, index, offset in units[start:end]:
            if kind == "missing_path":
                page_missing_paths.append(chosen.missing_paths[index])
            elif kind == "uncertain_path":
                page_uncertain_paths.append(chosen.uncertain_paths[index])
            elif kind == "missing_section_id":
                page_missing_ids.append(chosen.missing_section_ids[index])
            elif kind == "omission":
                page_omissions.append(chosen.omissions[index])
            elif kind == "gap":
                page_gaps.append(gaps[index])
            else:
                section = chosen.sections[index]
                if not sections or sections[-1]["id"] != section.id:
                    record = _section_metadata(section)
                    if not selection.inventory:
                        record.update(
                            edits=None if section.edits is None else [],
                            edit_offset=offset,
                            section_final=not section.edits,
                        )
                    sections.append(record)
                if not selection.inventory and section.edits:
                    sections[-1]["edits"].append(asdict(section.edits[offset]))
                    sections[-1]["section_final"] = offset + 1 == len(section.edits)
        complete = end == len(units)
        return encode_response(
            {
                **common,
                "sections": sections,
                "missing_paths": page_missing_paths,
                "uncertain_paths": page_uncertain_paths,
                "missing_section_ids": page_missing_ids,
                "omissions": page_omissions,
                "gaps": page_gaps,
                "delivery_complete": complete,
                "continuation": None if complete else _encode_cursor(binding, end),
            }
        )

    return _paginate_units(
        start,
        len(units),
        max_bytes,
        lambda pos: len(_encode_cursor(binding, pos)),
        render,
    )


def lookup_bytes(
    verified: VerifiedEvidence,
    selection: Selection,
    *,
    operation: str = "lookup",
    response_version: int,
    text: bool,
    max_bytes: int,
    continuation: str | None,
    encode_response: Callable[[dict[str, Any]], bytes],
    expected_id: str | None = None,
) -> bytes:
    """Deliver bounded original patch byte fragments for selected section IDs."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    if selection.inventory or selection.paths or not selection.section_ids:
        raise ValueError(
            "--bytes requires one or more --section-id values and cannot be combined with --inventory or --path"
        )

    patch_bytes, _ = _require_verified_body(verified, expected_id, "bytes projection")
    comparison = verified.comparison
    facts = comparison.facts
    chosen = select_evidence(facts, selection)
    gaps = [asdict(gap) for gap in facts.gaps]
    items: list[tuple[str, int]] = [
        ("section", index) for index in range(len(chosen.sections))
    ]
    items.extend(
        ("missing_section_id", index)
        for index in range(len(chosen.missing_section_ids))
    )
    items.extend(("omission", index) for index in range(len(chosen.omissions)))
    items.extend(("gap", index) for index in range(len(gaps)))

    binding = _query_binding(
        comparison,
        selection,
        operation=operation,
        projection="bytes",
        response_version=response_version,
        text=text,
        max_bytes=max_bytes,
        patch_verified=verified.patch_verified,
        expected_id=expected_id,
    )
    start_item, start_offset = (
        (0, 0)
        if continuation is None
        else _decode_bytes_cursor(continuation, binding, items, chosen.sections)
    )
    common = {
        **_response_envelope(verified, "bytes"),
        "scope": evidence_scope(facts),
        "totals": {
            "matched_sections": len(chosen.sections),
            "requested_section_ids": len(selection.section_ids),
            "missing_section_ids": len(chosen.missing_section_ids),
        },
    }
    patch_view = memoryview(patch_bytes)

    def _fragment(
        section: SectionEvidence, byte_offset: int, byte_length: int
    ) -> dict[str, Any]:
        total_bytes = section.span.end - section.span.start
        abs_start = section.span.start + byte_offset
        encoded = base64.b64encode(
            patch_view[abs_start : abs_start + byte_length]
        ).decode("ascii")
        return {
            "id": section.id,
            "start": section.span.start,
            "total_bytes": total_bytes,
            "sha256": section.sha256,
            "kind": section.kind,
            "coordinate_status": section.coordinate_status,
            "reason": section.reason,
            "byte_offset": byte_offset,
            "byte_length": byte_length,
            "section_final": byte_offset + byte_length == total_bytes,
            "bytes_base64": encoded,
        }

    def render(end_item: int, end_offset: int) -> bytes:
        page_sections: list[dict[str, Any]] = []
        page_missing_ids: list[int] = []
        page_omissions: list[dict[str, Any]] = []
        page_gaps: list[dict[str, Any]] = []
        for idx in range(start_item, end_item):
            kind, sub_index = items[idx]
            if kind == "section":
                section = chosen.sections[sub_index]
                off = start_offset if idx == start_item else 0
                length = (section.span.end - section.span.start) - off
                page_sections.append(_fragment(section, off, length))
            elif kind == "missing_section_id":
                page_missing_ids.append(chosen.missing_section_ids[sub_index])
            elif kind == "omission":
                page_omissions.append(chosen.omissions[sub_index])
            else:
                page_gaps.append(gaps[sub_index])
        if end_offset > 0:
            kind, sub_index = items[end_item]
            if kind != "section":
                raise ValueError("Invalid byte pagination state")
            section = chosen.sections[sub_index]
            off = start_offset if end_item == start_item else 0
            page_sections.append(_fragment(section, off, end_offset - off))
        complete = end_item == len(items) and end_offset == 0
        return encode_response(
            {
                **common,
                "sections": page_sections,
                "missing_section_ids": page_missing_ids,
                "omissions": page_omissions,
                "gaps": page_gaps,
                "delivery_complete": complete,
                "continuation": None
                if complete
                else _encode_cursor(binding, [end_item, end_offset]),
            }
        )

    # Bound whole-item probing without encoding arbitrarily large remainders.
    raw_b64_sum = 0
    min_item_bytes = 0
    max_whole_end = start_item
    for idx in range(start_item, len(items)):
        kind, sub_index = items[idx]
        if kind == "section":
            section = chosen.sections[sub_index]
            off = start_offset if idx == start_item else 0
            rem = (section.span.end - section.span.start) - off
            raw_b64_sum += 4 * ((rem + 2) // 3)
        else:
            min_item_bytes += 1
        if raw_b64_sum + min_item_bytes >= max_bytes:
            break
        max_whole_end = idx + 1

    best_whole = start_item
    best_output: bytes | None = None
    if max_whole_end > start_item:
        low = start_item
        high = start_item + 1
        while True:
            candidate = render(high, 0)
            if len(candidate) <= max_bytes:
                best_whole, best_output, low = high, candidate, high
                if high == max_whole_end:
                    break
                high = min(max_whole_end, start_item + 2 * (high - start_item))
                continue
            if max_whole_end == len(items) and high < len(items):
                remaining_items = len(items) - high
                cursor_len = len(_encode_cursor(binding, [high, 0]))
                if len(candidate) + remaining_items <= max_bytes + cursor_len:
                    final = render(len(items), 0)
                    if len(final) <= max_bytes:
                        return final
            while high - low > 1:
                middle = (low + high) // 2
                candidate = render(middle, 0)
                if len(candidate) <= max_bytes:
                    best_whole, best_output, low = middle, candidate, middle
                else:
                    high = middle
            break

    if best_whole == len(items):
        if best_output is None:
            raise ValueError(
                "Byte budget cannot fit the next lookup page; increase --max-bytes"
            )
        return best_output

    next_kind, next_sub = items[best_whole]
    if next_kind == "section":
        section = chosen.sections[next_sub]
        sec_offset = start_offset if best_whole == start_item else 0
        remaining = (section.span.end - section.span.start) - sec_offset
        if remaining > 1:
            first_partial = render(best_whole, sec_offset + 1)
            if len(first_partial) <= max_bytes:
                best_output = first_partial
                slack = max_bytes - len(first_partial)
                low_k = 1
                high_k = min(remaining - 1, 3 * (slack // 4) + 3)
                if high_k > low_k:
                    top = render(best_whole, sec_offset + high_k)
                    if len(top) <= max_bytes:
                        return top
                    while high_k - low_k > 1:
                        mid_k = (low_k + high_k) // 2
                        candidate = render(best_whole, sec_offset + mid_k)
                        if len(candidate) <= max_bytes:
                            best_output, low_k = candidate, mid_k
                        else:
                            high_k = mid_k
                return best_output

    if best_output is not None:
        return best_output
    raise ValueError(
        "Byte budget cannot fit the next lookup page; increase --max-bytes"
    )


def lookup_agreement(
    verified: VerifiedEvidence,
    selection: Selection,
    *,
    old_file: str | None,
    old_absent: bool,
    new_file: str | None,
    new_absent: bool,
    max_bytes: int,
    continuation: str | None,
    encode_response: Callable[[dict[str, Any]], bytes],
    expected_id: str | None = None,
) -> bytes:
    """Check one verified section against caller-supplied complete sides."""
    if continuation is not None:
        raise ValueError("--check-sources does not accept --continuation")
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    if selection.inventory or selection.paths or len(selection.section_ids) != 1:
        raise ValueError(
            "--check-sources requires exactly one distinct --section-id and cannot be combined with --inventory or --path"
        )
    if (old_file is not None and old_absent) or (new_file is not None and new_absent):
        raise ValueError("Cannot combine a source file with absence on the same side")

    _, evidence = _require_verified_body(verified, expected_id, "source agreement")
    facts = verified.comparison.facts
    section_id = selection.section_ids[0]
    if not 1 <= section_id <= len(facts.sections):
        raise ValueError(f"Unknown section ID: {section_id}")
    section = facts.sections[section_id - 1]

    old_side = read_supplied_side(old_file, old_absent)
    new_side = read_supplied_side(new_file, new_absent)
    agreement = check_section_agreement(evidence, section_id, old_side, new_side)

    output = encode_response(
        {
            **_response_envelope(verified, "agreement"),
            "section": _section_metadata(section),
            "sides": {
                "old": asdict(agreement.old_side),
                "new": asdict(agreement.new_side),
            },
            "transformation": asdict(agreement.transformation),
            "git_blobs": {
                "old": asdict(agreement.old_blob),
                "new": asdict(agreement.new_blob),
            },
        }
    )
    if len(output) > max_bytes:
        raise ValueError(
            "Byte budget cannot fit the source agreement response; increase --max-bytes"
        )
    return output


def resolve_text_decoding(
    settings: EvidenceSettings,
    *,
    content_encoding: str | None = None,
    old_encoding: str | None = None,
    new_encoding: str | None = None,
) -> dict[str, str]:
    """Resolve strict read-time decoding settings for the text projection."""
    if content_encoding is not None and (
        old_encoding is not None or new_encoding is not None
    ):
        raise ValueError(
            "Cannot combine --content-encoding with --old-encoding or --new-encoding"
        )
    if (old_encoding is None) != (new_encoding is None):
        raise ValueError(
            "--old-encoding and --new-encoding must be supplied together; use --content-encoding for a single section encoding"
        )
    has_override = content_encoding is not None or old_encoding is not None
    if has_override and settings.encoding in TRANSPORT_CODECS:
        raise ValueError(
            "Per-section encoding overrides are not supported for UTF-16 or UTF-32 transport patches"
        )
    if content_encoding is not None:
        codec = resolve_content_codec(content_encoding)
        return {"mode": "uniform", "old_encoding": codec, "new_encoding": codec}
    if old_encoding is not None and new_encoding is not None:
        old_codec = resolve_content_codec(old_encoding)
        new_codec = resolve_content_codec(new_encoding)
        return {
            "mode": "split",
            "old_encoding": old_codec,
            "new_encoding": new_codec,
        }
    return {
        "mode": "default",
        "old_encoding": settings.encoding,
        "new_encoding": settings.encoding,
    }


def _decode_hunk_line(
    raw: bytes,
    operation: Operation,
    decoding: dict[str, str],
) -> tuple[Literal["decoded", "undecodable"], str | None, str | None]:
    if operation == "remove":
        try:
            return "decoded", raw.decode(decoding["old_encoding"]), None
        except UnicodeDecodeError:
            return "undecodable", None, "undecodable_bytes"
    if operation == "add":
        try:
            return "decoded", raw.decode(decoding["new_encoding"]), None
        except UnicodeDecodeError:
            return "undecodable", None, "undecodable_bytes"
    if decoding["old_encoding"] == decoding["new_encoding"]:
        try:
            return "decoded", raw.decode(decoding["old_encoding"]), None
        except UnicodeDecodeError:
            return "undecodable", None, "undecodable_bytes"
    try:
        old_text = raw.decode(decoding["old_encoding"])
        new_text = raw.decode(decoding["new_encoding"])
    except UnicodeDecodeError:
        return "undecodable", None, "undecodable_bytes"
    if old_text != new_text:
        return "undecodable", None, "ambiguous_context_encoding"
    return "decoded", old_text, None


def lookup_text(
    verified: VerifiedEvidence,
    selection: Selection,
    *,
    content_encoding: str | None = None,
    old_encoding: str | None = None,
    new_encoding: str | None = None,
    operation: str = "lookup",
    response_version: int,
    text: bool,
    max_bytes: int,
    continuation: str | None,
    encode_response: Callable[[dict[str, Any]], bytes],
    expected_id: str | None = None,
) -> bytes:
    """Deliver bounded strictly decoded hunk text for one verified section."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    if selection.inventory or selection.paths or len(selection.section_ids) != 1:
        raise ValueError(
            "--section-text requires exactly one distinct --section-id and cannot be combined with --inventory or --path"
        )

    patch_bytes, evidence = _require_verified_body(
        verified, expected_id, "section text projection"
    )
    comparison = verified.comparison
    facts = comparison.facts
    decoding = resolve_text_decoding(
        facts.settings,
        content_encoding=content_encoding,
        old_encoding=old_encoding,
        new_encoding=new_encoding,
    )
    section_id = selection.section_ids[0]
    if type(section_id) is not int or not 1 <= section_id <= len(facts.sections):
        raise ValueError(f"Unknown section ID: {section_id}")
    if len(evidence.hunks) != len(facts.sections):
        raise ValueError("Comparison evidence hunks do not match sections")

    section = facts.sections[section_id - 1]
    section_hunks = evidence.hunks[section_id - 1]
    units: list[tuple[int, int, dict[str, Any]]] = []
    if (
        section.coordinate_status != "unavailable"
        and section.text_decodability != "not_applicable"
    ):
        if section.edits and not section_hunks:
            raise ValueError("Missing hunk evidence for section")
        width = SUPPORTED_CODECS[facts.settings.encoding][0]
        for hunk_idx, hunk in enumerate(section_hunks):
            old_line = hunk.old_start
            new_line = hunk.new_start
            for line_idx, event in enumerate(hunk.events):
                if event.operation == "context":
                    cur_old: int | None = old_line
                    cur_new: int | None = new_line
                    old_line += 1
                    new_line += 1
                elif event.operation == "remove":
                    cur_old, cur_new = old_line, None
                    old_line += 1
                else:
                    cur_old, cur_new = None, new_line
                    new_line += 1
                span = event_content_span(event, width)
                raw = patch_bytes[span.start : span.end]
                source_terminator: Terminator = (
                    "none"
                    if (event.no_newline_old or event.no_newline_new)
                    else event.terminator
                )
                status, decoded_text, reason = _decode_hunk_line(
                    raw, event.operation, decoding
                )
                units.append(
                    (
                        hunk_idx,
                        line_idx,
                        {
                            "operation": event.operation,
                            "old_line": cur_old,
                            "new_line": cur_new,
                            "status": status,
                            "text": decoded_text,
                            "reason": reason,
                            "span": {"start": span.start, "end": span.end},
                            "terminator": source_terminator,
                            "no_newline_old": event.no_newline_old,
                            "no_newline_new": event.no_newline_new,
                        },
                    )
                )

    binding = _query_binding(
        comparison,
        selection,
        operation=operation,
        projection="text",
        response_version=response_version,
        text=text,
        max_bytes=max_bytes,
        patch_verified=verified.patch_verified,
        expected_id=expected_id,
        decoding=decoding,
    )
    start = (
        0
        if continuation is None
        else _decode_unit_cursor(continuation, binding, len(units))
    )
    common = {
        **_response_envelope(verified, "text"),
        "section": _section_metadata(section),
        "decoding": decoding,
    }

    def render(end: int) -> bytes:
        page_hunks: list[dict[str, Any]] = []
        current_hunk_idx = -1
        for hunk_idx, line_idx, line_record in units[start:end]:
            hunk = section_hunks[hunk_idx]
            if hunk_idx != current_hunk_idx:
                current_hunk_idx = hunk_idx
                page_hunks.append(
                    {
                        "hunk_index": hunk_idx + 1,
                        "old_start": hunk.old_start,
                        "old_count": hunk.old_count,
                        "new_start": hunk.new_start,
                        "new_count": hunk.new_count,
                        "line_offset": line_idx,
                        "hunk_final": line_idx + 1 == len(hunk.events),
                        "lines": [line_record],
                    }
                )
            else:
                page_hunks[-1]["lines"].append(line_record)
                page_hunks[-1]["hunk_final"] = line_idx + 1 == len(hunk.events)
        complete = end == len(units)
        return encode_response(
            {
                **common,
                "hunks": page_hunks,
                "delivery_complete": complete,
                "continuation": None if complete else _encode_cursor(binding, end),
            }
        )

    return _paginate_units(
        start,
        len(units),
        max_bytes,
        lambda pos: len(_encode_cursor(binding, pos)),
        render,
    )
