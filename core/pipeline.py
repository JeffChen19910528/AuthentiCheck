"""Single source of truth for the analysis pipeline.

main.py (CLI) and app.py (Flask web UI) previously each hardcoded their own
copy of this same 7-stage sequence — parse, preprocess, chunk, retrieve,
similarity, citation, score/report — importing every stage module directly
and duplicating parameter plumbing. That meant adding, reordering, or
reconfiguring a stage required editing both files in lockstep. Both
front-ends now call run_pipeline() and differ only in how they render
progress and deliver the result.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from config import AnalysisConfig, DEFAULT_CONFIG
from core.errors import AnalysisError

# Stage identifiers passed to the progress callback. Each front-end maps
# these to its own presentation (CLI text, localized SSE progress, ...) —
# the pipeline itself stays UI-agnostic.
STAGE_PARSE = "step_parse"
STAGE_PREPROCESS = "step_pre"
STAGE_CHUNK = "step_chunk"
STAGE_RETRIEVE = "step_retrieve"
STAGE_RETRIEVE_PROGRESS = "step_retrieve_n"
STAGE_SIMILARITY = "step_sim"
STAGE_CITATION = "step_cite"
STAGE_REPORT = "step_report"
STAGE_COMPLETE = "step_complete"

STAGE_ORDER = [
    STAGE_PARSE, STAGE_PREPROCESS, STAGE_CHUNK, STAGE_RETRIEVE,
    STAGE_SIMILARITY, STAGE_CITATION, STAGE_REPORT,
]

ProgressCallback = Callable[[str, int, int], None]


@dataclass
class PipelineResult:
    report: object
    content: str
    output_ext: str


def _noop_progress(stage: str, current: int, total: int) -> None:
    pass


def run_pipeline(
    input_path: str,
    fmt: str = "text",
    no_semantic: bool = False,
    chunk_strategy: str = "sentences",
    lang: str = "en",
    config: AnalysisConfig = DEFAULT_CONFIG,
    on_progress: Optional[ProgressCallback] = None,
) -> PipelineResult:
    from ingestion.document_parser import parse
    from preprocessing.text_cleaner import clean
    from chunking.chunker import chunk
    from retrieval.source_retriever import retrieve_sources_for_chunks
    from similarity.engine import compute_similarity
    from citation.citation_checker import adjust_for_citations
    from scoring.scorer import compute_metrics
    from report.generator import build_report, render_html, render_text

    progress = on_progress or _noop_progress

    progress(STAGE_PARSE, 0, 1)
    doc = parse(input_path)

    progress(STAGE_PREPROCESS, 0, 1)
    cleaned = clean(doc.body)

    progress(STAGE_CHUNK, 0, 1)
    chunks = chunk(cleaned.cleaned, strategy=chunk_strategy)
    if len(chunks) > config.max_chunks:
        raise AnalysisError("err_too_much_text", n=config.max_text_chars)

    progress(STAGE_RETRIEVE, 0, len(chunks))
    sources_per_chunk = retrieve_sources_for_chunks(
        chunks,
        top_n=config.top_n_sources,
        config=config,
        on_progress=lambda done, total: progress(STAGE_RETRIEVE_PROGRESS, done, total),
    )

    progress(STAGE_SIMILARITY, 0, 1)
    sim_results = compute_similarity(chunks, sources_per_chunk, semantic=not no_semantic, config=config)

    progress(STAGE_CITATION, 0, 1)
    adj = adjust_for_citations(sim_results, cleaned.cleaned, chunks, config=config)

    progress(STAGE_REPORT, 0, 1)
    metrics = compute_metrics(sim_results, adj, config=config)
    title = doc.title or Path(input_path).stem
    report = build_report(title, metrics, sim_results, adj, lang=lang)

    if fmt == "html":
        content = render_html(report)
        ext = ".html"
    else:
        content = render_text(report)
        ext = ".txt"

    progress(STAGE_COMPLETE, 1, 1)
    return PipelineResult(report=report, content=content, output_ext=ext)
