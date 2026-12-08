"""Check reports and bookkeeping using an installed Linux artifact's Python runtime."""

import argparse
import sys
from pathlib import Path


def check_library(library: Path) -> None:
    import asterling_finance

    if not Path(asterling_finance.__file__).resolve().is_relative_to(library.resolve()):
        raise RuntimeError("The smoke check imported application code outside the installed artifact.")


def check_reports(session, work: Path) -> None:
    requests = [
        {"action": "open", "values": {"path": str(work / "reports.db"), "create": True}},
        {"action": "ledger.account", "values": {"name": "Checking", "type": "Checking", "balance": "50"}},
        {"action": "ledger.new_transaction", "context": {"account": 1},
            "values": {"date": "2026-11-20", "payee": "Customer", "category": "Income", "credit": "25.00"}},
        {"action": "ledger.new_transaction", "context": {"account": 1},
            "values": {"date": "2026-11-21", "payee": "Shop", "category": "Supplies", "debit": "5.00"}},
        {"action": "reports.run", "context": {"mode": "cash"}, "values": {"start": "2026-11-01", "end": "2026-11-30"}},
        {"action": "reports.export", "values": {"path": str(work / "report.pdf")}},
        {"action": "reports.chart", "values": {"chart": "bar"}},
    ]
    responses = [session.dispatch(request) for request in requests]
    if [item["kind"] for item in responses] != ["dashboard"] * 4 + ["table", "notice", "image"]:
        raise RuntimeError("The installed report workflow returned unexpected responses.")

    if responses[4]["table"]["rows"] != [["2026-11", "$25.00", "$5.00", "$20.00"]]:
        raise RuntimeError("The installed application reported incorrect cash-flow totals.")

    for path, signature, name in ((work / "report.pdf", b"%PDF-", "PDF export"),
        (Path(responses[-1]["path"]), b"\x89PNG\r\n\x1a\n", "Chart rendering")):
        with path.open("rb") as output:
            if output.read(len(signature)) != signature:
                raise RuntimeError(f"{name} failed.")


def check_workflows(session, work: Path) -> None:
    def dispatch(action, values=None, context=None):
        return session.dispatch({"action": action, "values": values or {}, "context": context or {}})

    def submit(form, **changes):
        values = {field["key"]: field["value"] for field in form.get("fields", [])}
        return dispatch(form["action"], {**values, **changes, "_confirmed": True}, form["context"])

    dispatch("open", {"path": str(work / "workflows.db"), "create": True})
    dispatch("ledger.account", {"name": "Checking", "type": "Checking", "balance": "1000"})
    dispatch("ledger.account", {"name": "Mortgage", "type": "Loan", "balance": "10000"})
    accounts = {account.name: account.id for account in session.service.list_accounts()}
    checking, loan = accounts["Checking"], accounts["Mortgage"]
    statement = work / "statement.csv"
    statement.write_text(
        "Date,Payee,Amount,Category,Transaction ID\n"
        "2026-11-02,Employer,2500.00,Salary,deposit\n"
        "2026-11-03,Lender,-900.00,Housing,mortgage\n",
        encoding="utf-8",
    )
    destination = dispatch("imports.file", {"path": str(statement)}, {"account": checking})
    preview = submit(destination)
    complete = submit(submit(preview, confirm_account=True))
    if complete.get("title") != "Import Complete":
        raise RuntimeError("Packaged statement import failed.")

    duplicate = submit(dispatch("imports.file", {"path": str(statement)}, {"account": checking}))
    if not duplicate["detail"].startswith("0 new · 2 duplicates"):
        raise RuntimeError("Packaged duplicate detection failed.")

    payment = next(item.id for item in session.service.transactions(checking) if item.payee == "Lender")
    split = dispatch("ledger.split", context={"transaction": payment})
    submit(
        split,
        lines=[{"category": "", "account": str(loan), "amount": "-600"},
            {"category": "Mortgage Interest", "account": "", "amount": "-300"}],
    )
    allocations = [
        (line.category, line.amount, line.account_id) for line in session.service.transaction_splits(payment)
    ]
    if allocations != [("Transfer", -60000, loan), ("Mortgage Interest", -30000, None)]:
        raise RuntimeError("Packaged account/category split allocations are incorrect.")

    balances = {account.name: account.balance for account in session.service.list_accounts()}
    if balances != {"Checking": 260000, "Mortgage": -940000}:
        raise RuntimeError(f"Packaged account balances are incorrect: {balances}")

    receipt = work / "receipt.txt"
    receipt.write_text("Synthetic release verification receipt.", encoding="utf-8")
    dispatch("ledger.attachment", {"path": str(receipt)}, {"transaction": payment, "mode": "add"})
    reconciliation = dispatch("ledger.reconcile", {"date": "2026-11-30", "balance": "2600"}, {"account": checking})
    selected = [item["value"] for item in reconciliation["fields"][0]["options"]]
    reconciled = submit(reconciliation, transactions=selected)
    if reconciled.get("title") != "Reconciled":
        raise RuntimeError("Packaged statement reconciliation failed.")

    entries = session.service.transactions(checking)
    if len(entries) != 2 or any(item.clearance != "reconciled" for item in entries):
        raise RuntimeError("Packaged statement reconciliation did not preserve both imported entries.")

    reconciliation_rows = [
        tuple(row)
        for row in session.database.connection.execute(
            "SELECT account_id, statement_date, opening_balance, ending_balance FROM reconciliations"
        )
    ]
    if reconciliation_rows != [(checking, "2026-11-30", 100000, 260000)]:
        raise RuntimeError("Packaged statement reconciliation record is incorrect.")

    snapshot = tuple(session.database.connection.iterdump())
    backup = work / "workflow-backup.db"
    dispatch("files.copy", {"path": str(backup)})
    if not backup.is_file():
        raise RuntimeError("Packaged backup did not create a database.")

    dispatch("ledger.new_transaction", {"date": "2026-12-01", "payee": "Temporary", "category": "Other", "debit": "1"},
        {"account": checking})
    if session.service.get_account(checking).balance != 259900 or len(session.service.transactions(checking)) != 3:
        raise RuntimeError("Packaged temporary edit did not change the book before restore.")

    dispatch("files.restore", {"path": str(backup)})
    if tuple(session.database.connection.iterdump()) != snapshot:
        raise RuntimeError(
            "The restored book differs from the original transactions, splits, reconciliation, or receipts."
        )

    attachments = session.service.list_attachments(payment)
    if len(attachments) != 1:
        raise RuntimeError("Restore did not preserve the receipt.")

    saved_receipt = work / "restored-receipt.txt"
    session.service.save_attachment(attachments[0].id, saved_receipt)
    if saved_receipt.read_bytes() != receipt.read_bytes():
        raise RuntimeError("Restored receipt contents changed.")


def verify(library: Path, work: Path, version: str) -> None:
    sys.path.insert(0, str(library))
    check_library(library)
    from asterling_finance import __version__
    from asterling_finance.desktop.session import Session

    if __version__ != version:
        raise RuntimeError("Installed application version does not match the release artifact.")

    session = Session()
    try:
        check_reports(session, work)
        check_workflows(session, work)
    finally:
        session.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    verify(args.library, args.work, args.version)
