from __future__ import annotations

import mimetypes
import re
import sqlite3
import uuid
from calendar import monthrange
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Iterable, Literal

from . import statement_exports
from .assets import AssetLedger
from .business import BusinessLedger, validate_owner_allocation
from .budgets import MonthlyBudgets
from .classifications import (Classifications, ClassificationSummary, PayeeMatchDecision, PayeeMatchSuggestion,
    PayeeSummary)
from .database import SQLITE_BATCH_SIZE, Database, id_batches as _id_batches
from .documents import DocumentLedger
from .ledger_queries import (ACTIVE_ACCOUNT_IDS, LEDGER_AMOUNT_BASE, SPLIT_CATEGORY_NAMES, SPLIT_EQUITY_CATEGORY_NAMES,
    LedgerQueries, build_transaction_report, matches_status_filter, matches_transaction_query, transaction_from_row)
from .models import (ACCOUNT_TYPES, ASSET_ACCOUNT_TYPES, BUSINESS_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES, INTANGIBLE_ASSET,
    SYSTEM_CATEGORY_NAMES, Account, Attachment, ReconciliationPreview, ReportRequest, ReportResult, Transaction,
    TransactionRule, TransactionSplit, cents_to_decimal)
from .property_register import PropertyRegister
from .statement_imports import TRANSFER_MATCH_DAY_WINDOW, StatementImports
from .transaction_import import ImportBatch, ImportDocument, ImportedTransaction, ImportPreview, ImportResult

PERSONAL_CATEGORIES = ("Dining", "Entertainment", "Groceries", "Healthcare", "Housing", "Insurance", "Interest",
    "Salary", "Shopping", "Subscriptions", "Transportation", "Travel", "Utilities")

ACCOUNT_BALANCES = """
    SELECT a.*, COALESCE(SUM(m.ledger_high), 0) AS balance_high, COALESCE(SUM(m.ledger_low), 0) AS balance_low
    FROM accounts a LEFT JOIN ledger_monthly_totals m ON m.account_id = a.id
"""

# A classified business entry needs an explicit transfer designation before matching.
TRANSFER_COUNTERPART_CATEGORY_FILTER = """
    NOT EXISTS (SELECT 1 FROM asset_transactions asset WHERE asset.transaction_id = t.id)
    AND NOT EXISTS (SELECT 1 FROM asset_events e WHERE e.transaction_id = t.id)
    AND (c.name = 'Transfer' OR (
        a.business_role IS NULL AND source.business_role IS NULL AND (
            (c.name = 'Loan Principal' COLLATE NOCASE AND 'Loan' IN (a.account_type, source.account_type))
            OR (c.business_role IS NULL AND c.name != 'Loan Principal' COLLATE NOCASE)
        )
    ))
"""
ATTACHMENT_SIZE_LIMIT = 25 * 1024 * 1024
TRANSACTION_STATES = frozenset({"posted", "pending", "voided"})
EDITABLE_CLEARANCE_STATES = frozenset({"", "cleared"})
ACCOUNT_TYPE_BY_NAME = {account_type.casefold(): account_type for account_type in (*ACCOUNT_TYPES, *BUSINESS_ACCOUNT_TYPES)}


@dataclass(frozen=True)
class TransferVerificationReport:
    backup_path: Path
    linked_pairs_checked: int
    existing_pairs_repaired: int
    newly_linked_pairs: int
    malformed_entries_unlinked: int
    missing_entries: int
    ambiguous_entries: int


