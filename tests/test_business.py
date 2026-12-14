from __future__ import annotations

from contextlib import closing
from datetime import date

from asterling_finance import business_reports
from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import ImportDocument, ImportedTransaction
from tests.unittest_support import fixture, make_load_tests, raises


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "business.db")) as database:
        yield FinanceService(database)


def test_business_settings_and_roles_are_local_and_preserve_existing_categories(finance, tmp_path):
    business = finance.business
    finance.add_category("App Sales")
    finance.add_label("Professional Fees")
    business.configure("Pretty Good Code LLC", default_report=False)
    categories = {name: (category_id, role) for category_id, name, role in business.category_roles()}
    assert categories["App Sales"][1] is None
    assert categories["Owner Contributions"][1] == "owner_equity"
    assert "Professional Fees" not in categories
    business.set_category_roles({categories["App Sales"][0]: "income"})
    finance.rename_classification("Category", "App Sales", "Marketplace Sales")
    with raises(ValueError, match="same business reporting role"):
        finance.merge_classifications("Category", "Marketplace Sales", "Owner Contributions")

    business.configure("Pretty Good Code LLC", seed_categories=False)
    with closing(Database(finance.db.path)) as reopened:
        persisted = FinanceService(reopened).business
        assert persisted.name() == "Pretty Good Code LLC"
        assert persisted.default_report_enabled()
        assert ("Marketplace Sales", "income") in [(name, role) for _, name, role in persisted.category_roles()]

    with closing(Database(tmp_path / "personal.db")) as personal:
        assert not FinanceService(personal).business.default_report_enabled()


def test_personal_books_cannot_create_special_business_accounts(finance):
    finance.add_category("Fees")
    category, _, _ = next(item for item in finance.business.category_roles() if item[1] == "Fees")
    with raises(ValueError, match="Configure a business"):
        finance.business.add_marketplace_account("Store")

    with raises(ValueError, match="Configure a business"):
        finance.business.record_owner_paid_expense(date(2026, 1, 1), "Vendor", 100, category)

    assert not finance.list_accounts()


def test_equity_assignments_survive_category_setup_and_cannot_be_replaced_by_duplicate_splits(finance):
    business = finance.business
    business.configure("Studio")
    bank = finance.add_account("Bank", "Checking")
    capital = business.save_equity_account("Partner Capital")
    day = date(2026, 2, 10)
    assigned = business.record_cash_equity(bank, capital, day, 1_000, "Funding")
    category = next(key for key, name, _ in business.category_roles() if name == "Owner Contributions")
    with raises(ValueError, match="transactions assigned to an equity account"):
        business.set_category_roles({category: "income"})

    duplicate = finance.add_transaction(bank, day, "Imported Deposit", 1_000, "App Sales")
    finance.set_transaction_splits(duplicate, (
        TransactionSplit("App Sales", 900), TransactionSplit("Service Revenue", 100),
    ))
    with raises(ValueError, match="different equity allocations"):
        finance.merge_duplicate(assigned, duplicate)

    assert business.transaction_equity_account(assigned, day) == capital
    assert finance.get_transaction(duplicate).amount == 1_000
    assert business.owner_capital_balance(day) == 1_000

    imported = finance.add_transaction(bank, day, "Imported Deposit", 1_000, "Owner Contributions")
    finance.business.assign_equity_account(imported, 1)
    finance.update_transaction(imported, day, "Imported Deposit", 1_000, "Uncategorized")
    finance.merge_duplicate(imported, assigned)
    assert finance.get_transaction(imported).category == "Owner Contributions"
    assert business.transaction_equity_account(imported, day) == capital
    assert business.owner_capital_balance(day) == 1_000


def test_equity_split_line_overrides_the_transaction_default_and_keeps_other_offsets(finance):
    business = finance.business
    business.configure("Studio")
    bank = finance.add_account("Bank", "Checking", 10_000)
    savings = finance.add_account("Savings", "Savings")
    partner = business.save_equity_account("Partner Capital")
    when = date(2026, 2, 10)
    draw = business.record_cash_equity(bank, partner, when, -6_000, "")
    finance.set_transaction_splits(draw, (
        TransactionSplit("", -2_000, equity_account_id=1),
        TransactionSplit("Owner Draws", -3_000),
        TransactionSplit("Transfer", -1_000, savings),
    ))
    entry, = business.journal.entries(when, when)
    assert [(posting.account.name, posting.amount) for posting in entry.postings] == [
        ("Bank", -6_000), ("Owner Capital", 2_000), ("Partner Capital", 3_000), ("Savings", 1_000),
    ]
    assert finance.get_account(bank).balance == 4_000
    assert finance.get_account(savings).balance == 1_000
    assert business.owner_capital_balance(when) == -5_000
    assert business.equity_account_balances() == [(1, "Owner Capital", -2_000), (partner, "Partner Capital", -3_000)]

    finance.update_transaction_flags([draw], state="voided")
    assert not business.journal.entries(when, when)
    assert business.owner_capital_balance(when) == 0


