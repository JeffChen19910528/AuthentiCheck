"""Chinese and Japanese document support."""
from unittest.mock import patch

import pytest

from chunking.chunker import chunk
from citation.patterns import find_citation_spans, has_citation
from config import DEFAULT_CONFIG
from i18n.translations import TRANSLATIONS
from ingestion.document_parser import _split_references
from preprocessing.language import cjk_keywords, is_cjk_text
from preprocessing.text_cleaner import normalize
from retrieval import source_retriever
from retrieval.source_retriever import SourceResult
from similarity.engine import _ngram_overlap, _tfidf_pair_cosine, compute_similarity, semantic_model_for

ZH = "深度學習模型在自然語言處理任務上表現優異。注意力機制可以捕捉長距離的依賴關係。預訓練能提升下游任務的效能。微調策略降低了參數量。"
JA = "深層学習モデルは自然言語処理で高い性能を示す。アテンション機構は長距離の依存関係を捉える。事前学習は下流タスクを改善する。微調整はパラメータ数を削減する。"
EN = "Deep learning models perform well. Attention captures long range dependencies."


@pytest.mark.parametrize("text", [ZH, JA])
def test_cjk_text_survives_preprocessing_and_splits_into_sentences(text):
    cleaned = normalize(text)
    assert cleaned == text
    chunks = chunk(cleaned)
    assert len(chunks) == 2
    assert all(c.text == cleaned[c.char_start:c.char_end] for c in chunks)


def test_line_wraps_do_not_insert_spaces_into_cjk():
    assert normalize("深度學\n習模型\nuses BERT\nmodels") == "深度學習模型 uses BERT models"


def test_closing_quote_stays_with_its_sentence():
    chunks = chunk("他說「很好。」然後離開。接著回來。最後結束。")
    assert chunks[0].text.startswith("他說「很好。」然後離開。")


def test_pdf_compatibility_characters_are_folded():
    assert normalize("\u2f00\u2f08ＡＢ１ ﬁne。") == "一人AB1 fine。"


def test_language_detection():
    assert is_cjk_text(ZH) and is_cjk_text(JA)
    assert not is_cjk_text(EN)
    assert not is_cjk_text(EN + " 深度")


def test_cjk_similarity_scores():
    same, different = ZH[:22], "今天天氣晴朗適合到公園散步野餐。"
    assert _ngram_overlap(same, same) == 1.0
    assert _ngram_overlap(same, different) == 0.0
    scores = _tfidf_pair_cosine([same, same], [same, different])
    assert scores[0] == pytest.approx(1.0) and scores[1] < 0.1


def test_partial_cjk_overlap_is_detected():
    assert 0.2 < _ngram_overlap("注意力機制可以捕捉長距離依賴", "注意力機制可以捕捉全域資訊") < 1.0


def test_english_scoring_is_unchanged():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    pair = ["Deep learning models use attention.", "Attention helps learning models."]
    matrix = TfidfVectorizer(stop_words="english").fit_transform(pair)
    assert _tfidf_pair_cosine(pair[:1], pair[1:])[0] == pytest.approx(cosine_similarity(matrix)[0][1])


def test_multilingual_model_selected_for_cjk_only():
    assert semantic_model_for([ZH]) == DEFAULT_CONFIG.multilingual_model_name
    assert semantic_model_for([EN]) == DEFAULT_CONFIG.semantic_model_name


def test_compute_similarity_passes_multilingual_model():
    with patch("similarity.engine._semantic_pair_cosine", return_value=[0.5]) as mock:
        compute_similarity(chunk(ZH)[:1], [[SourceResult("t", ZH, "u")]])
    assert mock.call_args[0][2] == DEFAULT_CONFIG.multilingual_model_name


@pytest.mark.parametrize("citation", [
    "（王小明，2020）", "(張三、李四，2019)", "（山田ほか, 2021）", "（Smith，2020）",
    "(Müller et al., 2021)", "［3］", "〔1、2〕", "[4, 5]",
])
def test_cjk_citation_styles(citation):
    assert has_citation(f"研究顯示{citation}效果顯著。")
    assert len(find_citation_spans(citation)) == 1


@pytest.mark.parametrize("text", ["（如圖所示）", "(2020)", "（共有，12 人）"])
def test_non_citations_ignored(text):
    assert not has_citation(text)


@pytest.mark.parametrize("header", ["參考文獻", "参考文献", "七、參考文獻", "參 考 文 獻", "引用文献", "References"])
def test_cjk_reference_headers(header):
    body, refs = _split_references(f"本文內容。\n{header}\n[1] 某某。")
    assert body == "本文內容。" and refs.startswith(header)


def test_reference_word_inside_sentence_is_not_a_header():
    assert _split_references("我們的參考文獻很多。\n結束。")[1] == ""


def test_cjk_keywords():
    zh = cjk_keywords("注意力機制是深度學習的核心，注意力機制可以提升 Transformer 的效能。")
    assert zh[0] == "注意力機制" and "Transformer" in zh
    ja = cjk_keywords("アテンション機構は自然言語処理で重要である。")
    assert "アテンション" in ja and "自然言語処理" in ja


def test_cjk_passages_do_not_load_keybert(monkeypatch):
    monkeypatch.setattr(source_retriever, "_load_keybert_model", lambda: pytest.fail("KeyBERT loaded"))
    assert all(source_retriever._extract_keywords_batch([ZH, JA]))


@pytest.mark.parametrize("lang,wrong", [
    ("zh-TW", ["剡", "风", "险", "级", "说", "细致", "标"]),
    ("ja", ["剤"]),
])
def test_translation_typos_stay_fixed(lang, wrong):
    text = "".join(TRANSLATIONS[lang].values())
    assert not [w for w in wrong if w in text]
    assert "剽" in text
