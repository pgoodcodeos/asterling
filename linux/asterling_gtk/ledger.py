from importlib.resources import files

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from asterling_finance import __version__
from asterling_finance.models import ASSET_ACCOUNT_TYPES, TANGIBLE_ASSET

from .equity_register import EquityRegister
from .ledger_table import LedgerTable, POSTING_LABELS
from .menus import command_groups, display_title, property_transaction_available, split_title, transaction_context_groups
from .quick_entry import QuickEntry
from .widgets import button, icon_button, inset, label, scroller

ACCOUNT_TYPE_ORDER = ("Checking", "Savings", "Cash", "Credit Card", "Loan", "Other")
ARCHIVED_SUFFIX = " · Archived"
DEFAULT_SIDEBAR_WIDTH = 250
LEDGER_CSS = """
    .money { font-feature-settings: "tnum"; }
    .book-menu { padding: 1px 0; border-bottom: 1px solid alpha(currentColor, 0.12); }
    .book-menu > item { padding: 3px 4px; border-radius: 5px; }
    popover.menu separator { min-height: 1px; background-color: alpha(currentColor, 0.28); }
    .account-form {
        padding: 16px;
        border-radius: 12px;
        border: 1px solid alpha(currentColor, 0.10);
        background-color: alpha(currentColor, 0.04);
    }
    .account-field-label { padding-top: 6px; font-weight: 500; }
    .account-field-hint { font-size: 0.9em; }
    .ledger-cell { padding: 3px 8px; }
    .ledger-secondary { background-color: alpha(currentColor, 0.035); }
    .ledger-record { border-bottom: 1px solid alpha(currentColor, 0.15); }
    .ledger-header { background-color: alpha(currentColor, 0.045);
                     border-bottom: 1px solid alpha(currentColor, 0.17); }
    .ledger-saved { background-color: alpha(@theme_selected_bg_color, 0.18);
                    box-shadow: inset 3px 0 @theme_selected_bg_color; }
    .ledger-list > row { padding: 0; margin: 0; }
    .book-sidebar { background-color: alpha(currentColor, 0.035); }
    .book-sidebar .navigation-sidebar { background-color: transparent; }
    .book-sidebar .sidebar-account { border-radius: 7px; }
    .book-sidebar .sidebar-account flowboxchild { padding: 0; }
    .book-sidebar .sidebar-account .account-name { font-weight: 500; }
    .book-sidebar .sidebar-account:selected .sidebar-balance { opacity: 1; }
    .book-sidebar .sidebar-group,
    .book-sidebar button.sidebar-section { font-size: 1.1em; }
    .book-sidebar .sidebar-group { font-weight: 600; }
    .book-sidebar .sidebar-create { font-size: 0.9em; }
    .book-sidebar button.sidebar-section {
        font-weight: 700; background: none; border-color: transparent; box-shadow: none;
    }
    .book-sidebar button.sidebar-section:hover { background: alpha(currentColor, 0.07); }
    .sidebar-summary { padding: 10px 12px; border-radius: 9px; background-color: alpha(currentColor, 0.045); }
    .book-toolbar button.flat { border-radius: 7px; }
    .empty-book-icon { color: alpha(currentColor, 0.6); }
    .value-picker > contents { padding: 4px; border-radius: 8px; }
    .value-picker button { min-height: 0; padding: 4px 8px; border-radius: 5px; }
    .value-picker scrollbar.vertical slider { min-height: 16px; }
    .quick-entry { background-color: alpha(@theme_selected_bg_color, 0.08);
                   border-bottom: 1px solid alpha(@theme_selected_bg_color, 0.45); }
    .quick-entry .ledger-secondary { background-color: alpha(@theme_selected_bg_color, 0.05); }
    .quick-entry entry, .quick-entry entry > text {
        min-width: 0; min-height: 0; padding: 0; margin: 0;
        border: none; border-radius: 0; background: transparent;
        box-shadow: none; outline: none;
    }
    .quick-entry entry:focus-within {
        background-color: alpha(@theme_selected_bg_color, 0.12);
        box-shadow: inset 0 -2px @theme_selected_bg_color;
    }
    .quick-entry button.ledger-action, .quick-entry .ledger-picker > button {
        min-width: 0; min-height: 0; padding: 0 2px; margin: 0;
        border: none; border-radius: 0; background: transparent; box-shadow: none;
    }
    .quick-entry button.ledger-action:hover, .quick-entry .ledger-picker > button:hover {
        background-color: alpha(@theme_selected_bg_color, 0.1);
    }
"""


def can_edit_transaction(detail):
    return not (detail["transfer"] or detail.get("posting_kind"))


def can_delete_transaction(detail):
    return detail["clearance"] != "reconciled" and not (detail.get("split_allocation") or detail.get("posting_kind"))


class LedgerWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="ASterling Finance", default_width=1230, default_height=800)
        self.app = app
        self.account_rows = {}
        icons = Gtk.IconTheme.get_for_display(self.get_display())
        self.archive_icon_name = "document-archive-symbolic"
        if not icons.has_icon(self.archive_icon_name):
            self.archive_icon_name = "folder-documents-symbolic"
        self.account_headings = []
        self.equity_rows = {}
        self.equity_heading = None
        self.active_path = None
        self.business = ""
        self.displayed_account = None
        self.displayed_filter = ("", "All")
        self.displayed_page = (None, None)
        self.menus_loaded = False
        self.updating = False
        self.entry_drafts = {}
        self.quick = None
        self.inline = None
        self.inline_confirmation = None
        self.categories = []
        self.details = {}
        self.statuses = ["All"]
        self.older = None
        self.historical = False
        self.action_items = []
        self.menu_sections = {}
        self.transaction_menu_state = None
        self.profit_action_name = None
        self.profit_shortcut_enabled = False
        self.saved_transaction_id = None
        self.save_source = 0
        self.about = None
        self.connect("unmap", lambda *_: self.clear_save_confirmation())
        css = Gtk.CssProvider()
        if hasattr(css, "load_from_string"):
            css.load_from_string(LEDGER_CSS)
        else:
            css.load_from_data(LEDGER_CSS.encode("utf-8"))

        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        header = Gtk.HeaderBar()
        header.add_css_class("book-toolbar")
        self.set_titlebar(header)
        self.sidebar_choice = None
        self.layout_source = 0
        self.sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", active=True,
            tooltip_text="Show or hide the sidebar")
        self.sidebar_toggle.add_css_class("flat")
        self.sidebar_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["Sidebar"])
        header.pack_start(self.sidebar_toggle)
        self.title = label("ASterling Finance")
        self.title.add_css_class("title")
        header.set_title_widget(self.title)
        self.import_button = button("Import…", lambda: app.request("imports.file"))
        self.import_button.set_tooltip_text("Import transactions from a statement file")
        self.transfer = Gtk.Button(label="Transfer…", tooltip_text="Transfer money between accounts")
        header.pack_start(self.import_button)
        header.pack_start(self.transfer)
        self.asset_register = icon_button("view-list-symbolic", "Asset Register")
        self.new_asset = icon_button("list-add-symbolic", "New Asset…")
        header.pack_end(self.new_asset)
        header.pack_end(self.asset_register)
        self.contribution = button("Record Contribution…", lambda: self.equity_register.record_contribution())
        self.contribution.set_tooltip_text("Record a cash, asset, or expensed contribution")
        header.pack_end(self.contribution)

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.menu = Gtk.PopoverMenuBar.new_from_model(Gio.Menu())
        self.menu.add_css_class("book-menu")
        self.root.append(self.menu)
        self.set_child(self.root)
        panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=DEFAULT_SIDEBAR_WIDTH, vexpand=True)
        self.book_stack = Gtk.Stack(hhomogeneous=False, vexpand=True)
        self.welcome = self._welcome()
        self.book_stack.add_child(self.welcome)
        self.book_stack.add_child(panes)
        self.root.append(self.book_stack)
        self.book_panes = panes
        # Hiding the pane keeps the sidebar itself measurable.
        self.sidebar = self._sidebar()
        self.sidebar_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar_pane.add_css_class("book-sidebar")
        self.sidebar_pane.append(self.sidebar)
        self.sidebar_toggle_handler = self.sidebar_toggle.connect("toggled", self._toggle_sidebar)
        self.ledger_stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.no_accounts = self._no_accounts()
        self.account_ledger = self._ledger()
        self.equity_register = EquityRegister(app)
        self.ledger_stack.add_child(self.no_accounts)
        self.ledger_stack.add_child(self.account_ledger)
        self.ledger_stack.add_child(self.equity_register)
        panes.set_start_child(self.sidebar_pane)
        panes.set_end_child(self.ledger_stack)
        panes.set_resize_start_child(False)
        panes.set_shrink_start_child(False)
        self.table.scroll.get_hadjustment().connect("changed", self._adapt_layout)
        self.table.layout.on_resize = self._adapt_layout
        self.equity_register.scroll.get_hadjustment().connect("changed", self._adapt_layout)
        self.connect_after("realize", self._watch_surface_layout)
        self.transaction_form = Gio.SimpleAction.new("new-transaction-form", None)
        self.transaction_form.connect("activate", lambda *_: self.app.request("ledger.new_transaction"))
        self.add_action(self.transaction_form)
        self._update_account_view(update_table=False)
        self._update_ledger_visibility()
        self.set_busy(app.busy)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key_pressed)
        self.add_controller(keys)
        clicks = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY, propagation_phase=Gtk.PropagationPhase.CAPTURE,
            propagation_limit=Gtk.PropagationLimit.SAME_NATIVE)
        clicks.connect("pressed", self._inline_click)
        self.add_controller(clicks)

    def _key_pressed(self, _controller, key, *_):
        if key == Gdk.KEY_Escape and self.inline and not self.app.busy and not self.app.workflow.get_visible():
            self.app.cancel_edit()
            return True

        return False

    def _can_leave_inline_edit(self, editor):
        return (editor is not None and editor is self.inline and self.get_mapped() and not self.app.busy
            and not self.app.workflow.get_visible() and self.inline_confirmation is None and not editor.picker_is_open())

    def _inline_click(self, gesture, _count, x, y):
        editor = self.inline
        if not self._can_leave_inline_edit(editor):
            return

        target = self.pick(x, y, Gtk.PickFlags.INSENSITIVE)
        titlebar = self.get_titlebar()
        toolbar_button = False
        while target is not None:
            if (target is editor or isinstance(target, (Gtk.Scrollbar, Gtk.WindowControls))
                    or (target is titlebar and not toolbar_button)):
                return

            toolbar_button = toolbar_button or isinstance(target, (Gtk.Button, Gtk.MenuButton))
            target = target.get_parent()

        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        # Removing a virtualized row during mouse event propagation can invalidate the event target.
        GLib.idle_add(self._leave_inline_edit, editor)

    def _leave_inline_edit(self, editor):
        if not self._can_leave_inline_edit(editor):
            return GLib.SOURCE_REMOVE

        if not editor.has_unsaved_changes():
            self.app.cancel_edit()
            return GLib.SOURCE_REMOVE

        dialog = Gtk.MessageDialog(transient_for=self, modal=True, destroy_with_parent=True,
            message_type=Gtk.MessageType.QUESTION, text="Save changes to this transaction?")
        dialog.add_button("Keep Editing", Gtk.ResponseType.CANCEL)
        dialog.add_button("Discard Changes", Gtk.ResponseType.REJECT).add_css_class("destructive-action")
        dialog.add_button("Save", Gtk.ResponseType.ACCEPT)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        self.inline_confirmation = dialog

        def respond(window, response):
            self.inline_confirmation = None
            window.destroy()
            if editor is self.inline and not self.app.busy:
                if response == Gtk.ResponseType.ACCEPT:
                    editor.submit()
                elif response == Gtk.ResponseType.REJECT:
                    self.app.cancel_edit()

        dialog.connect("response", respond)
        dialog.present()
        return GLib.SOURCE_REMOVE

    def _toggle_sidebar(self, toggle):
        self.sidebar_choice = toggle.get_active()
        self.sidebar_pane.set_visible(self.sidebar_choice)

    def _watch_surface_layout(self, *_):
        # An empty register can resize without a scroll adjustment change.
        self.get_surface().connect_object("layout", LedgerWindow._adapt_layout, self)

    def _adapt_layout(self, *_):
        if self.active_path and self.get_mapped() and not self.layout_source:
            self.layout_source = GLib.idle_add(self._fit_layout)

    def _fit_layout(self):
        self.layout_source = 0
        if not self.get_mapped():
            return GLib.SOURCE_REMOVE

        self._size_empty_entry()
        if self.sidebar_choice is None:
            visible = self._sidebar_fits()
            if visible != self.sidebar_pane.get_visible():
                with self.sidebar_toggle.handler_block(self.sidebar_toggle_handler):
                    self.sidebar_toggle.set_active(visible)
                self.sidebar_pane.set_visible(visible)

        return GLib.SOURCE_REMOVE

    def _sidebar_fits(self):
        if self.ledger_stack.get_visible_child() is self.no_accounts:
            return True

        orientation = Gtk.Orientation.HORIZONTAL
        sidebar_width = max(DEFAULT_SIDEBAR_WIDTH, self.sidebar.measure(orientation, -1)[0])
        content_width = (self.equity_register.measure(orientation, -1)[0]
            if self.equity_id is not None else self.table.layout.minimum_width + 40)
        return self.get_width() >= sidebar_width + content_width

    def _sidebar(self):
        sidebar = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10))
        sidebar.set_size_request(205, -1)
        self.accounts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.accounts.add_css_class("navigation-sidebar")
        self.accounts.connect("row-selected", self._account_selected)
        self.accounts.connect("row-activated", self._account_activated)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._account_context_key)
        self.accounts.add_controller(keys)

        self.new_account = button("New Account", lambda: self.app.request("ledger.account"), classes=("sidebar-create",))
        self.accounts_toggle, _ = self._sidebar_section("Accounts", self.new_account, expanded=True)
        self.asset_creation_menu = Gio.Menu()
        self.sidebar_asset_add = Gtk.MenuButton(label="Add", menu_model=self.asset_creation_menu,
            tooltip_text="Add a tracked asset or an asset account")
        self.sidebar_asset_add.add_css_class("sidebar-create")
        self.sidebar_asset_add.update_property([Gtk.AccessibleProperty.LABEL], ["Add to Assets"])
        self.assets_toggle, self.assets_heading = self._sidebar_section("Assets", self.sidebar_asset_add, expanded=False)

        self.accounts.set_filter_func(self._sidebar_row_visible)
        account_scroll = scroller(self.accounts)
        account_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar.append(account_scroll)
        self.account_menu = Gtk.PopoverMenu()
        sidebar.append(self.account_menu)

        sidebar.append(Gtk.Separator())
        register_label = Gtk.Box(spacing=7)
        register_label.append(Gtk.Image(icon_name="view-list-symbolic"))
        title = label("Asset Register")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_hexpand(True)
        register_label.append(title)
        self.sidebar_asset_register = Gtk.Button(child=register_label,
            tooltip_text="Browse tracked assets across all accounts")
        self.sidebar_asset_register.update_property([Gtk.AccessibleProperty.LABEL], ["Asset Register"])
        sidebar.append(self.sidebar_asset_register)

        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        summary.add_css_class("sidebar-summary")
        sidebar.append(summary)
        self.totals = {}
        for key, caption in (("assets", "Assets"), ("liabilities", "Liabilities"), ("net", "Net worth")):
            if key == "net":
                summary.append(Gtk.Separator())

            line = Gtk.Box(spacing=5)
            name = label(caption, secondary=key != "net")
            name.set_hexpand(True)
            line.append(name)
            balance = label("")
            balance.add_css_class("money")
            if key == "net":
                balance.add_css_class("heading")

            line.append(balance)
            summary.append(line)
            self.totals[key] = balance

        return sidebar

    def _sidebar_row(self, child, *, section=None, before=None):
        row = Gtk.ListBoxRow(selectable=False, activatable=False)
        row.sidebar_section = section
        row.set_child(inset(child, 6))
        self.accounts.insert(row, before.get_index() if before is not None else -1)
        return row

    def _sidebar_section(self, title, action, *, expanded):
        heading = Gtk.Box(spacing=4)
        caption = Gtk.Box(spacing=6, halign=Gtk.Align.START)
        indicator = Gtk.Image(icon_name="pan-down-symbolic" if expanded else "pan-end-symbolic")
        caption.append(indicator)
        caption.append(label(title))
        toggle = Gtk.ToggleButton(child=caption, active=expanded, hexpand=True)
        toggle.add_css_class("flat")
        toggle.add_css_class("sidebar-section")
        toggle.update_property([Gtk.AccessibleProperty.LABEL], [title])
        heading.append(toggle)
        heading.append(action)
        row = self._sidebar_row(heading)

        def update(*_):
            indicator.set_from_icon_name("pan-down-symbolic" if toggle.get_active() else "pan-end-symbolic")
            was_updating = self.updating
            self.updating = True
            try:
                self.accounts.invalidate_filter()
            finally:
                self.updating = was_updating
            self.sync_sidebar_selection()

        toggle.connect("toggled", update)
        return toggle, row

    def _sidebar_row_visible(self, row):
        if row.sidebar_section == "accounts":
            return self.accounts_toggle.get_active()
        if row.sidebar_section == "assets":
            return self.assets_toggle.get_active()
        return True

    def _welcome(self):
        panel = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER), 16)
        title = label("Welcome to ASterling Finance")
        title.add_css_class("title-2")
        title.set_halign(Gtk.Align.CENTER)
        panel.append(title)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        actions.append(button("New Database…", lambda: self.app.request("files.new"), classes=("suggested-action",)))
        actions.append(button("Open Existing Database…", lambda: self.app.request("files.open")))
        panel.append(actions)
        return panel

    def _no_accounts(self):
        panel = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER), 16)
        icon = Gtk.Image(icon_name="folder-documents-symbolic", pixel_size=32)
        icon.add_css_class("empty-book-icon")
        panel.append(icon)
        title = label("No Accounts")
        title.add_css_class("title-2")
        title.set_xalign(0.5)
        panel.append(title)
        panel.append(label("Create an account or import a statement.", secondary=True))
        self.empty_new_account = button("New Account", lambda: self.app.request("ledger.account"),
            classes=("suggested-action",))
        self.empty_new_account.set_halign(Gtk.Align.CENTER)
        panel.append(self.empty_new_account)
        self.no_accounts_spinner = Gtk.Spinner(halign=Gtk.Align.CENTER)
        panel.append(self.no_accounts_spinner)
        return panel

    def _ledger(self):
        panel = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 15)
        heading = Gtk.Box(spacing=8)
        self.account_name = label("")
        self.account_name.add_css_class("title-2")
        self.account_name.set_ellipsize(3)
        self.account_name.set_hexpand(True)
        heading.append(self.account_name)
        self.balance = label("")
        self.balance.add_css_class("heading")
        heading.append(self.balance)
        self.account_assets = Gtk.Button(label="View Tracked Assets", tooltip_text="Browse individual assets in this account")
        heading.append(self.account_assets)
        self.reconcile = Gtk.Button(label="Reconcile…")
        heading.append(self.reconcile)
        panel.append(heading)
        self.filters = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row = Gtk.Box(spacing=8)
        self.search = Gtk.SearchEntry(placeholder_text="Filter this account", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.app.filter() if not self.updating else None)
        row.append(self.search)
        self.status = Gtk.DropDown.new_from_strings(["All statuses"])
        self.status.connect("notify::selected", lambda *_: self.app.filter() if not self.updating else None)
        row.append(self.status)
        self.filters.append(row)
        self.filter_hint = label("Enter at least 3 characters to filter this account.", secondary=True)
        self.filter_hint.set_visible(False)
        self.filters.append(self.filter_hint)
        panel.append(self.filters)
        self.table = LedgerTable(on_activate=self.edit_transaction, on_select=self._transactions_selected,
            on_context=self.transaction_menu)
        self.empty = inset(
            Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                vexpand=True, visible=False),
            16)
        self.empty_text = label("", secondary=True)
        self.empty_text.set_wrap(True)
        self.empty_text.set_justify(Gtk.Justification.CENTER)
        self.empty.append(self.empty_text)
        self.clear_button = button("Clear Filters", self.clear_filters)
        self.empty.append(self.clear_button)
        self.empty_transaction_form = Gtk.Button(label="New Transaction…", action_name="win.new-transaction-form")
        self.empty.append(self.empty_transaction_form)
        panel.append(self.table)
        self.archived_note = label("Restore this account to add transactions.", secondary=True)
        self.archived_note.set_wrap(True)
        panel.append(self.archived_note)
        panel.append(self.empty)
        actions = Gtk.Box(spacing=8)
        self.pagination = Gtk.Box(spacing=8)
        self.newest = button("Newest Transactions", lambda: self.app.request("ledger"))
        self.older_button = button("Older Transactions", self.show_older)
        self.pagination.append(self.newest)
        self.pagination.append(self.older_button)
        actions.append(self.pagination)
        actions.append(Gtk.Box(hexpand=True))
        self.save_status = Gtk.Box(accessible_role=Gtk.AccessibleRole.STATUS, visible=False)
        self.save_message = label("")
        self.save_message.add_css_class("dim-label")
        self.save_status.append(self.save_message)
        actions.append(self.save_status)
        self.spinner = Gtk.Spinner()
        actions.append(self.spinner)
        self.row_actions = Gtk.Box(spacing=8, visible=False)
        self.edit = Gtk.Button(label="Edit")
        self.row_actions.append(self.edit)
        self.more_menu = Gio.Menu()
        self.more = Gtk.MenuButton(label="More Actions", menu_model=self.more_menu)
        self.row_actions.append(self.more)
        self.delete = Gtk.Button(label="Delete…")
        self.row_actions.append(self.delete)
        actions.append(self.row_actions)
        panel.append(actions)
        return panel

    def clear_filters(self, *, request=True):
        self.app.cancel_filter()
        was_updating = self.updating
        self.updating = True
        try:
            self.search.set_text("")
            self.status.set_selected(0)
        finally:
            self.updating = was_updating

        self.filter_hint.set_visible(False)
        self.app.query = ""
        self.app.status = "All"
        if request:
            self.app.filter(immediate=True)

    def show_older(self):
        if self.older:
            self.app.request("ledger", context={"ledger_before": self.older})

    def _account_selected(self, _, row):
        if self.updating or self.app.busy or self.inline or row is None or self.app.workflow.get_visible():
            return

        if row.equity:
            if self.equity_id != row.account_id:
                self.app.request("equity.register", context={"equity": row.account_id})
            return

        was_equity = self.equity_id is not None
        self.clear_equity_register()
        if self.app.account == row.account_id:
            if not was_equity:
                return

            if self.displayed_filter == (self.app.query, self.app.status):
                self._update_account_view(update_table=False)
                self._update_ledger_visibility()
                self.set_busy(False)
                return

        self.clear_save_confirmation()
        self.app.account = row.account_id
        self.app.page_context = {}
        self.displayed_account = None
        self.older = None
        self.historical = False
        self.details = {}
        self.table.load_ledger({"rows": [], "details": [], "ids": []}, [], self.is_liability, quick=None, inline=None)
        self._update_account_view()
        self._update_ledger_visibility()
        self._transactions_selected([])
        self.app.filter(immediate=True)

    def _account_activated(self, _, row):
        if not row.equity:
            self.app.request("ledger.account", context={"editing": True, "account": row.account_id})

    def _account_context_key(self, _controller, key, _code, modifiers):
        if key != Gdk.KEY_Menu and not (key == Gdk.KEY_F10 and modifiers & Gdk.ModifierType.SHIFT_MASK):
            return False

        focus = self.get_focus()
        row = self.accounts.get_selected_row()
        if isinstance(focus, Gtk.ListBoxRow):
            row = focus
        elif focus is not None:
            row = focus.get_ancestor(Gtk.ListBoxRow) or row

        return self._popup_account_menu(row, 20, 15)

    def _popup_account_menu(self, row, x, y):
        if (row is None or row.get_parent() is not self.accounts or not row.get_selectable() or row.equity
            or self.app.busy or self.inline or self.app.workflow.get_visible()):
            return False

        positioned, bounds = row.compute_bounds(self.sidebar)
        if not positioned:
            return False

        account = row.account_id
        restore = row.info["type"].endswith(ARCHIVED_SUFFIX)
        menu, actions = Gio.Menu(), Gio.SimpleActionGroup()
        for key, title, action, extra in (
            ("assets", "View Assets…", "property.account", {}),
            ("edit", "Edit Account…", "ledger.account", {"editing": True}),
            ("archive", "Restore Account…" if restore else "Archive Account…", "ledger.archive", {"restore": restore}),
        ):
            if key == "assets" and not self._tracks_property(row):
                continue

            item = Gio.SimpleAction.new(key, None)
            item.connect("activate", lambda _, __, name=action, context=extra:
                self.app.request(name, context={"account": account, **context}))
            actions.add_action(item)
            menu.append(title, f"account.{key}")

        rectangle = Gdk.Rectangle()
        rectangle.x, rectangle.y = int(bounds.get_x() + x), int(bounds.get_y() + y)
        rectangle.width, rectangle.height = 1, 1
        self.account_menu.set_menu_model(menu)
        self.account_menu.insert_action_group("account", actions)
        self.account_menu.set_pointing_to(rectangle)
        self.account_menu.popup()
        return True

    @property
    def equity_id(self):
        return self.equity_register.identity

    @property
    def is_liability(self):
        row = self.account_rows.get(self.app.account)
        return bool(row and row.info["is_liability"])

    @property
    def is_archived(self):
        row = self.account_rows.get(self.app.account)
        return bool(row and row.info["type"].endswith(ARCHIVED_SUFFIX))

    @staticmethod
    def _tracks_property(row):
        return row is not None and row.info["type"].removesuffix(ARCHIVED_SUFFIX) == TANGIBLE_ASSET

    @property
    def has_account_ledger(self):
        return (self.equity_id is None and self.displayed_account is not None
            and self.displayed_account == self.app.account)

    @property
    def can_transfer(self):
        return (self.has_account_ledger or self.equity_id is not None) and sum(
            not row.info["type"].endswith(ARCHIVED_SUFFIX) for row in self.account_rows.values()
        ) >= 2

    def edit_transaction(self, identity=None):
        if identity is None and len(self.app.selected) == 1:
            identity = self.app.selected[0]

        if self.has_account_ledger and identity in self.details and can_edit_transaction(self.details[identity]):
            self.app.request("ledger.edit_transaction", context={"transaction": identity, "inline": True})

    def start_edit(self, response):
        self.app.selected = [response["id"]]
        self.inline = QuickEntry(self.app, edit=response)
        self._update_account_view()
        self.set_busy(self.app.busy)
        self.table.focus_editor(self.inline)

    def finish_edit(self):
        if self.inline:
            identity = self.inline.edit["id"]
            self.inline = None
            self._update_account_view()
            self.set_busy(self.app.busy)
            if identity in self.table.data["ids"]:
                self.table.focus_row(self.table.data["ids"].index(identity))

    def focus_quick(self):
        if self.has_account_ledger and self.quick and not self.inline and not self.app.busy:
            self.table.focus_editor(self.quick)

    def drop_draft(self, account):
        if draft := self.entry_drafts.pop(account, None):
            if self.quick is draft:
                self.quick = None

    def clear_drafts(self):
        for account in list(self.entry_drafts):
            self.drop_draft(account)

    def _transactions_selected(self, ids):
        if not self.updating:
            self.app.selected = ids
            self.set_busy(self.app.busy)

    def _update_account_view(self, *, update_table=True):
        item = self.account_rows.get(self.app.account)
        if self.equity_id is not None:
            page = self.equity_register
        else:
            page = self.account_ledger if item else self.no_accounts

        if self.ledger_stack.get_visible_child() is not page:
            self.ledger_stack.set_visible_child(page)
            self._adapt_layout()

        self.account_name.set_text(item.info["name"] if item else "")
        self.balance.set_text(f"{item.info['balance_caption']}   {item.info['display_balance']}" if item else "")
        self.quick = None if self.is_archived else self.entry_drafts.get(self.app.account)
        if item and not self.is_archived and self.quick is None:
            self.quick = QuickEntry(self.app)
            self.entry_drafts[self.app.account] = self.quick

        if update_table:
            self.table.set_editors(self.quick if item else None, self.inline)

        if editor := self.inline or self.quick:
            editor.set_categories(self.categories)
            editor.set_liability(self.is_liability)
            if not editor.edit:
                editor.balance.set_text(item.info["balance"])

        if self.inline:
            index = self.table.data["ids"].index(self.inline.edit["id"])
            self.inline.balance.set_text(self.table.data["rows"][index][5])

    def _update_ledger_visibility(self):
        loaded = self.has_account_ledger
        has_rows = bool(self.table.data["rows"])
        show_empty = loaded and not has_rows
        self.row_actions.set_visible(loaded and has_rows)
        self.empty.set_visible(show_empty)
        self.archived_note.set_visible(loaded and self.is_archived)
        self.table.set_vexpand(not show_empty)
        self.table.scroll.set_vexpand(not show_empty)
        self._size_empty_entry()
        if show_empty:
            filtered = self.displayed_filter != ("", "All")
            self.clear_button.set_visible(filtered)
            self.empty_transaction_form.set_visible(not self.is_archived)
            if filtered:
                self.empty_text.set_text("No matching transactions.")
            elif self.is_archived:
                self.empty_text.set_text("No transactions yet.")
            else:
                self.empty_text.set_text("No transactions yet. Fill in the entry row and press Return.")

        show_newest = loaded and self.historical
        show_older = loaded and bool(self.older)
        self.newest.set_visible(show_newest)
        self.older_button.set_visible(show_older)
        self.pagination.set_visible(show_newest or show_older)

    def _size_empty_entry(self):
        # A virtual list's estimated natural height can clip its only entry row.
        height = -1
        if self.empty.get_visible() and self.quick:
            height = self.quick.measure(Gtk.Orientation.VERTICAL, -1)[1]

        self.table.scroll.set_min_content_height(height)

    def status_text(self):
        index = self.status.get_selected()
        return self.statuses[index] if index < len(self.statuses) else "All"

    def set_busy(self, busy):
        self.spinner.set_spinning(busy)
        self.no_accounts_spinner.set_visible(busy)
        self.no_accounts_spinner.set_spinning(busy)
        available = not busy and self.inline is None
        book_open = bool(self.active_path)
        self.welcome.set_sensitive(available)
        for control in (self.sidebar_toggle, self.import_button, self.asset_register, self.new_asset):
            control.set_visible(book_open)

        self.transfer.set_visible(book_open and self.equity_id is None and self.app.account in self.account_rows)
        self.contribution.set_visible(self.equity_id is not None and self.equity_register.has_entries)
        self.contribution.set_sensitive(available)
        self.equity_register.set_sensitive(available)
        if not available:
            if self.account_menu.get_visible():
                self.account_menu.popdown()

            asset_menu = self.sidebar_asset_add.get_popover()
            if asset_menu is not None and asset_menu.get_visible():
                self.sidebar_asset_add.popdown()

        account = self.has_account_ledger
        self.account_assets.set_visible(account and self._tracks_property(self.account_rows.get(self.app.account)))
        details = [self.details[item] for item in self.app.selected if item in self.details]
        single = len(details) == 1
        linked = single and details[0]["transfer"]
        split_allocation = single and details[0].get("split_allocation", False)
        posting = details[0].get("posting_kind") if single else None
        self.accounts.set_sensitive(available)
        self.table.set_busy(busy)
        self.filters.set_sensitive(self.inline is None)
        self.clear_button.set_sensitive(available)
        self.new_account.set_sensitive(available)
        self.empty_new_account.set_sensitive(available)
        self.import_button.set_sensitive(available)
        self.transaction_form.set_enabled(available and account and not self.is_archived)
        self.edit.set_label("Edit Original Split…" if split_allocation else "Edit")
        if posting in POSTING_LABELS:
            edit_help = POSTING_LABELS[posting][1]
        elif linked:
            edit_help = "To change a linked transfer, delete it and record it again."
        elif split_allocation:
            edit_help = "Open the split that created this allocation."
        else:
            edit_help = "Edit the selected transaction." if single else "Select one transaction to edit."

        self.edit.set_tooltip_text(edit_help)
        self.more.set_sensitive(available and bool(details))
        self.newest.set_sensitive(available)
        self.older_button.set_sensitive(available)
        for action, command in self.action_items:
            action.set_enabled(available and self.action_available(command, details))

        self._refresh_transaction_menus(details)

    def show_about(self):
        if self.about is None:
            logo = files("asterling_gtk").joinpath("asterling.png").read_bytes()
            self.about = Gtk.AboutDialog(transient_for=self, modal=True, hide_on_close=True, destroy_with_parent=True,
                program_name="ASterling Finance", version=__version__,
                comments="Personal finance and small-business bookkeeping.",
                logo=Gdk.Texture.new_from_bytes(GLib.Bytes.new(logo)), license_type=Gtk.License.APACHE_2_0)

        self.about.present()

    def confirm_transaction(self, identity, *, wait=False):
        self.clear_save_confirmation()
        self.saved_transaction_id = identity
        if not wait:
            self.resume_save_confirmation()

    def resume_save_confirmation(self):
        if self.saved_transaction_id is None or self.save_source or self.app.workflow.get_visible():
            return

        self.save_message.set_text("Transaction saved")
        self.save_status.set_visible(True)
        self.table.set_saved_transaction(self.saved_transaction_id)
        # GTK 4.14 adds explicit announcements. Older GTK uses the status role.
        if hasattr(self.save_status, "announce"):
            self.save_status.announce("Transaction saved", Gtk.AccessibleAnnouncementPriority.MEDIUM)

        self.save_source = GLib.timeout_add(2000, self._expire_save_confirmation)

    def _expire_save_confirmation(self):
        self.save_source = 0
        self.clear_save_confirmation()
        return GLib.SOURCE_REMOVE

    def clear_save_confirmation(self):
        if self.saved_transaction_id is None:
            return

        if self.save_source:
            GLib.source_remove(self.save_source)
            self.save_source = 0

        self.saved_transaction_id = None
        self.save_message.set_text("")
        self.save_status.set_visible(False)
        self.table.set_saved_transaction(None)

    def transaction_menu(self, identity):
        if self.app.busy or self.inline or self.app.workflow.get_visible() or identity not in self.details:
            return None

        selected = [item for item in self.app.selected if item in self.details]
        details = [self.details[item] for item in selected]
        menu, actions = Gio.Menu(), Gio.SimpleActionGroup()
        groups = []
        for group_index, commands in enumerate(transaction_context_groups(identity, self.details[identity], len(details))):
            entries = []
            for index, command in enumerate(commands):
                command = {**command, "context": {**command["context"], "selected": selected}}
                key = f"item-{group_index}-{index}"
                action = Gio.SimpleAction.new(key, None)
                action.set_enabled(self.action_available(command, details))
                action.connect("activate", lambda _, __, item=command: self.app.invoke(item))
                actions.add_action(action)
                entries.append({**command, "action_name": f"transaction.{key}"})
            groups.append(entries)

        self._populate_menu(menu, groups)
        return menu, actions

    def action_available(self, command, details):
        if not command.get("enabled", True):
            return False

        if not self.active_path:
            return not command.get("requires_database", True)

        if command.get("requires_business") and not self.business:
            return False

        action = command["action"]
        context = command.get("context", {})
        account = context.get("account")
        if account is None and self.equity_id is None:
            account = self.app.account

        target = self.account_rows.get(account)
        mode = context.get("mode")
        if action == "property.account":
            return self._tracks_property(target)
        if action in {"ledger.delete_account", "ledger.undo_reconciliation", "imports.undo"}:
            return target is not None
        if action == "ledger.archive" and not context.get("restore"):
            return target is not None and not target.info["type"].endswith(ARCHIVED_SUFFIX)
        if action == "ledger.account" and context.get("editing"):
            return target is not None
        if action == "files.export" and mode in {"current", "qfx"}:
            return target is not None or (mode == "current" and self.equity_id is not None and account is None)
        if action == "reports.run" and mode in {"balance", "breakdown"} and not context.get("all"):
            return target is not None

        if action == "equity.register":
            return bool(self.equity_rows)

        if action in {"ledger.new_transaction", "ledger.reconcile"}:
            return self.has_account_ledger and not self.is_archived

        if action == "ledger.transfer":
            return self.can_transfer

        if action == "ledger.edit_transaction":
            return len(details) == 1 and can_edit_transaction(details[0])

        if action == "assets.details":
            return len(details) == 1 and details[0].get("asset_transaction", False)

        if action in {"property.acquire", "property.related", "property.bulk", "property.link_activity",
                "property.link_disposal"}:
            return property_transaction_available(action, context, details)

        if action == "equity.assign":
            return len(details) == 1

        if action == "ledger.delete_transactions":
            return bool(details) and all(can_delete_transaction(item) for item in details)

        if action == "ledger.bulk":
            return bool(details)
        if action == "ledger.split":
            return len(details) == 1 and details[0].get("can_split", False)
        if action == "ledger.attachment":
            return len(details) == 1 and (context["mode"] == "add" or details[0]["attachments"] > 0)
        if action == "ledger.flags":
            if not details:
                return False

            flags = context.get("flags", {})
            if "state" in flags:
                return all(can_delete_transaction(item) and not item["transfer"] for item in details)
            if "clearance" in flags:
                return all(item["clearance"] != "reconciled" for item in details)

        return True

    def update(self, response, requested, *, select_ledger=False, navigate=False):
        self.updating = True
        try:
            previous_path = self.active_path
            previous_sidebar_row = self.account_rows.get(self.app.account)
            previous_section = previous_sidebar_row.sidebar_section if previous_sidebar_row is not None else None
            was_equity = self.equity_id is not None
            current_filter = (response["ledger_query"], response["ledger_status"])
            current_page = (response.get("ledger_before"), response.get("ledger_through"))
            view_changed = (
                self.displayed_account != response.get("account")
                or self.displayed_filter != current_filter
                or self.displayed_page != current_page
            )
            finished_edit = bool(self.inline and response.get("transaction_edited") == self.inline.edit["id"])
            revealed = response.get("reveal")
            if revealed is not None:
                self.clear_filters(request=False)

            if "accounts" in response:
                if self.active_path != response["path"]:
                    self.clear_equity_register()
                    self.app.selected = []
                    self.clear_drafts()
                    self.clear_filters(request=False)
                    self.active_path = response["path"]
                    self.book_stack.set_visible_child(self.book_panes)
                elif requested.get("after_undo"):
                    remaining = {item["id"] for item in response["accounts"]}
                    for account, row in self.account_rows.items():
                        if account not in remaining and not row.info["type"].endswith(ARCHIVED_SUFFIX):
                            self.drop_draft(account)

                self._update_accounts(response)

            if select_ledger or revealed is not None:
                self.clear_equity_register()

            account_changed = previous_path != self.active_path or self.app.account != response.get("account")
            if account_changed:
                self.clear_save_confirmation()

            self.app.account = response.get("account")
            row = self.account_rows.get(self.app.account)
            if row is not None and self.equity_id is None and (account_changed or was_equity
                    or row.sidebar_section != previous_section):
                toggle = self.assets_toggle if row.sidebar_section == "assets" else self.accounts_toggle
                toggle.set_active(True)
            self.sync_sidebar_selection()
            ledger = response["ledger"]
            self.categories = ledger["categories"]
            self.older = response.get("ledger_older")
            self.historical = "ledger_before" in response or "ledger_through" in response
            self.details = dict(zip(ledger["ids"], ledger["details"]))
            if finished_edit:
                self.inline = None

            self._update_account_view(update_table=False)
            if response.get("transaction_saved") and requested.get("quick") and self.quick:
                self.quick.clear()

            existing = set(ledger["ids"])
            selection = [revealed] if revealed is not None else [item for item in self.app.selected if item in existing]
            self.table.load_ledger(ledger, selection, self.is_liability, quick=self.quick if row else None,
                inline=self.inline)
            if revealed in existing:
                self.table.focus_row(ledger["ids"].index(revealed))
            elif finished_edit:
                identity = response["transaction_edited"]
                if identity in existing:
                    self.table.focus_row(ledger["ids"].index(identity))
                else:
                    self.table.view.grab_focus()
            elif navigate or view_changed or previous_path != self.active_path or response.get("transaction_saved"):
                if not self.historical and current_filter == ("", "All") and not self.inline:
                    self.table.scroll_to(len(ledger["ids"]))
                elif ledger["ids"]:
                    self.table.scroll_to(0)

            if response.get("transaction_saved") and requested.get("quick") and self.quick:
                self.table.focus_editor(self.quick)

            self.displayed_account = self.app.account
            self.displayed_filter = current_filter
            self.displayed_page = current_page
            self._update_ledger_visibility()
        finally:
            self.updating = False

        self._transactions_selected(selection)

    def show_equity_register(self, response):
        self.app.cancel_filter()
        self.clear_save_confirmation()
        self.updating = True
        try:
            if "equity_accounts" in response:
                self._update_equity_accounts(response["equity_accounts"])

            self.equity_register.load(response)
            self.accounts_toggle.set_active(True)
            self.sync_sidebar_selection()
            self.table.selection.unselect_all()
            self._update_account_view(update_table=False)
        finally:
            self.updating = False

        self._transactions_selected([])

    def sync_sidebar_selection(self):
        if self.equity_id is None:
            row = self.account_rows.get(self.app.account)
        else:
            row = self.equity_rows.get(self.equity_id)

        was_updating = self.updating
        self.updating = True
        try:
            self.accounts.select_row(row if row is not None and self._sidebar_row_visible(row) else None)
        finally:
            self.updating = was_updating

    def clear_equity_register(self):
        self.equity_register.identity = None

    def _account_group(self, name, accounts, *, equity=False):
        is_asset = name in ASSET_ACCOUNT_TYPES
        section = "assets" if is_asset else "accounts"
        before = None if is_asset else (self.equity_heading or self.assets_heading)
        group = Gtk.Label(label=name, xalign=0, wrap=True, accessible_role=Gtk.AccessibleRole.HEADING)
        group.add_css_class("sidebar-group")
        heading = self._sidebar_row(group, section=section, before=before)
        rows = self.equity_rows if equity else self.account_rows
        for item in accounts:
            row = Gtk.ListBoxRow(activatable=not equity)
            row.add_css_class("sidebar-account")
            row.account_id = item["id"]
            row.equity = equity
            row.sidebar_section = section
            # Keep pointer events on the sidebar row while its contents wrap.
            content = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, focusable=False, can_target=False,
                min_children_per_line=1, max_children_per_line=2, column_spacing=8, row_spacing=2,
                margin_start=8, margin_end=8, margin_top=4, margin_bottom=4)
            name = Gtk.Box(spacing=5)
            row.archive_icon = Gtk.Image(icon_name=self.archive_icon_name)
            row.archive_icon.set_visible(False)
            name.append(row.archive_icon)
            row.name_label = label("")
            row.name_label.add_css_class("account-name")
            row.name_label.set_ellipsize(Pango.EllipsizeMode.END)
            # Reserve space for the name before the balance wraps onto its own line.
            row.name_label.set_max_width_chars(9)
            row.name_label.set_single_line_mode(True)
            name.append(row.name_label)
            row.balance_label = label("", secondary=True)
            row.balance_label.set_xalign(1)
            row.balance_label.set_single_line_mode(True)
            row.balance_label.add_css_class("money")
            row.balance_label.add_css_class("sidebar-balance")
            for child in (name, row.balance_label):
                content.append(Gtk.FlowBoxChild(child=child, focusable=False))
            row.set_child(content)
            if not equity:
                click = Gtk.GestureClick(button=3)
                click.connect("pressed", self._account_context_click)
                row.add_controller(click)

            row.info = {}
            self._update_account_row(row, item)
            self.accounts.insert(row, before.get_index() if before is not None else -1)
            rows[row.account_id] = row

        return heading

    def _account_context_click(self, gesture, _count, x, y):
        if self._popup_account_menu(gesture.get_widget(), x, y):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    @staticmethod
    def _update_account_row(row, item):
        name, balance = item["name"], item["balance"]
        account_type = item.get("type", "")
        name_changed = row.info.get("name") != name or row.info.get("type", "") != account_type
        balance_changed = row.info.get("balance") != balance
        if balance_changed:
            row.balance_label.set_text(balance)

        if name_changed or balance_changed:
            archived = account_type.endswith(ARCHIVED_SUFFIX)
            caption = name + ARCHIVED_SUFFIX if archived else name
            row.set_tooltip_text(f"{caption} · {balance}")
            if name_changed:
                row.archive_icon.set_visible(archived)
                row.name_label.set_text(name)
                row.name_label.update_property([Gtk.AccessibleProperty.LABEL], [caption])

        row.info = item

    def _update_equity_accounts(self, accounts):
        if list(self.equity_rows) == [item["id"] for item in accounts]:
            for item in accounts:
                self._update_account_row(self.equity_rows[item["id"]], item)
        else:
            for row in self.equity_rows.values():
                self.accounts.remove(row)

            if self.equity_heading is not None:
                self.accounts.remove(self.equity_heading)

            self.equity_rows.clear()
            self.equity_heading = None
            if accounts:
                self.equity_heading = self._account_group("Equity", accounts, equity=True)

        if self.equity_id not in self.equity_rows:
            self.clear_equity_register()

    def _update_accounts(self, response):
        groups = {}
        for item in response["accounts"]:
            groups.setdefault(item["type"].removesuffix(ARCHIVED_SUFFIX), []).append(item)

        order = (*ACCOUNT_TYPE_ORDER, *sorted(groups.keys() - set(ACCOUNT_TYPE_ORDER)))
        current_rows = [(identity, row.info["type"].removesuffix(ARCHIVED_SUFFIX))
            for identity, row in self.account_rows.items()]
        next_rows = [(item["id"], kind) for kind in order for item in groups.get(kind, ())]
        if current_rows == next_rows:
            for item in response["accounts"]:
                self._update_account_row(self.account_rows[item["id"]], item)
        else:
            self.account_menu.popdown()
            for row in (*self.account_rows.values(), *self.account_headings):
                self.accounts.remove(row)

            self.account_headings.clear()
            self.account_rows.clear()
            for account_type in order:
                if account_type in groups:
                    self.account_headings.append(self._account_group(account_type, groups[account_type]))

        self._update_equity_accounts(response.get("equity_accounts", []))

        for key, widget in self.totals.items():
            widget.set_text(response[key])

        business_changed = bool(self.business) != bool(response.get("business"))
        self.business = response.get("business", "")
        title = self.business or "ASterling Finance"
        self.title.set_text(title)
        self.set_title(f"{title} — {response['path'].rsplit('/', 1)[-1]}")
        menus_loaded = self.menus_loaded
        if not menus_loaded:
            self.build_menus(response["menus"])

        # Retire the accelerator before its menu item is hidden.
        self._update_profit_shortcut(bool(self.business and response["business_default"]))
        if menus_loaded and business_changed:
            for name in ("Accounts", "Reports", "Manage"):
                self._refresh_menu(name)

        if self.statuses != response["statuses"]:
            self.statuses = response["statuses"]
            self.status.set_model(
                Gtk.StringList.new(["All statuses" if status == "All" else status for status in self.statuses])
            )

        self.status.set_selected(self.statuses.index(self.app.status) if self.app.status in self.statuses else 0)

    def _update_profit_shortcut(self, enabled):
        if not self.profit_action_name or enabled == self.profit_shortcut_enabled:
            return

        if enabled:
            self.app.set_accels_for_action(self.profit_action_name, ["<Primary><Shift>r"])
        else:
            # GTK 4.8 can unref a menu item's shortcut controller twice when an
            # accelerator is removed. Recreate the widgets around the removal;
            # preserve the model and actions. Adding an accelerator is safe.
            menu = self.menu.get_menu_model()
            self.menu.set_menu_model(Gio.Menu())
            try:
                self.app.set_accels_for_action(self.profit_action_name, [])
            finally:
                self.menu.set_menu_model(menu)

        self.profit_shortcut_enabled = enabled

    def build_menus(self, menus):
        if self.menus_loaded:
            return

        root = Gio.Menu()
        menu_buttons = {"ledger.transfer": (self.transfer,), "ledger.reconcile": (self.reconcile,),
            "ledger.edit_transaction": (self.edit,), "ledger.delete_transactions": (self.delete,),
            "property.register": (self.asset_register, self.sidebar_asset_register),
            "property.account": (self.account_assets,)}
        shortcuts = {"files.new": "<Primary>n", "files.open": "<Primary>o", "ledger.search": "<Primary>f",
            "files.undo": "<Primary><Alt>z", "ledger.new_transaction": "<Primary><Shift>n"}
        for name in ("File", "Accounts", "Transactions", "Reports", "Manage", "Help"):
            entries = []
            for index, item in enumerate(menus.get(name, [])):
                key = f"{name.lower()}-{index}"
                action = Gio.SimpleAction.new(key, None)
                action.connect("activate", lambda _, __, command=item: self.app.invoke(command))
                self.add_action(action)
                self.action_items.append((action, item))
                action_name = f"win.{key}"
                entries.append({**item, "action_name": action_name})
                command = item["action"]
                context = item.get("context", {})
                for control in menu_buttons.get(command, ()):
                    control.set_action_name(action_name)

                if name == "Accounts" and command == "property.acquire" and not context.get("link"):
                    self.new_asset.set_action_name(action_name)
                    self.asset_creation_menu.prepend("New Asset…", action_name)
                if name == "Accounts" and command == "ledger.account" and context.get("asset_account_only"):
                    self.asset_creation_menu.append(item["title"], action_name)

                if shortcut := shortcuts.get(command):
                    self.app.set_accels_for_action(action_name, [shortcut])

                if command == "reports.run" and context.get("mode") == "profit":
                    self.profit_action_name = action_name

            menu = Gio.Menu()
            self.menu_sections[name] = (menu, entries)
            if name != "Transactions":
                self._refresh_menu(name)

            root.append_submenu(name, menu)

        self.menu.set_menu_model(root)
        self.menus_loaded = True
        self.set_busy(self.app.busy)

    def _refresh_menu(self, name, details=()):
        menu, entries = self.menu_sections[name]
        groups = command_groups(entries, details, business=bool(self.business))
        self._populate_menu(menu, groups, details)
        return groups

    @staticmethod
    def _populate_menu(menu, groups, details=()):
        menu.remove_all()
        for group in groups:
            if not group:
                continue

            section = Gio.Menu()
            submenu = group[0].get("submenu")
            commands = Gio.Menu() if submenu else section
            for item in group:
                commands.append(display_title(item, details), item["action_name"])
                if item["action"] == "ledger.new_transaction":
                    commands.append("New Transaction…", "win.new-transaction-form")

            if submenu:
                section.append_submenu(submenu, commands)
            menu.append_section(None, section)

    def _refresh_transaction_menus(self, details):
        if not self.menus_loaded:
            return

        title = split_title(details[0]) if len(details) == 1 else "Edit Transaction Split…"
        state = (title, bool(self.business))
        if state == self.transaction_menu_state:
            return

        self.transaction_menu_state = state
        groups = self._refresh_menu("Transactions", details)
        popover = self.more.get_popover()
        if popover.get_visible():
            self.more.popdown()
        # GTK keeps submenu pages when sections change in place. Reattach the model to rebuild them together.
        popover.set_menu_model(None)
        self._populate_menu(self.more_menu, [[item for item in group if item.get("more_actions")] for group in groups],
            details)
        popover.set_menu_model(self.more_menu)
