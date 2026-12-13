"""Desktop workflows for customer invoices and vendor bills."""
from datetime import date
from html import escape

from ..models import CASH_ACCOUNT_TYPES, cents_to_dollars, dollars_to_cents
from .views import choice, destination_path, field, form, notice, private_output, table


def action_list(session, values, context):
    kind = context.get("kind", "invoice")
    as_of = date.fromisoformat(context.get("as_of", str(date.today())))
    documents = session.service.documents.list(kind, as_of=as_of)
    aging_totals = session.service.documents.aging_totals(documents, as_of)
    rows = [(item.document_number, item.party, str(item.issue_date), str(item.due_date),
        cents_to_dollars(item.amount), cents_to_dollars(item.balance)) for item in documents]
    return {"kind": "table", "refresh": True, "title": "Invoices" if kind == "invoice" else "Bills", "as_of": str(as_of),
        "table": table(("Number", "Customer / Vendor", "Issued", "Due", "Total", "Open balance"), rows,
            [item.id for item in documents], "documents.details"),
        "buttons": [{"title": "New Invoice" if kind == "invoice" else "New Bill",
            "action": "documents.new", "context": {"kind": kind}},
            {"title": "Bills" if kind == "invoice" else "Invoices", "action": "documents.list",
                "context": {"kind": "bill" if kind == "invoice" else "invoice"}},
            {"title": "Aging Report", "action": "documents.aging", "context": {"kind": kind, "as_of": str(as_of)}},
            {"title": "As of…", "action": "documents.as_of", "context": {"kind": kind}}],
        "detail": f"Open balances as of {as_of} · " + " · ".join(f"{bucket}: {cents_to_dollars(total)}"
            for bucket, total in aging_totals.items())}


def action_aging(session, values, context):
    from .reports import display
    kind = context["kind"]
    when = date.fromisoformat(context["as_of"])
    result = session.service.documents.aging_report(kind, when)
    title = "Receivables Aging" if kind == "invoice" else "Payables Aging"
    return display(session, title, result, detail=f"As of {when} · Outstanding {cents_to_dollars(result.net)}",
        summary=False, csv_period=(("Business", session.service.business.name()), ("As of", str(when))))


def action_setup(session, values, context):
    kind = context["kind"]
    with session.edit():
        session.service.add_account(values["name"], "Accounts Receivable" if kind == "invoice" else "Accounts Payable")
    return action_new(session, {}, context)


def action_new(session, values, context):
    session.service.business.require_configured()
    kind = context.get("kind", "invoice")
    if not values:
        return _document_form(session, kind)
    issue_date = date.fromisoformat(values["issue"])
    due_date = date.fromisoformat(values["due"])
    session.service.documents.create(kind, values["number"], values["party"], issue_date,
        due_date, dollars_to_cents(values["amount"]), int(values["account"]), values["category"],
        values.get("memo", ""), sales_tax=dollars_to_cents(values.get("tax") or "0"),
        tax_account_id=int(values["tax_account"]) if values.get("tax_account") else None)
    session.discard_undo()
    return action_list(session, {}, {"kind": kind, "as_of": str(max(date.today(), issue_date))})


def _document_form(session, kind):
    ledger_type = "Accounts Receivable" if kind == "invoice" else "Accounts Payable"
    accounts = session.service.active_ordinary_accounts((ledger_type,))
    if not accounts:
        return form(f"Set Up {ledger_type}", "documents.setup",
            [field("name", "New account name", ledger_type)],
            detail=f"Create a register for outstanding {kind}s.", button="Create and Continue", context={"kind": kind})
    expected_role = "income" if kind == "invoice" else "expense"
    categories = [name for _, name, role in session.service.business.category_roles()
        if role == expected_role]
    if not categories:
        raise ValueError(f"Assign a category the {expected_role} role in Manage → Business Category Roles.")
    options = [choice(item) for item in categories]
    tax_fields = []
    if kind == "invoice":
        taxes = [choice(a["id"], a["name"])
            for a in session.service.active_ordinary_accounts(("Sales Tax Payable",))]
        tax_fields = [field("tax", "Sales tax included in total", "0.00"),
            field("tax_account", "Sales tax payable", "", kind="choice",
                options=[choice("", "None"), *taxes], hint="Create a Sales Tax Payable account first if collecting tax.")]
    return form("New Invoice" if kind == "invoice" else "New Bill", "documents.new", [
        field("number", "Invoice / bill number"), field("party", "Customer" if kind == "invoice" else "Vendor",
            kind="suggest", options=session.service.list_payees()),
        field("issue", "Issue date", str(date.today()), kind="date"),
        field("due", "Due date", str(date.today()), kind="date"), field("amount", "Total amount"), *tax_fields,
        field("account", "Receivable / payable account", str(accounts[0]["id"]), kind="choice",
            options=[choice(a["id"], a["name"]) for a in accounts]),
        field("category", "Income or expense category", options[0]["value"], kind="choice",
            options=options), field("memo", "Memo")], context={"kind": kind})


