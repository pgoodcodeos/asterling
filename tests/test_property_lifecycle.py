from contextlib import closing
from datetime import date
from unittest.mock import patch

from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "property_lifecycle.db")) as database:
        yield FinanceService(database)


def test_monthly_schedule_partial_period_rounding_and_idempotency(finance):
    asset_account = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Cash", "Checking", 100_000)
    property_register = finance.property
    day = date(2025, 1, 15)
    asset = property_register.acquire("Computer", day, "purchase", 10_001, account_id=asset_account,
        settlement_account_id=cash, policy="monthly", life_months=3, residual=100, in_service=day)
    assert property_register.schedule(asset, date(2025, 1, 30)) == ()
    schedule = property_register.schedule(asset, date(2025, 4, 14))
    assert len(schedule) == 4
    assert sum(amount for _, amount in schedule) == 9_901
    with patch.object(property_register, "snapshot", wraps=property_register.snapshot) as snapshot:
        assert len(property_register.post_due(asset, date(2025, 4, 14))) == 4
        snapshot.assert_called_once_with(asset)
    assert property_register.post_due(asset, date(2025, 4, 14)) == ()
    assert property_register.snapshot(asset).status == "fully_depreciated"
    assert finance.balance_on(asset_account, date(2025, 4, 14), posted_only=True) == 100


def test_monthly_schedule_retains_the_full_life_beyond_the_last_calendar_date(finance):
    account = finance.add_account("Equipment", "Tangible Asset")
    register = finance.property
    asset = register.acquire("Equipment", date.max, "contribution", 3_100, account_id=account,
        policy="monthly", life_months=1, in_service=date.max)
    assert register.schedule(asset, date.max) == ((date.max, 100),)
    assert len(register.post_due(asset, date.max)) == 1
    assert register.snapshot(asset).book_value == 3_000


