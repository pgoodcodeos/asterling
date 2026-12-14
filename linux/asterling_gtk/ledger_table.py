"""The ledger's shared, two-line layout, including its native GTK editors."""

import weakref

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from .widgets import TableRow, amount_labels, label, scroller

POSTING_LABELS = {
    "document": ("Document posting", "Review posted document activity in Invoices, Bills, or Payments and Advances."),
    "adjustment": ("Journal adjustment", "Use Reverse Journal Adjustment to correct a posted adjustment."),
}


def single_line(text):
    return " ".join(text.splitlines())


class LedgerLayout:
    """Share font measurements and column widths across every ledger grid."""

    def __init__(self, reference):
        self.reference = reference
        self.widths = [140, 110, 90, 90, 90, 110]
        self.line_height = 26
        self.headers = ["Date", "Payee / Category", "Labels", "Money out", "Money in", "Balance"]
        self.values = [[], [], [], [], [], []]
        self.grids = weakref.WeakSet()
        self.viewport_width = 0
        self.on_resize = None
        self._sizing = None
        self._font_serial = None
        self._configured_font = None
        self._width_cache = {}
        self._text_layout = None
        self._font_source = 0
        self._resize_source = 0
        self._text_attributes = []
        for heading in (False, True):
            attributes = Pango.AttrList()
            attributes.insert(Pango.attr_font_features_new("tnum"))
            if heading:
                attributes.insert(Pango.attr_weight_new(Pango.Weight.BOLD))

            self._text_attributes.append(attributes)

        settings = Gtk.Settings.get_default()
        layout_ref = weakref.ref(self)

        def font_changed(*_):
            # Settings outlive windows; the callback must not retain this layout.
            if layout := layout_ref():
                layout._font_changed()

        settings.connect_object("notify::gtk-font-name", font_changed, reference)
        settings.connect_object("notify::gtk-xft-dpi", font_changed, reference)
        self.measure()

    def _font_changed(self):
        if not self._font_source:
            self._font_source = GLib.idle_add(self._measure_font)

    def _measure_font(self):
        self._font_source = 0
        return self.measure()

    def text_width(self, text, *, heading=False):
        serial = self.reference.get_pango_context().get_serial()
        if serial != self._font_serial:
            self._font_serial = serial
            self._width_cache.clear()
            self._text_layout = self.reference.create_pango_layout("")
            self._text_layout.set_font_description(self._configured_font)

        key = (text, heading)
        if key not in self._width_cache:
            if len(self._width_cache) >= 1024:
                self._width_cache.clear()

            self._text_layout.set_text(text, -1)
            self._text_layout.set_attributes(self._text_attributes[heading])
            self._width_cache[key] = self._text_layout.get_pixel_size()[0]

        return self._width_cache[key]

    def measure(self):
        settings = Gtk.Settings.get_default()
        font = Pango.FontDescription.from_string(settings.get_property("gtk-font-name"))

        # GTK can animate the widget's font through intermediate sizes. Reserve
        # the configured size immediately; the widget's Pango context supplies DPI.
        if self._configured_font is None or not self._configured_font.equal(font):
            self._configured_font = font
            self._font_serial = None

        sample = self.reference.create_pango_layout("Ag")
        sample.set_font_description(font)
        height = sample.get_pixel_size()[1]
        self.line_height = max(26, height + 8)

        # Reserve the calendar chevron and the compact text actions on the second line.
        self.widths = [max(self.text_width("2000-00-00") + 40, self.text_width("Save Cancel") + 24), 105, 85, 0, 0, 0]
        for index in (3, 4, 5):
            self.widths[index] = (
                max(self.text_width(self.headers[index], heading=True),
                    *(self.text_width(value) for value in self.values[index]), self.text_width("-$0,000.00"))
                + 24
            )
            if self.reference.header_labels:
                header = self.reference.header_labels[index]
                self.widths[index] = max(self.widths[index], header.measure(Gtk.Orientation.HORIZONTAL, -1)[0] + 16)

        self.base_widths = self.widths[:]
        self.fit_amounts()
        return GLib.SOURCE_REMOVE

    def fit_amounts(self):
        self.widths = self.base_widths[:]
        for editor in (self.reference.quick, self.reference.inline):
            if editor:
                for index, key in ((3, "debit"), (4, "credit")):
                    self.widths[index] = max(self.widths[index], self.text_width(editor.fields[key].get_text()) + 24)

        if self._refresh_grids() and self.on_resize:
            self.on_resize()

    @property
    def minimum_width(self):
        return sum(self.widths)

    def load(self, data, liability, balance=""):
        self.headers[3:5] = amount_labels(liability)
        self.values[3] = ["-" + row[3] for row in data["rows"] if row[3]]
        self.values[4] = [row[4] for row in data["rows"] if row[4]]
        self.values[5] = [balance, *(row[5] for row in data["rows"])]

    def grid(self):
        grid = Gtk.Grid(hexpand=True)
        self.prepare_grid(grid)
        return grid

    def prepare_grid(self, grid):
        grid.sizers = []
        grid.cells = []
        for index in range(6):
            # Zero-height guides establish identical columns even for spanning cells.
            sizer = Gtk.Box()
            grid.attach(sizer, index, 0, 1, 1)
            grid.sizers.append(sizer)

        self.grids.add(grid)
        self._size_grid(grid)

    def _size_grid(self, grid):
        widths = self.widths[:]
        extra = max(0, int(self.viewport_width) - sum(widths))
        widths[1] += (extra + 1) // 2
        widths[2] += extra // 2
        for widget, width in zip(grid.sizers, widths):
            widget.set_size_request(width, 0)

        for cell in grid.cells:
            cell.set_size_request(-1, self.line_height)

    def resize(self, width):
        width = int(width)
        if width == self.viewport_width:
            return

        self.viewport_width = width
        # Adjustment changes can arrive during allocation. Resize the grids once
        # that allocation has finished, including the header on GTK 4.8.
        if not self._resize_source:
            self._resize_source = GLib.idle_add(self._resize_grids)

    def _resize_grids(self):
        self._resize_source = 0
        self._refresh_grids()
        return GLib.SOURCE_REMOVE

    def _refresh_grids(self):
        sizing = (tuple(self.widths), self.line_height, self.viewport_width)
        if sizing == self._sizing:
            return False

        self._sizing = sizing
        for grid in self.grids:
            self._size_grid(grid)

        return True

    def cell(self, grid, widget, column, line, span=1):
        container = Gtk.Box(spacing=4, hexpand=False)
        container.add_css_class("ledger-cell")
        if line == 2:
            container.add_css_class("ledger-secondary")

        widget.set_hexpand(True)
        container.append(widget)
        grid.attach(container, column, line, span, 1)
        grid.cells.append(container)
        container.set_size_request(-1, self.line_height)
        return container