def action_details(session, values, context):
    documents = session.service.documents
    key = int(context.get("document", context.get("transaction")))
    with session.database.connection.read_snapshot():
        doc = documents.get(key, as_of=date.max)
        if values:
            return action_list(session, {}, {"kind": doc.kind})
        history = documents.history(doc.id, as_of=date.max)

    rows = [(str(item["payment_date"]), "Credit" if item["activity"] == "credit" else "Payment",
        cents_to_dollars(item["amount"]), item["memo"]) for item in history]
    buttons = []
    if doc.balance:
        buttons.extend([
            {"title": "Record Payment", "action": "documents.payment", "context": {"document": doc.id}},
            {"title": "Issue Credit", "action": "documents.credit", "context": {"document": doc.id}},
            {"title": "Apply Existing Bank Entry…", "action": "documents.apply_existing", "context": {"document": doc.id}},
        ])
    if doc.kind == "invoice":
        buttons.append({"title": "Print Invoice…", "action": "documents.print", "context": {"document": doc.id}})
    detail = (f"{doc.party}\nIssued {doc.issue_date} · Due {doc.due_date}\nTotal {cents_to_dollars(doc.amount)}"
        f" · Open after all postings {cents_to_dollars(doc.balance)}")
    return {"kind": "table", "refresh": True, "title": f"{doc.kind.title()} {doc.document_number}",
        "detail": detail, "table": table(("Date", "Activity", "Amount", "Memo"), rows), "buttons": buttons}


def action_credit(session, values, context):
    doc = session.service.documents.get(int(context["document"]))
    if not values:
        return form("Issue Credit", "documents.credit", [field("date", "Credit date", str(date.today()), kind="date"),
            field("amount", "Credit amount"),
            *([field("tax", "Sales tax included in credit", "0.00")] if doc.sales_tax else []), field("memo", "Memo")], context={"document": doc.id})
    credit_date = date.fromisoformat(values["date"])
    session.service.documents.credit(doc.id, credit_date, dollars_to_cents(values["amount"]),
        values.get("memo", ""), sales_tax=dollars_to_cents(values.get("tax") or "0"))
    session.discard_undo()
    return action_list(session, {}, {"kind": doc.kind, "as_of": str(max(date.today(), credit_date))})


def action_payment(session, values, context):
    doc = session.service.documents.get(int(context["document"]))
    if not values:
        accounts = session.service.active_ordinary_accounts(CASH_ACCOUNT_TYPES)
        if not accounts:
            raise ValueError("Create an active cash or bank account first.")
        return form("Record Payment", "documents.payment", [field("date", "Payment date", str(date.today()), kind="date"),
            field("amount", "Payment amount"), field("account", "Cash or bank account", str(accounts[0]["id"]), kind="choice",
                options=[choice(a["id"], a["name"]) for a in accounts]), field("memo", "Memo")], context={"document": doc.id})
    payment_date = date.fromisoformat(values["date"])
    session.service.documents.payment(doc.id, payment_date, dollars_to_cents(values["amount"]),
        int(values["account"]), values.get("memo", ""))
    session.discard_undo()
    return action_list(session, {}, {"kind": doc.kind, "as_of": str(max(date.today(), payment_date))})


