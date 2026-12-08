from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import date

from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import (CSVDateOrderRequired, ImportDocument, ImportedTransaction, parse_csv,
    parse_import_documents, parse_import_file, parse_ofx, parse_ofx_documents)
from tests.unittest_support import fixture, make_load_tests, parametrize, raises

ALLY_QFX = b"""OFXHEADER:100
DATA:OFXSGML
VERSION:102
SECURITY:NONE
ENCODING:USASCII

<OFX>
<SIGNONMSGSRSV1><SONRS><FI><ORG>Ally Bank<FID>12345</FI></SONRS></SIGNONMSGSRSV1>
<BANKMSGSRSV1><STMTTRNRS><STMTRS>
<CURDEF>USD
<BANKACCTFROM><BANKID>124003116<ACCTID>123456789<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST>
<STMTTRN>
<TRNTYPE>DEBIT<DTPOSTED>20260715000000.000[-5:EST]<TRNAMT>-12.34
<FITID>ally-1<NAME>Corner Store<MEMO>Weekly shop
</STMTTRN>
<STMTTRN>
<TRNTYPE>CREDIT<DTPOSTED>20260716000000<TRNAMT>100.00
<FITID>ally-2<NAME>Employer
</STMTTRN>
<STMTTRN>
<TRNTYPE>XFER<DTPOSTED>20260717000000<TRNAMT>-50.00
<FITID>ally-3<NAME>Transfer to Savings
</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>137.66<DTASOF>20260717120000.000[-5:EST]</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
"""


@fixture
def service(tmp_path):
    database = Database(tmp_path / "imports.db")
    yield FinanceService(database)
    database.close()


def test_qfx_parse_preview_import_deduplicate_and_rollback(service):
    document = parse_ofx(ALLY_QFX, "ally-download.qfx", "qfx")
    assert document.institution == "Ally Bank"
    assert document.account_mask == "6789"
    assert document.account_key != "123456789"
    assert document.account_type == "CHECKING"
    assert document.currency == "USD"
    assert document.ledger_balance == 13_766
    assert document.balance_date == date(2026, 7, 17)
    assert [transaction.amount for transaction in document.transactions] == [-1234, 10_000, -5000]
    assert document.transactions[-1].category_hint == "Transfer"

    account_id = service.add_account("Ally Checking", "Checking", 10_000)
    manual_id = service.add_transaction(account_id, date(2026, 7, 20), "Manual", -100, "Other")
    preview = service.preview_import(account_id, document)
    assert preview.imported_count == 3
    assert preview.duplicate_count == 0
    assert preview.projected_balance == 13_766
    assert preview.reconciliation_difference == 0

    categories = {document.transactions[0].external_id: "Groceries", document.transactions[1].external_id: "Salary"}
    result = service.commit_import(account_id, document, categories)
    assert result.imported_count == 3
    assert result.duplicate_count == 0
    assert service.suggest_import_account(document) == account_id
    other = service.add_account("Other Checking", "Checking", account_last_four="6789")
    with raises(ValueError, match="already linked to Ally Checking"):
        service.commit_import(other, document)

    assert not service.transactions(other)
    assert service.suggested_category("Corner Store") == "Groceries"
    assert [transaction.category for transaction in service.transactions(account_id)] == ["Groceries", "Salary",
        "Transfer", "Other"]
    assert [transaction.clearance for transaction in service.transactions(account_id)] == ["cleared", "cleared",
        "cleared", ""]

    repeated = service.preview_import(account_id, document)
    assert repeated.imported_count == 0
    assert repeated.duplicate_count == 3
    with raises(ValueError, match="already been imported"):
        service.commit_import(account_id, document)

    batch = service.latest_import_batch(account_id)
    assert batch is not None
    assert batch.id == result.batch_id
    assert service.rollback_import_batch(batch.id) == 3
    remaining = service.transactions(account_id)
    assert [transaction.id for transaction in remaining] == [manual_id]
    assert service.suggest_import_account(document) == other
    assert service.commit_import(other, document).imported_count == 3


def test_ofx_family_formats_share_transaction_identity(service):
    qfx = parse_ofx(ALLY_QFX, "activity.qfx", "qfx")
    qbo = parse_ofx(ALLY_QFX, "activity.qbo", "qbo")
    ofx = parse_ofx(ALLY_QFX, "activity.ofx", "ofx")
    assert (
        [transaction.external_id for transaction in qfx.transactions]
        == [transaction.external_id for transaction in qbo.transactions]
        == [transaction.external_id for transaction in ofx.transactions]
    )

    account_id = service.add_account("Checking", "Checking")
    service.commit_import(account_id, qfx)
    assert service.preview_import(account_id, qbo).imported_count == 0
    assert service.preview_import(account_id, ofx).imported_count == 0


def test_qfx_round_trip_keeps_exact_cents_for_large_amounts(service, tmp_path):
    day = date(2026, 11, 30)
    account = service.add_account("Checking", "Checking")
    amount = -9_007_199_254_740_991
    service.add_transaction(account, day, "Synthetic Vendor", amount, "Other")
    path = tmp_path / "exact.qfx"
    service.export_qfx(path, account, day, day)

    document = parse_import_file(path)
    assert document.transactions[0].amount == amount
    assert document.ledger_balance == amount


def test_qfx_export_entries_and_balance_share_a_read_snapshot(service, tmp_path, monkeypatch):
    day = date(2026, 11, 30)
    account = service.add_account("Checking", "Checking")
    service.add_transaction(account, day, "Original customer", 100, "Income")
    original_balance = service.balance_on

    with closing(Database(service.db.path)) as other:

        def post_before_reading_balance(*args):
            FinanceService(other).add_transaction(account, day, "Another customer", 200, "Income")
            return original_balance(*args)

        monkeypatch.setattr(service, "balance_on", post_before_reading_balance)
        path = tmp_path / "consistent.qfx"
        assert service.export_qfx(path, account, day, day) == 1

    document = parse_import_file(path)
    assert document.ledger_balance == document.transactions[0].amount == 100
    assert service.get_account(account).balance == 300


def test_import_preview_reads_balance_and_duplicates_in_one_snapshot(service, monkeypatch):
    account = service.add_account("Checking", "Checking")
    day = date(2026, 11, 30)
    document = parse_csv(b"Date,Payee,Amount\n2026-11-30,Employer,25.00\n")
    original_get_account = service.get_account

    with closing(Database(service.db.path)) as other:
        writer = FinanceService(other)

        def read_then_post(account_id):
            result = original_get_account(account_id)
            writer.add_transaction(account, day, "Employer", 2_500, "Income")
            return result

        monkeypatch.setattr(service, "get_account", read_then_post)
        preview = service.preview_import(account, document)
        assert (preview.imported_count, preview.balance_before, preview.projected_balance) == (1, 0, 2_500)

        refreshed = writer.preview_import(account, document)
        assert (refreshed.imported_count, refreshed.balance_before, refreshed.projected_balance) == (0, 2_500, 2_500)


