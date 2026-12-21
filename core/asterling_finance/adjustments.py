"""Balanced manual entries using the same splits and counterpart postings as the registers."""
from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Iterable

from .business import OPERATING_SECTIONS, OTHER_PROFIT_ROLES
from .models import TransactionSplit

if TYPE_CHECKING:
    from .business import BusinessLedger


REGISTER_NAME = "Journal Adjustments"
ADJUSTABLE_ROLES = frozenset(OPERATING_SECTIONS) | OTHER_PROFIT_ROLES
UNREVERSED = """
    SELECT a.transaction_id, t.transaction_date, t.memo,
           (SELECT account_id FROM prepaid_expense_allocations WHERE purchase_id = a.transaction_id
            ORDER BY posting_date LIMIT 1) AS prepaid_account_id
    FROM journal_adjustments a JOIN transactions t ON a.transaction_id = t.id
    WHERE a.reverses IS NULL
      AND NOT EXISTS (SELECT 1 FROM prepaid_expense_allocations WHERE posting_id = a.transaction_id)
      AND NOT EXISTS (SELECT 1 FROM journal_adjustments WHERE reverses = a.transaction_id)
"""


def _targets(ledger: BusinessLedger):
    """Yield each target's stable key, display type and original name."""
    ledger.require_configured()
    accounts = ledger.connection.execute(
        """SELECT id, account_type, name FROM accounts
           WHERE is_archived = 0 AND name != ? COLLATE NOCASE
             AND account_type NOT IN ('Accounts Receivable', 'Accounts Payable')
           ORDER BY name COLLATE NOCASE""", (REGISTER_NAME,))
    for key, kind, name in accounts:
        yield f"account:{key}", kind, name
    for key, name, role in ledger.category_roles():
        if role in ADJUSTABLE_ROLES:
            yield f"category:{key}", "Category", name
    for account in ledger.equity_accounts():
        yield f"equity:{account['id']}", "Equity", account["name"]


def targets(ledger: BusinessLedger) -> dict[str, str]:
    return {key: f"{kind} · {name}" for key, kind, name in _targets(ledger)}


def post(ledger: BusinessLedger, when: date, memo: str, lines: Iterable[tuple[str, int]]) -> int:
    """Each line has a target key and a signed amount in cents, debit positive."""
    with ledger.connection.atomic():
        available = {key: name for key, _, name in _targets(ledger)}
        splits = []
        for key, debit in lines:
            if key not in available or type(debit) is not int or not debit:
                raise ValueError("Choose a valid account and a nonzero amount for each line.")
            kind, raw = key.split(":")
            if kind == "category":
                splits.append(TransactionSplit(available[key], -debit))
            elif kind == "equity":
                splits.append(TransactionSplit("", -debit, equity_account_id=int(raw)))
            else:
                splits.append(TransactionSplit("Transfer", -debit, account_id=int(raw)))
        return record(ledger, when, memo, splits)


def record(ledger: BusinessLedger, when: date, memo: str, splits: Iterable[TransactionSplit], *,
        reverses: int | None = None, payee_id: int | None = None) -> int:
    splits = tuple(splits)
    if not memo.strip():
        raise ValueError("Enter a reason for the adjustment.")
    if len(splits) < 2 or sum(line.amount for line in splits):
        raise ValueError("Enter at least two lines with equal total debits and credits.")
    # A zero-amount parent groups all lines under one journal reference, even for
    # category-only adjustments. No posting goes to the parent register itself.
    connection = ledger.connection
    finance = ledger.finance
    with connection.atomic():
        ledger.require_configured()
        parent = connection.execute(
            "SELECT id, account_type, is_archived FROM accounts WHERE name = ? COLLATE NOCASE", (REGISTER_NAME,)
        ).fetchone()
        if parent is None:
            register = finance.add_account(REGISTER_NAME, "Current Asset")
        elif parent["is_archived"] or parent["account_type"] != "Current Asset":
            raise ValueError("Restore the Journal Adjustments register or free its name.")
        else:
            register = parent["id"]

        if payee_id is None:
            description = f"Reversal of entry {reverses}" if reverses else "Journal Adjustment"
            register_payee = finance._payee_id(description)
        else:
            register_payee = payee_id

        entry = connection.execute("""INSERT INTO transactions(account_id,transaction_date,payee_id,amount,category_id,memo)
            VALUES (?,?,?,0,?,?)""", (register, when.isoformat(), register_payee,
            finance._category_id("Uncategorized"), memo.strip())).lastrowid
        finance.set_transaction_splits(entry, splits, counterpart_payee_id=payee_id)
        connection.execute("INSERT INTO journal_adjustments(transaction_id,reverses) VALUES (?,?)", (entry, reverses))
        return entry


