"""Preview, apply, and undo imported statements for one ledger."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from datetime import date
from typing import TYPE_CHECKING, Iterable

from .database import SQLITE_BATCH_SIZE, FinanceConnection
from .models import Account
from .transaction_import import ImportBatch, ImportDocument, ImportPreview, ImportPreviewRow, ImportResult

if TYPE_CHECKING:
    from .classifications import Classifications
    from .service import FinanceService


TRANSFER_MATCH_DAY_WINDOW = 10


class StatementImports:
    def __init__(self, finance: FinanceService, classifications: Classifications):
        self.finance = finance
        self.classifications = classifications

    @property
    def connection(self) -> FinanceConnection:
        return self.finance.db.connection

    def _mapped_import_account(self, document: ImportDocument) -> sqlite3.Row | None:
        key = document.linkable_account_key
        if not key:
            return None

        return self.connection.execute(
            """SELECT a.id, a.name FROM import_sources s JOIN accounts a ON a.id = s.account_id
               WHERE s.institution = ? AND s.source_account_key = ?
                 AND EXISTS (
                     SELECT 1 FROM import_batches b WHERE b.account_id = a.id
                       AND b.institution = s.institution AND b.source_account_key = s.source_account_key
                 )""",
            (document.institution, key),
        ).fetchone()

    def _unique_account_with_ending(self, ending: str) -> int | None:
        rows = self.connection.execute(
            "SELECT id FROM accounts WHERE remote_account_id = ? AND is_archived = 0 LIMIT 2", (ending,)).fetchall()
        return rows[0]["id"] if len(rows) == 1 else None

    def suggest_import_account(self, document: ImportDocument) -> int | None:
        mapped = self._mapped_import_account(document)
        if mapped:
            return mapped["id"]

        if document.account_mask_complete and (ending := document.bank_account_ending):
            return self._unique_account_with_ending(ending)

        return None

    def _check_import_destination(self, account: Account, document: ImportDocument) -> str | None:
        mapped = self._mapped_import_account(document)
        if mapped and mapped["id"] != account.id:
            raise ValueError(f"This statement is already linked to {mapped['name']}. Choose that account to import it.")

        ending = document.bank_account_ending
        if ending and account.account_last_four:
            if ending != account.account_last_four:
                raise ValueError(
                    f"The statement account ends in {ending}, but {account.name} ends in "
                    f"{account.account_last_four}. Choose the correct destination account."
                )

            if not mapped and document.account_mask_complete and self._unique_account_with_ending(ending) == account.id:
                return f"Account ending {ending} matches"

        if mapped:
            return "Matches the account linked by previous imports"

        return None

    def preview_import(self, account_id: int, document: ImportDocument) -> ImportPreview:
        with self.connection.read_snapshot():
            return self._preview_import(account_id, document)

    def _preview_import(self, account_id: int, document: ImportDocument) -> ImportPreview:
        source_account = self.finance.get_account(account_id)
        destination_match = self._check_import_destination(source_account, document)
        active_accounts = self.finance.list_accounts()
        dates = [transaction.date for transaction in document.transactions]
        first_date = min(dates, default=date.max)
        last_date = max(dates, default=date.min)
        external_ids = [transaction.external_id for transaction in document.transactions]
        existing: set[str] = set()
        used_transfer_matches: set[int] = set()
        for start in range(0, len(external_ids), SQLITE_BATCH_SIZE):
            chunk = external_ids[start : start + SQLITE_BATCH_SIZE]
            placeholders = ",".join("?" for _ in chunk)
            for row in self.connection.execute(
                f"""SELECT external_id, transaction_id FROM transaction_external_ids
                    WHERE account_id = ? AND external_id IN ({placeholders})""",
                (account_id, *chunk),
            ):
                existing.add(row["external_id"])
                used_transfer_matches.add(row["transaction_id"])

        manual_rows = self.connection.execute(
            """SELECT t.transaction_date, t.amount, p.name AS payee
               FROM transactions t JOIN payees p ON p.id = t.payee_id
               WHERE t.account_id = ? AND t.transaction_state = 'posted'
                 AND t.transaction_date BETWEEN ? AND ?
                 AND NOT EXISTS (
                     SELECT 1 FROM transaction_external_ids x
                     WHERE x.transaction_id = t.id
                 )""",
            (account_id, first_date.isoformat(), last_date.isoformat()),
        ).fetchall()
        manual_matches = Counter(
            self._import_match_key(row["transaction_date"], row["amount"], row["payee"]) for row in manual_rows
        )
        transfer_matches: dict[int, list[tuple[date, int]]] = defaultdict(list)
        transfer_start = date.fromordinal(max(date.min.toordinal(), first_date.toordinal() - TRANSFER_MATCH_DAY_WINDOW))
        transfer_end = date.fromordinal(min(date.max.toordinal(), last_date.toordinal() + TRANSFER_MATCH_DAY_WINDOW))
        for row in self.connection.execute(
            """SELECT t.id, t.transaction_date, t.amount FROM transactions t
               JOIN categories c ON c.id = t.category_id
               WHERE t.account_id = ? AND t.transaction_state = 'posted'
                 AND t.transaction_date BETWEEN ? AND ?
                 AND c.name = 'Transfer' COLLATE NOCASE""",
            (account_id, transfer_start.isoformat(), transfer_end.isoformat()),
        ):
            transfer_matches[row["amount"]].append((date.fromisoformat(row["transaction_date"]), row["id"]))

        rows: list[ImportPreviewRow] = []
        suggestions: dict[tuple[str, bool], tuple[str | None, tuple[str, ...]]] = {}
        rules: dict[str, sqlite3.Row | None] = {}
        resolved_payees: dict[str, str] = {}
        seen = set(existing)
        for transaction in document.transactions:
            payee = transaction.payee
            is_transfer = transaction.category_hint == "Transfer" or self.finance._is_liability_payment(account_id,
                transaction, source_account, active_accounts)
            duplicate = transaction.external_id in seen
            if not duplicate and not is_transfer:
                if payee not in resolved_payees:
                    resolved_payees[payee] = self.finance.resolved_payee_name(payee)

                match_key = self._import_match_key(transaction.date, transaction.amount, resolved_payees[payee])
                if manual_matches[match_key]:
                    duplicate = True
                    manual_matches[match_key] -= 1
            elif not duplicate:
                candidates = [
                    match_id
                    for match_date, match_id in transfer_matches.get(transaction.amount, ())
                    if match_id not in used_transfer_matches
                    and abs((match_date - transaction.date).days) <= TRANSFER_MATCH_DAY_WINDOW
                ]
                if len(candidates) == 1:
                    duplicate = True
                    used_transfer_matches.add(candidates[0])

            seen.add(transaction.external_id)
            suggestion_key = (" ".join(payee.casefold().split()), transaction.amount < 0)
            if suggestion_key not in suggestions:
                suggestions[suggestion_key] = (self.finance.suggested_category(payee, transaction.amount),
                    self.finance.suggested_labels(payee, transaction.amount))

            suggested, suggested_labels = suggestions[suggestion_key]
            category = "Transfer" if is_transfer else suggested or transaction.category_hint or "Uncategorized"
            labels = self.classifications.normalize_labels(transaction.label_hints or suggested_labels)
            if category.casefold() != "transfer":
                if payee not in rules:
                    rules[payee] = self.classifications.matching_transaction_rule(payee)

                rule = rules[payee]
                _, category = self.classifications.apply_rule_fields(rule, payee, category)
                labels = self.classifications.apply_rule_labels(rule, labels)

            rows.append(ImportPreviewRow(transaction, category, duplicate, labels))

        balance_date = document.balance_date
        posted_only = document.ledger_balance is not None
        if balance_date is None and posted_only and dates:
            balance_date = last_date

        balance_before = (
            self.finance.balance_on(account_id, balance_date or date.max, posted_only=posted_only)
            if balance_date or posted_only
            else source_account.balance
        )
        dated_total = sum(
            row.transaction.amount
            for row in rows
            if not row.duplicate and (balance_date is None or row.transaction.date <= balance_date)
        )
        projected = balance_before + dated_total
        difference = document.ledger_balance - projected if document.ledger_balance is not None else None
        duplicate_count = sum(row.duplicate for row in rows)
        return ImportPreview(account_id=account_id, document=document, rows=tuple(rows),
            imported_count=len(rows) - duplicate_count, duplicate_count=duplicate_count, balance_before=balance_before,
            projected_balance=projected, reconciliation_difference=difference, destination_match=destination_match)

    def commit_import(self, account_id: int, document: ImportDocument, category_overrides: dict[str, str] | None = None,
        label_overrides: dict[str, Iterable[str]] | None = None, *, add_balance_adjustment: bool = False
    ) -> ImportResult:
        with self.connection.atomic():
            preview = self.finance.preview_import(account_id, document)
            adjustment = preview.reconciliation_difference if add_balance_adjustment else 0
            if add_balance_adjustment and adjustment is None:
                raise ValueError("This file does not contain an ending balance to reconcile.")

            if preview.imported_count == 0 and not adjustment:
                raise ValueError("Every transaction in this file has already been imported.")

            return self._commit_import_preview(preview, adjustment or 0, category_overrides, label_overrides)

    def _commit_import_preview(self, preview: ImportPreview, adjustment: int,
        category_overrides: dict[str, str] | None = None, label_overrides: dict[str, Iterable[str]] | None = None
    ) -> ImportResult:
        account_id, document = preview.account_id, preview.document
        categories = category_overrides or {}
        labels_by_transaction = label_overrides or {}
        imported_count = 0
        duplicate_count = preview.duplicate_count
        linked_transfer_count = 0
        created_counterpart_count = 0
        with self.connection.atomic():
            category_ids = self.classifications.name_id_cache("categories")
            label_ids = self.classifications.name_id_cache("labels")
            payee_ids = self.classifications.name_id_cache("payees")
            batch_cursor = self.connection.execute(
                """INSERT INTO import_batches
                   (account_id, source_name, source_format, source_hash, institution,
                    source_account_key, source_account_mask, statement_balance,
                    statement_balance_date, duplicate_count, adjustment_amount)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (account_id, document.source_name, document.source_format, document.source_hash, document.institution,
                    document.account_key, document.account_mask, document.ledger_balance,
                    document.balance_date.isoformat() if document.balance_date else None, duplicate_count, adjustment),
            )
            batch_id = int(batch_cursor.lastrowid)
            if key := document.linkable_account_key:
                self.connection.execute(
                    """INSERT INTO import_sources
                       (institution, source_account_key, source_account_mask, account_id)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(institution, source_account_key) DO UPDATE SET
                           source_account_mask = excluded.source_account_mask,
                           account_id = excluded.account_id""",
                    (document.institution, key, document.account_mask, account_id),
                )

            for row in preview.rows:
                if row.duplicate:
                    continue

                transaction = row.transaction
                category_override = categories.get(transaction.external_id)
                category = (category_override or row.category).strip()
                labels = self.classifications.normalize_labels(
                    labels_by_transaction.get(transaction.external_id, row.labels)
                )
                if not category:
                    raise ValueError(f"Choose a category for {transaction.payee}.")

                payee = transaction.payee
                if category.casefold() != "transfer":
                    payee, rule_category = self.classifications.apply_rule_fields(
                        self.classifications.matching_transaction_rule(payee), payee, category)
                    if category_override is None:
                        category = rule_category

                category_id = self.classifications.category_id(category, category_ids)
                payee_id = self.classifications.payee_id(payee, category_id, transaction.amount, payee_ids)
                cursor = self.connection.execute(
                    """INSERT OR IGNORE INTO transactions
                       (account_id, transaction_date, payee_id, amount, category_id,
                        memo, external_id, clearance)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'cleared')""",
                    (account_id, transaction.date.isoformat(), payee_id, transaction.amount, category_id,
                        transaction.memo, transaction.external_id),
                )
                if not cursor.rowcount:
                    duplicate_count += 1
                    continue

                transaction_id = int(cursor.lastrowid)
                self.classifications.set_transaction_labels(transaction_id, labels, payee_id, transaction.amount,
                    label_ids)
                self.connection.execute(
                    """INSERT INTO imported_transactions(batch_id, transaction_id, source_row)
                       VALUES (?, ?, ?)""",
                    (batch_id, transaction_id, transaction.source_row),
                )
                imported_count += 1
                if category.casefold() == "transfer":
                    transfer_result = self.finance._link_imported_transfer(account_id, transaction_id, transaction,
                        batch_id)
                    if transfer_result:
                        linked_transfer_count += 1

                    if transfer_result == "created":
                        created_counterpart_count += 1

            if adjustment:
                adjustment_date = document.balance_date or max(
                    transaction.date for transaction in document.transactions
                )
                category_id = self.classifications.category_id("Balance Adjustment", category_ids)
                payee_id = self.classifications.payee_id("Balance Adjustment", category_id, adjustment, payee_ids)
                cursor = self.connection.execute(
                    """INSERT INTO transactions
                       (account_id, transaction_date, payee_id, amount, category_id,
                        memo, external_id, clearance)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'cleared')""",
                    (account_id, adjustment_date.isoformat(), payee_id, adjustment, category_id,
                        f"Reconciled to {document.source_name}", f"import-adjustment:{batch_id}"),
                )
                self.connection.execute(
                    """INSERT INTO imported_transactions(batch_id, transaction_id, source_row)
                       VALUES (?, ?, 0)""",
                    (batch_id, int(cursor.lastrowid)),
                )

            self.connection.execute(
                """UPDATE import_batches SET imported_count = ?, duplicate_count = ?
                   WHERE id = ?""",
                (imported_count, duplicate_count, batch_id),
            )
            touched_accounts = {account_id}
            if created_counterpart_count:
                touched_accounts.update(row[0] for row in self.connection.execute(
                    """SELECT DISTINCT t.account_id FROM imported_transactions i
                       JOIN transactions t ON t.id = i.transaction_id WHERE i.batch_id = ? AND i.source_row = 0""",
                    (batch_id,),
                ))

            self.finance.assets.check_book_values(touched_accounts)

        return ImportResult(batch_id, imported_count, duplicate_count, adjustment, linked_transfer_count,
            created_counterpart_count)

    def commit_reconciled_import(self, account_id: int, document: ImportDocument, *,
        confirmed_adjustment: int | None = None) -> tuple[ImportPreview, ImportResult | None]:
        with self.connection.atomic():
            preview = self.finance.preview_import(account_id, document)
            if confirmed_adjustment is not None and confirmed_adjustment != preview.reconciliation_difference:
                raise ValueError("The balance difference changed. Review the statement again.")

            if preview.imported_count == 0 and not confirmed_adjustment:
                return preview, None

            return preview, self._commit_import_preview(preview, confirmed_adjustment or 0)

    def initialize_account_from_import(self, account_id: int, document: ImportDocument,
        category_overrides: dict[str, str] | None = None, label_overrides: dict[str, Iterable[str]] | None = None
    ) -> tuple[int | None, ImportResult]:
        with self.connection.atomic():
            if self.finance.transactions(account_id):
                raise ValueError("Initial history can only be imported into an empty account.")

            opening_before = self.finance.get_account(account_id).opening_balance
            preview = self.finance.preview_import(account_id, document)
            inferred_opening = None
            if document.ledger_balance is not None:
                self.finance._check_opening_balance_edit(account_id)
                balance_date = document.balance_date or max(transaction.date for transaction in document.transactions)
                activity = sum(
                    row.transaction.amount
                    for row in preview.rows
                    if not row.duplicate and row.transaction.date <= balance_date
                )
                inferred_opening = document.ledger_balance - activity
                self.connection.execute("UPDATE accounts SET opening_balance = ? WHERE id = ?",
                    (inferred_opening, account_id))

            result = self.finance.commit_import(account_id, document, category_overrides, label_overrides)
            if inferred_opening is not None and inferred_opening != opening_before:
                self.connection.execute(
                    """INSERT INTO import_opening_balances(batch_id, opening_before, opening_inferred)
                       VALUES (?, ?, ?)""",
                    (result.batch_id, opening_before, inferred_opening),
                )

        return inferred_opening, result

    def latest_import_batch(self, account_id: int | None = None) -> ImportBatch | None:
        where = "WHERE account_id = ?" if account_id is not None else ""
        parameters = (account_id,) if account_id is not None else ()
        row = self.connection.execute(
            f"""SELECT * FROM import_batches {where}
                ORDER BY id DESC LIMIT 1""", parameters).fetchone()
        if row is None:
            return None

        return ImportBatch(id=row["id"], account_id=row["account_id"], source_name=row["source_name"],
            source_format=row["source_format"], imported_count=row["imported_count"],
            duplicate_count=row["duplicate_count"], adjustment_amount=row["adjustment_amount"],
            created_at=row["created_at"])

    def rollback_import_batch(self, batch_id: int) -> int:
        with self.connection.atomic():
            row = self.connection.execute("SELECT account_id FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
            if row is None:
                raise ValueError("Import batch not found.")

            transactions = self.connection.execute(
                """SELECT t.id, t.transfer_group, t.clearance
                   FROM imported_transactions i JOIN transactions t ON t.id = i.transaction_id
                   WHERE i.batch_id = ? AND NOT EXISTS (
                       SELECT 1 FROM imported_transactions other
                       WHERE other.transaction_id = i.transaction_id AND other.batch_id != i.batch_id
                   )""",
                (batch_id,),
            ).fetchall()
            if self.finance._contains_reconciled_transaction([row["id"] for row in transactions], include_transfers=True
            ):
                raise ValueError("Undo the account reconciliations for this import before undoing the import.")

            self.finance.check_split_counterpart_edit(row["id"] for row in transactions)

            self._undo_import_opening_balance(batch_id, row["account_id"])
            transaction_ids = [row["id"] for row in transactions]
            asset_accounts = self.finance._asset_accounts_for_transactions(transaction_ids)
            asset_accounts.add(row["account_id"])
            transfer_groups = sorted({row["transfer_group"] for row in transactions if row["transfer_group"]})
            for start in range(0, len(transaction_ids), SQLITE_BATCH_SIZE):
                chunk = transaction_ids[start : start + SQLITE_BATCH_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                self.connection.execute(f"DELETE FROM transactions WHERE id IN ({placeholders})", chunk)

            for start in range(0, len(transfer_groups), SQLITE_BATCH_SIZE):
                chunk = transfer_groups[start : start + SQLITE_BATCH_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                self.connection.execute(
                    f"""UPDATE transactions SET transfer_group = NULL
                        WHERE transfer_group IN ({placeholders})""",
                    chunk,
                )

            self.connection.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))
            self.finance.assets.check_book_values(asset_accounts)

        return len(transaction_ids)

    def _undo_import_opening_balance(self, batch_id: int, account_id: int) -> None:
        opening = self.connection.execute(
            """SELECT i.opening_before
               FROM import_opening_balances i JOIN accounts a ON a.opening_balance = i.opening_inferred
               WHERE i.batch_id = ? AND a.id = ?""",
            (batch_id, account_id),
        ).fetchone()
        if opening is not None:
            self.finance._check_opening_balance_edit(account_id)
            self.connection.execute("UPDATE accounts SET opening_balance = ? WHERE id = ?",
                (opening["opening_before"], account_id))

    @staticmethod
    def _import_match_key(transaction_date: date | str, amount: int, payee: str) -> tuple[str, int, str]:
        date_text = transaction_date.isoformat() if isinstance(transaction_date, date) else transaction_date
        normalized_payee = " ".join(payee.casefold().split())
        return date_text, amount, normalized_payee
