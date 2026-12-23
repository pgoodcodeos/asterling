from datetime import date

import wx
import wx.adv

AMOUNT_FIELDS = ("debit", "credit")
CLASSIFICATION_FIELDS = ("payee", *AMOUNT_FIELDS)
SUGGESTED_FIELDS = ("category", "labels")


def amount_labels(liability):
    return ("Increase owed", "Payment") if liability else ("Money out", "Money in")


def label_names(text):
    return [name for part in text.split(",") if (name := part.strip())]


class EntryForm(wx.Panel):
    def __init__(self, parent, ledger, edit=None):
        super().__init__(parent)
        self.ledger = ledger
        self.account = ledger.frame.account
        self.edit = edit
        self.fields = {}
        self.captions = {}
        self.automatic = {}
        self.manual = set()
        self.previewed = None
        self.remembered = []
        self.categories = ()
        self.busy = False
        gap = self.FromDIP(8)

        content = wx.BoxSizer(wx.VERTICAL)
        heading = wx.BoxSizer(wx.HORIZONTAL)
        self.title = wx.StaticText(self, label="Edit Transaction" if edit else "New Transaction")
        self.title.SetFont(self.title.GetFont().Bold())
        heading.Add(self.title, 1, wx.ALIGN_CENTER_VERTICAL)
        self.apply_labels = wx.Button(self, label="Apply Suggested Labels")
        self.apply_labels.Bind(wx.EVT_BUTTON, self._apply_labels)
        heading.Add(self.apply_labels)
        self.apply_labels.Hide()
        content.Add(heading, 0, wx.EXPAND | wx.BOTTOM, gap)

        grid = wx.GridBagSizer(gap, gap)
        date_panel = self._field("date", "Date")
        date_row = date_panel.GetSizer()
        calendar_row = wx.BoxSizer(wx.HORIZONTAL)
        control = self.fields["date"]
        date_row.Detach(control)
        calendar_row.Add(control, 1, wx.ALIGN_CENTER_VERTICAL)
        calendar = wx.Button(date_panel, label="…", style=wx.BU_EXACTFIT, name="Choose date")
        calendar.SetToolTip("Choose a date from the calendar")
        calendar.Bind(wx.EVT_BUTTON, self._choose_date)
        calendar_row.Add(calendar, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, self.FromDIP(3))
        date_row.Add(calendar_row, 0, wx.EXPAND)
        grid.Add(date_panel, pos=(0, 0), flag=wx.EXPAND)

        debit, credit = amount_labels(ledger.is_liability)
        for key, caption, row, column, width, span in (
            ("payee", "Payee", 0, 1, 130, 2), ("debit", debit, 0, 3, 88, 1),
            ("credit", credit, 0, 4, 88, 1), ("category", "Category", 1, 0, 125, 1),
            ("labels", "Labels", 1, 1, 100, 1), ("memo", "Memo", 1, 2, 80, 1),
        ):
            panel = self._field(key, caption, width=width)
            grid.Add(panel, pos=(row, column), span=(1, span), flag=wx.EXPAND)

        # Keep the keyboard order on the first line before moving to the second line.
        actions = wx.BoxSizer(wx.HORIZONTAL)
        if edit:
            cancel = wx.Button(self, label="Cancel")
            cancel.Bind(wx.EVT_BUTTON, lambda _event: ledger.cancel_edit())
            actions.Add(cancel, 0, wx.RIGHT | wx.ALIGN_BOTTOM, gap)

        self.submit_button = wx.Button(self, label="Save" if edit else "Add")
        self.submit_button.Bind(wx.EVT_BUTTON, lambda _event: self.submit())
        actions.Add(self.submit_button, 0, wx.ALIGN_BOTTOM)
        grid.Add(actions, pos=(1, 3), span=(1, 2), flag=wx.ALIGN_RIGHT | wx.ALIGN_BOTTOM)
        for column in (1, 2):
            grid.AddGrowableCol(column)

        content.Add(grid, 0, wx.EXPAND)
        self.SetSizer(content)
        self.default_date = date.today().isoformat()
        self.original = ({"date": edit["date"], **edit["fields"]} if edit else {})
        self._set_fields(self.original if edit else {"date": self.default_date})
        self.original_display = self.values() if edit else {}
        self._update_submit()
        self.Bind(wx.EVT_CHAR_HOOK, self._key)

    def _field(self, key, caption, *, width=110):
        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        label = wx.StaticText(panel, label=caption)
        layout.Add(label, 0, wx.BOTTOM, self.FromDIP(3))
        style = wx.TE_PROCESS_ENTER | (wx.TE_RIGHT if key in AMOUNT_FIELDS else 0)
        control = wx.TextCtrl(panel, style=style, name=caption, size=(self.FromDIP(width), -1))
        control.Bind(wx.EVT_TEXT_ENTER, lambda _event: self.submit())
        control.Bind(wx.EVT_TEXT, lambda event: self._changed(event, key))
        if key in CLASSIFICATION_FIELDS:
            control.Bind(wx.EVT_KILL_FOCUS, self._classification_focus_lost)

        if key in AMOUNT_FIELDS:
            control.SetHint("0.00")
        elif key == "date":
            control.SetHint("YYYY-MM-DD")
        elif key == "labels":
            control.SetToolTip("Separate multiple labels with commas.")

        layout.Add(control, 0, wx.EXPAND)
        panel.SetSizer(layout)
        self.fields[key] = control
        self.captions[key] = label
        return panel

    def _key(self, event):
        if event.GetKeyCode() == wx.WXK_ESCAPE and self.edit and not self.busy:
            self.ledger.cancel_edit()
            return

        event.Skip()

    def _choose_date(self, _event):
        with wx.Dialog(self, title="Choose Date") as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            try:
                value = date.fromisoformat(self.fields["date"].GetValue())
            except ValueError:
                value = date.today()

            if value.year < 1601:
                value = date.today()

            selected = wx.DateTime.FromDMY(value.day, value.month - 1, value.year)
            calendar = wx.adv.CalendarCtrl(dialog, date=selected)
            layout.Add(calendar, 0, wx.ALL, self.FromDIP(12))
            layout.Add(dialog.CreateSeparatedButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL,
                self.FromDIP(12))
            dialog.SetSizerAndFit(layout)
            calendar.Bind(wx.adv.EVT_CALENDAR, lambda _event: dialog.EndModal(wx.ID_OK))
            if dialog.ShowModal() == wx.ID_OK:
                self.fields["date"].SetValue(calendar.GetDate().FormatISODate())

    def set_account(self, liability, categories):
        for key, caption in zip(AMOUNT_FIELDS, amount_labels(liability)):
            if self.captions[key].GetLabel() != caption:
                self.captions[key].SetLabel(caption)
                self.fields[key].SetName(caption)

        names = tuple(categories)
        if names != self.categories:
            self.categories = names
            self.fields["category"].AutoComplete(list(names))

    def values(self):
        return {key: widget.GetValue() for key, widget in self.fields.items()}

    def classification_input(self, values=None):
        if values is None:
            return {key: self.fields[key].GetValue() for key in CLASSIFICATION_FIELDS}

        return {key: values[key] for key in CLASSIFICATION_FIELDS}

    def should_lookup(self, values):
        payee = values["payee"].strip()
        if not self.edit:
            return bool(payee) and values != self.previewed

        debit, credit = bool(values["debit"].strip()), bool(values["credit"].strip())
        return (
            bool(payee) and debit != credit and values != self.previewed
            and (payee.casefold() != self.original["payee"].casefold() or debit != bool(self.original["debit"]))
        )

    def classify(self, response, values):
        if self.edit:
            self.remembered = label_names(response["labels"]) if response["has_direction"] else []
        else:
            self.automatic = {key: response[key] for key in SUGGESTED_FIELDS if key not in self.manual}
            self._set_fields(self.automatic)

        self.previewed = values
        self._update_labels()
        self._update_submit()

    def _set_fields(self, values):
        for key, value in values.items():
            self.fields[key].ChangeValue(value)

    def _changed(self, event, key):
        event.Skip()
        if key in SUGGESTED_FIELDS:
            self.manual.add(key)
            self.automatic.pop(key, None)
        elif key in CLASSIFICATION_FIELDS:
            if self.automatic:
                self._set_fields(dict.fromkeys(self.automatic, ""))
                self.automatic.clear()

            self.previewed = None
            self.remembered = []

        self._update_labels()
        self._update_submit()

    def _classification_focus_lost(self, event):
        event.Skip()
        if not self.busy:
            self.ledger.lookup_classification(self)

    def _has_draft_input(self, values=None):
        if values is None:
            return any(control.GetValue().strip() for key, control in self.fields.items() if key != "date")

        return any(value.strip() for key, value in values.items() if key != "date")

    def _update_submit(self):
        self.submit_button.Enable(not self.busy and (self.edit is not None or self._has_draft_input()))

    def _additional_labels(self):
        current = {name.casefold() for name in label_names(self.fields["labels"].GetValue())}
        return [name for name in self.remembered if name.casefold() not in current]

    def _update_labels(self):
        labels = self._additional_labels() if self.remembered else []
        self.apply_labels.SetToolTip(", ".join(labels))
        if self.apply_labels.IsShown() != bool(labels):
            self.apply_labels.Show(bool(labels))
            self.Layout()

    def _apply_labels(self, _event):
        current = label_names(self.fields["labels"].GetValue())
        self.fields["labels"].SetValue(", ".join([*current, *self._additional_labels()]))

    def submit(self):
        if self.busy or not self.ledger.is_current_editor(self):
            return

        values = self.values()
        if self.edit:
            # Single-line controls can change line breaks in existing text as they display it.
            values = {key: self.original[key] if value == self.original_display[key] else value
                for key, value in values.items()}
            self.ledger.frame.request("ledger.edit_transaction", values,
                {"account": self.account, "transaction": self.edit["id"], "inline": True,
                    "edit_version": self.edit.get("edit_version")})
        elif self._has_draft_input(values):
            values["classification_previewed"] = (
                "labels" in self.manual or self.previewed == self.classification_input(values)
            )
            self.ledger.frame.request("ledger.new_transaction", values, {"account": self.account, "quick": True})

    def focus_payee(self):
        self.fields["payee"].SetFocus()

    def has_unsaved_changes(self):
        if self.edit:
            return self.values() != self.original_display

        return self.fields["date"].GetValue() != self.default_date or self._has_draft_input()

    def refresh_date(self):
        if not self.edit and not self.has_unsaved_changes():
            today = date.today().isoformat()
            if today != self.default_date:
                self.default_date = today
                self.fields["date"].ChangeValue(today)

    def set_busy(self, busy):
        self.busy = busy
        self.Enable(not busy)
        self._update_submit()

    def clear(self):
        self.default_date = date.today().isoformat()
        self._set_fields({key: self.default_date if key == "date" else "" for key in self.fields})
        self.manual.clear()
        self.automatic.clear()
        self.previewed = None
        self.remembered = []
        self._update_labels()
        self._update_submit()
