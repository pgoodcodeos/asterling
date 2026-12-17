from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Iterable

from .business import BUSINESS_CATEGORY_ROLES, OWNER_EXPENSE_ROLES
from .cash_basis import payment_cash_activity
from .journal import (OPENING_EQUITY, TRANSFER_CLEARING, UNCLASSIFIED, UNRESOLVED_TRANSFERS, capital_account)
from .ledger_queries import LEDGER_AMOUNT_BASE, validate_date_range
from .models import ASSET_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES, LIABILITY_ACCOUNT_TYPES, ReportResult, cents_to_dollars

if TYPE_CHECKING:
    from sqlite3 import Row

    from .business import BusinessLedger
    from .journal import JournalAccount, JournalBalances, JournalEntry


REPORT_TITLES = {
    "profit_trend": "Monthly Profit & Loss", "financial_position": "Financial Position",
    "business_cash": "Business Cash Flow",
    "marketplace_settlement": "Marketplace Settlement", "tax_review": "Year-End Tax Review",
    "journal": "General Journal", "trial_balance": "Trial Balance", "general_ledger": "General Ledger",
}
SHARED_REPORT_MODES = frozenset({"financial_position", "journal"})
NET_PROFIT_LABEL = "Net Profit / Loss"
COMPARISON_NET_PROFIT_LABEL = f"Comparison {NET_PROFIT_LABEL}"
NON_OPERATING_LABEL = "Non-Operating Income / Loss"
COMPARISON_NON_OPERATING_LABEL = f"Comparison {NON_OPERATING_LABEL}"


def _shift_month(day: date, offset: int, *, month_end: bool = False) -> date:
    year, month = divmod((day.year - 1) * 12 + day.month - 1 + offset, 12)
    if not 0 <= year < 9999:
        raise ValueError("The comparison period is outside the supported calendar.")

    last_day = monthrange(year + 1, month + 1)[1]
    return date(year + 1, month + 1, last_day if month_end else min(day.day, last_day))


@dataclass(slots=True)
class _MonthlyProfit:
    month: str
    revenue: int = 0
    expenses: int = 0
    other: int = 0

    @property
    def profit(self) -> int:
        return self.revenue - self.expenses + self.other

    def cells(self) -> tuple[str, ...]:
        return (self.month, cents_to_dollars(self.revenue), cents_to_dollars(self.expenses),
            cents_to_dollars(self.profit))


def _monthly_profit(ledger: BusinessLedger, start: date, end: date) -> tuple[list[_MonthlyProfit], int]:
    validate_date_range(start, end)
    count = (end.year - start.year) * 12 + end.month - start.month + 1
    months = {}
    for index in range(count):
        month = _shift_month(start, index).isoformat()[:7]
        months[month] = _MonthlyProfit(month)

    review = set()
    for line in ledger._period_lines(start, end, include_detail=False):
        reason = ledger._review_reason(line)
        if reason:
            review.add(line["id"])
            continue
        role = ledger._profit_role(line, reason)
        if role is None:
            continue
        totals = months[line["transaction_date"][:7]]
        if role == "expense":
            totals.expenses -= line["amount"]
        elif role in {"income", "sales_return"}:
            totals.revenue += line["amount"]
        else:
            totals.other += line["amount"]

    return list(months.values()), len(review)


