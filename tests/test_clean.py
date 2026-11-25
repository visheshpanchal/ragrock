import re

from ragrock import DocumentExtractor
from ragrock.models import Document, DocumentMetadata, FileType
from ragrock.stage import (
    CleanStage,
    ExtractionJob,
    clean_document,
    collapse_blank_lines,
    collapse_spaces,
    fix_hyphenation,
    normalize_unicode,
    remove_control_chars,
)


def make_doc(text, **kw):
    md = DocumentMetadata(source="<t>", file_type=FileType.HTML)
    return Document(text=text, markdown=text, metadata=md, confidence=1.0, **kw)


def test_cleaners():
    assert normalize_unicode("ﬁne") == "fine"
    assert remove_control_chars("a​b\x00c\r\nd­e\tf") == "abc\nde\tf"
    assert fix_hyphenation("retrie-\nval Well-\nKnown") == "retrieval Well-\nKnown"
    assert collapse_spaces("  - a    b   \nc\t\td") == "  - a b\nc d"
    assert collapse_blank_lines("\na\n\n\n \n\nb\n") == "a\n\nb"


def test_clean_document_everywhere():
    doc = DocumentExtractor().extract(
        b"<html><body><h1>T</h1><table><tr><th>A</th></tr><tr><td>x</td></tr></table></body></html>"
    )
    doc.text += "\n\n\n\nmore   text"
    doc.tables[0].rows = [["x​"]]
    doc.tables[0].header = ["A​"]

    def upper(s):
        return s.upper()

    out = clean_document(doc, [remove_control_chars, collapse_blank_lines, upper])
    assert out.text.endswith("\n\nMORE   TEXT")
    assert all(e.text == e.text.upper() for e in out.elements)
    assert out.tables[0].rows == [["X"]] and out.tables[0].header == ["A"]
    assert out.pages[0].word_count == len(out.pages[0].text.split())


def test_doc_cleaners_can_return_new_or_none():
    def mark(doc):
        doc.metadata.language = "en"

    def replace(doc):
        return make_doc("replaced")

    out = clean_document(make_doc("x"), cleaners=[], doc_cleaners=[mark, replace])
    assert out.text == "replaced"
    assert clean_document(make_doc("y"), [], [mark]).metadata.language == "en"


def test_clean_stage_options():
    assert CleanStage().cleaners[0] is normalize_unicode
    assert CleanStage().doc_cleaners == ()

    def redact(s):
        return re.sub(r"\S+@\S+", "[email]", s)

    stage = CleanStage(extra=[redact])
    job = ExtractionJob(b"", document=make_doc("mail  me@x.io\n\n\n\nbye"))
    assert stage.process(job).document.text == "mail [email]\n\nbye"


def test_extractor_with_clean_stage():
    def shout(s):
        return s.upper()

    ex = DocumentExtractor(clean=CleanStage(extra=[shout]))
    assert ex.extract(b"<html><body><p>hi</p></body></html>").text == "HI"
    assert [type(s).__name__ for s in ex.stages()][-1] == "CleanStage"
