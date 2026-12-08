from __future__ import annotations

import csv
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date

from asterling_finance.database import Database
from asterling_finance.models import ReportRequest, TransactionSplit, dollars_to_cents, draft_to_transaction
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import ImportDocument, ImportedTransaction
from tests.unittest_support import fixture, make_load_tests, parametrize, raises


@fixture
def service(tmp_path):
    database = Database(tmp_path / "test.db")
    yield FinanceService(database)
    database.close()


def test_accounts_transactions_and_running_balance(service):
    account_id = service.add_account("Checking", "Checking", 10_000)
    service.add_transaction(account_id, date(2026, 1, 3), "Employer", 50_000, "Salary")
    service.add_transaction(account_id, date(2026, 1, 4), "Grocery", -12_345, "Food")

    account = service.get_account(account_id)
    transactions = service.transactions(account_id)

    assert account.balance == 47_655
    assert [transaction.running_balance for transaction in transactions] == [60_000, 47_655]


def test_balance_history_reads_opening_balance_and_activity_in_one_snapshot(service, monkeypatch):
    account = service.add_account("Checking", "Checking", 100)
    day = date(2026, 1, 3)
    transaction = service.add_transaction(account, day, "Employer", 100, "Income")
    original_execute = service.db.connection.execute

    with closing(Database(service.db.path)) as other:
        writer = FinanceService(other)

        def read_then_update(sql, parameters=()):
            cursor = original_execute(sql, parameters)
            if "opening_balance" in sql and "FROM accounts WHERE id IN" in sql:
                with other.connection.atomic():
                    writer.update_account(account, "Checking", "Checking", 200)
                    writer.update_transaction(transaction, day, "Employer", 400, "Income")

            return cursor

        monkeypatch.setattr(service.db.connection, "execute", read_then_update)
        assert service.balance_history([account]) == [(day.isoformat(), 200)]
        assert writer.balance_history([account]) == [(day.isoformat(), 600)]


def test_grouped_reports_keep_exact_totals_beyond_sqlite_integer_range(service):
    maximum = 2**63 - 1
    minimum = -(2**63)
    checking = service.add_account("Checking", "Checking", maximum)
    savings = service.add_account("Savings", "Savings", maximum)
    day = date(2026, 1, 3)
    for account in (checking, savings):
        service.add_transaction(account, day, "Employer", maximum, "Income")
        service.add_transaction(account, day, "Vendor", minimum, "Materials")

    service.add_transaction(checking, day, "Shop", -10, "A supplies")
    service.add_transaction(checking, day, "Shop", -10, "Z supplies")
    accounts = (checking, savings)
    assert service.balance_history(accounts) == [("2026-01-03", 4 * maximum + 2 * minimum - 20)]
    assert service.breakdown(accounts, "category", income=True) == [("Income", 2 * maximum)]
    assert service.breakdown(accounts, "category") == [("Materials", -2 * minimum), ("Z supplies", 10),
        ("A supplies", 10)]
    assert service.monthly_cash_flow(accounts, day, day) == [("2026-01", 2 * maximum, -2 * minimum + 20)]
    assert service.category_trend(accounts, day, day) == [("2026-01", "Materials", -2 * minimum),
        ("2026-01", "Z supplies", 10), ("2026-01", "A supplies", 10)]


def test_payout_split_reconciles_as_one_entry_and_reports_each_category(service):
    account = service.add_account("Business Checking", "Checking")
    payout_date = date(2026, 1, 3)
    payout = service.add_transaction(account, payout_date, "Store", 9700, "Payout")
    splits = (TransactionSplit("Sales", 10000), TransactionSplit("Processing Fees", -300))
    service.set_transaction_splits(payout, splits)

    (ledger,) = service.transactions(account)
    assert (ledger.display_category, ledger.amount, ledger.running_balance) == ("Split", 9700, 9700)
    assert service.get_account(account).balance == 9700
    assert [entry.id for _, entry in service.search_transactions(category="Processing Fees")] == [payout]
    request = ReportRequest(fields=("category", "amount"), account_ids=(account,), group_by="category", metric="net")
    report = service.build_report(request)
    assert (report.transaction_count, report.income, report.spending, report.net) == (1, 10000, 300, 9700)
    assert dict(report.series) == {"Sales": 10000, "Processing Fees": -300}
    assert service.build_report(replace(request, category="Processing Fees")).net == -300
    assert service.build_report(replace(request, fields=("running_balance",))).rows == (("$97.00",), ("$97.00",))
    assert service.monthly_cash_flow([account], payout_date, payout_date) == [("2026-01", 10000, 300)]
    service.reconcile_account(account, payout_date, 9700, [payout])
    assert service.transactions(account)[0].clearance == "reconciled"

    with raises(ValueError, match="add up"):
        service.set_transaction_splits(payout, (splits[0], TransactionSplit("Fees", -200)))

    with raises(ValueError, match="regular category"):
        service.set_transaction_splits(payout, (splits[0], TransactionSplit("Balance Adjustment", -300)))

    with raises(ValueError, match="reserved"):
        service.rename_classification("Category", "Processing Fees", "Balance Adjustment")

    assert service.transaction_splits(payout) == splits
    with raises(ValueError, match="Remove the split"):
        service.update_transaction(payout, payout_date, "Store", 9600, "Payout")

    service.set_transaction_splits(payout, ())
    assert service.transactions(account)[0].display_category == "Payout"


def test_import_account_suggestion_uses_a_unique_statement_identifier(service):
    checking = service.add_account("Checking", "Checking", 0, account_last_four="6789")
    document = ImportDocument(source_name="statement.qfx", source_format="QFX", source_hash="mask",
        institution="Ally Bank", account_key="unknown", account_mask="6789", account_type="CHECKING", currency="USD",
        transactions=(ImportedTransaction("deposit", date(2026, 7, 1), "Deposit", 100),))

    assert service.suggest_import_account(document) == checking

    service.add_account("Other Checking", "Checking", 0, account_last_four="6789")
    assert service.suggest_import_account(document) is None


def test_account_types_are_normalized_and_unsupported_types_are_rejected(service):
    account_id = service.add_account("Wallet", "cash")
    loan_id = service.add_account("Mortgage", "loan", 25_000_000)

    assert service.get_account(account_id).account_type == "Cash"
    loan = service.get_account(loan_id)
    assert loan.account_type == "Loan"
    assert loan.opening_balance == -25_000_000
    assert loan.balance == -25_000_000
    assert loan.is_liability
    with raises(ValueError, match="Account type must be one of"):
        service.add_account("Brokerage", "Investment")


