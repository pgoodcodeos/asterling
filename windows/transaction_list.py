"""Virtual, two-line transaction register with one selection item per transaction."""

import ctypes
from ctypes import wintypes

import wx

from entry import amount_labels, draw_row_bands
from ledger_layout import column_widths, transaction_lines

AMOUNT_CELLS = ((0, 3), (0, 4), (1, 5))
EDITOR_MIN_WIDTHS = (120, 64, 64, 64, 64, 64)
SPI_GETHIGHCONTRAST = 0x0042
HCF_HIGHCONTRASTON = 0x00000001


class _HighContrast(ctypes.Structure):
    _fields_ = (("size", wintypes.UINT), ("flags", wintypes.DWORD), ("scheme", wintypes.LPWSTR))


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


def _high_contrast():
    if wx.Platform != "__WXMSW__":
        return False

    settings = _HighContrast()
    settings.size = ctypes.sizeof(settings)
    # SPI_GETHIGHCONTRAST reads, but does not change, the user's contrast theme.
    return bool(ctypes.windll.user32.SystemParametersInfoW(SPI_GETHIGHCONTRAST, settings.size,
        ctypes.byref(settings), 0) and settings.flags & HCF_HIGHCONTRASTON)


def _editor_bands(background, foreground, highlight, high_contrast):
    if high_contrast:
        # Do not blend custom shades into the user's explicit system colors.
        return background, background

    # A custom theme can already be close to the minimum text contrast. Do
    # not let tinting the row make foreground text less readable.
    colors = tuple(_blend(background, highlight, opacity) for opacity in (0.08, 0.13))
    return colors if all(_contrast(foreground, tint) >= 4.5 for tint in colors) else (background, background)


