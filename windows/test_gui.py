"""Native Windows GUI integration checks for the wxPython desktop app."""

import ctypes
import sqlite3
import time
import unittest
from contextlib import closing
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import wx

from asterling_finance.desktop.views import choice, field, form, table
from app import MainFrame
from transaction_list import _contrast, _editor_bands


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

    def test_saved_transaction_uses_two_lines_with_one_selection(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        register = self.frame.ledger.table
        self.pump()
        self.assertEqual(register.GetItemCount(), 2)
        first, second = register.lines[0]
        self.assertEqual(first, ("2026-11-20", "GUI Test Customer", "", "", "$25.00", ""))
        self.assertEqual(second[1:3], ("Income", ""))
        self.assertEqual(second[5], "$75.00")
        self.assertEqual(register.GetItemRect(0).height, 2 * register._line_height())
        register.Select(0)
        self.assertEqual(self.frame.selected, register.ids)
        self.assertTrue(self.menu_item("ledger.edit_transaction").IsEnabled())

    def assert_editor_row(self, editor, index):
        register = self.frame.ledger.table
        self.pump(lambda: editor.IsShown())
        row = register.GetItemRect(index)
        origin = register.ClientToScreen(row.GetPosition())
        self.assertEqual(editor.GetScreenRect(), wx.Rect(origin, row.GetSize()))
        self.assertEqual(editor.GetParent(), register)
        self.assertEqual(editor.GetSize().height, 2 * register._line_height())
        self.assertEqual(editor.fields["payee"].GetPosition().x,
            register.widths[0] + editor.FromDIP(3))
        self.assertEqual(editor.fields["category"].GetPosition().x,
            register.widths[0] + editor.FromDIP(3))

        # The editable transaction is two continuous bands, not a set of
        # bordered white boxes. Keep native controls and their keyboard behavior.
        for key, control in editor.fields.items():
            self.assertEqual(control.GetWindowStyleFlag() & wx.BORDER_MASK, wx.BORDER_NONE)
            line = 0 if key in ("date", "payee", "debit", "credit") else 1
            self.assertEqual(control.GetBackgroundColour(), register.editor_backgrounds[line])

        self.assertEqual(editor.balance.GetBackgroundColour(), register.editor_backgrounds[1])

    def test_flat_editor_controls_have_focus_and_accessible_names(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        ledger.edit_transaction(ledger.table.ids[0])
        self.pump(lambda: not self.frame.busy and ledger.inline is not None)
        editor = ledger.inline
        controls = ((editor.calendar, "Choose date"), (editor.submit_button, "Save transaction"),
            (editor.cancel, "Cancel edit"), (editor.fields["payee"], "Payee"),
            (editor.fields["labels"], "Labels (comma separated)"))
        for control, name in controls:
            with self.subTest(name=name):
                control.SetFocus()
                self.pump(lambda: wx.Window.FindFocus() == control)
                self.assertEqual(editor.focused_control_rect(), control.GetRect())
                if hasattr(wx, "Accessible"):
                    self.assertEqual(control.GetAccessible().GetName(0), (wx.ACC_OK, name))

        editor.set_account(True, ledger.categories)
        if hasattr(wx, "Accessible"):
            self.assertEqual(editor.fields["debit"].GetAccessible().GetName(0), (wx.ACC_OK, "Increase owed"))

        # Applying a remembered label hides its button. Focus must land on
        # the label input rather than an invisible button or the register.
        editor.remembered = ["Remembered"]
        editor._update_labels()
        self.assertTrue(editor.apply_labels.IsShown())
        self.assertEqual(editor.apply_labels.GetToolTipText(), "Apply Suggested Labels: Remembered")
        with patch.object(editor.apply_labels, "SetToolTip", wraps=editor.apply_labels.SetToolTip) as tooltip:
            editor._update_labels()
            tooltip.assert_not_called()

        editor.apply_labels.SetFocus()
        self.pump(lambda: wx.Window.FindFocus() == editor.apply_labels)
        self.assertEqual(editor.focused_control_rect(), editor.apply_labels.GetRect())
        editor._apply_labels(None)
        self.pump(lambda: wx.Window.FindFocus() == editor.fields["labels"])
        self.assertFalse(editor.apply_labels.IsShown())
        self.assertEqual(editor.fields["labels"].GetValue(), "Remembered")
        with patch.object(editor.apply_labels, "SetToolTip", wraps=editor.apply_labels.SetToolTip) as tooltip:
            editor._update_labels()
            tooltip.assert_not_called()

        editor.remembered.append("New label")
        editor._update_labels()
        self.assertTrue(editor.apply_labels.IsShown())
        self.assertEqual(editor.apply_labels.GetToolTipText(), "Apply Suggested Labels: New label")

    def test_editor_palette_preserves_system_contrast(self):
        for background, foreground, highlight in ((wx.WHITE, wx.BLACK, wx.Colour(0, 120, 215)),
                (wx.BLACK, wx.WHITE, wx.Colour(255, 255, 0))):
            with self.subTest(background=background):
                bands = _editor_bands(background, foreground, highlight, False)
                self.assertNotEqual(*bands)
                for color in bands:
                    self.assertGreaterEqual(_contrast(foreground, color), 4.5)

                self.assertEqual(_editor_bands(background, foreground, highlight, True), (background, background))

        # A borderline readable custom theme must not get a lower contrast tint.
        background, foreground = wx.Colour(255, 255, 255), wx.Colour(118, 118, 118)
        self.assertEqual(_editor_bands(background, foreground, wx.BLACK, False), (background, background))

    def test_editor_rows_share_the_ledger_and_edit_in_place(self):
        self.open_book()
        self.create_account_from_form()
        ledger = self.frame.ledger
        register = ledger.table
        self.assertEqual(register.GetItemCount(), 1)
        self.assert_editor_row(ledger.quick, 0)
        self.assertEqual(ledger.quick.balance.GetLabel(), "$50.00")
        # An unchanged editor sync should not rescan the ledger. A changed
        # opening balance must still invalidate the amount measurement.
        with patch.object(register, "_column_values", wraps=register._column_values) as measure:
            register.set_editors(ledger.quick, None)
            measure.assert_not_called()
            previous_width = register._base_widths[5]
            ledger.quick.balance.SetLabel("$99,999,999,999,999.99")
            register.set_editors(ledger.quick, None)
            self.pump(lambda: register._base_widths[5] > previous_width)
            measure.assert_not_called()

        ledger._choose_editor()
        self.pump(lambda: register._base_widths[5] == previous_width)
        self.record_deposit()
        for payee in ("Second", "Third"):
            self.request("ledger.new_transaction", {"date": "2026-11-21", "payee": payee, "credit": "1.00",
                "category": "Income"}, {"quick": True})

        ledger.focus_quick()
        self.assert_editor_row(ledger.quick, 3)

        self.assertEqual(ledger.quick.balance.GetLabel(), "$77.00")
        identity = register.ids[1]
        with patch.object(ledger.quick, "set_row_colors", wraps=ledger.quick.set_row_colors) as style:
            ledger.edit_transaction(identity)
            self.pump(lambda: not self.frame.busy and ledger.inline is not None)
            style.assert_not_called()
            # A theme refresh must still restyle the retained draft.
            register._colors()
            style.assert_called_once()

        self.assert_editor_row(ledger.inline, 1)
        self.assertEqual(ledger.inline.balance.GetLabel(), "$76.00")
        self.assertFalse(ledger.quick.IsEnabled())
        self.assertTrue(ledger.inline.IsEnabled())
        self.assertEqual(register.GetItemCount(), 4)
        if hasattr(wx, "Accessible"):
            accessible = register.GetAccessible()
            self.assertEqual(accessible.GetDefaultAction(2), (wx.ACC_OK, "Continue editing"))
            self.assertEqual(accessible.DoDefaultAction(2), wx.ACC_OK)
            self.assertEqual(accessible.DoDefaultAction(1), wx.ACC_NOT_SUPPORTED)
            self.assertEqual(accessible.DoDefaultAction(4), wx.ACC_NOT_SUPPORTED)

        # A programmatic selection or accessibility request must not move the
        # active transaction while editing.
        register.Select(0)
        self.assertEqual(register.selected_ids(), [identity])
        if hasattr(register, "SetCurrent"):
            self.assertEqual(register.current_index(), 1)

        self.frame.SetSize(self.frame.GetMinSize())
        self.pump()
        self.assert_editor_row(ledger.inline, 1)
        for editor in (ledger.quick, ledger.inline):
            for control in editor.fields.values():
                self.assertGreaterEqual(control.GetSize().height, control.GetBestSize().height)

        with patch.object(ledger.quick, "set_row_colors", wraps=ledger.quick.set_row_colors) as style:
            ledger.cancel_edit()
            self.pump(lambda: ledger.inline is None)
            style.assert_not_called()

        self.assertTrue(ledger.quick.IsEnabled())
        ledger.focus_quick()
        self.assert_editor_row(ledger.quick, 3)

    def test_inline_tab_navigation_skips_disabled_and_hidden_controls(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        ledger.edit_transaction(ledger.table.ids[0])
        self.pump(lambda: not self.frame.busy and ledger.inline is not None)
        editor = ledger.inline

        def next_control(current, expected, *, backward=False):
            event = Mock(spec=["GetKeyCode", "ShiftDown", "ControlDown", "AltDown", "Skip"])
            event.GetKeyCode.return_value = wx.WXK_TAB
            event.ShiftDown.return_value = backward
            event.ControlDown.return_value = event.AltDown.return_value = False
            with patch.object(wx.Window, "FindFocus", return_value=current), patch.object(expected, "SetFocus") as focus:
                editor._key(event)
                focus.assert_called_once()
                event.Skip.assert_not_called()

        next_control(editor.fields["payee"], editor.fields["debit"])
        next_control(editor.fields["debit"], editor.fields["payee"], backward=True)
        next_control(editor.fields["labels"], editor.fields["memo"])
        next_control(editor.fields["memo"], editor.fields["date"])

        # Use the real Windows message loop as well. wx.Yield() alone does not
        # dispatch native keyboard messages. Target only this test's controls.
        post = ctypes.windll.user32.PostMessageW
        post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        post.restype = wintypes.BOOL
        steps = iter((
            (wx.WXK_TAB, 15, lambda: wx.Window.FindFocus() == editor.fields["debit"]),
            (wx.WXK_TAB, 15, lambda: wx.Window.FindFocus() == editor.fields["credit"]),
            (wx.WXK_ESCAPE, 1, lambda: ledger.inline is None),
        ))
        errors = []

        def send():
            try:
                key, scan, done = next(steps)
                focused = wx.Window.FindFocus()
                self.assertIn(focused, editor.fields.values())
                handle = focused.GetHandle()
                self.assertTrue(post(handle, 0x0100, key, (scan << 16) | 1))
                self.assertTrue(post(handle, 0x0101, key, (scan << 16) | 0xc0000001))
                wx.CallLater(20, verify, done, time.monotonic() + 2)
            except StopIteration:
                self.app.ExitMainLoop()
            except Exception as exc:
                errors.append(exc)
                self.app.ExitMainLoop()

        def verify(done, deadline):
            try:
                if done():
                    send()
                elif time.monotonic() < deadline:
                    wx.CallLater(20, verify, done, deadline)
                else:
                    self.fail("Native keyboard input did not reach the inline editor.")
            except Exception as exc:
                errors.append(exc)
                self.app.ExitMainLoop()

        ledger.table.focus_editor(editor)
        self.assertEqual(wx.Window.FindFocus(), editor.fields["payee"])
        wx.CallAfter(send)
        self.app.MainLoop()
        if errors:
            raise errors[0]

    @unittest.skipUnless(hasattr(wx, "Accessible"), "Microsoft Active Accessibility is not available")
    def test_two_line_transaction_exposes_one_accessible_item(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        register = self.frame.ledger.table
        accessible = register.GetAccessible()
        self.assertIsNotNone(accessible)
        self.assertEqual(accessible.GetChildCount(), (wx.ACC_OK, 2))
        self.assertEqual(accessible.GetName(2), (wx.ACC_OK, "New transaction entry"))
        self.assertEqual(accessible.GetDefaultAction(2), (wx.ACC_OK, "Enter transaction"))
        self.assertEqual(accessible.DoDefaultAction(2), wx.ACC_OK)
        self.assertEqual(accessible.GetRole(0), (wx.ACC_OK, wx.ROLE_SYSTEM_LIST))
        self.assertEqual(accessible.GetName(0), (wx.ACC_OK, register.GetName()))
        self.assertEqual(accessible.GetChild(0), (wx.ACC_INVALID_ARG, None))
        self.assertEqual(accessible.GetDefaultAction(0), (wx.ACC_OK, ""))
        self.assertEqual(accessible.DoDefaultAction(0), wx.ACC_NOT_SUPPORTED)
        if not register.HasFocus():
            self.assertEqual(accessible.GetFocus(), (wx.ACC_FALSE, 0, None))

        self.assertEqual(accessible.Navigate(wx.NAVDIR_FIRSTCHILD, 0), (wx.ACC_OK, 1, None))
        self.assertEqual(accessible.Navigate(wx.NAVDIR_LASTCHILD, 0), (wx.ACC_OK, 2, None))
        self.assertEqual(accessible.Navigate(wx.NAVDIR_FIRSTCHILD, 2)[0], wx.ACC_FAIL)
        self.assertEqual(accessible.Navigate(wx.NAVDIR_LEFT, 1)[0], wx.ACC_NOT_IMPLEMENTED)
        self.assertEqual(accessible.Navigate(wx.NAVDIR_NEXT, 1), (wx.ACC_OK, 2, None))
        self.assertEqual(accessible.Navigate(wx.NAVDIR_NEXT, 2)[0], wx.ACC_FAIL)
        for invalid_child in (-1, 3):
            self.assertEqual(accessible.GetRole(invalid_child)[0], wx.ACC_INVALID_ARG)
            self.assertEqual(accessible.GetName(invalid_child)[0], wx.ACC_INVALID_ARG)
            self.assertEqual(accessible.GetState(invalid_child)[0], wx.ACC_INVALID_ARG)
            self.assertEqual(accessible.Select(invalid_child, wx.ACC_SEL_TAKEFOCUS), wx.ACC_INVALID_ARG)

        self.assertEqual(accessible.GetRole(1), (wx.ACC_OK, wx.ROLE_SYSTEM_LISTITEM))
        status, name = accessible.GetName(1)
        self.assertEqual(status, wx.ACC_OK)
        self.assertIn("GUI Test Customer", name)
        self.assertIn("Income", name)
        self.assertIn("Money in: $25.00", name)
        self.assertIn("Running balance: $75.00", name)
        status, location = accessible.GetLocation(1)
        self.assertEqual(status, wx.ACC_OK)
        self.assertFalse(location.IsEmpty())
        self.assertEqual(accessible.DoDefaultAction(1), wx.ACC_OK)
        self.assertEqual(register.selected_ids(), register.ids)
        self.assertEqual(accessible.GetSelections(), (wx.ACC_OK, 1))
        self.assertTrue(accessible.GetState(1)[1] & wx.ACC_STATE_SYSTEM_SELECTED)
        if hasattr(register, "SetCurrent"):
            self.assertEqual(register.current_index(), 0)

        if register.HasFocus():
            self.assertEqual(accessible.GetFocus(), (wx.ACC_OK, 1, None))
        else:
            self.assertEqual(accessible.GetFocus(), (wx.ACC_FALSE, 0, None))

        item_rect = register.GetItemRect(0)
        point = register.ClientToScreen(wx.Point(item_rect.x + 3, item_rect.y + 3))
        self.assertEqual(accessible.HitTest(point), (wx.ACC_OK, 1, None))
        outside = register.ClientToScreen(wx.Point(-2, -2))
        self.assertEqual(accessible.HitTest(outside)[0], wx.ACC_INVALID_ARG)

        self.request("ledger.new_transaction", {"date": "2026-11-21", "payee": "Second", "credit": "1.00",
            "category": "Income"}, {"quick": True})
        self.assertEqual(accessible.GetChildCount(), (wx.ACC_OK, 3))
        for child in (1, 2):
            self.assertEqual(accessible.Select(child, wx.ACC_SEL_ADDSELECTION), wx.ACC_OK)
            self.assertTrue(accessible.GetState(child)[1] & wx.ACC_STATE_SYSTEM_SELECTED)

        register.clear_selection()
        self.assertEqual(accessible.GetSelections(), (wx.ACC_OK, None))
        if hasattr(register, "SetCurrent"):
            register.SetCurrent(0)

        self.assertEqual(accessible.Select(2, wx.ACC_SEL_EXTENDSELECTION), wx.ACC_OK)
        self.assertTrue(register.IsSelected(0))
        self.assertTrue(register.IsSelected(1))
        self.assertEqual(accessible.Select(1, wx.ACC_SEL_TAKESELECTION | wx.ACC_SEL_ADDSELECTION),
            wx.ACC_INVALID_ARG)
        self.assertEqual(accessible.Select(1, 1 << 12), wx.ACC_INVALID_ARG)

        row = ["2026-11-20", "GUI Test Customer", "", "", "$25.00", "$75.00", "", ""]
        detail = self.frame.ledger.details[register.ids[0]]
        with self.frame.ledger._suspend_updates():
            register.load({"ids": list(range(40)), "rows": [row] * 40, "details": [detail] * 40}, [])

        register.ScrollToRow(0)
        self.pump()
        offscreen_state = accessible.GetState(len(register.ids))[1]
        self.assertTrue(offscreen_state & wx.ACC_STATE_SYSTEM_OFFSCREEN)

    def test_credit_card_header_width_survives_account_switches(self):
        self.open_book()
        self.create_account_from_form()
        checking = self.frame.account
        register = self.frame.ledger.table
        self.pump()
        regular_width = register.widths[3]
        self.request("ledger.account", {"name": "Card", "type": "Credit Card", "balance": "0"})
        card = self.frame.account
        self.pump()
        card_width = register.widths[3]
        self.assertEqual(register.headings[3].GetLabel(), "Increase owed")
        self.assertGreaterEqual(card_width, register.headings[3].GetTextExtent("Increase owed").width + register.FromDIP(12))
        for account, width in ((checking, regular_width), (card, card_width)):
            self.request("ledger", context={"account": account})
            self.pump()
            self.assertEqual(register.widths[3], width)

    def test_reload_restores_selection_without_individual_selection_events(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        register = ledger.table
        detail = ledger.details[register.ids[0]]
        identities = list(range(1, 251))
        rows = [["2026-11-20", f"Payee {index}", "", "", "$25.00", "$75.00", "", ""]
            for index in identities]
        payload = {"ids": identities, "rows": rows, "details": [detail] * len(identities)}
        selected = identities[::4]
        events = []

        def selected_event(event):
            events.append(event.GetInt())
            event.Skip()

        register.Bind(wx.EVT_LISTBOX, selected_event)
        with ledger._suspend_updates():
            register.load(payload, selected)
            self.pump()
            self.assertEqual(register.selected_ids(), selected)
            ledger.focus_quick()
            self.assert_editor_row(ledger.quick, len(identities))
            register.ScrollToRow(0)
            self.pump(lambda: not ledger.quick.IsShown())
            register.focus_transaction(selected[2], focus=True)
            register.load(payload, selected, preserve_current=True)
            self.assertEqual(register.selected_ids(), selected)
            self.assertEqual(register.ids[register.current_index()], selected[2])
            self.assertEqual(events, [])

            # The same identities can move to different virtual rows after a refresh.
            reordered = {key: list(reversed(values)) for key, values in payload.items()}
            register.load(reordered, selected, preserve_current=True)
            self.assertEqual(register.selected_ids(), list(reversed(selected)))
            self.assertEqual(register.row_index(identities[0]), len(identities) - 1)
            self.assertEqual(register.row_index(identities[-1]), 0)
            self.assertEqual(register.row_index(0), wx.NOT_FOUND)
            self.assertEqual(register.ids[register.current_index()], selected[2])
            self.assertEqual(events, [])

            register.clear_selection()
            self.assertEqual(register.selected_ids(), [])
            self.assertEqual(len(events), 1)

            # A page with new financial values must invalidate cached measurements.
            old_width = register._base_widths[4]
            rows[0][4] = "$999,999,999,999.99"
            register.load(payload, [])
            self.assertGreater(register._base_widths[4], old_width)
            self.frame.SetSize(self.frame.GetMinSize())
            rows[0][3] = "$99,999,999,999,999,999.99"
            rows[0][5] = "$99,999,999,999,999,999.99"
            register.load(payload, [])
            ledger.focus_quick()
            self.pump()
            for key in ("payee", "category", "labels"):
                self.assertGreaterEqual(ledger.quick.fields[key].GetSize().width, ledger.quick.FromDIP(40))

    def test_inline_edit_undo_and_filter(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        original_status = ledger.table.lines[0][1][3]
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
        self.assertEqual(ledger.table.lines[0][1][3], " · ".join(filter(None, (original_status, "November invoice"))))
        self.request("files.undo")
        self.assertEqual(ledger.table.lines[0][1][3], original_status)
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
        table.EnsureVisible(2)
        self.pump()
        rect = table.GetItemRect(2)
        event = wx.MouseEvent(wx.wxEVT_RIGHT_DOWN)
        event.SetPosition(wx.Point(rect.x + 5, rect.y + rect.height * 3 // 4))
        event.SetEventObject(table)
        with patch.object(self.frame, "popup") as popup:
            table.GetEventHandler().ProcessEvent(event)
            popup.assert_called_once()

        self.assertEqual(table.selected_ids(), [table.ids[2]])
        self.assertEqual(self.frame.selected, table.selected_ids())
        self.assertTrue(edit.IsEnabled())

    def test_clicking_either_line_selects_whole_transaction(self):
        self.open_book()
        self.create_account_from_form()
        self.record_deposit()
        ledger = self.frame.ledger
        for payee in ("Second", "Third", "Fourth"):
            self.request("ledger.new_transaction", {"date": "2026-11-21", "payee": payee, "credit": "1.00",
                "category": "Income"}, {"quick": True})

        register = ledger.table
        register.ScrollToRow(0)
        self.pump()

        def click(index, *, lower=False, control=False, shift=False):
            rect = register.GetItemRect(index)
            event = wx.MouseEvent(wx.wxEVT_LEFT_DOWN)
            event.SetPosition(wx.Point(rect.x + 5, rect.y + rect.height * (3 if lower else 1) // 4))
            event.SetControlDown(control)
            event.SetShiftDown(shift)
            event.SetEventObject(register)
            register.GetEventHandler().ProcessEvent(event)
            self.pump()

        def check(*indices):
            identities = [register.ids[index] for index in indices]
            self.assertEqual(register.selected_ids(), identities)
            self.assertEqual(self.frame.selected, identities)

        click(0)
        check(0)
        click(2, lower=True, control=True)
        check(0, 2)
        click(2, lower=True, control=True)
        check(0)
        click(1, lower=True)
        check(1)
        click(3, lower=True, shift=True)
        check(1, 2, 3)

        def key(code):
            event = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
            event.SetKeyCode(code)
            event.SetEventObject(register)
            register.GetEventHandler().ProcessEvent(event)
            self.pump(lambda: not self.frame.busy)

        key(wx.WXK_UP)
        check(2)
        if hasattr(register, "GetCurrent"):
            self.assertEqual(register.GetCurrent(), 2)

        selected_id = register.ids[2]
        self.request("ledger.new_transaction", {"date": "2026-11-19", "payee": "Earlier", "credit": "1.00",
            "category": "Income"}, {"quick": True})
        self.assertEqual(register.selected_ids(), [selected_id])
        if hasattr(register, "GetCurrent"):
            self.assertEqual(register.ids[register.GetCurrent()], selected_id)

        key(wx.WXK_RETURN)
        self.assertIsNotNone(ledger.inline)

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
