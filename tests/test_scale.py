import sqlite3
from contextlib import closing
from datetime import date, timedelta

from asterling_finance import business_reports
from asterling_finance.database import Database
from asterling_finance.service import FinanceService
from tests.unittest_support import make_load_tests


def test_advanced_search_narrows_a_large_ledger_in_sql(tmp_path):
    database = Database(tmp_path / "large.db")
    service = FinanceService(database)
    try:
        account_id = service.add_account("Large Ledger", "Checking")
        category_id = service._category_id("General")
        payee_id = service._payee_id("Generated Payee", category_id, -1)
        start = date(2000, 1, 1)
        rows = [
            (account_id, (start + timedelta(days=index)).isoformat(), payee_id, -(index + 1), category_id)
            for index in range(10_000)
        ]
        with database.connection:
            database.connection.executemany(
                """INSERT INTO transactions(
                       account_id, transaction_date, payee_id, amount, category_id
                   ) VALUES (?, ?, ?, ?, ?)""",
                rows,
            )

        results = service.search_transactions(account_ids=(account_id,), start=start + timedelta(days=9_900),
            end=start + timedelta(days=9_999), minimum_amount=-10_000, maximum_amount=-9_901, category="General")
        assert len(results) == 100
        assert results[0][1].amount == -9_901
        assert results[-1][1].amount == -10_000
    finally:
        database.close()


def test_recent_ledger_and_date_range_do_not_scan_accumulated_history(tmp_path):
    with closing(Database(tmp_path / "llc-history.db")) as database:
        service = FinanceService(database)
        account = service.add_account("Business Checking", "Checking", 100)
        unrelated = service.add_account("Other Checking", "Checking")
        category = service._category_id("Hosting")
        payee = service._payee_id("Cloud Vendor")
        start, end = date(2026, 11, 5), date(2026, 11, 30)
        with database.connection:
            database.connection.executemany(
                """INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id)
                   VALUES (?, '2026-11-11', ?, -10, ?)""",
                ((account, payee, category) for _ in range(100)),
            )

        def measure():
            ticks = 0

            def count_instructions():
                nonlocal ticks
                ticks += 1
                return 0

            database.connection.set_progress_handler(count_instructions, 100)
            try:
                page, older = service.transaction_page(account, 25)
                results = service.search_transactions(account_ids=(account,), start=start, end=end)
                statement_balance = service.balance_on(unrelated, end, posted_only=True)
            finally:
                database.connection.set_progress_handler(None, 0)

            assert older and len(page) == 25 and len(results) == 100
            return ticks, page[-1].running_balance, results[-1][1].running_balance, statement_balance

        before, *balances = measure()
        assert balances == [-900, -900, 0]
        with database.connection:
            database.connection.executemany(
                """INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id)
                   VALUES (?, ?, ?, -10, ?)""",
                ((owner, day, payee, category) for owner,
                    day in ((account, "2024-06-05"), (unrelated, "2026-11-04")) for _ in range(25_000)),
            )

        after, *balances = measure()
        assert balances == [-250_900, -250_900, -250_000]
        assert after <= before + 10


def test_report_balance_queries_are_batched_and_exact_at_each_cutoff(tmp_path):
    with closing(Database(tmp_path / "balances.db")) as db:
        service = FinanceService(db)
        ledger = service.business
        ledger.configure("Studio")
        first, mid, last = date(2024, 2, 1), date(2024, 2, 10), date(2024, 2, 29)
        maximum = 2**63 - 1
        bank = service.add_account("Bank", "Checking", maximum)
        dated = service.add_account("Dated", "Savings", 175, opening_date=mid)
        service.add_transaction(bank, first - timedelta(days=1), "Client", maximum, "App Sales")
        service.add_transaction(bank, mid, "Client", maximum, "App Sales")
        service.add_transaction(bank, last, "Fee", -100, "Professional Fees")
        for state in ("pending", "voided"):
            tx = service.add_transaction(dated, mid, state, 350, "App Sales")
            service.update_transaction_flags([tx], state=state)
        service.set_account_archived(dated, True)
        assert business_reports.opening_balances(ledger, date.min) == {bank: maximum, dated: 0}
        for cutoff in (date.min, first, mid, last):
            assert business_reports.posted_balances(ledger, cutoff) == {
                key: service.balance_on(key, cutoff, posted_only=True) for key in (bank, dated)
            }

        def query_count():
            statements = []
            db.connection.set_trace_callback(statements.append)
            try:
                business_reports.financial_position(ledger, mid)
                business_reports.business_cash_flow(ledger, first, mid)
            finally:
                db.connection.set_trace_callback(None)
            return len(statements)

        before = query_count()
        for number in range(25):
            service.add_account(f"Extra {number}", "Checking", number)
        assert query_count() == before


def test_budget_spending_scales_beyond_the_sql_parameter_limit(tmp_path):
    with closing(Database(tmp_path / "many-accounts.db")) as db:
        service = FinanceService(db)
        day = date(2024, 2, 29)
        for index in range(20):
            account = service.add_account(f"Bank {index}", "Checking")
            service.add_transaction(account, day, "Vendor", -100, "Supplies", labels=["Work"])

        service.set_account_archived(account, True)
        service.budgets.set_limit("2024-02", "Supplies", 2_000)
        # Python 3.11+ lets us simulate a low SQLite host parameter limit.
        if hasattr(db.connection, "setlimit"):
            db.connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 10)

        summary = service.budgets.summary("2024-02")
        assert (summary.spent, summary.remaining) == (1_900, 100)
        for dimension, name in (("category", "Supplies"), ("label", "Work"), ("payee", "Vendor")):
            assert service.breakdown(None, dimension) == [(name, 1_900)]
            assert service.breakdown([account], dimension) == [(name, 100)]
            assert service.breakdown([], dimension) == []


load_tests = make_load_tests(globals())
