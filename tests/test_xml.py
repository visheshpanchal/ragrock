import pytest
from defusedxml import EntitiesForbidden

from ragrock import DocumentExtractor, ExtractionConfig, FileType
from ragrock.extractors.xml import _humanize, _local
from ragrock.models import ElementType


def extract(data: bytes, **cfg):
    return DocumentExtractor(ExtractionConfig(**cfg)).extract(data, file_type="xml")


@pytest.fixture
def doc(xml_bytes):
    return extract(xml_bytes)


def test_metadata(doc):
    m = doc.metadata
    assert m.title == "Book Catalog"
    assert m.language == "en"
    assert m.extra == {"root_tag": "catalog", "namespace": "urn:books"}
    assert m.mime_type == "application/xml"


def test_container_becomes_heading(doc):
    root = doc.elements[0]
    assert (root.type, root.level, root.markdown) == (ElementType.HEADING, 1, "# Catalog (main)")
    assert root.metadata["attributes"]["edition"] == "2"
    assert "## Section (extra)" in doc.markdown


def test_records_become_table(doc):
    (tbl,) = doc.tables
    assert tbl.caption == "Book"
    assert tbl.header == ["Id", "Author", "Title", "Price", "Genre"]
    assert tbl.rows == [
        ["b1", "Gambardella", "XML Guide", "44.95", ""],
        ["b2", "Ralls", "Midnight Rain", "5.95", "Fantasy"],
    ]
    el = next(e for e in doc.elements if e.type is ElementType.TABLE)
    assert el.metadata["records"] == 2


def test_leaves_mixed_and_tails(doc):
    md = doc.markdown
    assert "**Title:** Book Catalog" in md
    assert "**Note:** Some mixed content" in md
    assert "**Flag** (enabled=yes)" in md
    assert "**Para:** Nested paragraph" in md
    assert "intro text" in md and "trailing tail" in md
    assert "Empty" not in md  # empty leaf without attributes is skipped


def test_text_only(xml_bytes):
    doc = extract(xml_bytes, xml_text_only=True)
    assert doc.tables == []
    assert not any(e.type is ElementType.HEADING for e in doc.elements)
    assert "Gambardella" in doc.text and "Some mixed content" in doc.text
    assert "**" not in doc.markdown


def test_xhtml_is_delegated(xhtml_bytes):
    doc = DocumentExtractor().extract(xhtml_bytes, file_type="xml")
    assert doc.metadata.file_type is FileType.HTML
    assert doc.metadata.extra["parsed_as"] == "xhtml"
    assert "## XHTML heading" in doc.markdown


def test_single_record_is_not_a_table():
    doc = extract(b"<root><item><a>1</a><b>2</b></item><other>x</other></root>")
    assert doc.tables == []
    assert "## Item" in doc.markdown and "**A:** 1" in doc.markdown


def test_duplicate_record_fields_are_joined():
    doc = extract(b"<r><p><tag>x</tag><tag>y</tag></p><p><tag>z</tag></p></r>")
    assert doc.tables[0].rows == [["x; y"], ["z"]]


def test_comments_and_processing_instructions_are_skipped():
    doc = extract(b"<?xml version='1.0'?><root><!-- c --><?pi data?><leaf>v</leaf></root>")
    assert "c" not in doc.text.split() and "pi" not in doc.text
    assert "Leaf: v" in doc.text


def test_attribute_and_text_on_container():
    doc = extract(b'<root kind="demo">hello<child><x>v</x></child></root>')
    assert "kind: demo" in doc.text and "hello" in doc.text


def test_unnamespaced_title_and_lang_attr():
    doc = extract(b'<doc lang="de"><head><title>Titel</title></head></doc>')
    assert (doc.metadata.title, doc.metadata.language) == ("Titel", "de")
    assert "namespace" not in doc.metadata.extra


def test_entity_expansion_is_blocked():
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>
<lolz>&lol2;</lolz>"""
    with pytest.raises(EntitiesForbidden):
        extract(bomb)


def test_deep_nesting_caps_heading_level():
    xml = b"<a><b><c><d><e><f><g><h><leaf>x</leaf></h></g></f></e></d></c></b></a>"
    levels = [e.level for e in extract(xml).elements if e.type is ElementType.HEADING]
    assert max(levels) == 6


@pytest.mark.parametrize(
    "name,expected",
    [
        ("first_name", "First name"),
        ("pub-date", "Pub date"),
        ("bookTitle", "book Title"),
        ("ID", "ID"),
    ],
)
def test_humanize(name, expected):
    assert _humanize(name) == expected


def test_local():
    assert _local("{urn:x}tag") == "tag"
    assert _local("ns:tag") == "tag"
    assert _local(None) == ""