def action_as_of(session, values, context):
    kind = context.get("kind", "invoice")
    if not values:
        return form("Open Balances As Of", "documents.as_of", [
            field("as_of", "As of date", str(date.today()), kind="date")], context={"kind": kind})
    return action_list(session, {}, {"kind": kind, "as_of": values["as_of"]})


def action_apply_existing(session, values, context):
    doc = session.service.documents.get(int(context["document"]), as_of=date.max)
    if not values:
        direction = 1 if doc.kind == "invoice" else -1
        rows = session.database.connection.execute("""SELECT t.id, t.transaction_date, a.name, p.name, t.amount
            FROM transactions t JOIN accounts a ON t.account_id=a.id JOIN payees p ON p.id=t.payee_id
            WHERE t.transaction_date >= ? AND t.transaction_state='posted' AND t.clearance!='reconciled'
              AND t.amount * ? BETWEEN 1 AND ? AND t.transfer_group IS NULL AND a.is_archived=0
              AND a.account_type IN ('Checking','Savings','Cash') AND a.business_role IS NULL
              AND NOT EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id=t.id)
              AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id=t.id)
            ORDER BY t.transaction_date DESC, t.id DESC""", (str(doc.issue_date), direction, doc.balance))
        choices = [choice(key, f"{when} · {account} · {party} · {cents_to_dollars(amount)} (#{key})")
            for key, when, account, party, amount in rows]
        if not choices:
            raise ValueError("No eligible posted bank entry fits this open balance.")
        return form("Apply Existing Receipt or Payment", "documents.apply_existing", [
            field("transaction", "Bank entry", "", kind="choice", options=[choice("", "Select an entry"), *choices]),
            field("memo", "Memo")], detail="Converts the selected bank transaction into a linked transfer.",
            context={"document": doc.id})
    if not values.get("transaction"):
        raise ValueError("Choose a bank entry.")
    with session.database.connection.atomic():
        tx = session.service.get_transaction(int(values["transaction"]))
        session.service.documents.apply_existing(doc.id, tx.id, abs(tx.amount), values.get("memo", ""))
    session.discard_undo()
    return action_list(session, {}, {"kind": doc.kind, "as_of": str(max(date.today(), tx.date))})


def action_print(session, values, context):
    doc = session.service.documents.get(int(context["document"]))
    today = date.today()
    when = max(today, doc.issue_date)
    if when != today:
        doc = session.service.documents.get(doc.id, as_of=when)
    if doc.kind != "invoice":
        raise ValueError("Only customer invoices can be printed.")
    if not values:
        return form("Export Printable Invoice", "documents.print", [
            field("path", "Destination", f"Invoice-{doc.id}.html", kind="save")],
            context={"document": doc.id})
    path = destination_path(values["path"], session.database.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    business_name = session.service.business.name() or ""
    with private_output(path) as temporary:
        temporary.write_text("""<!doctype html><html><head><meta charset="utf-8"><title>Invoice</title>
<style>body{font:16px sans-serif;max-width:800px;margin:3em auto;color:#222}h1{font-size:2em}
.total{font-size:1.4em;font-weight:bold;border-top:1px solid #888;padding-top:1em}</style></head><body>
<h1>Invoice """ + escape(doc.document_number) + """</h1><p><strong>From:</strong> """ + escape(business_name) + """</p>
<p><strong>Bill to:</strong> """ + escape(doc.party) + """</p>
<p>Issued """ + str(doc.issue_date) + """ · Due """ + str(doc.due_date) + """</p>
<p>""" + escape(doc.memo) + """</p><p>""" + escape(doc.category) + """</p>
<p>Subtotal """ + cents_to_dollars(doc.amount - doc.sales_tax) + """ · Sales tax """ + cents_to_dollars(doc.sales_tax) + """</p>
<p class="total">Invoice total: """ + cents_to_dollars(doc.amount) + """</p>
<p>Open balance as of """ + str(when) + """: """ + cents_to_dollars(doc.balance) + """</p>
<script>window.print()</script></body></html>""", "utf-8")
    return notice("Invoice Exported", f"Saved a printable invoice to {path}.", refresh=True)
