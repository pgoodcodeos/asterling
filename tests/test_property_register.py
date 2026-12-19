from contextlib import closing
from datetime import date, timedelta

from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises

DAY = date(2025, 1, 1)


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "property-register.db")) as db:
        yield FinanceService(db)


def test_opening_allocations_and_financing(finance):
    register = finance.property
    account = finance.add_account("Equipment", "Tangible Asset", 1000, opening_date=DAY)
    cash = finance.add_account("Cash", "Cash", 1000)
    loan = finance.add_account("Equipment loan", "Loan")
    acquired = date(2022, 4, 5)

    original = register.acquire("Drill", acquired, "opening", 1500, account_id=account,
        opening_depreciation=500)
    assert register.snapshot(original).book_value == 1000
    assert register.snapshot(original).depreciation == 500
    assert register.snapshots(acquired) == ()
    with raises(ValueError, match="opening balance"):
        register.acquire("Unallocated", acquired, "opening", 1, account_id=account)

    machine = register.acquire("Machine", DAY, "purchase", 1500, account_id=account,
        funding=((cash, 400), (loan, 1100)))
    assert register.snapshot(machine).book_value == 1500
    assert len(register.snapshot(machine).events) == 2
    assert finance.get_account(account).balance == 2500
    assert finance.get_account(cash).balance == 600
    assert finance.get_account(loan).balance == -1100


def test_scoped_snapshots_keep_the_cutoff_and_name_order_across_batches(finance, monkeypatch):
    monkeypatch.setattr("asterling_finance.database.SQLITE_BATCH_SIZE", 2)
    monkeypatch.setattr("asterling_finance.property_register.SQLITE_BATCH_SIZE", 2)
    register = finance.property
    last = register.acquire("Zulu", DAY, "opening", 100)
    first = register.acquire("alpha", DAY, "opening", 100)
    middle = register.acquire("Beta", DAY, "opening", 100)
    future = register.acquire("Later", DAY + timedelta(days=1), "opening", 100)
    register.acquire("Outside the selection", DAY, "opening", 100)

    selected = register.snapshots(DAY, asset_ids=(last, first, middle, future, last))
    assert [record.asset.id for record in selected] == [first, middle, last]
    assert register.snapshots(asset_ids=()) == ()


def test_split_bulk_is_atomic_and_preserves_the_same_bank_entry(finance):
    register = finance.property
    card = finance.add_account("Card", "Credit Card")
    equipment = finance.add_account("Equipment", "Tangible Asset")
    txn = finance.add_transaction(card, DAY, "Store", -1000, "Supplies")
    finance.set_transaction_splits(txn, (
        TransactionSplit("Transfer", -800, equipment),
        TransactionSplit("Supplies", -200),
    ))
    specs = [
        dict(name="Router", day=DAY, method="purchase", amount=300, account_id=equipment, transaction_id=txn,
            split_index=0),
        dict(name="Printer", day=DAY, method="purchase", amount=500, account_id=equipment, transaction_id=txn,
            split_index=0),
        dict(name="Desk mat", day=DAY, method="purchase", amount=200, transaction_id=txn, split_index=1),
    ]
    with raises(ValueError, match="unallocated"):
        register.acquire_bulk((*specs, specs[0]))
    assert register.snapshots() == ()
    ids = register.acquire_bulk(specs)
    assert register.for_transaction(txn) == ids
    assert finance.get_account(card).balance == -1000
    assert finance.get_account(equipment).balance == 800
    assert register.snapshot(ids[2]).book_value == 0
    assert register.snapshot(ids[2]).cost == 200


def test_imported_purchase_and_non_cash_owner_operations(finance):
    finance.business.configure("Studio")
    register = finance.property
    bank = finance.add_account("Bank", "Checking", 4000)
    account = finance.add_account("Equipment", "Tangible Asset")
    transaction = finance.add_transaction(bank, DAY, "Vendor", -1000, "Supplies", external_id="imported-id")
    purchase = register.acquire("Saw", DAY, "purchase", 1000, account_id=account,
        transaction_id=transaction)
    assert register.for_transaction(transaction) == (purchase,)
    assert finance.get_account(bank).balance == 3000
    with raises(ValueError, match="unallocated"):
        register.acquire("Duplicate saw", DAY, "purchase", 1000, account_id=account,
            transaction_id=transaction)

    contribution = register.acquire("Lathe", DAY, "contribution", 1100, account_id=account)
    owner_paid = register.acquire("Press", DAY, "owner_paid", 1200, account_id=account)
    assert register.snapshot(contribution).asset.method == "contribution"
    assert register.snapshot(owner_paid).asset.method == "owner_paid"
    expense = register.acquire("Meter", DAY, "owner_paid", 100, category="Professional Fees")
    expense_snapshot = register.snapshot(expense)
    assert expense_snapshot.book_value == 0
    assert expense_snapshot.events[0].split_index == 0
    assert finance.get_account(account).balance == 3300
    assert finance.get_account(bank).balance == 3000


