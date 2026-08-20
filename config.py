"""Central tuning knobs for the analysis pipeline.

Previously the same magic numbers (similarity threshold, score weights,
risk classification cut-offs) were hardcoded independently in
scoring/scorer.py, citation/citation_checker.py and similarity/engine.py.
Any single-value change required editing several files in lockstep.
This module is the one place those values live; every module accepts an
``AnalysisConfig`` and falls back to ``DEFAULT_CONFIG`` so existing callers
(and tests) keep working unmodified.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class AnalysisConfig:
    # similarity.engine — combined score weights (must sum to 1.0)
    weight_lexical: float = 0.4
    weight_ngram: float = 0.2
    weight_semantic: float = 0.4
    ngram_size: int = 3
    semantic_model_name: str = "all-MiniLM-L6-v2"

    # scoring.scorer / citation.citation_checker
    high_similarity_threshold: float = 0.45
    citation_window_chars: int = 300
    citation_bonus_modifier: float = -0.15
    citation_penalty_modifier: float = 0.15

    # scoring.scorer — risk classification cut-offs
    risk_high_overall_pct: float = 40.0
    risk_high_uncited_ratio: float = 0.5
    risk_high_paraphrase: float = 0.6
    risk_medium_overall_pct: float = 20.0
    risk_medium_uncited_ratio: float = 0.3
    risk_medium_paraphrase: float = 0.4

    # retrieval.source_retriever
    top_n_sources: int = 5
    retrieval_max_workers: int = 4


DEFAULT_CONFIG = AnalysisConfig()
