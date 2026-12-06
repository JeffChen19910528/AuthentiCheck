"""Regression tests for the security hardening and the scaling fixes."""
import io
import time
import zipfile

import pytest

from chunking.chunker import chunk
from citation.citation_checker import adjust_for_citations
from config import AnalysisConfig
from core.errors import AnalysisError
from core.job_store import JobStore
from ingestion.document_parser import _split_references, validate_file
from preprocessing.text_cleaner import normalize
from report.generator import build_report, render_html
from retrieval import source_retriever
from retrieval.source_retriever import SourceResult, retrieve_sources_for_chunks
from scoring.scorer import compute_metrics
from similarity.engine import SimilarityResult, compute_similarity


def _result(title="T", url="https://x.org", score=0.8, idx=0):
    return SimilarityResult("<b>text</b> & more", title, url, "abs", score, score, 0.1, score, idx)


def _html(result, title="Doc"):
    adj = adjust_for_citations([result], "text", chunk("text"))
    return render_html(build_report(title, compute_metrics([result], adj), [result], adj))


def test_report_escapes_untrusted_text():
    html = _html(_result(title="<script>alert(1)</script>"), title="<img src=x onerror=alert(1)>")
    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;b&gt;text&lt;/b&gt; &amp; more" in html


@pytest.mark.parametrize("url", ["javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x", "//evil"])
def test_report_drops_non_http_links(url):
    assert "<a href" not in _html(_result(url=url))


def test_report_url_cannot_break_out_of_attribute():
    html = _html(_result(url='http://x.org/" onmouseover="alert(1)'))
    assert 'onmouseover="alert' not in html


def test_reference_split_is_not_quadratic():
    start = time.perf_counter()
    _split_references("body" + "\n" * 200_000 + "x")
    assert time.perf_counter() - start < 2


def test_fake_pdf_rejected(tmp_path):
    path = tmp_path / "x.pdf"
    path.write_bytes(b"not a pdf")
    with pytest.raises(AnalysisError):
        validate_file(str(path))


def test_docx_zip_bomb_rejected(tmp_path):
    path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w/>")
        with zf.open("word/media/big.bin", "w") as out:
            for _ in range(110):
                out.write(b"\0" * 1024 * 1024)
    with pytest.raises(AnalysisError) as err:
        validate_file(str(path))
    assert err.value.key == "err_file_too_complex"


def test_normalize_keeps_paragraph_breaks():
    text = normalize("First paragraph " * 5 + "\n \n\n" + "Second paragraph " * 5)
    assert len(chunk(text, strategy="paragraphs")) == 2


def test_long_paragraph_is_split_and_traceable():
    text = "A sentence of moderate length goes here. " * 300
    pieces = chunk(text, strategy="paragraphs")
    assert len(pieces) > 1
    assert all(len(c.text) <= 2100 and text[c.char_start:c.char_end] == c.text for c in pieces)


def test_citation_penalty_survives_other_low_scoring_sources():
    """A second, dissimilar source for the same chunk must not cancel the
    modifier earned by the similar one."""
    results = [_result(score=0.8), _result(title="U", score=0.1)]
    adj = adjust_for_citations(results, "uncited text", chunk("uncited text"))
    metrics = compute_metrics(results, adj)
    assert metrics.overall_similarity_pct == pytest.approx((0.95 + 0.1) / 2 * 100, abs=0.1)
    assert metrics.uncited_similarity_ratio == 1.0


def test_similarity_scales_linearly():
    chunks = chunk(" ".join(f"Sentence number {i} talks about topic {i % 50}." for i in range(1500)))
    sources = [SourceResult(f"P{i}", f"A paper about topic {i} and sentences.", "https://x") for i in range(5)]
    start = time.perf_counter()
    results = compute_similarity(chunks, [sources] * len(chunks), semantic=False)
    assert len(results) == len(chunks) * 5
    assert time.perf_counter() - start < 10