def test_equity_account_totals_keep_large_signed_balances_and_empty_accounts_exact(finance):
    business = finance.business
    business.configure("Studio")
    bank = finance.add_account("Bank", "Checking")
    savings = finance.add_account("Savings", "Savings")
    partner = business.save_equity_account("Partner Capital")
    empty = business.save_equity_account("Empty Capital")
    day = date(2026, 2, 10)
    maximum = 2**63 - 1
    business.record_cash_equity(bank, 1, day, maximum, "")
    business.record_cash_equity(savings, 1, day, maximum, "")
    business.transfer_equity(partner, 1, day, 1, "")

    assert business.equity_account_balances() == [
        (1, "Owner Capital", 2 * maximum + 1), (partner, "Partner Capital", -1), (empty, "Empty Capital", 0),
    ]


def test_posted_equity_splits_survive_duplicate_review(finance):
    business = finance.business
    business.configure("Studio")
    bank = finance.add_account("Bank", "Checking")
    partner = business.save_equity_account("Partner Capital")
    when = date(2026, 2, 10)
    pending = finance.add_transaction(bank, when, "Funding", 1_000, "Uncategorized")
    finance.update_transaction_flags([pending], state="pending")
    posted = finance.add_transaction(bank, when, "Funding", 1_000, "Uncategorized")
    finance.set_transaction_splits(posted, (
        TransactionSplit("", 600, equity_account_id=partner), TransactionSplit("", 400, equity_account_id=1),
    ))
    with raises(ValueError, match="different equity allocations"):
        finance.merge_duplicate(pending, posted)

    assert business.owner_capital_balance(when) == 1_000
    finance.update_transaction_flags([pending], state="posted")
    finance.merge_duplicate(pending, posted)
    assert [split.equity_account_id for split in finance.transaction_splits(pending)] == [partner, 1]
    assert business.owner_capital_balance(when) == 1_000


def test_equity_split_allocations_can_use_a_fallback_when_category_names_are_taken(finance):
    finance.business.configure("Studio", seed_categories=False)
    bank = finance.add_account("Bank", "Checking")
    contribution = next(key for key, name, _ in finance.business.category_roles() if name == "Owner Contributions")
    finance.business.set_category_roles({contribution: "income"})
    finance.add_label("Owner-Funded Expenses")
    finance.add_label("Cash Owner Contributions")
    deposit = finance.add_transaction(bank, date(2026, 2, 10), "Funding", 1_000, "Uncategorized")
    finance.set_transaction_splits(deposit, (
        TransactionSplit("", 600, equity_account_id=1), TransactionSplit("Other Income", 400),
    ))
    equity, _ = finance.transaction_splits(deposit)
    assert equity.category == "Cash Owner Contributions (2)"
    assert equity.equity_account_id == 1


