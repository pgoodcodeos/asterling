from datetime import date
from itertools import islice

from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

MONETARY = {"Debit", "Credit", "Balance", "Amount", "Change", "Income", "Spending", "Net", "Running Balance",
    "Limit", "Spent", "Remaining", "Total", "Open balance", "Outstanding", "Unit rate", "Discount", "Subtotal", "Tax",
    "Book Value", "Cost / Amount", "Depreciation", "Proceeds", "Fees", "Book Gain / Loss"}


def amount_labels(liability):
    return ("Increase owed", "Payment") if liability else ("Money out", "Money in")


def label(title, *, secondary=False):
    widget = Gtk.Label(label=title, xalign=0)
    if secondary:
        widget.add_css_class("dim-label")

    return widget


def button(title, callback, *, classes=()):
    widget = Gtk.Button(label=title)
    for name in classes:
        widget.add_css_class(name)

    widget.connect("clicked", lambda *_: callback())
    return widget


def icon_button(icon_name, title):
    widget = Gtk.Button(icon_name=icon_name, tooltip_text=title)
    widget.add_css_class("flat")
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return widget


def scroller(child, *, minimum=0):
    widget = Gtk.ScrolledWindow(child=child, hexpand=True, vexpand=True)
    if minimum:
        widget.set_min_content_height(minimum)

    return widget


def inset(widget, size=12):
    widget.set_margin_start(size)
    widget.set_margin_end(size)
    widget.set_margin_top(size)
    widget.set_margin_bottom(size)
    return widget


class SuggestionPicker(Gtk.MenuButton):
    """Show a text entry's suggestions on demand, with keyboard focus inside the list."""

    def __init__(self, entry, options=(), *, title="Suggestions", minimum_query=1, limit=None, empty=None):
        popover = Gtk.Popover(has_arrow=False, halign=Gtk.Align.START)
        popover.add_css_class("value-picker")
        super().__init__(icon_name="pan-down-symbolic", tooltip_text=title, popover=popover)
        self.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self._popover = popover
        self.entry = entry
        self.options = options
        self.minimum_query = minimum_query
        self.limit = limit
        self.empty = empty
        self.visible_options = None
        self.option_buttons = {}
        popover.connect("notify::visible", self._refresh)
        entry.connect("changed", self._refresh)

    def set_options(self, options):
        self.options = options
        self._refresh()

    def _matching_options(self, query):
        selected = next((option for option in self.options if query == option["value"].casefold()), None)
        matches = self.options
        if len(query) >= self.minimum_query and selected is None:
            matches = (option for option in self.options if query in option["label"].casefold())

        visible = list(islice(matches, self.limit))
        if not visible and self.empty is None:
            visible = list(islice(self.options, self.limit))

        # Keep the current value reachable even when it falls outside the result limit.
        if selected is not None and selected not in visible:
            visible = [selected, *visible[:-1]]

        return tuple((option["label"], option["value"]) for option in visible)

    def _refresh(self, *_):
        if not self._popover.get_visible():
            return

        query = self.entry.get_text().strip().casefold()
        options = self._matching_options(query)
        scroll = self._popover.get_child()
        if scroll is None:
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                max_content_height=250, propagate_natural_height=True)
            self._popover.set_child(scroll)

        scroll.set_size_request(self._anchor_width(), -1)
        if options != self.visible_options:
            self.visible_options = options
            scroll.set_child(self._build_choices(options))

        if self.option_buttons:
            focused = self.option_buttons.get(query) or next(iter(self.option_buttons.values()))
            focused.grab_focus()

    def _anchor_width(self):
        # Anchor to the full field in the menu button's coordinate space.
        positioned, bounds = self.entry.get_parent().compute_bounds(self)
        if not positioned:
            return 180

        rect = Gdk.Rectangle()
        rect.x, rect.y = int(bounds.get_x()), int(bounds.get_y())
        rect.width, rect.height = int(bounds.get_width()), int(bounds.get_height())
        self._popover.set_pointing_to(rect)
        return max(180, min(360, rect.width))

    def _build_choices(self, options):
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.option_buttons.clear()
        for title, value in options:
            control = button(title, lambda value=value: self._choose(value), classes=("flat",))
            caption = control.get_child()
            caption.set_xalign(0)
            caption.set_ellipsize(Pango.EllipsizeMode.END)
            control.set_tooltip_text(title)
            choices.append(control)
            self.option_buttons.setdefault(value.casefold(), control)

        if not options:
            message = label(self.empty or "No matches", secondary=True)
            message.set_wrap(True)
            message.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            choices.append(inset(message, 6))

        return choices

    def _choose(self, value):
        self._popover.popdown()
        self.entry.set_text(value)
        self.entry.grab_focus()


