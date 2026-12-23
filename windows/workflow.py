import ctypes
import re

import wx
from wx.lib.wordwrap import wordwrap

from fields import FormFields

SB_VERT = 1
ROW_ACTION_TITLES = {
    "ledger.reveal": "Show in Ledger",
    "settlements.reverse": "Reverse Payment…",
    "billing.tax": "Edit Tax Table…",
}

MONETARY = {"Debit", "Credit", "Balance", "Amount", "Change", "Income", "Spending", "Net", "Running Balance",
    "Limit", "Spent", "Remaining", "Total", "Open balance", "Outstanding", "Unit rate", "Discount", "Subtotal", "Tax",
    "Book Value", "Cost / Amount", "Depreciation", "Proceeds", "Fees", "Book Gain / Loss"}
DESTRUCTIVE_VERBS = {"Archive", "Clear", "Delete", "Discard", "Remove", "Restore", "Reverse", "Void"}


class WorkflowResults(wx.ListCtrl):
    def __init__(self, parent, data, expanded_asset):
        action = data.get("action")
        style = wx.LC_REPORT | wx.LC_VIRTUAL | wx.BORDER_SIMPLE
        if action:
            style |= wx.LC_SINGLE_SEL

        asset_register = action == "property.toggle"
        self.records = []
        self.summary_rows = set()
        super().__init__(parent, style=style, name="Results")
        self.summary_attr = wx.ItemAttr()
        self.summary_attr.SetFont(self.GetFont().Italic())
        ids = data.get("ids", [])
        summaries = data.get("asset_summaries", {})
        for index, cells in enumerate(data["rows"]):
            identity = ids[index] if index < len(ids) else None
            if asset_register and identity is not None and identity > 0:
                marker = "▾" if identity == expanded_asset else "▸"
                cells = [f"{marker}  {cells[0]}", *cells[1:]]

            self.records.append((cells, identity))
            if summary := summaries.get(str(identity)):
                self.summary_rows.add(len(self.records))
                self.records.append(([f"     {summary}"] + [""] * (len(cells) - 1), identity))

        for index, title in enumerate(data["headers"]):
            money = title in MONETARY
            width = 116 if money or title in {"Date", "Issued", "Due"} else 170
            if asset_register and index == 0:
                width = 345
            elif title in {"Payee", "Memo", "Description"}:
                width = 225

            width = max(self.FromDIP(width), self.GetTextExtent(title).width + self.FromDIP(25))
            self.InsertColumn(index, title, format=wx.LIST_FORMAT_RIGHT if money else wx.LIST_FORMAT_LEFT,
                width=width)

        self.SetItemCount(len(self.records))
        self.SetMinSize((self.FromDIP(300), self.FromDIP(105)))
        if asset_register:
            self.Bind(wx.EVT_MOTION, self._hover_asset)

    def OnGetItemText(self, item, column):
        if 0 <= item < len(self.records):
            cells = self.records[item][0]
            if 0 <= column < len(cells):
                return cells[column]

        return ""

    def OnGetItemAttr(self, item):
        return self.summary_attr if item in self.summary_rows else None

    def _hover_asset(self, event):
        index, _ = self.HitTest(event.GetPosition())
        caption = self.records[index][0][0].strip() if index in self.summary_rows else ""
        current = self.GetToolTip()
        if caption != (current.GetTip() if current is not None else ""):
            self.SetToolTip(caption)

        event.Skip()

    def identity(self, index):
        return self.records[index][1] if 0 <= index < len(self.records) else None

    def select_identity(self, identity):
        flags = wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED
        for index, (_, key) in enumerate(self.records):
            if key == identity:
                self.SetItemState(index, flags, flags)
                self.EnsureVisible(index)
                return