def test_payout_and_owner_expenses_keep_profit_separate_from_bank_balances(finance, tmp_path):
    business = finance.business
    business.configure("Pretty Good Code LLC")
    checking = finance.add_account("Checking", "Checking")
    card = finance.add_account("Business Card", "Credit Card")
    marketplace = business.add_marketplace_account("App Marketplace")
    start, end = date(2026, 11, 1), date(2026, 11, 30)
    next_month = date(2026, 12, 3)
    finance.add_transaction(checking, start, "Owner", 100_000, "Owner Contributions")
    finance.add_transaction(checking, end, "Owner", -20_000, "Owner Draws")
    finance.add_transaction(card, start, "Host", -2_500, "Hosting and Domains")
    finance.add_transaction(card, end, "Host", 500, "Hosting and Domains")
    finance.create_transfer(checking, card, end, 2_000)
    batch = finance.add_transaction(marketplace, end, "Store", 8_700, "App Sales")
    finance.set_transaction_splits(
        batch,
        (TransactionSplit("App Sales", 10_000), TransactionSplit("Sales Returns", -1_000),
            TransactionSplit("Processing Fees", -300)),
    )
    developer = next(key for key, name, _ in business.category_roles() if name == "Developer Memberships")
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Developer membership")
    funded = business.record_owner_paid_expense(end, "Developer", 9_900, developer, receipt=receipt)
    owed = business.record_owner_paid_expense(end, "Developer", 500, developer, reimburse=True)
    assert finance.list_attachments(funded)[0].file_name == "receipt.txt"
    with raises(ValueError, match="remain allocated"):
        finance.set_transaction_splits(funded, ())

    owner_account = next(account for account in finance.list_accounts() if account.name == "Owner Reimbursements")
    assert owner_account.balance == -500
    assert {entry.id for entry in finance.transactions(owner_account.id)} == {funded, owed}

    finance.create_transfer(marketplace, checking, next_month, 8_700, "Settlement")
    finance.create_transfer(checking, owner_account.id, next_month, 500, "Reimbursement")
    preview = finance.reconciliation_preview(checking, end, 78_000)
    finance.reconcile_account(checking, end, 78_000, (item.id for item in preview.transactions))
    assert finance.get_account(marketplace).balance == finance.get_account(owner_account.id).balance == 0

    november = business.profit_and_loss(start, end)
    assert (november.summary.income, november.summary.spending, november.summary.net) == (9_000, 12_700, -3_700)
    assert ("Operating Expenses", "Hosting and Domains", "-$20.00") in november.summary.rows
    assert ("Returns and Allowances", "Sales Returns", "-$10.00") in november.summary.rows
    assert november.review_count == 0
    assert sum(row[0] == str(funded) and row[7] == "1" for row in november.detail.rows) == 2
    december = business.profit_and_loss(next_month, next_month)
    assert december.summary.net == 0
    assert all(row[6] == "Internal Transfer" for row in december.detail.rows)
    review = business.month_end_review(start, end)
    assert ("Account", "Checking", "", end.isoformat(), "$780.00", "") in review.rows
    assert ("Marketplace Clearing", "App Marketplace", "", "No statement reconciled", "$87.00", "") in review.rows

    equity, detail = business.owner_equity(start, end)
    assert equity.rows == (
        ("Direct Contributions", "$1,000.00"), ("Owner-Funded Expenses", "$99.00"), ("Owner Draws", "-$200.00"),
        ("Net Owner Equity Activity", "$899.00"),
    )
    assert equity.series == (
        ("Direct Contributions", 100_000), ("Owner-Funded Expenses", 9_900), ("Owner Draws", -20_000),
        ("Net Owner Equity Activity", 89_900),
    )
    assert len(detail.rows) == 3
    assert detail.rows[-1][0] == str(funded) and detail.rows[-1][7] == "1"
    assert business.owner_equity(next_month, next_month)[0].transaction_count == 0


def test_owner_equity_reports_posted_equity_allocations_from_all_accounts(finance):
    business = finance.business
    business.configure("Example Business")
    primary = finance.add_account("Checking", "Checking")
    old_account = finance.add_account("Old Account", "Savings")
    finance.add_category("Capital")
    capital = next(identity for identity, name, _ in business.category_roles() if name == "Capital")
    business.set_category_roles({capital: "owner_equity"})
    day = date(2026, 11, 30)

    deposit = finance.add_transaction(primary, day, "Split Deposit", 1_000, "App Sales")
    finance.set_transaction_splits(deposit, (
        TransactionSplit("Capital", 500), TransactionSplit("App Sales", 400),
        TransactionSplit("Transfer", 100, old_account),
    ))
    finance.add_transaction(old_account, day, "Old Account Draw", -200, "Owner Draws")
    finance.add_transaction(primary, date(2026, 11, 29), "Earlier Contribution", 100, "Capital")
    finance.set_account_archived(old_account, True)
    for state in ("pending", "voided"):
        withdrawal = finance.add_transaction(primary, day, state, -300, "Owner Draws")
        finance.update_transaction_flags((withdrawal,), state=state)

    summary, detail = business.owner_equity(day, day)
    assert (summary.transaction_count, summary.net) == (2, 300)
    assert [row[3:7] for row in detail.rows] == [
        ("Split Deposit", "Capital", "Direct Contributions", "$5.00"),
        ("Old Account Draw", "Owner Draws", "Owner Draws", "-$2.00"),
    ]


