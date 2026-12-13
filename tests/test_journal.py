from contextlib import closing
from datetime import date

from asterling_finance import business_reports
from asterling_finance.database import Database
from asterling_finance.journal import (OPENING_EQUITY, OWNER_CAPITAL, TRANSFER_CLEARING, UNCLASSIFIED,
    UNRESOLVED_TRANSFERS)
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import ImportDocument, ImportedTransaction
from tests.unittest_support import fixture, make_load_tests


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "journal.db")) as database:
        finance = FinanceService(database)
        finance.business.configure("Studio")
        yield finance


def test_owner_capital_and_earnings_reconcile_with_existing_posted_accounts(finance):
    ledger = finance.business
    bank = finance.add_account("Bank", "Checking", 100_000)
    loan = finance.add_account("Loan", "Loan", 20_000)
    equipment = finance.add_account("Computer", "Tangible Asset")
    first, last = date(2026, 1, 3), date(2026, 1, 31)
    cash = finance.add_transaction(bank, first, "Owner", 10_000, "Owner Contributions")
    contributed = finance.assets.record(equipment, first, "contribution", 30_000)
    expensed = next(key for key, name, _ in ledger.category_roles() if name == "Hosting and Domains")
    funded = ledger.record_owner_paid_expense(first, "Registrar", 5_000, expensed)
    reimbursable = ledger.record_owner_paid_expense(first, "Registrar", 4_000, expensed, reimburse=True)
    due = finance.get_transaction(reimbursable).account_id
    finance.create_transfer(bank, due, last, 1_500)
    finance.add_transaction(bank, last, "Customer", 22_000, "App Sales")
    draw = finance.assets.record(equipment, last, "owner_draw", 2_000)
    sale = finance.assets.record(equipment, last, "sale", 25_000, settlement_account_id=bank)
    pending = finance.add_transaction(bank, last, "Owner", 100, "Owner Contributions")
    finance.update_transaction_flags([pending], state="pending")

    journal = ledger.journal
    entries = list(journal.entries(first, last, include_opening=True))
    assert all(sum(posting.amount for posting in entry.postings) == 0 for entry in entries)
    assert {entry.transaction_id for entry in entries if any(p.account == OWNER_CAPITAL for p in entry.postings)} == {
        cash, contributed, funded, draw,
    }
    with journal.read_entries(first, last, equity_account_id=OWNER_CAPITAL.key[1]) as register:
        assert list(register) == [entry for entry in entries if any(p.account == OWNER_CAPITAL for p in entry.postings)]

    assert OWNER_CAPITAL.account_type == "Equity"
    assert len([entry for entry in entries if entry.date is None]) == 2
    sale_entry = next(entry for entry in entries if entry.transaction_id == sale)
    assert [(posting.account.name, posting.amount) for posting in sale_entry.postings] == [
        ("Computer", -28_000), ("Bank", 25_000), ("Gain or Loss on Asset Sale", 3_000),
    ]
    funded_entry = next(entry for entry in entries if entry.transaction_id == funded)
    assert [(posting.account.name, posting.amount) for posting in funded_entry.postings] == [
        ("Hosting and Domains", 5_000), ("Owner Capital", -5_000),
    ]
    assert pending not in {entry.transaction_id for entry in entries}
    balances = journal.balances(last)
    assert balances[OPENING_EQUITY] == -80_000
    assert journal.owner_capital_balance(last) == 43_000
    assert journal.owner_capital_balance(last) == ledger.owner_equity(first, last)[0].net
    tracked = (bank, loan, due, equipment)
    expected = {account: finance.balance_on(account, last, posted_only=True) for account in tracked}
    assert {account.key[1]: balance for account, balance in balances.items() if account.key[0] == "ledger"} == expected
    assert sum(balances.values()) == 0
    position = business_reports.financial_position(ledger, last)
    assert ("Equity", "Capital", "Owner Capital", "$430.00") in position.rows
    assert ("Equity", "Earnings", "Accumulated Profit / Loss", "$100.00") in position.rows
    assert dict(position.series)["Total Equity"] == position.net == 133_000
    assert "Unreconciled Difference" not in dict(position.series)
    assert "Owner Capital" not in {account.name for account in finance.list_accounts()}


