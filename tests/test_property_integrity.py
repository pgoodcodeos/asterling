import sqlite3
from contextlib import closing
from datetime import date
from unittest.mock import patch

from asterling_finance import database as database_module
from asterling_finance.controls import lock_period
from asterling_finance.database import CURRENT_SCHEMA_VERSION, Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from tests.test_database import _create_version_one
from tests.unittest_support import make_load_tests, raises


DAY = date(2026, 1, 2)


def test_upgrade_from_version_two_preserves_unallocated_ledger(tmp_path):
    path = tmp_path / "v2.db"
    with closing(sqlite3.connect(path)) as original:
        _create_version_one(original)
    with patch.object(database_module, "CURRENT_SCHEMA_VERSION", 2):
        with patch.object(Database, "_install_property_register"):
            with closing(Database(path, initialize=False)) as prior:
                finance = FinanceService(prior)
                equipment = finance.add_account("Equipment", "Tangible Asset")
                entry = finance.assets.record(equipment, DAY, "contribution", 10_000, payee="Owner")
                transaction = finance.get_transaction(entry)
                assert prior.schema_version == 2
                assert prior.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'asset_events'"
                ).fetchone() is None

    old_backups = set(tmp_path.glob("v2.db.before-upgrade-*.bak*"))
    with closing(Database(path, initialize=False)) as migrated:
        finance = FinanceService(migrated)
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        assert finance.get_transaction(entry) == transaction
        assert finance.get_account(equipment).balance == 10_000
        assert finance.assets.details(entry).activity == "contribution"
        assert finance.property.snapshots() == ()
        assert migrated.connection.execute("PRAGMA foreign_key_check").fetchall() == []

    backup, = set(tmp_path.glob("v2.db.before-upgrade-*.bak*")) - old_backups
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone()[0] == 2


def test_backup_restore_preserves_asset_split_links_and_protections(tmp_path):
    with closing(Database(tmp_path / "primary.db")) as database:
        finance = FinanceService(database)
        card = finance.add_account("Card", "Credit Card")
        equipment = finance.add_account("Equipment", "Tangible Asset")
        purchase = finance.add_transaction(card, DAY, "Store", -1_000, "Supplies")
        finance.set_transaction_splits(purchase, (
            TransactionSplit("Transfer", -800, equipment),
            TransactionSplit("Supplies", -200),
        ))
        asset = finance.property.acquire("Drill", DAY, "purchase", 800, account_id=equipment,
            transaction_id=purchase, split_index=0)
        historical = finance.property.snapshot(asset)
        split, _ = finance.transaction_splits(purchase)
        backup = database.backup_to(tmp_path / "saved.db")

    with closing(Database(tmp_path / "restored.db")) as database:
        database.restore_from(backup)
        finance = FinanceService(database)
        assert finance.property.snapshot(asset) == historical
        assert finance.property.for_transaction(purchase) == (asset,)
        assert finance.property.for_transaction(split.counterpart_id) == (asset,)
        assert finance.get_account(equipment).balance == 800
        assert finance.get_account(card).balance == -1_000
        with raises((ValueError, sqlite3.IntegrityError), match="linked asset"):
            finance.set_transaction_splits(purchase, (
                TransactionSplit("Transfer", -799, equipment),
                TransactionSplit("Supplies", -201),
            ))
        with raises(sqlite3.IntegrityError, match="linked asset"), database.connection.atomic():
            database.connection.execute("DELETE FROM transactions WHERE id = ?", (split.counterpart_id,))
        with raises(sqlite3.IntegrityError, match="linked asset"), database.connection.atomic():
            database.connection.execute(
                "DELETE FROM split_transfer_links WHERE transaction_id = ? AND position = 0", (purchase,))
        with raises(sqlite3.IntegrityError, match="linked asset"), database.connection.atomic():
            database.connection.execute(
                "UPDATE split_transfer_links SET position = 1 WHERE counterpart_id = ?", (split.counterpart_id,))
        assert finance.property.snapshot(asset) == historical
        assert database.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_linked_transfer_allows_reconciliation_and_protects_both_sides(tmp_path):
    with closing(Database(tmp_path / "transfer.db")) as database:
        finance = FinanceService(database)
        bank = finance.add_account("Bank", "Checking", 5_000)
        equipment = finance.add_account("Equipment", "Tangible Asset")
        asset = finance.property.acquire("Drill", DAY, "purchase", 800,
            account_id=equipment, settlement_account_id=bank)
        credit, = finance.transactions(equipment)
        debit, = finance.transactions(bank)
        for posting in (debit, credit):
            with raises(sqlite3.IntegrityError, match="linked asset"), database.connection.atomic():
                database.connection.execute("UPDATE transactions SET amount = amount * 2 WHERE id = ?", (posting.id,))
            with raises((ValueError, sqlite3.IntegrityError), match="linked asset"):
                finance.delete_transaction(posting.id)
        connection = database.connection
        other_group = finance.create_transfer(bank, equipment, DAY, 100)
        other = finance.transfer_entry_id(other_group, equipment)
        with raises(sqlite3.IntegrityError, match="linked asset"), connection.atomic():
            connection.execute(
                "UPDATE transactions SET transfer_group = (SELECT transfer_group FROM transactions WHERE id = ?) "
                "WHERE id = ?", (credit.id, other))
        with raises(sqlite3.IntegrityError, match="linked asset"), connection.atomic():
            connection.execute(
                """INSERT INTO transactions (account_id, transaction_date, payee_id, amount, category_id,
                                               transfer_group)
                   SELECT account_id, transaction_date, payee_id, amount, category_id, transfer_group
                   FROM transactions WHERE id = ?""", (credit.id,))
        finance.delete_transaction(other)
        finance.reconcile_account(bank, DAY, 4_200, [debit.id])
        assert finance.get_transaction(debit.id).clearance == "reconciled"
        assert finance.get_transaction(credit.id).clearance != "reconciled"
        assert finance.property.snapshot(asset).book_value == finance.get_account(equipment).balance == 800
        finance.undo_latest_reconciliation(bank)
        assert finance.get_transaction(debit.id).clearance == "cleared"


