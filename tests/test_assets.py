from contextlib import closing
from datetime import date

from asterling_finance import business_reports
from asterling_finance.assets import AssetValuation
from asterling_finance.database import Database
from asterling_finance.models import TransactionSplit
from asterling_finance.service import FinanceService
from asterling_finance.transaction_import import ImportDocument, ImportedTransaction
from tests.unittest_support import fixture, make_load_tests, parametrize, raises


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "assets.db")) as database:
        yield FinanceService(database)


def test_business_asset_lifecycle_reconciles_position_equity_cash_and_profit(finance, tmp_path):
    business = finance.business
    business.configure("Studio")
    cash = finance.add_account("Checking", "Checking", 250_000)
    card = finance.add_account("Card", "Credit Card")
    equipment = finance.add_account("Shop Equipment", "Tangible Asset")
    laptop = finance.add_account("Laptop", "Tangible Asset")
    domain = finance.add_account("Existing Domain", "Intangible Asset")
    vehicle = finance.add_account("Vehicle", "Tangible Asset")
    retired = finance.add_account("Retired Equipment", "Tangible Asset")
    start, end = date(2026, 1, 1), date(2026, 1, 31)
    earlier = date(2025, 12, 31)

    finance.add_transaction(cash, start, "Owner", 10_000, "Owner Contributions")
    finance.add_transaction(cash, end, "Owner", -5_000, "Owner Draws")
    receipt = tmp_path / "ownership.txt"
    receipt.write_text("Laptop transfer", "utf-8")
    owner_values = AssetValuation(original_cost=120_000, tax_basis=30_000, fair_market_value=65_000)
    contribution = finance.assets.record(laptop, start, "contribution", 60_000, valuation=owner_values, receipt=receipt)
    assert finance.list_attachments(contribution)[0].file_name == "ownership.txt"
    assert finance.assets.details(contribution).valuation == owner_values
    finance.assets.record(domain, start, "contribution", 20_000)
    finance.assets.record(retired, start, "contribution", 5_000)
    hosting = next(key for key, name, _ in business.category_roles() if name == "Hosting and Domains")
    funded_fee = business.record_owner_paid_expense(start, "Registrar", 1_800, hosting)
    purchase = finance.assets.record(equipment, start, "purchase", 80_000, settlement_account_id=cash)
    finance.assets.record(vehicle, start, "purchase", 12_000, settlement_account_id=card)

    finance.assets.record(equipment, end, "depreciation", 15_000)
    finance.assets.record(retired, end, "depreciation", 5_000)
    finance.assets.record(domain, end, "amortization", 2_000)
    sale = finance.assets.record(equipment, end, "sale", 45_000, settlement_account_id=cash, carrying_value=55_000)
    zero_basis_sale = finance.assets.record(retired, end, "sale", 5_000, settlement_account_id=cash)
    write_off = finance.assets.record(domain, end, "write_off")
    draw = finance.assets.record(laptop, end, "owner_draw", 10_000)
    finance.create_transfer(cash, card, end, 3_000)

    assert finance.get_transaction(purchase).amount == 80_000
    assert finance.get_transaction(sale).amount == -55_000
    assert finance.get_transaction(draw).amount == -10_000
    assert finance.get_transaction(write_off).amount == -18_000
    assert finance.get_transaction(zero_basis_sale).amount == 0
    assert finance.transaction_splits(sale) == (
        TransactionSplit("Transfer", -45_000, cash),
        TransactionSplit("Gain or Loss on Asset Sale", -10_000),
    )
    cash_receipt = finance.transaction_splits(sale)[0].counterpart_id
    assert finance.get_transaction(cash_receipt).amount == 45_000
    assert finance.assets.details(cash_receipt) == finance.assets.details(sale)
    assert finance.assets.details(contribution).posted_book_value == 60_000
    assert finance.assets.details(draw).posted_book_value == 50_000
    assert finance.get_account(card).balance == -9_000

    position = business_reports.financial_position(business, end)
    assert ("Assets", "Tangible Asset", "Shop Equipment", "$100.00") in position.rows
    assert ("Assets", "Intangible Asset", "Existing Domain", "$0.00") in position.rows
    assert ("Assets", "Tangible Asset", "Vehicle", "$120.00") in position.rows
    assert position.net == 285_000

    cash_flow = business_reports.business_cash_flow(business, start, end)
    assert dict(cash_flow.series) == {
        "Opening Cash": 250_000, "Operating Cash Activity": 0, "Marketplace Settlements": 0,
        "Card & Owner Reimbursement Payments": -3_000, "Equipment Purchases": 0,
        "Capitalized Asset Purchases": -80_000, "Asset Sale Proceeds": 50_000, "Debt Financing": 0,
        "Owner Financing": 5_000, "Cash Transfers in Transit": 0, "Other Cash Activity": 0,
        "Closing Cash": 222_000,
    }
    equity, equity_detail = business.owner_equity(start, end)
    assert dict(equity.series) == {
        "Direct Contributions": 10_000, "Non-Cash Contributions": 85_000, "Owner-Funded Expenses": 1_800,
        "Owner Draws": -5_000, "Non-Cash Owner Draws": -10_000, "Net Owner Equity Activity": 81_800,
    }
    assert next(row[5] for row in equity_detail.rows if row[0] == str(funded_fee)) == "Owner-Funded Expenses"
    assert next(row[7] for row in equity_detail.rows if row[0] == str(contribution)) == "1"
    report = business.profit_and_loss(start, end)
    profit = report.summary
    assert any(row[0] == str(purchase) and row[6] == "Capitalized Asset Purchase" for row in report.detail.rows)
    assert any(row[0] == str(sale) and row[6] == "Asset Sale Proceeds" for row in report.detail.rows)
    assert profit.net == -23_800
    assert ("Operating Expenses", "Depreciation", "-$200.00") in profit.rows
    assert ("Operating Expenses", "Amortization", "-$20.00") in profit.rows
    assert ("Non-Operating Asset Activity", "Asset Write-Off", "-$180.00") in profit.rows
    assert ("Non-Operating Asset Activity", "Gain or Loss on Asset Sale", "-$50.00") in profit.rows
    assert business_reports.profit_trend(business, start, end, "none")[0].net == profit.net
    opening = business_reports.financial_position(business, earlier).net
    assert position.net == opening + equity.net + profit.net - 18_000 - 5_000

    preview = finance.reconciliation_preview(cash, end, 222_000)
    finance.reconcile_account(cash, end, 222_000, [item.id for item in preview.transactions])
    with raises(ValueError, match="Undo the account reconciliation"):
        finance.delete_transaction(sale)


