"""GTK interaction regressions; run with a display or under xvfb-run."""

import tempfile
import unittest
from concurrent.futures import Future
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from asterling_finance.database import Database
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
    from asterling_gtk.user_guide import UserGuide, guide_blocks, inline_markup
    from asterling_gtk.widgets import date_entry
    from asterling_gtk.workflow import WorkflowWindow
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


def menu_leaves(model):
    for index in range(model.get_n_items()):
        section = model.get_item_link(index, "section") or model.get_item_link(index, "submenu")
        if section is not None:
            yield from menu_leaves(section)
        else:
            title = model.get_item_attribute_value(index, "label", None)
            action = model.get_item_attribute_value(index, "action", None)
            if title and action:
                yield title.get_string(), action.get_string()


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
        self.addCleanup(self.close_windows)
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

    def close_windows(self):
        window = self.app.window
        popovers = (window.table.context_popover, window.account_menu, window.equity_register.actions.get_popover())
        for popover in popovers:
            if popover.get_visible():
                popover.popdown()

        if any(popover.get_realized() for popover in popovers):
            # Let popover dismissal finish while its parent surface still exists.
            self.settle()

        self.app.workflow.destroy()
        self.app.window.destroy()

    def open_workflow(self, action, **context):
        response = self.app.session.dispatch({"action": action, "context": context})
        self.app._present(response)
        return response

    def submit_workflow(self, **changes):
        workflow = self.app.workflow
        widgets = list(descendants(workflow))
        for spec in workflow.response.get("fields", []):
            if spec["key"] not in changes:
                continue

            value = changes[spec["key"]]
            if spec["kind"] == "toggle":
                next(widget for widget in widgets
                    if isinstance(widget, Gtk.CheckButton) and widget.get_label() == spec["label"]).set_active(value)
                continue

            editor_type = Gtk.DropDown if spec["kind"] == "choice" else Gtk.Entry
            # A table header can have the same text as a field caption.
            control = next(caption.get_mnemonic_widget() for caption in widgets
                if isinstance(caption, Gtk.Label) and caption.get_text() == spec["label"]
                and isinstance(caption.get_mnemonic_widget(), editor_type))
            if spec["kind"] == "choice":
                control.set_selected([item["value"] for item in spec["options"]].index(str(value)))
            else:
                control.set_text(str(value))

        self.app.request.reset_mock()
        workflow._submit()
        self.app.request.assert_called_once()
        action, values, context = self.app.request.call_args.args
        response = self.app.session.dispatch({"action": action, "values": values, "context": context})
        self.app.request.reset_mock()
        self.app._receive(response, action, context)
        if response["kind"] == "refresh":
            self.app.request.assert_called_once()
            call = self.app.request.call_args
            self.assertEqual(call.args, ("dashboard",))
            context = {"account": self.app.account, **call.kwargs["context"]}
            response = self.app.session.dispatch({"action": "dashboard", "context": context})
            self.app._receive(response, "dashboard", context)

        return response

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

    def test_open_database_reveals_file_picker_only_for_other(self):
        view = self.app.session.dispatch({"action": "files.open"})
        self.app.workflow.show_workflow(view)
        widgets = list(descendants(self.app.workflow))
        selection = next(widget for widget in widgets if isinstance(widget, Gtk.DropDown))
        entry = next(widget for widget in widgets if isinstance(widget, Gtk.Entry) and widget.get_activates_default())
        file_field = entry.get_parent().get_parent()
        saved_index = selection.get_selected()
        self.assertFalse(file_field.is_visible())

        selection.set_selected(len(view["fields"][0]["options"]) - 1)
        self.assertTrue(file_field.is_visible())
        entry.set_text("/tmp/Other.db")
        self.app.workflow._submit()
        self.app.request.assert_called_once_with(
            "files.open", {"database": "", "path": "/tmp/Other.db", "_confirmed": True}, {})

        selection.set_selected(saved_index)
        self.assertFalse(file_field.is_visible())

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

    def test_workflow_releases_text_focus_while_busy_and_restores_it_after_an_error(self):
        self.open_workflow("ledger.account")
        workflow = self.app.workflow
        entry = next(widget for widget in descendants(workflow) if isinstance(widget, Gtk.Entry))
        self.assertTrue(entry.grab_focus())
        focus = workflow.get_focus()
        self.assertIsNotNone(focus)
        result = Future()
        with patch.object(self.app.executor, "submit", return_value=result), patch(
            "asterling_gtk.app.report_exception"
        ):
            FinanceApplication.request(self.app, "ledger.account", values={"name": ""})
            self.assertIsNone(workflow.get_focus())
            result.set_exception(ValueError("Account name is required."))
            self.settle()

        self.assertTrue(workflow.error.get_visible())
        self.assertIs(workflow.get_focus(), focus)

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
        selection = table.get_model()
        selection.select_item(0, False)
        selection.select_item(1, False)
        self.assertEqual(selection.get_selection().get_size(), 1)
        self.assertTrue(show_result.get_sensitive())
        show_result.emit("clicked")
        self.app.request.assert_called_once_with("ledger.reveal", context={"transaction": 1})

    def test_property_register_activates_assets_and_linked_events(self):
        self.app.workflow.show_workflow({
            "kind": "table", "title": "Asset Register", "expanded_asset": 5,
            "table": {"headers": ["Asset / Event"], "rows": [["Camera"], ["Acquisition"], ["Note"]],
                "ids": [5, -9, None], "action": "property.toggle", "asset_summaries": {"5": "Fujifilm X-T5"}},
        })
        self.settle()
        widgets = list(descendants(self.app.workflow))
        table = next(widget for widget in widgets if isinstance(widget, Gtk.ColumnView))
        open_row = next(widget for widget in widgets
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Show in Ledger")
        self.assertFalse(open_row.get_visible())
        self.assertIsNone(self.app.workflow.get_default_widget())
        arrow, = [widget for widget in descendants(table) if isinstance(widget, Gtk.Button)
            and widget.get_icon_name() == "pan-down-symbolic" and widget.is_visible()]
        self.assertEqual(arrow.get_icon_name(), "pan-down-symbolic")

        selection = table.get_model()
        summary, = [widget for widget in descendants(table) if isinstance(widget, Gtk.Label)
            and widget.get_label() == "Fujifilm X-T5" and widget.is_visible()]
        self.assertIs(summary.get_parent(), next(widget for widget in descendants(table)
            if isinstance(widget, Gtk.Label) and widget.get_label() == "Camera").get_parent())
        self.assertEqual(selection.get_n_items(), 3)
        selection.select_item(0, False)
        self.assertFalse(open_row.get_visible())
        arrow.emit("clicked")
        self.app.request.assert_called_once_with("property.toggle", context={"transaction": 5})

        self.app.request.reset_mock()
        selection.select_item(2, False)
        self.assertFalse(open_row.get_visible())
        table.emit("activate", 2)
        self.app.request.assert_not_called()

        selection.select_item(1, False)
        self.assertTrue(open_row.get_visible())
        self.assertIs(self.app.workflow.get_default_widget(), open_row)
        open_row.emit("clicked")
        self.app.request.assert_called_once_with("property.toggle", context={"transaction": -9})
        selection.select_item(0, False)
        self.assertIsNone(self.app.workflow.get_default_widget())

    def test_asset_register_scrolls_to_the_selected_asset_after_expanding_it(self):
        rows = [[f"Asset {index}"] for index in range(1, 81)]
        self.app.workflow.show_workflow({
            "kind": "table", "title": "Asset Register", "expanded_asset": 70, "selected_row": 70,
            "table": {"headers": ["Asset / Event"], "rows": [*rows[:70], ["Acquisition"], *rows[70:]],
                "ids": [*range(1, 71), -9, *range(71, 81)], "action": "property.toggle",
                "asset_summaries": {"70": "Camera in the studio"}},
        })
        self.settle()
        table = next(widget for widget in descendants(self.app.workflow) if isinstance(widget, Gtk.ColumnView))
        self.assertEqual(table.get_model().get_selected_item().identity, 70)
        self.assertGreater(table.get_vadjustment().get_value(), 0)

    def test_asset_register_groups_actions_for_the_expanded_asset(self):
        context = {"asset": 5, "from_register": True}
        self.app.workflow.show_workflow({
            "kind": "table", "title": "Asset Register", "expanded_asset": 5, "expanded_asset_name": "Camera",
            "selected_row": 5,
            "table": {"headers": ["Asset / Event"], "rows": [["Camera"], ["Purchase"], ["Desk"]],
                "ids": [5, -9, 7], "action": "property.toggle"},
            "buttons": [
                {"title": "Edit Details…", "action": "property.edit", "context": context, "section": 0},
                {"title": "Record Activity…", "action": "property.activity", "context": context, "section": 1},
                {"title": "Dispose of Asset…", "action": "property.dispose", "context": context, "section": 2},
            ],
        })
        widgets = list(descendants(self.app.workflow))
        table = next(widget for widget in widgets if isinstance(widget, Gtk.ColumnView))
        menu = next(widget for widget in widgets if isinstance(widget, Gtk.MenuButton))
        model = menu.get_menu_model()
        self.assertEqual(model.get_n_items(), 2)
        self.assertTrue(menu.is_visible())
        self.assertTrue(menu.activate_action("asset.command-0", None))
        self.app.request.assert_called_once_with("property.edit", context=context)

        table.get_model().select_item(2, False)
        self.assertFalse(menu.is_visible())
        table.get_model().select_item(1, False)
        self.assertFalse(menu.is_visible())
        table.get_model().select_item(0, False)
        self.assertTrue(menu.is_visible())

    def test_asset_register_transactions_navigate_to_the_latest_ledger(self):
        window, session = self.app.window, self.app.session
        self.open_workflow("ledger.account")
        equipment = self.submit_workflow(name="Equipment", type="Tangible Asset")["account"]
        session.service.business.configure("Studio")
        window.update(session.dashboard({"account": equipment}), {})
        self.open_workflow("equity.register", equity=1)
        self.assertEqual(window.equity_id, 1)

        self.open_workflow("property.register", account=equipment)
        transactions = next(widget for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Account Transactions")
        self.app.request.reset_mock()
        transactions.emit("clicked")
        self.app.request.assert_called_once_with("property.transactions", context={"account": equipment})

        action, = self.app.request.call_args.args
        context = self.app.request.call_args.kwargs["context"]
        response = session.dispatch({"action": action, "context": context})
        with patch.object(window.table, "scroll_to") as scroll:
            self.app._receive(response, action, context)
            scroll.assert_called_once_with(len(response["ledger"]["ids"]))

        self.assertFalse(self.app.workflow.get_visible())
        self.assertIsNone(window.equity_id)
        self.assertIs(window.accounts.get_selected_row(), window.account_rows[equipment])
        self.assertIs(window.ledger_stack.get_visible_child(), window.account_ledger)

    def test_asset_buttons_open_global_and_account_workflows(self):
        window = self.app.window
        self.assertFalse(window.account_assets.get_visible())
        self.assertTrue(window.asset_register.get_visible())
        self.assertTrue(window.new_asset.get_visible())
        self.assertTrue(window.accounts_toggle.get_active())
        self.assertFalse(window.assets_toggle.get_active())
        self.assertEqual(window.account_rows[self.app.account].sidebar_section, "accounts")
        self.assertIs(window.sidebar_asset_register.get_parent(), window.sidebar)
        self.assertTrue(window.sidebar_asset_register.get_next_sibling().has_css_class("sidebar-summary"))

        create = dict(menu_leaves(window.sidebar_asset_add.get_menu_model()))
        self.assertEqual(list(create), ["New Asset…", "New Asset Account…"])
        for title, action, context in (("New Asset…", "property.acquire", {}),
            ("New Asset Account…", "ledger.account", {"asset_account_only": True})):
            self.assertTrue(window.sidebar_asset_add.activate_action(create[title], None))
            self.app.request.assert_called_once_with(action, context=context)
            self.assertFalse(window.assets_toggle.get_active())
            self.app.request.reset_mock()

        self.open_workflow("ledger.account", asset_account_only=True)
        name = "Computer Equipment and Office Displays"
        equipment = self.submit_workflow(name=name, type="Tangible Asset", balance="1234567.89")["account"]
        self.assertEqual(self.app.account, equipment)
        self.assertTrue(window.assets_toggle.get_active())
        row = window.account_rows[equipment]
        self.assertEqual(row.sidebar_section, "assets")
        self.assertIs(window.accounts.get_selected_row(), row)
        self.assertEqual(row.get_tooltip_text(), f"{name} · $1,234,567.89")
        self.assertEqual(row.balance_label.get_text(), "$1,234,567.89")
        self.assertTrue(window.account_assets.get_visible())
        window.assets_toggle.set_active(False)
        self.assertFalse(window.account_rows[equipment].get_child_visible())
        self.assertTrue(window.sidebar_asset_register.get_visible())
        self.assertTrue(window.sidebar_asset_register.get_child_visible())
        for control, action, context in (
            (window.asset_register, "property.register", {"global_register": True}),
            (window.sidebar_asset_register, "property.register", {"global_register": True}),
            (window.new_asset, "property.acquire", {}),
            (window.account_assets, "property.account", {}),
        ):
            with self.subTest(action=action):
                self.assertTrue(control.get_sensitive())
                self.assertTrue(control.activate_action(control.get_action_name(), None))
                self.app.request.assert_called_once_with(action, context=context)
                self.assertFalse(window.assets_toggle.get_active())
                self.app.request.reset_mock()

        window.set_busy(True)
        for control in (window.asset_register, window.sidebar_asset_register, window.new_asset, window.account_assets):
            self.assertFalse(control.get_sensitive())

    def test_wide_sidebar_shows_full_account_name(self):
        self.open_workflow("ledger.account")
        account = self.submit_workflow(name="Emergency Fund", type="Savings", balance="15000")["account"]
        window = self.app.window
        window.present()
        window.book_panes.set_position(370)
        self.settle()
        row = window.account_rows[account]
        self.assertTrue(row.name_label.get_mapped())
        self.assertFalse(row.name_label.get_layout().is_ellipsized())
        self.assertEqual(row.balance_label.get_text(), "$15,000.00")

    def test_sidebar_wraps_a_large_balance_below_the_account_name(self):
        self.open_workflow("ledger.account", asset_account_only=True)
        equipment = self.submit_workflow(name="Computer Equipment and Office Displays", type="Tangible Asset",
            balance="1234567890123456.78")["account"]
        row = self.app.window.account_rows[equipment]
        heading = next(widget for widget in descendants(self.app.window.accounts)
            if isinstance(widget, Gtk.Label) and widget.get_text() == "Tangible Asset")
        self.assertEqual(heading.get_accessible_role(), Gtk.AccessibleRole.HEADING)
        content = row.get_child()
        self.app.window.present()
        self.settle()

        horizontal, vertical = Gtk.Orientation.HORIZONTAL, Gtk.Orientation.VERTICAL
        minimum, _, _, _ = content.measure(horizontal, -1)
        balance_width, _, _, _ = row.balance_label.measure(horizontal, -1)
        self.assertGreaterEqual(minimum, balance_width)
        compact, _, _, _ = content.measure(vertical, minimum)
        wide, _, _, _ = content.measure(vertical, minimum + 160)
        self.assertGreater(compact, wide)
        self.assertEqual(row.balance_label.get_text(), "$1,234,567,890,123,456.78")
        visible, bounds = row.name_label.compute_bounds(row)
        self.assertTrue(visible)
        x = bounds.get_x() + bounds.get_width() / 2
        y = bounds.get_y() + bounds.get_height() / 2
        self.assertIs(row.pick(x, y, Gtk.PickFlags.DEFAULT), row)

    def test_delete_shortcut_confirms_selected_transaction_and_respects_field_focus(self):
        session, window, workflow = self.app.session, self.app.window, self.app.workflow
        bank = self.app.account
        transaction = session.service.add_transaction(bank, date.today(), "Store", -100, "Supplies")
        window.update(session.dashboard({"account": bank}), {})
        window.present()
        self.settle()

        def press_delete(modifiers=Gdk.ModifierType(0)):
            return window._key_pressed(None, Gdk.KEY_Delete, 0, modifiers)

        window.table.view.grab_focus()
        self.assertFalse(press_delete())
        window.table.selection.select_item(0, True)
        self.assertEqual(self.app.selected, [transaction])
        self.assertFalse(press_delete(Gdk.ModifierType.CONTROL_MASK))
        window.search.grab_focus()
        self.assertFalse(press_delete())
        window.accounts.get_selected_row().grab_focus()
        self.assertFalse(press_delete())
        self.app.request.assert_not_called()
        window.table.view.grab_focus()
        self.assertTrue(press_delete())
        self.app.request.assert_called_once_with("ledger.delete_transactions", context={})

        confirmation = self.open_workflow("ledger.delete_transactions", selected=self.app.selected)
        self.assertEqual(confirmation["detail"], "Delete the selected transaction?")
        self.assertEqual(workflow.get_default_widget().get_label(), "Cancel")
        self.assertFalse(press_delete())
        self.app.request.assert_called_once()
        workflow._cancel()
        self.assertEqual(session.service.get_transaction(transaction).payee, "Store")
        self.open_workflow("ledger.delete_transactions", selected=self.app.selected)
        self.submit_workflow()
        self.assertFalse(session.service.transactions(bank))

    def test_linked_asset_removal_from_gtk_preserves_or_deletes_postings(self):
        bank = self.app.account
        self.open_workflow("ledger.account", asset_account_only=True)
        equipment = self.submit_workflow(name="Equipment", type="Tangible Asset")["account"]
        session, window, workflow = self.app.session, self.app.window, self.app.workflow
        service = session.service
        asset = service.property.acquire("Camera", date.today(), "purchase", 2_500,
            account_id=equipment, settlement_account_id=bank)
        payment, = service.transactions(bank)
        receipt = Path(self.temporary.name) / "receipt.txt"
        receipt.write_text("Camera receipt")
        service.add_attachment(payment.id, receipt)
        window.update(session.dashboard({"account": bank}), {})
        window.table.selection.select_item(0, False)
        self.assertEqual(self.app.selected, [payment.id])

        for delete_postings in (False, True):
            with self.subTest(delete_postings=delete_postings):
                self.app.request.reset_mock()
                self.assertTrue(window.delete.activate_action(window.delete.get_action_name(), None))
                self.app.request.assert_called_once_with("ledger.delete_transactions", context={})
                warning = self.open_workflow("ledger.delete_transactions", selected=self.app.selected)
                self.assertEqual(warning["title"], "Linked Asset Activity")
                remove = next(widget for widget in descendants(workflow)
                    if isinstance(widget, Gtk.Button) and widget.get_label() == "Remove Asset…")
                self.app.request.reset_mock()
                remove.emit("clicked")
                self.app.request.assert_called_once()
                call = self.app.request.call_args
                self.open_workflow(*call.args, **call.kwargs["context"])

                self.assertTrue(workflow.submit_button.has_css_class("destructive-action"))
                self.assertEqual(workflow.get_default_widget().get_label(), "Cancel")
                toggle, = [widget for widget in descendants(workflow) if isinstance(widget, Gtk.CheckButton)]
                self.assertFalse(toggle.get_active())
                if delete_postings:
                    toggle.set_active(True)

                self.submit_workflow()
                self.assertFalse(workflow.get_visible())
                self.assertFalse(service.property.snapshots())
                self.assertEqual(bool(service.transactions(bank)), not delete_postings)
                self.assertEqual(bool(service.transactions(equipment)), not delete_postings)
                self.assertEqual(bool(service.list_attachments(payment.id)), not delete_postings)
                self.assertEqual(payment.id in window.details, not delete_postings)

                self.assertEqual(session.dispatch({"action": "files.undo"})["kind"], "refresh")
                window.update(session.dashboard({"account": bank}), {})
                self.assertEqual(service.property.snapshot(asset).asset.name, "Camera")
                self.assertEqual(service.list_attachments(payment.id)[0].file_name, "receipt.txt")
                window.table.selection.select_item(0, False)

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

    def test_personal_asset_activity_and_valuation_can_be_saved_from_gtk(self):
        service = self.app.session.service
        bank = self.app.account
        service.add_transaction(bank, date(2026, 2, 1), "Deposit", 50_000, "Income")
        self.open_workflow("ledger.account")
        response = self.submit_workflow(name="Computer", type="Tangible Asset")
        asset = response["account"]
        self.open_workflow("assets.record", account=asset)
        self.submit_workflow(activity="purchase")
        bought = self.submit_workflow(date="2026-02-02", amount="125", settlement=bank, original_cost="125")
        entry = bought["ledger"]["ids"][0]
        self.assertEqual(service.get_account(bank).balance, 37_500)
        self.assertEqual(service.get_account(asset).balance, 12_500)
        self.assertTrue(bought["ledger"]["details"][0]["asset_transaction"])
        self.open_workflow("assets.details", transaction=entry)
        self.submit_workflow(fair_market_value="150", tax_basis="0")
        self.open_workflow("assets.details", transaction=entry)
        self.assertEqual(self.app.workflow.inputs["fair_market_value"](), "150.00")
        self.assertEqual(self.app.workflow.inputs["tax_basis"](), "0.00")

    def test_account_creation_shows_opening_balance_hints_for_the_selected_type(self):
        self.app.session.service.business.configure("Studio")
        self.open_workflow("ledger.account")
        widgets = list(descendants(self.app.workflow))
        balance = next(widget for widget in widgets if isinstance(widget, Gtk.Label)
            and widget.get_text() == "Opening balance")
        account_type = next(widget for widget in widgets if isinstance(widget, Gtk.DropDown)
            and widget.get_model().get_string(0) == "Checking")
        options = account_type.get_model()
        by_name = {options.get_string(index): index for index in range(options.get_n_items())}
        balance_entry = balance.get_mnemonic_widget()
        balance_group = balance_entry.get_parent()
        hint = balance_entry.get_next_sibling()
        name = next(widget for widget in widgets if isinstance(widget, Gtk.Label)
            and widget.get_text() == "Account name").get_mnemonic_widget()
        focus = self.app.workflow.get_focus()
        self.assertTrue(focus is name or focus.is_ancestor(name))
        self.assertEqual(balance_entry.get_alignment(), 1)
        self.assertIs(self.app.workflow.get_default_widget(), self.app.workflow.submit_button)
        self.assertTrue(balance_group.get_visible())
        self.assertFalse(hint.get_visible())
        account_type.set_selected(by_name["Credit Card"])
        self.assertTrue(hint.get_visible())
        self.assertIn("credit", hint.get_text())
        account_type.set_selected(by_name["Loan"])
        self.assertTrue(hint.get_visible())
        self.assertIn("positive number", hint.get_text())
        self.settle()
        _, name_bounds = name.compute_bounds(self.app.workflow)
        _, balance_bounds = balance_entry.compute_bounds(self.app.workflow)
        self.assertEqual(name_bounds.get_x(), balance_bounds.get_x())
        account_type.set_selected(by_name["Checking"])
        self.assertFalse(hint.get_visible())
        account_type.set_selected(by_name["Loan"])
        account_type.set_selected(by_name["Equity"])
        self.assertFalse(balance_group.get_visible())
        self.assertFalse(hint.get_visible())

    def test_import_category_propagates_to_later_matching_payees_and_directions(self):
        container = Gtk.Box()
        records = [
            {"date": "2026-01-01", "payee": payee, "amount": amount, "category": "Original"}
            for payee, amount in (
                ("Coffee Shop", "-1"), ("  COFFEE  SHOP  ", "-2"), ("Other Shop", "-3"),
                ("Coffee Shop", "4"), ("coffee shop", "-5"),
            )
        ]
        values = self.app.workflow._allocation_editor(container, records, (), importing=True)
        categories = [widget for widget in descendants(container)
            if isinstance(widget, Gtk.Entry) and widget.get_placeholder_text() == "Category"]
        categories[1].set_text("Meals")
        self.assertEqual([row["category"] for row in values()], ["Original", "Meals", "Original", "Original", "Meals"])

    def test_dismissing_opening_import_selects_the_created_account(self):
        self.app.session.service.business.configure("Studio")
        self.open_workflow("equity.register", equity=1)
        self.open_workflow("ledger.account")
        response = self.submit_workflow(name="Card", type="Credit Card", balance="-50", setup="file")
        account = response["account"]
        self.assertEqual(response["action"], "imports.file")
        self.assertIsNotNone(self.app.window.equity_id)
        self.app.query = "older ledger filter"
        self.app.page_context = {"ledger_before": ("2026-01-01", 42)}

        context = {"account": account, "select_ledger": True}
        self.app.workflow._key_pressed(None, Gdk.KEY_Escape)
        self.app.request.assert_called_once_with("dashboard", context=context)
        self.assertEqual(self.app.query, "")
        self.assertEqual(self.app.page_context, {})
        self.assertIsNotNone(self.app.window.equity_id)
        self.app._receive(self.app.session.dashboard(context), "dashboard", context)
        self.assertIsNone(self.app.window.equity_id)
        self.assertEqual(self.app.account, account)
        self.assertEqual(self.app.window.table.layout.headers[3:5], ["Increase owed", "Payment"])

    def test_document_payment_refreshes_after_viewing_lines_and_can_be_reversed_from_the_table(self):
        service = self.app.session.service
        service.business.configure("Studio")
        income = next(name for _, name, role in service.business.category_roles() if role == "income")
        bank = self.app.account
        receivable = service.add_account("Receivables", "Accounts Receivable")
        invoice = service.documents.create("invoice", "INV-1", "Acme", date(2026, 3, 1), date(2026, 3, 31),
            10_000, receivable, income)
        self.open_workflow("documents.payment", document=invoice)
        self.submit_workflow(date="2026-03-20", amount="40")
        self.open_workflow("billing.lines", document=invoice)
        self.app.dismiss()
        self.app.request.assert_called_once_with("dashboard", context={})

        context = {"account": bank}
        self.app._receive(self.app.session.dashboard(context), "dashboard", context)
        detail = self.app.window.details
        payment = next(iter(detail))
        self.assertEqual(detail[payment]["posting_kind"], "document")
        self.assertEqual(self.app.window.account_rows[bank].info["balance"], "$40.00")
        self.assertEqual(self.app.window.account_rows[receivable].info["balance"], "$60.00")
        self.app.window._transactions_selected([payment])
        self.assertFalse(self.app.window.edit.get_sensitive())
        self.assertFalse(self.app.window.delete.get_sensitive())
        self.assertIn("Invoices, Bills", self.app.window.edit.get_tooltip_text())
        self.app.request.reset_mock()
        self.app.window.edit_transaction(payment)
        self.app.request.assert_not_called()

        response = self.open_workflow("settlements.list")
        table = next(widget for widget in descendants(self.app.workflow) if isinstance(widget, Gtk.ColumnView))
        reverse = next(widget for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Reverse Payment…")
        self.assertFalse(reverse.get_sensitive())
        table.get_model().select_item(0, True)
        self.assertTrue(reverse.get_sensitive())
        reverse.emit("clicked")
        identity = response["table"]["ids"][0]
        self.app.request.assert_called_once_with("settlements.reverse", context={"transaction": identity})
        self.open_workflow("settlements.reverse", transaction=identity)
        response = self.submit_workflow(date="2026-03-21", memo="Returned")
        self.assertEqual(response["table"]["ids"], [None])
        self.assertFalse(any(isinstance(widget, Gtk.Button) and widget.get_label() == "Reverse Payment…"
            for widget in descendants(self.app.workflow)))

    def test_personal_journal_opens_posted_sources_and_ignores_opening_rows(self):
        service = self.app.session.service
        bank = self.app.account
        service.add_account("Savings", "Savings", 10_000)
        entry = service.add_transaction(bank, date(2026, 2, 2), "Shop", -500, "Supplies")
        self.open_workflow("reports.run", mode="journal")
        response = self.submit_workflow(start="2026-02-01", end="2026-02-28", opening=True)
        self.assertEqual(response["title"], "General Journal")
        table = next(widget for widget in descendants(self.app.workflow) if isinstance(widget, Gtk.ColumnView))
        open_entry = next(widget for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Open Entry")
        selection = table.get_model()
        selection.select_item(response["table"]["ids"].index(None), True)
        self.assertFalse(open_entry.get_sensitive())
        selection.unselect_all()
        for index, identity in enumerate(response["table"]["ids"]):
            if identity == entry:
                selection.select_item(index, False)

        self.assertTrue(open_entry.get_sensitive())
        self.app.request.reset_mock()
        open_entry.emit("clicked")
        self.app.request.assert_called_once_with("equity.entry", context={"transaction": entry})
        self.assertFalse(service.business.name())

    def test_monthly_budget_workflow_edits_limit_and_reports_the_selected_month(self):
        categories = self.app.window.quick.category_names
        self.assertIn("Groceries", categories)
        self.assertNotIn("Owner Contributions", categories)
        self.assertNotIn("Owner Draws", categories)
        service = self.app.session.service
        service.add_category("Food")
        service.add_transaction(self.app.account, date(2026, 4, 12), "Grocer", -2_500, "Food")

        self.open_workflow("manage.monthly_budget")
        overview = self.submit_workflow(month="2026-04", operation="view")
        self.assertEqual(overview["title"], "Monthly Budget · 2026-04")
        self.assertIn(["Food", "—", "$25.00", "—", "Unbudgeted"], overview["table"]["rows"])

        edit = self.submit_workflow(operation="edit", category="Food")
        self.assertEqual(edit["action"], "manage.budget_limit")
        saved = self.submit_workflow(amount="40.00")
        self.assertIn(["Food", "$40.00", "$25.00", "$15.00", "Within budget"], saved["table"]["rows"])

        self.open_workflow("reports.run", mode="budget")
        report = self.submit_workflow(month="2026-04")
        self.assertEqual(report["title"], "Budget vs. Actual")
        self.assertIn("2026-04", report["detail"])
        self.assertIn(["Food", "$40.00", "$25.00", "$15.00", "Within budget"], report["table"]["rows"])

    def test_equity_sidebar_register_opens_posted_entries_and_reclassifications(self):
        service = self.app.session.service
        service.business.configure("Studio")
        window = self.app.window
        window.update(self.app.session.dashboard({"account": self.app.account}), {})
        bank = self.app.account
        bank_row = window.account_rows[bank]
        draft = window.quick
        draft.fields["payee"].set_text("Unsaved payee")

        window.new_account.emit("clicked")
        self.app.request.assert_called_once_with("ledger.account")
        self.open_workflow("ledger.account")
        self.submit_workflow(name="Partner Capital", type="Equity")
        partner = next(row["id"] for row in service.business.equity_accounts() if row["name"] == "Partner Capital")
        partner_row = window.equity_rows[partner]
        register = window.equity_register
        self.assertIs(window.accounts.get_selected_row(), partner_row)
        self.assertIs(window.ledger_stack.get_visible_child(), register)
        self.assertFalse(self.app.workflow.get_visible())
        self.assertTrue(register.empty.is_ancestor(register.scroll))
        self.assertFalse(window.transaction_form.get_enabled())
        self.assertFalse(window.transfer.get_visible())

        self.open_workflow("equity.cash", equity=partner)
        saved = self.submit_workflow(date="2026-02-10", amount="100")
        self.assertEqual(saved["followup"]["detail"], "Posted balance $100.00")
        self.assertIs(window.account_rows[bank], bank_row)
        self.assertIs(window.equity_rows[partner], partner_row)
        self.assertEqual(bank_row.balance_label.get_text(), "$100.00")
        self.assertEqual(partner_row.balance_label.get_text(), "$100.00")
        self.assertTrue(window.contribution.get_visible())
        window.contribution.emit("clicked")
        self.app.request.assert_called_once_with("assets.owner_contribution", context={"equity": partner})
        self.app.request.reset_mock()
        self.app.invoke({"action": "files.export", "context": {"mode": "current"}})
        self.app.request.assert_called_once_with("equity.export", context={"equity": partner})

        table = register.table
        table.selection.select_item(0, True)
        self.assertEqual(register.open_button.get_label(), "Show in Ledger")
        entry = saved["followup"]["table"]["ids"][0]
        self.app.request.reset_mock()
        self.assertTrue(register._activate_selected(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0)))
        self.app.request.assert_called_once_with("equity.entry", context={"transaction": entry, "equity": partner})
        self.assertTrue(table.selection.unselect_item(0))
        self.app.request.reset_mock()
        self.assertTrue(register._activate_selected(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0)))
        self.app.request.assert_not_called()
        table.emit("activate", 0)
        self.app.request.assert_called_once_with("equity.entry", context={"transaction": entry, "equity": partner})
        self.open_workflow("equity.transfer", equity=partner)
        transferred = self.submit_workflow(date="2026-02-11", amount="30", memo="Reclassify")
        self.assertEqual(transferred["detail"], "Posted balance $70.00")
        window.accounts.select_row(window.equity_rows[1])
        self.app.request.assert_called_once_with("equity.register", context={"equity": 1})
        owner = self.open_workflow("equity.register", equity=1)
        identity = owner["table"]["ids"][-1]
        self.assertLess(identity, 0)
        table.selection.select_item(len(owner["table"]["ids"]) - 1, True)
        self.assertEqual(register.open_button.get_label(), "Open Entry")
        self.app.request.reset_mock()
        register.open_button.emit("clicked")
        self.app.request.assert_called_once_with("equity.entry", context={"transaction": identity, "equity": 1})
        detail = self.open_workflow("equity.entry", transaction=identity, equity=1)
        self.assertEqual(detail["title"], "Equity Reclassification")
        edit, delete = detail["buttons"]
        self.open_workflow(edit["action"], **edit["context"])
        self.assertEqual(self.submit_workflow(amount="35")["detail"], "Posted balance $35.00")
        self.open_workflow(delete["action"], **delete["context"])
        self.assertEqual(self.submit_workflow()["detail"], "Posted balance $0.00")
        self.assertEqual(service.get_account(self.app.account).balance, 10_000)

        window.accounts.select_row(window.account_rows[bank])
        self.assertIs(window.ledger_stack.get_visible_child(), window.account_ledger)
        self.assertIs(window.quick, draft)
        self.assertEqual(draft.fields["payee"].get_text(), "Unsaved payee")
        self.open_workflow("equity.register", equity=partner)
        revealed = self.app.session.dispatch({"action": "equity.entry", "context": {"transaction": entry}})
        self.app._receive(revealed, "equity.entry", {"transaction": entry, "equity": partner})
        self.assertIs(window.ledger_stack.get_visible_child(), window.account_ledger)
        self.assertEqual(self.app.selected, [entry])

    def test_switching_back_from_equity_reapplies_the_ledger_filter_after_posting(self):
        session = self.app.session
        window = self.app.window
        account = self.app.account
        session.service.business.configure("Studio")
        matching = session.service.add_transaction(account, date(2026, 2, 2), "Market", -500, "Groceries")
        window.search.set_text("Market")
        self.app.query = "Market"
        filtered = {"account": account, "query": "Market", "status": "All"}
        window.update(session.dashboard(filtered), {})
        self.open_workflow("equity.register", equity=1)
        self.open_workflow("equity.cash", equity=1)
        self.submit_workflow(date="2026-02-10", amount="100")
        self.assertEqual(len(window.table.data["ids"]), 2)
        window.accounts.select_row(window.account_rows[account])
        self.assertFalse(window.table.data["ids"])
        self.settle()
        self.app.request.assert_called_once_with("ledger")
        self.app._receive(session.dashboard(filtered, include_accounts=False), "ledger", filtered)
        self.assertEqual(window.table.data["ids"], [matching])
        self.assertEqual(window.search.get_text(), "Market")

    def test_failed_equity_load_restores_sidebar_selection_and_allows_retry(self):
        session = self.app.session
        window = self.app.window
        session.service.business.configure("Studio")
        window.update(session.dashboard({"account": self.app.account}), {})
        bank = window.account_rows[self.app.account]
        owner = window.equity_rows[1]
        window.accounts.select_row(owner)
        self.app.request.assert_called_once_with("equity.register", context={"equity": 1})
        result = Future()
        result.set_exception(ValueError("Choose an existing equity account."))
        with patch("asterling_gtk.app.report_exception"):
            self.app._complete("equity.register", {"equity": 1}, result)

        self.assertIs(window.accounts.get_selected_row(), bank)
        self.assertIs(window.ledger_stack.get_visible_child(), window.account_ledger)
        self.app.dismiss()
        self.app.request.reset_mock()
        window.accounts.select_row(owner)
        self.app.request.assert_called_once_with("equity.register", context={"equity": 1})

    def test_equity_current_account_actions_do_not_use_the_hidden_bank_ledger(self):
        session = self.app.session
        window = self.app.window
        session.service.business.configure("Studio")
        window.update(session.dashboard({"account": self.app.account}), {})
        self.open_workflow("equity.register", equity=1)
        for action, item in window.action_items:
            mode = item["context"].get("mode")
            if item["action"] == "imports.undo" or (item["action"] == "reports.run" and mode in {"balance", "breakdown"}):
                self.assertEqual(action.get_enabled(), item["context"].get("all", False), item["title"])

        for action, context in (("imports.file", {}), ("reports.run", {"mode": "custom"})):
            result = Future()
            with patch.object(self.app.executor, "submit", return_value=result) as submit:
                FinanceApplication.request(self.app, action, context=context)
                request = submit.call_args.args[1]
                self.assertIsNone(request["context"]["account"])
                result.set_result(session.dispatch(request))

            self.settle()
            self.app.dismiss()

    def test_equity_split_destinations_preserve_renamed_categories_when_reopened(self):
        service = self.app.session.service
        service.business.configure("Studio")
        first = service.business.save_equity_account("First Partner")
        second = service.business.save_equity_account("Second Partner")
        entry = service.add_transaction(self.app.account, date(2026, 2, 10), "Funding", 10_000, "Uncategorized")
        self.open_workflow("ledger.split", transaction=entry)
        add = next(widget for widget in descendants(self.app.workflow)
            if isinstance(widget, Gtk.Button) and widget.get_label() == "Add Allocation")
        add.emit("clicked")
        add.emit("clicked")
        choices = [option["value"] for option in self.app.workflow.response["fields"][0]["accounts"]]
        widgets = list(descendants(self.app.workflow))
        selectors = [widget for widget in widgets if isinstance(widget, Gtk.DropDown)]
        amounts = [widget for widget in widgets
            if isinstance(widget, Gtk.Entry) and widget.get_placeholder_text() == "Amount"]
        for selector, amount, account, value in zip(selectors, amounts, (first, second), ("60", "40")):
            selector.set_selected(choices.index(f"equity:{account}"))
            amount.set_text(value)

        self.submit_workflow()
        service.rename_classification("Category", "Owner Contributions", "Member Funding")
        self.open_workflow("ledger.split", transaction=entry)
        selectors = [widget for widget in descendants(self.app.workflow) if isinstance(widget, Gtk.DropDown)]
        selectors[0].set_selected(choices.index(f"equity:{second}"))
        self.submit_workflow()
        lines = service.transaction_splits(entry)
        self.assertEqual([(line.equity_account_id, line.amount, line.category) for line in lines],
            [(second, 6000, "Member Funding"), (second, 4000, "Member Funding")])
        self.assertEqual(service.get_account(self.app.account).balance, 10_000)

    def test_equity_register_fits_large_text_and_keeps_all_actions_reachable(self):
        service = self.app.session.service
        service.business.configure("Studio")
        partner = service.business.save_equity_account("Partner Capital " * 16)
        window = self.app.window
        window.update(self.app.session.dashboard({"account": self.app.account}), {})
        window.set_default_size(800, 600)
        window.present()
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        for font in ("Sans 18", "Sans 24", "DejaVu Sans 24"):
            with self.subTest(font=font):
                settings.set_property("gtk-font-name", font)
                response = self.open_workflow("equity.register", equity=partner)
                self.settle()
                self.assertLessEqual(window.get_height(), 600)
                self.assertLessEqual(window.get_width(), 800)
                actions = window.equity_register.actions
                self.assertTrue(actions.grab_focus())
                actions.popup()
                self.settle()
                commands = {item["title"]: item for item in response["buttons"] if item["action"] != "equity.register"}
                self.assertEqual(set(dict(menu_leaves(actions.get_menu_model()))), set(commands))
                for title, action in menu_leaves(actions.get_menu_model()):
                    with patch.object(self.app, "invoke") as invoke:
                        self.assertTrue(actions.activate_action(action, None))
                        invoke.assert_called_once_with(commands[title])

                actions.popdown()
                self.settle()

    def test_empty_equity_register_adapts_sidebar_to_font_and_window_size(self):
        window = self.app.window
        session = self.app.session
        session.service.business.configure("Studio")
        window.update(session.dashboard({"account": self.app.account}), {})
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-font-name", settings.get_property("gtk-font-name"))
        orientation = Gtk.Orientation.HORIZONTAL
        register = window.equity_register
        small_font, large_font = "Sans 14", "Sans 24"
        settings.set_property("gtk-font-name", large_font)
        window.present()
        self.open_workflow("equity.register", equity=1)
        self.settle()
        large_register_width = register.measure(orientation, -1)[0]
        surface = window.get_surface()
        wide_surface_width, surface_height = surface.get_width(), surface.get_height()
        wide_width = window.get_width()

        settings.set_property("gtk-font-name", small_font)
        self.settle()
        small_register_width = register.measure(orientation, -1)[0]
        font_width_difference = large_register_width - small_register_width
        self.assertGreater(font_width_difference, 0)
        window.set_default_size(wide_surface_width - font_width_difference, surface_height)
        self.settle()
        narrow_width = window.get_width()
        self.assertLess(narrow_width, wide_width)
        # Put the available register width between the two measured minimums.
        available_register_width = (small_register_width + large_register_width) // 2
        window.sidebar.set_size_request(narrow_width - available_register_width, -1)
        self.settle()
        self.assertTrue(window.sidebar_pane.get_visible())

        for font, sidebar_visible in ((large_font, False), (small_font, True), (large_font, False)):
            with self.subTest(font=font):
                settings.set_property("gtk-font-name", font)
                self.settle()
                self.assertEqual(window.get_width(), narrow_width)
                self.assertEqual(window.sidebar_pane.get_visible(), sidebar_visible)

        # Exercise the surface callback when the scroll adjustment provides no resize notification.
        adjustment = register.scroll.get_hadjustment()
        adjustment.handler_block_by_func(window._adapt_layout)
        try:
            window.set_default_size(wide_surface_width, surface_height)
            self.settle()
        finally:
            adjustment.handler_unblock_by_func(window._adapt_layout)

        self.assertGreater(window.get_width(), narrow_width)
        self.assertTrue(window.sidebar_pane.get_visible())

    def test_equity_register_opens_at_latest_entry_and_pages_back(self):
        session = self.app.session
        session.service.business.configure("Studio")
        session.ledger_page_size = 25
        for index in range(30):
            session.service.add_transaction(self.app.account, date(2026, 2, 10), f"Contribution {index}", 100,
                "Owner Contributions")

        window = self.app.window
        window.update(session.dashboard({"account": self.app.account}), {})
        window.set_default_size(800, 500)
        window.present()
        register = window.equity_register
        adjustment = register.scroll.get_vadjustment()
        latest = self.open_workflow("equity.register", equity=1)
        self.settle()
        self.assertGreater(adjustment.get_upper(), adjustment.get_page_size())
        self.assertAlmostEqual(adjustment.get_value(), adjustment.get_upper() - adjustment.get_page_size())
        older = next(item for item in latest["buttons"] if item["title"] == "Older Entries")
        self.app.request.reset_mock()
        register.pagination.get_last_child().emit("clicked")
        self.app.request.assert_called_once_with("equity.register", context=older["context"])
        previous = self.open_workflow("equity.register", **older["context"])
        self.assertEqual(len(previous["table"]["ids"]), 5)
        self.assertFalse(set(latest["table"]["ids"]) & set(previous["table"]["ids"]))
        self.assertEqual(register.pagination.get_first_child().get_label(), "Newest Entries")

    def test_equity_date_and_amount_columns_expand_with_the_configured_font(self):
        session = self.app.session
        session.service.business.configure("Studio")
        session.service.add_transaction(self.app.account, date(2026, 2, 10), "Contribution", 456_789_123_456_789,
            "Owner Contributions")
        window = self.app.window
        window.update(session.dashboard({"account": self.app.account}), {})
        window.present()
        self.open_workflow("equity.register", equity=1)
        table = window.equity_register.table
        columns = table.get_columns()
        indexes = [table.headers.index(title) for title in ("Date", "Change", "Balance")]
        before = [columns.get_item(index).get_fixed_width() for index in indexes]
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-font-name", settings.get_property("gtk-font-name"))
        settings.set_property("gtk-font-name", "Sans 24")
        self.settle()
        for index, width in zip(indexes, before):
            value = table.rows.get_item(0).cells[index]
            layout = table.create_pango_layout(value)
            layout.set_font_description(Pango.FontDescription.from_string("Sans 24"))
            fixed_width = columns.get_item(index).get_fixed_width()
            self.assertGreater(fixed_width, width)
            self.assertGreaterEqual(fixed_width, layout.get_pixel_size()[0] + 14)

    def test_renaming_equity_refreshes_split_names_under_the_register(self):
        service = self.app.session.service
        bank = self.app.account
        service.business.configure("Studio")
        partner = service.business.save_equity_account("Partner Capital")
        entry = service.add_transaction(bank, date(2026, 2, 10), "Funding", 10_000, "Uncategorized")
        service.set_transaction_splits(entry, (TransactionSplit("", 9_000, equity_account_id=partner),
            TransactionSplit("", 1_000, equity_account_id=1)))
        self.app.window.update(self.app.session.dashboard({"account": bank}), {})
        self.assertIn("Equity: Partner Capital", self.app.window.details[entry]["split_categories"])
        self.open_workflow("equity.account", equity=partner, account=bank)
        self.submit_workflow(name="Member Capital")
        self.assertIn("Equity: Member Capital", self.app.window.details[entry]["split_categories"])
        self.assertEqual(self.app.window.equity_register.name.get_text(), "Member Capital")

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
        pending = menus["Pending"]
        void = menus["Void Selected…"]
        cleared = menus["Cleared"]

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
        self.assertTrue(window.empty_transaction_form.get_visible())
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
        menu_actions = dict(menu_leaves(transactions))
        self.assertEqual(menu_actions["New Transaction…"], "win.new-transaction-form")
        focus_action = menu_actions["Focus Transaction Entry Row"]
        self.assertEqual(self.app.get_accels_for_action(focus_action), ["<Shift><Control>n"])
        self.assertTrue(window.transaction_form.get_enabled())
        window.transaction_form.activate(None)
        self.app.request.assert_called_once_with("ledger.new_transaction")

    def test_quick_add_requires_input_beyond_the_date(self):
        draft = self.app.window.quick
        self.assertFalse(draft.submit_button.get_sensitive())
        draft.fields["date"].set_text("2026-02-02")
        draft.fields["payee"].set_text("  ")
        draft.fields["payee"].emit("activate")
        self.app.request.assert_not_called()
        self.assertFalse(draft.submit_button.get_sensitive())
        draft.fields["payee"].set_text("Market")
        self.assertTrue(draft.submit_button.get_sensitive())
        draft.clear()
        self.assertFalse(draft.submit_button.get_sensitive())

    def test_archived_ledger_offers_restore_in_its_sidebar_menu(self):
        window = self.app.window
        account = self.app.account
        service = self.app.session.service
        service.add_transaction(account, date(2026, 2, 2), "Market", -500, "Groceries")
        service.set_account_archived(account, True)
        window.update(self.app.session.dashboard({"account": account, "show_archived": account}), {})
        window.present()
        self.settle()
        self.assertTrue(window.archived_note.get_visible())
        row = window.account_rows[account]
        self.assertTrue(row.archive_icon.get_visible())
        self.assertEqual(row.get_tooltip_text(), "Checking · Archived · -$5.00")
        self.assertFalse(window.transaction_form.get_enabled())
        self.assertIsNone(window.table.quick)
        self.assertTrue(window._popup_account_menu(window.account_rows[account], 20, 15))
        self.assertEqual(dict(menu_leaves(window.account_menu.get_menu_model())), {
            "Edit Account…": "account.edit", "Restore Account…": "account.archive",
        })
        self.assertTrue(window.account_menu.activate_action("account.archive", None))
        self.app.request.assert_called_once_with("ledger.archive", context={"account": account, "restore": True})
        window.account_menu.popdown()
        self.open_workflow("ledger.archive", account=account, restore=True)
        self.submit_workflow()
        self.assertFalse(window.archived_note.get_visible())
        self.assertFalse(window.account_rows[account].archive_icon.get_visible())
        self.assertTrue(window.transaction_form.get_enabled())

    def test_dashboard_refresh_reuses_status_choices_and_preserves_the_active_filter(self):
        window = self.app.window
        choices = window.status.get_model()
        with patch.object(self.app, "filter") as refresh:
            for status in ("Pending", "Reviewed", "All"):
                with self.subTest(status=status):
                    self.app.status = status
                    response = self.app.session.dashboard({"account": self.app.account, "status": status})
                    window.update(response, {})
                    self.assertIs(window.status.get_model(), choices)
                    self.assertEqual(window.status_text(), status)

            refresh.assert_not_called()

    def test_profit_shortcut_tracks_the_business_preference_without_rebinding_on_refresh(self):
        window = self.app.window
        menu = window.menu.get_menu_model()
        personal_titles = {title for title, _ in menu_leaves(menu)}
        self.assertIn("General Journal…", personal_titles)
        self.assertNotIn("Business Profit & Loss…", personal_titles)
        self.assertNotIn("Add Marketplace Clearing Account…", personal_titles)
        self.assertNotIn("Equity Accounts", personal_titles)
        window.present()
        self.settle()
        business = self.app.session.service.business
        expected_bindings = 0
        expected_shortcut = Gtk.accelerator_parse("<Primary><Shift>r")

        def check_report_menu(enabled):
            # Check the displayed shortcut and dispatch through the menu item.
            item = next(widget for widget in descendants(window.menu)
                if widget.find_property("text") and widget.get_property("text") == "Business Profit & Loss…")
            accelerator = item.get_property("accel")
            self.assertEqual(Gtk.accelerator_parse(accelerator) if accelerator else None,
                expected_shortcut if enabled else None)

            self.app.request.reset_mock()
            item.emit("clicked")
            self.app.request.assert_called_once_with("reports.run", context={"mode": "profit"})

        with patch.object(self.app, "set_accels_for_action", wraps=self.app.set_accels_for_action) as bind:
            for enabled in (False, True, True, False, False, True):
                with self.subTest(enabled=enabled, bindings=expected_bindings):
                    was_business = bool(window.business)
                    business.configure("Test Business", seed_categories=False, default_report=enabled)
                    before = bool(self.app.get_accels_for_action(window.profit_action_name))
                    first_menu_item = window.menu.get_first_child()
                    window.update(self.app.session.dashboard({"account": self.app.account}), {})
                    self.assertIs(window.menu.get_menu_model(), menu)
                    self.assertIn("Equity Accounts", {title for title, _ in menu_leaves(menu)})
                    if was_business and (enabled or not before):
                        self.assertIs(window.menu.get_first_child(), first_menu_item)

                    expected_bindings += before != enabled
                    self.assertEqual(bind.call_count, expected_bindings)
                    shortcuts = self.app.get_accels_for_action(window.profit_action_name)
                    self.assertEqual([Gtk.accelerator_parse(shortcut) for shortcut in shortcuts],
                        [expected_shortcut] if enabled else [])

                    check_report_menu(enabled)

        path = Path(self.temporary.name) / "personal.db"
        response = self.app.session.dispatch({"action": "open", "values": {"path": str(path), "create": True}})
        window.update(response, {})
        self.assertIs(window.menu.get_menu_model(), menu)
        self.assertFalse(self.app.get_accels_for_action(window.profit_action_name))
        self.assertEqual({title for title, _ in menu_leaves(menu)}, personal_titles)

    def test_user_guide_switches_topics_and_formats_lists(self):
        response = self.app.session.dispatch({"action": "manage.manual"})
        self.app.workflow.show_workflow(response)
        guide = next(widget for widget in descendants(self.app.workflow) if isinstance(widget, UserGuide))
        self.assertEqual(guide.navigation.get_selected_row().get_index(), 0)
        guide.navigation.select_row(guide.navigation.get_row_at_index(1))
        texts = [widget.get_text() for widget in descendants(guide.content) if isinstance(widget, Gtk.Label)]
        self.assertEqual(texts[0], "Import a statement")
        self.assertIn("1.", texts)
        self.assertIn("3.", texts)
        self.assertFalse(any(text.startswith("1. Choose") for text in texts))
        self.assertTrue(all(widget.get_selectable() for widget in descendants(guide.content)
            if isinstance(widget, Gtk.Label) and widget.get_text() not in {"1.", "2.", "3."}))
        guide.navigation.select_row(guide.navigation.get_row_at_index(2))
        self.assertIn("•", [widget.get_text() for widget in descendants(guide.content) if isinstance(widget, Gtk.Label)])
        self.assertEqual(guide_blocks("A paragraph\ncontinued.\n\n- One\n- Two"),
            [("", "A paragraph continued."), ("•", "One"), ("•", "Two")])
        self.assertEqual(inline_markup("**Bold** *italic* `<tag>` & text"),
            "<b>Bold</b> <i>italic</i> <tt>&lt;tag&gt;</tt> &amp; text")

    def test_native_about_has_version_and_license_and_is_reused(self):
        from asterling_finance import __version__

        self.app.invoke({"action": "manage.about"})
        about = self.app.window.about
        self.assertIsInstance(about, Gtk.AboutDialog)
        self.assertEqual(about.get_program_name(), "ASterling Finance")
        self.assertEqual(about.get_version(), __version__)
        self.assertEqual(about.get_license_type(), Gtk.License.APACHE_2_0)
        self.assertIsInstance(about.get_logo(), Gdk.Texture)
        self.assertEqual((about.get_logo().get_width(), about.get_logo().get_height()), (128, 128))
        self.assertIs(about.get_transient_for(), self.app.window)
        about.set_visible(False)
        self.app.invoke({"action": "manage.about"})
        self.assertIs(self.app.window.about, about)
        self.app.request.assert_not_called()

    def test_guide_accessibility_roles_are_local_to_headings(self):
        guide = UserGuide([{"title": "A topic", "body": "A paragraph."}])
        heading = guide.content.get_first_child()
        self.assertEqual(heading.get_accessible_role(), Gtk.AccessibleRole.HEADING)
        self.assertEqual(heading.get_next_sibling().get_accessible_role(), Gtk.AccessibleRole.LABEL)
        self.assertEqual(Gtk.Label(label="Unrelated label").get_accessible_role(), Gtk.AccessibleRole.LABEL)

    def test_keyboard_context_menu_targets_focused_unselected_row(self):
        first, second = self.populate_ledger()
        table = self.app.window.table
        table.selection.select_item(0, True)
        table.bound_items[second].get_child().get_parent().grab_focus()
        self.assertTrue(table._context_key(None, Gdk.KEY_Menu, 0, Gdk.ModifierType(0)))
        self.assertEqual(self.app.selected, [second])
        table._close_context()

    def test_context_menu_cancels_delayed_draft_focus(self):
        first, _ = self.populate_ledger()
        table = self.app.window.table
        with patch.object(self.app.window.quick, "focus_payee") as focus:
            table.focus_editor(self.app.window.quick)
            self.assertTrue(table._popup_context(table.bound_items[first], 10, 10))
            self.settle()
            focus.assert_not_called()

        table._close_context()

    def test_context_action_uses_selection_captured_when_opened(self):
        first, second = self.populate_ledger()
        window = self.app.window
        window._transactions_selected([first])
        model, actions = window.transaction_menu(first)
        command = dict(menu_leaves(model))["Mark Reviewed"].split(".", 1)[1]
        window._transactions_selected([second])
        self.app.request.side_effect = lambda action, values=None, context=None: self.app.session.dispatch({
            "action": action, "values": values or {}, "context": context or {}})
        actions.lookup_action(command).activate(None)
        self.app.request.assert_called_once_with("ledger.flags",
            context={"flags": {"reviewed": True}, "selected": [first]})
        self.assertTrue(self.app.session.service.get_transaction(first).is_reviewed)
        self.assertFalse(self.app.session.service.get_transaction(second).is_reviewed)

    def test_busy_ledger_dismisses_its_context_menu(self):
        first, _ = self.populate_ledger()
        table = self.app.window.table
        self.assertTrue(table._popup_context(table.bound_items[first], 10, 10))
        table.set_busy(True)
        self.assertFalse(table.context_popover.get_visible())

    def test_context_action_completes_after_busy_dismisses_the_popover(self):
        first, _ = self.populate_ledger()
        # The regular fixture opens SQLite on this thread; the real app owns it
        # on its worker. Reopen it there before exercising an asynchronous action.
        path = self.app.session.database.path
        self.app.session.close()
        self.app.executor.submit(self.app.session.open, path).result()
        self.addCleanup(lambda: self.app.executor.submit(self.app.session.close).result())
        table = self.app.window.table
        self.assertTrue(table._popup_context(table.bound_items[first], 10, 10))
        popover = table.context_popover
        action = dict(menu_leaves(popover.get_menu_model()))["Mark Reviewed"]
        with patch.object(self.app, "request", FinanceApplication.request.__get__(self.app)):
            self.assertTrue(popover.activate_action(action, None))
            self.assertFalse(table.context_popover.get_visible())
            for _attempt in range(10):
                self.settle(100)
                if not self.app.busy:
                    break

            self.assertFalse(self.app.busy)
            self.assertTrue(self.app.window.details[first]["reviewed"])

        self.assertTrue(self.app.executor.submit(
            lambda: self.app.session.service.get_transaction(first).is_reviewed).result())

    def test_save_feedback_fits_a_narrow_window_with_pagination_and_large_text(self):
        settings = Gtk.Settings.get_default()
        original = settings.get_property("gtk-font-name")
        self.addCleanup(settings.set_property, "gtk-font-name", original)
        settings.set_property("gtk-font-name", "Sans 18")
        self.app.session.ledger_page_size = 2
        identities = self.long_ledger()
        window = self.app.window
        window.set_default_size(900, 600)
        window.update(self.app.session.dashboard({"account": self.app.account,
            "ledger_before": ("2026-11-01", identities[-2])}), {})
        self.settle()
        before = window.get_width()
        window.confirm_transaction(window.table.data["ids"][0])
        self.settle()
        self.assertLessEqual(window.get_width(), before)
        success, bounds = window.save_status.compute_bounds(window)
        self.assertTrue(success)
        self.assertGreaterEqual(bounds.get_x(), 0)
        self.assertLessEqual(bounds.get_x() + bounds.get_width(), window.get_width())

    def test_split_labels_update_in_both_menus_without_changing_action_shortcuts(self):
        first, _ = self.populate_ledger()
        window = self.app.window
        root = window.menu.get_menu_model()
        transactions = root.get_item_link(2, "submenu")
        more = window.more.get_menu_model()
        more_popover = window.more.get_popover()
        window._transactions_selected([first])
        self.assertIn("Split Transaction…", dict(menu_leaves(more)))
        service = self.app.session.service
        service.set_transaction_splits(first,
            (TransactionSplit("Groceries", -4000), TransactionSplit("Household", -3832)))
        window.update(self.app.session.dashboard({"account": self.app.account}), {})
        self.assertIs(window.more.get_menu_model(), more)
        self.assertIs(window.more.get_popover(), more_popover)
        self.assertIn("Edit Split…", dict(menu_leaves(more)))
        self.assertIs(window.menu.get_menu_model(), root)
        self.assertIs(root.get_item_link(2, "submenu"), transactions)
        self.assertIn("Edit Split…", dict(menu_leaves(transactions)))
        self.assertEqual(Gtk.accelerator_parse(self.app.get_accels_for_action("win.transactions-0")[0]),
            Gtk.accelerator_parse("<Primary><Shift>n"))

    def test_transaction_and_asset_commands_use_nested_sections(self):
        first, second = self.populate_ledger()
        window = self.app.window
        root = window.menu.get_menu_model()

        def sections(menu):
            self.assertGreater(menu.get_n_items(), 1)
            submenus = {}
            direct = []
            for index in range(menu.get_n_items()):
                section = menu.get_item_link(index, "section")
                self.assertIsNotNone(section)
                self.assertGreater(section.get_n_items(), 0)
                for position in range(section.get_n_items()):
                    title = section.get_item_attribute_value(position, "label", None).get_string()
                    submenu = section.get_item_link(position, "submenu")
                    if submenu is not None:
                        submenus[title] = dict(menu_leaves(submenu))
                    else:
                        direct.append(title)

            return submenus, direct

        transactions, direct = sections(root.get_item_link(2, "submenu"))
        marking = transactions["Mark Selected Transactions"]
        self.assertEqual(set(marking), {"Cleared", "Not Cleared", "Pending", "Posted", "Reviewed", "Tax-related"})
        self.assertIn("Void Selected…", direct)
        self.assertTrue(set(marking).isdisjoint(direct))
        self.assertIn("Record Asset Activity…", transactions["Assets"])
        self.assertIn("Record as Asset…", transactions["Assets"])
        self.assertIn("Add Attachment…", transactions["Attachments"])
        self.assertNotIn("Invoices and Bills", transactions)

        reports, direct = sections(root.get_item_link(3, "submenu"))
        self.assertEqual(set(reports["Asset Reports"]), {"Asset Register Report…", "Fixed Asset Rollforward…"})
        self.assertIn("Financial Position…", direct)

        window._transactions_selected([first, second])
        more, _ = sections(window.more.get_menu_model())
        self.assertEqual(more["Mark Selected Transactions"], marking)
        self.assertIn("View Related Assets", more["Assets"])
        self.assertNotIn("Record Asset Activity…", more["Assets"])
        reviewed = window.lookup_action(marking["Reviewed"].split(".", 1)[1])
        self.assertTrue(reviewed.get_enabled())
        reviewed.activate(None)
        self.app.request.assert_called_once_with("ledger.flags", context={"flags": {"reviewed": True}})

        window._transactions_selected([first])
        context, _ = window.transaction_menu(first)
        nested, direct = sections(context)
        self.assertIn("Mark Reviewed", nested["Mark Transaction"])
        self.assertIn("Record as Asset…", nested["Assets"])
        self.assertIn("Void…", direct)

    def test_save_confirmation_highlights_only_the_saved_row_and_expires(self):
        first, second = self.populate_ledger()
        window = self.app.window
        window.confirm_transaction(first)
        self.assertTrue(window.save_status.get_visible())
        self.assertEqual(window.save_message.get_text(), "Transaction saved")
        entry = window.table.bound_items[first].get_child().get_first_child()
        other = window.table.bound_items[second].get_child().get_first_child()
        self.assertTrue(entry.has_css_class("ledger-saved"))
        self.assertFalse(other.has_css_class("ledger-saved"))
        window.confirm_transaction(second)
        self.assertFalse(entry.has_css_class("ledger-saved"))
        self.assertTrue(other.has_css_class("ledger-saved"))
        self.settle(2100)
        self.assertIsNone(window.saved_transaction_id)
        self.assertFalse(window.save_status.get_visible())
        self.assertFalse(other.has_css_class("ledger-saved"))

    def test_save_confirmation_waits_for_followup_and_survives_refresh(self):
        first, _ = self.populate_ledger()
        response = self.app.session.dashboard({"account": self.app.account})
        response.update(saved_transaction_id=first, followup={"kind": "notice", "title": "Classify entries"})
        self.app._receive(response, "ledger.new_transaction", {})
        window = self.app.window
        self.assertFalse(window.save_status.get_visible())
        self.assertEqual(window.save_source, 0)
        self.app.dismiss()
        self.assertTrue(window.save_status.get_visible())
        self.assertEqual(window.saved_transaction_id, first)
        self.assertGreater(window.save_source, 0)
        response = self.app.session.dashboard({"account": self.app.account})
        self.app._receive(response, "dashboard", {})
        self.assertTrue(window.save_status.get_visible())

    def test_transfer_refresh_passes_saved_identity_and_undo_clears_confirmation(self):
        first, _ = self.populate_ledger()
        self.app._receive({"kind": "refresh", "saved_transaction_id": first}, "ledger.transfer", {})
        self.app.request.assert_called_once_with("dashboard", context={"after_undo": False,
            "saved_transaction_id": first})
        response = self.app.session.dashboard({"account": self.app.account})
        self.app._receive(response, "dashboard", {"saved_transaction_id": first})
        self.assertEqual(self.app.window.saved_transaction_id, first)
        self.assertTrue(self.app.window.save_status.get_visible())
        self.app._receive({"kind": "refresh"}, "files.undo", {})
        self.assertIsNone(self.app.window.saved_transaction_id)
        self.assertFalse(self.app.window.save_status.get_visible())

    def test_context_menu_preserves_multiselection_and_selects_an_unselected_row(self):
        first, second = self.populate_ledger()
        table = self.app.window.table
        table.selection.select_all()
        self.assertTrue(table._popup_context(table.bound_items[first], 10, 10))
        self.assertEqual(self.app.selected, [first, second])
        self.assertIn("Edit Selected Transactions…", dict(menu_leaves(table.context_popover.get_menu_model())))
        table._close_context()
        table.selection.select_item(0, True)
        self.assertTrue(table._popup_context(table.bound_items[second], 10, 10))
        self.assertEqual(self.app.selected, [second])
        actions = dict(menu_leaves(table.context_popover.get_menu_model()))
        table.context_popover.activate_action(actions["Mark Reviewed"], None)
        self.app.request.assert_called_once_with("ledger.flags",
            context={"flags": {"reviewed": True}, "selected": [second]})
        table._close_context()
        table.view.grab_focus()
        self.assertTrue(table._context_key(None, Gdk.KEY_F10, 0, Gdk.ModifierType.SHIFT_MASK))
        table._close_context()
        self.assertTrue(table._context_key(None, Gdk.KEY_Menu, 0, Gdk.ModifierType(0)))
        table._close_context()
        table.set_busy(True)
        self.assertFalse(table._context_key(None, Gdk.KEY_Menu, 0, Gdk.ModifierType(0)))

    def test_new_and_edited_entries_confirm_but_unchanged_edits_do_not(self):
        window = self.app.window
        values = {"date": "2026-11-01", "payee": "Shop", "debit": "1.00", "category": "Supplies"}
        context = {"account": self.app.account, "quick": True}
        window.quick.fields["payee"].set_text("Shop")
        response = self.app.session.dispatch({"action": "ledger.new_transaction", "values": values,
            "context": context})
        self.app._receive(response, "ledger.new_transaction", context)
        identity = response["saved_transaction_id"]
        self.assertEqual(window.saved_transaction_id, identity)
        self.assertEqual(window.quick.fields["payee"].get_text(), "")
        window.clear_save_confirmation()
        context = {"account": self.app.account, "transaction": identity}
        response = self.app.session.dispatch({"action": "ledger.edit_transaction", "values": values,
            "context": context})
        self.app._receive(response, "ledger.edit_transaction", context)
        self.assertIsNone(window.saved_transaction_id)
        values["memo"] = "Corrected"
        response = self.app.session.dispatch({"action": "ledger.edit_transaction", "values": values,
            "context": context})
        self.app._receive(response, "ledger.edit_transaction", context)
        self.assertEqual(window.saved_transaction_id, identity)

    def test_context_menu_keeps_reconciled_entries_and_split_allocations_protected(self):
        first, _ = self.populate_ledger()
        window = self.app.window
        window._transactions_selected([first])
        window.details[first].update(clearance="reconciled", attachments=0)
        model, actions = window.transaction_menu(first)
        commands = dict(menu_leaves(model))
        for title in ("Mark Cleared", "Mark Pending", "Void…", "Save Attachment As…", "Delete Attachment…"):
            action = commands[title].split(".", 1)[1]
            self.assertFalse(actions.lookup_action(action).get_enabled(), title)

        window.details[first].update(clearance="", split_allocation=True, can_split=True)
        model, actions = window.transaction_menu(first)
        commands = dict(menu_leaves(model))
        self.assertNotIn("Edit Transaction", commands)
        self.assertTrue(actions.lookup_action(commands["Edit Original Split…"].split(".", 1)[1]).get_enabled())
        for title in ("Delete Selected Transactions…", "Mark Pending", "Void…"):
            self.assertFalse(actions.lookup_action(commands[title].split(".", 1)[1]).get_enabled(), title)

    def test_changing_books_or_accounts_and_restoring_clears_saved_feedback(self):
        first, _ = self.populate_ledger()
        window = self.app.window
        window.confirm_transaction(first)
        response = self.app.session.dispatch({"action": "ledger.account", "values": {
            "name": "Savings", "type": "Savings", "balance": "0"}})
        window.update(response, {})
        self.assertIsNone(window.saved_transaction_id)
        window.confirm_transaction(first)
        response = self.app.session.dispatch({"action": "open", "values": {
            "path": str(Path(self.temporary.name) / "another.db"), "create": True}})
        window.update(response, {})
        self.assertIsNone(window.saved_transaction_id)
        window.confirm_transaction(first)
        self.app._receive({"kind": "notice", "title": "Database Restored", "refresh": True}, "files.restore", {})
        self.assertIsNone(window.saved_transaction_id)

    def test_restoring_a_book_without_the_selected_archived_account_reloads_the_sidebar(self):
        session = self.app.session
        window = self.app.window
        account = self.app.account
        session.service.set_account_archived(account, True)
        window.update(session.dashboard({"account": account, "show_archived": account}), {})
        path = Path(self.temporary.name) / "empty-backup.db"
        Database(path).close()
        restored = session.dispatch({"action": "files.restore", "values": {"path": str(path)}})
        self.app._receive(restored, "files.restore", {})
        future = Future()
        request = FinanceApplication.request.__get__(self.app)
        with patch.object(self.app, "request", request), patch.object(
            self.app.executor, "submit", return_value=future
        ) as submit:
            self.app.dismiss()
            payload = submit.call_args.args[1]
            self.assertNotIn("show_archived", payload["context"])
            future.set_result(session.dispatch(payload))
            self.settle()

        self.assertIs(window.ledger_stack.get_visible_child(), window.no_accounts)
        self.assertFalse(window.account_rows)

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
        for key, control in (("ledger.transfer", window.transfer), ("ledger.reconcile", window.reconcile)):
            self.assertEqual(control.get_action_name(), f"win.{menu_actions[key].get_name()}")

        with patch.object(self.app, "filter") as refresh, patch.object(window.table, "focus_editor") as focus:
            window.accounts.select_row(window.account_rows[checking])
            refresh.assert_called_once_with(immediate=True)
            self.assertFalse(menu_actions["ledger.new_transaction"].get_enabled())
            self.assertFalse(window.transfer.get_sensitive())
            self.assertFalse(window.reconcile.get_sensitive())
            self.assertFalse(window.transaction_form.get_enabled())
            window.focus_quick()
            focus.assert_not_called()

        window.update(self.app.session.dashboard({"account": checking}, include_accounts=False), {})
        self.assertTrue(menu_actions["ledger.new_transaction"].get_enabled())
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

    def test_font_metrics_reserve_configured_size_during_font_animation(self):
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-font-name", settings.get_property("gtk-font-name"))
        settings.set_property("gtk-font-name", "Sans 18")
        table = self.app.window.table
        context = table.get_pango_context()
        self.addCleanup(context.set_font_description, context.get_font_description().copy())
        context.set_font_description(Pango.FontDescription.from_string("Sans 10"))
        table.layout.measure()

        sample = table.create_pango_layout("-$123,456.78")
        sample.set_font_description(Pango.FontDescription.from_string("Sans 18"))
        self.assertGreaterEqual(table.layout.text_width("-$123,456.78"), sample.get_pixel_size()[0])
        sample.set_text("Ag", -1)
        self.assertGreaterEqual(table.layout.line_height, sample.get_pixel_size()[1] + 8)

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

    def test_clicking_away_from_an_inline_edit_unlocks_the_ledger_or_offers_to_save(self):
        first, _ = self.populate_ledger()
        window = self.app.window
        self.begin_edit(first)
        controllers = window.observe_controllers()
        click = next(item for index in range(controllers.get_n_items())
            if isinstance(item := controllers.get_item(index), Gtk.GestureClick)
            and item.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)

        def click_widget(widget):
            visible, bounds = widget.compute_bounds(window)
            self.assertTrue(visible)
            click.emit("pressed", 1, bounds.get_x() + bounds.get_width() / 2, bounds.get_y() + bounds.get_height() / 2)
            self.settle()

        editor = window.inline
        click_widget(editor.fields["payee"])
        self.assertIs(window.inline, editor)
        scroll = window.table.scroll
        scroll.set_overlay_scrolling(False)
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.ALWAYS)
        self.settle()
        click_widget(scroll.get_vscrollbar())
        self.assertIs(window.inline, editor)
        for picker in (editor.date_picker, editor.categories):
            picker.popup()
            self.settle()
            self.assertTrue(picker.get_popover().get_visible())
            click_widget(window.accounts)
            self.assertIs(window.inline, editor)
            picker.popdown()
            self.settle()

        click_widget(window.accounts)
        self.assertIsNone(window.inline)
        self.assertIsNone(window.inline_confirmation)
        self.assertTrue(window.accounts.is_sensitive())

        self.begin_edit(first)
        editor = window.inline
        editor.fields["memo"].set_text("Unsaved change")
        click_widget(window.accounts)
        self.assertIs(window.inline, editor)
        self.assertIsNotNone(window.inline_confirmation)
        window.inline_confirmation.response(Gtk.ResponseType.CANCEL)
        self.assertIsNone(window.inline_confirmation)
        self.assertEqual(editor.fields["memo"].get_text(), "Unsaved change")
        click_widget(window.accounts)
        window.inline_confirmation.response(Gtk.ResponseType.REJECT)
        self.assertIsNone(window.inline)
        self.assertTrue(window.accounts.is_sensitive())
        self.assertNotEqual(self.app.session.service.get_transaction(first).memo, "Unsaved change")

    def test_category_picker_has_named_options_and_new_transaction_focuses_editor(self):
        self.populate_ledger()
        window = self.app.window
        draft = window.quick
        draft.set_categories(["Groceries", "Income"])
        field = draft.fields["category"]
        field.set_text("gro")
        popover = draft.categories.get_popover()
        draft.categories.popup()
        self.settle()
        options = [widget for widget in descendants(popover) if isinstance(widget, Gtk.Button)]
        self.assertEqual([widget.get_label() for widget in options], ["Groceries"])
        self.assertEqual(options[0].get_child().get_xalign(), 0)
        scroll = popover.get_child()
        self.assertGreaterEqual(scroll.get_width(), 180)
        self.assertLessEqual(scroll.get_height(), options[0].get_height() + 12)
        self.assertFalse(popover.get_has_arrow())
        positioned, field_bounds = field.compute_bounds(draft.categories)
        self.assertTrue(positioned)
        has_anchor, anchor = popover.get_pointing_to()
        self.assertTrue(has_anchor)
        self.assertAlmostEqual(anchor.x, field_bounds.get_x(), delta=1)
        self.assertIs(window.get_focus(), options[0])
        options[0].emit("clicked")
        self.assertEqual(field.get_text(), "Groceries")
        self.settle()
        self.assertFalse(popover.get_visible())

        draft.categories.popup()
        self.settle()
        options = [widget for widget in descendants(popover) if isinstance(widget, Gtk.Button)]
        self.assertEqual([widget.get_label() for widget in options], ["Groceries", "Income"])
        self.assertIs(window.get_focus(), options[0])
        popover.popdown()
        self.settle()

        draft.categories.popup()
        self.settle()
        self.assertIs(window.get_focus(), options[0])
        popover.popdown()
        self.settle()

        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-font-name", settings.get_property("gtk-font-name"))
        settings.set_property("gtk-font-name", "DejaVu Sans 24")
        field.set_text("No match")
        draft.categories.popup()
        self.settle()
        self.assertLessEqual(popover.get_child().get_width(), 360)
        self.assertIn("No matching categories",
            [widget.get_text() for widget in descendants(popover) if isinstance(widget, Gtk.Label)])
        popover.popdown()
        self.settle()

        window.focus_quick()
        self.settle()
        focus = window.get_focus()
        self.assertIsNotNone(focus)
        self.assertTrue(focus is draft.fields["payee"] or focus.is_ancestor(draft.fields["payee"]))

    def test_transaction_form_lists_other_categories_after_a_selection(self):
        service = self.app.session.service
        for index in range(61):
            service.add_category(f"Category {index:02}")

        service.add_category("Travel")
        self.app.window.present()
        workflow = self.app.workflow
        self.open_workflow("ledger.new_transaction", account=self.app.account)
        caption = next(widget for widget in descendants(workflow)
            if isinstance(widget, Gtk.Label) and widget.get_text() == "Category")
        field = caption.get_mnemonic_widget()
        picker = field.get_next_sibling()
        field.set_text("Travel")
        picker.popup()
        self.settle()
        options = {widget.get_label(): widget for widget in descendants(picker.get_popover())
            if isinstance(widget, Gtk.Button)}
        self.assertIn("Category 00", options)
        self.assertIs(workflow.get_focus(), options["Travel"])
        options["Category 00"].emit("clicked")
        self.assertEqual(field.get_text(), "Category 00")
        self.settle()
        self.assertFalse(picker.get_popover().get_visible())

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
        with patch.object(table.view, "scroll_to", None, create=True):
            table.focus_row(0)
            self.settle()

        self.assertAlmostEqual(table.scroll.get_vadjustment().get_value(), 0, delta=2)
        self.assertIsNotNone(self.app.window.get_focus())


if __name__ == "__main__":
    unittest.main()