def reversible_entries(ledger: BusinessLedger):
    return ledger.connection.execute(UNREVERSED + " ORDER BY t.transaction_date DESC, t.id DESC").fetchall()


def reverse(ledger: BusinessLedger, entry: int, when: date, memo: str) -> int:
    from .prepaid_expenses import check_posted_balance

    ledger.require_configured()
    with ledger.connection.atomic():
        original = ledger.connection.execute(UNREVERSED + " AND a.transaction_id = ?", (entry,)).fetchone()
        day = when.isoformat()
        if not original or day < original["transaction_date"]:
            raise ValueError("Choose an unreversed adjustment and a date on or after the original.")

        prepaid_account = original["prepaid_account_id"]
        if prepaid_account is not None:
            latest_allowed = max(date.today(), date.fromisoformat(original["transaction_date"]))
            if when > latest_allowed:
                raise ValueError(f"Choose a prepaid expense reversal date on or before {latest_allowed}.")

            postings = ledger.connection.execute("""SELECT posting_id, posting_date FROM prepaid_expense_allocations
                WHERE purchase_id = ? AND posting_id IS NOT NULL ORDER BY posting_date""", (entry,)).fetchall()
            if postings and day < postings[-1]["posting_date"]:
                raise ValueError("Reverse the prepaid expense on or after its latest posting.")

            for posting in postings:
                _reverse_entry(ledger, posting["posting_id"], when, memo)

        reversal = _reverse_entry(ledger, entry, when, memo)
        if prepaid_account is not None:
            check_posted_balance(ledger, prepaid_account, day, reversal)

        return reversal


def _reverse_entry(ledger: BusinessLedger, entry: int, when: date, memo: str) -> int:
    splits = (TransactionSplit(line.category, -line.amount, line.account_id, equity_account_id=line.equity_account_id)
        for line in ledger.finance.transaction_splits(entry))
    return record(ledger, when, memo, splits, reverses=entry)


def protect_entries(connection):
    for event in ("UPDATE OF amount, transaction_date, account_id, category_id, transaction_state, transfer_group, "
            "payee_id, memo",
            "DELETE"):
        name = event.split()[0]
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS adjustment_{name} BEFORE {event} ON transactions
            WHEN EXISTS (SELECT 1 FROM journal_adjustments WHERE transaction_id=OLD.id)
              OR EXISTS (SELECT 1 FROM split_transfer_links link JOIN journal_adjustments a
                 ON link.transaction_id=a.transaction_id WHERE link.counterpart_id=OLD.id)
            BEGIN SELECT RAISE(ABORT,'Journal adjustments must be reversed, not edited.'); END""")
    for event in ("UPDATE", "DELETE"):
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS adjustment_journal_{event}
            BEFORE {event} ON journal_adjustments
            BEGIN SELECT RAISE(ABORT,'Journal adjustment history cannot be changed.'); END""")
    for event in ("INSERT", "UPDATE", "DELETE"):
        row = "NEW" if event == "INSERT" else "OLD"
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS adjustment_split_{event}
            BEFORE {event} ON transaction_splits
            WHEN EXISTS (SELECT 1 FROM journal_adjustments WHERE transaction_id={row}.transaction_id)
            BEGIN SELECT RAISE(ABORT,'Journal adjustments must be reversed, not edited.'); END""")
