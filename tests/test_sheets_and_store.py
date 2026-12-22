import unittest
from unittest.mock import MagicMock, patch

import gspread

from app.services import sheets, store

ROSTER_ROWS = [
    ["Roll", "student_name", "phone", "department", "section", "year", "language"],
    ["00a00a0501", "Asha", "910000000001", "CSE", "A", "3", "te"],
    ["00A00A0502", "Ravi", "910000000002", "CSE", "A", "3", ""],
    ["00A00A0503", "Meena", "910000000003", "CSE", "A", "3", "HI "],
    ["00A00A0504", "Arjun", "910000000004", "CSE", "A", "3", "french"],
    ["00A00A0505", "Sita", "", "CSE", "A", "3", "auto"],
    ["", "", "", "", "", "", ""],
]


def spreadsheet_with_rows(rows):
    spreadsheet = MagicMock()
    spreadsheet.sheet1.get_all_values.return_value = rows
    return spreadsheet


class TestRoster(unittest.TestCase):

    def test_roster_normalises_rolls_and_languages(self):
        with patch(
            "app.services.sheets._master_spreadsheet",
            return_value=spreadsheet_with_rows(ROSTER_ROWS),
        ):
            roster = sheets.load_roster()

        self.assertEqual(
            set(roster), {"00A00A0501", "00A00A0502", "00A00A0503", "00A00A0504", "00A00A0505"}
        )
        self.assertEqual(roster["00A00A0501"]["language"], "te")
        self.assertEqual(roster["00A00A0502"]["language"], "en")  # blank -> en
        self.assertEqual(roster["00A00A0503"]["language"], "hi")  # case/space
        self.assertEqual(roster["00A00A0504"]["language"], "en")  # unknown -> en
        self.assertEqual(roster["00A00A0505"]["language"], "auto")
        self.assertEqual(roster["00A00A0501"]["student_name"], "Asha")

    def test_language_names_accepted(self):
        for value, expected in (
            ("Telugu", "te"),
            ("HINDI", "hi"),
            (" english ", "en"),
            ("te", "te"),
            ("ask", "en"),
            ("", "en"),
            ("tamil", "en"),
        ):
            self.assertEqual(sheets.normalise_language(value), expected, value)

    def test_roster_without_language_column_defaults_to_english(self):
        rows = [
            ["roll", "phone", "department", "section", "year"],
            ["R1", "91900", "CSE", "A", "3"],
        ]
        with patch(
            "app.services.sheets._master_spreadsheet", return_value=spreadsheet_with_rows(rows)
        ):
            roster = sheets.load_roster()
        self.assertEqual(roster["R1"]["language"], "en")
        self.assertEqual(roster["R1"]["student_name"], "")

    def test_roster_missing_required_column(self):
        rows = [["roll", "department"], ["R1", "CSE"]]
        with patch(
            "app.services.sheets._master_spreadsheet", return_value=spreadsheet_with_rows(rows)
        ):
            with self.assertRaises(sheets.RosterError):
                sheets.load_roster()

    def test_missing_sheet_id_gives_clear_error(self):
        sheets._master_spreadsheet.cache_clear()
        with (
            patch.dict("os.environ", {"MASTER_SHEET_ID": ""}),
            patch("app.services.sheets.get_client"),
        ):
            with self.assertRaises(sheets.SheetsConfigError) as ctx:
                sheets._master_spreadsheet()
        self.assertIn("MASTER_SHEET_ID", str(ctx.exception))
        sheets._master_spreadsheet.cache_clear()

    def test_nothing_connects_at_import(self):
        self.assertEqual(sheets.get_client.cache_info().currsize, 0)


