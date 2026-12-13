"""Focused integrity checks for manual journal adjustments."""
from datetime import date
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from asterling_finance import adjustments
from asterling_finance.desktop.session import Session


class AdjustmentTests(unittest.TestCase):
    day = date(2025, 3, 31)
    later = date(2025, 4, 1)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.session = Session()
        self.addCleanup(self.session.shutdown)
        self.session.open(Path(self.directory.name) / "book.db", create=True, business_name="Studio")
        self.book = self.session.service.business
        self.f = self.session.service
        self.bank = self.f.add_account("Bank", "Checking", 100_000)

    def test_account_target_posts_counterpart_and_reverses_it(self):
        payable = self.f.add_account("Accrued costs", "Current Liability")
        expense = next(key for key, name, _ in self.book.category_roles() if name == "Professional Fees")
        entry = adjustments.post(self.book, self.day, "Accrue fees", [
            (f"category:{expense}", 12_500), (f"account:{payable}", -12_500)])
        splits = self.f.transaction_splits(entry)
        self.assertEqual([line.amount for line in splits], [-12_500, 12_500])
        self.assertEqual(splits[1].account_id, payable)
        self.assertIsNotNone(splits[1].counterpart_id)

        reversal = adjustments.reverse(self.book, entry, self.later, "Reverse accrual")
        self.assertEqual([line.amount for line in self.f.transaction_splits(reversal)], [12_500, -12_500])
        self.assertEqual(self.f.get_account(payable).balance, 0)
        with self.assertRaisesRegex(ValueError, "unreversed"):
            adjustments.reverse(self.book, entry, self.later, "Duplicate reversal")

    def test_adjustment_metadata_and_journal_lineage_are_immutable(self):
        expense = next(key for key, name, _ in self.book.category_roles() if name == "Professional Fees")
        revenue = next(key for key, name, _ in self.book.category_roles() if name == "Service Revenue")
        entry = adjustments.post(self.book, self.day, "Accrue fees", [
            (f"category:{expense}", 500), (f"category:{revenue}", -500)])
        connection = self.f.db.connection
        for sql, params in (
            ("UPDATE transactions SET memo='changed' WHERE id=?", (entry,)),
            ("UPDATE transactions SET payee_id=payee_id WHERE id=?", (entry,)),
            ("DELETE FROM journal_adjustments WHERE transaction_id=?", (entry,)),
        ):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Journal adjustment"), connection.atomic():
                connection.execute(sql, params)

    def test_loan_principal_is_never_an_adjustment_category(self):
        self.f.add_category("Loan Principal")
        category_id = self.f.db.connection.execute(
            "SELECT id FROM categories WHERE name='Loan Principal'").fetchone()[0]
        with self.f.db.connection.atomic():
            self.f.db.connection.execute("UPDATE categories SET business_role='expense' WHERE id=?", (category_id,))
        principal = f"category:{category_id}"
        self.assertNotIn(principal, adjustments.targets(self.book))
        with self.assertRaisesRegex(ValueError, "valid account"):
            adjustments.post(self.book, self.day, "Bad classification", [
                (principal, 100), (f"account:{self.bank}", -100)])
