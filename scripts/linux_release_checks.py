"""Check reports and bookkeeping using an installed Linux artifact's Python runtime."""

import argparse
import sys
from collections import defaultdict
from pathlib import Path


class _WorkflowRequests:
    def __init__(self, session):
        self.session = session

    def dispatch(self, action, values=None, context=None):
        return self.session.dispatch({"action": action, "values": values or {}, "context": context or {}})

    def submit(self, form, **changes):
        values = {field["key"]: field["value"] for field in form.get("fields", [])}
        return self.dispatch(form["action"], {**values, **changes, "_confirmed": True}, form["context"])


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
    requests = _WorkflowRequests(session)
    dispatch, submit = requests.dispatch, requests.submit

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


def _check_journal(view, expected: dict[str, int]) -> None:
    from asterling_finance.models import dollars_to_cents

    table = view["table"]
    headers = table["headers"]
    account_column, entry_column, debit_column, credit_column = (
        headers.index(title) for title in ("Account", "Entry ID", "Debit", "Credit"))
    entries, balances = defaultdict(int), defaultdict(int)
    for row in table["rows"]:
        debit, credit = (dollars_to_cents(row[column]) if row[column] else 0
            for column in (debit_column, credit_column))
        if debit < 0 or credit < 0 or bool(debit) == bool(credit):
            raise RuntimeError("Packaged General Journal contains an invalid debit or credit.")

        entries[row[entry_column]] += debit - credit
        balances[row[account_column]] += debit - credit

    if any(entries.values()) or dict(balances) != expected:
        raise RuntimeError("Packaged General Journal postings are unbalanced or disagree with the ledger.")


def check_assets_and_equity(session, work: Path) -> None:
    requests = _WorkflowRequests(session)
    dispatch, submit = requests.dispatch, requests.submit

    dispatch("open", {"path": str(work / "assets-equity.db"), "create": True})
    bank = dispatch("ledger.account", {"name": "Bank", "type": "Checking", "balance": "500"})["account"]
    asset = dispatch("ledger.account", {"name": "Computer", "type": "Tangible Asset", "balance": "0"})["account"]
    purchase = submit(dispatch("assets.record", context={"account": asset}), activity="purchase")
    bought = submit(purchase, date="2026-11-01", amount="125", settlement=str(bank), original_cost="125")
    transaction = bought["ledger"]["ids"][0]
    submit(dispatch("assets.details", context={"transaction": transaction}), fair_market_value="150", tax_basis="0")
    details = dispatch("assets.details", context={"transaction": transaction})
    valuation = {field["key"]: field["value"] for field in details["fields"]}
    if valuation != {"original_cost": "125.00", "tax_basis": "0.00", "fair_market_value": "150.00"}:
        raise RuntimeError("Packaged asset valuation did not preserve its values.")

    journal = submit(dispatch("reports.run", context={"mode": "journal"}),
        start="2026-11-01", end="2026-11-30", opening=True)
    if journal["title"] != "General Journal" or transaction not in journal["table"]["ids"]:
        raise RuntimeError("Packaged personal General Journal is unavailable or missing asset entries.")

    _check_journal(journal, {"Bank": 37500, "Computer": 12500, "Opening Balance Equity": -50000})

    submit(dispatch("manage.business"), name="Studio")
    submit(dispatch("equity.account"), name="Partner Capital")
    partner = next(row["id"] for row in session.service.business.equity_accounts() if row["name"] == "Partner Capital")
    funding = submit(dispatch("equity.cash", context={"equity": partner}),
        date="2026-11-02", account=str(bank), amount="100")
    if funding["followup"]["detail"] != "Posted balance $100.00":
        raise RuntimeError("Packaged cash contribution did not reach the selected equity register.")

    contribution = submit(dispatch("assets.owner_contribution", context={"account": asset}), treatment="asset")
    submit(contribution, date="2026-11-03", amount="25", equity=str(partner))
    deposit = dispatch("ledger.new_transaction", {"date": "2026-11-04", "payee": "Partners",
        "category": "Uncategorized", "credit": "100"}, {"account": bank})["saved_transaction_id"]
    submit(dispatch("ledger.split", context={"transaction": deposit}), lines=[
        {"account": "equity:1", "category": "", "amount": "60"},
        {"account": f"equity:{partner}", "category": "", "amount": "40"},
    ])
    splits = session.service.transaction_splits(deposit)
    if [(line.equity_account_id, line.amount) for line in splits] != [(1, 6000), (partner, 4000)]:
        raise RuntimeError("Packaged equity split destinations are incorrect.")

    register = submit(dispatch("equity.transfer", context={"equity": partner}),
        date="2026-11-05", amount="30", memo="Reclassify")
    if register["detail"] != "Posted balance $135.00":
        raise RuntimeError("Packaged equity reclassification produced an incorrect register balance.")

    identity = register["table"]["ids"][-1]
    entry = dispatch("equity.entry", context={"transaction": identity})
    journal = submit(dispatch("reports.run", context={"mode": "journal"}), start="2026-11-01", end="2026-11-30")
    if identity >= 0 or journal["table"]["ids"].count(identity) != 2 or entry["table"]["rows"] != [
        ["Partner Capital", "$30.00", ""], ["Owner Capital", "", "$30.00"],
    ]:
        raise RuntimeError("Packaged journal could not open a balanced equity reclassification.")

    _check_journal(journal, {"Bank": 7500, "Computer": 15000, "Owner Capital": -9000, "Partner Capital": -13500})

    balances = {account.name: account.balance for account in session.service.list_accounts()}
    if balances != {"Bank": 57500, "Computer": 15000}:
        raise RuntimeError(f"Packaged asset/equity account balances are incorrect: {balances}")

    renamed = submit(dispatch("equity.account", context={"equity": partner, "account": bank}), name="Member Capital")
    if renamed.get("kind") != "dashboard" or renamed.get("followup", {}).get("title") != "Member Capital" or not any(
        "Equity: Member Capital" in detail["split_categories"] for detail in renamed["ledger"]["details"]
    ):
        raise RuntimeError("Packaged equity rename did not refresh ledger split details and the register.")

    snapshot = tuple(session.database.connection.iterdump())
    backup = work / "assets-equity-backup.db"
    dispatch("files.copy", {"path": str(backup)})
    submit(dispatch("equity.transfer", context={"transaction": identity}), amount="35")
    if dispatch("equity.register", context={"equity": partner})["detail"] != "Posted balance $130.00":
        raise RuntimeError("Packaged equity reclassification edit failed.")

    submit(dispatch("equity.delete", context={"transaction": identity}))
    if dispatch("equity.register", context={"equity": partner})["detail"] != "Posted balance $165.00":
        raise RuntimeError("Packaged equity reclassification deletion failed.")

    dispatch("files.restore", {"path": str(backup)})
    if tuple(session.database.connection.iterdump()) != snapshot:
        raise RuntimeError("The restored book differs from the original assets, valuations, or equity entries.")