def test_non_usd_ofx_is_rejected_before_import():
    with raises(ValueError, match="supports USD imports only.*EUR"):
        parse_ofx(ALLY_QFX.replace(b"<CURDEF>USD", b"<CURDEF>EUR"))


def test_duplicate_merge_preserves_every_import_identity(service):
    account_id = service.add_account("Checking", "Checking")
    first = service.add_transaction(account_id, date(2026, 7, 15), "Shop", -1234, "Other",
        external_id="ofx:account:first")
    second = service.add_transaction(account_id, date(2026, 7, 15), "Shop", -1234, "Other",
        external_id="ofx:account:second")
    service.merge_duplicate(first, second)

    identities = {
        row[0]
        for row in service.db.connection.execute(
            """SELECT external_id FROM transaction_external_ids
               WHERE transaction_id = ?""",
            (first,),
        )
    }
    assert identities == {"ofx:account:first", "ofx:account:second"}

    repeated = ImportDocument(source_name="repeat.qfx", source_format="QFX", source_hash="repeat", institution="Bank",
        account_key=None, account_mask=None, account_type="CHECKING", currency="USD",
        transactions=(ImportedTransaction("ofx:account:second", date(2026, 7, 15), "Shop", -1234),))
    assert service.preview_import(account_id, repeated).duplicate_count == 1


def test_explicit_balance_adjustment_is_recorded_and_rolled_back(service):
    document = parse_ofx(ALLY_QFX.replace(b"<BALAMT>137.66", b"<BALAMT>140.00"), "ally-adjustment.qfx", "qfx")
    account_id = service.add_account("Checking", "Checking", 10_000)
    preview = service.preview_import(account_id, document)
    assert preview.reconciliation_difference == 234

    result = service.commit_import(account_id, document, add_balance_adjustment=True)
    assert result.adjustment_amount == 234
    assert service.balance_on(account_id, date(2026, 7, 17)) == 14_000
    transactions = service.transactions(account_id)
    assert transactions[-1].payee == "Balance Adjustment"
    assert transactions[-1].amount == 234
    assert service.breakdown([account_id], "category", income=True) == [("Uncategorized", 10_000)]

    assert service.rollback_import_batch(result.batch_id) == 4
    assert service.transactions(account_id) == []


def test_trusted_bank_download_imports_deduplicates_and_reconciles(service):
    document = parse_ofx(ALLY_QFX.replace(b"<BALAMT>137.66", b"<BALAMT>140.00"), "ally-statement.qfx", "qfx")
    account_id = service.add_account("Checking", "Checking", 10_000, account_last_four="6789")

    preview, result = service.commit_reconciled_import(account_id, document, confirmed_adjustment=234)

    assert preview.imported_count == 3
    assert result is not None
    assert result.imported_count == 3
    assert result.adjustment_amount == 234
    assert service.balance_on(account_id, date(2026, 7, 17)) == 14_000

    repeated, repeated_result = service.commit_reconciled_import(account_id, document)
    assert repeated.imported_count == 0
    assert repeated.duplicate_count == 3
    assert repeated.reconciliation_difference == 0
    assert repeated_result is None


def test_bank_download_uses_posted_balance_and_requires_adjustment_consent(service):
    statement = parse_ofx(ALLY_QFX, "statement.qfx", "qfx")
    account_id = service.add_account("Checking", "Checking", 10_000)
    pending = service.add_transaction(account_id, statement.balance_date, "Pending", -1_000, "Bills")
    service.update_transaction_flags((pending,), state="pending")
    preview, result = service.commit_reconciled_import(account_id, statement)
    assert preview.reconciliation_difference == result.adjustment_amount == 0
    assert service.balance_on(account_id, statement.balance_date, posted_only=True) == 13_766
    service.update_transaction_flags((pending,), state="voided")
    assert service.get_account(account_id).balance == 13_766

    mismatch = parse_ofx(ALLY_QFX.replace(b"137.66", b"140.00"), "unmatched.qfx", "qfx")
    preview, result = service.commit_reconciled_import(account_id, mismatch)
    assert preview.reconciliation_difference == 234 and result is None
    assert service.get_account(account_id).balance == 13_766
    service.add_transaction(account_id, statement.balance_date, "Late entry", 100, "Income")
    with raises(ValueError, match="balance difference changed"):
        service.commit_reconciled_import(account_id, mismatch, confirmed_adjustment=234)

    assert service.get_account(account_id).balance == 13_866

    service.add_transaction(account_id, date(2026, 7, 20), "Later activity", 200, "Income")
    undated_statement = replace(mismatch, balance_date=None)
    assert service.preview_import(account_id, undated_statement).reconciliation_difference == 134


def test_csv_rejects_extra_fields_and_exports_formula_like_text_safely(service, tmp_path):
    with raises(ValueError, match="CSV row 3: Too many fields"):
        parse_csv(b"Date,Payee,Amount\n2026-07-01,Vendor,1.00\n,,,extra\n")

    day = date(2026, 7, 1)
    account = service.add_account("+Checking", "Checking")
    service.add_transaction(account, day, "=1+1", -150, "-Expense", "@memo", labels=("+label",))
    export = tmp_path / "ledger.csv"
    service.export_csv(export, (account,), day, day)
    assert "'+Checking,2026-07-01,'=1+1,1.50,,'-Expense,'+label,'@memo" in export.read_text()


def test_import_matches_an_existing_manual_transaction_once(service):
    document = parse_ofx(ALLY_QFX, "ally-statement.qfx", "qfx")
    account_id = service.add_account("Checking", "Checking", 10_000)
    manual_id = service.add_transaction(account_id, date(2026, 7, 15), "Corner Store", -1234, "Groceries")

    preview = service.preview_import(account_id, document)
    assert preview.imported_count == 2
    assert preview.duplicate_count == 1
    assert preview.reconciliation_difference == 0

    result = service.commit_import(account_id, document)
    assert result.imported_count == 2
    assert result.duplicate_count == 1
    transaction_ids = [transaction.id for transaction in service.transactions(account_id)]
    assert transaction_ids.count(manual_id) == 1


