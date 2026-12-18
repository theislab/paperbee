from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from PaperBee.papers import llm_filtering
from PaperBee.papers.utils import format_keywords, normalize_keywords

PROMPT = "  Use the original criteria.\nAnswer yes or no.\n"
ABSTRACT = "First sentence. Second sentence.\n\nSecond paragraph.\n" + "Remaining text. " * 300
RAW_KEYWORDS = [" scRNA-seq ", "snRNA-seq", "", "ECM", "scRNA-seq", "bone marrow"]
FORMATTED_KEYWORDS = "scRNA-seq, snRNA-seq, ECM, bone marrow"


@pytest.fixture
def model_api(monkeypatch):
    def install(provider):
        request = Mock()

        class FakeOllama:
            def __init__(self, **kwargs):
                self.chat = request

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=request))

        if provider == "ollama":
            request.return_value = {"message": {"content": "yes"}}
        else:
            request.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="yes"))])
        monkeypatch.setattr(llm_filtering, "Client", FakeOllama)
        monkeypatch.setattr(llm_filtering, "OpenAI", FakeOpenAI)
        monkeypatch.setattr(llm_filtering.time, "sleep", Mock())
        return request

    return install


@pytest.mark.parametrize("provider", ["openai", "ollama"])
def test_provider_receives_full_abstract_and_unchanged_prompt(model_api, provider):
    request = model_api(provider)
    articles = pd.DataFrame([
        {"Title": "Comparing cell states", "Keywords": RAW_KEYWORDS, "Abstract": ABSTRACT},
        {"Title": "Title only"},
        {"Title": "Missing values", "Keywords": None, "Abstract": None},
        {"Title": "Blank values", "Keywords": "  ", "Abstract": "\n\t"},
        {"Title": "Empty values", "Keywords": "", "Abstract": ""},
    ])
    llm_filter = llm_filtering.LLMFilter(articles, provider, "test-model", PROMPT)

    assert llm_filter.filter_articles().equals(articles)
    assert request.call_count == len(articles)
    expected_user_messages = [
        f"Title: Comparing cell states\nKeywords: {FORMATTED_KEYWORDS}\nAbstract: {ABSTRACT}",
        "Title: Title only",
        "Title: Missing values",
        "Title: Blank values",
        "Title: Empty values",
    ]
    for request_call, user_message in zip(request.call_args_list, expected_user_messages, strict=True):
        assert request_call.kwargs == {
            "model": "test-model",
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": user_message}],
        }


def test_is_relevant_accepts_positional_model_and_single_keyword(model_api):
    request = model_api("openai")
    llm_filter = llm_filtering.LLMFilter(pd.DataFrame())

    assert llm_filter.is_relevant(llm_filter.client, PROMPT, "A title", "scRNA-seq", "positional-model")
    request.assert_called_once_with(
        model="positional-model",
        messages=[
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": "Title: A title\nKeywords: scRNA-seq"},
        ],
    )


@pytest.mark.parametrize(
    ("value", "terms", "formatted"),
    [
        (RAW_KEYWORDS, ["scRNA-seq", "snRNA-seq", "ECM", "bone marrow"], FORMATTED_KEYWORDS),
        (" scRNA-seq, ECM ", ["scRNA-seq, ECM"], "scRNA-seq, ECM"),
        ([" ECM ", "ecm", " ECM", None], ["ECM", "ecm"], "ECM, ecm"),
        (None, [], ""),
        (float("nan"), [], ""),
        (pd.NA, [], ""),
        (" ", [], ""),
    ],
)
def test_keyword_normalization(value, terms, formatted):
    assert normalize_keywords(value) == terms
    assert format_keywords(value) == formatted