def test_business_reviews_pending_adjustments_unlinked_transfers_and_tax_items(finance):
    business = finance.business
    business.configure("Pretty Good Code LLC")
    account = finance.add_account("Checking", "Checking")
    day = date(2026, 11, 30)
    pending = finance.add_transaction(account, day, "Customer", 7_000, "App Sales")
    finance.update_transaction_flags((pending,), state="pending")
    voided = finance.add_transaction(account, day, "Customer", 8_000, "App Sales")
    finance.update_transaction_flags((voided,), state="voided")
    finance.add_transaction(account, day, "Adjustment", 1_200, "Balance Adjustment")
    finance.add_transaction(account, day, "Equipment", -2_000, "Equipment Purchases")
    finance.add_transaction(account, day, "Vendor", -500, "Miscellaneous")
    finance.commit_import(
        account,
        ImportDocument(source_name="statement.qfx", source_format="QFX", source_hash="business-test",
            institution="Bank", account_key="checking", account_mask=None, account_type="CHECKING", currency="USD",
            transactions=(ImportedTransaction("transfer", day, "Unknown Transfer", -100, category_hint="Transfer"),)),
    )
    report = business.profit_and_loss(day, day)
    assert report.summary.net == 0 and report.review_count == 5
    assert ("Tax Review", "Equipment Purchases", "-$20.00") in report.summary.rows
    assert {row[6] for row in report.detail.rows} == {"Pending", "System adjustment", "Tax review",
        "Unassigned category role", "Unlinked transfer"}
    assert business.month_end_review(day, day).transaction_count == 5
    following_day = date(2026, 12, 1)
    assert business.profit_and_loss(following_day, following_day).review_count == 0
    assert business.month_end_review(following_day, following_day).transaction_count == 5


def test_clearing_settlements_do_not_consume_equal_and_opposite_expenses(finance):
    business = finance.business
    business.configure("Company LLC")
    checking = finance.add_account("Checking", "Checking")
    marketplace = business.add_marketplace_account("App Marketplace")
    day = date(2026, 11, 30)
    fee = finance.add_transaction(marketplace, day, "Platform", -500, "Processing Fees")
    deposit = finance.add_transaction(checking, day, "Platform", 500, "App Sales")
    finance.convert_transaction_to_transfer(deposit, marketplace, day, 500)
    assert finance.get_account(marketplace).balance == -1_000
    expense = next(entry for entry in finance.transactions(marketplace) if entry.id == fee)
    assert expense.category == "Processing Fees" and expense.transfer_group is None

    imported_fee = finance.add_transaction(marketplace, day, "Platform", -700, "Processing Fees")
    finance.commit_import(
        checking,
        ImportDocument(source_name="statement.qfx", source_format="QFX", source_hash="settlement-test",
            institution="Bank", account_key="checking", account_mask=None, account_type="CHECKING", currency="USD",
            transactions=(ImportedTransaction("settlement", day, "App Marketplace", 700, category_hint="Transfer"),)),
    )
    assert finance.get_account(marketplace).balance == -2_400
    assert any(entry.id == imported_fee and entry.transfer_group is None for entry in finance.transactions(marketplace))
    assert business.profit_and_loss(day, day).summary.spending == 1_200


def test_transfer_matching_preserves_business_categories_in_ordinary_accounts(finance):
    business = finance.business
    business.configure("Company LLC")
    checking = finance.add_account("Checking", "Checking")
    savings = finance.add_account("Savings", "Savings")
    day = date(2026, 11, 30)
    fees = finance.add_transaction(savings, day, "Platform", -500, "Processing Fees")
    deposit = finance.add_transaction(checking, day, "Bank movement", 500, "Uncategorized")
    group = finance.convert_transaction_to_transfer(deposit, savings, day, 500)
    assert {entry.id: entry.transfer_group for entry in finance.transactions(savings)}[fees] is None
    assert sum(entry.transfer_group == group for entry in finance.transactions(savings)) == 1

    revenue = finance.add_transaction(savings, day, "Customer", 700, "App Sales")
    result = finance.commit_import(
        checking,
        ImportDocument(source_name="checking.qfx", source_format="QFX", source_hash="business-transfer-test",
            institution="Bank", account_key="checking", account_mask=None, account_type="CHECKING", currency="USD",
            transactions=(ImportedTransaction("transfer", day, "Online transfer", -700, category_hint="Transfer"),)),
    )
    (unmatched,) = finance.unlinked_imported_transfers(result.batch_id)
    assert finance.link_imported_transfer(unmatched.id, savings)
    entries = {entry.id: entry for entry in finance.transactions(savings)}
    assert entries[revenue].category == "App Sales"
    assert entries[revenue].transfer_group is None
    assert finance.get_account(savings).balance == 400
    assert business.profit_and_loss(day, day).summary.net == 200


