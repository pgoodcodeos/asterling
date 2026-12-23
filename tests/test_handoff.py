import os
from contextlib import closing
from datetime import date
from types import SimpleNamespace
from zipfile import ZipFile

from asterling_finance import handoff
from asterling_finance.assets import AssetValuation
from asterling_finance.database import Database
from asterling_finance.service import FinanceService
from asterling_finance.desktop.handoff import action_accountant_package, accountant_package_reports
from tests.unittest_support import make_load_tests


def test_asset_rollforward_returns_empty_schedule_without_asset_accounts(tmp_path):
    with closing(Database(tmp_path / "books.db")) as database:
        ledger = FinanceService(database).business
        report = handoff.asset_rollforward(ledger, date(2026, 1, 1), date(2026, 12, 31))
    assert report.headers[0] == "Asset"
    assert report.rows == ()


def test_asset_rollforward_batches_accounts_and_preserves_lifetime_metadata(tmp_path):
    with closing(Database(tmp_path / "books.db")) as database:
        finance = FinanceService(database)
        finance.business.configure("Example")
        laptop = finance.add_account("Laptop", "Tangible Asset")
        domain = finance.add_account("Domain", "Intangible Asset")
        before = date(2025, 12, 31)
        start, end = date(2026, 1, 1), date(2026, 12, 31)
        finance.assets.record(laptop, before, "contribution", 50_000,
            valuation=AssetValuation(original_cost=60_000, tax_basis=40_000))
        finance.assets.record(laptop, start, "depreciation", 5_000)
        finance.assets.record(domain, start, "contribution", 20_000,
            valuation=AssetValuation(original_cost=25_000, tax_basis=15_000))
        finance.assets.record(domain, end, "amortization", 2_000)

        report = handoff.asset_rollforward(finance.business, start, end)

    assert report.headers == (
        "Asset", "Opening Book Value", "Additions", "Depreciation / Amortization",
        "Disposals / Write-offs", "Other Change", "Closing Book Value",
        "Recorded acquisition costs to date", "Depreciation / amortization to date", "Last entered tax basis",
    )
    assert report.rows == (
        ("Domain", "$0.00", "$200.00", "-$20.00", "$0.00", "$0.00", "$180.00",
         "$250.00", "$20.00", "$150.00"),
        ("Laptop", "$500.00", "$0.00", "-$50.00", "$0.00", "$0.00", "$450.00",
         "$600.00", "$50.00", "$400.00"),
    )


def test_marketplace_statement_comparison_reports_differences(tmp_path):
    with closing(Database(tmp_path / "books.db")) as database:
        finance = FinanceService(database)
        finance.business.configure("Example")
        account_id = finance.business.add_marketplace_account("Store")
        report = handoff.marketplace_statement_comparison(
            finance.business, date(2026, 1, 1), date(2026, 12, 31), account_id,
            {"Opening Balance": 1250, "Gross Sales": 0, "Refunds": 0,
             "Fees & Expenses": 0, "Payouts": 0, "Remaining Balance": 1250},
        )
    assert report.headers == ("Measure", "Book", "Statement", "Difference")
    opening = report.rows[0]
    assert opening == ("Opening Balance", "$0.00", "$12.50", "$12.50")


def test_accountant_package_includes_year_end_schedules(tmp_path):
    with closing(Database(tmp_path / "books.db")) as database:
        finance = FinanceService(database)
        finance.business.configure("Example LLC")
        finance.business.add_marketplace_account("Marketplace")
        reports = accountant_package_reports(finance.business, date(2026, 1, 1), date(2026, 12, 31))
    assert set(reports) == {
        "trial_balance.csv", "general_ledger.csv", "profit_and_loss.csv", "financial_position.csv",
        "cash_basis_profit_and_loss.csv",
        "cash_flow.csv", "owner_capital_activity.csv", "general_journal.csv", "tax_review_summary.csv", "tax_review_detail.csv",
        "month_end_review_exceptions.csv", "asset_rollforward.csv", "marketplace_settlement.csv",
    }
    assert reports["trial_balance.csv"].headers
    assert reports["marketplace_settlement.csv"].headers


def test_accountant_package_export_is_private_and_contains_business_period(tmp_path):
    destination = tmp_path / "year-end.zip"
    with closing(Database(tmp_path / "books.db")) as database:
        finance = FinanceService(database)
        finance.business.configure("Example LLC")
        session = SimpleNamespace(database=database, service=finance)
        action_accountant_package(session, {
            "start": "2026-01-01", "end": "2026-12-31", "path": str(destination),
        }, {})

    if os.name != "nt":
        assert destination.stat().st_mode & 0o777 == 0o600

    with ZipFile(destination) as package:
        names = set(package.namelist())
        readme = package.read("README.txt").decode("utf-8")
    assert "trial_balance.csv" in names
    assert "profit_and_loss.csv" in names
    assert "cash_basis_profit_and_loss.csv" in names
    assert "financial_position.csv" in names
    assert "Business: Example LLC" in readme
    assert "2026-01-01 through 2026-12-31" in readme
    assert "profit_and_loss.csv uses the accrual basis" in readme
    assert "cash_basis_profit_and_loss.csv uses the cash basis" in readme


load_tests = make_load_tests(globals())