def test_owner_capital_period_uses_effective_asset_roles_and_exact_prior_balances(finance):
    business = finance.business
    bank = finance.add_account("Bank", "Checking", 1_000)
    equipment = finance.add_account("Computer", "Tangible Asset")
    first, prior, end = date.min, date(2025, 12, 31), date(2026, 1, 1)
    large = 2**62
    finance.add_transaction(bank, first, "Owner", large, "Owner Contributions")
    finance.add_transaction(bank, prior, "Owner", large, "Owner Contributions")
    finance.assets.record(equipment, prior, "contribution", 3_000)
    finance.assets.record(equipment, end, "depreciation", 1_000)
    finance.assets.record(equipment, end, "owner_draw", 500)
    finance.add_transaction(bank, end, "Owner", -1_000, "Owner Draws")

    categories = {name: key for key, name, _ in business.category_roles()}
    business.set_category_roles({
        categories["Asset Contribution"]: "expense", categories["Depreciation"]: "owner_equity",
    })

    report = business.owner_capital_report(end, end)
    assert report.opening == 2 * large + 3_000
    assert report.summary.net == -1_500
    assert report.closing == 2 * large + 1_500
    assert report.closing == business.journal.balances(end)[OWNER_CAPITAL] * -1
    assert business.owner_capital_report(first, first).opening == 0
    assert business.owner_capital_report(first, first).closing == large
    business.set_category_roles({categories["Asset Contribution"]: "owner_equity"})
    assert business.owner_capital_report(end, end) == report


def test_journal_uses_clearing_across_dates_and_posts_split_transfers_once(finance):
    ledger = finance.business
    bank = finance.add_account("Bank", "Checking", 15_000)
    savings = finance.add_account("Savings", "Savings")
    first, second = date(2026, 3, 1), date(2026, 3, 2)
    source = finance.add_transaction(bank, first, "Bank", -1_000, "Uncategorized")
    finance.add_transaction(savings, second, "Bank", 1_000, "Uncategorized")
    finance.convert_transaction_to_transfer(source, savings, first, -1_000)
    split = finance.add_transaction(bank, second, "Vendor", -1_700, "Professional Fees")
    finance.set_transaction_splits(split, (
        TransactionSplit("Transfer", -1_000, savings), TransactionSplit("Professional Fees", -700),
    ))
    assert ledger.journal.balances(first)[TRANSFER_CLEARING] == 1_000
    assert ledger.journal.balances(second)[TRANSFER_CLEARING] == 0
    early_position = business_reports.financial_position(ledger, first)
    assert ("Assets", "Transfer Clearing", "Transfers in Transit", "$10.00") in early_position.rows
    assert dict(early_position.series)["Total Equity"] == early_position.net == 15_000
    split_entries = [entry for entry in ledger.journal.entries(second, second) if entry.transaction_id == split]
    assert len(split_entries) == 1
    assert sum(p.amount for entry in split_entries for p in entry.postings if p.account.name == "Savings") == 1_000
    assert dict(business_reports.financial_position(ledger, second).series)["Total Equity"] == 14_300


def test_unclassified_activity_and_unresolved_transfers_stay_visible(finance):
    bank = finance.add_account("Bank", "Checking")
    day = date(2026, 3, 1)
    finance.add_transaction(bank, day, "Deposit", 100, "Uncategorized")
    statement = ImportDocument("bank.csv", "CSV", "hash", "Bank", "Bank", None, None, None, (
        ImportedTransaction("unlinked", day, "Unknown", -500, category_hint="Transfer", source_row=1),
    ))
    finance.commit_import(bank, statement)
    ledger = finance.business
    balances = ledger.journal.balances(day)
    assert balances[UNCLASSIFIED] == -100
    assert balances[UNRESOLVED_TRANSFERS] == 500
    assert ledger.journal.owner_capital_balance(day) == 0
    position = business_reports.financial_position(ledger, day)
    assert ("Items to Review", "Review", "Unresolved Transfers", "-$5.00") in position.rows
    assert dict(position.series)["Total Equity"] == 0
    assert dict(position.series)["Equity and Items to Review"] == position.net == -400


