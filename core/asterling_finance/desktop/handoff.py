"""Desktop actions for accountant handoff schedules."""

from datetime import date
from io import TextIOWrapper
from zipfile import ZIP_DEFLATED, ZipFile

from .. import business_reports, handoff, property_reports
from ..business_reports import marketplace_accounts
from ..cash_basis import CASH_BASIS_LIMITATION, CASH_BASIS_NOTE
from ..models import ReportResult, dollars_to_cents
from . import reports
from .views import choice, date_fields, day, destination_path, field, form, notice, private_output


def action_accountant_package(session, values, context):
    if not values:
        today = date.today()
        fields = date_fields(today.replace(month=1, day=1), today)
        fields.append(field("path", "Package destination", "Accountant Package.zip", kind="save"))
        return form("Year-End Accountant Package", "handoff.accountant_package", fields,
            detail="Saves statements, journal, ledger, trial balance and review schedules as CSV files in a ZIP archive.", button="Create Package")
    start, end = day(values["start"]), day(values["end"])
    if end < start:
        raise ValueError("Choose an end date on or after the start date.")
    destination = destination_path(values["path"], session.database.path)
    ledger = session.service.business
    with ledger.connection.read_snapshot():
        business = ledger.require_configured()
        results = accountant_package_reports(ledger, start, end)
    with private_output(destination) as output:
        with ZipFile(output, "w", ZIP_DEFLATED) as package:
            package.writestr("README.txt",
                f"Business: {business}\nPeriod: {start.isoformat()} through {end.isoformat()}\n\n"
                "profit_and_loss.csv uses the accrual basis. Invoices and bills appear on their issue dates.\n"
                f"cash_basis_profit_and_loss.csv uses the cash basis. {CASH_BASIS_NOTE} {CASH_BASIS_LIMITATION}\n")
            for filename, result in results.items():
                with package.open(filename, "w") as member, TextIOWrapper(member, encoding="utf-8", newline="") as csv_file:
                    reports.write_csv(csv_file, result)
    return notice("Accountant Package Created", str(destination))


def accountant_package_reports(ledger, start: date, end: date) -> dict[str, ReportResult]:
    if end < start:
        raise ValueError("Choose an end date on or after the start date.")
    with ledger.connection.read_snapshot():
        journal = business_reports.journal_reports(ledger, start, end)
        tax_summary, tax_detail = business_reports.tax_review(ledger, start, end)
        results = {
            "trial_balance.csv": journal.trial_balance,
            "general_ledger.csv": journal.general_ledger,
            "profit_and_loss.csv": ledger.profit_and_loss(start, end).summary,
            "cash_basis_profit_and_loss.csv": ledger.cash_basis_profit_and_loss(start, end).summary,
            "financial_position.csv": journal.financial_position,
            "general_journal.csv": journal.general_journal,
            "cash_flow.csv": business_reports.business_cash_flow(ledger, start, end),
            "owner_capital_activity.csv": ledger.owner_equity(start, end)[0],
            "tax_review_summary.csv": tax_summary,
            "tax_review_detail.csv": tax_detail,
            "month_end_review_exceptions.csv": ledger.month_end_review(start, end),
            "asset_rollforward.csv": handoff.asset_rollforward(ledger, start, end),
        }
        if ledger.connection.execute("SELECT 1 FROM tracked_assets LIMIT 1").fetchone():
            results.update(property_reports.accountant_schedules(ledger.finance, start, end))
        for kind, filename in (("invoice", "receivables_aging.csv"), ("bill", "payables_aging.csv")):
            report = ledger.finance.documents.aging_report(kind, end)
            if report.rows:
                results[filename] = report
        if business_reports.marketplace_accounts(ledger):
            results["marketplace_settlement.csv"] = business_reports.marketplace_settlement(ledger, start, end, None)
        return results


def action_asset_rollforward(session, values, context):
    if not values:
        today = date.today()
        return form("Asset Rollforward", "handoff.asset_rollforward",
            date_fields(today.replace(month=1, day=1), today), button="Build Schedule")
    start, end = day(values["start"]), day(values["end"])
    result = handoff.asset_rollforward(session.service.business, start, end)
    return reports.display(session, "Asset Rollforward", result, detail=f"{start} through {end}", summary=False,
        csv_period=(("Business", session.service.business.name()), ("From", str(start)), ("Through", str(end))))


def action_marketplace_comparison(session, values, context):
    ledger = session.service.business
    options = marketplace_accounts(ledger)
    if not options:
        raise ValueError("Add a marketplace clearing account before comparing a statement.")
    if not values:
        today = date.today()
        fields = [field("account", "Marketplace", str(options[0][0]), kind="choice",
            options=[choice(key, name) for key, name in options])]
        fields.extend(date_fields(today.replace(month=1, day=1), today))
        fields.extend(field(key, title, "0.00") for key, title in (
            ("opening", "Statement opening balance"), ("sales", "Statement gross sales"),
            ("refunds", "Statement refunds"), ("fees", "Statement fees and expenses"),
            ("payouts", "Statement payouts"), ("other", "Other statement activity"), ("ending", "Statement ending balance")))
        return form("Compare Marketplace Statement", "handoff.marketplace_comparison", fields, button="Compare",
            detail="Use negative amounts for refunds, fees and outgoing payouts.")
    start, end = day(values["start"]), day(values["end"])
    reported = {
        "Opening Balance": dollars_to_cents(values["opening"]),
        "Gross Sales": dollars_to_cents(values["sales"]),
        "Refunds": dollars_to_cents(values["refunds"]),
        "Fees & Expenses": dollars_to_cents(values["fees"]),
        "Payouts": dollars_to_cents(values["payouts"]),
        "Other Activity": dollars_to_cents(values.get("other") or "0"),
        "Remaining Balance": dollars_to_cents(values["ending"]),
    }
    account = int(values["account"])
    result = handoff.marketplace_statement_comparison(ledger, start, end, account, reported)
    marketplace = dict(options)[account]
    return reports.display(session, "Marketplace Statement Comparison", result,
        detail=f"{marketplace} · {start} through {end}", summary=False,
        csv_period=(("Business", ledger.name()), ("Marketplace", marketplace), ("From", str(start)), ("Through", str(end))))
