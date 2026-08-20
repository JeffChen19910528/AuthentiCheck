"""Citation regex patterns shared by preprocessing.text_cleaner (citation-span
detection for cleaning) and citation.citation_checker (nearby-citation lookup
for risk adjustment). Previously each module defined its own identical copy.
"""
import re

APA = re.compile(r"\(([A-Z][a-zA-Z\-]+(?:\s+et\s+al\.)?),?\s+\d{4}[a-z]?\)")
NUMERIC = re.compile(r"\[(\d+(?:,\s*\d+)*)\]")


def find_citation_spans(text: str) -> list:
    spans = []
    for m in APA.finditer(text):
        spans.append({"start": m.start(), "end": m.end(), "raw": m.group(), "type": "apa"})
    for m in NUMERIC.finditer(text):
        spans.append({"start": m.start(), "end": m.end(), "raw": m.group(), "type": "numeric"})
    spans.sort(key=lambda x: x["start"])
    return spans


def has_citation(text: str) -> bool:
    return bool(APA.search(text) or NUMERIC.search(text))
