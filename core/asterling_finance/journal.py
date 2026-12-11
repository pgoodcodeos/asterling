from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from typing import TYPE_CHECKING, Iterator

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
OWNER_CAPITAL = JournalAccount(("owner_capital", 0), "Owner Capital", EQUITY_ACCOUNT_TYPE)
OPENING_EQUITY = JournalAccount(("opening_equity", 0), "Opening Balance Equity", EQUITY_ACCOUNT_TYPE)
TRANSFER_CLEARING = JournalAccount(("transfer_clearing", 0), "Transfers in Transit", "Clearing")
UNRESOLVED_TRANSFERS = JournalAccount(("unresolved_transfers", 0), "Unresolved Transfers", "Review")
UNCLASSIFIED = JournalAccount(("unclassified", 0), "Unclassified and Review Activity", "Review")
CATEGORY_ACCOUNT_TYPES = {"income": "Income", "sales_return": "Income", "expense": "Expense",
    "non_operating": "Other Activity"}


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


@dataclass(frozen=True, slots=True)
class JournalBalances:
    accounts: dict[JournalAccount, int]
    open_transfers: tuple[int, ...]

    def credit_balance(self, account: JournalAccount) -> int:
        return -self.accounts.get(account, 0)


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
        include_memo: bool = True) -> Iterator[Iterator[JournalEntry]]:
        """Stream report entries with the read snapshot scoped to the caller's context."""
        validate_date_range(start, end)
        with self.ledger.connection.read_snapshot():
            entries = self._entries(start, end, include_opening=include_opening, include_memo=include_memo)
            try:
                yield entries
            finally:
                entries.close()

    def _entries(self, start: date, end: date, *, include_opening: bool, include_memo: bool) -> Iterator[JournalEntry]:
        accounts: dict[int, JournalAccount] = {}
        if include_opening:
            for account_id, postings in self._opening_postings(accounts):
                yield JournalEntry(f"Opening {account_id}", None, None, "Opening balance", "", postings)

        for line, postings, difference in self._posted_transactions(start, end, accounts, include_memo=include_memo):
            transaction_id = line["id"]
            description = f"{line['payee']} · Split difference" if difference else line["payee"]
            yield JournalEntry(str(transaction_id), date.fromisoformat(line["transaction_date"]), transaction_id,
                description, line["memo"] if include_memo else "", tuple(postings))

    def _opening_postings(self, accounts: dict[int, JournalAccount]) -> Iterator[tuple[int, tuple[Posting, Posting]]]:
        rows = self.ledger.connection.execute(
            """SELECT id, name, account_type, business_role, opening_balance
               FROM accounts WHERE opening_balance != 0 ORDER BY name COLLATE NOCASE"""
        )
        for account in rows:
            source = _ledger_account(account["id"], account["name"], account["account_type"], account["business_role"],
                accounts)
            amount = account["opening_balance"]
            yield account["id"], (Posting(source, amount), Posting(OPENING_EQUITY, -amount))

    def _posted_transactions(self, start: date, end: date, accounts: dict[int, JournalAccount], *,
        include_memo: bool) -> Iterator[tuple[Row, list[Posting], int]]:
        categories: dict[tuple[int, str], JournalAccount] = {}
        lines = self.ledger._period_lines(start, end, posted_only=True, include_detail=include_memo, journal=True)
        for transaction_id, transaction_lines in groupby(lines, key=lambda line: line["id"]):
            allocated = 0
            offsets = []
            source_change = 0
            for line in transaction_lines:
                allocated += line["amount"]
                offset = self._offset(line, accounts, categories)
                if offset is None or not line["amount"]:
                    continue

                source_change += line["amount"]
                transfer_key = None
                posting_source = transaction_id
                if offset == TRANSFER_CLEARING:
                    other = line["counterpart_id"]
                    transfer_key = (min(transaction_id, other), max(transaction_id, other))
                elif offset.key[0] == "ledger":
                    posting_source = line["counterpart_id"]

                offsets.append(Posting(offset, -line["amount"], posting_source, transfer_key))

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
        categories: dict[tuple[int, str], JournalAccount]) -> JournalAccount | None:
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

        role = line["business_role"]
        reason = self.ledger._review_reason(line)
        if reason == "Unlinked transfer":
            return UNRESOLVED_TRANSFERS

        if reason:
            return UNCLASSIFIED

        if role == "owner_equity":
            return OWNER_CAPITAL

        kind = "Gain or Loss" if line["asset_activity"] in {"sale", "write_off"} else CATEGORY_ACCOUNT_TYPES[role]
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

    def snapshot(self, through: date) -> JournalBalances:
        balances: dict[JournalAccount, int] = defaultdict(int)
        transit: dict[tuple[int, int], int] = {}
        accounts: dict[int, JournalAccount] = {}
        with self.ledger.connection.read_snapshot():
            for _, postings in self._opening_postings(accounts):
                for posting in postings:
                    balances[posting.account] += posting.amount

            for _, postings, _ in self._posted_transactions(date.min, through, accounts, include_memo=False):
                for posting in postings:
                    balances[posting.account] += posting.amount
                    key = posting.transfer_key
                    if key is not None:
                        amount = transit.get(key, 0) + posting.amount
                        if amount:
                            transit[key] = amount
                        else:
                            del transit[key]

        return JournalBalances(dict(balances), tuple(transit.values()))

    def balances(self, through: date) -> dict[JournalAccount, int]:
        return self.snapshot(through).accounts

    def owner_capital_balance(self, through: date) -> int:
        return self.ledger.owner_capital_balance(through)