@parametrize("proceeds", [3_000, 5_000, 7_000])
def test_personal_asset_sale_uses_book_value_and_full_proceeds(finance, proceeds):
    cash = finance.add_account("Wallet", "Cash", 10_000)
    asset = finance.add_account("Camera", "Tangible Asset")
    day = date(2026, 2, 1)
    finance.assets.record(asset, day, "purchase", 5_000, settlement_account_id=cash)
    sale = finance.assets.record(asset, day, "sale", proceeds, settlement_account_id=cash)
    assert finance.get_account(cash).balance == 5_000 + proceeds
    assert finance.get_account(asset).balance == 0
    assert finance.business.name() is None
    assert business_reports.financial_position(finance.business, day).net == 5_000 + proceeds
    assert finance.monthly_cash_flow([cash, asset], day, day) == []
    assert finance.breakdown([cash, asset], "category", income=True) == []
    assert finance.category_trend([cash, asset], day, day) == []
    finance.delete_transaction(sale)
    assert finance.get_account(cash).balance == 5_000
    assert finance.get_account(asset).balance == 5_000
    assert finance.assets.details(sale) is None
    assert not finance.db.connection.execute("PRAGMA foreign_key_check").fetchall()


def test_asset_state_changes_keep_sale_postings_together(finance):
    cash = finance.add_account("Cash", "Cash")
    asset = finance.add_account("Printer", "Tangible Asset", 5_000)
    day = date(2026, 2, 1)
    sale = finance.assets.record(asset, day, "sale", 7_000, settlement_account_id=cash)
    cash_receipt = finance.transaction_splits(sale)[0].counterpart_id
    with raises(ValueError, match="re-record the asset"):
        finance.set_transaction_splits(sale, ())

    with raises(ValueError, match="before deleting"):
        finance.delete_account(cash)

    for state in ("pending", "voided", "posted"):
        finance.update_transaction_flags([cash_receipt], state=state)
        assert finance.get_transaction(sale).state == state
        assert finance.get_transaction(cash_receipt).state == state
        net = 7_000 if state == "posted" else 5_000
        assert business_reports.financial_position(finance.business, day).net == net
        cash_flow = business_reports.business_cash_flow(finance.business, day, day)
        assert cash_flow.net == (7_000 if state == "posted" else 0)


