"""Comparison identity, exact selection and bounded delivery."""

import base64
import hashlib
import json
import os
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .comparison import ComparisonFacts, SectionFacts, extract_comparison

IDENTITY_VERSION = 1
CURSOR_VERSION = 1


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
class Comparison:
    facts: ComparisonFacts
    provenance: Provenance

    @property
    def snapshot_id(self) -> str:
        return _digest(
            {
                "identity_version": IDENTITY_VERSION,
                "facts": asdict(self.facts),
                "provenance": asdict(self.provenance),
            }
        )


def read_comparison(path: str, encoding: str, provenance: Provenance) -> Comparison:
    return Comparison(extract_comparison(read_local_bytes(path), encoding), provenance)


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
    inventory: bool, paths: list[str], section_ids: list[int]
) -> Selection:
    if inventory == bool(paths or section_ids):
        raise ValueError("Select either --inventory or --path/--section-id")
    if any(not isinstance(path, str) or not path or "\0" in path for path in paths):
        raise ValueError("Paths must be non-empty literal names")
    if any(type(value) is not int or value < 1 for value in section_ids):
        raise ValueError("Section IDs must be positive integers")
    return Selection(
        inventory, tuple(dict.fromkeys(paths)), tuple(dict.fromkeys(section_ids))
    )


def _encode_cursor(binding: str, position: int) -> str:
    data = canonical_json([CURSOR_VERSION, binding, position])
    return (
        base64.urlsafe_b64encode(data).decode("ascii")
        + "."
        + hashlib.sha256(data).hexdigest()
    )


def _decode_cursor(token: str, binding: str, length: int) -> int:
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
            or type(cursor[2]) is not int
            or not 0 < cursor[2] < length
            or token != _encode_cursor(binding, cursor[2])
        ):
            raise ValueError
        return cursor[2]
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("Invalid continuation for this comparison and query") from None


def _section_metadata(section: SectionFacts) -> dict[str, Any]:
    return {
        "id": section.id,
        "kind": section.kind,
        "old_path": section.old_path,
        "new_path": section.new_path,
        "old_mode": section.old_mode,
        "new_mode": section.new_mode,
        "binary": section.binary,
        "coordinate_status": section.coordinate_status,
        "reason": section.reason,
    }


def lookup(
    comparison: Comparison,
    selection: Selection,
    *,
    response_version: int,
    text: bool,
    max_bytes: int,
    continuation: str | None,
    encode_response: Callable[[dict[str, Any]], bytes],
    patch_verified: bool = True,
    expected_id: str | None = None,
) -> bytes:
    """Deliver a page of complete records, edit blocks and request outcomes."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")

    facts = comparison.facts
    snapshot_id = comparison.snapshot_id
    paths = set(selection.paths)
    ids = set(selection.section_ids)
    found_paths: set[str] = set()
    found_ids: set[int] = set()
    selected = []
    omissions = []
    for section in facts.sections:
        names = {
            name for name in (section.old_path, section.new_path) if name is not None
        }
        if selection.inventory or section.id in ids or names & paths:
            selected.append(section)
            found_paths.update(names & paths)
            found_ids.add(section.id)
        if section.kind == "unsupported":
            omissions.append({"section_id": section.id, "reason": section.reason})
    missing_paths = [path for path in selection.paths if path not in found_paths]
    missing_ids = [id_ for id_ in selection.section_ids if id_ not in found_ids]

    # Each position represents an indivisible output item. Detail records with
    # edits occupy one position per block, with metadata repeated on resumption.
    units: list[tuple[str, int, int]] = []
    for index, section in enumerate(selected):
        count = 1 if selection.inventory or not section.edits else len(section.edits)
        units.extend(("section", index, offset) for offset in range(count))
    units.extend(("missing_path", index, 0) for index in range(len(missing_paths)))
    units.extend(("missing_section_id", index, 0) for index in range(len(missing_ids)))
    units.extend(("omission", index, 0) for index in range(len(omissions)))

    binding = _digest(
        {
            "snapshot_id": snapshot_id,
            "response_version": response_version,
            "selection": asdict(selection),
            "text": text,
            "max_bytes": max_bytes,
            "patch_verified": patch_verified,
            "expected_id": expected_id,
        }
    )
    start = (
        0 if continuation is None else _decode_cursor(continuation, binding, len(units))
    )
    common = {
        "snapshot_id": snapshot_id,
        "patch_sha256": facts.patch_sha256,
        "patch_verified": patch_verified,
        "parser_compatibility": facts.parser_compatibility,
        "provenance": asdict(comparison.provenance),
        "settings": asdict(facts.settings),
        "projection": "inventory" if selection.inventory else "detail",
        "scope": {
            "sections": len(facts.sections),
            "omissions": facts.omissions,
            "complete": facts.omissions == 0,
        },
        "totals": {
            "matched_sections": len(selected),
            "requested_paths": len(selection.paths),
            "requested_section_ids": len(selection.section_ids),
            "missing_paths": len(missing_paths),
            "missing_section_ids": len(missing_ids),
        },
    }

    def render(end: int) -> bytes:
        sections: list[dict[str, Any]] = []
        page_missing_paths: list[str] = []
        page_missing_ids: list[int] = []
        page_omissions: list[dict[str, Any]] = []
        for kind, index, offset in units[start:end]:
            if kind == "missing_path":
                page_missing_paths.append(missing_paths[index])
            elif kind == "missing_section_id":
                page_missing_ids.append(missing_ids[index])
            elif kind == "omission":
                page_omissions.append(omissions[index])
            else:
                section = selected[index]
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
                "missing_section_ids": page_missing_ids,
                "omissions": page_omissions,
                "delivery_complete": complete,
                "continuation": None if complete else _encode_cursor(binding, end),
            }
        )

    # Probe geometrically, then bisect the last interval. The final page may be
    # shorter than a partial page because it has no continuation token.
    if start == len(units):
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
            if high == len(units):
                return candidate
            high = min(len(units), start + 2 * (high - start))
        # Finishing saves at most the ASCII cursor length. Each further unit
        # adds at least one JSON byte, even when section_final becomes true.
        remaining = len(units) - high
        if remaining and len(candidate) + remaining <= max_bytes + len(
            _encode_cursor(binding, high)
        ):
            final = render(len(units))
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
