import csv
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from datetime import date, timedelta
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from asterling_finance import adjustments, prepaid_expenses
from asterling_finance.controls import lock_period, reopen_period
from asterling_finance.database import CURRENT_SCHEMA_VERSION, Database, DatabaseVersionError
from asterling_finance.desktop.imports import start_import
from asterling_finance.desktop import reports as desktop_reports
from asterling_finance.desktop.session import Session
from asterling_finance.models import ReportRequest, ReportResult, TransactionSplit, cents_to_dollars
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import ImportDocument, ImportedTransaction
from scripts.create_demo_database import create_business_demo
from tests.unittest_support import fixture, make_load_tests, parametrize, raises


@fixture
def database_settings(tmp_path, monkeypatch):
    default = tmp_path / ".asterling" / "finance.db"
    monkeypatch.setattr("asterling_finance.desktop.files.DEFAULT_DATABASE", default)
    monkeypatch.setattr("asterling_finance.desktop.session.DEFAULT_DATABASE", default)
    monkeypatch.setattr("asterling_finance.desktop.session.LAST_DATABASE_PATH", default.with_name("last-database.json"))
    monkeypatch.setattr("asterling_finance.desktop.session.STARTUP_DATABASE_PATH",
        default.with_name("startup-database.json"))
    monkeypatch.setattr("asterling_finance.desktop.session.DATABASE_HISTORY_PATH",
        default.with_name("database-history.json"))
    return default


@fixture
def desktop(tmp_path, database_settings):
    session = Session()
    session.open(tmp_path / "books.db", create=True)
    try:
        yield session
    finally:
        session.shutdown()


def dispatch(session, action, *, values=None, **context):
    return session.dispatch({"action": action, "values": values or {}, "context": context})


def open_form(session, action, *, values=None, **context):
    response = dispatch(session, action, values=values, **context)
    assert response["kind"] == "form", response
    return response


def submit(session, view, **overrides):
    values = {item["key"]: item["value"] for item in view["fields"]}
    return dispatch(session, view["action"], values={**values, **overrides, "_confirmed": True}, **view["context"])


def add_account(session, name, opening="0", kind="Checking"):
    response = submit(session, open_form(session, "ledger.account"), name=name, balance=opening, type=kind)
    return response["account"]


def test_fresh_start_waits_for_database_selection_and_remembers_custom_location(tmp_path, database_settings):
    default = database_settings
    settings = default.with_name("last-database.json")
    path = tmp_path / "Books" / "My Finances #1%.db"

    first = Session()
    try:
        assert dispatch(first, "startup") == {"kind": "welcome"}
        creation = open_form(first, "files.new")
        fields = {field["key"]: field for field in creation["fields"]}
        assert fields["path"]["value"] == str(default)
        assert fields["business"]["value"] is False
        assert fields["name"]["visible_when"] == "business"
        assert not default.exists() and not settings.exists() and not path.exists()

        result = submit(first, creation, path=str(path), name="Ignored when business setup is off")
        assert result["path"] == str(path.resolve())
        assert first.service.business.name() is None
        assert not default.exists()
    finally:
        first.shutdown()

    next_launch = Session()
    try:
        assert dispatch(next_launch, "startup")["path"] == str(path.resolve())
    finally:
        next_launch.shutdown()

    path.rename(path.with_name("Moved Finances.db"))
    after_move = Session()
    try:
        assert dispatch(after_move, "startup") == {"kind": "welcome"}
        assert not path.exists() and not default.exists()
    finally:
        after_move.shutdown()


def test_startup_preserves_existing_default_and_new_business_setup_is_optional(tmp_path, database_settings):
    existing = Database(database_settings)
    try:
        FinanceService(existing).add_account("Existing Checking", "Checking")
    finally:
        existing.close()

    session = Session()
    try:
        assert dispatch(session, "startup")["accounts"][0]["name"] == "Existing Checking"
        creation = open_form(session, "files.new")
        business_path = tmp_path / "business.db"
        with raises(ValueError, match="Enter a business name"):
            submit(session, creation, path=str(business_path), business=True, name=" ")

        assert not business_path.exists()
        result = submit(session, creation, path=str(business_path), business=True, name=" Sample Studio ")
        assert result["business"] == "Sample Studio"
        categories = session.service.list_categories()
        assert {"App Sales", "Owner Contributions", "Owner Draws"} <= set(categories)
        assert "Groceries" not in categories
    finally:
        session.shutdown()


def test_open_offers_saved_databases_and_accepts_other_paths(tmp_path, database_settings):
    personal = tmp_path / "Personal" / "Books.db"
    business = tmp_path / "Business" / "Books.db"
    external = tmp_path / "External.db"
    backup = tmp_path / "Backup.db"
    Database(external).close()
    session = Session()
    try:
        assert [field["kind"] for field in open_form(session, "files.open")["fields"]] == ["open"]
        submit(session, open_form(session, "files.new"), path=str(personal))
        submit(session, open_form(session, "files.copy", switch=True), path=str(business))
        submit(session, open_form(session, "files.copy"), path=str(backup))
    finally:
        session.shutdown()

    session = Session()
    try:
        assert dispatch(session, "startup")["path"] == str(business)
        view = open_form(session, "files.open")
        saved, browse = view["fields"]
        assert saved["value"] == str(business)
        assert saved["options"] == [
            {"value": str(business), "label": str(business)},
            {"value": str(personal), "label": str(personal)},
            {"value": "", "label": "Other…"},
        ]
        assert browse["visible_when"] == "database" and browse["visible_value"] == ""
        assert submit(session, view, database=str(personal), path=str(external))["path"] == str(personal)

        # Windows locks the active SQLite file. Move the other saved book there.
        missing = business if os.name == "nt" else personal
        moved = missing.rename(missing.with_name("Moved.db"))
        try:
            with raises(FileNotFoundError, match="Database not found"):
                submit(session, view, database=str(missing))

            expected = "" if missing == personal else str(personal)
            assert open_form(session, "files.open")["fields"][0]["value"] == expected
        finally:
            moved.rename(missing)

        assert session.database.path == personal
        with raises(ValueError, match="Choose a database file"):
            submit(session, view, database="")

        assert submit(session, view, database="", path=str(external))["path"] == str(external)
        personal.rename(personal.with_name("Moved.db"))
        saved = open_form(session, "files.open")["fields"][0]
        assert saved["options"] == [
            {"value": str(external), "label": "External"},
            {"value": str(business), "label": "Books"},
            {"value": "", "label": "Other…"},
        ]
    finally:
        session.shutdown()


def test_open_history_skips_bad_entries_and_distinguishes_the_browse_option(tmp_path, database_settings):
    first = tmp_path / "Work" / "Books.db"
    second = tmp_path / "Personal" / "books.db"
    other = tmp_path / "Other….db"
    for path in (first, second, other):
        Database(path).close()

    history = database_settings.with_name("database-history.json")
    history.parent.mkdir()
    history.write_text(json.dumps({"paths": [str(first), None, str(second), "relative.db", str(first), "/bad\x00.db",
        str(other)]}), encoding="utf-8")
    session = Session()
    try:
        view = open_form(session, "files.open")
        assert view["fields"][0]["options"] == [
            {"value": str(first), "label": str(first)},
            {"value": str(second), "label": str(second)},
            {"value": str(other), "label": str(other)},
            {"value": "", "label": "Other…"},
        ]
        assert submit(session, view, database=str(other))["path"] == str(other)
        assert json.loads(history.read_text(encoding="utf-8")) == {"paths": [str(other), str(first), str(second)]}
    finally:
        session.shutdown()


def test_invalid_database_history_and_legacy_preference_do_not_block_opening(tmp_path, database_settings, monkeypatch):
    history = database_settings.with_name("database-history.json")
    last = database_settings.with_name("last-database.json")
    history.parent.mkdir()
    nested = "[" * 10000 + "]" * 10000
    history.write_text(nested, encoding="utf-8")
    last.write_text(nested, encoding="utf-8")
    path = tmp_path / "Books.db"
    Database(path).close()
    reported = []
    monkeypatch.setattr("asterling_finance.desktop.session.report_exception", lambda _, exc: reported.append(str(exc)))
    session = Session()
    try:
        assert dispatch(session, "startup") == {"kind": "welcome"}
        assert dispatch(session, "files.open", values={"path": str(path)})["path"] == str(path)
        assert open_form(session, "files.open")["fields"][0]["value"] == str(path)
        assert history.read_text(encoding="utf-8") == nested
        assert last.read_text(encoding="utf-8") == nested
        assert len(reported) == 3 and all("nested too deeply" in error for error in reported)
    finally:
        session.shutdown()


def test_startup_preference_persists_and_explicit_open_takes_precedence(tmp_path, database_settings):
    preferred = tmp_path / "Preferred.db"
    other = tmp_path / "Other.db"
    for path in (preferred, other):
        Database(path).close()

    first = Session()
    try:
        setup = open_form(first, "files.startup")
        with raises(ValueError, match="Choose an existing database"):
            submit(first, setup, specific=True, path=str(tmp_path / "missing.db"))

        submit(first, setup, specific=True, path=str(preferred))
        assert first.database is None
        launch = dispatch(first, "startup", values={"path": str(other)})
        assert launch["path"] == str(other.resolve())
    finally:
        first.shutdown()

    second = Session()
    try:
        assert dispatch(second, "startup")["path"] == str(preferred.resolve())
        dispatch(second, "files.open", values={"path": str(other)})
        setup = open_form(second, "files.startup")
        assert {field["key"]: field["value"] for field in setup["fields"]} == {
            "specific": True, "path": str(preferred.resolve()),
        }
        submit(second, setup, specific=False)
    finally:
        second.shutdown()

    third = Session()
    try:
        assert dispatch(third, "startup")["path"] == str(other.resolve())
    finally:
        third.shutdown()


def test_empty_file_cannot_be_opened_or_selected_for_startup(tmp_path, database_settings):
    candidate = tmp_path / "empty.db"
    candidate.touch()
    startup = database_settings.with_name("startup-database.json")
    session = Session()
    try:
        with raises(DatabaseVersionError):
            dispatch(session, "files.open", values={"path": str(candidate)})

        setup = open_form(session, "files.startup")
        with raises(DatabaseVersionError):
            submit(session, setup, specific=True, path=str(candidate))

        assert candidate.read_bytes() == b""
        assert not startup.exists()
        assert session.database is None
    finally:
        session.shutdown()


def test_database_creation_preserves_existing_book_and_cleans_up_failures(
    desktop, tmp_path, database_settings, monkeypatch,
):
    settings = database_settings.with_name("last-database.json")
    active_path = desktop.database.path
    creation = open_form(desktop, "files.new")
    path = tmp_path / "new.db"
    sidecar = tmp_path / "new.db-wal"
    sidecar.write_bytes(b"existing SQLite companion file")
    with raises(ValueError, match="existing SQLite companion files"):
        submit(desktop, creation, path=str(path))

    assert not path.exists()
    assert sidecar.read_bytes() == b"existing SQLite companion file"
    sidecar.unlink()

    for workflow in (creation, open_form(desktop, "files.copy", switch=True)):
        with raises(ValueError, match="ASterling preference file"):
            submit(desktop, workflow, path=str(settings))

    assert not settings.exists()

    def fail_configuration(*args):
        raise ValueError("Business setup failed.")

    monkeypatch.setattr("asterling_finance.business.BusinessLedger.configure", fail_configuration)
    with raises(ValueError, match="Business setup failed"):
        submit(desktop, creation, path=str(path), business=True, name="Studio")

    assert not path.exists()
    assert desktop.database.path == active_path
    assert submit(desktop, creation, path=str(path))["path"] == str(path)


def test_user_guide_is_available_before_opening_a_database():
    session = Session()
    try:
        guide = dispatch(session, "manage.manual")
        assert guide["title"] == "ASterling Finance User Guide"
        assert [topic["title"] for topic in guide["topics"]] == [
            "Accounts and the ledger", "Import a statement", "Transfers, splits, and receipts",
            "Reconcile an account", "Monthly budgets", "Owner equity and prepaid expenses",
            "Reports and small-business books", "Customers, vendors and statements",
            "Invoices, bills and sales tax", "Payments, advances and corrections",
            "Adjustments, closing and accountant exports", "Track noncash assets", "Track individual property",
            "Depreciate or dispose of tracked property", "Record account-level asset activity", "Back up and restore",
            "Windows setup and updates",
        ]
        assert "1. Choose File → Import File" in guide["topics"][1]["body"]
        assert "## " not in guide["detail"]
    finally:
        session.shutdown()