def test_locked_register_rejects_new_allocations_but_allows_notes(tmp_path):
    with closing(Database(tmp_path / "locked.db")) as database:
        finance = FinanceService(database)
        card = finance.add_account("Card", "Credit Card")
        registered = finance.add_transaction(card, DAY, "Store", -100, "Supplies")
        candidate = finance.add_transaction(card, DAY, "Store", -200, "Supplies")
        asset = finance.property.acquire("Drill", DAY, "purchase", 100, transaction_id=registered)
        connection = database.connection
        with raises(sqlite3.IntegrityError, match="tracked property"):
            finance.update_account(card, "Card", "Tangible Asset", 0)
        with connection.atomic():
            lock_period(connection, DAY, DAY, "Reviewed")
        with raises((ValueError, sqlite3.IntegrityError), match="locked accounting period"):
            finance.property.acquire("Saw", DAY, "purchase", 200, transaction_id=candidate)
        with raises(sqlite3.IntegrityError, match="locked accounting period"), connection.atomic():
            connection.execute("DELETE FROM asset_events WHERE asset_id = ?", (asset,))
        finance.property.activity(asset, DAY, "note", memo="Stored in the workshop")
        acquisition, note = finance.property.snapshot(asset).events
        assert acquisition.transaction_id == registered
        assert note.kind == "note"
        finance.property.correct_last_event(asset, note.id)
        assert finance.property.snapshot(asset).events == (acquisition,)
        assert finance.property.for_transaction(candidate) == ()


def test_restore_rejects_backup_without_property_protections(tmp_path):
    with closing(Database(tmp_path / "active.db")) as database:
        finance = FinanceService(database)
        card = finance.add_account("Card", "Credit Card")
        backup = database.backup_to(tmp_path / "saved.db")
        with closing(sqlite3.connect(backup)) as damaged:
            damaged.execute("DROP TRIGGER property_event_locked_insert")
        bank = finance.add_account("Bank", "Checking")
        with raises(sqlite3.DatabaseError, match="missing tracked asset protections"):
            database.restore_from(backup)
        assert finance.get_account(bank).name == "Bank"
        assert finance.get_account(card).name == "Card"


def test_upgrade_and_restore_preview_keep_locked_trade_history_and_identities(tmp_path):
    path = tmp_path / "preview.db"
    with closing(Database(path)) as database:
        finance = FinanceService(database)
        account = finance.add_account("Equipment", "Tangible Asset")
        book = finance.property
        old = book.acquire("Old", DAY, "contribution", 500, account_id=account)
        bank = finance.add_account("Cash", "Cash", 300)
        new = book.trade_in(old, DAY, 300, "Replacement", 600, account_id=account, funding=((bank, 300),))
        expected = book.snapshots()
        transient = book.acquire("Other", DAY, "opening", 0)
        book.unregister(transient, book.snapshot(transient).events[0].id)
        with database.connection.atomic():
            database.connection.execute("DROP TABLE prepaid_expense_allocations")
            for trigger in database_module.PROPERTY_GUARDS - database_module.PROPERTY_GUARDS_V3:
                database.connection.execute(f"DROP TRIGGER {trigger}")
            database.connection.execute("UPDATE asset_events SET kind='acquisition' WHERE kind='trade_allowance'")
            lock_period(database.connection, DAY, DAY, "Closed")
            database.connection.execute("PRAGMA user_version=3")
        preview = database.backup_to(tmp_path / "preview-backup.db")

    with closing(Database(path)) as migrated:
        service = FinanceService(migrated)
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        assert service.property.snapshots() == expected
        assert service.property.snapshot(new).cost == 600
        assert service.business.profit_and_loss(DAY, DAY).summary.net == -200
        assert service.get_account(account).balance == 600
        assert service.property.acquire("After", date(2026, 2, 1), "opening", 0) > transient
        migrated.restore_from(preview)
        assert migrated.schema_version == CURRENT_SCHEMA_VERSION
        assert service.property.snapshots() == expected
        assert not migrated.connection.execute("PRAGMA foreign_key_check").fetchall()
        with raises(sqlite3.IntegrityError, match="locked accounting period"):
            service.property.acquire("Locked", DAY, "opening", 0)
    assert list(tmp_path.glob("preview.db.before-upgrade-*.bak*"))


load_tests = make_load_tests(globals())
