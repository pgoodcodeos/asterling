from ..business_reports import REPORT_TITLES, SHARED_REPORT_MODES


DATABASE_OPTIONAL_ACTIONS = {"files.new", "files.open", "files.startup", "manage.about", "manage.manual"}


def command(title, action, *, requires_business=False, **context):
    return {"title": title, "action": action, "context": context,
        "requires_database": action not in DATABASE_OPTIONAL_ACTIONS, "requires_business": requires_business}


def menus():
    return {
        "File": [command("New Database…", "files.new"), command("Open…", "files.open"),
            command("Startup Database…", "files.startup"), command("Save As…", "files.copy", switch=True),
            command("Back Up Database…", "files.copy"), command("Restore Database…", "files.restore"),
            command("Check & Repair Database…", "files.repair"), command("Import File…", "imports.file"),
            command("Undo Last Import…", "imports.undo"), command("Undo Last Ordinary Change", "files.undo"),
            command("Export Current Account to CSV…", "files.export", mode="current"),
            command("Export All Non-Equity Accounts to CSV…", "files.export", mode="all"),
            command("Export Current Account to QFX…", "files.export", mode="qfx")],
        "Accounts": [command("New Account…", "ledger.account"),
            command("Edit Current Account…", "ledger.account", editing=True),
            command("Archive Current Account…", "ledger.archive"),
            command("Restore Archived Account…", "ledger.archive", restore=True),
            command("Delete Current Account…", "ledger.delete_account"),
            command("Transfer Between Accounts…", "ledger.transfer"),
            command("Equity Accounts…", "equity.register", requires_business=True)],
        "Transactions": [command("New Transaction…", "ledger.new_transaction"),
            command("Journal Adjustment…", "adjustments.post", requires_business=True),
            command("Reverse Journal Adjustment…", "adjustments.reverse", requires_business=True),
            command("New Invoice…", "documents.new", kind="invoice", requires_business=True),
            command("New Bill…", "documents.new", kind="bill", requires_business=True),
            command("Invoices and Receivables…", "documents.list", kind="invoice", requires_business=True),
            command("Bills and Payables…", "documents.list", kind="bill", requires_business=True),
            command("Edit Transaction…", "ledger.edit_transaction"),
            command("Delete Selected Transactions…", "ledger.delete_transactions"),
            command("Search All Transactions…", "ledger.search"),
            command("Reconcile Current Account…", "ledger.reconcile"),
            command("Undo Last Reconciliation…", "ledger.undo_reconciliation"),
            command("Mark Selected Cleared", "ledger.flags", flags={"clearance": "cleared"}),
            command("Mark Selected Not Cleared", "ledger.flags", flags={"clearance": ""}),
            command("Mark Selected Reviewed", "ledger.flags", flags={"reviewed": True}),
            command("Mark Selected Pending", "ledger.flags", flags={"state": "pending"}),
            command("Mark Selected Posted", "ledger.flags", flags={"state": "posted"}),
            command("Void Selected…", "ledger.flags", flags={"state": "voided"}),
            command("Mark Selected Tax-related", "ledger.flags", flags={"tax_related": True}),
            command("Edit Selected Transactions…", "ledger.bulk"), command("Edit Transaction Split…", "ledger.split"),
            command("Record Owner-Paid Expense…", "manage.owner_expense", requires_business=True),
            command("Record Owner Contribution…", "assets.owner_contribution", requires_business=True),
            command("Assign Equity Account…", "equity.assign", requires_business=True),
            command("Record Asset Activity…", "assets.record"),
            command("Asset Transaction Details…", "assets.details"),
            command("Add Attachment…", "ledger.attachment", mode="add"),
            command("Save Attachment As…", "ledger.attachment", mode="save"),
            command("Delete Attachment…", "ledger.attachment", mode="delete")],
        "Reports": [
            command("Accountant Package…", "handoff.accountant_package", requires_business=True),
            command("Asset Rollforward…", "handoff.asset_rollforward", requires_business=True),
            command("Compare Marketplace Statement…", "handoff.marketplace_comparison", requires_business=True),
            command("Business Profit & Loss…", "reports.run", mode="profit", requires_business=True),
            command("Month-End Review…", "reports.run", mode="month_end", requires_business=True),
            command("Owner Equity…", "reports.run", mode="owner_equity", requires_business=True),
            *(command(f"{title}…", "reports.run", mode=mode, requires_business=mode not in SHARED_REPORT_MODES)
                for mode, title in REPORT_TITLES.items()),
            command("Current Account Balance History", "reports.run", mode="balance"),
            command("Net Worth History", "reports.run", mode="balance", all=True),
            *(
                command(f"{title} — {scope}", "reports.run", mode="breakdown", dimension=dimension, income=income,
                    all=all_accounts)
                for title, dimension, income in (("Spending by Category", "category", False),
                    ("Spending by Label", "label", False), ("Spending by Payee", "payee", False),
                    ("Income by Payee", "payee", True))
                for scope, all_accounts in (("Current Account", False), ("All Accounts", True))
            ),
            command("Monthly Income and Spending…", "reports.run", mode="cash"),
            command("Category Spending Trends…", "reports.run", mode="trend"),
            command("Custom Report…", "reports.run", mode="custom"),
        ],
        "Manage": [command("Business Setup…", "manage.business"),
            command("Accounting Periods…", "controls.periods", requires_business=True),
            command("Change History…", "controls.history", requires_business=True),
            command("Business Category Roles…", "manage.roles", requires_business=True),
            command("Add Marketplace Clearing Account…", "manage.marketplace", requires_business=True),
            command("Manage Categories & Labels…", "manage.classifications"),
            command("Manage Payees…", "manage.payees"),
            command("Forget a Payee Match Decision…", "manage.forget_payee"),
            command("New Category…", "manage.new_classification", kind="category"),
            command("New Label…", "manage.new_classification", kind="label"),
            command("Verify Transfer Links…", "manage.verify_transfers"),
            command("Add Transaction Rule…", "manage.rule"),
            command("Delete Transaction Rule…", "manage.rule", remove=True),
            command("Review Possible Duplicates…", "manage.duplicates"),
            command("Clear Generated Local Data…", "manage.local_data"),
            command("Log Retention…", "manage.log_retention")],
        "Help": [command("Usage Manual", "manage.manual"), command("About ASterling", "manage.about")],
    }
