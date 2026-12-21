from ..business_reports import REPORT_TITLES, SHARED_REPORT_MODES


DATABASE_OPTIONAL_ACTIONS = {"files.new", "files.open", "files.startup", "manage.about", "manage.manual"}
MORE_ACTIONS = frozenset({
    "ledger.split", "ledger.attachment", "ledger.flags", "ledger.bulk", "assets.details", "property.acquire",
    "property.bulk", "property.link_activity", "property.link_disposal", "property.related",
})


def command(title, action, *, requires_business=False, **context):
    return {"title": title, "action": action, "context": context,
        "requires_database": action not in DATABASE_OPTIONAL_ACTIONS, "requires_business": requires_business}


def _book_report(mode):
    return command(f"{REPORT_TITLES[mode]}…", "reports.run", mode=mode, requires_business=mode not in SHARED_REPORT_MODES)


def _sections(*groups, more_actions=()):
    """Flatten native menu sections into commands with their presentation metadata."""
    entries = []
    for section, (submenu, *items) in enumerate(groups):
        for item in items:
            item["section"] = section
            if submenu:
                item["submenu"] = submenu
            if item["action"] in more_actions:
                item["more_actions"] = True
            entries.append(item)
    return entries


def menus():
    return {
        "File": _sections(
            (None, command("New Database…", "files.new"), command("Open…", "files.open"),
                command("Startup Database…", "files.startup")),
            (None, command("Save As…", "files.copy", switch=True)),
            (None, command("Import File…", "imports.file"), command("Undo Last Import…", "imports.undo")),
            ("Export", command("Export Current Account to CSV…", "files.export", mode="current"),
                command("Export All Non-Equity Accounts to CSV…", "files.export", mode="all"),
                command("Export Current Account to QFX…", "files.export", mode="qfx")),
            ("Database Maintenance", command("Back Up Database…", "files.copy"), command("Restore Database…", "files.restore"),
                command("Check & Repair Database…", "files.repair")),
            (None, command("Undo Last Ordinary Change", "files.undo")),
        ),
        "Accounts": _sections(
            (None, command("New Account…", "ledger.account"), command("Edit Current Account…", "ledger.account", editing=True),
                command("Transfer Between Accounts…", "ledger.transfer"),
                command("Equity Accounts", "equity.register", requires_business=True)),
            ("Assets", command("Asset Register", "property.register", global_register=True),
                command("Assets in Current Account", "property.account"),
                command("New Asset Account…", "ledger.account", asset_account_only=True),
                command("New Tracked Asset…", "property.acquire")),
            (None, command("Archive Current Account…", "ledger.archive"),
                command("Restore Archived Account…", "ledger.archive", restore=True),
                command("Delete Current Account…", "ledger.delete_account")),
        ),
        "Transactions": _sections(
            (None, command("Focus Transaction Entry Row", "ledger.new_transaction"),
                command("Search All Transactions…", "ledger.search"), command("Edit Transaction…", "ledger.edit_transaction"),
                command("Edit Selected Transactions…", "ledger.bulk"), command("Edit Transaction Split…", "ledger.split")),
            ("Mark Selected Transactions",
                command("Cleared", "ledger.flags", flags={"clearance": "cleared"}),
                command("Not Cleared", "ledger.flags", flags={"clearance": ""}),
                command("Reviewed", "ledger.flags", flags={"reviewed": True}),
                command("Pending", "ledger.flags", flags={"state": "pending"}),
                command("Posted", "ledger.flags", flags={"state": "posted"}),
                command("Tax-related", "ledger.flags", flags={"tax_related": True})),
            ("Attachments", command("Add Attachment…", "ledger.attachment", mode="add"),
                command("Save Attachment As…", "ledger.attachment", mode="save"),
                command("Delete Attachment…", "ledger.attachment", mode="delete")),
            ("Assets", command("Record Asset Activity…", "assets.record"),
                command("Asset Transaction Details…", "assets.details"),
                command("Record as Asset…", "property.acquire", link=True), command("Link Multiple Assets…", "property.bulk"),
                command("Link Activity to Existing Asset…", "property.link_activity"),
                command("Link Disposal Proceeds…", "property.link_disposal"),
                command("View Related Assets", "property.related")),
            (None, command("Reconcile Current Account…", "ledger.reconcile"),
                command("Undo Last Reconciliation…", "ledger.undo_reconciliation")),
            ("Invoices and Bills",
                command("New Invoice…", "documents.new", kind="invoice", requires_business=True),
                command("New Bill…", "documents.new", kind="bill", requires_business=True),
                command("Itemized Invoice…", "billing.new", kind="invoice", requires_business=True),
                command("Itemized Bill…", "billing.new", kind="bill", requires_business=True),
                command("Document Drafts…", "billing.drafts", requires_business=True),
                command("Payments and Advances…", "settlements.list", requires_business=True),
                command("Invoices and Receivables…", "documents.list", kind="invoice", requires_business=True),
                command("Bills and Payables…", "documents.list", kind="bill", requires_business=True)),
            (None, command("Record Owner-Paid Expense…", "manage.owner_expense", requires_business=True),
                command("Post Prepaid Expenses…", "manage.post_prepaid_expenses", requires_business=True),
                command("Record Owner Contribution…", "assets.owner_contribution", requires_business=True),
                command("Assign Equity Account…", "equity.assign", requires_business=True),
                command("Journal Adjustment…", "adjustments.post", requires_business=True),
                command("Reverse Journal Adjustment…", "adjustments.reverse", requires_business=True)),
            (None, command("Delete Selected Transactions…", "ledger.delete_transactions"),
                command("Void Selected…", "ledger.flags", flags={"state": "voided"})),
            more_actions=MORE_ACTIONS,
        ),
        "Reports": _sections(
            (None, command("Business Profit & Loss…", "reports.run", mode="profit", requires_business=True),
                command("Cash-Basis Profit & Loss…", "reports.run", mode="cash_profit", requires_business=True),
                _book_report("profit_trend"), _book_report("financial_position"), _book_report("business_cash"),
                command("Owner Equity…", "reports.run", mode="owner_equity", requires_business=True)),
            (None, _book_report("journal"), _book_report("trial_balance"), _book_report("general_ledger"),
                command("Month-End Review…", "reports.run", mode="month_end", requires_business=True),
                _book_report("tax_review"), command("Accountant Package…", "handoff.accountant_package", requires_business=True)),
            ("Asset Reports", command("Asset Register Report…", "property.report", mode="register"),
                command("Fixed Asset Rollforward…", "property.report", mode="rollforward"),
                command("Tax Asset Schedule…", "property.report", mode="tax", requires_business=True),
                command("Asset Rollforward by Account…", "handoff.asset_rollforward", requires_business=True)),
            (None, _book_report("marketplace_settlement"),
                command("Compare Marketplace Statement…", "handoff.marketplace_comparison", requires_business=True)),
            (None, command("Current Account Balance History", "reports.run", mode="balance"),
                command("Net Worth History", "reports.run", mode="balance", all=True),
                command("Monthly Income and Spending (Register Activity)…", "reports.run", mode="cash"),
                command("Category Spending Trends…", "reports.run", mode="trend"),
                command("Budget vs. Actual…", "reports.run", mode="budget")),
            ("Income and Spending Breakdown", *(
                command(f"{title} — {scope}", "reports.run", mode="breakdown", dimension=dimension, income=income,
                    all=all_accounts)
                for title, dimension, income in (("Spending by Category", "category", False),
                    ("Spending by Label", "label", False), ("Spending by Payee", "payee", False),
                    ("Income by Payee", "payee", True))
                for scope, all_accounts in (("Current Account", False), ("All Accounts", True))
            )),
            (None, command("Custom Report…", "reports.run", mode="custom")),
        ),
        "Manage": _sections(
            (None, command("Business Setup…", "manage.business"),
                command("Business Category Roles…", "manage.roles", requires_business=True),
                command("Add Marketplace Clearing Account…", "manage.marketplace", requires_business=True),
                command("Customers…", "parties.list", kind="customer", requires_business=True),
                command("Vendors…", "parties.list", kind="vendor", requires_business=True),
                command("Sales Tax Tables…", "billing.taxes", requires_business=True)),
            ("Categories & Labels", command("Manage Categories & Labels…", "manage.classifications"),
                command("New Category…", "manage.new_classification", kind="category"),
                command("New Label…", "manage.new_classification", kind="label")),
            ("Payees", command("Manage Payees…", "manage.payees"),
                command("Forget a Payee Match Decision…", "manage.forget_payee")),
            (None, command("Monthly Budget…", "manage.monthly_budget")),
            (None, command("Accounting Periods…", "controls.periods", requires_business=True),
                command("Change History…", "controls.history", requires_business=True)),
            (None, command("Add Transaction Rule…", "manage.rule"), command("Delete Transaction Rule…", "manage.rule", remove=True)),
            (None, command("Review Possible Duplicates…", "manage.duplicates"),
                command("Verify Transfer Links…", "manage.verify_transfers")),
            (None, command("Clear Generated Local Data…", "manage.local_data"), command("Log Retention…", "manage.log_retention")),
        ),
        "Help": _sections(
            (None, command("About ASterling Finance", "manage.about")),
            (None, command("Usage Manual", "manage.manual")),
        ),
    }
