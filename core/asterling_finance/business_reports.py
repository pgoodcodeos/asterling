from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from typing import TYPE_CHECKING

from .business import BUSINESS_CATEGORY_ROLES, OWNER_EXPENSE_ROLES
from .journal import (OPENING_EQUITY, TRANSFER_CLEARING, UNCLASSIFIED, UNRESOLVED_TRANSFERS, capital_account)
from .ledger_queries import validate_date_range
from .models import ASSET_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES, LIABILITY_ACCOUNT_TYPES, ReportResult, cents_to_dollars

if TYPE_CHECKING:
    from sqlite3 import Row

    from .business import BusinessLedger


REPORT_TITLES = {
    "profit_trend": "Monthly Profit & Loss", "financial_position": "Financial Position",
    "business_cash": "Business Cash Flow",
    "marketplace_settlement": "Marketplace Settlement", "tax_review": "Year-End Tax Review",
    "journal": "General Journal",
}
SHARED_REPORT_MODES = frozenset({"financial_position", "journal"})


def _shift_month(day: date, offset: int, *, month_end: bool = False) -> date:
    year, month = divmod((day.year - 1) * 12 + day.month - 1 + offset, 12)
    if not 0 <= year < 9999:
        raise ValueError("The comparison period is outside the supported calendar.")

    last_day = monthrange(year + 1, month + 1)[1]
    return date(year + 1, month + 1, last_day if month_end else min(day.day, last_day))


def _monthly_profit(ledger: BusinessLedger, start: date, end: date) -> list[tuple[str, int, int, int]]:
    revenue: dict[str, int] = defaultdict(int)
    expenses: dict[str, int] = defaultdict(int)
    for line in ledger._period_lines(start, end, posted_only=True, include_detail=False):
        if ledger._operating_line(line, ledger._review_reason(line)):
            month = line["transaction_date"][:7]
            if line["business_role"] == "expense":
                expenses[month] -= line["amount"]
            else:
                revenue[month] += line["amount"]

    months = (end.year - start.year) * 12 + end.month - start.month + 1
    rows = []
    for index in range(months):
        month = _shift_month(start, index).isoformat()[:7]
        rows.append((month, revenue[month], expenses[month], revenue[month] - expenses[month]))

    return rows


def profit_trend(ledger: BusinessLedger, start: date, end: date, comparison: str):
    if comparison not in {"none", "previous", "year"}:
        raise ValueError("Choose a comparison period.")

    with ledger.connection.read_snapshot():
        current = _monthly_profit(ledger, start, end)
        prior = []
        comparison_period = None
        if comparison != "none":
            offset = -len(current) if comparison == "previous" else -12
            starts_at_month_end = start.day == monthrange(start.year, start.month)[1]
            prior_start = _shift_month(start, offset, month_end=starts_at_month_end)
            prior_end = _shift_month(end, offset, month_end=end.day == monthrange(end.year, end.month)[1])
            comparison_period = (prior_start, prior_end)
            prior = _monthly_profit(ledger, prior_start, prior_end)

    headers = ("Month", "Revenue", "Expenses", "Profit")
    datasets = {name: [(row[0], row[index]) for row in current]
        for index, name in enumerate(headers[1:], start=1)}
    rows = [(month, *(cents_to_dollars(amount) for amount in amounts)) for month, *amounts in current]
    if prior:
        headers += ("Comparison Month", "Comparison Revenue", "Comparison Expenses", "Comparison Profit")
        datasets["Comparison Profit"] = [(row[0], previous[3]) for row, previous in zip(current, prior)]
        rows = [(*row, previous[0], *(cents_to_dollars(amount) for amount in previous[1:]))
            for row, previous in zip(rows, prior)]

    revenue = sum(row[1] for row in current)
    expenses = sum(row[2] for row in current)
    return ReportResult(headers, tuple(rows), 0, revenue, expenses, revenue - expenses), datasets, comparison_period


def _accounts(ledger: BusinessLedger):
    return ledger.connection.execute(
        """SELECT id, name, account_type, business_role, opening_balance, is_archived
           FROM accounts ORDER BY name COLLATE NOCASE"""
    ).fetchall()


def _closing_balance(ledger: BusinessLedger, account: Row, through: date) -> int:
    return ledger.finance.balance_on(account["id"], through, posted_only=True)


