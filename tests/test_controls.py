import sqlite3
import unittest

from asterling_finance.controls import install_controls, lock_period, period_history, reopen_period


class AccountingControlsTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            CREATE TABLE accounts(id INTEGER PRIMARY KEY, opening_balance INTEGER NOT NULL DEFAULT 0,
                opening_date TEXT, account_type TEXT NOT NULL);
            CREATE TABLE categories(id INTEGER PRIMARY KEY, business_role TEXT);
            CREATE TABLE payees(id INTEGER PRIMARY KEY);
            CREATE TABLE business_settings(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE transactions(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, transaction_date TEXT NOT NULL,
                payee_id INTEGER NOT NULL, amount INTEGER NOT NULL, category_id INTEGER NOT NULL, memo TEXT DEFAULT '',
                transfer_group TEXT, transaction_state TEXT DEFAULT 'posted');
            CREATE TABLE transaction_splits(transaction_id INTEGER, position INTEGER, category_id INTEGER, amount INTEGER, equity_account_id INTEGER,
                PRIMARY KEY(transaction_id,position));
            CREATE TABLE asset_transactions(transaction_id INTEGER PRIMARY KEY, activity TEXT);
            CREATE TABLE equity_accounts(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE equity_sources(transaction_id INTEGER PRIMARY KEY, equity_account_id INTEGER);
            CREATE TABLE equity_transfers(id INTEGER PRIMARY KEY, transaction_date TEXT, source_id INTEGER, destination_id INTEGER, amount INTEGER, memo TEXT);
        """)
        install_controls(self.connection)
        self.connection.execute("INSERT INTO business_settings VALUES(1,'Test business')")
        self.connection.execute("INSERT INTO accounts VALUES(1,0,'2024-01-01','checking')")
        self.connection.execute("INSERT INTO categories VALUES(1,'expense')")
        self.connection.execute("INSERT INTO categories VALUES(2,'other_expense')")
        self.connection.execute("INSERT INTO payees VALUES(1)")
        self.connection.execute("INSERT INTO transactions(id,account_id,transaction_date,payee_id,amount,category_id) VALUES(1,1,'2024-02-15',1,-100,1)")

    def tearDown(self):
        self.connection.close()

    def test_lock_reopen_and_durable_history(self):
        period_id = lock_period(self.connection, "2024-02-01", "2024-02-29", "Month closed")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE transactions SET amount=-200 WHERE id=1")
        reopen_period(self.connection, period_id, "Correcting an entry")
        self.connection.execute("UPDATE transactions SET amount=-200 WHERE id=1")
        actions = [row["action"] for row in period_history(self.connection)]
        self.assertEqual(actions[:3], ["UPDATE", "REOPEN", "LOCK"])

    def test_metadata_changes_allowed_but_accounting_effects_blocked(self):
        self.connection.execute("INSERT INTO transaction_splits VALUES(1,0,2,-100,NULL)")
        lock_period(self.connection, "2024-02-01", "2024-02-29", "Month closed")
        self.connection.execute("UPDATE transactions SET memo='reviewed' WHERE id=1")
        for category_id in (1, 2):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
                self.connection.execute("UPDATE categories SET business_role='income' WHERE id=?", (category_id,))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE transaction_splits SET amount=-90 WHERE transaction_id=1")

    def test_transaction_cannot_move_into_or_out_of_locked_dates(self):
        lock_period(self.connection, "2024-02-01", "2024-02-29", "Month closed")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE transactions SET transaction_date='2024-03-01' WHERE id=1")
        self.connection.execute("INSERT INTO transactions(id,account_id,transaction_date,payee_id,amount,category_id) VALUES(2,1,'2024-03-01',1,-50,1)")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE transactions SET transaction_date='2024-02-28' WHERE id=2")

    def test_locked_period_protects_carry_forward_from_earlier_entries(self):
        self.connection.execute("UPDATE transactions SET transaction_date='2024-01-15' WHERE id=1")
        lock_period(self.connection, "2024-02-01", "2024-02-29", "Month closed")

        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE transactions SET amount=-200 WHERE id=1")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE categories SET business_role='income' WHERE id=1")

        self.connection.execute("INSERT INTO transactions(id,account_id,transaction_date,payee_id,amount,category_id) VALUES(2,1,'2024-03-01',1,-50,1)")
        self.connection.execute("UPDATE transactions SET amount=-60 WHERE id=2")

    def test_change_audit_is_skipped_before_business_setup(self):
        self.connection.execute("DELETE FROM business_settings")
        self.connection.execute("DELETE FROM accounting_change_history")
        self.connection.execute("UPDATE transactions SET amount=-120 WHERE id=1")
        self.assertEqual(period_history(self.connection), [])

    def test_unlocked_opening_edits_and_overlapping_periods(self):
        self.connection.execute("UPDATE accounts SET opening_balance=500 WHERE id=1")
        lock_period(self.connection, "2024-02-01", "2024-02-29", "Month closed")
        with self.assertRaisesRegex(ValueError, "overlaps"):
            lock_period(self.connection, "2024-02-20", "2024-03-31", "Overlap")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "accounting period is locked"):
            self.connection.execute("UPDATE accounts SET opening_balance=800 WHERE id=1")


if __name__ == "__main__":
    unittest.main()