def test_asset_settlements_match_statement_rows_and_do_not_link_owner_property_transfers(finance):
    bank = finance.add_account("Bank", "Checking", 10_000)
    asset = finance.add_account("Camera", "Tangible Asset")
    bought, sold = date(2026, 2, 1), date(2026, 2, 5)
    finance.assets.record(asset, bought, "purchase", 5_000, settlement_account_id=bank, payee="Camera Store")
    finance.assets.record(asset, sold, "sale", 7_000, settlement_account_id=bank, payee="C. Buyer")
    statement = ImportDocument("bank.csv", "CSV", "hash", "Bank", "Account", None, None, None, (
        ImportedTransaction("purchase", bought, "Camera Store", -5_000, source_row=1),
        ImportedTransaction("sale", sold, "C. Buyer", 7_000, source_row=2),
    ))
    preview = finance.preview_import(bank, statement)
    assert [row.duplicate for row in preview.rows] == [True, True]

    contributed = finance.assets.record(asset, sold, "contribution", 2_000)
    unrelated = finance.add_transaction(bank, sold, "Another camera", -2_000, "Equipment Purchase")
    group = finance.convert_transaction_to_transfer(unrelated, asset, sold, -2_000)
    assert finance.transfer_entry_id(group, asset) != contributed
    assert finance.get_transaction(contributed).transfer_group is None
    assert finance.get_account(asset).balance == 4_000


def test_asset_validation_uses_posted_book_value_and_preserves_existing_activity(finance):
    old = finance.add_account("Other", "Other", 4_000)
    cash = finance.add_account("Cash", "Cash")
    domain = finance.add_account("Website", "Intangible Asset")
    day = date(2026, 2, 1)
    entry = finance.assets.record(domain, day, "contribution", 10_000)
    assert finance.assets.details(entry).valuation == AssetValuation()
    finance.assets.set_valuation(entry, AssetValuation(original_cost=0, tax_basis=200))
    assert finance.assets.details(entry).valuation == AssetValuation(original_cost=0, tax_basis=200)
    with raises(ValueError, match="nonnegative"):
        finance.assets.set_valuation(entry, AssetValuation(tax_basis=-1))

    with raises(ValueError, match="noncash asset account"):
        finance.assets.record(old, day, "contribution", 2_000)

    with raises(ValueError, match="Use amortization"):
        finance.assets.record(domain, day, "depreciation", 500)

    with raises(ValueError, match="posted asset balance"):
        finance.assets.record(domain, day, "sale", 2_000, settlement_account_id=cash, carrying_value=11_000)

    with raises(ValueError, match="re-record the asset"):
        finance.update_transaction_flags([entry], category="Other")

    with raises(ValueError, match="re-record the asset"):
        finance.convert_transaction_to_transfer(entry, cash, day, 10_000)

    finance.update_transaction_flags([entry], state="pending")
    with raises(ValueError, match="posted asset balance"):
        finance.assets.record(domain, day, "amortization", 500)

    assert finance.get_account(old).balance == 4_000
    assert not finance.transactions(cash)
    assert finance.transactions(domain) == [finance.get_transaction(entry)]


