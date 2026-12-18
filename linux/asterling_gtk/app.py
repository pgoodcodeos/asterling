import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from asterling_finance.desktop.session import Session
from asterling_finance.error_reporting import configure_logging, report_exception
from asterling_finance.transaction_import import TRANSACTION_FILE_SUFFIXES

from .ledger import LedgerWindow
from .workflow import WorkflowWindow


class FinanceApplication(Gtk.Application):
    def __init__(self, *, smoke_path=None):
        flags = Gio.ApplicationFlags.HANDLES_OPEN
        if smoke_path:
            flags |= Gio.ApplicationFlags.NON_UNIQUE

        super().__init__(application_id="org.asterling.Finance", flags=flags)
        self.session = Session(ledger_page_size=250)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finance")
        self.window = None
        self.workflow = None
        self.account = None
        self.selected = []
        self.status = "All"
        self.query = ""
        self.pending = []
        self.busy = False
        self.filter_source = 0
        self.filter_pending = False
        self.page_context = {}
        self.workflow_refresh = None
        self.smoke_path = smoke_path
        self.exit_status = 0

    def do_activate(self):
        if self.window:
            self.window.present()
            return

        self.window = LedgerWindow(self)
        self.workflow = WorkflowWindow(self)
        self.window.present()
        self.request("commands")

    def do_open(self, files, *_arguments):
        self.pending.extend(Path(path) for item in files if (path := item.get_path()))
        if self.window is None:
            self.activate()
        else:
            self.window.present()
            self.open_pending()

    def open_pending(self):
        if self.busy or self.window.inline or self.workflow.get_visible():
            return False

        path = self._take_pending_file(database_only=not self.window.active_path)
        if path is None:
            return False

        action = "imports.file" if path.suffix.casefold() in TRANSACTION_FILE_SUFFIXES else "files.open"
        self.request(action, values={"path": str(path)})
        return True

    def _take_pending_file(self, *, database_only):
        for index, path in enumerate(self.pending):
            if not database_only or path.suffix.casefold() not in TRANSACTION_FILE_SUFFIXES:
                return self.pending.pop(index)

        return None

    def do_shutdown(self):
        self.executor.submit(self.session.shutdown).result()
        self.executor.shutdown()
        Gtk.Application.do_shutdown(self)

    def invoke(self, command):
        if not command.get("enabled", True):
            return

        action = command["action"]
        context = command.get("context", {})
        equity = self.window.equity_id
        if action == "ledger.new_transaction":
            self.window.focus_quick()
        elif action == "ledger.edit_transaction":
            self.window.edit_transaction(context.get("transaction"))
        elif action == "equity.register" and "equity" not in context:
            if equity is None and self.window.equity_rows:
                self.request(action, context={"equity": next(iter(self.window.equity_rows))})
        elif (action == "files.export" and context.get("mode") == "current" and context.get("account") is None
            and equity is not None):
            self.request("equity.export", context={"equity": equity})
        elif action == "manage.about":
            self.window.show_about()
        else:
            self.request(action, context=context)

    def filter(self, *, immediate=False):
        raw = self.window.search.get_text().strip()
        prefix, separator, value = raw.partition(":")
        term = value.strip() if separator and prefix.casefold() in {"category", "label", "payee", "memo"} else raw
        query = raw if len(term) >= 3 else ""
        status = self.window.status_text()
        self.window.filter_hint.set_visible(bool(raw and not query))
        if not immediate and (query, status) == (self.query, self.status):
            return

        self.query, self.status = query, status
        self.filter_pending = True
        if self.filter_source:
            GLib.source_remove(self.filter_source)

        self.filter_source = GLib.timeout_add(1 if immediate else 150, self._filter)

    def _filter(self):
        self.filter_source = 0
        self._refresh_filter()
        return GLib.SOURCE_REMOVE

    def _refresh_filter(self):
        if (
            self.filter_pending
            and not self.filter_source
            and not self.busy
            and self.window.equity_id is None
            and not self.window.inline
            and not self.workflow.get_visible()
        ):
            self.filter_pending = False
            self.request("ledger")

    def cancel_filter(self):
        if self.filter_source:
            GLib.source_remove(self.filter_source)
            self.filter_source = 0

        self.filter_pending = False

    def cancel_edit(self):
        if not self.busy:
            self.window.finish_edit()
            if not self.open_pending():
                self._refresh_filter()

    def lookup_classification(self, editor):
        if self.busy or not self.window.active_path or editor is not (self.window.inline or self.window.quick):
            return

        lookup = editor.classification_input()
        if not editor.should_lookup(lookup):
            return

        future = self.executor.submit(self.session.dispatch, {"action": "ledger.draft_classification", "values": lookup}
        )

        def complete(result):
            if editor is (self.window.inline or self.window.quick) and lookup == editor.classification_input():
                try:
                    editor.classify(lookup, result.result())
                except Exception as exc:
                    report_exception("Draft classification lookup failed", exc)

            return GLib.SOURCE_REMOVE

        future.add_done_callback(lambda result: GLib.idle_add(complete, result))

    def request(self, action, values=None, context=None):
        if self.busy:
            return

        context = context or {}
        inline_save = action == "ledger.edit_transaction" and values and context.get("inline")
        if self.window.inline and not inline_save and not self.workflow.get_visible():
            return

        requested = {"account": self.account, "selected": self.selected, "query": self.query, "status": self.status,
            **context}
        equity = self.window.equity_id
        if equity is not None:
            if action in {"assets.owner_contribution", "assets.record", "manage.owner_expense"}:
                requested.setdefault("equity", equity)
            new_asset = action == "property.acquire" and not requested.get("link")
            if action == "imports.file" or new_asset or (action == "reports.run" and requested.get("mode") == "custom"):
                requested["account"] = context.get("account")

        if self.window.is_archived and requested["account"] == self.account:
            requested.setdefault("show_archived", self.account)

        if (
            action in {"dashboard", "ledger.edit_transaction", "ledger.payee_match", "ledger.transfer_draft"}
            and requested["account"] == self.account
        ):
            requested = {**self.page_context, **requested}

        request = {"action": action, "values": values or {}, "context": requested}
        self.busy = True
        workflow_focus = None
        if self.workflow and self.workflow.get_visible():
            # Release text focus before disabling the dialog so GTK stops blinking the caret.
            workflow_focus = self.workflow.get_focus()
            self.workflow.set_focus(None)
            self.workflow.set_sensitive(False)

        self.window.set_busy(True)
        future = self.executor.submit(self.session.dispatch, request)
        future.add_done_callback(lambda result: GLib.idle_add(self._complete, action, requested, result, workflow_focus))

    def _complete(self, action, requested, result, workflow_focus=None):
        self.busy = False
        self.window.set_busy(False)
        self.workflow.set_sensitive(True)
        try:
            response = result.result()
            self._receive(response, action, requested)
        except Exception as exc:
            report_exception("Desktop action failed", exc)
            if action == "equity.register":
                self.window.sync_sidebar_selection()

            if self.smoke_path:
                print(str(exc), file=sys.stderr)
                self.exit_status = 1
                self.quit()
            elif self.workflow.get_visible():
                self.workflow.show_error(str(exc))
                if workflow_focus is not None and workflow_focus.get_root() is self.workflow:
                    workflow_focus.grab_focus()
            else:
                self.workflow.show_workflow({"kind": "notice", "title": "ASterling Finance", "detail": str(exc)})

        self._refresh_filter()
        return GLib.SOURCE_REMOVE

    def _receive(self, response, action, requested):
        kind = response["kind"]
        if kind == "commands":
            self.window.build_menus(response["menus"])
            if self.smoke_path:
                self.request("open", values={"path": str(self.smoke_path), "create": True})
            else:
                path = self._take_pending_file(database_only=True)
                self.request("startup", values={"path": str(path)} if path else {})
        elif kind == "welcome":
            self.open_pending()
        elif kind == "dashboard":
            self._receive_dashboard(response, action, requested)
        elif kind == "inline_edit":
            self.workflow.set_visible(False)
            self.window.start_edit(response)
        elif kind == "refresh":
            if action == "files.undo":
                self.window.clear_save_confirmation()

            if action == "ledger.delete_account":
                self.window.drop_draft(requested["account"])

            self.workflow.set_visible(False)
            context = {"after_undo": action == "files.undo"}
            if "saved_transaction_id" in response:
                context["saved_transaction_id"] = response["saved_transaction_id"]

            self.request("dashboard", context=context)
        else:
            if action == "files.restore" and kind == "notice":
                self.window.clear_equity_register()
                self.window.clear_save_confirmation()
                self.window.clear_drafts()
                self.window.clear_filters(request=False)
                self.account = None
                self.selected = []
                self.page_context = {}

            self._present(response)
            if self.smoke_path and kind == "form":
                values = {item["key"]: item["value"] for item in response["fields"]}
                if action == "ledger.account":
                    values.update(name="Smoke Checking")
                else:
                    values.update(payee="Smoke Deposit", category="Income", date=str(date.today()), credit="1.23")

                GLib.idle_add(self._submit_smoke_form, response, values)

    def _receive_dashboard(self, response, action, requested):
        if action == "ledger":
            requested_view = (requested["account"], requested["query"], requested["status"])
            if requested_view != (self.account, self.query, self.status):
                self.filter(immediate=True)
                return

        self.page_context = {key: response[key] for key in ("ledger_before", "ledger_through") if key in response}
        from_asset_register = action == "property.transactions"
        select_ledger = (
            from_asset_register
            or action == "ledger.account"
            or (action == "ledger.archive" and requested.get("restore"))
            or (action == "dashboard" and requested.get("select_ledger"))
        )
        self.window.update(response, requested, select_ledger=select_ledger, navigate=from_asset_register)
        if "accounts" in response:
            self.workflow_refresh = None

        if self.smoke_path:
            if not response["accounts"]:
                self.request("ledger.account")
            elif not response["ledger"]["rows"]:
                self.request("ledger.new_transaction")
            else:
                self.quit()

            return

        if action != "ledger":
            self.workflow.set_visible(False)

        followup = response.get("followup")
        saved = response.get("saved_transaction_id", requested.get("saved_transaction_id"))
        if saved is not None:
            self.window.confirm_transaction(saved, wait=bool(followup))

        if followup:
            self._present(followup)
            return

        self.window.resume_save_confirmation()
        equity = self.window.equity_id
        if self.account is None and equity is None:
            equity = next(iter(self.window.equity_rows), None)

        if "accounts" in response and equity is not None and not self.workflow.get_visible():
            self.request("equity.register", context={"equity": equity})
            return

        if self.window.has_account_ledger and self.window.displayed_filter != (self.query, self.status):
            self.filter(immediate=True)

        self.open_pending()

    def _present(self, response):
        if "equity_register_id" in response:
            self.workflow.set_visible(False)
            self.window.show_equity_register(response)
            self.open_pending()
        else:
            if response.get("refresh"):
                account = response.get("account")
                if account is not None:
                    self.workflow_refresh = {"account": account}
                elif self.workflow_refresh is None:
                    self.workflow_refresh = {}

            self.workflow.show_workflow(response)

    def _submit_smoke_form(self, response, values):
        self.request(response["action"], {**values, "_confirmed": True}, context=response["context"])
        return GLib.SOURCE_REMOVE

    def dismiss(self):
        self.workflow.set_visible(False)
        self.window.resume_save_confirmation()
        if self.workflow_refresh is not None:
            context = self.workflow_refresh
            self.workflow_refresh = None
            if "account" in context:
                self.window.clear_filters(request=False)
                self.page_context = {}
                context = {**context, "select_ledger": True}

            self.request("dashboard", context=context)
        elif not self.open_pending():
            self._refresh_filter()


def main():
    parser = argparse.ArgumentParser(description="ASterling Finance")
    parser.add_argument("paths", nargs="*", help="SQLite database or transaction file")
    parser.add_argument("--smoke-test", type=Path, metavar="DATABASE", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.smoke_test and (options.smoke_test.exists() or options.smoke_test.is_symlink()):
        parser.error("--smoke-test requires a new database path")

    configure_logging(options.smoke_test.parent / "logs" if options.smoke_test else None)
    app = FinanceApplication(smoke_path=options.smoke_test)
    status = app.run([sys.argv[0], *options.paths])
    return app.exit_status or status


if __name__ == "__main__":
    raise SystemExit(main())