def financial_position(ledger: BusinessLedger, through: date) -> ReportResult:
    assets, liabilities = 0, 0
    rows = []
    equity = ()
    review_items = ()
    with ledger.connection.read_snapshot():
        for account in _accounts(ledger):
            balance = _closing_balance(ledger, account, through)
            if account["is_archived"] and not balance:
                continue

            role = account["business_role"]
            kind = account["account_type"]
            if role == "owner_reimbursements":
                section = "Due to Owner" if balance < 0 else "Owner Reimbursements"
            elif role == "marketplace":
                section = "Marketplace Clearing"
            elif kind in CASH_ACCOUNT_TYPES:
                section = "Cash & Bank Accounts"
            else:
                section = kind

            if kind not in ASSET_ACCOUNT_TYPES and (balance < 0 or (
                balance == 0 and kind.casefold() in LIABILITY_ACCOUNT_TYPES
            )):
                liabilities -= balance
                side = "Liabilities"
            else:
                assets += balance
                side = "Assets"

            rows.append((side, section, account["name"], cents_to_dollars(balance)))

        if ledger.name():
            snapshot = ledger.journal.snapshot(through)
            balances = snapshot.accounts
            transfers_receivable = sum(amount for amount in snapshot.open_transfers if amount > 0)
            transfers_payable = sum(amount for amount in snapshot.open_transfers if amount < 0)
            if transfers_receivable:
                rows.append(("Assets", "Transfer Clearing", TRANSFER_CLEARING.name,
                    cents_to_dollars(transfers_receivable)))
                assets += transfers_receivable

            if transfers_payable:
                rows.append(("Liabilities", "Transfer Clearing", TRANSFER_CLEARING.name,
                    cents_to_dollars(transfers_payable)))
                liabilities -= transfers_payable

            credits_by_type: dict[str, int] = defaultdict(int)
            for account, balance in balances.items():
                credits_by_type[account.account_type] -= balance

            earnings = sum(credits_by_type[kind] for kind in ("Income", "Expense", "Gain or Loss"))
            capital = [capital_account(account["id"], account["name"]) for account in ledger.equity_accounts()]
            equity = tuple(("Capital", account.name, snapshot.credit_balance(account)) for account in capital) + (
                ("Capital", OPENING_EQUITY.name, snapshot.credit_balance(OPENING_EQUITY)),
                ("Earnings", "Accumulated Profit / Loss", earnings),
                ("Other Activity", "Other Net Activity", credits_by_type["Other Activity"]),
            )
            review_items = tuple((account.name, snapshot.credit_balance(account))
                for account in (UNCLASSIFIED, UNRESOLVED_TRANSFERS) if account in balances)

    net = assets - liabilities
    totals = (
        ("Total Tracked Assets", assets), ("Total Tracked Liabilities", -liabilities), ("Net Tracked Assets", net),
    )
    rows.sort(key=lambda row: (row[0], row[1].casefold(), row[2].casefold()))
    if equity:
        rows.extend(("Equity", section, label, cents_to_dollars(amount)) for section, label, amount in equity
            if section in {"Capital", "Earnings"} or amount)
        total_equity = sum(amount for _, _, amount in equity)
        totals += (("Total Equity", total_equity),)
        total_review = sum(amount for _, amount in review_items)
        if review_items:
            rows.extend(("Items to Review", "Review", label, cents_to_dollars(amount))
                for label, amount in review_items)
            totals += (("Equity and Items to Review", total_equity + total_review),)

        if difference := net - total_equity - total_review:
            totals += (("Unreconciled Difference", difference),)

    rows.extend(("Totals", label, "", cents_to_dollars(amount)) for label, amount in totals)
    return ReportResult(("Section", "Account Group", "Account", "Balance"), tuple(rows), 0, 0, 0, net, totals)