def test_repairs_transfer_imported_sale_and_history(finance):
    property_register = finance.property
    source = finance.add_account("Equipment", "Tangible Asset")
    destination = finance.add_account("Furniture", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    day = date(2025, 1, 1)
    later = date(2025, 2, 1)
    disposal_day = date(2025, 3, 1)
    asset = property_register.acquire("Desk", day, "purchase", 1200, account_id=source,
        settlement_account_id=cash, policy="manual")
    property_register.activity(asset, day, "repair", 100, settlement_account_id=cash)
    property_register.activity(asset, day, "depreciation", 900)
    property_register.activity(asset, later, "transfer", account_id=destination)
    deposit = finance.add_transaction(cash, disposal_day, "Used desk", 450, "Other Income")
    property_register.dispose(asset, disposal_day, "sale", proceeds=500, fees=50, transaction_id=deposit)
    snapshot = property_register.snapshot(asset)
    assert snapshot.gain == 150
    assert snapshot.disposal.transaction_id == deposit
    assert property_register.snapshot(asset, day).account_id == source
    assert property_register.snapshot(asset, later).book_value == 300
    assert finance.balance_on(source, disposal_day, posted_only=True) == 0
    assert finance.balance_on(destination, disposal_day, posted_only=True) == 0
    assert finance.balance_on(cash, disposal_day, posted_only=True) == 99_150
    with raises(ValueError, match="already been disposed"):
        property_register.dispose(asset, disposal_day, "scrap")


def test_trade_in_posts_only_actual_cash_and_rolls_back_on_failure(finance):
    property_register = finance.property
    account = finance.add_account("Computers", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    day = date(2025, 1, 1)
    later = date(2025, 2, 1)
    asset = property_register.acquire("Old computer", day, "purchase", 1_200, account_id=account,
        settlement_account_id=cash)
    with raises(ValueError, match="funding allocations"):
        property_register.trade_in(asset, later, 1_000, "New computer", 3_000, account_id=account,
            funding=((cash, 1_999),))
    assert finance.balance_on(account, later, posted_only=True) == 1_200
    assert property_register.snapshot(asset).disposal is None
    replacement = property_register.trade_in(asset, later, 1_000, "New computer", 3_000, account_id=account,
        funding=((cash, 2_000),))
    assert property_register.snapshot(asset).gain == -200
    assert property_register.snapshot(replacement).book_value == 3_000
    assert finance.balance_on(account, later, posted_only=True) == 3_000
    assert finance.balance_on(cash, later, posted_only=True) == 96_800


def test_annual_depreciation_through_disposal_and_expensed_property_sale(finance):
    property_register = finance.property
    account = finance.add_account("Office Equipment", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    day = date(2025, 1, 1)
    later = date(2025, 6, 30)
    asset = property_register.acquire("Printer", day, "purchase", 36_500, account_id=account,
        settlement_account_id=cash, policy="annual", life_months=12, in_service=day)
    assert property_register.schedule(asset, later) == ()
    property_register.dispose(asset, later, "scrap")
    snapshot = property_register.snapshot(asset)
    assert snapshot.depreciation == 18_100
    assert snapshot.disposal.amount == 18_400
    assert snapshot.gain == -18_400
    assert finance.balance_on(account, later, posted_only=True) == 0
    assert finance.balance_on(cash, later, posted_only=True) == 63_500

    expensed = property_register.acquire("Inexpensive tool", day, "purchase", 1_000,
        settlement_account_id=cash, category="Equipment Expense")
    property_register.dispose(expensed, later, "sale", proceeds=900, fees=100, settlement_account_id=cash)
    assert property_register.snapshot(expensed).gain == 800
    assert finance.balance_on(cash, later, posted_only=True) == 63_300


def test_catchup_after_improvement_is_idempotent(finance):
    property_register = finance.property
    account = finance.add_account("Office Equipment", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    day = date(2025, 1, 1)
    upgrade = date(2025, 3, 1)
    end = date(2025, 12, 31)
    asset = property_register.acquire("Equipment", day, "purchase", 36_500, account_id=account,
        settlement_account_id=cash, policy="monthly", life_months=12, in_service=day)
    property_register.activity(asset, upgrade, "improvement", 3_000, settlement_account_id=cash)
    expected = property_register.schedule(asset, end)
    assert sum(amount for _, amount in expected) == 39_500
    property_register.post_due(asset, end)
    assert property_register.post_due(asset, end) == ()
    assert property_register.snapshot(asset).depreciation == 39_500
    assert finance.balance_on(account, end, posted_only=True) == 0


def test_schedule_prorates_multiple_adjustments_across_period_boundaries(finance):
    register = finance.property
    account = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    start = date(2025, 1, 15)
    january_end = date(2025, 1, 31)
    february_end = date(2025, 2, 28)
    end = date(2025, 4, 14)
    asset = register.acquire("Tool", start, "contribution", 9_011, account_id=account,
        policy="monthly", life_months=3, in_service=start)
    register.activity(asset, january_end, "improvement", 1_234, settlement_account_id=cash)
    register.activity(asset, january_end, "refund", 200, settlement_account_id=cash)
    register.activity(asset, date(2025, 2, 1), "impairment", 567)
    register.activity(asset, february_end, "depreciation", 350)

    assert register.schedule(asset, january_end) == ((january_end, 1_716),)
    assert register.schedule(asset, end) == (
        (january_end, 1_366), (february_end, 2_977), (date(2025, 3, 31), 3_296), (end, 1_489),
    )
    register.post_due(asset, end)
    assert register.schedule(asset, end) == ()
    assert finance.balance_on(account, end, posted_only=True) == 0


def test_policy_change_credits_existing_manual_depreciation(finance):
    property_register = finance.property
    account = finance.add_account("Equipment", "Tangible Asset")
    day = date(2025, 1, 1)
    end = date(2025, 12, 31)
    asset = property_register.acquire("Equipment", day, "contribution", 36_500, account_id=account,
        policy="manual")
    property_register.activity(asset, date(2025, 3, 31), "depreciation", 9_000)
    original = property_register.snapshot(asset).events[-1]
    property_register.update(asset, policy="monthly", life_months=12, in_service=day)
    assert property_register.schedule(asset, date(2025, 3, 31)) == ()
    property_register.post_due(asset, end)
    assert property_register.snapshot(asset).events[1] == original
    assert property_register.snapshot(asset).depreciation == 36_500
    assert property_register.post_due(asset, end) == ()


def test_ledger_edit_cannot_underfund_later_property_transfer(finance):
    property_register = finance.property
    source = finance.add_account("Equipment", "Tangible Asset")
    destination = finance.add_account("Other Equipment", "Tangible Asset")
    day = date(2025, 1, 1)
    later = date(2025, 3, 1)
    asset = property_register.acquire("Equipment", day, "contribution", 1_000, account_id=source)
    property_register.activity(asset, later, "transfer", account_id=destination)
    with raises(ValueError, match="posted asset balance"):
        finance.add_transaction(source, date(2025, 2, 1), "Backdated adjustment", -500, "Other expense")
    assert finance.balance_on(source, later, posted_only=True) == 0
    assert finance.balance_on(destination, later, posted_only=True) == 1_000


def test_late_catchup_counts_toward_depreciation_at_disposal(finance):
    register = finance.property
    source = finance.add_account("Equipment", "Tangible Asset")
    destination = finance.add_account("Other Equipment", "Tangible Asset")
    start = date(2025, 1, 1)
    moved = date(2025, 3, 1)
    asset = register.acquire("Equipment", start, "contribution", 3_100, account_id=source,
        policy="monthly", life_months=1, in_service=start)
    register.activity(asset, moved, "transfer", account_id=destination)
    assert len(register.post_due(asset, moved)) == 1
    assert register.schedule(asset, moved) == ()
    assert register.post_due(asset, moved) == ()
    register.dispose(asset, date(2025, 3, 2), "scrap")
    assert register.snapshot(asset).depreciation == 3_100


def test_trade_in_rejects_existing_acquisition_in_place_of_funding(finance):
    register = finance.property
    account = finance.add_account("Equipment", "Tangible Asset")
    start = date(2025, 1, 1)
    later = date(2025, 2, 1)
    asset = register.acquire("Equipment", start, "contribution", 1_200, account_id=account)
    existing = finance.assets.record(account, later, "contribution", 3_000)
    with raises(ValueError, match="trade-in funding allocations"):
        register.trade_in(asset, later, 1_000, "Replacement", 3_000, account_id=account,
            transaction_id=existing)
    assert register.snapshot(asset).disposal is None
    assert finance.balance_on(account, later, posted_only=True) == 4_200


def test_disposal_rejects_rule_that_changes_the_settlement_category(finance):
    register = finance.property
    cash = finance.add_account("Checking", "Checking", 100_000)
    start = date(2025, 1, 1)
    later = date(2025, 2, 1)
    asset = register.acquire("Inexpensive tool", start, "purchase", 1_000,
        settlement_account_id=cash, category="Equipment Expense")
    finance.add_rule("Inexpensive tool", category="Equipment Expense")
    with raises(ValueError, match="different disposal category"):
        register.dispose(asset, later, "sale", proceeds=800, settlement_account_id=cash)
    assert register.snapshot(asset).disposal is None
    assert finance.balance_on(cash, later, posted_only=True) == 99_000


def test_repair_allocation_respects_other_assets_and_split_capacity(finance):
    register = finance.property
    account = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Checking", "Checking", 100_000)
    day = date(2025, 1, 1)
    first = register.acquire("First tool", day, "contribution", 1_000, account_id=account)
    second = register.acquire("Second tool", day, "contribution", 1_000, account_id=account)
    bill = finance.add_transaction(cash, day, "Workshop", -800, "Repairs and Maintenance")
    finance.set_transaction_splits(bill, (
        TransactionSplit("Repairs and Maintenance", -500),
        TransactionSplit("Other Expense", -300),
    ))
    register.activity(first, day, "repair", 300, transaction_id=bill, split_index=0)
    with raises(ValueError, match="exceeds the available allocation"):
        register.activity(second, day, "repair", 201, transaction_id=bill, split_index=0)
    register.activity(second, day, "repair", 200, transaction_id=bill, split_index=0)
    register.activity(second, day, "repair", 300, transaction_id=bill, split_index=1)
    assert register.for_transaction(bill) == (first, second)
    assert register.snapshot(first).book_value == register.snapshot(second).book_value == 1_000


def test_half_cent_schedule_matches_ledger_and_uses_bounded_queries(finance):
    book = finance.property
    account = finance.add_account("Equipment", "Tangible Asset")
    # April 16 to May 15 includes 15 days in each month.
    start = date(2026, 4, 16)
    asset = book.acquire("Tool", start, "contribution", 101, account_id=account,
        policy="monthly", in_service=start, life_months=1)
    assert book.schedule(asset, date(2026, 5, 15)) == (
        (date(2026, 4, 30), 51), (date(2026, 5, 15), 50))
    book.update(asset, life_months=600)
    queries = []
    finance.db.connection.set_trace_callback(queries.append)
    try:
        assert sum(value for _, value in book.schedule(asset, date(2077, 1, 1))) == 101
    finally:
        finance.db.connection.set_trace_callback(None)
    assert len(queries) < 20


load_tests = make_load_tests(globals())