def test_changes_cannot_leave_a_later_reduction_without_book_value(finance):
    bank = finance.add_account("Bank", "Checking", 40_000)
    asset = finance.add_account("Camera", "Tangible Asset")
    first, middle, last = [date(2026, 4, day) for day in (1, 5, 10)]
    purchase = finance.assets.record(asset, first, "purchase", 10_000, settlement_account_id=bank)
    group = finance.get_transaction(purchase).transfer_group
    payment = finance.transfer_entry_id(group, bank)
    sale = finance.assets.record(asset, last, "sale", 14_000, settlement_account_id=bank)
    match = "posted asset balance.*2026-04-10"
    with raises(ValueError, match=match):
        finance.assets.record(asset, middle, "depreciation", 400)

    with raises(ValueError, match=match):
        finance.delete_transaction(payment)

    with raises(ValueError, match=match):
        finance.update_transaction_flags([payment], state="pending")

    with raises(ValueError, match=match):
        finance.add_transaction(asset, middle, "Fee", -400, "Adjustment")

    assert finance.get_transaction(payment).state == "posted"
    assert finance.get_account(asset).balance == 0
    assert finance.get_account(bank).balance == 44_000
    finance.delete_transactions([payment, sale])
    assert not finance.transactions(asset)
    assert not finance.transactions(bank)


def test_removing_or_redating_an_asset_credit_preserves_reductions(finance):
    asset = finance.add_account("Domain", "Intangible Asset", 200)
    first, last, after = [date(2026, 4, day) for day in (1, 10, 20)]
    credit = finance.assets.record(asset, first, "contribution", 500)
    finance.assets.record(asset, last, "amortization", 650)
    with raises(ValueError, match="posted asset balance"):
        finance.update_transaction(credit, after, "Owner", 500, "Asset Contribution")

    with raises(ValueError, match="posted asset balance"):
        finance.update_account(asset, "Domain", "Intangible Asset", 100)

    assert finance.get_transaction(credit).date == first
    assert finance.get_account(asset).opening_balance == 200
    assert finance.get_account(asset).balance == 50


def test_split_and_import_undo_keep_the_basis_of_later_disposals(finance):
    bank = finance.add_account("Bank", "Checking")
    asset = finance.add_account("Camera", "Tangible Asset")
    first, last = date(2026, 4, 1), date(2026, 4, 10)
    entry = finance.add_transaction(bank, first, "Vendor", -5_500, "Supplies")
    finance.set_transaction_splits(entry, (
        TransactionSplit("Transfer", -5_000, asset), TransactionSplit("Supplies", -500)
    ))
    write_off = finance.assets.record(asset, last, "write_off")
    with raises(ValueError, match="posted asset balance"):
        finance.set_transaction_splits(entry, ())

    with raises(ValueError, match="posted asset balance"):
        finance.delete_transaction(entry)

    finance.delete_transactions([entry, write_off])
    document = ImportDocument("assets.csv", "CSV", "hash", "Asset history", "Assets", None, None, None, (
        ImportedTransaction("opening-acquisition", first, "Vendor", 5_000, source_row=1),
    ))
    batch = finance.commit_import(asset, document)
    finance.assets.record(asset, last, "write_off")
    with raises(ValueError, match="posted asset balance"):
        finance.rollback_import_batch(batch.batch_id)

    assert finance.latest_import_batch(asset).id == batch.batch_id
    assert finance.get_account(asset).balance == 0


