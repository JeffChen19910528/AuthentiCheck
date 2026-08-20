import os
import uuid
import json
import time
import threading
from pathlib import Path
from flask import Flask, request, render_template, send_file, Response, jsonify

from core.job_store import JobStore
from core.pipeline import STAGE_RETRIEVE_PROGRESS, run_pipeline
from i18n.translations import t, SUPPORTED_LANGS

app = Flask(__name__)
app.secret_key = os.urandom(24)

UPLOAD_FOLDER = Path("uploads")
REPORT_FOLDER = Path("reports")
UPLOAD_FOLDER.mkdir(exist_ok=True)
REPORT_FOLDER.mkdir(exist_ok=True)
ALLOWED_EXTENSIONS = {".pdf", ".docx"}

jobs = JobStore()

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


def _allowed(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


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


def run_analysis(job_id, upload_path, filename, fmt, no_semantic, chunk_strategy, lang):
    try:
        result = run_pipeline(
            str(upload_path),
            fmt=fmt,
            no_semantic=no_semantic,
            chunk_strategy=chunk_strategy,
            lang=lang,
            on_progress=_make_web_progress(job_id, lang),
        )

        ext = result.output_ext
        report_path = REPORT_FOLDER / f"{job_id}_report{ext}"
        report_path.write_text(result.content, encoding="utf-8")

        jobs.update(
            job_id,
            status="done",
            progress=100,
            step=t(lang, "step_complete"),
            fmt=fmt,
            report_path=str(report_path),
            html_content=result.content if fmt == "html" else None,
        )

    except Exception as e:
        jobs.update(job_id, status="error", step=f"Error: {e}", progress=0)
    finally:
        if Path(upload_path).exists():
            Path(upload_path).unlink()


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    lang = request.form.get("lang", "en")
    if lang not in SUPPORTED_LANGS:
        lang = "en"

    file = request.files.get("document")
    if not file or not file.filename:
        return jsonify({"error": t(lang, "err_no_file")}), 400
    if not _allowed(file.filename):
        return jsonify({"error": t(lang, "err_bad_format")}), 400

    job_id = str(uuid.uuid4())[:8]
    suffix = Path(file.filename).suffix.lower()
    upload_path = UPLOAD_FOLDER / f"{job_id}{suffix}"
    file.save(str(upload_path))

    fmt = request.form.get("format", "html")
    no_semantic = "no_semantic" in request.form
    chunk_strategy = request.form.get("chunk_strategy", "sentences")

    jobs.create(job_id, {"status": "running", "progress": 0, "step": t(lang, "step_starting")})
    threading.Thread(
        target=run_analysis,
        args=(job_id, upload_path, file.filename, fmt, no_semantic, chunk_strategy, lang),
        daemon=True,
    ).start()

    return jsonify({"job_id": job_id})


@app.route("/progress/<job_id>")
def progress(job_id):
    def stream():
        while True:
            job = jobs.get(job_id)
            if not job:
                yield f"data: {json.dumps({'status': 'error', 'step': 'Job not found'})}\n\n"
                break
            yield f"data: {json.dumps(job)}\n\n"
            if job["status"] in ("done", "error"):
                break
            time.sleep(0.4)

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
    if job.get("html_content"):
        return job["html_content"], 200, {"Content-Type": "text/html; charset=utf-8"}
    return send_file(
        job["report_path"], mimetype="text/plain", as_attachment=True,
        download_name=f"report_{job_id}.txt",
    )


if __name__ == "__main__":
    debug = os.environ.get("FLASK_ENV") != "production"
    app.run(debug=debug, use_reloader=False, port=5000)
