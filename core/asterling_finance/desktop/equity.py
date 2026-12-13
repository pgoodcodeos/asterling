import csv
from collections import deque
from datetime import date

from ..journal import OWNER_CAPITAL_ID, capital_account
from ..models import CASH_ACCOUNT_TYPES, cents_to_decimal, cents_to_dollars, dollars_to_cents
from ..transaction_import import csv_text
from .ledger import action_reveal, transaction
from .views import choice, date_fields, dates, day, destination_path, field, form, notice, private_output, table

REGISTER_HEADERS = ("Date", "Description", "Change", "Balance", "Memo")


def equity_accounts_payload(ledger):
    return [{"id": account_id, "name": name, "balance": cents_to_dollars(balance)}
        for account_id, name, balance in ledger.equity_account_balances()]


def _account_options(accounts):
    return [choice(account["id"], account["name"]) for account in accounts]


def equity_field(ledger, selected=None):
    return field("equity", "Equity account", str(OWNER_CAPITAL_ID if selected is None else selected), kind="choice",
        options=_account_options(ledger.equity_accounts()))


def action_register(session, values, context):
    ledger = session.service.business
    selected = context.get("equity")
    if selected is None and not values:
        ledger.require_configured()
        return form("Equity Accounts", "equity.register", [equity_field(ledger)], button="Open Register")

    return _equity_register(session, selected if selected is not None else values["equity"],
        before=context.get("equity_before"))


def _register_rows(entries, account):
    balance = 0
    for entry in entries:
        change = -sum(posting.amount for posting in entry.postings if posting.account == account)
        balance += change
        transfer = entry.equity_transfer_id
        identity = -transfer if transfer is not None else entry.transaction_id
        key = (entry.date, transfer is not None, abs(identity))
        yield key, identity, entry.description, change, balance, entry.memo


def _display_row(row):
    key, _, description, change, balance, memo = row
    return (key[0].isoformat(), description, cents_to_dollars(change), cents_to_dollars(balance), memo)


def _equity_register(session, account_id, *, accounts=None, before=None):
    ledger = session.service.business
    account_id = int(account_id)
    include_accounts = accounts is None
    page_size = session.ledger_page_size
    cursor = (day(before[0]), bool(before[1]), int(before[2])) if before else None
    rows = deque(maxlen=page_size + 1 if page_size else None)
    through = cursor[0] if cursor else date.max
    with ledger.journal.read_entries(date.min, through, equity_account_id=account_id) as entries:
        ledger.require_configured()
        if accounts is None:
            accounts = equity_accounts_payload(ledger)

        account = next((item for item in accounts if item["id"] == account_id), None)
        if account is None:
            raise ValueError("Choose an existing equity account.")

        has_cash_account = bool(session.service.active_ordinary_accounts(CASH_ACCOUNT_TYPES))
        target = capital_account(account_id, account["name"])
        for row in _register_rows(entries, target):
            if cursor and row[0] >= cursor:
                break

            rows.append(row)

    older = None
    if page_size and len(rows) > page_size:
        rows.popleft()
        when, transfer, identity = rows[0][0]
        older = [when.isoformat(), transfer, identity]

    register_context = {"equity": account_id}
    buttons = [
        {"title": "Equity Accounts…", "action": "equity.register"},
        {"title": "New Equity Account…", "action": "equity.account"},
        {"title": "Record Cash Contribution or Draw…", "action": "equity.cash", "context": register_context,
            "enabled": has_cash_account},
        {"title": "Reclassify Equity…", "action": "equity.transfer", "context": register_context,
            "enabled": len(accounts) > 1},
        {"title": "Export Equity Register to CSV…", "action": "equity.export", "context": register_context},
    ]
    if account_id != OWNER_CAPITAL_ID:
        buttons.insert(2, {"title": "Rename…", "action": "equity.account", "context": register_context})

    if before:
        buttons.append({"title": "Newest Entries", "action": "equity.register", "context": register_context})

    if older:
        buttons.append({"title": "Older Entries", "action": "equity.register",
            "context": {**register_context, "equity_before": older}})

    posted_balance = account["balance"]
    response = {"kind": "table", "title": account["name"], "detail": f"Posted balance {posted_balance}",
        "equity_register_id": account_id, "posted_balance": posted_balance, "buttons": buttons,
        "table": table(REGISTER_HEADERS, map(_display_row, rows), (row[1] for row in rows), "equity.entry")}
    if include_accounts:
        response["equity_accounts"] = accounts

    return response


