from contextlib import closing
from datetime import date

from asterling_finance.controls import lock_period
from asterling_finance.database import Database
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises


PURCHASE = date(2026, 1, 1)
ACTIVITY = date(2026, 2, 1)


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "corrections.db")) as database:
        yield FinanceService(database)


def test_correction_keeps_ledger_and_rejects_stale_event(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 10_000)
    cash = finance.add_account("Cash", "Checking")
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000,
        account_id=equipment, policy="manual")
    repair = register.activity(asset, ACTIVITY, "repair", 1_000, settlement_account_id=cash)
    transaction = register.snapshot(asset).events[-1].transaction_id
    note = register.activity(asset, ACTIVITY, "note", memo="Checked")
    with raises(ValueError, match="latest event"):
        register.correct_last_event(asset, repair)
    assert register.correct_last_event(asset, note) is None
    assert register.correct_last_event(asset, repair) == transaction
    assert register.snapshot(asset).book_value == 10_000
    assert finance.get_account(equipment).balance == 10_000
    assert finance.get_transaction(transaction).amount == -1_000
    correction = finance.db.connection.execute(
        "SELECT details FROM accounting_change_history WHERE action='CORRECT' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert correction[0].endswith(f"Transaction {transaction} retained.")
    replacement = register.activity(asset, ACTIVITY, "note")
    assert replacement != repair
    with raises(ValueError, match="latest event"):
        register.correct_last_event(asset, repair)


def test_scheduled_depreciation_correction_cannot_duplicate_posting(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 10_000)
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000,
        account_id=equipment, policy="monthly", life_months=12, in_service=PURCHASE)
    event, = register.post_due(asset, ACTIVITY)
    with raises(ValueError, match="Delete the linked ledger posting"):
        register.correct_last_event(asset, event)
    assert register.post_due(asset, ACTIVITY) == ()
    register.correct_last_event(asset, event, delete_transaction=True)
    register.post_due(asset, ACTIVITY)
    assert len(finance.transactions(equipment)) == 1
    assert register.snapshot(asset).book_value == finance.get_account(equipment).balance


def test_correction_can_remove_the_linked_posting(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 10_000)
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000,
        account_id=equipment, policy="manual")
    event = register.activity(asset, ACTIVITY, "depreciation", 1_000)
    transaction = register.snapshot(asset).events[-1].transaction_id
    assert register.correct_last_event(asset, event, delete_transaction=True) == transaction
    assert register.snapshot(asset).book_value == finance.get_account(equipment).balance == 10_000
    assert finance.db.connection.execute(
        "SELECT 1 FROM transactions WHERE id = ?", (transaction,)
    ).fetchone() is None


def test_correction_protects_periods_and_reconciled_transfer_peer(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 10_000)
    destination = finance.add_account("Photography", "Tangible Asset")
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000, account_id=equipment)
    event = register.activity(asset, ACTIVITY, "transfer", account_id=destination)
    incoming = finance.transactions(destination)[0].id
    finance.reconcile_account(destination, ACTIVITY, 10_000, [incoming])
    with raises(ValueError, match="reconciliation"):
        register.correct_last_event(asset, event)
    finance.undo_latest_reconciliation(destination)
    with finance.db.connection.atomic():
        lock_period(finance.db.connection, ACTIVITY, ACTIVITY, "Reviewed")
    with raises(ValueError, match="locked accounting period"):
        register.correct_last_event(asset, event)
    assert register.snapshot(asset).account_id == destination
    assert finance.get_transaction(incoming).amount == 10_000


def test_correction_keeps_opening_cost_and_depreciation_together(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 8_000)
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000,
        account_id=equipment, opening_depreciation=2_000)
    event = register.snapshot(asset).events[-1]
    with raises(ValueError, match="Opening accumulated depreciation"):
        register.correct_last_event(asset, event.id)
    assert register.snapshot(asset).book_value == finance.get_account(equipment).balance == 8_000


def test_failed_posting_removal_rolls_back_correction(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 10_000)
    destination = finance.add_account("Photography", "Tangible Asset")
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 10_000, account_id=equipment)
    event = register.activity(asset, ACTIVITY, "transfer", account_id=destination)
    finance.assets.record(destination, date(2026, 3, 1), "depreciation", 1_000)
    with raises(ValueError, match="too low"):
        register.correct_last_event(asset, event, delete_transaction=True)
    assert register.snapshot(asset).events[-1].id == event
    assert register.snapshot(asset).account_id == destination
    assert finance.get_account(destination).balance == 9_000


def test_unregister_preserves_posting_and_never_reuses_identity(finance):
    account = finance.add_account("Equipment", "Tangible Asset")
    book = finance.property
    item = book.acquire("Camera", PURCHASE, "contribution", 500, account_id=account)
    event = book.snapshot(item).events[0]
    book.unregister(item, event.id)
    assert not book.snapshots()
    assert finance.get_transaction(event.transaction_id).amount == 500
    replacement = book.acquire("Mic", PURCHASE, "existing", 500, account_id=account,
        transaction_id=event.transaction_id)
    assert replacement != item
    book.activity(replacement, ACTIVITY, "note")
    with raises(ValueError, match="subsequent"):
        book.unregister(replacement, book.snapshot(replacement).events[-1].id)