class UserGuide(wx.Panel):
    def __init__(self, parent, topics):
        super().__init__(parent)
        self.topics = topics
        self.navigation = wx.ListBox(self, choices=[topic["title"] for topic in topics], name="Guide topics")
        self.navigation.SetMinSize((self.FromDIP(215), -1))
        self.content = wx.TextCtrl(self, name="Guide text",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP | wx.TE_RICH2 | wx.BORDER_SIMPLE)
        self.body_font = self.content.GetFont()
        self.heading_font = self.body_font.Bold()
        self.heading_font.SetPointSize(self.body_font.GetPointSize() + 4)
        self.bold_font = self.body_font.Bold()
        self.italic_font = self.body_font.Italic()
        self.code_font = wx.Font(self.body_font.GetPointSize(), wx.FONTFAMILY_TELETYPE,
            wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL)
        layout = wx.BoxSizer(wx.HORIZONTAL)
        layout.Add(self.navigation, 0, wx.EXPAND | wx.RIGHT, self.FromDIP(12))
        layout.Add(self.content, 1, wx.EXPAND)
        self.SetSizer(layout)
        self.navigation.Bind(wx.EVT_LISTBOX, lambda event: self._select(event.GetSelection()))
        self.navigation.SetSelection(0)
        self._select(0)

    def _select(self, index):
        topic = self.topics[index]
        content = self.content
        content.Freeze()
        try:
            content.Clear()
            self._append(topic["title"] + "\n\n", self.heading_font)
            for line in topic["body"].splitlines():
                line = re.sub(r"^\s*[-*+]\s+", "•  ", line)
                self._write_inline(line)
                self._append("\n", self.body_font)

            content.SetInsertionPoint(0)
            content.ShowPosition(0)
        finally:
            content.Thaw()

    def _write_inline(self, line):
        for token in re.split(r"(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)", line):
            if len(token) > 4 and token.startswith("**") and token.endswith("**"):
                self._append(token[2:-2], self.bold_font)
            elif len(token) > 2 and token.startswith("*") and token.endswith("*"):
                self._append(token[1:-1], self.italic_font)
            elif len(token) > 2 and token.startswith("`") and token.endswith("`"):
                self._append(token[1:-1], self.code_font)
            else:
                self._append(token, self.body_font)

    def _append(self, text, font):
        style = wx.TextAttr()
        style.SetFont(font)
        self.content.SetDefaultStyle(style)
        self.content.AppendText(text)


