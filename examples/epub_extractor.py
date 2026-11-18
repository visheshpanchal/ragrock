"""Add a new file format: EPUB e-books.

An EPUB is a zip archive:

    mimetype                      "application/epub+zip", stored first, uncompressed
    META-INF/container.xml        points at the package file (.opf)
    OEBPS/content.opf             metadata + manifest (all files) + spine (reading order)
    OEBPS/ch1.xhtml, ...          the chapters, as XHTML

``EPUBExtractor`` reads the spine and runs ragrock's own HTML extractor on each
chapter, producing one page per chapter. It is registered under the new type
``"epub"`` with an extension and a content detector, so it works for paths,
raw bytes and pipelines alike.

Run:
    python examples/epub_extractor.py
    python examples/epub_extractor.py path/to/book.epub
"""

from __future__ import annotations

import io
import posixpath
import sys
import zipfile

import defusedxml.ElementTree as ET

from ragrock import Document, DocumentExtractor, DocumentMetadata, ExtractionMethod, FileType
from ragrock.extractors import BaseExtractor, HTMLExtractor
from ragrock.extractors.base import make_page
from ragrock.models import PageResult
from ragrock.pipeline import Pipeline
from ragrock.stage import DetectStage, ExtractionJob, Failed, LoadStage, ParallelExtractStage

EPUB_MIME = b"application/epub+zip"
CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
OPF = "{http://www.idpf.org/2007/opf}"
DC = "{http://purl.org/dc/elements/1.1/}"


# ------------------------------------------------------------------ detector
def is_epub(data: bytes, file_name: str | None) -> bool:
    """A zip whose first entry is the ``mimetype`` file naming EPUB."""
    return data[:4] == b"PK\x03\x04" and b"mimetype" + EPUB_MIME in data[:200]


# ----------------------------------------------------------------- extractor
class EPUBExtractor(BaseExtractor):
    """One page per spine chapter; chapters are parsed by :class:`HTMLExtractor`."""

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        # Per-call state stays local: one registered instance is shared by all threads.
        html = HTMLExtractor(self.config)
        pages: list[PageResult] = []
        warnings: list[str] = []

        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            opf_path = self._package_path(zf)
            opf = ET.fromstring(zf.read(opf_path))
            base = posixpath.dirname(opf_path)
            self._fill_metadata(opf, metadata)

            manifest = {item.get("id"): item for item in opf.iter(f"{OPF}item")}
            for ref in opf.iter(f"{OPF}itemref"):
                item = manifest.get(ref.get("idref"))
                if item is None or item.get("media-type") != "application/xhtml+xml":
                    continue
                href = posixpath.normpath(posixpath.join(base, item.get("href")))
                try:
                    chapter_bytes = zf.read(href)
                except KeyError:
                    warnings.append(f"spine item {href} missing from archive")
                    continue

                chapter_meta = DocumentMetadata(
                    source=f"{metadata.source}#{href}", file_name=href, file_type=FileType.HTML
                )
                chapter = html.extract(chapter_bytes, chapter_meta)
                n = len(pages) + 1
                elements = [e.model_copy(update={"page_number": n}) for e in chapter.elements]
                for t in (e.table for e in elements if e.table is not None):
                    t.page_number = n
                page = make_page(
                    n,
                    elements,
                    ExtractionMethod.NATIVE,
                    1.0,
                    methods_tried=[ExtractionMethod.NATIVE],
                    metadata={"href": href, "chapter_title": chapter_meta.title},
                )
                pages.append(page)
                warnings.extend(f"{href}: {w}" for w in chapter.warnings)

        metadata.mime_type = EPUB_MIME.decode()
        metadata.page_count = len(pages)
        doc = self.build_document(metadata, pages, warnings)
        doc.stats.pages_native = len(pages)
        return doc

    @staticmethod
    def _package_path(zf: zipfile.ZipFile) -> str:
        container = ET.fromstring(zf.read("META-INF/container.xml"))
        rootfile = container.find(f".//{CONTAINER}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("EPUB container.xml has no rootfile")
        return rootfile.get("full-path")

    @staticmethod
    def _fill_metadata(opf, md: DocumentMetadata) -> None:
        meta = opf.find(f"{OPF}metadata")
        if meta is None:
            return

        def dc(name: str) -> str | None:
            el = meta.find(f"{DC}{name}")
            return el.text.strip() if el is not None and el.text else None

        md.title = md.title or dc("title")
        md.author = md.author or dc("creator")
        md.language = dc("language")
        md.subject = dc("description")
        md.keywords = [s.text.strip() for s in meta.iter(f"{DC}subject") if s.text]
        if ident := dc("identifier"):
            md.extra["identifier"] = ident


# ---------------------------------------------------------------- sample data
def make_epub() -> bytes:
    """Build a small, valid EPUB 3 in memory."""
    chapters = {
        "ch1.xhtml": (
            "Getting started",
            (
                "<h1>Getting started</h1><p>Retrieval grounds answers in your documents.</p>"
                "<ul><li>Load</li><li>Extract</li><li>Chunk</li></ul>"
            ),
        ),
        "ch2.xhtml": (
            "Chunking",
            (
                "<h1>Chunking</h1><p>Split text on headings, then by length.</p>"
                "<table><tr><th>Strategy</th><th>Size</th></tr>"
                "<tr><td>fixed</td><td>300 words</td></tr>"
                "<tr><td>heading</td><td>varies</td></tr></table>"
            ),
        ),
    }
    container = (
        '<?xml version="1.0"?><container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    items = "".join(
        f'<item id="c{i}" href="{name}" media-type="application/xhtml+xml"/>'
        for i, name in enumerate(chapters)
    )
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>A Small RAG Handbook</dc:title><dc:creator>Example Author</dc:creator>"
        "<dc:language>en</dc:language><dc:identifier>urn:uuid:1234</dc:identifier>"
        "<dc:subject>RAG</dc:subject><dc:subject>Search</dc:subject></metadata>"
        f"<manifest>{items}</manifest><spine>{spine}</spine></package>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", EPUB_MIME, compress_type=zipfile.ZIP_STORED)  # must be first
        zf.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        for name, (title, body) in chapters.items():
            xhtml = (
                '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f"<head><title>{title}</title></head><body>{body}</body></html>"
            )
            zf.writestr(f"OEBPS/{name}", xhtml, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# ------------------------------------------------------------------------ run
def main(paths: list[str]) -> None:
    extractor = DocumentExtractor()
    extractor.register("epub", EPUBExtractor, extensions=[".epub"], detector=is_epub)

    # 1. One file. With no file name, the detector recognises the bytes.
    data = make_epub()
    doc = extractor.extract(data)
    print(f"type={doc.metadata.file_type!r} title={doc.metadata.title!r}")
    print(f"author={doc.metadata.author!r} pages={doc.metadata.page_count}")
    for page in doc.pages:
        print(f"  page {page.page_number}: {page.metadata['href']}  {page.word_count} words")
    print(doc.markdown, "\n")

    # 2. Many files through a pipeline, extracting in worker processes.
    #    Works because EPUBExtractor is a top-level class and holds only the config.
    sources = paths or [data, data]
    pipe = Pipeline(
        LoadStage(),
        DetectStage(extractor.registry),
        ParallelExtractStage(extractor.registry, workers=2),
        processes=2,
    )
    for out in pipe.run_sync(ExtractionJob(s, i) for i, s in enumerate(sources)):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.error!r}")
        else:
            print(f"{out.label}: {out.document.metadata.title!r}, {out.document.word_count} words")


if __name__ == "__main__":  # required: ParallelExtractStage starts worker processes
    main(sys.argv[1:])
