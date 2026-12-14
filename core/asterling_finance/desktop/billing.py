"""Desktop editing for itemized invoices, bills, drafts, and sales tax tables."""
from datetime import date, timedelta

from ..billing import BILL_ASSET_ACCOUNT_TYPES, BillingLine
from ..models import cents_to_dollars, dollars_to_cents
from .views import choice, field, form, table


def _document_title(kind):
    return "Invoice" if kind == "invoice" else "Bill"


def _party_title(kind):
    return "Customer" if kind == "invoice" else "Vendor"


def _ledger_type(kind):
    return "Accounts Receivable" if kind == "invoice" else "Accounts Payable"


def _party_field(documents, kind, party=""):
    return field("party", _party_title(kind), party, kind="suggest",
        options=[row["name"] for row in documents.list_parties(kind)])


def _header_fields(accounts, number, issue, due, account_id, memo):
    return [
        field("number", "Number", number),
        field("issue", "Issue date", str(issue), kind="date"),
        field("due", "Due date", str(due), kind="date"),
        _account_field(accounts, account_id, "Receivable / payable account"),
        field("memo", "Private memo", memo),
    ]


def _account_field(accounts, account_id, label):
    choices = [choice(row["id"], row["name"]) for row in accounts]
    selected = str(account_id)
    if not any(option["value"] == selected for option in choices):
        choices.insert(0, choice("", "Choose an active account…"))
        selected = ""

    return field("account", label, selected, kind="choice", options=choices)


def _chosen_account(values):
    if not values["account"]:
        raise ValueError("Choose an active account.")

    return int(values["account"])


def _dates(values):
    return date.fromisoformat(values["issue"]), date.fromisoformat(values["due"])


def _target(context, name):
    return int(context[name] if name in context else context["transaction"])


def _version(session):
    return [session.version(), session.database.connection.total_changes, session.book_token]


def _expected_version(session, context):
    version = context.get("version")
    if version is None:
        return None
    if version != _version(session):
        raise ValueError("The database changed while this form was open. Reopen the form and review the current values.")
    return version[0]


def _safe_due(issue, terms_days):
    try:
        return issue + timedelta(days=terms_days)
    except OverflowError as exc:
        raise ValueError("The customer or vendor terms extend beyond the supported dates.") from exc


def action_new(session, values, context):
    documents = session.service.documents
    kind = documents._kind(context.get("kind", "invoice"))
    if values:
        _expected_version(session, context)
    version = _version(session)
    accounts = session.service.active_ordinary_accounts((_ledger_type(kind),))
    context = {**context, "kind": kind, "version": version}
    if not accounts:
        return _setup_form(_ledger_type(kind), "billing.setup_account", context)
    if not values:
        return form(f"New {_document_title(kind)}", "billing.new", [
            _party_field(documents, kind),
            field("issue", "Issue date", str(date.today()), kind="date"),
        ], context=context, button="Continue")
    party = values["party"].strip()
    if not party:
        raise ValueError(f"Enter a {_party_title(kind).lower()} name.")
    issue = date.fromisoformat(values["issue"])
    record = documents.get_party(kind, party)
    due = _safe_due(issue, record["terms_days"]) if record else issue
    preferred = record["default_account_id"] if record else None
    account_id = preferred if any(a["id"] == preferred for a in accounts) else accounts[0]["id"]
    return form(f"New {_document_title(kind)}", "billing.create_draft",
        _header_fields(accounts, values.get("number", ""), issue, due, account_id, values.get("memo", "")),
        detail=party, context={"kind": kind, "party": party, "version": version}, button="Create Draft")


def _setup_form(account_type, action, context):
    return form(f"Set Up {account_type}", action, [field("name", "Account name", account_type)],
        button="Create and Continue", context=context)


def action_setup_account(session, values, context):
    kind = context["kind"]
    with session.edit(expected_version=_expected_version(session, context)):
        session.service.add_account(values["name"], _ledger_type(kind))
    return {**action_new(session, {}, context), "refresh": True}


