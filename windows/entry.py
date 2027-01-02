from datetime import date

import wx
import wx.adv

AMOUNT_FIELDS = ("debit", "credit")
CLASSIFICATION_FIELDS = ("payee", *AMOUNT_FIELDS)
SUGGESTED_FIELDS = ("category", "labels")
BUTTON_STYLE = wx.BU_EXACTFIT | wx.WANTS_CHARS | wx.BORDER_NONE


def amount_labels(liability):
    return ("Increase owed", "Payment") if liability else ("Money out", "Money in")


def label_names(text):
    return [name for part in text.split(",") if (name := part.strip())]


def draw_row_bands(dc, rect, backgrounds, rule):
    line_height = rect.height // 2
    dc.SetPen(wx.TRANSPARENT_PEN)
    for line, color in enumerate(backgrounds):
        dc.SetBrush(wx.Brush(color))
        dc.DrawRectangle(rect.x, rect.y + line * line_height, rect.width,
            line_height if line == 0 else rect.height - line_height)

    dc.SetPen(wx.Pen(rule))
    dc.DrawLine(rect.x, rect.bottom, rect.right + 1, rect.bottom)


class EntryForm(wx.Panel):
    def __init__(self, parent, ledger, edit=None):
        super().__init__(parent, style=wx.TAB_TRAVERSAL | wx.CLIP_CHILDREN)
        self.ledger = ledger
        self.account = ledger.frame.account
        self.edit = edit
        self.fields = {}
        self.automatic = {}
        self.manual = set()
        self.previewed = None
        self.remembered = []
        self.categories = ()
        self.busy = False
        self._geometry = None
        self._backgrounds = None
        self.SetName("Edit transaction" if edit else "New transaction")

        self._field("date", "Date", hint="YYYY-MM-DD")
        self.calendar = wx.Button(self, label="▾", style=BUTTON_STYLE, name="Choose date")
        self.calendar.SetToolTip("Choose a date from the calendar")
        self.calendar.Bind(wx.EVT_BUTTON, self._choose_date)
        debit, credit = amount_labels(ledger.is_liability)
        for key, caption in (("payee", "Payee"), ("debit", debit), ("credit", credit)):
            self._field(key, caption)

        self.submit_button = wx.Button(self, label="Save" if edit else "Add", style=BUTTON_STYLE,
            name="Save transaction" if edit else "Add transaction")
        self.submit_button.SetToolTip("Save transaction (Enter)" if edit else "Add transaction (Enter)")
        self.submit_button.Bind(wx.EVT_BUTTON, lambda _event: self.submit())
        self.cancel = None
        if edit:
            self.cancel = wx.Button(self, label="Cancel", style=BUTTON_STYLE, name="Cancel edit")
            self.cancel.SetToolTip("Cancel edit (Escape)")
            self.cancel.Bind(wx.EVT_BUTTON, lambda _event: ledger.cancel_edit())

        self._field("category", "Category")
        self._field("labels", "Labels")
        self.apply_labels = wx.Button(self, label="+", style=BUTTON_STYLE, name="Apply Suggested Labels")
        self.apply_labels.Bind(wx.EVT_BUTTON, self._apply_labels)
        self.apply_labels.Hide()
        self._field("memo", "Memo")
        self.balance = wx.StaticText(self, label="", style=wx.ALIGN_RIGHT | wx.ST_ELLIPSIZE_END | wx.ST_NO_AUTORESIZE,
            name="Running balance")
        # Keep visual traversal, keyboard bindings and native size measurement
        # in agreement, including the optional Cancel and suggested-label buttons.
        first_line = (self.fields["date"], self.calendar, self.fields["payee"],
            self.fields["debit"], self.fields["credit"])
        second_line = tuple(control for control in (self.submit_button, self.cancel,
            self.fields["category"], self.fields["labels"], self.apply_labels, self.fields["memo"])
            if control is not None)
        self._tab_controls = first_line + second_line
        self._bands = (first_line, (*second_line, self.balance))
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self._paint)
        self.Bind(wx.EVT_SIZE, self._refresh_event)
        self.default_date = date.today().isoformat()
        self.original = ({"date": edit["date"], **edit["fields"]} if edit else {})
        self._set_fields(self.original if edit else {"date": self.default_date})
        self.original_display = self.values() if edit else {}
        self._update_submit()
        self.Bind(wx.EVT_CHAR_HOOK, self._key)
        if hasattr(wx, "Accessible"):
            from transaction_accessibility import EditorControlAccessibility

            for control in self._tab_controls:
                control.SetAccessible(EditorControlAccessibility(control))

        for control in self._tab_controls:
            control.Bind(wx.EVT_CHAR_HOOK, self._key)
            control.Bind(wx.EVT_KEY_DOWN, self._key)
            control.Bind(wx.EVT_SET_FOCUS, self._refresh_event)
            control.Bind(wx.EVT_KILL_FOCUS, self._refresh_event)

    def _field(self, key, caption, *, hint=None):
        style = (wx.TE_PROCESS_ENTER | wx.TE_PROCESS_TAB | wx.WANTS_CHARS | wx.BORDER_NONE
            | (wx.TE_RIGHT if key in AMOUNT_FIELDS else 0))
        control = wx.TextCtrl(self, style=style, name="Labels (comma separated)" if key == "labels" else caption)
        control.SetHint(hint or ("0.00" if key in AMOUNT_FIELDS else caption))
        control.SetToolTip("Separate multiple labels with commas." if key == "labels" else caption)
        control.Bind(wx.EVT_TEXT_ENTER, lambda _event: self.submit())
        control.Bind(wx.EVT_TEXT, lambda event: self._changed(event, key))
        if key in CLASSIFICATION_FIELDS:
            control.Bind(wx.EVT_KILL_FOCUS, self._classification_focus_lost)

        self.fields[key] = control

    def set_row_colors(self, backgrounds, foreground, accent, rule):
        self._backgrounds = backgrounds
        self._focus_color = accent
        self._rule_color = rule
        self.SetBackgroundColour(backgrounds[0])
        for controls, color in zip(self._bands, backgrounds):
            for control in controls:
                control.SetBackgroundColour(color)
                control.SetForegroundColour(accent if control is self.submit_button and not self.edit else foreground)
                control.Refresh()

        self.Refresh(False)

    def _refresh_event(self, event):
        self.Refresh(False)
        event.Skip()

    def _paint(self, _event):
        dc = wx.AutoBufferedPaintDC(self)
        if self._backgrounds is None:
            dc.SetBackground(wx.Brush(self.GetBackgroundColour()))
            dc.Clear()
            return

        draw_row_bands(dc, self.GetClientRect(), self._backgrounds, self._rule_color)

        # Borderless buttons have no visible native focus indicator either.
        # Mark all keyboard stops without permanently outlining the controls.
        rect = self.focused_control_rect()
        if not rect.IsEmpty():
            dc.SetPen(wx.Pen(self._focus_color, max(1, self.FromDIP(1))))
            dc.DrawLine(rect.x, rect.bottom + 1, rect.right + 1, rect.bottom + 1)

    def focused_control_rect(self):
        focused = wx.Window.FindFocus()
        if focused in self._tab_controls and focused.IsEnabled() and focused.IsShownOnScreen():
            return focused.GetRect()

        return wx.Rect()

    def layout_columns(self, widths, line_height, *, force=False):
        geometry = (tuple(widths), line_height)
        if self._geometry == geometry and not force:
            return

        self._geometry = geometry
        # Native edit controls supply their own small text margin. Use the
        # ledger's full text inset only for the static running balance.
        inset = self.FromDIP(3)
        gap = self.FromDIP(4)
        vertical_gap = self.FromDIP(3)

        def place(control, x, y, width):
            height = max(0, min(line_height - vertical_gap, control.GetBestSize().height))
            rect = wx.Rect(x, y + (line_height - height) // 2, max(0, width), height)
            if control.GetRect() != rect:
                control.SetSize(rect)

        def cell(column, line, span=1, padding=inset):
            return (sum(widths[:column]) + padding, line * line_height,
                max(0, sum(widths[column:column + span]) - 2 * padding))

        x, y, width = cell(0, 0)
        calendar_width = min(self.FromDIP(24), width // 3)
        place(self.fields["date"], x, y, width - calendar_width - gap)
        place(self.calendar, x + width - calendar_width, y, calendar_width)
        for key, line, column, span in (("payee", 0, 1, 2), ("debit", 0, 3, 1), ("credit", 0, 4, 1),
                ("category", 1, 1, 1), ("memo", 1, 3, 2)):
            place(self.fields[key], *cell(column, line, span))

        x, y, width = cell(0, 1)
        if self.cancel:
            save_width = min(self.submit_button.GetBestSize().width, max(0, (width - gap) // 2))
            place(self.submit_button, x, y, save_width)
            place(self.cancel, x + save_width + gap, y, width - save_width - gap)
        else:
            place(self.submit_button, x, y, min(width, self.submit_button.GetBestSize().width))

        x, y, width = cell(2, 1)
        if self.apply_labels.IsShown():
            button_width = min(self.FromDIP(24), width // 3)
            place(self.apply_labels, x + width - button_width, y, button_width)
            width -= button_width + gap

        place(self.fields["labels"], x, y, width)
        place(self.balance, *cell(5, 1, padding=self.FromDIP(6)))
        self.Refresh(False)

    def minimum_line_height(self):
        controls = (*self._tab_controls, self.balance)
        return max(control.GetBestSize().height for control in controls) + self.FromDIP(3)

    def _key(self, event):
        key = event.GetKeyCode()
        if key == wx.WXK_ESCAPE and self.edit and not self.busy:
            self.ledger.cancel_edit()
            return

        if key == wx.WXK_TAB and not (event.ControlDown() or event.AltDown() or self.busy):
            # The virtual list is a native scrollable control, not a tab
            # traversal container. Navigate the editor controls explicitly.
            order = [control for control in self._tab_controls if control.IsEnabled() and control.IsShown()]
            focused = wx.Window.FindFocus()
            if focused in order:
                target = order.index(focused) + (-1 if event.ShiftDown() else 1)
                if self.edit or 0 <= target < len(order):
                    order[target % len(order)].SetFocus()
                else:
                    self.GetParent().SetFocus()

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
            self.fields[key].SetName(caption)
            self.fields[key].SetToolTip(caption)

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
        if labels:
            tooltip = "Apply Suggested Labels: " + ", ".join(labels)
            if tooltip != self.apply_labels.GetToolTipText():
                self.apply_labels.SetToolTip(tooltip)

        if self.apply_labels.IsShown() != bool(labels):
            if not labels and self.apply_labels.HasFocus():
                self.fields["labels"].SetFocus()

            self.apply_labels.Show(bool(labels))
            if self._geometry:
                self.layout_columns(*self._geometry, force=True)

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
