"""Shared desktop forms for settlements, unapplied balances, and corrections."""
from datetime import date

from ..models import cents_to_decimal, cents_to_dollars, dollars_to_cents
from ..settlements import party_key, settlement_accounts
from .views import choice, field, form, table

LABELS = {"payment": "Payment", "credit": "Credit", "reversal": "Payment reversal", "allocate": "Applied funds",
    "unapply": "Released payment", "refund": "Refund", "writeoff": "Bad debt write-off",
    "move_in": "Reassigned in", "move_out": "Reassigned out"}


def _bank_field(session, kind):
    accounts = session.service.active_ordinary_accounts(settlement_accounts(kind))
    if not accounts:
        raise ValueError("Create a settlement account first.")
    return field("account", "Payment account", str(accounts[0]["id"]), kind="choice",
        options=[choice(a["id"], a["name"]) for a in accounts])


def _done(session, context):
    session.discard_undo()
    if context.get("document"):
        from .documents import action_details
        return action_details(session, {}, context)
    return action_list(session, {}, {})


def action_list(session, values, context):
    payments = session.service.documents.bank_payments()
    rows = [(day, party, "Customer" if kind == "invoice" else "Vendor", account, cents_to_dollars(total), status)
        for _, day, party, kind, total, status, account in payments]
    advances = session.service.documents.unapplied(date.max)
    registers = session.service.account_names(row["ledger_account_id"] for row in advances)
    detail = " · ".join(f'{p["party"]} ({registers[p["ledger_account_id"]]}) '
        f'{cents_to_dollars(p["balance"])}' for p in advances)
    return {"kind": "table", "refresh": True, "title": "Payments and Advances",
        "detail": "Unapplied after all postings · " + (detail or "None"),
        "table": table(("Date", "Name", "Type", "Account", "Amount", "Status"), rows,
            [identity if status == "Posted" else None for identity, _, _, _, _, status, _ in payments],
            "settlements.reverse"),
        "buttons": [{"title": title, "action": "settlements.new", "context": {"kind": kind}}
            for title, kind in (("Customer Receipt…", "invoice"), ("Vendor Payment…", "bill"))]
            + [{"title": "Refund Unapplied Funds…", "action": "settlements.refund"}]}


def action_reverse(session, values, context):
    key = int(context.get("payment", context.get("transaction")))
    if not values:
        payment, lots = session.service.documents.reversal_plan(key)
        total = cents_to_dollars(payment["total"])
        detail = f'{payment["bank_payee"] or payment["party"]} · {payment["payment_date"]} · {total}'
        return form("Reverse Entire Payment", "settlements.reverse", [
            field("date", "Reversal date", str(date.today()), kind="date"), field("memo", "Reason")],
            detail=f"{detail}\nUse for a returned payment. To fix an allocation, open the document’s Payment Options.",
            table=table(("Customer / Vendor", "Document", "Amount"), [
                (r["party"], r["document_number"] or "Unapplied", cents_to_dollars(r["available"]))
                for r in lots]), context={"payment": key}, button="Reverse Payment")
    if not values["memo"].strip():
        raise ValueError("Explain why the payment was returned.")
    session.service.documents.reverse_payment(key, date.fromisoformat(values["date"]), values["memo"])
    return _done(session, {})


def action_new(session, values, context):
    kind = context["kind"]
    if not values:
        accounts = session.service.active_ordinary_accounts(("Accounts Receivable" if kind == "invoice"
            else "Accounts Payable",))
        if not accounts:
            raise ValueError("Create the receivable or payable register first.")
        return form("Customer Receipt" if kind == "invoice" else "Vendor Payment", "settlements.new", [
            field("party", "Customer" if kind == "invoice" else "Vendor", kind="suggest",
                options=[p["name"] for p in session.service.documents.list_parties(kind)]),
            field("register", "Register", str(accounts[0]["id"]), kind="choice",
                options=[choice(a["id"], a["name"]) for a in accounts]),
            field("existing", "Use an existing bank entry", False, kind="toggle")],
            button="Continue", context={"kind": kind})
    if not values["party"].strip():
        raise ValueError("Enter a customer or vendor.")
    step = action_existing if values.get("existing") else action_settle
    return step(session, {}, {"kind": kind, "party": values["party"].strip(), "register": int(values["register"])})


