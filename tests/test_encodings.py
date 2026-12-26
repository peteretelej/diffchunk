"""Test encoding support for diff files."""

from pathlib import Path

import pytest

from src.tools import DiffChunkTools


class TestEncodings:
    """Test encoding detection and parsing."""

    @pytest.fixture
    def test_data_dir(self):
        return Path(__file__).parent / "test_data"

    @pytest.fixture
    def tools(self):
        return DiffChunkTools()

    def test_encoding_support(self, tools, test_data_dir):
        """Test that various encodings are supported."""
        test_files = [
            "minimal_working.diff",  # UTF-8
            "minimal_windows.diff",  # Windows line endings
            "minimal_bom.diff",  # UTF-8 BOM
            "minimal_latin1.diff",  # Latin-1
        ]

        for filename in test_files:
            result = tools.load_diff(str(test_data_dir / filename))
            assert result["chunks"] > 0, f"{filename} should parse successfully"
            assert result["files"] > 0, f"{filename} should contain files"

    def test_encoding_detection(self, tools, tmp_path):
        """Test encoding detection with UTF-16."""
        # Create a minimal UTF-16 diff file
        content = """diff --git a/test.txt b/test.txt
index 1234567..abcdefg 100644
--- a/test.txt
+++ b/test.txt
@@ -1 +1 @@
-old line
+new line
"""
        utf16_file = tmp_path / "test_utf16.diff"
        utf16_file.write_text(content, encoding="utf-16")

        result = tools.load_diff(str(utf16_file))
        assert result["chunks"] > 0
        assert result["files"] > 0

    def test_empty_diff_error(self, tools, tmp_path):
        """Test structured empty result for empty diff files."""
        empty_file = tmp_path / "empty.diff"
        empty_file.write_text("")

        result = tools.load_diff(str(empty_file))
        assert result["chunks"] == 0
        assert result["files"] == 0
        assert result["total_lines"] == 0
        assert result["empty"] is True
        assert "no changes" in result["reason"]


UTF7_ADVERSARIAL_FIXTURES = [
    "utf7_plus_lines.diff",
    "utf7_sha_pin.diff",
    "utf7_dfsg_path.diff",
    "utf7_base64_pem.diff",
    "utf7_email.diff",
]


class TestAdversarialUtf7:
    """+-heavy ASCII diffs must never detect or decode as utf-7."""

    @pytest.fixture
    def tools(self):
        return DiffChunkTools()

    @pytest.fixture
    def test_data_dir(self):
        return Path(__file__).parent / "test_data"

    @pytest.mark.parametrize("fixture_name", UTF7_ADVERSARIAL_FIXTURES)
    def test_fixture_loads_and_round_trips(self, tools, test_data_dir, fixture_name):
        """Per-fixture invariant: the file loads and content survives verbatim."""
        path = test_data_dir / fixture_name

        result = tools.load_diff(str(path))
        assert result["chunks"] > 0, f"{fixture_name} should parse successfully"
        assert result["files"] > 0, f"{fixture_name} should contain files"

        decoded = tools.chunker.parser.decode(path.read_bytes())
        expected = path.read_text(encoding="utf-8")
        assert decoded == expected, (
            f"{fixture_name} content was mangled by encoding detection"
        )

    def test_plus_sequences_remain_literal(self, tools, tmp_path):
        path = tmp_path / "ascii.diff"
        content = b"diff --git a/x b/x\n@@ -1 +1 @@\n-old\n++AKM-\n"
        path.write_bytes(content)
        assert tools.get_file_diff(str(path), "x") == content.decode("ascii").rstrip(
            "\n"
        )
