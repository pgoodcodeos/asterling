from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from asterling_finance import database as database_module
from asterling_finance.database import CURRENT_SCHEMA_VERSION, Database, DatabaseVersionError
from asterling_finance.models import cents_to_dollars
from asterling_finance.service import FinanceService
from tests.unittest_support import make_load_tests, parametrize, raises


def _drop_split_equity(connection):
    # Remove dependent triggers before simulating a damaged equity column.
    for event in "iud":
        connection.execute(f"DROP TRIGGER splits_{event}_audit")
    connection.execute("ALTER TABLE transaction_splits DROP COLUMN equity_account_id")


def _create_version_one(connection):
    schema = Path(database_module.__file__).parent
    for filename in ("schema.sql", "ledger_totals.sql"):
        connection.executescript((schema / filename).read_text("utf-8"))

    # Version one populated these rows even in personal books.
    connection.execute("""INSERT INTO categories(id, name, business_role) VALUES
        (2, 'Owner Contributions', 'owner_equity'), (3, 'Owner Draws', 'owner_equity')""")


def test_new_database_records_the_current_schema_version(tmp_path):
    with closing(Database(tmp_path / "new.db")) as database:
        assert database.schema_version == CURRENT_SCHEMA_VERSION == 5

    assert not list(tmp_path.glob("*.before-upgrade-*.bak"))


def test_upgrade_from_schema_four_preserves_asset_history(tmp_path):
    path = tmp_path / "version-four.db"
    with closing(Database(path)) as database:
        finance = FinanceService(database)
        equipment = finance.add_account("Equipment", "Tangible Asset")
        asset = finance.property.acquire("Camera", date(2025, 3, 1), "contribution", 35000, account_id=equipment)
        original = finance.property.snapshot(asset)
        with database.connection.atomic():
            database.connection.execute("DROP TABLE prepaid_expense_allocations")
            database.connection.execute("PRAGMA user_version = 4")

    with closing(Database(path, initialize=False)) as database:
        assert database.schema_version == CURRENT_SCHEMA_VERSION
        assert FinanceService(database).property.snapshot(asset) == original
        assert database.connection.execute("SELECT COUNT(*) FROM prepaid_expense_allocations").fetchone()[0] == 0

    backup, = tmp_path.glob("*.before-upgrade-*.bak*")
    with closing(sqlite3.connect(backup)) as original_book:
        assert original_book.execute("PRAGMA user_version").fetchone()[0] == 4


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
    bank, other = 1, 2
    group = "original-transfer"
    with closing(sqlite3.connect(legacy_path)) as legacy, legacy:
        _create_version_one(legacy)
        legacy.executemany("INSERT INTO accounts(id, name, account_type, opening_balance) VALUES (?, ?, ?, ?)", [
            (bank, "Bank", "Checking", 10_000), (other, "Equipment formerly tracked as Other", "Other", 2_000),
        ])
        legacy.executemany("INSERT INTO payees(id, name) VALUES (?, ?)",
            [(1, "Equipment formerly tracked as Other"), (2, "Bank")])
        legacy.executemany("""INSERT INTO transactions
            (id, account_id, transaction_date, payee_id, amount, category_id, transfer_group)
            VALUES (?, ?, ?, ?, ?, 1, ?)""", [(1, bank, str(day), 1, -500, group), (2, other, str(day), 2, 500, group)])

    Database.validate_existing(legacy_path)
    with closing(sqlite3.connect(legacy_path)) as source:
        assert source.execute("PRAGMA user_version").fetchone()[0] == 1

    with closing(Database(tmp_path / "active.db")) as active:
        active.restore_from(legacy_path)
        restored = FinanceService(active)
        assert active.schema_version == CURRENT_SCHEMA_VERSION
        assert restored.get_account(other).account_type == "Other"
        entry, = restored.transactions(other)
        assert (entry.id, entry.amount, entry.transfer_group) == (2, 500, group)
        assert restored.transfer_entry_id(group, bank) == 1
        assert not active.connection.execute("PRAGMA foreign_key_check").fetchall()

    with patch.object(Database, "_back_up_legacy_schema", side_effect=OSError("No space left for backup")):
        with raises(OSError, match="No space left for backup"):
            Database(legacy_path, initialize=False)

    with closing(sqlite3.connect(legacy_path)) as source:
        assert source.execute("PRAGMA user_version").fetchone()[0] == 1

    with closing(Database(legacy_path, initialize=False)) as migrated:
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        finance = FinanceService(migrated)
        assert finance.transactions(other) == [entry]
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