class LedgerEntry(Gtk.Grid):
    """A saved transaction; always two text lines, irrespective of imported newlines."""

    def __init__(self, layout, row, detail):
        # Use the same sizing guides as the header and the entry form.
        super().__init__(hexpand=True)
        layout.prepare_grid(self)
        self.add_css_class("ledger-record")
        self.labels = {}
        self.voided = detail["state"] == "voided"
        if self.voided:
            self.add_css_class("voided")

        posting = POSTING_LABELS.get(detail.get("posting_kind"))
        status = " · ".join(
            filter(
                None,
                (detail["state"].title() if detail["state"] != "posted" else "", detail["clearance"].title(),
                    "Reviewed" if detail["reviewed"] else "", "Tax-related" if detail["tax"] else "",
                    posting[0] if posting else ""),
            )
        )
        memo = " · ".join(filter(None, (status, row[7])))
        split_allocation = detail.get("split_allocation", False)
        category = "Split allocation" if split_allocation else detail["category"]
        category_help = (
            "Open the original split to change this account allocation."
            if split_allocation
            else detail.get("split_categories", "")
        )
        attachments = str(detail["attachments"]) if detail["attachments"] else ""
        self._line(layout, "date", row[0], 0, 1)
        self._line(layout, "payee", row[1], 1, 1, span=2)
        self._line(layout, "debit", "-" + row[3] if row[3] else "", 3, 1, money=True)
        self._line(layout, "credit", row[4], 4, 1, money=True)
        self._line(layout, "balance-spacer", "", 5, 1)
        receipt = self._line(layout, "attachments", attachments, 0, 2, secondary=True)
        if attachments:
            icon = Gtk.Image.new_from_icon_name("mail-attachment-symbolic")
            receipt.get_parent().prepend(icon)
            receipt.get_parent().set_tooltip_text(f"{attachments} attachment(s)")

        self._line(layout, "category", category, 1, 2, secondary=True, help_text=category_help)
        self._line(layout, "labels", detail["labels"], 2, 2, secondary=True)
        self._line(layout, "memo", memo, 3, 2, span=2, secondary=True)
        self._line(layout, "balance", row[5], 5, 2, money=True)
        self.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [
                ", ".join(
                    filter(
                        None,
                        (row[0], row[1], category, detail["labels"], f"{layout.headers[3]} {row[3]}" if row[3] else "",
                            f"{layout.headers[4]} {row[4]}" if row[4] else "", f"Running balance {row[5]}", status,
                            f"{attachments} attachments" if attachments else "", row[7]),
                    )
                )
            ],
        )

    def _line(self, layout, key, text, column, line, span=1, *, money=False, secondary=False, help_text=""):
        widget = label(single_line(text), secondary=secondary)
        if self.voided:
            attributes = Pango.AttrList()
            attributes.insert(Pango.attr_strikethrough_new(True))
            widget.set_attributes(attributes)
            widget.add_css_class("dim-label")

        widget.set_single_line_mode(True)
        widget.set_wrap(False)
        if not money and key != "date":
            widget.set_ellipsize(Pango.EllipsizeMode.END)
            widget.set_max_width_chars(1)

        if money:
            widget.set_xalign(1)
            widget.add_css_class("money")
            if key == "debit" and text and not self.voided:
                widget.add_css_class("error")

        widget.set_tooltip_text(help_text or text or None)
        layout.cell(self, widget, column, line, span)
        self.labels[key] = widget
        return widget


