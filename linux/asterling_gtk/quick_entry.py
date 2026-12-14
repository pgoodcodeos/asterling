from datetime import date

from gi.repository import Gdk, Gtk

from .widgets import amount_labels, button, date_entry, label, scroller

CLASSIFICATION_FIELDS = ("payee", "debit", "credit")


def label_names(text):
    return [name for part in text.split(",") if (name := part.strip())]


class QuickEntry(Gtk.Box):
    def __init__(self, app, edit=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.edit = edit
        self.fields = {}
        self.original = {}
        self.automatic = {}
        self.manual = set()
        self.previewed = None
        self.liability = app.window.is_liability
        self.remembered = []
        self.updating = False
        self.add_css_class("quick-entry")
        self.layout = app.window.table.layout
        self.grid = self.layout.grid()
        self.append(self.grid)
        day = self._entry("date", "Date")
        day.set_text(edit["date"] if edit else str(date.today()))
        self.layout.cell(self.grid, date_entry(day, compact=True), 0, 1)
        self.layout.cell(self.grid, self._entry("payee", "Payee"), 1, 1, 2)
        debit, credit = amount_labels(self.liability)
        self.layout.cell(self.grid, self._entry("debit", debit), 3, 1)
        self.layout.cell(self.grid, self._entry("credit", credit), 4, 1)
        self.layout.cell(self.grid, label(""), 5, 1)
        actions = Gtk.Box(spacing=8)
        self.submit_button = button("Save" if edit else "Add", self.submit, classes=("flat", "ledger-action"))
        self.submit_button.set_tooltip_text("Save transaction (Return)" if edit else "Add transaction (Return)")
        self.submit_button.set_sensitive(edit is not None)
        actions.append(self.submit_button)
        if edit:
            cancel = button("Cancel", app.cancel_edit, classes=("flat", "ledger-action"))
            cancel.set_tooltip_text("Cancel edit (Escape)")
            actions.append(cancel)
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", self._key_pressed)
            self.add_controller(keys)

        self.layout.cell(self.grid, actions, 0, 2)
        self.category_options = []
        category = Gtk.Box(spacing=3)
        category.append(self._entry("category", "Category"))
        self.category_popover = Gtk.Popover()
        self.categories = Gtk.MenuButton(icon_name="pan-down-symbolic", tooltip_text="Choose a category",
            popover=self.category_popover)
        self.categories.add_css_class("ledger-picker")
        self.category_popover.connect("notify::visible",
            lambda *_: self._category_choices() if self.category_popover.get_visible() else None)
        category.append(self.categories)
        self.layout.cell(self.grid, category, 1, 2)
        labels = Gtk.Box(spacing=3)
        labels.append(self._entry("labels", "Labels (comma separated)"))
        self.fields["labels"].set_placeholder_text("Labels")
        self.suggested = Gtk.Button(icon_name="tag-symbolic", tooltip_text="Apply Suggested Labels")
        self.suggested.add_css_class("flat")
        self.suggested.add_css_class("ledger-action")
        self.suggested.connect("clicked", lambda *_: self._apply_labels())
        self.suggested.set_visible(False)
        labels.append(self.suggested)
        self.layout.cell(self.grid, labels, 2, 2)
        self.layout.cell(self.grid, self._entry("memo", "Memo"), 3, 2, 2)
        self.balance = label("")
        self.balance.set_xalign(1)
        self.balance.add_css_class("money")
        self.layout.cell(self.grid, self.balance, 5, 2)
        if edit:
            self._set_fields(edit["fields"])
            self.original = self.classification_input()

    def _entry(self, key, title):
        field = Gtk.Entry(placeholder_text=title, width_chars=1, max_width_chars=1, hexpand=True, enable_undo=True,
            has_frame=False)
        field.set_tooltip_text(title)
        field.update_property([Gtk.AccessibleProperty.LABEL], [title])
        if key in {"debit", "credit"}:
            field.set_placeholder_text("0.00")
            field.set_alignment(1)
            field.add_css_class("money")

        field.connect("activate", lambda *_: self.submit())
        if key != "date":
            field.connect("changed", self._changed, key)

        if key in CLASSIFICATION_FIELDS:
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda *_: self.app.lookup_classification(self))
            field.add_controller(focus)

        self.fields[key] = field
        return field

    def _key_pressed(self, _controller, key, *_):
        if key == Gdk.KEY_Escape and not self.app.busy:
            self.app.cancel_edit()
            return True

        return False

    def set_categories(self, options):
        self.category_options = list(options)

    def _category_choices(self):
        query = self.fields["category"].get_text().strip().casefold()
        matches = [name for name in self.category_options if len(query) < 3 or query in name.casefold()]
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        def choose(name):
            self.fields["category"].set_text(name)
            self.category_popover.popdown()

        for name in matches:
            choices.append(button(name, lambda value=name: choose(value), classes=("flat",)))

        if not matches:
            choices.append(label("No matching categories", secondary=True))

        scroll = scroller(choices)
        scroll.set_min_content_width(200)
        scroll.set_max_content_height(280)
        scroll.set_propagate_natural_height(True)
        self.category_popover.set_child(scroll)

    def set_liability(self, liability):
        if self.liability == liability:
            return

        self.liability = liability
        for key, caption in zip(("debit", "credit"), amount_labels(liability)):
            field = self.fields[key]
            field.set_tooltip_text(caption)
            field.update_property([Gtk.AccessibleProperty.LABEL], [caption])

    def classification_input(self):
        return {key: self.fields[key].get_text() for key in CLASSIFICATION_FIELDS}

    def should_lookup(self, values):
        payee = values["payee"].strip()
        if not self.edit:
            return bool(payee)

        debit, credit = bool(values["debit"].strip()), bool(values["credit"].strip())
        return (
            bool(payee)
            and debit != credit
            and (payee.casefold() != self.original["payee"].casefold() or debit != bool(self.original["debit"]))
        )

    def classify(self, values, response):
        if self.edit:
            self.remembered = label_names(response["labels"]) if response["has_direction"] else []
            self._update_label_button()
            return

        self.automatic = {key: response[key] for key in ("category", "labels") if key not in self.manual}
        self._set_fields(self.automatic)
        self.previewed = values
        self._update_submit()

    def _set_fields(self, values):
        self.updating = True
        try:
            for key, value in values.items():
                self.fields[key].set_text(value)
        finally:
            self.updating = False

    def _changed(self, _field, key):
        if self.updating:
            return

        if key in {"category", "labels"}:
            self.manual.add(key)
            self.automatic.pop(key, None)
        elif key in CLASSIFICATION_FIELDS:
            self._set_fields(dict.fromkeys(self.automatic, ""))
            self.automatic.clear()
            self.previewed = None
            self.remembered = []

        if key in {"debit", "credit"}:
            self.layout.fit_amounts()

        if key == "category" and self.category_popover.get_visible():
            self._category_choices()

        self._update_label_button()
        self._update_submit()

    def _has_draft_input(self):
        return any(widget.get_text().strip() for key, widget in self.fields.items() if key != "date")

    def _update_submit(self):
        if self.edit is None:
            self.submit_button.set_sensitive(self._has_draft_input())

    def _additional_labels(self):
        existing = {name.casefold() for name in label_names(self.fields["labels"].get_text())}
        return [name for name in self.remembered if name.casefold() not in existing]

    def _update_label_button(self):
        missing = self._additional_labels() if self.remembered else []
        self.suggested.set_visible(bool(missing))
        self.suggested.set_tooltip_text(", ".join(missing) if missing else None)

    def _apply_labels(self):
        current = label_names(self.fields["labels"].get_text())
        self.fields["labels"].set_text(", ".join(current + self._additional_labels()))

    def submit(self):
        values = {key: widget.get_text() for key, widget in self.fields.items()}
        if self.edit:
            self.app.request("ledger.edit_transaction", values,
                {"transaction": self.edit["id"], "inline": True, "edit_version": self.edit.get("edit_version")})
        elif self._has_draft_input():
            values["classification_previewed"] = (
                self.previewed == self.classification_input() or "labels" in self.manual
            )
            self.app.request("ledger.new_transaction", values, {"quick": True})

    def focus_payee(self):
        self.fields["payee"].grab_focus()

    def clear(self):
        self._set_fields({key: str(date.today()) if key == "date" else "" for key in self.fields})
        self.manual.clear()
        self.automatic.clear()
        self.previewed = None
        self._update_submit()
