from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from datetime import date
from unittest.mock import patch

from asterling_finance.database import CURRENT_SCHEMA_VERSION, Database, DatabaseVersionError
from asterling_finance.models import TransactionSplit, cents_to_dollars
from asterling_finance.service import FinanceService
from tests.unittest_support import make_load_tests, parametrize, raises


def _drop_split_equity(connection):
    # Simulate the old schema without the v6 triggers that reference this column.
    for event in "iud":
        connection.execute(f"DROP TRIGGER splits_{event}_audit")
    connection.execute("ALTER TABLE transaction_splits DROP COLUMN equity_account_id")


def test_new_database_records_the_current_schema_version(tmp_path):
    with closing(Database(tmp_path / "new.db")) as database:
        assert database.schema_version == CURRENT_SCHEMA_VERSION == 10

    assert not list(tmp_path.glob("*.before-upgrade-*.bak"))


@parametrize("version", [0, CURRENT_SCHEMA_VERSION + 1, CURRENT_SCHEMA_VERSION + 2])
def test_other_schema_versions_are_rejected_without_upgrading(tmp_path, version):
    source = tmp_path / "unsupported.db"
    with closing(Database(source)) as database:
        database.connection.execute(f"PRAGMA user_version = {version}")

    with raises(DatabaseVersionError, match=f"schema version {version}"):
        Database(source)

    with closing(Database(tmp_path / "active.db")) as active:
        FinanceService(active).add_account("Keep me", "Checking")
        with raises(DatabaseVersionError, match=f"schema version {version}"):
            active.restore_from(source)

        assert [account.name for account in FinanceService(active).list_accounts()] == ["Keep me"]

    with closing(sqlite3.connect(source)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == version


def test_version_one_books_can_be_opened_and_restored_without_reclassifying_other_accounts(tmp_path):
    day = date(2026, 1, 3)
    legacy_path = tmp_path / "legacy.db"
    with closing(Database(legacy_path)) as legacy:
        finance = FinanceService(legacy)
        bank = finance.add_account("Bank", "Checking", 10_000)
        other = finance.add_account("Equipment formerly tracked as Other", "Other", 2_000)
        group = finance.create_transfer(bank, other, day, 500)
        original_rows = finance.transactions(other)
        with legacy.connection:
            _drop_split_equity(legacy.connection)
            for table in ("equity_transfers", "equity_sources", "equity_accounts"):
                legacy.connection.execute(f"DROP TABLE {table}")

            legacy.connection.execute("DROP TABLE asset_transactions")
            legacy.connection.execute("PRAGMA user_version = 1")

    Database.validate_existing(legacy_path)
    with closing(sqlite3.connect(legacy_path)) as source:
        assert source.execute("PRAGMA user_version").fetchone()[0] == 1

    with closing(Database(tmp_path / "active.db")) as active:
        active.restore_from(legacy_path)
        restored = FinanceService(active)
        assert active.schema_version == CURRENT_SCHEMA_VERSION
        assert restored.get_account(other).account_type == "Other"
        assert restored.transactions(other) == original_rows
        assert restored.transfer_entry_id(group, bank) != original_rows[0].id
        assert not active.connection.execute("PRAGMA foreign_key_check").fetchall()

    with patch.object(Database, "_back_up_legacy_schema", side_effect=OSError("No space left for backup")):
        with raises(OSError, match="No space left for backup"):
            Database(legacy_path, initialize=False)

    with closing(sqlite3.connect(legacy_path)) as source:
        assert source.execute("PRAGMA user_version").fetchone()[0] == 1

    with closing(Database(legacy_path, initialize=False)) as migrated:
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        finance = FinanceService(migrated)
        assert finance.transactions(other) == original_rows
        assert finance.get_account(other).account_type == "Other"
        equipment = finance.add_account("Laptop", "Tangible Asset")
        finance.assets.record(equipment, day, "contribution", 5_000)
        assert finance.get_account(equipment).balance == 5_000

    backup, = tmp_path.glob("legacy.db.before-upgrade-*.bak")
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone()[0] == 1
        assert original.execute("SELECT name FROM accounts ORDER BY id").fetchall() == [
            ("Bank",), ("Equipment formerly tracked as Other",),
        ]

    with closing(Database(legacy_path, initialize=False)):
        assert list(tmp_path.glob("legacy.db.before-upgrade-*.bak")) == [backup]


def test_version_four_asset_types_upgrade_without_merging_accounts_or_losing_history(tmp_path):
    path = tmp_path / "old-assets.db"
    pairs = (
        ("Shop equipment", "Equipment", "Tangible Asset"), ("Delivery van", "Vehicle", "Tangible Asset"),
        ("Warehouse", "Real Estate", "Tangible Asset"), ("Fixtures", "Other Tangible Asset", "Tangible Asset"),
        ("Website", "Domain Name", "Intangible Asset"), ("License", "Other Intangible Asset", "Intangible Asset"),
    )
    day = date(2026, 2, 1)
    with closing(Database(path)) as current:
        finance = FinanceService(current)
        finance.business.configure("Studio")
        bank = finance.add_account("Bank", "Checking", 100_000)
        assets = [finance.add_account(name, old, 5_000) for name, old, _ in pairs]
        assert [finance.get_account(account).account_type for account in assets] == [kind for _, _, kind in pairs]
        purchase = finance.assets.record(assets[1], day, "purchase", 12_000, settlement_account_id=bank)
        charge = finance.assets.record(assets[4], day, "amortization", 1_000)
        finance.set_account_archived(assets[3], True)
        balances = {account: finance.get_account(account).balance for account in assets}
        transactions = [finance.get_transaction(identity) for identity in (purchase, charge)]
        details = [finance.assets.details(identity) for identity in (purchase, charge)]
        with current.connection:
            current.connection.executemany("UPDATE accounts SET account_type = ? WHERE id = ?",
                [(old, account) for account, (_, old, _) in zip(assets, pairs)])
            current.connection.execute("PRAGMA user_version = 4")

    def check_upgraded(database):
        assert database.schema_version == CURRENT_SCHEMA_VERSION
        finance = FinanceService(database)
        for account, (name, _, kind) in zip(assets, pairs):
            restored = finance.get_account(account)
            assert (restored.name, restored.account_type, restored.balance) == (name, kind, balances[account])

        assert finance.get_account(assets[3]).is_archived
        assert [finance.get_transaction(identity) for identity in (purchase, charge)] == transactions
        assert [finance.assets.details(identity) for identity in (purchase, charge)] == details
        assert not database.connection.execute("PRAGMA foreign_key_check").fetchall()

    with closing(Database(path, initialize=False)) as database:
        check_upgraded(database)

    backup, = tmp_path.glob("old-assets.db.before-upgrade-*.bak")
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone()[0] == 4
        assert original.execute("SELECT account_type FROM accounts WHERE id > ? ORDER BY id", (bank,)).fetchall() == [
            (old,) for _, old, _ in pairs
        ]

    with closing(Database(tmp_path / "restored-assets.db")) as database:
        database.restore_from(backup)
        check_upgraded(database)


def test_version_two_business_books_keep_existing_owner_capital(tmp_path):
    path = tmp_path / "v2-business.db"
    when = date(2026, 1, 3)
    with closing(Database(path)) as old:
        finance = FinanceService(old)
        finance.business.configure("Studio")
        bank = finance.add_account("Bank", "Checking")
        finance.add_transaction(bank, when, "Owner", 12_300, "Owner Contributions")
        with old.connection:
            _drop_split_equity(old.connection)
            for table in ("equity_transfers", "equity_sources", "equity_accounts"):
                old.connection.execute(f"DROP TABLE {table}")

            old.connection.execute("PRAGMA user_version = 2")

    Database.validate_existing(path)
    with closing(Database(tmp_path / "current.db")) as active:
        active.restore_from(path)
        assert active.schema_version == CURRENT_SCHEMA_VERSION
        business = FinanceService(active).business
        assert [row["name"] for row in business.equity_accounts()] == ["Owner Capital"]
        entry, = business.journal.entries(when, when)
        assert [(posting.account.name, posting.amount) for posting in entry.postings] == [
            ("Bank", 12_300), ("Owner Capital", -12_300),
        ]


def test_version_three_equity_defaults_are_preserved_for_existing_splits(tmp_path):
    path = tmp_path / "v3-business.db"
    when = date(2026, 1, 3)
    with closing(Database(path)) as old:
        finance = FinanceService(old)
        finance.business.configure("Studio")
        bank = finance.add_account("Bank", "Checking")
        partner = finance.business.save_equity_account("Partner Capital")
        deposit = finance.business.record_cash_equity(bank, partner, when, 2_000, "")
        finance.set_transaction_splits(deposit, (
            TransactionSplit("App Sales", 500), TransactionSplit("Owner Contributions", 1_500),
        ))
        with old.connection:
            _drop_split_equity(old.connection)
            old.connection.execute("PRAGMA user_version = 3")

    with closing(Database(path, initialize=False)) as migrated:
        finance = FinanceService(migrated)
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        entry, = finance.business.journal.entries(when, when)
        assert [(posting.account.name, posting.amount) for posting in entry.postings] == [
            ("Bank", 2_000), ("App Sales", -500), ("Partner Capital", -1_500),
        ]
        assert all(line.equity_account_id is None for line in finance.transaction_splits(deposit))


def test_current_schema_rejects_an_incomplete_equity_schema(tmp_path):
    path = tmp_path / "broken-equity.db"
    with closing(Database(path)) as broken, broken.connection:
        FinanceService(broken).business.configure("Studio")
        # Simulate damage to the table after removing the dependent audit triggers.
        for event in "iud":
            broken.connection.execute(f"DROP TRIGGER equity_transfers_{event}_audit")
        broken.connection.execute("ALTER TABLE equity_transfers DROP COLUMN memo")

    with raises(sqlite3.DatabaseError, match="missing its owner equity account details"):
        Database.validate_existing(path)


def test_current_schema_requires_a_foreign_key_for_split_equity(tmp_path):
    path = tmp_path / "unconstrained-split-equity.db"
    with closing(Database(path)) as broken, broken.connection:
        _drop_split_equity(broken.connection)
        broken.connection.execute("ALTER TABLE transaction_splits ADD COLUMN equity_account_id INTEGER")

    with raises(sqlite3.DatabaseError, match="missing its split equity accounts"):
        Database.validate_existing(path)


def test_current_schema_rejects_missing_split_links_on_open_and_restore(tmp_path):
    source = tmp_path / "damaged.db"
    with closing(Database(source)) as broken, broken.connection:
        FinanceService(broken).add_account("Existing account", "Checking")
        broken.connection.execute("DROP TRIGGER split_transfer_links_delete")

    with raises(sqlite3.DatabaseError, match="split transfer links"):
        Database(source)

    with closing(Database(tmp_path / "active.db")) as active:
        FinanceService(active).add_account("Keep me", "Checking")
        with raises(sqlite3.DatabaseError, match="split transfer links"):
            active.restore_from(source)

        assert [account.name for account in FinanceService(active).list_accounts()] == ["Keep me"]


def test_unversioned_existing_database_is_rejected(tmp_path):
    path = tmp_path / "prehistory.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE old_schema(value TEXT)")

    with raises(DatabaseVersionError, match="schema version 0"):
        Database(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'accounts'").fetchone() is None


def test_database_from_a_newer_application_is_rejected_without_changes(tmp_path):
    path = tmp_path / "future.db"
    future_version = CURRENT_SCHEMA_VERSION + 1
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE future_marker(value TEXT)")
        connection.execute(f"PRAGMA user_version = {future_version}")

    with raises(DatabaseVersionError, match=f"schema version {future_version}"):
        Database(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == future_version
        accounts = connection.execute("SELECT name FROM sqlite_master WHERE name = 'accounts'").fetchone()
        assert accounts is None


def test_financial_files_and_automatic_backups_are_private(tmp_path):
    database = Database(tmp_path / "finance.db")
    try:
        backup = database.create_automatic_backup()
        if os.name != "nt":
            assert stat.S_IMODE(database.path.stat().st_mode) == 0o600
            assert stat.S_IMODE(backup.stat().st_mode) == 0o600
            assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
    finally:
        database.close()


def test_automatic_backups_rotate(tmp_path):
    database = Database(tmp_path / "finance.db")
    try:
        first = database.create_automatic_backup(keep=2)
        assert first.exists()
        for day in ("2026-01-01", "2026-01-02"):
            old = first.parent / f"finance.db-{day}.db"
            old.touch()

        current = database.create_automatic_backup(keep=2)
        backups = list(first.parent.glob("finance.db-????-??-??.db"))
        assert current.exists()
        assert len(backups) == 2
    finally:
        database.close()


def test_automatic_backups_keep_same_stem_databases_and_literal_filenames_separate(tmp_path):
    first = Database(tmp_path / "books[1].db")
    second = Database(tmp_path / "books[1].sqlite")
    try:
        FinanceService(first).add_account("First", "Checking")
        FinanceService(second).add_account("Second", "Checking")
        first_backup = first.create_automatic_backup()
        second_backup = second.create_automatic_backup()
        expired = first_backup.parent / "books[1].db-2000-01-01.db"
        unrelated = first_backup.parent / "books1.db-2000-01-01.db"
        expired.touch()
        unrelated.touch()
        first.create_automatic_backup(keep=1)

        assert first_backup != second_backup
        assert not expired.exists()
        assert unrelated.exists()
        for backup, name in ((first_backup, "First"), (second_backup, "Second")):
            with closing(sqlite3.connect(backup)) as connection:
                assert connection.execute("SELECT name FROM accounts").fetchone()[0] == name
    finally:
        second.close()
        first.close()


def test_backup_rejects_active_database_aliases_and_sidecars(tmp_path):
    database = Database(tmp_path / "books.db")
    try:
        alias = tmp_path / "alias.db"
        os.link(database.path, alias)
        for target in (alias, tmp_path / "books.db-wal", tmp_path / "books.db-shm", tmp_path / "books.db-journal"):
            with raises(ValueError, match="different filename"):
                database.backup_to(target)

        with raises(ValueError, match="other than the active database"):
            database.restore_from(alias)
    finally:
        database.close()


def test_database_diagnostics_back_up_and_repair_safe_consistency_issues(tmp_path):
    database = Database(tmp_path / "repair.db")
    try:
        with database.connection:
            account_id = database.connection.execute(
                """INSERT INTO accounts(name, account_type)
                   VALUES ('Needs Repair', '')"""
            ).lastrowid
            payee_id = database.connection.execute("INSERT INTO payees(name) VALUES ('Transfer Payee')").lastrowid
            category_id = database.connection.execute("INSERT INTO categories(name) VALUES ('Other')").lastrowid
            transaction_id = database.connection.execute(
                """INSERT INTO transactions
                   (account_id, transaction_date, payee_id, amount, category_id,
                    transfer_group, clearance)
                   VALUES (?, '2026-07-25', ?, -100, ?, 'broken-link', 'reconciled')""",
                (account_id, payee_id, category_id),
            ).lastrowid

        report = database.diagnose_and_repair()

        assert report.backup_path is not None
        assert report.backup_path.exists()
        assert report.invalid_transfer_entries_unlinked == 1
        assert report.reconciliation_statuses_fixed == 1
        assert report.account_types_fixed == 1
        assert not report.needs_manual_attention
        repaired = database.connection.execute(
            """SELECT a.account_type, t.transfer_group, t.clearance
               FROM accounts a JOIN transactions t ON t.account_id = a.id
               WHERE t.id = ?""",
            (transaction_id,),
        ).fetchone()
        assert tuple(repaired) == ("Other", None, "cleared")
    finally:
        database.close()


def test_restore_replaces_data_and_preserves_a_safety_backup(tmp_path):
    active_path = tmp_path / "active.db"
    active = Database(active_path)
    active.connection.execute("INSERT INTO accounts(name, account_type) VALUES ('Active Account', 'Checking')")
    active.connection.commit()

    source_path = tmp_path / "saved-backup.db"
    source = Database(source_path)
    source.connection.execute("INSERT INTO accounts(name, account_type) VALUES ('Restored Account', 'Savings')")
    source.connection.commit()
    source.close()

    safety_backup = active.restore_from(source_path)
    try:
        names = active.connection.execute("SELECT name FROM accounts").fetchall()
        assert [row[0] for row in names] == ["Restored Account"]
        assert safety_backup.exists()
        assert safety_backup.name.startswith("active.db.before-restore-")
    finally:
        active.close()

    safety = Database(safety_backup)
    try:
        names = safety.connection.execute("SELECT name FROM accounts").fetchall()
        assert [row[0] for row in names] == ["Active Account"]
    finally:
        safety.close()


def test_restore_rejects_an_invalid_file_without_changing_active_data(tmp_path):
    active = Database(tmp_path / "active.db")
    active.connection.execute("INSERT INTO accounts(name, account_type) VALUES ('Still Here', 'Checking')")
    active.connection.commit()
    invalid = tmp_path / "not-a-database.db"
    invalid.write_text("not a SQLite database", encoding="utf-8")

    try:
        with raises(sqlite3.DatabaseError):
            active.restore_from(invalid)

        names = active.connection.execute("SELECT name FROM accounts").fetchall()
        assert [row[0] for row in names] == ["Still Here"]
        assert list(tmp_path.glob("active.db.before-restore-*.bak")) == []
    finally:
        active.close()


def test_restore_rejects_broken_foreign_keys_before_replacing_active_books(tmp_path):
    active = Database(tmp_path / "active.db")
    try:
        FinanceService(active).add_account("Keep", "Checking")
        source = active.backup_to(tmp_path / "backup.db")
        with closing(sqlite3.connect(source)) as connection, connection:
            connection.execute(
                """INSERT INTO reconciliations(account_id, statement_date, opening_balance, ending_balance)
                   VALUES (99, '2026-11-30', 0, 0)"""
            )

        with raises(sqlite3.DatabaseError, match="broken references"):
            active.restore_from(source)

        assert FinanceService(active).list_accounts()[0].name == "Keep"
        assert not list(tmp_path.glob("*.bak"))
    finally:
        active.close()


@parametrize("object_type,name", [("TABLE", "ledger_monthly_totals"), ("TRIGGER", "ledger_totals_insert")])
def test_restore_rejects_missing_balance_objects_without_modifying_books(tmp_path, object_type, name):
    with closing(Database(tmp_path / "active.db")) as active:
        FinanceService(active).add_account("Keep", "Checking", 12_345)
        source = active.backup_to(tmp_path / "incomplete.db")
        with closing(sqlite3.connect(source)) as connection, connection:
            connection.execute(f"DROP {object_type} {name}")

        with raises(sqlite3.DatabaseError, match="ledger totals or balance triggers"):
            active.restore_from(source)

        (account,) = FinanceService(active).list_accounts()
        assert (account.name, account.balance) == ("Keep", 12_345)
        assert not list(tmp_path.glob("*.bak"))


def test_missing_baseline_tables_are_rejected_without_creating_them(tmp_path):
    path = tmp_path / "incomplete.db"
    with closing(Database(path)) as database, database.connection:
        database.connection.execute("DROP TABLE import_opening_balances")

    with raises(sqlite3.DatabaseError, match="complete ASterling Finance database"):
        Database(path)

    with closing(sqlite3.connect(path)) as connection:
        assert (
            connection.execute("SELECT name FROM sqlite_master WHERE name = 'import_opening_balances'").fetchone()
            is None
        )


def test_restore_rejects_a_backup_from_a_newer_application(tmp_path):
    active = Database(tmp_path / "active.db")
    future_path = tmp_path / "future.db"
    future = Database(future_path)
    future.close()
    with closing(sqlite3.connect(future_path)) as connection, connection:
        connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 1}")

    try:
        with raises(DatabaseVersionError, match="schema version"):
            active.restore_from(future_path)

        assert active.schema_version == CURRENT_SCHEMA_VERSION
        assert list(tmp_path.glob("active.db.before-restore-*.bak")) == []
    finally:
        active.close()


def test_restored_baseline_books_keep_monthly_balances_current(tmp_path):
    source = tmp_path / "baseline.db"
    with closing(Database(source)) as original, original.connection as connection:
        connection.execute(
            "INSERT INTO accounts(id, name, account_type, opening_balance) VALUES (1, 'Bank', 'Cash', 100)"
        )
        connection.execute("INSERT INTO payees(id, name) VALUES (1, 'Vendor')")
        connection.executemany(
            """INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id, transaction_state)
               VALUES (1, ?, 1, ?, 2, ?)""",
            [("2026-01-01", 1_000, "posted"), ("2026-02-02", -300, "pending"), ("2026-02-03", -500, "voided")],
        )

    with closing(Database(tmp_path / "active.db")) as database:
        database.restore_from(source)
        service = FinanceService(database)
        assert service.get_account(1).balance == 800
        assert service.balance_on(1, date(2026, 2, 28), posted_only=True) == 1_100
        assert [(entry.running_balance, entry.state) for entry in service.transactions(1)] == [(1_100, "posted"),
            (800, "pending"), (800, "voided")]
        service.update_transaction_flags([2], state="posted")
        service.update_transaction(1, date(2026, 2, 10), "Vendor", 1_500, "Owner Contributions")
        assert service.balance_on(1, date(2026, 1, 31)) == 100
        assert service.balance_on(1, date(2026, 2, 28), posted_only=True) == 1_300
        assert [(item.date, item.running_balance) for _,
            item in service.search_transactions(account_ids=[1], start=date(2026, 2, 3), end=date(2026, 2, 28))
        ] == [(date(2026, 2, 3), -200), (date(2026, 2, 10), 1_300)]
        service.delete_transaction(2)
        assert service.get_account(1).balance == 1_600
        service.delete_account(1)
        assert not database.connection.execute("SELECT * FROM ledger_monthly_totals").fetchall()


def test_balances_keep_exact_cents_beyond_sqlite_integer_range(tmp_path):
    path = tmp_path / "exact.db"
    maximum = 2**63 - 1
    january, february = date(2026, 1, 1), date(2026, 2, 1)
    with closing(Database(path)) as database:
        service = FinanceService(database)
        account = service.add_account("Bank", "Checking", maximum)
        service.add_transaction(account, january, "Customer", maximum, "Income")
        service.add_transaction(account, january, "Customer", maximum, "Income")
        payment = service.add_transaction(account, february, "Vendor", -101, "Expenses")
        service.update_transaction_flags([payment], state="pending")
        expected = 3 * maximum - 101
        assert service.get_account(account).balance == expected
        assert service.balance_on(account, february, posted_only=True) == 3 * maximum
        assert service.get_transaction(payment).running_balance == expected
        page, has_more = service.transaction_page(account, 1)
        assert has_more and page[0].running_balance == expected
        assert service.search_transactions(start=february)[0][1].running_balance == expected

        database.diagnose_and_repair()
        assert service.list_accounts()[0].balance == expected
        service.update_transaction_flags([payment], state="voided")
        assert service.get_account(account).balance == 3 * maximum
        service.business.configure("Studio")
        assert service.business.month_end_review(january, february).rows[0][4] == cents_to_dollars(3 * maximum)


def test_v6_upgrade_replaces_older_lock_guards_and_preserves_records(tmp_path):
    from asterling_finance.controls import lock_period

    path = tmp_path / "version-six.db"
    with closing(Database(path)) as old:
        service = FinanceService(old)
        service.business.configure("Studio")
        account = service.add_account("Bank", "Checking")
        service.add_transaction(account, date(2026, 1, 1), "Client", 4200, "App Sales")
        connection = old.connection
        with connection.atomic():
            lock_period(connection, "2026-02-01", "2026-02-28", "Done")
            connection.execute("DROP TRIGGER transactions_bu_guard")
            connection.execute("""CREATE TRIGGER transactions_bu_guard BEFORE UPDATE ON transactions
                WHEN OLD.transaction_date BETWEEN '2026-02-01' AND '2026-02-28'
                BEGIN SELECT RAISE(ABORT, 'old guard'); END""")
            connection.execute("PRAGMA user_version=6")

    with closing(Database(path)) as current:
        assert current.schema_version == CURRENT_SCHEMA_VERSION
        with raises(sqlite3.IntegrityError, match="accounting period is locked"), current.connection.atomic():
            current.connection.execute("UPDATE transactions SET amount=100")
        assert FinanceService(current).get_account(account).balance == 4200
        assert not current.connection.execute("PRAGMA foreign_key_check").fetchall()
    backup, = tmp_path.glob("version-six.db.before-upgrade-*.bak")
    with closing(sqlite3.connect(backup)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert connection.execute("SELECT amount FROM transactions").fetchone()[0] == 4200


def test_v7_settlements_migrate_inside_locked_period_without_reposting(tmp_path):
    from asterling_finance.controls import lock_period

    path = tmp_path / "v7.db"
    day = date(2025, 7, 1)
    with closing(Database(path)) as old:
        f = FinanceService(old)
        f.business.configure("Studio")
        ar = f.add_account("Clients", "Accounts Receivable")
        bank = f.add_account("Checking", "Checking")
        doc = f.documents.create("invoice", "1", "Client", day, day, 10000, ar, "Service Revenue")
        payment = f.documents.payment(doc, day, 6500, bank)
        f.documents.credit(doc, day, 500)
        with old.connection.atomic():
            db = old.connection
            lock_period(db, day, day, "Reviewed")
            # Recreate the old payment columns, retaining the original immutability triggers.
            guards = list(db.execute("""SELECT sql FROM sqlite_master WHERE type='trigger'
                AND tbl_name='document_payments' AND name LIKE 'protect_document_payment_%'"""))
            db.execute("""CREATE TEMP TABLE saved AS SELECT id,document_id,payment_date,amount,
                activity,sales_tax,transfer_group,transaction_id,memo FROM document_payments""")
            db.execute("DROP TABLE payment_funding")
            db.execute("DROP TABLE document_payments")
            db.execute("CREATE TABLE document_payments AS SELECT * FROM saved")
            for guard in guards:
                db.execute(guard[0])
            db.execute("DELETE FROM parties")
            db.execute("PRAGMA user_version = 7")

    with closing(Database(path, initialize=False)) as current:
        f = FinanceService(current)
        assert f.documents.get_party("customer", "Client")
        assert f.documents.get(doc, as_of=day).balance == f.get_account(ar).balance == 3000
        assert f.documents.history(doc, as_of=day)[1]["reason"] == "correction"
        assert f.get_account(bank).balance == 6500
        assert not current.connection.execute("PRAGMA foreign_key_check").fetchall()
        f.documents.reverse_payment(payment, date(2025, 7, 2))
        assert f.documents.get(doc, as_of=date(2025, 7, 2)).balance == 9500
        assert f.get_account(bank).balance == 0


def test_v8_payment_sources_upgrade_without_changing_closed_books(tmp_path):
    from asterling_finance.controls import lock_period

    path = tmp_path / "v8.db"
    day = date(2025, 7, 1)
    later = date(2025, 7, 2)
    with closing(Database(path)) as old:
        f = FinanceService(old)
        f.business.configure("Studio")
        ar = f.add_account("Clients", "Accounts Receivable")
        bank = f.add_account("Checking", "Checking")
        ledger = f.documents
        first = ledger.create("invoice", "1", "A", day, day, 10000, ar, "Service Revenue")
        second = ledger.create("invoice", "2", "B", day, day, 10000, ar, "App Sales")
        key = ledger.payment(first, day, 10000, bank)
        ledger.reassign(first, second, day, 6000, "Correction")
        ledger.payment(first, day, 6000, bank)
        returned = ledger.payment(second, day, 4000, bank)
        ledger.reverse_payment(returned, day)
        with old.connection.atomic():
            db = old.connection
            lock_period(db, day, day, "Reviewed")
            history = db.execute("SELECT * FROM accounting_change_history ORDER BY id").fetchall()
            db.execute("DROP TABLE payment_funding")
            db.execute("CREATE UNIQUE INDEX single_reversal ON document_payments(reverses)")
            db.execute("PRAGMA user_version = 8")

    with closing(Database(path, initialize=False)) as current:
        db = current.connection
        f = FinanceService(current)
        assert db.execute("SELECT * FROM accounting_change_history ORDER BY id").fetchall() == history
        assert f.get_account(bank).balance == 16000
        assert f.business.cash_basis_profit_and_loss(day, day).summary.net == 16000
        with raises(sqlite3.IntegrityError, match="locked"):
            with db.atomic():
                db.execute("INSERT INTO payment_funding VALUES(?,?,?,1)", (returned, key, key))
        f.documents.reverse_payment(key, later)
        assert f.documents.get(first).balance == 4000
        assert f.documents.get(second).balance == 10000
        assert f.get_account(bank).balance == 6000
        assert f.business.cash_basis_profit_and_loss(day, later).summary.net == 6000
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_v8_reversal_against_replacement_is_flagged_without_rewriting_it(tmp_path):
    path = tmp_path / "misapplied.db"
    day, later = date(2025, 7, 1), date(2025, 7, 2)
    with closing(Database(path)) as old:
        f = FinanceService(old)
        f.business.configure("Studio")
        ar = f.add_account("Clients", "Accounts Receivable")
        bank = f.add_account("Checking", "Checking")
        ledger = f.documents
        first = ledger.create("invoice", "1", "A", day, day, 10000, ar, "Service Revenue")
        second = ledger.create("invoice", "2", "B", day, day, 10000, ar, "App Sales")
        original = ledger.payment(first, day, 10000, bank)
        ledger.reassign(first, second, day, 10000, "Correction")
        replacement = ledger.payment(first, day, 10000, bank)
        ledger.reverse_payment(replacement, later)
        # Version 8 could mark the original as reversed while reopening the
        # first document, using its replacement payment to cover the reversal.
        with old.connection.atomic():
            db = old.connection
            db.execute("DROP TABLE payment_funding")
            trigger = db.execute("""SELECT sql FROM sqlite_master
                WHERE name='protect_document_payment_update'""").fetchone()[0]
            db.execute("DROP TRIGGER protect_document_payment_update")
            db.execute("UPDATE document_payments SET reverses=? WHERE reverses=?", (original, replacement))
            db.execute(trigger)
            db.execute("PRAGMA user_version=8")

    with closing(Database(path, initialize=False)) as current:
        f = FinanceService(current)
        assert f.documents.get(first).balance == 10000
        assert f.documents.get(second).balance == 0
        assert f.get_account(bank).balance == 10000
        assert f.business.cash_basis_profit_and_loss(day, later).summary.net == 10000
        assert "Review past reversal" not in {r[0] for r in f.business.month_end_review(day, day).rows}
        assert "Review past reversal" in {r[0] for r in f.business.month_end_review(day, later).rows}
        with raises(ValueError, match="Insufficient original funds"):
            f.documents.reverse_payment(replacement, later)


def test_backup_cannot_wait_on_its_own_write_transaction(tmp_path):
    with closing(Database(tmp_path / "books.db")) as db, db.connection.atomic():
        FinanceService(db).add_account("Bank", "Checking")
        with raises(ValueError, match="current database transaction"):
            db.backup_to(tmp_path / "copy.db")
        assert not (tmp_path / "copy.db").exists()


load_tests = make_load_tests(globals())