class FinanceService:
    """Manage the ledger and coordinate statement imports and reporting."""

    def __init__(self, database: Database):
        self.db = database
        self.assets = AssetLedger(self)
        self.property = PropertyRegister(self)
        self.documents = DocumentLedger(self)
        self.business = BusinessLedger(self)
        self.budgets = MonthlyBudgets(self)
        self._queries = LedgerQueries(database)
        self._classifications = Classifications(database)
        self._statement_imports = StatementImports(self, self._classifications)

    def list_accounts(self, include_archived: bool = False) -> list[Account]:
        archived_filter = "" if include_archived else "WHERE a.is_archived = 0"
        rows = self.db.connection.execute(
            f"{ACCOUNT_BALANCES} {archived_filter} GROUP BY a.id ORDER BY a.name COLLATE NOCASE"
        )
        return [self._account(row) for row in rows]

    def account_names(self, account_ids: Iterable[int]) -> dict[int, str]:
        """Resolve account labels, including archived accounts, without computing balances."""
        result = {}
        for batch in _id_batches(account_ids):
            placeholders = ", ".join("?" for _ in batch)
            result.update(self.db.connection.execute(f"SELECT id, name FROM accounts WHERE id IN ({placeholders})", batch))
        return result

    def active_ordinary_accounts(self, account_types: tuple[str, ...]) -> tuple[sqlite3.Row, ...]:
        """Read account choices without calculating balances."""
        placeholders = ", ".join("?" for _ in account_types)
        return tuple(self.db.connection.execute(
            f"""SELECT id, name, account_type FROM accounts
                WHERE is_archived = 0 AND business_role IS NULL AND account_type IN ({placeholders})
                ORDER BY name COLLATE NOCASE""",
            account_types,
        ))

    def get_account(self, account_id: int) -> Account:
        row = self.db.connection.execute(f"{ACCOUNT_BALANCES} WHERE a.id = ? GROUP BY a.id", (account_id,)).fetchone()
        if row is None:
            raise ValueError("Account not found.")

        return self._account(row)

    def active_account_ids(self) -> list[int]:
        return [row[0] for row in self.db.connection.execute(ACTIVE_ACCOUNT_IDS)]

    def add_account(self, name: str, account_type: str, opening_balance: int = 0, *,
        account_last_four: str | None = None, opening_date: date | None = None) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Account name is required.")

        account_type = self._normalized_account_type(account_type)
        if account_type in BUSINESS_ACCOUNT_TYPES:
            self.business.require_configured()
        opening_balance = self._normalized_opening_balance(account_type, opening_balance)

        account_last_four = self._normalized_account_last_four(account_last_four)
        with self.db.connection:
            cursor = self.db.connection.execute(
                """INSERT INTO accounts
                   (name, account_type, opening_balance, remote_account_id, opening_date)
                   VALUES (?, ?, ?, ?, ?)""",
                (name, account_type, opening_balance, account_last_four, opening_date.isoformat() if opening_date else None),
            )

        return int(cursor.lastrowid)

    def update_account(self, account_id: int, name: str, account_type: str, opening_balance: int, *,
        account_last_four: str | None = None, opening_date: date | None | Literal[False] = False) -> None:
        name = name.strip()
        if not name:
            raise ValueError("Account name is required.")

        account_type = self._normalized_account_type(account_type)
        if account_type in BUSINESS_ACCOUNT_TYPES:
            self.business.require_configured()
        opening_balance = self._normalized_opening_balance(account_type, opening_balance)
        account_last_four = self._normalized_account_last_four(account_last_four)
        with self.db.connection.atomic():
            current = self.get_account(account_id)
            if current.account_type != account_type:
                self._check_active_account_references(account_id)
            if current.account_type != account_type and self.db.connection.execute(
                """SELECT 1 FROM documents WHERE ledger_account_id=:register OR tax_account_id=:register
                   UNION ALL SELECT 1 FROM document_lines WHERE asset_account_id=:register OR tax_account_id=:register
                   UNION ALL SELECT 1 FROM document_payments WHERE ledger_account_id=:register LIMIT 1""",
                {"register": account_id}).fetchone():
                raise ValueError("An account used by posted invoices or bills must keep its account type.")
            if current.business_role and account_type not in {current.account_type, "Other"}:
                raise ValueError("Choose an ordinary account to change its type. Special business registers use Other.")
            if (current.account_type != account_type and
                    (current.account_type not in CASH_ACCOUNT_TYPES or account_type not in CASH_ACCOUNT_TYPES)
                    and self.db.connection.execute(
                """SELECT 1 FROM transactions t JOIN document_payments p ON p.transfer_group=t.transfer_group
                   WHERE t.account_id=? LIMIT 1""", (account_id,)
            ).fetchone()):
                raise ValueError("Keep the original cash or bank account type or credit card type for document payments.")

            if current.account_type in ASSET_ACCOUNT_TYPES and account_type != current.account_type:
                self._check_asset_type_change(account_id, account_type)

            # Omitted keeps the existing date. An explicit None clears it.
            if opening_date is False:
                opening_date = current.opening_date
            if opening_date != current.opening_date and opening_date and self.db.connection.execute(
                "SELECT 1 FROM transactions WHERE account_id = ? AND transaction_date < ? LIMIT 1",
                (account_id, opening_date.isoformat())).fetchone():
                raise ValueError("Choose an opening date on or before the first transaction.")
            if opening_balance != current.opening_balance or opening_date != current.opening_date:
                self._check_opening_balance_edit(account_id)

            self.db.connection.execute(
                """UPDATE accounts SET name = ?, account_type = ?, opening_balance = ?,
                   remote_account_id = ?, opening_date = ? WHERE id = ?""",
                (name, account_type, opening_balance, account_last_four,
                    opening_date.isoformat() if opening_date else None, account_id),
            )
            if opening_balance < current.opening_balance and account_type in ASSET_ACCOUNT_TYPES:
                self.assets.check_book_values([account_id])

            if name.casefold() != current.name.casefold():
                payee_id = self._account_payee_id(name)
                self.db.connection.execute(
                    """UPDATE transactions SET payee_id = ?
                       WHERE id IN (
                           SELECT counterpart.id
                           FROM transactions own
                           JOIN transactions counterpart
                             ON counterpart.transfer_group = own.transfer_group
                           WHERE own.account_id = ?
                             AND own.transfer_group IS NOT NULL
                             AND NOT EXISTS (SELECT 1 FROM document_payments p WHERE p.transfer_group=own.transfer_group)
                             AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.transaction_id IN (own.id,counterpart.id))
                             AND NOT EXISTS (SELECT 1 FROM accounting_periods p WHERE p.status='locked'
                                 AND counterpart.transaction_date <= p.end_date)
                             AND counterpart.account_id != ?
                             AND (
                                 own.payee_id != counterpart.payee_id OR NOT EXISTS (
                                     SELECT 1 FROM transactions member
                                     JOIN asset_transactions asset ON asset.transaction_id = member.id
                                     WHERE member.transfer_group = own.transfer_group
                                 )
                             )
                       )""",
                    (payee_id, account_id, account_id),
                )
                self.db.connection.execute(
                    """UPDATE transactions SET payee_id = ? WHERE id IN (
                           SELECT link.counterpart_id FROM split_transfer_links link
                           JOIN transactions parent ON parent.id = link.transaction_id
                           JOIN transactions counterpart ON counterpart.id = link.counterpart_id
                           WHERE parent.account_id = ?
                             AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.transaction_id=parent.id)
                             AND NOT EXISTS (SELECT 1 FROM document_payments p WHERE p.transaction_id=parent.id)
                             AND NOT EXISTS (SELECT 1 FROM journal_adjustments j WHERE j.transaction_id=parent.id)
                             AND NOT EXISTS (SELECT 1 FROM accounting_periods p WHERE p.status='locked'
                                 AND counterpart.transaction_date <= p.end_date)
                             AND (
                                 parent.payee_id != counterpart.payee_id OR NOT EXISTS (
                                     SELECT 1 FROM asset_transactions asset WHERE asset.transaction_id = parent.id
                                 )
                             )
                       )""",
                    (payee_id, account_id),
                )

    @staticmethod
    def _normalized_account_type(account_type: str) -> str:
        normalized = ACCOUNT_TYPE_BY_NAME.get(account_type.strip().casefold())
        if normalized is None:
            raise ValueError(f"Account type must be one of: {', '.join(ACCOUNT_TYPES)}.")

        return normalized

    def _check_asset_type_change(self, account_id: int, account_type: str) -> None:
        incompatible = None if account_type not in ASSET_ACCOUNT_TYPES else (
            "depreciation" if account_type == INTANGIBLE_ASSET else "amortization"
        )
        if self.db.connection.execute(
            """SELECT 1 FROM asset_transactions asset JOIN transactions t ON t.id = asset.transaction_id
               WHERE t.account_id = ? AND (? IS NULL OR asset.activity = ?) LIMIT 1""",
            (account_id, incompatible, incompatible),
        ).fetchone():
            if incompatible is None:
                raise ValueError("Choose a noncash asset type for an account with recorded asset activity.")

            raise ValueError(f"This account's recorded {incompatible} is incompatible with {account_type}.")

    @staticmethod
    def _normalized_opening_balance(account_type: str, opening_balance: int) -> int:
        # A loan's balance represents its effect on net worth. Accept the natural
        # positive "amount owed" from callers and store it as a liability.
        return -abs(opening_balance) if account_type == "Loan" else opening_balance

    def _check_opening_balance_edit(self, account_id: int) -> None:
        if self.db.connection.execute("SELECT 1 FROM reconciliations WHERE account_id = ? LIMIT 1", (account_id,)
        ).fetchone():
            raise ValueError("Undo the account reconciliations before changing the opening balance.")

    def delete_account(self, account_id: int) -> None:
        with self.db.connection.atomic():
            if self.db.connection.execute("""SELECT 1 FROM sales_tax_tables WHERE account_id=:id
                UNION ALL SELECT 1 FROM parties WHERE default_account_id=:id
                UNION ALL SELECT 1 FROM billing_drafts WHERE ledger_account_id=:id
                UNION ALL SELECT 1 FROM billing_draft_lines WHERE asset_account_id=:id OR tax_account_id=:id
                LIMIT 1""", {"id": account_id}).fetchone():
                raise ValueError("This account is referenced by a tax table, party default or draft. "
                    "Remove those references or archive the account.")
            if self.db.connection.execute(
                """SELECT 1 FROM split_transfer_links link
                   JOIN transactions parent ON parent.id = link.transaction_id
                   JOIN transactions counterpart ON counterpart.id = link.counterpart_id
                   WHERE parent.account_id = ? OR counterpart.account_id = ? LIMIT 1""",
                (account_id, account_id),
            ).fetchone():
                raise ValueError("Remove the account allocations from split transactions before deleting this account.")

            if self.db.connection.execute(
                """SELECT 1 FROM transactions own
                   JOIN transactions linked ON linked.transfer_group = own.transfer_group
                   JOIN asset_transactions asset ON asset.transaction_id = linked.id
                   WHERE own.account_id = ? LIMIT 1""",
                (account_id,),
            ).fetchone():
                raise ValueError("Delete linked asset purchases or sales before deleting this account.")

            counterpart_account_ids = [
                row[0]
                for row in self.db.connection.execute(
                    """SELECT DISTINCT counterpart.account_id
                       FROM transactions removed
                       JOIN transactions counterpart
                         ON counterpart.transfer_group = removed.transfer_group
                       WHERE removed.account_id = ?
                         AND removed.transfer_group IS NOT NULL
                         AND counterpart.account_id != ?""",
                    (account_id, account_id),
                )
            ]
            balances_before = {
                counterpart_id: self.get_account(counterpart_id).balance for counterpart_id in counterpart_account_ids
            }
            transfer_groups = [
                row[0]
                for row in self.db.connection.execute(
                    """SELECT DISTINCT transfer_group FROM transactions
                       WHERE account_id = ? AND transfer_group IS NOT NULL""",
                    (account_id,),
                )
            ]
            for start in range(0, len(transfer_groups), SQLITE_BATCH_SIZE):
                chunk = transfer_groups[start : start + SQLITE_BATCH_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                self.db.connection.execute(
                    f"""UPDATE transactions SET transfer_group = NULL
                        WHERE transfer_group IN ({placeholders})""",
                    chunk,
                )

            self.db.connection.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            balances_after = {
                counterpart_id: self.get_account(counterpart_id).balance for counterpart_id in counterpart_account_ids
            }
            if balances_after != balances_before:
                raise sqlite3.IntegrityError("Account deletion would change a linked account's balance.")

    def _check_active_account_references(self, account_id: int) -> None:
        if self.db.connection.execute(
            "SELECT 1 FROM sales_tax_tables WHERE account_id=? AND is_archived=0 LIMIT 1", (account_id,)
        ).fetchone():
            raise ValueError("Reassign or archive the active sales tax tables for this account first.")
        if self.db.connection.execute("SELECT 1 FROM parties WHERE default_account_id=? LIMIT 1", (account_id,)).fetchone():
            raise ValueError("Change the default account on the customer or vendor record first.")
        if self.db.connection.execute("""SELECT 1 FROM prepaid_expense_allocations allocation
            WHERE account_id = ? AND posting_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM journal_adjustments WHERE reverses = allocation.purchase_id)
            LIMIT 1""", (account_id,)).fetchone():
            raise ValueError("Post the remaining prepaid expenses or reverse their purchase entries first.")

    def set_account_archived(self, account_id: int, archived: bool) -> None:
        with self.db.connection.atomic():
            if archived:
                self._check_active_account_references(account_id)
            cursor = self.db.connection.execute("UPDATE accounts SET is_archived = ? WHERE id = ?",
                (int(archived), account_id))

        if not cursor.rowcount:
            raise ValueError("Account not found.")

    def seed_personal_categories(self) -> None:
        """Populate a newly created personal book before it is opened for editing."""
        with self.db.connection:
            self.db.connection.executemany("INSERT INTO categories(name) VALUES (?)",
                ((name,) for name in PERSONAL_CATEGORIES))

    def list_categories(self, *, include_system: bool = True) -> list[str]:
        return self._classifications.list_categories(include_system=include_system)

    def add_category(self, name: str) -> None:
        self._classifications.add_category(name)

    def list_labels(self) -> list[str]:
        return self._classifications.list_labels()

    def add_label(self, name: str) -> None:
        self._classifications.add_label(name)

    def classification_summaries(self) -> list[ClassificationSummary]:
        return self._classifications.classification_summaries()

    def possible_classification_duplicates(self) -> list[tuple[str, str, str]]:
        return self._classifications.possible_classification_duplicates()

    def rename_classification(self, kind: str, old_name: str, new_name: str) -> None:
        self._classifications.rename_classification(kind, old_name, new_name)

    def merge_classifications(self, kind: str, source: str, target: str) -> None:
        self._classifications.merge_classifications(kind, source, target)

    def delete_classification(self, kind: str, name: str) -> None:
        self._classifications.delete_classification(kind, name)

    def validate_labels(self, labels: Iterable[str] | str, *, category: str | None = None) -> tuple[str, ...]:
        return self._classifications.validate_labels(labels, category=category)

    def list_payees(self) -> list[str]:
        return self._classifications.list_payees()

    def payee_summaries(self) -> list[PayeeSummary]:
        return self._classifications.payee_summaries()

    def resolved_payee_name(self, name: str) -> str:
        """Return the canonical payee for a previously confirmed incoming name."""
        return self._classifications.resolved_payee_name(name)

    def probable_payee_match(self, name: str) -> PayeeMatchSuggestion | None:
        """Return one conservative, unreviewed fuzzy match for an unfamiliar payee."""
        return self._classifications.probable_payee_match(name)

    def remember_payee_match(self, incoming_name: str, candidate_name: str, matches: bool) -> None:
        """Persist a confirmed alias or a rejected fuzzy-match pair."""
        self._classifications.remember_payee_match(incoming_name, candidate_name, matches)

    def payee_match_decisions(self) -> list[PayeeMatchDecision]:
        return self._classifications.payee_match_decisions()

    def forget_payee_match(self, incoming_name: str, candidate_name: str) -> None:
        self._classifications.forget_payee_match(incoming_name, candidate_name)

    def rename_payee(self, old_name: str, new_name: str) -> None:
        self._classifications.rename_payee(old_name, new_name)

    def merge_payees(self, source: str, target: str) -> None:
        self._classifications.merge_payees(source, target)

    def delete_unused_payee(self, name: str) -> None:
        self._classifications.delete_unused_payee(name)

    def suggested_category(self, payee: str, amount: int | None = None) -> str | None:
        return self._classifications.suggested_category(payee, amount)

    def suggested_labels(self, payee: str, amount: int) -> tuple[str, ...]:
        return self._classifications.suggested_labels(payee, amount)

    def recent_payee_classification(self, payee: str, amount: int | None = None) -> tuple[str, tuple[str, ...]] | None:
        """Return the category and exact labels from the latest matching use."""
        return self._classifications.recent_payee_classification(payee, amount)

    def add_transaction(self, account_id: int, transaction_date: date, payee: str, amount: int, category: str,
        memo: str = "", *, labels: Iterable[str] | None = None, external_id: str | None = None) -> int:
        if amount == 0:
            raise ValueError("Transaction amount cannot be zero.")

        rule = self._classifications.matching_transaction_rule(payee)
        payee, category = self._classifications.apply_rule_fields(rule, payee, category)
        effective_labels = (
            self.suggested_labels(payee, amount) if labels is None else self._classifications.normalize_labels(labels)
        )
        effective_labels = self._classifications.apply_rule_labels(rule, effective_labels)
        if category.casefold() == "transfer":
            raise ValueError("Use the transfer command to create account transfers.")

        with self.db.connection:
            category_id = self._category_id(category)
            payee_id = self._payee_id(payee, category_id, amount)
            cursor = self.db.connection.execute(
                """INSERT INTO transactions
                   (account_id, transaction_date, payee_id, amount, category_id, memo, external_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (account_id, transaction_date.isoformat(), payee_id, amount, category_id, memo.strip(), external_id),
            )
            self._classifications.set_transaction_labels(int(cursor.lastrowid), effective_labels, payee_id, amount)
            if amount < 0:
                self.assets.check_book_values([account_id])

        return int(cursor.lastrowid)

    def update_transaction(self, transaction_id: int, transaction_date: date, payee: str, amount: int, category: str,
        memo: str = "", *, labels: Iterable[str] | None = None) -> None:
        with self.db.connection.atomic():
            self.check_split_counterpart_edit([transaction_id])
            row = self.db.connection.execute(
                """SELECT t.transfer_group, t.payee_id, t.amount, t.transaction_date, t.clearance, c.name AS category,
                          EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id = t.id)
                              AS is_split, t.category_id, asset.activity AS asset_activity
                   FROM transactions t JOIN categories c ON c.id = t.category_id
                   LEFT JOIN asset_transactions asset ON asset.transaction_id = t.id
                   WHERE t.id = ?""",
                (transaction_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Transaction not found.")

            if row[0]:
                raise ValueError("Transfer entries must be replaced by deleting and recreating the transfer.")

            if category.casefold() == "transfer":
                raise ValueError("Use the transfer command to create account transfers.")

            if amount != row["amount"] or category.strip().casefold() != row["category"].casefold():
                self._check_asset_transaction_edit([transaction_id])

            if row["is_split"] and (
                amount != row["amount"] or category.strip().casefold() != row["category"].casefold()
            ):
                raise ValueError("Remove the split before changing the amount or category.")

            if row["clearance"] == "reconciled" and (
                amount != row["amount"] or transaction_date.isoformat() != row["transaction_date"]
            ):
                raise ValueError("Undo the account reconciliation before changing this transaction's date or amount.")

            if transaction_date.isoformat() != row["transaction_date"] and self._contains_reconciled_transaction(
                [transaction_id], include_transfers=True):
                raise ValueError("Undo the account reconciliation before changing a linked transaction's date.")

            category_id = row["category_id"] if row["is_split"] else self._category_id(category)
            default_category = None if row["is_split"] or row["asset_activity"] else category_id
            payee_id = self._payee_id(payee, default_category, amount)
            self.db.connection.execute(
                """UPDATE transactions SET transaction_date = ?, payee_id = ?, amount = ?,
                   category_id = ?, memo = ? WHERE id = ?""",
                (transaction_date.isoformat(), payee_id, amount, category_id, memo.strip(), transaction_id),
            )
            self.db.connection.execute(
                """UPDATE transactions SET transaction_date = ?, memo = ?
                   WHERE id IN (SELECT counterpart_id FROM split_transfer_links WHERE transaction_id = ?)""",
                (transaction_date.isoformat(), memo.strip(), transaction_id),
            )
            if row["asset_activity"] == "sale" and row["payee_id"] != payee_id:
                self.db.connection.execute(
                    """UPDATE transactions SET payee_id = ?
                       WHERE id IN (SELECT counterpart_id FROM split_transfer_links WHERE transaction_id = ?)""",
                    (payee_id, transaction_id),
                )

            if transaction_date.isoformat() != row["transaction_date"] or amount < row["amount"]:
                self.assets.check_book_values(self._asset_accounts_for_transactions([transaction_id]))

            if labels is not None:
                self._classifications.set_transaction_labels(transaction_id, labels, payee_id, amount)
            elif row["payee_id"] != payee_id or self._classifications.money_direction(
                row["amount"]
            ) != self._classifications.money_direction(amount):
                label_ids = [
                    label[0]
                    for label in self.db.connection.execute(
                        """SELECT label_id FROM transaction_labels
                           WHERE transaction_id = ?""",
                        (transaction_id,),
                    )
                ]
                self._classifications.remember_default_label_ids(payee_id, amount, label_ids)

    def transaction_splits(self, transaction_id: int) -> tuple[TransactionSplit, ...]:
        rows = self.db.connection.execute(
            """SELECT c.name, s.amount, counterpart.account_id, link.counterpart_id, s.equity_account_id
               FROM transaction_splits s
               JOIN categories c ON c.id = s.category_id
               LEFT JOIN split_transfer_links link
                 ON link.transaction_id = s.transaction_id AND link.position = s.position
               LEFT JOIN transactions counterpart ON counterpart.id = link.counterpart_id
               WHERE s.transaction_id = ? ORDER BY s.position""",
            (transaction_id,),
        )
        return tuple(
            TransactionSplit(row["name"], row["amount"], row["account_id"], row["counterpart_id"],
                equity_account_id=row["equity_account_id"]) for row in rows
        )

    def check_split_counterpart_edit(self, transaction_ids: Iterable[int]) -> None:
        """Reject direct changes to allocations owned by another transaction."""
        if self.has_split_counterparts(transaction_ids):
            raise ValueError("Edit the original split transaction to change or delete this account allocation.")

    def _check_asset_transaction_edit(self, transaction_ids: Iterable[int]) -> None:
        for batch in _id_batches(transaction_ids):
            placeholders = ",".join("?" for _ in batch)
            if self.db.connection.execute(
                f"SELECT 1 FROM asset_transactions WHERE transaction_id IN ({placeholders}) LIMIT 1", batch
            ).fetchone():
                raise ValueError("Delete and re-record the asset transaction to change its amount or allocation.")

    def _asset_accounts_for_transactions(self, transaction_ids: Iterable[int]) -> set[int]:
        accounts = set()
        types = ",".join("?" for _ in ASSET_ACCOUNT_TYPES)
        for batch in _id_batches(self._split_family_ids(transaction_ids)):
            placeholders = ",".join("?" for _ in batch)
            accounts.update(row[0] for row in self.db.connection.execute(
                f"""WITH selected AS (SELECT account_id, transfer_group FROM transactions WHERE id IN ({placeholders}))
                    SELECT id FROM accounts WHERE account_type IN ({types}) AND id IN (
                        SELECT account_id FROM selected
                        UNION
                        SELECT t.account_id FROM selected JOIN transactions t USING (transfer_group)
                    )""",
                (*batch, *ASSET_ACCOUNT_TYPES),
            ))

        return accounts

    def asset_transaction_ids(self, transaction_ids: Iterable[int]) -> set[int]:
        result = set()
        for batch in _id_batches(transaction_ids):
            result.update(self.assets.recorded_ids(batch))

        return result

    def protected_posting_kinds(self, transaction_ids: Iterable[int]) -> dict[int, str]:
        """Identify protected entries and their split counterparts by posting type."""
        kinds = {}
        for batch in _id_batches(transaction_ids):
            placeholders = ",".join("?" for _ in batch)
            # Ordinary entries can skip the indexed lookup for split parents and linked payments.
            rows = self.db.connection.execute(f"""
                SELECT t.id,
                    CASE
                        WHEN EXISTS (SELECT 1 FROM documents WHERE transaction_id=t.id)
                            OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id=t.id)
                            OR (t.transfer_group IS NOT NULL AND EXISTS (
                                SELECT 1 FROM document_payments WHERE transfer_group=t.transfer_group))
                            OR (s.transaction_id IS NOT NULL AND (
                                EXISTS (SELECT 1 FROM documents WHERE transaction_id=s.transaction_id)
                                OR EXISTS (SELECT 1 FROM document_payments WHERE transaction_id=s.transaction_id)))
                            THEN 'document'
                        WHEN EXISTS (SELECT 1 FROM journal_adjustments WHERE transaction_id=t.id)
                            OR (s.transaction_id IS NOT NULL AND EXISTS (
                                SELECT 1 FROM journal_adjustments WHERE transaction_id=s.transaction_id))
                            THEN 'adjustment'
                    END
                FROM transactions t LEFT JOIN split_transfer_links s ON s.counterpart_id=t.id
                WHERE t.id IN ({placeholders})""", batch)
            kinds.update((identity, kind) for identity, kind in rows if kind)

        return kinds

    def has_split_counterparts(self, transaction_ids: Iterable[int]) -> bool:
        for batch in _id_batches(transaction_ids):
            placeholders = ",".join("?" for _ in batch)
            if self.db.connection.execute(
                f"SELECT 1 FROM split_transfer_links WHERE counterpart_id IN ({placeholders}) LIMIT 1", batch
            ).fetchone():
                return True

        return False

    def split_parent_transaction_id(self, transaction_id: int) -> int | None:
        return self.split_parent_transaction_ids([transaction_id]).get(transaction_id)

    def split_parent_transaction_ids(self, transaction_ids: Iterable[int]) -> dict[int, int]:
        parents = {}
        for batch in _id_batches(transaction_ids):
            placeholders = ",".join("?" for _ in batch)
            parents.update(
                self.db.connection.execute(
                    f"SELECT counterpart_id, transaction_id FROM split_transfer_links "
                    f"WHERE counterpart_id IN ({placeholders})",
                    batch,
                )
            )

        return parents

    def _split_family_ids(self, transaction_ids: Iterable[int]) -> list[int]:
        result = set(transaction_ids)
        for batch in _id_batches(result):
            placeholders = ",".join("?" for _ in batch)
            result.update(
                row[0]
                for row in self.db.connection.execute(
                    f"SELECT transaction_id FROM split_transfer_links WHERE counterpart_id IN ({placeholders})", batch)
            )

        for batch in _id_batches(result):
            placeholders = ",".join("?" for _ in batch)
            result.update(
                row[0]
                for row in self.db.connection.execute(
                    f"SELECT counterpart_id FROM split_transfer_links WHERE transaction_id IN ({placeholders})", batch)
            )

        return sorted(result)

    @staticmethod
    def _match_split_counterparts(splits: tuple[TransactionSplit, ...], previous: list[sqlite3.Row]
    ) -> dict[int, sqlite3.Row]:
        """Keep exact matches first, then reuse entries in the same account."""
        by_amount = defaultdict(deque)
        by_account = defaultdict(deque)
        for row in previous:
            by_amount[row["account_id"], row["amount"]].append(row)
            by_account[row["account_id"]].append(row)

        retained = {}
        used = set()
        for position, split in enumerate(splits):
            if split.account_id is not None and (matches := by_amount[split.account_id, -split.amount]):
                retained[position] = matches.popleft()
                used.add(retained[position]["id"])

        for position, split in enumerate(splits):
            if split.account_id is None or position in retained:
                continue

            matches = by_account[split.account_id]
            while matches and matches[0]["id"] in used:
                matches.popleft()

            if matches:
                retained[position] = matches.popleft()
                used.add(retained[position]["id"])

        return retained

    def set_transaction_splits(self, transaction_id: int, splits: Iterable[TransactionSplit], *,
        preserve_counterparts: bool = False, counterpart_payee_id: int | None = None) -> None:
        """Allocate a bank entry to categories or accounts.

        With explicit counterpart IDs, rows without an ID create new postings.
        An explicit payee applies to new counterpart postings.
        """
        splits = tuple(splits)
        if len(splits) == 1:
            raise ValueError("Enter at least two split lines.")

        if any(not split.category.strip() and split.account_id is None and split.equity_account_id is None
            for split in splits
        ):
            raise ValueError("Choose a category or an account for each split line.")

        if any(type(split.amount) is not int or not split.amount for split in splits):
            raise ValueError("Each split line needs a nonzero amount in cents.")

        if any(split.account_id is not None and type(split.account_id) is not int for split in splits):
            raise ValueError("Choose a different account for the split transfer.")

        if any(split.equity_account_id is not None and (
            type(split.equity_account_id) is not int or split.account_id is not None
        ) for split in splits):
            raise ValueError("Choose a single equity or register account for each split line.")

        credits = sum(max(split.amount, 0) for split in splits)
        debits = sum(max(-split.amount, 0) for split in splits)
        if max(credits, debits) >= 2**63:
            raise ValueError("A split amount is too large.")

        with self.db.connection.atomic():
            self.check_split_counterpart_edit([transaction_id])
            splits = self._split_equity_categories(splits)
            previous = self.transaction_splits(transaction_id)
            retained_ids_by_position = None
            if preserve_counterparts:
                retained_ids_by_position, allocation_changed = self._match_split_ids(previous, splits)
            else:
                previous_accounts = Counter(
                    (line.account_id, line.amount) for line in previous if line.account_id is not None
                )
                next_accounts = Counter(
                    (line.account_id, line.amount) for line in splits if line.account_id is not None
                )
                allocation_changed = previous_accounts != next_accounts

            if allocation_changed and self._contains_reconciled_transaction([transaction_id], include_transfers=True):
                raise ValueError("Undo the account reconciliations before changing split account allocations.")

            if (
                previous
                and previous == splits
                and (
                    retained_ids_by_position is None
                    or all(line.counterpart_id == retained_ids_by_position.get(position) for position,
                        line in enumerate(previous))
                )
            ):
                return

            self._check_asset_transaction_edit([transaction_id])
            parent = self.db.connection.execute(
                """SELECT t.amount, t.account_id, t.transaction_date, t.transaction_state, t.memo,
                          t.transfer_group, c.name, c.is_system, a.business_role, a.name AS account_name
                   FROM transactions t JOIN categories c ON c.id = t.category_id
                   JOIN accounts a ON a.id = t.account_id WHERE t.id = ?""",
                (transaction_id,),
            ).fetchone()
            if parent is None:
                raise ValueError("Transaction not found.")

            owner_funded = parent["amount"] == 0 and parent["business_role"] == "owner_reimbursements"
            if not splits:
                if previous and owner_funded:
                    raise ValueError("The expense and owner contribution must remain allocated together.")

                self._check_split_allocation_imports(transaction_id)
                self.db.connection.execute("DELETE FROM transaction_splits WHERE transaction_id = ?", (transaction_id,))
                self.assets.check_book_values(line.account_id for line in previous if line.account_id is not None)
                return

            if parent["transfer_group"] or parent["is_system"] or parent["name"].casefold() in SYSTEM_CATEGORY_NAMES:
                raise ValueError("Transfers and system transactions cannot be split.")

            if credits - debits != parent["amount"]:
                raise ValueError("Split amounts must add up to the transaction amount.")

            rows = []
            old_transfers = self.db.connection.execute(
                """SELECT counterpart.id, counterpart.account_id, counterpart.amount, link.position AS split_position
                   FROM split_transfer_links link JOIN transactions counterpart ON counterpart.id = link.counterpart_id
                   WHERE link.transaction_id = ? ORDER BY link.position""",
                (transaction_id,),
            ).fetchall()
            if retained_ids_by_position is None:
                retained = self._match_split_counterparts(splits, old_transfers)
            else:
                by_id = {row["id"]: row for row in old_transfers}
                retained = {position: by_id[identifier] for position, identifier in retained_ids_by_position.items()}

            destinations = {}
            for batch in _id_batches(line.account_id for line in splits if line.account_id is not None):
                placeholders = ",".join("?" for _ in batch)
                destinations.update(
                    (row["id"], row["is_archived"])
                    for row in self.db.connection.execute(
                        f"SELECT id, is_archived FROM accounts WHERE id IN ({placeholders})", batch)
                )

            transfer_category = self._category_id("Transfer")
            categories: dict[str, tuple[int, str | None]] = {}
            for position, split in enumerate(splits):
                if split.account_id is not None:
                    if owner_funded:
                        raise ValueError("Owner-funded entries require category allocations.")

                    if split.account_id == parent["account_id"]:
                        raise ValueError("Choose a different account for the split transfer.")

                    if split.account_id not in destinations:
                        raise ValueError("Account not found.")

                    matching = retained.get(position)
                    if destinations[split.account_id] and (matching is None or matching["amount"] != -split.amount):
                        raise ValueError("Choose an active account for the split transfer.")

                    if split.category.strip().casefold() not in {"", "transfer"}:
                        raise ValueError("Choose either an account or a category for each split line.")

                    rows.append((transaction_id, position, transfer_category, split.amount, None))
                    continue

                name = split.category.strip()
                # SQLite NOCASE does not merge distinct non-ASCII names.
                if name not in categories:
                    if name.casefold() in SYSTEM_CATEGORY_NAMES:
                        raise ValueError("Choose a regular category for each split line.")

                    category_id = self._category_id(name)
                    category = self.db.connection.execute(
                        "SELECT is_system, business_role FROM categories WHERE id = ?", (category_id,)).fetchone()
                    if category["is_system"]:
                        raise ValueError("Choose a regular category for each split line.")

                    categories[name] = (category_id, category["business_role"])

                category_id, role = categories[name]
                if split.equity_account_id is not None and role != "owner_equity":
                    raise ValueError("An equity allocation requires an owner-equity category.")

                if owner_funded:
                    validate_owner_allocation(split.amount, role)

                rows.append((transaction_id, position, category_id, split.amount, split.equity_account_id))

            retained_ids = {row["id"] for row in retained.values()}
            self._check_split_allocation_imports(transaction_id, excluding=retained_ids)

            # Move retained links to temporary split rows before replacing the
            # allocations. Deleting their original rows must not delete the
            # destination entries, bank IDs, receipts, labels, or cleared status.
            last_position = self.db.connection.execute(
                "SELECT COALESCE(MAX(position), -1) FROM transaction_splits WHERE transaction_id = ?", (transaction_id,)
            ).fetchone()[0]
            offset = max(last_position + 1, len(splits))
            for position, old in retained.items():
                self.db.connection.execute(
                    "INSERT INTO transaction_splits(transaction_id, position, category_id, amount) VALUES (?, ?, ?, ?)",
                    (transaction_id, offset + position, transfer_category, splits[position].amount))
                self.db.connection.execute(
                    "UPDATE split_transfer_links SET position = ? WHERE transaction_id = ? AND position = ?",
                    (offset + position, transaction_id, old["split_position"]))

            self.db.connection.execute("DELETE FROM transaction_splits WHERE transaction_id = ? AND position < ?",
                (transaction_id, offset))
            self.db.connection.executemany(
                """INSERT INTO transaction_splits(transaction_id, position, category_id, amount, equity_account_id)
                   VALUES (?, ?, ?, ?, ?)""",
                rows,
            )
            counterpart_payee = counterpart_payee_id
            for position, split in enumerate(splits):
                if split.account_id is None:
                    continue

                if position in retained:
                    if retained[position]["amount"] != -split.amount:
                        self.db.connection.execute("UPDATE transactions SET amount = ? WHERE id = ?",
                            (-split.amount, retained[position]["id"]))

                    self.db.connection.execute(
                        "UPDATE split_transfer_links SET position = ? WHERE transaction_id = ? AND position = ?",
                        (position, transaction_id, offset + position))
                    continue

                if counterpart_payee is None:
                    counterpart_payee = self._account_payee_id(parent["account_name"])
                counterpart = self.db.connection.execute(
                    """INSERT INTO transactions(account_id, transaction_date, payee_id, amount,
                           category_id, memo, transaction_state)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (split.account_id, parent["transaction_date"], counterpart_payee,
                        -split.amount, transfer_category, parent["memo"], parent["transaction_state"]),
                )
                self.db.connection.execute(
                    """INSERT INTO split_transfer_links(transaction_id, position, counterpart_id)
                       VALUES (?, ?, ?)""",
                    (transaction_id, position, counterpart.lastrowid),
                )

            self.db.connection.execute("DELETE FROM transaction_splits WHERE transaction_id = ? AND position >= ?",
                (transaction_id, offset))
            if allocation_changed:
                self.assets.check_book_values(line.account_id for line in (*previous, *splits)
                    if line.account_id is not None)

    def _split_equity_categories(self, splits: tuple[TransactionSplit, ...]) -> tuple[TransactionSplit, ...]:
        targets = {line.equity_account_id for line in splits if line.equity_account_id is not None}
        if not targets:
            return splits

        self.business.require_configured()
        if targets - {row["id"] for row in self.business.equity_accounts()}:
            raise ValueError("Choose an existing equity account.")

        default_categories = {}
        normalized = []
        for line in splits:
            if line.equity_account_id is not None and not line.category.strip():
                positive = line.amount > 0
                if positive not in default_categories:
                    category_id = self.business.cash_equity_category(line.amount)
                    default_categories[positive] = self.db.connection.execute(
                        "SELECT name FROM categories WHERE id = ?", (category_id,),
                    ).fetchone()[0]

                line = replace(line, category=default_categories[positive])

            normalized.append(line)

        return tuple(normalized)

    @staticmethod
    def _match_split_ids(previous: tuple[TransactionSplit, ...], splits: tuple[TransactionSplit, ...]
    ) -> tuple[dict[int, int], bool]:
        unmatched = {line.counterpart_id: line for line in previous if line.counterpart_id is not None}
        retained = {}
        changed = False
        for position, line in enumerate(splits):
            identifier = line.counterpart_id
            if identifier is None:
                changed = changed or line.account_id is not None
                continue

            prior = unmatched.pop(identifier, None)
            if prior is None:
                raise ValueError("An account allocation no longer matches this split. Reopen the transaction.")

            if line.account_id == prior.account_id:
                retained[position] = identifier
                changed = changed or line.amount != prior.amount
            else:
                changed = True

        return retained, changed or bool(unmatched)

    def _check_split_allocation_imports(self, transaction_id: int, *, excluding: set[int] | None = None) -> None:
        retained_ids = excluding or set()
        rows = self.db.connection.execute(
            """SELECT link.counterpart_id FROM split_transfer_links link
               WHERE link.transaction_id = ? AND EXISTS (
                   SELECT 1 FROM imported_transactions WHERE transaction_id = link.counterpart_id
               )""",
            (transaction_id,),
        )
        if any(row[0] not in retained_ids for row in rows):
            raise ValueError("Undo the destination account import before replacing its split allocation.")

    def delete_transaction(self, transaction_id: int) -> None:
        self.delete_transactions([transaction_id])

    def has_cross_account_links(self, transaction_ids: Iterable[int]) -> bool:
        """Check whether any selected posting reaches another ledger or equity register."""
        for batch in _id_batches(transaction_ids):
            placeholders = ",".join("?" for _ in batch)
            linked, has_equity_accounts = self.db.connection.execute(
                f"""SELECT EXISTS (
                        SELECT 1 FROM transactions t WHERE t.id IN ({placeholders}) AND (
                            t.transfer_group IS NOT NULL
                            OR EXISTS (SELECT 1 FROM split_transfer_links WHERE transaction_id = t.id)
                            OR EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                        )
                    ), EXISTS (SELECT 1 FROM equity_accounts)""", batch,
            ).fetchone()
            if linked or (has_equity_accounts and self.business.has_equity_postings(batch)):
                return True

        return False

    def delete_transactions(self, transaction_ids: Iterable[int]) -> None:
        with self.db.connection.atomic():
            ids = sorted(set(transaction_ids))
            self.check_split_counterpart_edit(ids)
            if any(self._contains_reconciled_transaction(batch, include_transfers=True) for batch in _id_batches(ids)):
                raise ValueError("Undo the account reconciliation before deleting this transaction.")

            asset_accounts = self._asset_accounts_for_transactions(ids)
            for batch in _id_batches(ids):
                placeholders = ",".join("?" for _ in batch)
                groups = self.db.connection.execute(
                    f"""SELECT transfer_group,
                            COUNT(*) = 2 AND MIN(account_id) != MAX(account_id) AND MIN(amount) = -MAX(amount) AS paired
                        FROM transactions WHERE transfer_group IN (
                            SELECT transfer_group FROM transactions
                            WHERE id IN ({placeholders}) AND transfer_group IS NOT NULL
                        ) GROUP BY transfer_group""", batch,
                ).fetchall()
                if any(not group["paired"] for group in groups):
                    raise ValueError("Run Verify Transfer Links in the Manage menu before deleting this transfer.")

                self.db.connection.execute(
                    f"DELETE FROM transactions WHERE id IN ({placeholders}) AND transfer_group IS NULL", batch,
                )
                if groups:
                    placeholders = ",".join("?" for _ in groups)
                    self.db.connection.execute(
                        f"DELETE FROM transactions WHERE transfer_group IN ({placeholders})",
                        tuple(group["transfer_group"] for group in groups),
                    )

            self.assets.check_book_values(asset_accounts)

    def create_transfer(self, source_account_id: int, destination_account_id: int, transaction_date: date, amount: int,
        memo: str = "") -> str:
        if source_account_id == destination_account_id:
            raise ValueError("Source and destination accounts must be different.")

        if amount <= 0:
            raise ValueError("Transfer amount must be greater than zero.")

        source = self.get_account(source_account_id)
        destination = self.get_account(destination_account_id)
        group = uuid.uuid4().hex
        with self.db.connection:
            category_id = self._category_id("Transfer")
            destination_payee = self._account_payee_id(destination.name)
            source_payee = self._account_payee_id(source.name)
            self.db.connection.executemany(
                """INSERT INTO transactions
                   (account_id, transaction_date, payee_id, amount, category_id,
                    memo, transfer_group)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (source.id, transaction_date.isoformat(), destination_payee, -amount, category_id, memo.strip(),
                        group),
                    (destination.id, transaction_date.isoformat(), source_payee, amount, category_id, memo.strip(),
                        group),
                ],
            )
            self.assets.check_book_values([source.id])

        return group

    def create_transfer_from_entry(self, account_id: int, other_account_id: int, transaction_date: date, amount: int,
        memo: str = "", *, labels: Iterable[str] = ()) -> str:
        """Create a balanced transfer from a signed ledger-style entry."""
        if not amount:
            raise ValueError("Transaction amount cannot be zero.")

        label_names = self.validate_labels(labels, category="Transfer")
        source_id, destination_id = (account_id, other_account_id) if amount < 0 else (other_account_id, account_id)
        group = self.create_transfer(source_id, destination_id, transaction_date, abs(amount), memo)
        if label_names:
            transaction_id = self.transfer_entry_id(group, account_id)
            with self.db.connection:
                self._classifications.set_transaction_labels(transaction_id, label_names)

        return group

    def transfer_entry_id(self, group: str, account_id: int) -> int:
        return self.db.connection.execute(
            """SELECT id FROM transactions
               WHERE transfer_group = ? AND account_id = ?""",
            (group, account_id),
        ).fetchone()["id"]

    def convert_transaction_to_transfer(self, transaction_id: int, other_account_id: int, transaction_date: date,
        amount: int, memo: str = "", *, labels: Iterable[str] = ()) -> str:
        """Convert an ordinary transaction into a balanced linked transfer."""
        with self.db.connection.atomic():
            return self._convert_transaction_to_transfer(transaction_id, other_account_id, transaction_date,
                amount, memo, labels=labels)

    def _convert_transaction_to_transfer(self, transaction_id: int, other_account_id: int, transaction_date: date,
        amount: int, memo: str, *, labels: Iterable[str]) -> str:
        self.check_split_counterpart_edit([transaction_id])
        self._check_asset_transaction_edit([transaction_id])
        row = self.db.connection.execute(
            """SELECT t.*, a.name AS account_name
               FROM transactions t JOIN accounts a ON a.id = t.account_id
               WHERE t.id = ?""",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Transaction not found.")

        if row["transfer_group"]:
            raise ValueError("This transaction is already linked as a transfer.")

        if self.transaction_splits(transaction_id):
            raise ValueError("Remove the split before converting this transaction to a transfer.")

        if row["clearance"] == "reconciled":
            raise ValueError("Undo the account reconciliation before converting this transaction.")

        if row["account_id"] == other_account_id:
            raise ValueError("Choose a different account for the other side of the transfer.")

        if not amount:
            raise ValueError("Transaction amount cannot be zero.")

        label_names = self.validate_labels(labels, category="Transfer")
        other = self.get_account(other_account_id)
        counterpart = self._unlinked_transfer_counterpart(row["account_id"], other.id, transaction_date, -amount)
        category_id = self._category_id("Transfer")
        group = uuid.uuid4().hex
        with self.db.connection:
            if counterpart:
                if amount != row["amount"]:
                    raise ValueError(
                        "Linking existing transactions cannot change the account balance. "
                        "Keep the original amount or create a new transfer."
                    )

                self.db.connection.execute(
                    """UPDATE transactions
                       SET transaction_date = ?, memo = ?
                       WHERE id = ?""",
                    (transaction_date.isoformat(), memo.strip(), transaction_id),
                )
                self._classifications.set_transaction_labels(transaction_id, label_names)
                self._link_existing_transfer_entries(transaction_id, counterpart["id"], transfer_group=group,
                    category_id=category_id)
                self.assets.check_book_values([row["account_id"], other.id])
                return group

            other_payee = self._account_payee_id(other.name)
            account_payee = self._account_payee_id(row["account_name"])
            self.db.connection.execute(
                """UPDATE transactions
                   SET transaction_date = ?, payee_id = ?, amount = ?,
                       category_id = ?, memo = ?, transfer_group = ?
                   WHERE id = ?""",
                (transaction_date.isoformat(), other_payee, amount, category_id, memo.strip(), group, transaction_id),
            )
            self._classifications.set_transaction_labels(transaction_id, label_names)
            cursor = self.db.connection.execute(
                """INSERT INTO transactions
                   (account_id, transaction_date, payee_id, amount, category_id,
                    memo, transfer_group, transaction_state)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (other.id, transaction_date.isoformat(), account_payee, -amount, category_id, memo.strip(), group,
                    row["transaction_state"]),
            )
            self._associate_imported_counterpart(transaction_id, int(cursor.lastrowid))
            self.assets.check_book_values([row["account_id"], other.id])

        return group

    def _unlinked_transfer_counterpart(self, source_account_id: int, account_id: int, transaction_date: date | str,
        amount: int) -> sqlite3.Row | None:
        date_value = transaction_date.isoformat() if isinstance(transaction_date, date) else transaction_date
        candidates = self.db.connection.execute(
            f"""SELECT t.id, 'Loan' IN (a.account_type, source.account_type) AS loan_pair,
                      EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id = t.id)
                          AS is_split
               FROM transactions t
               JOIN accounts a ON a.id = t.account_id
               JOIN accounts source ON source.id = ?
               JOIN categories c ON c.id = t.category_id
               WHERE t.account_id = ? AND t.amount = ?
                 AND t.transfer_group IS NULL
                 AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                 AND t.transaction_state != 'voided'
                 AND {TRANSFER_COUNTERPART_CATEGORY_FILTER}
                 AND t.transaction_date
                     BETWEEN date(?, '-{TRANSFER_MATCH_DAY_WINDOW} days')
                         AND date(?, '+{TRANSFER_MATCH_DAY_WINDOW} days')
               ORDER BY ABS(julianday(t.transaction_date) - julianday(?)), t.id
               LIMIT 2""",
            (source_account_id, account_id, amount, date_value, date_value, date_value),
        ).fetchall()
        if len(candidates) > 1 and candidates[0]["loan_pair"]:
            raise ValueError("Multiple entries could match this loan transfer. Review the matching entries first.")
        return candidates[0] if candidates else None

    def _link_existing_transfer_entries(self, transaction_id: int, counterpart_id: int, *,
        transfer_group: str | None = None, category_id: int | None = None, payee_ids: dict[str, int] | None = None
    ) -> str:
        """Link two existing entries without changing transaction counts or balances."""
        self.check_split_counterpart_edit([transaction_id, counterpart_id])
        self._check_asset_transaction_edit([transaction_id, counterpart_id])
        rows = self.db.connection.execute(
            """SELECT t.id, t.account_id, t.amount, t.transfer_group,
                      t.transaction_state, a.name AS account_name
               FROM transactions t
               JOIN accounts a ON a.id = t.account_id
               WHERE t.id IN (?, ?)""",
            (transaction_id, counterpart_id),
        ).fetchall()
        by_id = {int(row["id"]): row for row in rows}
        if set(by_id) != {transaction_id, counterpart_id}:
            raise ValueError("Both transfer transactions must already exist.")

        transaction = by_id[transaction_id]
        counterpart = by_id[counterpart_id]
        if transaction["account_id"] == counterpart["account_id"]:
            raise ValueError("Transfer transactions must belong to different accounts.")

        if transaction["amount"] + counterpart["amount"] != 0:
            raise ValueError("Transfer transactions must have equal and opposite amounts.")

        if transaction["transfer_group"] or counterpart["transfer_group"]:
            raise ValueError("One of these transactions is already linked as a transfer.")

        if self.db.connection.execute("SELECT 1 FROM transaction_splits WHERE transaction_id IN (?, ?) LIMIT 1",
            (transaction_id, counterpart_id)).fetchone():
            raise ValueError("Remove the split before linking the transaction as a transfer.")

        if transaction["transaction_state"] == "voided" or counterpart["transaction_state"] == "voided":
            raise ValueError("Voided transactions cannot be linked as transfers.")

        account_ids = (int(transaction["account_id"]), int(counterpart["account_id"]))
        balances_before = {account_id: self.get_account(account_id).balance for account_id in account_ids}
        transaction_ids_before = self._transaction_ids_for_accounts(account_ids)

        category_id = category_id or self._category_id("Transfer")
        transfer_group = transfer_group or uuid.uuid4().hex
        transaction_payee = self._account_payee_id(counterpart["account_name"], cache=payee_ids)
        counterpart_payee = self._account_payee_id(transaction["account_name"], cache=payee_ids)
        self.db.connection.execute(
            """UPDATE transactions
               SET transfer_group = ?, category_id = ?, payee_id = ?
               WHERE id = ?""",
            (transfer_group, category_id, transaction_payee, transaction_id),
        )
        self.db.connection.execute(
            """UPDATE transactions
               SET transfer_group = ?, category_id = ?, payee_id = ?
               WHERE id = ?""",
            (transfer_group, category_id, counterpart_payee, counterpart_id),
        )

        balances_after = {account_id: self.get_account(account_id).balance for account_id in account_ids}
        transaction_ids_after = self._transaction_ids_for_accounts(account_ids)
        if transaction_ids_after != transaction_ids_before:
            raise sqlite3.IntegrityError("Linking existing transfer entries must not create or remove transactions.")

        if balances_after != balances_before:
            raise sqlite3.IntegrityError("Linking existing transfer entries must not change account balances.")

        return transfer_group

    def _transaction_ids_for_accounts(self, account_ids: Iterable[int]) -> tuple[int, ...]:
        account_ids = tuple(dict.fromkeys(account_ids))
        placeholders = ",".join("?" for _ in account_ids)
        return tuple(
            int(row[0])
            for row in self.db.connection.execute(
                f"""SELECT id FROM transactions
                    WHERE account_id IN ({placeholders}) ORDER BY id""",
                account_ids)
        )

    def transactions(self, account_id: int, query: str = "", status_filter: str = "All") -> list[Transaction]:
        opening = self._opening_balance(account_id)
        query = query.strip().casefold().replace("$", "").replace(",", "")
        rows = self._ledger_rows("t.account_id = ?", (account_id,), include_search_terms=bool(query))
        balance = opening
        result: list[Transaction] = []
        for row in rows:
            if row["transaction_state"] != "voided":
                balance += row["amount"]

            transaction = transaction_from_row(row, balance)
            if query and not matches_transaction_query(transaction, query):
                continue

            if not matches_status_filter(transaction, status_filter):
                continue

            result.append(transaction)

        return result

    def get_transaction(self, transaction_id: int) -> Transaction:
        with self.db.connection.read_snapshot():
            row = self._ledger_rows("t.id = ?", (transaction_id,)).fetchone()
            if row is None:
                raise ValueError("The selected transaction is no longer available.")

            balance = self._balance_through(row["account_id"], row["transaction_date"], transaction_id)

        return transaction_from_row(row, balance)

    def transaction_page(self, account_id: int, limit: int, *, before: tuple[str, int] | None = None,
        through: tuple[str, int] | None = None) -> tuple[list[Transaction], bool]:
        """Read a page of the ordinary ledger in chronological order."""
        if limit < 1:
            raise ValueError("A ledger page must contain at least one entry.")

        condition = "t.account_id = ?"
        parameters = (account_id,)
        cursor = before if before is not None else through
        if cursor is not None:
            operator = "<" if before is not None else "<="
            condition += f" AND (t.transaction_date, t.id) {operator} (?, ?)"
            parameters += tuple(cursor)

        with self.db.connection.read_snapshot():
            rows = list(self._ledger_rows(condition, parameters, latest=limit + 1))
            if not rows:
                return [], False

            page_rows = rows[:limit]
            if cursor is None:
                balance = self.get_account(account_id).balance - sum(
                    row["amount"] for row in page_rows if row["transaction_state"] != "voided"
                )
            else:
                oldest = page_rows[-1]
                balance = self._balance_through(account_id, oldest["transaction_date"], oldest["id"])
                if oldest["transaction_state"] != "voided":
                    balance -= oldest["amount"]

        page = []
        for row in reversed(page_rows):
            if row["transaction_state"] != "voided":
                balance += row["amount"]

            page.append(transaction_from_row(row, balance))

        return page, len(rows) > limit

    def _balance_through(self, account_id: int, transaction_date: str, transaction_id: int | None = None, *,
        posted_only: bool = False) -> int:
        """Sum cached full months and scan only the cutoff month when the cutoff is a particular entry."""
        prefix = "posted" if posted_only else "ledger"
        month = transaction_date[:7]
        operator = "<=" if transaction_id is None else "<"
        partial_month = ""
        parameters = {"account": account_id, "month": month, "through": transaction_date}
        if transaction_id is not None:
            state = "= 'posted'" if posted_only else "!= 'voided'"
            partial_month = f"""
                UNION ALL
                SELECT amount / {LEDGER_AMOUNT_BASE}, amount % {LEDGER_AMOUNT_BASE} FROM transactions
                WHERE account_id = :account AND transaction_state {state}
                  AND transaction_date >= :first_day AND (transaction_date, id) <= (:day, :entry)
            """
            parameters.update(first_day=f"{month}-01", day=transaction_date, entry=transaction_id)

        row = self.db.connection.execute(
            f"""WITH amounts(high, low) AS (
                    SELECT {prefix}_high, {prefix}_low FROM ledger_monthly_totals
                    WHERE account_id = :account AND month {operator} :month
                    {partial_month}
                ), totals AS (
                    SELECT COALESCE(SUM(high), 0) AS high, COALESCE(SUM(low), 0) AS low FROM amounts
                )
                SELECT CASE WHEN opening_date > :through THEN 0 ELSE opening_balance END, high, low
                    FROM accounts CROSS JOIN totals WHERE id = :account""",
            parameters,
        ).fetchone()
        if row is None:
            raise ValueError("Account not found.")

        opening, high, low = row
        return opening + high * LEDGER_AMOUNT_BASE + low

    def _ledger_rows(self, condition: str, parameters: tuple, *, latest: int | None = None,
        include_search_terms: bool = False):
        order = "t.transaction_date DESC, t.id DESC LIMIT ?" if latest is not None else "t.transaction_date, t.id"
        split_search_terms = SPLIT_EQUITY_CATEGORY_NAMES if include_search_terms else "NULL"
        return self.db.connection.execute(
            f"""
            SELECT t.*, p.name AS payee, c.name AS category,
                   {SPLIT_CATEGORY_NAMES} AS split_categories,
                   {split_search_terms} AS split_search_terms,
                   COALESCE((
                       SELECT GROUP_CONCAT(name, char(31)) FROM (
                           SELECT l.name AS name FROM transaction_labels tl
                           JOIN labels l ON l.id = tl.label_id
                           WHERE tl.transaction_id = t.id
                           ORDER BY l.name COLLATE NOCASE
                       )
                   ), '') AS labels,
                   (SELECT COUNT(*) FROM attachments x WHERE x.transaction_id = t.id)
                       AS attachment_count
            FROM transactions t JOIN payees p ON p.id = t.payee_id
            JOIN categories c ON c.id = t.category_id
            WHERE {condition} ORDER BY {order}
            """,
            (*parameters, latest) if latest is not None else parameters,
        )

    def balance_on(self, account_id: int, through_date: date, *, posted_only: bool = False) -> int:
        last_day = monthrange(through_date.year, through_date.month)[1]
        last_entry = None if through_date.day == last_day else 2**63 - 1
        return self._balance_through(account_id, through_date.isoformat(), last_entry, posted_only=posted_only)

    def balance_history(self, account_ids: Iterable[int]) -> list[tuple[str, int]]:
        return self._queries.balance_history(account_ids)

    def breakdown(self, account_ids: Iterable[int] | None, dimension: str, income: bool = False, start: date | None = None,
        end: date | None = None) -> list[tuple[str, int]]:
        """Use all active accounts for None, or exactly the supplied accounts for an iterable."""
        return self._queries.breakdown(account_ids, dimension, income, start, end)

    def search_transactions(self, query: str = "", status_filter: str = "All", include_archived: bool = True, *,
        account_ids: Iterable[int] | None = None, start: date | None = None, end: date | None = None,
        minimum_amount: int | None = None, maximum_amount: int | None = None, category: str | None = None,
        label: str | None = None, _report_fields: tuple[str, ...] | None = None, _report_include_transfers: bool = True
    ) -> list[tuple[str, Transaction]]:
        return self._queries.search_transactions(query, status_filter, include_archived, account_ids=account_ids,
            start=start, end=end, minimum_amount=minimum_amount, maximum_amount=maximum_amount, category=category,
            label=label, _report_fields=_report_fields, _report_include_transfers=_report_include_transfers)

    def build_report(self, request: ReportRequest) -> ReportResult:
        """Build configurable transaction detail, totals, and plot-ready groups."""
        return build_transaction_report(request, self.search_transactions)

    def monthly_cash_flow(self, account_ids: Iterable[int], start: date, end: date) -> list[tuple[str, int, int]]:
        return self._queries.monthly_cash_flow(account_ids, start, end)

    def category_trend(self, account_ids: Iterable[int], start: date, end: date) -> list[tuple[str, str, int]]:
        return self._queries.category_trend(account_ids, start, end)

    def export_csv(self, destination: str | Path, account_ids: Iterable[int], start: date, end: date) -> int:
        return statement_exports.export_csv(self.db.connection, destination, account_ids, start, end)

    def export_qfx(self, destination: str | Path, account_id: int, start: date, end: date) -> int:
        return statement_exports.export_qfx(self, destination, account_id, start, end)

    def suggest_import_account(self, document: ImportDocument) -> int | None:
        return self._statement_imports.suggest_import_account(document)

    def preview_import(self, account_id: int, document: ImportDocument) -> ImportPreview:
        return self._statement_imports.preview_import(account_id, document)

    def commit_import(self, account_id: int, document: ImportDocument, category_overrides: dict[str, str] | None = None,
        label_overrides: dict[str, Iterable[str]] | None = None, *, add_balance_adjustment: bool = False
    ) -> ImportResult:
        return self._statement_imports.commit_import(account_id, document, category_overrides, label_overrides,
            add_balance_adjustment=add_balance_adjustment)

    def commit_reconciled_import(self, account_id: int, document: ImportDocument, *,
        confirmed_adjustment: int | None = None) -> tuple[ImportPreview, ImportResult | None]:
        """Recheck the statement against the ledger before applying an approved amount."""
        return self._statement_imports.commit_reconciled_import(account_id, document,
            confirmed_adjustment=confirmed_adjustment)

    def initialize_account_from_import(self, account_id: int, document: ImportDocument,
        category_overrides: dict[str, str] | None = None, label_overrides: dict[str, Iterable[str]] | None = None
    ) -> tuple[int | None, ImportResult]:
        """Import a new account's history and infer its balance before that history."""
        return self._statement_imports.initialize_account_from_import(account_id, document, category_overrides,
            label_overrides)

    def latest_import_batch(self, account_id: int | None = None) -> ImportBatch | None:
        return self._statement_imports.latest_import_batch(account_id)

    def rollback_import_batch(self, batch_id: int) -> int:
        return self._statement_imports.rollback_import_batch(batch_id)

    def _link_imported_transfer(self, account_id: int, transaction_id: int, transaction: ImportedTransaction,
        batch_id: int) -> str | None:
        """Link a clear counterpart or create one when the payee identifies an account."""
        hinted_account_id = self._mapped_transfer_account(account_id, transaction.payee, transaction.memo
        ) or self._transfer_account_from_payee(account_id, transaction.payee, transaction.memo)
        date_value = transaction.date.isoformat()
        account_filter = "" if hinted_account_id is None else "AND t.account_id = ?"
        parameters = (account_id, -transaction.amount, date_value, date_value)
        if hinted_account_id is not None:
            parameters += (hinted_account_id,)

        candidates = self.db.connection.execute(
            f"""SELECT t.id,
                      EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id = t.id)
                          AS is_split
               FROM transactions t
               JOIN accounts a ON a.id = t.account_id
               JOIN accounts source ON source.id = ?
               JOIN categories c ON c.id = t.category_id
               WHERE t.account_id != source.id AND t.amount = ?
                 AND t.transfer_group IS NULL
                 AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                 AND t.transaction_state != 'voided'
                 AND {TRANSFER_COUNTERPART_CATEGORY_FILTER}
                 AND t.transaction_date
                     BETWEEN date(?, '-{TRANSFER_MATCH_DAY_WINDOW} days')
                         AND date(?, '+{TRANSFER_MATCH_DAY_WINDOW} days')
                 {account_filter}
               LIMIT 2""",
            parameters,
        ).fetchall()

        if len(candidates) != 1 and (candidates or hinted_account_id is None):
            return None

        if len(candidates) == 1:
            counterpart = candidates[0]
            if counterpart["is_split"]:
                return None

            self._link_existing_transfer_entries(transaction_id, counterpart["id"])
            return "linked"

        assert hinted_account_id is not None
        category_id = self._category_id("Transfer")
        transfer_group = uuid.uuid4().hex
        account_names = dict(
            self.db.connection.execute("SELECT id, name FROM accounts WHERE id IN (?, ?)",
                (account_id, hinted_account_id))
        )
        destination_payee = self._account_payee_id(account_names[hinted_account_id])
        source_payee = self._account_payee_id(account_names[account_id])
        self.db.connection.execute(
            """UPDATE transactions
               SET transfer_group = ?, payee_id = ?, category_id = ?
               WHERE id = ?""",
            (transfer_group, destination_payee, category_id, transaction_id),
        )
        cursor = self.db.connection.execute(
            """INSERT INTO transactions
               (account_id, transaction_date, payee_id, amount, category_id, memo,
                transfer_group, external_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (hinted_account_id, date_value, source_payee, -transaction.amount, category_id, transaction.memo,
                transfer_group, f"transfer-mirror:{account_id}:{transaction.external_id}"),
        )
        self.db.connection.execute(
            """INSERT INTO imported_transactions(batch_id, transaction_id, source_row)
               VALUES (?, ?, 0)""",
            (batch_id, int(cursor.lastrowid)),
        )
        return "created"

    def _transfer_account_from_payee(self, account_id: int, payee: str, memo: str = "") -> int | None:
        accounts = [account for account in self.list_accounts() if account.id != account_id]
        description = f"{payee} {memo}".strip()
        normalized_payee = " ".join(re.findall(r"[a-z0-9]+", description.casefold()))
        number_matches = [
            account.id
            for account in accounts
            if account.account_last_four
            and re.search(rf"(?<!\d){re.escape(account.account_last_four)}(?!\d)", description)
        ]
        if len(number_matches) == 1:
            return number_matches[0]

        name_matches = []
        for account in accounts:
            normalized_name = " ".join(re.findall(r"[a-z0-9]+", account.name.casefold()))
            if len(normalized_name) >= 3 and normalized_name in normalized_payee:
                name_matches.append(account.id)

        if len(name_matches) == 1:
            return name_matches[0]

        if self._has_payment_word(description):
            liability_matches = self._liability_account_matches(account_id, description)
            if len(liability_matches) == 1:
                return liability_matches[0]

        return None

    def _is_liability_payment(self, source_account_id: int, transaction: ImportedTransaction,
        source_account: Account | None = None, accounts: list[Account] | None = None) -> bool:
        """Recognize card and loan payments not explicitly typed as transfers."""
        text = f"{transaction.payee} {transaction.memo}".strip()
        if not self._has_payment_word(text):
            return False

        source = source_account or self.get_account(source_account_id)
        if source.is_liability:
            return transaction.amount > 0

        if transaction.amount >= 0:
            return False

        normalized = self._normalized_payee(text)
        explicitly_liability_payment = re.search(
            r"\b(?:credit\s*(?:card|crd)|card|cc|loan|mortgage)\s+"
            r"(?:payment|pmt|autopay)\b|"
            r"\b(?:payment|pmt|autopay)\s+(?:to\s+)?"
            r"(?:credit\s*(?:card|crd)|card|cc|loan|mortgage)\b",
            normalized,
        )
        return bool(explicitly_liability_payment) or bool(
            self._liability_account_matches(source_account_id, text, accounts)
        )

    def _liability_account_matches(self, source_account_id: int, description: str, accounts: list[Account] | None = None
    ) -> list[int]:
        normalized = self._normalized_payee(description)
        description_tokens = set(normalized.split())
        generic_tokens = {"account", "autopay", "bank", "card", "credit", "online", "loan", "mortgage", "payment",
            "pmt", "the"}
        matches = []
        for account in accounts if accounts is not None else self.list_accounts():
            if account.id == source_account_id or not account.is_liability:
                continue

            if account.account_last_four and re.search(rf"(?<!\d){re.escape(account.account_last_four)}(?!\d)",
                description):
                matches.append(account.id)
                continue

            meaningful_name_tokens = set(self._normalized_payee(account.name).split()) - generic_tokens
            if meaningful_name_tokens and meaningful_name_tokens <= description_tokens:
                matches.append(account.id)

        return matches

    @staticmethod
    def _has_payment_word(text: str) -> bool:
        return re.search(r"\b(?:payment|pmt|autopay)\b", text, re.IGNORECASE) is not None

    @staticmethod
    def _transfer_account_identifier(payee: str, memo: str = "", preferred_last_four: str | None = None) -> str | None:
        candidates = {digits[-4:] for digits in re.findall(r"(?<!\d)(\d{4,})(?!\d)", f"{payee} {memo}")}
        if preferred_last_four and preferred_last_four in candidates:
            return f"last4:{preferred_last_four}"

        if len(candidates) == 1:
            return f"last4:{candidates.pop()}"

        return None

    def _mapped_transfer_account(self, source_account_id: int, payee: str, memo: str = "") -> int | None:
        identifier = self._transfer_account_identifier(payee, memo)
        if identifier is None:
            return None

        row = self.db.connection.execute(
            """SELECT m.destination_account_id
               FROM transfer_account_mappings m
               JOIN accounts a ON a.id = m.destination_account_id
               WHERE m.source_account_id = ? AND m.identifier = ?
                 AND a.is_archived = 0""",
            (source_account_id, identifier),
        ).fetchone()
        return int(row[0]) if row else None

    def unlinked_imported_transfers(self, batch_id: int) -> list[Transaction]:
        row = self.db.connection.execute("SELECT account_id FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
        if row is None:
            return []

        ids = {
            imported[0]
            for imported in self.db.connection.execute(
                """SELECT it.transaction_id FROM imported_transactions it
                   JOIN transactions t ON t.id = it.transaction_id
                   JOIN categories c ON c.id = t.category_id
                   WHERE it.batch_id = ? AND t.transfer_group IS NULL
                     AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                     AND c.name = 'Transfer' COLLATE NOCASE""",
                (batch_id,),
            )
        }
        return [transaction for transaction in self.transactions(row[0]) if transaction.id in ids]

    def reviewable_imported_transfers(self, batch_id: int) -> list[Transaction]:
        """Return unlinked transfers whose stable identifier has not been declined."""
        transfers = self.unlinked_imported_transfers(batch_id)
        if not transfers:
            return []

        source_account_id = transfers[0].account_id
        ignored = {
            row[0]
            for row in self.db.connection.execute(
                """SELECT identifier FROM ignored_transfer_identifiers
                   WHERE source_account_id = ?""",
                (source_account_id,),
            )
        }
        return [
            transaction
            for transaction in transfers
            if self._transfer_account_identifier(transaction.payee, transaction.memo) not in ignored
        ]

    def ignore_imported_transfer_identifier(self, transaction_id: int) -> bool:
        """Remember that an identified transfer should not prompt for manual linking."""
        row = self.db.connection.execute(
            """SELECT t.account_id, t.memo, t.transfer_group, p.name AS payee,
                      c.name AS category
               FROM transactions t
               JOIN payees p ON p.id = t.payee_id
               JOIN categories c ON c.id = t.category_id
               WHERE t.id = ?""",
            (transaction_id,),
        ).fetchone()
        if row is None or row["transfer_group"] or row["category"].casefold() != "transfer":
            return False

        identifier = self._transfer_account_identifier(row["payee"], row["memo"])
        if identifier is None:
            return False

        with self.db.connection:
            self.db.connection.execute(
                """INSERT OR IGNORE INTO ignored_transfer_identifiers
                   (source_account_id, identifier) VALUES (?, ?)""",
                (row["account_id"], identifier),
            )

        return True

    def link_imported_transfer(self, transaction_id: int, destination_account_id: int, *, automatic: bool = False
    ) -> bool:
        """Link an import, leaving split counterparts for manual review during automatic matching."""
        self.check_split_counterpart_edit([transaction_id])
        row = self.db.connection.execute(
            """SELECT t.*, a.name AS account_name, p.name AS payee, c.name AS category
               FROM transactions t JOIN accounts a ON a.id = t.account_id
               JOIN payees p ON p.id = t.payee_id
               JOIN categories c ON c.id = t.category_id WHERE t.id = ?""",
            (transaction_id,),
        ).fetchone()
        if row is None or row["category"].casefold() != "transfer":
            raise ValueError("The imported transfer was not found.")

        if row["transfer_group"]:
            return False

        if row["account_id"] == destination_account_id:
            raise ValueError("Choose a different account for the other side of the transfer.")

        destination = self.get_account(destination_account_id)
        identifier = self._transfer_account_identifier(row["payee"], row["memo"], destination.account_last_four)
        counterpart = self._unlinked_transfer_counterpart(row["account_id"], destination.id, row["transaction_date"],
            -row["amount"])
        if counterpart and counterpart["is_split"]:
            if automatic:
                return False

            raise ValueError("Remove the split from the matching transaction before linking it.")

        category_id = self._category_id("Transfer")
        transfer_group = uuid.uuid4().hex
        with self.db.connection:
            if identifier:
                self.db.connection.execute(
                    """INSERT INTO transfer_account_mappings
                       (source_account_id, identifier, destination_account_id)
                       VALUES (?, ?, ?)
                       ON CONFLICT(source_account_id, identifier) DO UPDATE SET
                           destination_account_id = excluded.destination_account_id""",
                    (row["account_id"], identifier, destination.id),
                )
                self.db.connection.execute(
                    """DELETE FROM ignored_transfer_identifiers
                       WHERE source_account_id = ? AND identifier = ?""",
                    (row["account_id"], identifier),
                )

            if counterpart:
                self._link_existing_transfer_entries(transaction_id, counterpart["id"], transfer_group=transfer_group,
                    category_id=category_id)
                return True

            destination_payee = self._account_payee_id(destination.name)
            source_payee = self._account_payee_id(row["account_name"])
            self.db.connection.execute(
                """UPDATE transactions
                   SET transfer_group = ?, payee_id = ?, category_id = ?
                   WHERE id = ?""",
                (transfer_group, destination_payee, category_id, transaction_id),
            )
            cursor = self.db.connection.execute(
                """INSERT INTO transactions
                   (account_id, transaction_date, payee_id, amount, category_id, memo,
                    transfer_group, external_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (destination.id, row["transaction_date"], source_payee, -row["amount"], category_id, row["memo"],
                    transfer_group, f"transfer-mirror:manual:{transaction_id}"),
            )
            self._associate_imported_counterpart(transaction_id, int(cursor.lastrowid))
            if row["amount"] > 0:
                self.assets.check_book_values([destination.id])

        return True

    def link_mapped_imported_transfers(self, batch_id: int) -> int:
        """Link unreviewed transfers using identifiers approved on an earlier transfer."""
        linked = 0
        for transaction in self.unlinked_imported_transfers(batch_id):
            destination_id = self._mapped_transfer_account(transaction.account_id, transaction.payee, transaction.memo)
            if destination_id is None:
                continue

            if self.link_imported_transfer(transaction.id, destination_id, automatic=True):
                linked += 1

        return linked

    def _associate_imported_counterpart(self, source_transaction_id: int, counterpart_transaction_id: int) -> None:
        batch = self.db.connection.execute(
            """SELECT batch_id FROM imported_transactions
               WHERE transaction_id = ? ORDER BY batch_id DESC LIMIT 1""",
            (source_transaction_id,),
        ).fetchone()
        if batch:
            self.db.connection.execute(
                """INSERT INTO imported_transactions(batch_id, transaction_id, source_row)
                   VALUES (?, ?, 0)""",
                (batch["batch_id"], counterpart_transaction_id),
            )

    def verify_and_repair_transfer_links(self) -> TransferVerificationReport:
        """Verify transfer pairs and repair only unambiguous link problems."""
        backup_path = self.db.create_safety_backup("transfer-verification")
        category_id = self._category_id("Transfer")
        groups: dict[str, list[sqlite3.Row]] = {}
        for row in self.db.connection.execute(
            """SELECT t.id, t.account_id, t.amount, t.transaction_date,
                      t.payee_id, t.category_id, t.transfer_group, a.name AS account_name,
                      asset.transaction_id IS NOT NULL AS recorded_asset
               FROM transactions t JOIN accounts a ON a.id = t.account_id
               LEFT JOIN asset_transactions asset ON asset.transaction_id = t.id
               WHERE t.transfer_group IS NOT NULL
               ORDER BY t.transfer_group, t.id"""
        ):
            groups.setdefault(row["transfer_group"], []).append(row)

        malformed_ids: list[int] = []
        valid_groups: list[list[sqlite3.Row]] = []
        for entries in groups.values():
            if (
                len(entries) != 2
                or entries[0]["account_id"] == entries[1]["account_id"]
                or entries[0]["amount"] + entries[1]["amount"] != 0
            ):
                malformed_ids.extend(entry["id"] for entry in entries)
            else:
                valid_groups.append(entries)

        repaired_pairs = 0
        with self.db.connection:
            if malformed_ids:
                for start in range(0, len(malformed_ids), SQLITE_BATCH_SIZE):
                    chunk = malformed_ids[start : start + SQLITE_BATCH_SIZE]
                    placeholders = ",".join("?" for _ in chunk)
                    self.db.connection.execute(
                        f"""UPDATE transactions SET transfer_group = NULL
                            WHERE id IN ({placeholders})""",
                        chunk,
                    )

            payee_ids = self._classifications.name_id_cache("payees")
            for first, second in valid_groups:
                if (first["recorded_asset"] or second["recorded_asset"]) and first["payee_id"] == second["payee_id"]:
                    first_payee = second_payee = first["payee_id"]
                else:
                    first_payee = self._account_payee_id(second["account_name"], cache=payee_ids)
                    second_payee = self._account_payee_id(first["account_name"], cache=payee_ids)
                needs_repair = (
                    first["category_id"] != category_id
                    or second["category_id"] != category_id
                    or first["payee_id"] != first_payee
                    or second["payee_id"] != second_payee
                )
                if not needs_repair:
                    continue

                self.db.connection.execute(
                    """UPDATE transactions SET category_id = ?, payee_id = ?
                       WHERE id = ?""",
                    (category_id, first_payee, first["id"]),
                )
                self.db.connection.execute(
                    """UPDATE transactions SET category_id = ?, payee_id = ?
                       WHERE id = ?""",
                    (category_id, second_payee, second["id"]),
                )
                repaired_pairs += 1

            unlinked = self.db.connection.execute(
                """SELECT t.id, t.account_id, t.amount, t.transaction_date,
                          a.name AS account_name
                   FROM transactions t
                   JOIN accounts a ON a.id = t.account_id
                   WHERE t.transfer_group IS NULL AND t.category_id = ?
                     AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                     AND t.transaction_state != 'voided'
                   ORDER BY t.transaction_date, t.id""",
                (category_id,),
            ).fetchall()
            by_id = {row["id"]: row for row in unlinked}
            dated = {row["id"]: date.fromisoformat(row["transaction_date"]).toordinal() for row in unlinked}
            candidate_buckets: dict[tuple[int, int], list[int]] = {}
            for row in unlinked:
                candidate_buckets.setdefault((row["amount"], dated[row["id"]]), []).append(row["id"])

            candidates: dict[int, list[int]] = {}
            for transaction in unlinked:
                candidates[transaction["id"]] = [
                    candidate_id
                    for day_offset in range(-TRANSFER_MATCH_DAY_WINDOW, TRANSFER_MATCH_DAY_WINDOW + 1)
                    for candidate_id in candidate_buckets.get(
                        (-transaction["amount"], dated[transaction["id"]] + day_offset), ())
                    if by_id[candidate_id]["account_id"] != transaction["account_id"]
                ]

            linked_ids: set[int] = set()
            newly_linked = 0
            for transaction_id, matches in candidates.items():
                if transaction_id in linked_ids or len(matches) != 1:
                    continue

                counterpart_id = matches[0]
                if counterpart_id in linked_ids or candidates.get(counterpart_id) != [transaction_id]:
                    continue

                self._link_existing_transfer_entries(transaction_id, counterpart_id, category_id=category_id,
                    payee_ids=payee_ids)
                linked_ids.update((transaction_id, counterpart_id))
                newly_linked += 1

        unresolved = [transaction_id for transaction_id in by_id if transaction_id not in linked_ids]
        ambiguous = sum(bool(candidates[transaction_id]) for transaction_id in unresolved)
        missing = len(unresolved) - ambiguous
        return TransferVerificationReport(backup_path, len(valid_groups), repaired_pairs, newly_linked,
            len(malformed_ids), missing, ambiguous)

    def update_transaction_flags(self, transaction_ids: Iterable[int], *, category: str | None = None,
        clearance: str | None = None, state: str | None = None, reviewed: bool | None = None,
        tax_related: bool | None = None) -> int:
        ids = sorted(set(transaction_ids))
        if not ids:
            return 0

        if category is not None:
            self.check_split_counterpart_edit(ids)

        if clearance is not None and clearance not in EDITABLE_CLEARANCE_STATES:
            raise ValueError("Unknown cleared status.")

        if state is not None and state not in TRANSACTION_STATES:
            raise ValueError("Unknown transaction state.")

        placeholders = ",".join("?" for _ in ids)
        changes_reconciliation = clearance is not None or state is not None
        if category is not None:
            if category.casefold() == "transfer":
                raise ValueError("Use the transfer command to create account transfers.")

            transfer = self.db.connection.execute(
                f"""SELECT 1 FROM transactions WHERE id IN ({placeholders})
                    AND transfer_group IS NOT NULL LIMIT 1""",
                ids,
            ).fetchone()
            if transfer:
                raise ValueError("Transfer categories cannot be changed with bulk editing.")

            if self.db.connection.execute(
                f"""SELECT 1 FROM transaction_splits
                    WHERE transaction_id IN ({placeholders}) LIMIT 1""",
                ids,
            ).fetchone():
                raise ValueError("Use Edit Split to change categories for a split transaction.")

        with self.db.connection.atomic():
            if category is not None:
                self._check_asset_transaction_edit(ids)

            if changes_reconciliation and self._contains_reconciled_transaction(ids, include_transfers=state is not None
            ):
                raise ValueError("Undo the account reconciliation before changing its status or state.")

            category_id = None
            if state is not None:
                related_ids = set(self._split_family_ids(ids)) - set(ids)
                for batch in _id_batches(related_ids):
                    placeholders = ",".join("?" for _ in batch)
                    self.db.connection.execute(
                        f"UPDATE transactions SET transaction_state = ? WHERE id IN ({placeholders})", (state, *batch))

                groups = [
                    row[0]
                    for row in self.db.connection.execute(
                        f"""SELECT DISTINCT transfer_group FROM transactions
                            WHERE id IN ({",".join("?" for _ in ids)})
                              AND transfer_group IS NOT NULL""",
                        ids,
                    )
                ]
                if groups:
                    placeholders = ",".join("?" for _ in groups)
                    self.db.connection.execute(
                        f"""UPDATE transactions SET transaction_state = ?
                            WHERE transfer_group IN ({placeholders})""",
                        (state, *groups),
                    )

            assignments = []
            values: list[object] = []
            if category is not None:
                assignments.append("category_id = ?")
                category_id = self._category_id(category)
                values.append(category_id)

            if clearance is not None:
                assignments.append("clearance = ?")
                values.append(clearance)

            if state is not None:
                assignments.append("transaction_state = ?")
                values.append(state)

            if reviewed is not None:
                assignments.append("is_reviewed = ?")
                values.append(int(reviewed))

            if tax_related is not None:
                assignments.append("is_tax_related = ?")
                values.append(int(tax_related))

            if not assignments:
                return 0

            placeholders = ",".join("?" for _ in ids)
            cursor = self.db.connection.execute(
                f"UPDATE transactions SET {', '.join(assignments)} WHERE id IN ({placeholders})", (*values, *ids))
            if state is not None:
                self.assets.check_book_values(self._asset_accounts_for_transactions(ids))

            if category_id is not None:
                associations = self.db.connection.execute(
                    f"""SELECT DISTINCT p.name, t.amount < 0 AS is_debit
                        FROM transactions t JOIN payees p ON p.id = t.payee_id
                        WHERE t.id IN ({placeholders})""",
                    ids,
                ).fetchall()
                for association in associations:
                    self._payee_id(association["name"], category_id, -1 if association["is_debit"] else 1)

        return cursor.rowcount

    def update_transaction_labels(self, transaction_ids: Iterable[int], labels: Iterable[str] = (), *,
        mode: str = "replace") -> int:
        ids = sorted(set(transaction_ids))
        if not ids:
            return 0

        if mode not in {"replace", "add", "remove", "clear"}:
            raise ValueError("Unknown label update mode.")

        requested = self._classifications.normalize_labels(labels)
        with self.db.connection:
            label_ids = self._classifications.name_id_cache("labels")
            placeholders = ",".join("?" for _ in ids)
            rows = self.db.connection.execute(
                f"""SELECT t.id, t.amount, t.payee_id,
                           COALESCE(GROUP_CONCAT(l.name, char(31)), '') AS labels
                    FROM transactions t
                    LEFT JOIN transaction_labels tl ON tl.transaction_id = t.id
                    LEFT JOIN labels l ON l.id = tl.label_id
                    WHERE t.id IN ({placeholders}) GROUP BY t.id""",
                ids,
            ).fetchall()
            for row in rows:
                current = {label.casefold(): label for label in row["labels"].split("\x1f") if label}
                if mode == "replace":
                    result = requested
                elif mode == "clear":
                    result = ()
                elif mode == "add":
                    for label in requested:
                        current[label.casefold()] = label

                    result = tuple(current.values())
                else:
                    removed = {label.casefold() for label in requested}
                    result = tuple(label for key, label in current.items() if key not in removed)

                self._classifications.set_transaction_labels(row["id"], result, row["payee_id"], row["amount"],
                    label_ids)

        return len(rows)

    def matching_payee_direction_count(self, payee: str, amount: int, *, excluding_transaction_id: int | None = None
    ) -> int:
        """Count ordinary transactions sharing a payee and debit/credit direction."""
        return self._classifications.matching_payee_direction_count(payee, amount,
            excluding_transaction_id=excluding_transaction_id)

    def matching_payee_direction_label_count(self, payee: str, amount: int, labels: Iterable[str], *,
        excluding_transaction_id: int | None = None) -> int:
        """Count matching transactions missing at least one requested label."""
        return self._classifications.matching_payee_direction_label_count(payee, amount, labels,
            excluding_transaction_id=excluding_transaction_id)

    def apply_category_to_payee_direction(self, payee: str, amount: int, category: str) -> int:
        """Remember and apply a category to one payee and one money direction."""
        return self._classifications.apply_category_to_payee_direction(payee, amount, category)

    def apply_labels_to_payee_direction(self, payee: str, amount: int, labels: Iterable[str]) -> int:
        """Add labels to all ordinary transactions for one payee and direction."""
        return self._classifications.apply_labels_to_payee_direction(payee, amount, labels)

    def reconciliation_preview(self, account_id: int, statement_date: date, ending_balance: int
    ) -> ReconciliationPreview:
        row = self.db.connection.execute(
            """SELECT statement_date, ending_balance FROM reconciliations WHERE account_id = ?
               ORDER BY statement_date DESC, id DESC LIMIT 1""",
            (account_id,),
        ).fetchone()
        if row and statement_date <= date.fromisoformat(row["statement_date"]):
            raise ValueError("The statement date must be after the latest reconciliation.")

        account = self.get_account(account_id)
        if account.opening_date and statement_date < account.opening_date:
            raise ValueError("The statement precedes this account’s opening date.")
        opening = int(row["ending_balance"]) if row else account.opening_balance
        candidates = tuple(
            transaction
            for transaction in self.transactions(account_id)
            if transaction.date <= statement_date
            and transaction.clearance != "reconciled"
            and transaction.state == "posted"
        )
        return ReconciliationPreview(opening, ending_balance, candidates)

    def reconcile_account(self, account_id: int, statement_date: date, ending_balance: int,
        transaction_ids: Iterable[int]) -> int:
        with self.db.connection.atomic():
            preview = self.reconciliation_preview(account_id, statement_date, ending_balance)
            candidates = {transaction.id: transaction for transaction in preview.transactions}
            selected = sorted(set(transaction_ids))
            if any(transaction_id not in candidates for transaction_id in selected):
                raise ValueError("The reconciliation contains an unavailable transaction.")

            difference = (
                preview.opening_balance
                + sum(candidates[transaction_id].amount for transaction_id in selected)
                - ending_balance
            )
            if difference:
                raise ValueError(
                    f"The selected transactions differ from the statement by {cents_to_decimal(difference)}."
                )

            cursor = self.db.connection.execute(
                """INSERT INTO reconciliations
                   (account_id, statement_date, opening_balance, ending_balance)
                   VALUES (?, ?, ?, ?)""",
                (account_id, statement_date.isoformat(), preview.opening_balance, ending_balance),
            )
            reconciliation_id = int(cursor.lastrowid)
            self.db.connection.executemany(
                """INSERT INTO reconciliation_transactions
                   (reconciliation_id, transaction_id) VALUES (?, ?)""",
                [(reconciliation_id, transaction_id) for transaction_id in selected],
            )
            self.db.connection.execute(
                """UPDATE transactions SET clearance = 'reconciled', is_reviewed = 1
                   WHERE id IN (SELECT transaction_id FROM reconciliation_transactions WHERE reconciliation_id = ?)""",
                (reconciliation_id,),
            )

        return reconciliation_id

    def undo_latest_reconciliation(self, account_id: int) -> int:
        with self.db.connection.atomic():
            row = self.db.connection.execute(
                """SELECT id FROM reconciliations WHERE account_id = ?
                   ORDER BY statement_date DESC, id DESC LIMIT 1""",
                (account_id,),
            ).fetchone()
            if row is None:
                raise ValueError("This account has no reconciliation to undo.")

            reconciliation_id = int(row[0])
            updated = self.db.connection.execute(
                """UPDATE transactions SET clearance = CASE
                       WHEN EXISTS (
                           SELECT 1 FROM reconciliation_transactions other
                           WHERE other.transaction_id = transactions.id AND other.reconciliation_id != :id
                       ) THEN 'reconciled' ELSE 'cleared' END
                   WHERE id IN (
                       SELECT transaction_id FROM reconciliation_transactions WHERE reconciliation_id = :id
                   )""",
                {"id": reconciliation_id},
            ).rowcount
            self.db.connection.execute("DELETE FROM reconciliations WHERE id = ?", (reconciliation_id,))

        return updated

    def list_rules(self) -> list[TransactionRule]:
        return self._classifications.list_rules()

    def add_rule(self, match_text: str, replacement_payee: str = "", category: str = "", *,
        add_labels: Iterable[str] = (), remove_labels: Iterable[str] = ()) -> int:
        return self._classifications.add_rule(match_text, replacement_payee, category, add_labels=add_labels,
            remove_labels=remove_labels)

    def delete_rule(self, rule_id: int) -> None:
        self._classifications.delete_rule(rule_id)

    def add_attachment(self, transaction_id: int, source: str | Path) -> int:
        attachment = self._read_attachment(source)
        with self.db.connection:
            return self._insert_attachment(transaction_id, attachment)

    @staticmethod
    def _read_attachment(source: str | Path) -> tuple[str, str, bytes]:
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Attachment not found: {path}")

        if path.stat().st_size > ATTACHMENT_SIZE_LIMIT:
            raise ValueError("Attachments must be 25 MB or smaller.")

        with path.open("rb") as source_file:
            content = source_file.read(ATTACHMENT_SIZE_LIMIT + 1)

        if len(content) > ATTACHMENT_SIZE_LIMIT:
            raise ValueError("Attachments must be 25 MB or smaller.")

        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return path.name, media_type, content

    def _insert_attachment(self, transaction_id: int, attachment: tuple[str, str, bytes]) -> int:
        cursor = self.db.connection.execute(
            """INSERT INTO attachments(transaction_id, file_name, media_type, content)
               VALUES (?, ?, ?, ?)""",
            (transaction_id, *attachment),
        )
        return int(cursor.lastrowid)

    def list_attachments(self, transaction_id: int) -> list[Attachment]:
        rows = self.db.connection.execute(
            """SELECT id, transaction_id, file_name, media_type, LENGTH(content) AS size
               FROM attachments WHERE transaction_id = ? ORDER BY id""",
            (transaction_id,),
        )
        return [Attachment(*row) for row in rows]

    def save_attachment(self, attachment_id: int, destination: str | Path) -> Path:
        row = self.db.connection.execute("SELECT content FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if row is None:
            raise ValueError("Attachment not found.")

        path = Path(destination).expanduser().resolve()
        path.write_bytes(row[0])
        return path

    def delete_attachment(self, attachment_id: int) -> None:
        with self.db.connection:
            self.db.connection.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))

    def duplicate_candidates(self) -> list[tuple[str, Transaction, Transaction]]:
        split_counterparts = {
            row[0] for row in self.db.connection.execute("SELECT counterpart_id FROM split_transfer_links")
        }
        ignored = {
            (row[0], row[1])
            for row in self.db.connection.execute(
                "SELECT first_transaction_id, second_transaction_id FROM duplicate_ignores"
            )
        }
        transactions_by_account: dict[int, tuple[str, list[Transaction]]] = {}
        recorded_assets = {row[0] for row in self.db.connection.execute(
            "SELECT transaction_id FROM asset_transactions UNION ALL SELECT transaction_id FROM asset_events")}
        for account_name, transaction in self.search_transactions(include_archived=True):
            if (
                transaction.transfer_group
                or transaction.state == "voided"
                or transaction.id in split_counterparts
                or transaction.id in recorded_assets
                or (not transaction.amount and transaction.split_categories)
            ):
                continue

            transactions_by_account.setdefault(transaction.account_id, (account_name, []))[1].append(transaction)

        results = []
        for account_name, transactions in transactions_by_account.values():
            by_amount_and_payee: dict[tuple[int, str], deque[Transaction]] = defaultdict(deque)
            keys = []
            for transaction in transactions:
                key = transaction.amount, self._normalized_payee(transaction.payee)
                by_amount_and_payee[key].append(transaction)
                keys.append(key)

            for first, key in zip(transactions, keys):
                matches = by_amount_and_payee[key]
                matches.popleft()
                for second in matches:
                    if (second.date - first.date).days > 3:
                        break

                    pair = (min(first.id, second.id), max(first.id, second.id))
                    if pair not in ignored:
                        results.append((account_name, first, second))

        return results

    def ignore_duplicate(self, first_id: int, second_id: int) -> None:
        first_id, second_id = sorted((first_id, second_id))
        with self.db.connection:
            self.db.connection.execute(
                """INSERT OR IGNORE INTO duplicate_ignores
                   (first_transaction_id, second_transaction_id) VALUES (?, ?)""",
                (first_id, second_id),
            )

    def merge_duplicate(self, keep_id: int, remove_id: int) -> None:
        with self.db.connection.atomic():
            self.check_split_counterpart_edit([keep_id, remove_id])
            self._check_asset_transaction_edit([keep_id, remove_id])
            keep_splits = self.transaction_splits(keep_id)
            removed_splits = self.transaction_splits(remove_id)
            if any(line.account_id is not None for line in (*keep_splits, *removed_splits)):
                raise ValueError("Remove the split account allocations before merging these transactions.")

            rows = self.db.connection.execute(
                """SELECT id, account_id, amount, category_id, transfer_group, external_id, clearance,
                           transaction_date, transaction_state, is_reviewed, is_tax_related FROM transactions
                    WHERE id IN (?, ?)""",
                (keep_id, remove_id),
            ).fetchall()
            if len(rows) != 2:
                raise ValueError("Both duplicate transactions must still exist.")

            if (
                rows[0]["account_id"] != rows[1]["account_id"]
                or rows[0]["amount"] != rows[1]["amount"]
                or rows[0]["transfer_group"]
                or rows[1]["transfer_group"]
            ):
                raise ValueError("Only matching non-transfer transactions can be merged.")

            keep = next(row for row in rows if row["id"] == keep_id)
            removed = next(row for row in rows if row["id"] == remove_id)
            if removed["clearance"] == "reconciled" and (
                keep["clearance"] == "reconciled"
                or keep["transaction_state"] != "posted"
                or keep["transaction_date"] != removed["transaction_date"]
            ):
                raise ValueError("Undo the account reconciliation before merging these transactions.")

            if keep_splits and removed_splits and keep_splits != removed_splits:
                raise ValueError("Resolve the different splits before merging these transactions.")

            equity = dict(self.db.connection.execute(
                """SELECT source.transaction_id, source.equity_account_id
                   FROM equity_sources source JOIN transactions t ON t.id = source.transaction_id
                   LEFT JOIN transaction_splits split ON split.transaction_id = t.id
                   JOIN categories c ON c.id = COALESCE(split.category_id, t.category_id)
                   WHERE source.transaction_id IN (?, ?) AND c.business_role = 'owner_equity' AND c.is_system = 0
                         AND split.equity_account_id IS NULL""",
                (keep_id, remove_id),
            ))
            removed_equity = equity.get(remove_id)
            kept_equity = equity.get(keep_id)
            move_splits = bool(removed_splits and not keep_splits)
            removes_posted_equity = (
                removed["transaction_state"] == "posted" and keep["transaction_state"] != "posted"
                and (removed_equity is not None or any(line.equity_account_id is not None for line in removed_splits))
            )
            if (
                removes_posted_equity or (kept_equity is not None and move_splits)
                or (removed_equity is not None and (
                    (kept_equity is not None and kept_equity != removed_equity)
                    or (keep_splits and not removed_splits)
                ))
            ):
                raise ValueError("Resolve the different equity allocations before merging these transactions.")

            move_equity = removed_equity is not None and kept_equity is None
            if move_splits or (move_equity and not removed_splits):
                self.db.connection.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
                    (removed["category_id"], keep_id))

            if move_equity:
                self.business.assign_equity_account(keep_id, removed_equity)

            if move_splits:
                self.db.connection.execute("UPDATE transaction_splits SET transaction_id = ? WHERE transaction_id = ?",
                    (keep_id, remove_id))

            clearance = (
                "reconciled"
                if "reconciled" in {keep["clearance"], removed["clearance"]}
                else "cleared"
                if "cleared" in {keep["clearance"], removed["clearance"]}
                else ""
            )
            self.db.connection.execute("UPDATE attachments SET transaction_id = ? WHERE transaction_id = ?",
                (keep_id, remove_id))

            # The kept entry retains its own import history. Bank IDs from both entries are saved below.
            self.db.connection.execute(
                """INSERT OR IGNORE INTO reconciliation_transactions
                   (reconciliation_id, transaction_id)
                   SELECT reconciliation_id, ? FROM reconciliation_transactions
                   WHERE transaction_id = ?""",
                (keep_id, remove_id),
            )
            self.db.connection.execute("DELETE FROM reconciliation_transactions WHERE transaction_id = ?", (remove_id,))
            self.db.connection.execute(
                """INSERT OR IGNORE INTO transaction_labels(transaction_id, label_id)
                   SELECT ?, label_id FROM transaction_labels
                   WHERE transaction_id = ?""",
                (keep_id, remove_id),
            )
            self.db.connection.execute(
                """UPDATE transaction_external_ids SET transaction_id = ?
                   WHERE transaction_id = ?""",
                (keep_id, remove_id),
            )
            self.db.connection.execute("DELETE FROM transactions WHERE id = ?", (remove_id,))
            self.db.connection.execute(
                """UPDATE transactions SET external_id = ?, clearance = ?,
                   is_reviewed = ?, is_tax_related = ? WHERE id = ?""",
                (keep["external_id"] or removed["external_id"], clearance,
                    int(bool(keep["is_reviewed"] or removed["is_reviewed"])),
                    int(bool(keep["is_tax_related"] or removed["is_tax_related"])), keep_id),
            )
            self.assets.check_book_values([keep["account_id"]])

    @staticmethod
    def _normalized_payee(payee: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", payee.casefold()))

    def _contains_reconciled_transaction(self, transaction_ids: list[int], *, include_transfers: bool = False) -> bool:
        if include_transfers:
            transaction_ids = self._split_family_ids(transaction_ids)

        placeholders = ",".join("?" for _ in transaction_ids)
        selected = f"SELECT id, transfer_group FROM transactions WHERE id IN ({placeholders})"
        condition = "id IN (SELECT id FROM selected)"
        if include_transfers:
            condition += " OR transfer_group IN (SELECT transfer_group FROM selected WHERE transfer_group IS NOT NULL)"

        return (
            self.db.connection.execute(
                f"""WITH selected AS ({selected})
                SELECT 1 FROM transactions WHERE ({condition})
                AND clearance = 'reconciled' LIMIT 1""",
                transaction_ids,
            ).fetchone()
            is not None
        )

    def _category_id(self, name: str, cache: dict[str, int] | None = None) -> int:
        return self._classifications.category_id(name, cache)

    def _insert_or_get_named_id(self, table: str, name: str) -> int:
        return self._classifications.insert_or_get_named_id(table, name)

    def _opening_balance(self, account_id: int) -> int:
        row = self.db.connection.execute("SELECT opening_balance FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise ValueError("Account not found.")

        return int(row[0])

    def _payee_id(self, name: str, category_id: int | None = None, amount: int | None = None,
        cache: dict[str, int] | None = None) -> int:
        return self._classifications.payee_id(name, category_id, amount, cache)

    def _account_payee_id(self, name: str, cache: dict[str, int] | None = None) -> int:
        return self._classifications.account_payee_id(name, cache)

    @staticmethod
    def _normalized_account_last_four(value: str | None) -> str | None:
        last_four = (value or "").strip()
        if last_four and not re.fullmatch(r"\d{4}", last_four):
            raise ValueError("Enter only the last four digits of the account number.")

        return last_four or None

    @staticmethod
    def _account(row) -> Account:
        return Account(id=row["id"], name=row["name"], account_type=row["account_type"],
            opening_balance=row["opening_balance"],
            balance=row["opening_balance"] + row["balance_high"] * LEDGER_AMOUNT_BASE + row["balance_low"],
            account_last_four=row["remote_account_id"], is_archived=bool(row["is_archived"]),
            business_role=row["business_role"],
            opening_date=date.fromisoformat(row["opening_date"]) if row["opening_date"] else None)