def test_ally_csv_profile_signs_and_stable_fingerprints():
    source = b"""Date,Time,Amount,Type,Description
07/15/2026,12:00 PM,12.34,Debit,Market
07/16/2026,9:00 AM,$25.00,Credit,Refund
07/17/2026,9:00 AM,50.00,Transfer,Move Money
"""
    document = parse_csv(source, "account.csv")
    repeated = parse_csv(source, "account.csv")

    assert document.institution == "Ally Bank"
    assert [transaction.amount for transaction in document.transactions] == [-1234, 2500, 5000]
    assert document.transactions[-1].category_hint == "Transfer"
    assert [transaction.external_id for transaction in document.transactions] == [
        transaction.external_id for transaction in repeated.transactions
    ]


def test_csv_debit_credit_columns_and_validation():
    document = parse_csv(b"Date,Payee,Debit,Credit,Memo\n2026-07-17,Cafe,4.25,,Breakfast\n2026-07-18,Refund,,2.00,\n",
        "generic.csv")
    assert [transaction.amount for transaction in document.transactions] == [-425, 200]
    assert document.transactions[0].memo == "Breakfast"

    with raises(ValueError, match="needs Date"):
        parse_csv(b"When,Who,Value\n2026-07-17,Cafe,1.00\n")


def test_csv_requires_a_choice_for_ambiguous_dates_and_keeps_year_first_dates(tmp_path):
    source = tmp_path / "statement.csv"
    source.write_bytes(b"Date,Payee,Amount\n2026/01/17,Cafe,1.00\n03/04/2026,Market,12.00\n04-03-26,Shop,7.00\n")
    with raises(CSVDateOrderRequired, match="03/04/2026"):
        parse_import_documents(source)

    month_first = parse_import_file(source, csv_date_order="month_first")
    day_first = parse_import_file(source, csv_date_order="day_first")
    assert [item.date for item in month_first.transactions] == [date(2026, 1, 17), date(2026, 3, 4), date(2026, 4, 3)]
    assert [item.date for item in day_first.transactions] == [date(2026, 1, 17), date(2026, 4, 3), date(2026, 3, 4)]


def test_csv_unambiguous_dates_and_invalid_explicit_order():
    source = b"Date,Payee,Amount\n29/02/2024,Cafe,1.00\n03/03/26,Market,12.00\n"
    assert [item.date for item in parse_csv(source).transactions] == [date(2024, 2, 29), date(2026, 3, 3)]
    with raises(ValueError, match="CSV row 2: .*Month first"):
        parse_csv(source, date_order="month_first")

    with raises(ValueError, match="CSV row 2: Unsupported date"):
        parse_csv(b"Date,Payee,Amount\n29/02/2026,Cafe,1.00\n")


def test_csv_uses_account_endings_without_storing_full_numbers():
    header = b"Date,Payee,Amount,Account Number\n"
    first = b"2026-04-03,Cafe,1.00,0000000042\n"
    complete = parse_csv(header + first + b"2026-04-04,Market,2.00,0000-0000-42\n")
    assert complete.account_mask == "0042"
    assert complete.account_key is None
    assert "0000000042" not in repr(complete)
    partial = parse_csv(header + first + b"2026-04-04,Market,2.00,\n")
    assert partial.account_mask == "0042"
    assert not partial.account_mask_complete
    with raises(ValueError, match="conflicting account numbers"):
        parse_csv(header + first + b"2026-04-04,Market,2.00,1111000042\n")


def test_csv_compares_all_account_columns_and_blocks_multi_account_exports():
    header = b"Date,Payee,Amount,Account Number,Account Last Four\n"
    valid = parse_csv(header + b"2026-04-03,Cafe,1.00,0000000042,0042\n2026-04-04,Store,2.00,****0042,\n")
    assert valid.account_mask == "0042"
    assert valid.account_mask_complete
    with raises(ValueError, match="conflicting account numbers"):
        parse_csv(header + b"2026-04-03,Cafe,1.00,0000000042,1234\n")

    with raises(ValueError, match="duplicate account headings"):
        parse_csv(b"Date,Payee,Amount,Account Number,Account Number\n2026-04-03,Cafe,1.00,0042,1234\n")

    with raises(ValueError, match="more than one account"):
        parse_csv(
            b"Account,Date,Payee,Debit,Credit,Category,Labels,Memo\n"
            b"Checking,2026-04-03,Cafe,1.00,,Meals,,\n"
            b"Savings,2026-04-04,Refund,,2.00,Other,,\n"
        )


def test_incomplete_or_shared_csv_endings_cannot_verify_an_account(service):
    checking = service.add_account("Checking", "Checking", account_last_four="0042")
    savings = service.add_account("Savings", "Savings", account_last_four="1234")
    document = parse_csv(b"Date,Payee,Amount,Account Last Four\n2026-04-03,Cafe,1.00,0042\n2026-04-04,Store,2.00,\n")
    assert service.preview_import(checking, document).destination_match is None
    with raises(ValueError, match="ends in 0042, but Savings ends in 1234"):
        service.preview_import(savings, document)

    complete = replace(document, account_mask_complete=True)
    assert service.preview_import(checking, complete).destination_match
    service.add_account("Other Checking", "Checking", account_last_four="0042")
    assert service.suggest_import_account(complete) is None
    assert service.preview_import(checking, complete).destination_match is None


def test_qfx_rejects_multiple_accounts():
    second = ALLY_QFX.replace(b"123456789", b"987654321").replace(b"ally-1", b"other-1")
    combined = ALLY_QFX.replace(b"</OFX>", b"") + second.replace(
        b"OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:USASCII\n\n<OFX>", b"")
    with raises(ValueError, match="multiple accounts"):
        parse_ofx(combined, "two-accounts.qfx")


def test_general_qfx_parser_returns_each_account_separately(tmp_path):
    second = (
        ALLY_QFX.replace(b"123456789", b"987654321")
        .replace(b"<ACCTTYPE>CHECKING", b"<ACCTTYPE>SAVINGS")
        .replace(b"ally-1", b"other-1")
    )
    combined = ALLY_QFX.replace(b"</OFX>", b"") + second.replace(
        b"OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:USASCII\n\n<OFX>", b"")
    documents = parse_ofx_documents(combined, "two-accounts.qfx")

    assert len(documents) == 2
    assert [document.account_mask for document in documents] == ["6789", "4321"]
    assert [document.account_type for document in documents] == ["CHECKING", "SAVINGS"]
    assert documents[0].account_key != documents[1].account_key
    assert documents[0].transactions[0].external_id != (documents[1].transactions[0].external_id)

    path = tmp_path / "two-accounts.qfx"
    path.write_bytes(combined)
    assert len(parse_import_documents(path)) == 2
    with raises(ValueError, match="File → Import File"):
        parse_import_file(path)