def test_queries_are_shared_and_capped(monkeypatch):
    calls = []
    monkeypatch.setattr(source_retriever, "_extract_keywords_batch", lambda texts: [["k"]] * len(texts))
    monkeypatch.setattr(
        source_retriever, "retrieve_sources",
        lambda text, n, kw: calls.append(text) or [SourceResult(text, "a", "u")],
    )
    chunks = chunk(" ".join(f"This is sentence number {i}." for i in range(302)))
    progress = []
    results = retrieve_sources_for_chunks(
        chunks, config=AnalysisConfig(max_queries=20), on_progress=lambda d, t: progress.append((d, t))
    )
    assert len(calls) == 20
    assert len(results) == 300 and all(results)
    assert progress[-1] == (300, 300)


def test_failing_host_is_skipped():
    gate = source_retriever._HostGate(0)
    for _ in range(source_retriever._BREAKER_THRESHOLD):
        assert gate.acquire()
        gate.record(False)
    assert not gate.acquire()


def test_job_store_is_bounded_and_deletes_reports(tmp_path):
    report = tmp_path / "r.html"
    report.write_text("x")
    store = JobStore(max_jobs=2)
    store.create("a", {"status": "running"})
    store.update("a", status="done", report_path=str(report))
    store.create("b", {"status": "running"})
    store.create("c", {"status": "running"})
    assert store.get("a") is None and len(store) == 2
    assert not report.exists()


# --- web layer ---

@pytest.fixture
def web(monkeypatch, tmp_path):
    import app as web_app
    monkeypatch.setattr(web_app, "UPLOAD_FOLDER", tmp_path)
    monkeypatch.setattr(web_app, "REPORT_FOLDER", tmp_path)
    monkeypatch.setattr(web_app.job_queue, "submit", lambda *a: web_app.job_queue.release())
    return web_app, web_app.app.test_client()


def _upload(client, **kwargs):
    return client.post("/analyze", data={"document": (io.BytesIO(b"%PDF-1.4"), "a.pdf")}, **kwargs)


def test_upload_accepted_with_unguessable_id(web):
    response = _upload(web[1], headers={"Origin": "http://localhost"})
    assert response.status_code == 200
    assert len(response.get_json()["job_id"]) >= 20


@pytest.mark.parametrize("headers", [
    {"Origin": "http://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
])
def test_cross_site_post_refused(web, headers):
    assert _upload(web[1], headers=headers).status_code == 403


def test_unknown_host_refused(web):
    assert web[1].get("/", headers={"Host": "evil.example"}).status_code == 400


def test_oversized_upload_refused(web):
    data = {"document": (io.BytesIO(b"0" * (21 * 1024 * 1024)), "a.pdf")}
    assert web[1].post("/analyze", data=data).status_code == 413


def test_full_queue_returns_429(web, monkeypatch):
    monkeypatch.setattr(web[0].job_queue, "reserve", lambda: False)
    assert _upload(web[1]).status_code == 429


def test_security_headers_and_script_nonce(web):
    response = web[1].get("/")
    policy = response.headers["Content-Security-Policy"]
    nonce = policy.split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in response.get_data(as_text=True)
    assert response.headers["X-Frame-Options"] == "DENY"


def test_progress_hides_internal_fields(web):
    web_app, client = web
    web_app.jobs.create("known", {"status": "done", "progress": 100, "step": "ok", "report_path": "C:/secret"})
    assert "secret" not in client.get("/progress/known").get_data(as_text=True)


def test_internal_errors_are_not_exposed(web, monkeypatch, tmp_path):
    web_app = web[0]
    def boom(*a, **k):
        raise RuntimeError("C:/secret/path")
    monkeypatch.setattr(web_app, "run_pipeline", boom)
    web_app.jobs.create("j", {"status": "queued"})
    web_app.run_analysis("j", tmp_path / "gone.pdf", "html", True, "sentences", "en")
    assert web_app.jobs.get("j")["status"] == "error"
    assert "secret" not in web_app.jobs.get("j")["step"]
