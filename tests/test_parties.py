import os
from contextlib import closing
from datetime import date

from asterling_finance.database import Database
from asterling_finance.documents import DocumentLedger
from asterling_finance.desktop.session import Session
from asterling_finance.service import FinanceService
from tests.unittest_support import fixture, make_load_tests, raises


@fixture
def finance(tmp_path):
    with closing(Database(tmp_path / "parties.db")) as db:
        yield FinanceService(db)


def test_party_defaults_persist_by_kind_and_case_insensitive_name(finance):
    service = finance
    service.business.configure("Workshop")
    category = next(name for _, name, role in service.business.category_roles() if role == "income")
    ar = service.add_account("Receivable", "Accounts Receivable")
    ledger = DocumentLedger(service)
    customer = ledger.save_party("customer", "Acme", address1="1 Main St", city="Detroit", region="MI",
        postal_code="48201", country="US", terms_days=45, default_account_id=ar, default_category=category)
    assert customer["name"] == "Acme"
    assert customer["terms_days"] == 45
    assert ledger.get_party("invoice", "acme")["address1"] == "1 Main St"
    assert ledger.list_parties("customer")[0]["default_category"] == category
    ledger.ensure_party("invoice", "ACME")
    assert len(ledger.list_parties("customer")) == 1
    with raises(ValueError, match="between 0 and 36,500"):
        ledger.save_party("customer", "Acme", terms_days=-1)
    with raises(ValueError, match="between 0 and 36,500"):
        ledger.save_party("customer", "Acme", terms_days=36501)


def test_party_balances_history_and_separate_public_description(finance):
    service = finance
    service.business.configure("Workshop")
    income = next(name for _, name, role in service.business.category_roles() if role == "income")
    ar = service.add_account("Receivable", "Accounts Receivable")
    cash = service.add_account("Checking", "Checking")
    ledger = DocumentLedger(service)
    invoice = ledger.create("invoice", "INV-1", "Acme", date(2026, 2, 1), date(2026, 3, 1), 10000, ar, income, "private memo")
    ledger.set_description(invoice, "Consulting services")
    ledger.payment(invoice, date(2026, 2, 15), 4000, cash)
    assert ledger.description(invoice) == "Consulting services"
    assert ledger.party_balances("customer", "Acme", as_of=date(2026, 2, 20))[0]["balance"] == 6000
    assert ledger.party_history("customer", "Acme", end=date(2026, 2, 20))[0]["activity"] == "payment"
    assert ledger.party_history("vendor", "Acme") == []


def test_party_desktop_dispatch_export_escapes_customer_data_and_omits_private_memo(tmp_path):
    session = Session()
    database_path = tmp_path / "desktop-parties.db"
    output_path = tmp_path / "statement.html"
    try:
        session.open(database_path, create=True, business_name="Workshop")
        session.service.add_account("Receivable", "Accounts Receivable")
        income = next(name for _, name, role in session.service.business.category_roles() if role == "income")

        def dispatch(action, values=None, **context):
            return session.dispatch({"action": action, "values": values or {}, "context": context})

        form = dispatch("parties.edit", kind="customer")
        dispatch(form["action"], values={"name": "A & <B>", "terms_days": "30"}, **form["context"])
        party = session.service.documents.get_party("customer", "A & <B>")
        invoice = session.service.documents.create("invoice", "INV-1", party["name"], date(2026, 1, 1),
            date(2026, 1, 31), 10000, session.service.active_ordinary_accounts(("Accounts Receivable",))[0]["id"],
            income, "internal-only memo", description="Public service")

        form = dispatch("parties.statement", party=party["id"], kind="customer")
        statement = dispatch(form["action"], values={"as_of": "2026-01-15"}, **form["context"])
        assert statement["table"]["rows"][0][0] == "INV-1"
        export = next(button for button in statement["buttons"] if button["action"] == "parties.export_statement")
        form = dispatch(export["action"], **export["context"])
        dispatch(form["action"], values={"path": str(output_path)}, **form["context"])
        html = output_path.read_text("utf-8")
        assert "A &amp; &lt;B&gt;" in html
        assert "internal-only memo" not in html
        assert "Public service" not in html

        if os.name != "nt":
            assert output_path.stat().st_mode & 0o777 == 0o600
    finally:
        session.shutdown()


load_tests = make_load_tests(globals())
