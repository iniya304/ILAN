from app.rag import CHUNK_OVERLAP_WORDS, CHUNK_WORDS, chunk_text


def test_chunk_text_splits_at_markdown_headings_and_keeps_heading_metadata():
    chunks = chunk_text("# Algebra\nVariables and equations.\n\n## Geometry\nAngles and triangles.")

    assert [(chunk.heading, chunk.content) for chunk in chunks] == [
        ("Algebra", "Variables and equations."),
        ("Geometry", "Angles and triangles."),
    ]
    assert [chunk.index for chunk in chunks] == [0, 1]


def test_chunk_text_uses_configured_window_and_overlap():
    words = [f"word{i}" for i in range(CHUNK_WORDS + 50)]

    chunks = chunk_text(" ".join(words))

    assert [chunk.token_count for chunk in chunks] == [CHUNK_WORDS, 100]
    assert chunks[0].content.split()[-CHUNK_OVERLAP_WORDS:] == chunks[1].content.split()[:CHUNK_OVERLAP_WORDS]
    assert chunks[0].heading is None


def test_chunk_text_returns_empty_for_whitespace_only_input():
    assert chunk_text(" \n\t ") == []