def test_opposing_unsettled_transfers_do_not_hide_each_other(finance):
    bank = finance.add_account("Bank", "Checking", 10_000)
    savings = finance.add_account("Savings", "Savings", 10_000)
    first, second = date(2026, 3, 1), date(2026, 3, 2)
    outgoing = finance.add_transaction(bank, first, "First", -1_000, "Uncategorized")
    finance.add_transaction(savings, second, "First", 1_000, "Uncategorized")
    finance.convert_transaction_to_transfer(outgoing, savings, first, -1_000)
    incoming = finance.add_transaction(bank, first, "Second", 1_000, "Uncategorized")
    finance.add_transaction(savings, second, "Second", -1_000, "Uncategorized")
    finance.convert_transaction_to_transfer(incoming, savings, first, 1_000)

    position = business_reports.financial_position(finance.business, first)
    assert ("Assets", "Transfer Clearing", "Transfers in Transit", "$10.00") in position.rows
    assert ("Liabilities", "Transfer Clearing", "Transfers in Transit", "-$10.00") in position.rows
    assert dict(position.series)["Total Tracked Assets"] == 21_000
    assert dict(position.series)["Total Tracked Liabilities"] == -1_000
    assert dict(position.series)["Total Equity"] == position.net == 20_000
    settled = business_reports.financial_position(finance.business, second)
    assert not any(row[1] == "Transfer Clearing" for row in settled.rows)


def test_affecting_review_items_remain_visible_when_the_amounts_net_to_zero(finance):
    bank = finance.add_account("Bank", "Checking")
    day = date(2026, 3, 1)
    finance.add_transaction(bank, day, "Unrecognized deposit", 1_000, "Uncategorized")
    finance.add_transaction(bank, day, "Unrecognized payment", -1_000, "Uncategorized")
    position = business_reports.financial_position(finance.business, day)
    assert ("Items to Review", "Review", "Unclassified and Review Activity", "$0.00") in position.rows
    assert dict(position.series)["Equity and Items to Review"] == 0


def test_void_and_mismatched_counterparts_are_reviewed_without_losing_tracked_amounts(finance):
    bank = finance.add_account("Bank", "Checking", 10_000)
    savings = finance.add_account("Savings", "Savings")
    day = date(2026, 3, 1)
    group = finance.create_transfer(bank, savings, day, 500)
    voided = finance.transfer_entry_id(group, savings)
    split = finance.add_transaction(bank, day, "Vendor", -1_200, "Professional Fees")
    finance.set_transaction_splits(split, (
        TransactionSplit("Transfer", -1_000, savings), TransactionSplit("Professional Fees", -200)
    ))
    mismatched = finance.transaction_splits(split)[0].counterpart_id
    with finance.db.connection:
        finance.db.connection.execute("UPDATE transactions SET transaction_state = 'voided' WHERE id = ?", (voided,))
        finance.db.connection.execute("UPDATE transactions SET amount = 900 WHERE id = ?", (mismatched,))

    journal = finance.business.journal
    entries = list(journal.entries(day, day))
    assert all(sum(posting.amount for posting in entry.postings) == 0 for entry in entries)
    snapshot = journal.snapshot(day)
    assert snapshot.open_transfers == ()
    assert snapshot.accounts[UNRESOLVED_TRANSFERS] == 600
    assert {account.key[1]: amount for account, amount in snapshot.accounts.items() if account.key[0] == "ledger"} == {
        bank: 8_300, savings: 900,
    }
    position = business_reports.financial_position(finance.business, day)
    assert dict(position.series)["Total Equity"] == 9_800
    assert dict(position.series)["Equity and Items to Review"] == position.net == 9_200


def test_same_day_transfer_postings_share_entry_id_and_reveal_distinct_ledger_rows(finance):
    bank = finance.add_account("Bank", "Checking", 10_000)
    savings = finance.add_account("Savings", "Savings")
    day = date(2026, 3, 1)
    group = finance.create_transfer(bank, savings, day, 500)
    source = finance.transfer_entry_id(group, bank)
    target = finance.transfer_entry_id(group, savings)
    report = business_reports.general_journal(finance.business, day, day)
    assert report.transaction_count == 1
    assert [(row[0], row[3], row[-1]) for row in report.rows] == [
        (str(source), "Bank", str(source)), (str(target), "Savings", str(source)),
    ]


