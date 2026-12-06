from dataclasses import dataclass
from typing import List

from config import AnalysisConfig, DEFAULT_CONFIG


@dataclass
class ScoreMetrics:
    overall_similarity_pct: float       # weighted average combined score × 100
    high_similarity_ratio: float        # fraction of chunks above high_threshold
    uncited_similarity_ratio: float     # fraction of high-similarity chunks without citation
    paraphrase_similarity_score: float  # average semantic score across all chunks
    risk_level: str                     # "Low" | "Medium" | "High"
    risk_explanation: str


def compute_metrics(
    similarity_results: List[object],
    citation_adjustments: List[object],
    high_threshold: float = None,
    config: AnalysisConfig = DEFAULT_CONFIG,
) -> ScoreMetrics:
    threshold = high_threshold if high_threshold is not None else config.high_similarity_threshold
    if not similarity_results:
        return ScoreMetrics(
            overall_similarity_pct=0.0,
            high_similarity_ratio=0.0,
            uncited_similarity_ratio=0.0,
            paraphrase_similarity_score=0.0,
            risk_level="Low",
            risk_explanation="No similarity data available.",
        )

    adj_map = {a.chunk_index: a for a in citation_adjustments}

    # A chunk has one result per candidate source, each with its own modifier.
    # adjust_for_citations() returns them aligned with the results; a lookup by
    # chunk_index alone would let one source's modifier overwrite another's.
    aligned = len(citation_adjustments) == len(similarity_results) and all(
        a.chunk_index == r.chunk_index for a, r in zip(citation_adjustments, similarity_results)
    )
    per_result = citation_adjustments if aligned else [adj_map.get(r.chunk_index) for r in similarity_results]

    adjusted_scores = []
    for r, adj in zip(similarity_results, per_result):
        mod = adj.risk_modifier if adj else 0.0
        adjusted_scores.append(min(1.0, max(0.0, r.combined_score + mod)))

    overall = sum(adjusted_scores) / len(adjusted_scores) * 100

    high_chunks = [r for r in similarity_results if r.combined_score >= threshold]
    high_ratio = len(high_chunks) / len(similarity_results) if similarity_results else 0.0

    uncited_high = [
        r for r in high_chunks
        if adj_map.get(r.chunk_index) and not adj_map[r.chunk_index].has_citation
    ]
    uncited_ratio = len(uncited_high) / len(high_chunks) if high_chunks else 0.0

    paraphrase_score = sum(r.semantic_score for r in similarity_results) / len(similarity_results)

    risk_level, risk_explanation = _classify(overall, high_ratio, uncited_ratio, paraphrase_score, config)

    return ScoreMetrics(
        overall_similarity_pct=round(overall, 1),
        high_similarity_ratio=round(high_ratio, 3),
        uncited_similarity_ratio=round(uncited_ratio, 3),
        paraphrase_similarity_score=round(paraphrase_score, 3),
        risk_level=risk_level,
        risk_explanation=risk_explanation,
    )


def _classify(
    overall: float,
    high_ratio: float,
    uncited_ratio: float,
    paraphrase: float,
    config: AnalysisConfig = DEFAULT_CONFIG,
) -> tuple:
    if overall >= config.risk_high_overall_pct and (
        uncited_ratio >= config.risk_high_uncited_ratio or paraphrase >= config.risk_high_paraphrase
    ):
        return (
            "High",
            "A large proportion of the document contains uncited or paraphrased content "
            "that closely matches external sources, indicating a high likelihood of plagiarism risk.",
        )
    elif (
        overall >= config.risk_medium_overall_pct
        or uncited_ratio >= config.risk_medium_uncited_ratio
        or paraphrase >= config.risk_medium_paraphrase
    ):
        return (
            "Medium",
            "Moderate similarity with some uncited passages detected. "
            "The document may contain paraphrased content that warrants further review.",
        )
    else:
        return (
            "Low",
            "Most similar passages appear to be properly cited or consist of common academic phrasing. "
            "Similarity levels are within acceptable range.",
        )
