"""GTK interaction regressions; run with a display or under xvfb-run."""

import tempfile
import unittest
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from asterling_finance.models import TransactionSplit

try:
    import gi

    gi.require_version("Gtk", "4.0")
except (ImportError, ValueError):
    gi = None

Gtk = None
if gi is not None and find_spec("asterling_gtk") is not None:
    from asterling_gtk.app import FinanceApplication
    from asterling_gtk.ledger import LedgerWindow
    from asterling_gtk.ledger_table import LedgerEntry
    from asterling_gtk.widgets import date_entry
    from asterling_gtk.workflow import WorkflowWindow
    from gi.repository import Gdk, Gio, GLib, Gtk


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


@unittest.skipIf(Gtk is None, "GTK 4 and the Linux frontend are required")
class GtkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            raise unittest.SkipTest("A display is required; run under xvfb-run")

    def setUp(self):
        # PyGObject sends callback failures to the exception hook instead of raising in the test.
        exception_hook = patch("sys.excepthook")
        unhandled = exception_hook.start()
        self.addCleanup(exception_hook.stop)
        self.addCleanup(unhandled.assert_not_called)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.app = FinanceApplication()
        self.app.set_application_id(f"org.asterling.Finance.Test{uuid4().hex}")
        self.app.set_flags(self.app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
        self.addCleanup(self.app.executor.shutdown)
        self.addCleanup(self.app.session.shutdown)
        self.app.register(None)
        self.app.window = LedgerWindow(self.app)
        self.app.workflow = WorkflowWindow(self.app)
        self.addCleanup(self.app.window.destroy)
        self.addCleanup(self.app.workflow.destroy)
        self.addCleanup(self.app.cancel_filter)
        self.app.request = Mock()
        self.app.lookup_classification = Mock()
        self.app.session.dispatch(
            {"action": "open", "values": {"path": str(Path(self.temporary.name) / "finance.db"), "create": True}}
        )
        response = self.app.session.dispatch(
            {"action": "ledger.account", "values": {"name": "Checking", "type": "Checking", "balance": "0"}}
        )
        self.app.window.update(response, {})

    def test_explicit_startup_database_takes_precedence_over_queued_statement(self):
        directory = Path(self.temporary.name)
        statement, database = directory / "statement.csv", directory / "selected.db"
        self.app.pending = [statement, database]
        self.app._receive({"kind": "commands", "menus": {}}, "commands", {})
        self.app.request.assert_called_once_with("startup", values={"path": str(database)})
        self.assertEqual(self.app.pending, [statement])

    def test_calendar_tracks_typed_dates_and_ignores_incomplete_input(self):
        entry = Gtk.Entry(text="2020-01-10")
        row = date_entry(entry)
        calendar = row.get_last_child().get_popover().get_child()
        entry.set_text("2024-02-20")
        self.assertEqual(calendar.get_date().format("%Y-%m-%d"), "2024-02-20")
        entry.set_text("2024-02-")
        self.assertEqual(calendar.get_date().format("%Y-%m-%d"), "2024-02-20")
        self.assertEqual(entry.get_text(), "2024-02-")
        calendar.select_day(GLib.DateTime.new_local(2024, 2, 29, 12, 0, 0))
        self.assertEqual(entry.get_text(), "2024-02-29")

    def test_calendar_tracks_programmatic_draft_reset(self):
        draft = self.app.window.quick
        draft.fields["date"].set_text("2020-01-10")
        calendar = draft.fields["date"].get_parent().get_last_child().get_popover().get_child()
        draft.clear()
        self.assertEqual(calendar.get_date().format("%Y-%m-%d"), draft.fields["date"].get_text())

    def test_report_form_window_close_uses_its_cancel_action(self):
        self.app.workflow.show_workflow(
            {"kind": "form", "title": "Export Report", "action": "reports.export", "button": "Export",
                "context": {"cancel_action": "reports.return"}}
        )
        self.assertTrue(self.app.workflow._close())
        self.app.request.assert_called_once_with("reports.return")

    def test_escape_dismisses_workflow_but_waits_for_busy_action(self):
        self.app.dismiss = Mock()
        self.app.workflow.show_workflow({"kind": "notice", "title": "Done"})
        self.app.busy = True
        self.assertTrue(self.app.workflow._key_pressed(None, Gdk.KEY_Escape))
        self.app.dismiss.assert_not_called()
        self.app.busy = False
        self.assertTrue(self.app.workflow._key_pressed(None, Gdk.KEY_Escape))
        self.app.dismiss.assert_called_once_with()
        self.assertFalse(self.app.workflow._key_pressed(None, Gdk.KEY_a))

    def test_report_reveals_one_transaction_from_multiple_allocations(self):
        self.app.workflow.show_workflow({
            "kind": "table", "title": "Tax Review Detail",
            "table": {"headers": ["Category"], "rows": [["Expense"], ["Supplies"]], "ids": [1, 1],
                "action": "ledger.reveal"},
        })
        widgets = list(descendants(self.app.workflow))
        table = next(widget for widget in widgets if isinstance(widget, Gtk.ColumnView))
        show_result = next(widget for widget in widgets
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Show in Ledger")
        table.get_model().select_all()
        self.assertTrue(show_result.get_sensitive())
        show_result.emit("clicked")
        self.app.request.assert_called_once_with("ledger.reveal", context={"transaction": 1})

    def test_reconciliation_submit_requires_balanced_selection(self):
        self.app.workflow.show_workflow(
            {
                "kind": "form",
                "title": "Reconcile Account",
                "action": "ledger.commit_reconciliation",
                "button": "Reconcile",
                "context": {},
                "fields": [
                    {"key": "transactions", "label": "Transactions", "kind": "checks", "value": [],
                        "options": [{"value": "1", "label": "Deposit"}], "amounts": {"1": 123}, "target": "123"}
                ],
            }
        )
        self.assertFalse(self.app.workflow.submit_button.get_sensitive())
        self.app.workflow.submit_button.emit("clicked")
        self.app.request.assert_not_called()
        check = next(
            widget
            for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.CheckButton) and widget.get_label() == "Deposit"
        )
        check.set_active(True)
        self.assertTrue(self.app.workflow.submit_button.get_sensitive())
        self.app.workflow._submit()
        self.app.request.assert_called_once_with("ledger.commit_reconciliation",
            {"transactions": ["1"], "_confirmed": True}, {})

    def test_reconciliation_can_select_all_and_clear_selection(self):
        workflow = self.app.workflow
        workflow.show_workflow(
            {
                "kind": "form",
                "title": "Reconcile Account",
                "action": "ledger.commit_reconciliation",
                "button": "Reconcile",
                "context": {},
                "fields": [
                    {"key": "transactions", "label": "Transactions", "kind": "checks", "value": ["1"],
                        "options": [{"value": "1", "label": "Deposit"}, {"value": "2", "label": "Payment"}],
                        "amounts": {"1": 200, "2": -77}, "target": "123"}
                ],
            }
        )
        buttons = {widget.get_label(): widget for widget in descendants(workflow) if isinstance(widget, Gtk.Button)}
        select_all, clear_selection = buttons["Select All"], buttons["Clear Selection"]
        self.assertFalse(workflow.submit_button.get_sensitive())
        self.assertTrue(clear_selection.get_sensitive())

        select_all.emit("clicked")
        self.assertEqual(workflow.inputs["transactions"](), ["1", "2"])
        self.assertEqual(workflow.reconciliation_difference, 0)
        self.assertTrue(workflow.submit_button.get_sensitive())
        self.assertFalse(select_all.get_sensitive())

        clear_selection.emit("clicked")
        self.assertEqual(workflow.inputs["transactions"](), [])
        self.assertEqual(workflow.reconciliation_difference, -123)
        self.assertFalse(workflow.submit_button.get_sensitive())
        self.assertTrue(select_all.get_sensitive())
        self.assertFalse(clear_selection.get_sensitive())
        workflow.submit_button.emit("clicked")
        self.app.request.assert_not_called()

        payment = next(
            widget
            for widget in descendants(workflow)
            if isinstance(widget, Gtk.CheckButton) and widget.get_label() == "Payment"
        )
        payment.set_active(True)
        self.assertEqual(workflow.inputs["transactions"](), ["2"])
        self.assertEqual(workflow.reconciliation_difference, -200)
        select_all.emit("clicked")
        self.assertEqual(workflow.reconciliation_difference, 0)

    def test_split_editor_selects_account_destinations_and_keeps_category_lines(self):
        service = self.app.session.service
        checking = self.app.account
        loan = service.add_account("Mortgage", "Loan", 25_000_000)
        escrow = service.add_account("Escrow", "Savings")
        payment = service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
        response = self.app.session.dispatch({"action": "ledger.split", "context": {"transaction": payment}})
        self.app.workflow.show_workflow(response)
        add = next(
            widget
            for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Add Allocation"
        )
        for _ in range(3):
            add.emit("clicked")

        widgets = list(descendants(self.app.workflow))
        selectors = [widget for widget in widgets if isinstance(widget, Gtk.DropDown)]
        categories = [
            widget
            for widget in widgets
            if isinstance(widget, Gtk.Entry) and widget.get_placeholder_text() == "Category"
        ]
        amounts = [
            widget for widget in widgets if isinstance(widget, Gtk.Entry) and widget.get_placeholder_text() == "Amount"
        ]
        choices = [option["value"] for option in response["fields"][0]["accounts"]]
        selectors[0].set_selected(choices.index(str(loan)))
        selectors[2].set_selected(choices.index(str(escrow)))
        categories[1].set_text("Interest")
        for widget, amount in zip(amounts, ("-700", "-1500", "-300")):
            widget.set_text(amount)

        values = self.app.workflow.inputs["lines"]()
        self.assertEqual([row["account"] for row in values], [str(loan), "", str(escrow)])
        self.app.session.dispatch(
            {"action": "ledger.split", "context": {"transaction": payment}, "values": {"lines": values}}
        )
        self.assertEqual(service.get_account(loan).balance, -24_930_000)
        self.assertEqual(service.get_account(escrow).balance, 30_000)

    def test_split_allocation_disables_direct_deletion_and_state_changes(self):
        service = self.app.session.service
        when = date(2026, 1, 5)
        loan = service.add_account("Mortgage", "Loan", 25_000_000)
        payment = service.add_transaction(self.app.account, when, "Lender", -250_000, "Mortgage Payment")
        fee = service.add_transaction(loan, when, "Service Fee", -500, "Fees")
        service.set_transaction_splits(payment,
            (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
        allocation = next(item.id for item in service.transactions(loan) if item.id != fee)
        window = self.app.window
        window.update(self.app.session.dashboard({"account": loan}), {})
        menus = {command["title"]: action for action, command in window.action_items}
        delete = menus["Delete Selected Transactions…"]
        pending = menus["Mark Selected Pending"]
        void = menus["Void Selected…"]
        cleared = menus["Mark Selected Cleared"]

        window._transactions_selected([allocation])
        self.assertFalse(window.delete.get_sensitive())
        self.assertFalse(delete.get_enabled())
        self.assertFalse(pending.get_enabled())
        self.assertFalse(void.get_enabled())
        self.assertTrue(cleared.get_enabled())
        self.assertTrue(menus["Edit Transaction Split…"].get_enabled())
        self.assertEqual(window.edit.get_label(), "Edit Original Split…")
        window.delete.emit("clicked")
        delete.activate(None)
        self.app.request.assert_not_called()
        window.edit.emit("clicked")
        self.app.request.assert_called_once_with("ledger.edit_transaction",
            context={"transaction": allocation, "inline": True})

        window._transactions_selected([allocation, fee])
        self.assertFalse(window.delete.get_sensitive())
        self.assertFalse(delete.get_enabled())
        self.assertFalse(pending.get_enabled())

        window._transactions_selected([fee])
        self.assertTrue(window.delete.get_sensitive())
        self.assertTrue(delete.get_enabled())
        self.assertTrue(pending.get_enabled())
        self.assertEqual(window.edit.get_label(), "Edit")

    def test_draft_classification_preserves_manual_category_and_labels(self):
        draft = self.app.window.quick
        draft.fields["payee"].set_text("Market")
        draft.fields["debit"].set_text("12.34")
        draft.classify(draft.classification_input(),
            {"category": "Groceries", "labels": "Personal", "has_direction": True})
        draft.fields["category"].set_text("Supplies")
        draft.fields["labels"].set_text("Business")
        draft.fields["payee"].set_text("Other Market")
        draft.classify(draft.classification_input(), {"category": "Food", "labels": "Other", "has_direction": True})
        self.assertEqual(draft.fields["category"].get_text(), "Supplies")
        self.assertEqual(draft.fields["labels"].get_text(), "Business")

    def test_account_switch_preserves_each_quick_entry_draft(self):
        first = self.app.account
        draft = self.app.window.quick
        draft.fields["payee"].set_text("Unsaved payee")
        response = self.app.session.dispatch(
            {"action": "ledger.account", "values": {"name": "Savings", "type": "Savings", "balance": "0"}}
        )
        self.app.window.update(response, {})
        self.assertIsNot(self.app.window.quick, draft)
        self.assertEqual(self.app.window.quick.fields["payee"].get_text(), "")
        self.app.window.update(self.app.session.dashboard({"account": first}), {})
        self.assertIs(self.app.window.quick, draft)
        self.assertEqual(draft.fields["payee"].get_text(), "Unsaved payee")

    def settle(self, milliseconds=180):
        loop = GLib.MainLoop()
        GLib.timeout_add(milliseconds, lambda: loop.quit() or GLib.SOURCE_REMOVE)
        loop.run()

    def populate_ledger(self):
        service = self.app.session.service
        first = service.add_transaction(self.app.account, date(2026, 11, 1), "Market", -7832, "Groceries")
        multiline = service.add_transaction(self.app.account, date(2026, 11, 2), "Imported\nMerchant", 1234567,
            "Other\nIncome", "Memo line one\nMemo line two\nMemo line three", labels=("A\nLabel",))
        self.app.window.update(self.app.session.dashboard({"account": self.app.account}), {})
        self.app.window.present()
        self.settle()
        return first, multiline

    def test_account_and_row_controls_follow_the_ledger_context(self):
        window = self.app.window
        self.assertIs(window.ledger_stack.get_visible_child(), window.account_ledger)
        self.assertTrue(window.new.get_visible())
        self.assertFalse(window.row_actions.get_visible())
        self.assertFalse(window.pagination.get_visible())
        self.assertIs(window.table.quick, window.quick)

        self.populate_ledger()
        self.assertTrue(window.row_actions.get_visible())

        self.app.query = "unknown payee"
        window.update(self.app.session.dashboard({"account": self.app.account, "query": self.app.query}), {})
        self.assertFalse(window.row_actions.get_visible())
        self.assertTrue(window.clear_button.get_visible())
        self.assertIs(window.table.quick, window.quick)

        self.app.query = ""
        window.update(self.app.session.dashboard({"account": self.app.account, "ledger_before": ("1900-01-01", 0)}), {})
        self.assertFalse(window.row_actions.get_visible())
        self.assertTrue(window.newest.get_visible())
        self.assertTrue(window.pagination.get_visible())

        path = str(Path(self.temporary.name) / "empty.db")
        response = self.app.session.dispatch({"action": "open", "values": {"path": path, "create": True}})
        window.update(response, {})
        self.assertIs(window.ledger_stack.get_visible_child(), window.no_accounts)
        self.assertTrue(window.import_button.get_visible())
        self.assertFalse(window.new.get_visible())
        self.assertFalse(window.transfer.get_visible())
        self.assertFalse(window.transaction_form.get_enabled())
        menu_actions = {item["action"]: action for action, item in window.action_items}
        for action in ("ledger.new_transaction", "ledger.transfer", "ledger.reconcile"):
            self.assertFalse(menu_actions[action].get_enabled())

        window.empty_new_account.emit("clicked")
        self.app.request.assert_called_once_with("ledger.account")

    def test_transaction_form_is_available_from_the_transactions_menu_without_rows(self):
        window = self.app.window
        menu = window.menu.get_menu_model()
        transactions = next(
            menu.get_item_link(index, "submenu")
            for index in range(menu.get_n_items())
            if menu.get_item_attribute_value(index, "label", None).get_string() == "Transactions"
        )
        menu_actions = {
            transactions.get_item_attribute_value(index, "action", None).get_string()
            for index in range(transactions.get_n_items())
        }
        self.assertIn("win.new-transaction-form", menu_actions)
        self.assertTrue(window.transaction_form.get_enabled())
        window.transaction_form.activate(None)
        self.app.request.assert_called_once_with("ledger.new_transaction")

    def test_compact_empty_ledgers_keep_entry_and_message_visible(self):
        window = self.app.window
        window.set_default_size(800, 330)
        window.present()
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        for font, query in ((original, ""), (original, "unknown payee"), ("Sans 18", "unknown payee")):
            with self.subTest(font=font, query=query):
                settings.set_property("gtk-font-name", font)
                self.app.query = query
                window.update(self.app.session.dashboard({"account": self.app.account, "query": query}), {})
                self.settle()
                success, entry = window.quick.compute_bounds(window)
                self.assertTrue(success)
                success, empty = window.empty.compute_bounds(window)
                self.assertTrue(success)
                self.assertGreaterEqual(empty.get_y(), entry.get_y() + entry.get_height())
                self.assertLessEqual(empty.get_y() + empty.get_height(), window.get_height())
                success, entry_in_scroll = window.quick.compute_bounds(window.table.scroll)
                self.assertTrue(success)
                self.assertGreaterEqual(entry_in_scroll.get_y(), 0)
                self.assertLessEqual(entry_in_scroll.get_y() + entry_in_scroll.get_height(),
                    window.table.scroll.get_height())
                self.assertEqual(window.clear_button.get_visible(), bool(query))
                window.focus_quick()
                self.settle()
                focus = window.get_focus()
                self.assertIsNotNone(focus)
                payee = window.quick.fields["payee"]
                self.assertTrue(focus is payee or focus.is_ancestor(payee))

    def test_transaction_controls_wait_for_the_selected_account_ledger(self):
        window = self.app.window
        checking = self.app.account
        response = self.app.session.dispatch(
            {"action": "ledger.account", "values": {"name": "Savings", "type": "Savings", "balance": "0"}}
        )
        window.update(response, {})
        self.assertTrue(window.transfer.get_sensitive())
        menu_actions = {item["action"]: action for action, item in window.action_items}
        for key, control in (("ledger.new_transaction", window.new), ("ledger.transfer", window.transfer),
            ("ledger.reconcile", window.reconcile)):
            self.assertEqual(control.get_action_name(), f"win.{menu_actions[key].get_name()}")

        with patch.object(self.app, "filter") as refresh, patch.object(window.table, "focus_editor") as focus:
            window.accounts.select_row(window.account_rows[checking])
            refresh.assert_called_once_with(immediate=True)
            self.assertFalse(window.new.get_sensitive())
            self.assertFalse(window.transfer.get_sensitive())
            self.assertFalse(window.reconcile.get_sensitive())
            self.assertFalse(window.transaction_form.get_enabled())
            window.focus_quick()
            focus.assert_not_called()

        window.update(self.app.session.dashboard({"account": checking}, include_accounts=False), {})
        self.assertTrue(window.new.get_sensitive())
        self.assertTrue(window.transfer.get_sensitive())
        self.assertTrue(window.reconcile.get_sensitive())
        self.assertTrue(window.transaction_form.get_enabled())

    def test_saved_entries_always_have_two_lines_and_keep_full_tooltips(self):
        self.populate_ledger()
        entries = [widget for widget in descendants(self.app.window.table) if isinstance(widget, LedgerEntry)]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].get_height(), entries[1].get_height())
        self.assertAlmostEqual(entries[0].get_height(), 2 * self.app.window.table.layout.line_height, delta=2)
        for entry in entries:
            for widget in entry.labels.values():
                self.assertEqual(widget.get_layout().get_line_count(), 1)
                self.assertNotIn("\n", widget.get_text())

        self.assertEqual(entries[1].labels["payee"].get_tooltip_text(), "Imported\nMerchant")
        self.assertIn("Memo line two", entries[1].labels["memo"].get_tooltip_text())

    def test_editors_match_saved_row_height_and_field_alignment(self):
        first, _ = self.populate_ledger()
        self.begin_edit(first)
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        table = self.app.window.table
        for font in (original, "Sans 18"):
            with self.subTest(font=font):
                settings.set_property("gtk-font-name", font)
                self.settle()
                saved = next(widget for widget in descendants(table) if isinstance(widget, LedgerEntry))
                for editor in (self.app.window.quick, self.app.window.inline):
                    self.assertAlmostEqual(editor.get_height(), saved.get_height(), delta=1)
                    for key in ("date", "payee", "category", "labels", "debit", "credit", "memo"):
                        success, field = editor.fields[key].compute_bounds(table)
                        self.assertTrue(success)
                        success, reference = saved.labels[key].compute_bounds(table)
                        self.assertTrue(success)
                        self.assertAlmostEqual(field.get_x(), reference.get_x(), delta=1)
                        control = editor.fields[key]
                        if key in {"date", "category", "labels"}:
                            control = control.get_parent()

                        success, bounds = control.compute_bounds(table)
                        self.assertTrue(success)
                        self.assertAlmostEqual(bounds.get_width(), reference.get_width(), delta=1)

    def test_columns_align_and_preserve_dates_and_money_at_large_text_and_narrow_sizes(self):
        self.populate_ledger()
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        table = self.app.window.table
        for width, font in ((1230, original), (1000, original), (1000, "Sans 15"), (1230, "Sans 15")):
            with self.subTest(width=width, font=font):
                self.app.window.set_default_size(width, 800)
                settings.set_property("gtk-font-name", font)
                self.settle(300)
                entries = [widget for widget in descendants(table) if isinstance(widget, LedgerEntry)]
                header_widths = [widget.get_width() for widget in table.header.sizers]
                for grid in (self.app.window.quick.grid, *entries):
                    self.assertEqual([widget.get_width() for widget in grid.sizers], header_widths)

                for entry in entries:
                    for key in ("date", "debit", "credit", "balance"):
                        widget = entry.labels[key]
                        self.assertFalse(widget.get_layout().is_ellipsized())
                        self.assertLessEqual(widget.get_layout().get_pixel_size()[0], widget.get_width())

                adjustment = table.scroll.get_hadjustment()
                self.assertLessEqual(adjustment.get_upper(), adjustment.get_page_size() + 1)
                self.assertLessEqual(self.app.window.get_width(), width)

    def test_inline_editor_replaces_selected_entry_and_cancel_restores_it(self):
        first, _ = self.populate_ledger()
        table = self.app.window.table
        table.selection.select_item(0, True)
        self.assertEqual(self.app.selected, [first])
        draft = self.app.window.quick
        draft.fields["payee"].set_text("Unsaved draft")
        self.begin_edit(first)
        self.assertIs(table.rows.get_item(0).editor, self.app.window.inline)
        self.assertTrue(self.app.window.inline.get_mapped())
        self.assertFalse(draft.is_sensitive())
        self.assertEqual(self.app.window.inline.balance.get_text(), "-$78.32")
        self.app.cancel_edit()
        self.settle()
        self.assertIsNone(table.rows.get_item(0).editor)
        self.assertEqual(draft.fields["payee"].get_text(), "Unsaved draft")
        self.assertTrue(draft.is_sensitive())

    def test_category_picker_has_named_options_and_new_transaction_focuses_editor(self):
        self.populate_ledger()
        draft = self.app.window.quick
        draft.set_categories(["Groceries", "Income"])
        draft.fields["category"].set_text("gro")
        draft._category_choices()
        options = [
            widget.get_label() for widget in descendants(draft.category_popover) if isinstance(widget, Gtk.Button)
        ]
        self.assertEqual(options, ["Groceries"])
        self.app.window.focus_quick()
        self.settle()
        focus = self.app.window.get_focus()
        self.assertIsNotNone(focus)
        self.assertTrue(focus is draft.fields["payee"] or focus.is_ancestor(draft.fields["payee"]))

    def test_inline_save_restores_row_and_keeps_the_new_entry_draft(self):
        first, _ = self.populate_ledger()
        draft = self.app.window.quick
        draft.fields["payee"].set_text("Next entry")
        self.begin_edit(first)
        self.app.window.inline.fields["memo"].set_text("Corrected memo")
        self.save_edit()
        self.assertIsNone(self.app.window.inline)
        self.assertEqual(self.app.session.service.get_transaction(first).memo, "Corrected memo")
        self.assertIsNone(self.app.window.table.rows.get_item(0).editor)
        self.assertEqual(draft.fields["payee"].get_text(), "Next entry")
        self.assertTrue(draft.is_sensitive())

    def test_new_entry_can_be_focused_after_scrolling_a_long_ledger(self):
        self.long_ledger()
        self.app.window.table.scroll_to(0)
        self.settle()
        self.app.window.focus_quick()
        self.settle(300)
        draft = self.app.window.quick
        self.assertTrue(draft.get_mapped())
        focus = self.app.window.get_focus()
        self.assertTrue(focus is draft.fields["payee"] or focus.is_ancestor(draft.fields["payee"]))
        adjustment = self.app.window.table.scroll.get_vadjustment()
        self.assertAlmostEqual(adjustment.get_value(), adjustment.get_upper() - adjustment.get_page_size(), delta=2)
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        settings.set_property("gtk-font-name", "Sans 15")
        self.app.window.set_default_size(1000, 700)
        self.settle()
        self.app.window.focus_quick()
        self.settle(300)
        success, rectangle = draft.compute_bounds(self.app.window.table.scroll)
        self.assertTrue(success)
        self.assertGreaterEqual(rectangle.get_y(), 0)
        self.assertLessEqual(rectangle.get_y() + rectangle.get_height(), self.app.window.table.scroll.get_height() + 1)

    def test_opening_a_full_ledger_page_shows_the_latest_entries_and_draft(self):
        service = self.app.session.service
        with service.db.connection.atomic():
            for index in range(250):
                service.add_transaction(self.app.account, date(2026, 11, 1), f"Entry {index}", -100, "Other")

        book = self.app.session.database.backup_to(Path(self.temporary.name) / "full-ledger.db")
        response = self.app.session.dispatch({"action": "open", "values": {"path": str(book)}})
        self.app.window.update(response, {})
        self.app.window.present()
        self.settle(700)
        table = self.app.window.table
        draft = self.app.window.quick
        success, rectangle = draft.compute_bounds(table.scroll)
        self.assertTrue(success)
        self.assertTrue(draft.get_mapped())
        self.assertGreaterEqual(rectangle.get_y(), 0)
        self.assertLessEqual(rectangle.get_y() + rectangle.get_height(), table.scroll.get_height() + 1)
        self.assertTrue(any(isinstance(widget, LedgerEntry) and widget.get_mapped() for widget in descendants(table)))

    def test_navigation_waits_without_polling_until_the_viewport_has_space(self):
        self.long_ledger()
        table = self.app.window.table
        adjustment = table.scroll.get_vadjustment()
        with (patch.object(adjustment, "get_page_size", return_value=0),
            patch.object(table, "_scroll_pending", wraps=table._scroll_pending) as scrolling):
            table.scroll_to(0)
            self.settle(120)
            self.assertEqual(scrolling.call_count, 1)
            self.assertIsNotNone(table.pending_scroll)

            # Only the newest request should run when layout becomes available.
            table.scroll_to(table.rows.get_n_items() - 1)
            self.settle(120)
            self.assertEqual(scrolling.call_count, 2)

        adjustment.notify("page-size")
        self.settle()
        self.assertIsNone(table.pending_scroll)
        self.assertAlmostEqual(adjustment.get_value(), adjustment.get_upper() - adjustment.get_page_size(), delta=2)

    def test_hiding_the_ledger_cancels_navigation_waiting_for_layout(self):
        self.long_ledger()
        table = self.app.window.table
        adjustment = table.scroll.get_vadjustment()
        with patch.object(adjustment, "get_page_size", return_value=0):
            table.scroll_to(0)
            self.settle()
            self.app.window.set_visible(False)
            self.assertIsNone(table.pending_scroll)

        with patch.object(table, "_scroll_pending") as scrolling:
            adjustment.notify("page-size")
            self.settle()
            scrolling.assert_not_called()

    def test_loan_headings_and_typed_amounts_fit_the_shared_columns(self):
        response = self.app.session.dispatch(
            {"action": "ledger.account", "values": {"name": "Mortgage", "type": "Loan", "balance": "100000"}}
        )
        self.app.window.update(response, {})
        self.app.window.present()
        self.settle()
        self.assertEqual([widget.get_text() for widget in self.app.window.table.header_labels[3:5]],
            ["Increase owed", "Payment"])
        draft = self.app.window.quick
        draft.fields["debit"].set_text("123456789.00")
        self.settle()
        table = self.app.window.table
        self.assertGreaterEqual(table.layout.widths[3], table.layout.text_width("123456789.00") + 24)
        self.assertEqual([widget.get_width() for widget in draft.grid.sizers],
            [widget.get_width() for widget in table.header.sizers])

    def long_ledger(self):
        service = self.app.session.service
        with service.db.connection.atomic():
            identities = [
                service.add_transaction(self.app.account, date(2026, 11, 1), f"Entry {index}", -100, "Other")
                for index in range(80)
            ]

        self.app.window.update(self.app.session.dashboard({"account": self.app.account}), {})
        self.app.window.present()
        self.settle()
        return identities

    def begin_edit(self, identity):
        response = self.app.session.dispatch(
            {"action": "ledger.edit_transaction",
                "context": {"account": self.app.account, "transaction": identity, "inline": True}}
        )
        self.app.window.start_edit(response)
        self.settle()

    def save_edit(self):
        self.app.window.inline.submit()
        action, values, context = self.app.request.call_args.args
        response = self.app.session.dispatch(
            {"action": action, "values": values, "context": {"account": self.app.account, **context}}
        )
        self.app.window.update(response, context)
        self.settle()

    def test_a_new_scroll_request_supersedes_delayed_scroll_to_end(self):
        self.long_ledger()
        table = self.app.window.table
        table.scroll_to(table.rows.get_n_items() - 1)
        self.settle(5)
        table.scroll_to(0)
        self.settle()
        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)

    def test_saving_an_old_entry_does_not_jump_to_the_new_entry_row(self):
        identities = self.long_ledger()
        self.begin_edit(identities[0])
        self.app.window.inline.fields["memo"].set_text("Reviewed old entry")
        self.save_edit()
        table = self.app.window.table
        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)
        self.assertIsNotNone(self.app.window.get_focus())

    def test_cancelling_an_edit_restores_money_column_widths(self):
        first, _ = self.populate_ledger()
        table = self.app.window.table
        original = table.layout.widths[:]
        self.begin_edit(first)
        self.app.window.inline.fields["debit"].set_text("12345678901234567890.00")
        self.assertGreater(table.layout.widths[3], original[3])
        self.app.cancel_edit()
        self.settle()
        self.assertEqual(table.layout.widths, original)

    def test_editing_a_large_font_entry_keeps_header_and_editor_aligned(self):
        first, _ = self.populate_ledger()
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        settings.set_property("gtk-font-name", "Sans 18")
        self.app.window.set_default_size(1000, 800)
        self.settle()
        self.begin_edit(first)
        table = self.app.window.table
        self.assertEqual([widget.get_width() for widget in self.app.window.inline.grid.sizers],
            [widget.get_width() for widget in table.header.sizers])

    def test_refreshing_an_ordinary_change_preserves_the_visible_ledger_position(self):
        identities = self.long_ledger()
        table = self.app.window.table
        table.scroll_to(0)
        self.settle()
        self.app.session.service.update_transaction_flags([identities[0]], reviewed=True)
        self.app.window.update(self.app.session.dashboard({"account": self.app.account}), {})
        self.settle()
        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)

    def test_refresh_keeps_a_position_in_the_middle_of_the_ledger(self):
        identities = self.long_ledger()
        table = self.app.window.table
        table.scroll_to(40)
        self.settle()
        position = table.scroll.get_vadjustment().get_value()
        self.assertGreater(position, 100)
        self.app.session.service.update_transaction_flags([identities[40]], reviewed=True)
        self.app.window.update(self.app.session.dashboard({"account": self.app.account}), {})
        self.settle()
        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), position, delta=2)

    def test_escape_cancels_an_edit_after_focus_moves_to_the_ledger(self):
        identities = self.long_ledger()
        self.begin_edit(identities[0])
        table = self.app.window.table
        table.scroll_to(table.rows.get_n_items() - 1)
        table.view.grab_focus()
        self.settle()
        controllers = self.app.window.observe_controllers()
        handled = False
        for index in range(controllers.get_n_items()):
            controller = controllers.get_item(index)
            if isinstance(controller, Gtk.EventControllerKey):
                handled = controller.emit("key-pressed", Gdk.KEY_Escape, 0, Gdk.ModifierType(0)) or handled

        self.assertTrue(handled)
        self.assertIsNone(self.app.window.inline)

    def test_a_new_navigation_request_cancels_pending_editor_focus(self):
        self.long_ledger()
        table = self.app.window.table
        table.focus_editor(self.app.window.quick)
        table.scroll_to(0)
        self.settle()
        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)

    def test_pending_editor_focus_does_not_steal_focus_from_busy_actions_or_dialogs(self):
        self.populate_ledger()
        draft = self.app.window.quick
        with patch.object(draft, "focus_payee") as focus:
            self.app.window.table.focus_editor(draft)
            self.app.window.set_busy(True)
            self.settle()
            focus.assert_not_called()
            self.app.window.set_busy(False)
            self.app.window.table.focus_editor(draft)
            self.app.workflow.show_workflow({"kind": "notice", "title": "Notice"})
            self.settle()
            focus.assert_not_called()

    def test_scroll_fallback_does_not_need_the_new_gtk_scroll_api(self):
        self.long_ledger()
        table = self.app.window.table
        with patch.object(table.view, "scroll_to", None):
            table.focus_row(0)
            self.settle()

        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)
        self.assertIsNotNone(self.app.window.get_focus())


if __name__ == "__main__":
    unittest.main()
