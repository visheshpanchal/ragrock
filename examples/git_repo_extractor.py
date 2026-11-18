"""Clone git repositories and extract every file into one Document per repo.

    GitCloneStage (SyncStage)   clone ``*.git`` URLs with GitPython, pack the
                                tracked files as a tar + commit info as metadata
    DetectStage (SyncStage)     build metadata (file type is forced to ``"git"``)
    ExtractStage (SyncStage)    ``GitRepoExtractor``: one page per file
    SummaryStage (AsyncStage)   print what was extracted

Inside the repo, PDF / DOCX / HTML / XML files go through ragrock's own
extractors, Markdown is parsed into headings / lists / tables, and source code
becomes fenced code blocks. Recent commits become a final "Commit history" page.

Needs GitPython (and the ``git`` binary), which is not a ragrock dependency:
    pip install GitPython

Run:
    python examples/git_repo_extractor.py
    python examples/git_repo_extractor.py https://github.com/pallets/markupsafe.git
"""

from __future__ import annotations

import asyncio
import io
import sys
import tarfile
import tempfile
from pathlib import PurePosixPath

import git  # GitPython

from ragrock import Document, DocumentExtractor, DocumentMetadata, ElementType
from ragrock.extractors.base import BaseExtractor, make_page, markdown_to_elements, text_element
from ragrock.extractors.registry import ExtractorRegistry, UnsupportedFileType, type_key
from ragrock.models import DocumentElement, ExtractionMethod, PageResult
from ragrock.pipeline import Pipeline
from ragrock.stage import AsyncStage, DetectStage, ExtractionJob, ExtractStage, Failed, LoadStage

URLS = [
    "https://github.com/octocat/Hello-World.git",
    "https://github.com/pallets/markupsafe.git",
]

GIT_TYPE = "git"

LANGUAGES = {
    ".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript",
    ".jsx": "jsx", ".ts": "typescript", ".tsx": "tsx", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp",
    ".cs": "csharp", ".rb": "ruby", ".php": "php", ".swift": "swift", ".scala": "scala",
    ".sh": "bash", ".bash": "bash", ".zsh": "bash", ".sql": "sql", ".r": "r",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini",
    ".cfg": "ini", ".css": "css", ".scss": "scss", ".dockerfile": "dockerfile",
}  # fmt: skip
MARKDOWN_EXTS = {".md", ".markdown", ".mdx"}
PLAIN_TEXT_EXTS = {".txt", ".rst", ".adoc", ""}
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", "__pycache__", ".venv", "venv"}
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock"}


def is_git_url(source: object) -> bool:
    """``https://host/owner/repo.git``, ``git@host:owner/repo.git`` or ``ssh://...``."""
    return isinstance(source, str) and (
        source.rstrip("/").endswith(".git") or source.startswith(("git@", "ssh://", "git://"))
    )


