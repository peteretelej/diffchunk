"""Unit tests for complete two-sided source agreement and Git blob checks."""

import hashlib
import os
from dataclasses import asdict
from pathlib import Path

import pytest

from src.agreement import (
    check_git_blob,
    check_section_agreement,
    git_blob_digest,
    read_supplied_side,
    supplied_absent,
    supplied_present,
    supplied_unavailable,
)
from src.comparison import (
    ComparisonEvidence,
    GitObjectFormat,
    PathSemantics,
    extract_evidence,
    replay_evidence,
)

SHA1_ZERO = "0" * 40
SHA256_ZERO = "0" * 64
SHA1_EMPTY = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
SHA256_EMPTY = "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"


def _blob_id(content: bytes, algorithm: str = "sha1") -> str:
    return hashlib.new(
        algorithm, f"blob {len(content)}\0".encode("ascii") + content
    ).hexdigest()


def _modify_patch(
    path: str,
    body: str,
    *,
    old_blob: str | None = None,
    new_blob: str | None = None,
    mode: str | None = "100644",
) -> bytes:
    lines = [f"diff --git a/{path} b/{path}"]
    if old_blob is not None and new_blob is not None:
        index_line = f"index {old_blob}..{new_blob}"
        if mode is not None:
            index_line += f" {mode}"
        lines.append(index_line)
    lines.extend([f"--- a/{path}", f"+++ b/{path}"])
    return ("\n".join(lines) + "\n" + body).encode("utf-8")


def _extract(
    raw: bytes,
    *,
    encoding: str = "auto",
    paths: PathSemantics = "git",
    git_object_format: GitObjectFormat = "unknown",
) -> ComparisonEvidence:
    return extract_evidence(raw, encoding, paths, git_object_format)


def test_modify_agreement_and_context_add_remove_mismatches():
    old = b"ctx1\nold\nctx2\n"
    new = b"ctx1\nnew\nctx2\n"
    raw = _modify_patch(
        "f.txt",
        "@@ -1,3 +1,3 @@\n ctx1\n-old\n+new\n ctx2\n",
        old_blob=_blob_id(old),
        new_blob=_blob_id(new),
    )
    ev = _extract(raw, git_object_format="sha1")

    ok = check_section_agreement(ev, 1, supplied_present(old), supplied_present(new))
    assert ok.transformation.status == "agreement"
    assert ok.transformation.reason is None
    assert ok.old_blob.status == "match"
    assert ok.old_blob.algorithm == "sha1"
    assert ok.new_blob.status == "match"
    assert ok.new_blob.algorithm == "sha1"
    assert ok.old_side.status == "present" and ok.old_side.byte_length == len(old)
    assert ok.old_side.sha256 == hashlib.sha256(old).hexdigest()
    assert ok.new_side.status == "present" and ok.new_side.byte_length == len(new)
    assert ok.new_side.sha256 == hashlib.sha256(new).hexdigest()

    # Altered context, removal, and addition each fail transformation.
    bad_ctx = check_section_agreement(
        ev, 1, supplied_present(b"CTX1\nold\nctx2\n"), supplied_present(new)
    )
    assert bad_ctx.transformation.status == "mismatch"
    assert bad_ctx.transformation.reason == "hunk_content_mismatch"
    assert bad_ctx.old_blob.status == "mismatch"
    assert bad_ctx.new_blob.status == "match"

    bad_rem = check_section_agreement(
        ev, 1, supplied_present(b"ctx1\nOLD\nctx2\n"), supplied_present(new)
    )
    assert bad_rem.transformation.status == "mismatch"
    assert bad_rem.transformation.reason == "hunk_content_mismatch"

    bad_add = check_section_agreement(
        ev, 1, supplied_present(old), supplied_present(b"ctx1\nNEW\nctx2\n")
    )
    assert bad_add.transformation.status == "mismatch"
    assert bad_add.transformation.reason == "hunk_content_mismatch"
    assert bad_add.old_blob.status == "match"
    assert bad_add.new_blob.status == "mismatch"


def test_addition_and_deletion_with_hunks():
    content = b"line1\nline2\n"
    add_raw = (
        f"diff --git a/add.txt b/add.txt\n"
        f"new file mode 100644\n"
        f"index {SHA1_ZERO}..{_blob_id(content)}\n"
        f"--- /dev/null\n"
        f"+++ b/add.txt\n"
        f"@@ -0,0 +1,2 @@\n+line1\n+line2\n"
    ).encode()
    add_ev = _extract(add_raw, git_object_format="sha1")

    res = check_section_agreement(
        add_ev, 1, supplied_absent(), supplied_present(content)
    )
    assert res.transformation.status == "agreement"
    assert res.old_blob.status == "unavailable"
    assert res.old_blob.reason == "absent_side"
    assert res.new_blob.status == "match"

    # Extra trailing line on addition fails.
    extra = check_section_agreement(
        add_ev, 1, supplied_absent(), supplied_present(content + b"extra\n")
    )
    assert extra.transformation.status == "mismatch"
    assert extra.transformation.reason == "trailing_content_mismatch"
    assert extra.new_blob.status == "mismatch"

    # Short file on addition fails.
    short = check_section_agreement(
        add_ev, 1, supplied_absent(), supplied_present(b"line1\n")
    )
    assert short.transformation.status == "mismatch"
    assert short.transformation.reason == "hunk_out_of_bounds"

    # Deletion with hunks.
    del_raw = (
        f"diff --git a/del.txt b/del.txt\n"
        f"deleted file mode 100644\n"
        f"index {_blob_id(content)}..{SHA1_ZERO}\n"
        f"--- a/del.txt\n"
        f"+++ /dev/null\n"
        f"@@ -1,2 +0,0 @@\n-line1\n-line2\n"
    ).encode()
    del_ev = _extract(del_raw, git_object_format="sha1")

    del_ok = check_section_agreement(
        del_ev, 1, supplied_present(content), supplied_absent()
    )
    assert del_ok.transformation.status == "agreement"
    assert del_ok.old_blob.status == "match"
    assert del_ok.new_blob.status == "unavailable"
    assert del_ok.new_blob.reason == "absent_side"

    del_bad = check_section_agreement(
        del_ev, 1, supplied_present(b"line1\nOTHER\n"), supplied_absent()
    )
    assert del_bad.transformation.status == "mismatch"
    assert del_bad.old_blob.status == "mismatch"


