import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pandas as pd
import pytest

from PaperBee.papers import llm_filtering, papers_finder

COLUMNS = ["DOI", "Date", "PostedDate", "IsPreprint", "Title", "Keywords", "Preprint", "URL"]
PROMPT = "Use these criteria.\nAnswer yes or no."
ABSTRACT = "First paragraph. It has two sentences.\n\nSecond paragraph."


def article(doi, title="A title", **metadata):
    return {
        "databases": ["bioRxiv"],
        "publication_date": "2026-12-17",
        "title": title,
        "urls": [f"https://doi.org/{doi}"],
        **metadata,
    }


def output_row(finder, doi, title="A title", keywords="", is_preprint="TRUE"):
    return [doi, finder.today_str, "2026-12-17", is_preprint, title, keywords, None, f"https://doi.org/{doi}"]


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    finder = papers_finder.PapersFinder(
        root_dir=str(tmp_path),
        spreadsheet_id="test-spreadsheet",
        google_credentials_json="unused.json",
        sheet_name="Papers",
        query="test query",
        llm_filtering=True,
        model="test-model",
        filtering_prompt=PROMPT,
    )
    calls = Mock()
    search_results = {"test query": []}
    history = []

    def search(path, query, *args, **kwargs):
        calls.search(query)
        Path(path).write_text(json.dumps({"papers": search_results[query]}), encoding="utf-8")

    def find_doi(title, **kwargs):
        calls.find_doi(title)
        return "10.1234/B "

    def read_sheet_data(sheet_name):
        calls.history(sheet_name)
        return history.copy()

    def insert_rows(*, sheet_name, rows_data, row, record_count):
        calls.insert(sheet_name, rows_data, row, record_count)
        history.extend({"DOI": entry[0]} for entry in rows_data)

    def model_request(**kwargs):
        decision = calls.model(**kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=decision))])

    class FakeOpenAI:
        def __init__(self, **kwargs):
            calls.create_model()
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=model_request))

    calls.model.return_value = "yes"
    calls.manual.return_value = "y"
    sheet = Mock(read_sheet_data=Mock(side_effect=read_sheet_data), insert_rows=Mock(side_effect=insert_rows))
    sheets = Mock(return_value=sheet)
    monkeypatch.setattr(papers_finder, "GoogleSheetsUpdater", sheets)
    monkeypatch.setattr(papers_finder.findpapers, "search", search)
    monkeypatch.setattr(papers_finder.PubMedClient, "get_doi_from_title", staticmethod(find_doi))
    monkeypatch.setattr(llm_filtering, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(llm_filtering.time, "sleep", Mock())
    monkeypatch.setattr("builtins.input", calls.manual)
    monkeypatch.setattr(finder, "post_paper_to_slack", calls.slack)
    for channel in ("telegram", "zulip", "mattermost"):
        publisher = AsyncMock(return_value=channel)
        calls.attach_mock(publisher, channel)
        monkeypatch.setattr(finder, f"post_paper_to_{channel}", publisher)
    return SimpleNamespace(
        finder=finder, calls=calls, search_results=search_results, history=history, sheets=sheets, sheet=sheet
    )


def model_call(user_content):
    return call.model(
        model="test-model",
        messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": user_content}],
    )


@pytest.mark.asyncio
async def test_daily_checks_history_before_llm_and_only_retries_rejected_papers(pipeline):
    finder, calls = pipeline.finder, pipeline.calls
    finder.query = None
    finder.query_pub_arx = "pubmed query"
    finder.query_biorxiv = "biorxiv query"
    pipeline.history.append({"DOI": " 10.1234/a "})
    pipeline.search_results.update({
        "pubmed query": [
            article("10.1234/A", "Already published"),
            article("unused", "A new paper", databases=["PubMed"], keywords=["scRNA-seq", "snRNA-seq"]),
        ],
        "biorxiv query": [
            article("10.1234/b", "Duplicate from another source", abstract=ABSTRACT),
            article("10.1234/c", "Title only"),
        ],
    })
    calls.model.side_effect = ["yes", "no", "no"]
    inserted = [output_row(finder, "10.1234/B ", "A new paper", "scRNA-seq, snRNA-seq", is_preprint="FALSE")]
    search_calls = [call.search("pubmed query"), call.search("biorxiv query"), call.find_doi("A new paper")]

    result = await finder.run_daily(post_to_telegram=True, post_to_zulip=True, post_to_mattermost=True)

    assert result == (inserted, calls.slack.return_value, "telegram", "zulip", "mattermost")
    assert calls.mock_calls == [
        *search_calls,
        call.history("Papers"),
        call.create_model(),
        model_call(f"Title: A new paper\nKeywords: scRNA-seq, snRNA-seq\nAbstract: {ABSTRACT}"),
        model_call("Title: Title only"),
        call.history("Papers"),
        call.insert("Papers", inserted, 2, 1),
        call.slack(inserted),
        call.telegram(inserted),
        call.zulip(inserted),
        call.mattermost(inserted),
    ]
    assert pipeline.history == [{"DOI": " 10.1234/a "}, {"DOI": "10.1234/B "}]
    calls.reset_mock()

    assert (await finder.run_daily())[0] == []
    assert calls.mock_calls == [
        *search_calls,
        call.history("Papers"),
        call.create_model(),
        model_call("Title: Title only"),
        call.slack([]),
    ]


@pytest.mark.parametrize(
    ("search_results", "keywords"),
    [
        pytest.param(
            [
                article("10.1234/a"),
                article("10.1234/A", "Duplicate", keywords=["scRNA-seq", "snRNA-seq"]),
            ],
            "scRNA-seq, snRNA-seq",
            id="first-record-missing-keywords",
        ),
        pytest.param(
            [
                article("10.1234/a", keywords=["scRNA-seq", "ECM"]),
                article("10.1234/A", "First duplicate", keywords=[" ECM ", "snRNA-seq"]),
                article("10.1234/a ", "Second duplicate", keywords=["scRNA-seq", "bone marrow"]),
            ],
            "scRNA-seq, ECM, snRNA-seq, bone marrow",
            id="partially-overlapping-keywords",
        ),
    ],
)
@pytest.mark.asyncio
async def test_daily_merges_keywords_from_duplicate_dois(pipeline, search_results, keywords):
    finder = pipeline.finder
    pipeline.search_results["test query"] = search_results

    await finder.run_daily()

    pipeline.calls.model.assert_called_once_with(**model_call(f"Title: A title\nKeywords: {keywords}").kwargs)
    pipeline.calls.insert.assert_called_once_with("Papers", [output_row(finder, "10.1234/a", keywords=keywords)], 2, 0)


@pytest.mark.parametrize("has_search_result", [False, True], ids=["empty-search", "already-published"])
@pytest.mark.asyncio
async def test_daily_skips_filters_with_no_candidates(pipeline, has_search_result):
    pipeline.finder.interactive_filtering = True
    if has_search_result:
        pipeline.search_results["test query"] = [article("10.1234/A")]
        pipeline.history.append({"DOI": "10.1234/a"})

    result = await pipeline.finder.run_daily(post_to_telegram=True, post_to_zulip=True, post_to_mattermost=True)

    assert result == ([], pipeline.calls.slack.return_value, "telegram", "zulip", "mattermost")
    expected_history = [call.history("Papers")] if has_search_result else []
    assert pipeline.calls.mock_calls == [
        call.search("test query"),
        *expected_history,
        call.slack([]),
        call.telegram([]),
        call.zulip([]),
        call.mattermost([]),
    ]
    assert pipeline.sheets.call_count == int(has_search_result)


@pytest.mark.parametrize("late_failure", [False, True], ids=["before-model", "before-insert"])
@pytest.mark.asyncio
async def test_daily_aborts_on_history_failure(pipeline, late_failure):
    pipeline.search_results["test query"] = [article("10.1234/a")]
    pipeline.sheet.read_sheet_data.side_effect = [[], None] if late_failure else [None]

    with pytest.raises(RuntimeError, match="Could not read DOI history.*Papers"):
        await pipeline.finder.run_daily()

    assert pipeline.calls.create_model.call_count == int(late_failure)
    assert pipeline.calls.model.call_count == int(late_failure)
    pipeline.sheet.insert_rows.assert_not_called()
    pipeline.calls.slack.assert_not_called()


@pytest.mark.asyncio
async def test_daily_checks_for_new_sheet_entries_before_inserting(pipeline):
    pipeline.search_results["test query"] = [article("10.1234/a")]

    def accept_after_concurrent_insert(**kwargs):
        pipeline.history.append({"DOI": " 10.1234/A "})
        return "yes"

    pipeline.calls.model.side_effect = accept_after_concurrent_insert

    assert (await pipeline.finder.run_daily())[0] == []
    assert pipeline.sheet.read_sheet_data.call_args_list == [call(sheet_name="Papers")] * 2
    pipeline.sheet.insert_rows.assert_not_called()
    pipeline.calls.slack.assert_called_once_with([])


@pytest.mark.asyncio
async def test_daily_does_not_publish_if_insert_fails(pipeline):
    pipeline.search_results["test query"] = [article("10.1234/a")]
    pipeline.sheet.insert_rows.side_effect = RuntimeError("Insert failed")

    with pytest.raises(RuntimeError, match="Insert failed"):
        await pipeline.finder.run_daily()

    pipeline.calls.slack.assert_not_called()


@pytest.mark.parametrize("use_llm", [False, True], ids=["manual-only", "after-llm"])
@pytest.mark.asyncio
async def test_manual_filter_displays_keywords_and_receives_surviving_candidates(pipeline, capsys, use_llm):
    finder, calls = pipeline.finder, pipeline.calls
    finder.llm_filtering = use_llm
    finder.interactive_filtering = True
    pipeline.search_results["test query"] = [
        article("10.1234/a", "Accepted", keywords=["scRNA-seq", "snRNA-seq"]),
        article("10.1234/b", "Rejected"),
    ]
    calls.model.side_effect = ["yes", "no"]
    calls.manual.side_effect = ["y"] if use_llm else ["y", "n"]

    inserted, *_ = await finder.run_daily()

    assert inserted == [output_row(finder, "10.1234/a", "Accepted", "scRNA-seq, snRNA-seq")]
    assert "Keywords: scRNA-seq, snRNA-seq" in capsys.readouterr().out
    assert calls.manual.call_count == (1 if use_llm else 2)
    assert calls.create_model.call_count == int(use_llm)
    if use_llm:
        model_index = calls.mock_calls.index(model_call("Title: Rejected"))
        assert calls.mock_calls[model_index + 1] == call.manual("Retain this article? (y/n): ")


def test_direct_sheet_update_checks_history_and_keeps_distinct_dois_with_same_title(pipeline):
    finder = pipeline.finder
    pipeline.history.append({"DOI": "10.1234/a"})
    rows = [output_row(finder, doi, keywords="ECM") for doi in ("10.1234/A", "10.1234/B ", "10.1234/b", "10.1234/c")]
    articles = pd.DataFrame(rows, columns=COLUMNS).assign(Abstract="Internal")

    inserted = finder.update_google_sheet(articles[["Abstract", *reversed(COLUMNS)]], row=3)

    assert inserted == [rows[1], rows[3]]
    pipeline.calls.history.assert_called_once_with("Papers")
    pipeline.calls.insert.assert_called_once_with("Papers", inserted, 3, 1)


def test_standalone_and_csv_keep_output_schema_without_sheets(pipeline):
    finder = pipeline.finder
    pipeline.search_results["test query"] = [article("10.1234/a", keywords=" ECM ", abstract=ABSTRACT)]
    finder.slack_publisher = Mock()

    standalone = finder.find_and_process_papers()
    exported, response = finder.send_csv("test-user", "test query")

    assert list(exported.columns) == COLUMNS
    assert exported.values.tolist() == [output_row(finder, "10.1234/a", keywords="ECM")]
    assert exported.equals(standalone)
    csv_call = finder.slack_publisher._send_csv.call_args
    assert csv_call.args[0].equals(exported)
    assert csv_call.kwargs == {"root_dir": finder.root_dir, "user_id": "test-user", "user_query": "test query"}
    assert response is finder.slack_publisher._send_csv.return_value
    assert pipeline.calls.model.call_count == 2
    pipeline.sheets.assert_not_called()
