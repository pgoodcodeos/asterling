from __future__ import annotations

from datetime import date

from asterling_finance.budgets import validate_month
from asterling_finance.database import Database
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises


@fixture
def service(tmp_path):
    database = Database(tmp_path / "budgets.db")
    yield FinanceService(database)
    database.close()


def test_month_validation():
    assert validate_month("0001-01") == "0001-01"
    assert validate_month("9999-12") == "9999-12"
    for month in ("0000-01", "2025-00", "2025-13", "2025-1", "25-01", "2025-01 ", None):
        with raises(ValueError):
            validate_month(month)


def test_limits_persist_update_remove_and_zero(service):
    service.add_category("Food")
    service.budgets.set_limit("2025-04", "Food", 0)
    assert service.budgets.summary("2025-04").rows[0].limit == 0
    assert service.budgets.get_limit("2025-04", "Food") == 0
    service.budgets.set_limit("2025-04", "Food", 12500)
    previous_changes = service.db.connection.total_changes
    service.budgets.set_limit("2025-04", "Food", 12500)
    assert service.db.connection.total_changes == previous_changes
    assert service.budgets.get_limit("2025-04", "Food") == 12500
    assert service.budgets.summary("2025-04").planned == 12500
    service.budgets.remove_limit("2025-04", "Food")
    assert service.budgets.summary("2025-04").rows == ()


def test_limits_survive_reopening_database(tmp_path):
    path = tmp_path / "persistent-budgets.db"
    database = Database(path)
    service = FinanceService(database)
    service.add_category("Food")
    service.budgets.set_limit("2025-04", "Food", 2500)
    database.close()

    reopened = Database(path)
    try:
        assert FinanceService(reopened).budgets.summary("2025-04").rows[0].limit == 2500
    finally:
        reopened.close()


def test_summary_tracks_spending_and_month_boundaries(service):
    service.add_category("Food")
    service.add_category("Travel")
    checking = service.add_account("Checking", "Checking")
    archived = service.add_account("Archived", "Checking")
    service.add_transaction(checking, date(2025, 1, 1), "Grocer", -2500, "Food")
    service.add_transaction(checking, date(2025, 1, 31), "Rail", -700, "Travel")
    service.add_transaction(checking, date(2025, 2, 1), "Grocer", -900, "Food")
    service.add_transaction(archived, date(2025, 1, 15), "Grocer", -500, "Food")
    service.set_account_archived(archived, True)
    service.budgets.set_limit("2025-01", "Food", 2000)

    summary = service.budgets.summary("2025-01")
    assert [(row.category, row.limit, row.spent, row.remaining) for row in summary.rows] == [
        ("Food", 2000, 2500, -500), ("Travel", None, 700, None),
    ]
    assert (summary.planned, summary.spent, summary.remaining, summary.unbudgeted) == (2000, 3200, -1200, 700)


def test_summary_uses_splits_pending_and_excludes_voids_transfers_assets_and_credits(service):
    from asterling_finance.models import TransactionSplit

    service.add_category("Food")
    service.add_category("Rent")
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    asset = service.add_account("Equipment", "Tangible Asset")
    day = date(2025, 6, 10)
    split = service.add_transaction(checking, day, "Market", -1000, "Food")
    service.set_transaction_splits(split, (TransactionSplit("Food", -400), TransactionSplit("Rent", -600)))
    pending = service.add_transaction(checking, day, "Pending food", -300, "Food")
    service.add_transaction(checking, day, "Refund", 500, "Food")
    void = service.add_transaction(checking, day, "Void food", -800, "Food")
    service.update_transaction_flags([pending], state="pending")
    service.update_transaction_flags([void], state="voided")
    service.create_transfer(checking, savings, day, 1200, "Move")
    service.assets.record(asset, day, "contribution", 900)
    service.assets.record(asset, day, "depreciation", 100)
    summary = service.budgets.summary("2025-06")
    assert [(row.category, row.spent) for row in summary.rows] == [("Food", 700), ("Rent", 600)]
    assert summary.spent == 1300


def test_copy_previous_fills_only_missing_limits(service):
    service.add_category("Food")
    service.add_category("Rent")
    service.budgets.set_limit("2024-12", "Food", 1000)
    service.budgets.set_limit("2024-12", "Rent", 2000)
    service.budgets.set_limit("2025-01", "Food", 1500)
    assert service.budgets.copy_previous("2025-01") == 1
    assert service.budgets.copy_previous("2025-01") == 0
    assert service.budgets.summary("2025-01").planned == 3500
    assert service.budgets.copy_previous("0001-01") == 0
    service.budgets.set_limit("0001-01", "Food", 300)
    assert service.budgets.copy_previous("0001-02") == 1
    assert service.budgets.get_limit("0001-02", "Food") == 300


def test_invalid_budget_inputs_do_not_mutate(service):
    service.add_category("Food")
    for amount in (-1, True, 1.5, "10", 2**63):
        with raises(ValueError):
            service.budgets.set_limit("2025-01", "Food", amount)
    for category in ("Missing", "Transfer"):
        with raises(ValueError):
            service.budgets.set_limit("2025-01", category, 100)
    assert service.budgets.summary("2025-01").rows == ()
    service.budgets.set_limit("2025-01", "Food", (1 << 63) - 1)
    assert service.budgets.get_limit("2025-01", "Food") == (1 << 63) - 1


load_tests = make_load_tests(globals())
