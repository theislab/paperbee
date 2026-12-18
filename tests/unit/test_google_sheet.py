from unittest.mock import Mock

import pytest

from PaperBee.papers import google_sheet


@pytest.fixture
def sheet_connection(monkeypatch):
    worksheet = Mock()
    client = Mock()
    client.open_by_key.return_value.worksheet.return_value = worksheet
    monkeypatch.setattr(google_sheet.GoogleSheetsUpdater, "authenticate_google", Mock())
    monkeypatch.setattr(google_sheet.gspread, "authorize", Mock(return_value=client))
    return google_sheet.GoogleSheetsUpdater("test-spreadsheet", "unused.json"), worksheet


@pytest.mark.parametrize("records", [[], [{"DOI": "10.1234/a"}]])
def test_read_history_fetches_records_once(sheet_connection, records):
    updater, worksheet = sheet_connection
    worksheet.get_all_records.return_value = records

    assert updater.read_sheet_data("Papers") == records

    worksheet.get_all_records.assert_called_once_with()


def test_failed_read_is_distinct_from_empty_sheet(sheet_connection):
    updater, worksheet = sheet_connection
    worksheet.get_all_records.side_effect = RuntimeError("Sheet unavailable")

    assert updater.read_sheet_data("Papers") is None

    worksheet.get_all_records.assert_called_once_with()


@pytest.mark.parametrize("record_count", [0, 2])
def test_insert_uses_record_count_from_history_without_rereading(sheet_connection, record_count):
    updater, worksheet = sheet_connection

    updater.insert_rows("Papers", [["10.1234/b"]], record_count=record_count)

    worksheet.get_all_records.assert_not_called()
    worksheet.insert_row.assert_called_once_with(values=["10.1234/b"], index=2, inherit_from_before=record_count == 2)
