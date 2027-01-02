"""MSAA exposure for transactions drawn by the virtual ledger control."""

import wx


class EditorControlAccessibility(wx.Accessible):
    """Supply the missing name while leaving value, role and actions native."""

    def GetName(self, child_id):
        if child_id:
            return wx.ACC_NOT_IMPLEMENTED, ""

        return wx.ACC_OK, self.GetWindow().GetName()


class TransactionAccessibility(wx.Accessible):
    """Expose one accessible list item per two-line saved transaction."""

    def _valid(self, child_id):
        return 0 <= child_id <= self.GetWindow().GetItemCount()

    def _draft(self, child_id):
        register = self.GetWindow()
        return register.quick is not None and child_id == len(register.ids) + 1

    def _editing(self, child_id):
        register = self.GetWindow()
        return child_id > 0 and register.inline is not None and child_id == register.editor_index(register.inline) + 1

    def GetChildCount(self):
        return wx.ACC_OK, self.GetWindow().GetItemCount()

    def GetChild(self, child_id):
        # The rows are simple elements of the list itself, not separate windows.
        return (wx.ACC_OK if 0 < child_id <= self.GetWindow().GetItemCount() else wx.ACC_INVALID_ARG), None

    def GetRole(self, child_id):
        return (wx.ACC_OK if self._valid(child_id) else wx.ACC_INVALID_ARG,
            wx.ROLE_SYSTEM_LISTITEM if child_id else wx.ROLE_SYSTEM_LIST)

    def GetName(self, child_id):
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG, ""

        register = self.GetWindow()
        if not child_id:
            return wx.ACC_OK, register.GetName()

        if self._draft(child_id):
            return wx.ACC_OK, "New transaction entry"

        first, second = register.lines[child_id - 1]
        parts = (first[0], first[1], second[1], f"Labels: {second[2]}" if second[2] else "",
            f"{register.headers[3]}: {first[3]}" if first[3] else "",
            f"{register.headers[4]}: {first[4]}" if first[4] else "",
            f"Running balance: {second[5]}", second[0], second[3])
        return wx.ACC_OK, ", ".join(filter(None, parts))

    def GetState(self, child_id):
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG, 0

        register = self.GetWindow()
        state = wx.ACC_STATE_SYSTEM_FOCUSABLE
        if not register.IsEnabled():
            state |= wx.ACC_STATE_SYSTEM_UNAVAILABLE

        if not child_id:
            state |= wx.ACC_STATE_SYSTEM_MULTISELECTABLE | wx.ACC_STATE_SYSTEM_EXTSELECTABLE
            if register.HasFocus() and register.current_index() == wx.NOT_FOUND:
                state |= wx.ACC_STATE_SYSTEM_FOCUSED
        else:
            index = child_id - 1
            if self._draft(child_id):
                if not register.quick.IsEnabled():
                    state |= wx.ACC_STATE_SYSTEM_UNAVAILABLE
            else:
                state |= wx.ACC_STATE_SYSTEM_SELECTABLE
                if register.IsSelected(index):
                    state |= wx.ACC_STATE_SYSTEM_SELECTED

                if register.inline and index != register.editor_index(register.inline):
                    state |= wx.ACC_STATE_SYSTEM_UNAVAILABLE

            if register.HasFocus() and register.IsCurrent(index):
                state |= wx.ACC_STATE_SYSTEM_FOCUSED

            item_rect = register.GetItemRect(index)
            if item_rect.IsEmpty() or not item_rect.Intersects(register.GetClientRect()):
                state |= wx.ACC_STATE_SYSTEM_OFFSCREEN

        if not register.IsShownOnScreen():
            state |= wx.ACC_STATE_SYSTEM_INVISIBLE

        return wx.ACC_OK, state

    def GetLocation(self, child_id):
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG, wx.Rect()

        register = self.GetWindow()
        rect = register.GetItemRect(child_id - 1) if child_id else register.GetClientRect()
        if not rect.IsEmpty():
            rect.SetPosition(register.ClientToScreen(rect.GetPosition()))

        return wx.ACC_OK, rect

    def GetSelections(self):
        register = self.GetWindow()
        selected = [index + 1 for index in register.selected_indices() if index < len(register.ids)]
        # wxPython 4.4 maps a Python list to an unsupported variant in the
        # native MSAA selection getter. Multiple selections remain discoverable
        # through each item's selected state, and the single-item path works.
        if len(selected) > 1:
            return wx.ACC_NOT_IMPLEMENTED, None

        return wx.ACC_OK, selected[0] if selected else None

    def GetDefaultAction(self, child_id):
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG, ""

        if self._draft(child_id):
            return wx.ACC_OK, "Enter transaction"

        if self._editing(child_id):
            return wx.ACC_OK, "Continue editing"

        return wx.ACC_OK, "Select" if child_id else ""

    def DoDefaultAction(self, child_id):
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG

        if not child_id:
            return wx.ACC_NOT_SUPPORTED

        if self._draft(child_id) or self._editing(child_id):
            return self.Select(child_id, wx.ACC_SEL_TAKEFOCUS)

        return self.Select(child_id, wx.ACC_SEL_TAKESELECTION | wx.ACC_SEL_TAKEFOCUS)

    def HitTest(self, point):
        register = self.GetWindow()
        client_point = register.ScreenToClient(point)
        if not register.GetClientRect().Contains(client_point):
            return wx.ACC_INVALID_ARG, 0, None

        index = register.VirtualHitTest(client_point.y)
        if 0 <= index < register.GetItemCount() and register.GetItemRect(index).Contains(client_point):
            return wx.ACC_OK, index + 1, None

        return wx.ACC_OK, 0, None

    def GetFocus(self):
        register = self.GetWindow()
        if not register.HasFocus():
            return wx.ACC_FALSE, 0, None

        index = register.current_index()
        if 0 <= index < len(register.ids):
            return wx.ACC_OK, index + 1, None

        return wx.ACC_OK, 0, self

    def Navigate(self, direction, from_id):
        if not self._valid(from_id):
            return wx.ACC_INVALID_ARG, 0, None

        count = self.GetWindow().GetItemCount()
        if direction == wx.NAVDIR_FIRSTCHILD:
            target = 1 if count and not from_id else None
        elif direction == wx.NAVDIR_LASTCHILD:
            target = count if count and not from_id else None
        elif direction in (wx.NAVDIR_NEXT, wx.NAVDIR_DOWN):
            target = from_id + 1 if 0 < from_id < count else None
        elif direction in (wx.NAVDIR_PREVIOUS, wx.NAVDIR_UP):
            target = from_id - 1 if from_id > 1 else None
        else:
            return wx.ACC_NOT_IMPLEMENTED, 0, None

        if target is None or target < 1 or target > count:
            return wx.ACC_FAIL, 0, None

        return wx.ACC_OK, target, None

    def Select(self, child_id, select_flags):
        register = self.GetWindow()
        if not self._valid(child_id):
            return wx.ACC_INVALID_ARG

        if not register.IsEnabled():
            return wx.ACC_NOT_SUPPORTED

        selection_mask = (wx.ACC_SEL_TAKESELECTION | wx.ACC_SEL_EXTENDSELECTION | wx.ACC_SEL_ADDSELECTION |
            wx.ACC_SEL_REMOVESELECTION)
        if select_flags & ~(selection_mask | wx.ACC_SEL_TAKEFOCUS):
            return wx.ACC_INVALID_ARG

        selection_flags = select_flags & selection_mask
        if selection_flags and selection_flags & (selection_flags - 1):
            return wx.ACC_INVALID_ARG

        if not child_id:
            if select_flags == wx.ACC_SEL_TAKEFOCUS:
                if register.inline:
                    register.focus_editor(register.inline)
                else:
                    register.SetFocus()

                return wx.ACC_OK

            return wx.ACC_NOT_SUPPORTED if select_flags else wx.ACC_OK

        if self._draft(child_id):
            if register.quick.IsEnabled() and select_flags == wx.ACC_SEL_TAKEFOCUS:
                register.focus_editor(register.quick)
                return wx.ACC_OK

            return wx.ACC_NOT_SUPPORTED

        if register.inline:
            if self._editing(child_id) and select_flags == wx.ACC_SEL_TAKEFOCUS:
                register.focus_editor(register.inline)
                return wx.ACC_OK

            return wx.ACC_NOT_SUPPORTED

        index = child_id - 1
        if select_flags & wx.ACC_SEL_TAKESELECTION:
            register.replace_selection([index])
        elif select_flags & wx.ACC_SEL_ADDSELECTION:
            register.Select(index)
        elif select_flags & wx.ACC_SEL_REMOVESELECTION:
            register.Select(index, False)
        elif select_flags & wx.ACC_SEL_EXTENDSELECTION:
            anchor = register.current_index()
            if anchor == wx.NOT_FOUND:
                selected = register.selected_indices()
                anchor = selected[0] if selected else index

            register.replace_selection(range(min(index, anchor), max(index, anchor) + 1))

        if select_flags & wx.ACC_SEL_TAKEFOCUS:
            register.focus_transaction(register.ids[index], focus=True)

        return wx.ACC_OK