def test_owner_funding_cannot_be_reclassified_as_revenue(finance):
    business = finance.business
    business.configure("Company LLC")
    categories = {name: key for key, name, _ in business.category_roles()}
    day = date(2026, 11, 30)
    expense = business.record_owner_paid_expense(day, "Vendor", 900, categories["Professional Fees"])
    business.record_owner_paid_expense(day, "Vendor", 1_100, categories["Professional Fees"])
    originals = finance.transaction_splits(expense)
    assert not finance.duplicate_candidates()
    with raises(ValueError, match="require owner equity"):
        finance.set_transaction_splits(expense,
            (TransactionSplit("Professional Fees", -900), TransactionSplit("App Sales", 900)))

    with raises(ValueError, match="require owner equity"):
        business.set_category_roles(
            {categories["Owner Contributions"]: "income", categories["App Sales"]: "non_operating"}
        )

    assert finance.transaction_splits(expense) == originals
    assert (categories["App Sales"], "App Sales", "income") in business.category_roles()
    assert business.profit_and_loss(day, day).summary.net == -2_000
    with finance.db.connection:
        finance.db.connection.execute("UPDATE categories SET business_role = 'income' WHERE id = ?",
            (categories["Owner Contributions"],))

    report = business.profit_and_loss(day, day)
    assert report.summary.net == -2_000
    assert report.review_count == 2


def test_month_end_detects_edited_reconciliation_and_rejects_pending_entries(finance):
    checking = finance.add_account("Checking", "Checking", 1_000)
    day = date(2026, 11, 30)
    posted = finance.add_transaction(checking, day, "Deposit", 700, "Income")
    pending = finance.add_transaction(checking, day, "Pending", 100, "Income")
    finance.update_transaction_flags((pending,), state="pending")
    with raises(ValueError, match="unavailable transaction"):
        finance.reconcile_account(checking, day, 1_100, (pending,))

    finance.reconcile_account(checking, day, 1_700, (posted,))
    with finance.db.connection:
        # A database written by an older version can already contain this mismatch.
        finance.db.connection.execute("UPDATE transactions SET amount = 600 WHERE id = ?", (posted,))

    following_day = date(2026, 12, 1)
    assert ("Reconciliation mismatch", "Checking", day.isoformat(), "Reconciled entries differ from the statement",
        "-$1.00", "") in finance.business.month_end_review(following_day, following_day).rows


def test_monthly_profit_reuses_business_roles_and_aligns_comparison_months(finance):
    ledger = finance.business
    ledger.configure("Studio")
    account = finance.add_account("Checking", "Checking")
    start, end = date(2024, 2, 1), date(2024, 3, 31)
    finance.add_transaction(account, date(2024, 2, 29), "Customer", 10_000, "App Sales")
    finance.add_transaction(account, end, "Customer Refund", -1_400, "Sales Returns")
    finance.add_transaction(account, end, "Hosting", -1_600, "Hosting and Domains")
    finance.add_transaction(account, end, "Owner", 5_000, "Owner Contributions")
    pending = finance.add_transaction(account, end, "Pending Customer", 9_000, "App Sales")
    finance.update_transaction_flags((pending,), state="pending")
    finance.add_transaction(account, date(2023, 2, 28), "Customer", 7_000, "App Sales")
    finance.add_transaction(account, date(2024, 1, 31), "January Customer", 2_000, "App Sales")

    result, datasets, comparison = business_reports.profit_trend(ledger, start, end, "year")
    assert result.net == ledger.profit_and_loss(start, end).summary.net == 7_000
    assert result.rows == (
        ("2024-02", "$100.00", "$0.00", "$100.00", "2023-02", "$70.00", "$0.00", "$70.00"),
        ("2024-03", "-$14.00", "$16.00", "-$30.00", "2023-03", "$0.00", "$0.00", "$0.00"),
    )
    assert datasets["Comparison Net Profit / Loss"] == [("2024-02", 7_000), ("2024-03", 0)]
    assert comparison == (date(2023, 2, 1), date(2023, 3, 31))
    previous, _, _ = business_reports.profit_trend(ledger, start, end, "previous")
    assert previous.rows[-1][4:] == ("2024-01", "$20.00", "$0.00", "$20.00")

    finance.add_transaction(account, date(2024, 1, 29), "Earlier January Sale", 5_000, "App Sales")
    leap_day = date(2024, 2, 29)
    previous, _, period = business_reports.profit_trend(ledger, leap_day, leap_day, "previous")
    assert period == (date(2024, 1, 31), date(2024, 1, 31))
    assert previous.rows[0][4:] == ("2024-01", "$20.00", "$0.00", "$20.00")