def test_qfx_parser_supports_loan_statement_accounts():
    loan_qfx = b"""OFXHEADER:100

<OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>Ally Bank</FI></SONRS></SIGNONMSGSRSV1>
<LOANMSGSRSV1><LOANSTMTTRNRS><LOANSTMTRS><CURDEF>USD
<LOANACCTFROM><LOANACCTID>123456789<LOANACCTTYPE>AUTO</LOANACCTFROM>
<LOANTRANLIST><LOANSTMTTRN><LOANTRNTYPE>PAYMENT<DTPOSTED>20260701
<TRNAMT>100.00<FITID>loan-payment<NAME>Monthly payment</LOANSTMTTRN>
</LOANTRANLIST><PRINBAL><BALAMT>900.00<DTASOF>20260701</PRINBAL>
</LOANSTMTRS></LOANSTMTTRNRS></LOANMSGSRSV1></OFX>"""

    document = parse_ofx(loan_qfx, "loan.qfx")

    assert document.account_type == "LOAN"
    assert document.account_mask == "6789"
    assert document.ledger_balance == -90_000
    assert document.transactions[0].amount == 10_000
    assert document.transactions[0].category_hint == "Transfer"


def test_qfx_parser_does_not_borrow_account_identity_or_silently_drop_transactions():
    unidentified = ALLY_QFX.replace(b"<ACCTID>123456789", b"").replace(b"ally-1", b"unidentified-1")
    unidentified = unidentified.replace(b"</STMTTRN>", b"<BANKACCTTO><ACCTID>987654321</BANKACCTTO></STMTTRN>", 1)
    combined = ALLY_QFX.replace(b"</OFX>", b"") + unidentified[unidentified.index(b"<OFX>") + len(b"<OFX>") :]
    identified, unidentified = parse_ofx_documents(combined, "two-accounts.qfx")
    assert identified.account_mask == "6789"
    assert unidentified.account_key is None
    assert unidentified.account_mask is None

    with raises(ValueError, match="incomplete or unexpected transaction"):
        parse_ofx(ALLY_QFX.replace(b"</STMTTRN>", b"", 1))

    with raises(ValueError, match="incomplete account statement"):
        parse_ofx(ALLY_QFX.replace(b"</STMTRS>", b"", 1))


def test_qfx_masked_ids_do_not_link_or_merge_distinct_statements(service):
    first = ALLY_QFX.replace(b"123456789", b"XXXX6789")
    second = first.replace(b"ally-", b"other-")
    combined = first.replace(b"</OFX>", b"") + second[second.index(b"<OFX>") + len(b"<OFX>") :]
    documents = parse_ofx_documents(combined)
    assert len(documents) == 2
    assert all(item.account_mask == "6789" and item.linkable_account_key is None for item in documents)

    checking = service.add_account("Checking", "Checking")
    other = service.add_account("Other Checking", "Checking")
    service.commit_import(checking, documents[0])
    assert service.preview_import(other, documents[1]).destination_match is None
    assert service.commit_import(other, documents[1]).imported_count == 3


def test_undo_import_keeps_a_manual_entry_that_absorbed_an_imported_duplicate(service):
    account = service.add_account("Checking", "Checking")
    day = date(2026, 3, 1)
    manual = service.add_transaction(account, day, "Original Vendor", -500, "Supplies")
    document = parse_csv(b"Date,Payee,Amount\n2026-03-01,Bank Vendor,-5.00\n")
    result = service.commit_import(account, document)
    imported = next(row.id for row in service.transactions(account) if row.id != manual)
    service.merge_duplicate(manual, imported)

    assert service.rollback_import_batch(result.batch_id) == 0
    assert [row.id for row in service.transactions(account)] == [manual]
    assert service.preview_import(account, document).duplicate_count == 1


def test_undo_import_requires_undoing_reconciliation_first(service):
    account = service.add_account("Checking", "Checking")
    document = parse_csv(b"Date,Payee,Amount\n2026-03-01,Vendor,-5.00\n")
    result = service.commit_import(account, document)
    transaction = service.transactions(account)[0]
    service.reconcile_account(account, transaction.date, -500, [transaction.id])
    with raises(ValueError, match="Undo the account reconciliations"):
        service.rollback_import_batch(result.batch_id)

    assert service.transactions(account)[0].clearance == "reconciled"
    assert service.undo_latest_reconciliation(account) == 1
    assert service.rollback_import_batch(result.batch_id) == 1


def test_qfx_parser_rejects_unsupported_investment_accounts():
    investment_qfx = (
        b"<OFX><INVSTMTTRNRS><INVSTMTRS><INVACCTFROM><ACCTID>1234</INVACCTFROM></INVSTMTRS></INVSTMTTRNRS></OFX>"
    )
    with raises(ValueError, match="investment account"):
        parse_ofx_documents(investment_qfx)


def test_initial_import_infers_opening_balance_without_adjustment(service):
    account_id = service.add_account("New Checking", "Checking", 999)
    document = parse_ofx(ALLY_QFX, "ally-history.qfx")

    inferred, result = service.initialize_account_from_import(account_id, document)

    assert inferred == 10_000
    assert result.imported_count == 3
    assert result.adjustment_amount == 0
    assert service.get_account(account_id).opening_balance == 10_000
    assert service.get_account(account_id).balance == document.ledger_balance
    assert all(transaction.payee != "Balance Adjustment" for transaction in service.transactions(account_id))


def test_initial_import_uses_reviewed_category_overrides(service):
    account_id = service.add_account("New Checking", "Checking")
    document = parse_ofx(ALLY_QFX, "ally-history.qfx")
    first = document.transactions[0]

    service.initialize_account_from_import(account_id, document, {first.external_id: "Reviewed Category"})

    transaction = next(row for row in service.transactions(account_id) if row.payee == first.payee)
    assert transaction.category == "Reviewed Category"


def test_initial_csv_import_retains_manual_opening_balance(service):
    account_id = service.add_account("New Card", "Credit Card", -5_000)
    document = parse_csv(b"Date,Description,Amount\n2026-07-17,Coffee,-4.25\n", "card-history.csv")

    inferred, result = service.initialize_account_from_import(account_id, document)

    assert inferred is None
    assert result.imported_count == 1
    assert service.get_account(account_id).opening_balance == -5_000


