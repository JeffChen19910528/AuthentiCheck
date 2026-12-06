import re
import zipfile
from pathlib import Path
from dataclasses import dataclass

from config import DEFAULT_CONFIG
from core.errors import AnalysisError
from preprocessing.language import fold_compatibility, visual_length


@dataclass
class ParsedDocument:
    title: str = ""
    abstract: str = ""
    body: str = ""
    references: str = ""
    full_text: str = ""
    source_path: str = ""


# Horizontal whitespace only around the heading: a "\s*" that can cross
# newlines backtracks quadratically on long runs of blank lines (ReDoS).
_REF_HEADERS = re.compile(
    r"^[^\S\n]*"
    r"(?:[0-9一二三四五六七八九十壹貳參肆伍陸柒捌玖拾]{1,3}[、.．][^\S\n]*)?"  # section number
    r"(references|bibliography|works cited|reference list"
    r"|(?:參[^\S\n]*考|参[^\S\n]*考|引[^\S\n]*用)[^\S\n]*(?:文[^\S\n]*[獻献]|書[^\S\n]*目|资料|資料))"
    r"[^\S\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


_ABSTRACT_SEARCH_CHARS = 50_000


def _check_text_size(total_chars: int) -> None:
    if total_chars > DEFAULT_CONFIG.max_text_chars:
        raise AnalysisError("err_too_much_text", n=DEFAULT_CONFIG.max_text_chars)


def validate_file(path: str) -> None:
    """Reject files whose content does not match their extension, or whose
    DOCX container would expand to an unreasonable size (zip bomb)."""
    if Path(path).suffix.lower() == ".pdf":
        with open(path, "rb") as f:
            if b"%PDF-" not in f.read(1024):
                raise AnalysisError("err_invalid_file")
        return
    try:
        with zipfile.ZipFile(path) as zf:
            entries = zf.infolist()
    except (zipfile.BadZipFile, OSError):
        raise AnalysisError("err_invalid_file") from None
    if "word/document.xml" not in {e.filename for e in entries}:
        raise AnalysisError("err_invalid_file")
    # zipfile never inflates past the declared file_size, so the declared
    # totals are a safe upper bound on what python-docx can load.
    limit = DEFAULT_CONFIG.max_docx_uncompressed_mb * 1024 * 1024
    if len(entries) > DEFAULT_CONFIG.max_docx_entries or sum(e.file_size for e in entries) > limit:
        raise AnalysisError("err_file_too_complex")


def _split_references(text: str) -> tuple[str, str]:
    match = _REF_HEADERS.search(text)
    if match:
        return text[: match.start()].strip(), text[match.start() :].strip()
    return text.strip(), ""


def _extract_abstract(text: str) -> tuple[str, str]:
    # An abstract sits at the front of a paper; bounding the search window also
    # bounds the regex cost on hostile input.
    m = re.search(
        r"\bAbstract\b[\s\S]{0,20}?\n([\s\S]{50,1500}?)(\n[^\S\n]*\n|\b(Introduction|1\.)\b)",
        text[:_ABSTRACT_SEARCH_CHARS],
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip(), text
    return "", text


def parse_pdf(path: str) -> ParsedDocument:
    import fitz  # PyMuPDF

    doc = fitz.open(path)
    try:
        if len(doc) > DEFAULT_CONFIG.max_pdf_pages:
            raise AnalysisError("err_too_many_pages", n=DEFAULT_CONFIG.max_pdf_pages)
        pages = []
        total = 0
        for page in doc:
            text = page.get_text()
            total += len(text)
            _check_text_size(total)
            pages.append(text)
    finally:
        doc.close()

    full_text = fold_compatibility("\n".join(pages))
    body_and_refs, references = _split_references(full_text)
    abstract, _ = _extract_abstract(body_and_refs)

    title = ""
    for line in full_text.splitlines():
        line = line.strip()
        if 10 < visual_length(line) and len(line) < 200 and not line.lower().startswith("abstract"):
            title = line
            break

    return ParsedDocument(
        title=title,
        abstract=abstract,
        body=body_and_refs,
        references=references,
        full_text=full_text,
        source_path=path,
    )


def parse_docx(path: str) -> ParsedDocument:
    from docx import Document

    doc = Document(path)
    paragraphs = [p.text for p in doc.paragraphs]
    # Blank line between paragraphs so paragraph chunking can see boundaries.
    full_text = "\n\n".join(paragraphs)
    _check_text_size(len(full_text))

    title = ""
    for p in doc.paragraphs:
        if p.style.name.startswith("Heading") or p.style.name == "Title":
            title = p.text.strip()
            break
    if not title:
        for line in full_text.splitlines():
            line = line.strip()
            if 10 < visual_length(line) and len(line) < 200:
                title = line
                break

    body_and_refs, references = _split_references(full_text)
    abstract, _ = _extract_abstract(body_and_refs)

    return ParsedDocument(
        title=title,
        abstract=abstract,
        body=body_and_refs,
        references=references,
        full_text=full_text,
        source_path=path,
    )


def parse(path: str) -> ParsedDocument:
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in (".pdf", ".docx", ".doc"):
        raise ValueError(f"Unsupported file type: {suffix}")
    validate_file(path)
    if suffix == ".pdf":
        return parse_pdf(path)
    return parse_docx(path)