def test_monthly_comparison_shows_other_profit_separately_in_both_periods(finance):
    ledger = finance.business
    ledger.configure("Studio")
    bank = finance.add_account("Cash", "Cash")
    earlier, later = date(2026, 1, 1), date(2026, 2, 1)
    finance.add_transaction(bank, earlier, "Bank", 125, "Interest")
    finance.add_transaction(bank, later, "Client", 5000, "App Sales")
    item = finance.add_account("Laptop", "Tangible Asset", 1200)
    finance.assets.record(item, later, "write_off", 1200)
    interest = next(key for key, name, _ in ledger.category_roles() if name == "Interest")
    ledger.set_category_roles({interest: "other_income"})
    result, series, _ = business_reports.profit_trend(ledger, later, later, "previous")
    assert result.headers[-2:] == ("Non-Operating Income / Loss", "Comparison Non-Operating Income / Loss")
    assert result.rows[0][-2:] == ("-$12.00", "$1.25")
    assert result.net == ledger.profit_and_loss(later, later).summary.net == 3800
    assert series["Comparison Net Profit / Loss"] == [("2026-02", 125)]


def test_cash_flow_position_and_marketplace_reconcile_posted_ledger_balances(finance):
    ledger = finance.business
    ledger.configure("Studio")
    checking = finance.add_account("Checking", "Checking", 10_000)
    savings = finance.add_account("Savings", "Savings", 2_000)
    card = finance.add_account("Business Card", "Credit Card")
    loan = finance.add_account("Loan", "Loan", 10_000)
    market = ledger.add_marketplace_account("App Store")
    start, end = date(2026, 1, 1), date(2026, 1, 31)

    finance.add_transaction(market, date(2025, 12, 31), "Earlier Sale", 1_000, "App Sales")
    finance.add_transaction(checking, start, "Customer", 40_000, "App Sales")
    finance.add_transaction(checking, start, "Equipment", -5_000, "Equipment Purchases")
    finance.add_transaction(checking, start, "Owner", 10_000, "Owner Contributions")
    finance.create_transfer(checking, savings, start, 1_000)
    sale = finance.add_transaction(market, start, "Marketplace Batch", 7_500, "App Sales")
    finance.set_transaction_splits(sale, (TransactionSplit("App Sales", 10_000),
        TransactionSplit("Sales Returns", -2_000), TransactionSplit("Processing Fees", -500)))
    finance.create_transfer(market, checking, end, 4_000)
    finance.add_transaction(card, end, "Vendor", -7_000, "Hosting and Domains")
    finance.create_transfer(checking, card, end, 2_000)
    expense_category = next(key for key, name, _ in ledger.category_roles() if name == "Professional Fees")
    ledger.record_owner_paid_expense(end, "Vendor", 1_500, expense_category, reimburse=True)
    owner = next(account.id for account in finance.list_accounts() if account.name == "Owner Reimbursements")
    finance.create_transfer(checking, owner, end, 500)
    payment = finance.add_transaction(checking, end, "Lender", -3_500, "Professional Fees")
    finance.set_transaction_splits(payment, (TransactionSplit("Transfer", -3_000, loan),
        TransactionSplit("Professional Fees", -500)))
    pending = finance.add_transaction(checking, end, "Pending", 8_000, "App Sales")
    finance.update_transaction_flags((pending,), state="pending")
    finance.set_account_archived(savings, True)

    cash = business_reports.business_cash_flow(ledger, start, end)
    assert dict(cash.series) == {
        "Opening Cash": 12_000, "Operating Cash Activity": 39_500, "Marketplace Settlements": 4_000,
        "Card & Owner Reimbursement Payments": -2_500, "Equipment Purchases": -5_000, "Debt Financing": -3_000,
        "Owner Financing": 10_000, "Cash Transfers in Transit": 0, "Other Cash Activity": 0, "Closing Cash": 55_000,
    }
    settlement = business_reports.marketplace_settlement(ledger, start, end, market)
    assert settlement.rows == (("App Store", "$10.00", "$100.00", "-$20.00", "-$5.00", "-$40.00", "$0.00",
        "$45.00", "$0.00"),)
    position = business_reports.financial_position(ledger, end)
    assert position.net == 46_500
    assert ("Liabilities", "Due to Owner", "Owner Reimbursements", "-$10.00") in position.rows
    assert ("Assets", "Cash & Bank Accounts", "Savings", "$30.00") in position.rows

    other_market = ledger.add_marketplace_account("Other Store")
    finance.add_transaction(other_market, end, "Other Sale", 2_000, "App Sales")
    assert business_reports.marketplace_settlement(ledger, start, end, market) == settlement
    combined = business_reports.marketplace_settlement(ledger, start, end, None)
    assert [row[0] for row in combined.rows] == ["App Store", "Other Store"]
    assert dict(combined.series)["Remaining Balance"] == 6_500


