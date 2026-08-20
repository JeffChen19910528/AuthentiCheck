from dataclasses import dataclass
from typing import List

from citation.patterns import has_citation as _text_has_citation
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

    for res in similarity_results:
        if res.combined_score < threshold:
            adjustments.append(CitationAdjustment(
                chunk_index=res.chunk_index,
                has_citation=False,
                risk_modifier=0.0,
                reason="similarity below threshold, no adjustment",
            ))
            continue

        chunk = chunk_map.get(res.chunk_index)
        if chunk is None:
            continue

        cited = _has_nearby_citation(body_text, chunk.char_start, chunk.char_end, config.citation_window_chars)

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
