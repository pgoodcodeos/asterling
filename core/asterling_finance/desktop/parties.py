"""Customer and vendor management, statements, and printable invoices."""
from datetime import date
from html import escape

from ..models import cents_to_dollars
from .settlements import LABELS
from .views import choice, destination_path, field, form, notice, private_output, table


def _party(session, context):
    party = session.service.documents.get_party_by_id(
        int(context.get("party", context.get("transaction"))))
    if party is None:
        raise ValueError("Customer or vendor not found.")
    return party


def _unapplied_label(value):
    if value > 0:
        return f"Unapplied payments: -{cents_to_dollars(value)}"
    if value < 0:
        return f"Unapplied refunds: {cents_to_dollars(-value)}"
    return "Unapplied payments: $0.00"


def action_list(session, values, context):
    kind = context.get("kind", "customer")
    parties = session.service.documents.list_parties(kind)
    rows = [(p["name"], p["city"], p["region"], f"Net {p['terms_days']}") for p in parties]
    other = "vendor" if kind == "customer" else "customer"
    return {
        "kind": "table",
        "refresh": True,
        "title": "Customers" if kind == "customer" else "Vendors",
        "table": table(("Name", "City", "Region", "Terms"), rows,
            [p["id"] for p in parties], "parties.details"),
        "buttons": [
            {"title": "New Customer" if kind == "customer" else "New Vendor",
                "action": "parties.edit", "context": {"kind": kind}},
            {"title": "Vendors" if kind == "customer" else "Customers",
                "action": "parties.list", "context": {"kind": other}},
        ],
    }


