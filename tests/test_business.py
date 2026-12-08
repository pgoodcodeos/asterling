from __future__ import annotations

from contextlib import closing
from datetime import date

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
    assert business.month_end_review(following_day, following_day).transaction_count == 2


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


load_tests = make_load_tests(globals())