def _owner(session, context):
    if context.get("document"):
        doc = session.service.documents.get(int(context["document"]), as_of=date.max)
        return doc.kind, doc.party, doc.ledger_account_id, doc
    return context["kind"], context["party"], int(context["register"]), None


def action_existing(session, values, context):
    kind, party, _, doc = _owner(session, context)
    if not values:
        rows = session.service.documents.bank_candidates(kind, doc.issue_date if doc else date.min)
        choices = [choice(key, f"{day} · {account} · {name} · {cents_to_dollars(amount)} (#{key})")
            for key, day, account, name, amount in rows]
        if not choices:
            raise ValueError("No eligible posted, unreconciled bank entry was found.")
        return form("Apply Existing Bank Entry", "settlements.existing", [
            field("transaction", "Bank entry", "", kind="choice", options=[choice("", "Select an entry"), *choices]),
            field("split", "Review allocations across documents", False, kind="toggle"), field("memo", "Private memo")],
            detail=f"Apply the selected bank entry to {party}.", context=context)
    if not values.get("transaction"):
        raise ValueError("Choose a bank entry.")
    with session.database.connection.atomic():
        tx = session.service.get_transaction(int(values["transaction"]))
        if (not doc or values.get("split") or abs(tx.amount) > doc.balance
                or party_key(tx.payee) != party_key(party)):
            return action_settle(session, {}, {**context, "existing": tx.id, "memo": values.get("memo", "")})
        session.service.documents.apply_existing(doc.id, tx.id, abs(tx.amount), values.get("memo", ""))
    return _done(session, context)


def action_settle(session, values, context):
    kind, party, register, doc = _owner(session, context)
    ledger = session.service.documents
    tx = session.service.get_transaction(int(context["existing"])) if context.get("existing") else None
    if not values:
        fields = []
        detail = [f"{party} · {session.service.get_account(register).name}"]
        if tx:
            detail.append(f"{tx.date} · {tx.payee} · {cents_to_dollars(abs(tx.amount))}")
            if party_key(tx.payee) != party_key(party):
                fields.append(field("confirm", f"Confirm bank payee {tx.payee} for {party}", False, kind="toggle"))
        else:
            fields.extend([_bank_field(session, kind), field("date", "Payment date", str(date.today()), kind="date"),
                field("amount", "Payment total", cents_to_decimal(doc.balance) if doc else "")])
        for row in ledger.party_balances(kind, party, as_of=date.max, register=register, open_only=True):
            label = f'{row["document_number"]} · open {cents_to_dollars(row["balance"])}'
            fields.append(field(f'apply_{row["id"]}', label))
        if doc:
            detail.append(f"Leave all allocations blank to pay {doc.document_number} up to its open balance.")
        fields.extend([field("excess", "Keep any remainder as unapplied funds", False, kind="toggle"),
            field("memo", "Private memo", context.get("memo", ""))])
        return form("Allocate Payment", "settlements.settle", fields, context=context, detail="\n".join(detail),
            button="Post Payment")
    amount = abs(tx.amount) if tx else dollars_to_cents(values["amount"])
    when = tx.date if tx else date.fromisoformat(values["date"])
    account = tx.account_id if tx else int(values["account"])
    allocations = {int(k[6:]): dollars_to_cents(v) for k, v in values.items() if k.startswith("apply_") and v.strip()}
    if not allocations and doc:
        allocations[doc.id] = min(amount, doc.balance)
    if sum(allocations.values()) < amount and not values.get("excess"):
        raise ValueError("Allocate the full payment or confirm keeping the remainder as unapplied funds.")
    ledger.settle(kind, party, register, when, amount, account, allocations, values.get("memo", ""),
        transaction_id=tx.id if tx else None, confirm_mismatch=values.get("confirm", False))
    return _done(session, context)


