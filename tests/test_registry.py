import pytest

from ragrock import Document, DocumentExtractor, FileType, UnsupportedFileType
from ragrock.extractors.base import BaseExtractor
from ragrock.extractors.registry import (
    ExtractorRegistry,
    FunctionExtractor,
    as_file_type,
    type_key,
)
from ragrock.extractors.xml import XMLExtractor
from ragrock.stage import DetectStage, ExtractionJob


def to_upper(data, metadata):
    return Document(text=data.decode().upper(), markdown="", metadata=metadata, confidence=1.0)


class Marker(BaseExtractor):
    def extract(self, data, metadata):
        return Document(text="marker", markdown="", metadata=metadata, confidence=1.0)


def is_special(data, file_name):
    return data.startswith(b"<special")


def test_keys():
    assert type_key(FileType.PDF) == "pdf" and type_key("XBRL") == "xbrl"
    assert as_file_type("pdf") is FileType.PDF and as_file_type("video") == "video"


def test_default_registry():
    reg = ExtractorRegistry.default()
    assert set(reg.types) == {"pdf", "docx", "html", "xml"}
    assert isinstance(reg[FileType.XML], XMLExtractor) and reg["xml"] is reg[FileType.XML]
    assert FileType.PDF in reg and "nope" not in reg and 3 not in reg
    assert ".pdf" in reg.extensions
    with pytest.raises(UnsupportedFileType, match="no extractor"):
        reg["video"]


def test_register_function_class_and_instance():
    reg = ExtractorRegistry()
    reg.register("text", to_upper, extensions=["txt", ".LOG"])
    reg.register("mark", Marker)
    inst = Marker()
    reg.register("mark2", inst)
    assert isinstance(reg["text"], FunctionExtractor)
    assert isinstance(reg["mark"], Marker) and reg["mark"].config is reg.config
    assert reg["mark2"] is inst
    assert {".txt", ".log"} <= reg.extensions
    with pytest.raises(TypeError, match="not an extractor"):
        reg.register("bad", 42)


def test_detection_order():
    reg = ExtractorRegistry.default()
    reg.register("text", to_upper, extensions=[".txt"])
    reg.register("special", Marker, detector=is_special)
    assert reg.detect(b"<special/>", "a.xml") == "special"  # detector beats extension
    assert reg.detect(b"<other/>", "a.xml") is FileType.XML
    assert reg.detect(b"hello", "a.txt") == "text"
    assert reg.detect(b"%PDF-1.7") is FileType.PDF
    with pytest.raises(UnsupportedFileType):
        reg.detect(b"\x00\x01", "clip.ts")


def test_detector_priority_and_replace():
    reg = ExtractorRegistry()
    reg.register("low", Marker, detector=lambda d, n: True, priority=0)
    reg.register("high", Marker, detector=lambda d, n: True, priority=5)
    assert reg.detect(b"x") == "high"
    reg.register("high", Marker, detector=lambda d, n: False, priority=5)  # replaces old one
    assert reg.detect(b"x") == "low"


def test_detect_stage_without_registry_uses_builtins():
    job = DetectStage().process(ExtractionJob(b"", data=b"<a/>", label="x"))
    assert job.metadata.file_type is FileType.XML


class TestDocumentExtractor:
    def test_custom_type_end_to_end(self, tmp_path):
        ex = DocumentExtractor()
        ex.register("text", to_upper, extensions=[".txt"])
        doc = ex.extract(b"hello", file_name="notes.txt")
        assert doc.text == "HELLO" and doc.metadata.file_type == "text"
        assert ex.extract(b"hi", file_type="TEXT").text == "HI"

        (tmp_path / "a.txt").write_text("a")
        (tmp_path / "b.xml").write_text("<b>b</b>")
        names = [d.metadata.file_name for d in ex.extract_directory(tmp_path)]
        assert names == ["a.txt", "b.xml"]

    def test_detector_overrides_builtin(self):
        ex = DocumentExtractor()
        ex.register("special", Marker, detector=is_special)
        assert ex.extract(b"<special/>", file_name="x.xml").text == "marker"
        assert ex.extract(b"<plain>p</plain>", file_name="x.xml").metadata.file_type is FileType.XML

    def test_extractors_alias(self):
        ex = DocumentExtractor()
        assert ex.extractors is ex.registry