def test_import_creates_and_deduplicates_clear_transfer_counterpart(service):
    checking = service.add_account("New Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    document = parse_ofx(ALLY_QFX, "ally-history.qfx")

    result = service.commit_import(checking, document)
    checking_transfer = next(
        transaction for transaction in service.transactions(checking) if transaction.category == "Transfer"
    )
    savings_transfer = service.transactions(savings)[0]

    assert result.linked_transfer_count == 1
    assert result.created_counterpart_count == 1
    assert checking_transfer.payee == "Savings"
    assert savings_transfer.payee == "New Checking"
    assert checking_transfer.amount == -savings_transfer.amount
    assert checking_transfer.transfer_group == savings_transfer.transfer_group
    assert service.get_account(checking).balance + service.get_account(savings).balance == 8_766

    matching_download = ImportDocument(
        source_name="savings.qfx",
        source_format="QFX",
        source_hash="savings",
        institution="Ally Bank",
        account_key="savings-key",
        account_mask=None,
        account_type="SAVINGS",
        currency="USD",
        transactions=(
            ImportedTransaction("qfx:savings:transfer-1", date(2026, 7, 17), "Transfer from New Checking", 5_000,
                category_hint="Transfer"),
        ),
    )
    preview, duplicate_result = service.commit_reconciled_import(savings, matching_download)

    assert preview.duplicate_count == 1
    assert duplicate_result is None
    assert len(service.transactions(savings)) == 1
    assert service.rollback_import_batch(result.batch_id) == 4
    assert service.transactions(checking) == []
    assert service.transactions(savings) == []


def test_known_transfer_cannot_also_match_a_second_statement_entry(service):
    account = service.add_account("Checking", "Checking")
    day = date(2026, 7, 17)
    first = ImportedTransaction("transfer-1", day, "Online transfer", 5_000, category_hint="Transfer")
    second = replace(first, external_id="transfer-2")
    document = ImportDocument("checking.qfx", "QFX", "checking", "Bank", "checking", None, "CHECKING", "USD", (first,))
    service.commit_import(account, document)

    statement = replace(document, transactions=(second, first), ledger_balance=10_000, balance_date=day)
    preview, result = service.commit_reconciled_import(account, statement)
    assert (preview.imported_count, preview.duplicate_count, preview.reconciliation_difference) == (1, 1, 0)
    assert result.imported_count == 1
    assert service.get_account(account).balance == 10_000


def test_opposite_imported_transfers_are_linked_without_guessing(service):
    checking = service.add_account("Household Checking", "Checking")
    savings = service.add_account("Rainy Day Savings", "Savings")

    def transfer_document(source: str, external_id: str, amount: int) -> ImportDocument:
        return ImportDocument(
            source_name=source,
            source_format="QFX",
            source_hash=source,
            institution="Bank",
            account_key=source,
            account_mask=None,
            account_type=None,
            currency="USD",
            transactions=(
                ImportedTransaction(external_id, date(2026, 7, 18), "Online transfer", amount, category_hint="Transfer"
                ),
            ),
        )

    first = service.commit_import(checking, transfer_document("checking.qfx", "checking-transfer", -10_000))
    checking_ids_before = [transaction.id for transaction in service.transactions(checking)]
    checking_balance_before = service.get_account(checking).balance
    transaction_count_before = service.db.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    second = service.commit_import(savings, transfer_document("savings.qfx", "savings-transfer", 10_000))
    checking_transfer = service.transactions(checking)[0]
    savings_transfer = service.transactions(savings)[0]

    assert first.linked_transfer_count == 0
    assert second.linked_transfer_count == 1
    assert second.created_counterpart_count == 0
    assert checking_transfer.transfer_group == savings_transfer.transfer_group
    assert checking_transfer.payee == "Rainy Day Savings"
    assert savings_transfer.payee == "Household Checking"
    assert service.get_account(checking).balance + service.get_account(savings).balance == 0
    assert service.get_account(checking).balance == checking_balance_before
    assert [transaction.id for transaction in service.transactions(checking)] == (checking_ids_before)
    assert (
        service.db.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == transaction_count_before + 1
    )


def test_unmatched_imported_transfer_can_be_assigned_to_an_account(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    document = ImportDocument(
        source_name="checking.qfx",
        source_format="QFX",
        source_hash="checking",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("ambiguous-transfer", date(2026, 7, 18), "Online transfer", -2_500,
                category_hint="Transfer"),
        ),
    )

    result = service.commit_import(checking, document)
    unmatched = service.unlinked_imported_transfers(result.batch_id)
    assert len(unmatched) == 1

    service.link_imported_transfer(unmatched[0].id, savings)

    checking_transfer = service.transactions(checking)[0]
    savings_transfer = service.transactions(savings)[0]
    assert checking_transfer.transfer_group == savings_transfer.transfer_group
    assert checking_transfer.amount == -savings_transfer.amount
    assert service.unlinked_imported_transfers(result.batch_id) == []


def test_later_transfer_link_reclassifies_an_existing_counterpart(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    document = ImportDocument(
        source_name="checking.qfx",
        source_format="QFX",
        source_hash="later-link",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("later-link-source", date(2026, 7, 18), "Online transfer", -2_500,
                category_hint="Transfer"),
        ),
    )
    result = service.commit_import(checking, document)
    source = service.unlinked_imported_transfers(result.batch_id)[0]
    counterpart_id = service.add_transaction(savings, date(2026, 7, 18), "Deposit", 2_500, "Uncategorized")
    balances_before = {checking: service.get_account(checking).balance, savings: service.get_account(savings).balance}
    transaction_ids_before = {row[0] for row in service.db.connection.execute("SELECT id FROM transactions")}

    service.link_imported_transfer(source.id, savings)

    checking_transaction = service.transactions(checking)[0]
    savings_transactions = service.transactions(savings)
    assert [transaction.id for transaction in savings_transactions] == [counterpart_id]
    assert checking_transaction.transfer_group == savings_transactions[0].transfer_group
    assert checking_transaction.category == savings_transactions[0].category == "Transfer"
    assert {row[0] for row in service.db.connection.execute("SELECT id FROM transactions")} == transaction_ids_before
    assert {checking: service.get_account(checking).balance, savings: service.get_account(savings).balance
    } == balances_before


def test_approved_transfer_account_identifier_is_reused(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    first_document = ImportDocument(
        source_name="checking-one.qfx",
        source_format="QFX",
        source_hash="checking-one",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("first", date(2026, 7, 10), "Online transfer to account x2468", -2_500,
                category_hint="Transfer"),
            ImportedTransaction("second", date(2026, 7, 12), "Online transfer to account x2468", -1_000,
                category_hint="Transfer"),
        ),
    )

    first_result = service.commit_import(checking, first_document)
    unlinked = service.unlinked_imported_transfers(first_result.batch_id)
    assert len(unlinked) == 2

    service.link_imported_transfer(unlinked[0].id, savings)

    counterpart = service.add_transaction(savings, date(2026, 7, 12), "Payout", 1_000, "Payout")
    splits = (TransactionSplit("Sales", 1_200), TransactionSplit("Fees", -200))
    service.set_transaction_splits(counterpart, splits)
    savings_balance = service.get_account(savings).balance
    assert service.link_mapped_imported_transfers(first_result.batch_id) == 0
    assert [entry.id for entry in service.unlinked_imported_transfers(first_result.batch_id)] == [unlinked[1].id]
    with raises(ValueError, match="Remove the split from the matching transaction"):
        service.link_imported_transfer(unlinked[1].id, savings)

    assert service.transaction_splits(counterpart) == splits
    assert service.get_account(savings).balance == savings_balance

    service.set_transaction_splits(counterpart, ())
    assert service.link_mapped_imported_transfers(first_result.batch_id) == 1
    assert service.get_account(savings).balance == savings_balance
    assert service.unlinked_imported_transfers(first_result.batch_id) == []
    assert (
        service.db.connection.execute(
            """SELECT destination_account_id FROM transfer_account_mappings
           WHERE source_account_id = ? AND identifier = 'last4:2468'""",
            (checking,),
        ).fetchone()[0]
        == savings
    )

    later_document = ImportDocument(
        source_name="checking-two.qfx",
        source_format="QFX",
        source_hash="checking-two",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("third", date(2026, 7, 20), "Transfer to 000002468", -3_000, category_hint="Transfer"),
        ),
    )
    later_result = service.commit_import(checking, later_document)

    assert later_result.linked_transfer_count == 1
    assert later_result.created_counterpart_count == 1
    assert service.unlinked_imported_transfers(later_result.batch_id) == []
    assert all(transaction.transfer_group is not None for transaction in service.transactions(checking))


