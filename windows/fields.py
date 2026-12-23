from datetime import date
from pathlib import Path

import wx
import wx.adv

from asterling_finance.models import cents_to_dollars


def text_entry(parent, value, title, *, hint="", style=0):
    entry = wx.TextCtrl(parent, value=str(value), style=style, name=title)
    if hint:
        entry.SetHint(hint)

    return entry


def suggestion_entry(parent, value, title, options, hint="", *, labels=None):
    if not options:
        return text_entry(parent, value, title, hint=hint)

    if labels is None:
        labels = [item["label"] for item in options]

    entry = wx.ComboBox(parent, value=str(value), choices=labels, style=wx.CB_DROPDOWN, name=title)
    if hint:
        entry.SetHint(hint)

    def choose(event):
        index = event.GetSelection()
        if 0 <= index < len(options):
            value = options[index]["value"]
            if entry.GetValue() != value:
                entry.SetValue(value)

            entry.SetInsertionPointEnd()

    entry.Bind(wx.EVT_COMBOBOX, choose)
    return entry


def choice_entry(parent, value, title, options):
    control = wx.Choice(parent, choices=[item["label"] for item in options], name=title)
    values = [item["value"] for item in options]
    if values:
        control.SetSelection(values.index(value) if value in values else 0)

    def selected():
        index = control.GetSelection()
        return values[index] if index != wx.NOT_FOUND else ""

    return control, selected


