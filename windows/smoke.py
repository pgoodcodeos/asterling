"""Exercise the Windows release in a fresh book without using desktop preferences."""

import ctypes
import os
import sqlite3
import sys
import time
import traceback
from contextlib import closing
from pathlib import Path

ACCOUNT = "Smoke Checking"
PAYEE = "Smoke Customer"
DATE = "2026-01-15"


def _require(condition, message):
    if not condition:
        raise RuntimeError(message)


def _exercise(path, log):
    import wx

    from app import TITLE, MainFrame

    def record_error(context, exc):
        print(context, file=log)
        traceback.print_exception(type(exc), exc, exc.__traceback__, file=log)
        failures.append(context)

    def check_errors():
        _require(not failures, "\n".join(failures))

    def wait():
        while True:
            wx.Yield()
            check_errors()
            if not frame.busy:
                return

            _require(time.monotonic() < deadline, "Timed out waiting for the Windows desktop.")
            time.sleep(0.01)

    def request(action, values=None, context=None):
        frame.request(action, values=values, context=context)
        wait()

    failures = []
    deadline = time.monotonic() + 40
    ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
    wx_log = wx.LogNull()
    previous_hook = sys.excepthook
    sys.excepthook = lambda _type, exc, _trace: record_error("Unexpected GUI error", exc)
    frame = None
    try:
        app = wx.App(False)
        app.SetAppName(TITLE)
        frame = MainFrame(on_error=record_error)
        _require(frame.logo.IsOk(), "The bundled application icon could not be loaded.")
        frame.Show()

        print("Creating a fresh book", file=log)
        request("open", {"path": str(path), "create": True})
        _require(frame.ledger.active_path == str(path), "The ledger did not open the smoke-test database.")

        print("Adding an account and transaction", file=log)
        request("ledger.account")
        fields = frame.workflow.fields.controls
        fields["name"].SetValue(ACCOUNT)
        fields["balance"].SetValue("50.00")
        button = frame.workflow.submit_button
        button.Command(wx.CommandEvent(wx.wxEVT_BUTTON, button.GetId()))
        wait()
        _require(frame.account in frame.ledger.accounts, "The new account was not selected.")
        quick = frame.ledger.quick
        for key, value in (("date", DATE), ("payee", PAYEE), ("category", "Income"), ("credit", "25.00")):
            quick.fields[key].SetValue(value)

        quick.submit()
        wait()
        ledger = frame.ledger.table
        _require(len(ledger.ids) == 1 and ledger.GetItemCount() == 2,
            "The ledger did not display the smoke-test transaction and its entry row.")
        first, second = ledger.lines[0]
        _require(first[1] == PAYEE and first[4] == "$25.00" and second[1] == "Income" and second[5] == "$75.00",
            "The ledger did not arrange the transaction across two lines.")

        print("Opening the bundled manual", file=log)
        request("manage.manual")
        manual = frame.workflow.response
        _require(manual.get("kind") == "text" and manual.get("topics"), "The bundled manual has no topics.")

        print("Rendering a balance history chart", file=log)
        os.environ["MPLCONFIGDIR"] = str(frame.session.temporary / "matplotlib")
        request("reports.run", context={"mode": "balance"})
        request("reports.chart")
        chart = frame.workflow.response
        _require(chart.get("kind") == "image" and wx.Image(chart["path"]).IsOk(),
            "Matplotlib did not produce a readable report chart.")

        print("Exporting a PDF report", file=log)
        pdf = frame.session.temporary / "Smoke report.pdf"
        request("reports.export", {"path": str(pdf)})
        with pdf.open("rb") as report:
            _require(report.read(5) == b"%PDF-", "The report export is not a PDF.")
    finally:
        try:
            if frame is not None and not frame.closing:
                frame.workflow.dismiss()
                frame.Close(force=True)
                wx.Yield()
        finally:
            sys.excepthook = previous_hook
            del wx_log

    check_errors()
    _require(frame.session.database is None, "The desktop did not close the smoke-test database.")
    print("Verifying the saved book", file=log)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        saved = connection.execute(
            "SELECT a.name, t.transaction_date, p.name, t.amount FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id JOIN payees p ON p.id = t.payee_id"
        ).fetchall()

    _require(saved == [(ACCOUNT, DATE, PAYEE, 2500)], f"Unexpected saved transactions: {saved!r}")


def main(arguments):
    if len(arguments) != 1 or not arguments[0]:
        return 2

    try:
        supplied = Path(arguments[0]).expanduser()
        path = supplied.parent.resolve() / supplied.name
        with path.with_name(path.name + ".smoke.log").open("x", encoding="utf-8", buffering=1) as log:
            try:
                _require(not (path.exists() or path.is_symlink()), "Choose a new database filename.")
                _exercise(path, log)
            except (Exception, SystemExit):
                traceback.print_exc(file=log)
                return 1

            print("Windows release smoke test passed.", file=log)
    except (OSError, RuntimeError, ValueError):
        return 1

    return 0
