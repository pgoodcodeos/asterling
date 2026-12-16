from contextlib import closing
import csv
from io import StringIO
from datetime import date
from unittest.mock import patch

from asterling_finance import business_reports, handoff, property_reports
from asterling_finance.desktop.reports import write_csv
from asterling_finance.models import TransactionSplit
from asterling_finance.database import Database
from asterling_finance.desktop.handoff import accountant_package_reports
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, parametrize, raises


START = date(2026, 1, 1)
END = date(2026, 2, 28)


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "property-reports.db")) as database:
        service = FinanceService(database)
        service.business.configure("Studio")
        yield service


@parametrize("imported", [False, True])
def test_sale_profit_and_real_cash_reconcile(finance, imported):
    bank = finance.add_account("Bank", "Checking", 200_000)
    account = finance.add_account("Computers", "Tangible Asset", 900)
    book = finance.property
    item = book.acquire("Mac", START, "purchase", 120_000, account_id=account, settlement_account_id=bank,
        policy="manual", classification="Laptop", tax_basis=0, business_use_bps=8050)
    book.activity(item, START, "depreciation", 90_000)
    if imported:
        deposit = finance.add_transaction(bank, END, "Sale", 45_000, "Uncategorized")
        book.dispose(item, END, "sale", proceeds=46_000, fees=1000, transaction_id=deposit)
    else:
        book.dispose(item, END, "sale", proceeds=46_000, fees=1000, settlement_account_id=bank)
    assert finance.business.profit_and_loss(END, END).summary.net == 15_000
    assert finance.business.cash_basis_profit_and_loss(END, END).summary.net == 15_000
    assert finance.monthly_cash_flow([bank, account], START, END) == []
    assert finance.breakdown([bank, account], "category", income=True) == []
    if imported:
        counterpart = finance.transaction_splits(deposit)[0].counterpart_id
        assert book.for_transaction(counterpart) == (item,)
    account_row = handoff.asset_rollforward(finance.business, START, END).rows[0]
    assert account_row[4:6] == ("-$300.00", "$0.00")
    cash = dict(business_reports.business_cash_flow(finance.business, START, END).series)
    assert cash["Asset Sale Proceeds"] == 45_000
    assert cash["Capitalized Asset Purchases"] == -120_000
    assert cash["Closing Cash"] == 125_000
    assert business_reports.financial_position(finance.business, END).net == 125_900
    position = business_reports.financial_position(finance.business, START)
    assert ("Asset detail", "Accumulated depreciation", "Computers", "-$900.00") in position.rows
    assert ("Asset detail", "Unassigned balance", "Computers", "$9.00") in position.rows
    assert position.net == 110_900
    assert property_reports.register(finance, START, status="active", classification="laptop").rows[0][13] == "$300.00"
    reports = accountant_package_reports(finance.business, START, END)
    assert reports["asset_register.csv"].rows[0][-4:] == ("$300.00", "$460.00", "$10.00", "$150.00")
    output = StringIO()
    write_csv(output, reports["asset_register.csv"])
    assert list(csv.reader(StringIO(output.getvalue())))[1][-4:] == ["300.00", "460.00", "10.00", "150.00"]
    assert reports["recorded_tax_assets.csv"].rows[0][4:7] == ("$0.00", "", "80.50%")
    roll = reports["fixed_asset_rollforward.csv"].rows
    assert roll[0][3:] == ("$0.00", "$1,200.00", "$0.00", "-$900.00", "$0.00", "-$300.00", "$0.00", "$0.00")
    assert roll[1][0] == "Unassigned balance" and roll[1][-1] == "$9.00"
    assert property_reports.rollforward(finance, END, END).rows[0][3] == "$300.00"


def test_non_cash_trade_in_expensed_sale_and_repair(finance):
    bank = finance.add_account("Cash", "Cash", 10_000)
    account = finance.add_account("Equipment", "Tangible Asset")
    book = finance.property
    old = book.acquire("Old", START, "contribution", 1000, account_id=account)
    book.trade_in(old, END, 800, "New", 1300, account_id=account, funding=((bank, 500),))
    expensed = book.acquire("Keyboard", END, "purchase", 400, settlement_account_id=bank, category="Supplies")
    book.activity(expensed, END, "repair", 50, settlement_account_id=bank)
    book.dispose(expensed, END, "sale", proceeds=100, settlement_account_id=bank)
    assert finance.business.profit_and_loss(START, END).summary.net == -550
    assert finance.business.cash_basis_profit_and_loss(START, END).summary.net == -550
    assert handoff.asset_rollforward(finance.business, START, END).rows[0][2:6] == (
        "$23.00", "$0.00", "-$10.00", "$0.00")
    assert property_reports.register(finance, END, status="active").rows[0][9] == "$13.00"
    assert next(row for row in property_reports.rollforward(finance, START, END).rows if row[0] == "New")[4] == "$13.00"
    cash = dict(business_reports.business_cash_flow(finance.business, START, END).series)
    assert cash["Capitalized Asset Purchases"] == -500
    assert cash["Asset Sale Proceeds"] == 100
    assert cash["Closing Cash"] == 9150
    assert finance.business.owner_equity(START, END)[0].net == 1000
    assert len(property_reports.rollforward(finance, START, END).rows) == 2