def test_unregister_can_remove_an_owner_paid_expense(finance):
    finance.business.configure("Studio")
    book = finance.property
    asset = book.acquire("Keyboard", PURCHASE, "owner_paid", 2_500, category="Professional Fees", equity_id=1)
    snapshot = book.snapshot(asset)
    event, = snapshot.events
    posting = finance.get_transaction(event.transaction_id)
    assert len(finance.transaction_splits(posting.id)) == 2
    assert book.registration_postings(snapshot) == (posting.id,)

    book.unregister(asset, event.id, delete_postings=True)
    assert not book.snapshots()
    assert not finance.transactions(posting.account_id)


def test_unregister_cannot_remove_a_reconciled_acquisition_peer(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Bank", "Checking", 10_000)
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "purchase", 5_000,
        account_id=equipment, settlement_account_id=cash)
    event, = register.snapshot(asset).events
    payment, = finance.transactions(cash)
    finance.reconcile_account(cash, PURCHASE, 5_000, [payment.id])

    with raises(ValueError, match="reconciliation"):
        register.unregister(asset, event.id, delete_postings=True)

    assert register.snapshot(asset).events == (event,)
    assert finance.get_account(cash).balance == finance.get_account(equipment).balance == 5_000


def test_unregister_leaves_malformed_transfer_groups_intact(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Bank", "Checking", 10_000)
    group = finance.create_transfer(cash, equipment, PURCHASE, 5_000)
    extra = finance.add_transaction(cash, PURCHASE, "Unrelated purchase", -500, "Supplies")
    with finance.db.connection.atomic():
        finance.db.connection.execute("UPDATE transactions SET transfer_group = ? WHERE id = ?", (group, extra))

    addition = finance.transfer_entry_id(group, equipment)
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "purchase", 5_000, account_id=equipment, transaction_id=addition)
    snapshot = register.snapshot(asset)
    event, = snapshot.events
    assert not register.registration_postings(snapshot)
    with raises(ValueError, match="can’t be removed with the asset"):
        register.unregister(asset, event.id, delete_postings=True)

    register.unregister(asset, event.id)
    assert not register.snapshots()
    with raises(ValueError, match="Verify Transfer Links"):
        finance.delete_transaction(addition)

    assert [item.amount for item in finance.transactions(cash)] == [-5_000, -500]
    assert finance.get_transaction(addition).amount == 5_000


def test_unregister_keeps_transfers_with_a_peer_in_a_locked_period(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset")
    cash = finance.add_account("Bank", "Checking", 10_000)
    group = finance.create_transfer(cash, equipment, ACTIVITY, 5_000)
    payment = finance.transfer_entry_id(group, cash)
    addition = finance.transfer_entry_id(group, equipment)
    with finance.db.connection.atomic():
        finance.db.connection.execute("UPDATE transactions SET transaction_date = ? WHERE id = ?",
            (PURCHASE.isoformat(), payment))
        lock_period(finance.db.connection, PURCHASE, PURCHASE, "Reviewed")

    register = finance.property
    asset = register.acquire("Camera", ACTIVITY, "purchase", 5_000, account_id=equipment, transaction_id=addition)
    snapshot = register.snapshot(asset)
    event, = snapshot.events
    assert not register.registration_postings(snapshot)
    register.unregister(asset, event.id)
    assert finance.get_transaction(payment).amount == -5_000
    assert finance.get_transaction(addition).amount == 5_000


def test_trade_in_corrections_protect_related_assets_and_allow_ordinary_notes(finance):
    account = finance.add_account("Equipment", "Tangible Asset", 500)
    register = finance.property
    old = register.acquire("Camera", PURCHASE, "opening", 500, account_id=account)
    note = register.activity(old, PURCHASE, "note", memo="Trade-in property #123")
    register.correct_last_event(old, note)
    replacement = register.trade_in(old, ACTIVITY, 600, "New camera", 600, account_id=account)
    old_event = register.snapshot(old).events[-1]
    replacement_event = register.snapshot(replacement).events[-1]
    with raises(ValueError, match="trade-in"):
        register.correct_last_event(old, old_event.id, delete_transaction=True)
    with raises(ValueError, match="trade-in"):
        register.correct_last_event(replacement, replacement_event.id, delete_transaction=True)
    with raises(ValueError, match="subsequent"):
        register.unregister(replacement, replacement_event.id)
    assert register.snapshot(old).disposal.id == old_event.id
    assert finance.get_account(account).balance == register.snapshot(replacement).book_value == 600


def test_correction_cannot_separate_disposal_from_its_settlement(finance):
    equipment = finance.add_account("Equipment", "Tangible Asset", 500)
    cash = finance.add_account("Cash", "Checking")
    register = finance.property
    asset = register.acquire("Camera", PURCHASE, "opening", 500, account_id=equipment)
    disposal = register.dispose(asset, ACTIVITY, "sale", proceeds=100, fees=150,
        settlement_account_id=cash)
    before = register.snapshot(asset)
    assert before.events[-2].kind == "settlement"
    for delete in (False, True):
        with raises(ValueError, match="combined correction"):
            register.correct_last_event(asset, disposal, delete_transaction=delete)
    assert register.snapshot(asset) == before
    assert finance.get_account(equipment).balance == 0
    assert finance.get_account(cash).balance == -50


load_tests = make_load_tests(globals())
