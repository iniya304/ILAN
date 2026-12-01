from app import rag


class WhitespaceTokenizer:
    def __init__(self):
        self._ids = {}
        self._tokens = {}

    def encode(self, text, *, add_special_tokens=False):
        ids = []
        for token in text.split():
            token_id = self._ids.setdefault(token, len(self._ids))
            self._tokens[token_id] = token
            ids.append(token_id)
        return ids

    def decode(self, token_ids, *, skip_special_tokens=True):
        return " ".join(self._tokens[token_id] for token_id in token_ids)


def test_chunk_text_splits_at_markdown_headings_and_keeps_heading_metadata():
    chunks = rag.chunk_text(
        "# Algebra\nVariables and equations.\n\n## Geometry\nAngles and triangles.",
        WhitespaceTokenizer(),
    )

    assert [(chunk.heading, chunk.content) for chunk in chunks] == [
        ("Algebra", "Variables and equations."),
        ("Geometry", "Angles and triangles."),
    ]
    assert [chunk.index for chunk in chunks] == [0, 1]


def test_chunk_text_uses_configured_window_and_overlap():
    words = [f"word{i}" for i in range(rag.CHUNK_TOKENS + 50)]

    chunks = rag.chunk_text(" ".join(words), WhitespaceTokenizer())

    assert [chunk.token_count for chunk in chunks] == [rag.CHUNK_TOKENS, 100]
    assert chunks[0].content.split()[-rag.CHUNK_OVERLAP:] == chunks[1].content.split()[:rag.CHUNK_OVERLAP]
    assert chunks[0].heading is None


def test_chunk_text_returns_empty_for_whitespace_only_input():
    assert rag.chunk_text(" \n\t ", WhitespaceTokenizer()) == []


def test_query_embedding_uses_bge_instruction_and_validates_dimension(monkeypatch):
    captured = {}

    class Model:
        def encode(self, texts, **kwargs):
            captured["texts"] = texts
            captured["kwargs"] = kwargs
            return VectorBatch([[0.0] * rag.EMBEDDING_DIMENSIONS])

    class VectorBatch:
        def __init__(self, vectors):
            self.vectors = vectors

        def tolist(self):
            return self.vectors

    monkeypatch.setattr(rag, "_load_embedding_model", lambda: Model())

    vector = rag.embed_query("Newton's first law")

    assert len(vector) == rag.EMBEDDING_DIMENSIONS
    assert captured["texts"] == [rag.QUERY_INSTRUCTION + "Newton's first law"]
    assert captured["kwargs"]["normalize_embeddings"] is True
    assert len(rag.format_embedding(vector).strip("[]").split(",")) == rag.EMBEDDING_DIMENSIONS


def test_hybrid_search_fuses_dense_and_bm25_before_reranking(monkeypatch):
    lexical_match = {
        "note_id": "a0000000-0000-0000-0000-000000000001",
        "chunk_index": 0,
        "heading": "Algebra",
        "content": "Linear equations solve for an unknown variable.",
    }
    dense_match = {
        "note_id": "a0000000-0000-0000-0000-000000000002",
        "chunk_index": 0,
        "heading": "Sports",
        "content": "A striker scores a goal during a football match.",
    }

    class Reranker:
        def predict(self, pairs, **kwargs):
            return [1.0 if "Linear equations" in passage else 0.1 for _, passage in pairs]

    monkeypatch.setattr(rag, "_load_reranker", lambda: Reranker())

    results = rag.hybrid_search(
        "linear equations",
        [dense_match],
        [lexical_match, dense_match],
    )

    assert results[0] == lexical_match