def action_create_draft(session, values, context):
    issue, due = _dates(values)
    account = _chosen_account(values)
    with session.edit(expected_version=_expected_version(session, context)):
        draft_id = session.service.documents.create_draft(context["kind"], values["number"], context["party"],
            issue, due, account, memo=values.get("memo", ""))

    return action_draft(session, {}, {"draft": draft_id})


def action_drafts(session, values, context):
    kind = context.get("kind")
    drafts = session.service.documents.drafts(kind)
    buttons = [{"title": f"New {_document_title(item)}", "action": "billing.new", "context": {"kind": item}}
        for item in ((kind,) if kind else ("invoice", "bill"))]
    return {"kind": "table", "title": f"Draft {_document_title(kind)}s" if kind else "Draft Invoices and Bills",
        "table": table(("Type", "Number", "Customer / Vendor", "Issued", "Due", "Total"), [
            (_document_title(row["kind"]), row["document_number"], row["party"], row["issue_date"],
                row["due_date"], cents_to_dollars(row["amount"])) for row in drafts
        ], [row["id"] for row in drafts], "billing.draft"), "buttons": buttons}


def action_draft(session, values, context):
    documents = session.service.documents
    draft_id = _target(context, "draft")
    with session.database.connection.read_snapshot():
        draft = documents.draft(draft_id)
        lines = documents.draft_lines(draft_id)
    kind = draft["kind"]
    options = [("Add Line", "line"), ("Edit Header", "edit_draft"), ("Discard Draft…", "discard_draft")]
    if lines:
        options.insert(0, (f"Post {_document_title(kind)}…", "post_draft"))
        options[2:2] = [("Edit Line…", "select_line"), ("Remove Line…", "remove_line")]
    return {"kind": "table", "refresh": True, "title": f"Draft {_document_title(kind)} {draft['document_number']}",
        "detail": (f"{draft['party']}\nIssued {draft['issue_date']} · Due {draft['due_date']}\n"
            f"Total {cents_to_dollars(sum(line['total'] for line in lines))}"),
        "table": _line_table(session.service, lines),
        "buttons": [{"title": title, "action": f"billing.{name}", "context": {"draft": draft_id}}
            for title, name in options]}


def _line_table(service, lines):
    asset_names = service.account_names(line["asset_account_id"] for line in lines if line["asset_account_id"] is not None)
    return table(("Description", "Quantity", "Unit rate", "Discount", "Allocation", "Subtotal", "Tax", "Total"), [
        (line["description"], line["quantity"], cents_to_dollars(line["unit_rate"]), cents_to_dollars(line["discount"]),
            line["category"] or asset_names[line["asset_account_id"]], cents_to_dollars(line["subtotal"]),
            cents_to_dollars(line["tax"]), cents_to_dollars(line["total"])) for line in lines
    ])


def action_lines(session, values, context):
    from .documents import action_details

    key = _target(context, "document")
    if values:
        return action_details(session, {}, {"document": key})
    documents = session.service.documents
    with session.database.connection.read_snapshot():
        doc = documents.get(key, as_of=date.max)
        lines = _line_table(session.service, documents.lines(key))
    return {"kind": "table", "title": f"{_document_title(doc.kind)} {doc.document_number} Lines",
        "detail": f"{doc.party}\nTotal {cents_to_dollars(doc.amount)}", "table": lines,
        "buttons": [{"title": "Document Activity", "action": "documents.details", "context": {"document": key}}]}


def action_edit_draft(session, values, context):
    documents = session.service.documents
    key = _target(context, "draft")
    if not values:
        version = _version(session)
        draft = documents.draft(key)
        kind = draft["kind"]
        accounts = session.service.active_ordinary_accounts((_ledger_type(kind),))
        if not accounts:
            raise ValueError(f"Add an active {_ledger_type(kind)} account first.")
        return form(f"Edit Draft {_document_title(kind)}", "billing.edit_draft", [
            _party_field(documents, kind, draft["party"]),
            *_header_fields(accounts, draft["document_number"], draft["issue_date"], draft["due_date"],
                draft["ledger_account_id"], draft["memo"]),
        ], context={"draft": key, "version": version})
    issue, due = _dates(values)
    account = _chosen_account(values)
    with session.edit(expected_version=_expected_version(session, context)):
        documents.update_draft(key, values["number"], values["party"], issue, due, account, values.get("memo", ""))

    return action_draft(session, {}, {"draft": key})


