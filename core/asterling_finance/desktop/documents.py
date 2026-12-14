"""Desktop workflows for customer invoices and vendor bills."""
from datetime import date, timedelta

from ..models import cents_to_dollars, dollars_to_cents
from . import parties, settlements
from .views import choice, field, form, table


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
            {"title": f"Itemized {kind.title()}…", "action": "billing.new", "context": {"kind": kind}},
            {"title": "Drafts…", "action": "billing.drafts", "context": {"kind": kind}},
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
    session.service.add_account(values["name"], "Accounts Receivable" if kind == "invoice" else "Accounts Payable")
    return {**action_new(session, {}, context), "refresh": True}


def action_new(session, values, context):
    session.service.business.require_configured()
    kind = context.get("kind", "invoice")
    if not values:
        return _document_form(session, kind, context.get("party", ""))
    issue_date = date.fromisoformat(values["issue"])
    due_date = date.fromisoformat(values["due"])
    session.service.documents.create(kind, values["number"], values["party"], issue_date,
        due_date, dollars_to_cents(values["amount"]), int(values["account"]), values["category"],
        values.get("memo", ""), sales_tax=dollars_to_cents(values.get("tax") or "0"),
        tax_account_id=int(values["tax_account"]) if values.get("tax_account") else None,
        description=values.get("description", ""))
    session.discard_undo()
    return action_list(session, {}, {"kind": kind, "as_of": str(max(date.today(), issue_date))})


def _document_form(session, kind, party):
    ledger_type = "Accounts Receivable" if kind == "invoice" else "Accounts Payable"
    accounts = session.service.active_ordinary_accounts((ledger_type,))
    if not accounts:
        return form(f"Set Up {ledger_type}", "documents.setup",
            [field("name", "New account name", ledger_type)],
            detail=f"Create a register for outstanding {kind}s.", button="Create and Continue", context={"kind": kind, "party": party})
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
    profile = session.service.documents.get_party(kind, party)
    default_account = profile["default_account_id"] if profile else None
    if default_account not in {a["id"] for a in accounts}:
        default_account = accounts[0]["id"]
    category = profile["default_category"] if profile else None
    terms = profile["terms_days"] if profile else 0
    people = {p["name"] for p in session.service.documents.list_parties(kind)}
    people.update(session.service.list_payees())
    return form("New Invoice" if kind == "invoice" else "New Bill", "documents.new", [
        field("number", "Invoice / bill number"), field("party", "Customer" if kind == "invoice" else "Vendor",
            party, kind="suggest", options=sorted(people, key=str.casefold)),
        field("issue", "Issue date", str(date.today()), kind="date"),
        field("due", "Due date", str(date.today() + timedelta(days=terms)), kind="date"),
        field("amount", "Total amount"), *tax_fields,
        field("account", "Receivable / payable account", str(default_account), kind="choice",
            options=[choice(a["id"], a["name"]) for a in accounts]),
        field("category", "Income or expense category", category if category in categories else categories[0],
            kind="choice", options=options),
        *([field("description", "Description shown on invoice")] if kind == "invoice" else []),
        field("memo", "Private memo")], context={"kind": kind})


def action_details(session, values, context):
    documents = session.service.documents
    key = int(context.get("document", context.get("transaction")))
    with session.database.connection.read_snapshot():
        doc = documents.get(key, as_of=date.max)
        if values:
            return action_list(session, {}, {"kind": doc.kind})
        history = documents.history(doc.id, as_of=date.max)

    rows = [(item["payment_date"], item["reason"].title() if item["activity"] == "credit" and item["reason"]
        else settlements.LABELS[item["activity"]], cents_to_dollars(item["amount"]), item["memo"]) for item in history]
    buttons = []

    def button(title, action, **extra):
        buttons.append({"title": title, "action": action, "context": {"document": doc.id, **extra}})

    if doc.balance:
        button("Record Payment…", "documents.payment")
        button("Apply Existing Bank Entry…", "documents.apply_existing")
    button("Issue Credit…" if doc.kind == "invoice" else "Record Vendor Credit…", "documents.credit")
    button("Payment Options…", "settlements.options")
    if documents.lines(doc.id):
        button("View Lines…", "billing.lines")
    if doc.kind == "invoice":
        button("Print Invoice…", "documents.print")
    detail = (f"{doc.party}\nIssued {doc.issue_date} · Due {doc.due_date}\nTotal {cents_to_dollars(doc.amount)}"
        f" · Open after all postings {cents_to_dollars(doc.balance)}")
    return {"kind": "table", "refresh": True, "title": f"{doc.kind.title()} {doc.document_number}",
        "detail": detail, "table": table(("Date", "Activity", "Amount", "Memo"), rows), "buttons": buttons}


def action_credit(session, values, context):
    ledger = session.service.documents
    doc = ledger.get(int(context["document"]), as_of=date.max)
    if not values:
        fields = [field("date", "Credit date", str(date.today()), kind="date")]
        lines = [row for row in ledger.lines(doc.id) if row["total"]]
        if lines:
            fields.append(field("line", "Original line", str(lines[0]["position"]), kind="choice",
                options=[choice(r["position"], f'{r["description"]} · {cents_to_dollars(r["total"])}') for r in lines]))
        if doc.kind == "invoice":
            returns = [name for _, name, role in session.service.business.category_roles() if role == "sales_return"]
            fields.append(field("reason", "Credit treatment", "", kind="choice", options=[
                choice("", "Correct original revenue"), *[choice(name, f"Return or allowance · {name}") for name in returns]]))
        fields.append(field("amount", "Credit amount"))
        if doc.sales_tax:
            fields.append(field("tax", "Sales tax included in credit", "0.00"))
        fields.extend([field("release_paid", "Release any paid portion as unapplied funds", False, kind="toggle"),
            field("memo", "Private memo")])
        title = "Issue Credit" if doc.kind == "invoice" else "Record Vendor Credit"
        return form(title, "documents.credit", fields, context={"document": doc.id},
            detail="Refund released funds under Payments and Advances, or apply them to another document.")
    credit_date = date.fromisoformat(values["date"])
    ledger.credit(doc.id, credit_date, dollars_to_cents(values["amount"]), values.get("memo", ""),
        sales_tax=dollars_to_cents(values.get("tax") or "0"), reason="return" if values.get("reason") else "correction",
        category=values.get("reason"), release_paid=values.get("release_paid", False),
        line_position=int(values["line"]) if values.get("line") is not None else None)
    session.discard_undo()
    return action_details(session, {}, context)


def action_payment(session, values, context):
    return settlements.action_settle(session, values, context)


def action_as_of(session, values, context):
    kind = context.get("kind", "invoice")
    if not values:
        return form("Open Balances As Of", "documents.as_of", [
            field("as_of", "As of date", str(date.today()), kind="date")], context={"kind": kind})
    return action_list(session, {}, {"kind": kind, "as_of": values["as_of"]})


def action_apply_existing(session, values, context):
    return settlements.action_existing(session, values, context)


def action_print(session, values, context):
    return parties.action_print(session, values, context)