class TransactionList(wx.VListBox):
    def __init__(self, parent):
        super().__init__(parent, style=wx.LB_MULTIPLE | wx.BORDER_SIMPLE | wx.CLIP_CHILDREN, name="Transactions")
        self.ids = []
        self._row_indices = {}
        self.lines = []
        self.voided = set()
        self.saved = None
        self.quick = self.inline = None
        self._editor_line_height = 0
        self.headers = ("Date", "Payee / Category", "Labels", *amount_labels(False), "Balance")
        self.widths = []
        self._measurement_key = None
        self._layout_key = None
        self._measurement_values = self._column_values()
        self._draft_balance = ""
        self._editor_viewport = None
        self._layout_pending = self._resize_pending = False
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
        self.Bind(wx.EVT_SCROLLWIN, self._scroll)
        self.Bind(wx.EVT_MOUSEWHEEL, self._scroll)
        self.Bind(wx.EVT_PAINT, self._paint)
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
        self.editor_backgrounds = _editor_bands(self.background, self.foreground, self.highlight, _high_contrast())
        self.editor_accent = self._readable(wx.SystemSettings.GetColour(wx.SYS_COLOUR_HOTLIGHT), *self.editor_backgrounds)
        self.editor_rule = (self.editor_accent if self.editor_backgrounds[0] == self.editor_backgrounds[1]
            else _blend(self.background, self.highlight, 0.45))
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

        for editor in (self.quick, self.inline):
            if editor:
                self._style_editor(editor)

    def _style_editor(self, editor):
        editor.set_row_colors(self.editor_backgrounds, self.foreground, self.editor_accent, self.editor_rule)

    def _readable(self, color, *backgrounds):
        return color if all(_contrast(color, background) >= 4.5 for background in backgrounds) else self.foreground

    def _system_colors(self, event):
        self._colors()
        self.header.Refresh()
        self.Refresh()
        event.Skip()

    def _line_height(self):
        return max(self.FromDIP(26), self.GetCharHeight() + self.FromDIP(10), self._editor_line_height)

    def _measure_editor_height(self):
        self._editor_line_height = max((editor.minimum_line_height()
            for editor in (self.quick, self.inline) if editor), default=0)

    def update_min_height(self):
        height = self._line_height() * 2 + self.FromDIP(2) if self.quick and not self.ids else -1
        if self.GetMinSize().height != height:
            self.SetMinSize((-1, height))
            if self.GetParent().GetSizer():
                self.GetParent().Layout()

    def _size(self, event):
        self._leave(event)
        self.queue_layout(resize=True)

    def _scroll(self, event):
        self._leave(event)
        self.queue_layout()

    def _viewport_key(self):
        return self.GetVisibleRowsBegin(), self.GetVisibleRowsEnd(), tuple(self.GetClientSize())

    def _paint(self, event):
        event.Skip()
        if self._viewport_key() != self._editor_viewport:
            self.queue_layout()

    def queue_layout(self, *, resize=False):
        self._resize_pending |= resize
        if not self._layout_pending:
            self._layout_pending = True
            wx.CallAfter(self._flush_layout)

    def _flush_layout(self):
        if not self or self.IsBeingDeleted():
            return

        resize = self._resize_pending
        self._layout_pending = self._resize_pending = False
        if resize:
            self._resize_columns()
        else:
            self.position_editors()

    def _dpi_changed(self, event):
        event.Skip()
        wx.CallAfter(self._refresh_dpi)

    def _refresh_dpi(self):
        if self and not self.IsBeingDeleted():
            self._measure_editor_height()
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
        key = (font_key, self._measurement_values, self._draft_balance)
        if key != self._measurement_key:
            padding = self.FromDIP(12)
            dates, amounts = self._measurement_values
            date_width = max(self.GetTextExtent(value).width for value in dates)
            widths = [max(self.FromDIP(120), date_width + padding), 0, 0]
            example_width = self.GetTextExtent("-$0,000.00").width
            for column, values in enumerate(amounts, start=3):
                text_width = max((self.GetTextExtent(value).width for value in values), default=0)
                if column == 5 and self._draft_balance:
                    text_width = max(text_width, self.GetTextExtent(self._draft_balance).width)

                header_width = self.headings[column].GetTextExtent(self.headers[column]).width
                widths.append(max(self.FromDIP(85), header_width + padding,
                    example_width + padding, text_width + padding))

            self._base_widths = widths
            self._measurement_key = key

        minimums = [self.FromDIP(value) for value in EDITOR_MIN_WIDTHS] if self.quick or self.inline else None
        widths = column_widths(self._base_widths, self.GetClientSize().width, minimums)
        height = self._line_height()
        self.update_min_height()
        layout_key = (font_key, tuple(widths), height)
        if layout_key == self._layout_key:
            self.position_editors()
            return

        self._layout_key = layout_key
        self.widths = widths
        if self.header.GetMinSize().height != height:
            self.header.SetMinSize((-1, height))
            if self.header.GetParent().GetSizer() is not None:
                self.header.GetParent().Layout()

        x = self.FromDIP(1)
        inset = self.FromDIP(6)
        for heading, width in zip(self.headings, widths):
            text_height = heading.GetCharHeight()
            heading.SetSize(x + inset, (height - text_height) // 2, max(0, width - 2 * inset), text_height)
            x += width

        self.header.Refresh()
        self.Refresh()
        self.position_editors()

    def editor_index(self, editor):
        if editor is None:
            return wx.NOT_FOUND

        if editor is self.quick:
            return len(self.ids)

        if editor is self.inline:
            return self.row_index(editor.edit["id"])

        return wx.NOT_FOUND

    def row_index(self, identity):
        return self._row_indices.get(identity, wx.NOT_FOUND)

    def _sync_item_count(self):
        count = len(self.ids) + bool(self.quick)
        if self.GetItemCount() != count:
            self.SetItemCount(count)

    def set_editors(self, quick, inline):
        previous = (self.quick, self.inline)
        balance = quick.balance.GetLabel() if quick else ""
        if previous == (quick, inline):
            if balance != self._draft_balance:
                self._draft_balance = balance
                self.queue_layout(resize=True)

            return

        for editor in previous:
            if editor and editor not in (quick, inline):
                editor.Hide()

        self.quick, self.inline = quick, inline
        self._draft_balance = balance
        for editor in (quick, inline):
            # Retained controls already have the current palette. System color
            # changes restyle both active editors through _colors().
            if editor and editor not in previous:
                self._style_editor(editor)

        old_height = self._line_height()
        self._measure_editor_height()
        if old_height != self._line_height():
            self.RefreshAll()

        self._sync_item_count()
        self.position_editors()
        self.Refresh()
        self.queue_layout(resize=True)

    def position_editors(self):
        if not self or self.IsBeingDeleted() or not self.widths:
            return

        # Place native controls inside the register's clipping viewport.
        # The virtual list retains its normal scroll and selection behavior.
        viewport = self.GetClientRect()
        shown = self.IsShownOnScreen()
        if self.inline and shown:
            index = self.editor_index(self.inline)
            if index != wx.NOT_FOUND and viewport.height >= self._line_height() * 2:
                rect = self.GetItemRect(index)
                if rect.IsEmpty() or not viewport.Contains(rect):
                    super().ScrollToRow(index)

        self._editor_viewport = self._viewport_key()
        first, last, _size = self._editor_viewport
        for editor in (self.quick, self.inline):
            if not editor:
                continue

            index = self.editor_index(editor)
            rect = self.GetItemRect(index) if shown and first <= index < last else wx.Rect()
            visible = not rect.IsEmpty() and rect.Intersects(viewport)
            if visible:
                if editor.GetRect() != rect:
                    editor.SetSize(rect)

                editor.layout_columns(self.widths, rect.height // 2)
                if not editor.IsShown():
                    editor.Show()
                    editor.Raise()
            elif editor.IsShown():
                editor.Hide()

    def focus_editor(self, editor):
        index = self.editor_index(editor)
        if index != wx.NOT_FOUND:
            self.EnsureVisible(index)
            if editor.IsShownOnScreen() and editor.IsEnabled():
                editor.focus_payee()

    def OnMeasureItem(self, _index):
        return self._line_height() * 2

    def OnDrawBackground(self, dc, rect, index):
        if index == self.editor_index(self.quick) or index == self.editor_index(self.inline):
            draw_row_bands(dc, rect, self.editor_backgrounds, self.editor_rule)
            return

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
        if not self.widths or index >= len(self.lines) or index == self.editor_index(self.inline):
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

        current = self.current_index()
        self._notify_accessibility(wx.ACC_EVENT_OBJECT_FOCUS, current + 1 if 0 <= current < len(self.ids) else 0)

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

    def normalize_draft_selection(self):
        index = self.editor_index(self.quick)
        if index == wx.NOT_FOUND or not self.IsSelected(index):
            return False

        super().Select(index, False)
        current = self.current_index()
        if current == index and hasattr(self, "SetCurrent"):
            selected = self.selected_indices()
            self.SetCurrent(selected[-1] if selected else wx.NOT_FOUND)
            return not selected

        return False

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
            self._row_indices = {identity: index for index, identity in enumerate(self.ids)}
            self.lines = [transaction_lines(row, detail) for row, detail in zip(payload["rows"], payload["details"])]
            self._measurement_values = self._column_values()
            self.voided = {index for index, detail in enumerate(payload["details"]) if detail["state"] == "voided"}
            self.headers = ("Date", "Payee / Category", "Labels", *amount_labels(liability), "Balance")
            for heading, title in zip(self.headings, self.headers):
                if heading.GetLabel() != title:
                    heading.SetLabel(title)

            self.SetToolTip("")
            self._sync_item_count()

            selected = set(selected)
            indices = [index for index, identity in enumerate(self.ids) if identity in selected]
            # A load restores the caller's selection; it is not a new user action.
            self.replace_selection(indices, notify=False)

            if hasattr(self, "SetCurrent"):
                target = self._row_indices.get(current_id, next(iter(indices), wx.NOT_FOUND))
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
        self.queue_layout(resize=True)

    def GetTopItem(self):
        return self.GetVisibleRowsBegin()

    def ScrollToRow(self, index):
        result = super().ScrollToRow(index)
        self.position_editors()
        return result

    def EnsureVisible(self, index):
        rect = self.GetItemRect(index)
        if rect.IsEmpty() or rect.bottom >= self.GetClientSize().height:
            self.ScrollToRow(index)
        else:
            self.position_editors()

    def focus_transaction(self, identity, *, focus=False):
        index = self.row_index(identity)
        if index == wx.NOT_FOUND:
            return

        self.EnsureVisible(index)
        if focus:
            if hasattr(self, "SetCurrent"):
                self.SetCurrent(index)

            self.SetFocus()
            if hasattr(wx, "Accessible"):
                self.notify_accessibility_focus()