def test_undo_excludes_concurrent_writers_and_releases_lock(desktop, monkeypatch):
    add_account(desktop, "Original")
    add_account(desktop, "New")
    restore = desktop.restore_book
    path = desktop.database.path

    def checked_restore(source):
        with closing(sqlite3.connect(path, timeout=0)) as other, raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")

        return restore(source)

    monkeypatch.setattr(desktop, "restore_book", checked_restore)
    dispatch(desktop, "files.undo")
    with closing(sqlite3.connect(path, timeout=0)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert other.execute("SELECT name FROM accounts").fetchall() == [("Original",)]


def test_restore_excludes_writers_after_safety_backup_and_unlocks_on_error(desktop, tmp_path):
    path = desktop.database.path
    source = tmp_path / "source.db"
    with raises(FileNotFoundError):
        dispatch(desktop, "files.restore", values={"path": str(source)})

    with closing(sqlite3.connect(path, timeout=0)) as other:
        other.execute("BEGIN IMMEDIATE")

    backup = desktop.database.backup_to
    backup(source)
    add_account(desktop, "Later")

    def checked_backup(destination):
        result = backup(destination)
        with closing(sqlite3.connect(path, timeout=0)) as other, raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")

        return result

    with patch.object(desktop.database, "backup_to", checked_backup):
        dispatch(desktop, "files.restore", values={"path": str(source)})

    assert not desktop.service.list_accounts()


def test_undo_refuses_an_open_book_and_preserves_external_edits(desktop):
    account = add_account(desktop, "Original")
    desktop.database.connection.execute("PRAGMA busy_timeout = 20")
    with closing(sqlite3.connect(desktop.database.path, timeout=0)) as other:
        other.execute("UPDATE accounts SET name = 'Changed' WHERE id = ?", (account,))
        other.commit()
        with raises(ValueError, match="Close other windows"):
            dispatch(desktop, "files.undo")

    with raises(ValueError, match="Another connection"):
        dispatch(desktop, "files.undo")

    assert desktop.service.get_account(account).name == "Changed"


def test_dashboard_recovers_after_deleting_revealed_archived_account(desktop):
    active = add_account(desktop, "Active")
    archived = add_account(desktop, "Archive")
    desktop.service.set_account_archived(archived, True)
    context = {"account": archived, "show_archived": archived}
    assert dispatch(desktop, "dashboard", **context)["account"] == archived
    submit(desktop, open_form(desktop, "ledger.delete_account", **context))
    assert dispatch(desktop, "dashboard", **context)["account"] == active


def test_native_ledger_transfer_and_undo(desktop):
    checking = add_account(desktop, "Checking", "200.00")
    savings = add_account(desktop, "Savings", kind="Savings")
    response = dispatch(desktop, "ledger.new_transaction", account=checking, quick=True,
        values={"date": "2026-02-01", "category": "Transfer", "debit": "17.55"})
    assert response["kind"] == "form"
    saved = submit(desktop, response, transfer=str(savings))
    assert saved["transaction_saved"]
    assert [amount.balance for amount in desktop.service.list_accounts()] == [18_245, 1_755]
    entries = [desktop.service.transactions(account)[0] for account in (checking, savings)]
    assert saved["saved_transaction_id"] == entries[0].id
    assert entries[0].transfer_group == entries[1].transfer_group
    assert entries[0].amount + entries[1].amount == 0
    detail = dispatch(desktop, "ledger", account=checking)["ledger"]["details"][0]
    assert detail["transfer"] and not detail["split_allocation"] and not detail["can_split"]
    dispatch(desktop, "files.undo")
    assert [amount.balance for amount in desktop.service.list_accounts()] == [20_000, 0]

    saved = dispatch(desktop, "ledger.transfer", account=savings, values={
        "source": str(checking), "destination": str(savings), "date": "2026-02-01", "amount": "17.55", "memo": "",
    })
    assert saved["kind"] == "refresh"
    assert saved["saved_transaction_id"] == desktop.service.transactions(savings)[0].id


def test_transfer_dialog_defaults_to_an_active_account_when_viewing_an_archived_ledger(desktop):
    checking = add_account(desktop, "Checking")
    savings = add_account(desktop, "Savings", kind="Savings")
    archived = add_account(desktop, "Archived Savings", kind="Savings")
    desktop.service.set_account_archived(archived, True)

    source = open_form(desktop, "ledger.transfer", account=archived)["fields"][0]
    assert source["value"] == str(checking)
    assert {option["value"] for option in source["options"]} == {str(checking), str(savings)}


def test_native_mortgage_split_selects_accounts_and_undoes_all_allocations(desktop):
    checking = add_account(desktop, "Checking", "10000")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    escrow = add_account(desktop, "Escrow", kind="Savings")
    payment = desktop.service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
    view = open_form(desktop, "ledger.split", transaction=payment)
    accounts = {option["value"] for option in view["fields"][0]["accounts"]}
    assert accounts == {"", str(loan), str(escrow)}
    response = submit(
        desktop,
        view,
        lines=[{"category": "", "account": str(loan), "amount": "-700"},
            {"category": "Interest", "account": "", "amount": "-1500"},
            {"category": "", "account": str(escrow), "amount": "-300"}],
    )
    assert response["kind"] != "error", response
    assert desktop.service.get_account(loan).balance == -24_930_000
    assert desktop.service.get_account(escrow).balance == 30_000
    reopened = open_form(desktop, "ledger.split", transaction=payment)
    assert reopened["fields"][0]["value"][0]["account"] == str(loan)
    desktop.service.set_account_archived(loan, True)
    archived = open_form(desktop, "ledger.split", transaction=payment)
    assert {option["value"] for option in archived["fields"][0]["accounts"]} == {"", str(loan), str(escrow)}
    assert archived["fields"][0]["value"][0]["account"] == str(loan)
    dispatch(desktop, "files.undo")
    assert desktop.service.get_account(loan).balance == -25_000_000
    assert desktop.service.get_account(escrow).balance == 0
    assert len(desktop.service.transactions(checking)) == 1
    assert desktop.service.transaction_splits(payment) == ()


def test_split_editor_rejects_changes_from_a_stale_window(desktop):
    checking = add_account(desktop, "Checking", "10000")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    payment = desktop.service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
    view = open_form(desktop, "ledger.split", transaction=payment)
    other = Database(desktop.database.path)
    try:
        FinanceService(other).set_transaction_splits(payment,
            (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
        with raises(ValueError, match="Another window"):
            submit(
                desktop,
                view,
                lines=[{"category": "", "account": str(loan), "amount": "-800"},
                    {"category": "Interest", "amount": "-1700"}],
            )

        assert desktop.service.get_account(loan).balance == -24_930_000
    finally:
        other.close()


def test_split_editor_keeps_the_posting_for_the_row_the_user_retains(desktop):
    checking = add_account(desktop, "Checking")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    payment = desktop.service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
    desktop.service.set_transaction_splits(
        payment,
        (TransactionSplit("Transfer", -10_000, loan), TransactionSplit("Transfer", -20_000, loan),
            TransactionSplit("Interest", -220_000)),
    )
    first, retained = desktop.service.transactions(loan)
    desktop.service.update_transaction_flags([first.id], reviewed=True)
    desktop.service.update_transaction_flags([retained.id], clearance="cleared")
    view = open_form(desktop, "ledger.split", transaction=payment)
    rows = view["fields"][0]["value"]
    assert [row["counterpart"] for row in rows] == [str(first.id), str(retained.id), ""]
    submit(desktop, view, lines=[{**rows[1], "amount": "-100"}, {**rows[2], "amount": "-2400"}])

    (saved,) = desktop.service.transactions(loan)
    assert (saved.id, saved.clearance, saved.is_reviewed) == (retained.id, "cleared", False)

    # A subsequent save with no edits should still let the user undo the preceding edit.
    submit(desktop, open_form(desktop, "ledger.split", transaction=payment))
    dispatch(desktop, "files.undo")
    assert [entry.id for entry in desktop.service.transactions(loan)] == [first.id, retained.id]


def test_split_editor_cannot_replace_a_reconciled_posting_with_an_identical_new_one(desktop):
    checking = add_account(desktop, "Checking")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    when = date(2026, 1, 5)
    payment = desktop.service.add_transaction(checking, when, "Lender", -250_000, "Mortgage Payment")
    desktop.service.set_transaction_splits(payment,
        (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
    (child,) = desktop.service.transactions(loan)
    desktop.service.reconcile_account(loan, when, -24_930_000, [child.id])
    view = open_form(desktop, "ledger.split", transaction=payment)
    account, interest = view["fields"][0]["value"]
    with raises(ValueError, match="reconciliations"):
        submit(desktop, view, lines=[{**account, "counterpart": ""}, interest])

    assert desktop.service.transactions(loan)[0].id == child.id


def test_destination_entry_edits_open_original_split_and_cannot_void_it(desktop):
    checking = add_account(desktop, "Checking", "10000")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    payment = desktop.service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
    desktop.service.set_transaction_splits(payment,
        (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
    child = desktop.service.transactions(loan)[0]
    for action in ("ledger.edit_transaction", "ledger.split"):
        view = open_form(desktop, action, transaction=child.id)
        assert view["action"] == "ledger.split"
        assert view["context"]["transaction"] == payment

    with raises(ValueError, match="original split"):
        dispatch(desktop, "ledger.flags", selected=[child.id], flags={"state": "voided"})

    with raises(ValueError, match="original split"):
        dispatch(desktop, "ledger.bulk", selected=[child.id], values={"state": "voided"})

    assert desktop.service.transactions(checking)[0].state == "posted"


def test_split_posting_bulk_editor_offers_only_applicable_changes(desktop):
    checking = add_account(desktop, "Checking", "10000")
    loan = add_account(desktop, "Mortgage", "250000", kind="Loan")
    when = date(2026, 1, 5)
    payment = desktop.service.add_transaction(checking, when, "Lender", -250_000, "Mortgage Payment")
    fee = desktop.service.add_transaction(loan, when, "Fee", -500, "Fees")
    desktop.service.set_transaction_splits(payment,
        (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
    posting = next(item.id for item in desktop.service.transactions(loan) if item.id != fee)

    with raises(ValueError, match="original split"):
        open_form(desktop, "ledger.delete_transactions", selected=[fee, posting])

    view = open_form(desktop, "ledger.bulk", selected=[fee, posting])
    assert {item["key"] for item in view["fields"]} == {"clearance", "reviewed", "tax_related", "label_mode", "labels"}
    submit(desktop, view, clearance="cleared", reviewed="yes")
    assert all(item.clearance == "cleared" and item.is_reviewed for item in desktop.service.transactions(loan))

    ordinary_view = open_form(desktop, "ledger.bulk", selected=[fee])
    assert {"category", "state"} <= {item["key"] for item in ordinary_view["fields"]}


def test_inline_entry_suggests_classification_and_undoes_optional_matching_updates_together(desktop):
    checking = add_account(desktop, "Checking")
    when = date(2026, 2, 1)
    debit = desktop.service.add_transaction(checking, when, "Market", -1755, "Groceries", labels=("Existing",))
    credit = desktop.service.add_transaction(checking, when, "Market", 400, "Refund", labels=("Refunded",))
    suggestions = dispatch(desktop, "ledger.draft_classification", values={"payee": "Market", "debit": "8.50"})
    assert (suggestions["category"], suggestions["labels"]) == ("Groceries", "Existing")
    assert suggestions["has_direction"]
    credit_suggestions = dispatch(desktop, "ledger.draft_classification", values={"payee": "Market", "credit": "8.50"})
    assert (credit_suggestions["labels"], credit_suggestions["has_direction"]) == ("Refunded", True)
    invalid_amount = dispatch(desktop, "ledger.draft_classification", values={"payee": "Market", "debit": "invalid"})
    assert not invalid_amount["has_direction"]
    empty = dispatch(desktop, "ledger.new_transaction", account=checking, quick=True, values={"date": str(when)})
    assert empty["ledger"]["ids"] == [debit, credit]
    assert "saved_transaction_id" not in empty
    response = dispatch(desktop, "ledger.new_transaction", account=checking, quick=True, query="payee:Other shop",
        values={"date": str(when), "payee": "Market", "category": "Supplies", "debit": "8.50", "labels": "Office"})
    assert response["ledger"]["ids"] == []
    assert desktop.service.get_transaction(response["saved_transaction_id"]).amount == -850
    assert response["saved_transaction_id"] not in (debit, credit)
    followup = response["followup"]
    assert [item["key"] for item in followup["fields"]] == ["category", "labels"]
    submit(desktop, followup, category=False, labels=True)
    old = desktop.service.get_transaction(debit)
    assert (old.category, old.labels) == ("Groceries", ("Existing", "Office"))
    assert desktop.service.get_transaction(credit).labels == ("Refunded",)
    dispatch(desktop, "files.undo")
    assert len(desktop.service.transactions(checking)) == 2
    assert desktop.service.get_transaction(debit).labels == ("Existing",)


def test_inline_edit_warns_when_reconciled_and_keeps_date_and_amount_protected(desktop):
    checking = add_account(desktop, "Checking", "100")
    when = date(2026, 2, 1)
    item = desktop.service.add_transaction(checking, when, "Utilities", -1755, "Bills")
    desktop.service.reconcile_account(checking, when, 8_245, [item])
    warning = open_form(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True)
    assert warning["title"] == "Edit Reconciled Transaction"
    editor = submit(desktop, warning)
    assert editor["kind"] == "inline_edit"
    values = {**editor["fields"], "date": editor["date"]}
    with raises(ValueError, match="Undo the account reconciliation"):
        dispatch(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True,
            values={**values, "debit": "18.50"})

    saved = dispatch(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True,
        values={**values, "memo": "Check reference"})
    assert saved["transaction_edited"] == item
    assert saved["saved_transaction_id"] == item
    assert desktop.service.get_transaction(item).memo == "Check reference"
    unchanged = dispatch(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True,
        values={**values, "memo": "Check reference"})
    assert unchanged["transaction_edited"] == item
    assert "saved_transaction_id" not in unchanged


def test_inline_edit_rejects_stale_transfer_confirmation(desktop):
    checking = add_account(desktop, "Checking")
    savings = add_account(desktop, "Savings", kind="Savings")
    when = date(2026, 2, 1)
    item = desktop.service.add_transaction(checking, when, "Market", -1755, "Groceries")
    editor = dispatch(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True)
    transfer = open_form(desktop, "ledger.edit_transaction", account=checking, transaction=item, inline=True,
        edit_version=editor["edit_version"], values={**editor["fields"], "date": str(when), "category": "Transfer"})
    other = Database(desktop.database.path)
    try:
        FinanceService(other).update_transaction(item, when, "Market", -1755, "Groceries", "Other window")
    finally:
        other.close()

    with raises(ValueError, match="Another window changed this database"):
        submit(desktop, transfer, transfer=str(savings))

    updated = desktop.service.get_transaction(item)
    assert updated.memo == "Other window"
    assert not updated.transfer_group
    assert desktop.service.transactions(savings) == []


def test_inline_entry_uses_credit_classification_with_whitespace_debit(desktop):
    checking = add_account(desktop, "Checking")
    when = date(2026, 2, 1)
    desktop.service.add_transaction(checking, when, "Market", -1755, "Groceries", labels=("Debit",))
    desktop.service.add_transaction(checking, when, "Market", 400, "Refund", labels=("Credit",))
    response = dispatch(
        desktop,
        "ledger.new_transaction",
        account=checking,
        quick=True,
        values={"date": str(when), "payee": "Market", "category": " ", "debit": " ", "credit": "8.50",
            "classification_previewed": True},
    )
    saved = desktop.service.get_transaction(response["ledger"]["ids"][-1])
    assert (saved.amount, saved.category, saved.labels) == (850, "Refund", ())


def test_native_reconciliation_keeps_edits_atomic(desktop):
    checking = add_account(desktop, "Checking", "100")
    response = dispatch(desktop, "ledger.new_transaction", account=checking, quick=True,
        values={"date": "2026-02-01", "payee": "Utilities", "category": "Bills", "debit": "17.55"})
    transaction_id = response["ledger"]["ids"][0]
    second_id = desktop.service.add_transaction(checking, date(2026, 2, 2), "Interest", 55, "Income")
    ids = [transaction_id, second_id]
    dispatch(desktop, "ledger.flags", account=checking, selected=ids, flags={"clearance": "cleared"})
    setup = open_form(desktop, "ledger.reconcile", account=checking)
    review = submit(desktop, setup, date="2026-02-28", balance="83.00")
    correct = review["fields"][0]["value"]
    assert set(correct) == set(map(str, ids))
    with raises(ValueError, match="differ"):
        submit(desktop, review, transactions=[])

    assert desktop.service.get_transaction(transaction_id).clearance == "cleared"
    assert submit(desktop, review)["detail"] == "Reconciled 2 transactions."
    assert desktop.service.get_transaction(transaction_id).clearance == "reconciled"


def test_native_csv_import_checks_preview_and_can_undo(desktop, tmp_path):
    account = add_account(desktop, "Checking")
    statement = tmp_path / "statement.csv"
    statement.write_text("Date,Payee,Amount\n2026-02-01,Client,47.95\n", encoding="utf-8")
    destination = dispatch(desktop, "imports.file", account=account, values={"path": str(statement)})
    assert destination["fields"][0]["value"] == str(account)
    preview = submit(desktop, destination)
    assert preview["table"]["rows"][0][5] == "New"
    assert "Destination Checking" in preview["detail"]
    with raises(ValueError, match="Confirm that the file belongs"):
        submit(desktop, preview)

    commit = submit(desktop, preview, confirm_account=True)
    assert not desktop.service.transactions(account)
    assert submit(desktop, commit)["kind"] == "notice"
    assert desktop.service.get_account(account).balance == 4_795

    second = dispatch(desktop, "imports.file", account=account, values={"path": str(statement)})
    assert submit(desktop, second)["table"]["rows"][0][5] == "Duplicate"
    undo = open_form(desktop, "imports.undo", account=account)
    assert submit(desktop, undo)["kind"] == "notice"
    assert not desktop.service.transactions(account)


def test_ambiguous_csv_import_previews_selected_dates_and_deduplicates_on_reimport(desktop, tmp_path):
    account = add_account(desktop, "Checking")
    statement = tmp_path / "statement.csv"
    statement.write_text("Date,Payee,Amount\n03/04/2026,Client,47.95\n17/04/2026,Market,-10.00\n", encoding="utf-8")
    choice = open_form(desktop, "imports.file", account=account, values={"path": str(statement)})
    assert choice["action"] == "imports.csv_dates"
    assert [(option["value"], option["label"]) for option in choice["fields"][0]["options"]] == [
        ("", "Choose date order"), ("month_first", "Month first · 2026-03-04"), ("day_first", "Day first · 2026-04-03")]
    with raises(ValueError, match="Choose Month first or Day first"):
        submit(desktop, choice)

    with raises(ValueError, match="CSV row 3"):
        submit(desktop, choice, date_order="month_first")

    destination = submit(desktop, choice, date_order="day_first")
    assert destination["fields"][0]["value"] == str(account)
    preview = submit(desktop, destination)
    assert "CSV date order day first" in preview["detail"]
    assert [row[0] for row in preview["table"]["rows"]] == ["2026-04-03", "2026-04-17"]
    assert not desktop.service.transactions(account)
    submit(desktop, submit(desktop, preview, confirm_account=True))
    assert [item.date for item in desktop.service.transactions(account)] == [date(2026, 4, 3), date(2026, 4, 17)]

    again = open_form(desktop, "imports.file", account=account, values={"path": str(statement)})
    repeated_preview = submit(desktop, submit(desktop, again, date_order="day_first"))
    assert [row[5] for row in repeated_preview["table"]["rows"]] == ["Duplicate", "Duplicate"]


def test_new_account_can_still_import_opening_history_from_a_file(desktop, tmp_path):
    statement = tmp_path / "opening.csv"
    statement.write_text("Date,Payee,Amount\n2026-02-01,Client,47.95\n", encoding="utf-8")
    setup = open_form(desktop, "ledger.account")
    chooser = submit(desktop, setup, name="Checking", last_four="0042", setup="file")
    assert chooser["action"] == "imports.file"
    account = chooser["context"]["account"]
    preview = submit(desktop, chooser, path=str(statement))
    assert preview["action"] == "imports.review"
    assert preview["table"]["rows"][0][5] == "New"
    result = submit(desktop, submit(desktop, preview))
    assert result["account"] == account
    opened = desktop.service.get_account(account)
    assert opened.account_last_four == "0042"
    assert opened.balance == 4_795


def test_csv_date_choice_preserves_opening_history_destination(desktop, tmp_path):
    statement = tmp_path / "opening.csv"
    statement.write_text("Date,Payee,Amount\n03/04/2026,Client,47.95\n", encoding="utf-8")
    chooser = submit(desktop, open_form(desktop, "ledger.account"), name="Checking", setup="file")
    account = chooser["context"]["account"]
    date_choice = submit(desktop, chooser, path=str(statement))
    preview = submit(desktop, date_choice, date_order="month_first")
    assert preview["action"] == "imports.review"
    assert preview["table"]["rows"][0][0] == "2026-03-04"
    assert submit(desktop, submit(desktop, preview))["account"] == account


def test_csv_checks_destination_ending_before_preview_and_again_before_commit(desktop, tmp_path):
    checking = desktop.service.add_account("Checking", "Checking", account_last_four="0042")
    savings = desktop.service.add_account("Savings", "Savings", account_last_four="1234")
    statement = tmp_path / "identified.csv"
    statement.write_text("Date,Payee,Amount,Account Number\n2026-04-03,Client,47.95,****0042\n", encoding="utf-8")
    destination = open_form(desktop, "imports.file", account=savings, values={"path": str(statement)})
    assert destination["fields"][0]["value"] == str(checking)
    with raises(ValueError, match="ends in 0042, but Savings ends in 1234"):
        submit(desktop, destination, account=str(savings))

    preview = submit(desktop, destination)
    assert "Account ending 0042 matches" in preview["detail"]
    assert all(item["key"] != "confirm_account" for item in preview["fields"])
    commit = submit(desktop, preview)
    desktop.service.update_account(checking, "Checking", "Checking", 0, account_last_four="")
    with raises(ValueError, match="destination could not be verified again"):
        submit(desktop, commit)

    assert desktop.service.latest_import_batch() is None
    assert not desktop.service.transactions(checking)


def test_multiple_statement_import_rolls_back_earlier_entries_on_conflict(desktop):
    account = add_account(desktop, "Checking")
    when = date(2026, 2, 1)
    documents = tuple(
        ImportDocument(name + ".ofx", "OFX", name, "", None, None, "CHECKING", "USD",
            (ImportedTransaction(name, when, name, 2_000),))
        for name in ("First", "Second")
    )
    choice = start_import(desktop, documents, {})
    second = submit(desktop, submit(desktop, choice, account=str(account)), confirm_account=True)
    preview = submit(desktop, second, account="", name="New Account")
    entries = preview["fields"][0]["value"]
    entries[0]["labels"] = "Transfer"
    commit = submit(desktop, preview, entries=entries)
    with raises(ValueError, match="same name as a category"):
        submit(desktop, commit)

    assert [item.name for item in desktop.service.list_accounts()] == ["Checking"]
    assert not desktop.service.transactions(account)
    assert desktop.service.latest_import_batch() is None


def test_business_report_cash_flow_and_csv_export(desktop, tmp_path):
    checking = add_account(desktop, "Checking", "100")
    submit(desktop, open_form(desktop, "manage.business"), name="Demo Studio", seed=True)
    dispatch(desktop, "ledger.new_transaction", account=checking,
        values={"date": "2026-02-01", "payee": "Customer", "category": "App Sales", "credit": "117.25"})
    profit = open_form(desktop, "reports.run", mode="profit")
    result = submit(desktop, profit, start="2026-02-01", end="2026-02-28")
    assert result["table"]["rows"][-2] == ["Result", "Operating Profit / Loss", "$117.25"]
    assert result["table"]["rows"][-1] == ["Result", "Net Profit / Loss", "$117.25"]
    assert "Accrual basis · Net revenue $117.25 · Operating expenses $0.00 · Net profit / loss $117.25" in result["detail"]
    detail = dispatch(desktop, "reports.business_detail")
    assert detail["table"]["ids"] == [1]
    assert detail["buttons"][0]["title"] == "Profit & Loss"
    assert dispatch(desktop, detail["buttons"][0]["action"]) == result
    flow = open_form(desktop, "reports.run", mode="cash")
    result = submit(desktop, flow, start="2026-02-01", end="2026-02-28")
    assert result["table"]["rows"] == [["2026-02", "$117.25", "$0.00", "$117.25"]]
    with raises(ValueError, match="Open a business report"):
        dispatch(desktop, "reports.business_summary")

    output = tmp_path / "cash.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    assert output.read_text("utf-8").splitlines() == ["Month,Income,Spending,Net", "2026-02,117.25,0.00,117.25"]


def test_provisional_profit_warning_is_visible_in_summary_detail_and_export(desktop, tmp_path):
    checking = add_account(desktop, "Checking")
    submit(desktop, open_form(desktop, "manage.business"), name="Demo Studio", seed=True)
    transaction_id = desktop.service.add_transaction(checking, date(2026, 2, 1), "Customer", 1_000, "App Sales")
    desktop.service.update_transaction_flags([transaction_id], state="pending")
    summary = submit(desktop, open_form(desktop, "reports.run", mode="profit"),
        start="2026-02-01", end="2026-02-28")
    assert "Provisional · Transactions to review 1" in summary["detail"]
    assert ["Provisional", "Transactions to review", "1"] in summary["table"]["rows"]
    detail = dispatch(desktop, summary["buttons"][0]["action"])
    assert "Provisional · Transactions to review 1" in detail["detail"]
    output = tmp_path / "provisional-profit.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    rows = output.read_text("utf-8").splitlines()
    assert rows[0].endswith(",Business,From,Through,Basis,Warning")
    assert rows[1].endswith(",Demo Studio,2026-02-01,2026-02-28,Accrual basis,Provisional · Transactions to review 1")


def test_monthly_report_warning_is_shown_and_exported(desktop, tmp_path):
    result = ReportResult(("Month", "Net"), (("2026-02", "$5.00"),), 0, 0, 0, 500,
        warning="Includes provisional activity.")
    view = desktop_reports.display(desktop, "Monthly Report", result, detail="2026-02")
    assert "Includes provisional activity." in view["detail"]
    output = tmp_path / "monthly-warning.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    assert output.read_text("utf-8").splitlines() == [
        "Month,Net,Warning", "2026-02,5.00,Includes provisional activity.",
    ]


def test_trial_balance_and_general_ledger_shared_report_modes(desktop, tmp_path):
    checking = add_account(desktop, "Checking")
    submit(desktop, open_form(desktop, "manage.business"), name="Demo Studio", seed=True)
    desktop.service.add_transaction(checking, date(2026, 2, 1), "Customer", 1_000, "App Sales")
    balance = submit(desktop, open_form(desktop, "reports.run", mode="trial_balance"), end="2026-02-28")
    assert balance["title"] == "Demo Studio · Trial Balance"
    assert "App Sales" in str(balance["table"]["rows"])
    ledger = submit(desktop, open_form(desktop, "reports.run", mode="general_ledger"),
        start="2026-02-01", end="2026-02-28")
    assert ledger["title"] == "Demo Studio · General Ledger"
    assert any(row[4] == "Customer" for row in ledger["table"]["rows"])


def test_asset_workflows_in_personal_and_business_books(desktop, tmp_path):
    bank = add_account(desktop, "Bank", "500")
    asset = add_account(desktop, "Computer", kind="Tangible Asset")
    when = "2026-02-01"
    with raises(ValueError, match="Configure a business"):
        open_form(desktop, "assets.owner_contribution")

    picker = open_form(desktop, "assets.record", account=asset)
    purchase = submit(desktop, picker, activity="purchase")
    assert next(item["value"] for item in purchase["fields"] if item["key"] == "asset") == str(asset)
    bought = submit(desktop, purchase, date=when, settlement=str(bank), amount="125", payee="Electronics Store")
    entry = bought["ledger"]["ids"][0]
    details = open_form(desktop, "assets.details", selected=[entry])
    assert "Capitalized purchase price $125.00" in details["detail"]
    assert "Posted book value through this entry $125.00" in details["detail"]
    submit(desktop, details, fair_market_value="150", tax_basis="0")
    revised = open_form(desktop, "assets.details", selected=[entry])
    fields = {item["key"]: item["value"] for item in revised["fields"]}
    assert fields == {"original_cost": "", "tax_basis": "0.00", "fair_market_value": "150.00"}

    position = submit(desktop, open_form(desktop, "reports.run", mode="financial_position"), end=when)
    assert position["title"] == "Financial Position"
    assert ["Assets", "Tangible Asset", "Computer", "$125.00"] in position["table"]["rows"]
    assert not desktop.service.business.name()

    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    domain = add_account(desktop, "Existing Domain", kind="Intangible Asset")
    note = tmp_path / "transfer.txt"
    note.write_text("Registration transferred to Studio", "utf-8")
    owner_contribution = open_form(desktop, "assets.owner_contribution", account=domain)
    contribution = submit(desktop, owner_contribution, treatment="asset")
    received = submit(desktop, contribution, date=when, amount="40", original_cost="20", receipt=str(note))
    assert received["account"] == domain
    assert desktop.service.list_attachments(received["ledger"]["ids"][0])[0].file_name == "transfer.txt"
    equity = open_form(desktop, "reports.run", mode="owner_equity")
    summary = submit(desktop, equity, start=when, end=when)
    assert ["Non-Cash Contributions", "$40.00"] in summary["table"]["rows"]

    dispatch(desktop, "files.undo")
    assert desktop.service.get_account(domain).balance == 0
    assert not desktop.service.transactions(domain)

    expensed = submit(desktop, owner_contribution, treatment="expense")
    assert "reimburse" not in {item["key"] for item in expensed["fields"]}
    tax_review = next(key for key, name, _ in desktop.service.business.category_roles() if name == "Startup Costs")
    with raises(ValueError, match="operating expense category"):
        submit(desktop, expensed, date=when, amount="20", payee="Owner", category=str(tax_review))

    category = next(key for key, name, _ in desktop.service.business.category_roles() if name == "Hosting and Domains")
    submit(desktop, expensed, date=when, amount="20", payee="Owner", category=str(category))
    assert desktop.service.business.profit_and_loss(date.fromisoformat(when), date.fromisoformat(when)).summary.net == -2_000
    summary = submit(desktop, equity, start=when, end=when)
    assert ["Owner-Funded Expenses", "$20.00"] in summary["table"]["rows"]


@parametrize("reimburse", [False, True])
def test_owner_paid_prepaid_expense_schedules_and_reverses_allocations(desktop, tmp_path, reimburse):
    finance = desktop.service
    business = finance.business
    business.configure("Studio")
    category = next(key for key, name, _ in business.category_roles() if name == "Hosting and Domains")
    expense = open_form(desktop, "manage.owner_expense")
    fields = {item["key"]: item for item in expense["fields"]}
    assert fields["prepaid"]["value"] is False
    assert fields["coverage_months"]["visible_when"] == "prepaid"
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Two years of registration", encoding="utf-8")

    paid_on = date(2024, 2, 29)
    march = date(2024, 3, 31)
    april = date(2024, 4, 30)
    recorded = submit(desktop, expense, date=str(paid_on), coverage_start="2024-03-01", coverage_months="24",
        payee="Registrar", amount="73.01", category=str(category), prepaid=True, receipt=str(receipt),
        reimburse=reimburse)
    assert recorded["title"] == "Prepaid Expense Recorded"
    accounts = {account.name: account for account in finance.list_accounts()}
    account = accounts["Prepaid Expenses"]
    purchase, = finance.transactions(accounts["Journal Adjustments"].id)
    assert purchase.payee == "Registrar"
    assert finance.transactions(account.id)[0].payee == "Registrar"
    assert finance.list_attachments(purchase.id)[0].file_name == "receipt.txt"
    assert account.balance == 7301
    if reimburse:
        assert accounts["Owner Reimbursements"].balance == -7301
    else:
        assert business.equity_account_balances()[0][2] == 7301
        assert ("Non-Cash Contributions", "$73.01") in business.owner_equity(paid_on, april)[0].rows

    with raises(ValueError, match="must keep an expense or tax review role"):
        business.set_category_roles({category: "income"})

    connection = desktop.database.connection
    total, first, last, count = connection.execute("""SELECT SUM(amount), MIN(posting_date), MAX(posting_date),
        COUNT(*) FROM prepaid_expense_allocations WHERE purchase_id = ?""", (purchase.id,)).fetchone()
    assert (total, first, last, count) == (7301, str(march), "2026-02-28", 24)
    assert business.profit_and_loss(paid_on, april).summary.spending == 0
    lock = submit(desktop, open_form(desktop, "controls.lock"), start="2024-04-01", end=str(april), reason="Closed")
    assert lock["title"] == "Review Before Locking"
    assert [(row[0], row[2]) for row in lock["table"]["rows"]] == [
        ("Prepaid expense due", str(march)), ("Prepaid expense due", str(april)),
    ]

    with connection.atomic():
        period = lock_period(connection, april, april, "Closed")

    date_form = open_form(desktop, "manage.post_prepaid_expenses")
    preview = submit(desktop, date_form, through=str(april))
    purchase_label = f"#{purchase.id} · {purchase.memo}"
    assert preview["table"]["rows"] == [
        [str(march), "Registrar", "Hosting and Domains", "$3.10", purchase_label],
        [str(april), "Registrar", "Hosting and Domains", "$3.00", purchase_label],
    ]
    with raises(ValueError, match="locked period"):
        submit(desktop, preview)

    assert finance.get_account(account.id).balance == 7301
    assert business.profit_and_loss(paid_on, april).summary.spending == 0
    with connection.atomic():
        reopen_period(connection, period, "Correct period")

    preview = submit(desktop, date_form, through=str(april))
    assert submit(desktop, preview)["detail"] == "Posted 2 allocations."
    assert finance.get_account(account.id).balance == 6691
    assert business.profit_and_loss(paid_on, april).summary.spending == 610
    assert business.cash_basis_profit_and_loss(paid_on, april).summary.spending == 610
    assert not [row for row in business.month_end_review(paid_on, april).rows if row[0] == "Prepaid expense due"]
    assert submit(desktop, date_form, through=str(april))["kind"] == "notice"

    reversal = open_form(desktop, "adjustments.reverse")
    choices = reversal["fields"][0]["options"]
    assert [item["value"] for item in choices] == [str(purchase.id)]
    submit(desktop, reversal, date=str(april), memo="Correct registration")
    assert finance.get_account(account.id).balance == 0
    assert business.profit_and_loss(paid_on, april).summary.spending == 0
    assert business.cash_basis_profit_and_loss(paid_on, april).summary.spending == 0
    if not reimburse:
        assert ("Non-Cash Contributions", "$0.00") in business.owner_equity(paid_on, april)[0].rows

    assert submit(desktop, date_form, through="2024-05-31")["kind"] == "notice"


def test_prepaid_expense_correction_preserves_later_posted_balances(desktop):
    finance = desktop.service
    business = finance.business
    business.configure("Studio")
    category = next(key for key, name, _ in business.category_roles() if name == "Hosting and Domains")
    january = date(2024, 1, 1)
    february = date(2024, 2, 1)
    cutoff = date(2024, 2, 29)
    prepaid_expenses.record_owner_paid(business, january, "Registrar", 1000, category, "February coverage",
        start=february, months=1)
    assert prepaid_expenses.post_due(business, cutoff) == 1
    extra_purchase = prepaid_expenses.record_owner_paid(business, january, "Registrar", 1500, category,
        "January coverage", start=january, months=1)
    account = next(item.id for item in finance.list_accounts() if item.name == "Prepaid Expenses")
    duplicate = finance.add_transaction(account, february, "Registrar", -1500, "Hosting and Domains")
    assert finance.get_account(account).balance == 0

    with raises(ValueError, match="would fall below zero on 2024-02-01"):
        prepaid_expenses.post_due(business, cutoff)

    with raises(ValueError, match="would fall below zero on 2024-02-29"):
        adjustments.reverse(business, extra_purchase, cutoff, "Correct prepayment")

    assert finance.get_account(account).balance == 0
    assert [row["purchase_id"] for row in prepaid_expenses.due(business, cutoff)] == [extra_purchase]
    finance.delete_transaction(duplicate)
    assert prepaid_expenses.post_due(business, cutoff) == 1
    assert finance.get_account(account).balance == 0


def test_asset_details_follow_linked_rows_and_reject_stale_valuation_edits(desktop):
    from asterling_finance.assets import AssetValuation

    bank = add_account(desktop, "Bank")
    asset = add_account(desktop, "Computer", "30", "Tangible Asset")
    when = date(2026, 2, 1)
    sale = desktop.service.assets.record(asset, when, "sale", 4_000, settlement_account_id=bank)
    receipt = desktop.service.transaction_splits(sale)[0].counterpart_id
    ledger = dispatch(desktop, "dashboard", account=bank)["ledger"]
    assert ledger["details"][0]["asset_transaction"]
    assert not ledger["details"][0]["can_split"]
    detail = open_form(desktop, "ledger.edit_transaction", transaction=receipt)
    assert detail["action"] == "assets.details"
    with closing(Database(desktop.database.path)) as other:
        FinanceService(other).assets.set_valuation(sale, AssetValuation(fair_market_value=4_500))

    with raises(ValueError, match="Another window changed"):
        submit(desktop, detail, fair_market_value="50")

    assert desktop.service.assets.details(receipt).valuation == AssetValuation(fair_market_value=4_500)
    zero = desktop.service.assets.record(asset, when, "contribution", 0)
    edit = open_form(desktop, "ledger.edit_transaction", transaction=zero)
    assert not {"transfer", "apply"} & {item["key"] for item in edit["fields"]}
    submit(desktop, edit, memo="Included at zero book value")
    assert desktop.service.get_transaction(zero).memo == "Included at zero book value"


def test_personal_books_start_with_editable_household_categories(desktop):
    bank = add_account(desktop, "Bank")
    choices = dispatch(desktop, "dashboard")["ledger"]["categories"]
    assert {"Groceries", "Housing", "Salary", "Transfer", "Utilities"} <= set(choices)
    assert not {"Owner Contributions", "Owner Draws", "App Sales"}.intersection(choices)
    assert all(role is None for _, _, role in desktop.service.business.category_roles())
    editor = open_form(desktop, "ledger.new_transaction", account=bank)
    category = next(field for field in editor["fields"] if field["key"] == "category")
    assert [item["value"] for item in category["options"]] == choices
    inventory = open_form(desktop, "manage.classifications")
    assert [row[1] for row in inventory["table"]["rows"]] == choices

    desktop.service.rename_classification("Category", "Housing", "Rent")
    desktop.service.delete_classification("Category", "Dining")
    path = desktop.database.path
    desktop.close()
    desktop.open(path)
    choices = desktop.service.list_categories(include_system=False)
    assert "Rent" in choices and "Housing" not in choices and "Dining" not in choices

    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    choices = dispatch(desktop, "ledger", account=bank)["ledger"]["categories"]
    assert {"Rent", "Owner Contributions", "Owner Draws", "App Sales"} <= set(choices)


def test_ledger_category_refresh_tracks_edits_undo_and_other_windows(desktop):
    bank = add_account(desktop, "Bank")

    def categories():
        return dispatch(desktop, "ledger", account=bank)["ledger"]["categories"]

    desktop.service.add_category("Pets")
    with patch.object(desktop.service, "list_categories", wraps=desktop.service.list_categories) as lookup:
        categories().clear()
        assert "Pets" in categories()
        lookup.assert_called_once_with()

    with desktop.edit():
        desktop.service.add_category("Garden")

    assert "Garden" in categories()
    dispatch(desktop, "files.undo")
    assert "Garden" not in categories()

    with closing(Database(desktop.database.path)) as other:
        FinanceService(other).add_category("Bike")

    assert "Bike" in categories()
    with raises(RuntimeError), desktop.database.connection.atomic():
        desktop.service.add_category("Temporary")
        assert "Temporary" in categories()
        raise RuntimeError("Roll back")

    assert "Temporary" not in categories()


def test_personal_journal_uses_register_categories_without_business_setup(desktop):
    for action in ("manage.roles", "manage.marketplace", "manage.owner_expense"):
        with raises(ValueError, match="Configure a business"):
            open_form(desktop, action)

    bank = add_account(desktop, "Bank", "50")
    transaction_id = desktop.service.add_transaction(bank, date(2026, 2, 2), "Store", -1500, "Groceries")
    desktop.service.add_transaction(bank, date(2026, 2, 3), "Unknown", -500, "Uncategorized")
    query = open_form(desktop, "reports.run", mode="journal")
    report = submit(desktop, query, start="2026-02-01", end="2026-02-28", opening=True)
    assert report["title"] == "General Journal"
    assert report["table"]["ids"][:4] == [None, None, transaction_id, transaction_id]
    assert report["table"]["rows"][2][3:7] == ["Bank", "Asset", "", "$15.00"]
    assert report["table"]["rows"][3][3:7] == ["Groceries", "Category", "$15.00", ""]
    assert report["table"]["rows"][5][3:5] == ["Uncategorized", "Review"]
    assert dispatch(desktop, "ledger.reveal", transaction=transaction_id)["account"] == bank


def test_journal_title_and_postings_use_the_same_business_snapshot(desktop, monkeypatch):
    bank = add_account(desktop, "Bank")
    desktop.service.add_transaction(bank, date(2026, 2, 2), "Owner", 500, "Owner Contributions")
    query = open_form(desktop, "reports.run", mode="journal")
    original_name = desktop.service.business.name
    with closing(Database(desktop.database.path)) as other:
        other_business = FinanceService(other).business

        def enable_business_after_read():
            name = original_name()
            if other_business.name() is None:
                other_business.configure("Studio")
                category_id = next(key for key, label, _ in other_business.category_roles()
                    if label == "Owner Contributions")
                other_business.set_category_roles({category_id: "owner_equity"})

            return name

        monkeypatch.setattr(desktop.service.business, "name", enable_business_after_read)
        report = submit(desktop, query, start="2026-02-01", end="2026-02-28")
        assert report["title"] == "General Journal"
        assert report["table"]["rows"][1][3:7] == ["Owner Contributions", "Category", "", "$5.00"]
        report = submit(desktop, query, start="2026-02-01", end="2026-02-28")
        assert report["title"] == "Studio · General Journal"
        assert report["table"]["rows"][1][3:7] == ["Owner Capital", "Equity", "", "$5.00"]


def test_personal_asset_workflows_post_equity_and_depreciation(desktop):
    asset = add_account(desktop, "Computer", kind="Tangible Asset")
    picker = open_form(desktop, "assets.record", account=asset)
    options = {item["value"]: item["label"] for item in picker["fields"][0]["options"]}
    assert options["contribution"] == "Add Existing Asset"
    assert options["owner_draw"] == "Remove Asset"
    added = submit(desktop, picker, activity="contribution")
    submit(desktop, added, date="2026-02-01", amount="100")
    depreciated = submit(desktop, picker, activity="depreciation")
    submit(desktop, depreciated, date="2026-02-02", amount="10")
    removed = submit(desktop, picker, activity="owner_draw")
    submit(desktop, removed, date="2026-02-03", amount="90")
    report = submit(desktop, open_form(desktop, "reports.run", mode="journal"), start="2026-02-01", end="2026-02-28")
    assert [row[2] for row in report["table"]["rows"][::2]] == [
        "Existing Asset Added", "Depreciation", "Asset Removed",
    ]
    assert [row[3:7] for row in report["table"]["rows"][1::2]] == [
        ["Personal Equity", "Equity", "", "$100.00"],
        ["Depreciation", "Expense", "$10.00", ""],
        ["Personal Equity", "Equity", "$90.00", ""],
    ]


def test_general_journal_reports_opening_entries_and_reveals_posted_sources(desktop, tmp_path):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    bank = add_account(desktop, "Bank", "50")
    fund = submit(desktop, open_form(desktop, "ledger.new_transaction", account=bank), date="2026-02-02",
        payee="Owner", category="Owner Contributions", credit="100")
    transaction_id = fund["saved_transaction_id"]
    query = open_form(desktop, "reports.run", mode="journal")
    report = submit(desktop, query, start="2026-02-01", end="2026-02-28", opening=True)
    assert report["title"] == "Studio · General Journal"
    assert report["table"]["action"] == "equity.entry"
    assert report["table"]["ids"] == [None, None, transaction_id, transaction_id]
    assert report["table"]["rows"][3][3:7] == ["Owner Capital", "Equity", "", "$100.00"]
    export = tmp_path / "journal.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(export))
    assert "Description,Account,Type,Debit,Credit" in export.read_text("utf-8")
    assert dispatch(desktop, "ledger.reveal", transaction=transaction_id)["account"] == bank
    equity = open_form(desktop, "reports.run", mode="owner_equity")
    summary = submit(desktop, equity, start="2026-03-01", end="2026-03-31")
    assert "Opening Owner Capital $100.00" in summary["detail"]
    assert "Closing Owner Capital $100.00" in summary["detail"]

    dispatch(desktop, "files.undo")
    report = submit(desktop, query, start="2026-02-01", end="2026-02-28")
    assert not report["table"]["rows"]

    savings = add_account(desktop, "Savings", kind="Savings")
    group = desktop.service.create_transfer(bank, savings, date(2026, 2, 3), 500)
    report = submit(desktop, query, start="2026-02-01", end="2026-02-28")
    source, destination = report["table"]["ids"]
    assert destination == desktop.service.transfer_entry_id(group, savings)
    assert [row[-1] for row in report["table"]["rows"]] == [str(source), str(source)]
    assert dispatch(desktop, "ledger.reveal", transaction=destination)["account"] == savings


def test_account_creation_offers_equity_only_for_business_books(desktop):
    setup = open_form(desktop, "ledger.account")
    assert [option["value"] for option in setup["fields"][1]["options"]] == [
        "Checking", "Savings", "Credit Card", "Loan", "Cash", "Other", "Tangible Asset", "Intangible Asset",
    ]
    balance = next(spec for spec in setup["fields"] if spec["key"] == "balance")
    assert balance["hint"]["field"] == "type"
    assert set(balance["hint"]["messages"]) == {"Credit Card", "Loan"}

    with raises(ValueError, match="Configure a business"):
        dispatch(desktop, "ledger.account", values={"name": "Partner Capital", "type": "Equity"})

    desktop.service.business.configure("Studio")
    setup = open_form(desktop, "ledger.account")
    assert any(option["value"] == "Equity" for option in setup["fields"][1]["options"])
    balance = next(spec for spec in setup["fields"] if spec["key"] == "balance")
    assert set(balance["hint"]["messages"]) == {
        "Credit Card", "Loan", "Current Liability", "Sales Tax Payable", "Accounts Payable",
    }
    for spec in setup["fields"][2:]:
        assert spec["visible_when"] == "type" and "Equity" not in spec["visible_values"]

    capital = submit(desktop, setup, name="Partner Capital", type="Equity", balance="123", setup="file")
    assert capital["title"] == "Partner Capital" and capital["posted_balance"] == "$0.00"
    assert not desktop.service.list_accounts()
    bank = add_account(desktop, "Bank")
    editor = open_form(desktop, "ledger.account", account=bank, editing=True)
    assert not any(option["value"] == "Equity" for option in editor["fields"][1]["options"])


def test_archived_account_blocks_new_entries_and_restore_preselects_the_requested_account(desktop):
    first = add_account(desktop, "First")
    second = add_account(desktop, "Second")
    new = open_form(desktop, "ledger.new_transaction", account=second)
    for account in (first, second):
        desktop.service.set_account_archived(account, True)

    with raises(ValueError, match="Restore this account"):
        open_form(desktop, "ledger.new_transaction", account=second)

    with raises(ValueError, match="Restore this account"):
        submit(desktop, new, date="2026-02-10", payee="Deposit", credit="5")

    assert not desktop.service.transactions(second)
    edit = open_form(desktop, "ledger.account", account=second, editing=True)
    edited = submit(desktop, edit, name="Renamed")
    assert edited["account"] == second
    assert [(item["name"], item["type"]) for item in edited["accounts"]] == [("Renamed", "Checking · Archived")]

    restore = open_form(desktop, "ledger.archive", account=second, restore=True)
    assert restore["fields"][0]["value"] == str(second)
    submit(desktop, restore)
    submit(desktop, new, date="2026-02-10", payee="Deposit", credit="5")
    assert desktop.service.get_account(second).balance == 500


def test_contribution_guide_only_offers_available_workflows(desktop):
    business = desktop.service.business
    business.configure("Studio", seed_categories=False)
    owner = dispatch(desktop, "equity.register", equity=1)
    cash_button = next(button for button in owner["buttons"] if button["action"] == "equity.cash")
    assert not cash_button["enabled"]
    with raises(ValueError, match="Add a cash, bank, or noncash asset account"):
        open_form(desktop, "assets.owner_contribution")

    add_account(desktop, "Bank")
    treatment = open_form(desktop, "assets.owner_contribution")["fields"][0]
    assert treatment["value"] == "cash"
    assert [option["value"] for option in treatment["options"]] == ["cash"]
    add_account(desktop, "Laptop", kind="Tangible Asset")
    business.configure("Studio")
    treatment = open_form(desktop, "assets.owner_contribution")["fields"][0]
    assert [option["value"] for option in treatment["options"]] == ["cash", "asset", "tracked", "expense"]


def test_tracked_asset_register_groups_events_and_reveals_ledger(desktop):
    bank = add_account(desktop, "Checking", "100")
    equipment = add_account(desktop, "Computers", kind="Tangible Asset")
    acquired = date.today()
    purchase = desktop.service.add_transaction(bank, acquired, "Laptop", -2_500, "Equipment")
    link = open_form(desktop, "property.acquire", link=True, transaction=purchase, account=bank)
    register = submit(desktop, link, name="Laptop\nLoaner", asset_account=str(equipment), classification="Computers",
        description="Portable\ncomputer", manufacturer="Dell", model="Latitude", notes="Internal equipment notes")
    asset = next(identity for identity in register["table"]["ids"] if identity and identity > 0)
    assert register["title"] == "Computers · Assets"
    assert register["table"]["headers"][:3] == ["Asset / Event", "Book Value", "Account"]
    assert register["table"]["rows"][0][1:3] == ["$25.00", "Computers"]
    assert [row[0].strip() for row in register["table"]["rows"]] == ["Laptop Loaner", "Acquisition"]
    assert register["table"]["asset_summaries"] == {str(asset): "Portable computer · Dell Latitude"}
    assert desktop.service.get_account(bank).balance == 7_500

    collapsed = dispatch(desktop, "property.toggle", transaction=asset)
    assert collapsed["table"]["ids"] == [asset]
    assert collapsed["table"]["asset_summaries"] == register["table"]["asset_summaries"]
    assert collapsed["selected_row"] == asset
    assert collapsed["expanded_asset"] is None
    assert collapsed["expanded_asset_name"] is None
    expanded = dispatch(desktop, "property.toggle", transaction=asset)
    assert expanded["selected_row"] == expanded["expanded_asset"] == asset
    assert expanded["expanded_asset_name"] == "Laptop Loaner"
    sections = {item["action"]: item["section"] for item in expanded["buttons"] if "section" in item}
    assert sections == {"property.edit": 0, "property.advanced": 0, "property.activity": 1, "property.dispose": 2,
        "property.unregister": 2}
    edit = open_form(desktop, "property.edit", asset=asset)
    fields = {item["key"]: item["value"] for item in edit["fields"]}
    assert fields["name"] == "Laptop\nLoaner"
    assert fields["notes"] == "Internal equipment notes"
    transaction_row = next(identity for identity in expanded["table"]["ids"] if identity and identity < 0)
    ledger = dispatch(desktop, "property.toggle", transaction=transaction_row)
    event = desktop.service.property.snapshot(asset).events[0]
    assert transaction_row == -event.id
    assert ledger["reveal"] == event.transaction_id
    related = dispatch(desktop, "property.related", transaction=purchase)
    assert asset in related["table"]["ids"]
    assert related["title"] == "Related Assets"
    assert "property.acquire" not in related["navigation_actions"]
    assert "property.register" in related["navigation_actions"]
    filter_form = open_form(desktop, "property.filter")
    unchanged = submit(desktop, filter_form, classification="  ")
    assert asset in unchanged["table"]["ids"]
    assert all(item["action"] != "property.reset_filters" for item in unchanged["buttons"])
    filtered = submit(desktop, open_form(desktop, "property.filter"), end="2000-01-01", query="unmatched")
    assert filtered["table"]["ids"] == []
    assert "No assets match" in filtered["detail"]
    reset = next(item for item in filtered["buttons"] if item["action"] == "property.reset_filters")
    restored = dispatch(desktop, reset["action"], **reset["context"])
    assert restored["table"] == related["table"]
    assert restored["detail"] == related["detail"]


def test_delete_asset_transfer_offers_link_and_can_remove_the_purchase(desktop, tmp_path):
    bank = add_account(desktop, "Checking", "100")
    equipment = add_account(desktop, "Computers", kind="Tangible Asset")
    service = desktop.service
    asset = service.property.acquire("Laptop", date.today(), "purchase", 2_500,
        account_id=equipment, settlement_account_id=bank)
    payment, = service.transactions(bank)
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Laptop receipt")
    service.add_attachment(payment.id, receipt)

    warning = dispatch(desktop, "ledger.delete_transactions", selected=[payment.id], account=bank)
    assert warning["kind"] == "notice"
    assert warning["title"] == "Linked Asset Activity"
    review, remove = warning["buttons"]
    assert review["title"] == "View Linked Assets"
    related = dispatch(desktop, review["action"], **review["context"])
    assert related["expanded_asset"] == asset
    assert related["expanded_asset_name"] == "Laptop"

    form = open_form(desktop, remove["action"], **remove["context"])
    assert form["title"] == "Remove Asset"
    assert form["destructive"] is True
    assert {item["key"]: item["value"] for item in form["fields"]} == {"delete_postings": False}
    assert submit(desktop, form, delete_postings=True)["kind"] == "refresh"
    assert not service.property.snapshots()
    assert not service.transactions(bank) and not service.transactions(equipment)
    assert not service.list_attachments(payment.id)
    assert service.get_account(bank).balance == 10_000
    assert service.get_account(equipment).balance == 0

    dispatch(desktop, "files.undo")
    assert desktop.service.property.snapshot(asset).asset.name == "Laptop"
    assert desktop.service.get_account(bank).balance == 7_500
    assert desktop.service.get_account(equipment).balance == 2_500
    assert desktop.service.list_attachments(payment.id)[0].file_name == "receipt.txt"


def test_delete_split_counterpart_links_to_assets_on_the_shared_receipt(desktop):
    bank = add_account(desktop, "Checking", "100")
    equipment = add_account(desktop, "Computers", kind="Tangible Asset")
    service = desktop.service
    purchase = service.add_transaction(bank, date.today(), "Supplies store", -3_000, "Office Supplies")
    service.set_transaction_splits(purchase, (
        TransactionSplit("Office Supplies", -1_000), TransactionSplit("Transfer", -2_000, equipment)))
    _, unrelated = service.transaction_splits(purchase)
    asset = service.property.acquire("Lamp", date.today(), "purchase", 1_000,
        transaction_id=purchase, split_index=0)

    assert service.property.for_transaction(unrelated.counterpart_id) == ()
    warning = dispatch(desktop, "ledger.delete_transactions", selected=[unrelated.counterpart_id])
    review, remove = warning["buttons"]
    assert dispatch(desktop, review["action"], **review["context"])["expanded_asset"] == asset
    form = open_form(desktop, remove["action"], **remove["context"])
    assert not form["fields"]
    with raises(ValueError, match="can’t be removed with the asset"):
        submit(desktop, form, delete_postings=True)

    assert service.property.snapshot(asset).asset.name == "Lamp"
    submit(desktop, form)
    assert not service.property.snapshots()
    assert service.transaction_splits(purchase)[1] == unrelated
    assert service.get_account(bank).balance == 7_000
    assert service.get_account(equipment).balance == 2_000


def test_delete_confirmation_warns_only_for_cross_account_links(desktop):
    bank = add_account(desktop, "Checking", "100")
    savings = add_account(desktop, "Savings")
    service = desktop.service
    when = date.today()
    local = service.add_transaction(bank, when, "Store", -1_000, "Supplies")
    service.set_transaction_splits(local, (TransactionSplit("Supplies", -600), TransactionSplit("Food", -400)))
    group = service.create_transfer(bank, savings, when, 500)
    transfer = service.transfer_entry_id(group, bank)
    split = service.add_transaction(bank, when, "Purchase and transfer", -1_000, "Supplies")
    service.set_transaction_splits(split, (
        TransactionSplit("Supplies", -600), TransactionSplit("", -400, account_id=savings),
    ))

    confirmation = open_form(desktop, "ledger.delete_transactions", selected=[local], account=bank)
    assert confirmation["detail"] == "Delete the selected transaction?"
    assert confirmation["destructive"]
    for selected in ([local, transfer], [split]):
        confirmation = open_form(desktop, "ledger.delete_transactions", selected=selected, account=bank)
        assert "also affects other accounts" in confirmation["detail"]


def test_delete_confirmation_uses_current_equity_postings(desktop):
    service = desktop.service
    service.business.configure("Studio")
    bank = add_account(desktop, "Bank")
    partner = service.business.save_equity_account("Partner Capital")
    when = date.today()
    deposit = service.add_transaction(bank, when, "Funding", 1_000, "Owner Contributions")
    confirmation = open_form(desktop, "ledger.delete_transactions", selected=[deposit], account=bank)
    assert "also affects other accounts" in confirmation["detail"]

    service.business.assign_equity_account(deposit, partner)
    service.update_transaction(deposit, when, "Funding", 1_000, "Service Revenue")
    confirmation = open_form(desktop, "ledger.delete_transactions", selected=[deposit], account=bank)
    assert confirmation["detail"] == "Delete the selected transaction?"


def test_delete_confirmation_cannot_delete_a_reused_transaction_id(desktop):
    bank = add_account(desktop, "Checking", "100")
    service = desktop.service
    when = date.today()
    original = service.add_transaction(bank, when, "Original", -1_000, "Supplies")
    confirmation = open_form(desktop, "ledger.delete_transactions", selected=[original])
    with desktop.edit():
        service.delete_transaction(original)
        replacement = service.add_transaction(bank, when, "Replacement", -2_000, "Supplies")

    assert replacement == original
    with raises(ValueError, match="book changed while this form was open"):
        submit(desktop, confirmation)

    assert service.get_transaction(replacement).payee == "Replacement"
    submit(desktop, open_form(desktop, "ledger.delete_transactions", selected=[replacement]))
    assert not service.transactions(bank)


def test_bulk_delete_review_shows_linked_assets_and_their_later_activity(desktop):
    bank = add_account(desktop, "Checking", "100")
    service = desktop.service
    registry = service.property
    today = date.today()
    first, second, unrelated = [registry.acquire(name, today, "purchase", 2_500, settlement_account_id=bank,
        category="Supplies") for name in ("Camera", "Tripod", "Microphone")]
    selected = [registry.snapshot(asset).events[0].transaction_id for asset in (first, second)]
    tomorrow = today + timedelta(days=1)
    registry.activity(second, tomorrow, "note", memo="Later note")

    warning = dispatch(desktop, "ledger.delete_transactions", selected=selected)
    review, = warning["buttons"]
    related = dispatch(desktop, review["action"], **review["context"])
    assert set(related["table"]["ids"]) == {first, second}
    assert unrelated not in related["table"]["ids"]
    expanded = dispatch(desktop, "property.toggle", transaction=second)
    assert any(row[3] == "Later note" and row[4] == str(tomorrow) for row in expanded["table"]["rows"])
    assert len(service.transactions(bank)) == 3


def test_new_asset_in_empty_book_offers_only_available_methods(desktop):
    empty = dispatch(desktop, "property.register", global_register=True)
    assert "No tracked assets" in empty["detail"]
    new_asset = next(item for item in empty["buttons"] if item["action"] == "property.acquire")
    setup = open_form(desktop, new_asset["action"], **new_asset["context"])
    assert "first create a payment account" in setup["detail"]
    assert setup["fields"][0]["options"] == [{"value": "opening", "label": "Previously owned property"}]


def test_owner_paid_purchase_distinguishes_capitalization_from_expensing(desktop):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    bank = add_account(desktop, "Checking", "300")
    computers = add_account(desktop, "Computers", kind="Tangible Asset")
    service = desktop.service
    equity = service.business.save_equity_account("Partner Capital")
    service.add_category("Equipment Expense")
    category = next(key for key, name, _ in service.business.category_roles() if name == "Equipment Expense")
    service.business.set_category_roles({category: "expense"})

    setup = open_form(desktop, "property.acquire", equity=equity)
    owner_paid = submit(desktop, setup, method="owner_paid")
    fields = {spec["key"]: spec for spec in owner_paid["fields"]}
    assert list(fields)[:2] == ["name", "serial"]
    assert "visible_when" not in fields["serial"]
    treatment = fields["asset_account"]
    assert treatment["options"] == [{"value": "", "label": "Expense purchase · no asset account"},
        {"value": str(computers), "label": "Capitalize in Computers"}]
    assert "zero book value" in treatment["hint"]["messages"][""]
    assert "book value in Computers" in treatment["hint"]["messages"][str(computers)]
    expense = fields["category"]
    assert (expense["visible_when"], expense["visible_value"]) == ("asset_account", "")
    assert any(option["value"] == "Equipment Expense" for option in expense["options"])
    assert "settlement" not in fields

    when = date.today()
    capitalized = submit(desktop, owner_paid, name="Desktop computer", date=str(when), amount="900",
        asset_account=str(computers), category="Equipment Expense", serial="CAP-1234")
    asset = service.property.snapshot(capitalized["expanded_asset"])
    assert (asset.asset.treatment, asset.account_id, asset.book_value) == ("capitalized", computers, 90_000)
    assert asset.asset.serial == "CAP-1234"
    assert service.business.profit_and_loss(when, when).summary.net == 0

    owner_paid = submit(desktop, open_form(desktop, "property.acquire", equity=equity), method="owner_paid")
    expensed = submit(desktop, owner_paid, name="Used laptop", date=str(when), amount="120",
        category="Equipment Expense", serial="EXP-1234")
    asset = service.property.snapshot(expensed["expanded_asset"])
    assert (asset.asset.treatment, asset.account_id, asset.book_value) == ("expensed", None, 0)
    assert asset.asset.serial == "EXP-1234"
    assert service.get_account(computers).balance == 90_000
    assert service.get_account(bank).balance == 30_000
    balances = {account: balance for account, _, balance in service.business.equity_account_balances()}
    assert balances[equity] == 102_000
    assert service.business.profit_and_loss(when, when).summary.net == -12_000


def test_owner_paid_purchase_offers_only_supported_treatments(desktop):
    desktop.service.business.configure("Studio", seed_categories=False)
    setup = open_form(desktop, "property.acquire")
    assert "owner_paid" not in {option["value"] for option in setup["fields"][0]["options"]}

    equipment = add_account(desktop, "Equipment", kind="Tangible Asset")
    owner_paid = submit(desktop, open_form(desktop, "property.acquire"), method="owner_paid")
    fields = {item["key"]: item for item in owner_paid["fields"]}
    assert "category" not in fields
    assert fields["asset_account"]["options"] == [
        {"value": "", "label": "Choose account"}, {"value": str(equipment), "label": "Capitalize in Equipment"}]
    response = submit(desktop, owner_paid, asset_account=str(equipment), name="Notebook", amount="100")
    assert response["expanded_asset_name"] == "Notebook"


def test_record_as_asset_describes_the_treatment_of_a_preposted_transfer(desktop):
    bank = add_account(desktop, "Checking", "100")
    equipment = add_account(desktop, "Equipment", kind="Tangible Asset")
    savings = add_account(desktop, "Savings", kind="Savings")
    service = desktop.service
    group = service.create_transfer(bank, equipment, date.today(), 2_500)
    payment = service.transfer_entry_id(group, bank)
    form = open_form(desktop, "property.acquire", link=True, transaction=payment)
    treatment = next(item for item in form["fields"] if item["key"] == "asset_account")
    assert treatment["options"] == [{"value": str(equipment), "label": "Already capitalized in Equipment"}]
    assert "existing ledger entry" in treatment["hint"]
    acquired = submit(desktop, form, name="Camera")
    assert acquired["expanded_asset_name"] == "Camera"
    assert service.get_account(equipment).balance == 2_500
    assert service.get_account(bank).balance == 7_500

    cash_transfer = service.create_transfer(bank, savings, date.today(), 1_000)
    payment = service.transfer_entry_id(cash_transfer, bank)
    with raises(ValueError, match="Choose a posted addition"):
        dispatch(desktop, "property.acquire", link=True, transaction=payment)


def test_split_asset_workflows_use_the_chosen_allocation(desktop):
    bank = add_account(desktop, "Checking", "300")
    equipment = add_account(desktop, "Equipment", kind="Tangible Asset")
    service = desktop.service
    today = date.today()
    receipt = service.add_transaction(bank, today, "Supplier", -10_000, "Supplies")
    service.set_transaction_splits(receipt, (TransactionSplit("Repairs and Maintenance", -300),
        TransactionSplit("Equipment Expense", -700), TransactionSplit("Transfer", -9_000, equipment)))

    choice = open_form(desktop, "property.acquire", link=True, transaction=receipt)
    details = submit(desktop, choice, split_index="2")
    assert "Equipment · $90.00" in details["detail"]
    assert next(spec["value"] for spec in details["fields"] if spec["key"] == "amount") == "90.00"
    assert not {"split_index", "asset_account"}.intersection(spec["key"] for spec in details["fields"])
    back = details["buttons"][0]
    assert open_form(desktop, back["action"], **back["context"])["fields"] == choice["fields"]
    register = submit(desktop, details, name="Camera")
    asset = register["expanded_asset"]
    snapshot = service.property.snapshot(asset)
    assert snapshot.account_id == equipment
    assert snapshot.cost == 9_000

    for index, amount in ((0, "3.00"), (1, "7.00")):
        options = open_form(desktop, "property.link_activity", transaction=receipt)
        choice = submit(desktop, options, asset=str(asset), activity="repair")
        assert [option["value"] for option in choice["fields"][0]["options"]] == ["0", "1"]
        details = submit(desktop, choice, split_index=str(index))
        assert next(spec["value"] for spec in details["fields"] if spec["key"] == "amount") == amount
        register = submit(desktop, details)

    events = [row_id for row_id in register["table"]["ids"] if row_id is not None and row_id < 0]
    assert len(set(events)) == len(events) == 3
    assert all(dispatch(desktop, "property.toggle", transaction=row_id)["reveal"] == receipt for row_id in events)


def test_asset_register_recovers_after_its_account_changes(desktop):
    equipment = add_account(desktop, "Equipment", kind="Tangible Asset")
    register = dispatch(desktop, "property.register", account=str(equipment))
    assert register["title"] == "Equipment · Assets"
    with closing(Database(desktop.database.path, initialize=False)) as connection:
        other_window = FinanceService(connection)
        other_window.set_account_archived(equipment, True)
        archived = dispatch(desktop, "property.return")
        assert "property.acquire" not in archived["navigation_actions"]
        other_window.delete_account(equipment)

    restored = dispatch(desktop, "property.transactions", account=equipment)
    assert restored["title"] == "Asset Register"
    assert "property.acquire" in restored["navigation_actions"]


def test_historical_asset_register_keeps_its_scope_after_a_future_transfer(desktop):
    source = add_account(desktop, "Equipment", kind="Tangible Asset")
    destination = add_account(desktop, "Furniture", kind="Tangible Asset")
    register = desktop.service.property
    acquired = date(2025, 1, 1)
    asset = register.acquire("Desk", acquired, "contribution", 3_100, account_id=source,
        in_service=acquired, policy="monthly", life_months=3)
    original = dispatch(desktop, "property.register", account=source, expanded=asset)
    edit = next(item for item in original["buttons"] if item["action"] == "property.edit")
    submit(desktop, open_form(desktop, "property.filter"), end="2025-01-31")

    method = open_form(desktop, "property.activity", asset=asset)
    transfer = submit(desktop, method, activity="transfer")
    updated = submit(desktop, transfer, date="2025-02-01", asset_account=str(destination))
    assert updated["title"] == "Equipment · Assets"
    assert updated["expanded_asset"] == asset
    assert register.snapshot(asset).account_id == destination
    with raises(ValueError, match="book changed"):
        open_form(desktop, edit["action"], **edit["context"])

    schedule = open_form(desktop, "property.schedule", asset=asset)
    preview = submit(desktop, schedule, through="2025-01-31")
    assert preview["table"]["rows"]
    assert "2025-02-01 or later" in preview["detail"]
    assert preview["buttons"] == []


def test_account_asset_register_opens_acquisition_and_returns_to_all_assets(desktop):
    bank = add_account(desktop, "Checking", "100")
    setup = open_form(desktop, "ledger.account", asset_account_only=True)
    account_type = next(item for item in setup["fields"] if item["key"] == "type")
    assert setup["title"] == "New Asset Account"
    assert account_type["value"] == "Tangible Asset"
    assert [item["value"] for item in account_type["options"]] == ["Tangible Asset", "Intangible Asset"]
    with raises(ValueError, match="Choose a tangible or intangible asset account type"):
        submit(desktop, setup, name="Not an asset account", type="Checking")
    equipment = submit(desktop, setup, name="Computers")["account"]
    register = dispatch(desktop, "property.account", account=equipment)
    buttons = {item["title"]: item for item in register["buttons"]}
    new_asset = buttons["New Asset…"]
    method = open_form(desktop, new_asset["action"], **new_asset["context"])
    form = submit(desktop, method, method="purchase")
    account = next(item for item in form["fields"] if item["key"] == "asset_account")
    assert account["value"] == str(equipment)
    back = next(item for item in form["buttons"] if item["title"] == "Back to Acquisition Method")
    previous = open_form(desktop, back["action"], **back["context"])
    assert previous["fields"][0]["key"] == "method"
    assert previous["context"]["account"] == equipment
    assert previous["context"]["cancel_action"] == "property.return"
    created = submit(desktop, form, name="Laptop", amount="25", settlement=str(bank))
    assert created["title"] == "Computers · Assets"
    assert any("Laptop" in row[0] for row in created["table"]["rows"])

    all_assets = buttons["All Assets"]
    full = dispatch(desktop, all_assets["action"], account=equipment, **all_assets["context"])
    assert full["title"] == "Asset Register"
    assert any("Laptop" in row[0] for row in full["table"]["rows"])
    new_asset = next(item for item in full["buttons"] if item["action"] == "property.acquire")
    method = open_form(desktop, new_asset["action"], **new_asset["context"])
    form = submit(desktop, method, method="purchase")
    created = submit(desktop, form, name="Monitor", amount="15", asset_account=str(equipment), settlement=str(bank))
    assert created["title"] == "Asset Register"
    assert created["expanded_asset"] == created["selected_row"]
    assert any("Monitor" in row[0] for row in created["table"]["rows"])
    assert any("Laptop" in row[0] for row in created["table"]["rows"])

    archived = add_account(desktop, "Old Equipment", kind="Tangible Asset")
    submit(desktop, open_form(desktop, "ledger.archive", account=archived))
    assert all(item["action"] != "property.acquire"
        for item in dispatch(desktop, "property.account", account=archived)["buttons"])
    method = open_form(desktop, "property.acquire", account=archived)
    form = submit(desktop, method, method="purchase")
    account = next(item for item in form["fields"] if item["key"] == "asset_account")
    assert account["value"] == ""


def test_tracked_property_matches_existing_disposal_deposit(desktop):
    bank = add_account(desktop, "Checking", "100")
    today = date.today()
    service = desktop.service
    purchase = service.add_transaction(bank, today - timedelta(days=1), "Desk lamp", -2_500, "Office Supplies")
    registered = submit(desktop, open_form(desktop, "property.acquire", link=True, transaction=purchase))
    asset = next(identity for identity in registered["table"]["ids"] if identity and identity > 0)
    assert all(item["action"] != "property.schedule" for item in registered["buttons"])
    activity = open_form(desktop, "property.activity", asset=asset)
    assert [item["value"] for item in activity["fields"][0]["options"]] == ["repair", "refund", "note"]
    tax_details = open_form(desktop, "property.advanced", asset=asset)
    assert "policy" not in {item["key"] for item in tax_details["fields"]}
    deposit = service.add_transaction(bank, today, "Local sale", 950, "Uncategorized")

    select = open_form(desktop, "property.link_disposal", transaction=deposit)
    details = submit(desktop, select, asset=str(asset))
    disposed = submit(desktop, details, proceeds="10.00", fees="0.50")

    assert len(service.transactions(bank)) == 2
    assert service.get_account(bank).balance == 8_450
    assert service.property.for_transaction(deposit) == (asset,)
    assert service.property.snapshot(asset).gain == 950
    status_column = disposed["table"]["headers"].index("Status / Memo")
    assert any(row[status_column] == "Disposed · Expensed" for row in disposed["table"]["rows"])
    commands = {item["action"]: item for item in disposed["buttons"]}
    assert "property.dispose" not in commands
    activity = open_form(desktop, "property.activity", **commands["property.activity"]["context"])
    assert [item["value"] for item in activity["fields"][0]["options"]] == ["repair", "note"]
    note = submit(desktop, activity, activity="note")
    updated = submit(desktop, note, date=str(today - timedelta(days=1)), memo="Replaced shade before sale")
    assert any("Replaced shade before sale" in row for row in updated["table"]["rows"])


def test_tracked_property_form_cannot_modify_another_book(desktop, tmp_path):
    bank = add_account(desktop, "Checking", "100")
    purchase = desktop.service.add_transaction(bank, date.today(), "Desk lamp", -2_500, "Office Supplies")
    original = open_form(desktop, "property.acquire", link=True, transaction=purchase)
    desktop.open(tmp_path / "second.db", create=True)
    bank = add_account(desktop, "Checking", "100")
    other_purchase = desktop.service.add_transaction(bank, date.today(), "Chair", -2_500, "Office Supplies")
    assert other_purchase == purchase

    with raises(ValueError, match="book changed"):
        submit(desktop, original)
    assert desktop.service.property.for_transaction(other_purchase) == ()


def test_tracked_property_form_rejects_a_stale_same_window_edit(desktop):
    bank = add_account(desktop, "Checking", "100")
    purchase = desktop.service.add_transaction(bank, date.today(), "Desk lamp", -2_500, "Office Supplies")
    register = submit(desktop, open_form(desktop, "property.acquire", link=True, transaction=purchase))
    assert register["refresh"] is True
    button = next(button for button in register["buttons"] if button["action"] == "property.edit")
    first = open_form(desktop, button["action"], **button["context"])
    second = open_form(desktop, button["action"], **button["context"])
    assert first["context"]["cancel_action"] == "property.return"

    submit(desktop, second, name="Floor lamp")
    with raises(ValueError, match="book changed"):
        submit(desktop, first, description="Old form")
    assert desktop.service.property.snapshot(button["context"]["asset"]).asset.name == "Floor lamp"


def test_tracked_property_historical_view_hides_stale_correction_actions(desktop):
    bank = add_account(desktop, "Checking", "100")
    purchase = desktop.service.add_transaction(bank, date.today(), "Desk lamp", -2_500, "Office Supplies")
    register = submit(desktop, open_form(desktop, "property.acquire", link=True, transaction=purchase))
    asset = next(identity for identity in register["table"]["ids"] if identity and identity > 0)
    assert any(button["action"] == "property.unregister" for button in register["buttons"])

    desktop.service.property.activity(asset, date.max, "note", memo="Future inventory check")
    historical = dispatch(desktop, "property.return")
    assert not any(button["action"] in {"property.unregister", "property.correct"} for button in historical["buttons"])


def test_stale_equity_register_does_not_commit_a_reclassification(desktop):
    business = desktop.service.business
    business.configure("Studio")
    partner = business.save_equity_account("Partner")
    temporary = business.save_equity_account("Temporary")
    transfer = open_form(desktop, "equity.transfer", equity=temporary)
    with desktop.database.connection:
        desktop.database.connection.execute("DELETE FROM equity_accounts WHERE id = ?", (temporary,))

    with raises(ValueError, match="Choose an existing equity account"):
        submit(desktop, transfer, source="1", destination=str(partner), date="2026-02-10", amount="25")

    assert not desktop.database.connection.execute("SELECT id FROM equity_transfers").fetchall()


def test_equity_register_pages_through_same_day_entries_and_exports_complete_history(desktop, tmp_path):
    desktop.ledger_page_size = 2
    business = desktop.service.business
    business.configure("Studio")
    bank = add_account(desktop, "Bank")
    day = date(2026, 2, 10)
    opening = business.record_cash_equity(bank, 1, date(2026, 2, 9), 1_000, "Earlier")
    first = business.record_cash_equity(bank, 1, day, 2_000, "First contribution")
    second = business.record_cash_equity(bank, 1, day, 3_000, "Second contribution")
    owner = dispatch(desktop, "equity.register", equity=1)
    assert not next(button for button in owner["buttons"] if button["action"] == "equity.transfer")["enabled"]
    partner = business.save_equity_account("Partner Capital")
    transfer = business.transfer_equity(1, partner, day, 500, "=formula")

    latest = dispatch(desktop, "equity.register", equity=1)
    assert latest["table"]["ids"] == [second, -transfer]
    assert latest["posted_balance"] == "$55.00"
    older = next(button for button in latest["buttons"] if button["title"] == "Older Entries")
    earlier = dispatch(desktop, older["action"], **older["context"])
    assert earlier["table"]["ids"] == [opening, first]
    assert earlier["table"]["rows"][-1][3] == "$30.00"
    assert earlier["posted_balance"] == "$55.00"
    assert any(button["title"] == "Newest Entries" for button in earlier["buttons"])
    assert not any(button["title"] == "Older Entries" for button in earlier["buttons"])

    export = open_form(desktop, "equity.export", equity=1)
    destination = tmp_path / "equity.csv"
    submit(desktop, export, start=str(day), end=str(day), path=str(destination))
    with destination.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))

    assert rows[0] == latest["table"]["headers"]
    assert [row[2:] for row in rows[1:]] == [
        ["20.00", "30.00", "First contribution"], ["30.00", "60.00", "Second contribution"],
        ["-5.00", "55.00", "'=formula"],
    ]


def test_equity_registers_and_reclassifications_reconcile_with_cash_and_journal(desktop):
    with raises(ValueError, match="Configure a business"):
        open_form(desktop, "equity.register")

    assert dispatch(desktop, "dashboard")["equity_accounts"] == []
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    assert dispatch(desktop, "dashboard")["equity_accounts"] == [
        {"id": 1, "name": "Owner Capital", "balance": "$0.00"},
    ]
    bank = add_account(desktop, "Bank")
    register = open_form(desktop, "equity.register")
    owner = submit(desktop, register)
    assert owner["title"] == "Owner Capital"
    assert owner["equity_register_id"] == 1
    assert owner["detail"] == "Posted balance $0.00"
    partner = submit(desktop, open_form(desktop, "equity.account"), name="Partner Capital")
    partner_id = next(row["id"] for row in desktop.service.business.equity_accounts() if row["name"] == partner["title"])
    assert partner["equity_accounts"] == [
        {"id": 1, "name": "Owner Capital", "balance": "$0.00"},
        {"id": partner_id, "name": "Partner Capital", "balance": "$0.00"},
    ]
    cash = open_form(desktop, "equity.cash", equity=partner_id)
    saved = submit(desktop, cash, account=str(bank), date="2026-02-10", amount="100", memo="Funding")
    assert saved["kind"] == "dashboard"
    assert saved["account"] == bank
    assert saved["net"] == "$100.00"
    assert [account["balance"] for account in saved["equity_accounts"]] == ["$0.00", "$100.00"]
    partner = saved["followup"]
    assert "equity_accounts" not in partner
    assert partner["equity_register_id"] == partner_id
    assert partner["detail"] == "Posted balance $100.00"
    cash_id, = partner["table"]["ids"]
    assert dispatch(desktop, "equity.entry", transaction=cash_id)["account"] == bank
    submit(desktop, cash, account=str(bank), date="2026-02-11", direction="draw", amount="10")

    transfer = open_form(desktop, "equity.transfer", equity=partner_id)
    partner = submit(desktop, transfer, date="2026-02-12", amount="30", memo="Reclassify")
    assert partner["detail"] == "Posted balance $60.00"
    assert [account["balance"] for account in partner["equity_accounts"]] == ["$30.00", "$60.00"]
    assert submit(desktop, register)["detail"] == "Posted balance $30.00"
    transfer_id = partner["table"]["ids"][-1]
    detail = dispatch(desktop, "equity.entry", transaction=transfer_id, equity=1)
    assert "equity_register_id" not in detail
    assert detail["table"]["rows"] == [["Partner Capital", "$30.00", ""], ["Owner Capital", "", "$30.00"]]

    journal = open_form(desktop, "reports.run", mode="journal")
    posted = submit(desktop, journal, start="2026-02-01", end="2026-02-28")
    assert posted["table"]["ids"][-2:] == [transfer_id, transfer_id]
    position = submit(desktop, open_form(desktop, "reports.run", mode="financial_position"), end="2026-02-28")
    assert ["Equity", "Capital", "Partner Capital", "$60.00"] in position["table"]["rows"]
    assert ["Equity", "Capital", "Owner Capital", "$30.00"] in position["table"]["rows"]
    assert ["Totals", "Total Equity", "", "$90.00"] in position["table"]["rows"]
    assert desktop.service.get_account(bank).balance == 9_000
    assert desktop.service.business.profit_and_loss(date(2026, 2, 1), date(2026, 2, 28)).summary.net == 0

    edit_command, delete_command = detail["buttons"]
    edit = open_form(desktop, edit_command["action"], **edit_command["context"])
    owner = submit(desktop, edit, amount="35")
    assert owner["equity_register_id"] == 1
    assert owner["table"]["ids"][-1] == transfer_id
    assert owner["detail"] == "Posted balance $35.00"
    delete = open_form(desktop, delete_command["action"], **delete_command["context"])
    assert submit(desktop, delete)["detail"] == "Posted balance $0.00"
    dispatch(desktop, "files.undo")
    sidebar = dispatch(desktop, "dashboard")["equity_accounts"]
    assert [account["balance"] for account in sidebar] == ["$35.00", "$55.00"]
    assert submit(desktop, register)["detail"] == "Posted balance $35.00"


def test_equity_register_combines_split_lines_for_the_same_transaction(desktop):
    service = desktop.service
    service.business.configure("Studio")
    bank = add_account(desktop, "Bank")
    when = date(2026, 2, 10)
    deposit = service.add_transaction(bank, when, "Funding", 1_000, "Uncategorized")
    service.set_transaction_splits(deposit, (
        TransactionSplit("", 600, equity_account_id=1), TransactionSplit("", 400, equity_account_id=1),
    ))

    register = dispatch(desktop, "equity.register", equity=1)
    assert register["table"]["ids"] == [deposit]
    assert register["table"]["rows"] == [[str(when), "Funding", "$10.00", "$10.00", ""]]
    entry, = service.business.journal.entries(when, when)
    assert [posting.amount for posting in entry.postings] == [1_000, -600, -400]

    pending = service.add_transaction(bank, when, "Pending contribution", 3_000, "Owner Contributions")
    voided = service.add_transaction(bank, when, "Voided contribution", 2_000, "Owner Contributions")
    service.update_transaction_flags([pending], state="pending")
    service.update_transaction_flags([voided], state="voided")
    service.add_transaction(bank, when, "Owner draw", -2_000, "Owner Draws")
    sidebar, = dispatch(desktop, "dashboard")["equity_accounts"]
    assert sidebar["balance"] == "-$10.00"
    assert dispatch(desktop, "equity.register", equity=1)["posted_balance"] == sidebar["balance"]


def test_equity_rename_rejects_stale_names_and_refreshes_ledger_splits(desktop):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    bank = add_account(desktop, "Bank")
    partner = desktop.service.business.save_equity_account("Partner Capital")
    deposit = desktop.service.add_transaction(bank, date(2026, 2, 10), "Funding", 1_000, "Uncategorized")
    desktop.service.set_transaction_splits(deposit, (TransactionSplit("", 900, equity_account_id=partner),
        TransactionSplit("", 100, equity_account_id=1)))
    stale = open_form(desktop, "equity.account", equity=partner, account=bank)
    with closing(Database(desktop.database.path, initialize=False)) as other:
        FinanceService(other).business.save_equity_account("Other Window", partner)

    with raises(ValueError, match="Another window changed"):
        submit(desktop, stale, name="Stale Name")

    current = open_form(desktop, "equity.account", equity=partner, account=bank)
    saved = submit(desktop, current, name="Member Capital")
    assert saved["kind"] == "dashboard"
    assert saved["equity_accounts"] == [
        {"id": 1, "name": "Owner Capital", "balance": "$1.00"},
        {"id": partner, "name": "Member Capital", "balance": "$9.00"},
    ]
    assert "Equity: Member Capital" in saved["ledger"]["details"][0]["split_categories"]
    assert saved["followup"]["title"] == "Member Capital"


def test_assign_equity_reroutes_only_the_owner_allocation_of_a_split(desktop):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    bank = add_account(desktop, "Bank")
    business = desktop.service.business
    partner = business.save_equity_account("Partner Capital")
    when = date(2026, 2, 10)
    entry = desktop.service.add_transaction(bank, when, "Deposit", 1_500, "Owner Contributions")
    desktop.service.set_transaction_splits(entry, (
        TransactionSplit("Owner Contributions", 1_000), TransactionSplit("App Sales", 500),
    ))
    assignment = open_form(desktop, "equity.assign", selected=[entry])
    assert submit(desktop, assignment, equity=str(partner))["detail"] == "Posted balance $10.00"
    assert business.profit_and_loss(when, when).summary.net == 500
    assert desktop.service.get_account(bank).balance == 1_500
    assert submit(desktop, open_form(desktop, "equity.register"))["detail"] == "Posted balance $0.00"


def test_one_bank_deposit_can_credit_two_equity_accounts(desktop):
    bank = add_account(desktop, "Bank")
    when = date(2026, 2, 10)
    service = desktop.service
    deposit = service.add_transaction(bank, when, "Partner deposit", 100_000, "Uncategorized")
    split = open_form(desktop, "ledger.split", transaction=deposit)
    assert not any(choice["value"].startswith("equity:") for choice in split["fields"][0]["accounts"])
    with raises(ValueError, match="Configure a business"):
        submit(desktop, split, lines=[
            {"account": "equity:1", "category": "", "amount": "600"},
            {"account": "", "category": "Income", "amount": "400"},
        ])

    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    ledger = service.business
    first = ledger.save_equity_account("First Partner")
    second = ledger.save_equity_account("Second Partner")
    split = open_form(desktop, "ledger.split", transaction=deposit)
    assert {"value": f"equity:{first}", "label": "Equity: First Partner"} in split["fields"][0]["accounts"]
    submit(desktop, split, lines=[
        {"account": f"equity:{first}", "category": "", "amount": "600"},
        {"account": f"equity:{second}", "category": "", "amount": "400"},
    ])
    assert [(line.equity_account_id, line.amount) for line in service.transaction_splits(deposit)] == [
        (first, 60_000), (second, 40_000),
    ]
    assert [item.id for item in service.transactions(bank)] == [deposit]
    assert service.get_transaction(deposit).split_categories == ("Equity: First Partner", "Equity: Second Partner")
    for query in ("category:owner contributions", "category:second partner"):
        assert [item.id for item in service.transactions(bank, query)] == [deposit]
        assert [item.id for _, item in service.search_transactions(query)] == [deposit]

    report = service.build_report(ReportRequest(("category", "amount"), query="category:second partner"))
    assert report.rows == (("Owner Contributions", "$400.00"),)
    journal = submit(desktop, open_form(desktop, "reports.run", mode="journal"), start=str(when), end=str(when))
    assert [row[3:7] for row in journal["table"]["rows"]] == [
        ["Bank", "Asset", "$1,000.00", ""],
        ["First Partner", "Equity", "", "$600.00"],
        ["Second Partner", "Equity", "", "$400.00"],
    ]
    assert journal["table"]["ids"] == [deposit] * 3
    for account, balance in ((first, "$600.00"), (second, "$400.00")):
        assert dispatch(desktop, "equity.register", equity=account)["detail"] == f"Posted balance {balance}"

    summary, detail = ledger.owner_equity(when, when)
    assert summary.net == 100_000
    assert [row[-1] for row in detail.rows] == ["First Partner", "Second Partner"]
    assert ledger.profit_and_loss(when, when).summary.net == 0

    service.rename_classification("Category", "Owner Contributions", "Member Funding")
    reopened = open_form(desktop, "ledger.split", transaction=deposit)
    rows = reopened["fields"][0]["value"]
    assert [row["account"] for row in rows] == [f"equity:{first}", f"equity:{second}"]
    submit(desktop, reopened, lines=list(reversed(rows)))
    assert [line.equity_account_id for line in service.transaction_splits(deposit)] == [second, first]
    assert {line.category for line in service.transaction_splits(deposit)} == {"Member Funding"}
    dispatch(desktop, "files.undo")
    assert [line.equity_account_id for line in service.transaction_splits(deposit)] == [first, second]


def test_guided_noncash_and_expensed_contributions_use_selected_equity_account(desktop):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    equipment = add_account(desktop, "Computer", kind="Tangible Asset")
    ledger = desktop.service.business
    partner = ledger.save_equity_account("Partner Capital")
    contribution = open_form(desktop, "assets.owner_contribution", account=equipment, equity=partner)
    asset = submit(desktop, contribution, treatment="asset")
    assert next(item for item in asset["fields"] if item["key"] == "equity")["value"] == str(partner)
    submit(desktop, asset, date="2026-02-10", amount="60")
    expense = submit(desktop, contribution, treatment="expense")
    assert next(item for item in expense["fields"] if item["key"] == "equity")["value"] == str(partner)
    category = next(key for key, name, _ in ledger.category_roles() if name == "Professional Fees")
    submit(desktop, expense, date="2026-02-10", payee="Vendor", amount="15", category=str(category))

    register = dispatch(desktop, "equity.register", equity=partner)
    assert register["detail"] == "Posted balance $75.00"
    assert [account["balance"] for account in register["equity_accounts"]] == ["$0.00", "$75.00"]
    assert desktop.service.get_account(equipment).balance == 6_000
    when = date(2026, 2, 10)
    assert ledger.profit_and_loss(when, when).summary.net == -1_500


def test_equity_assignment_rejects_stale_ledger_selection(desktop):
    submit(desktop, open_form(desktop, "manage.business"), name="Studio")
    bank = add_account(desktop, "Bank")
    ledger = desktop.service.business
    partner = ledger.save_equity_account("Partner Capital")
    when = date(2026, 2, 10)
    entry = desktop.service.add_transaction(bank, when, "Deposit", 1_500, "Owner Contributions")
    assignment = open_form(desktop, "equity.assign", selected=[entry])
    with closing(Database(desktop.database.path)) as second:
        service = FinanceService(second)
        service.update_transaction(entry, when, "Corrected Deposit", 1_500, "Owner Contributions")

    with raises(ValueError, match="Another window changed"):
        submit(desktop, assignment, equity=str(partner))

    assert submit(desktop, open_form(desktop, "equity.register"))["detail"] == "Posted balance $15.00"


def test_owner_equity_report_can_export_and_reveal_entries(desktop, tmp_path):
    with raises(ValueError, match="Configure a business"):
        open_form(desktop, "reports.run", mode="owner_equity")

    checking = add_account(desktop, "Checking")
    submit(desktop, open_form(desktop, "manage.business"), name="Demo Studio", seed=True)
    when = date(2026, 2, 1)
    contribution = desktop.service.add_transaction(checking, when, "Owner", 10_000, "Owner Contributions")
    draw = desktop.service.add_transaction(checking, when, "Owner", -1_000, "Owner Draws")
    setup = open_form(desktop, "reports.run", mode="owner_equity")
    summary = submit(desktop, setup, start="2026-02-01", end="2026-02-28")
    assert summary["title"] == "Demo Studio · Owner Equity"
    assert summary["detail"] == "2026-02-01 to 2026-02-28 · Opening Owner Capital $0.00 · Closing Owner Capital $90.00"
    assert summary["table"]["rows"][-1] == ["Net Owner Equity Activity", "$90.00"]
    assert {"title": "View Chart", "action": "reports.chart"} in summary["buttons"]
    detail = dispatch(desktop, summary["buttons"][0]["action"])
    assert detail["table"]["action"] == "ledger.reveal"
    assert detail["table"]["ids"] == [contribution, draw]
    assert detail["buttons"][0]["title"] == "Owner Equity"
    assert dispatch(desktop, detail["buttons"][0]["action"]) == summary

    output = tmp_path / "owner-equity.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    assert output.read_text("utf-8").splitlines() == [
        "Activity,Amount,Business,From,Through", "Direct Contributions,100.00,Demo Studio,2026-02-01,2026-02-28",
        "Owner-Funded Expenses,0.00,Demo Studio,2026-02-01,2026-02-28",
        "Owner Draws,-10.00,Demo Studio,2026-02-01,2026-02-28",
        "Net Owner Equity Activity,90.00,Demo Studio,2026-02-01,2026-02-28",
    ]


def test_owner_equity_chart_renders_literal_title_and_cent_ticks(desktop, tmp_path, monkeypatch):
    if find_spec("matplotlib") is None:
        raise unittest.SkipTest("Matplotlib is required to render charts.")

    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    desktop.service.business.configure(r"Example $\company$ LLC")
    checking = add_account(desktop, "Checking")
    when = date(2026, 2, 1)
    desktop.service.add_transaction(checking, when, "Owner", 3, "Owner Contributions")
    desktop.service.add_transaction(checking, when, "Owner", -1, "Owner Draws")
    summary = submit(desktop, open_form(desktop, "reports.run", mode="owner_equity"),
        start="2026-02-01", end="2026-02-28")

    print_png = FigureCanvasAgg.print_png

    def inspect_plot(canvas, path):
        axes = canvas.figure.axes[0]
        assert [bar.get_height() for bar in axes.patches] == [3, 0, -1, 2]
        labels = [tick.get_text() for tick in axes.get_yticklabels()]
        assert "-$0.01" in labels and "$0.03" in labels
        assert len(labels) == len(set(labels))
        return print_png(canvas, path)

    monkeypatch.setattr(FigureCanvasAgg, "print_png", inspect_plot)
    chart = dispatch(desktop, "reports.chart")
    assert chart["kind"] == "image" and chart["title"] == summary["title"]
    assert chart["detail"] == summary["detail"]
    assert Path(chart["path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert dispatch(desktop, chart["buttons"][0]["action"]) == summary


def test_additional_business_reports_use_standard_detail_export_and_chart_workflows(desktop, tmp_path, monkeypatch):
    service = desktop.service
    service.business.configure("Studio")
    checking = add_account(desktop, "Checking")
    marketplace = service.business.add_marketplace_account("Store")
    when = date(2026, 1, 2)
    income = service.add_transaction(marketplace, when, "Customer", 10_000, "App Sales")
    service.create_transfer(marketplace, checking, when, 5_000)
    reports = {}
    for mode, expected in (
        ("profit_trend", "Monthly Profit & Loss"), ("financial_position", "Financial Position"),
        ("business_cash", "Business Cash Flow"), ("marketplace_settlement", "Marketplace Settlement"),
        ("tax_review", "Year-End Tax Review"),
    ):
        setup = open_form(desktop, "reports.run", mode=mode)
        result = submit(desktop, setup, start="2026-01-01", end="2026-01-31")
        assert result["title"] == f"Studio · {expected}"
        assert result["kind"] == "table" and result["table"]["rows"]
        reports[mode] = setup

    tax_detail = dispatch(desktop, "reports.business_detail")
    assert tax_detail["table"]["ids"] == [income]
    assert tax_detail["table"]["action"] == "ledger.reveal"
    output = tmp_path / "tax-detail.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    tax_rows = output.read_text("utf-8").splitlines()
    assert tax_rows[0].endswith(",Business,From,Through")
    assert tax_rows[1].endswith(",Studio,2026-01-01,2026-01-31")

    submit(desktop, reports["marketplace_settlement"], start="2026-01-01", end="2026-01-31",
        marketplace=str(marketplace))
    output = tmp_path / "settlement.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    assert output.read_text("utf-8").splitlines()[1] == (
        "Store,0.00,100.00,0.00,0.00,-50.00,0.00,50.00,0.00,2026-01-01,2026-01-31")

    submit(desktop, reports["financial_position"], end="2026-01-31")
    output = tmp_path / "position.csv"
    submit(desktop, open_form(desktop, "reports.export"), path=str(output))
    position_rows = output.read_text("utf-8").splitlines()
    assert position_rows[0].endswith(",As of") and position_rows[-1].endswith(",2026-01-31")

    if find_spec("matplotlib") is not None:
        monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
        for mode in ("profit_trend", "financial_position", "business_cash", "marketplace_settlement"):
            summary = submit(desktop, reports[mode], start="2026-01-01", end="2026-01-31")
            chart = dispatch(desktop, "reports.chart")
            assert chart["kind"] == "image" and chart["detail"] == summary["detail"]
            assert Path(chart["path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            assert dispatch(desktop, "reports.return") == summary


@parametrize("proceeds, fees, linked", [(1300, 100, True), (1300, 300, True), (500, 1000, False), (500, 500, False)])
def test_monthly_profit_chart_shows_current_disposal_results(desktop, tmp_path, monkeypatch, proceeds, fees, linked):
    if find_spec("matplotlib") is None:
        raise unittest.SkipTest("Matplotlib is required")
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    service = desktop.service
    service.business.configure("Studio")
    bank = add_account(desktop, "Checking")
    equipment = add_account(desktop, "Equipment", kind="Tangible Asset")
    assets = service.property
    earlier, later = date(2026, 1, 10), date(2026, 2, 10)
    previous = assets.acquire("Old tool", earlier, "contribution", 500, account_id=equipment)
    assets.dispose(previous, earlier, "scrap")
    item = assets.acquire("Camera", later, "contribution", 1000, account_id=equipment)
    net_cash = proceeds - fees
    gain = net_cash - 1000
    if linked:
        deposit = service.add_transaction(bank, later, "Camera buyer", net_cash, "Uncategorized")
        settlement = {"transaction_id": deposit}
    else:
        settlement = {"settlement_account_id": bank}
    assets.dispose(item, later, "sale", proceeds=proceeds, fees=fees, **settlement)

    cash_flow = dispatch(desktop, "reports.run", mode="business_cash", values={"start": str(later), "end": str(later)})
    cash_proceeds = dict(cash_flow["table"]["rows"]).get("Asset Sale Proceeds")
    assert cash_proceeds == (cents_to_dollars(net_cash) if net_cash else None)
    submit(desktop, open_form(desktop, "reports.run", mode="profit_trend"),
        start="2026-02-01", end="2026-02-28", comparison="previous")
    print_png = FigureCanvasAgg.print_png

    def inspect_plot(canvas, path):
        axes = canvas.figure.axes[0]
        expected_bars = {"Net Revenue": [0], "Operating Expenses": [0]}
        if gain:
            expected_bars["Non-Operating Income / Loss"] = [gain]
        assert {bars.get_label(): list(bars.datavalues) for bars in axes.containers} == expected_bars
        assert {line.get_label(): (list(line.get_ydata()), line.get_linestyle()) for line in axes.lines} == {
            "Net Profit / Loss": ([gain], "-"), "Comparison Net Profit / Loss": ([-500], "--"),
        }
        return print_png(canvas, path)

    monkeypatch.setattr(FigureCanvasAgg, "print_png", inspect_plot)
    chart = dispatch(desktop, "reports.chart")
    assert Path(chart["path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_category_trend_line_uses_category_name_only_as_the_label(desktop, tmp_path, monkeypatch):
    if find_spec("matplotlib") is None:
        raise unittest.SkipTest("Matplotlib is required")
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    bank = add_account(desktop, "Checking")
    category = "Comparison Net Profit / Loss"
    desktop.service.add_transaction(bank, date(2026, 1, 10), "Shop", -500, category)
    submit(desktop, open_form(desktop, "reports.run", mode="trend"), start="2026-01-01", end="2026-01-31")
    print_png = FigureCanvasAgg.print_png

    def inspect_plot(canvas, path):
        line, = canvas.figure.axes[0].lines
        assert line.get_label() == category and line.get_linestyle() == "-"
        return print_png(canvas, path)

    monkeypatch.setattr(FigureCanvasAgg, "print_png", inspect_plot)
    assert dispatch(desktop, "reports.chart")["kind"] == "image"


def test_older_schema_rejected_on_open_and_restore(desktop, tmp_path):
    path = tmp_path / "old.db"
    database = Database(path)
    version = 0
    database.connection.execute(f"PRAGMA user_version = {version}")
    database.close()
    with raises(DatabaseVersionError, match=f"schema version {version}"):
        Database(path)

    with raises(DatabaseVersionError, match=f"schema version {version}"):
        desktop.database.restore_from(path)

    assert desktop.database.schema_version == CURRENT_SCHEMA_VERSION
    assert not list(tmp_path.glob("*.bak"))


def test_macos_worker_protocol_keeps_responding_after_a_failed_action(tmp_path):
    project = Path(__file__).resolve().parents[1]
    macos = project / "macos"
    if not macos.is_dir():
        raise unittest.SkipTest("The macOS worker requires a full checkout.")

    path = tmp_path / "worker.db"
    requests = [{"action": "commands"}, {"action": "open", "values": {"path": str(path), "create": True}},
        {"action": "ledger.new_transaction"}, {"action": "dashboard"}]
    output = subprocess.run([sys.executable, str(macos / "worker.py")], cwd=tmp_path, text=True, capture_output=True,
        input="".join(json.dumps(item) + "\n" for item in requests), check=True, timeout=15,
        env={**os.environ, "PYTHONPATH": str(project / "core"), "ASTERLING_LOG_DIR": str(tmp_path / "logs")})
    responses = [json.loads(line) for line in output.stdout.splitlines()]
    assert [item["kind"] for item in responses] == ["commands", "dashboard", "error", "dashboard"]
    assert path.is_file()


def test_llc_statement_import_reconciliation_and_reports_agree(desktop, tmp_path):
    desktop.open(create_business_demo(tmp_path / "llc.db"))
    checking = next(account.id for account in desktop.service.list_accounts() if account.name == "Business Checking")
    card = add_account(desktop, "Company Card", kind="Credit Card")
    statement = tmp_path / "december-checking.csv"
    statement.write_text(
        "Date,Payee,Amount,Category\n"
        "2026-12-03,Consulting Customer,3200.00,App Sales\n"
        "2026-12-04,Cloud Vendor,-89.00,Hosting and Domains\n"
        "2026-12-06,Cloud Vendor,15.00,Hosting and Domains\n",
        encoding="utf-8",
    )
    destination = dispatch(desktop, "imports.file", account=checking, values={"path": str(statement)})
    preview = submit(desktop, destination)
    assert submit(desktop, submit(desktop, preview, confirm_account=True))["title"] == "Import Complete"

    repeat = dispatch(desktop, "imports.file", account=checking, values={"path": str(statement)})
    assert submit(desktop, repeat)["detail"].startswith("0 new · 3 duplicates")

    transfer = open_form(desktop, "ledger.transfer", account=checking)
    submit(desktop, transfer, destination=str(card), date="2026-12-12", amount="500")
    for account, values in (
        (card, {"date": "2026-12-09", "payee": "Hosting Provider", "debit": "480", "category": "Hosting and Domains"}),
        (checking, {"date": "2026-12-14", "payee": "Card Processor", "credit": "270", "category": "App Sales"})):
        dispatch(desktop, "ledger.new_transaction", account=account, values=values)

    pending = desktop.service.transactions(checking)[-1]
    dispatch(desktop, "ledger.flags", account=checking, selected=[pending.id], flags={"state": "pending"})
    reconcile = open_form(desktop, "ledger.reconcile", account=checking)
    preview = submit(desktop, reconcile, date="2026-12-31", balance="4502.00")
    options = preview["fields"][0]["options"]
    assert len(options) == 4
    assert submit(desktop, preview, transactions=[item["value"] for item in options])["title"] == "Reconciled"
    assert desktop.service.get_account(checking).balance == 477_200
    assert desktop.service.balance_on(checking, date(2026, 12, 31), posted_only=True) == 450_200
    assert desktop.service.get_account(card).balance == 2_000

    profit = open_form(desktop, "reports.run", mode="profit")
    result = submit(desktop, profit, start="2026-12-01", end="2026-12-31")
    assert "Net profit / loss $2,646.00" in result["detail"]
    review = open_form(desktop, "reports.run", mode="month_end")
    rows = submit(desktop, review, start="2026-12-01", end="2026-12-31")["table"]["rows"]
    assert any(row[0] == "Pending" and row[4] == "$270.00" for row in rows)
    assert all(row[0] != "Reconciliation mismatch" for row in rows)


def test_paged_ledger_keeps_balances_and_can_reveal_an_older_entry(desktop):
    desktop.ledger_page_size = 2
    checking = add_account(desktop, "Checking", "10.00")
    ids = [desktop.service.add_transaction(checking, date(2026, 11, 10), "Customer", 100, "Income") for _ in range(5)]
    desktop.service.update_transaction_flags([ids[1]], state="voided")
    dispatch_result = dispatch(desktop, "dashboard", account=checking)
    assert dispatch_result["ledger"]["ids"] == ids[3:]
    assert [row[5] for row in dispatch_result["ledger"]["rows"]] == ["$13.00", "$14.00"]

    older = dispatch(desktop, "ledger", account=checking, ledger_before=dispatch_result["ledger_older"])
    assert older["ledger"]["ids"] == ids[1:3]
    assert [row[5] for row in older["ledger"]["rows"]] == ["$11.00", "$12.00"]
    oldest = dispatch(desktop, "ledger", account=checking, ledger_before=older["ledger_older"])
    assert oldest["ledger"]["ids"] == ids[:1]
    assert "ledger_older" not in oldest

    revealed = dispatch(desktop, "ledger.reveal", transaction=ids[0])
    assert revealed["ledger"]["ids"] == ids[:1]
    assert revealed["reveal"] == ids[0]
    assert revealed["ledger_through"] == ("2026-11-10", ids[0])
    refresh = dispatch(desktop, "dashboard", account=checking, ledger_before=older["ledger_before"])
    assert refresh["ledger"]["ids"] == older["ledger"]["ids"]


def test_dashboard_balances_share_a_read_snapshot(desktop, monkeypatch):
    checking = add_account(desktop, "Checking", "10.00")
    desktop.ledger_page_size = 2
    day = date(2026, 11, 10)
    first = desktop.service.add_transaction(checking, day, "Customer", 100, "Income")
    list_accounts = desktop.service.list_accounts
    other = Database(desktop.database.path)
    try:

        def list_then_post():
            accounts = list_accounts()
            FinanceService(other).add_transaction(checking, day, "Customer", 200, "Income")
            return accounts

        monkeypatch.setattr(desktop.service, "list_accounts", list_then_post)
        result = dispatch(desktop, "dashboard", account=checking)
    finally:
        other.close()

    assert result["ledger"]["ids"] == [first]
    assert result["ledger"]["rows"][-1][5] == result["accounts"][0]["balance"] == "$11.00"
    assert desktop.service.get_account(checking).balance == 1_300


def test_reconciliation_form_keeps_targets_larger_than_a_signed_integer(desktop):
    checking = desktop.service.add_account("Checking", "Checking", -(2**63 - 1))
    setup = open_form(desktop, "ledger.reconcile", account=checking)
    preview = submit(desktop, setup, date="2026-11-30", balance="92233720368547758.07")
    assert preview["fields"][0]["target"] == str(2 * (2**63 - 1))


load_tests = make_load_tests(globals())
