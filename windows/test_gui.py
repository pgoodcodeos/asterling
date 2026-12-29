"""Native Windows GUI integration checks for the wxPython desktop app."""

import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import wx

from asterling_finance.desktop.views import choice, field, form, table
from app import MainFrame


class MainFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = wx.App(False)

    def setUp(self):
        self.directory = TemporaryDirectory(prefix="asterling-windows-gui-")
        self.addCleanup(self.directory.cleanup)
        self.frame = MainFrame()
        self.addCleanup(self._close_frame)
        self.frame.Show()
        self.pump()

    def _close_frame(self):
        if self.frame:
            self.frame.Close(force=True)
            self.pump()
            self.frame = None

    def pump(self, predicate=lambda: True, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            wx.Yield()
            if predicate():
                return

            time.sleep(0.01)

        self.fail("Timed out while waiting for the Windows app to finish a GUI operation.")

    def request(self, action, values=None, context=None):
        self.frame.request(action, values=values, context=context)
        self.pump(lambda: not self.frame.busy)

    def menu_item(self, action):
        return next(item for item, command in self.frame.menu_items if command["action"] == action)

    def narrow_fields(self):
        dialog = self.frame.workflow
        dialog.SetClientSize(dialog.FromDIP((430, 335)))
        self.pump()
        fields = dialog.fields
        self.assertLessEqual(fields.VirtualSize.width, fields.ClientSize.width)
        return fields

    def open_book(self):
        path = Path(self.directory.name) / "gui-smoke.db"
        self.request("open", values={"path": str(path), "create": True})
        self.assertTrue(path.is_file())
        return path

    def create_account_from_form(self):
        self.request("ledger.account")
        fields = self.frame.workflow.fields
        fields.controls["name"].SetValue("Windows Checking")
        fields.controls["balance"].SetValue("50.00")
        button = self.frame.workflow.submit_button
        button.GetEventHandler().ProcessEvent(wx.CommandEvent(wx.wxEVT_BUTTON, button.GetId()))
        self.pump(lambda: not self.frame.busy and not self.frame.workflow.IsShown())

    def record_deposit(self):
        quick = self.frame.ledger.quick
        self.assertIsNotNone(quick)
        quick.fields["date"].SetValue("2026-11-20")
        quick.fields["payee"].SetValue("GUI Test Customer")
        quick.fields["category"].SetValue("Income")
        quick.fields["credit"].SetValue("25.00")
        quick.submit()
        self.pump(lambda: not self.frame.busy)
        self.assertEqual(len(self.frame.ledger.table.ids), 1)

    def test_create_book_and_record_transaction(self):
        path = self.open_book()
        self.create_account_from_form()
        self.assertIn(self.frame.account, self.frame.ledger.accounts)
        categories = self.frame.ledger.quick.categories
        self.assertIn("Groceries", categories)
        self.assertNotIn("Owner Contributions", categories)
        self.assertNotIn("Owner Draws", categories)
        self.record_deposit()
        self._close_frame()

        with closing(sqlite3.connect(path)) as connection:
            account = connection.execute("SELECT id FROM accounts WHERE name = ?", ("Windows Checking",)).fetchone()
            self.assertIsNotNone(account)
            transaction = connection.execute("SELECT t.transaction_date, p.name, t.amount FROM transactions t "
                "JOIN payees p ON p.id = t.payee_id WHERE t.account_id = ?", (account[0],)).fetchone()

        self.assertEqual(transaction, ("2026-11-20", "GUI Test Customer", 2500))

    def test_status_column_uses_spare_space_for_attachment_count(self):
        self.open_book()
        self.create_account_from_form()
        register = self.frame.ledger.table
        register.SetClientSize(register.FromDIP((1050, 300)))
        register._resize_columns()
        required = register.GetTextExtent("Reviewed · 1 attachment").width + register.FromDIP(20)
        self.assertGreaterEqual(register.GetColumnWidth(6), required)
        register.SetClientSize(register.FromDIP((650, 300)))
        register._resize_columns()
        self.assertEqual(register.GetColumnWidth(6), register.FromDIP(85))

    def test_credit_card_header_width_survives_account_switches(self):
        self.open_book()
        self.create_account_from_form()
        checking = self.frame.account
        register = self.frame.ledger.table
        self.pump()
        regular_width = register.GetColumnWidth(3)
        self.request("ledger.account", {"name": "Card", "type": "Credit Card", "balance": "0"})
        card = self.frame.account
        self.pump()
        card_width = register.GetColumnWidth(3)
        self.assertEqual(register.GetColumn(3).GetText(), "Increase owed")
        self.assertGreaterEqual(card_width, register.GetTextExtent("Increase owed").width + register.FromDIP(20))
        for account, width in ((checking, regular_width), (card, card_width)):
            self.request("ledger", context={"account": account})
            self.pump()
            self.assertEqual(register.GetColumnWidth(3), width)

    def test_inline_edit_undo_and_filter(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        ledger.table.Select(0)
        self.pump(lambda: bool(self.frame.selected))
        edit = self.menu_item("ledger.edit_transaction")
        self.assertTrue(edit.IsEnabled())
        ledger.edit_transaction()
        self.pump(lambda: not self.frame.busy)
        self.assertFalse(edit.IsEnabled())
        ledger.inline.fields["memo"].SetValue("November invoice")
        ledger.inline.submit()
        self.pump(lambda: not self.frame.busy)
        self.assertIsNone(ledger.inline)
        self.assertTrue(self.menu_item("ledger.new_transaction").IsEnabled())
        self.assertEqual(ledger.table.rows[0][-1], "November invoice")
        self.request("files.undo")
        self.assertEqual(ledger.table.rows[0][-1], "")
        ledger.search.SetValue("memo:November")
        ledger.search.GetEventHandler().ProcessEvent(wx.CommandEvent(wx.wxEVT_TEXT_ENTER, ledger.search.GetId()))
        self.pump(lambda: not self.frame.busy)
        self.assertEqual(ledger.table.ids, [])
        ledger.clear_filters()
        self.pump(lambda: not self.frame.busy)
        self.assertEqual(len(ledger.table.ids), 1)

    def test_context_menu_switches_selection_to_clicked_transaction(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        for payee in ("Second", "Third"):
            self.request("ledger.new_transaction", {"date": "2026-11-21", "payee": payee, "credit": "1.00",
                "category": "Income"}, {"quick": True})

        table = ledger.table
        self.assertEqual(len(table.ids), 3)
        table.clear_selection()
        table.Select(0)
        table.Select(1)
        self.pump(lambda: len(self.frame.selected) == 2)
        edit = self.menu_item("ledger.edit_transaction")
        self.assertFalse(edit.IsEnabled())
        event = wx.ListEvent(wx.wxEVT_LIST_ITEM_RIGHT_CLICK, table.GetId())
        event.SetIndex(2)
        event.SetEventObject(table)
        with patch.object(self.frame, "popup") as popup:
            table.GetEventHandler().ProcessEvent(event)
            popup.assert_called_once()

        self.assertEqual(table.selected_ids(), [table.ids[2]])
        self.assertEqual(self.frame.selected, table.selected_ids())
        self.assertTrue(edit.IsEnabled())

    def test_account_form_keeps_invalid_inputs_and_can_be_dismissed(self):
        self.open_book()
        self.request("ledger.account")
        dialog = self.frame.workflow
        self.assertEqual(dialog.response["title"], "New Account")
        dialog.fields.controls["balance"].SetValue("invalid")
        dialog.fields.controls["name"].SetValue("Savings")
        with patch("app.report_exception") as report:
            dialog.submit_button.Command(wx.CommandEvent(wx.wxEVT_BUTTON, dialog.submit_button.GetId()))
            self.pump(lambda: not self.frame.busy)
            report.assert_called_once()

        self.assertTrue(dialog.error.IsShown())
        self.assertIn("valid dollar amount", dialog.error.GetValue())
        self.assertEqual(dialog.fields.controls["name"].GetValue(), "Savings")
        self.assertLessEqual(dialog.fields.controls["setup"].GetRect().bottom, dialog.fields.ClientSize.height)
        self.frame.cancel_workflow()
        self.assertFalse(dialog.IsShown())
        self.assertTrue(self.frame.IsEnabled())
        self.assertTrue(self.menu_item("ledger.account").IsEnabled())

    def test_account_switch_preserves_draft_and_book_switch_clears_it(self):
        self.open_book()
        self.create_account_from_form()
        first = self.frame.account
        ledger = self.frame.ledger
        ledger.quick.fields["payee"].SetValue("Unfinished")
        self.assertTrue(ledger.has_unsaved_changes())
        self.request("ledger.account", {"name": "Reserve", "type": "Savings", "balance": "0"})
        self.assertNotEqual(first, self.frame.account)
        self.assertEqual(ledger.quick.fields["payee"].GetValue(), "")
        ledger.drafts[first].submit()
        self.assertFalse(self.frame.busy)
        self.request("ledger", context={"account": first})
        self.assertEqual(ledger.quick.fields["payee"].GetValue(), "Unfinished")
        other = Path(self.directory.name) / "other.db"
        with patch.object(self.frame, "_confirm_discard", return_value=False):
            self.request("open", {"path": str(other), "create": True})

        self.assertFalse(other.exists())
        self.assertEqual(ledger.quick.fields["payee"].GetValue(), "Unfinished")
        with patch.object(self.frame, "_confirm_discard", return_value=True):
            self.request("open", {"path": str(other), "create": True})

        self.assertFalse(ledger.has_unsaved_changes())
        self.assertEqual(ledger.drafts, {})

    def test_cancel_archive_preserves_draft_and_account(self):
        self.open_book()
        self.create_account_from_form()
        ledger = self.frame.ledger
        ledger.quick.fields["memo"].SetValue("Not finished")
        self.request("ledger.archive")
        dialog = self.frame.workflow
        self.assertEqual(dialog.GetDefaultItem().GetId(), wx.ID_CANCEL)
        with patch.object(self.frame, "_confirm_discard", return_value=False) as confirm:
            dialog._submit()
            confirm.assert_called_once()

        self.assertFalse(self.frame.busy)
        self.assertTrue(dialog.IsShown())
        self.frame.cancel_workflow()
        self.assertEqual(ledger.quick.fields["memo"].GetValue(), "Not finished")
        self.assertFalse(ledger.is_archived)

    def test_typed_destination_requires_confirmation(self):
        self.open_book()
        self.create_account_from_form()
        target = Path(self.directory.name) / "existing.db"
        target.write_bytes(b"Keep this file")
        self.request("files.copy", context={"switch": True})
        dialog = self.frame.workflow
        dialog.fields.controls["path"].SetValue(str(target))
        with patch("fields.wx.MessageDialog") as prompt:
            prompt.return_value.__enter__.return_value.ShowModal.return_value = wx.ID_NO
            dialog._submit()
            prompt.assert_called_once()

        self.assertFalse(self.frame.busy)
        self.assertTrue(dialog.IsShown())
        self.assertEqual(target.read_bytes(), b"Keep this file")
        self.frame.cancel_workflow()

    def test_rename_clears_stale_filter_and_preserves_rows(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        ledger.search.SetValue("memo:Absent")
        ledger._filter_change(immediate=True)
        self.pump(lambda: not self.frame.busy)
        self.assertFalse(ledger.table.ids)
        self.request("ledger.account", context={"editing": True})
        dialog = self.frame.workflow
        dialog.fields.controls["name"].SetValue("Renamed")
        dialog._submit()
        self.pump(lambda: not self.frame.busy)
        self.assertEqual(ledger.search.GetValue(), "")
        self.assertEqual(ledger.displayed_filter, (self.frame.query, self.frame.status))
        self.assertEqual(len(ledger.table.ids), 1)

    def test_failed_open_cancels_queued_imports_and_keeps_current_book(self):
        path = self.open_book()
        self.frame.pending = [path.with_suffix(".csv")]
        with patch("app.report_exception"):
            self.request("files.open", {"path": str(path.with_name("missing.db"))})

        self.assertEqual(self.frame.pending, [])
        self.assertEqual(self.frame.ledger.active_path, str(path.resolve()))
        self.assertIn("missing.db", self.frame.workflow.response["detail"])
        self.frame.cancel_workflow()

    def test_network_book_rejected_before_access(self):
        with self.assertRaisesRegex(ValueError, "local database"):
            self.frame.session.check_book_location(r"\\server\share\book.db")

    def test_import_tabs_preserve_edits_and_return_to_fields_on_error(self):
        dialog = self.frame.workflow
        entry = {"date": "2026-12-01", "payee": "Paper Store", "amount": "-20.00"}
        entries = field("entries", "Categories and labels", [entry], kind="import", options=["Supplies"])
        rows = table(["Payee", "Amount"], [["Paper Store", "-20.00"]])
        dialog.present(form("Import Preview", "imports.review", [entries], table=rows))
        fields = self.narrow_fields()
        fields.first_control.SetValue("Supplies")
        dialog.import_tabs.SetSelection(1)
        self.assertTrue(dialog.results.IsShownOnScreen())
        self.assertFalse(fields.IsShownOnScreen())
        dialog.show_error("Check the destination account.")
        self.assertTrue(fields.IsShownOnScreen())
        self.assertEqual(fields.inputs["entries"]()[0]["category"], "Supplies")
        self.frame.cancel_workflow()

    def test_split_category_survives_switching_destinations(self):
        dialog = self.frame.workflow
        destinations = [choice("", "Category"), choice("1", "Savings")]
        lines = field("lines", "Allocations", [{"category": "Supplies", "amount": "10"}], kind="split",
            options=["Supplies"], accounts=destinations)
        dialog.present(form("Transaction Split", "ledger.split", [lines]))
        fields = self.narrow_fields()
        account = next(child for child in fields.GetChildren() if isinstance(child, wx.Choice))
        for index, expected in ((1, ""), (0, "Supplies")):
            account.SetSelection(index)
            event = wx.CommandEvent(wx.wxEVT_CHOICE, account.GetId())
            event.SetInt(index)
            event.SetEventObject(account)
            account.GetEventHandler().ProcessEvent(event)
            self.assertEqual(fields.inputs["lines"]()[0]["category"], expected)

        self.frame.cancel_workflow()


if __name__ == "__main__":
    unittest.main()
