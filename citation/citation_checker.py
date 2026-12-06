from bisect import bisect_left
from dataclasses import dataclass
from typing import List

from citation.patterns import find_citation_spans, has_citation as _text_has_citation
from config import AnalysisConfig, DEFAULT_CONFIG


@dataclass
class CitationAdjustment:
    chunk_index: int
    has_citation: bool
    risk_modifier: float  # negative = lower risk, positive = higher risk
    reason: str


def _has_nearby_citation(
    body_text: str, char_start: int, char_end: int, window: int = DEFAULT_CONFIG.citation_window_chars
) -> bool:
    window_start = max(0, char_start - window)
    window_end = min(len(body_text), char_end + window)
    return _text_has_citation(body_text[window_start:window_end])


class _CitationIndex:
    """Citation positions found once per document, so each lookup is
    O(log citations) instead of re-running the regexes over a text window."""

    def __init__(self, body_text: str):
        spans = find_citation_spans(body_text)
        self._starts = [s["start"] for s in spans]
        self._ends = [s["end"] for s in spans]

    def any_within(self, lo: int, hi: int) -> bool:
        # spans never overlap, so the first one starting at/after lo also ends first
        i = bisect_left(self._starts, lo)
        return i < len(self._starts) and self._ends[i] <= hi


def adjust_for_citations(
    similarity_results: List[object],
    body_text: str,
    chunks: List[object],
    high_threshold: float = None,
    config: AnalysisConfig = DEFAULT_CONFIG,
) -> List[CitationAdjustment]:
    threshold = high_threshold if high_threshold is not None else config.high_similarity_threshold
    chunk_map = {c.chunk_index: c for c in chunks}
    adjustments: List[CitationAdjustment] = []
    index = _CitationIndex(body_text)
    window = config.citation_window_chars
    cited_by_chunk = {
        i: index.any_within(max(0, c.char_start - window), min(len(body_text), c.char_end + window))
        for i, c in chunk_map.items()
    }

    # one adjustment per similarity result, in the same order
    for res in similarity_results:
        cited = cited_by_chunk.get(res.chunk_index, False)

        if res.combined_score < threshold:
            adjustments.append(CitationAdjustment(
                chunk_index=res.chunk_index,
                has_citation=cited,
                risk_modifier=0.0,
                reason="similarity below threshold, no adjustment",
            ))
            continue

        if cited:
            modifier = config.citation_bonus_modifier
            reason = "high similarity but citation found nearby — risk reduced"
        else:
            modifier = config.citation_penalty_modifier
            reason = "high similarity with no citation — risk increased"

        adjustments.append(CitationAdjustment(
            chunk_index=res.chunk_index,
            has_citation=cited,
            risk_modifier=modifier,
            reason=reason,
        ))

    return adjustments