def test_shifted_hunk_coordinates_and_zero_count_insertions_deletions():
    # Insertion at start of non-empty file (@@ -0,0 +1 @@).
    ev_start = _extract(_modify_patch("f.txt", "@@ -0,0 +1 @@\n+head\n"))
    assert (
        check_section_agreement(
            ev_start, 1, supplied_present(b"a\nb\n"), supplied_present(b"head\na\nb\n")
        ).transformation.status
        == "agreement"
    )
    assert (
        check_section_agreement(
            ev_start, 1, supplied_present(b"a\nb\n"), supplied_present(b"a\nhead\nb\n")
        ).transformation.status
        == "mismatch"
    )

    # Insertion after line 1 (@@ -1,0 +2 @@).
    ev_mid = _extract(_modify_patch("f.txt", "@@ -1,0 +2 @@\n+mid\n"))
    assert (
        check_section_agreement(
            ev_mid, 1, supplied_present(b"a\nb\n"), supplied_present(b"a\nmid\nb\n")
        ).transformation.status
        == "agreement"
    )

    # Deletion of middle line (@@ -2 +1,0 @@).
    ev_del_mid = _extract(_modify_patch("f.txt", "@@ -2 +1,0 @@\n-mid\n"))
    assert (
        check_section_agreement(
            ev_del_mid, 1, supplied_present(b"a\nmid\nb\n"), supplied_present(b"a\nb\n")
        ).transformation.status
        == "agreement"
    )

    # Deletion of only line leaving empty present file (@@ -1 +0,0 @@).
    ev_to_empty = _extract(_modify_patch("f.txt", "@@ -1 +0,0 @@\n-only\n"))
    assert (
        check_section_agreement(
            ev_to_empty, 1, supplied_present(b"only\n"), supplied_present(b"")
        ).transformation.status
        == "agreement"
    )

    # Addition into empty present file (@@ -0,0 +1 @@).
    ev_from_empty = _extract(_modify_patch("f.txt", "@@ -0,0 +1 @@\n+only\n"))
    assert (
        check_section_agreement(
            ev_from_empty, 1, supplied_present(b""), supplied_present(b"only\n")
        ).transformation.status
        == "agreement"
    )

    # Shifted hunk coordinates (hunk claims line 2 when change is at line 3).
    ev_shifted = _extract(_modify_patch("f.txt", "@@ -2 +2 @@\n-old\n+new\n"))
    shifted_res = check_section_agreement(
        ev_shifted,
        1,
        supplied_present(b"a\nb\nold\n"),
        supplied_present(b"a\nb\nnew\n"),
    )
    assert shifted_res.transformation.status == "mismatch"

    # Mismatched unchanged prefix counts (@@ -2 +3 @@).
    ev_skewed = _extract(_modify_patch("f.txt", "@@ -2 +3 @@\n-old\n+new\n"))
    skewed_res = check_section_agreement(
        ev_skewed,
        1,
        supplied_present(b"a\nold\n"),
        supplied_present(b"a\nb\nnew\n"),
    )
    assert skewed_res.transformation.status == "mismatch"
    assert skewed_res.transformation.reason == "unchanged_region_mismatch"


def test_single_same_length_byte_mutation_before_between_after_and_unequal_tails():
    old = b"111\nold1\n222\nold2\n333\n"
    new = b"111\nnew1\n222\nnew2\n333\n"
    raw = _modify_patch(
        "f.txt",
        "@@ -2 +2 @@\n-old1\n+new1\n@@ -4 +4 @@\n-old2\n+new2\n",
        old_blob=_blob_id(old),
        new_blob=_blob_id(new),
    )
    ev = _extract(raw, git_object_format="sha1")

    assert (
        check_section_agreement(
            ev, 1, supplied_present(old), supplied_present(new)
        ).transformation.status
        == "agreement"
    )

    # Single same-length byte mutated before hunk 1.
    before = check_section_agreement(
        ev, 1, supplied_present(old), supplied_present(b"11X\nnew1\n222\nnew2\n333\n")
    )
    assert before.transformation.status == "mismatch"
    assert before.transformation.reason == "unchanged_region_mismatch"

    # Single same-length byte mutated between hunk 1 and hunk 2.
    between = check_section_agreement(
        ev, 1, supplied_present(old), supplied_present(b"111\nnew1\n22X\nnew2\n333\n")
    )
    assert between.transformation.status == "mismatch"
    assert between.transformation.reason == "unchanged_region_mismatch"

    # Single same-length byte mutated after hunk 2.
    after = check_section_agreement(
        ev, 1, supplied_present(old), supplied_present(b"111\nnew1\n222\nnew2\n33X\n")
    )
    assert after.transformation.status == "mismatch"
    assert after.transformation.reason == "trailing_content_mismatch"

    # Unequal tails (extra line on new, extra line on old, missing final LF in tail).
    for o_bytes, n_bytes in [
        (old, new + b"444\n"),
        (old + b"444\n", new),
        (old[:-1], new),
        (old, new[:-1]),
    ]:
        tail = check_section_agreement(
            ev, 1, supplied_present(o_bytes), supplied_present(n_bytes)
        )
        assert tail.transformation.status == "mismatch"
        assert tail.transformation.reason == "trailing_content_mismatch"

    # Same unrelated byte mutated on BOTH sides preserves transformation agreement
    # while conflicting with full Git blob labels on both sides.
    both_mutated_old = b"11X\nold1\n222\nold2\n333\n"
    both_mutated_new = b"11X\nnew1\n222\nnew2\n333\n"
    both = check_section_agreement(
        ev, 1, supplied_present(both_mutated_old), supplied_present(both_mutated_new)
    )
    assert both.transformation.status == "agreement"
    assert both.old_blob.status == "mismatch"
    assert both.old_blob.reason == "blob_digest_mismatch"
    assert both.new_blob.status == "mismatch"
    assert both.new_blob.reason == "blob_digest_mismatch"