def test_legacy_personal_books_hide_only_unused_owner_defaults(tmp_path):
    path = tmp_path / "personal.db"
    with closing(sqlite3.connect(path)) as old, old:
        _create_version_one(old)

    with closing(Database(path)) as database:
        finance = FinanceService(database)
        assert finance.list_categories() == ["Transfer"]
        assert [item.name for item in finance.classification_summaries()] == ["Transfer"]
        assert database.connection.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 3

        bank = finance.add_account("Bank", "Checking")
        finance.add_transaction(bank, date(2026, 1, 1), "Deposit", 500, "Owner Contributions")
        assert finance.list_categories(include_system=False) == ["Owner Contributions"]
        finance.budgets.set_limit("2026-01", "Owner Draws", 1000)
        assert "Owner Draws" in finance.list_categories()
        finance.budgets.remove_limit("2026-01", "Owner Draws")
        assert "Owner Draws" not in finance.list_categories()
        finance.add_rule("Withdrawal", category="Owner Draws")

    with closing(Database(path)) as reopened:
        finance = FinanceService(reopened)
        assert finance.list_categories(include_system=False) == ["Owner Contributions", "Owner Draws"]
        assert [item.name for item in finance.classification_summaries()] == finance.list_categories()


def test_explicit_personal_category_can_reuse_a_hidden_default(tmp_path):
    path = tmp_path / "personal.db"
    with closing(sqlite3.connect(path)) as old, old:
        _create_version_one(old)

    with closing(Database(path)) as database:
        finance = FinanceService(database)
        finance.add_category("Owner Draws")
        assert finance.list_categories(include_system=False) == ["Owner Draws"]
        finance.business.configure("Studio")
        roles = {name: role for _, name, role in finance.business.category_roles()}
        assert roles["Owner Draws"] is None
        assert roles["Owner Contributions"] == "owner_equity"


def test_version_one_business_books_keep_existing_owner_capital(tmp_path):
    path = tmp_path / "business.db"
    when = date(2026, 1, 3)
    with closing(sqlite3.connect(path)) as old, old:
        _create_version_one(old)
        old.execute("INSERT INTO business_settings(id, name) VALUES (1, 'Studio')")
        old.execute("INSERT INTO accounts(id, name, account_type) VALUES (1, 'Bank', 'Checking')")
        old.execute("INSERT INTO payees(id, name) VALUES (1, 'Owner')")
        old.execute("""INSERT INTO transactions(account_id, transaction_date, payee_id, amount, category_id)
            VALUES (1, ?, 1, 12300, 2)""", (str(when),))

    with closing(Database(tmp_path / "current.db")) as active:
        active.restore_from(path)
        assert active.schema_version == CURRENT_SCHEMA_VERSION
        business = FinanceService(active).business
        assert [row["name"] for row in business.equity_accounts()] == ["Owner Capital"]
        entry, = business.journal.entries(when, when)
        assert [(posting.account.name, posting.amount) for posting in entry.postings] == [
            ("Bank", 12_300), ("Owner Capital", -12_300),
        ]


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


def test_current_schema_rejects_an_incomplete_prepaid_schedule(tmp_path):
    path = tmp_path / "broken-prepaid.db"
    with closing(Database(path)) as broken, broken.connection:
        broken.connection.execute("ALTER TABLE prepaid_expense_allocations DROP COLUMN amount")

    with raises(sqlite3.DatabaseError, match="missing prepaid expense records"):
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


def test_backup_stops_when_destination_is_locked(tmp_path, monkeypatch):
    target = tmp_path / "locked.db"
    connect = sqlite3.connect
    with closing(Database(tmp_path / "books.db")) as database, closing(connect(target)) as writer:
        writer.execute("CREATE TABLE existing(value)")
        writer.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(sqlite3, "connect", lambda path: connect(path, timeout=0))
        with raises(sqlite3.OperationalError, match="Database locked"):
            database.backup_to(target)

        writer.rollback()
        assert writer.execute("SELECT * FROM existing").fetchall() == []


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
    with closing(sqlite3.connect(source)) as connection, connection:
        _create_version_one(connection)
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


def test_backup_cannot_wait_on_its_own_write_transaction(tmp_path):
    with closing(Database(tmp_path / "books.db")) as db, db.connection.atomic():
        FinanceService(db).add_account("Bank", "Checking")
        with raises(ValueError, match="current database transaction"):
            db.backup_to(tmp_path / "copy.db")
        assert not (tmp_path / "copy.db").exists()


load_tests = make_load_tests(globals())