def test_loan_payments_reduce_principal_and_interest_increases_amount_owed(service):
    checking = service.add_account("Checking", "Checking", 200_000)
    loan = service.add_account("Mortgage", "Loan", 10_000_000)
    opening_net_worth = sum(account.balance for account in service.list_accounts())

    service.create_transfer(checking, loan, date(2026, 1, 1), 100_000, "January payment")
    service.add_transaction(loan, date(2026, 1, 31), "Mortgage Lender", -5_000, "Interest")

    assert service.get_account(checking).balance == 100_000
    assert service.get_account(loan).balance == -9_905_000
    assert sum(account.balance for account in service.list_accounts()) == (opening_net_worth - 5_000)
    assert service.breakdown([loan], "category") == [("Interest", 5_000)]


def test_payee_remembers_latest_category(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Corner Store", -500, "Groceries")
    service.add_transaction(account_id, date(2026, 2, 1), "Corner Store", 200, "Refunds")
    assert service.suggested_category("corner store", -100) == "Groceries"
    assert service.suggested_category("corner store", 100) == "Refunds"

    service.add_transaction(account_id, date(2026, 2, 2), "Corner Store", -700, "Household")
    assert service.suggested_category("CORNER STORE", -100) == "Household"
    assert service.suggested_category("CORNER STORE", 100) == "Refunds"


def test_recent_payee_classification_uses_latest_transaction_and_exact_labels(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 10), "Corner Store", -500, "Groceries",
        labels=("Household", "Errand"))
    service.add_transaction(account_id, date(2026, 2, 12), "Corner Store", 200, "Refunds", labels=("Returned",))
    service.add_transaction(account_id, date(2026, 2, 1), "Corner Store", -700, "Old Category", labels=("Old Label",))
    voided = service.add_transaction(account_id, date(2026, 2, 13), "Corner Store", -900, "Ignored",
        labels=("Ignored Label",))
    service.update_transaction_flags([voided], state="voided")

    assert service.recent_payee_classification("corner store") == ("Refunds", ("Returned",))
    assert service.recent_payee_classification("CORNER STORE", -1) == ("Groceries", ("Errand", "Household"))
    assert service.recent_payee_classification("Corner Store", 1) == ("Refunds", ("Returned",))
    assert service.recent_payee_classification("Unknown", -1) is None


def test_labels_are_case_insensitively_unique_and_alphabetical(service):
    account_id = service.add_account("Checking", "Checking")
    transaction_id = service.add_transaction(account_id, date(2026, 2, 14), "Bookstore", -2500, "Shopping",
        labels=("Work", "alpha", "Bills", "ALPHA"))

    transaction = service.transactions(account_id)[0]
    assert transaction.id == transaction_id
    assert transaction.labels == ("alpha", "Bills", "Work")

    service.update_transaction(transaction_id, date(2026, 2, 14), "Bookstore", -2500, "Shopping",
        labels=("zebra", "Errand", "business"))
    assert service.transactions(account_id)[0].labels == ("business", "Errand", "zebra")


