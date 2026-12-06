"""Candidate-source retrieval from Semantic Scholar, arXiv and CrossRef.

Network traffic dominates total runtime, so this module works to issue fewer
requests and to overlap the ones it does issue:

* overlapping sentence chunks share one query per group (config.query_group_size)
  and a document issues at most config.max_queries queries;
* keywords for all queries are extracted in one batch;
* the three APIs are queried in parallel over reused connections;
* each host is rate limited, and a host that keeps failing is skipped for a
  while instead of costing a timeout on every query.
"""
import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import zip_longest
from typing import Callable, List, Optional
from urllib.parse import urlsplit

import requests
from defusedxml import ElementTree as ET

from config import AnalysisConfig, DEFAULT_CONFIG
from preprocessing.language import cjk_keywords, is_cjk_text

log = logging.getLogger(__name__)

_TIMEOUT = (5, 10)                       # connect, read (seconds)
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_MIN_INTERVAL = {                        # seconds between requests to one host
    "api.semanticscholar.org": 0.5,
    "export.arxiv.org": 0.5,
    "api.crossref.org": 0.1,
}
_BREAKER_THRESHOLD = 5                   # consecutive failures that open it
_BREAKER_COOLDOWN = 30.0                 # seconds a failing host is skipped


@dataclass
class SourceResult:
    title: str
    abstract: str
    url: str
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    source_api: str = ""


class _HostGate:
    """Per-host rate limiter plus circuit breaker, shared by all threads."""

    def __init__(self, min_interval: float):
        self._lock = threading.Lock()
        self._min_interval = min_interval
        self._next_slot = 0.0
        self._failures = 0
        self._open_until = 0.0

    def acquire(self) -> bool:
        """Wait for this host's next slot. False if the host is being skipped."""
        with self._lock:
            now = time.monotonic()
            if now < self._open_until:
                return False
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._min_interval
        if slot > now:
            time.sleep(slot - now)
        with self._lock:
            return time.monotonic() >= self._open_until

    def record(self, ok: bool) -> None:
        with self._lock:
            if ok:
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= _BREAKER_THRESHOLD:
                self._open_until = time.monotonic() + _BREAKER_COOLDOWN
                self._failures = 0
                log.warning("a source API keeps failing; skipping it for %.0fs", _BREAKER_COOLDOWN)


_gates = {host: _HostGate(interval) for host, interval in _MIN_INTERVAL.items()}
_local = threading.local()


def _session() -> requests.Session:
    session = getattr(_local, "session", None)
    if session is None:
        session = _local.session = requests.Session()
    return session


@lru_cache(maxsize=1)
def _io_pool() -> ThreadPoolExecutor:
    # Runs single HTTP calls only, so callers waiting on it cannot deadlock.
    return ThreadPoolExecutor(
        max_workers=DEFAULT_CONFIG.retrieval_max_workers * 3, thread_name_prefix="source-api"
    )


def _http_get(url: str, params: dict) -> str:
    """Rate-limited GET returning the body text, with a response size cap."""
    gate = _gates[urlsplit(url).hostname]
    if not gate.acquire():
        raise ConnectionError("source API temporarily skipped")
    ok = False
    try:
        with _session().get(url, params=params, timeout=_TIMEOUT, stream=True) as resp:
            resp.raise_for_status()
            body = bytearray()
            for piece in resp.iter_content(65536):
                body += piece
                if len(body) > _MAX_RESPONSE_BYTES:
                    raise ValueError("source API response too large")
        ok = True
        return body.decode("utf-8", errors="replace")
    finally:
        gate.record(ok)


@lru_cache(maxsize=1)
def _load_keybert_model():
    """KeyBERT sharing the similarity engine's cached SentenceTransformer, so
    the model is held in memory once. None if unavailable (cached too, so a
    missing package is not re-imported for every query)."""
    try:
        from keybert import KeyBERT
        from similarity.engine import _load_semantic_model

        return KeyBERT(model=_load_semantic_model(DEFAULT_CONFIG.semantic_model_name))
    except Exception as e:
        log.warning("KeyBERT unavailable, using simple keyword extraction: %s", e)
        return None


def _fallback_keywords(text: str, top_n: int) -> List[str]:
    seen = set()
    out: List[str] = []
    for w in text.split():
        w = w.lower().strip(".,;:()")
        if len(w) > 5 and w not in seen:
            seen.add(w)
            out.append(w)
            if len(out) >= top_n:
                break
    return out


def _extract_keywords_batch(texts: List[str], top_n: int = 5) -> List[List[str]]:
    """Keywords for many texts. KeyBERT splits on spaces, so Chinese and
    Japanese passages use a character-class heuristic instead."""
    cjk = [is_cjk_text(text) for text in texts]
    latin = iter(_latin_keywords_batch([t for t, c in zip(texts, cjk) if not c], top_n))
    return [cjk_keywords(t, top_n) if c else next(latin) for t, c in zip(texts, cjk)]


def _latin_keywords_batch(texts: List[str], top_n: int) -> List[List[str]]:
    """Keywords for many space-delimited texts with a single model pass."""
    model = _load_keybert_model() if texts else None
    if model is not None:
        try:
            found = model.extract_keywords(list(texts), keyphrase_ngram_range=(1, 2), top_n=top_n)
            if len(texts) == 1 and (not found or isinstance(found[0], tuple)):
                found = [found]  # KeyBERT flattens single-document results
            if len(found) == len(texts):
                return [[kw for kw, _ in doc] for doc in found]
        except Exception as e:
            log.warning("KeyBERT extraction failed, using simple keywords: %s", e)
    return [_fallback_keywords(text, top_n) for text in texts]