def _line_fields(session, draft, existing):
    documents = session.service.documents
    kind = draft["kind"]
    party = documents.get_party(kind, draft["party"])
    default_category = party["default_category"] if party else ""
    expected_role = "income" if kind == "invoice" else "expense"
    destinations = [choice(f"category:{name}", name) for _, name, role in session.service.business.category_roles()
        if role == expected_role and name.casefold() != "loan principal"]
    if kind == "bill":
        destinations += [choice(f"asset:{row['id']}", f"{row['name']} (asset account)")
            for row in session.service.active_ordinary_accounts(BILL_ASSET_ACCOUNT_TYPES)]
    if not destinations:
        raise ValueError(f"Assign a category the {expected_role} business role in Manage → Business Category Roles.")
    destination = f"category:{default_category}"
    if existing:
        destination = f"asset:{existing['asset_account_id']}" if existing["asset_account_id"] is not None else (
            f"category:{documents._category_for_line(existing)}")
    if not any(option["value"] == destination for option in destinations):
        destinations.insert(0, choice("", "Select an allocation"))
        destination = ""
    fields = [
        field("description", "Description", existing["description"] if existing else ""),
        field("quantity", "Quantity", existing["quantity"] if existing else "1"),
        field("unit_rate", "Unit rate", cents_to_dollars(existing["unit_rate"]) if existing else ""),
        field("discount", "Line discount amount", cents_to_dollars(existing["discount"]) if existing else "0.00"),
        field("destination", "Income category" if kind == "invoice" else "Expense category / asset account",
            destination, kind="choice", options=destinations),
    ]
    if kind == "invoice":
        current = existing["tax_table_id"] if existing else None
        options = [choice(row["id"], f"{row['name']} ({row['rate']}%)")
            for row in documents.tax_tables() if row["id"] != current]
        if current is not None:
            options.insert(0, choice(current, f"{existing['tax_name']} ({existing['tax_rate']}%)"))
        fields.append(field("tax_table", "Sales tax table", str(current) if current is not None else "", kind="choice",
            options=[choice("", "None"), *options]))
    return fields


def action_line(session, values, context):
    documents = session.service.documents
    draft_id = int(context["draft"])
    position = context.get("position", context.get("transaction"))
    if position is not None:
        position = int(position)
    if not values:
        version = _version(session)
        draft = documents.draft(draft_id)
        existing = documents.draft_line(draft_id, position) if position is not None else None
        return form("Add Line" if existing is None else "Edit Line", "billing.line",
            _line_fields(session, draft, existing), context={"draft": draft_id, "position": position,
                "version": version})
    target, _, destination = values.get("destination", "").partition(":")
    if not destination or target not in {"category", "asset"}:
        raise ValueError("Choose an allocation for this line.")
    line = BillingLine(
        values["description"], values["quantity"], dollars_to_cents(values["unit_rate"]),
        category=destination if target == "category" else None, discount=dollars_to_cents(values.get("discount") or "0"),
        asset_account_id=int(destination) if target == "asset" else None,
        tax_table_id=int(values["tax_table"]) if values.get("tax_table") else None)
    with session.edit(expected_version=_expected_version(session, context)):
        documents.save_draft_line(draft_id, line, position=position)
    return action_draft(session, {}, {"draft": draft_id})


def action_remove_line(session, values, context):
    key = int(context["draft"])
    documents = session.service.documents
    if not values:
        version = _version(session)
        options = [choice(row["position"], row["description"]) for row in documents.draft_lines(key)]
        if not options:
            raise ValueError("There are no lines in this draft.")
        return form("Remove Draft Line", "billing.remove_line", [
            field("position", "Line", options[0]["value"], kind="choice", options=options)],
            button="Remove Line", context={"draft": key, "version": version})
    with session.edit(expected_version=_expected_version(session, context)):
        documents.remove_draft_line(key, int(values["position"]))
    return action_draft(session, {}, {"draft": key})