def check_tracked_assets(session, work: Path) -> None:
    requests = _WorkflowRequests(session)
    dispatch, submit = requests.dispatch, requests.submit

    dispatch("open", {"path": str(work / "tracked-assets.db"), "create": True})
    bank = dispatch("ledger.account", {"name": "Bank", "type": "Checking", "balance": "500"})["account"]
    equipment = dispatch("ledger.account", {"name": "Equipment", "type": "Tangible Asset", "balance": "0"})["account"]
    purchase = dispatch("ledger.new_transaction", {"date": "2025-11-01", "payee": "Camera", "debit": "120"},
        {"account": bank})["saved_transaction_id"]
    register = submit(dispatch("property.acquire", context={"transaction": purchase, "link": True}),
        asset_account=str(equipment))
    if register["title"] != "Equipment · Assets":
        raise RuntimeError("The packaged asset register did not open for the selected account.")

    details = next(button for button in register["buttons"] if button["action"] == "property.advanced")
    asset_id = details["context"]["asset"]

    def asset_summary(table):
        for identity, row in zip(table["ids"], table["rows"]):
            if identity == asset_id:
                return dict(zip(table["headers"], row))

        return {}

    acquisition_row = next((identity for identity in register["table"]["ids"] if identity is not None and identity < 0), None)
    related = dispatch("property.related", context={"transaction": purchase})
    if acquisition_row is None or asset_id not in related["table"]["ids"]:
        raise RuntimeError("The packaged asset register lost its link to the purchase.")
    ledger = dispatch("property.toggle", context={"transaction": acquisition_row})
    purchase_group = session.service.get_transaction(purchase).transfer_group
    equipment_entry = session.service.transfer_entry_id(purchase_group, equipment) if purchase_group else None
    if equipment_entry is None or (ledger.get("account"), ledger.get("reveal")) != (equipment, equipment_entry):
        raise RuntimeError("The packaged asset register did not reveal the equipment entry linked to the purchase.")

    submit(dispatch(details["action"], context=details["context"]), policy="manual")
    activity = submit(dispatch("property.activity", context={"asset": asset_id}), activity="depreciation")
    submit(activity, date="2025-11-02", amount="20")
    if session.service.get_account(equipment).balance != 10000 or session.service.get_account(bank).balance != 38000:
        raise RuntimeError("Packaged asset registration or depreciation changed the wrong ledger balance.")

    report = submit(dispatch("property.report", context={"mode": "rollforward"}), start="2025-11-01", end="2025-11-02")
    if report["table"]["rows"] != [["Camera", "", "Equipment", "$0.00", "$120.00", "$0.00", "-$20.00", "$0.00",
            "$0.00", "$0.00", "$100.00"]]:
        raise RuntimeError("The packaged fixed asset rollforward did not reconcile to the ledger.")

    backup = work / "tracked-assets-backup.db"
    dispatch("files.copy", {"path": str(backup)})
    deposit = dispatch("ledger.new_transaction", {"date": "2025-11-03", "payee": "Camera sale", "credit": "110"},
        {"account": bank})["saved_transaction_id"]
    disposal = submit(dispatch("property.link_disposal", context={"transaction": deposit}))
    summary = asset_summary(submit(disposal)["table"])
    if (summary.get("Status / Memo") != "Disposed · Capitalized" or summary.get("Book Gain / Loss") != "$10.00"
        or session.service.get_account(equipment).balance != 0 or session.service.get_account(bank).balance != 49000):
        raise RuntimeError("The packaged disposal did not reconcile the proceeds, book value and gain.")

    dispatch("files.restore", {"path": str(backup)})
    restored = dispatch("property.related", context={"transaction": purchase})["table"]
    if (acquisition_row not in restored["ids"] or asset_summary(restored).get("Book Value") != "$100.00"
        or session.service.get_account(bank).balance != 38000):
        raise RuntimeError("The packaged restore did not recover the asset history and ledger links.")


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
        check_assets_and_equity(session, work)
        check_tracked_assets(session, work)
    finally:
        session.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    verify(args.library, args.work, args.version)