def test_partial_allocation_does_not_recategorize_whole_payment(finance):
    bank = finance.add_account("Bank", "Checking")
    transaction = finance.add_transaction(bank, START, "Vendor", -900, "Supplies")
    book = finance.property
    book.acquire("Keyboard", START, "purchase", 200, transaction_id=transaction)
    assert finance.business.profit_and_loss(START, END).summary.net == 0
    book.acquire("Monitor", START, "purchase", 700, transaction_id=transaction)
    assert finance.business.profit_and_loss(START, END).summary.net == -900
    assert finance.apply_category_to_payee_direction("Vendor", -900, "Professional Fees") == 0
    assert finance.get_transaction(transaction).category == "Supplies"
    key = next(identity for identity, name, _ in finance.business.category_roles() if name == "Supplies")
    with raises(ValueError, match="expense role"):
        finance.business.set_category_roles({key: "owner_equity"})


def test_sparse_split_links_follow_stored_positions(finance):
    bank = finance.add_account("Bank", "Checking")
    transaction = finance.add_transaction(bank, START, "Vendor", -900, "Supplies")
    finance.set_transaction_splits(transaction, (TransactionSplit("Parts", -700), TransactionSplit("Supplies", -200)))
    with finance.db.connection.atomic():
        finance.db.connection.execute("UPDATE transaction_splits SET position=position+3 WHERE transaction_id=?",
            (transaction,))
    book = finance.property
    asset = book.acquire("Keyboard", START, "purchase", 200, transaction_id=transaction, split_index=1)
    book.activity(asset, START, "repair", 700, transaction_id=transaction, split_index=0)
    assert [event.split_index for event in book.snapshot(asset).events] == [4, 3]
    with raises(ValueError, match="unallocated"):
        book.acquire("Duplicate", START, "purchase", 1, transaction_id=transaction, split_index=0)
    assert finance.business.profit_and_loss(START, END).summary.net == -900


def test_refund_reduces_capital_purchases_and_protects_expense_role(finance):
    bank = finance.add_account("Bank", "Checking", 1000)
    account = finance.add_account("Equipment", "Tangible Asset")
    book = finance.property
    item = book.acquire("Camera", START, "purchase", 1000, account_id=account, settlement_account_id=bank)
    book.activity(item, END, "refund", 300, settlement_account_id=bank)
    assert dict(business_reports.business_cash_flow(finance.business, START, END).series)[
        "Capitalized Asset Purchases"] == -700
    assert handoff.asset_rollforward(finance.business, START, END).rows[0][2:6] == (
        "$7.00", "$0.00", "$0.00", "$0.00")
    expense = finance.add_transaction(bank, END, "Owner", -200, "Owner Draws")
    with raises(ValueError, match="ordinary expense"):
        book.activity(item, END, "repair", 200, transaction_id=expense)


def test_export_reuses_history_and_keeps_transfers_on_the_correct_side_of_cutoff(finance):
    source = finance.add_account("Equipment", "Tangible Asset")
    destination = finance.add_account("Computers", "Tangible Asset")
    book = finance.property
    asset = book.acquire("Laptop", date(2025, 12, 1), "contribution", 1000, account_id=source, policy="manual")
    book.activity(asset, date(2025, 12, 31), "depreciation", 100)
    book.activity(asset, START, "transfer", account_id=destination)
    book.activity(asset, END, "depreciation", 200)
    book.dispose(asset, date(2026, 3, 1), "scrap")

    with patch.object(book, "snapshots", wraps=book.snapshots) as snapshots:
        schedules = property_reports.accountant_schedules(finance, START, END)
        snapshots.assert_called_once_with(END)
    roll = schedules["fixed_asset_rollforward.csv"]
    assert len(roll.rows) == 1
    assert roll.rows[0][:4] == ("Laptop", "Equipment", "Computers", "$9.00")
    assert roll.rows[0][-1] == "$7.00"
    assert schedules["asset_register.csv"].rows[0][8] == "active"
    assert schedules["recorded_tax_assets.csv"].rows[0][7] == ""


load_tests = make_load_tests(globals())