def test_missing_final_newlines_and_raw_crlf_and_terminal_literal_cr():
    # Raw Git CRLF sources in LF-framed patch.
    crlf_old = b"same\r\nold\r\nend\r\n"
    crlf_new = b"same\r\nnew\r\nend\r\n"
    crlf_raw = _modify_patch(
        "win.txt",
        "@@ -1,3 +1,3 @@\n same\r\n-old\r\n+new\r\n end\r\n",
        old_blob=_blob_id(crlf_old),
        new_blob=_blob_id(crlf_new),
    )
    crlf_ev = _extract(crlf_raw, git_object_format="sha1")
    crlf_ok = check_section_agreement(
        crlf_ev, 1, supplied_present(crlf_old), supplied_present(crlf_new)
    )
    assert crlf_ok.transformation.status == "agreement"
    assert crlf_ok.old_blob.status == "match"
    assert crlf_ok.new_blob.status == "match"

    # Stripping CR from supplied source must mismatch (no normalization).
    crlf_bad = check_section_agreement(
        crlf_ev,
        1,
        supplied_present(crlf_old.replace(b"\r\n", b"\n")),
        supplied_present(crlf_new),
    )
    assert crlf_bad.transformation.status == "mismatch"

    # Terminal literal CR with no-newline marker.
    cr_old = b"old\r"
    cr_new = b"new\r\n"
    cr_raw = _modify_patch(
        "cr.txt",
        "@@ -1 +1 @@\n-old\r\n\\ No newline at end of file\n+new\r\n",
        old_blob=_blob_id(cr_old),
        new_blob=_blob_id(cr_new),
    )
    cr_ev = _extract(cr_raw, git_object_format="sha1")
    cr_ok = check_section_agreement(
        cr_ev, 1, supplied_present(cr_old), supplied_present(cr_new)
    )
    assert cr_ok.transformation.status == "agreement"
    assert cr_ok.old_blob.status == "match"
    assert cr_ok.new_blob.status == "match"

    # Neither b"old" nor b"old\r\n" matches b"old\r".
    for wrong in (b"old", b"old\r\n", b"old\r\nmore\n"):
        assert (
            check_section_agreement(
                cr_ev, 1, supplied_present(wrong), supplied_present(cr_new)
            ).transformation.status
            == "mismatch"
        )

    # Context line with no-newline marker.
    ctx_ev = _extract(
        _modify_patch(
            "ctx.txt",
            "@@ -1,2 +1,2 @@\n-a\n+b\n tail\n\\ No newline at end of file\n",
        )
    )
    assert (
        check_section_agreement(
            ctx_ev, 1, supplied_present(b"a\ntail"), supplied_present(b"b\ntail")
        ).transformation.status
        == "agreement"
    )
    assert (
        check_section_agreement(
            ctx_ev, 1, supplied_present(b"a\ntail\n"), supplied_present(b"b\ntail")
        ).transformation.status
        == "mismatch"
    )

    # Other side continues after no-newline marker on old side.
    cont_ev = _extract(
        _modify_patch(
            "cont.txt",
            "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n@@ -1,0 +2 @@\n+then\n",
        )
    )
    assert (
        check_section_agreement(
            cont_ev, 1, supplied_present(b"old"), supplied_present(b"new\nthen\n")
        ).transformation.status
        == "agreement"
    )
    assert (
        check_section_agreement(
            cont_ev,
            1,
            supplied_present(b"old"),
            supplied_present(b"new\nthen\nextra\n"),
        ).transformation.status
        == "mismatch"
    )