def test_tax_review_shows_category_totals_flags_and_receipt_status(finance, tmp_path):
    ledger = finance.business
    ledger.configure("Studio")
    account = finance.add_account("Checking", "Checking")
    day = date(2026, 12, 1)
    vendor = finance.add_transaction(account, day, "Hosting", -2_500, "Hosting and Domains")
    equipment = finance.add_transaction(account, day, "Equipment Vendor", -10_000, "Equipment Purchases")
    finance.add_transaction(account, day, "Owner", 4_000, "Owner Contributions")
    finance.update_transaction_flags((vendor,), tax_related=True)
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Equipment receipt", encoding="utf-8")
    finance.add_attachment(equipment, receipt)
    savings = finance.add_account("Savings", "Savings")
    transfer = finance.create_transfer(account, savings, day, 300)
    finance.update_transaction_flags((finance.transfer_entry_id(transfer, account),), tax_related=True)

    summary, detail = business_reports.tax_review(ledger, day, day)
    assert summary.rows == (
        ("Equipment Purchases", "Tax Review", "-$100.00", "1", "0"),
        ("Hosting and Domains", "Operating Expense", "-$25.00", "1", "1"),
        ("Flagged Transfers", "Transfer", "", "1", "0"),
    )
    assert [row[6:8] for row in detail.rows] == [
        ("0", "Tax-related flag, No receipt"), ("1", "Tax review"), ("0", "Tax-related flag"),
    ]


def test_cash_flow_keeps_ambiguous_transfer_legs_in_other_cash_activity(finance):
    ledger = finance.business
    ledger.configure("Studio")
    checking = finance.add_account("Checking", "Checking")
    savings = finance.add_account("Savings", "Savings")
    day = date(2026, 2, 1)
    group = finance.create_transfer(checking, savings, day, 100)
    third_leg = finance.add_transaction(checking, day, "Legacy entry", 500, "App Sales")
    with finance.db.connection:
        finance.db.connection.execute("UPDATE transactions SET transfer_group = ? WHERE id = ?", (group, third_leg))

    result = business_reports.business_cash_flow(ledger, day, day)
    totals = dict(result.series)
    assert totals["Operating Cash Activity"] == 0
    assert totals["Other Cash Activity"] == totals["Closing Cash"] == 500
    assert "Unexplained Balance Difference" not in totals


def test_cash_flow_shows_linked_cash_transfer_straddling_period(finance):
    ledger = finance.business
    ledger.configure("Studio")
    checking = finance.add_account("Checking", "Checking")
    savings = finance.add_account("Savings", "Savings")
    outgoing, incoming = date(2026, 1, 31), date(2026, 2, 1)
    group = finance.create_transfer(checking, savings, outgoing, 100)
    with finance.db.connection:
        finance.db.connection.execute(
            "UPDATE transactions SET transaction_date = ? WHERE transfer_group = ? AND account_id = ?",
            (incoming.isoformat(), group, savings))

    for start, end, expected in ((outgoing, outgoing, -100), (incoming, incoming, 100), (outgoing, incoming, 0)):
        result = business_reports.business_cash_flow(ledger, start, end)
        assert dict(result.series)["Cash Transfers in Transit"] == expected


load_tests = make_load_tests(globals())