def profit_trend(ledger: BusinessLedger, start: date, end: date, comparison: str):
    if comparison not in {"none", "previous", "year"}:
        raise ValueError("Choose a comparison period.")

    with ledger.connection.read_snapshot():
        current, reviews = _monthly_profit(ledger, start, end)
        prior_reviews = 0
        prior = []
        comparison_period = None
        if comparison != "none":
            offset = -len(current) if comparison == "previous" else -12
            starts_at_month_end = start.day == monthrange(start.year, start.month)[1]
            prior_start = _shift_month(start, offset, month_end=starts_at_month_end)
            prior_end = _shift_month(end, offset, month_end=end.day == monthrange(end.year, end.month)[1])
            comparison_period = (prior_start, prior_end)
            prior, prior_reviews = _monthly_profit(ledger, prior_start, prior_end)

    headers = ("Month", "Net Revenue", "Operating Expenses", NET_PROFIT_LABEL)
    datasets = {
        "Net Revenue": [(row.month, row.revenue) for row in current],
        "Operating Expenses": [(row.month, row.expenses) for row in current],
    }
    current_has_other = any(row.other for row in current)
    if current_has_other:
        datasets[NON_OPERATING_LABEL] = [(row.month, row.other) for row in current]
    datasets[NET_PROFIT_LABEL] = [(row.month, row.profit) for row in current]
    if prior:
        headers += ("Comparison Month", "Comparison Net Revenue", "Comparison Operating Expenses",
            COMPARISON_NET_PROFIT_LABEL)
        datasets[COMPARISON_NET_PROFIT_LABEL] = [(row.month, previous.profit) for row, previous in zip(current, prior)]

    show_other = current_has_other or any(row.other for row in prior)
    if show_other:
        headers += (NON_OPERATING_LABEL,)
        if prior:
            headers += (COMPARISON_NON_OPERATING_LABEL,)

    rows = []
    for index, row in enumerate(current):
        cells = row.cells()
        if prior:
            cells += prior[index].cells()
        if show_other:
            cells += (cents_to_dollars(row.other),)
            if prior:
                cells += (cents_to_dollars(prior[index].other),)
        rows.append(cells)

    warning = ""
    if reviews or prior_reviews:
        warning = f"Provisional · Review {reviews} transactions"
        if prior:
            warning += f" and {prior_reviews} in comparison"
    report = ReportResult(headers, tuple(rows), 0, sum(row.revenue for row in current),
        sum(row.expenses for row in current), sum(row.profit for row in current), warning=warning)
    return report, datasets, comparison_period


def _accounts(ledger: BusinessLedger):
    return ledger.connection.execute(
        """SELECT id, name, account_type, business_role, opening_balance, opening_date, is_archived
           FROM accounts ORDER BY name COLLATE NOCASE"""
    ).fetchall()


def posted_balances(ledger: BusinessLedger, through: date) -> dict[int, int]:
    """Posted register balances, including archived accounts, in one indexed query.

    Add complete months from the cache. Only a mid-month cutoff needs to read
    transactions, and only for that month. Keep high/low cents separate in SQL.
    """
    month = through.isoformat()[:7]
    complete = through.day == monthrange(through.year, through.month)[1]
    operator = "<=" if complete else "<"
    partial = "" if complete else f"""
        UNION ALL
        SELECT a.id, t.amount / {LEDGER_AMOUNT_BASE}, t.amount % {LEDGER_AMOUNT_BASE}
        FROM accounts a CROSS JOIN transactions t
        WHERE t.account_id = a.id AND t.transaction_state = 'posted'
          AND t.transaction_date BETWEEN :first AND :through"""
    rows = ledger.connection.execute(
        f"""WITH amounts(account_id, high, low) AS (
                SELECT account_id, posted_high, posted_low FROM ledger_monthly_totals WHERE month {operator} :month
                {partial}
            )
            SELECT a.id, CASE WHEN a.opening_date > :through THEN 0 ELSE a.opening_balance END,
                   COALESCE(SUM(m.high), 0), COALESCE(SUM(m.low), 0)
            FROM accounts a LEFT JOIN amounts m ON a.id = m.account_id GROUP BY a.id""",
        {"month": month, "first": f"{month}-01", "through": through.isoformat()},
    )
    return {key: opening + high * LEDGER_AMOUNT_BASE + low for key, opening, high, low in rows}


def opening_balances(ledger: BusinessLedger, start: date) -> dict[int, int]:
    if start == date.min:
        return dict(ledger.connection.execute(
            "SELECT id, CASE WHEN opening_date IS NULL THEN opening_balance ELSE 0 END FROM accounts"))
    return posted_balances(ledger, start - timedelta(days=1))


def financial_position(ledger: BusinessLedger, through: date) -> ReportResult:
    with ledger.connection.read_snapshot():
        snapshot = ledger.journal.snapshot(through) if ledger.name() else None
        return _financial_position(ledger, through, snapshot)


