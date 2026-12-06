import re
from dataclasses import dataclass
from typing import List

from citation.patterns import find_citation_spans
from preprocessing.language import fold_compatibility, remove_wide_spaces

_COMMON_ACADEMIC = re.compile(
    r"\b(in this (paper|study|work|article)|as shown in|it is (well[- ]known|widely|commonly)|"
    r"for example|for instance|such as|in order to|due to|as a result|in conclusion|"
    r"this paper (presents|proposes|introduces)|we (propose|present|introduce|show|demonstrate))\b",
    re.IGNORECASE,
)


@dataclass
class CleanedText:
    cleaned: str
    citation_spans: List[dict]  # [{start, end, raw, type}]
    common_phrase_spans: List[dict]


def find_citations(text: str) -> List[dict]:
    return find_citation_spans(text)


def find_common_phrases(text: str) -> List[dict]:
    return [
        {"start": m.start(), "end": m.end(), "raw": m.group()}
        for m in _COMMON_ACADEMIC.finditer(text)
    ]


_PARAGRAPH_BREAK = re.compile(r"\n(?:[^\S\n]*\n)+")
# control, zero-width, bidi-override and soft-hyphen characters
_INVISIBLE = re.compile("[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\ufffd]")


def normalize(text: str) -> str:
    """Collapse whitespace and drop invisible characters, keeping text in any
    language and blank-line paragraph breaks (paragraph chunking needs them)."""
    text = fold_compatibility(_INVISIBLE.sub("", text))
    paragraphs = (remove_wide_spaces(" ".join(p.split())) for p in _PARAGRAPH_BREAK.split(text))
    return "\n\n".join(p for p in paragraphs if p)


def clean(body_text: str) -> CleanedText:
    citation_spans = find_citations(body_text)
    common_spans = find_common_phrases(body_text)
    cleaned = normalize(body_text)
    return CleanedText(
        cleaned=cleaned,
        citation_spans=citation_spans,
        common_phrase_spans=common_spans,
    )