def _extract_keywords(text: str, top_n: int = 5) -> List[str]:
    return _extract_keywords_batch([text], top_n)[0]


def _query_semantic_scholar(query: str, limit: int = 5) -> List[SourceResult]:
    url = "https://api.semanticscholar.org/graph/v1/paper/search"
    params = {"query": query, "limit": limit, "fields": "title,abstract,authors,year,externalIds"}
    try:
        data = json.loads(_http_get(url, params)).get("data", [])
        results = []
        for item in data:
            paper_id = item.get("paperId", "")
            doi = (item.get("externalIds") or {}).get("DOI", "")
            paper_url = f"https://www.semanticscholar.org/paper/{paper_id}" if paper_id else ""
            if doi:
                paper_url = f"https://doi.org/{doi}"
            results.append(SourceResult(
                title=item.get("title") or "",
                abstract=item.get("abstract") or "",
                url=paper_url,
                authors=[a.get("name", "") for a in item.get("authors") or []],
                year=item.get("year"),
                source_api="SemanticScholar",
            ))
        return results
    except Exception as e:
        log.debug("Semantic Scholar query failed: %s", e)
        return []


def _query_arxiv(query: str, limit: int = 5) -> List[SourceResult]:
    url = "https://export.arxiv.org/api/query"
    params = {"search_query": f"all:{query}", "max_results": limit}
    try:
        root = ET.fromstring(_http_get(url, params).encode("utf-8"))
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        return [
            SourceResult(
                title=entry.findtext("atom:title", default="", namespaces=ns).strip(),
                abstract=entry.findtext("atom:summary", default="", namespaces=ns).strip(),
                url=entry.findtext("atom:id", default="", namespaces=ns).strip(),
                source_api="arXiv",
            )
            for entry in root.findall("atom:entry", ns)
        ]
    except Exception as e:
        log.debug("arXiv query failed: %s", e)
        return []


def _query_crossref(query: str, limit: int = 5) -> List[SourceResult]:
    url = "https://api.crossref.org/works"
    params = {"query": query, "rows": limit, "select": "title,abstract,author,published,DOI,URL"}
    try:
        items = json.loads(_http_get(url, params)).get("message", {}).get("items", [])
        results = []
        for item in items:
            titles = item.get("title") or [""]
            doi = item.get("DOI", "")
            authors = [
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in item.get("author") or []
            ]
            pub = (item.get("published") or {}).get("date-parts", [[None]])[0]
            results.append(SourceResult(
                title=titles[0],
                abstract=_strip_jats(item.get("abstract") or ""),
                url=f"https://doi.org/{doi}" if doi else item.get("URL", ""),
                authors=authors,
                year=pub[0] if pub else None,
                source_api="CrossRef",
            ))
        return results
    except Exception as e:
        log.debug("CrossRef query failed: %s", e)
        return []


# "[^<>]" rather than "[^>]": the latter is quadratic on many unmatched "<".
_TAG = re.compile(r"<[^<>]+>")


def _strip_jats(text: str) -> str:
    return _TAG.sub("", text).strip()


def retrieve_sources(chunk_text: str, top_n: int = 5, keywords: Optional[List[str]] = None) -> List[SourceResult]:
    if keywords is None:
        keywords = _extract_keywords(chunk_text, top_n=5)
    # short passages may yield no keywords; search for the passage itself then
    query = " ".join(keywords) or chunk_text.strip()[:200]
    if not query:
        return []

    apis = (_query_semantic_scholar, _query_arxiv, _query_crossref)
    futures = [_io_pool().submit(api, query, top_n) for api in apis]
    per_api = [f.result() for f in futures]

    # Interleave so top_n is not filled by whichever API happens to be first.
    seen_titles = set()
    deduped: List[SourceResult] = []
    for rank in zip_longest(*per_api):
        for r in rank:
            if r is None:
                continue
            key = r.title.lower().strip()
            if key and key not in seen_titles:
                seen_titles.add(key)
                deduped.append(r)

    return deduped[:top_n]


def _plan_groups(chunks: List[object], config: AnalysisConfig) -> List[range]:
    """Split chunk positions into consecutive groups that share one query."""
    n = len(chunks)
    overlapping = n > 1 and getattr(chunks[1], "char_start", 0) < getattr(chunks[0], "char_end", 0)
    size = max(1, config.query_group_size) if overlapping else 1
    if config.max_queries > 0:
        size = max(size, math.ceil(n / config.max_queries))
    return [range(i, min(i + size, n)) for i in range(0, n, size)]


def retrieve_sources_for_chunks(
    chunks: List[object],
    top_n: int = None,
    max_workers: int = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    config: AnalysisConfig = DEFAULT_CONFIG,
) -> List[List[SourceResult]]:
    """Retrieve candidate sources for every chunk.

    One query is issued per group of neighbouring chunks (built from the
    group's middle chunk) and its sources are shared by the group. Results
    follow input order; on_progress(done_chunks, total_chunks) fires as each
    group finishes.
    """
    n = top_n if top_n is not None else config.top_n_sources
    workers = max_workers if max_workers is not None else config.retrieval_max_workers

    if not chunks:
        return []

    groups = _plan_groups(chunks, config)
    anchors = [chunks[g[len(g) // 2]].text for g in groups]
    keywords = _extract_keywords_batch(anchors)

    results: List[List[SourceResult]] = [[] for _ in chunks]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_group = {
            executor.submit(retrieve_sources, anchor, n, kw): group
            for group, anchor, kw in zip(groups, anchors, keywords)
        }
        done = 0
        for future in as_completed(future_to_group):
            group = future_to_group[future]
            sources = future.result()
            for i in group:
                results[i] = sources
            done += len(group)
            if on_progress:
                on_progress(done, len(chunks))

    return results