def test_absent_versus_empty_and_unconfirmed_empty():
    # Known-empty SHA-1 add.
    empty_add_raw = (
        f"diff --git a/empty.txt b/empty.txt\n"
        f"new file mode 100644\n"
        f"index {SHA1_ZERO}..{SHA1_EMPTY}\n"
    ).encode()
    ev_add = _extract(empty_add_raw, git_object_format="sha1")
    ok_add = check_section_agreement(
        ev_add, 1, supplied_absent(), supplied_present(b"")
    )
    assert ok_add.transformation.status == "agreement"
    assert ok_add.old_blob.status == "unavailable"
    assert ok_add.old_blob.reason == "absent_side"
    assert ok_add.new_blob.status == "match"

    nonempty_add = check_section_agreement(
        ev_add, 1, supplied_absent(), supplied_present(b"x")
    )
    assert nonempty_add.transformation.status == "mismatch"
    assert nonempty_add.transformation.reason == "expected_empty_new_file"
    assert nonempty_add.new_blob.status == "mismatch"

    # Zero-byte file is present, not absent: contradicts absent old side!
    wrong_presence = check_section_agreement(
        ev_add, 1, supplied_present(b""), supplied_present(b"")
    )
    assert wrong_presence.transformation.status == "mismatch"
    assert wrong_presence.transformation.reason == "old_side_unexpectedly_present"
    assert wrong_presence.new_blob.status == "match"

    # Known-empty SHA-256 delete.
    empty_del_raw = (
        f"diff --git a/empty.txt b/empty.txt\n"
        f"deleted file mode 100644\n"
        f"index {SHA256_EMPTY}..{SHA256_ZERO}\n"
    ).encode()
    ev_del = _extract(empty_del_raw, git_object_format="sha256")
    ok_del = check_section_agreement(
        ev_del, 1, supplied_present(b""), supplied_absent()
    )
    assert ok_del.transformation.status == "agreement"
    assert ok_del.old_blob.status == "match"
    assert ok_del.old_blob.algorithm == "sha256"
    assert ok_del.new_blob.status == "unavailable"

    nonempty_del = check_section_agreement(
        ev_del, 1, supplied_present(b"\n"), supplied_absent()
    )
    assert nonempty_del.transformation.status == "mismatch"
    assert nonempty_del.transformation.reason == "expected_empty_old_file"

    # Unconfirmed empty file (abbreviated index labels) never agrees.
    unconfirmed_raw = (
        b"diff --git a/e.txt b/e.txt\nnew file mode 100644\nindex 0000000..e69de29\n"
    )
    ev_unconfirmed = _extract(unconfirmed_raw, git_object_format="sha1")
    unc = check_section_agreement(
        ev_unconfirmed, 1, supplied_absent(), supplied_present(b"")
    )
    assert unc.transformation.status == "insufficient_evidence"
    assert unc.transformation.reason == "unconfirmed_empty_file"
    assert unc.new_blob.status == "unavailable"
    assert unc.new_blob.reason == "abbreviated_git_object_label"


def test_metadata_only_rename_copy_mode_and_moves_with_edits():
    body = b"same content\n"
    blob = _blob_id(body)

    # Pure rename (no edits).
    rename_raw = (
        b"diff --git a/old.txt b/new.txt\n"
        b"similarity index 100%\n"
        b"rename from old.txt\n"
        b"rename to new.txt\n"
    )
    ev_rename = _extract(rename_raw)
    assert (
        check_section_agreement(
            ev_rename, 1, supplied_present(body), supplied_present(body)
        ).transformation.status
        == "agreement"
    )
    diff_rename = check_section_agreement(
        ev_rename, 1, supplied_present(body), supplied_present(b"different\n")
    )
    assert diff_rename.transformation.status == "mismatch"
    assert diff_rename.transformation.reason == "unchanged_content_mismatch"

    # Pure copy (no edits).
    copy_raw = (
        b"diff --git a/src.txt b/dst.txt\n"
        b"similarity index 100%\n"
        b"copy from src.txt\n"
        b"copy to dst.txt\n"
    )
    ev_copy = _extract(copy_raw)
    assert (
        check_section_agreement(
            ev_copy, 1, supplied_present(body), supplied_present(body)
        ).transformation.status
        == "agreement"
    )
    assert (
        check_section_agreement(
            ev_copy, 1, supplied_present(body), supplied_present(b"other\n")
        ).transformation.status
        == "mismatch"
    )

    # Pure mode change with matching full index labels.
    mode_raw = (
        f"diff --git a/run.sh b/run.sh\n"
        f"old mode 100644\n"
        f"new mode 100755\n"
        f"index {blob}..{blob}\n"
    ).encode()
    ev_mode = _extract(mode_raw, git_object_format="sha1")
    ok_mode = check_section_agreement(
        ev_mode, 1, supplied_present(body), supplied_present(body)
    )
    assert ok_mode.transformation.status == "agreement"
    assert ok_mode.old_blob.status == "match"
    assert ok_mode.new_blob.status == "match"

    bad_mode = check_section_agreement(
        ev_mode, 1, supplied_present(body), supplied_present(b"changed\n")
    )
    assert bad_mode.transformation.status == "mismatch"
    assert bad_mode.transformation.reason == "unchanged_content_mismatch"
    assert bad_mode.old_blob.status == "match"
    assert bad_mode.new_blob.status == "mismatch"

    # Rename with edits uses ordinary hunk checking.
    rename_edit_raw = (
        b"diff --git a/old.txt b/new.txt\n"
        b"similarity index 50%\n"
        b"rename from old.txt\n"
        b"rename to new.txt\n"
        b"--- a/old.txt\n"
        b"+++ b/new.txt\n"
        b"@@ -1,2 +1,2 @@\n keep\n-old\n+new\n"
    )
    ev_re = _extract(rename_edit_raw)
    assert (
        check_section_agreement(
            ev_re, 1, supplied_present(b"keep\nold\n"), supplied_present(b"keep\nnew\n")
        ).transformation.status
        == "agreement"
    )
    assert (
        check_section_agreement(
            ev_re, 1, supplied_present(b"keep\nold\n"), supplied_present(b"keep\nold\n")
        ).transformation.status
        == "mismatch"
    )


