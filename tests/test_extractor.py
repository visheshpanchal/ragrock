import io
import logging

import pytest

from ragrock import Document, DocumentExtractor, FileType, UnsupportedFileType
from ragrock.extractors.base import BaseExtractor


class TestDetectType:
    @pytest.mark.parametrize(
        "name,expected",
        [
            ("a.PDF", FileType.PDF),
            ("a.docx", FileType.DOCX),
            ("a.docm", FileType.DOCX),
            ("a.htm", FileType.HTML),
            ("a.xhtml", FileType.HTML),
            ("a.xml", FileType.XML),
        ],
    )
    def test_by_extension(self, name, expected):
        assert DocumentExtractor.detect_type(b"", name) is expected

    @pytest.mark.parametrize(
        "data,expected",
        [
            (b"%PDF-1.7\n...", FileType.PDF),
            (b"junk%PDF-1.4", FileType.PDF),
            (b"PK\x03\x04....word/document.xml", FileType.DOCX),
            (b"\xef\xbb\xbf  <!DOCTYPE html><p>", FileType.HTML),
            (b"<div><html>", FileType.HTML),
            (b"<?xml version='1.0'?><a/>", FileType.XML),
            (b"\n<root/>", FileType.XML),
        ],
    )
    def test_by_content(self, data, expected):
        assert DocumentExtractor.detect_type(data, "unknown.bin") is expected

    @pytest.mark.parametrize("data", [b"plain text", b"PK\x03\x04 a zip but not docx", b""])
    def test_unsupported(self, data):
        with pytest.raises(UnsupportedFileType):
            DocumentExtractor.detect_type(data)


class TestSources:
    def test_path(self, tmp_path, extractor, html_bytes):
        p = tmp_path / "page.html"
        p.write_bytes(html_bytes)
        doc = extractor.extract(p)
        assert doc.metadata.source == str(p.resolve())
        assert doc.metadata.file_name == "page.html"
        assert doc.metadata.size_bytes == len(html_bytes)
        assert len(doc.metadata.sha256) == 64

        assert extractor.extract(str(p)).metadata.sha256 == doc.metadata.sha256

    def test_bytes_and_bytearray(self, extractor, xml_bytes):
        doc = extractor.extract(bytearray(xml_bytes))
        assert doc.metadata.source == "<bytes>" and doc.metadata.file_name is None
        assert extractor.extract(xml_bytes, file_name="feed.xml").metadata.source == "feed.xml"

    def test_file_object(self, tmp_path, extractor, xml_bytes):
        p = tmp_path / "feed.xml"
        p.write_bytes(xml_bytes)
        with open(p, "rb") as fh:
            doc = extractor.extract(fh)
        assert doc.metadata.file_name == "feed.xml"
        assert doc.metadata.source == str(p)

    def test_anonymous_stream(self, extractor, xml_bytes):
        doc = extractor.extract(io.BytesIO(xml_bytes))
        assert doc.metadata.source == "<stream>" and doc.metadata.file_name is None

    def test_unsupported_source(self, extractor):
        with pytest.raises(TypeError, match="unsupported source"):
            extractor.extract(12345)

    def test_explicit_file_type_and_extra_metadata(self, extractor, html_bytes):
        doc = extractor.extract(
            html_bytes, file_type="html", file_name="wrong.xml", extra_metadata={"tenant": "acme"}
        )
        assert doc.metadata.file_type is FileType.HTML  # explicit type beats the extension
        assert doc.metadata.extra["tenant"] == "acme"


def test_register_custom_extractor(extractor, xml_bytes):
    class Upper(BaseExtractor):
        def extract(self, data, metadata):
            return Document(
                text=data.decode().upper(), markdown="", metadata=metadata, confidence=1.0
            )

    extractor.register(FileType.XML, Upper())
    assert extractor.extract(b"<a>hi</a>").text == "<A>HI</A>"


class TestBatch:
    def test_extract_many_preserves_order_and_skips_errors(
        self, extractor, html_bytes, xml_bytes, caplog
    ):
        with caplog.at_level(logging.ERROR, logger="ragrock"):
            docs = extractor.extract_many([html_bytes, b"not a document", xml_bytes], max_workers=2)
        assert [d.metadata.file_type for d in docs] == [FileType.HTML, FileType.XML]
        assert "failed to extract '<bytes>'" in caplog.text

    def test_extract_many_raises(self, extractor):
        with pytest.raises(UnsupportedFileType):
            extractor.extract_many([b"nope"], skip_errors=False)

    def test_extract_directory(self, tmp_path, extractor, html_bytes, xml_bytes, docx_bytes):
        (tmp_path / "sub").mkdir()
        (tmp_path / "b.html").write_bytes(html_bytes)
        (tmp_path / "a.xml").write_bytes(xml_bytes)
        (tmp_path / "sub" / "c.docx").write_bytes(docx_bytes)
        (tmp_path / "notes.txt").write_text("ignored")

        names = [d.metadata.file_name for d in extractor.extract_directory(tmp_path)]
        assert names == ["a.xml", "b.html", "c.docx"]
        flat = [
            d.metadata.file_name for d in extractor.extract_directory(tmp_path, recursive=False)
        ]
        assert flat == ["a.xml", "b.html"]


class TestStages:
    def test_stage_chain(self, extractor):
        from ragrock.stage import DetectStage, ExtractStage, LoadStage, ParallelExtractStage

        stages = extractor.stages(max_workers=3)
        assert [type(s) for s in stages] == [LoadStage, DetectStage, ExtractStage]
        assert stages[0].workers == stages[2].workers == 3
        assert isinstance(extractor.stages(parallel=True)[2], ParallelExtractStage)

    def test_extract_many_parallel_processes(self, extractor, html_bytes, xml_bytes):
        docs = extractor.extract_many([xml_bytes, html_bytes], max_workers=2, parallel=True)
        assert [d.metadata.file_type for d in docs] == [FileType.XML, FileType.HTML]

    def test_aextract_many_inside_event_loop(self, extractor, html_bytes):
        import asyncio

        async def main():
            return await extractor.aextract_many([html_bytes, html_bytes])

        assert len(asyncio.run(main())) == 2


def test_extract_many_inside_running_loop(extractor, html_bytes):
    import asyncio

    async def main():
        return extractor.extract_many([html_bytes])

    assert len(asyncio.run(main())) == 1