def general_journal(ledger: BusinessLedger, start: date, end: date, *, include_opening: bool = False) -> ReportResult:
    rows = []
    ids = []
    count = 0
    with ledger.journal.read_entries(start, end, include_opening=include_opening) as entries:
        for count, entry in enumerate(entries, 1):
            day = entry.date.isoformat() if entry.date else ""
            for posting in entry.postings:
                ids.append(-entry.equity_transfer_id if entry.equity_transfer_id is not None else posting.transaction_id)
                rows.append((str(posting.transaction_id or ""), day, entry.description, posting.account.name,
                    posting.account.account_type, cents_to_dollars(posting.amount) if posting.amount > 0 else "",
                    cents_to_dollars(-posting.amount) if posting.amount < 0 else "", entry.memo, entry.reference))

    headers = ("Transaction ID", "Date", "Description", "Account", "Type", "Debit", "Credit", "Memo", "Entry ID")
    return ReportResult(headers, tuple(rows), count, 0, 0, 0, row_ids=tuple(ids))


def _opening_balance(ledger: BusinessLedger, account: Row, start: date) -> int:
    if start == date.min:
        return account["opening_balance"]

    return _closing_balance(ledger, account, start - timedelta(days=1))


def _cash_section(ledger: BusinessLedger, line: Row, start: str, end: str) -> str | None:
    if line["transfer_group"] is not None:
        role = line["counterpart_role"]
        kind = line["counterpart_type"]
        posted = line["counterpart_state"] == "posted"
        if kind in CASH_ACCOUNT_TYPES and role is None:
            return None if posted and start <= line["counterpart_date"] <= end else "Cash Transfers in Transit"

        if posted:
            if role == "marketplace":
                return "Marketplace Settlements"

            if kind == "Credit Card" or role == "owner_reimbursements":
                return "Card & Owner Reimbursement Payments"

            if kind == "Loan":
                return "Debt Financing"

            if line["counterpart_asset_activity"] == "purchase":
                return "Capitalized Asset Purchases"

            if line["counterpart_asset_activity"] == "sale":
                return "Asset Sale Proceeds"

            if kind in ASSET_ACCOUNT_TYPES:
                return "Asset Account Transfers"

        return "Other Cash Activity"

    role = line["business_role"]
    category = line["category"].casefold()
    reason = ledger._review_reason(line)
    if ledger._operating_line(line, reason):
        return "Operating Cash Activity"

    if role == "owner_equity" and reason is None:
        return "Owner Financing"

    if role == "tax_review" and category == "equipment purchases":
        return "Equipment Purchases"

    if role == "non_operating" and category == "loan principal":
        return "Debt Financing"

    return "Other Cash Activity"


def business_cash_flow(ledger: BusinessLedger, start: date, end: date) -> ReportResult:
    totals = dict.fromkeys(("Operating Cash Activity", "Marketplace Settlements", "Card & Owner Reimbursement Payments",
        "Equipment Purchases", "Capitalized Asset Purchases", "Asset Sale Proceeds", "Asset Account Transfers",
        "Debt Financing",
        "Owner Financing", "Cash Transfers in Transit",
        "Other Cash Activity"), 0)
    transaction_ids = set()
    with ledger.connection.read_snapshot():
        accounts = [account for account in _accounts(ledger)
            if account["account_type"] in CASH_ACCOUNT_TYPES and account["business_role"] is None]
        opening = sum(_opening_balance(ledger, account, start) for account in accounts)
        closing = sum(_closing_balance(ledger, account, end) for account in accounts)
        start_date, end_date = start.isoformat(), end.isoformat()
        for line in ledger._period_lines(start, end, funds="cash", include_detail=False):
            section = _cash_section(ledger, line, start_date, end_date)
            if section is None:
                continue

            transaction_ids.add(line["id"])
            totals[section] += line["amount"]

    for section in ("Capitalized Asset Purchases", "Asset Sale Proceeds", "Asset Account Transfers"):
        if totals[section] == 0:
            del totals[section]

    difference = closing - opening - sum(totals.values())
    if difference:
        totals["Unexplained Balance Difference"] = difference

    series = (("Opening Cash", opening), *totals.items(), ("Closing Cash", closing))
    rows = tuple((section, cents_to_dollars(amount)) for section, amount in series)
    net = closing - opening
    return ReportResult(("Activity", "Amount"), (*rows[:-1], ("Net Change in Cash", cents_to_dollars(net)), rows[-1]),
        len(transaction_ids), 0, 0, net, series if accounts else ())


def marketplace_accounts(ledger: BusinessLedger):
    return [(row["id"], row["name"]) for row in _accounts(ledger) if row["business_role"] == "marketplace"]


