from datetime import date

from ..journal import OWNER_CAPITAL_ID, capital_account
from ..models import CASH_ACCOUNT_TYPES, cents_to_decimal, cents_to_dollars, dollars_to_cents
from .ledger import action_reveal, transaction
from .views import choice, day, field, form, table


def equity_field(ledger, selected=OWNER_CAPITAL_ID, *, key="equity", label="Equity account"):
    return field(key, label, str(selected), kind="choice",
        options=[choice(row["id"], row["name"]) for row in ledger.equity_accounts()])


def action_register(session, values, context):
    ledger = session.service.business
    selected = context.get("equity")
    if selected is None and not values:
        ledger.require_configured()
        return form("Equity Accounts", "equity.register", [equity_field(ledger)], button="Open Register")

    account_id = int(selected if selected is not None else values["equity"])
    balance = 0
    rows, ids = [], []
    with ledger.journal.read_entries(date.min, date.max, equity_account_id=account_id) as entries:
        account = ledger.equity_account(account_id)
        target = capital_account(account_id, account["name"])
        for entry in entries:
            for posting in entry.postings:
                if posting.account != target:
                    continue

                change = -posting.amount
                balance += change
                rows.append((entry.date.isoformat(), entry.description, cents_to_dollars(change),
                    cents_to_dollars(balance), entry.memo))
                ids.append(-entry.equity_transfer_id if entry.equity_transfer_id is not None else entry.transaction_id)

    buttons = [
        {"title": "Equity Accounts…", "action": "equity.register"},
        {"title": "New Equity Account…", "action": "equity.account"},
        {"title": "Record Cash Contribution or Draw…", "action": "equity.cash", "context": {"equity": account_id}},
        {"title": "Reclassify Equity…", "action": "equity.transfer", "context": {"equity": account_id}},
    ]
    if account_id != OWNER_CAPITAL_ID:
        buttons.insert(2, {"title": "Rename…", "action": "equity.account", "context": {"equity": account_id}})

    return {"kind": "table", "title": account["name"], "detail": f"Posted balance {cents_to_dollars(balance)}",
        "buttons": buttons,
        "table": table(("Date", "Description", "Change", "Balance", "Memo"), rows, ids, "equity.entry")}


def action_account(session, values, context):
    ledger = session.service.business
    ledger.require_configured()
    account_id = context.get("equity")
    if not values:
        version = session.version() if account_id is not None else None
        name = ledger.equity_account(account_id)["name"] if account_id is not None else ""
        return form("New Equity Account" if account_id is None else "Rename Equity Account", "equity.account",
            [field("name", "Name", name)], context={**context, "edit_version": version})

    with session.edit(expected_version=context.get("edit_version")):
        selected = ledger.save_equity_account(values["name"], account_id)

    with ledger.connection.read_snapshot():
        register = action_register(session, {}, {"equity": selected})
        if account_id is not None:
            response = session.dashboard(context)
            response["followup"] = register
            return response

        return register


def action_cash(session, values, context):
    ledger = session.service.business
    ledger.require_configured()
    if not values:
        options = [choice(item.id, item.name) for item in session.service.list_accounts()
            if item.account_type in CASH_ACCOUNT_TYPES and not item.business_role]
        if not options:
            raise ValueError("Add an active cash or bank account first.")

        return form("Record Cash Contribution or Draw", "equity.cash", [
            equity_field(ledger, context.get("equity", OWNER_CAPITAL_ID)),
            field("account", "Cash or bank account", options[0]["value"], kind="choice", options=options),
            field("direction", "Activity", "contribution", kind="choice",
                options=[choice("contribution", "Contribution"), choice("draw", "Draw")]),
            field("date", "Date", str(date.today()), kind="date"), field("amount", "Amount"), field("memo", "Memo"),
        ])

    equity_id = int(values["equity"])
    account_id = int(values["account"])
    amount = dollars_to_cents(values["amount"])
    direction = values["direction"]
    if amount <= 0 or direction not in {"contribution", "draw"}:
        raise ValueError("Choose a contribution or draw and enter a positive amount.")

    with session.edit():
        ledger.record_cash_equity(account_id, equity_id, day(values["date"]),
            amount if direction == "contribution" else -amount, values["memo"])

    with ledger.connection.read_snapshot():
        response = session.dashboard({"account": account_id})
        response["followup"] = action_register(session, {}, {"equity": equity_id})

    return response