def action_edit(session, values, context):
    documents = session.service.documents
    party_id = context.get("party")
    prior = documents.get_party_by_id(int(party_id), context.get("kind")) if party_id else None
    kind = prior["kind"] if prior else context.get("kind", "customer")
    if not values:
        def prior_value(key, default=""):
            return prior[key] if prior else default

        receivable_or_payable = "Accounts Receivable" if kind == "customer" else "Accounts Payable"
        accounts = session.service.active_ordinary_accounts((receivable_or_payable,))
        title = ("Edit Customer" if kind == "customer" else "Edit Vendor") if prior else (
            "New Customer" if kind == "customer" else "New Vendor")
        return form(title, "parties.edit", [
            field("name", "Name", prior_value("name")),
            field("address1", "Address", prior_value("address1")),
            field("address2", "Address line 2", prior_value("address2")),
            field("city", "City", prior_value("city")),
            field("region", "State / region", prior_value("region")),
            field("postal_code", "Postal code", prior_value("postal_code")),
            field("country", "Country", prior_value("country")),
            field("terms_days", "Payment terms (days)", str(prior_value("terms_days", 30))),
            field("default_account", "Default receivable / payable account",
                str(prior_value("default_account_id") or ""), kind="choice",
                options=[choice("", "Use standard default"),
                    *[choice(a["id"], a["name"]) for a in accounts]]),
            field("default_category", "Default income / expense category",
                prior_value("default_category")),
        ], context={"kind": kind, "party": prior["id"] if prior else ""})

    name = values.get("name", "").strip()
    if prior:
        match = documents.get_party(kind, name)
        if not match or match["id"] != prior["id"]:
            raise ValueError("Customer and vendor names cannot be changed here.")
    elif documents.get_party(kind, name):
        raise ValueError("That customer or vendor already exists. Open it from the list to edit its details.")

    account = values.get("default_account") or None
    try:
        terms_days = int(values.get("terms_days", "30"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Enter payment terms as a whole number of days.") from exc
    documents.save_party(kind, name,
        address1=values.get("address1", ""), address2=values.get("address2", ""),
        city=values.get("city", ""), region=values.get("region", ""),
        postal_code=values.get("postal_code", ""), country=values.get("country", ""),
        terms_days=terms_days, default_account_id=int(account) if account else None,
        default_category=values.get("default_category", ""))
    session.discard_undo()
    return action_list(session, {}, {"kind": kind})


def _address_lines(party):
    if party is None:
        return []
    locality = " ".join(party[key] for key in ("city", "region", "postal_code") if party[key])
    return [line for line in (party["address1"], party["address2"], locality, party["country"]) if line]


def _statement(session, party, as_of):
    """Use one cutoff and one read snapshot for statements, details and exports."""
    documents = session.service.documents
    kind, name = party["kind"], party["name"]
    with session.database.connection.read_snapshot():
        balances = documents.party_balances(kind, name, as_of=as_of)
        unapplied = documents.party_unapplied(kind, name, as_of=as_of)
    outstanding = sum(r["balance"] for r in balances) - unapplied
    rows = [(r["document_number"], r["issue_date"], r["due_date"],
        cents_to_dollars(r["amount"]), cents_to_dollars(r["balance"])) for r in balances]
    return rows, unapplied, outstanding


_STATEMENT_HEADERS = ("Number", "Issued", "Due", "Total", "Open")


def action_details(session, values, context):
    party = _party(session, context)
    kind, name = party["kind"], party["name"]
    as_of = date.fromisoformat(context.get("as_of", str(date.today())))
    rows, unapplied, outstanding = _statement(session, party, as_of)
    address = "\n".join(_address_lines(party))
    document_kind = "invoice" if kind == "customer" else "bill"
    return {
        "kind": "table",
        "refresh": True,
        "title": name,
        "detail": f"{address}\nNet {party['terms_days']} · Open balance as of {as_of}: "
            f"{cents_to_dollars(outstanding)}\n{_unapplied_label(unapplied)}",
        "table": table(_STATEMENT_HEADERS, rows),
        "buttons": [
            {"title": "Edit", "action": "parties.edit",
                "context": {"kind": kind, "party": party["id"]}},
            {"title": "Statement…", "action": "parties.statement",
                "context": {"kind": kind, "party": party["id"]}},
            {"title": "New Invoice" if kind == "customer" else "New Bill",
                "action": "documents.new", "context": {"kind": document_kind, "party": name}},
        ],
    }


def action_statement(session, values, context):
    party = _party(session, context)
    if not values:
        return form("Statement As Of", "parties.statement", [
            field("as_of", "As of date", context.get("as_of", str(date.today())), kind="date")],
            context={"party": party["id"], "kind": party["kind"]})
    as_of = date.fromisoformat(values["as_of"])
    rows, unapplied, outstanding = _statement(session, party, as_of)
    return {
        "kind": "table",
        "title": f"Statement · {party['name']}",
        "detail": f"Through {as_of} · Outstanding {cents_to_dollars(outstanding)} · "
            f"{_unapplied_label(unapplied)}",
        "table": table(_STATEMENT_HEADERS, rows),
        "buttons": [
            {"title": "Activity", "action": "parties.activity",
                "context": {"kind": party["kind"], "party": party["id"], "as_of": str(as_of)}},
            {"title": "Export statement…", "action": "parties.export_statement",
                "context": {"kind": party["kind"], "party": party["id"], "as_of": str(as_of)}},
        ],
    }


def action_activity(session, values, context):
    party = _party(session, context)
    as_of = date.fromisoformat(context.get("as_of", str(date.today())))
    documents = session.service.documents
    rows = []
    for doc in documents.party_balances(party["kind"], party["name"], as_of=as_of):
        label = "Invoice" if party["kind"] == "customer" else "Bill"
        rows.append((doc["issue_date"], doc["document_number"], label, doc["amount"]))
    for event in documents.party_history(party["kind"], party["name"], end=as_of):
        activity = event["activity"]
        label = "Sales return" if activity == "credit" and event["reason"] == "return" else LABELS[activity]
        # Changing application within one party has no effect on the statement total.
        change = 0 if activity in {"allocate", "unapply"} else -event["amount"]
        if not change:
            label += f' · {cents_to_dollars(abs(event["amount"]))}'
        rows.append((event["payment_date"], event["document_number"] or "", label, change))
    running, history = 0, []
    for day, number, label, change in sorted(rows, key=lambda r: r[0]):
        running += change
        history.append((day, number, label, cents_to_dollars(change), cents_to_dollars(running)))
    return {"kind": "table", "title": f"Activity · {party['name']}",
        "table": table(("Date", "Document", "Activity", "Change", "Outstanding"), history)}


def action_export_statement(session, values, context):
    party = _party(session, context)
    as_of = date.fromisoformat(context.get("as_of", str(date.today())))
    if not values:
        return form("Export Statement", "parties.export_statement", [
            field("path", "Destination", f"Statement-{party['id']}.html", kind="save")],
            context={"kind": party["kind"], "party": party["id"], "as_of": str(as_of)})
    path = destination_path(values["path"], session.database.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows, unapplied, total = _statement(session, party, as_of)
    headers = "".join(f"<th>{escape(label)}</th>" for label in _STATEMENT_HEADERS)
    tr = "".join("<tr>" + "".join(f"<td>{escape(value)}</td>" for value in row) + "</tr>" for row in rows)
    address = "<br>".join(escape(line) for line in _address_lines(party))
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>Statement</title>
<style>body{{font:16px sans-serif;max-width:850px;margin:3em auto;color:#222}}table{{width:100%;border-collapse:collapse}}
th,td{{padding:.6em;border-bottom:1px solid #ccc;text-align:left}}@media print{{body{{margin:0;max-width:none}}}}</style></head>
<body><h1>{escape(session.service.business.name() or '')}</h1><h2>Statement · {escape(party['name'])}</h2>
<p>{address}</p><p>As of {as_of}</p><table><thead><tr>{headers}</tr></thead>
<tbody>{tr}</tbody></table><p>{escape(_unapplied_label(unapplied))}</p>
<h2>Outstanding {cents_to_dollars(total)}</h2></body></html>"""
    with private_output(path) as temporary:
        temporary.write_text(html, "utf-8")
    return notice("Statement Exported", f"Saved a statement to {path}.", refresh=True)


def action_print(session, values, context):
    documents = session.service.documents
    today = date.today()
    document_id = int(context["document"])
    doc = documents.get(document_id)
    as_of = max(today, doc.issue_date)
    if as_of > today:
        doc = documents.get(document_id, as_of=as_of)
    if doc.kind != "invoice":
        raise ValueError("Only customer invoices can be printed.")
    if not values:
        return form("Export Printable Invoice", "documents.print", [
            field("path", "Destination", f"Invoice-{doc.id}.html", kind="save")],
            context={"document": doc.id})
    path = destination_path(values["path"], session.database.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    business = escape(session.service.business.name() or "")
    party = documents.get_party("customer", doc.party)
    address = "<br>".join(escape(line) for line in _address_lines(party))
    lines = documents.lines(doc.id)
    if lines:
        line_rows = []
        for line in lines:
            tax_name = line["tax_name"] or "Tax"
            tax_label = f"{tax_name} {line['tax_rate']}%" if line["tax"] else "No tax"
            line_rows.append(
                f"<tr><td>{escape(line['description'])}</td><td>{escape(str(line['quantity']))}</td>"
                f"<td>{cents_to_dollars(line['unit_rate'])}</td>"
                f"<td>{cents_to_dollars(line['discount'])}</td>"
                f"<td>{escape(tax_label)} · {cents_to_dollars(line['tax'])}</td>"
                f"<td>{cents_to_dollars(line['total'])}</td></tr>")
        body = "".join(line_rows)
        subtotal = sum(line["subtotal"] for line in lines)
        total_tax = sum(line["tax"] for line in lines)
    else:
        description = documents.description(doc.id) or "Invoice"
        subtotal = doc.amount - doc.sales_tax
        total_tax = doc.sales_tax
        body = (f"<tr><td>{escape(description)}</td><td>1</td>"
            f"<td>{cents_to_dollars(subtotal)}</td><td>$0.00</td>"
            f"<td>{cents_to_dollars(total_tax)}</td><td>{cents_to_dollars(doc.amount)}</td></tr>")
    terms_days = (doc.due_date - doc.issue_date).days
    terms = "Due on receipt" if terms_days == 0 else f"Net {terms_days} days"
    content = f"""<!doctype html><html><head><meta charset="utf-8">
<title>Invoice {escape(doc.document_number)}</title><style>
body{{font:16px/1.45 sans-serif;max-width:850px;margin:3em auto;padding:0 1em;color:#222}}
h1{{font-size:2em;margin-bottom:.2em}}.meta{{display:flex;justify-content:space-between;gap:2em;margin:2em 0}}
table{{width:100%;border-collapse:collapse}}td,th{{padding:.65em .5em;border-bottom:1px solid #bbb;text-align:left}}
th{{background:#f3f3f3}}.amount{{text-align:right;white-space:nowrap}}.summary{{margin:1.5em 0 0 auto;width:20em}}
.summary div{{display:flex;justify-content:space-between;padding:.3em 0}}.grand{{font-size:1.3em;font-weight:bold;border-top:2px solid #333;margin-top:.5em;padding-top:.7em}}
@media print{{body{{max-width:none;margin:0;padding:0;font-size:11pt}}thead{{display:table-header-group}}tr{{break-inside:avoid}}}}
</style></head><body><h1>Invoice</h1><strong>{business}</strong>
<div class="meta"><div><b>Bill to</b><br>{escape(doc.party)}<br>{address}</div>
<div><b>Invoice:</b> {escape(doc.document_number)}<br><b>Issued:</b> {doc.issue_date}<br>
<b>Due:</b> {doc.due_date}<br><b>Terms:</b> {terms}</div></div>
<table><thead><tr><th>Description</th><th>Qty</th><th>Rate</th><th>Discount</th><th>Tax</th><th>Amount</th></tr></thead>
<tbody>{body}</tbody></table><div class="summary"><div>Subtotal {cents_to_dollars(subtotal)}</div>
<div>Sales tax {cents_to_dollars(total_tax)}</div>
<div class="grand"><span>Invoice total</span><span>{cents_to_dollars(doc.amount)}</span></div>
<div><span>Balance due as of {as_of}</span><span>{cents_to_dollars(doc.balance)}</span></div></div>
<script>window.print()</script></body></html>"""
    with private_output(path) as temporary:
        temporary.write_text(content, "utf-8")
    return notice("Invoice Exported", f"Saved a printable invoice to {path}.", refresh=True)
