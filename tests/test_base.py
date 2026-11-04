from ragrock import ExtractionConfig, ExtractionMethod
from ragrock.extractors.base import (
    BaseExtractor,
    make_page,
    markdown_to_elements,
    render_elements,
    text_element,
)
from ragrock.models import ElementType, PageResult

from .conftest import make_metadata

LLM = ExtractionMethod.LLM


def types_of(elements):
    return [e.type for e in elements]


class TestMarkdownToElements:
    def test_structure(self):
        md = "\n".join(
            [
                "# Title",
                "Para line one",
                "line two",
                "",
                "## Sub",
                "- bullet",
                "  - nested",
                "1. numbered",
                "",
                "> a quote",
                "",
                "[Figure: a chart]",
                "",
                "```python",
                "x = 1",
                "```",
                "| A | B |",
                "|---|:---:|",
                "| 1 | 2 \\| 3 |",
                "| 4 | 5 |",
                "tail",
            ]
        )
        els = markdown_to_elements(md, 3, LLM, 0.9)
        assert types_of(els) == [
            ElementType.HEADING,
            ElementType.PARAGRAPH,
            ElementType.HEADING,
            ElementType.LIST_ITEM,
            ElementType.LIST_ITEM,
            ElementType.LIST_ITEM,
            ElementType.QUOTE,
            ElementType.IMAGE,
            ElementType.CODE,
            ElementType.TABLE,
            ElementType.PARAGRAPH,
        ]
        assert all(e.page_number == 3 and e.method is LLM and e.confidence == 0.9 for e in els)

        h1, para, h2, b1, b2, n1, quote, fig, code, table, tail = els
        assert (h1.level, h1.text, h1.markdown) == (1, "Title", "# Title")
        assert h2.level == 2
        assert para.text == "Para line one\nline two"
        assert (b1.level, b2.level) == (0, 1)
        assert b1.metadata["ordered"] is False and n1.metadata["ordered"] is True
        assert quote.text == "a quote"
        assert code.text == "x = 1" and code.markdown.startswith("```python")
        assert table.table.header == ["A", "B"]
        assert table.table.rows == [["1", "2 \\| 3"], ["4", "5"]]
        assert tail.text == "tail"

    def test_unterminated_code_block(self):
        (code,) = markdown_to_elements("```\nnever closed", 1, LLM, 1.0)
        assert code.type is ElementType.CODE
        assert code.text == "never closed"
        assert code.markdown.endswith("```")

    def test_crlf_and_empty(self):
        assert markdown_to_elements("", 1, LLM, 1.0) == []
        els = markdown_to_elements("a\r\n\r\nb", 1, LLM, 1.0)
        assert [e.text for e in els] == ["a", "b"]

    def test_pipe_line_without_separator_is_paragraph(self):
        (el,) = markdown_to_elements("| not a table", 1, LLM, 1.0)
        assert el.type is ElementType.PARAGRAPH


class TestTextElement:
    def test_blank_returns_none(self):
        assert text_element(ElementType.PARAGRAPH, "  \n ") is None
        assert text_element(ElementType.CODE, "\n\n") is None

    def test_markdown_defaults(self):
        assert text_element(ElementType.HEADING, "Hi", level=3).markdown == "### Hi"
        assert text_element(ElementType.TITLE, "T").markdown == "# T"
        assert text_element(ElementType.LIST_ITEM, "x", level=2).markdown == "    - x"
        assert text_element(ElementType.QUOTE, "a\nb").markdown == "> a\n> b"
        assert text_element(ElementType.PARAGRAPH, " p ").markdown == "p"

    def test_code_keeps_indentation(self):
        el = text_element(ElementType.CODE, "\n  indented\n    more  \n")
        assert el.text == "  indented\n    more"
        assert el.markdown == "```\n  indented\n    more\n```"

    def test_explicit_markdown_and_kwargs(self):
        el = text_element(
            ElementType.PARAGRAPH, "x", markdown="**x**", page_number=4, confidence=0.5
        )
        assert (el.markdown, el.page_number, el.confidence) == ("**x**", 4, 0.5)


def test_render_elements_keeps_lists_tight():
    els = [
        text_element(ElementType.PARAGRAPH, "intro"),
        text_element(ElementType.LIST_ITEM, "a"),
        text_element(ElementType.LIST_ITEM, "b"),
        text_element(ElementType.PARAGRAPH, "outro"),
    ]
    md, text = render_elements(els)
    assert md == "intro\n\n- a\n- b\n\noutro"
    assert text == "intro\n\na\nb\n\noutro"
    assert render_elements([]) == ("", "")


def test_make_page():
    els = [text_element(ElementType.PARAGRAPH, "one two three")]
    page = make_page(2, els, ExtractionMethod.OCR, 0.123456, width=10.0)
    assert (page.page_number, page.confidence, page.word_count, page.width) == (2, 0.1235, 3, 10.0)
    assert page.text == page.markdown == "one two three"


class _Dummy(BaseExtractor):
    def extract(self, data, metadata):  # pragma: no cover - not used
        raise NotImplementedError


class TestBuildDocument:
    def _pages(self):
        p1 = make_page(
            1, [text_element(ElementType.PARAGRAPH, "a" * 30)], ExtractionMethod.NATIVE, 1.0
        )
        p2 = make_page(
            2,
            [text_element(ElementType.PARAGRAPH, "b" * 10)],
            ExtractionMethod.OCR,
            0.5,
            warnings=["blurry"],
        )
        return [p1, p2]

    def test_merges_pages(self):
        doc = _Dummy().build_document(make_metadata(), self._pages(), warnings=["top"])
        assert doc.text == "a" * 30 + "\n\n" + "b" * 10
        assert doc.methods_used == [ExtractionMethod.NATIVE, ExtractionMethod.OCR]
        assert doc.confidence == round((30 * 1.0 + 10 * 0.5) / 40, 4)
        assert doc.warnings == ["top", "page 2: blurry"]
        assert len(doc.elements) == 2

    def test_page_markers_and_separator(self):
        cfg = ExtractionConfig(include_page_markers=True, page_separator="\n---\n")
        doc = _Dummy(cfg).build_document(make_metadata(), self._pages())
        assert doc.markdown.startswith("<!-- page 1 -->\n---\naaa")
        assert "<!-- page 2 -->" in doc.markdown
        assert "<!--" not in doc.text

    def test_no_pages(self):
        doc = _Dummy().build_document(make_metadata(), [])
        assert doc.confidence == 0.0 and doc.text == "" and doc.methods_used == []

    def test_collects_tables(self):
        els = markdown_to_elements("| A |\n|---|\n| 1 |", 1, LLM, 1.0)
        page = PageResult(page_number=1, method=LLM, confidence=1.0, elements=els)
        doc = _Dummy().build_document(make_metadata(), [page])
        assert len(doc.tables) == 1 and doc.tables[0].rows == [["1"]]