def action_transfer(session, values, context):
    ledger = session.service.business
    ledger.require_configured()
    entry_id = -int(context["transaction"]) if context.get("transaction") is not None else None
    if not values:
        version = session.version() if entry_id is not None else None
        accounts = ledger.equity_accounts()
        if len(accounts) < 2:
            raise ValueError("Create another equity account first.")

        item = ledger.equity_transfer(entry_id) if entry_id is not None else None
        source = item["source_id"] if item else context.get("equity", OWNER_CAPITAL_ID)
        destination = item["destination_id"] if item else next(row["id"] for row in accounts if row["id"] != source)
        return form("Edit Equity Reclassification" if item else "Reclassify Equity", "equity.transfer", [
            equity_field(ledger, source, key="source", label="From equity account"),
            equity_field(ledger, destination, key="destination", label="To equity account"),
            field("date", "Date", item["transaction_date"] if item else str(date.today()), kind="date"),
            field("amount", "Amount", cents_to_decimal(item["amount"]) if item else ""),
            field("memo", "Memo", item["memo"] if item else ""),
        ], context={**context, "edit_version": version})

    source = int(values["source"])
    with session.edit(expected_version=context.get("edit_version")):
        ledger.transfer_equity(source, int(values["destination"]), day(values["date"]),
            dollars_to_cents(values["amount"]), values["memo"], entry_id=entry_id)

    return action_register(session, {}, {"equity": source})


def action_entry(session, values, context):
    identity = int(context["transaction"])
    if identity > 0:
        return action_reveal(session, values, context)

    ledger = session.service.business
    with ledger.connection.read_snapshot():
        item = ledger.equity_transfer(-identity)
        source = ledger.equity_account(item["source_id"])["name"]
        destination = ledger.equity_account(item["destination_id"])["name"]
    return {"kind": "table", "title": "Equity Reclassification",
        "detail": f"{item['transaction_date']} · {item['memo']}" if item["memo"] else item["transaction_date"],
        "buttons": [
            {"title": "Edit…", "action": "equity.transfer", "context": {"transaction": identity}},
            {"title": "Delete…", "action": "equity.delete", "context": {"transaction": identity}},
        ],
        "table": table(("Account", "Debit", "Credit"),
            ((source, cents_to_dollars(item["amount"]), ""), (destination, "", cents_to_dollars(item["amount"]))))}


def action_delete(session, values, context):
    ledger = session.service.business
    identity = int(context["transaction"])
    if not values:
        version = session.version()
        item = ledger.equity_transfer(-identity)
        return form("Delete Equity Reclassification", "equity.delete", detail=f"Delete the reclassification dated "
            f"{item['transaction_date']} for {cents_to_dollars(item['amount'])}?",
            context={"transaction": identity, "edit_version": version}, button="Delete")

    with session.edit(expected_version=context.get("edit_version")):
        item = ledger.equity_transfer(-identity)
        ledger.delete_equity_transfer(item["id"])

    return action_register(session, {}, {"equity": item["source_id"]})


def action_assign(session, values, context):
    ledger = session.service.business
    ledger.require_configured()
    if not values:
        version = session.version()
        with ledger.connection.read_snapshot():
            item = transaction(session, context)
            selected = ledger.transaction_equity_account(item.id, item.date)
            return form("Assign Equity Account", "equity.assign", [equity_field(ledger, selected)],
                detail="Set the equity account for this transaction. Accounts selected on individual split lines "
                "take precedence.",
                context={"transaction": item.id, "edit_version": version})

    with session.edit(expected_version=context.get("edit_version")):
        item = transaction(session, context)
        ledger.transaction_equity_account(item.id, item.date)
        ledger.assign_equity_account(item.id, int(values["equity"]))

    return action_register(session, {}, {"equity": int(values["equity"])})