def test_duplicate_merge_cannot_discard_asset_metadata_and_label_names_are_respected(finance):
    asset = finance.add_account("Laptop", "Tangible Asset")
    day = date(2026, 4, 1)
    finance.add_label("Asset Contribution")
    finance.add_label("Asset Contribution (2)")
    contribution = finance.assets.record(asset, day, "contribution", 100,
        valuation=AssetValuation(fair_market_value=125))
    assert finance.get_transaction(contribution).category == "Asset Contribution (3)"
    regular = finance.add_transaction(asset, day, "Asset Contribution", 100, "Opening")
    assert not finance.duplicate_candidates()
    assert finance.apply_category_to_payee_direction("Asset Contribution", 100, "Balance Adjustment") == 1
    assert finance.get_transaction(contribution).category == "Asset Contribution (3)"
    assert finance.business.owner_equity(day, day)[0].net == 100
    for keep, remove in ((regular, contribution), (contribution, regular)):
        with raises(ValueError, match="re-record the asset"):
            finance.merge_duplicate(keep, remove)

    assert finance.assets.details(contribution).valuation.fair_market_value == 125
    assert finance.get_account(asset).balance == 200


def test_transfer_verification_and_renames_preserve_asset_statement_payees(finance):
    bank = finance.add_account("Bank", "Checking")
    asset = finance.add_account("Camera", "Tangible Asset")
    day = date(2026, 4, 1)
    purchase = finance.assets.record(asset, day, "purchase", 500, settlement_account_id=bank, payee="Shop")
    sale = finance.assets.record(asset, day, "sale", 700, settlement_account_id=bank, payee="Buyer")
    finance.update_account(bank, "Renamed Bank", "Checking", 0)
    finance.update_account(asset, "Renamed Camera", "Tangible Asset", 0)
    finance.verify_and_repair_transfer_links()
    payment = finance.transfer_entry_id(finance.get_transaction(purchase).transfer_group, bank)
    receipt = finance.transaction_splits(sale)[0].counterpart_id
    assert finance.get_transaction(payment).payee == "Shop"
    assert finance.get_transaction(receipt).payee == "Buyer"
    transaction = finance.get_transaction(sale)
    finance.update_transaction(sale, day, "Corrected Buyer", transaction.amount, transaction.category)
    assert finance.get_transaction(receipt).payee == "Corrected Buyer"


def test_retyping_other_preserves_history_and_generic_transfers_are_not_reported_as_purchases(finance):
    day = date(2026, 4, 1)
    bank = finance.add_account("Bank", "Checking", 1_000)
    asset = finance.add_account("Existing Account", "Other")
    group = finance.create_transfer(bank, asset, day, 500)
    entry = finance.get_transaction(finance.transfer_entry_id(group, asset))
    finance.update_account(asset, "Existing Account", "Tangible Asset", 0)
    assert finance.get_transaction(entry.id) == entry
    assert ("Assets", "Tangible Asset", "Existing Account", "$5.00") in (
        business_reports.financial_position(finance.business, day).rows
    )
    cash = dict(business_reports.business_cash_flow(finance.business, day, day).series)
    assert cash["Asset Account Transfers"] == -500
    assert "Capitalized Asset Purchases" not in cash
    finance.business.configure("Studio", seed_categories=False)
    special = finance.business.add_marketplace_account("Marketplace")
    with raises(ValueError, match="ordinary account"):
        finance.update_account(special, "Marketplace", "Tangible Asset", 0)


@parametrize("initial,new,activity", [
    ("Tangible Asset", "Intangible Asset", "depreciation"),
    ("Intangible Asset", "Tangible Asset", "amortization"),
])
def test_asset_type_cannot_conflict_with_recorded_expense_activity(finance, initial, new, activity):
    asset = finance.add_account("Asset", initial, 500)
    entry = finance.assets.record(asset, date(2026, 4, 1), activity, 100)

    with raises(ValueError, match=f"recorded {activity} is incompatible"):
        finance.update_account(asset, "Asset", new, 500)

    assert finance.get_account(asset).account_type == initial
    assert finance.get_account(asset).balance == 400
    assert finance.assets.details(entry).activity == activity


load_tests = make_load_tests(globals())
