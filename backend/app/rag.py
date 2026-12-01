"""Token-aware note chunking and local BGE embedding helpers."""
import re
from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from typing import Protocol


EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
RERANKER_MODEL = "BAAI/bge-reranker-base"
EMBEDDING_DIMENSIONS = 384
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
CHUNK_TOKENS = 400
CHUNK_OVERLAP = 50
RRF_K = 60
RETRIEVAL_CANDIDATES = 20
RETRIEVAL_RESULTS = 5
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


class Tokenizer(Protocol):
    def encode(self, text: str, *, add_special_tokens: bool = False) -> list[int]: ...

    def decode(self, token_ids: list[int], *, skip_special_tokens: bool = True) -> str: ...


@dataclass(frozen=True)
class NoteChunk:
    index: int
    content: str
    heading: str | None
    token_count: int


@lru_cache(maxsize=1)
def load_tokenizer() -> Tokenizer:
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(EMBEDDING_MODEL, use_fast=True)


@lru_cache(maxsize=1)
def _load_embedding_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(EMBEDDING_MODEL)


def chunk_text(text: str, tokenizer: Tokenizer) -> list[NoteChunk]:
    """Split Markdown sections into overlapping model-token windows."""
    chunks: list[NoteChunk] = []
    section_lines: list[str] = []
    heading: str | None = None

    def flush_section() -> None:
        if not section_lines:
            return
        section_tokens = tokenizer.encode(" ".join(section_lines), add_special_tokens=False)
        start = 0
        while start < len(section_tokens):
            end = min(start + CHUNK_TOKENS, len(section_tokens))
            token_window = section_tokens[start:end]
            content = tokenizer.decode(token_window, skip_special_tokens=True).strip()
            if content:
                chunks.append(
                    NoteChunk(
                        index=len(chunks),
                        content=content,
                        heading=heading,
                        token_count=len(token_window),
                    )
                )
            if end == len(section_tokens):
                break
            start = end - CHUNK_OVERLAP
        section_lines.clear()

    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            flush_section()
            heading = match.group(1).strip()[:300] or None
        else:
            if line.strip():
                section_lines.append(line.strip())
    flush_section()
    return chunks


def embed_passages(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    vectors = _load_embedding_model().encode(
        texts,
        batch_size=32,
        convert_to_numpy=True,
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    result = [[float(value) for value in vector] for vector in vectors.tolist()]
    if len(result) != len(texts):
        raise RuntimeError("Embedding model returned an unexpected number of vectors")
    if any(
        len(vector) != EMBEDDING_DIMENSIONS or not all(isfinite(value) for value in vector)
        for vector in result
    ):
        raise RuntimeError("Embedding model returned an invalid vector")
    return result


def embed_query(query: str) -> list[float]:
    return embed_passages([QUERY_INSTRUCTION + query])[0]


def prepare_models() -> None:
    load_tokenizer()
    embed_passages(["ILAN local model preparation check"])
    scores = _load_reranker().predict(
        [("ILAN model check", "ILAN local model preparation check")],
        show_progress_bar=False,
    )
    if hasattr(scores, "tolist"):
        scores = scores.tolist()
    if not isinstance(scores, (list, tuple)):
        scores = [scores]
    if len(scores) != 1 or not isfinite(float(scores[0])):
        raise RuntimeError("Reranker failed its model preparation check")


def format_embedding(vector: list[float]) -> str:
    if len(vector) != EMBEDDING_DIMENSIONS or not all(isfinite(value) for value in vector):
        raise ValueError("Invalid embedding vector")
    return "[" + ",".join(format(value, ".8g") for value in vector) + "]"


def chunk_embedding_text(chunk: NoteChunk) -> str:
    return chunk.content


@lru_cache(maxsize=1)
def _load_reranker():
    from sentence_transformers import CrossEncoder

    return CrossEncoder(RERANKER_MODEL)


def _search_tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _rank_bm25(query: str, chunks: list[dict]) -> list[dict]:
    from rank_bm25 import BM25Okapi

    query_tokens = _search_tokens(query)
    corpus = [_search_tokens(chunk["content"]) for chunk in chunks]
    if not query_tokens or not any(corpus):
        return []
    scores = BM25Okapi(corpus).get_scores(query_tokens)
    query_terms = set(query_tokens)
    matching = [
        index for index, document in enumerate(corpus) if query_terms.intersection(document)
    ]
    order = sorted(matching, key=lambda index: (-float(scores[index]), index))
    return [chunks[index] for index in order[:RETRIEVAL_CANDIDATES]]


def _reciprocal_rank_fusion(
    dense_chunks: list[dict],
    lexical_chunks: list[dict],
) -> list[dict]:
    scores: dict[tuple[str, int], float] = {}
    candidates: dict[tuple[str, int], dict] = {}
    for ranking in (dense_chunks, lexical_chunks):
        for rank, chunk in enumerate(ranking[:RETRIEVAL_CANDIDATES], start=1):
            key = (str(chunk["note_id"]), int(chunk["chunk_index"]))
            candidates[key] = chunk
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    return [candidates[key] for key in ordered[:RETRIEVAL_CANDIDATES]]


def hybrid_search(query: str, dense_chunks: list[dict], corpus: list[dict]) -> list[dict]:
    lexical_chunks = _rank_bm25(query, corpus)
    candidates = _reciprocal_rank_fusion(dense_chunks, lexical_chunks)
    if not candidates:
        return []

    pairs = [
        (query, f"{chunk['heading']}\n{chunk['content']}" if chunk.get("heading") else chunk["content"])
        for chunk in candidates
    ]
    raw_scores = _load_reranker().predict(pairs, show_progress_bar=False)
    if hasattr(raw_scores, "tolist"):
        raw_scores = raw_scores.tolist()
    if not isinstance(raw_scores, (list, tuple)):
        raw_scores = [raw_scores]
    scores = [float(score) for score in raw_scores]
    if len(scores) != len(candidates) or not all(isfinite(score) for score in scores):
        raise RuntimeError("Reranker returned invalid scores")
    order = sorted(range(len(candidates)), key=lambda index: (-scores[index], index))
    return [candidates[index] for index in order[:RETRIEVAL_RESULTS]]