def test_binary_gitlink_undecodable_transport_and_encoding_boundaries():
    old = b"old\n"
    new = b"new\n"
    old_sha1 = _blob_id(old, "sha1")
    new_sha1 = _blob_id(new, "sha1")

    # Binary indicator alone cannot prove a transformation, but full blob checks still run.
    bin_raw = (
        f"diff --git a/a.bin b/a.bin\n"
        f"index {old_sha1}..{new_sha1} 100644\n"
        f"Binary files a/a.bin and b/a.bin differ\n"
    ).encode()
    ev_bin = _extract(bin_raw, git_object_format="sha1")
    res_bin = check_section_agreement(
        ev_bin, 1, supplied_present(old), supplied_present(new)
    )
    assert res_bin.transformation.status == "insufficient_evidence"
    assert res_bin.transformation.reason == "binary"
    assert res_bin.old_blob.status == "match"
    assert res_bin.new_blob.status == "match"

    # Gitlink (160000): transformation insufficient, blobs unavailable (never treated as blob).
    gitlink_raw = (
        f"diff --git a/sub b/sub\n"
        f"index {old_sha1}..{new_sha1} 160000\n"
        f"--- a/sub\n+++ b/sub\n"
        f"@@ -1 +1 @@\n-Subproject commit {old_sha1}\n+Subproject commit {new_sha1}\n"
    ).encode()
    ev_gl = _extract(gitlink_raw, git_object_format="sha1")
    res_gl = check_section_agreement(
        ev_gl, 1, supplied_present(old), supplied_present(new)
    )
    assert res_gl.transformation.status == "insufficient_evidence"
    assert res_gl.transformation.reason == "unsupported_gitlink"
    assert res_gl.old_blob.status == "unavailable"
    assert res_gl.old_blob.reason == "non_blob_git_object"
    assert res_gl.new_blob.status == "unavailable"
    assert res_gl.new_blob.reason == "non_blob_git_object"

    # Transported CRLF patch -> uncertain_patch_framing, while full blob checks still run.
    plain = _modify_patch(
        "f.txt", "@@ -1 +1 @@\n-old\n+new\n", old_blob=old_sha1, new_blob=new_sha1
    )
    crlf_transport = plain.replace(b"\n", b"\r\n")
    ev_crlf = _extract(crlf_transport, git_object_format="sha1")
    res_crlf = check_section_agreement(
        ev_crlf, 1, supplied_present(old), supplied_present(new)
    )
    assert res_crlf.transformation.status == "insufficient_evidence"
    assert res_crlf.transformation.reason == "uncertain_patch_framing"
    assert res_crlf.old_blob.status == "match"
    assert res_crlf.new_blob.status == "match"

    # UTF-16 re-encoded patch -> unproven_source_encoding, while full blob checks still run.
    utf16_raw = plain.decode("utf-8").encode("utf-16")
    ev_utf16 = _extract(utf16_raw, git_object_format="sha1")
    res_utf16 = check_section_agreement(
        ev_utf16, 1, supplied_present(old), supplied_present(new)
    )
    assert res_utf16.transformation.status == "insufficient_evidence"
    assert res_utf16.transformation.reason == "unproven_source_encoding"
    assert res_utf16.old_blob.status == "match"
    assert res_utf16.new_blob.status == "match"

    # Replay preserves auto-selected BOM policy and blob results.
    replayed = replay_evidence(utf16_raw, ev_utf16.facts.settings)
    assert replayed.facts.settings.decoding_policy == "auto"
    assert replayed.facts.settings.encoding in ("utf-16-le", "utf-16-be")
    assert replayed.facts.gaps[0].kind == "bom"
    res_replayed = check_section_agreement(
        replayed, 1, supplied_present(old), supplied_present(new)
    )
    assert res_replayed == res_utf16

    # Final body record missing framing LF -> missing_body_lf, blobs still run.
    unterminated = _modify_patch(
        "f.txt", "@@ -1 +1 @@\n-old\n+new", old_blob=old_sha1, new_blob=new_sha1
    )
    ev_unterm = _extract(unterminated, git_object_format="sha1")
    res_unterm = check_section_agreement(
        ev_unterm, 1, supplied_present(old), supplied_present(new)
    )
    assert res_unterm.transformation.status == "insufficient_evidence"
    assert res_unterm.transformation.reason == "missing_body_lf"
    assert res_unterm.old_blob.status == "match"
    assert res_unterm.new_blob.status == "match"

    # Invalid UTF-8 bytes fail decoding cleanly before agreement runs.
    bad_utf8 = (
        f"diff --git a/b.txt b/b.txt\nindex {old_sha1}..{new_sha1} 100644\n"
        f"--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-"
    ).encode() + b"\xff\n+new\n"
    with pytest.raises(ValueError, match="Cannot decode patch"):
        _extract(bad_utf8, encoding="utf-8", git_object_format="sha1")