def test_transfer_identifier_mapping_is_scoped_to_source_account(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    card = service.add_account("Card", "Credit Card")

    def document(name: str, external_id: str) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key=name,
            account_mask=None,
            account_type=None,
            currency="USD",
            transactions=(
                ImportedTransaction(external_id, date(2026, 7, 18), "Transfer to account 2468", -1_000,
                    category_hint="Transfer"),
            ),
        )

    checking_result = service.commit_import(checking, document("checking.qfx", "checking"))
    checking_transfer = service.unlinked_imported_transfers(checking_result.batch_id)[0]
    service.link_imported_transfer(checking_transfer.id, savings)

    card_result = service.commit_import(card, document("card.qfx", "card"))

    assert card_result.linked_transfer_count == 0
    assert len(service.unlinked_imported_transfers(card_result.batch_id)) == 1


def test_generic_transfer_description_is_not_remembered(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")
    document = ImportDocument(
        source_name="generic.qfx",
        source_format="QFX",
        source_hash="generic",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type=None,
        currency="USD",
        transactions=(
            ImportedTransaction("generic", date(2026, 7, 18), "Online transfer", -1_000, category_hint="Transfer"),),
    )

    result = service.commit_import(checking, document)
    transfer = service.unlinked_imported_transfers(result.batch_id)[0]
    service.link_imported_transfer(transfer.id, savings)

    assert service.db.connection.execute("SELECT COUNT(*) FROM transfer_account_mappings").fetchone()[0] == 0


def test_declined_transfer_identifier_is_not_reviewed_again(service):
    checking = service.add_account("Checking", "Checking")

    def document(name: str, *identifiers: str) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key="checking",
            account_mask=None,
            account_type="CHECKING",
            currency="USD",
            transactions=tuple(
                ImportedTransaction(f"{name}:{index}", date(2026, 7, 10 + index), f"Transfer to account x{identifier}",
                    -1_000, category_hint="Transfer")
                for index, identifier in enumerate(identifiers)
            ),
        )

    first = service.commit_import(checking, document("first.qfx", "2468", "2468"))
    first_transfers = service.reviewable_imported_transfers(first.batch_id)
    assert len(first_transfers) == 2

    assert service.ignore_imported_transfer_identifier(first_transfers[0].id)

    assert service.reviewable_imported_transfers(first.batch_id) == []
    assert len(service.unlinked_imported_transfers(first.batch_id)) == 2

    later = service.commit_import(checking, document("later.qfx", "2468", "1357"))
    reviewable = service.reviewable_imported_transfers(later.batch_id)

    assert len(reviewable) == 1
    assert "1357" in reviewable[0].payee


def test_declined_identifier_can_match_automatically_after_account_is_added(service):
    checking = service.add_account("Checking", "Checking")

    def document(name: str, external_id: str) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key="checking",
            account_mask=None,
            account_type="CHECKING",
            currency="USD",
            transactions=(
                ImportedTransaction(external_id, date(2026, 7, 18 if external_id == "first" else 29),
                    "Transfer to account x2468", -1_000, category_hint="Transfer"),
            ),
        )

    first = service.commit_import(checking, document("first.qfx", "first"))
    transfer = service.reviewable_imported_transfers(first.batch_id)[0]
    assert service.ignore_imported_transfer_identifier(transfer.id)

    savings = service.add_account("Savings", "Savings", 0, account_last_four="2468")
    later = service.commit_import(checking, document("later.qfx", "later"))

    assert later.linked_transfer_count == 1
    assert later.created_counterpart_count == 1
    assert service.unlinked_imported_transfers(later.batch_id) == []
    assert service.transactions(savings)[0].payee == "Checking"


def test_generic_declined_transfer_remains_reviewable(service):
    checking = service.add_account("Checking", "Checking")
    document = ImportDocument(
        source_name="generic-decline.qfx",
        source_format="QFX",
        source_hash="generic-decline",
        institution="Bank",
        account_key="checking",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("generic-decline", date(2026, 7, 18), "Online transfer", -1_000,
                category_hint="Transfer"),
        ),
    )

    result = service.commit_import(checking, document)
    transfer = service.reviewable_imported_transfers(result.batch_id)[0]

    assert not service.ignore_imported_transfer_identifier(transfer.id)
    assert service.reviewable_imported_transfers(result.batch_id) == [transfer]


