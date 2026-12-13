from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from heapq import merge
from itertools import groupby
from typing import TYPE_CHECKING, Iterable, Iterator

from .ledger_queries import validate_date_range
from .models import LIABILITY_ACCOUNT_TYPES

if TYPE_CHECKING:
    from sqlite3 import Row

    from .business import BusinessLedger


@dataclass(frozen=True, slots=True)
class JournalAccount:
    key: tuple[str, int]
    name: str
    account_type: str


EQUITY_ACCOUNT_TYPE = "Equity"
OWNER_CAPITAL_ID = 1
OWNER_CAPITAL = JournalAccount(("equity", OWNER_CAPITAL_ID), "Owner Capital", EQUITY_ACCOUNT_TYPE)
PERSONAL_EQUITY = JournalAccount(("personal_equity", 0), "Personal Equity", EQUITY_ACCOUNT_TYPE)
OPENING_EQUITY = JournalAccount(("opening_equity", 0), "Opening Balance Equity", EQUITY_ACCOUNT_TYPE)
TRANSFER_CLEARING = JournalAccount(("transfer_clearing", 0), "Transfers in Transit", "Clearing")
UNRESOLVED_TRANSFERS = JournalAccount(("unresolved_transfers", 0), "Unresolved Transfers", "Review")
UNCLASSIFIED = JournalAccount(("unclassified", 0), "Unclassified and Review Activity", "Review")
CATEGORY_ACCOUNT_TYPES = {"income": "Income", "sales_return": "Income", "expense": "Expense",
    "other_income": "Income", "other_expense": "Expense"}


def capital_account(account_id: int, name: str) -> JournalAccount:
    return JournalAccount(("equity", account_id), name, EQUITY_ACCOUNT_TYPE)


@dataclass(frozen=True, slots=True)
class Posting:
    account: JournalAccount
    # Debit-positive, credit-negative, in integer cents.
    amount: int
    transaction_id: int | None = None
    transfer_key: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class JournalEntry:
    reference: str
    date: date | None
    transaction_id: int | None
    description: str
    memo: str
    postings: tuple[Posting, ...]
    equity_transfer_id: int | None = None


@dataclass(frozen=True, slots=True)
class JournalBalances:
    accounts: dict[JournalAccount, int]
    open_transfers: tuple[int, ...]

    def credit_balance(self, account: JournalAccount) -> int:
        return -self.accounts.get(account, 0)


class JournalTotals:
    """Running debit balances and the unmatched side of each transfer in transit."""

    def __init__(self):
        self.accounts: dict[JournalAccount, int] = defaultdict(int)
        self._transit: dict[tuple[int, int], int] = {}

    def add(self, postings: Iterable[Posting]) -> None:
        for posting in postings:
            self.accounts[posting.account] += posting.amount
            key = posting.transfer_key
            if key is not None:
                amount = self._transit.get(key, 0) + posting.amount
                if amount:
                    self._transit[key] = amount
                else:
                    self._transit.pop(key, None)

    def snapshot(self) -> JournalBalances:
        return JournalBalances(dict(self.accounts), tuple(self._transit.values()))


def _ledger_account(account_id: int, name: str, kind: str, role: str | None,
    accounts: dict[int, JournalAccount]) -> JournalAccount:
    if account_id in accounts:
        return accounts[account_id]

    liability = role == "owner_reimbursements" or kind.casefold() in LIABILITY_ACCOUNT_TYPES
    account_type = "Liability" if liability else "Asset"
    account = JournalAccount(("ledger", account_id), name, account_type)
    accounts[account_id] = account
    return account