def test_git_label_algorithms_ambiguity_and_platform_missing_digest(monkeypatch):
    old = b"old\n"
    new = b"new\n"
    old_sha1, new_sha1 = _blob_id(old, "sha1"), _blob_id(new, "sha1")
    old_sha256, new_sha256 = _blob_id(old, "sha256"), _blob_id(new, "sha256")

    # 40-digit label with declared unknown -> unavailable (ambiguous).
    ev_ambig = _extract(
        _modify_patch(
            "f.txt", "@@ -1 +1 @@\n-old\n+new\n", old_blob=old_sha1, new_blob=new_sha1
        ),
        git_object_format="unknown",
    )
    res_ambig = check_section_agreement(
        ev_ambig, 1, supplied_present(old), supplied_present(new)
    )
    assert res_ambig.transformation.status == "agreement"
    assert res_ambig.old_blob.status == "unavailable"
    assert res_ambig.old_blob.reason == "unknown_git_object_format"
    assert res_ambig.new_blob.status == "unavailable"
    assert res_ambig.new_blob.reason == "unknown_git_object_format"

    # Full 64-digit SHA-256 works under declared sha256 AND unknown, conflicts under sha1.
    sha256_raw = _modify_patch(
        "f.txt", "@@ -1 +1 @@\n-old\n+new\n", old_blob=old_sha256, new_blob=new_sha256
    )
    for fmt in ("sha256", "unknown"):
        ev_256 = _extract(sha256_raw, git_object_format=fmt)
        res_256 = check_section_agreement(
            ev_256, 1, supplied_present(old), supplied_present(new)
        )
        assert res_256.transformation.status == "agreement"
        assert res_256.old_blob.status == "match"
        assert res_256.old_blob.algorithm == "sha256"
        assert res_256.new_blob.status == "match"
        assert res_256.new_blob.algorithm == "sha256"

    ev_conflict = _extract(sha256_raw, git_object_format="sha1")
    res_conflict = check_section_agreement(
        ev_conflict, 1, supplied_present(old), supplied_present(new)
    )
    assert res_conflict.transformation.status == "agreement"
    assert res_conflict.old_blob.status == "unavailable"
    assert res_conflict.old_blob.reason == "git_object_format_conflict"

    # Abbreviated labels leave transformation intact.
    ev_short = _extract(
        _modify_patch(
            "f.txt",
            "@@ -1 +1 @@\n-old\n+new\n",
            old_blob=old_sha1[:7],
            new_blob=new_sha1[:7],
        ),
        git_object_format="sha1",
    )
    res_short = check_section_agreement(
        ev_short, 1, supplied_present(old), supplied_present(new)
    )
    assert res_short.transformation.status == "agreement"
    assert res_short.old_blob.status == "unavailable"
    assert res_short.old_blob.reason == "abbreviated_git_object_label"

    # Missing platform digest algorithm yields unavailable without breaking transformation.
    ev_sha1 = _extract(
        _modify_patch(
            "f.txt", "@@ -1 +1 @@\n-old\n+new\n", old_blob=old_sha1, new_blob=new_sha1
        ),
        git_object_format="sha1",
    )
    real_new = hashlib.new

    def no_sha1(name: str, *args, **kwargs):
        if name == "sha1":
            raise ValueError("unsupported hash type sha1")
        return real_new(name, *args, **kwargs)

    monkeypatch.setattr(hashlib, "new", no_sha1)
    res_no_alg = check_section_agreement(
        ev_sha1, 1, supplied_present(old), supplied_present(new)
    )
    assert res_no_alg.transformation.status == "agreement"
    assert res_no_alg.old_blob.status == "unavailable"
    assert res_no_alg.old_blob.reason == "unsupported_digest_algorithm"
    assert res_no_alg.new_blob.status == "unavailable"
    assert res_no_alg.new_blob.reason == "unsupported_digest_algorithm"


def test_unresolved_paths_and_presence_contradiction_precedence():
    old = b"old\n"
    new = b"new\n"
    old_sha1, new_sha1 = _blob_id(old, "sha1"), _blob_id(new, "sha1")

    # Unresolved paths (--paths unknown) still allow transformation & blob agreement!
    ev_unresolved = _extract(
        _modify_patch(
            "f.txt", "@@ -1 +1 @@\n-old\n+new\n", old_blob=old_sha1, new_blob=new_sha1
        ),
        paths="unknown",
        git_object_format="sha1",
    )
    assert ev_unresolved.facts.sections[0].old.status == "unresolved"
    assert ev_unresolved.facts.sections[0].new.status == "unresolved"
    res = check_section_agreement(
        ev_unresolved, 1, supplied_present(old), supplied_present(new)
    )
    assert res.transformation.status == "agreement"
    assert res.old_blob.status == "match"
    assert res.new_blob.status == "match"

    # Presence contradiction + unavailable other side -> mismatch takes precedence.
    contra = check_section_agreement(
        ev_unresolved,
        1,
        supplied_absent(),
        supplied_unavailable("not_supplied"),
    )
    assert contra.transformation.status == "mismatch"
    assert contra.transformation.reason == "old_side_unexpectedly_absent"
    assert contra.old_blob.status == "unavailable"
    assert contra.old_blob.reason == "source_side_absent"
    assert contra.new_blob.status == "unavailable"
    assert contra.new_blob.reason == "not_supplied"

    # Presence contradiction on binary add + unavailable new side -> mismatch takes precedence!
    bin_add = (
        f"diff --git a/a.bin b/a.bin\n"
        f"new file mode 100644\n"
        f"index {SHA1_ZERO}..{new_sha1}\n"
        f"Binary files /dev/null and b/a.bin differ\n"
    ).encode()
    ev_bin_add = _extract(bin_add, git_object_format="sha1")
    contra_bin = check_section_agreement(
        ev_bin_add,
        1,
        supplied_present(old),
        supplied_unavailable("not_supplied"),
    )
    assert contra_bin.transformation.status == "mismatch"
    assert contra_bin.transformation.reason == "old_side_unexpectedly_present"

    # One side unavailable without presence contradiction -> insufficient_evidence,
    # while the supplied present side's blob check STILL succeeds!
    one_side = check_section_agreement(
        ev_unresolved,
        1,
        supplied_unavailable("source_not_found"),
        supplied_present(new),
    )
    assert one_side.transformation.status == "insufficient_evidence"
    assert one_side.transformation.reason == "old_side_unavailable"
    assert one_side.old_blob.status == "unavailable"
    assert one_side.old_blob.reason == "source_not_found"
    assert one_side.new_blob.status == "match"

    # Result dataclass never contains source bodies or aggregate verification booleans.
    payload = asdict(res)
    assert "content" not in str(payload)
    assert b"old\n".decode() not in str(payload)
    assert set(payload) == {
        "section_id",
        "old_side",
        "new_side",
        "transformation",
        "old_blob",
        "new_blob",
    }