def action_select_line(session, values, context):
    key = int(context["draft"])
    if values:
        _expected_version(session, context)
        return action_line(session, {}, {"draft": key, "position": int(values["position"])})
    version = _version(session)
    options = [choice(row["position"], row["description"]) for row in session.service.documents.draft_lines(key)]
    if not options:
        raise ValueError("There are no lines in this draft.")
    return form("Choose Draft Line", "billing.select_line", [
        field("position", "Line", options[0]["value"], kind="choice", options=options)],
        button="Edit Line", context={"draft": key, "version": version})


def action_discard_draft(session, values, context):
    key = int(context["draft"])
    documents = session.service.documents
    if not values:
        version = _version(session)
        draft = documents.draft(key)
        return form("Discard Draft", "billing.discard_draft",
            detail=f"Discard {_document_title(draft['kind']).lower()} {draft['document_number']} for {draft['party']}?",
            button="Discard Draft", context={"draft": key, "version": version})
    with session.edit(expected_version=_expected_version(session, context)):
        kind = documents.draft(key)["kind"]
        documents.discard_draft(key)
    return action_drafts(session, {}, {"kind": kind})


def action_post_draft(session, values, context):
    from .documents import action_details

    key = int(context["draft"])
    documents = session.service.documents
    if not values:
        version = _version(session)
        with session.database.connection.read_snapshot():
            draft = documents.draft(key)
            lines = documents.draft_lines(key)
        if not lines:
            raise ValueError("Add at least one line before posting this document.")
        amount = sum(line["total"] for line in lines)
        if not amount:
            raise ValueError("Document total must be greater than zero.")
        title = _document_title(draft["kind"])
        return form(f"Post {title}", "billing.post_draft",
            detail=(f"Post {title.lower()} {draft['document_number']} for {draft['party']} "
                f"with a total of {cents_to_dollars(amount)}?"),
            button=f"Post {title}", context={"draft": key, "version": version})
    # Posted documents cannot be undone. Validate the preview under the
    # write lock without making a full undo copy that would be discarded.
    with session.database.connection.atomic():
        _expected_version(session, context)
        posted = documents.post_draft(key)
    session.discard_undo()
    return action_details(session, {}, {"document": posted})


def action_taxes(session, values, context):
    documents = session.service.documents
    records = documents.tax_tables(include_archived=True)
    accounts = session.service.account_names(row["account_id"] for row in records)
    return {"kind": "table", "refresh": True, "title": "Sales Tax Tables",
        "table": table(("Name", "Rate", "Payable account", "Status"),
            [(row["name"], f"{row['rate']}%", accounts[row["account_id"]],
                "Archived" if row["is_archived"] else "Active") for row in records],
            [row["id"] for row in records], "billing.tax"),
        "buttons": [{"title": "New Sales Tax Table", "action": "billing.tax", "context": {}}]}


def action_tax(session, values, context):
    documents = session.service.documents
    key = context.get("tax_table", context.get("transaction"))
    key = int(key) if key is not None else None
    if not values:
        version = _version(session)
        record = documents.tax_table(key) if key is not None else None
        accounts = session.service.active_ordinary_accounts(("Sales Tax Payable",))
        if not accounts:
            return _setup_form("Sales Tax Payable", "billing.setup_tax_account", {"tax_table": key, "version": version})
        account = record["account_id"] if record else accounts[0]["id"]
        fields = [
            field("name", "Name", record["name"] if record else ""),
            field("rate", "Rate (%)", record["rate"] if record else ""),
            _account_field(accounts, account, "Payable account"),
        ]
        if record:
            fields.append(field("archived", "Archived", bool(record["is_archived"]), kind="toggle"))
        return form("Edit Sales Tax Table" if record else "New Sales Tax Table", "billing.tax", fields,
            context={"tax_table": key, "version": version})

    account = _chosen_account(values)
    with session.edit(expected_version=_expected_version(session, context)):
        key = documents.save_tax_table(values["name"], values["rate"], account, table_id=key)
        documents.archive_tax_table(key, values.get("archived", False))

    return action_taxes(session, {}, {})


def action_setup_tax_account(session, values, context):
    with session.edit(expected_version=_expected_version(session, context)):
        session.service.add_account(values["name"], "Sales Tax Payable")
    return {**action_tax(session, {}, context), "refresh": True}