class TableRow(GObject.Object):
    def __init__(self, cells, identity=None, *, editor=None, summary=""):
        super().__init__()
        self.cells = cells
        self.identity = identity
        self.editor = editor
        self.summary = summary


class NativeTable(Gtk.ColumnView):
    def __init__(self, data=None, on_activate=None, *, ledger_style=False, expanded_asset=None):
        rows = Gio.ListStore.new(TableRow)
        if ledger_style or on_activate:
            selection = Gtk.SingleSelection(model=rows, autoselect=False, can_unselect=True)
        else:
            selection = Gtk.MultiSelection.new(rows)

        super().__init__(model=selection, show_column_separators=not ledger_style,
            show_row_separators=ledger_style)
        self.rows = rows
        self.selection = selection
        self.ledger_style = ledger_style
        self.asset_register = bool(data and data.get("action") == "property.toggle")
        self.summary_attributes = None
        if self.asset_register:
            self.summary_attributes = Pango.AttrList()
            self.summary_attributes.insert(Pango.attr_scale_new(0.9))

        self.expanded_asset = expanded_asset
        self.actionable_rows = on_activate is not None
        self.add_css_class("data-table")
        self.headers = []
        self.ledger_column_texts = []
        if on_activate:
            self.connect("activate", lambda _, index: self._activate(index, on_activate))

        if ledger_style:
            settings = self.get_settings()
            settings.connect_object("notify::gtk-font-name", NativeTable._resize_ledger_columns, self)
            settings.connect_object("notify::gtk-xft-dpi", NativeTable._resize_ledger_columns, self)

        if data:
            self.load(data)

    def load(self, data, selected=()):
        selected = set(selected)
        headers = data["headers"]
        if self.headers != headers:
            columns = self.get_columns()
            while columns.get_n_items():
                self.remove_column(columns.get_item(0))

            for index, title in enumerate(headers):
                factory = Gtk.SignalListItemFactory()
                factory.connect("setup", self._setup, index, title)
                factory.connect("bind", self._bind, index, title)
                column = Gtk.ColumnViewColumn.new(title, factory)
                column.set_resizable(True)
                width = 105 if title in {"Date", "Issued", "Due"} or title in MONETARY else 175
                column.set_fixed_width(width)
                column.set_expand(title == "Memo" or index == len(headers) - 1)
                self.append_column(column)

            self.headers = headers

        identities = data.get("ids", [])
        summaries = data.get("asset_summaries", {})
        items = []
        for index, row in enumerate(data["rows"]):
            identity = identities[index] if index < len(identities) else None
            summary = summaries.get(str(identity), "") if summaries and identity is not None else ""
            items.append(TableRow(row, identity, summary=summary))

        self.rows.splice(0, self.rows.get_n_items(), items)
        if selected:
            for index, item in enumerate(items):
                if item.identity in selected:
                    self.selection.select_item(index, False)

        if self.ledger_style:
            columns = self.get_columns()
            self.ledger_column_texts = [
                (columns.get_item(index), {row[index] for row in data["rows"]} | {title})
                for index, title in enumerate(headers) if title == "Date" or title in MONETARY
            ]
            self._resize_ledger_columns()

    def _resize_ledger_columns(self, *_):
        if not self.ledger_column_texts:
            return

        font = Pango.FontDescription.from_string(self.get_settings().get_property("gtk-font-name"))
        layout = self.create_pango_layout("")
        layout.set_font_description(font)
        digits = Pango.AttrList()
        digits.insert(Pango.attr_font_features_new("tnum"))
        layout.set_attributes(digits)
        widths = {}
        for column, texts in self.ledger_column_texts:
            width = 0
            for text in texts:
                if text not in widths:
                    layout.set_text(text, -1)
                    widths[text] = layout.get_pixel_size()[0]

                width = max(width, widths[text])

            # Allow room for the label margins and the column's cell padding.
            column.set_fixed_width(max(105, width + 32))

    def _setup(self, _, item, index, title):
        widget = label("")
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        if self.ledger_style:
            widget.set_single_line_mode(True)

        if title in MONETARY:
            widget.set_xalign(1.0)
            widget.add_css_class("money")

        padded = widget
        if self.asset_register and index == 0:
            cell = Gtk.Box()
            arrow = icon_button("pan-end-symbolic", "")
            arrow.set_valign(Gtk.Align.START)
            arrow.connect("clicked", lambda *_: self.emit("activate", item.get_position()))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
            summary = label("", secondary=True)
            summary.set_ellipsize(Pango.EllipsizeMode.END)
            summary.set_single_line_mode(True)
            summary.set_attributes(self.summary_attributes)
            text.append(widget)
            text.append(summary)
            cell.append(arrow)
            cell.append(text)
            item.set_child(cell)
            padded = text
        else:
            item.set_child(widget)

        padded.set_margin_start(7)
        padded.set_margin_end(7)
        padded.set_margin_top(5)
        padded.set_margin_bottom(5)
        if self.asset_register:
            padded.set_valign(Gtk.Align.START)

    def _bind(self, _, item, index, title):
        row = item.get_item()
        if self.actionable_rows:
            actionable = row.identity is not None
            item.set_selectable(actionable)
            item.set_activatable(actionable)

        text = row.cells[index]
        widget = item.get_child()
        if self.asset_register and index == 0:
            arrow = widget.get_first_child()
            labels = widget.get_last_child()
            widget = labels.get_first_child()
            summary = labels.get_last_child()
            is_asset = row.identity is not None and row.identity > 0
            arrow.set_visible(is_asset)
            summary.set_text(row.summary)
            summary.set_visible(is_asset and bool(row.summary))
            summary.set_tooltip_text(row.summary or None)
            if is_asset:
                expanded = row.identity == self.expanded_asset
                arrow.set_icon_name("pan-down-symbolic" if expanded else "pan-end-symbolic")
                action = f"{'Collapse' if expanded else 'Expand'} {text} history"
                arrow.set_tooltip_text(action)
                arrow.update_property([Gtk.AccessibleProperty.LABEL], [action])

        widget.set_text(text)
        widget.set_tooltip_text(text or None)
        widget.remove_css_class("error")
        widget.remove_css_class("success")
        if self.ledger_style:
            if title == "Change" and text.startswith("-"):
                widget.add_css_class("error")
        elif title in MONETARY and (text.startswith("-") or title == "Debit" and text):
            widget.add_css_class("error")
        elif title in {"Balance", "Credit"} and text.startswith("$") and text != "$0.00":
            widget.add_css_class("success")

    def _activate(self, index, callback):
        item = self.rows.get_item(index)
        if item and item.identity is not None:
            callback(item.identity)

    def reveal_row(self, index):
        if native_scroll := getattr(self, "scroll_to", None):
            native_scroll(index, None, Gtk.ListScrollFlags.NONE, None)
            return

        # GTK 4.8 exposes scrolling on the column view's inner list.
        child = self.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.ListView):
                child.activate_action("list.scroll-to-item", GLib.Variant("u", index))
                return

            child = child.get_next_sibling()


def date_entry(entry, *, compact=False):
    row = Gtk.Box(spacing=3 if compact else 5)
    row.append(entry)
    calendar = Gtk.Calendar()
    popover = Gtk.Popover(child=calendar)
    picker = Gtk.MenuButton(icon_name="pan-down-symbolic" if compact else "x-office-calendar-symbolic",
        tooltip_text="Choose date", popover=popover)
    if compact:
        picker.add_css_class("ledger-picker")

    def choose(widget):
        entry.set_text(widget.get_date().format("%Y-%m-%d"))
        popover.popdown()

    selected_handler = calendar.connect("day-selected", choose)

    def sync_calendar(*_):
        try:
            current = date.fromisoformat(entry.get_text())
        except ValueError:
            return

        calendar.handler_block(selected_handler)
        try:
            calendar.select_day(GLib.DateTime.new_local(current.year, current.month, current.day, 12, 0, 0))
        finally:
            calendar.handler_unblock(selected_handler)

    entry.connect("changed", sync_calendar)
    sync_calendar()
    row.append(picker)
    return row
