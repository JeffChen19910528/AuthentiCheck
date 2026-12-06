"""Chinese / Japanese text handling shared across the pipeline.

CJK text has no spaces between words, so every stage that relied on
whitespace or ``\\w+`` tokens needs these helpers. No word segmenter is
required: matching works on characters and character bigrams.
"""
import re
import unicodedata
from collections import Counter
from typing import List

# kana (without the punctuation at U+30FB), ideographs (incl. extensions)
CJK = (
    "々ぁ-ゟァ-ヺー-ヿㇰ-ㇿ"
    "㐀-䶿一-鿿豈-﫿\U00020000-\U0003134f"
)
_CJK_CHAR = re.compile(f"[{CJK}]")
_CJK_RUN = re.compile(f"[{CJK}]+")
_LATIN_WORD = re.compile(f"[^\\W{CJK}]+")
_TOKEN = re.compile(f"[{CJK}]|[^\\W{CJK}]+")

# CJK characters plus CJK punctuation and full-width forms: no space is
# written between two of these.
_WIDE = f"[{CJK}　-〿・＀-￯]"
_WIDE_CHAR = re.compile(_WIDE)
_SPACE_BETWEEN_WIDE = re.compile(f"(?<={_WIDE}) (?={_WIDE})")

# Compatibility characters that PDF extraction commonly yields in place of the
# ordinary ones: radicals, compatibility ideographs, ligatures, full-width
# letters and digits. Punctuation is left as the author wrote it.
_COMPAT = re.compile("[⺀-⿟豈-﫿ﬀ-ﬆ０-９Ａ-Ｚａ-ｚ]+")

# A text counts as CJK when at least this share of its tokens are CJK characters.
CJK_THRESHOLD = 0.3


def fold_compatibility(text: str) -> str:
    return _COMPAT.sub(lambda m: unicodedata.normalize("NFKC", m.group()), text)


def tokens(text: str) -> List[str]:
    """Latin words and single CJK characters, lower-cased."""
    return _TOKEN.findall(fold_compatibility(text).lower())


def is_cjk_text(text: str) -> bool:
    found = _TOKEN.findall(text)
    if not found:
        return False
    return sum(1 for t in found if _CJK_CHAR.match(t)) / len(found) >= CJK_THRESHOLD


def has_cjk(text: str) -> bool:
    return _CJK_CHAR.search(text) is not None


def visual_length(text: str) -> int:
    """Length with CJK characters counted twice; they carry about that much
    more content than a Latin letter."""
    return len(text) + len(_CJK_CHAR.findall(text))


def cjk_bigrams(text: str) -> List[str]:
    grams: List[str] = []
    for run in _CJK_RUN.findall(text):
        if len(run) == 1:
            grams.append(run)
        else:
            grams.extend(run[i : i + 2] for i in range(len(run) - 1))
    return grams


def strip_cjk(text: str) -> str:
    return _CJK_RUN.sub(" ", text)


def remove_wide_spaces(text: str) -> str:
    """Drop spaces left between CJK characters by line wrapping."""
    return _SPACE_BETWEEN_WIDE.sub("", text)


def join_sentences(sentences: List[str]) -> str:
    out: List[str] = []
    for s in sentences:
        if out and not (_WIDE_CHAR.match(out[-1][-1]) and _WIDE_CHAR.match(s[0])):
            out.append(" ")
        out.append(s)
    return "".join(out)


# --- search keywords -------------------------------------------------------

# Common words and particles that separate content words.
_ZH_STOP = re.compile(
    "我們|本文|本研究|因此|所以|但是|然而|以及|透過|通過|進行|可以|能夠|一個|一種|這些|這個|其中|"
    "我们|透过|通过|进行|能够|一个|一种|这些|这个|"
    "[的是在了和與及或之其將被由對於為以並而且也都就很更可此該各從到向等与对于为并将从该]"
)
_KANA_ONLY = re.compile("^[ぁ-ゟ]+$")
_HAS_KANA = re.compile("[ぁ-ゟァ-ヺ]")
# Japanese content words are mostly runs of kanji or of katakana.
_JA_WORD = re.compile("[々㐀-䶿一-鿿]{2,}|[ァ-ヺー-ヿ]{2,}")
_MAX_PHRASE = 8


def cjk_keywords(text: str, top_n: int = 5) -> List[str]:
    """Search terms for a Chinese or Japanese passage, most prominent first."""
    text = fold_compatibility(text)
    if _HAS_KANA.search(text):
        candidates = _JA_WORD.findall(text)
    else:
        candidates = []
        for run in _CJK_RUN.findall(text):
            candidates.extend(p[:_MAX_PHRASE] for p in _ZH_STOP.split(run) if len(p) >= 2)
    candidates = [c for c in candidates if not _KANA_ONLY.match(c)]
    candidates += [w for w in _LATIN_WORD.findall(text) if len(w) > 2 and not w.isdigit()]
    counts = Counter(candidates)
    ranked = sorted(counts, key=lambda c: (-counts[c], -min(visual_length(c), 12)))
    return ranked[:top_n]
