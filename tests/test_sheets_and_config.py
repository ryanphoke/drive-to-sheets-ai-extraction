from __future__ import annotations

import pytest

from drive_extractor.config import ConfigError, extract_id, instructions_from_env
from drive_extractor.drive import DriveFile
from drive_extractor.schema import LOG_COLUMNS, LOG_TAB, STATE_TAB, TAB_NAMES, headers_for
from drive_extractor.sheets import Formula, SheetWriter, hyperlink, to_cell
from drive_extractor.state import SheetState, StateEntry
from fakes import FakeSpreadsheet


def test_text_that_looks_like_a_formula_stays_text():
    assert to_cell('=IMPORTXML("http://evil.example","//a")') == '\'=IMPORTXML("http://evil.example","//a")'
    assert to_cell("+1 555 0100") == "'+1 555 0100"
    assert to_cell("00123") == "'00123"


def test_dates_numbers_and_booleans_are_typed():
    assert to_cell("2026-11-03") == "2026-11-03"
    assert to_cell("2026-12-08 09:30:00") == "2026-12-08 09:30:00"
    assert to_cell(866.97) == 866.97
    assert to_cell(True) == "Yes" and to_cell(False) == "No"
    assert to_cell(None) == "" and to_cell("") == ""


def test_hyperlink_escapes_quotes():
    link = hyperlink("https://drive.google.com/file/d/abc/view", 'Invoice "final".pdf')
    assert isinstance(link, Formula)
    assert link == '=HYPERLINK("https://drive.google.com/file/d/abc/view","Invoice ""final"".pdf")'
    assert to_cell(link) is link


def test_ensure_tabs_creates_headers_and_removes_blank_default_tab():
    spreadsheet = FakeSpreadsheet()
    writer = SheetWriter(spreadsheet)
    writer.ensure_tabs()
    writer.ensure_tabs()  # idempotent

    assert "Sheet1" not in spreadsheet.sheets
    assert set(spreadsheet.sheets) == {*TAB_NAMES.values(), LOG_TAB}
    for doc_type, title in TAB_NAMES.items():
        ws = spreadsheet.worksheet(title)
        assert ws.header() == headers_for(doc_type)
        assert ws.frozen_rows == 1


def test_key_columns_first_and_technical_columns_last():
    headers = headers_for("invoice")
    assert headers[:3] == ["Source File", "Vendor", "Invoice #"]
    assert headers[-2:] == ["Processed At", "Drive File ID"]
    assert LOG_COLUMNS[:4] == ["Source File", "Status", "Document Type", "Reason"]


def test_amount_columns_get_two_decimal_format():
    spreadsheet = FakeSpreadsheet()
    SheetWriter(spreadsheet).ensure_tabs()
    invoices = spreadsheet.worksheet("Invoices")
    formatted = {
        r["repeatCell"]["range"]["startColumnIndex"]
        for r in spreadsheet.batch_requests
        if "numberFormat" in str(r) and r["repeatCell"]["range"]["sheetId"] == invoices.id
    }
    headers = headers_for("invoice")
    assert formatted == {headers.index(h) for h in ("Total", "Subtotal", "Tax")}


def test_tab_with_old_layout_is_refused():
    spreadsheet = FakeSpreadsheet()
    old = spreadsheet.add_worksheet("Invoices")
    old.update([["Processed At", "Source File", "Drive File ID", "Vendor"]])
    with pytest.raises(ConfigError, match="different columns"):
        SheetWriter(spreadsheet).ensure_tabs()


def test_empty_tab_made_by_hand_is_set_up():
    spreadsheet = FakeSpreadsheet()
    spreadsheet.add_worksheet("Invoices")
    SheetWriter(spreadsheet).ensure_tabs()
    assert spreadsheet.worksheet("Invoices").header() == headers_for("invoice")


def test_append_record_uses_user_entered_values():
    spreadsheet = FakeSpreadsheet()
    writer = SheetWriter(spreadsheet)
    file = DriveFile("id1", "inv.pdf", "application/pdf")
    writer.append_record("invoice", {"vendor_name": "Acme", "total": 10.0}, file, "2026-12-08 09:30:00")

    call = spreadsheet.worksheet("Invoices").append_calls[-1]
    assert call["value_input_option"] == "USER_ENTERED"
    assert call["values"][:3] == [hyperlink(file.link, "inv.pdf"), "'Acme", ""]
    assert call["values"][-2:] == ["2026-12-08 09:30:00", "'id1"]
    assert writer.has_record("invoice", "id1")
    assert not writer.has_record("invoice", "id2")


def test_sheet_state_round_trip():
    spreadsheet = FakeSpreadsheet()
    state = SheetState(spreadsheet)
    state.record(StateEntry("f1", "a.pdf", "md5a", "processed", "proc", "2026-12-08 09:30:00"))
    state.record(StateEntry("f2", "b.pdf", "md5b", "needs_review", "rev", "2026-12-08 09:31:00"))
    state.mark_moved("f2")

    reloaded = SheetState(spreadsheet)
    assert spreadsheet.worksheet(STATE_TAB).hidden
    assert reloaded.get("f1").moved is False
    assert reloaded.get("f2").moved is True
    assert reloaded.find_by_md5("md5a").file_id == "f1"
    assert reloaded.find_by_md5("md5b") is None  # only processed files count as duplicates


def test_extract_id_accepts_urls():
    assert extract_id("https://drive.google.com/drive/folders/1AbC_d-9?usp=sharing") == "1AbC_d-9"
    assert extract_id("https://drive.google.com/drive/u/0/folders/1XyZ") == "1XyZ"
    assert extract_id("https://docs.google.com/spreadsheets/d/1SheetId_x/edit#gid=0") == "1SheetId_x"
    assert extract_id("  1plainId  ") == "1plainId"
    assert extract_id("1x7Bnf_Kz-4AY?dmr=1&ec=wgc-drive-globalnav-goto") == "1x7Bnf_Kz-4AY"
    assert extract_id("1SheetId_x/edit#gid=0") == "1SheetId_x"


# ---------------------------------------------------------------- house rules (instructions.txt)

def test_house_rules_file_skips_comments_and_blank_lines(tmp_path, monkeypatch):
    (tmp_path / "instructions.txt").write_text(
        "# a comment\n\nDates are day/month.\n   # indented comment\nAcme's invoice number is the Ref field.\n",
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS", raising=False)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS_FILE", raising=False)
    text, source = instructions_from_env()
    assert text == "Dates are day/month.\nAcme's invoice number is the Ref field."
    assert source == "instructions.txt"


def test_no_house_rules_file_is_fine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS", raising=False)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS_FILE", raising=False)
    assert instructions_from_env() == ("", None)


def test_a_file_of_only_comments_counts_as_no_rules(tmp_path, monkeypatch):
    (tmp_path / "instructions.txt").write_text("# Dates are day/month.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS", raising=False)
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS_FILE", raising=False)
    assert instructions_from_env() == ("", None)


def test_named_house_rules_file_must_exist(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_INSTRUCTIONS", raising=False)
    monkeypatch.setenv("CLAUDE_INSTRUCTIONS_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(ConfigError, match="does not exist"):
        instructions_from_env()


def test_house_rules_from_an_environment_variable(monkeypatch):
    # For Cloud Run, where there's no file to edit: "\n" separates rules.
    monkeypatch.setenv("CLAUDE_INSTRUCTIONS", r"Dates are day/month.\nUse the full total.")
    assert instructions_from_env() == ("Dates are day/month.\nUse the full total.", "CLAUDE_INSTRUCTIONS")
