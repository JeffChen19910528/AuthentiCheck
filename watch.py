"""
Hot-folder watcher for AuthentiCheck.

Usage:
    python watch.py

Drop any PDF or DOCX into the  input/  folder.
Reports are saved to  output/  and the original file moves to  processed/
"""

import logging
import queue
import shutil
import sys
import time
from pathlib import Path

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

from core.pipeline import STAGE_COMPLETE, STAGE_ORDER, STAGE_RETRIEVE_PROGRESS, run_pipeline
from i18n.translations import t

INPUT_DIR = Path("input")
OUTPUT_DIR = Path("output")
PROCESSED_DIR = Path("processed")
SUPPORTED = {".pdf", ".docx"}
LANG = "zh-TW"

log = logging.getLogger("authenticheck.watch")


def _setup_dirs():
    for d in (INPUT_DIR, OUTPUT_DIR, PROCESSED_DIR):
        d.mkdir(exist_ok=True)


def _unused_path(path: Path) -> Path:
    """path, or path with a numeric suffix, so nothing is ever overwritten."""
    candidate, n = path, 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def _is_candidate(path: Path) -> bool:
    # symlinks are skipped so a link cannot pull in a file from elsewhere
    return path.suffix.lower() in SUPPORTED and path.is_file() and not path.is_symlink()


def _wait_until_stable(path: Path, interval: float = 1.0, timeout: float = 120.0) -> bool:
    """Wait until the file stops growing (a copy into the folder has finished)."""
    deadline = time.monotonic() + timeout
    last = -1
    while time.monotonic() < deadline:
        try:
            size = path.stat().st_size
        except OSError:
            return False
        if size > 0 and size == last:
            return True
        last = size
        time.sleep(interval)
    return False


def _progress(stage: str, current: int, total: int) -> None:
    if stage == STAGE_RETRIEVE_PROGRESS:
        sys.stdout.write(f"\r        chunk {current}/{total}")
        sys.stdout.flush()
        if current == total:
            print()
    elif stage != STAGE_COMPLETE:
        print(f"  [{STAGE_ORDER.index(stage) + 1}/{len(STAGE_ORDER)}] {t(LANG, stage)}...")


def analyze(file_path: Path):
    print(f"\n{'='*60}")
    print(f"  新檔案偵測到：{file_path.name}")
    print(f"{'='*60}")

    try:
        result = run_pipeline(str(file_path), fmt="html", lang=LANG, on_progress=_progress)

        out_path = _unused_path(OUTPUT_DIR / f"{file_path.stem}_report.html")
        out_path.write_text(result.content, encoding="utf-8")

        dest = _unused_path(PROCESSED_DIR / file_path.name)
        shutil.move(str(file_path), str(dest))

        report = result.report
        risk_icon = {"Low": "🟢", "Medium": "🟡", "High": "🔴"}.get(report.risk_level, "")
        print("\n  完成！")
        print(f"  風險等級  : {risk_icon} {report.risk_level}")
        print(f"  整體相似度: {report.overall_similarity_pct:.1f}%")
        print(f"  報告位置  : {out_path}")
        print(f"  原始檔案  : 已移至 {dest}")

    except Exception as e:
        print(f"\n  [錯誤] 分析失敗：{e}")
        log.exception("analysis of %s failed", file_path.name)


class _Handler(FileSystemEventHandler):
    """Only enqueues: analysing inside the callback would block the observer."""

    def __init__(self, pending: "queue.Queue[Path]"):
        super().__init__()
        self._pending = pending

    def on_created(self, event):
        if not event.is_directory:
            self._pending.put(Path(event.src_path))

    def on_moved(self, event):
        # also handle files moved/copied into the folder
        if not event.is_directory:
            self._pending.put(Path(event.dest_path))


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO)
    _setup_dirs()
    print("AuthentiCheck — 熱資料夾監控模式")
    print(f"  監控資料夾 : {INPUT_DIR.resolve()}")
    print(f"  報告輸出   : {OUTPUT_DIR.resolve()}")
    print(f"  已處理檔案 : {PROCESSED_DIR.resolve()}")
    print("\n將 PDF 或 DOCX 檔案丟入 input/ 資料夾，程式將自動分析。")
    print("按 Ctrl+C 停止。\n")

    pending: "queue.Queue[Path]" = queue.Queue()
    observer = Observer()
    observer.schedule(_Handler(pending), str(INPUT_DIR), recursive=False)
    observer.start()

    # process any files already in input/ on startup
    for f in INPUT_DIR.iterdir():
        pending.put(f)

    try:
        while True:
            try:
                path = pending.get(timeout=1)
            except queue.Empty:
                continue
            # duplicate events are harmless: the file is gone once processed
            if _is_candidate(path) and _wait_until_stable(path):
                analyze(path)
    except KeyboardInterrupt:
        observer.stop()
        print("\n監控已停止。")
    observer.join()


if __name__ == "__main__":
    main()