def test_probable_payee_match_normalizes_bank_listing_noise(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Amazon", -500, "Shopping")
    service.add_transaction(account_id, date(2026, 2, 2), "Trader Joe's", -600, "Groceries")

    suggestion = service.probable_payee_match("AMZN Mktp US*AB12")
    grocer = service.probable_payee_match("TRADER JOES #00456")

    assert suggestion is not None
    assert suggestion.candidate_payee == "Amazon"
    assert suggestion.score == 1
    assert grocer is not None
    assert grocer.candidate_payee == "Trader Joe's"
    assert service.probable_payee_match("Amazon Web Services") is None


def test_confirmed_payee_match_reuses_defaults_and_canonicalizes_new_entries(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Amazon", -500, "Shopping", labels=("Household",))
    incoming = "Amazon.com*Z91P"

    service.remember_payee_match(incoming, "Amazon", True)

    assert service.probable_payee_match(incoming) is None
    assert service.resolved_payee_name(incoming) == "Amazon"
    assert service.suggested_category(incoming, -100) == "Shopping"
    assert service.suggested_labels(incoming, -100) == ("Household",)
    service.add_transaction(account_id, date(2026, 2, 2), incoming, -700, service.suggested_category(incoming, -700))
    assert [transaction.payee for transaction in service.transactions(account_id)] == ["Amazon", "Amazon"]


def test_rejected_payee_match_is_not_suggested_repeatedly(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Amazon", -500, "Shopping")
    incoming = "AMZN Mktp US*AB12"
    assert service.probable_payee_match(incoming) is not None

    service.remember_payee_match(incoming, "Amazon", False)

    assert service.probable_payee_match(incoming) is None
    assert service.resolved_payee_name(incoming) == incoming
    assert service.payee_match_decisions()[0].matches is False
    service.forget_payee_match(incoming, "Amazon")
    assert service.probable_payee_match(incoming) is not None


def test_ambiguous_fuzzy_payee_candidates_do_not_trigger_a_guess(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Acme Market East", -500, "Groceries")
    service.add_transaction(account_id, date(2026, 2, 2), "Acme Market West", -600, "Groceries")

    assert service.probable_payee_match("Acme Market") is None


def test_confirming_an_existing_payee_variant_merges_its_history(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 2, 1), "Amazon", -500, "Shopping", labels=("Online",))
    service.add_transaction(account_id, date(2026, 2, 2), "Amazon.com*OLD1", -600, "Other", labels=("Legacy",))

    service.remember_payee_match("Amazon.com*OLD1", "Amazon", True)

    assert [transaction.payee for transaction in service.transactions(account_id)] == ["Amazon", "Amazon"]
    assert service.suggested_labels("AMZN Mktp US*NEW2", -1) == ("Legacy", "Online")


def test_category_can_be_created_and_applied_by_payee_and_direction(service):
    account_id = service.add_account("Checking", "Checking")
    first_debit = service.add_transaction(account_id, date(2026, 2, 1), "Corner Store", -500, "Groceries")
    second_debit = service.add_transaction(account_id, date(2026, 2, 2), "corner store", -700, "Household")
    credit = service.add_transaction(account_id, date(2026, 2, 3), "CORNER STORE", 200, "Refunds")

    assert service.matching_payee_direction_count("Corner Store", -1, excluding_transaction_id=second_debit) == 1
    assert service.apply_category_to_payee_direction("corner store", -1, "Convenience Stores") == 2

    transactions = {row.id: row for row in service.transactions(account_id)}
    assert transactions[first_debit].category == "Convenience Stores"
    assert transactions[second_debit].category == "Convenience Stores"
    assert transactions[credit].category == "Refunds"
    assert "Convenience Stores" in service.list_categories()
    assert service.suggested_category("CORNER STORE", -1) == "Convenience Stores"
    assert service.suggested_category("CORNER STORE", 1) == "Refunds"


def test_transactions_support_multiple_labels_and_directional_defaults(service):
    account_id = service.add_account("Checking", "Checking")
    debit = service.add_transaction(account_id, date(2026, 2, 1), "Market", -500, "Groceries",
        labels=("Vacation", "Reimbursable"))
    credit = service.add_transaction(account_id, date(2026, 2, 2), "Market", 200, "Refunds", labels=("Reimbursement",))
    uncategorized = service.add_transaction(account_id, date(2026, 2, 3), "Unknown merchant", -100, "Uncategorized")

    transactions = {row.id: row for row in service.transactions(account_id)}
    assert transactions[debit].labels == ("Reimbursable", "Vacation")
    assert transactions[credit].labels == ("Reimbursement",)
    assert service.suggested_labels("market", -1) == ("Reimbursable", "Vacation")
    assert service.suggested_labels("MARKET", 1) == ("Reimbursement",)
    assert [row.id for row in service.transactions(account_id, "vacation")] == [debit]
    assert [row.id for row in service.transactions(account_id, "category:groceries")] == [debit]
    assert [row.id for row in service.transactions(account_id, "label:vacation")] == [debit]
    assert service.transactions(account_id, "label:groceries") == []
    assert service.transactions(account_id, "category:vacation") == []
    assert [row.id for row in service.transactions(account_id, "uncategorized")] == [uncategorized]
    assert [row.id for row in service.transactions(account_id, "category:uncategorized")] == [uncategorized]

    future = service.add_transaction(account_id, date(2026, 2, 4), "Market", -300, "Groceries")
    assert service.transactions(account_id)[-1].id == future
    assert service.transactions(account_id)[-1].labels == ("Reimbursable", "Vacation")


def test_transaction_edit_without_labels_does_not_rewrite_label_links(service):
    account_id = service.add_account("Checking", "Checking")
    transaction_id = service.add_transaction(account_id, date(2026, 2, 1), "Market", -500, "Groceries",
        labels=("Vacation",))
    statements = []
    service.db.connection.set_trace_callback(statements.append)
    try:
        service.update_transaction(transaction_id, date(2026, 2, 2), "Market", -500, "Groceries", "Corrected memo")
    finally:
        service.db.connection.set_trace_callback(None)

    assert not any("DELETE FROM TRANSACTION_LABELS" in statement.upper() for statement in statements)
    assert service.transactions(account_id)[0].labels == ("Vacation",)


def test_category_and_label_names_cannot_overlap(service):
    service.add_category("Dining")
    with raises(ValueError, match="same name"):
        service.add_label("dining")

    service.add_label("Business")
    with raises(ValueError, match="same name"):
        service.add_category("BUSINESS")


def test_classification_manager_detects_and_merges_possible_duplicates(service):
    account_id = service.add_account("Checking", "Checking")
    first = service.add_transaction(account_id, date(2026, 2, 1), "Cafe", -500, "Dining Out", labels=("Vacation",))
    second = service.add_transaction(account_id, date(2026, 2, 2), "Restaurant", -700, "Dining-out",
        labels=("Vacations",))

    duplicates = service.possible_classification_duplicates()
    assert ("Category", "Dining Out", "Dining-out") in duplicates
    assert ("Label", "Vacation", "Vacations") in duplicates
    summaries = {(summary.kind, summary.name): summary for summary in service.classification_summaries()}
    assert summaries[("Category", "Dining Out")].transaction_count == 1
    assert summaries[("Category", "Dining Out")].possible_duplicate == "Dining-out"

    service.merge_classifications("Category", "Dining-out", "Dining Out")
    service.merge_classifications("Label", "Vacations", "Vacation")

    transactions = {transaction.id: transaction for transaction in service.transactions(account_id)}
    assert transactions[first].category == transactions[second].category == "Dining Out"
    assert transactions[first].labels == transactions[second].labels == ("Vacation",)
    assert "Dining-out" not in service.list_categories()
    assert "Vacations" not in service.list_labels()


def test_classifications_can_be_renamed_and_unused_ones_deleted(service):
    service.add_category("Dining")
    service.add_label("Trip")
    service.rename_classification("Category", "Dining", "Restaurants")
    service.rename_classification("Label", "Trip", "Travel")
    assert "Restaurants" in service.list_categories()
    assert "Travel" in service.list_labels()

    service.delete_classification("Category", "Restaurants")
    service.delete_classification("Label", "Travel")
    assert "Restaurants" not in service.list_categories()
    assert "Travel" not in service.list_labels()
    with raises(ValueError, match="system category"):
        service.rename_classification("Category", "Transfer", "Movement")


def test_bulk_label_modes_and_label_reports(service):
    account_id = service.add_account("Checking", "Checking")
    first = service.add_transaction(account_id, date(2026, 2, 1), "Cafe", -500, "Dining", labels=("Business",))
    second = service.add_transaction(account_id, date(2026, 2, 2), "Hotel", -1_000, "Travel", labels=("Vacation",))

    service.update_transaction_labels([first, second], ("Reviewed",), mode="add")
    service.update_transaction_labels([first], ("Business",), mode="remove")

    transactions = {row.id: row for row in service.transactions(account_id)}
    assert transactions[first].labels == ("Reviewed",)
    assert transactions[second].labels == ("Reviewed", "Vacation")
    assert service.breakdown([account_id], "label") == [("Reviewed", 1_500), ("Vacation", 1_000)]


def test_new_labels_can_be_applied_to_matching_payee_direction(service):
    account_id = service.add_account("Checking", "Checking")
    debit_one = service.add_transaction(account_id, date(2026, 2, 1), "Market", -500, "Groceries", labels=("Existing",))
    debit_two = service.add_transaction(account_id, date(2026, 2, 2), "market", -700, "Groceries")
    credit = service.add_transaction(account_id, date(2026, 2, 3), "MARKET", 200, "Refunds", labels=("Credit-only",))

    assert service.apply_labels_to_payee_direction("Market", -1, ("Reimbursable",)) == 2

    transactions = {row.id: row for row in service.transactions(account_id)}
    assert transactions[debit_one].labels == ("Existing", "Reimbursable")
    assert transactions[debit_two].labels == ("Existing", "Reimbursable")
    assert transactions[credit].labels == ("Credit-only",)


def test_transaction_rules_can_add_and_remove_labels(service):
    account_id = service.add_account("Checking", "Checking")
    service.add_rule("market", add_labels=("Errands",), remove_labels=("Personal",))

    transaction_id = service.add_transaction(account_id, date(2026, 2, 1), "Corner Market", -500, "Groceries",
        labels=("Personal", "Weekend"))
    transaction = service.transactions(account_id)[0]

    assert transaction.id == transaction_id
    assert transaction.labels == ("Errands", "Weekend")
    rule = service.list_rules()[0]
    assert rule.added_labels == ("Errands",)
    assert rule.removed_labels == ("Personal",)


def test_transfer_is_balanced_and_deletes_as_a_pair(service):
    checking = service.add_account("Checking", "Checking", 100_000)
    savings = service.add_account("Savings", "Savings", 25_000)

    service.create_transfer(checking, savings, date(2026, 3, 1), 20_000, "Monthly savings")

    source = service.transactions(checking)[0]
    destination = service.transactions(savings)[0]
    assert source.amount == -20_000
    assert source.payee == "Savings"
    assert destination.amount == 20_000
    assert destination.payee == "Checking"
    assert source.category == destination.category == "Transfer"
    assert source.transfer_group == destination.transfer_group
    assert service.get_account(checking).balance == 80_000
    assert service.get_account(savings).balance == 45_000

    service.delete_transaction(destination.id)
    assert service.transactions(checking) == []
    assert service.transactions(savings) == []


def test_ordinary_transaction_can_be_converted_to_a_balanced_transfer(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    transaction_id = service.add_transaction(checking, date(2026, 3, 1), "Bank movement", -20_000, "Uncategorized",
        "Monthly savings", labels=("Planned",))

    group = service.convert_transaction_to_transfer(transaction_id, savings, date(2026, 3, 2), -20_000,
        "Monthly savings", labels=("Planned",))

    checking_entry = service.transactions(checking)[0]
    savings_entry = service.transactions(savings)[0]
    assert checking_entry.id == transaction_id
    assert checking_entry.date == savings_entry.date == date(2026, 3, 2)
    assert checking_entry.amount == -savings_entry.amount == -20_000
    assert checking_entry.payee == "Savings"
    assert savings_entry.payee == "Checking"
    assert checking_entry.category == savings_entry.category == "Transfer"
    assert checking_entry.transfer_group == savings_entry.transfer_group == group
    assert checking_entry.labels == ("Planned",)


def test_converting_transaction_to_transfer_links_existing_counterpart(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    transaction_id = service.add_transaction(checking, date(2026, 3, 1), "Bank movement", -20_000, "Uncategorized")
    counterpart_id = service.add_transaction(savings, date(2026, 3, 8), "Deposit", 20_000, "Uncategorized")
    balances_before = {checking: service.get_account(checking).balance, savings: service.get_account(savings).balance}
    transaction_ids_before = {row[0] for row in service.db.connection.execute("SELECT id FROM transactions")}

    group = service.convert_transaction_to_transfer(transaction_id, savings, date(2026, 3, 1), -20_000)

    checking_entries = service.transactions(checking)
    savings_entries = service.transactions(savings)
    assert [entry.id for entry in checking_entries] == [transaction_id]
    assert [entry.id for entry in savings_entries] == [counterpart_id]
    assert checking_entries[0].transfer_group == savings_entries[0].transfer_group == group
    assert checking_entries[0].category == savings_entries[0].category == "Transfer"
    assert checking_entries[0].payee == "Savings"
    assert savings_entries[0].payee == "Checking"
    assert {row[0] for row in service.db.connection.execute("SELECT id FROM transactions")} == transaction_ids_before
    assert {checking: service.get_account(checking).balance, savings: service.get_account(savings).balance
    } == balances_before


def test_existing_transfer_link_rolls_back_if_a_balance_check_changes(service, monkeypatch):
    checking = service.add_account("Checking", "Checking", 100_000)
    savings = service.add_account("Savings", "Savings", 25_000)
    transaction_id = service.add_transaction(checking, date(2026, 3, 1), "Bank movement", -20_000, "Uncategorized")
    counterpart_id = service.add_transaction(savings, date(2026, 3, 1), "Deposit", 20_000, "Uncategorized")
    original_get_account = service.get_account

    def changed_balance(account_id):
        account = original_get_account(account_id)
        linked = service.db.connection.execute(
            """SELECT 1 FROM transactions
               WHERE account_id = ? AND transfer_group IS NOT NULL""",
            (account_id,),
        ).fetchone()
        if account_id == savings and linked:
            return replace(account, balance=account.balance + 1)

        return account

    monkeypatch.setattr(service, "get_account", changed_balance)

    with raises(sqlite3.IntegrityError, match="must not change account balances"):
        service.convert_transaction_to_transfer(transaction_id, savings, date(2026, 3, 1), -20_000)

    assert original_get_account(checking).balance == 80_000
    assert original_get_account(savings).balance == 45_000
    assert (
        service.db.connection.execute(
            """SELECT COUNT(*) FROM transactions
           WHERE id IN (?, ?) AND transfer_group IS NULL""",
            (transaction_id, counterpart_id),
        ).fetchone()[0]
        == 2
    )


def test_linking_existing_transfer_rejects_an_amount_change(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    transaction_id = service.add_transaction(checking, date(2026, 3, 1), "Bank movement", -20_000, "Uncategorized")
    service.add_transaction(savings, date(2026, 3, 1), "Deposit", 25_000, "Uncategorized")

    with raises(ValueError, match="cannot change the account balance"):
        service.convert_transaction_to_transfer(transaction_id, savings, date(2026, 3, 1), -25_000)

    assert service.get_account(checking).balance == -20_000
    assert service.get_account(savings).balance == 25_000
    assert all(
        transaction.transfer_group is None
        for account_id in (checking, savings)
        for transaction in service.transactions(account_id)
    )


def test_linked_transfer_category_is_enforced_by_the_database(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    service.create_transfer(checking, savings, date(2026, 3, 1), 20_000)
    transaction = service.transactions(checking)[0]
    other_category = service._category_id("Other")

    with service.db.connection:
        service.db.connection.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
            (other_category, transaction.id))

    assert service.transactions(checking)[0].category == "Transfer"


def test_transfer_verifier_repairs_pairs_relinks_matches_and_reports_missing(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    cash = service.add_account("Cash", "Cash")
    existing_group = service.create_transfer(checking, savings, date(2026, 3, 1), 10_000)
    reconnect_group = service.create_transfer(checking, cash, date(2026, 3, 2), 20_000)
    orphan_group = service.create_transfer(savings, cash, date(2026, 3, 3), 30_000)
    wrong_payee = service._payee_id("Wrong Account")
    with service.db.connection:
        service.db.connection.execute(
            """UPDATE transactions SET payee_id = ?
               WHERE transfer_group = ?""",
            (wrong_payee, existing_group),
        )
        service.db.connection.execute("UPDATE transactions SET transfer_group = NULL WHERE transfer_group = ?",
            (reconnect_group,))
        orphan_ids = [
            row[0]
            for row in service.db.connection.execute("SELECT id FROM transactions WHERE transfer_group = ? ORDER BY id",
                (orphan_group,))
        ]
        service.db.connection.execute("DELETE FROM transactions WHERE id = ?", (orphan_ids[1],))

    report = service.verify_and_repair_transfer_links()

    assert report.backup_path.exists()
    assert report.linked_pairs_checked == 1
    assert report.existing_pairs_repaired == 1
    assert report.newly_linked_pairs == 1
    assert report.malformed_entries_unlinked == 1
    assert report.missing_entries == 1
    assert report.ambiguous_entries == 0
    existing = [
        transaction
        for account_id in (checking, savings)
        for transaction in service.transactions(account_id)
        if transaction.transfer_group == existing_group
    ]
    assert {transaction.payee for transaction in existing} == {"Checking", "Savings"}
    reconnected = [
        transaction
        for account_id in (checking, cash)
        for transaction in service.transactions(account_id)
        if transaction.amount in {-20_000, 20_000}
    ]
    assert len({transaction.transfer_group for transaction in reconnected}) == 1
    assert all(transaction.transfer_group for transaction in reconnected)
    assert (
        service.db.connection.execute("SELECT transfer_group FROM transactions WHERE id = ?", (orphan_ids[0],)
        ).fetchone()[0]
        is None
    )


def test_deleting_account_unlinks_surviving_transfer_entries(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    brokerage = service.add_account("Brokerage", "Other")
    service.create_transfer(checking, savings, date(2026, 3, 1), 20_000)
    service.create_transfer(checking, brokerage, date(2026, 3, 2), 5_000)
    unaffected_group = service.create_transfer(savings, brokerage, date(2026, 3, 3), 1_000)
    balances_before = {savings: service.get_account(savings).balance, brokerage: service.get_account(brokerage).balance}

    service.delete_account(checking)

    with raises(ValueError, match="Account not found"):
        service.get_account(checking)

    savings_transactions = service.transactions(savings)
    brokerage_transactions = service.transactions(brokerage)
    unlinked = [
        transaction for transaction in savings_transactions + brokerage_transactions if transaction.payee == "Checking"
    ]
    assert len(unlinked) == 2
    assert all(transaction.transfer_group is None for transaction in unlinked)
    assert all(transaction.category == "Transfer" for transaction in unlinked)
    assert {
        transaction.transfer_group
        for transaction in savings_transactions + brokerage_transactions
        if transaction.payee != "Checking"
    } == {unaffected_group}
    assert {savings: service.get_account(savings).balance, brokerage: service.get_account(brokerage).balance
    } == balances_before

    service.delete_transaction(unlinked[0].id)
    assert all(transaction.id != unlinked[0].id for transaction in service.transactions(unlinked[0].account_id))
    assert any(transaction.id == unlinked[1].id for transaction in service.transactions(unlinked[1].account_id))


def test_account_deletion_rolls_back_if_counterpart_balance_would_change(service, monkeypatch):
    checking = service.add_account("Checking", "Checking", 100_000)
    savings = service.add_account("Savings", "Savings", 25_000)
    service.create_transfer(checking, savings, date(2026, 3, 1), 20_000)
    original_get_account = service.get_account
    savings_reads = 0

    def changed_balance(account_id):
        nonlocal savings_reads
        account = original_get_account(account_id)
        if account_id == savings:
            savings_reads += 1
            if savings_reads == 2:
                return replace(account, balance=account.balance + 1)

        return account

    monkeypatch.setattr(service, "get_account", changed_balance)

    with raises(sqlite3.IntegrityError, match="change a linked account"):
        service.delete_account(checking)

    assert original_get_account(checking).balance == 80_000
    assert original_get_account(savings).balance == 45_000
    assert service.transactions(checking)[0].transfer_group is not None
    assert service.transactions(savings)[0].transfer_group is not None


def test_transfer_rules(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    with raises(ValueError):
        service.create_transfer(checking, checking, date.today(), 100)

    with raises(ValueError):
        service.create_transfer(checking, savings, date.today(), 0)

    with raises(ValueError):
        service.add_transaction(checking, date.today(), "Savings", -100, "Transfer")


def test_csv_export_filters_date_and_splits_debit_credit(service, tmp_path):
    account_id = service.add_account("Wallet", "Cash")
    service.add_transaction(account_id, date(2025, 12, 31), "Old", -100, "Other")
    service.add_transaction(account_id, date(2026, 1, 2), "Cafe", -425, "Dining")
    service.add_transaction(account_id, date(2026, 1, 3), "Refund", 200, "Refunds")
    output = tmp_path / "export.csv"

    count = service.export_csv(output, [account_id], date(2026, 1, 1), date(2026, 12, 31))
    with output.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))

    assert count == 2
    assert rows[0]["Debit"] == "4.25"
    assert rows[0]["Credit"] == ""
    assert rows[1]["Debit"] == ""
    assert rows[1]["Credit"] == "2.00"

    with raises(ValueError, match="Start date"):
        service.export_csv(output, [account_id], date(2026, 12, 31), date(2026, 1, 1))


def test_report_data_excludes_transfers(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    service.add_transaction(checking, date(2026, 4, 1), "Employer", 100_000, "Salary")
    service.add_transaction(checking, date(2026, 4, 2), "Market", -10_000, "Groceries")
    service.create_transfer(checking, savings, date(2026, 4, 3), 25_000)

    assert service.breakdown([checking, savings], "category") == [("Groceries", 10_000)]
    assert service.breakdown([checking, savings], "payee", income=True) == [("Employer", 100_000)]
    assert service.balance_history([checking, savings])[-1][1] == 90_000


def test_database_backup_can_be_opened(service, tmp_path):
    service.add_account("Checking", "Checking", 12_345)
    copy = service.db.backup_to(tmp_path / "copy.db")
    copied_database = Database(copy)
    try:
        copied_service = FinanceService(copied_database)
        assert copied_service.list_accounts()[0].balance == 12_345
    finally:
        copied_database.close()

    with raises(ValueError):
        service.db.backup_to(service.db.path)


def test_inline_transaction_draft_supports_debit_or_credit():
    debit = draft_to_transaction(
        {"date": "2026-07-17", "payee": "Market", "debit": "12.34", "credit": "", "category": "Groceries",
            "memo": "Weekly shop"}
    )
    credit = draft_to_transaction(
        {"date": "2026-07-17", "payee": "Employer", "debit": "", "credit": "$1,000.00", "category": "Salary", "memo": ""
        }
    )

    assert debit == (date(2026, 7, 17), "Market", -1234, "Groceries", "Weekly shop")
    assert credit == (date(2026, 7, 17), "Employer", 100_000, "Salary", "")

    with raises(ValueError):
        draft_to_transaction(
            {"date": "2026-07-17", "payee": "Ambiguous", "debit": "10", "credit": "10", "category": "Other", "memo": ""}
        )


@parametrize("value", ("NaN", "Infinity", "not money"))
def test_invalid_currency_values_are_rejected(value):
    with raises(ValueError, match="valid dollar amount"):
        dollars_to_cents(value)


def test_transaction_statuses_search_bulk_edit_and_void_balances(service):
    account_id = service.add_account("Checking", "Checking", 10_000)
    grocery = service.add_transaction(account_id, date(2026, 5, 1), "Fresh Market", -2_500, "Groceries", "Weekly")
    paycheck = service.add_transaction(account_id, date(2026, 5, 2), "Employer", 50_000, "Salary")
    service.update_transaction_flags([grocery], clearance="cleared", reviewed=True, tax_related=True)

    assert [row.id for row in service.transactions(account_id, "fresh market")] == [grocery]
    assert [row.id for row in service.transactions(account_id, "$500.00")] == [paycheck]
    assert [row.id for row in service.transactions(account_id, status_filter="Cleared")] == [grocery]
    assert service.transactions(account_id)[0].is_tax_related

    service.update_transaction_flags([grocery], state="voided", category="Food")
    assert service.get_account(account_id).balance == 60_000
    transaction = service.transactions(account_id)[0]
    assert transaction.state == "voided"
    assert transaction.category == "Food"
    assert transaction.running_balance == 10_000


def test_cross_account_search_uses_one_read_and_preserves_running_balances(service):
    checking = service.add_account("Checking", "Checking", 1_000)
    savings = service.add_account("Savings", "Savings", 5_000)
    archived = service.add_account("Old", "Checking")
    service.add_transaction(checking, date(2026, 5, 1), "Shared Payee", -100, "Food")
    service.add_transaction(savings, date(2026, 5, 2), "Shared Payee", 200, "Income")
    service.add_transaction(archived, date(2026, 5, 3), "Shared Payee", 300, "Income")
    service.set_account_archived(archived, True)

    statements = []
    service.db.connection.set_trace_callback(statements.append)
    try:
        results = service.search_transactions("shared payee", include_archived=False)
    finally:
        service.db.connection.set_trace_callback(None)

    assert [(account, transaction.running_balance) for account, transaction in results] == [("Checking", 900),
        ("Savings", 5_200)]
    assert sum(statement.lstrip().upper().startswith(("SELECT", "WITH")) for statement in statements) == 1


def test_reconciliation_requires_a_zero_difference_and_marks_transactions(service):
    account_id = service.add_account("Checking", "Checking", 10_000)
    deposit = service.add_transaction(account_id, date(2026, 6, 1), "Deposit", 5_000, "Income")
    payment = service.add_transaction(account_id, date(2026, 6, 2), "Bill", -2_000, "Utilities")
    service.update_transaction_flags([deposit, payment], clearance="cleared")
    preview = service.reconciliation_preview(account_id, date(2026, 6, 30), 13_000)
    assert preview.opening_balance == 10_000
    assert preview.difference == 0

    with raises(ValueError, match="differ"):
        service.reconcile_account(account_id, date(2026, 6, 30), 12_999, [deposit, payment])

    reconciliation_id = service.reconcile_account(account_id, date(2026, 6, 30), 13_000, [deposit, payment])
    assert reconciliation_id > 0
    assert all(row.clearance == "reconciled" for row in service.transactions(account_id))
    assert service.reconciliation_preview(account_id, date(2026, 7, 31), 13_000).transactions == ()
    with raises(ValueError, match="Undo"):
        service.update_transaction_flags([deposit], clearance="")

    assert service.undo_latest_reconciliation(account_id) == 2
    assert all(row.clearance == "cleared" for row in service.transactions(account_id))


def test_reconciliation_history_remains_consistent_after_duplicate_merge(service):
    account_id = service.add_account("Checking", "Checking")
    first = service.add_transaction(account_id, date(2026, 1, 1), "Deposit", 10_000, "Income")
    service.reconcile_account(account_id, date(2026, 1, 31), 10_000, [first])

    with raises(ValueError, match="after the latest"):
        service.reconciliation_preview(account_id, date(2026, 1, 31), 10_000)

    with raises(ValueError, match="Undo"):
        service.update_transaction_flags([first], state="voided")

    second = service.add_transaction(account_id, date(2026, 2, 1), "Deposit", 10_000, "Income")
    service.reconcile_account(account_id, date(2026, 2, 28), 20_000, [second])
    with raises(ValueError, match="Undo the account reconciliation"):
        service.merge_duplicate(first, second)

    assert service.undo_latest_reconciliation(account_id) == 1
    assert service.transactions(account_id)[0].clearance == "reconciled"
    service.merge_duplicate(first, second)
    assert service.undo_latest_reconciliation(account_id) == 1
    assert service.transactions(account_id)[0].clearance == "cleared"


def test_reconciled_transactions_protect_amount_date_and_transfer_counterparts(service):
    today = date(2026, 3, 1)
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    service.create_transfer(checking, savings, today, 500)
    source = service.transactions(checking)[0]
    destination = service.transactions(savings)[0]
    deposit = service.add_transaction(savings, today, "Deposit", 100, "Income")
    service.reconcile_account(savings, today, 600, [destination.id, deposit])

    with raises(ValueError, match="Undo"):
        service.update_transaction_flags([source.id], state="voided")

    with raises(ValueError, match="Undo"):
        service.delete_transaction(source.id)

    with raises(ValueError, match="Undo"):
        service.delete_transaction(deposit)

    with raises(ValueError, match="Undo"):
        service.update_transaction(deposit, today, "Deposit", 200, "Income")

    with raises(ValueError, match="Undo"):
        service.update_transaction(deposit, date(2026, 3, 2), "Deposit", 100, "Income")

    with raises(ValueError, match="Undo"):
        service.update_account(savings, "Savings", "Savings", 100)

    service.update_transaction(deposit, today, "Deposit", 100, "Income", "Updated memo")
    assert service.get_transaction(destination.id).state == "posted"
    assert service.get_account(savings).balance == 600
    assert service.undo_latest_reconciliation(savings) == 2
    service.delete_transaction(source.id)
    assert service.get_account(savings).balance == 100


def test_oversized_attachments_and_invalid_report_ranges_are_rejected(service, tmp_path):
    account_id = service.add_account("Checking", "Checking")
    transaction_id = service.add_transaction(account_id, date(2026, 1, 1), "Store", -100, "Shopping")
    oversized = tmp_path / "oversized.bin"
    with oversized.open("wb") as target:
        target.seek(25 * 1024 * 1024)
        target.write(b"x")

    with raises(ValueError, match="25 MB"):
        service.add_attachment(transaction_id, oversized)

    with raises(ValueError, match="Start date"):
        service.monthly_cash_flow([account_id], date(2026, 2, 1), date(2026, 1, 1))

    with raises(ValueError, match="Start date"):
        service.category_trend([account_id], date(2026, 2, 1), date(2026, 1, 1))


def test_rules_attachments_duplicates_archives_and_trend_reports(service, tmp_path):
    checking = service.add_account("Checking", "Checking")
    archived = service.add_account("Old Account", "Savings", 50_000)
    service.set_account_archived(archived, True)
    assert [account.name for account in service.list_accounts()] == ["Checking"]
    assert service.get_account(archived).is_archived

    rule_id = service.add_rule("market #", "Fresh Market", "Groceries")
    assert service.list_rules()[0].id == rule_id
    first = service.add_transaction(checking, date(2026, 1, 1), "MARKET #123", -1_000, "Uncategorized")
    second = service.add_transaction(checking, date(2026, 1, 2), "Market #123", -1_000, "Other",
        external_id="bank-duplicate")
    income = service.add_transaction(checking, date(2026, 1, 3), "Employer", 10_000, "Salary")
    transactions = service.transactions(checking)
    assert transactions[0].payee == "Fresh Market"
    assert transactions[0].category == "Groceries"

    receipt = tmp_path / "receipt.txt"
    receipt.write_text("receipt content", encoding="utf-8")
    attachment_id = service.add_attachment(first, receipt)
    assert service.list_attachments(first)[0].size == len(b"receipt content")
    saved = service.save_attachment(attachment_id, tmp_path / "saved.txt")
    assert saved.read_text(encoding="utf-8") == "receipt content"

    candidates = service.duplicate_candidates()
    assert [(left.id, right.id) for _account, left, right in candidates] == [(first, second)]
    service.merge_duplicate(first, second)
    assert len(service.transactions(checking)) == 2
    assert service.list_attachments(first)
    assert (
        service.db.connection.execute("SELECT external_id FROM transactions WHERE id = ?", (first,)).fetchone()[0]
        == "bank-duplicate"
    )

    assert service.monthly_cash_flow([checking], date(2026, 1, 1), date(2026, 1, 31)) == [("2026-01", 10_000, 1_000)]
    assert service.category_trend([checking], date(2026, 1, 1), date(2026, 1, 31)) == [("2026-01", "Groceries", 1_000)]
    assert income in [transaction.id for transaction in service.transactions(checking)]


def test_duplicate_candidates_preserve_order_and_match_within_three_days(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    first = service.add_transaction(checking, date(2026, 1, 1), "Market #123", -100, "Shopping")
    other_account = service.add_transaction(savings, date(2026, 1, 1), "Market #123", -100, "Shopping")
    second = service.add_transaction(checking, date(2026, 1, 2), "Market 123", -100, "Shopping")
    third = service.add_transaction(checking, date(2026, 1, 4), "market #123", -100, "Shopping")
    fourth = service.add_transaction(checking, date(2026, 1, 5), "Market 123", -100, "Shopping")
    later = service.add_transaction(savings, date(2026, 1, 3), "Market 123", -100, "Shopping")
    service.add_transaction(checking, date(2026, 1, 2), "Market #123", -200, "Shopping")
    service.ignore_duplicate(first, second)

    assert [(name, left.id, right.id) for name, left, right in service.duplicate_candidates()] == [
        ("Checking", first, third), ("Checking", second, third), ("Checking", second, fourth),
        ("Checking", third, fourth), ("Savings", other_account, later)]


def test_payees_can_be_renamed_merged_and_cleaned_up(service):
    account_id = service.add_account("Checking", "Checking")
    first = service.add_transaction(account_id, date(2026, 1, 1), "Corner Shop", -100, "Shopping")
    second = service.add_transaction(account_id, date(2026, 1, 2), "Corner Store", -200, "Shopping")
    service.rename_payee("Corner Shop", "Neighborhood Shop")
    service.merge_payees("Corner Store", "Neighborhood Shop")

    assert [transaction.payee for transaction in service.transactions(account_id)] == ["Neighborhood Shop",
        "Neighborhood Shop"]
    assert service.payee_summaries()[0].transaction_count == 2
    unused_id = service._insert_or_get_named_id("payees", "Unused")
    assert unused_id
    service.delete_unused_payee("Unused")
    assert "Unused" not in service.list_payees()
    assert {first, second} == {transaction.id for transaction in service.transactions(account_id)}


def test_account_rename_updates_linked_transfer_payees(service):
    checking = service.add_account("Old Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    day = date(2026, 1, 1)
    service.create_transfer(checking, savings, day, 1000)
    service.add_transaction(checking, day, "Merchant", -100, "Other")
    service.remember_payee_match("New Checking", "Merchant", True)

    service.update_account(checking, "New Checking", "Checking", 0)

    assert service.transactions(savings)[0].payee == "New Checking"
    assert service.resolved_payee_name("New Checking") == "Merchant"
    with raises(ValueError, match="linked transfers"):
        service.rename_payee("New Checking", "Wrong Name")


@parametrize("operation", ("rename", "merge", "match"))
def test_payee_change_holds_write_lock_when_checking_transfer_use(service, monkeypatch, operation):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    day = date(2026, 1, 1)
    service.add_transaction(checking, day, "Savings", -100, "Other")
    service.add_transaction(checking, day, "Bank", -200, "Other")
    classifications = service._classifications
    is_used_by_transfer = classifications._payee_is_used_by_transfer

    with closing(Database(service.db.path)) as other:
        other.connection.execute("PRAGMA busy_timeout = 0")
        writer = FinanceService(other)

        def check_then_try_transfer(payee_id):
            used = is_used_by_transfer(payee_id)
            with raises(sqlite3.OperationalError, match="locked"):
                writer.create_transfer(checking, savings, day, 500)

            return used

        monkeypatch.setattr(classifications, "_payee_is_used_by_transfer", check_then_try_transfer)
        if operation == "rename":
            service.rename_payee("Savings", "Savings account")
        elif operation == "merge":
            service.merge_payees("Savings", "Bank")
        else:
            service.remember_payee_match("Savings", "Bank", True)

        writer.create_transfer(checking, savings, day, 500)
        assert [item.payee for item in writer.transactions(checking) if item.transfer_group] == ["Savings"]


def test_merging_payees_without_fuzzy_keys_keeps_distinct_aliases(service):
    account = service.add_account("Checking", "Checking")
    day = date(2026, 1, 1)
    for name in ("123", "456", "Market", "Bookshop"):
        service.add_transaction(account, day, name, -100, "Other")

    service.merge_payees("123", "Market")
    service.merge_payees("456", "Bookshop")

    assert service.resolved_payee_name("123") == "Market"
    assert service.resolved_payee_name("456") == "Bookshop"
    assert service.resolved_payee_name("789") == "789"
    service.forget_payee_match("123", "Market")
    assert service.resolved_payee_name("123") == "123"

    with service.db.connection:
        service.db.connection.execute(
            """INSERT INTO payee_match_decisions(incoming_key, incoming_name, candidate_payee_id, is_match)
               VALUES ('', '000', ?, 1)""",
            (service._payee_id("Market"),),
        )

    assert service.resolved_payee_name("000") == "Market"
    assert service.resolved_payee_name("789") == "789"
    service.forget_payee_match("000", "Market")
    assert service.resolved_payee_name("000") == "000"


def test_rule_list_reads_definitions_and_labels_in_one_snapshot(service, monkeypatch):
    rule = service.add_rule("Market", "Old Market", add_labels=("Original",))
    original_execute = service.db.connection.execute

    with closing(Database(service.db.path)) as other:
        writer = FinanceService(other)

        def read_then_replace(sql, parameters=()):
            cursor = original_execute(sql, parameters)
            if "SELECT r.*, c.name AS category FROM transaction_rules" in sql:
                with other.connection.atomic():
                    writer.delete_rule(rule)
                    assert writer.add_rule("Market", "New Market", add_labels=("Replacement",)) == rule

            return cursor

        monkeypatch.setattr(service.db.connection, "execute", read_then_replace)
        (snapshot,) = service.list_rules()
        assert (snapshot.replacement_payee, snapshot.added_labels) == ("Old Market", ("Original",))
        (latest,) = writer.list_rules()
        assert (latest.replacement_payee, latest.added_labels) == ("New Market", ("Replacement",))


def test_advanced_search_and_date_ranged_breakdowns(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    service.add_transaction(checking, date(2025, 12, 31), "Old Market", -500, "Groceries", labels=("Household",))
    service.add_transaction(checking, date(2026, 1, 15), "Market", -1500, "Groceries", labels=("Household",))
    service.add_transaction(savings, date(2026, 1, 20), "Interest", 250, "Interest")

    results = service.search_transactions(account_ids=(checking,), start=date(2026, 1, 1), end=date(2026, 1, 31),
        minimum_amount=-2000, maximum_amount=-1000, category="Groceries", label="Household")
    assert [(account, transaction.payee) for account, transaction in results] == [("Checking", "Market")]
    assert service.breakdown([checking, savings], "category", False, date(2026, 1, 1), date(2026, 1, 31)) == [
        ("Groceries", 1500)
    ]


def test_configurable_report_fields_filters_totals_and_plot_groups(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    service.add_transaction(checking, date(2026, 1, 15), "Market", -1_500, "Groceries", labels=("Work", "alpha"),
        memo="Weekly food")
    service.add_transaction(checking, date(2026, 1, 20), "Employer", 5_000, "Salary")
    voided = service.add_transaction(checking, date(2026, 1, 21), "Old charge", -900, "Shopping")
    service.update_transaction_flags([voided], state="voided")
    service.create_transfer(checking, savings, date(2026, 1, 22), 2_000)

    result = service.build_report(
        ReportRequest(fields=("date", "payee", "amount", "category", "labels", "memo"), account_ids=(checking,),
            start=date(2026, 1, 1), end=date(2026, 1, 31), query="food", direction="spending", group_by="category",
            metric="spending")
    )

    assert result.headers == ("Date", "Payee", "Amount", "Category", "Labels", "Memo")
    assert result.rows == (("2026-01-15", "Market", "-$15.00", "Groceries", "alpha, Work", "Weekly food"),)
    assert result.transaction_count == 1
    assert result.income == 0
    assert result.spending == 1_500
    assert result.net == -1_500
    assert result.series == (("Groceries", 1_500),)
    assert result.series_is_currency

    labels = service.build_report(
        ReportRequest(fields=("account", "payee", "status"), group_by="label", metric="count")
    )
    assert labels.transaction_count == 2
    assert labels.series == (("alpha", 1), ("Unlabeled", 1), ("Work", 1))
    assert not labels.series_is_currency

    including_transfers = service.build_report(
        ReportRequest(fields=("account", "payee", "amount"), include_transfers=True)
    )
    assert including_transfers.transaction_count == 4
    assert including_transfers.net == 3_500


def test_configurable_report_rejects_unknown_fields_and_plot_options(service):
    with raises(ValueError, match="at least one"):
        service.build_report(ReportRequest(fields=()))

    with raises(ValueError, match="Unsupported report field"):
        service.build_report(ReportRequest(fields=("not-a-field",)))

    with raises(ValueError, match="Unsupported report grouping"):
        service.build_report(ReportRequest(fields=("date",), group_by="year"))


load_tests = make_load_tests(globals())