class LedgerTable(Gtk.Box):
    def __init__(self, on_activate, on_select, on_context=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        self.quick = self.inline = None
        self.header_labels = []
        self.layout = LedgerLayout(self)
        self.rows = Gio.ListStore.new(TableRow)
        self.selection = Gtk.MultiSelection.new(self.rows)
        self.selection.connect("selection-changed", self._selected)
        self.on_activate, self.on_select = on_activate, on_select
        self.on_context = on_context
        self.bound_items = {}
        self.saved_transaction_id = None
        self.updating = False
        self.data = {"rows": [], "details": [], "ids": []}
        self.busy = False
        self.pending_scroll = None
        self.scroll_source = self.end_source = self.focus_source = 0
        self.scroll_serial = 0
        self.header = self.layout.grid()
        self.header.add_css_class("ledger-header")
        for index, title in enumerate(self.layout.headers):
            widget = label(title)
            widget.add_css_class("heading")
            widget.set_single_line_mode(True)
            if index in (1, 2):
                widget.set_ellipsize(Pango.EllipsizeMode.END)
                widget.set_max_width_chars(1)

            if index >= 3:
                widget.set_xalign(1)

            self.layout.cell(self.header, widget, index, 1)
            self.header_labels.append(widget)

        self.header_scroll = Gtk.ScrolledWindow(child=self.header, hexpand=True,
            hscrollbar_policy=Gtk.PolicyType.EXTERNAL, vscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True)
        self.append(self.header_scroll)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        factory.connect("unbind", self._unbind)
        self.view = Gtk.ListView(model=self.selection, factory=factory)
        self.view.add_css_class("ledger-list")
        self.view.connect("activate", self._activate)
        self.view.connect("map", lambda *_: self._schedule_scroll())
        self.view.connect("unmap", lambda *_: self._cancel_navigation())
        self.view.connect("unmap", lambda *_: self._close_context())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._context_key)
        self.view.add_controller(keys)
        self.scroll = scroller(self.view)
        self.scroll.get_vadjustment().connect("notify::page-size", lambda *_: self._schedule_scroll())
        self.header_scroll.set_hadjustment(self.scroll.get_hadjustment())
        self.scroll.get_hadjustment().connect("changed",
            lambda adjustment: self.layout.resize(adjustment.get_page_size()))
        self.append(self.scroll)
        # Keep the native surface alive for GTK's pending tooltip queries.
        self.context_popover = Gtk.PopoverMenu()
        self.append(self.context_popover)

    def _setup(self, _factory, item):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        item.set_child(box)
        click = Gtk.GestureClick(button=3)

        def pressed(gesture, _count, x, y):
            if self._popup_context(item, x, y):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)

        click.connect("pressed", pressed)
        box.add_controller(click)

    def _bind(self, _factory, item):
        record = item.get_item()
        editor = record.editor
        widget = editor if editor else LedgerEntry(self.layout, *record.cells)
        parent = widget.get_parent()
        if parent:
            parent.remove(widget)

        item.get_child().append(widget)
        saved = editor is None
        if saved:
            self.bound_items[record.identity] = item
            if self.saved_transaction_id is not None and record.identity == self.saved_transaction_id:
                widget.add_css_class("ledger-saved")

        item.set_selectable(saved and self.inline is None)
        item.set_activatable(saved and self.inline is None)
        item.get_child().set_sensitive(True)
        widget.set_sensitive(not self.busy and (editor is self.inline or self.inline is None))

    def _unbind(self, _factory, item):
        self._close_context()

        record = item.get_item()
        if record and self.bound_items.get(record.identity) is item:
            self.bound_items.pop(record.identity, None)

        box = item.get_child()
        if child := box.get_first_child():
            box.remove(child)

    def set_saved_transaction(self, identity):
        previous = self.saved_transaction_id
        if previous == identity:
            return

        self.saved_transaction_id = identity
        for saved_id in (previous, identity):
            if item := self.bound_items.get(saved_id):
                widget = item.get_child().get_first_child()
                if saved_id == identity:
                    widget.add_css_class("ledger-saved")
                else:
                    widget.remove_css_class("ledger-saved")

    def _context_key(self, _controller, key, _code, modifiers):
        if key != Gdk.KEY_Menu and not (key == Gdk.KEY_F10 and modifiers & Gdk.ModifierType.SHIFT_MASK):
            return False

        root = self.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Window) else None
        if isinstance(focus, (Gtk.Text, Gtk.Entry)) or (
            self.quick and focus and (focus is self.quick or focus.is_ancestor(self.quick))
        ):
            return False

        if focus is not None:
            for item in self.bound_items.values():
                row = item.get_child().get_parent()
                if focus is row or focus.is_ancestor(row):
                    return self._popup_context(item, 20, 15)

        for identity in self.selected_ids():
            if item := self.bound_items.get(identity):
                return self._popup_context(item, 20, 15)

        return False

    def _popup_context(self, item, x, y):
        record = item.get_item()
        if not self.on_context or not record or record.identity is None or self.busy or self.inline:
            return False

        position = item.get_position()
        if not self.selection.is_selected(position):
            self.selection.select_item(position, True)

        result = self.on_context(record.identity)
        if result is None:
            return False

        positioned, bounds = item.get_child().compute_bounds(self)
        if not positioned:
            return False

        self._cancel_navigation()
        self._close_context()
        model, actions = result
        popover = self.context_popover
        popover.set_menu_model(model)
        popover.insert_action_group("transaction", actions)
        rectangle = Gdk.Rectangle()
        rectangle.x, rectangle.y = int(bounds.get_x() + x), int(bounds.get_y() + y)
        rectangle.width, rectangle.height = 1, 1
        popover.set_pointing_to(rectangle)
        popover.popup()
        return True

    def _close_context(self):
        if self.context_popover.get_visible():
            self.context_popover.popdown()

    def load_ledger(self, data, selected, liability, *, quick, inline):
        self.data = data
        self.quick, self.inline = quick, inline
        balance = self.quick.balance.get_text() if self.quick else ""
        self.layout.load(data, liability, balance)
        for widget, title in zip(self.header_labels, self.layout.headers):
            widget.set_text(title)

        self.layout.measure()
        self._reload(selected)

    def set_editors(self, quick, inline):
        if (self.quick, self.inline) != (quick, inline):
            self.quick, self.inline = quick, inline
            self.layout.fit_amounts()
            self._reload()

    def _reload(self, selected=None):
        self._close_context()
        position = self.scroll.get_vadjustment().get_value()
        self._cancel_navigation()
        selected = set(self.selected_ids() if selected is None else selected)
        root = self.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Window) else None
        if isinstance(focus, (Gtk.Text, Gtk.Entry)) and focus.is_ancestor(self):
            root.set_focus(None)

        items = []
        for identity, row, detail in zip(self.data["ids"], self.data["rows"], self.data["details"]):
            editor = self.inline if self.inline and self.inline.edit["id"] == identity else None
            items.append(TableRow((row, detail), identity, editor=editor))

        if self.quick:
            items.append(TableRow((), editor=self.quick))

        self.updating = True
        try:
            self.rows.splice(0, self.rows.get_n_items(), items)
            for index, item in enumerate(items):
                if item.identity in selected:
                    self.selection.select_item(index, False)
        finally:
            self.updating = False

        self.pending_scroll = ("position", position, None)
        self._schedule_scroll()

    def set_busy(self, busy):
        self.busy = busy
        if busy:
            self._close_context()

        self.view.set_sensitive(not busy)
        if self.quick:
            self.quick.set_sensitive(not busy and self.inline is None)

        if self.inline:
            self.inline.set_sensitive(not busy)

    def selected_ids(self):
        selected = self.selection.get_selection()
        return [
            identity
            for position in range(selected.get_size())
            if (identity := self.rows.get_item(selected.get_nth(position)).identity) is not None
        ]

    def _selected(self, *_):
        if not self.updating:
            self.on_select(self.selected_ids())

    def _activate(self, _view, index):
        item = self.rows.get_item(index)
        if item and item.identity is not None and not self.inline:
            self.on_activate(item.identity)

    def scroll_to(self, index, *, focus=False):
        self._cancel_focus()
        self._queue_scroll(index, focus)

    def focus_row(self, index):
        self.scroll_to(index, focus=True)

    def _queue_scroll(self, index, focus=False):
        self._cancel_scroll()
        self.pending_scroll = ("item", index, focus)
        self._schedule_scroll()

    def _schedule_scroll(self):
        if self.pending_scroll is not None and not self.scroll_source:
            self.scroll_source = GLib.idle_add(self._scroll_pending)

    def _cancel_scroll(self):
        self.scroll_serial += 1
        self.pending_scroll = None
        for name in ("scroll_source", "end_source"):
            source = getattr(self, name)
            if source:
                GLib.source_remove(source)
                setattr(self, name, 0)

    def _cancel_navigation(self):
        self._cancel_scroll()
        self._cancel_focus()

    def _cancel_focus(self):
        if self.focus_source:
            GLib.source_remove(self.focus_source)
            self.focus_source = 0

    def _scroll_pending(self):
        self.scroll_source = 0
        if not self.view.get_mapped() or self.pending_scroll is None:
            return GLib.SOURCE_REMOVE

        if self.scroll.get_vadjustment().get_page_size() <= 0:
            # Mapping precedes allocation. Scrolling a virtual list before its
            # viewport exists can leave a full page outside the rendered range.
            # The adjustment's page-size notification resumes pending navigation.
            return GLib.SOURCE_REMOVE

        kind, index, focus = self.pending_scroll
        self.pending_scroll = None
        if kind == "position":
            self.scroll.get_vadjustment().set_value(index)
            return GLib.SOURCE_REMOVE

        if not 0 <= index < self.rows.get_n_items():
            return GLib.SOURCE_REMOVE

        if focus:
            self.view.grab_focus()

        if native_scroll := getattr(self.view, "scroll_to", None):
            native_scroll(index, Gtk.ListScrollFlags.FOCUS if focus else Gtk.ListScrollFlags.NONE, None)
        else:
            self.view.activate_action("list.scroll-to-item", GLib.Variant("u", index))

        if index == self.rows.get_n_items() - 1:
            # Older GTK versions only ensure visibility, which can expose just the
            # first control line after the editor's height changes with the font.
            self.end_source = GLib.timeout_add(30, self._scroll_to_end, self.scroll_serial)

        return GLib.SOURCE_REMOVE

    def _scroll_to_end(self, serial):
        self.end_source = 0
        if serial == self.scroll_serial and self.get_mapped():
            adjustment = self.scroll.get_vadjustment()
            adjustment.set_value(max(0, adjustment.get_upper() - adjustment.get_page_size()))

        return GLib.SOURCE_REMOVE

    def focus_editor(self, editor):
        self._cancel_focus()
        index = self.data["ids"].index(editor.edit["id"]) if editor.edit else len(self.data["ids"])
        self._queue_scroll(index)
        attempts = 0

        def focus():
            nonlocal attempts
            if editor is not (self.inline or self.quick) or self.busy or editor.app.workflow.get_visible():
                self.focus_source = 0
                return GLib.SOURCE_REMOVE

            attempts += 1
            if editor.get_mapped():
                editor.focus_payee()
                self._queue_scroll(index)
                self.focus_source = 0
                return GLib.SOURCE_REMOVE

            if attempts >= 12:
                self.focus_source = 0
                return GLib.SOURCE_REMOVE

            return GLib.SOURCE_CONTINUE

        self.focus_source = GLib.timeout_add(20, focus)
