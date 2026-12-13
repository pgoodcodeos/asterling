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
    SELECT a.transaction_id, t.transaction_date, t.memo
    FROM journal_adjustments a JOIN transactions t ON a.transaction_id = t.id
    WHERE a.reverses IS NULL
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
        return _record(ledger, when, memo, splits)


def _record(ledger: BusinessLedger, when: date, memo: str, splits: list[TransactionSplit],
        reverses: int | None = None) -> int:
    if not memo.strip():
        raise ValueError("Enter a reason for the adjustment.")
    if len(splits) < 2 or sum(line.amount for line in splits):
        raise ValueError("Enter at least two lines with equal total debits and credits.")
    # A zero-amount parent groups all lines under one journal reference, even for
    # category-only adjustments. No posting goes to the parent register itself.
    connection = ledger.connection
    finance = ledger.finance
    parent = connection.execute(
        "SELECT id, account_type, is_archived FROM accounts WHERE name = ? COLLATE NOCASE", (REGISTER_NAME,)
    ).fetchone()
    if parent is None:
        register = finance.add_account(REGISTER_NAME, "Current Asset")
    elif parent["is_archived"] or parent["account_type"] != "Current Asset":
        raise ValueError("Restore the Journal Adjustments register or free its name.")
    else:
        register = parent["id"]
    description = f"Reversal of entry {reverses}" if reverses else "Journal Adjustment"
    entry = connection.execute("""INSERT INTO transactions(account_id,transaction_date,payee_id,amount,category_id,memo)
        VALUES (?,?,?,0,?,?)""", (register, when.isoformat(), finance._payee_id(description),
        finance._category_id("Uncategorized"), memo.strip())).lastrowid
    finance.set_transaction_splits(entry, splits)
    connection.execute("INSERT INTO journal_adjustments(transaction_id,reverses) VALUES (?,?)", (entry, reverses))
    return entry


def reversible_entries(ledger: BusinessLedger):
    return ledger.connection.execute(UNREVERSED + " ORDER BY t.transaction_date DESC, t.id DESC").fetchall()


def reverse(ledger: BusinessLedger, entry: int, when: date, memo: str) -> int:
    ledger.require_configured()
    with ledger.connection.atomic():
        original = ledger.connection.execute(UNREVERSED + " AND a.transaction_id = ?", (entry,)).fetchone()
        if not original or when.isoformat() < original["transaction_date"]:
            raise ValueError("Choose an unreversed adjustment and a date on or after the original.")
        splits = [TransactionSplit(line.category, -line.amount, line.account_id, equity_account_id=line.equity_account_id)
            for line in ledger.finance.transaction_splits(entry)]
        return _record(ledger, when, memo, splits, entry)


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
