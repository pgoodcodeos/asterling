from collections import defaultdict

from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from asterling_finance.models import cents_to_dollars

from .user_guide import UserGuide
from .widgets import NativeTable, SuggestionPicker, button, date_entry, inset, label, scroller

ROW_ACTION_TITLES = {
    "ledger.reveal": "Show in Ledger",
    "settlements.reverse": "Reverse Payment…",
    "billing.tax": "Edit Tax Table…",
}


class WorkflowWindow(Gtk.Window):
    def __init__(self, app):
        super().__init__(transient_for=app.window, modal=True, hide_on_close=True)
        self.app = app
        self.response = {}
        self.inputs = {}
        self.connect("close-request", self._close)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key_pressed)
        self.add_controller(keys)

    def show_workflow(self, response):
        self.response = response
        self.inputs = {}
        self.submit_button = None
        self.reconciliation_difference = None
        self.attachment_choices = None
        self.set_default_widget(None)
        self.set_title(response["title"])
        kind = response["kind"]
        account_form = response.get("action") == "ledger.account"
        fields = response.get("fields", [])
        table = response.get("table")
        asset_register = bool(table and table.get("action") == "property.toggle")
        empty_asset_register = asset_register and not table["rows"]
        view = inset(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 22 if account_form else 18)
        self.set_child(view)
        heading = label(response["title"])
        heading.add_css_class("title-2")
        heading.set_wrap(True)
        heading.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        heading.set_lines(2)
        heading.set_ellipsize(Pango.EllipsizeMode.END)
        heading.set_max_width_chars(60)
        heading.set_tooltip_text(response["title"])
        view.append(heading)
        if response.get("detail") and kind != "text":
            detail = label(response["detail"], secondary=True)
            view.append(self._message(detail, 100))

        navigation_actions = set(response.get("navigation_actions", ()))
        commands = response.get("buttons", ())
        navigation_commands = [item for item in commands if item["action"] in navigation_actions]
        default_navigation = None
        if navigation_commands:
            navigation = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8, row_spacing=8,
                min_children_per_line=1, max_children_per_line=2)
            register_actions = Gtk.Box(spacing=8, halign=Gtk.Align.START)
            scope_actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            for item in navigation_commands:
                action = item["action"]
                primary = action == "property.acquire" and empty_asset_register
                control = self._command_button(response, item, classes=("suggested-action",) if primary else ())
                group = scope_actions if action in {"property.register", "property.transactions"} else register_actions
                group.append(control)
                if primary and control.get_sensitive():
                    default_navigation = control

            navigation.append(register_actions)
            if scope_actions.get_first_child() is not None:
                navigation.append(scope_actions)

            view.append(navigation)

        results = None
        show_result = None
        if table and not empty_asset_register:
            results, show_result = self._results(response)
            minimum = 145 if fields else 310
            if asset_register:
                summary_height = len(table.get("asset_summaries", {})) * 15
                minimum = min(350, max(100, len(table["rows"]) * 28 + summary_height + 36))

            scroll = scroller(results, minimum=minimum)
            if asset_register:
                scroll.set_has_frame(True)
                self._reveal_register_selection(results, scroll)

            view.append(scroll)

        initial_focus = None
        if account_form:
            form_scroll, initial_focus = self._account_fields(fields)
            view.append(form_scroll)
        elif fields:
            view.append(self._form_fields(fields, table=bool(table)))

        if kind == "image":
            picture = Gtk.Picture.new_for_filename(response["path"])
            picture.set_can_shrink(True)
            picture.set_vexpand(True)
            view.append(picture)

        topics = response.get("topics", [])
        if topics:
            view.append(UserGuide(topics))
        elif kind == "text":
            text = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD)
            text.get_buffer().set_text(response["detail"])
            view.append(scroller(text, minimum=420))

        self.error = label("")
        self.error.add_css_class("error")
        self.error_scroll = self._message(self.error, 75)
        self.error_scroll.set_visible(False)
        view.append(self.error_scroll)

        footer_commands = [item for item in commands if item["action"] not in navigation_actions]
        context_actions = None
        if asset_register:
            view.append(Gtk.Separator())
            if results is not None and footer_commands:
                context_actions = self._asset_actions(response, results.selection, footer_commands)

            footer_commands = ()

        self._append_actions(view, response, show_result, footer_commands, default_navigation=default_navigation,
            context_actions=context_actions, asset_register=asset_register)
        if account_form:
            self.set_default_size(530, 455)
        elif asset_register:
            self.set_default_size(650 if empty_asset_register else 920, -1)
        else:
            wide = topics or table or kind == "image"
            tall = table or kind in {"image", "text"}
            self.set_default_size(920 if wide else 560, 565 if tall else -1)

        self.present()
        if initial_focus is not None:
            initial_focus.grab_focus()

    @staticmethod
    def _reveal_register_selection(results, scroll):
        position = results.selection.get_selected()
        if position == Gtk.INVALID_LIST_POSITION:
            return

        adjustment = scroll.get_vadjustment()

        def reveal():
            if results.get_mapped() and results.selection.get_selected() == position:
                results.reveal_row(position)

            return GLib.SOURCE_REMOVE

        def allocated(*_):
            if adjustment.get_page_size() > 0:
                adjustment.disconnect(handler)
                GLib.idle_add(reveal)

        handler = adjustment.connect("notify::page-size", allocated)
        allocated()

    def _results(self, response):
        data = response["table"]
        action = data.get("action")

        def open_result(identity):
            if self.response is response and self.get_visible():
                self.app.request(action, context={"transaction": identity})

        results = NativeTable(data, on_activate=open_result if action else None,
            expanded_asset=response.get("expanded_asset"))
        if not action or response["kind"] == "form" or all(identity is None for identity in data.get("ids", ())):
            return results, None

        selection = results.selection
        selected = response.get("selected_row")
        if selected is not None and selected in data["ids"]:
            selection.set_selected(data["ids"].index(selected))

        asset_register = action == "property.toggle"

        def can_open(row):
            return row is not None and row.identity is not None and (not asset_register or row.identity < 0)

        def open_selected():
            row = selection.get_selected_item()
            if can_open(row):
                open_result(row.identity)

        title = "Show in Ledger" if asset_register else ROW_ACTION_TITLES.get(action, "Open Entry")
        show_result = button(title, open_selected, classes=("suggested-action",))
        selection.bind_property("selected-item", show_result, "visible" if asset_register else "sensitive",
            GObject.BindingFlags.SYNC_CREATE, lambda _, row: can_open(row))
        return results, show_result

    def _invoke(self, response, item):
        if self.response is response and self.get_visible():
            self.app.invoke(item)

    def _command_button(self, response, item, *, classes=()):
        control = button(item["title"], lambda: self._invoke(response, item), classes=classes)
        control.set_sensitive(item.get("enabled", True))
        return control

    def _asset_actions(self, response, selection, commands):
        context = Gtk.Box(spacing=8)
        name = response["expanded_asset_name"]
        title = label(name)
        title.add_css_class("heading")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(25)
        title.set_tooltip_text(name)
        context.append(title)

        menu = Gio.Menu()
        actions = Gio.SimpleActionGroup()
        sections = defaultdict(Gio.Menu)
        for index, item in enumerate(commands):
            if item["action"] == "property.activity":
                context.append(self._command_button(response, item))
                continue

            key = f"command-{index}"
            action = Gio.SimpleAction.new(key, None)
            action.set_enabled(item.get("enabled", True))
            action.connect("activate", lambda _, __, command=item: self._invoke(response, command))
            actions.add_action(action)
            section = sections[item.get("section", 0)]
            section.append(item["title"], f"asset.{key}")

        for section in sorted(sections):
            menu.append_section(None, sections[section])

        control = Gtk.MenuButton(label="Asset Actions", menu_model=menu)
        control.insert_action_group("asset", actions)
        control.update_property([Gtk.AccessibleProperty.LABEL], [f"Asset Actions for {name}"])
        context.append(control)

        def update(*_):
            row = selection.get_selected_item()
            visible = row is not None and row.identity == response["expanded_asset"]
            if not visible:
                control.popdown()

            context.set_visible(visible)

        selection.connect("notify::selected-item", update)
        update()
        return context

    def _append_actions(self, view, response, show_result, commands, *, default_navigation=None, context_actions=None,
        asset_register=False):
        footer = Gtk.Box(spacing=8)
        if context_actions is not None:
            footer.append(context_actions)

        footer.append(Gtk.Box(hexpand=True))
        actions = footer
        if len(commands) > 2:
            actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8, row_spacing=8,
                min_children_per_line=1, max_children_per_line=3)

        for item in commands:
            actions.append(self._command_button(response, item))

        if actions is not footer:
            action_scroll = scroller(actions, minimum=80)
            action_scroll.set_vexpand(False)
            action_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            action_scroll.set_propagate_natural_height(True)
            action_scroll.set_max_content_height(160)
            view.append(action_scroll)

        view.append(footer)
        if response["kind"] == "form":
            cancel = button("Cancel", self._cancel)
            footer.append(cancel)
            destructive = response.get("destructive", False)
            style = "destructive-action" if destructive else "suggested-action"
            submit = button(response["button"], self._submit, classes=(style,))
            footer.append(submit)
            self.submit_button = submit
            submit.set_sensitive(not self.reconciliation_difference)
            self.set_default_widget(cancel if destructive else submit)
        elif show_result:
            footer.append(button("Done", self.app.dismiss))
            footer.append(show_result)
            if asset_register:
                def update_default(control, *_):
                    if control.get_root() is self:
                        self.set_default_widget(control if control.get_visible() else None)

                show_result.connect("notify::visible", update_default)
                update_default(show_result)
            else:
                self.set_default_widget(show_result)
        else:
            done = button("Done", self.app.dismiss, classes=() if default_navigation else ("suggested-action",))
            footer.append(done)
            self.set_default_widget(default_navigation or done)

    def show_error(self, detail):
        self.error.set_text(detail)
        self.error_scroll.set_visible(True)

    @staticmethod
    def _message(caption, maximum):
        caption.set_wrap(True)
        caption.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        caption.set_selectable(True)
        caption.set_valign(Gtk.Align.START)
        scroll = scroller(caption)
        scroll.set_vexpand(False)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(maximum)
        return scroll

    def _account_fields(self, fields):
        grid = Gtk.Grid(row_spacing=12, column_spacing=16, valign=Gtk.Align.START)
        grid.add_css_class("account-form")
        selectors = {}
        row = 0
        name_entry = None
        for spec in fields:
            key = spec["key"]
            caption = label(spec["label"])
            caption.add_css_class("account-field-label")
            caption.set_wrap(True)
            caption.set_max_width_chars(19)
            caption.set_valign(Gtk.Align.START)
            controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
            self.inputs[key] = self._editor(spec, selectors, controls, caption)
            if key == "name":
                name_entry = caption.get_mnemonic_widget()
            elif key == "balance":
                balance = caption.get_mnemonic_widget()
                balance.set_alignment(1)
                balance.add_css_class("money")

            if hint := spec.get("hint"):
                message = self._field_hint(hint, selectors)
                message.add_css_class("account-field-hint")
                controls.append(message)

            self._bind_visibility(controls, spec, selectors)
            controls.bind_property("visible", caption, "visible", GObject.BindingFlags.SYNC_CREATE)
            if key in {"balance", "setup"}:
                separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                controls.bind_property("visible", separator, "visible", GObject.BindingFlags.SYNC_CREATE)
                grid.attach(separator, 0, row, 2, 1)
                row += 1

            grid.attach(caption, 0, row, 1, 1)
            grid.attach(controls, 1, row, 1, 1)
            row += 1

        scroll = scroller(grid, minimum=85)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        return scroll, name_entry

    def _form_fields(self, fields, *, table):
        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        selectors = {}
        for spec in fields:
            field = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            caption = None
            if spec["kind"] != "toggle":
                caption = label(spec["label"], secondary=True)
                field.append(caption)

            self.inputs[spec["key"]] = self._editor(spec, selectors, field, caption)
            if hint := spec.get("hint"):
                message = self._field_hint(hint, selectors)
                message.set_margin_top(6)
                field.append(message)

            self._bind_visibility(field, spec, selectors)
            items.append(field)

        minimum = min(175 if table else 330, max(85, len(fields) * 53))
        scroll = scroller(items, minimum=minimum)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(255 if table else 420)
        return scroll

    def _close(self, *_):
        self._cancel()
        return True

    def _cancel(self):
        if not self.app.busy:
            cancel = self.response.get("context", {}).get("cancel_action")
            if cancel:
                self.app.request(cancel)
            else:
                self.app.dismiss()

    def _key_pressed(self, _controller, key, *_):
        if key == Gdk.KEY_Escape:
            self._cancel()
            return True

        return False

    def _submit(self):
        if self.app.busy or self.reconciliation_difference:
            return

        values = {key: get() for key, get in self.inputs.items()}
        values["_confirmed"] = True
        self.app.request(self.response["action"], values, self.response["context"])

    def _bind_visibility(self, widget, spec, selectors):
        key = spec.get("visible_when")
        if key not in selectors:
            return

        control, signal = selectors[key]
        read_value = self.inputs[key]
        allowed = spec.get("visible_values", (spec.get("visible_value", True),))

        def update_visibility(*_):
            widget.set_visible(read_value() in allowed)

        update_visibility()
        control.connect(signal, update_visibility)

    def _field_hint(self, hint, selectors):
        caption = label(hint if isinstance(hint, str) else "", secondary=True)
        caption.set_wrap(True)
        if isinstance(hint, str):
            return caption

        key = hint["field"]
        control, signal = selectors[key]
        read_value = self.inputs[key]
        messages = hint["messages"]

        def update_hint(*_):
            message = messages.get(read_value(), "")
            caption.set_text(message)
            caption.set_visible(bool(message))

        update_hint()
        control.connect(signal, update_hint)
        return caption

    def _editor(self, spec, selectors, container, caption):
        kind, value, title = spec["kind"], spec["value"], spec["label"]
        options = spec.get("options", [])
        if kind == "toggle":
            switch = Gtk.CheckButton(label=title, active=value)
            selectors[spec["key"]] = (switch, "toggled")
            container.append(switch)
            return switch.get_active

        if kind == "choice":
            widget = Gtk.DropDown.new_from_strings([item["label"] for item in options])
            caption.set_mnemonic_widget(widget)
            selectors[spec["key"]] = (widget, "notify::selected")
            values = [item["value"] for item in options]
            try:
                widget.set_selected(values.index(value))
            except ValueError:
                pass

            if (
                spec["key"] == "attachment"
                and self.response["action"] == "ledger.attachment"
                and self.response["context"].get("mode") == "save"
            ):
                self.attachment_choices = widget

            def selected_value():
                index = widget.get_selected()
                return values[index] if index < len(values) else ""

            container.append(widget)
            return selected_value

        if kind == "checks":
            choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            initial = set(value)
            checks = [
                (item["value"], Gtk.CheckButton(label=item["label"], active=item["value"] in initial))
                for item in options
            ]
            for _, check in checks:
                choices.append(check)

            container.append(choices)
            if "amounts" in spec:
                self._reconciliation_controls(container, caption, checks, spec["amounts"], int(spec["target"]))

            return lambda: [item for item, check in checks if check.get_active()]

        if kind in {"split", "import"}:
            return self._allocation_editor(container, value, options, kind == "import", spec.get("accounts", []))

        entry = Gtk.Entry(text=str(value), placeholder_text=spec.get("placeholder", ""), hexpand=True,
            activates_default=True)
        caption.set_mnemonic_widget(entry)
        if kind in {"open", "save"}:
            row = Gtk.Box(spacing=8)
            row.append(entry)
            row.append(button("Browse…", lambda: self._file_picker(entry, kind == "save")))
            container.append(row)
            if kind == "save" and self.attachment_choices is not None:
                suggested = str(value)

                def update_filename(widget, _property):
                    nonlocal suggested
                    item = widget.get_selected_item()
                    if item:
                        filename = item.get_string()
                        if entry.get_text() in ("", suggested):
                            entry.set_text(filename)

                        suggested = filename

                self.attachment_choices.connect("notify::selected-item", update_filename)
        elif kind == "suggest":
            container.append(self._suggestion_entry(entry, options))
        elif kind == "date":
            container.append(date_entry(entry))
        else:
            container.append(entry)

        return entry.get_text

    def _reconciliation_controls(self, container, caption, checks, amounts, target):
        difference = label("")
        container.append(difference)
        selected = [key for key, check in checks if check.get_active()]
        count = len(selected)
        remaining = sum(amounts.get(key, 0) for key in selected) - target
        setting_all = False
        select_all = clear_selection = None

        def update():
            self.reconciliation_difference = remaining
            if self.submit_button:
                self.submit_button.set_sensitive(remaining == 0)

            if select_all is not None:
                select_all.set_sensitive(count < len(checks))
                clear_selection.set_sensitive(count > 0)

            difference.set_text(f"Difference {cents_to_dollars(remaining)}")
            if remaining:
                difference.add_css_class("error")
            else:
                difference.remove_css_class("error")

        def toggled(check, amount):
            nonlocal count, remaining
            direction = 1 if check.get_active() else -1
            count += direction
            remaining += direction * amount
            if not setting_all:
                update()

        def set_all(active):
            nonlocal setting_all
            setting_all = True
            try:
                for _, check in checks:
                    if check.get_active() != active:
                        check.set_active(active)
            finally:
                setting_all = False

            update()

        if checks:
            controls = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            select_all = button("Select All", lambda: set_all(True))
            clear_selection = button("Clear Selection", lambda: set_all(False))
            controls.append(select_all)
            controls.append(clear_selection)
            container.insert_child_after(controls, caption)

        for key, check in checks:
            check.connect("toggled", toggled, amounts.get(key, 0))

        update()

    def _suggestion_entry(self, entry, options):
        row = Gtk.Box(spacing=5)
        row.append(entry)
        if options:
            row.append(SuggestionPicker(entry, options, limit=60))

        return row

    def _allocation_editor(self, container, values, options, importing, accounts=()):
        entries = []
        cascading = False
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        container.append(rows)

        def cascade(entry, record):
            nonlocal cascading
            if cascading:
                return

            source = record[0]
            payee = " ".join(source["payee"].casefold().split())
            debit = source["amount"].startswith("-")
            cascading = True
            try:
                for candidate, target, _ in entries[entries.index(record) + 1 :]:
                    if (
                        " ".join(candidate["payee"].casefold().split()) == payee
                        and candidate["amount"].startswith("-") == debit
                    ):
                        target.set_text(entry.get_text())
            finally:
                cascading = False

        def add(item):
            item = dict(item)
            row = Gtk.Box(spacing=5)
            category = Gtk.Entry(text=item.get("category", ""), placeholder_text="Category", hexpand=True)
            key = "labels" if importing else "amount"
            amount = Gtk.Entry(text=item.get(key, ""), placeholder_text=key.title(), hexpand=True)
            record = item, category, amount
            entries.append(record)
            if importing:
                category.connect("changed", cascade, record)
                description = label(f"{item['date']} · {item['payee']} · {item['amount']}")
                description.set_tooltip_text(description.get_text())
                description.set_width_chars(27)
                description.set_max_width_chars(27)
                description.set_ellipsize(3)
                row.append(description)

            category_widget = self._suggestion_entry(category, options)
            if not importing and accounts:
                account_ids = [option["value"] for option in accounts]
                account = Gtk.DropDown.new_from_strings([option["label"] for option in accounts])
                selected = item.get("account", "")
                account.set_selected(account_ids.index(selected) if selected in account_ids else 0)

                def select_account(*_):
                    item["account"] = account_ids[account.get_selected()]
                    category_widget.set_visible(not item["account"])
                    if item["account"]:
                        category.set_text("")

                account.connect("notify::selected", select_account)
                select_account()
                row.append(account)

            row.append(category_widget)
            row.append(amount)
            if not importing:

                def remove():
                    entries.remove(record)
                    rows.remove(row)

                row.append(button("Remove", remove))

            rows.append(row)

        for item in values:
            add(item)

        if not importing:
            container.append(button("Add Allocation", lambda: add({})))

        return lambda: [
            {**item, "category": category.get_text(), "labels" if importing else "amount": amount.get_text()} for item,
            category, amount in entries]

    def _file_picker(self, entry, saving):
        operation = Gtk.FileChooserAction.SAVE if saving else Gtk.FileChooserAction.OPEN
        picker = Gtk.FileChooserNative.new("Save File" if saving else "Open File", self, operation,
            "Save" if saving else "Open", "Cancel")
        existing = entry.get_text()
        if saving and existing:
            picker.set_current_name(existing.rsplit("/", 1)[-1])

        if existing.startswith("/"):
            picker.set_current_folder(Gio.File.new_for_path(existing.rsplit("/", 1)[0] or "/"))

        def chosen(dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                if path := dialog.get_file().get_path():
                    entry.set_text(path)

            dialog.destroy()

        picker.connect("response", chosen)
        picker.show()