def repo_name(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")



class GitCloneStage(LoadStage):
    """Clone git URLs; load anything else like a normal :class:`LoadStage`.

    The clone lives in a temp dir only while the stage runs: the tracked files
    are packed into an in-memory tar (``git archive``) so the job stays plain
    bytes and works with :class:`~ragrock.stage.ParallelExtractStage` too.

    Args:
        depth: Shallow clone depth, also the number of commits kept. ``None`` = full.
        branch: Branch or tag to clone. ``None`` = the remote's default branch.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, depth: int | None = 20, branch: str | None = None, **kwargs):
        super().__init__(**kwargs)
        self.depth = depth
        self.branch = branch

    def process(self, job: ExtractionJob) -> ExtractionJob:
        if not is_git_url(job.source):
            return super().process(job)
        url = job.source
        opts = {"single_branch": True}
        if self.depth:
            opts["depth"] = self.depth
        if self.branch:
            opts["branch"] = self.branch
        with tempfile.TemporaryDirectory(prefix="ragrock-git-") as tmp:
            repo = git.Repo.clone_from(url, tmp, **opts)
            buf = io.BytesIO()
            repo.archive(buf, format="tar")
            head = repo.head.commit
            commits = [
                {
                    "sha": c.hexsha[:10],
                    "author": c.author.name,
                    "date": c.committed_datetime.isoformat(),
                    "message": c.message.strip(),
                }
                for c in repo.iter_commits(max_count=self.depth)
            ]
            info = {
                "url": url,
                "repo": repo_name(url),
                "branch": None if repo.head.is_detached else repo.active_branch.name,
                "commit": head.hexsha,
                "commits": commits,
            }
            repo.close()
        job.data, job.label, job.file_name = buf.getvalue(), url, f"{info['repo']}.tar"
        job.file_type = GIT_TYPE
        job.extra_metadata = {**(job.extra_metadata or {}), "git": info}
        return job



class GitRepoExtractor(BaseExtractor):
    """Turn a tar of a repo's files into a Document: one page per file.

    Args:
        registry: Extracts PDF / DOCX / HTML / XML files found inside the repo.
        max_file_bytes: Larger files are skipped (listed in ``extra["skipped"]``).
        config: Extraction config.
    """

    def __init__(self, registry: ExtractorRegistry, max_file_bytes: int = 200_000, config=None):
        super().__init__(config or registry.config)
        self.registry = registry
        self.max_file_bytes = max_file_bytes

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        info = metadata.extra.get("git", {})
        metadata.title = info.get("repo") or metadata.title
        pages: list[PageResult] = []
        skipped: list[str] = []
        warnings: list[str] = []

        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            members = sorted((m for m in tar.getmembers() if m.isfile()), key=self._order)
            for member in members:
                path = PurePosixPath(member.name)
                if set(path.parts[:-1]) & SKIP_DIRS or path.name in SKIP_NAMES:
                    continue
                if member.size > self.max_file_bytes:
                    skipped.append(f"{path} (too large)")
                    continue
                content = tar.extractfile(member).read()
                try:
                    elements = self._file_elements(path, content, len(pages) + 1)
                except Exception as exc:  # noqa: BLE001 - one bad file must not fail the repo
                    warnings.append(f"{path}: {exc!r}")
                    continue
                if elements is None:
                    skipped.append(f"{path} (binary)")
                    continue
                page = make_page(len(pages) + 1, elements, ExtractionMethod.NATIVE, 1.0)
                page.metadata["path"] = str(path)
                pages.append(page)

        if info.get("commits"):
            pages.append(self._history_page(info["commits"], len(pages) + 1))
        metadata.page_count = len(pages)
        metadata.extra.update(files=len(pages) - bool(info.get("commits")), skipped=skipped)
        return self.build_document(metadata, pages, warnings)

    @staticmethod
    def _order(member: tarfile.TarInfo) -> tuple:
        """README first, then other top-level files, then deeper paths."""
        path = PurePosixPath(member.name)
        return (not path.name.lower().startswith("readme"), len(path.parts), member.name)

    def _file_elements(self, path: PurePosixPath, content: bytes, page_no: int):
        common = {"page_number": page_no, "metadata": {"path": str(path)}}
        header = text_element(ElementType.HEADING, f"File: {path}", level=2, **common)
        ext = path.suffix.lower()

        # Documents the core library already knows how to read.
        if ext not in LANGUAGES and ext not in MARKDOWN_EXTS:
            try:
                ftype = self.registry.detect(content, path.name)
            except UnsupportedFileType:
                ftype = None
            if ftype is not None and type_key(ftype) != GIT_TYPE and ftype in self.registry:
                sub_meta = DocumentMetadata(source=str(path), file_name=path.name, file_type=ftype)
                doc = self.registry[ftype].extract(content, sub_meta)
                body = [e.model_copy(update=common) for e in doc.elements]
                return [header, *body]

        if b"\0" in content[:8192]:
            return None
        text = content.decode("utf-8", errors="replace")
        if ext in MARKDOWN_EXTS:
            body = markdown_to_elements(text, page_no, ExtractionMethod.NATIVE, 1.0)
            for el in body:
                el.metadata["path"] = str(path)
        elif ext in PLAIN_TEXT_EXTS and path.name.lower() != "dockerfile":
            body = [text_element(ElementType.PARAGRAPH, text, **common)]
        else:
            lang = LANGUAGES.get(ext, "dockerfile" if path.name == "Dockerfile" else "")
            code = text.strip("\n")
            body = [
                DocumentElement(
                    type=ElementType.CODE,
                    text=code,
                    markdown=f"```{lang}\n{code}\n```",
                    metadata={"path": str(path), "language": lang or None},
                    page_number=page_no,
                )
            ]
        return [header, *(e for e in body if e is not None)]

    @staticmethod
    def _history_page(commits: list[dict], page_no: int) -> PageResult:
        elements = [text_element(ElementType.HEADING, "Commit history", level=2, page_number=page_no)]
        for c in commits:
            subject = c["message"].splitlines()[0] if c["message"] else ""
            elements.append(
                text_element(
                    ElementType.LIST_ITEM,
                    f"{c['sha']} {c['date'][:10]} {c['author']}: {subject}",
                    page_number=page_no,
                    metadata=c,
                )
            )
        page = make_page(page_no, elements, ExtractionMethod.NATIVE, 1.0)
        page.metadata["path"] = "<git log>"
        return page



class SummaryStage(AsyncStage):
    async def process(self, job: ExtractionJob) -> dict:
        doc = job.document
        info = doc.metadata.extra.get("git", {})
        return {
            "repo": doc.metadata.title,
            "url": job.label,
            "commit": (info.get("commit") or "")[:10],
            "files": doc.metadata.extra.get("files", 0),
            "skipped": len(doc.metadata.extra.get("skipped", [])),
            "words": doc.word_count,
            "paths": [p.metadata.get("path") for p in doc.pages][:8],
            "preview": doc.markdown[:500],
        }


async def main(urls: list[str]) -> None:
    extractor = DocumentExtractor()
    extractor.register(GIT_TYPE, GitRepoExtractor(extractor.registry))

    pipe = Pipeline(
        GitCloneStage(depth=10, workers=2),
        DetectStage(extractor.registry),
        ExtractStage(extractor.registry, workers=2),
        SummaryStage(),
    )
    jobs = (ExtractionJob(url, i) for i, url in enumerate(urls))

    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.item.source} -> {out.error!r}\n")
            continue
        print(f"=== {out['repo']} @ {out['commit']}  ({out['url']})")
        print(f"  {out['files']} files, {out['skipped']} skipped, {out['words']} words")
        print(f"  pages: {out['paths']}")
        print(out["preview"], "\n")

    print(pipe.report())


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or URLS))
