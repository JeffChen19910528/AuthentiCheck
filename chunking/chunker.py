import re
from dataclasses import dataclass
from typing import List, Tuple

from preprocessing.language import is_cjk_text, join_sentences, visual_length


@dataclass
class Chunk:
    text: str
    char_start: int
    char_end: int
    chunk_index: int


# Western sentences end with punctuation plus whitespace; Chinese and Japanese
# ones end at 。！？ (possibly followed by a closing quote) with no space.
_SENTENCE_END = re.compile(
    r"(?<=[.!?])\s+"
    r"|(?<=[。！？][」』”’）])\s*"
    r"|(?<=[。！？])(?![」』”’）。！？])\s*"
)


def _sentence_split(text: str) -> List[str]:
    parts = _SENTENCE_END.split(text)
    return [p.strip() for p in parts if p.strip()]


def chunk_by_sentences(text: str, window: int = 3, step: int = 1) -> List[Chunk]:
    sentences = _sentence_split(text)
    chunks: List[Chunk] = []
    offset = 0
    sent_positions = []

    for s in sentences:
        idx = text.find(s, offset)
        sent_positions.append((idx, idx + len(s)))
        offset = idx + len(s)

    for i in range(0, len(sentences) - window + 1, step):
        group = sentences[i : i + window]
        chunk_text = " ".join(join_sentences(group).split())
        start = sent_positions[i][0]
        end = sent_positions[min(i + window - 1, len(sent_positions) - 1)][1]
        chunks.append(Chunk(text=chunk_text, char_start=start, char_end=end, chunk_index=len(chunks)))

    if not chunks and sentences:
        chunk_text = join_sentences(sentences)
        chunks.append(Chunk(text=chunk_text, char_start=0, char_end=len(text), chunk_index=0))

    return chunks


def _split_long(para: str, max_chars: int = 2000) -> List[Tuple[int, int]]:
    """Cut an oversized paragraph (e.g. a whole PDF page) into spans of at most
    about max_chars at sentence boundaries. Linear in len(para)."""
    spans: List[Tuple[int, int]] = []
    start = 0
    last_break = None
    for m in _SENTENCE_END.finditer(para):
        if m.end() >= len(para):
            break
        if m.start() - start > max_chars and last_break is not None:
            spans.append((start, last_break[0]))
            start = last_break[1]
        last_break = (m.start(), m.end()) if m.start() > start else None
    if len(para) - start > max_chars and last_break is not None:
        spans.append((start, last_break[0]))
        start = last_break[1]
    spans.append((start, len(para)))
    return spans


def chunk_by_paragraphs(text: str) -> List[Chunk]:
    paragraphs = re.split(r"\n\s*\n", text)
    chunks: List[Chunk] = []
    offset = 0
    for para in paragraphs:
        para = para.strip()
        if visual_length(para) < 50:
            offset = text.find(para, offset) + len(para)
            continue
        start = text.find(para, offset)
        end = start + len(para)
        max_chars = 800 if is_cjk_text(para) else 2000
        for piece_start, piece_end in _split_long(para, max_chars):
            chunks.append(Chunk(
                text=para[piece_start:piece_end],
                char_start=start + piece_start,
                char_end=start + piece_end,
                chunk_index=len(chunks),
            ))
        offset = end
    return chunks


def chunk(text: str, strategy: str = "sentences") -> List[Chunk]:
    if strategy == "paragraphs":
        return chunk_by_paragraphs(text)
    return chunk_by_sentences(text)