def test_read_supplied_side_regular_empty_and_failures(tmp_path, monkeypatch):
    # Omitted -> unavailable("not_supplied").
    omitted = read_supplied_side(None, False)
    assert omitted.status == "unavailable" and omitted.reason == "not_supplied"

    # Absent -> absent.
    absent = read_supplied_side(None, True)
    assert absent.status == "absent" and absent.content is None

    # Zero-byte regular file -> present with b"".
    empty_file = tmp_path / "empty.bin"
    empty_file.write_bytes(b"")
    empty = read_supplied_side(str(empty_file), False)
    assert empty.status == "present" and empty.content == b""

    # Non-existent file -> unavailable("source_not_found").
    missing = read_supplied_side(str(tmp_path / "missing.txt"), False)
    assert missing.status == "unavailable" and missing.reason == "source_not_found"

    # Directory -> unavailable("source_not_regular_file").
    directory = read_supplied_side(str(tmp_path), False)
    assert (
        directory.status == "unavailable"
        and directory.reason == "source_not_regular_file"
    )

    # Empty or NUL path -> unavailable("invalid_source_path").
    assert read_supplied_side("", False).reason == "invalid_source_path"
    assert read_supplied_side("a\0b", False).reason == "invalid_source_path"

    # POSIX directory open succeeds and must be rejected via fstat before fdopen.
    closed: list[int] = []
    with monkeypatch.context() as mp:
        mp.setattr(os, "open", lambda *args, **kwargs: 999)
        mp.setattr(os, "fstat", lambda fd: type("Stat", (), {"st_mode": 0o040755})())
        mp.setattr(os, "close", lambda fd: closed.append(fd))
        mp.setattr(
            os,
            "fdopen",
            lambda *args, **kwargs: pytest.fail(
                "fdopen must not run on non-regular fd"
            ),
        )
        posix_dir = read_supplied_side(str(tmp_path), False)
    assert (
        posix_dir.status == "unavailable"
        and posix_dir.reason == "source_not_regular_file"
        and closed == [999]
    )

    # Unreadable (PermissionError on regular file) -> unavailable("source_unreadable").
    regular = tmp_path / "secret.txt"
    regular.write_bytes(b"hello")

    def deny_open(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(os, "open", deny_open)
    denied = read_supplied_side(str(regular), False)
    assert denied.status == "unavailable" and denied.reason == "source_unreadable"


def test_missing_edit_evidence_never_succeeds_and_helpers():
    raw = _modify_patch("f.txt", "@@ -1 +1 @@\n-old\n+new\n")
    ev = _extract(raw)
    stripped = ComparisonEvidence(ev.facts, ev.data, ((),))
    res = check_section_agreement(
        stripped, 1, supplied_present(b"same\n"), supplied_present(b"same\n")
    )
    assert res.transformation.status == "insufficient_evidence"
    assert res.transformation.reason == "missing_edit_evidence"

    # Unknown section ID raises explicitly.
    with pytest.raises(ValueError, match="Unknown section ID"):
        check_section_agreement(ev, 2, supplied_absent(), supplied_absent())

    # Direct git_blob_digest matches standard Git blob format.
    assert git_blob_digest(b"", "sha1") == SHA1_EMPTY
    assert git_blob_digest(b"", "sha256") == SHA256_EMPTY
    assert check_git_blob(None, supplied_present(b"")).reason == (
        "missing_git_object_label"
    )


def test_saved_replay_preserves_auto_bom_policy_and_fails_before_sources(
    tmp_path, monkeypatch
):
    import json

    from src import lookup as lookup_mod
    from src.cli import _encode_response
    from src.index import publish, read_saved
    from src.lookup import (
        Provenance,
        lookup_agreement,
        normalize_selection,
        read_evidence,
    )

    old_bytes = b"old content\n"
    new_bytes = b"new content\n"
    utf16_raw = (
        f"diff --git a/café.txt b/café.txt\n"
        f"index {_blob_id(old_bytes)}..{_blob_id(new_bytes)} 100644\n"
        f"--- a/café.txt\n+++ b/café.txt\n"
        f"@@ -1 +1 @@\n-old content\n+new content\n"
    ).encode("utf-16")

    patch_path = tmp_path / "utf16.diff"
    saved_path = tmp_path / "utf16.json"
    old_path = tmp_path / "old.bin"
    new_path = tmp_path / "new.bin"
    patch_path.write_bytes(utf16_raw)
    old_path.write_bytes(old_bytes)
    new_path.write_bytes(new_bytes)

    initial = read_evidence(str(patch_path), "auto", "git", "sha1", Provenance())
    receipt = publish(initial.comparison, str(saved_path))
    snap_id = receipt["snapshot_id"]

    reopened = read_saved(str(saved_path), snap_id, str(patch_path), require_body=True)
    out = lookup_agreement(
        reopened,
        normalize_selection(False, [], [1], agreement_projection=True),
        old_file=str(old_path),
        old_absent=False,
        new_file=str(new_path),
        new_absent=False,
        max_bytes=20000,
        continuation=None,
        encode_response=lambda result: _encode_response("lookup", result, False),
        expected_id=snap_id,
    )
    payload = json.loads(out)["result"]
    assert payload["settings"]["decoding_policy"] == "auto"
    assert payload["settings"]["encoding"] in ("utf-16-le", "utf-16-be")
    assert payload["transformation"] == {
        "status": "insufficient_evidence",
        "reason": "unproven_source_encoding",
    }
    assert payload["git_blobs"]["old"]["status"] == "match"
    assert payload["git_blobs"]["new"]["status"] == "match"

    # Invalid section ID or wrong expected ID must fail BEFORE reading any source file.
    def forbid_source_read(*args, **kwargs):
        pytest.fail("Source files must not be read before validating request/section")

    monkeypatch.setattr(lookup_mod, "read_supplied_side", forbid_source_read)
    with pytest.raises(ValueError, match="Unknown section ID"):
        lookup_agreement(
            reopened,
            normalize_selection(False, [], [99], agreement_projection=True),
            old_file=str(old_path),
            old_absent=False,
            new_file=str(new_path),
            new_absent=False,
            max_bytes=20000,
            continuation=None,
            encode_response=lambda result: _encode_response("lookup", result, False),
            expected_id=snap_id,
        )
    with pytest.raises(ValueError, match="Expected snapshot ID"):
        lookup_agreement(
            reopened,
            normalize_selection(False, [], [1], agreement_projection=True),
            old_file=str(old_path),
            old_absent=False,
            new_file=str(new_path),
            new_absent=False,
            max_bytes=20000,
            continuation=None,
            encode_response=lambda result: _encode_response("lookup", result, False),
            expected_id="0" * 64,
        )


def test_mixed_encoding_fixture_agreement_and_encoding_transitions():
    fixture_dir = Path(__file__).parent / "test_data" / "mixed_encoding"
    raw = (fixture_dir / "mixed.patch").read_bytes()
    ev = _extract(raw, paths="literal", git_object_format="sha1")

    for section_id, filename, expected_td in [
        (1, "a.txt", "decodable"),
        (2, "b.txt", "undecodable"),
        (3, "c.txt", "undecodable"),
    ]:
        old_bytes = (fixture_dir / "old" / filename).read_bytes()
        new_bytes = (fixture_dir / "new" / filename).read_bytes()
        assert ev.facts.sections[section_id - 1].text_decodability == expected_td
        res = check_section_agreement(
            ev, section_id, supplied_present(old_bytes), supplied_present(new_bytes)
        )
        assert res.transformation.status == "agreement"
        assert res.old_blob.status == "match"
        assert res.new_blob.status == "match"

        # Mutated single byte in new source mismatches both transformation and blob.
        mutated = bytes([new_bytes[0] ^ 0x01]) + new_bytes[1:]
        bad = check_section_agreement(
            ev, section_id, supplied_present(old_bytes), supplied_present(mutated)
        )
        assert bad.transformation.status == "mismatch"
        assert bad.new_blob.status == "mismatch"

    # Same-file encoding transitions (cp1252 -> utf-8, shift_jis -> utf-8) under auto.
    for old_bytes, new_bytes in [
        ("“price €”\n".encode("cp1252"), "“price €”\n".encode()),
        ("日本語表\n".encode("shift_jis"), "日本語表\n".encode()),
    ]:
        trans_patch = (
            (
                f"diff --git a/t.txt b/t.txt\n"
                f"index {_blob_id(old_bytes)}..{_blob_id(new_bytes)} 100644\n"
                f"--- a/t.txt\n+++ b/t.txt\n@@ -1 +1 @@\n-"
            ).encode("ascii")
            + old_bytes
            + b"+"
            + new_bytes
        )
        trans_ev = _extract(trans_patch, git_object_format="sha1")
        assert trans_ev.facts.sections[0].text_decodability == "undecodable"
        trans_res = check_section_agreement(
            trans_ev, 1, supplied_present(old_bytes), supplied_present(new_bytes)
        )
        assert trans_res.transformation.status == "agreement"
        assert trans_res.old_blob.status == "match"
        assert trans_res.new_blob.status == "match"

    # Explicit uniform cp1252 and shift_jis patches retain raw source bytes for agreement.
    for codec, old_text, new_text in [
        ("cp1252", "old €\n", "“price €”\n"),
        ("shift_jis", "古い表\n", "日本語表\n"),
    ]:
        old_bytes = old_text.encode(codec)
        new_bytes = new_text.encode(codec)
        uniform_patch = (
            f"diff --git a/u.txt b/u.txt\n"
            f"index {_blob_id(old_bytes)}..{_blob_id(new_bytes)} 100644\n"
            f"--- a/u.txt\n+++ b/u.txt\n@@ -1 +1 @@\n"
            f"-{old_text}+{new_text}"
        ).encode(codec)
        uni_ev = _extract(uniform_patch, encoding=codec, git_object_format="sha1")
        assert uni_ev.facts.sections[0].text_decodability == "decodable"
        uni_res = check_section_agreement(
            uni_ev, 1, supplied_present(old_bytes), supplied_present(new_bytes)
        )
        assert uni_res.transformation.status == "agreement"
        assert uni_res.old_blob.status == "match"
        assert uni_res.new_blob.status == "match"

    # UTF-32 transport still returns unproven_source_encoding while blobs still match.
    old_u = b"old\n"
    new_u = b"new\n"
    utf32_raw = (
        f"diff --git a/u32.txt b/u32.txt\n"
        f"index {_blob_id(old_u)}..{_blob_id(new_u)} 100644\n"
        f"--- a/u32.txt\n+++ b/u32.txt\n@@ -1 +1 @@\n-old\n+new\n"
    ).encode("utf-32")
    u32_ev = _extract(utf32_raw, git_object_format="sha1")
    u32_res = check_section_agreement(
        u32_ev, 1, supplied_present(old_u), supplied_present(new_u)
    )
    assert u32_res.transformation.status == "insufficient_evidence"
    assert u32_res.transformation.reason == "unproven_source_encoding"
    assert u32_res.old_blob.status == "match"
    assert u32_res.new_blob.status == "match"
