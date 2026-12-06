import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, g, jsonify, render_template, request

from config import DEFAULT_CONFIG
from core.errors import AnalysisError
from core.job_queue import JobQueue
from core.job_store import JobStore
from core.net import DEFAULT_PORT, pick_port
from core.pipeline import STAGE_RETRIEVE_PROGRESS, run_pipeline
from i18n.translations import t, SUPPORTED_LANGS

log = logging.getLogger("authenticheck")

HOST = "127.0.0.1"
SERVER_THREADS = 32
# Every open progress stream occupies a server thread; keep some free for
# uploads and pages. Streams beyond the cap get one snapshot and reconnect.
MAX_PROGRESS_STREAMS = SERVER_THREADS - 8
_HEARTBEAT_SECONDS = 10
_STREAM_MAX_SECONDS = 15 * 60

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = DEFAULT_CONFIG.max_upload_mb * 1024 * 1024
# Rejecting unknown Host headers blocks DNS-rebinding attacks on the local server.
app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1"] + [
    h.strip() for h in os.environ.get("AUTHENTICHECK_ALLOWED_HOSTS", "").split(",") if h.strip()
]

UPLOAD_FOLDER = Path("uploads").resolve()
REPORT_FOLDER = Path("reports").resolve()
UPLOAD_FOLDER.mkdir(exist_ok=True)
REPORT_FOLDER.mkdir(exist_ok=True)
ALLOWED_EXTENSIONS = {".pdf", ".docx"}
_FORMATS = {"html", "text"}
_STRATEGIES = {"sentences", "paragraphs"}

jobs = JobStore(DEFAULT_CONFIG.job_ttl_seconds, DEFAULT_CONFIG.max_stored_jobs)
job_queue = JobQueue(DEFAULT_CONFIG.job_workers, DEFAULT_CONFIG.job_queue_size)
_stream_slots = threading.BoundedSemaphore(MAX_PROGRESS_STREAMS)

# Percentage bands allotted to each pipeline stage in the SSE progress feed.
# Retrieval gets the largest, variable-width band since it dominates runtime.
_STAGE_PCT = {
    "step_parse": 5,
    "step_pre": 15,
    "step_chunk": 22,
    "step_sim": 78,
    "step_cite": 88,
    "step_report": 95,
    "step_complete": 100,
}


def _purge_orphaned_uploads(max_age: float = 3600) -> None:
    """Uploads are deleted after analysis; remove any left by a killed process."""
    for path in UPLOAD_FOLDER.iterdir():
        try:
            if path.suffix.lower() in ALLOWED_EXTENSIONS and time.time() - path.stat().st_mtime > max_age:
                path.unlink()
        except OSError:
            log.warning("could not remove stale upload %s", path.name)


_purge_orphaned_uploads()


