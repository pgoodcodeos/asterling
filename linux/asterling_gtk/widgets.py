from datetime import date

from gi.repository import Gio, GLib, GObject, Gtk, Pango

MONETARY = {"Debit", "Credit", "Balance", "Amount", "Change", "Income", "Spending", "Net", "Running Balance",
    "Limit", "Spent", "Remaining"}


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


class TableRow(GObject.Object):
    def __init__(self, cells, identity=None, *, editor=None):
        super().__init__()
        self.cells = cells
        self.identity = identity
        self.editor = editor


class NativeTable(Gtk.ColumnView):
    def __init__(self, data=None, on_activate=None, on_select=None, *, ledger_style=False):
        rows = Gio.ListStore.new(TableRow)
        if ledger_style:
            selection = Gtk.SingleSelection(model=rows, autoselect=False, can_unselect=True)
        else:
            selection = Gtk.MultiSelection.new(rows)

        super().__init__(model=selection, show_column_separators=not ledger_style,
            show_row_separators=ledger_style)
        self.rows = rows
        self.selection = selection
        self.ledger_style = ledger_style
        self.add_css_class("data-table")
        self.headers = []
        self.ledger_column_texts = []
        self.updating = False
        self.on_select = on_select
        if on_select:
            self.selection.connect("selection-changed", self._selected)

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
                factory.connect("setup", self._setup, title)
                factory.connect("bind", self._bind, index, title)
                column = Gtk.ColumnViewColumn.new(title, factory)
                column.set_resizable(True)
                width = 105 if title == "Date" or title in MONETARY else 175
                column.set_fixed_width(width)
                column.set_expand(title == "Memo" or index == len(headers) - 1)
                self.append_column(column)

            self.headers = headers

        identities = data.get("ids", [])
        items = [TableRow(row, identities[index] if index < len(identities) else None) for index,
            row in enumerate(data["rows"])]
        self.updating = True
        try:
            self.rows.splice(0, self.rows.get_n_items(), items)
            for index, item in enumerate(items):
                if item.identity in selected:
                    self.selection.select_item(index, False)
        finally:
            self.updating = False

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

    def _setup(self, _, item, title):
        widget = label("")
        widget.set_ellipsize(3)
        if self.ledger_style:
            widget.set_single_line_mode(True)

        widget.set_margin_start(7)
        widget.set_margin_end(7)
        widget.set_margin_top(5)
        widget.set_margin_bottom(5)
        if title in MONETARY:
            widget.set_xalign(1.0)
            widget.add_css_class("money")

        item.set_child(widget)

    def _bind(self, _, item, index, title):
        text = item.get_item().cells[index]
        widget = item.get_child()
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

    def _selected(self, selection, *_):
        if not self.updating:
            indexes = selection.get_selection()
            selected = [
                self.rows.get_item(indexes.get_nth(position)).identity for position in range(indexes.get_size())
            ]
            self.on_select([identity for identity in selected if identity is not None])

    def _activate(self, index, callback):
        item = self.rows.get_item(index)
        if item and item.identity is not None:
            callback(item.identity)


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