def _financial_position(ledger: BusinessLedger, through: date, snapshot: JournalBalances | None) -> ReportResult:
    assets, liabilities = 0, 0
    rows = []
    equity = ()
    review_items = ()
    registers = posted_balances(ledger, through)
    # Show the components of net tangible balances without including them twice in totals.
    components = defaultdict(lambda: defaultdict(int))
    for item in ledger.finance.property.snapshots(through):
        if item.account_id is not None and not item.disposal:
            amounts = components[item.account_id]
            amounts["Adjusted cost"] += item.cost
            amounts["Accumulated depreciation"] -= item.depreciation
            amounts["Impairment"] -= item.impairment
    # Separate advances by party instead of offsetting them against other parties' open documents.
    if snapshot is not None:
        for advance in ledger.finance.documents.unapplied(through):
            amount = advance["balance"]
            if advance["kind"] == "invoice":
                registers[advance["ledger_account_id"]] += amount
                liabilities += amount
                rows.append(("Liabilities", "Customer Advances", advance["party"], cents_to_dollars(-amount)))
            else:
                registers[advance["ledger_account_id"]] -= amount
                assets += amount
                rows.append(("Assets", "Vendor Advances", advance["party"], cents_to_dollars(amount)))
    for account in _accounts(ledger):
        balance = registers[account["id"]]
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

        liability = kind.casefold() in LIABILITY_ACCOUNT_TYPES or role == "owner_reimbursements"
        if snapshot is None and balance:
            liability = kind not in ASSET_ACCOUNT_TYPES and balance < 0
        if liability:
            liabilities -= balance
            side = "Liabilities"
        else:
            assets += balance
            side = "Assets"

        rows.append((side, section, account["name"], cents_to_dollars(balance)))
        if account["id"] in components:
            amounts = components[account["id"]]
            unassigned = balance - sum(amounts.values())
            if unassigned:
                amounts["Unassigned balance"] = unassigned
            rows.extend(("Asset detail", label, account["name"], cents_to_dollars(amount))
                for label, amount in amounts.items() if amount or label == "Adjusted cost")

    if snapshot is not None:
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
    with ledger.journal.read_entries(start, end, include_opening=include_opening) as entries:
        return _general_journal(entries)


def _general_journal(entries: Iterable[JournalEntry]) -> ReportResult:
    rows = []
    ids = []
    count = 0
    for count, entry in enumerate(entries, 1):
        day = entry.date.isoformat() if entry.date else ""
        for posting in entry.postings:
            ids.append(-entry.equity_transfer_id if entry.equity_transfer_id is not None else posting.transaction_id)
            rows.append((str(posting.transaction_id or ""), day, entry.description, posting.account.name,
                posting.account.account_type, *_sides(posting.amount), entry.memo, entry.reference))

    headers = ("Transaction ID", "Date", "Description", "Account", "Type", "Debit", "Credit", "Memo", "Entry ID")
    return ReportResult(headers, tuple(rows), count, 0, 0, 0, row_ids=tuple(ids))


def _cash_section(ledger: BusinessLedger, line: Row, start: str, end: str) -> str | None:
    if line["asset_activity"] == "sale":
        return "Asset Sale Proceeds"
    if line["asset_activity"] == "purchase" and line["transfer_group"] is not None:
        return "Capitalized Asset Purchases"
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

            if kind == "Sales Tax Payable":
                return "Sales Tax Collections & Remittances"

            if kind in {"Accounts Payable", "Accounts Receivable"}:
                return "Operating Cash Activity"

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
    reason = ledger._review_reason(line)
    if ledger._operating_line(line, reason):
        return "Operating Cash Activity"

    if role in {"other_income", "other_expense"} and reason is None:
        return "Other Income & Expense Payments"

    if role == "owner_equity" and reason is None:
        return "Owner Financing"

    if role == "tax_review" and line["category"].casefold() == "equipment purchases":
        return "Equipment Purchases"

    return "Other Cash Activity"


