"""Small HTML corpus with ground truth, shared by the ``evaluation_*`` examples.

Everything is in memory so the examples run offline and give the same scores
every time. Swap :data:`PAGES` / :data:`QUERIES` for your own data.
"""

from __future__ import annotations

PAGES: dict[str, tuple[str, list[str]]] = {
    "rag": (
        "Retrieval-augmented generation",
        [
            "Retrieval-augmented generation grounds a language model in external documents.",
            "A retriever finds relevant passages and the generator writes an answer from them.",
            "Grounding reduces hallucination because the model cites retrieved context.",
        ],
    ),
    "vector-db": (
        "Vector databases",
        [
            "A vector database stores embeddings and answers nearest neighbour queries.",
            "Approximate indexes such as HNSW trade a little recall for much lower latency.",
            "Metadata filters narrow the search before the similarity ranking.",
        ],
    ),
    "bm25": (
        "Okapi BM25",
        [
            "BM25 is a lexical ranking function based on term frequency and document length.",
            "It needs no training and remains a strong baseline for keyword search.",
            "Hybrid search combines BM25 scores with dense embedding similarity.",
        ],
    ),
    "chunking": (
        "Chunking documents",
        [
            "Chunking splits long documents into passages that fit the embedding model.",
            "Overlapping chunks keep sentences that cross a boundary retrievable.",
            "Chunks that are too small lose context; chunks that are too large dilute relevance.",
        ],
    ),
    "rerank": (
        "Reranking",
        [
            "A reranker rescores the top retrieved passages with a cross-encoder.",
            "Reranking improves precision at small k at the cost of extra latency.",
        ],
    ),
    "ocr": (
        "Optical character recognition",
        [
            "OCR turns scanned page images into text with a confidence per word.",
            "Low OCR confidence is a signal to send the page to a vision language model.",
        ],
    ),
}


def html_page(doc_id: str) -> bytes:
    """Render one corpus page as an HTML document (with some noise to clean up)."""
    title, paragraphs = PAGES[doc_id]
    body = "".join(f"<p>{p}   </p>\n" for p in paragraphs)
    return (
        f"<html><head><title>{title}</title></head><body>"
        f"<nav>Home | About</nav><h1>{title}</h1>\n{body}"
        f"<footer>(c) example</footer></body></html>"
    ).encode()


# Ground truth for extraction: the title and words that must survive extraction.
EXTRACTION_LABELS: dict[str, dict] = {
    doc_id: {"title": title, "must_contain": paragraphs[0].split()[:4]}
    for doc_id, (title, paragraphs) in PAGES.items()
}

# Ground truth for retrieval: which pages answer each question.
QUERIES: list[dict] = [
    {"id": "q1", "text": "how does retrieval reduce hallucination", "relevant": ["rag"]},
    {"id": "q2", "text": "nearest neighbour index latency recall", "relevant": ["vector-db"]},
    {"id": "q3", "text": "keyword ranking term frequency baseline", "relevant": ["bm25"]},
    {"id": "q4", "text": "overlapping chunks boundary", "relevant": ["chunking"]},
    {"id": "q5", "text": "cross-encoder precision rescoring", "relevant": ["rerank"]},
    {"id": "q6", "text": "hybrid lexical and embedding search", "relevant": ["bm25", "vector-db"]},
    {"id": "q7", "text": "scanned page word confidence", "relevant": ["ocr"]},
]