def test_transfer_does_not_make_another_acquisition_available(finance):
    source = finance.add_account("Tools", "Tangible Asset", 500)
    target = finance.add_account("Machinery", "Tangible Asset")
    book = finance.property
    asset = book.acquire("Saw", DAY, "opening", 500, account_id=source)
    book.activity(asset, DAY, "transfer", account_id=target)
    posting = finance.get_transaction(book.snapshot(asset).events[-1].transaction_id)
    peer = finance.transfer_entry_id(posting.transfer_group, target)
    with raises(ValueError, match="already allocated"):
        book.acquire("Duplicate", DAY, "purchase", 500, transaction_id=peer, account_id=target)
    assert book.for_transaction(peer) == (asset,)


def test_imported_purchase_uses_the_dated_asset_side_of_the_transfer(finance):
    bank = finance.add_account("Bank", "Checking", 4000)
    equipment = finance.add_account("Equipment", "Tangible Asset")
    next_day = DAY + timedelta(days=1)
    debit = finance.add_transaction(bank, DAY, "Vendor", -1000, "Supplies", external_id="imported-id")
    addition = finance.add_transaction(equipment, next_day, "Bank", 1000, "Unassigned")

    asset = finance.property.acquire("Saw", DAY, "purchase", 1000, account_id=equipment, transaction_id=debit)
    assert finance.property.snapshots(DAY) == ()
    snapshot = finance.property.snapshot(asset, next_day)
    assert snapshot.asset.acquired == DAY
    assert snapshot.events[0].transaction_id == addition
    assert snapshot.events[0].day == next_day
    assert finance.get_account(equipment).balance == 1000
    assert finance.property.for_transaction(debit) == (asset,)


def test_rejected_earlier_asset_posting_keeps_import_unchanged(finance):
    bank = finance.add_account("Bank", "Checking", 4000)
    equipment = finance.add_account("Equipment", "Tangible Asset")
    next_day = DAY + timedelta(days=1)
    debit = finance.add_transaction(bank, next_day, "Vendor", -1000, "Supplies", external_id="imported-id")
    addition = finance.add_transaction(equipment, DAY, "Bank", 1000, "Unassigned")

    with raises(ValueError, match="cannot precede acquisition"):
        finance.property.acquire("Saw", next_day, "purchase", 1000, account_id=equipment, transaction_id=debit)
    debit_after = finance.get_transaction(debit)
    row = finance.db.connection.execute("SELECT external_id FROM transactions WHERE id=?", (debit,)).fetchone()
    assert row["external_id"] == "imported-id"
    assert debit_after.category == "Supplies"
    assert debit_after.transfer_group is None
    assert finance.get_transaction(addition).transfer_group is None
    assert finance.property.snapshots() == ()


def test_split_counterpart_and_parent_share_allocation_capacity(finance):
    bank = finance.add_account("Bank", "Checking")
    equipment = finance.add_account("Equipment", "Tangible Asset")
    parent = finance.add_transaction(bank, DAY, "Vendor", -1000, "Supplies")
    finance.set_transaction_splits(parent, (
        TransactionSplit("Transfer", -800, equipment),
        TransactionSplit("Supplies", -200),
    ))
    counterpart = finance.transaction_splits(parent)[0].counterpart_id
    register = finance.property
    first = register.acquire("Saw", DAY, "purchase", 500, account_id=equipment, transaction_id=counterpart)
    with raises(ValueError, match="unallocated"):
        register.acquire("Duplicate saw", DAY, "purchase", 500, account_id=equipment,
            transaction_id=parent, split_index=0)
    second = register.acquire("Drill", DAY, "purchase", 300, account_id=equipment,
        transaction_id=parent, split_index=0)
    expense = register.acquire("Supplies", DAY, "purchase", 200, transaction_id=parent, split_index=1)
    assert register.for_transaction(parent) == (first, second, expense)
    assert register.for_transaction(counterpart) == (first, second)


def test_large_opening_gross_costs_use_only_net_allocations(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 2, opening_date=DAY)
    register = finance.property
    gross = 2**63 - 1
    ids = [
        register.acquire(name, DAY, "opening", gross, account_id=equipment, opening_depreciation=gross - 1)
        for name in ("Saw", "Drill")
    ]
    assert [register.snapshot(asset_id).book_value for asset_id in ids] == [1, 1]
    with raises(ValueError, match="opening balance"):
        register.acquire("Other equipment", DAY, "opening", 1, account_id=equipment)


def test_asset_ledger_reduction_is_not_an_expensed_acquisition(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 1000)
    depreciation = finance.assets.record(equipment, DAY, "depreciation", 200)
    with raises(ValueError, match="ordinary expense transaction"):
        finance.property.acquire("Saw", DAY, "purchase", 200, transaction_id=depreciation)


load_tests = make_load_tests(globals())