def test_personal_journal_keeps_legacy_owner_funded_entries(finance):
    business = finance.business
    day = date(2026, 3, 1)
    category_id = next(key for key, name, _ in business.category_roles() if name == "Professional Fees")
    business.record_owner_paid_expense(day, "Vendor", 500, category_id)

    # Earlier versions allowed creating owner-funded expenses before business setup.
    with finance.db.connection:
        finance.db.connection.execute("DELETE FROM business_settings")

    entry, = business.journal.entries(day, day)
    assert [(posting.account.name, posting.amount) for posting in entry.postings] == [
        ("Professional Fees", 500), ("Owner Capital", -500),
    ]


def test_inspecting_only_one_entry_does_not_leave_the_book_locked(finance):
    bank = finance.add_account("Bank", "Checking", 10_000)
    day = date(2026, 3, 1)
    journal = finance.business.journal
    entries = iter(journal.entries(day, day, include_opening=True))
    assert next(entries).date is None
    with journal.read_entries(day, day, include_opening=True) as stream:
        assert next(stream).date is None
        assert finance.db.connection.in_transaction

    assert not finance.db.connection.in_transaction
    finance.create_transfer(bank, finance.add_account("Cash", "Cash"), day, 500)
    assert finance.get_account(bank).balance == 9_500


def test_damaged_split_balances_to_the_posted_amount_and_surfaces_the_difference(finance):
    bank = finance.add_account("Bank", "Checking", 1_000)
    day = date(2026, 3, 1)
    expense = finance.add_transaction(bank, day, "Vendor", -500, "Professional Fees")
    finance.set_transaction_splits(expense, (
        TransactionSplit("Professional Fees", -300), TransactionSplit("Hosting and Domains", -200),
    ))
    with finance.db.connection:
        finance.db.connection.execute(
            "UPDATE transaction_splits SET amount = -250 WHERE transaction_id = ? AND position = 0",
            (expense,))

    entry, = finance.business.journal.entries(day, day)
    assert entry.postings[0].amount == -500
    assert sum(posting.amount for posting in entry.postings) == 0
    assert entry.postings[-1].account == UNCLASSIFIED
    assert entry.postings[-1].amount == 50
    position = business_reports.financial_position(finance.business, day)
    assert dict(position.series)["Total Equity"] == 550
    assert dict(position.series)["Equity and Items to Review"] == 500


def test_combined_statements_match_individual_reports_across_cutoffs(finance):
    ledger = finance.business
    bank = finance.add_account("Bank", "Checking", 12_000)
    start, end = date(2026, 1, 31), date(2026, 2, 1)
    savings = finance.add_account("Reserve", "Savings", 3_000, opening_date=start)
    finance.add_transaction(bank, date.min, "Client", 700, "Service Revenue")
    source = finance.add_transaction(bank, start, "Outgoing", -1000, "Uncategorized")
    finance.add_transaction(savings, end, "Incoming", 1000, "Uncategorized")
    finance.convert_transaction_to_transfer(source, savings, start, -1000)
    finance.set_account_archived(savings, True)

    for first, last in ((date.min, start), (start, start), (end, end), (start, end)):
        bundle = business_reports.journal_reports(ledger, first, last)
        assert bundle.trial_balance == business_reports.trial_balance(ledger, last)
        assert bundle.financial_position == business_reports.financial_position(ledger, last)
        assert bundle.general_journal == business_reports.general_journal(ledger, first, last)
        assert bundle.general_ledger == business_reports.general_ledger(ledger, first, last)

    first_day = business_reports.general_ledger(ledger, date.min, date.min)
    assert [row[7] for row in first_day.rows if row[1] == "Bank"] == ["$120.00", "$127.00", "$127.00"]
    assert not any(row[1] == "Transfer Clearing" for row in bundle.financial_position.rows)


load_tests = make_load_tests(globals())