def business_cash_flow(ledger: BusinessLedger, start: date, end: date) -> ReportResult:
    validate_date_range(start, end)
    totals = dict.fromkeys(("Operating Cash Activity", "Marketplace Settlements", "Card & Owner Reimbursement Payments",
        "Other Income & Expense Payments", "Sales Tax Collections & Remittances", "Unapplied Document Payments & Refunds",
        "Equipment Purchases", "Capitalized Asset Purchases", "Asset Sale Proceeds", "Asset Account Transfers",
        "Debt Financing",
        "Owner Financing", "Cash Transfers in Transit",
        "Other Cash Activity"), 0)
    transaction_ids = set()
    balance_adjustments = 0
    with ledger.connection.read_snapshot():
        accounts = [account for account in _accounts(ledger)
            if account["account_type"] in CASH_ACCOUNT_TYPES and account["business_role"] is None]
        before = opening_balances(ledger, start)
        after = posted_balances(ledger, end)
        opening = sum(before[account["id"]] for account in accounts)
        closing = sum(after[account["id"]] for account in accounts)
        start_date, end_date = start.isoformat(), end.isoformat()
        added = sum(a["opening_balance"] for a in accounts if a["opening_date"]
            and start_date <= a["opening_date"] <= end_date)
        allocated_payments = payment_cash_activity(ledger, start, end)
        for line in ledger._period_lines(start, end, funds="cash", include_detail=False):
            if line["transfer_group"] is None and line["category"].casefold() == "balance adjustment":
                balance_adjustments += line["amount"]
                continue

            allocated = allocated_payments.get(line["id"])
            if allocated and sum(allocated.values()) == line["amount"]:
                transaction_ids.add(line["id"])
                for section, amount in allocated.items():
                    totals[section] += amount
                continue

            section = _cash_section(ledger, line, start_date, end_date)
            if section is None:
                continue

            transaction_ids.add(line["id"])
            totals[section] += line["amount"]

    for section in ("Capitalized Asset Purchases", "Asset Sale Proceeds", "Asset Account Transfers",
        "Other Income & Expense Payments", "Sales Tax Collections & Remittances", "Unapplied Document Payments & Refunds"):
        if totals[section] == 0:
            del totals[section]

    net = sum(totals.values())
    difference = closing - opening - net - added - balance_adjustments
    bridge = tuple((label, amount) for label, amount in (("Dated Opening Balances", added),
        ("Balance Adjustments", balance_adjustments), ("Unexplained Balance Difference", difference)) if amount)
    opening_and_movement = (("Opening Cash", opening), *totals.items())
    closing_balance = ("Closing Cash", closing)
    series = (*opening_and_movement, *bridge, closing_balance)
    rows = tuple((section, cents_to_dollars(amount)) for section, amount in (
        *opening_and_movement, ("Net Cash Movement", net), *bridge, closing_balance))
    return ReportResult(("Activity", "Amount"), rows,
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

        before = opening_balances(ledger, start)
        after = posted_balances(ledger, end)
        start_date, end_date = start.isoformat(), end.isoformat()
        for key, account in accounts.items():
            opening, closing = before[key], after[key]
            if account["opening_date"] and start_date <= account["opening_date"] <= end_date:
                activity[key]["Other Activity"] += account["opening_balance"]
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
    asset_transfer_lines = 0
    for line in ledger._period_lines(start, end, posted_only=True):
        role = line["business_role"]
        reason = ledger._review_reason(line)
        transfer = line["transfer_group"] is not None or reason == "Unlinked transfer"
        flagged = bool(line["is_tax_related"])
        asset_review = line["asset_activity"] in {"purchase", "sale", "write_off"}
        if not flagged and not asset_review and (transfer or reason == "System adjustment" or role == "owner_equity"):
            continue

        missing = not line["receipts"] and line["amount"] < 0 and not transfer and (
            role is None or role in OWNER_EXPENSE_ROLES)
        reasons = [item for item in (reason, "Asset activity" if asset_review else "", "Tax-related flag" if flagged else "", "No receipt" if missing else "")
            if item]
        if transfer:
            if asset_review and not flagged:
                asset_transfer_lines += 1
            else:
                flagged_transfer_lines += 1
        else:
            values = totals[line["category"], "Book gain or loss" if asset_review else BUSINESS_CATEGORY_ROLES[role]]
            values[0] += line["amount"]
            values[1] += bool(reasons)
            values[2] += missing

        transaction_ids.add(line["id"])
        details.append((str(line["id"]), line["transaction_date"], line["account"], line["payee"], line["category"],
            cents_to_dollars(line["amount"]), str(line["receipts"]), ", ".join(reasons), line["memo"]))

    categories = sorted(totals.items(), key=lambda item: item[0][0].casefold())
    rows = tuple((category, role, cents_to_dollars(amount), str(flagged), str(missing))
        for (category, role), (amount, flagged, missing) in categories)
    if asset_transfer_lines:
        rows += (("Asset purchases and sale proceeds", "Transfer", "", str(asset_transfer_lines), "0"),)
    if flagged_transfer_lines:
        rows += (("Flagged Transfers", "Transfer", "", str(flagged_transfer_lines), "0"),)

    summary = ReportResult(("Category", "Business Role", "Amount", "Lines to Review", "Lines Without Receipts"), rows,
        len(transaction_ids), 0, 0, 0)
    detail = ReportResult(("Transaction ID", "Date", "Account", "Payee", "Category", "Amount", "Receipts",
        "Review Reasons", "Memo"), tuple(details), len(transaction_ids), 0, 0, 0)
    return summary, detail


def _account_order(account):
    return account.account_type, account.name.casefold(), account.key


def _sides(amount: int):
    return (cents_to_dollars(amount) if amount > 0 else "",
        cents_to_dollars(-amount) if amount < 0 else "")


def trial_balance(ledger: BusinessLedger, through: date) -> ReportResult:
    """Unclosed balances include all earnings since the start of the book."""
    ledger.require_configured()
    return _trial_balance(ledger.journal.balances(through))


def _trial_balance(balances: dict[JournalAccount, int]) -> ReportResult:
    rows = [(account.account_type, account.name, *_sides(balances[account]))
        for account in sorted(balances, key=_account_order) if balances[account]]
    debit = sum(value for value in balances.values() if value > 0)
    credit = -sum(value for value in balances.values() if value < 0)
    rows.append(("Totals", "", cents_to_dollars(debit), cents_to_dollars(credit)))
    if debit != credit:
        rows.append(("Out of balance", "", *_sides(credit - debit)))
    return ReportResult(("Type", "Account", "Debit", "Credit"), tuple(rows), len(rows) - 1,
        debit, credit, debit - credit)


def general_ledger(ledger: BusinessLedger, start: date, end: date) -> ReportResult:
    """Keep each posting's journal reference and carry prior debits and credits forward."""
    ledger.require_configured()
    validate_date_range(start, end)
    with ledger.connection.read_snapshot():
        opening = ledger.journal.opening_totals(start)
        with ledger.journal.read_entries(start, end) as entries:
            return _general_ledger(opening.accounts, entries)


def _general_ledger(opening: dict[JournalAccount, int], entries: Iterable[JournalEntry]) -> ReportResult:
    activity = defaultdict(list)
    count = 0
    for entry in entries:
        for posting in entry.postings:
            activity[posting.account].append((entry, posting.amount))
            count += 1
    rows = []
    for account in sorted(opening.keys() | activity.keys(), key=_account_order):
        balance = opening.get(account, 0)
        if not balance and not activity[account]:
            continue
        prefix = account.account_type, account.name
        rows.append((*prefix, "", "", "Opening", "", "", cents_to_dollars(balance), ""))
        for entry, change in activity[account]:
            balance += change
            rows.append((*prefix, str(entry.date), entry.reference, entry.description, *_sides(change),
                cents_to_dollars(balance), entry.memo))
        rows.append((*prefix, "", "", "Closing", "", "", cents_to_dollars(balance), ""))
    return ReportResult(("Type", "Account", "Date", "Entry ID", "Description", "Debit", "Credit",
        "Balance (debit positive)", "Memo"), tuple(rows), count, 0, 0, 0)


@dataclass(frozen=True)
class JournalReports:
    trial_balance: ReportResult
    general_ledger: ReportResult
    financial_position: ReportResult
    general_journal: ReportResult


def journal_reports(ledger: BusinessLedger, start: date, end: date) -> JournalReports:
    """Build the accountant's statements from one pass over history and one over the period."""
    validate_date_range(start, end)
    with ledger.connection.read_snapshot():
        ledger.require_configured()
        totals = ledger.journal.opening_totals(start)
        entries = ledger.journal.entries(start, end)
        general = _general_ledger(totals.accounts, entries)
        for entry in entries:
            totals.add(entry.postings)
        closing = totals.snapshot()
        return JournalReports(_trial_balance(closing.accounts), general,
            _financial_position(ledger, end, closing), _general_journal(entries))
