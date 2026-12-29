from collections import defaultdict
from contextlib import contextmanager

import wx
import wx.dataview

from asterling_finance.desktop.menu import menus
from asterling_finance.models import ASSET_ACCOUNT_TYPES, TANGIBLE_ASSET
from entry import EntryForm, amount_labels

ACCOUNT_TYPE_ORDER = ("Checking", "Savings", "Cash", "Credit Card", "Loan", "Other")
ARCHIVED_SUFFIX = " · Archived"
POSTING_LABELS = {"document": "Document posting", "adjustment": "Journal adjustment"}
LEDGER_COLUMNS = (82, 115, 124, 92, 82, 91, 85, 74)
EQUITY_COLUMNS = (90, 205, 102, 102, 130)
MONEY_COLUMNS = {False: (3, 4, 5), True: (2, 3)}
TRANSACTION_COMMANDS = menus()["Transactions"]


def _command(title, action, **context):
    return {"title": title, "action": action, "context": context}


def _account_type(account):
    return account.get("type", "").removesuffix(ARCHIVED_SUFFIX)


def _archived(account):
    return account.get("type", "").endswith(ARCHIVED_SUFFIX)


def _can_edit(detail):
    return not (detail["transfer"] or detail.get("posting_kind"))


def _can_delete(detail):
    return detail["clearance"] != "reconciled" and not (detail.get("split_allocation") or detail.get("posting_kind"))


def _single_line(text):
    return " ".join(text.splitlines())


class RegisterList(wx.ListCtrl):
    def __init__(self, parent, *, equity=False):
        style = wx.LC_REPORT | wx.LC_VIRTUAL
        if equity:
            style |= wx.LC_SINGLE_SEL

        super().__init__(parent, style=style, name="Equity register" if equity else "Transactions")
        self.equity = equity
        self._liability = False
        self._liability_header_dpi = None
        self._liability_header_width = 0
        self.ids = []
        self.rows = []
        self.struck = set()
        self.saved = None
        self._widths = EQUITY_COLUMNS if equity else LEDGER_COLUMNS
        headers = ("Date", "Description", "Change", "Balance", "Memo") if equity else (
            "Date", "Payee", "Category / Labels", *amount_labels(self._liability), "Balance", "Status", "Memo"
        )
        for index, title in enumerate(headers):
            alignment = wx.LIST_FORMAT_RIGHT if index in MONEY_COLUMNS[equity] else wx.LIST_FORMAT_LEFT
            self.InsertColumn(index, title, alignment, self.FromDIP(self._widths[index]))

        self.saved_attr = wx.ItemAttr()
        self.voided_attr = wx.ItemAttr()
        self._set_colors()
        self.EnableAlternateRowColours()
        self.Bind(wx.EVT_SIZE, self._size)
        self.Bind(wx.EVT_SYS_COLOUR_CHANGED, self._colors)

    def _set_colors(self):
        highlight = wx.SystemSettings.GetColour(wx.SYS_COLOUR_HIGHLIGHT)
        background = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)
        tint = wx.Colour(*(round(0.18 * active + 0.82 * base)
            for active, base in zip(highlight.Get()[:3], background.Get()[:3])))
        self.saved_attr.SetBackgroundColour(tint)
        self.voided_attr.SetTextColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

    def _colors(self, event):
        self._set_colors()
        self.Refresh()
        event.Skip()

    def _size(self, event):
        event.Skip()
        wx.CallAfter(self._resize_columns)

    def _resize_columns(self):
        if not self or self.IsBeingDeleted():
            return

        widths = [self.FromDIP(value) for value in self._widths]
        if self._liability:
            dpi = self.GetDPI()
            if dpi != self._liability_header_dpi:
                self.SetColumnWidth(3, wx.LIST_AUTOSIZE_USEHEADER)
                self._liability_header_width = self.GetColumnWidth(3)
                self._liability_header_dpi = dpi

            widths[3] = max(widths[3], self._liability_header_width)

        available = self.GetClientSize().width - self.FromDIP(2)
        extra = max(0, available - sum(widths))
        if not self.equity:
            # Leave room for a status and receipt count without widening narrow ledgers.
            preferred = self.GetTextExtent("Reviewed · 1 attachment").width + self.FromDIP(20)
            growth = min(extra, max(0, preferred - widths[6]))
            widths[6] += growth
            extra -= growth

        columns = (1, 4) if self.equity else (1, 2, 7)
        for column in columns:
            widths[column] += extra // len(columns)

        for column, width in enumerate(widths):
            if self.GetColumnWidth(column) != width:
                self.SetColumnWidth(column, width)

    def OnGetItemText(self, item, column):
        return self.rows[item][column] if 0 <= item < len(self.rows) else ""

    def OnGetItemAttr(self, item):
        if item in self.struck:
            return self.voided_attr

        if self.saved is not None and 0 <= item < len(self.ids) and self.ids[item] == self.saved:
            return self.saved_attr

        return None

    def selected_ids(self):
        return [self.ids[index] for index in self.selected_indices() if index < len(self.ids)]

    def selected_indices(self):
        result = []
        index = self.GetFirstSelected()
        while index != -1:
            result.append(index)
            index = self.GetNextSelected(index)

        return result

    def clear_selection(self, *, keep=None):
        for index in self.selected_indices():
            if index != keep:
                self.Select(index, False)

    def load(self, payload, selected, *, liability=False):
        if not self.equity and liability != self._liability:
            for index, caption in enumerate(amount_labels(liability), start=3):
                column = self.GetColumn(index)
                column.SetText(caption)
                self.SetColumn(index, column)

            self._liability = liability
            wx.CallAfter(self._resize_columns)

        rows = []
        struck = set()
        for index, cells in enumerate(payload["rows"]):
            row = [_single_line(value) for value in cells]
            if not self.equity:
                detail = payload["details"][index]
                if detail.get("split_allocation"):
                    row[2] = "Split allocation"
                    if detail["labels"]:
                        row[2] += " · " + detail["labels"]

                flags = [detail["clearance"].title(), detail["state"].title() if detail["state"] != "posted" else "",
                    "Reviewed" if detail["reviewed"] else "", "Tax-related" if detail["tax"] else "",
                    POSTING_LABELS.get(detail.get("posting_kind"), "")]
                if count := detail["attachments"]:
                    flags.append(f"{count} attachment" + ("s" if count != 1 else ""))

                row[6] = " · ".join(filter(None, flags))
                if row[3]:
                    row[3] = "-" + row[3]

                if detail["state"] == "voided":
                    struck.add(index)

            rows.append(row)

        self.Freeze()
        try:
            self.clear_selection()
            self.rows = rows
            self.ids = list(payload["ids"])
            self.struck = struck
            self.SetItemCount(len(rows))
            self.Refresh()
            selected = set(selected)
            if selected:
                for index, identity in enumerate(self.ids):
                    if identity in selected:
                        self.Select(index)
        finally:
            self.Thaw()

    def focus_transaction(self, identity, *, focus=False):
        try:
            index = self.ids.index(identity)
        except ValueError:
            return

        self.EnsureVisible(index)
        if focus:
            self.Focus(index)
            self.SetFocus()