def test_ambiguous_transfer_candidates_are_not_matched_automatically(service):
    source = service.add_account("Checking", "Checking")
    savings_one = service.add_account("Savings One", "Savings")
    savings_two = service.add_account("Savings Two", "Savings")

    def document(name: str, external_id: str, amount: int) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key=name,
            account_mask=None,
            account_type=None,
            currency="USD",
            transactions=(
                ImportedTransaction(external_id, date(2026, 7, 18), "Online transfer", amount, category_hint="Transfer"
                ),
            ),
        )

    service.commit_import(savings_one, document("one.qfx", "one", 10_000))
    service.commit_import(savings_two, document("two.qfx", "two", 10_000))
    result = service.commit_import(source, document("source.qfx", "source", -10_000))

    assert result.linked_transfer_count == 0
    assert len(service.unlinked_imported_transfers(result.batch_id)) == 1
    assert all(
        transaction.transfer_group is None
        for account_id in (source, savings_one, savings_two)
        for transaction in service.transactions(account_id)
    )


def test_transfer_account_hint_prefers_unique_last_four_digits(service):
    checking = service.add_account("Household", "Checking")
    card = service.add_account("Credit Card", "Credit Card", 0, account_last_four="4321")
    document = ImportDocument(
        source_name="checking.qfx",
        source_format="QFX",
        source_hash="checking-last-four",
        institution="Bank",
        account_key="checking-last-four",
        account_mask=None,
        account_type="CHECKING",
        currency="USD",
        transactions=(
            ImportedTransaction("payment", date(2026, 7, 18), "Online payment to 4321", -2_500, category_hint="Transfer"
            ),
        ),
    )

    result = service.commit_import(checking, document)

    assert result.created_counterpart_count == 1
    checking_transfer = service.transactions(checking)[0]
    card_transfer = service.transactions(card)[0]
    assert checking_transfer.payee == "Credit Card"
    assert checking_transfer.transfer_group == card_transfer.transfer_group


def test_credit_card_payment_without_an_account_hint_is_reviewed_as_a_transfer(service):
    checking = service.add_account("Checking", "Checking")
    service.add_account("Visa", "Credit Card")
    document = ImportDocument(source_name="checking.csv", source_format="CSV", source_hash="card-payment",
        institution="Bank", account_key=None, account_mask=None, account_type=None, currency="USD",
        transactions=(ImportedTransaction("payment", date(2026, 7, 18), "Credit Card Payment", -2_500),))

    preview = service.preview_import(checking, document)
    assert preview.rows[0].category == "Transfer"

    result = service.commit_import(checking, document)
    transfers = service.reviewable_imported_transfers(result.batch_id)
    assert len(transfers) == 1
    assert transfers[0].category == "Transfer"


def test_credit_card_payment_uses_a_matching_known_card_account(service):
    checking = service.add_account("Checking", "Checking")
    card = service.add_account("Capital One Card", "Credit Card")
    document = ImportDocument(source_name="checking.csv", source_format="CSV", source_hash="known-card-payment",
        institution="Bank", account_key=None, account_mask=None, account_type=None, currency="USD",
        transactions=(ImportedTransaction("payment", date(2026, 7, 18), "Capital One Online PMT", -2_500),))

    result = service.commit_import(checking, document)

    assert result.created_counterpart_count == 1
    assert service.unlinked_imported_transfers(result.batch_id) == []
    assert service.transactions(checking)[0].payee == "Capital One Card"
    assert service.transactions(card)[0].payee == "Checking"


def test_imported_loan_payment_links_to_the_known_loan_account(service):
    checking = service.add_account("Checking", "Checking")
    loan = service.add_account("Home Mortgage", "Loan", 20_000_000)
    document = ImportDocument(source_name="checking.csv", source_format="CSV", source_hash="known-loan-payment",
        institution="Bank", account_key=None, account_mask=None, account_type=None, currency="USD",
        transactions=(ImportedTransaction("payment", date(2026, 7, 18), "Home Mortgage Payment", -125_000),))

    result = service.commit_import(checking, document)

    assert result.created_counterpart_count == 1
    assert service.unlinked_imported_transfers(result.batch_id) == []
    assert service.transactions(checking)[0].payee == "Home Mortgage"
    assert service.transactions(loan)[0].amount == 125_000
    assert service.get_account(loan).balance == -19_875_000


def test_positive_payment_on_a_credit_card_import_is_a_reviewable_transfer(service):
    checking = service.add_account("Checking", "Checking")
    card = service.add_account("Visa", "Credit Card")
    document = ImportDocument(source_name="card.csv", source_format="CSV", source_hash="card-autopay",
        institution="Card Bank", account_key=None, account_mask=None, account_type=None, currency="USD",
        transactions=(ImportedTransaction("payment", date(2026, 7, 18), "Autopay Payment", 2_500),))

    result = service.commit_import(card, document)
    transfer = service.reviewable_imported_transfers(result.batch_id)

    assert len(transfer) == 1
    service.link_imported_transfer(transfer[0].id, checking)
    assert service.transactions(card)[0].transfer_group is not None
    assert service.transactions(checking)[0].amount == -2_500


def test_credit_card_payment_links_by_exact_amount_within_ten_days(service):
    checking = service.add_account("Checking", "Checking")
    card = service.add_account("Visa", "Credit Card")
    matching = service.add_transaction(checking, date(2026, 7, 8), "Card payment", -2_500, "Uncategorized")
    nonmatching = service.add_transaction(checking, date(2026, 7, 18), "Other payment", -2_600, "Uncategorized")
    document = ImportDocument(source_name="card.csv", source_format="CSV", source_hash="ten-day-card-payment",
        institution="Card Bank", account_key=None, account_mask=None, account_type=None, currency="USD",
        transactions=(ImportedTransaction("payment", date(2026, 7, 18), "Autopay Payment", 2_500),))

    result = service.commit_import(card, document)

    assert result.linked_transfer_count == 1
    checking_transactions = {transaction.id: transaction for transaction in service.transactions(checking)}
    card_transaction = service.transactions(card)[0]
    assert checking_transactions[matching].transfer_group == card_transaction.transfer_group
    assert checking_transactions[matching].category == "Transfer"
    assert checking_transactions[nonmatching].transfer_group is None
    assert checking_transactions[nonmatching].category == "Uncategorized"


