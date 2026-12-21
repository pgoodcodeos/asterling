"""Schedule and post the expense allocations for prepaid owner purchases."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path
from sqlite3 import Cursor, Row
from typing import TYPE_CHECKING, Iterator

from . import adjustments
from .business import OWNER_EXPENSE_ROLES
from .journal import OWNER_CAPITAL_ID
from .models import TransactionSplit

if TYPE_CHECKING:
    from .business import BusinessLedger

PREPAID_ACCOUNT = "Prepaid Expenses"


def _term_end(start: date, months: int) -> date:
    if type(months) is not int or months <= 0:
        raise ValueError("Enter a positive whole number of months for the prepaid term.")

    year, month_index = divmod(start.year * 12 + start.month - 1 + months, 12)
    month = month_index + 1
    if year > date.max.year:
        raise ValueError("The prepaid term ends outside the supported date range.")

    return date(year, month, min(start.day, monthrange(year, month)[1]))


def _allocations(start: date, end: date, amount: int) -> Iterator[tuple[str, int]]:
    # Round the cumulative cost at each month end so the final posting uses every cent.
    last_day = end - timedelta(days=1)
    total_days = (end - start).days
    recognized = 0
    current = start
    while current <= last_day:
        month_end = current.replace(day=monthrange(current.year, current.month)[1])
        posting_date = min(month_end, last_day)
        elapsed_days = (posting_date - start).days + 1
        cumulative = (amount * elapsed_days * 2 + total_days) // (2 * total_days)
        if cumulative > recognized:
            yield posting_date.isoformat(), cumulative - recognized

        recognized = cumulative
        current = posting_date + timedelta(days=1)


def eligible_accounts(ledger: BusinessLedger) -> dict[int, str]:
    return {row["id"]: row["name"] for row in ledger.finance.active_ordinary_accounts(("Current Asset",))
        if row["name"].casefold() != adjustments.REGISTER_NAME.casefold()}


def _account(ledger: BusinessLedger, account_id: int | None) -> int:
    eligible = eligible_accounts(ledger)
    if account_id is not None:
        if account_id not in eligible:
            raise ValueError("Choose an active Current Asset account for the prepayment.")

        return account_id

    existing = next((key for key, name in eligible.items() if name.casefold() == PREPAID_ACCOUNT.casefold()), None)
    if existing is not None:
        return existing

    if ledger.connection.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE", (PREPAID_ACCOUNT,)).fetchone():
        raise ValueError("Restore Prepaid Expenses as a Current Asset or choose another prepaid expense account.")

    return ledger.finance.add_account(PREPAID_ACCOUNT, "Current Asset")


def record_owner_paid(ledger: BusinessLedger, paid_on: date, payee: str, amount: int, category_id: int, memo: str, *,
        start: date, months: int, account_id: int | None = None, reimburse: bool = False,
        equity_id: int | None = None, receipt: Path | str | None = None) -> int:
    if type(amount) is not int or not 0 < amount < 2**63:
        raise ValueError("Enter a positive expense amount.")

    if not payee.strip():
        raise ValueError("Enter a vendor.")

    if start < paid_on:
        raise ValueError("Choose a coverage start on or after the payment date.")

    end = _term_end(start, months)
    with ledger.connection.atomic():
        ledger.require_configured()
        if not any(key == category_id and role in OWNER_EXPENSE_ROLES for key, _, role in ledger.category_roles()):
            raise ValueError("Choose an operating expense or tax review category.")

        account = _account(ledger, account_id)
        if reimburse:
            funding = TransactionSplit("Transfer", amount, ledger.get_or_add_owner_reimbursement_account())
        else:
            owner = OWNER_CAPITAL_ID if equity_id is None else equity_id
            funding = TransactionSplit("", amount, equity_account_id=owner)

        description = f"Prepaid expense · {start} through {end - timedelta(days=1)}"
        if cleaned_memo := memo.strip():
            description += f" · {cleaned_memo}"

        entry = adjustments.record(ledger, paid_on, description,
            (TransactionSplit("Transfer", -amount, account), funding), payee_id=ledger.finance._payee_id(payee))
        ledger.connection.executemany("""INSERT INTO prepaid_expense_allocations
            (purchase_id, posting_date, account_id, category_id, amount) VALUES (?, ?, ?, ?, ?)""",
            ((entry, when, account, category_id, portion) for when, portion in _allocations(start, end, amount)))
        if receipt:
            ledger.finance.add_attachment(entry, receipt)

        return entry


def unposted(ledger: BusinessLedger, through: date) -> Cursor:
    """Read the schedule as of a reporting date, including future review dates."""
    return ledger.connection.execute("""SELECT allocation.purchase_id, allocation.posting_date, allocation.account_id,
            allocation.amount, purchase.payee_id, payee.name AS payee, category.name AS category,
            account.name AS account, purchase.memo
        FROM prepaid_expense_allocations allocation
        JOIN transactions purchase ON purchase.id = allocation.purchase_id
        JOIN payees payee ON payee.id = purchase.payee_id
        JOIN categories category ON category.id = allocation.category_id
        JOIN accounts account ON account.id = allocation.account_id
        WHERE allocation.posting_date <= ? AND allocation.posting_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM journal_adjustments WHERE reverses = allocation.purchase_id)
        ORDER BY allocation.posting_date, allocation.purchase_id""", (through.isoformat(),))


def due(ledger: BusinessLedger, through: date) -> list[Row]:
    if through > date.today():
        raise ValueError("Choose a through date on or before today.")

    return unposted(ledger, through).fetchall()


def post_due(ledger: BusinessLedger, through: date) -> int:
    with ledger.connection.atomic():
        rows = due(ledger, through)
        first_entries = {}
        for row in rows:
            account = row["account_id"]
            entry = adjustments.record(ledger, date.fromisoformat(row["posting_date"]),
                f"Prepaid expense allocation · Journal entry {row['purchase_id']}",
                (TransactionSplit(row["category"], -row["amount"]),
                    TransactionSplit("Transfer", row["amount"], account)), payee_id=row["payee_id"])
            first_entries.setdefault(account, (row["posting_date"], entry))
            ledger.connection.execute("""UPDATE prepaid_expense_allocations SET posting_id = ?
                WHERE purchase_id = ? AND posting_date = ?""", (entry, row["purchase_id"], row["posting_date"]))

        for account, (when, entry) in first_entries.items():
            check_posted_balance(ledger, account, when, entry)

        return len(rows)


def check_posted_balance(ledger: BusinessLedger, account: int, when: str, entry: int) -> None:
    # A backdated allocation can also affect a reduction that is already posted.
    counterpart, = ledger.connection.execute("""SELECT link.counterpart_id FROM split_transfer_links link
        JOIN transactions t ON t.id = link.counterpart_id
        WHERE link.transaction_id = ? AND t.account_id = ?""", (entry, account)).fetchone()
    available = ledger.finance._balance_through(account, when, counterpart - 1, posted_only=True)
    for row in ledger.connection.execute("""SELECT transaction_date, amount FROM transactions
        WHERE account_id = ? AND transaction_state = 'posted' AND (transaction_date, id) >= (?, ?)
        ORDER BY transaction_date, id""", (account, when, counterpart)):
        available += row["amount"]
        if row["amount"] < 0 and available < 0:
            name = ledger.finance.account_names((account,))[account]
            raise ValueError(f"The prepaid balance in {name} would fall below zero on {row['transaction_date']}.")
