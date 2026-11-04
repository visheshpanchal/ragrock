import pytest

from ragrock.utils import (
    detect_list_item,
    escape_cell,
    join_blocks,
    markdown_to_text,
    normalize_text,
    sha256_bytes,
    table_to_markdown,
    table_to_text,
    text_similarity,
    weighted_confidence,
)


class TestNormalizeText:
    def test_empty(self):
        assert normalize_text("") == ""
        assert normalize_text(None) == ""

    def test_ligatures_and_nfkc(self):
        assert normalize_text("ﬁnance ﬂow") == "finance flow"

    def test_dehyphenates_line_breaks(self):
        assert normalize_text("infor-\nmation") == "information"

    def test_collapses_whitespace_and_blank_lines(self):
        raw = "  a \t  b  \r\n\r\n\r\n\n  c\x00 "
        assert normalize_text(raw) == "a b\n\nc"

    def test_non_breaking_space(self):
        assert normalize_text("a  b") == "a b"


class TestTables:
    def test_escape_cell(self):
        assert escape_cell(None) == ""
        assert escape_cell("a|b\nc") == "a\\|b c"
        assert escape_cell(3) == "3"

    def test_markdown_with_header_pads_short_rows(self):
        md = table_to_markdown(["A", "B"], [["1"], ["2", "3"]])
        assert md.splitlines() == ["| A | B |", "|---|---|", "| 1 |  |", "| 2 | 3 |"]

    def test_markdown_without_header_uses_first_row(self):
        md = table_to_markdown(None, [["h1", "h2"], ["x", "y"]])
        assert md.splitlines()[0] == "| h1 | h2 |"
        assert md.splitlines()[2] == "| x | y |"

    @pytest.mark.parametrize("header,rows", [(None, []), (None, [[]]), ([], [])])
    def test_markdown_empty(self, header, rows):
        assert table_to_markdown(header, rows) == ""

    def test_table_to_text(self):
        assert table_to_text(["A", "B"], [["1", "2"]]) == "A\tB\n1\t2"
        assert table_to_text(None, [["x"]]) == "x"


class TestDetectListItem:
    @pytest.mark.parametrize("text", ["• item", "- item", "* item", "· item", "▪ item"])
    def test_bullets(self, text):
        assert detect_list_item(text) == (True, False, "item")

    @pytest.mark.parametrize("text", ["1. first", "2) second", "(a) alpha", "b. beta"])
    def test_numbered_keeps_marker(self, text):
        assert detect_list_item(text) == (True, True, text)

    @pytest.mark.parametrize("text", ["plain text", "1.", "-nospace", "12345. too long"])
    def test_not_a_list(self, text):
        assert detect_list_item(text)[0] is False


def test_markdown_to_text_strips_markup():
    md = (
        "<!-- page 1 -->\n# Title\n\n> quoted\n\n**bold** and *it* and `code`\n\n"
        "[link](http://x) ![alt](img.png)\n\n```python\nx = 1\n```\n\n| A | B |\n|---|---|\n| 1 | 2 |"
    )
    out = markdown_to_text(md)
    assert "Title" in out and "#" not in out
    assert "quoted" in out and ">" not in out
    assert "bold and it and code" in out
    assert "link alt" in out
    assert "x = 1" in out and "```" not in out
    # pipe rows lose their pipes; normalize_text then folds the tab join into single spaces
    assert "A B" in out and "1 2" in out and "|" not in out and "---" not in out
    assert "<!--" not in out


def test_markdown_to_text_leaves_math_stars():
    assert markdown_to_text("2 * 3 * 4") == "2 * 3 * 4"


def test_join_blocks_skips_blank():
    assert join_blocks(["a", "", "  ", None, "b"], sep="|") == "a|b"


def test_sha256_bytes():
    assert (
        sha256_bytes(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


class TestSimilarity:
    def test_identical_case_insensitive(self):
        assert text_similarity("Hello World", "hello world") == 1.0

    def test_empty(self):
        assert text_similarity("", "x") == 0.0
        assert text_similarity("x", "   ") == 0.0

    def test_partial(self):
        assert 0.0 < text_similarity("a b c d", "a b x y") < 1.0


class TestWeightedConfidence:
    def test_weighted(self):
        assert weighted_confidence([(1.0, 3), (0.0, 1)]) == 0.75

    def test_zero_weights_count_as_one(self):
        assert weighted_confidence([(1.0, 0), (0.0, 0)]) == 0.5

    def test_empty(self):
        assert weighted_confidence([]) == 0.0
