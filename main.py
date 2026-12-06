import argparse
import sys
from pathlib import Path

from core.errors import AnalysisError
from core.pipeline import (
    STAGE_CHUNK, STAGE_CITATION, STAGE_COMPLETE, STAGE_ORDER, STAGE_PARSE,
    STAGE_PREPROCESS, STAGE_REPORT, STAGE_RETRIEVE, STAGE_RETRIEVE_PROGRESS,
    STAGE_SIMILARITY, run_pipeline,
)

_STAGE_LABELS = {
    STAGE_PARSE: "Parsing document",
    STAGE_PREPROCESS: "Preprocessing text",
    STAGE_CHUNK: "Chunking text",
    STAGE_RETRIEVE: "Retrieving candidate sources (API queries)",
    STAGE_SIMILARITY: "Computing similarity scores",
    STAGE_CITATION: "Applying citation awareness",
    STAGE_REPORT: "Scoring and generating report",
}
_TOTAL_STAGES = len(STAGE_ORDER)


def _make_cli_progress():
    seen_retrieve_header = False

    def on_progress(stage: str, current: int, total: int) -> None:
        nonlocal seen_retrieve_header
        if stage == STAGE_RETRIEVE_PROGRESS:
            sys.stdout.write(f"\r      chunk {current}/{total}")
            sys.stdout.flush()
            if current == total:
                print()
            return
        if stage == STAGE_COMPLETE:
            return
        step_num = STAGE_ORDER.index(stage) + 1
        print(f"[{step_num}/{_TOTAL_STAGES}] {_STAGE_LABELS[stage]}...")

    return on_progress


def run(input_path: str, output: str, fmt: str, no_semantic: bool, chunk_strategy: str):
    result = run_pipeline(
        input_path,
        fmt=fmt,
        no_semantic=no_semantic,
        chunk_strategy=chunk_strategy,
        on_progress=_make_cli_progress(),
    )

    out_path = output or (str(Path(input_path).stem) + "_report" + result.output_ext)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result.content)

    if fmt == "text":
        print("\n" + result.content)

    print(f"\nReport saved → {out_path}")


def auto_detect_input() -> str:
    input_dir = Path("input")
    if not input_dir.exists():
        return ""
    files = [f for f in input_dir.iterdir() if f.suffix.lower() in {".pdf", ".docx"}]
    if not files:
        return ""
    if len(files) == 1:
        print(f"Auto-detected: {files[0]}")
        return str(files[0])
    print("Multiple files found in input/:")
    for i, f in enumerate(files, 1):
        print(f"  [{i}] {f.name}")
    while True:
        choice = input("Select file number: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(files):
            return str(files[int(choice) - 1])


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        description="AuthentiCheck — Academic plagiarism risk detector"
    )
    parser.add_argument("input", nargs="?", default="",
                        help="Path to PDF or DOCX file (auto-detects from input/ if omitted)")
    parser.add_argument("-o", "--output", default="", help="Output file path")
    parser.add_argument(
        "--format", choices=["text", "html"], default="text", dest="fmt",
        help="Report output format (default: text)"
    )
    parser.add_argument(
        "--no-semantic", action="store_true",
        help="Skip semantic (SentenceTransformer) similarity — faster but less accurate"
    )
    parser.add_argument(
        "--chunk", choices=["sentences", "paragraphs"], default="sentences",
        dest="chunk_strategy", help="Chunking strategy (default: sentences)"
    )
    args = parser.parse_args()

    input_path = args.input or auto_detect_input()
    if not input_path:
        print("Error: no input file specified and none found in input/", file=sys.stderr)
        sys.exit(1)
    if not Path(input_path).exists():
        print(f"Error: file not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    try:
        run(input_path, args.output, args.fmt, args.no_semantic, args.chunk_strategy)
    except AnalysisError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