def _allowed(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


def _request_lang() -> str:
    lang = request.args.get("lang", "en")
    return lang if lang in SUPPORTED_LANGS else "en"


def _error(lang: str, key: str, status: int, **params):
    return jsonify({"error": t(lang, key, **params)}), status


@app.before_request
def _block_cross_site_posts():
    """There is no login to protect with a token, so refuse state-changing
    requests that a browser marks as coming from another site (CSRF)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    origin = request.headers.get("Origin")
    foreign_origin = origin is not None and urlsplit(origin).netloc != request.host
    if foreign_origin or request.headers.get("Sec-Fetch-Site") == "cross-site":
        return _error(_request_lang(), "err_forbidden", 403)
    return None


@app.after_request
def _security_headers(response):
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'",
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.errorhandler(413)
def _too_large(_e):
    return _error(_request_lang(), "err_too_large", 413, n=DEFAULT_CONFIG.max_upload_mb)


def _make_web_progress(job_id: str, lang: str):
    def on_progress(stage: str, current: int, total: int) -> None:
        if stage == STAGE_RETRIEVE_PROGRESS:
            pct = 25 + int(50 * current / max(total, 1))
            jobs.update(job_id, progress=pct, step=t(lang, stage, i=current, n=total))
            return
        pct = _STAGE_PCT.get(stage)
        if pct is not None:
            jobs.update(job_id, progress=pct, step=t(lang, stage))

    return on_progress


def run_analysis(job_id, upload_path, fmt, no_semantic, chunk_strategy, lang):
    try:
        jobs.update(job_id, status="running")
        result = run_pipeline(
            str(upload_path),
            fmt=fmt,
            no_semantic=no_semantic,
            chunk_strategy=chunk_strategy,
            lang=lang,
            on_progress=_make_web_progress(job_id, lang),
        )

        report_path = REPORT_FOLDER / f"{job_id}_report{result.output_ext}"
        report_path.write_text(result.content, encoding="utf-8")

        jobs.update(
            job_id,
            status="done",
            progress=100,
            step=t(lang, "step_complete"),
            fmt=fmt,
            report_path=str(report_path),
        )

    except AnalysisError as e:
        jobs.update(job_id, status="error", step=e.message(lang), progress=0)
    except Exception:
        # details (paths, library internals) go to the log, not to the browser
        log.exception("analysis job failed")
        jobs.update(job_id, status="error", step=t(lang, "err_analysis_failed"), progress=0)
    finally:
        Path(upload_path).unlink(missing_ok=True)


@app.route("/", methods=["GET"])
def index():
    nonce = g.csp_nonce = secrets.token_urlsafe(16)
    response = app.make_response(
        render_template("index.html", csp_nonce=nonce, max_upload_mb=DEFAULT_CONFIG.max_upload_mb)
    )
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


@app.route("/analyze", methods=["POST"])
def analyze():
    lang = request.form.get("lang", "en")
    if lang not in SUPPORTED_LANGS:
        lang = "en"

    file = request.files.get("document")
    if not file or not file.filename:
        return _error(lang, "err_no_file", 400)
    if not _allowed(file.filename):
        return _error(lang, "err_bad_format", 400)

    fmt = request.form.get("format", "html")
    if fmt not in _FORMATS:
        fmt = "html"
    chunk_strategy = request.form.get("chunk_strategy", "sentences")
    if chunk_strategy not in _STRATEGIES:
        chunk_strategy = "sentences"
    no_semantic = "no_semantic" in request.form

    if not job_queue.reserve():
        return _error(lang, "err_busy", 429)

    # unguessable: the id is the only thing protecting a report
    job_id = secrets.token_urlsafe(16)
    upload_path = UPLOAD_FOLDER / f"{job_id}{Path(file.filename).suffix.lower()}"
    try:
        file.save(str(upload_path))
        jobs.create(job_id, {"status": "queued", "progress": 0, "step": t(lang, "step_starting")})
        job_queue.submit(run_analysis, job_id, upload_path, fmt, no_semantic, chunk_strategy, lang)
    except Exception:
        job_queue.release()
        upload_path.unlink(missing_ok=True)
        raise

    return jsonify({"job_id": job_id})


def _event(job: dict) -> str:
    # explicit allow-list: internal fields such as file paths stay server-side
    public = {k: job[k] for k in ("status", "progress", "step") if k in job}
    return f"data: {json.dumps(public)}\n\n"


@app.route("/progress/<job_id>")
def progress(job_id):
    lang = _request_lang()

    def stream():
        job = jobs.get(job_id)
        if job is None:
            yield _event({"status": "error", "step": t(lang, "err_job_not_found")})
            return
        if not _stream_slots.acquire(blocking=False):
            yield "retry: 3000\n" + _event(job)
            return
        try:
            deadline = time.monotonic() + _STREAM_MAX_SECONDS
            yield "retry: 1000\n" + _event(job)
            while job["status"] not in ("done", "error") and time.monotonic() < deadline:
                latest = jobs.wait_for_change(job_id, job["version"], _HEARTBEAT_SECONDS)
                if latest is None:
                    yield _event({"status": "error", "step": t(lang, "err_job_not_found")})
                    return
                if latest["version"] == job["version"]:
                    yield ": keep-alive\n\n"  # also detects disconnected clients
                else:
                    yield _event(latest)
                job = latest
        finally:
            _stream_slots.release()

    return Response(
        stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/result/<job_id>")
def result(job_id):
    job = jobs.get(job_id)
    if not job or job["status"] != "done":
        return "Result not ready.", 404
    try:
        content = Path(job["report_path"]).read_bytes()
    except OSError:
        return "Result no longer available.", 404
    if job["fmt"] == "html":
        return Response(content, content_type="text/html; charset=utf-8")
    return Response(
        content,
        content_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="report_{job_id[:8]}.txt"'},
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    preferred = int(os.environ.get("AUTHENTICHECK_PORT", DEFAULT_PORT))
    port = pick_port(HOST, preferred)
    if port != preferred:
        log.warning("port %d is unavailable, using %d", preferred, port)
    print(f"AuthentiCheck running on http://{HOST}:{port}", flush=True)

    # A production WSGI server; the Werkzeug dev server and its debugger (which
    # executes arbitrary code) are deliberately not used.
    from waitress import serve
    serve(
        app,
        host=HOST,
        port=port,
        threads=SERVER_THREADS,
        ident="AuthentiCheck",
        max_request_body_size=(DEFAULT_CONFIG.max_upload_mb + 5) * 1024 * 1024,
    )


if __name__ == "__main__":
    main()