class FormFields(wx.ScrolledWindow):
    def __init__(self, parent, response, on_difference):
        super().__init__(parent, style=wx.HSCROLL | wx.VSCROLL | wx.TAB_TRAVERSAL)
        scroll_step = self.FromDIP(16)
        self.SetScrollRate(scroll_step, scroll_step)
        self.response = response
        self.on_difference = on_difference
        self.controls = {}
        self.inputs = {}
        self.selectors = {}
        self.visibility = []
        self.hints = []
        self.save_paths = {}
        self.items = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.items)
        self.attachment = None
        self.first_control = None
        self.account_form = response["action"] == "ledger.account"
        self.label_width = self.FromDIP(156)
        for spec in response["fields"]:
            self._add_field(spec)

        self._update_fields()
        maximum = 275 if response.get("table") else 410
        self.preferred_height = min(self.FromDIP(maximum), self.items.GetMinSize().height)
        self.SetMinSize((self.FromDIP(290), min(self.FromDIP(105), self.preferred_height)))
        self.Bind(wx.EVT_SIZE, self._fields_changed)

    def _add_field(self, spec):
        kind, key, title = spec["kind"], spec["key"], spec["label"]
        row = wx.BoxSizer(wx.HORIZONTAL if self.account_form else wx.VERTICAL)
        editor = wx.BoxSizer(wx.VERTICAL)
        if kind != "toggle":
            label = wx.StaticText(self, label=title.replace("&", "&&"))
            if self.account_form:
                label.Wrap(self.label_width)
                label.SetMinSize((self.label_width, -1))
                row.Add(label, 0, wx.RIGHT | wx.TOP, self.FromDIP(12))
            else:
                row.Add(label, 0, wx.BOTTOM, self.FromDIP(4))

        row.Add(editor, 1 if self.account_form else 0, wx.EXPAND)
        control, read = self._editor(spec, editor)
        self.controls[key] = control
        self.inputs[key] = read
        if self.first_control is None:
            self.first_control = control

        if hint := spec.get("hint"):
            caption = wx.StaticText(self)
            editor.Add(caption, 0, wx.EXPAND | wx.TOP, self.FromDIP(6))
            offset = self.label_width + self.FromDIP(12) if self.account_form else 0
            self.hints.append((caption, hint, offset, control))
            if isinstance(hint, dict) and hint["field"] in self.selectors:
                self._watch(hint["field"])

        separator = None
        if self.account_form and key in {"balance", "setup"}:
            separator = self.items.Add(wx.StaticLine(self), 0, wx.EXPAND | wx.TOP | wx.BOTTOM, self.FromDIP(8))

        item = self.items.Add(row, 0, wx.EXPAND | wx.BOTTOM | wx.RIGHT, self.FromDIP(10))
        source = spec.get("visible_when")
        if source in self.selectors:
            self.visibility.append((item, separator, spec))
            self._watch(source)

    def _watch(self, key):
        control, event_type = self.selectors[key]
        if event_type is None:
            return

        control.Bind(event_type, self._fields_changed)
        self.selectors[key] = (control, None)

    def _fields_changed(self, event):
        self._update_fields()
        event.Skip()

    def _update_fields(self):
        width = self.GetClientSize().width
        if width < self.FromDIP(300):
            width = self.FromDIP(480)

        for item, separator, spec in self.visibility:
            selected = self.inputs[spec["visible_when"]]()
            visible = selected in spec.get("visible_values", (spec.get("visible_value", True),))
            item.Show(visible)
            if separator is not None:
                separator.Show(visible)

        minimum_hint_width = self.FromDIP(100)
        hint_width = width - self.FromDIP(18)
        for caption, hint, offset, control in self.hints:
            message = hint if isinstance(hint, str) else hint["messages"].get(self.inputs[hint["field"]](), "")
            caption.SetLabelText(message)
            caption.Wrap(max(minimum_hint_width, hint_width - offset))
            caption.Show(bool(message) and (control is None or control.IsShown()))

        self.Layout()
        self.FitInside()

    def _editor(self, spec, container):
        kind, value, title, key = spec["kind"], spec["value"], spec["label"], spec["key"]
        options = spec.get("options", [])
        hint = spec.get("placeholder", "")
        if kind == "toggle":
            control = wx.CheckBox(self, label=title.replace("&", "&&"), name=title)
            control.SetValue(value)
            self.selectors[key] = (control, wx.EVT_CHECKBOX)
            container.Add(control, 0, wx.EXPAND)
            return control, control.GetValue

        if kind == "choice":
            control, read = choice_entry(self, value, title, options)
            control.SetMinSize((self.FromDIP(100), -1))
            self.selectors[key] = (control, wx.EVT_CHOICE)
            if key == "attachment" and self.response["action"] == "ledger.attachment":
                self.attachment = control

            container.Add(control, 0, wx.EXPAND)
            return control, read

        if kind == "checks":
            return self._checks(container, title, value, options, spec)

        if kind in {"split", "import"}:
            return self._allocations(container, value, options, kind == "import", spec.get("accounts", []))

        if kind == "date":
            try:
                initial = date.fromisoformat(str(value))
            except ValueError:
                initial = None

            if initial is not None and initial.year >= 1753:
                selected = wx.DateTime.FromDMY(initial.day, initial.month - 1, initial.year)
                control = wx.adv.DatePickerCtrl(self, dt=selected,
                    style=wx.adv.DP_DROPDOWN | wx.adv.DP_SHOWCENTURY, name=title)
                container.Add(control, 0, wx.EXPAND)
                return control, lambda: control.GetValue().FormatISODate()

            hint = hint or "YYYY-MM-DD"

        if kind == "suggest":
            control = suggestion_entry(self, value, title, options, hint)
            if options:
                control.SetMinSize((self.FromDIP(90), -1))
        else:
            style = wx.TE_RIGHT if self.account_form and key == "balance" else 0
            control = text_entry(self, value, title, hint=hint, style=style)

        if kind in {"open", "save"}:
            row = wx.BoxSizer(wx.HORIZONTAL)
            row.Add(control, 1, wx.EXPAND | wx.RIGHT, self.FromDIP(8))
            browse = wx.Button(self, label="Browse…")
            if kind == "save" and self.response["action"] != "files.new":
                self.save_paths[control] = None

                def path_edited(event):
                    self.save_paths[control] = None
                    event.Skip()

                control.Bind(wx.EVT_TEXT, path_edited)

            browse.Bind(wx.EVT_BUTTON, lambda _: self._choose_file(control, kind == "save"))
            row.Add(browse, 0)
            container.Add(row, 0, wx.EXPAND)
            if kind == "save" and self.attachment is not None:
                self._suggest_attachment_name(control, str(value))
        else:
            container.Add(control, 0, wx.EXPAND)

        return control, control.GetValue

    def _suggest_attachment_name(self, entry, suggested):
        def update(event):
            nonlocal suggested
            filename = self.attachment.GetStringSelection()
            if filename:
                if entry.GetValue() in ("", suggested):
                    entry.ChangeValue(filename)

                suggested = filename

            event.Skip()

        self.attachment.Bind(wx.EVT_CHOICE, update)

    def _checks(self, container, title, value, options, spec):
        keys = [item["value"] for item in options]
        checklist = wx.CheckListBox(self, choices=[item["label"] for item in options], name=title)
        checklist.SetMinSize((-1, self.FromDIP(max(38, min(222, len(keys) * 21 + 10)))))
        selected = set(value)
        checklist.SetCheckedItems([index for index, key in enumerate(keys) if key in selected])

        def checked():
            return [keys[index] for index in checklist.GetCheckedItems()]

        if "amounts" not in spec:
            container.Add(checklist, 0, wx.EXPAND)
            return checklist, checked

        amounts, target = spec["amounts"], int(spec["target"])
        choices = wx.BoxSizer(wx.HORIZONTAL)
        choices.AddStretchSpacer()
        select = wx.Button(self, label="Select All")
        clear = wx.Button(self, label="Clear Selection")
        choices.Add(select, 0, wx.RIGHT, self.FromDIP(8))
        choices.Add(clear, 0)
        if keys:
            container.Add(choices, 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(8))
        else:
            select.Hide()
            clear.Hide()

        container.Add(checklist, 0, wx.EXPAND)
        difference = wx.StaticText(self)
        difference.SetFont(difference.GetFont().Bold())
        container.Add(difference, 0, wx.TOP, self.FromDIP(8))

        def update():
            selected = checked()
            remaining = sum(amounts.get(key, 0) for key in selected) - target
            select.Enable(len(selected) < len(keys))
            clear.Enable(bool(selected))
            difference.SetLabel(f"Difference {cents_to_dollars(remaining)}")
            self.on_difference(remaining)

        def set_checked(indices):
            checklist.SetCheckedItems(indices)
            update()

        checklist.Bind(wx.EVT_CHECKLISTBOX, lambda _: update())
        select.Bind(wx.EVT_BUTTON, lambda _: set_checked(range(len(keys))))
        clear.Bind(wx.EVT_BUTTON, lambda _: set_checked(()))
        update()
        return checklist, checked

    def _allocations(self, container, values, options, importing, accounts):
        entries = []
        category_groups = {}
        category_labels = [item["label"] for item in options]
        value_key = "labels" if importing else "amount"
        value_title = value_key.title()
        amount_style = 0 if importing else wx.TE_RIGHT
        editor_width = self.FromDIP(78 if importing else 84)
        editor_size = (editor_width, -1)
        caption_size = (editor_width * 2, -1)
        amount_size = editor_size if importing else (self.FromDIP(88), -1)
        gap = self.FromDIP(8)
        row_spacing = self.FromDIP(5)
        rows = wx.BoxSizer(wx.VERTICAL)
        container.Add(rows, 0, wx.EXPAND)
        first_control = None

        def add(item):
            nonlocal first_control
            item = dict(item)
            row = wx.BoxSizer(wx.HORIZONTAL)
            category = suggestion_entry(self, item.get("category", ""), "Category", options, "Category",
                labels=category_labels)
            category.SetMinSize(editor_size)
            amount = text_entry(self, item.get(value_key, ""), value_title, hint=value_title, style=amount_style)
            amount.SetMinSize(amount_size)
            record = item, category, amount
            entries.append(record)
            if first_control is None:
                first_control = category

            if importing:
                payee = " ".join(item["payee"].casefold().split())
                group = category_groups.setdefault((payee, item["amount"].startswith("-")), [])
                group.append(category)
                next_index = len(group)

                def cascade(event):
                    value = category.GetValue()
                    for next_category in group[next_index:]:
                        next_category.ChangeValue(value)

                    event.Skip()

                category.Bind(wx.EVT_TEXT, cascade)

                description = f"{item['date']} · {item['payee']} · {item['amount']}"
                caption = wx.StaticText(self, label=description.replace("&", "&&"), style=wx.ST_ELLIPSIZE_END)
                caption.SetMinSize(caption_size)
                caption.SetToolTip(description)
                row.Add(caption, 2, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)

            account = None
            if accounts:
                account, read = choice_entry(self, item.get("account", ""), "Allocation destination", accounts)
                account.SetMinSize(editor_size)
                row.Add(account, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)

                def select_account():
                    item["account"] = read()
                    category.Show(not item["account"])

                def account_changed(_event):
                    select_account()
                    self._update_fields()

                account.Bind(wx.EVT_CHOICE, account_changed)
                select_account()

            row.Add(category, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
            row.Add(amount, 1 if importing else 0, wx.ALIGN_CENTER_VERTICAL)
            if not importing:
                def remove(_event):
                    entries.remove(record)
                    row.Clear(delete_windows=True)
                    rows.Remove(row)
                    self._update_fields()

                remove_button = wx.Button(self, label="Remove")
                remove_button.Bind(wx.EVT_BUTTON, remove)
                row.Add(remove_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, gap)

            rows.Add(row, 0, wx.EXPAND | wx.BOTTOM, row_spacing)
            return account or category

        for item in values:
            add(item)

        if not importing:
            add_button = wx.Button(self, label="Add Allocation")

            def add_allocation(_event):
                control = add({})
                self._update_fields()
                control.SetFocus()

            add_button.Bind(wx.EVT_BUTTON, add_allocation)
            container.Add(add_button, 0, wx.ALIGN_RIGHT)
            if first_control is None:
                first_control = add_button

        def read():
            return [{**item, "category": "" if item.get("account") else category.GetValue(),
                value_key: amount.GetValue()}
                for item, category, amount in entries]

        return first_control, read

    def _choose_file(self, entry, saving):
        text = entry.GetValue()
        path = Path(text) if text else None
        if path is not None:
            try:
                path = path.expanduser()
            except RuntimeError:
                pass

        directory = str(path.parent) if path is not None and path.is_absolute() else ""
        filename = path.name if path is not None else ""
        style = wx.FD_SAVE if saving else wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
        if entry in self.save_paths:
            style |= wx.FD_OVERWRITE_PROMPT

        with wx.FileDialog(self, "Save File" if saving else "Open File", defaultDir=directory,
            defaultFile=filename, style=style) as picker:
            if picker.ShowModal() == wx.ID_OK:
                value = picker.GetPath()
                entry.SetValue(value)
                if entry in self.save_paths and self._existing_file(value) is not None:
                    self.save_paths[entry] = value

    @staticmethod
    def _existing_file(value):
        try:
            path = Path(value).expanduser()
            return path if path.is_absolute() and path.is_file() else None
        except (OSError, RuntimeError, ValueError):
            return None

    def confirm_overwrite(self):
        for entry, confirmed in self.save_paths.items():
            if not entry.IsShownOnScreen():
                continue

            value = entry.GetValue()
            path = self._existing_file(value) if value != confirmed else None
            if path is not None:
                with wx.MessageDialog(wx.GetTopLevelParent(self), f"Replace the existing file?\n\n{path}",
                    "Replace Existing File", style=wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING) as dialog:
                    dialog.SetYesNoLabels("Replace", "Keep Existing File")
                    if dialog.ShowModal() != wx.ID_YES:
                        return False

        return True
