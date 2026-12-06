"""Lexical, n-gram and semantic similarity between chunks and their sources.

Only the (chunk, candidate source) pairs that are needed are scored. Building
a full text-by-text cosine matrix would cost O(pairs²) time and memory (about
4 GB for a 1000-chunk document); this is linear in the number of pairs, and
each distinct text is tokenised into n-grams and embedded only once.
"""
import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Sequence

from config import AnalysisConfig, DEFAULT_CONFIG
from preprocessing.language import cjk_bigrams, fold_compatibility, has_cjk, is_cjk_text, strip_cjk, tokens


@dataclass
class SimilarityResult:
    chunk_text: str
    source_title: str
    source_url: str
    source_abstract: str
    lexical_score: float     # TF-IDF cosine similarity
    ngram_score: float       # n-gram overlap
    semantic_score: float    # sentence-transformer cosine
    combined_score: float
    chunk_index: int


def _get_ngrams(text: str, n: int) -> set:
    """n-grams over words; each CJK character counts as a word."""
    words = tokens(text)
    return set(zip(*[words[i:] for i in range(n)])) if len(words) >= n else set()


def _overlap(grams_a: set, grams_b: set) -> float:
    if not grams_a or not grams_b:
        return 0.0
    return len(grams_a & grams_b) / max(len(grams_a), len(grams_b))


def _ngram_overlap(a: str, b: str, n: int = 3) -> float:
    return _overlap(_get_ngrams(a, n), _get_ngrams(b, n))


def _tfidf_pair_cosine(texts_a: Sequence[str], texts_b: Sequence[str]) -> List[float]:
    """TF-IDF cosine of texts_a[i] with texts_b[i]."""
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer

    corpus = [text for pair in zip(texts_a, texts_b) for text in pair]
    words = TfidfVectorizer(stop_words="english").build_analyzer()

    def analyze(text: str) -> List[str]:
        if not has_cjk(text):
            return words(text)
        text = fold_compatibility(text)
        return words(strip_cjk(text)) + cjk_bigrams(text)

    try:
        matrix = TfidfVectorizer(analyzer=analyze).fit_transform(corpus)
    except ValueError:  # nothing but stop words / punctuation
        return [0.0] * len(texts_a)
    # rows are L2-normalised, so a row-wise dot product is the cosine
    dots = matrix[0::2].multiply(matrix[1::2]).sum(axis=1)
    return np.minimum(np.asarray(dots).ravel(), 1.0).tolist()


_model_lock = threading.Lock()


@lru_cache(maxsize=2)
def _cached_semantic_model(model_name: str):
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(model_name)
    if model_name == DEFAULT_CONFIG.multilingual_model_name:
        # its default of 128 tokens would cut off a three-sentence CJK chunk
        model.max_seq_length = 256
    return model


def _load_semantic_model(model_name: str):
    """Cached model load; the lock stops concurrent jobs loading it twice."""
    with _model_lock:
        return _cached_semantic_model(model_name)


def _semantic_pair_cosine(
    texts_a: Sequence[str], texts_b: Sequence[str], model_name: str = DEFAULT_CONFIG.semantic_model_name
) -> List[float]:
    """Embedding cosine of texts_a[i] with texts_b[i]."""
    import numpy as np

    index: Dict[str, int] = {}
    rows_a = [index.setdefault(text, len(index)) for text in texts_a]
    rows_b = [index.setdefault(text, len(index)) for text in texts_b]
    model = _load_semantic_model(model_name)
    emb = np.asarray(model.encode(list(index), convert_to_numpy=True, batch_size=64), dtype=np.float32)
    emb = emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-12)
    dots = np.einsum("ij,ij->i", emb[rows_a], emb[rows_b])
    return np.clip(dots, -1.0, 1.0).tolist()


def semantic_model_for(texts: Sequence[str], config: AnalysisConfig = DEFAULT_CONFIG) -> str:
    """The default model only understands English; Chinese and Japanese
    documents need the multilingual one."""
    return config.multilingual_model_name if is_cjk_text(" ".join(texts)) else config.semantic_model_name


def compute_similarity(
    chunks: List[object],
    sources_per_chunk: List[List[object]],
    semantic: bool = True,
    config: AnalysisConfig = DEFAULT_CONFIG,
) -> List[SimilarityResult]:
    pairs = []
    for ci, (chunk, sources) in enumerate(zip(chunks, sources_per_chunk)):
        for source in sources:
            candidate = source.abstract or source.title
            if candidate.strip():
                pairs.append((ci, chunk, source, candidate))

    if not pairs:
        return []

    chunk_texts = [p[1].text for p in pairs]
    candidates = [p[3] for p in pairs]

    lexical = _tfidf_pair_cosine(chunk_texts, candidates)
    if semantic:
        model_name = semantic_model_for([c.text for c in chunks], config)
        semantic_scores = _semantic_pair_cosine(chunk_texts, candidates, model_name)
    else:
        semantic_scores = [0.0] * len(pairs)

    grams = {text: _get_ngrams(text, config.ngram_size) for text in set(chunk_texts).union(candidates)}

    results: List[SimilarityResult] = []
    for (ci, chunk, source, candidate), lex, sem in zip(pairs, lexical, semantic_scores):
        ngram = _overlap(grams[chunk.text], grams[candidate])
        combined = (
            config.weight_lexical * lex
            + config.weight_ngram * ngram
            + config.weight_semantic * sem
        )
        results.append(SimilarityResult(
            chunk_text=chunk.text,
            source_title=source.title,
            source_url=source.url,
            source_abstract=source.abstract,
            lexical_score=round(lex, 4),
            ngram_score=round(ngram, 4),
            semantic_score=round(float(sem), 4),
            combined_score=round(float(combined), 4),
            chunk_index=ci,
        ))

    results.sort(key=lambda r: r.combined_score, reverse=True)
    return results
