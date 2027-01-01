"""Platform-independent checks of the Windows ledger row presentation."""

import unittest

from windows.ledger_layout import column_widths, single_line, transaction_lines


class TransactionLinesTests(unittest.TestCase):
    def test_saved_transaction_secondary_line_preserves_details(self):
        row = ["2026-11-20", "Vendor", "", "$25.00", "", "$75.00", "", "November invoice"]
        detail = {"category": "Office", "labels": "Business, Supplies", "state": "voided", "clearance": "cleared",
            "reviewed": True, "tax": True, "attachments": 2, "posting_kind": "document", "split_allocation": True}
        first, second = transaction_lines(row, detail)
        self.assertEqual(first, ("2026-11-20", "Vendor", "", "-$25.00", "", ""))
        self.assertEqual(second, ("2 attachments", "Split allocation", "Business, Supplies",
            "Voided · Cleared · Reviewed · Tax-related · Document posting · November invoice", "", "$75.00"))

    def test_imported_newlines_do_not_add_extra_visual_lines(self):
        row = ["2026-11-20", "Vendor\nName", "", "", "$25.00", "$75.00", "", "Long\nmemo"]
        detail = {"category": "Income", "labels": "One\nTwo", "state": "posted", "clearance": "",
            "reviewed": False, "tax": False, "attachments": 0}
        first, second = transaction_lines(row, detail)
        self.assertEqual(first, ("2026-11-20", "Vendor Name", "", "", "$25.00", ""))
        self.assertEqual(second, ("", "Income", "One Two", "Long memo", "", "$75.00"))

    def test_tabs_and_control_whitespace_collapse_to_single_spaces(self):
        self.assertEqual(single_line("Vendor\tName\vExtra\nMemo"), "Vendor Name Extra Memo")

    def test_attachment_count_and_unknown_posting_kind_are_safe(self):
        row = ["2026-11-20", "Vendor", "", "", "", "$75.00", "", "Memo"]
        detail = {"category": "Income", "labels": "", "state": "posted", "clearance": "",
            "reviewed": False, "tax": False, "attachments": 1, "posting_kind": "future-kind"}
        first, second = transaction_lines(row, detail)
        self.assertEqual(first, ("2026-11-20", "Vendor", "", "", "", ""))
        self.assertEqual(second, ("1 attachment", "Income", "", "Memo", "", "$75.00"))

    def test_blank_and_multiline_flags_are_normalized_without_empty_separators(self):
        row = ["2026-11-20", "Vendor", "", "", "", "$75.00", "", "First\nSecond"]
        detail = {"category": "Income", "labels": "", "state": "posted", "clearance": "reconciled\n",
            "reviewed": False, "tax": False, "attachments": 0}
        _, second = transaction_lines(row, detail)
        self.assertEqual(second[3], "Reconciled · First Second")

    def test_widths_keep_all_columns_in_view(self):
        base = [90, 0, 0, 110, 90, 110]
        wide = column_widths(base, 800)
        self.assertEqual(wide, [90, 200, 200, 110, 90, 110])
        narrow = column_widths(base, 500)
        self.assertEqual(sum(narrow), 500)
        self.assertTrue(all(width > 0 for width in narrow))
        self.assertGreater(narrow[5], narrow[1])
        self.assertEqual(narrow[0], base[0])
        self.assertEqual(narrow[3:], base[3:])

    def test_widths_fill_odd_viewports_and_do_not_mutate_base(self):
        base = [90, 0, 0, 110, 90, 110]
        narrow = column_widths(base, 499)
        wide = column_widths(base, 801)
        self.assertEqual(sum(narrow), 499)
        self.assertEqual(sum(wide), 801)
        self.assertEqual(narrow[0], base[0])
        self.assertEqual(narrow[3:], base[3:])
        self.assertEqual(base, [90, 0, 0, 110, 90, 110])

    def test_widths_compress_fixed_columns_only_when_they_cannot_fit(self):
        base = [90, 0, 0, 110, 90, 110]
        result = column_widths(base, 350)
        self.assertEqual(sum(result), 350)
        self.assertEqual(result[1:3], [0, 0])
        self.assertTrue(all(width > 0 for width in result[:1] + result[3:]))

    def test_entry_minimums_preserve_all_fields_with_large_amounts(self):
        base = [120, 0, 0, 190, 200, 210]
        minimums = [120, 64, 64, 64, 64, 64]
        for available in (440, 510, 850, 1000):
            with self.subTest(available=available):
                result = column_widths(base, available, minimums)
                self.assertEqual(sum(result), available)
                self.assertTrue(all(width >= minimum for width, minimum in zip(result, minimums)))

        compressed = column_widths(base, 350, minimums)
        self.assertEqual(sum(compressed), 350)
        self.assertTrue(all(width > 0 for width in compressed))