class Ledger(wx.Panel):
    def __init__(self, frame):
        super().__init__(frame)
        self.frame = frame
        self.accounts = {}
        self.equity_accounts = {}
        self.details = {}
        self.active_path = None
        self.business = ""
        self.business_default = False
        self.equity_id = None
        self.inline = self.quick = None
        self.drafts = {}
        self.statuses = ["All"]
        self.displayed_account = None
        self.displayed_filter = ("", "All")
        self.displayed_page = (None, None)
        self.categories = []
        self.older = None
        self.updating = False
        self.filter_timer = None
        self.classification_editor = None
        self.classification_id = 0
        self.saved_timer = None
        self.tree_items = {}
        self.tree_groups = {}
        self.equity_commands = []
        self.account_buttons = []
        self.gap = self.FromDIP(8)
        self.inset = self.FromDIP(16)
        self.root = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.root)
        self.welcome_panel = self._welcome_panel()
        self.book = self._book()
        self.root.Add(self.welcome_panel, 1, wx.EXPAND)
        self.root.Add(self.book, 1, wx.EXPAND)
        self.book.Hide()
        self.Bind(wx.EVT_WINDOW_DESTROY, self._destroy)

    def _destroy(self, event):
        if event.GetEventObject() is self:
            self._cancel_filter()
            if self.saved_timer is not None:
                self.saved_timer.Stop()
                self.saved_timer = None

        event.Skip()

    @contextmanager
    def _suspend_updates(self):
        previous = self.updating
        self.updating = True
        try:
            yield
        finally:
            self.updating = previous

    def _button(self, parent, title, callback, tooltip=None):
        button = wx.Button(parent, label=title)
        button.Bind(wx.EVT_BUTTON, lambda _event: callback())
        if tooltip:
            button.SetToolTip(tooltip)

        return button

    def _heading(self, parent, title=""):
        heading = wx.StaticText(parent, label=title, style=wx.ST_ELLIPSIZE_END)
        font = heading.GetFont().Bold()
        font.SetPointSize(font.GetPointSize() + 5)
        heading.SetFont(font)
        return heading

    def _centered(self, parent, title, detail, buttons=()):
        panel = wx.Panel(parent)
        panel.SetBackgroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW))
        content = wx.BoxSizer(wx.VERTICAL)
        content.AddStretchSpacer()
        if parent is self:
            logo = self.frame.logo
            size = self.FromDIP(84)
            bitmap = wx.Bitmap(logo.Scale(size, size, wx.IMAGE_QUALITY_HIGH))
            content.Add(wx.StaticBitmap(panel, bitmap=bitmap), 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.inset)

        heading = self._heading(panel, title)
        content.Add(heading, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.gap)
        text = wx.StaticText(panel, label=detail)
        content.Add(text, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.inset)
        actions = wx.BoxSizer(wx.HORIZONTAL)
        for index, (label, callback) in enumerate(buttons):
            widget = self._button(panel, label, callback)
            actions.Add(widget, 0, wx.LEFT if index else 0, self.gap)

        content.Add(actions, 0, wx.ALIGN_CENTER_HORIZONTAL)
        content.AddStretchSpacer()
        panel.SetSizer(content)
        return panel

    def _welcome_panel(self):
        return self._centered(self, "Welcome to ASterling Finance", "Open or create a finance database.", (
            ("New Database…", lambda: self.frame.request("files.new")),
            ("Open Existing Database…", lambda: self.frame.request("files.open")),
        ))

    def _book(self):
        book = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        book.SetSizer(layout)
        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        self.sidebar_toggle = wx.Button(book, label="Hide Sidebar")
        self.sidebar_toggle.Bind(wx.EVT_BUTTON, self._toggle_sidebar)
        toolbar.Add(self.sidebar_toggle, 0, wx.RIGHT, self.inset)
        self.import_button = self._button(book, "Import…", lambda: self.frame.request("imports.file"),
            "Import transactions from a statement file")
        self.transfer_button = self._button(book, "Transfer…", lambda: self.frame.request("ledger.transfer"),
            "Transfer money between accounts")
        toolbar.Add(self.import_button, 0, wx.RIGHT, self.gap)
        toolbar.Add(self.transfer_button)
        toolbar.AddStretchSpacer()
        self.register_button = self._button(book, "Asset Register", self._open_assets,
            "Browse tracked assets across all accounts")
        self.new_asset_button = self._button(book, "New Tracked Asset…", lambda: self.frame.request("property.acquire"))
        toolbar.Add(self.register_button, 0, wx.RIGHT, self.gap)
        toolbar.Add(self.new_asset_button)
        layout.Add(toolbar, 0, wx.EXPAND | wx.ALL, self.gap)
        layout.Add(wx.StaticLine(book), 0, wx.EXPAND)

        self.splitter = wx.SplitterWindow(book, style=wx.SP_LIVE_UPDATE | wx.SP_NOBORDER)
        layout.Add(self.splitter, 1, wx.EXPAND)
        self.splitter.SetMinimumPaneSize(self.FromDIP(210))
        self.splitter.SetSashGravity(0)
        self.sidebar = self._sidebar()
        self.sidebar_width = self.FromDIP(278)
        self.register = wx.Panel(self.splitter)
        self.register_layout = wx.BoxSizer(wx.VERTICAL)
        self.register.SetSizer(self.register_layout)

        self.no_accounts = self._centered(self.register, "No Accounts", "Create an account or import a statement.", (
            ("New Account…", lambda: self.frame.request("ledger.account")),
            ("Import…", lambda: self.frame.request("imports.file")),
        ))
        self.account_panel = self._account_panel()
        self.equity_panel = self._equity_panel()
        for panel in (self.no_accounts, self.account_panel, self.equity_panel):
            self.register_layout.Add(panel, 1, wx.EXPAND)
            panel.Show(panel is self.no_accounts)

        self.splitter.Bind(wx.EVT_SPLITTER_SASH_POS_CHANGING, self._sash_changing)
        self.splitter.Bind(wx.EVT_SIZE, self._splitter_size)
        self.splitter.SplitVertically(self.sidebar, self.register, self.sidebar_width)
        return book

    def _sidebar_limit(self):
        minimum = self.splitter.GetMinimumPaneSize()
        width = self.splitter.GetClientSize().width
        register_width = minimum
        if self.account_panel.IsShown():
            content_width = max(self.editor_layout.CalcMin().width, self.account_footer.CalcMin().width)
            register_width = max(register_width, content_width + 2 * self.inset)

        return max(minimum, width - register_width - self.splitter.GetSashSize())

    def _sash_changing(self, event):
        event.SetSashPosition(min(event.GetSashPosition(), self._sidebar_limit()))
        event.Skip()

    def _splitter_size(self, event):
        event.Skip()
        wx.CallAfter(self._fit_sidebar)

    def _fit_sidebar(self):
        if not self or self.IsBeingDeleted() or not self.splitter.IsSplit():
            return

        limit = self._sidebar_limit()
        if self.splitter.GetSashPosition() > limit:
            self.splitter.SetSashPosition(limit)

    def _toggle_sidebar(self, _event):
        if self.splitter.IsSplit():
            self.sidebar_width = self.splitter.GetSashPosition()
            self.splitter.Unsplit(self.sidebar)
        else:
            self.splitter.SplitVertically(self.sidebar, self.register, self.sidebar_width)

        self.sidebar_toggle.SetLabel("Hide Sidebar" if self.splitter.IsSplit() else "Show Sidebar")
        self.book.Layout()
        self._fit_sidebar()

    def _open_assets(self):
        self.frame.request("property.register", context={"global_register": True})

    def _sidebar(self):
        sidebar = wx.Panel(self.splitter)
        layout = wx.BoxSizer(wx.VERTICAL)
        actions = wx.BoxSizer(wx.HORIZONTAL)
        self.new_account_button = self._button(sidebar, "New Account…", lambda: self.frame.request("ledger.account"))
        self.asset_add_button = self._button(sidebar, "Add Asset…", self._asset_menu)
        actions.Add(self.new_account_button, 1, wx.RIGHT, self.gap)
        actions.Add(self.asset_add_button, 1)
        layout.Add(actions, 0, wx.EXPAND | wx.BOTTOM, self.gap)

        self.sidebar_tree = wx.dataview.TreeListCtrl(sidebar, style=wx.dataview.TL_SINGLE,
            name="Accounts and equity")
        self.sidebar_tree.AppendColumn("Accounts", self.FromDIP(147))
        self.sidebar_tree.AppendColumn("Balance", self.FromDIP(91), wx.ALIGN_RIGHT)
        for event, callback in (
            (wx.dataview.EVT_TREELIST_SELECTION_CHANGED, self._account_selected),
            (wx.dataview.EVT_TREELIST_ITEM_ACTIVATED, self._account_activated),
            (wx.dataview.EVT_TREELIST_ITEM_CONTEXT_MENU, self._account_context),
            (wx.EVT_SIZE, self._sidebar_size),
        ):
            self.sidebar_tree.Bind(event, callback)

        layout.Add(self.sidebar_tree, 1, wx.EXPAND)
        layout.Add(wx.StaticLine(sidebar), 0, wx.EXPAND | wx.TOP | wx.BOTTOM, self.gap)
        totals = wx.FlexGridSizer(rows=3, cols=2, vgap=self.gap, hgap=self.gap)
        totals.AddGrowableCol(0)
        self.totals = {}
        for key, title in (("assets", "Assets"), ("liabilities", "Liabilities"), ("net", "Net worth")):
            caption = wx.StaticText(sidebar, label=title)
            value = wx.StaticText(sidebar, label="")
            if key == "net":
                caption.SetFont(caption.GetFont().Bold())
                value.SetFont(value.GetFont().Bold())

            totals.Add(caption)
            totals.Add(value, 0, wx.ALIGN_RIGHT)
            self.totals[key] = value

        layout.Add(totals, 0, wx.EXPAND)
        padded = wx.BoxSizer(wx.VERTICAL)
        padded.Add(layout, 1, wx.EXPAND | wx.ALL, self.gap)
        sidebar.SetSizer(padded)
        return sidebar

    def _sidebar_size(self, event):
        event.Skip()
        width = self.sidebar_tree.GetClientSize().width
        balance = max(self.FromDIP(90), width // 3)
        name = max(self.FromDIP(110), width - balance - self.FromDIP(24))
        self.sidebar_tree.SetColumnWidth(0, name)
        self.sidebar_tree.SetColumnWidth(1, balance)

    def _account_panel(self):
        panel = wx.Panel(self.register)
        panel.SetBackgroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW))
        layout = wx.BoxSizer(wx.VERTICAL)
        heading = wx.BoxSizer(wx.HORIZONTAL)
        self.account_name = self._heading(panel)
        heading.Add(self.account_name, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.gap)
        self.balance = wx.StaticText(panel, label="")
        self.balance.SetFont(self.balance.GetFont().Bold())
        heading.Add(self.balance, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.gap)
        self.account_assets = self._button(panel, "View Tracked Assets", lambda: self.frame.request("property.account"))
        heading.Add(self.account_assets, 0, wx.RIGHT, self.gap)
        self.reconcile = self._button(panel, "Reconcile…", lambda: self.frame.request("ledger.reconcile"))
        heading.Add(self.reconcile)
        layout.Add(heading, 0, wx.EXPAND | wx.BOTTOM, self.inset)

        filters = wx.BoxSizer(wx.HORIZONTAL)
        self.search = wx.SearchCtrl(panel, style=wx.TE_PROCESS_ENTER, name="Filter this account")
        self.search.SetDescriptiveText("Filter this account")
        self.search.ShowCancelButton(True)
        self.search.Bind(wx.EVT_TEXT, self._filter_change)
        self.search.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._filter_change(immediate=True))
        self.search.Bind(wx.EVT_SEARCHCTRL_SEARCH_BTN, lambda _event: self._filter_change(immediate=True))
        self.search.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, self._cancel_search)
        self.status = wx.Choice(panel, choices=["All statuses"], name="Transaction status")
        self.status.SetSelection(0)
        self.status.Bind(wx.EVT_CHOICE, lambda _event: self._filter_change(immediate=True))
        filters.Add(self.search, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.gap)
        filters.Add(self.status, 0, wx.ALIGN_CENTER_VERTICAL)
        layout.Add(filters, 0, wx.EXPAND | wx.BOTTOM, self.gap)
        self.filter_hint = wx.StaticText(panel, label="Enter at least 3 characters to filter this account.")
        layout.Add(self.filter_hint, 0, wx.BOTTOM, self.gap)
        self.filter_hint.Hide()

        self.table = RegisterList(panel)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED, self._transactions_selected)
        self.table.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._transactions_selected)
        self.table.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._transaction_activated)
        self.table.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._transaction_context)
        self.table.Bind(wx.EVT_LIST_KEY_DOWN, self._ledger_key)
        layout.Add(self.table, 1, wx.EXPAND)
        self.empty = self._transaction_empty(panel)
        layout.Add(self.empty, 1, wx.EXPAND)
        self.empty.Hide()

        footer = self.account_footer = wx.BoxSizer(wx.HORIZONTAL)
        self.newest_button = self._button(panel, "Newest Transactions", self._show_newest)
        self.older_button = self._button(panel, "Older Transactions", self._show_older)
        for button in (self.newest_button, self.older_button):
            footer.Add(button, 0, wx.RIGHT, self.gap)

        footer.AddStretchSpacer()
        self.edit_button = self._button(panel, "Edit", self._edit_selected)
        self.more_button = self._button(panel, "More Actions", self._more_actions)
        self.delete_button = self._button(panel, "Delete…", lambda: self.frame.request("ledger.delete_transactions"))
        for button in (self.edit_button, self.more_button, self.delete_button):
            footer.Add(button, 0, wx.LEFT, self.gap)

        layout.Add(footer, 0, wx.EXPAND | wx.TOP | wx.BOTTOM, self.gap)
        self.archived_note = wx.StaticText(panel, label="Restore this account to add transactions.")
        layout.Add(self.archived_note, 0, wx.BOTTOM, self.gap)
        self.archived_note.Hide()
        self.editor_line = wx.StaticLine(panel)
        layout.Add(self.editor_line, 0, wx.EXPAND | wx.BOTTOM, self.gap)
        self.editor_host = wx.Panel(panel)
        self.editor_layout = wx.BoxSizer(wx.VERTICAL)
        self.editor_host.SetSizer(self.editor_layout)
        layout.Add(self.editor_host, 0, wx.EXPAND)

        padded = wx.BoxSizer(wx.VERTICAL)
        padded.Add(layout, 1, wx.EXPAND | wx.ALL, self.inset)
        panel.SetSizer(padded)
        self.account_buttons.extend((self.status, self.table, self.clear_button, self.empty_form, self.account_assets))
        return panel

    def _transaction_empty(self, parent):
        panel = wx.Panel(parent)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.AddStretchSpacer()
        self.empty_text = self._heading(panel)
        layout.Add(self.empty_text, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.gap)
        self.empty_hint = wx.StaticText(panel, label="")
        layout.Add(self.empty_hint, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.gap)
        self.clear_button = self._button(panel, "Clear Filters", self.clear_filters)
        layout.Add(self.clear_button, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, self.gap)
        self.empty_form = self._button(panel, "New Transaction…", lambda: self.frame.request("ledger.new_transaction"))
        layout.Add(self.empty_form, 0, wx.ALIGN_CENTER_HORIZONTAL)
        layout.AddStretchSpacer()
        panel.SetSizer(layout)
        return panel

    def _equity_panel(self):
        panel = wx.Panel(self.register)
        panel.SetBackgroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW))
        layout = wx.BoxSizer(wx.VERTICAL)
        heading = wx.BoxSizer(wx.HORIZONTAL)
        self.equity_name = self._heading(panel)
        self.equity_balance = wx.StaticText(panel, label="")
        self.equity_balance.SetFont(self.equity_balance.GetFont().Bold())
        self.equity_actions = self._button(panel, "Equity Actions", self._equity_menu)
        heading.Add(self.equity_name, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.gap)
        heading.Add(self.equity_balance, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.gap)
        heading.Add(self.equity_actions)
        layout.Add(heading, 0, wx.EXPAND | wx.BOTTOM, self.inset)

        self.equity_table = RegisterList(panel, equity=True)
        self.equity_table.Bind(wx.EVT_LIST_ITEM_SELECTED, self._equity_selected)
        self.equity_table.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._equity_selected)
        self.equity_table.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda _event: self._open_equity_entry())
        layout.Add(self.equity_table, 1, wx.EXPAND)
        self.equity_empty = self._centered(panel, "No Posted Entries", "Record a contribution to this equity account.",
            (("Record Contribution…", self._contribution),))
        layout.Add(self.equity_empty, 1, wx.EXPAND)

        footer = wx.BoxSizer(wx.HORIZONTAL)
        self.equity_pagination = wx.BoxSizer(wx.HORIZONTAL)
        footer.Add(self.equity_pagination, 0, wx.ALIGN_CENTER_VERTICAL)
        footer.AddStretchSpacer()
        self.contribution = self._button(panel, "Record Contribution…", self._contribution)
        footer.Add(self.contribution, 0, wx.RIGHT, self.gap)
        self.open_equity = self._button(panel, "Open Entry", self._open_equity_entry)
        footer.Add(self.open_equity)
        layout.Add(footer, 0, wx.EXPAND | wx.TOP, self.gap)
        padded = wx.BoxSizer(wx.VERTICAL)
        padded.Add(layout, 1, wx.EXPAND | wx.ALL, self.inset)
        panel.SetSizer(padded)
        return panel

    @property
    def has_account_ledger(self):
        return (
            self.active_path is not None and self.equity_id is None and self.displayed_account is not None
            and self.displayed_account == self.frame.account
        )

    @property
    def is_archived(self):
        return _archived(self.accounts.get(self.frame.account, {}))

    @property
    def is_liability(self):
        return self.accounts.get(self.frame.account, {}).get("is_liability", False)

    @property
    def can_transfer(self):
        return ((self.has_account_ledger or self.equity_id is not None)
            and sum(not _archived(account) for account in self.accounts.values()) >= 2)

    def action_available(self, command, details=None):
        if not command.get("enabled", True):
            return False

        if not self.active_path:
            return not command.get("requires_database", True)

        if command.get("requires_business") and not self.business:
            return False

        if details is None:
            details = self.selected_details()

        action = command["action"]
        context = command.get("context", {})
        account = context.get("account", self.frame.account if self.equity_id is None else None)
        target = self.accounts.get(account)
        mode = context.get("mode")
        if action == "property.account":
            return target is not None and _account_type(target) == TANGIBLE_ASSET

        if action == "ledger.archive":
            return (target is not None and not _archived(target)) if not context.get("restore") else True

        if action == "files.export" and mode in {"current", "qfx"}:
            return target is not None or (mode == "current" and self.equity_id is not None)

        if (action in {"ledger.delete_account", "ledger.undo_reconciliation", "imports.undo"}
                or (action == "ledger.account" and context.get("editing"))
                or (action == "reports.run" and mode in {"balance", "breakdown"} and not context.get("all"))):
            return target is not None

        if action == "equity.register":
            return bool(self.equity_accounts)

        if action in {"ledger.new_transaction", "ledger.reconcile"}:
            return self.has_account_ledger and not self.is_archived

        if action == "ledger.transfer":
            return self.can_transfer

        single = len(details) == 1
        if action == "ledger.edit_transaction":
            return single and _can_edit(details[0])

        if action == "assets.details":
            return single and details[0].get("asset_transaction", False)

        if action in {"property.acquire", "property.related", "property.bulk", "property.link_activity",
                "property.link_disposal"}:
            if action == "property.acquire" and not context.get("link"):
                return True

            if not single:
                return False

            if action == "property.related":
                return True

            detail = details[0]
            return detail["state"] == "posted" and (action != "property.bulk"
                or detail.get("split") or detail.get("split_allocation", False))

        if action == "ledger.delete_transactions":
            return bool(details) and all(_can_delete(item) for item in details)

        if action == "ledger.bulk":
            return bool(details)

        if action == "ledger.split":
            return single and details[0].get("can_split", False)

        if action == "ledger.attachment":
            return single and (mode == "add" or details[0]["attachments"] > 0)

        if action == "equity.assign":
            return single

        if action == "ledger.flags":
            if not details:
                return False

            flags = context.get("flags", {})
            if "state" in flags:
                return all(_can_delete(item) and not item["transfer"] for item in details)

            if "clearance" in flags:
                return all(item["clearance"] != "reconciled" for item in details)

        return True

    def _asset_menu(self):
        self.frame.popup(self.asset_add_button, [
            _command("New Tracked Asset…", "property.acquire"),
            _command("New Asset Account…", "ledger.account", asset_account_only=True),
        ])

    def _refresh_sidebar(self):
        groups = defaultdict(list)
        for account in self.accounts.values():
            groups[_account_type(account)].append(account)

        headings = [kind for kind in (*ACCOUNT_TYPE_ORDER, *sorted(groups.keys() - ACCOUNT_TYPE_ORDER))
            if kind in groups and kind not in ASSET_ACCOUNT_TYPES]
        assets = [kind for kind in ASSET_ACCOUNT_TYPES if kind in groups]
        targets = [(kind, groups[kind], False) for kind in headings]
        if self.equity_accounts:
            targets.append(("Equity", list(self.equity_accounts.values()), True))

        targets.extend((kind, groups[kind], False) for kind in assets)
        expected = {(is_equity, account["id"]): kind for kind, entries, is_equity in targets for account in entries}
        tree = self.sidebar_tree
        current = {key: tree.GetItemText(tree.GetItemParent(node)) for key, node in self.tree_items.items()}
        tree.Freeze()
        try:
            if list(current.items()) != list(expected.items()):
                expanded = {kind: tree.IsExpanded(node) for kind, node in self.tree_groups.items()}
                tree.DeleteAllItems()
                self.tree_items.clear()
                self.tree_groups.clear()
                root = tree.GetRootItem()
                for kind, entries, is_equity in targets:
                    group = tree.AppendItem(root, kind)
                    self.tree_groups[kind] = group
                    for account in entries:
                        key = (is_equity, account["id"])
                        self.tree_items[key] = tree.AppendItem(group, account["name"], data=key)

                    if expanded.get(kind, kind not in ASSET_ACCOUNT_TYPES):
                        tree.Expand(group)

            for key, node in self.tree_items.items():
                is_equity, identity = key
                account = (self.equity_accounts if is_equity else self.accounts)[identity]
                name = account["name"] + (ARCHIVED_SUFFIX if _archived(account) else "")
                if tree.GetItemText(node) != name:
                    tree.SetItemText(node, name)

                if tree.GetItemText(node, 1) != account["balance"]:
                    tree.SetItemText(node, 1, account["balance"])
        finally:
            tree.Thaw()

    def sync_sidebar_selection(self, *, revert=False):
        if revert:
            self.frame.account = self.displayed_account
            self.frame.page_context = {key: value for key, value in zip(
                ("ledger_before", "ledger_through"), self.displayed_page) if value is not None}
            self.frame.selected = self.table.selected_ids() if self.equity_id is None else []
            if self.filter_timer is None:
                self._sync_filter(self.displayed_filter)

            self.set_busy(self.frame.busy)

        key = (True, self.equity_id) if self.equity_id is not None else (False, self.frame.account)
        tree = self.sidebar_tree
        with self._suspend_updates():
            if node := self.tree_items.get(key):
                tree.Expand(tree.GetItemParent(node))
                tree.Select(node)
                tree.EnsureVisible(node)

    def _tree_target(self, event):
        item = event.GetItem()
        return self.sidebar_tree.GetItemData(item) if item.IsOk() else None

    def _account_selected(self, event):
        if self.updating or self.frame.busy or self.inline:
            return

        target = self._tree_target(event)
        if target is None:
            self.sync_sidebar_selection()
            return

        equity, identity = target
        if equity:
            if identity != self.equity_id:
                self.frame.request("equity.register", context={"equity": identity})

            return

        if self.frame.account == identity and self.equity_id is None:
            return

        self._cancel_filter()
        self.frame.account = identity
        self.frame.page_context = {}
        self.frame.request("ledger")

    def _account_activated(self, event):
        target = self._tree_target(event)
        if target and not target[0] and not self.frame.busy and not self.inline:
            self.frame.request("ledger.account", context={"account": target[1], "editing": True})

    def _account_context(self, event):
        target = self._tree_target(event)
        if not target or target[0] or self.frame.busy or self.inline:
            return

        account = self.accounts[target[1]]
        identity, archived = account["id"], _archived(account)
        commands = [_command("Edit Account…", "ledger.account", account=identity, editing=True),
            _command("Restore Account…" if archived else "Archive Account…", "ledger.archive",
                account=identity, restore=archived)]
        if _account_type(account) == TANGIBLE_ASSET:
            commands.insert(0, _command("View Tracked Assets", "property.account", account=identity))

        self.frame.popup(self.sidebar_tree, commands)

    def _filter_change(self, event=None, *, immediate=False):
        if self.updating or self.equity_id is not None or self.inline or self.frame.account is None:
            return

        raw = self.search.GetValue().strip()
        prefix, separator, value = raw.partition(":")
        term = value.strip() if separator and prefix.casefold() in {"category", "label", "payee", "memo"} else raw
        query = raw if len(term) >= 3 else ""
        index = self.status.GetSelection()
        status = self.statuses[index] if 0 <= index < len(self.statuses) else "All"
        hint = bool(raw and not query)
        if self.filter_hint.IsShown() != hint:
            self.filter_hint.Show(hint)
            self.account_panel.Layout()

        if not immediate and (query, status) == (self.frame.query, self.frame.status):
            return

        self.frame.query, self.frame.status = query, status
        self.frame.page_context = {}
        self._cancel_filter()
        self._update_pagination()
        if immediate:
            self._request_filter()
        else:
            self.filter_timer = wx.CallLater(160, self._request_filter)

    def _cancel_search(self, _event):
        self.search.ChangeValue("")
        self._filter_change(immediate=True)

    def _request_filter(self):
        self.filter_timer = None
        if self.frame.busy or self.inline or self.frame.workflow.IsShown():
            self.filter_timer = wx.CallLater(160, self._request_filter)
        elif self.equity_id is None and self.frame.account is not None:
            self.frame.request("ledger")

    def _cancel_filter(self):
        if self.filter_timer is not None:
            self.filter_timer.Stop()
            self.filter_timer = None

    def _sync_filter(self, displayed_filter):
        with self._suspend_updates():
            if displayed_filter != (self.frame.query, self.frame.status):
                self._cancel_filter()
                self.frame.query, self.frame.status = displayed_filter
                self.search.ChangeValue(self.frame.query)
                self.filter_hint.Hide()
                self.account_panel.Layout()

            index = self.statuses.index(self.frame.status) if self.frame.status in self.statuses else 0
            self.status.SetSelection(index)

    def clear_filters(self, *, request=True):
        self._cancel_filter()
        with self._suspend_updates():
            self.search.ChangeValue("")
            self.status.SetSelection(0)
            self.filter_hint.Hide()
            self.account_panel.Layout()

        self.frame.query = ""
        self.frame.status = "All"
        self._update_pagination()
        if request:
            self.frame.page_context = {}
            self._request_filter()

    def _can_page(self):
        return (not self.frame.busy and self.inline is None and self.has_account_ledger
            and (self.frame.query, self.frame.status) == self.displayed_filter)

    def _update_pagination(self):
        available = self._can_page()
        self.newest_button.Enable(available)
        self.older_button.Enable(available)

    def _show_newest(self):
        if self._can_page():
            self._cancel_filter()
            self.frame.request("ledger")

    def _show_older(self):
        if self.older and self._can_page():
            self._cancel_filter()
            self.frame.request("ledger", context={"ledger_before": self.older})

    def selected_details(self):
        if not self.has_account_ledger:
            return []

        return [self.details[identity] for identity in self.frame.selected if identity in self.details]

    def _transactions_selected(self, _event=None):
        if not self.updating and self.has_account_ledger:
            self.frame.selected = self.table.selected_ids()
            self._update_edit_buttons()
            self.frame.update_menus()

    def _transaction_activated(self, event):
        index = event.GetIndex()
        if 0 <= index < len(self.table.ids):
            self._edit_selected(self.table.ids[index])

    def _ledger_key(self, event):
        key = event.GetKeyCode()
        modified = any(wx.GetKeyState(modifier) for modifier in (wx.WXK_CONTROL, wx.WXK_ALT, wx.WXK_SHIFT))
        if key in (wx.WXK_DELETE, wx.WXK_NUMPAD_DELETE) and not modified and self.delete_button.IsEnabled():
            self.frame.request("ledger.delete_transactions")
        elif key == wx.WXK_WINDOWS_MENU or (key == wx.WXK_F10 and wx.GetKeyState(wx.WXK_SHIFT)):
            self._more_actions()
        else:
            event.Skip()

    def _select_transaction(self, index):
        with self._suspend_updates():
            self.table.clear_selection(keep=index)
            self.table.Select(index)

        self.frame.selected = [self.table.ids[index]]

    def _transaction_context(self, event):
        if self.frame.busy or self.inline or not self.has_account_ledger:
            return

        index = event.GetIndex()
        if 0 <= index < len(self.table.ids):
            if not self.table.IsSelected(index):
                self._select_transaction(index)
                self._update_edit_buttons()
                self.frame.update_menus()

            self._more_actions(identity=self.table.ids[index], owner=self.table)

    def _edit_selected(self, identity=None):
        if self.frame.busy or self.inline or not self.has_account_ledger:
            return

        details = self.selected_details()
        if identity is None and len(details) == 1:
            identity = self.frame.selected[0]

        if identity in self.details:
            detail = self.details[identity]
            if detail.get("split_allocation") and detail.get("can_split"):
                self.frame.request("ledger.split", context={"transaction": identity})
                return

            self.edit_transaction(identity)

    def _more_actions(self, *, identity=None, owner=None):
        selection = [item for item in self.frame.selected if item in self.details]
        if not selection or self.inline or self.frame.busy or not self.has_account_ledger:
            return

        identity = selection[0] if identity is None else identity
        detail = self.details[identity]
        actions = []
        for source in TRANSACTION_COMMANDS:
            action = source["action"]
            if action == "ledger.flags":
                continue

            if not source.get("more_actions") and action not in {
                "ledger.edit_transaction", "ledger.delete_transactions", "equity.assign"
            }:
                continue

            command = {**source, "context": {**source["context"], "selected": selection, "transaction": identity}}
            if action == "ledger.split":
                if detail.get("split_allocation"):
                    command["title"] = "Edit Original Split…"
                elif detail.get("split"):
                    command["title"] = "Edit Split…"
                else:
                    command["title"] = "Split Transaction…"

            if (action == "ledger.edit_transaction" and detail.get("split_allocation")) or (
                    action == "ledger.bulk" and len(selection) == 1):
                continue

            actions.append(command)

        flags = (
            ("Mark Not Cleared" if detail["clearance"] == "cleared" else "Mark Cleared",
                {"clearance": "" if detail["clearance"] == "cleared" else "cleared"}),
            ("Mark Not Reviewed" if detail["reviewed"] else "Mark Reviewed", {"reviewed": not detail["reviewed"]}),
            ("Mark Posted" if detail["state"] == "pending" else "Mark Pending",
                {"state": "posted" if detail["state"] == "pending" else "pending"}),
            ("Remove Tax Flag" if detail["tax"] else "Mark Tax-related", {"tax_related": not detail["tax"]}),
            ("Mark Posted" if detail["state"] == "voided" else "Void…",
                {"state": "posted" if detail["state"] == "voided" else "voided"}),
        )
        for title, values in flags:
            command = _command(title, "ledger.flags", selected=selection, flags=values)
            actions.append({**command, "section": 1, "submenu": "Mark Transactions"})

        self.frame.popup(owner or self.more_button, sorted(actions, key=lambda item: item["section"]))

    def _update_edit_buttons(self):
        available = not self.frame.busy and self.inline is None and self.has_account_ledger
        details = self.selected_details()
        single = len(details) == 1
        allocation = single and details[0].get("split_allocation")
        split = allocation and details[0].get("can_split")
        asset = allocation and details[0].get("asset_transaction")
        caption = "Edit Original Split…" if split else "Asset Details…" if asset else "Edit"
        if self.edit_button.GetLabel() != caption:
            self.edit_button.SetLabel(caption)
            self.account_panel.Layout()
            self._fit_sidebar()

        self.edit_button.Enable(available and single and (_can_edit(details[0]) or bool(split)))
        self.more_button.Enable(available and bool(details))
        self.delete_button.Enable(available and bool(details) and all(_can_delete(item) for item in details))

    def _equity_selected(self, _event=None):
        selected = self.equity_table.selected_ids()
        self.open_equity.SetLabel("Show in Ledger" if selected and selected[0] > 0 else "Open Entry")
        self.open_equity.Enable(bool(selected) and not self.frame.busy)

    def _open_equity_entry(self):
        selected = self.equity_table.selected_ids()
        if self.equity_id is not None and selected:
            self.frame.request("equity.entry", context={"transaction": selected[0], "equity": self.equity_id})

    def _contribution(self):
        if self.equity_id is not None:
            self.frame.request("assets.owner_contribution", context={"equity": self.equity_id})

    def _equity_menu(self):
        self.frame.popup(self.equity_actions, self.equity_commands)

    def show_equity_register(self, response):
        self._cancel_filter()
        identity = response["equity_register_id"]
        selected = self.equity_table.selected_ids() if self.equity_id == identity else []
        self.equity_id = identity
        self.frame.selected = []
        self.clear_save_confirmation()
        with self._suspend_updates():
            if "equity_accounts" in response:
                self.equity_accounts = {item["id"]: item for item in response["equity_accounts"]}
                self._refresh_sidebar()

            self.sync_sidebar_selection()
            self.equity_name.SetLabelText(response["title"])
            self.equity_balance.SetLabel(f"Posted balance  {response['posted_balance']}")
            table = response["table"]
            self.equity_table.load(table, selected)
            self.frame.SetStatusText(f"{len(table['ids']):,} entries shown")
            has_entries = bool(table["ids"])
            self.equity_table.Show(has_entries)
            self.equity_empty.Show(not has_entries)
            self.contribution.Show(has_entries)
            self.open_equity.Show(has_entries)
            self.equity_commands = []
            self.equity_pagination.Clear(delete_windows=True)
            for item in response["buttons"]:
                if item["action"] == "equity.register" and "equity" in item.get("context", {}):
                    button = self._button(self.equity_panel, item["title"],
                        lambda command=item: self.frame.invoke(command))
                    self.equity_pagination.Add(button, 0, wx.RIGHT, self.gap)
                else:
                    self.equity_commands.append(item)

            self._show_register(self.equity_panel)
            self.equity_panel.Layout()
            if has_entries:
                focus = selected[0] if selected else table["ids"][-1]
                self.equity_table.focus_transaction(focus)

        self.set_busy(self.frame.busy)

    def _show_register(self, visible):
        for panel in (self.no_accounts, self.account_panel, self.equity_panel):
            panel.Show(panel is visible)

        self.register.Layout()

    def _select_editor(self, editor):
        children = self.editor_layout.GetChildren()
        current = children[0].GetWindow() if children else None
        if current is not editor:
            if current:
                self.editor_layout.Detach(current)
                current.Hide()

            if editor:
                self.editor_layout.Add(editor, 0, wx.EXPAND)
                editor.Show()

        self.editor_line.Show(editor is not None)
        self.editor_host.Show(editor is not None)
        self.editor_host.Layout()
        self.account_panel.Layout()
        self._fit_sidebar()

    def _choose_editor(self):
        self.quick = None
        if self.frame.account in self.accounts and not self.is_archived:
            self.quick = self.drafts.get(self.frame.account)
            if self.quick is None:
                self.quick = EntryForm(self.editor_host, self)
                self.drafts[self.frame.account] = self.quick
                self.quick.Hide()

        editor = self.inline or self.quick
        if editor is not None:
            editor.set_account(self.is_liability, self.categories)
            editor.refresh_date()

        self._select_editor(editor)

    def _drop_inline(self):
        if self.inline is not None:
            editor, self.inline = self.inline, None
            if self.classification_editor is editor:
                self.classification_editor = None

            self._select_editor(self.quick)
            editor.Hide()
            editor.Destroy()

    def start_edit(self, response):
        if not self.has_account_ledger or response["id"] not in self.details:
            return

        self._drop_inline()
        self.inline = EntryForm(self.editor_host, self, edit=response)
        index = self.table.ids.index(response["id"])
        self._select_transaction(index)
        self.table.EnsureVisible(index)
        self._choose_editor()
        self.set_busy(self.frame.busy)
        self.inline.focus_payee()

    def edit_transaction(self, transaction=None):
        if self.inline or self.frame.busy or not self.has_account_ledger:
            return

        if transaction is None and len(self.frame.selected) == 1:
            transaction = self.frame.selected[0]

        detail = self.details.get(transaction)
        if detail is not None and _can_edit(detail):
            self.frame.request("ledger.edit_transaction", context={"transaction": transaction, "inline": True})

    def cancel_edit(self):
        if self.inline is None or self.frame.busy:
            return

        if self.inline.has_unsaved_changes():
            with wx.MessageDialog(self, "Discard your changes to this transaction?", "Discard Changes",
                    style=wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION) as dialog:
                dialog.SetYesNoLabels("Discard Changes", "Keep Editing")
                if dialog.ShowModal() != wx.ID_YES:
                    return

        identity = self.inline.edit["id"]
        self._drop_inline()
        self._choose_editor()
        self.set_busy(self.frame.busy)
        self.frame.update_menus()
        self.table.focus_transaction(identity, focus=True)

    def focus_quick(self):
        if self.quick and self.has_account_ledger and not self.inline and not self.frame.busy:
            self.quick.refresh_date()
            self.quick.focus_payee()

    def is_current_editor(self, editor):
        return (
            self.has_account_ledger and editor is (self.inline or self.quick)
            and editor.account == self.frame.account
        )

    def lookup_classification(self, editor):
        if self.frame.busy or not self.is_current_editor(editor):
            return

        values = editor.classification_input()
        if editor.should_lookup(values):
            self.classification_editor = editor
            self.classification_id += 1
            self.frame.request("ledger.draft_classification", values, {
                "account": editor.account, "classification_id": self.classification_id,
            })

    def classify(self, response, values, requested):
        if requested.get("classification_id") != self.classification_id:
            return

        editor, self.classification_editor = self.classification_editor, None
        if (editor is not None and self.is_current_editor(editor) and requested["account"] == editor.account
                and values == editor.classification_input()):
            editor.classify(response, values)

    def drop_draft(self, account):
        draft = self.drafts.pop(account, None)
        if draft is None:
            return

        if self.classification_editor is draft:
            self.classification_editor = None

        if self.quick is draft:
            self.quick = None
            self._select_editor(self.inline)

        draft.Destroy()

    def has_unsaved_changes(self):
        if self.inline and self.inline.has_unsaved_changes():
            return True

        return any(draft.has_unsaved_changes() for draft in self.drafts.values())

    def _update_visibility(self):
        account = self.accounts.get(self.frame.account)
        if self.equity_id is None:
            self._show_register(self.account_panel if account else self.no_accounts)

        if account is None:
            return

        self.account_name.SetLabelText(account["name"] + (ARCHIVED_SUFFIX if self.is_archived else ""))
        self.account_name.SetToolTip(account["name"])
        self.balance.SetLabel(f"{account['balance_caption']}  {account['display_balance']}")
        self.account_assets.Show(_account_type(account) == TANGIBLE_ASSET)
        self.archived_note.Show(self.is_archived)
        self.newest_button.Show(any(value is not None for value in self.displayed_page))
        self.older_button.Show(bool(self.older))
        rows = bool(self.table.ids)
        self.table.Show(rows)
        self.empty.Show(not rows)
        for control in (self.edit_button, self.more_button, self.delete_button):
            control.Show(rows)

        if not rows:
            filtered = self.displayed_filter != ("", "All")
            self.empty_text.SetLabel("No Matching Transactions" if filtered else "No Transactions Yet")
            self.empty_hint.SetLabel("Use the entry form below to add a transaction.")
            self.empty_hint.Show(not (filtered or self.is_archived))
            self.clear_button.Show(filtered)
            self.empty_form.Show(not self.is_archived and not filtered)
            self.empty.Layout()

        self.account_panel.Layout()
        self._fit_sidebar()

    def dashboard(self, response, action, requested):
        old_path = self.active_path
        account = response.get("account")
        displayed_filter = (response["ledger_query"], response["ledger_status"])
        displayed_page = (response.get("ledger_before"), response.get("ledger_through"))
        view_changed = (
            account != self.displayed_account or displayed_filter != self.displayed_filter
            or displayed_page != self.displayed_page
        )
        revealed = response.get("reveal")
        edited = response.get("transaction_edited")
        saved = response.get("saved_transaction_id", requested.get("saved_transaction_id"))
        with self._suspend_updates():
            if "accounts" in response:
                self.active_path = response["path"]
                if old_path != self.active_path:
                    self.equity_id = None
                    self.frame.selected = []
                    self._drop_inline()
                    for identity in list(self.drafts):
                        self.drop_draft(identity)

                    self.clear_filters(request=False)

                self.accounts = {item["id"]: item for item in response["accounts"]}
                self.equity_accounts = {item["id"]: item for item in response.get("equity_accounts", ())}
                if self.equity_id not in self.equity_accounts:
                    self.equity_id = None

                for identity in self.drafts.keys() - self.accounts.keys():
                    self.drop_draft(identity)

                for key, label in self.totals.items():
                    label.SetLabel(response[key])

                self.business = response.get("business", "")
                self.business_default = response.get("business_default", False)
                self._refresh_sidebar()
                self.welcome_panel.Hide()
                self.book.Show()
                self.root.Layout()
                self.book.Layout()
                self.sidebar.Layout()
                if old_path != self.active_path:
                    self.sidebar.Refresh()

            if (revealed is not None or action in {"ledger", "ledger.account", "property.transactions"}
                    or requested.get("select_ledger") or (action == "ledger.archive" and requested.get("restore"))):
                self.equity_id = None

            if revealed is not None:
                self.clear_filters(request=False)

            if self.statuses != response["statuses"]:
                self.statuses = response["statuses"]
                self.status.Set(["All statuses" if value == "All" else value for value in self.statuses])

            self._sync_filter(displayed_filter)
            self.frame.account = self.displayed_account = account
            self.displayed_filter = displayed_filter
            self.displayed_page = displayed_page
            self.older = response.get("ledger_older")
            table = response["ledger"]
            self.categories = table["categories"]
            self.details = dict(zip(table["ids"], table["details"]))
            if self.inline and (edited == self.inline.edit["id"] or self.inline.account != account):
                self._drop_inline()

            self._choose_editor()
            saved_quick = bool(self.quick and self.quick.account == requested.get("account")
                and response.get("transaction_saved") and requested.get("quick"))
            if saved_quick:
                self.quick.clear()

            if old_path != self.active_path or view_changed:
                self.clear_save_confirmation()

            selection = ([revealed] if revealed in self.details
                else [item for item in self.frame.selected if item in self.details])
            self.frame.selected = selection
            old_top = self.table.GetTopItem() if self.table.ids else 0
            self.table.load(table, selection, liability=self.is_liability)
            self.frame.SetStatusText(self._status_text())
            self.sync_sidebar_selection()
            self._update_visibility()
            self.set_busy(self.frame.busy)
            if revealed in self.details or edited in self.details:
                self.table.focus_transaction(revealed if revealed in self.details else edited, focus=True)
            elif saved in self.details:
                self.table.focus_transaction(saved)
            elif table["ids"]:
                if not view_changed and old_path == self.active_path:
                    target = min(old_top, len(table["ids"]) - 1)
                elif displayed_filter == ("", "All") and displayed_page == (None, None):
                    target = len(table["ids"]) - 1
                else:
                    target = 0

                self.table.EnsureVisible(target)

            if saved is not None:
                self.confirm_transaction(saved)

        if saved_quick and not response.get("followup"):
            self.focus_quick()

    def _status_text(self):
        if not self.has_account_ledger:
            return ""

        count = len(self.table.ids)
        return f"{count:,} transaction{'s' if count != 1 else ''} shown"

    def confirm_transaction(self, identity):
        self.clear_save_confirmation()
        self.table.saved = identity
        self.table.Refresh()
        self.frame.SetStatusText("Transaction saved")
        self.saved_timer = wx.CallLater(3500, self.clear_save_confirmation)

    def clear_save_confirmation(self):
        if self.saved_timer is not None:
            self.saved_timer.Stop()
            self.saved_timer = None

        if self.table.saved is not None:
            self.table.saved = None
            self.table.Refresh()
            self.frame.SetStatusText(self._status_text())

    def welcome(self):
        self.reset()

    def reset(self):
        self._cancel_filter()
        self.clear_save_confirmation()
        self._drop_inline()
        for account in list(self.drafts):
            self.drop_draft(account)

        self.active_path = None
        self.displayed_account = None
        self.displayed_filter = ("", "All")
        self.displayed_page = (None, None)
        self.equity_id = None
        self.business = ""
        self.business_default = False
        self.accounts.clear()
        self.equity_accounts.clear()
        self.details.clear()
        self.frame.account = None
        self.frame.selected = []
        self.frame.page_context = {}
        self.clear_filters(request=False)
        with self._suspend_updates():
            self.sidebar_tree.DeleteAllItems()
            self.tree_items.clear()
            self.tree_groups.clear()
            self.table.load({"ids": [], "rows": [], "details": []}, [])
            self.equity_table.load({"ids": [], "rows": []}, [])

        self.book.Hide()
        self.welcome_panel.Show()
        self.root.Layout()

    def set_busy(self, busy, *, filtering=False):
        self.search.Enable((not busy or filtering) and self.inline is None)
        available = not busy and self.inline is None
        for control in (self.welcome_panel, self.sidebar, self.no_accounts, self.sidebar_toggle, self.import_button,
                self.register_button, self.new_asset_button, self.equity_panel, *self.account_buttons):
            control.Enable(available)

        self.transfer_button.Enable(available and self.can_transfer)
        self.reconcile.Enable(available and self.has_account_ledger and not self.is_archived)
        self._update_pagination()
        self._update_edit_buttons()
        self._equity_selected()
        if editor := self.inline or self.quick:
            editor.set_busy(busy)