def _dashboard_with_register(session, context, equity_id):
    ledger = session.service.business
    with ledger.connection.read_snapshot():
        response = session.dashboard(context)
        response["followup"] = _equity_register(session, equity_id, accounts=response["equity_accounts"])

    return response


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

    if account_id is None:
        return _equity_register(session, selected)

    return _dashboard_with_register(session, context, selected)


def action_cash(session, values, context):
    ledger = session.service.business
    ledger.require_configured()
    if not values:
        options = _account_options(session.service.active_ordinary_accounts(CASH_ACCOUNT_TYPES))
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

    return _dashboard_with_register(session, {"account": account_id}, equity_id)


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
        options = _account_options(accounts)
        return form("Edit Equity Reclassification" if item else "Reclassify Equity", "equity.transfer", [
            field("source", "From equity account", str(source), kind="choice", options=options),
            field("destination", "To equity account", str(destination), kind="choice", options=options),
            field("date", "Date", item["transaction_date"] if item else str(date.today()), kind="date"),
            field("amount", "Amount", cents_to_decimal(item["amount"]) if item else ""),
            field("memo", "Memo", item["memo"] if item else ""),
        ], context={**context, "edit_version": version})

    source = int(values["source"])
    destination = int(values["destination"])
    register = int(context.get("equity", source))
    with session.edit(expected_version=context.get("edit_version")):
        if register not in (source, destination):
            ledger.equity_account(register)

        ledger.transfer_equity(source, destination, day(values["date"]),
            dollars_to_cents(values["amount"]), values["memo"], entry_id=entry_id)

    return _equity_register(session, register)


def action_entry(session, values, context):
    identity = int(context["transaction"])
    if identity > 0:
        return action_reveal(session, values, context)

    ledger = session.service.business
    with ledger.connection.read_snapshot():
        item = ledger.equity_transfer(-identity)
        source = ledger.equity_account(item["source_id"])["name"]
        destination = ledger.equity_account(item["destination_id"])["name"]
    target = {"transaction": identity}
    if "equity" in context:
        target["equity"] = context["equity"]

    return {"kind": "table", "title": "Equity Reclassification",
        "detail": f"{item['transaction_date']} · {item['memo']}" if item["memo"] else item["transaction_date"],
        "buttons": [
            {"title": "Edit…", "action": "equity.transfer", "context": target},
            {"title": "Delete…", "action": "equity.delete", "context": target},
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
            context={**context, "edit_version": version}, button="Delete")

    with session.edit(expected_version=context.get("edit_version")):
        item = ledger.equity_transfer(-identity)
        register = int(context.get("equity", item["source_id"]))
        if register not in (item["source_id"], item["destination_id"]):
            ledger.equity_account(register)

        ledger.delete_equity_transfer(item["id"])

    return _equity_register(session, register)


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

    equity_id = int(values["equity"])
    with session.edit(expected_version=context.get("edit_version")):
        item = transaction(session, context)
        ledger.transaction_equity_account(item.id, item.date)
        ledger.assign_equity_account(item.id, equity_id)

    return _equity_register(session, equity_id)


def action_export(session, values, context):
    ledger = session.service.business
    equity_id = int(context["equity"])
    if not values:
        account = ledger.equity_account(equity_id)
        return form("Export Equity Register to CSV", "equity.export",
            [*date_fields(), field("path", "Destination", "Equity Register.csv", kind="save")],
            detail=f"Export posted activity for {account['name']}.", context={"equity": equity_id}, button="Export")

    start, end = dates(values)
    destination = destination_path(values["path"], session.database.path)
    count = 0
    with (
        ledger.journal.read_entries(date.min, end, equity_account_id=equity_id) as entries,
        private_output(destination) as output,
    ):
        account = capital_account(equity_id, ledger.equity_account(equity_id)["name"])
        with output.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(REGISTER_HEADERS)
            for (when, _, _), _, description, change, balance, memo in _register_rows(entries, account):
                if when >= start:
                    writer.writerow((when.isoformat(), csv_text(description), cents_to_decimal(change),
                        cents_to_decimal(balance), csv_text(memo)))
                    count += 1

    return notice("Export Complete", f"Exported {count} entries to {destination}.")