@parametrize("days_apart, should_link", [(10, True), (11, False)])
def test_transfer_matching_date_window(service, days_apart, should_link):
    checking = service.add_account(f"Checking {days_apart}", "Checking")
    savings = service.add_account(f"Savings {days_apart}", "Savings")

    def document(name: str, transaction_date: date, amount: int) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key=name,
            account_mask=None,
            account_type=None,
            currency="USD",
            transactions=(
                ImportedTransaction(name, transaction_date, "Online transfer", amount, category_hint="Transfer"),),
        )

    service.commit_import(checking, document(f"checking-{days_apart}", date(2026, 7, 1), -1_000))
    result = service.commit_import(savings, document(f"savings-{days_apart}", date(2026, 7, 1 + days_apart), 1_000))

    assert bool(result.linked_transfer_count) is should_link


def test_rollback_unlinks_counterpart_from_an_earlier_batch(service):
    checking = service.add_account("Checking", "Checking")
    savings = service.add_account("Savings", "Savings")

    def document(name: str, amount: int) -> ImportDocument:
        return ImportDocument(
            source_name=name,
            source_format="QFX",
            source_hash=name,
            institution="Bank",
            account_key=name,
            account_mask=None,
            account_type=None,
            currency="USD",
            transactions=(
                ImportedTransaction(name, date(2026, 7, 18), "Online transfer", amount, category_hint="Transfer"),),
        )

    service.commit_import(checking, document("checking-transfer", -5_000))
    savings_batch = service.commit_import(savings, document("savings-transfer", 5_000))
    assert service.transactions(checking)[0].transfer_group is not None

    assert service.rollback_import_batch(savings_batch.batch_id) == 1
    assert service.transactions(savings) == []
    assert service.transactions(checking)[0].transfer_group is None


def test_initial_import_restores_opening_balance_when_commit_fails(service, monkeypatch):
    account_id = service.add_account("Checking", "Checking", 999)
    document = parse_ofx(ALLY_QFX, "ally-history.qfx")
    monkeypatch.setattr(service, "commit_import", lambda *_args,
        **_kwargs: (_ for _ in ()).throw(RuntimeError("commit failed")))

    with raises(RuntimeError, match="commit failed"):
        service.initialize_account_from_import(account_id, document)

    assert service.get_account(account_id).opening_balance == 999
    assert service.transactions(account_id) == []


@parametrize("edited", [False, True])
def test_undo_initial_import_restores_only_the_inferred_opening_balance(service, edited):
    account = service.add_account("Checking", "Checking", 999)
    document = parse_ofx(ALLY_QFX, "ally-history.qfx")
    inferred, result = service.initialize_account_from_import(account, document)
    assert inferred == 10_000

    if edited:
        service.update_account(account, "Checking", "Checking", 25_000)

    assert service.rollback_import_batch(result.batch_id) == 3
    assert service.transactions(account) == []
    assert service.get_account(account).opening_balance == (25_000 if edited else 999)


def test_pnc_qbo_file_is_detected(tmp_path):
    path = tmp_path / "pnc-activity.qbo"
    path.write_bytes(ALLY_QFX.replace(b"Ally Bank", b"PNC Bank"))
    document = parse_import_file(path)
    assert document.institution == "PNC Bank"
    assert document.source_format == "QBO"


def test_qfx_export_round_trips_transactions_and_ending_balance(service, tmp_path):
    account_id = service.add_account("Checking", "Checking", 10_000)
    service.add_transaction(account_id, date(2025, 12, 31), "Earlier", -100, "Other")
    service.add_transaction(account_id, date(2026, 1, 2), "Cafe & Bakery", -425, "Dining")
    service.add_transaction(account_id, date(2026, 1, 3), "Refund", 200, "Refunds", "Café credit")
    service.add_transaction(account_id, date(2026, 1, 4), "Later", -1000, "Other")
    output = tmp_path / "checking.qfx"

    count = service.export_qfx(output, account_id, date(2026, 1, 1), date(2026, 1, 3))
    document = parse_import_file(output)

    assert count == 2
    assert document.account_type == "CHECKING"
    assert document.account_mask == f"{account_id:04d}"[-4:]
    assert document.synthetic_account_id
    destination = service.add_account("Bank Checking", "Checking", account_last_four="3456")
    assert service.preview_import(destination, document).destination_match is None
    assert [transaction.date for transaction in document.transactions] == [date(2026, 1, 2), date(2026, 1, 3)]
    assert [transaction.payee for transaction in document.transactions] == ["Cafe & Bakery", "Refund"]
    assert [transaction.amount for transaction in document.transactions] == [-425, 200]
    assert document.transactions[1].memo == "Café credit"
    assert document.ledger_balance == 9675
    assert document.balance_date == date(2026, 1, 3)


def test_labels_round_trip_through_csv_and_qfx(service, tmp_path):
    account_id = service.add_account("Checking", "Checking")
    service.add_transaction(account_id, date(2026, 1, 2), "Cafe", -425, "Dining", labels=("Reimbursable", "Business"))
    csv_output = tmp_path / "labeled.csv"
    qfx_output = tmp_path / "labeled.qfx"

    service.export_csv(csv_output, [account_id], date(2026, 1, 1), date(2026, 1, 31))
    service.export_qfx(qfx_output, account_id, date(2026, 1, 1), date(2026, 1, 31))

    csv_document = parse_import_file(csv_output)
    qfx_document = parse_import_file(qfx_output)
    assert csv_document.transactions[0].label_hints == ("Business", "Reimbursable")
    assert qfx_document.transactions[0].label_hints == ("Business", "Reimbursable")


def test_imported_label_hints_are_alphabetized():
    transaction = ImportedTransaction("labeled", date(2026, 1, 2), "Cafe", -425,
        label_hints=("Work", "alpha", "Bills", "ALPHA"))

    assert transaction.label_hints == ("alpha", "Bills", "Work")


def test_credit_card_qfx_export_marks_payments_as_transfers(service, tmp_path):
    account_id = service.add_account("Card", "Credit Card")
    service.add_transaction(account_id, date(2026, 2, 1), "Store", -1000, "Shopping")
    service.add_transaction(account_id, date(2026, 2, 2), "Payment", 200, "Transfer-like")
    output = tmp_path / "card.qfx"

    service.export_qfx(output, account_id, date(2026, 2, 1), date(2026, 2, 28))
    document = parse_import_file(output)

    assert document.account_type == "CREDITCARD"
    assert document.transactions[0].category_hint is None
    assert document.transactions[1].category_hint == "Transfer"


def test_import_file_size_is_limited_before_parsing(tmp_path):
    oversized = tmp_path / "oversized.csv"
    with oversized.open("wb") as target:
        target.seek(50 * 1024 * 1024)
        target.write(b"x")

    with raises(ValueError, match="50 MB"):
        parse_import_file(oversized)


load_tests = make_load_tests(globals())
