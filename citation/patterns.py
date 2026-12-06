"""Citation regex patterns shared by preprocessing.text_cleaner (citation-span
detection for cleaning) and citation.citation_checker (nearby-citation lookup
for risk adjustment). Previously each module defined its own identical copy.
"""
import re

from preprocessing.language import CJK

# (Smith, 2020)  (Müller et al., 2021)  （Smith，2020）
APA = re.compile(
    r"[(（]([A-ZÀ-ÖØ-Þ](?:[^\W\d_]|[\-'’])+(?:\s+et\s+al\.)?)(?:,?\s+|，\s*)\d{4}[a-z]?[)）]"
)
# （王小明，2020）  (張三、李四，2019)  （山田ほか, 2021）
APA_CJK = re.compile(
    f"[(（][{CJK}][{CJK}·・、&＆ ]{{0,29}}[,，]\\s*(?:19|20)\\d{{2}}[a-z]?[)）]"
)
# [1]  [2, 3]  ［1］  〔1、2〕
NUMERIC = re.compile(r"[\[［〔](\d+(?:\s*[,，、]\s*\d+)*)[\]］〕]")

_PATTERNS = ((APA, "apa"), (APA_CJK, "apa"), (NUMERIC, "numeric"))


def find_citation_spans(text: str) -> list:
    spans = [
        {"start": m.start(), "end": m.end(), "raw": m.group(), "type": kind}
        for pattern, kind in _PATTERNS
        for m in pattern.finditer(text)
    ]
    spans.sort(key=lambda x: x["start"])
    return spans


def has_citation(text: str) -> bool:
    return any(pattern.search(text) for pattern, _ in _PATTERNS)
