from dataclasses import replace
from datetime import date

from asterling_finance.database import Database
from asterling_finance.models import ReportRequest, TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import parse_csv
from tests.unittest_support import fixture, make_load_tests, parametrize, raises


@fixture
def service(tmp_path):
    database = Database(tmp_path / "mortgage.db")
    yield FinanceService(database)
    database.close()


def mortgage(service, *, escrow_account=True):
    checking = service.add_account("Checking", "Checking", 1_000_000)
    loan = service.add_account("Mortgage", "Loan", 25_000_000)
    escrow = service.add_account("Escrow", "Savings", 100_000)
    payment = service.add_transaction(checking, date(2026, 1, 5), "Lender", -250_000, "Mortgage Payment")
    splits = (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Mortgage Interest", -150_000),
        TransactionSplit("Transfer", -30_000, escrow) if escrow_account else TransactionSplit("Escrow Expense", -30_000)
    )
    service.set_transaction_splits(payment, splits)
    return checking, loan, escrow, payment, splits


@parametrize("escrow_account", [True, False])
def test_mortgage_split_balances_and_reports(service, escrow_account):
    checking, loan, escrow, payment, splits = mortgage(service, escrow_account=escrow_account)
    assert [service.get_account(account).balance for account in (checking, loan, escrow)] == [750_000, -24_930_000,
        130_000 if escrow_account else 100_000]
    (entry,) = service.transactions(checking)
    assert (entry.id, entry.amount, entry.running_balance) == (payment, -250_000, 750_000)
    assert "Account: Mortgage" in entry.split_categories
    assert service.transaction_splits(payment) == splits
    expense = 150_000 if escrow_account else 180_000
    request = ReportRequest(fields=("category", "amount"), group_by="category", metric="net")
    report = service.build_report(request)
    assert (report.income, report.spending, report.net) == (0, expense, -expense)
    assert dict(report.series) == (
        {"Mortgage Interest": -150_000}
        if escrow_account
        else {"Mortgage Interest": -150_000, "Escrow Expense": -30_000}
    )
    assert service.monthly_cash_flow([checking, loan, escrow], date(2026, 1, 1), date(2026, 1, 31)) == [
        ("2026-01", 0, expense)
    ]
    assert sum(amount for _, amount in service.breakdown([checking, loan, escrow], "category")) == expense
    assert service.build_report(replace(request, include_transfers=True)).net == -expense

    service.business.configure("Mortgage Test", seed_categories=False)
    roles = {identifier: "expense" for identifier, name,
        _ in service.business.category_roles() if name in {"Mortgage Interest", "Escrow Expense"}}
    service.business.set_category_roles(roles)
    profit = service.business.profit_and_loss(date(2026, 1, 1), date(2026, 1, 31))
    assert (profit.summary.income, profit.summary.spending, profit.summary.net, profit.review_count) == (0, expense,
        -expense, 0)
    verification = service.verify_and_repair_transfer_links()
    assert (verification.missing_entries, verification.ambiguous_entries) == (0, 0)
    assert service.db.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_split_replacement_is_atomic_and_removes_obsolete_counterparts(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    original = service.transactions(loan)[0]
    service.set_transaction_splits(payment, splits)
    assert service.transactions(loan)[0].id == original.id
    with raises(ValueError, match="Account not found"):
        service.set_transaction_splits(payment, (splits[0], splits[1], TransactionSplit("Transfer", -30_000, 9999)))

    assert service.transaction_splits(payment) == splits
    assert service.transactions(loan)[0] == original
    assert service.get_account(escrow).balance == 130_000

    service.set_transaction_splits(payment, (*splits[:2], TransactionSplit("Escrow Expense", -30_000)))
    assert not service.transactions(escrow)
    assert service.get_account(escrow).balance == 100_000
    service.set_transaction_splits(payment, ())
    assert not service.transactions(loan)
    assert service.get_account(loan).balance == -25_000_000
    assert service.transactions(checking)[0].amount == -250_000


def test_dates_states_and_deletion_keep_allocations_together(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    day = date(2025, 12, 31)
    service.update_transaction(payment, day, "Lender", -250_000, "Mortgage Payment", "Backdated")
    assert all(service.transactions(account)[0].date == day for account in (checking, loan, escrow))
    for state in ("pending", "voided", "posted"):
        service.update_transaction_flags([service.transactions(loan)[0].id], state=state)
        assert all(service.transactions(account)[0].state == state for account in (checking, loan, escrow))
        expected = -25_000_000 if state != "posted" else -24_930_000
        assert service.balance_on(loan, day, posted_only=True) == expected
        assert service.get_account(escrow).balance == (100_000 if state == "voided" else 130_000)

    service.delete_transaction(payment)
    assert all(not service.transactions(account) for account in (checking, loan, escrow))
    assert [service.get_account(account).balance for account in (checking, loan, escrow)] == [1_000_000, -25_000_000,
        100_000]


def test_counterparts_and_reconciled_allocations_are_protected(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    with raises(ValueError, match="original split"):
        service.delete_transaction(child.id)

    with raises(ValueError, match="original split"):
        service.update_transaction(child.id, child.date, child.payee, 1, "Expense")

    with raises(ValueError, match="original split"):
        service.update_transaction_flags([child.id], category="Expense")

    with raises(ValueError, match="account allocations"):
        service.delete_account(escrow)

    service.apply_category_to_payee_direction(child.payee, child.amount, "Expense")
    assert service.transactions(loan)[0].category == "Transfer"
    service.reconcile_account(loan, child.date, -24_930_000, [child.id])
    with raises(ValueError, match="reconciliation"):
        service.delete_transaction(payment)

    with raises(ValueError, match="reconciliation"):
        service.set_transaction_splits(payment, ())

    with raises(ValueError, match="reconciliation"):
        service.update_transaction_flags([payment], state="voided")

    with raises(ValueError, match="reconciliation"):
        service.update_transaction(payment, date(2026, 2, 1), "Lender", -250_000, "Mortgage Payment")

    service.undo_latest_reconciliation(loan)
    service.delete_transaction(payment)
    assert not service.transactions(loan)


def test_import_undo_and_database_restore_keep_split_links(service, tmp_path):
    checking = service.add_account("Checking", "Checking", 1_000_000)
    loan = service.add_account("Mortgage", "Loan", 25_000_000)
    document = parse_csv(b"Date,Payee,Amount\n2026-01-05,Lender,-2500.00\n")
    imported = service.commit_import(checking, document)
    payment = service.transactions(checking)[0].id
    service.set_transaction_splits(payment,
        (TransactionSplit("Transfer", -70_000, loan), TransactionSplit("Interest", -180_000)))
    backup = service.db.backup_to(tmp_path / "saved.db")
    service.rollback_import_batch(imported.batch_id)
    assert not service.transactions(checking) and not service.transactions(loan)
    service.db.restore_from(backup)
    assert service.get_account(loan).balance == -24_930_000
    service.delete_transaction(payment)
    assert service.get_account(loan).balance == -25_000_000


def test_invalid_account_allocations_leave_all_balances_intact(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    for account in (checking, 9999):
        with raises(ValueError):
            service.set_transaction_splits(payment, (TransactionSplit("Transfer", -70_000, account), *splits[1:]))

        assert service.transaction_splits(payment) == splits
        assert service.get_account(loan).balance == -24_930_000

    service.set_account_archived(escrow, True)
    with raises(ValueError, match="active account"):
        service.set_transaction_splits(payment,
            (splits[0], TransactionSplit("Mortgage Interest", -151_000), TransactionSplit("Transfer", -29_000, escrow)))


def test_reversing_a_mixed_payment_reverses_principal_and_expense(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    refund = service.add_transaction(checking, date(2026, 1, 6), "Returned payment", 250_000, "Mortgage Payment")
    service.set_transaction_splits(refund,
        tuple(TransactionSplit(line.category, -line.amount, line.account_id) for line in splits))
    assert [service.get_account(account).balance for account in (checking, loan, escrow)] == [1_000_000, -25_000_000,
        100_000]
    assert service.build_report(ReportRequest(fields=("category", "amount"))).net == 0


def test_import_linker_cannot_relink_a_split_counterpart(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    with raises(ValueError, match="original split"):
        service.link_imported_transfer(child.id, escrow)

    assert service.get_account(escrow).balance == 130_000
    assert service.transactions(loan)[0].transfer_group is None


def test_recategorizing_split_keeps_destination_ids_and_metadata(service, tmp_path):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    receipt = tmp_path / "principal-note.txt"
    receipt.write_text("Mortgage principal allocation", encoding="utf-8")
    attachment_id = service.add_attachment(child.id, receipt)
    service.update_transaction_labels([child.id], ("Loan payment",), mode="replace")
    service.update_transaction_flags([child.id], clearance="cleared", reviewed=True, tax_related=True)
    service.add_transaction(loan, date(2026, 1, 6), "Fee", -5, "Fees")
    service.set_transaction_splits(payment, (splits[0], TransactionSplit("Interest", splits[1].amount), splits[2]))
    saved = service.transactions(loan)[0]
    assert saved.id == child.id
    assert (saved.labels, saved.clearance, saved.is_reviewed, saved.is_tax_related) == (("Loan payment",), "cleared",
        True, True)
    assert service.list_attachments(saved.id)[0].id == attachment_id


def test_changing_state_propagates_only_state_to_destination_entries(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    changed = service.update_transaction_flags([payment], state="pending", clearance="cleared", reviewed=True,
        tax_related=True)
    assert changed == 1
    saved = service.transactions(loan)[0]
    assert saved.state == "pending"
    assert (saved.clearance, saved.is_reviewed, saved.is_tax_related) == (child.clearance, child.is_reviewed,
        child.is_tax_related)


def test_reordering_same_account_allocations_preserves_the_correct_entries(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    service.set_transaction_splits(
        payment,
        (TransactionSplit("Transfer", -10_000, loan), TransactionSplit("Transfer", -20_000, loan),
            TransactionSplit("Interest", -220_000)),
    )
    original = {row.amount: row.id for row in service.transactions(loan)}
    service.set_transaction_splits(
        payment,
        (TransactionSplit("Transfer", -30_000, loan), TransactionSplit("Interest", -210_000),
            TransactionSplit("Transfer", -10_000, loan)),
    )
    saved = {row.amount: row.id for row in service.transactions(loan)}
    assert saved[10_000] == original[10_000]
    assert saved[30_000] == original[20_000]
    assert len(service.transaction_splits(payment)) == 3
    assert service.db.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_category_edits_retain_reconciled_and_archived_account_allocations(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    service.reconcile_account(loan, child.date, -24_930_000, [child.id])
    service.set_account_archived(escrow, True)
    service.set_transaction_splits(payment, (splits[2], TransactionSplit("Interest", -150_000), splits[0]))
    assert service.transactions(loan)[0].id == child.id
    assert service.transactions(loan)[0].clearance == "reconciled"
    assert service.get_account(escrow).balance == 130_000


def test_sparse_split_positions_are_replaced_without_link_collisions(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    with service.db.connection:
        service.db.connection.execute(
            "INSERT INTO transaction_splits(transaction_id, position, category_id, amount) "
            "SELECT transaction_id, 100, category_id, amount FROM transaction_splits WHERE transaction_id = ? AND position = 1",
            (payment,),
        )
        service.db.connection.execute("DELETE FROM transaction_splits WHERE transaction_id = ? AND position = 1",
            (payment,))

    service.set_transaction_splits(payment, (splits[0], TransactionSplit("Interest", -150_000), splits[2]))
    assert service.get_account(loan).balance == -24_930_000
    assert service.db.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_payee_bulk_classification_skips_split_counterparts(service):
    checking, loan, escrow, payment, splits = mortgage(service)
    child = service.transactions(loan)[0]
    assert service.matching_payee_direction_count(child.payee, child.amount) == 0
    assert service.matching_payee_direction_label_count(child.payee, child.amount, ("Personal",)) == 0
    assert service.apply_category_to_payee_direction(child.payee, child.amount, "Personal Expense") == 0
    assert service.apply_labels_to_payee_direction(child.payee, child.amount, ("Personal",)) == 0
    assert service.transactions(loan)[0].labels == ()


def test_report_transfer_filter_uses_the_same_snapshot_as_its_rows(service, monkeypatch):
    checking, loan, escrow, payment, splits = mortgage(service)
    other = Database(service.db.path)
    search = service.search_transactions

    def change_after_read(*args, **kwargs):
        rows = search(*args, **kwargs)
        FinanceService(other).set_transaction_splits(payment, ())
        return rows

    monkeypatch.setattr(service, "search_transactions", change_after_read)
    try:
        report = service.build_report(ReportRequest(fields=("category", "amount"), account_ids=(checking,)))
        assert (report.income, report.spending, report.net) == (0, 150_000, -150_000)
    finally:
        other.close()


def test_bulk_split_state_changes_cover_multiple_database_batches(service):
    checking = service.add_account("Checking", "Checking", 1_000_000)
    loan = service.add_account("Mortgage", "Loan", 25_000_000)
    payments = []
    with service.db.connection.atomic():
        for _ in range(610):
            payment = service.add_transaction(checking, date(2026, 1, 5), "Lender", -100, "Mortgage Payment")
            service.set_transaction_splits(payment,
                (TransactionSplit("Transfer", -70, loan), TransactionSplit("Interest", -30)))
            payments.append(payment)

    assert service.update_transaction_flags(payments, state="pending", reviewed=True) == len(payments)
    assert all(entry.state == "pending" and entry.is_reviewed for entry in service.transactions(checking))
    assert all(entry.state == "pending" and not entry.is_reviewed for entry in service.transactions(loan))
    assert service.balance_on(loan, date(2026, 1, 31), posted_only=True) == -25_000_000
    assert service.get_account(loan).balance == -25_000_000 + 70 * len(payments)
    with raises(ValueError, match="original split"):
        service.check_split_counterpart_edit(iter(payments + [service.transactions(loan)[-1].id]))


load_tests = make_load_tests(globals())
