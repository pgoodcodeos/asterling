"""Native Windows shell for the shared desktop session."""

import sys

if __name__ == "__main__" and sys.argv[1:2] == ["--smoke-test"]:
    from smoke import main as smoke_main

    raise SystemExit(smoke_main(sys.argv[2:]))

import ctypes
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import wx
import wx.adv

from asterling_finance import __version__
from asterling_finance.desktop.menu import menus
from asterling_finance.desktop.session import Session
from asterling_finance.error_reporting import configure_logging, install_exception_hook, report_exception
from asterling_finance.transaction_import import TRANSACTION_FILE_SUFFIXES
from ledger import Ledger
from workflow import Workflow

TITLE = "ASterling Finance"
BOOK_ACTIONS = {"open", "files.open", "files.new", "files.restore"}
SHORTCUTS = {"files.new": "Ctrl+N", "files.open": "Ctrl+O", "ledger.search": "Ctrl+F",
    "files.undo": "Ctrl+Alt+Z", "ledger.new_transaction": "Ctrl+Shift+N", "manage.manual": "F1"}


class MainFrame(wx.Frame):
    def __init__(self, *, on_error=None):
        super().__init__(None, title=TITLE)
        self.on_error = on_error
        screen = wx.GetClientDisplayRect()
        minimum = self.FromDIP((900, 600))
        self.SetMinSize((min(screen.width, minimum.width), min(screen.height, minimum.height)))
        width, height = self.FromDIP((1260, 820))
        self.SetSize(min(screen.width, width), min(screen.height, height))
        self.Centre()
        icon = wx.Icon()
        assets_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        self.logo = wx.Image(str(assets_root / "assets" / "asterling.png"))
        icon.CopyFromBitmap(wx.Bitmap(self.logo))
        self.SetIcon(icon)
        self.CreateStatusBar()
        self.account = None
        self.selected = []
        self.query = ""
        self.status = "All"
        self.page_context = {}
        self.refresh_context = None
        self.pending = []
        self.busy = False
        self.closing = False
        self.session = Session(ledger_page_size=250)
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finance")
        self.menu_items = []
        self.menu_mode = None
        self.ledger = Ledger(self)
        self.workflow = Workflow(self)
        self.update_menus()
        self.Bind(wx.EVT_CLOSE, self._close)

    def start(self, paths):
        self.pending = [Path(path).resolve() for path in paths]
        book = next((path for path in self.pending if path.suffix.casefold() not in TRANSACTION_FILE_SUFFIXES), None)
        if book:
            self.pending.remove(book)

        self.request("startup", {"path": str(book)} if book else {})

    def _open_pending(self):
        if (not self.pending or self.busy or self.workflow.IsShown()
                or self.ledger.inline or not self.ledger.active_path):
            return

        path = self.pending.pop(0)
        action = "imports.file" if path.suffix.casefold() in TRANSACTION_FILE_SUFFIXES else "files.open"
        self.request(action, {"path": str(path)})

    def _menu(self, commands, *, popup=False):
        menu = wx.Menu()
        details = self.ledger.selected_details() if popup else None
        previous = None
        submenus = {}
        for command in commands:
            if command.get("requires_business") and not self.ledger.business:
                continue

            section = command.get("section", 0)
            if previous is not None and section != previous:
                menu.AppendSeparator()

            previous = section
            target = menu
            if title := command.get("submenu"):
                if title not in submenus:
                    submenus[title] = wx.Menu()
                    menu.AppendSubMenu(submenus[title], title)

                target = submenus[title]

            label = command["title"].replace("&", "&&")
            if not popup and (shortcut := SHORTCUTS.get(command["action"])):
                label += "\t" + shortcut

            if (not popup and self.ledger.business_default and command["action"] == "reports.run"
                    and command["context"].get("mode") == "profit"):
                label += "\tCtrl+Shift+R"

            item = target.Append(wx.ID_ANY, label)
            target.Bind(wx.EVT_MENU, lambda event, cmd=command: self.invoke(cmd), item)
            if popup:
                item.Enable(self.ledger.action_available(command, details))
            else:
                self.menu_items.append((item, command))

        return menu

    def popup(self, owner, commands, position=wx.DefaultPosition):
        menu = self._menu(commands, popup=True)
        try:
            owner.PopupMenu(menu, position)
        finally:
            menu.Destroy()

    def update_menus(self):
        if not hasattr(self, "ledger"):
            return

        mode = bool(self.ledger.business), self.ledger.business_default
        if self.menu_mode != mode:
            self.menu_mode = mode
            self.menu_items.clear()
            bar = wx.MenuBar()
            for name, commands in menus().items():
                menu = self._menu(commands)
                if name == "File":
                    menu.AppendSeparator()
                    menu.Append(wx.ID_EXIT, "E&xit\tAlt+F4")
                    menu.Bind(wx.EVT_MENU, lambda event: self.Close(), id=wx.ID_EXIT)

                bar.Append(menu, "&" + name)

            previous = self.GetMenuBar()
            self.SetMenuBar(bar)
            if previous:
                previous.Destroy()

        available = not self.busy and not self.ledger.inline
        details = self.ledger.selected_details() if available else None
        for item, command in self.menu_items:
            item.Enable(available and self.ledger.action_available(command, details))

    def invoke(self, command):
        if self.busy or not command.get("enabled", True):
            return

        action = command["action"]
        context = command.get("context", {})
        equity = self.ledger.equity_id
        if action == "ledger.new_transaction":
            self.ledger.focus_quick()
        elif action == "ledger.edit_transaction":
            self.ledger.edit_transaction(context.get("transaction"))
        elif action == "manage.about":
            info = wx.adv.AboutDialogInfo()
            info.SetName(TITLE)
            info.SetVersion(__version__)
            info.SetIcon(self.GetIcon())
            info.SetDescription("Personal finance and small-business bookkeeping")
            wx.adv.AboutBox(info, self)
        elif action == "equity.register" and "equity" not in context and equity is None:
            self.request(action, context={"equity": next(iter(self.ledger.equity_accounts), None)})
        elif (action == "files.export" and context.get("mode") == "current"
                and context.get("account") is None and equity is not None):
            self.request("equity.export", context={"equity": equity})
        else:
            self.request(action, context=context)

    def _context(self, action, context):
        if action in {"open", "startup"}:
            return dict(context)

        requested = {"account": self.account, "selected": list(self.selected), "query": self.query,
            "status": self.status, **context}
        if self.ledger.equity_id is not None:
            if action in {"assets.owner_contribution", "assets.record", "manage.owner_expense"}:
                requested.setdefault("equity", self.ledger.equity_id)

            if (action == "imports.file" or (action == "property.acquire" and not context.get("link"))
                    or (action == "reports.run" and context.get("mode") == "custom")):
                requested["account"] = context.get("account")

        if requested["account"] == self.account:
            if self.ledger.is_archived:
                requested.setdefault("show_archived", self.account)

            if action in {"dashboard", "ledger.edit_transaction", "ledger.payee_match", "ledger.transfer_draft"}:
                requested = {**self.page_context, **requested}

        return requested

    def _set_busy(self, busy, *, filtering=False):
        self.busy = busy
        self.ledger.set_busy(busy, filtering=filtering)
        if self.workflow.IsShown():
            self.workflow.Enable(not busy)

        # Re-enable commands only after the response has updated the selection.
        if busy:
            self.update_menus()

    def request(self, action, values=None, context=None):
        if self.busy or self.closing:
            return

        requested = self._context(action, context or {})
        switching = action in BOOK_ACTIONS or (action == "files.copy" and requested.get("switch"))
        if values and switching and not self._confirm_discard():
            self.pending.clear()
            return

        if values and action in {"ledger.archive", "ledger.delete_account"} and not requested.get("restore"):
            draft = self.ledger.drafts.get(requested["account"])
            if draft and draft.has_unsaved_changes() and not self._confirm_discard(account=True):
                return

        if action == "files.undo" and self.ledger.has_unsaved_changes():
            if wx.MessageBox("Undo may remove accounts with unfinished entries. Continue?", TITLE,
                    wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self) != wx.YES:
                return

        if action != "ledger.draft_classification":
            filtering = action == "ledger" and requested["account"] == self.ledger.displayed_account
            self._set_busy(True, filtering=filtering)

        request = {"action": action, "values": values or {}, "context": requested}
        future = self.worker.submit(self.session.dispatch, request)
        future.add_done_callback(lambda result: wx.CallAfter(self._complete, request, result))

    def _complete(self, request, future):
        if self.closing:
            return

        action = request["action"]
        context = request["context"]
        lookup = action == "ledger.draft_classification"
        if not lookup:
            self._set_busy(False)

        try:
            response = future.result()
            if lookup:
                if not self.busy and context["account"] == self.account:
                    self.ledger.classify(response, request["values"], context)

                return

            self._receive(response, action, context)
            self._open_pending()
        except Exception as exc:
            if self.on_error:
                self.on_error(f"Desktop action {action} failed", exc)
                return

            report_exception("Desktop action failed", exc)
            if lookup:
                return

            if action in BOOK_ACTIONS or action in {"startup", "files.copy"}:
                self.pending.clear()

                # A new book may already be open if building its dashboard failed.
                database = self.session.database
                if database and str(database.path) != self.ledger.active_path:
                    self.workflow.dismiss()
                    self.ledger.reset()
                    self.refresh_context = None
                    self.SetTitle(TITLE)

            if action in {"ledger", "equity.register"}:
                self.ledger.sync_sidebar_selection(revert=True)

            if self.workflow.IsShown():
                self.workflow.show_error(str(exc))
            else:
                self.workflow.present({"kind": "notice", "title": TITLE, "detail": str(exc)})
        finally:
            if not lookup and not self.busy:
                self.update_menus()

    def _receive(self, response, action, context):
        kind = response["kind"]
        if kind == "welcome":
            self.ledger.welcome()
        elif kind == "dashboard":
            if action == "ledger" and (context["query"], context["status"]) != (self.query, self.status):
                return

            self.workflow.dismiss()
            self.page_context = {key: response[key] for key in ("ledger_before", "ledger_through") if key in response}
            self.ledger.dashboard(response, action, context)
            if "accounts" in response:
                self.refresh_context = None
                self.SetTitle(f"{Path(response['path']).name} — {TITLE}")

            if followup := response.get("followup"):
                self._present(followup)
            elif "accounts" in response:
                equity = self.ledger.equity_id
                if self.account is None and equity is None:
                    equity = next(iter(self.ledger.equity_accounts), None)

                if equity is not None:
                    self.request("equity.register", context={"equity": equity})
        elif kind == "inline_edit":
            self.workflow.dismiss()
            self.ledger.start_edit(response)
        elif kind == "refresh":
            self.workflow.dismiss()
            if action == "ledger.delete_account":
                self.ledger.drop_draft(context["account"])

            if action == "files.undo":
                self.ledger.clear_save_confirmation()
                self.selected = []

            refresh = {}
            if "saved_transaction_id" in response:
                refresh["saved_transaction_id"] = response["saved_transaction_id"]

            self.request("dashboard", context=refresh)
        else:
            if action == "files.restore" and kind == "notice":
                self.ledger.reset()

            self._present(response)

    def _present(self, response):
        if "equity_register_id" in response:
            self.workflow.dismiss()
            self.ledger.show_equity_register(response)
            return

        if response.get("refresh"):
            if response.get("account") is not None:
                self.refresh_context = {"account": response["account"]}
            elif self.refresh_context is None:
                self.refresh_context = {}

        self.workflow.present(response)

    def cancel_workflow(self):
        if self.busy:
            return

        if cancel := self.workflow.response.get("context", {}).pop("cancel_action", None):
            self.request(cancel)
            return

        self.workflow.dismiss()
        if self.refresh_context is not None:
            context, self.refresh_context = self.refresh_context, None
            if "account" in context:
                self.ledger.clear_filters(request=False)
                self.page_context = {}
                context["select_ledger"] = True

            self.request("dashboard", context=context)
        else:
            self._open_pending()

    def _confirm_discard(self, *, account=False):
        if not self.ledger.has_unsaved_changes():
            return True

        parent = self.workflow if self.workflow.IsShown() else self
        scope = "account" if account else "book"
        with wx.MessageDialog(parent, f"Discard unsaved transaction entries in this {scope}?", TITLE,
                style=wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION) as dialog:
            dialog.SetYesNoLabels("Discard Entries", "Cancel")
            return dialog.ShowModal() == wx.ID_YES

    def _close(self, event):
        if event.CanVeto() and (self.busy or not self._confirm_discard()):
            event.Veto()
            return

        self.closing = True
        try:
            self.worker.submit(self.session.shutdown).result()
        except Exception as exc:
            if self.on_error:
                self.on_error("Could not close database", exc)
            else:
                report_exception("Could not close database", exc)
                wx.MessageBox(str(exc), TITLE, wx.OK | wx.ICON_ERROR, self)
        finally:
            self.worker.shutdown()
            self.Destroy()


def main():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
    configure_logging()
    app = wx.App(False)
    app.SetAppName(TITLE)
    install_exception_hook(lambda exc, log: wx.MessageBox(f"{exc}\n\nDetails in {log}", TITLE, wx.OK | wx.ICON_ERROR))
    frame = MainFrame()
    frame.Show()
    frame.start(sys.argv[1:])
    app.MainLoop()


if __name__ == "__main__":
    main()