class BusinessJournal:
    """Project balanced postings directly from the posted ledger inside one snapshot."""

    def __init__(self, ledger: BusinessLedger):
        self.ledger = ledger

    def entries(self, start: date, end: date, *, include_opening: bool = False,
        include_memo: bool = True) -> tuple[JournalEntry, ...]:
        with self.read_entries(start, end, include_opening=include_opening, include_memo=include_memo) as entries:
            return tuple(entries)

    @contextmanager
    def read_entries(self, start: date, end: date, *, include_opening: bool = False,
        include_memo: bool = True, equity_account_id: int | None = None) -> Iterator[Iterator[JournalEntry]]:
        """Stream complete journal entries within one read snapshot, optionally for one equity account."""
        validate_date_range(start, end)
        with self.ledger.connection.read_snapshot():
            entries = self._entries(start, end, include_opening=include_opening, include_memo=include_memo,
                equity_account_id=equity_account_id)
            try:
                yield entries
            finally:
                entries.close()

    def _entries(self, start: date, end: date, *, include_opening: bool, include_memo: bool,
        equity_account_id: int | None) -> Iterator[JournalEntry]:
        accounts: dict[int, JournalAccount] = {}
        dated = []
        if equity_account_id is None:
            for account_id, when, postings in self._opening_postings(accounts, end):
                entry = JournalEntry(f"Opening {account_id}", when, None, "Opening balance", "", postings)
                if when is None:
                    if include_opening:
                        yield entry
                elif when >= start:
                    dated.append(entry)

        lines = self.ledger._period_lines(start, end, posted_only=True, include_detail=include_memo, journal=True,
            equity_account_id=equity_account_id)
        transactions = self._transaction_entries(lines, accounts, include_memo=include_memo)
        transfers = self._equity_entries(start, end, include_memo=include_memo, equity_account_id=equity_account_id)
        entries = merge(dated, transactions, transfers, key=lambda entry: entry.date)
        if equity_account_id is None:
            yield from entries
            return

        account_key = ("equity", equity_account_id)
        for entry in entries:
            if any(posting.account.key == account_key for posting in entry.postings):
                yield entry

    def _transaction_entries(self, lines: Iterable[Row], accounts: dict[int, JournalAccount], *,
        include_memo: bool) -> Iterator[JournalEntry]:
        for line, postings, difference in self._posted_transactions(lines, accounts):
            transaction_id = line["id"]
            description = f"{line['payee']} · Split difference" if difference else line["payee"]
            yield JournalEntry(str(transaction_id), date.fromisoformat(line["transaction_date"]), transaction_id,
                description, line["memo"] if include_memo else "", tuple(postings))

    def _equity_entries(self, start: date, end: date, *, include_memo: bool,
        equity_account_id: int | None = None) -> Iterator[JournalEntry]:
        args = (start.isoformat(), end.isoformat())
        account_filter = ""
        if equity_account_id is not None:
            account_filter = "AND (t.source_id = ? OR t.destination_id = ?)"
            args += (equity_account_id, equity_account_id)

        rows = self.ledger.connection.execute(
            f"""SELECT t.*, source.name AS source, destination.name AS destination
               FROM equity_transfers t JOIN equity_accounts source ON source.id = t.source_id
               JOIN equity_accounts destination ON destination.id = t.destination_id
               WHERE t.transaction_date BETWEEN ? AND ? {account_filter} ORDER BY t.transaction_date, t.id""",
            args,
        )
        for row in rows:
            source = capital_account(row["source_id"], row["source"])
            destination = capital_account(row["destination_id"], row["destination"])
            yield JournalEntry(f"Equity {row['id']}", date.fromisoformat(row["transaction_date"]), None,
                "Equity Reclassification", row["memo"] if include_memo else "",
                (Posting(source, row["amount"]), Posting(destination, -row["amount"])), equity_transfer_id=row["id"])

    def _opening_postings(self, accounts: dict[int, JournalAccount], through: date | None):
        # With no cutoff (before date.min), only undated openings qualify.
        rows = self.ledger.connection.execute(
            """SELECT id, name, account_type, business_role, opening_balance, opening_date
               FROM accounts WHERE opening_balance != 0 AND (opening_date IS NULL OR opening_date <= ?)
               ORDER BY opening_date, name COLLATE NOCASE""", (through.isoformat() if through else None,)
        )
        for account in rows:
            source = _ledger_account(account["id"], account["name"], account["account_type"], account["business_role"],
                accounts)
            amount = account["opening_balance"]
            when = date.fromisoformat(account["opening_date"]) if account["opening_date"] else None
            yield account["id"], when, (Posting(source, amount), Posting(OPENING_EQUITY, -amount))

    def _posted_transactions(self, lines: Iterable[Row],
        accounts: dict[int, JournalAccount]) -> Iterator[tuple[Row, list[Posting], int]]:
        categories: dict[tuple[int, str], JournalAccount] = {}
        business = bool(self.ledger.name())
        for transaction_id, transaction_lines in groupby(lines, key=lambda line: line["id"]):
            allocated = 0
            offsets = []
            source_change = 0
            for line in transaction_lines:
                amount = line["amount"]
                if not amount:
                    continue

                allocated += amount
                offset = self._offset(line, accounts, categories, business=business)
                if offset is None:
                    continue

                source_change += amount
                transfer_key = None
                posting_source = transaction_id
                if offset == TRANSFER_CLEARING:
                    other = line["counterpart_id"]
                    transfer_key = (min(transaction_id, other), max(transaction_id, other))
                elif offset.key[0] == "ledger":
                    posting_source = line["counterpart_id"]

                offsets.append(Posting(offset, -amount, posting_source, transfer_key))

            difference = line["entry_amount"] - allocated
            if difference:
                source_change += difference
                offsets.append(Posting(UNCLASSIFIED, -difference, transaction_id))

            if not offsets:
                continue

            if source_change:
                source = _ledger_account(line["account_id"], line["account"], line["account_type"],
                    line["account_role"], accounts)
                offsets.insert(0, Posting(source, source_change, transaction_id))

            yield line, offsets, difference

    def _offset(self, line: Row, accounts: dict[int, JournalAccount],
        categories: dict[tuple[int, str], JournalAccount], *, business: bool) -> JournalAccount | None:
        if line["transfer_group"] is not None:
            if not self._valid_transfer(line) or line["counterpart_state"] == "voided":
                return UNRESOLVED_TRANSFERS

            if (line["counterpart_state"] != "posted" or line["counterpart_date"] != line["transaction_date"]):
                return TRANSFER_CLEARING

            if line["is_split_counterpart"] or (
                not line["is_split_source"] and line["id"] > line["counterpart_id"]
            ):
                return None

            return _ledger_account(line["counterpart_account_id"], line["counterpart_account"],
                line["counterpart_type"], line["counterpart_role"], accounts)

        reason = self.ledger._review_reason(line)
        if reason == "Unlinked transfer":
            return UNRESOLVED_TRANSFERS

        if business and reason:
            return UNCLASSIFIED

        role = line["business_role"]
        if role == "owner_equity" and (business or line["account_role"] == "owner_reimbursements"):
            if business and line["equity_account_id"] is not None:
                return capital_account(line["equity_account_id"], line["equity_account_name"])

            return OWNER_CAPITAL

        activity = line["asset_activity"]
        if activity in {"sale", "write_off"}:
            kind = "Gain or Loss"
        elif business:
            kind = CATEGORY_ACCOUNT_TYPES[role]
        elif activity in {"contribution", "owner_draw"}:
            return PERSONAL_EQUITY
        elif activity in {"depreciation", "amortization"}:
            kind = "Expense"
        elif reason == "System adjustment" or line["category"].casefold() == "uncategorized":
            kind = "Review"
        else:
            kind = "Category"

        category_id = line["category_id"]
        key = (category_id, kind)
        if key not in categories:
            categories[key] = JournalAccount(("category", category_id), line["category"], kind)

        return categories[key]

    @staticmethod
    def _valid_transfer(line: Row) -> bool:
        if (line["counterpart_id"] is None or line["counterpart_amount"] != -line["amount"]
            or line["counterpart_account_id"] == line["account_id"]):
            return False

        if line["is_split_source"] or line["is_split_counterpart"]:
            if line["has_transfer_group"] or line["counterpart_has_transfer_group"]:
                return False

            if line["is_split_source"]:
                return not line["is_split_counterpart"] and not line["counterpart_has_splits"]

            return not line["has_splits"] and not line["counterpart_is_split_child"]

        return not any((line["has_splits"], line["counterpart_has_splits"], line["counterpart_is_split_child"]))

    def _totals(self, through: date | None) -> JournalTotals:
        totals = JournalTotals()
        accounts: dict[int, JournalAccount] = {}
        with self.ledger.connection.read_snapshot():
            for _, _, postings in self._opening_postings(accounts, through):
                totals.add(postings)
            if through is None:
                return totals

            lines = self.ledger._period_lines(date.min, through, posted_only=True, include_detail=False, journal=True)
            for _, postings, _ in self._posted_transactions(lines, accounts):
                totals.add(postings)
            for entry in self._equity_entries(date.min, through, include_memo=False):
                totals.add(entry.postings)
        return totals

    def opening_totals(self, start: date) -> JournalTotals:
        """Carry unmatched transfers forward so a later posting clears the right pair."""
        return self._totals(start - timedelta(days=1) if start > date.min else None)

    def snapshot(self, through: date) -> JournalBalances:
        return self._totals(through).snapshot()

    def balances(self, through: date) -> dict[JournalAccount, int]:
        return self.snapshot(through).accounts

    def owner_capital_balance(self, through: date) -> int:
        return self.ledger.owner_capital_balance(through)
