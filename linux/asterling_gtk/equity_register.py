from gi.repository import Gdk, Gio, GLib, Gtk

from .widgets import NativeTable, button, inset, label, scroller


class EquityRegister(Gtk.Box):
    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        inset(self, 15)
        self.app = app
        self.identity = None
        self.commands = []
        heading = Gtk.Box(spacing=8)
        self.name = label("")
        self.name.add_css_class("title-2")
        self.name.set_ellipsize(3)
        self.name.set_hexpand(True)
        heading.append(self.name)
        self.balance = label("")
        self.balance.add_css_class("heading")
        self.balance.add_css_class("money")
        self.balance.set_wrap(True)
        self.balance.set_tooltip_text("Includes posted entries.")
        heading.append(self.balance)
        self.menu = Gio.Menu()
        self.actions = Gtk.MenuButton(label="Equity Actions", menu_model=self.menu)
        heading.append(self.actions)
        self.append(heading)

        self.table = NativeTable(on_activate=self.open_entry, ledger_style=True)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._activate_selected)
        self.table.add_controller(keys)
        self.empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER, vexpand=True)
        title = label("No Posted Entries", secondary=True)
        self.empty.append(title)
        self.empty.append(button("Record Contribution…", self.record_contribution, classes=("suggested-action",)))
        self.scroll = scroller(self.empty)
        self.scroll.get_vadjustment().connect("changed", self._scroll_to_latest)
        self.scroll_pending = False
        self.append(self.scroll)

        footer = Gtk.Box(spacing=8)
        self.pagination = Gtk.Box(spacing=8)
        footer.append(self.pagination)
        footer.append(Gtk.Box(hexpand=True))
        self.open_button = button("Open Entry", self._open_selected_entry)
        self.open_button.set_sensitive(False)
        footer.append(self.open_button)
        self.append(footer)
        self.table.selection.connect("notify::selected-item", self._update_open_button)

    @property
    def has_entries(self):
        return self.scroll.get_child() is self.table

    def load(self, response):
        identity = response["equity_register_id"]
        selected = self.table.selection.get_selected_item() if self.identity == identity else None
        self.identity = identity
        self.name.set_text(response["title"])
        self.name.set_tooltip_text(response["title"])
        self.balance.set_text(f"Posted balance   {response['posted_balance']}")
        self._update_actions(response["buttons"])

        table = response["table"]
        has_entries = bool(table["ids"])
        if self.has_entries != has_entries:
            self.scroll.set_child(self.table if has_entries else self.empty)

        self.open_button.set_visible(has_entries)
        self.table.load(table, (selected.identity,) if selected else ())
        if has_entries and not self.scroll_pending:
            self.scroll_pending = True
            self.scroll.add_tick_callback(self._finish_scroll)

    def _update_actions(self, commands):
        self.actions.popdown()
        if commands == self.commands:
            return

        self.commands = commands
        self.menu.remove_all()
        actions = Gio.SimpleActionGroup()
        while child := self.pagination.get_first_child():
            self.pagination.remove(child)

        for index, command in enumerate(commands):
            if command["action"] == "equity.register":
                if "equity" in command.get("context", {}):
                    self.pagination.append(button(command["title"], lambda item=command: self.app.invoke(item)))
                continue

            key = f"action-{index}"
            action = Gio.SimpleAction.new(key, None)
            action.set_enabled(command.get("enabled", True))
            action.connect("activate", lambda _, __, item=command: self.app.invoke(item))
            actions.add_action(action)
            self.menu.append(command["title"], f"equity.{key}")

        self.actions.insert_action_group("equity", actions)

    def _scroll_to_latest(self, adjustment):
        if self.scroll_pending and self.has_entries and adjustment.get_page_size():
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())

    def _finish_scroll(self, *_):
        # Let layout update the adjustment before scrolling.
        def after_layout():
            self._scroll_to_latest(self.scroll.get_vadjustment())
            self.scroll_pending = False
            return GLib.SOURCE_REMOVE

        GLib.idle_add(after_layout)
        return GLib.SOURCE_REMOVE

    def _update_open_button(self, selection, _property):
        item = selection.get_selected_item()
        self.open_button.set_sensitive(item is not None)
        self.open_button.set_label("Show in Ledger" if item is not None and item.identity > 0 else "Open Entry")

    def _open_selected_entry(self):
        if item := self.table.selection.get_selected_item():
            self.open_entry(item.identity)

    def record_contribution(self):
        if self.identity is not None:
            self.app.request("assets.owner_contribution", context={"equity": self.identity})

    def _activate_selected(self, _controller, key, _code, modifiers):
        if key not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) or modifiers & Gtk.accelerator_get_default_mod_mask():
            return False

        self._open_selected_entry()
        return True

    def open_entry(self, identity):
        if self.identity is not None and identity is not None:
            self.app.request("equity.entry", context={"transaction": identity, "equity": self.identity})