class ReportImage(wx.Panel):
    def __init__(self, parent, path):
        super().__init__(parent)
        self.image = wx.Image(path)
        self.bitmap = wx.StaticBitmap(self)
        self.Bind(wx.EVT_SIZE, self._resized)
        if not self.image.IsOk():
            message = wx.StaticText(self, label="The report image could not be displayed.")
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(message, 0, wx.ALL, self.FromDIP(12))
            self.SetSizer(layout)

    def _resized(self, event):
        width, height = self.GetClientSize()
        if self.image.IsOk() and width > 0 and height > 0:
            source_width, source_height = self.image.GetSize()
            scale = min(width / source_width, height / source_height)
            size = max(1, int(source_width * scale)), max(1, int(source_height * scale))
            if size != tuple(self.bitmap.GetSize()):
                self.bitmap.SetBitmap(wx.Bitmap(self.image.Scale(*size, wx.IMAGE_QUALITY_HIGH)))

            self.bitmap.SetSize(*size)
            self.bitmap.SetPosition(((width - size[0]) // 2, (height - size[1]) // 2))

        event.Skip()


class Workflow(wx.Dialog):
    def __init__(self, frame):
        super().__init__(frame, title="ASterling Finance", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.frame = frame
        self.response = {}
        self.surface = None
        self.disabled_frame = False
        self.SetAffirmativeId(wx.ID_NONE)
        self.SetEscapeId(wx.ID_NONE)
        self.Bind(wx.EVT_CLOSE, self._close)
        self.Bind(wx.EVT_CHAR_HOOK, self._key_pressed)

    def present(self, response):
        self.Freeze()
        try:
            self._build(response)
            self._size_dialog()
        finally:
            self.Thaw()

        if self.frame.IsEnabled():
            self.frame.Disable()
            self.disabled_frame = True

        self.Show()
        self.Raise()
        if self.first_control is not None:
            self.first_control.SetFocus()

        selected = response.get("selected_row")
        if self.results is not None and selected is not None:
            self.results.select_identity(selected)
            self._update_result_actions()

    def dismiss(self):
        if self.disabled_frame:
            self.frame.Enable()
            self.disabled_frame = False

        self.Hide()

    def show_error(self, message):
        if self.import_tabs:
            self.import_tabs.SetSelection(0)

        self.error.ChangeValue(message)
        self.error.Show(bool(message))
        self._layout()
        required = self._preferred_content_height()
        current = self.GetClientSize()
        height = min(required, self._work_area().height - self.FromDIP(70))
        if current.height < height:
            self.SetClientSize(current.width, height)
            self.Layout()
            self.CentreOnParent()

    def _build(self, response):
        if self.surface is not None:
            self.GetSizer().Detach(self.surface)
            self.surface.Destroy()

        self.response = response
        self.SetTitle(response["title"])
        self.first_control = None
        self.submit_button = None
        self.results = None
        self.fields = None
        self.import_tabs = None
        self.result_button = None
        self.asset_controls = None
        self.difference = 0
        self.messages = []
        self.surface = wx.Panel(self, style=wx.TAB_TRAVERSAL)
        self.surface.Bind(wx.EVT_SIZE, self._resized)
        self.inner = wx.BoxSizer(wx.VERTICAL)
        self.surface.SetSizer(self.inner)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(self.surface, 1, wx.EXPAND | wx.ALL, self.FromDIP(18))
        self.SetSizer(outer)
        title = wx.StaticText(self.surface, label=response["title"].replace("&", "&&"), style=wx.ST_ELLIPSIZE_END)
        font = title.GetFont().Bold()
        font.SetPointSize(font.GetPointSize() + 4)
        title.SetFont(font)
        title.SetMinSize((self.FromDIP(200), -1))
        title.SetToolTip(response["title"])
        self.inner.Add(title, 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(10))

        kind = response["kind"]
        if response.get("detail") and kind != "text":
            self._message(response["detail"], 94)

        navigation = set(response.get("navigation_actions", ()))
        commands = response.get("buttons", ())
        navigation_commands = [command for command in commands if command["action"] in navigation]
        navigation_buttons = self._command_group(navigation_commands)
        data = response.get("table")
        self.asset_register = bool(data and data.get("action") == "property.toggle")
        self.empty_asset_register = self.asset_register and not data["rows"]
        default = next((control for item, control in navigation_buttons
            if self.empty_asset_register and item["action"] == "property.acquire" and control.IsEnabled()), None)

        self._add_table_and_fields(response)

        if kind == "image":
            self.inner.Add(ReportImage(self.surface, response["path"]), 1, wx.EXPAND | wx.BOTTOM, self.FromDIP(12))

        if topics := response.get("topics"):
            guide = UserGuide(self.surface, topics)
            self.inner.Add(guide, 1, wx.EXPAND | wx.BOTTOM, self.FromDIP(12))
            self.first_control = guide.navigation
        elif kind == "text":
            content = wx.TextCtrl(self.surface, value=response["detail"], name=response["title"],
                style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP | wx.BORDER_SIMPLE)
            self.inner.Add(content, 1, wx.EXPAND | wx.BOTTOM, self.FromDIP(12))
            self.first_control = content

        self.error = self._message("", 88, "Error")
        self.error.Hide()
        footer_commands = [command for command in commands if command["action"] not in navigation]
        self._actions(kind, footer_commands, default)
        self._update_result_actions()

    def _add_table_and_fields(self, response):
        data = response.get("table")
        if response.get("action") == "imports.review":
            # A single scrolling pane keeps both views usable in narrow dialogs.
            self.import_tabs = wx.Notebook(self.surface)
            self.fields = FormFields(self.import_tabs, response, self._set_difference)
            self.results = WorkflowResults(self.import_tabs, data, None)
            self.import_tabs.AddPage(self.fields, "Review and edit")
            self.import_tabs.AddPage(self.results, "Statement details")
            self.inner.Add(self.import_tabs, 1, wx.EXPAND | wx.BOTTOM, self.FromDIP(8))
            self.first_control = self.fields.first_control or self.import_tabs
            return

        if data and not self.empty_asset_register:
            self.results = WorkflowResults(self.surface, data, response.get("expanded_asset"))
            self.inner.Add(self.results, 3, wx.EXPAND | wx.BOTTOM, self.FromDIP(12))
            if data.get("action") and response["kind"] != "form":
                self.results.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._result_activated)
                self.results.Bind(wx.EVT_LIST_ITEM_SELECTED, self._selection_changed)
                self.results.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._selection_changed)

            self.first_control = self.results

        if response.get("fields"):
            self.fields = FormFields(self.surface, response, self._set_difference)
            self.inner.Add(self.fields, 2 if self.results else 1, wx.EXPAND | wx.BOTTOM, self.FromDIP(8))
            self.first_control = self.fields.first_control or self.first_control

    def _message(self, value, maximum, name="Details"):
        message = wx.TextCtrl(self.surface, value=value,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP | wx.BORDER_NONE, name=name)
        message.SetBackgroundColour(self.surface.GetBackgroundColour())
        message.SetMinSize((0, self.FromDIP(24)))
        self.inner.Add(message, 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(8))
        self.messages.append((message, maximum))
        return message

    def _resized(self, event):
        if event.GetEventObject() is self.surface:
            self._layout()

        event.Skip()

    def _layout(self):
        width = self.surface.GetClientSize().width
        if width <= self.FromDIP(40):
            return

        visible_width = max(1, width - self.FromDIP(24))
        padding = self.FromDIP(8)
        for control, maximum in self.messages:
            if not control.IsShown():
                continue

            dc = wx.ClientDC(control)
            dc.SetFont(control.GetFont())
            lines = wordwrap(control.GetValue(), visible_width, dc).count("\n") + 1
            height = lines * control.GetCharHeight() + padding
            limit = self.FromDIP(maximum)
            control.SetMinSize((0, min(height, limit)))

            # Native multiline edits otherwise show disabled scroll arrows even for a single line.
            ctypes.windll.user32.ShowScrollBar(ctypes.c_void_p(control.GetHandle()), SB_VERT, height > limit)

        self.surface.Layout()

    def _preferred_content_height(self):
        height = self.inner.GetMinSize().height + self.FromDIP(40)
        if self.fields is not None:
            preferred = self.fields.preferred_height
            if self.import_tabs:
                preferred = max(preferred, self.FromDIP(215))

            height += preferred - self.fields.GetMinSize().height

        return height

    def _size_dialog(self):
        response = self.response
        kind = response["kind"]
        wide = self.results is not None or response.get("topics") or kind == "image"
        width = 900 if wide else 640 if self.empty_asset_register else 590
        if response.get("action") == "ledger.account":
            width = 550

        area = self._work_area()
        client_width = min(self.FromDIP(width), area.width - self.FromDIP(36))
        minimum_width = min(self.FromDIP(430), client_width)
        self.SetMinClientSize((minimum_width, -1))
        self.SetClientSize(client_width, self.GetClientSize().height)
        self.Layout()
        self._layout()
        preferred_height = self._preferred_content_height()
        if self.results is not None and not self.import_tabs:
            if self.asset_register:
                table_height = min(430, len(self.results.records) * 24 + 32)
                if self.asset_controls is not None:
                    preferred_height += self.FromDIP(34)
            else:
                table_height = 215 if self.fields is not None else 400

            preferred_height += max(0, self.FromDIP(table_height) - self.results.GetMinSize().height)

        if kind in {"image", "text"}:
            preferred_height = max(preferred_height, self.FromDIP(580))

        client_height = min(preferred_height, area.height - self.FromDIP(70))
        self.SetMinClientSize((minimum_width, min(self.FromDIP(315), client_height)))
        self.SetClientSize(client_width, client_height)
        self.Layout()
        self.CentreOnParent()

    def _work_area(self):
        display = wx.Display.GetFromWindow(self.frame)
        return wx.Display(0 if display == wx.NOT_FOUND else display).GetClientArea()

    def _command_group(self, commands):
        if not commands:
            return []

        group = wx.WrapSizer(wx.HORIZONTAL, flags=wx.REMOVE_LEADING_SPACES)
        controls = []
        for command in commands:
            control = self._command_button(command)
            group.Add(control, 0, wx.RIGHT | wx.BOTTOM, self.FromDIP(8))
            controls.append((command, control))

        self.inner.Add(group, 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(4))
        return controls

    def _command_button(self, command):
        return self._add_button(command["title"], lambda: self.frame.invoke(command),
            enabled=command.get("enabled", True))

    def _add_button(self, title, callback, *, enabled=True, identifier=wx.ID_ANY):
        surface = self.surface
        control = wx.Button(surface, identifier, label=title.replace("&", "&&"))
        control.Enable(enabled)

        def click(_event):
            if surface is self.surface and self.IsShown() and not self.frame.busy and control.IsEnabled():
                callback()

        control.Bind(wx.EVT_BUTTON, click)
        return control

    def _actions(self, kind, commands, default):
        if not self.asset_register and len(commands) > 2:
            self._command_group(commands)
            commands = ()

        footer = wx.BoxSizer(wx.HORIZONTAL)
        if self.asset_register:
            self.inner.Add(wx.StaticLine(self.surface), 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(10))
            if commands and self.results is not None:
                self.asset_controls = self._asset_actions(commands)
                self.inner.Add(self.asset_controls, 0, wx.EXPAND | wx.BOTTOM, self.FromDIP(8))

        footer.AddStretchSpacer()
        if not self.asset_register:
            for command in commands:
                footer.Add(self._command_button(command), 0, wx.RIGHT, self.FromDIP(8))

        if kind == "form":
            title = self.response["button"]
            cancel = self._add_button("Cancel", self._cancel, identifier=wx.ID_CANCEL)
            self.submit_button = self._add_button(title, self._submit, enabled=self.difference == 0)
            footer.Add(cancel, 0, wx.RIGHT, self.FromDIP(8))
            footer.Add(self.submit_button, 0)
            destructive = self.response.get("destructive") or title.partition(" ")[0] in DESTRUCTIVE_VERBS
            default = cancel if destructive else self.submit_button
        else:
            self.done = self._add_button("Done", self._cancel, identifier=wx.ID_CANCEL)
            footer.Add(self.done, 0)
            default = default or self.done
            action = (self.response.get("table") or {}).get("action")
            if (self.results is not None and action
                and any(identity is not None for _, identity in self.results.records)):
                title = "Expand History" if self.asset_register else ROW_ACTION_TITLES.get(action, "Open Entry")
                self.result_button = self._add_button(title, self._open_selected_result)
                footer.Add(self.result_button, 0, wx.LEFT, self.FromDIP(8))
                if not self.asset_register:
                    default = self.result_button

        default.SetDefault()
        if self.first_control is None:
            self.first_control = default

        self.inner.Add(footer, 0, wx.EXPAND)

    def _asset_actions(self, commands):
        controls = wx.BoxSizer(wx.HORIZONTAL)
        name = self.response["expanded_asset_name"]
        caption = wx.StaticText(self.surface, label=name.replace("&", "&&"), style=wx.ST_ELLIPSIZE_END)
        caption.SetMinSize((self.FromDIP(105), -1))
        caption.SetToolTip(name)
        caption.SetFont(caption.GetFont().Bold())
        controls.Add(caption, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, self.FromDIP(8))
        menu_commands = []
        for command in commands:
            if command["action"] == "property.activity":
                controls.Add(self._command_button(command), 0, wx.RIGHT, self.FromDIP(8))
            else:
                menu_commands.append(command)

        if menu_commands:
            menu = self._add_button("Asset Actions ▾", lambda: self._asset_menu(menu, menu_commands))
            controls.Add(menu, 0)

        return controls

    def _asset_menu(self, owner, commands):
        surface = self.surface

        def invoke(command):
            if surface is self.surface and self.IsShown():
                self.frame.invoke(command)

        menu = wx.Menu()
        try:
            previous = None
            for command in sorted(commands, key=lambda item: item.get("section", 0)):
                section = command.get("section", 0)
                if previous is not None and previous != section:
                    menu.AppendSeparator()

                item = menu.Append(wx.ID_ANY, command["title"].replace("&", "&&"))
                item.Enable(command.get("enabled", True))
                menu.Bind(wx.EVT_MENU, lambda _, command=command: invoke(command), item)
                previous = section

            owner.PopupMenu(menu, (0, owner.GetSize().height))
        finally:
            menu.Destroy()

    def _selection_changed(self, event):
        if event.GetEventObject() is self.results:
            self._update_result_actions()

        event.Skip()

    def _update_result_actions(self):
        if self.result_button is None:
            return

        identity = self.results.identity(self.results.GetFirstSelected())
        actionable = identity is not None
        self.result_button.Enable(actionable)
        if self.asset_register:
            expanded_asset = self.response.get("expanded_asset")
            if actionable:
                if identity > 0:
                    title = "Collapse History" if identity == expanded_asset else "Expand History"
                else:
                    title = "Show in Ledger"

                self.result_button.SetLabel(title)

            self.result_button.Show(actionable)
            if self.asset_controls is not None:
                self.asset_controls.ShowItems(actionable and identity == expanded_asset)

            (self.result_button if actionable else self.done).SetDefault()

        self.surface.Layout()

    def _open_selected_result(self):
        self._activate_result(self.results.identity(self.results.GetFirstSelected()))

    def _result_activated(self, event):
        if event.GetEventObject() is self.results:
            self._activate_result(self.results.identity(event.GetIndex()))

    def _activate_result(self, identity):
        if identity is not None and self.IsShown() and not self.frame.busy:
            self.frame.request(self.response["table"]["action"], context={"transaction": identity})

    def _set_difference(self, difference):
        self.difference = difference
        if self.submit_button is not None:
            self.submit_button.Enable(difference == 0)

    def _submit(self):
        if not self.IsShown() or self.frame.busy or self.difference:
            return

        response, fields = self.response, self.fields
        if fields is not None and not fields.confirm_overwrite():
            return

        if response is not self.response or not self.IsShown() or self.frame.busy:
            return

        values = {key: read() for key, read in fields.inputs.items()} if fields is not None else {}
        values["_confirmed"] = True
        self.frame.request(response["action"], values, response["context"])

    def _cancel(self):
        if self.IsShown() and not self.frame.busy:
            self.frame.cancel_workflow()

    def _close(self, event):
        if event.CanVeto():
            event.Veto()
            self._cancel()
        else:
            event.Skip()

    def _key_pressed(self, event):
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self._cancel()
        else:
            event.Skip()
