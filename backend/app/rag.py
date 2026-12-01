"""Heading-aware note chunking used before indexing note content."""
import re
from dataclasses import dataclass


CHUNK_WORDS = 400
CHUNK_OVERLAP_WORDS = 50
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")


@dataclass(frozen=True)
class NoteChunk:
    index: int
    content: str
    heading: str | None
    token_count: int


def chunk_text(text: str) -> list[NoteChunk]:
    """Split text by Markdown headings, then into overlapping whitespace-token windows."""
    chunks: list[NoteChunk] = []
    section_words: list[str] = []
    heading: str | None = None

    def flush_section() -> None:
        if not section_words:
            return
        start = 0
        while start < len(section_words):
            end = min(start + CHUNK_WORDS, len(section_words))
            words = section_words[start:end]
            chunks.append(
                NoteChunk(
                    index=len(chunks),
                    content=" ".join(words),
                    heading=heading,
                    token_count=len(words),
                )
            )
            if end == len(section_words):
                break
            start = end - CHUNK_OVERLAP_WORDS
        section_words.clear()

    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            flush_section()
            heading = match.group(1).strip()[:300] or None
        else:
            section_words.extend(line.split())
    flush_section()
    return chunks