class TestWorksheets(unittest.TestCase):

    def setUp(self):
        sheets._worksheet_cache.clear()

    def test_new_worksheet_gets_all_headers(self):
        spreadsheet = MagicMock()
        spreadsheet.worksheet.side_effect = gspread.WorksheetNotFound("x")
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            ws = sheets.create_daily_sheet("2026-03-02_CSE_Math_A")
        spreadsheet.add_worksheet.assert_called_once()
        ws.append_row.assert_called_once_with(sheets.WORKSHEET_HEADERS)

    def test_old_worksheet_headers_are_extended(self):
        ws = MagicMock(col_count=10)
        ws.row_values.return_value = list(sheets.OLD_HEADERS)
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            sheets.create_daily_sheet("old")
        ws.add_cols.assert_called_once_with(len(sheets.WORKSHEET_HEADERS) - 10)
        ws.update.assert_called_once_with([sheets.WORKSHEET_HEADERS], "A1")

    def test_old_headers_with_blank_cells_and_capitals_are_extended(self):
        ws = MagicMock(col_count=26)
        ws.row_values.return_value = [
            "Roll",
            "Subject",
            "section",
            "department",
            "reason",
            "transcript",
            "",
            "",
        ]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            sheets.append_row("old_blank", sheets.build_row({"roll": "1"}))
        ws.add_cols.assert_not_called()
        ws.update.assert_called_once_with([sheets.WORKSHEET_HEADERS], "A1")
        # Headers are fixed before the row is appended
        names = [c[0] for c in ws.method_calls if c[0] in ("update", "append_row")]
        self.assertEqual(names, ["update", "append_row"])

    def test_unexpected_headers_are_left_alone(self):
        ws = MagicMock(col_count=10)
        ws.row_values.return_value = ["name", "notes"]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            sheets.create_daily_sheet("odd")
        ws.update.assert_not_called()

    def test_get_sheet_data_tolerates_blank_and_duplicate_headers(self):
        ws = MagicMock()
        ws.get_all_values.return_value = [
            ["Roll", "", "reason", "reason", "Transcript", "language", "mystery"],
            ["101", "x", "SICK", "IGNORED", "fever", "te", "?"],
            ["", "", "", "", "", "", ""],
            ["102", "y", "TRAVEL"],  # short row
        ]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            rows = sheets.get_sheet_data("messy")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["roll"], "101")
        self.assertEqual(rows[0]["reason"], "SICK")  # first "reason" column wins
        self.assertEqual(rows[0]["transcript"], "fever")
        self.assertEqual(rows[0]["language"], "te")
        self.assertEqual(rows[0]["english_text"], "")
        self.assertNotIn("mystery", rows[0])
        self.assertEqual(rows[1]["reason"], "TRAVEL")
        self.assertEqual(rows[1]["transcript"], "")

    def test_worksheet_is_cached(self):
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value.row_values.return_value = list(sheets.WORKSHEET_HEADERS)
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            sheets.create_daily_sheet("same")
            sheets.create_daily_sheet("same")
        self.assertEqual(spreadsheet.worksheet.call_count, 1)

    def test_append_row_uses_raw_values(self):
        ws = MagicMock()
        with patch("app.services.sheets.create_daily_sheet", return_value=ws):
            sheets.append_row("S", ["=1+1"])
        ws.append_row.assert_called_once_with(["=1+1"], value_input_option="RAW")

    def test_get_sheet_data_old_layout_fills_missing_fields(self):
        ws = MagicMock()
        ws.get_all_values.return_value = [
            sheets.OLD_HEADERS,
            ["101", "Math", "A", "CSE", "SICK", "fever"],
        ]
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            rows = sheets.get_sheet_data("old")
        self.assertEqual(rows[0]["reason"], "SICK")
        self.assertEqual(rows[0]["english_text"], "")
        self.assertEqual(set(rows[0]), set(sheets.WORKSHEET_HEADERS))

    def test_get_sheet_data_unknown_title(self):
        spreadsheet = MagicMock()
        spreadsheet.worksheet.side_effect = gspread.WorksheetNotFound("x")
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            self.assertIsNone(sheets.get_sheet_data("nope"))

    def test_build_row_order_and_blanks(self):
        row = sheets.build_row({"roll": "1", "reason": "SICK", "needs_review": "TRUE"})
        self.assertEqual(len(row), len(sheets.WORKSHEET_HEADERS))
        self.assertEqual(row[0], "1")
        self.assertEqual(row[4], "SICK")
        self.assertEqual(row[sheets.WORKSHEET_HEADERS.index("needs_review")], "TRUE")
        self.assertEqual(row[1], "")


class TestStore(unittest.TestCase):

    def test_call_lifecycle(self):
        store.record_call_started("CA_S1", "2026-03-02", "R1", "Math", "A", "CSE", "t@x", "te")
        self.assertEqual(store.get_call("CA_S1")["status"], "Calling")

        self.assertTrue(store.claim_reply("CA_S1", "2026-03-02", "R1", "Math"))
        self.assertFalse(store.claim_reply("CA_S1", "2026-03-02", "R1", "Math"))  # duplicate

        store.save_result("CA_S1", status="Completed", reason="SICK", needs_review=True)
        results = store.results_for("t@x", "2026-03-02")
        self.assertEqual(results["R1"]["reason"], "SICK")
        self.assertEqual(results["R1"]["language"], "te")
        self.assertTrue(results["R1"]["needs_review"])
        self.assertEqual(store.results_for("other@x", "2026-03-02"), {})

    def test_same_student_same_day_replaces_old_call(self):
        store.record_call_started("CA_OLD", "2026-03-03", "R2", "Math", faculty_email="t@x")
        store.record_call_started("CA_NEW", "2026-03-03", "R2", "Math", faculty_email="t@x")
        self.assertIsNone(store.get_call("CA_OLD"))
        self.assertEqual(store.get_call("CA_NEW")["status"], "Calling")

    def test_reply_for_unknown_call_is_stored(self):
        self.assertTrue(store.claim_reply("CA_UNSEEN", "2026-03-04", "R3", "Math"))
        self.assertEqual(store.get_call("CA_UNSEEN")["status"], "Processing")

    def test_rejects_unknown_fields(self):
        with self.assertRaises(ValueError):
            store.save_result("CA_S1", roll="hacked")


if __name__ == "__main__":
    unittest.main()
