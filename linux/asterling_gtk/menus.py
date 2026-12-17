"""Presentation of desktop commands in the Linux menus."""

SECTIONS = {
    "File": [
        ["files.new", "files.open", "files.startup"], ["save_as"],
        ["imports.file", "imports.undo"], ["files.export"],
        ["files.copy", "files.repair", "files.restore"], ["files.undo"],
    ],
    "Accounts": [
        ["ledger.account", "ledger.transfer", "equity.register"],
        ["property.register", "property.account", "property.acquire"],
        ["ledger.archive", "ledger.delete_account"],
    ],
    "Transactions": [
        ["ledger.new_transaction", "manage.owner_expense", "assets.owner_contribution", "assets.record", "equity.assign"],
        ["documents.list", "documents.new", "billing.new", "billing.drafts", "settlements.list"], ["adjustments.post", "adjustments.reverse"],
        ["ledger.search", "ledger.edit_transaction", "ledger.bulk", "ledger.split", "ledger.delete_transactions"],
        ["ledger.reconcile", "ledger.undo_reconciliation"], ["ledger.flags"], ["assets.details", "ledger.attachment"],
        ["property.acquire", "property.bulk", "property.link_activity", "property.link_disposal", "property.related"],
    ],
    "Reports": [
        ["profit", "cash_profit", "month_end", "owner_equity"],
        ["profit_trend", "financial_position", "business_cash", "marketplace_settlement", "tax_review", "journal"],
        ["trial_balance", "general_ledger", "handoff.asset_rollforward",
            "handoff.marketplace_comparison", "handoff.accountant_package"],
        ["register", "rollforward", "tax"], ["balance"], ["cash", "trend", "budget"], ["breakdown"], ["custom"],
    ],
    "Manage": [
        ["manage.business", "manage.roles", "manage.marketplace", "parties.list", "billing.taxes"],
        ["manage.classifications", "manage.new_classification", "manage.payees", "manage.forget_payee",
            "manage.monthly_budget"],
        ["controls.periods", "controls.history"],
        ["manage.rule"], ["manage.duplicates", "manage.verify_transfers"],
        ["manage.local_data", "manage.log_retention"],
    ],
    "Help": [["manage.about"], ["manage.manual"]],
}


def split_title(detail):
    if detail.get("split_allocation"):
        return "Edit Original Split…"

    return "Edit Split…" if detail.get("split") else "Split Transaction…"


def display_title(command, details=()):
    if command["action"] == "ledger.split" and len(details) == 1:
        return split_title(details[0])

    if command["action"] == "ledger.new_transaction":
        return "Focus Transaction Entry Row"

    if command["action"] == "equity.register":
        return "Equity Accounts"

    if command["action"] == "manage.about":
        return "About ASterling Finance"

    return command["title"]


def title_key(title):
    return title.rstrip("…").casefold()


def command_groups(name, commands, details=(), *, business=True):
    sections = SECTIONS[name]
    groups = [[] for _ in range(len(sections) + 1)]
    for command in commands:
        if command.get("requires_business") and not business:
            continue

        key = command["action"]
        context = command.get("context", {})
        if name == "Reports":
            key = context.get("mode", key)
        elif key == "files.copy" and context.get("switch"):
            key = "save_as"

        index = next((index for index, keys in enumerate(sections) if key in keys), len(sections))
        groups[index].append(command)

    return [sorted(group, key=lambda item: title_key(display_title(item, details))) for group in groups if group]


def property_transaction_available(action, context, details):
    if action == "property.acquire" and not context.get("link"):
        return True
    if len(details) != 1:
        return False
    if action == "property.related":
        return True
    detail = details[0]
    return detail["state"] == "posted" and (action != "property.bulk"
        or detail.get("split") or detail.get("split_allocation", False))


def transaction_context_groups(identity, detail, count):
    def command(title, action, **context):
        return {"title": title, "action": action, "context": context}

    cleared = detail["clearance"] == "cleared"
    state = detail["state"]
    pending = state == "pending"
    editing = []
    if not detail.get("split_allocation"):
        editing.append(command("Edit Transaction", "ledger.edit_transaction", transaction=identity))

    if detail.get("asset_transaction"):
        editing.append(command("Asset Transaction Details…", "assets.details", transaction=identity))
    else:
        editing.append(command(split_title(detail), "ledger.split", transaction=identity))

    if count == 1:
        if state == "posted":
            editing.extend([
                command("Record as Asset…", "property.acquire", transaction=identity, link=True),
                command("Link Activity to Existing Asset…", "property.link_activity", transaction=identity),
                command("Link Disposal Proceeds…", "property.link_disposal", transaction=identity),
            ])
            if detail.get("split") or detail.get("split_allocation"):
                editing.append(command("Link Multiple Assets…", "property.bulk", transaction=identity))
        editing.append(command("Related Assets…", "property.related", transaction=identity))

    if count > 1:
        editing.append(command("Edit Selected Transactions…", "ledger.bulk"))

    flags = [
        command("Mark Not Cleared" if cleared else "Mark Cleared", "ledger.flags",
            flags={"clearance": "" if cleared else "cleared"}),
        command("Mark Not Reviewed" if detail["reviewed"] else "Mark Reviewed", "ledger.flags",
            flags={"reviewed": not detail["reviewed"]}),
        command("Mark Posted" if pending else "Mark Pending", "ledger.flags",
            flags={"state": "posted" if pending else "pending"}),
        command("Remove Tax Flag" if detail["tax"] else "Mark Tax-related", "ledger.flags",
            flags={"tax_related": not detail["tax"]}),
    ]
    if state == "voided":
        flags.append(command("Mark Posted", "ledger.flags", flags={"state": "posted"}))

    attachments = [command("Add Attachment…", "ledger.attachment", transaction=identity, mode="add"),
        command("Save Attachment As…", "ledger.attachment", transaction=identity, mode="save")]
    destructive = [command("Delete Attachment…", "ledger.attachment", transaction=identity, mode="delete"),
        command("Delete Selected Transactions…", "ledger.delete_transactions")]
    if state != "voided":
        destructive.append(command("Void…", "ledger.flags", flags={"state": "voided"}))

    return [sorted(group, key=lambda item: title_key(item["title"]))
        for group in (editing, flags, attachments, destructive)]