def marketplace_settlement(ledger: BusinessLedger, start: date, end: date, account_id: int | None) -> ReportResult:
    labels = ("Opening Balance", "Gross Sales", "Refunds", "Fees & Expenses", "Payouts", "Other Activity",
        "Remaining Balance")
    rows = []
    transaction_ids = set()
    with ledger.connection.read_snapshot():
        accounts = {row["id"]: row for row in _accounts(ledger)
            if row["business_role"] == "marketplace" and (account_id is None or row["id"] == account_id)}
        if not accounts:
            raise ValueError("Choose an existing marketplace clearing account.")

        activity = {key: dict.fromkeys(labels[1:-1], 0) for key in accounts}
        for line in ledger._period_lines(start, end, funds="marketplace", account_id=account_id, include_detail=False):
            role = line["business_role"]
            if (line["amount"] < 0 and line["transfer_group"] is not None and line["counterpart_state"] == "posted"
                and line["counterpart_type"] in CASH_ACCOUNT_TYPES and line["counterpart_role"] is None):
                section = "Payouts"
            elif ledger._operating_line(line, ledger._review_reason(line)):
                section = {"income": "Gross Sales", "sales_return": "Refunds", "expense": "Fees & Expenses"}[role]
            else:
                section = "Other Activity"

            transaction_ids.add(line["id"])
            activity[line["account_id"]][section] += line["amount"]

        for key, account in accounts.items():
            opening = _opening_balance(ledger, account, start)
            closing = _closing_balance(ledger, account, end)
            rows.append((opening, *activity[key].values(), closing))

    totals = tuple(map(sum, zip(*rows)))
    headers = ("Marketplace", *labels, "Balance Difference")
    report_rows = tuple((account["name"], *(cents_to_dollars(amount) for amount in amounts),
        cents_to_dollars(amounts[-1] - sum(amounts[:-1]))) for account, amounts in zip(accounts.values(), rows))
    series = tuple(zip(labels, totals))
    difference = totals[-1] - sum(totals[:-1])
    if difference:
        series = (*series[:-1], ("Unexplained Balance Difference", difference), series[-1])

    return ReportResult(headers, report_rows, len(transaction_ids), 0, 0, totals[-1] - totals[0], series)


def tax_review(ledger: BusinessLedger, start: date, end: date) -> tuple[ReportResult, ReportResult]:
    totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    details = []
    transaction_ids = set()
    flagged_transfer_lines = 0
    for line in ledger._period_lines(start, end, posted_only=True):
        role = line["business_role"]
        reason = ledger._review_reason(line)
        transfer = line["transfer_group"] is not None or reason == "Unlinked transfer"
        flagged = bool(line["is_tax_related"])
        if not flagged and (transfer or reason == "System adjustment" or role in {"owner_equity", "non_operating"}):
            continue

        missing = not line["receipts"] and line["amount"] < 0 and not transfer and (
            role is None or role in OWNER_EXPENSE_ROLES)
        reasons = [item for item in (reason, "Tax-related flag" if flagged else "", "No receipt" if missing else "")
            if item]
        if transfer:
            flagged_transfer_lines += 1
        else:
            values = totals[line["category"], BUSINESS_CATEGORY_ROLES[role]]
            values[0] += line["amount"]
            values[1] += bool(reasons)
            values[2] += missing

        transaction_ids.add(line["id"])
        details.append((str(line["id"]), line["transaction_date"], line["account"], line["payee"], line["category"],
            cents_to_dollars(line["amount"]), str(line["receipts"]), ", ".join(reasons), line["memo"]))

    categories = sorted(totals.items(), key=lambda item: item[0][0].casefold())
    rows = tuple((category, role, cents_to_dollars(amount), str(flagged), str(missing))
        for (category, role), (amount, flagged, missing) in categories)
    if flagged_transfer_lines:
        rows += (("Flagged Transfers", "Transfer", "", str(flagged_transfer_lines), "0"),)

    summary = ReportResult(("Category", "Business Role", "Amount", "Lines to Review", "Lines Without Receipts"), rows,
        len(transaction_ids), 0, 0, 0)
    detail = ReportResult(("Transaction ID", "Date", "Account", "Payee", "Category", "Amount", "Receipts",
        "Review Reasons", "Memo"), tuple(details), len(transaction_ids), 0, 0, 0)
    return summary, detail