def action_refund(session, values, context):
    ledger = session.service.documents
    if not context.get("party"):
        funds = ledger.unapplied(date.max)
        if not funds:
            raise ValueError("No unapplied funds are available. Release a payment first for a paid document.")
        if not values:
            registers = session.service.account_names(row["ledger_account_id"] for row in funds)
            return form("Refund Unapplied Funds", "settlements.refund", [
                field("source", "Balance", "", kind="choice", options=[choice("", "Select funds"), *[
                    choice(f'{row["ledger_account_id"]}|{row["party"]}',
                        f'{row["party"]} · {registers[row["ledger_account_id"]]} · '
                        f'{cents_to_dollars(row["balance"])}') for row in funds]])], button="Continue")
        source = next((r for r in funds if f'{r["ledger_account_id"]}|{r["party"]}' == values["source"]), None)
        if not source:
            raise ValueError("Select available funds.")
        return action_refund(session, {}, dict(source))
    kind = context["kind"]
    if not values:
        return form("Refund Customer" if kind == "invoice" else "Receive Vendor Refund", "settlements.refund",
            [_bank_field(session, kind), field("date", "Date", str(date.today()), kind="date"),
             field("amount", "Refund", cents_to_decimal(int(context["balance"]))), field("memo", "Memo")],
            detail=context["party"], context=context)
    ledger.refund(kind, context["party"], int(context["ledger_account_id"]), date.fromisoformat(values["date"]),
        dollars_to_cents(values["amount"]), int(values["account"]), values.get("memo", ""))
    return _done(session, {})


def action_options(session, values, context):
    ledger = session.service.documents
    doc = ledger.get(int(context["document"]), as_of=date.max)
    if not values:
        options = [choice("unapply", "Release payment for a credit or refund"),
            choice("allocate", "Apply unapplied funds"), choice("reassign", "Move payment to another document")]
        if doc.kind == "invoice":
            options.append(choice("writeoff", "Write off bad debt"))
        return form("Payment Options", "settlements.options",
            [field("operation", "Action", options[0]["value"], kind="choice", options=options)],
            detail=f"{doc.party} · {doc.document_number}", context=context, button="Continue")
    return action_adjust(session, {}, {"operation": values["operation"], "document": doc.id})


def action_adjust(session, values, context):
    ledger = session.service.documents
    doc = ledger.get(int(context["document"]), as_of=date.max)
    op = context["operation"]
    if not values:
        fields = [field("date", "Date", str(date.today()), kind="date"), field("amount", "Amount")]
        if op == "writeoff":
            options = [name for _, name, role in session.service.business.category_roles() if role == "expense"]
            default = "Bad Debt Expense" if "Bad Debt Expense" in options else ""
            fields.append(field("category", "Bad debt expense category", default, kind="choice",
                options=[choice("", "Select an expense category"), *options]))
        if op == "reassign":
            choices = [choice(d.id, f"{d.party} · {d.document_number} · {cents_to_dollars(d.balance)}")
                for d in ledger.list(doc.kind, as_of=date.max, open_only=True)
                if d.id != doc.id and d.ledger_account_id == doc.ledger_account_id]
            fields.append(field("target", "Move to", "", kind="choice", options=[choice("", "Choose a document"), *choices]))
        fields.append(field("memo", "Reason"))
        title = {"unapply": "Release Payment", "allocate": "Apply Funds", "reassign": "Reassign Payment",
            "writeoff": "Write Off Bad Debt"}[op]
        return form(title, "settlements.adjust", fields, detail=f"{doc.party} · {doc.document_number}", context=context)
    when, amount = date.fromisoformat(values["date"]), dollars_to_cents(values["amount"])
    memo = values.get("memo", "")
    if op == "writeoff":
        ledger.write_off(doc.id, when, amount, values["category"], memo)
    elif op == "reassign":
        if not values.get("target"):
            raise ValueError("Select a destination document.")
        ledger.reassign(doc.id, int(values["target"]), when, amount, memo)
    elif op in {"unapply", "allocate"}:
        getattr(ledger, op)(doc.id, when, amount, memo)
    else:
        raise ValueError("Choose a payment action.")
    return _done(session, context)
