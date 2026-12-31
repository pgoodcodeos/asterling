"""Virtual, two-line transaction register with one selection item per transaction."""

import wx

from entry import amount_labels
from ledger_layout import column_widths, transaction_lines

AMOUNT_CELLS = ((0, 3), (0, 4), (1, 5))


def _blend(base, accent, proportion):
    return wx.Colour(*(round((1 - proportion) * a + proportion * b)
        for a, b in zip(base.Get()[:3], accent.Get()[:3])))


def _contrast(foreground, background):
    def luminance(color):
        channels = (value / 255 for value in color.Get()[:3])
        linear = (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
            for value in channels)
        return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    low, high = sorted((luminance(foreground), luminance(background)))
    return (high + 0.05) / (low + 0.05)


class TransactionList(wx.VListBox):
    def __init__(self, parent):
        super().__init__(parent, style=wx.LB_MULTIPLE | wx.BORDER_SIMPLE, name="Transactions")
        self.ids = []
        self.lines = []
        self.voided = set()
        self.saved = None
        self.headers = ("Date", "Payee / Category", "Labels", *amount_labels(False), "Balance")
        self.widths = []
        self._measurement_key = None
        self._layout_key = None
        self._measurement_values = self._column_values()
        self.header = wx.Panel(parent)
        self.headings = []
        for index, title in enumerate(self.headers):
            style = wx.ST_ELLIPSIZE_END | (wx.ALIGN_RIGHT if index >= 3 else wx.ALIGN_LEFT)
            heading = wx.StaticText(self.header, label=title, style=style)
            heading.SetFont(heading.GetFont().Bold())
            self.headings.append(heading)

        self.SetMargins(0, 0)
        self._colors()
        self._resize_columns()
        self.Bind(wx.EVT_SIZE, self._size)
        self.Bind(wx.EVT_DPI_CHANGED, self._dpi_changed)
        self.Bind(wx.EVT_SYS_COLOUR_CHANGED, self._system_colors)
        self.Bind(wx.EVT_MOTION, self._hover)
        self.Bind(wx.EVT_LEAVE_WINDOW, self._leave)
        self.Bind(wx.EVT_SCROLLWIN, self._leave)
        self.Bind(wx.EVT_MOUSEWHEEL, self._leave)
        if hasattr(wx, "Accessible"):
            from transaction_accessibility import TransactionAccessibility

            self.SetAccessible(TransactionAccessibility(self))
            self.Bind(wx.EVT_SET_FOCUS, self._accessibility_focus_changed)

    def _colors(self):
        self.background = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)
        self.foreground = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOWTEXT)
        self.secondary = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)
        self.highlight = wx.SystemSettings.GetColour(wx.SYS_COLOUR_HIGHLIGHT)
        self.highlight_text = wx.SystemSettings.GetColour(wx.SYS_COLOUR_HIGHLIGHTTEXT)
        self.divider = _blend(self.background, self.foreground, 0.14)
        self.secondary_background = _blend(self.background, self.foreground, 0.035)
        self.saved_background = _blend(self.background, self.highlight, 0.18)
        self.debit_color = wx.Colour(175, 32, 32) if sum(self.background.Get()[:3]) > 382 else wx.Colour(255, 130, 130)
        self.secondary = self._readable(self.secondary, self.background, self.secondary_background)
        self.debit_color = self._readable(self.debit_color, self.background)
        self.saved_secondary = self._readable(self.secondary, self.saved_background)
        self.saved_debit_color = self._readable(self.debit_color, self.saved_background)

        self.SetBackgroundColour(self.background)
        self.SetSelectionBackground(self.highlight)
        self.header.SetBackgroundColour(self.secondary_background)
        for heading in self.headings:
            heading.SetForegroundColour(self.foreground)

    def _readable(self, color, *backgrounds):
        return color if all(_contrast(color, background) >= 4.5 for background in backgrounds) else self.foreground

    def _system_colors(self, event):
        self._colors()
        self.header.Refresh()
        self.Refresh()
        event.Skip()

    def _line_height(self):
        return max(self.FromDIP(24), self.GetCharHeight() + self.FromDIP(8))

    def _size(self, event):
        self._leave(event)
        wx.CallAfter(self._resize_columns)

    def _dpi_changed(self, event):
        event.Skip()
        wx.CallAfter(self._refresh_dpi)

    def _refresh_dpi(self):
        if self and not self.IsBeingDeleted():
            self.RefreshAll()
            self._resize_columns()

    def _column_values(self):
        dates = frozenset(value for first, second in self.lines for value in (first[0], second[0]) if value)
        amounts = tuple(frozenset(lines[line][column] for lines in self.lines if lines[line][column])
            for line, column in AMOUNT_CELLS)
        return dates | {"2000-00-00"}, amounts

    def _resize_columns(self):
        if not self or self.IsBeingDeleted():
            return

        font_key = (tuple(self.GetDPI()), self.GetFont().GetNativeFontInfoDesc(), self.headers)
        key = (font_key, self._measurement_values)
        if key != self._measurement_key:
            padding = self.FromDIP(12)
            dates, amounts = self._measurement_values
            date_width = max(self.GetTextExtent(value).width for value in dates)
            widths = [max(self.FromDIP(88), date_width + padding), 0, 0]
            example_width = self.GetTextExtent("-$0,000.00").width
            for column, values in enumerate(amounts, start=3):
                text_width = max((self.GetTextExtent(value).width for value in values), default=0)
                header_width = self.headings[column].GetTextExtent(self.headers[column]).width
                widths.append(max(self.FromDIP(85), header_width + padding,
                    example_width + padding, text_width + padding))

            self._base_widths = widths
            self._measurement_key = key

        widths = column_widths(self._base_widths, self.GetClientSize().width)
        height = self._line_height()
        layout_key = (font_key, tuple(widths), height)
        if layout_key == self._layout_key:
            return

        self._layout_key = layout_key
        self.widths = widths
        if self.header.GetMinSize().height != height:
            self.header.SetMinSize((-1, height))
            if self.GetParent().GetSizer() is not None:
                self.GetParent().Layout()

        x = self.FromDIP(1)
        inset = self.FromDIP(6)
        for heading, width in zip(self.headings, widths):
            text_height = heading.GetCharHeight()
            heading.SetSize(x + inset, (height - text_height) // 2, max(0, width - 2 * inset), text_height)
            x += width

        self.header.Refresh()
        self.Refresh()

    def OnMeasureItem(self, _index):
        return self._line_height() * 2

    def OnDrawBackground(self, dc, rect, index):
        if index >= len(self.ids):
            return

        if not self.IsSelected(index):
            # Draw secondary bands without obscuring the native selection or focus indicator.
            background = self.saved_background if self.ids[index] == self.saved else self.background
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.SetBrush(wx.Brush(background))
            dc.DrawRectangle(rect)
            if self.ids[index] != self.saved:
                dc.SetBrush(wx.Brush(self.secondary_background))
                dc.DrawRectangle(rect.x, rect.y + rect.height // 2, rect.width, rect.height // 2)

        super().OnDrawBackground(dc, rect, index)

    def OnDrawItem(self, dc, rect, index):
        if not self.widths or index >= len(self.lines):
            return

        selected = self.IsSelected(index)
        voided = index in self.voided
        saved = self.ids[index] == self.saved
        font = wx.Font(self.GetFont())
        font.SetStrikethrough(voided)
        dc.SetFont(font)
        line_height = rect.height // 2
        for line, cells in enumerate(self.lines[index]):
            for column, value in enumerate(cells):
                if not value:
                    continue

                span = 2 if (line, column) in ((0, 1), (1, 3)) else 1
                x = rect.x + sum(self.widths[:column])
                width = sum(self.widths[column:column + span])
                money = (line == 0 and column in (3, 4)) or (line == 1 and column == 5)
                color = self.foreground
                if selected:
                    color = self.highlight_text
                elif voided or (line == 1 and not money):
                    color = self.saved_secondary if saved else self.secondary
                elif line == 0 and column == 3:
                    color = self.saved_debit_color if saved else self.debit_color

                dc.SetTextForeground(color)
                self._draw_text(dc, value, x, rect.y + line * line_height, width, line_height, money)

        if not selected:
            dc.SetPen(wx.Pen(self.divider))
            dc.DrawLine(rect.x, rect.bottom, rect.right + 1, rect.bottom)

    def _draw_text(self, dc, value, x, y, width, height, right):
        padding = self.FromDIP(6)
        width = max(0, width - 2 * padding)
        if not width:
            return

        extent = dc.GetTextExtent(value)
        if extent.width > width:
            value = wx.Control.Ellipsize(value, dc, wx.ELLIPSIZE_END, width, 0)
            extent = dc.GetTextExtent(value)
            if extent.width > width:
                return

        x += padding + (max(0, width - extent.width) if right else 0)
        dc.DrawText(value, x, y + (height - extent.height) // 2)

    def _hover(self, event):
        index = self.VirtualHitTest(event.GetPosition().y)
        text = ""
        if 0 <= index < len(self.lines):
            first, second = self.lines[index]
            text = "\n".join(filter(None, (" · ".join(filter(None, first)), " · ".join(filter(None, second)))))

        if text != self.GetToolTipText():
            self.SetToolTip(text)

        event.Skip()

    def _leave(self, event):
        if self.GetToolTipText():
            self.SetToolTip("")

        event.Skip()

    def current_index(self):
        if hasattr(self, "GetCurrent"):
            return self.GetCurrent()

        return next((index for index in range(len(self.ids)) if self.IsCurrent(index)), wx.NOT_FOUND)

    def _notify_accessibility(self, event, child=0):
        if self.GetAccessible():
            wx.Accessible.NotifyEvent(event, self, wx.OBJID_CLIENT, child)

    def notify_accessibility_focus(self):
        if not hasattr(wx, "Accessible") or not self or self.IsBeingDeleted() or not self.HasFocus():
            return

        self._notify_accessibility(wx.ACC_EVENT_OBJECT_FOCUS, self.current_index() + 1)

    def _accessibility_focus_changed(self, event):
        event.Skip()
        wx.CallAfter(self.notify_accessibility_focus)

    def notify_accessibility_selection(self):
        if hasattr(wx, "Accessible"):
            self._notify_accessibility(wx.ACC_EVENT_OBJECT_SELECTIONWITHIN)
            self.notify_accessibility_focus()

    def selected_indices(self):
        result = []
        index, cookie = self.GetFirstSelected()
        while index != wx.NOT_FOUND:
            result.append(index)
            index, cookie = self.GetNextSelected(cookie)

        return result

    def selected_ids(self):
        return [self.ids[index] for index in self.selected_indices() if index < len(self.ids)]

    def Select(self, index, select=True):
        was_selected = self.IsSelected(index)
        super().Select(index, select)
        if self.IsSelected(index) != was_selected:
            self._selection_changed(index)

    def _selection_changed(self, index=wx.NOT_FOUND):
        # Programmatic selection must update the same menus as a mouse click.
        event = wx.CommandEvent(wx.wxEVT_LISTBOX, self.GetId())
        event.SetEventObject(self)
        event.SetInt(index)
        self.GetEventHandler().ProcessEvent(event)

    def replace_selection(self, indices, *, notify=True):
        desired = set(indices)
        existing = set(self.selected_indices())
        if desired == existing:
            return

        if not desired:
            self.DeselectAll()
        else:
            for index in existing - desired:
                super().Select(index, False)

            for index in sorted(desired - existing):
                super().Select(index)

        if notify:
            self._selection_changed()

    def clear_selection(self):
        self.replace_selection([])

    def load(self, payload, selected, *, liability=False, preserve_current=False):
        current = self.current_index()
        current_id = self.ids[current] if preserve_current and 0 <= current < len(self.ids) else None
        self.Freeze()
        try:
            self.ids = list(payload["ids"])
            self.lines = [transaction_lines(row, detail) for row, detail in zip(payload["rows"], payload["details"])]
            self._measurement_values = self._column_values()
            self.voided = {index for index, detail in enumerate(payload["details"]) if detail["state"] == "voided"}
            self.headers = ("Date", "Payee / Category", "Labels", *amount_labels(liability), "Balance")
            for heading, title in zip(self.headings, self.headers):
                if heading.GetLabel() != title:
                    heading.SetLabel(title)

            self.SetToolTip("")
            if self.GetItemCount() != len(self.ids):
                self.SetItemCount(len(self.ids))

            selected = set(selected)
            indices = [index for index, identity in enumerate(self.ids) if identity in selected]
            # A load restores the caller's selection; it is not a new user action.
            self.replace_selection(indices, notify=False)

            if hasattr(self, "SetCurrent"):
                target = self.ids.index(current_id) if current_id in self.ids else next(iter(indices), wx.NOT_FOUND)
                if self.GetCurrent() != target:
                    self.SetCurrent(target)

            self._resize_columns()
            self.Refresh()
        finally:
            self.Thaw()

        if hasattr(wx, "Accessible"):
            self._notify_accessibility(wx.ACC_EVENT_OBJECT_REORDER)
            self.notify_accessibility_selection()

        # The scrollbar can alter the available width after the count changes.
        wx.CallAfter(self._resize_columns)

    def GetTopItem(self):
        return self.GetVisibleRowsBegin()

    def EnsureVisible(self, index):
        rect = self.GetItemRect(index)
        if rect.IsEmpty() or rect.bottom >= self.GetClientSize().height:
            self.ScrollToRow(index)

    def focus_transaction(self, identity, *, focus=False):
        if identity not in self.ids:
            return

        index = self.ids.index(identity)
        self.EnsureVisible(index)
        if focus:
            if hasattr(self, "SetCurrent"):
                self.SetCurrent(index)

            self.SetFocus()
            if hasattr(wx, "Accessible"):
                self.notify_accessibility_focus()
