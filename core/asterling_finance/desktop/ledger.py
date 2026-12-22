from datetime import date

from ..models import (ACCOUNT_TYPES, ASSET_ACCOUNT_TYPES, BUSINESS_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES,
    INTANGIBLE_ASSET, LIABILITY_ACCOUNT_TYPES, TANGIBLE_ASSET, TransactionSplit, cents_to_dollars, dollars_to_cents,
    draft_to_transaction)
from .views import (LEDGER_HEADERS, STATUSES, choice, day, destination_path, field, form, labels, ledger_row, notice,
    optional_amount, private_output, table)

OPENING_BALANCE_HINTS = {
    "Credit Card": "Enter a negative balance for an amount owed or a positive balance for a credit.",
    "Loan": "Enter the amount owed as a positive number.",
}
ASSET_ACCOUNT_TYPE_HINTS = {
    TANGIBLE_ASSET: "Use for property such as equipment. Individual items can appear in the Asset Register.",
    INTANGIBLE_ASSET: "Use for rights such as domain names. Manage their entries in this account’s ledger.",
}


def account_id(context):
    if context.get("account") is None:
        raise ValueError("Select an account first.")

    return int(context["account"])


def transaction_ids(context):
    selected = context.get("selected", [])
    if not selected:
        raise ValueError("Select a transaction first.")

    return selected


def transaction(session, context):
    selected = int(context["transaction"]) if "transaction" in context else transaction_ids(context)[0]
    return session.service.get_transaction(selected)


def account_options(session, *, archived=False, exclude=None):
    return [
        choice(item.id, item.name)
        for item in session.service.list_accounts(archived)
        if item.id != exclude and (not archived or item.is_archived)
    ]


def action_account(session, values, context):
    editing = context.get("editing", False)
    asset_only = not editing and context.get("asset_account_only", False)
    item = session.service.get_account(account_id(context)) if editing else None
    if not values:
        title, submit = ("Edit Account", "Save Changes") if editing else ("New Account", "Create Account")
        type_properties = {}
        offers_equity = False
        if asset_only:
            title, submit = "New Asset Account", "Create Asset Account"
            regular = ASSET_ACCOUNT_TYPES
            type_properties["hint"] = {"field": "type", "messages": ASSET_ACCOUNT_TYPE_HINTS}
            balance_hint = "Use zero if you’ll record acquisitions as separate transactions."
        elif item and item.business_role:
            regular = tuple(dict.fromkeys((item.account_type, "Other")))
        else:
            business = bool(session.service.business.name())
            regular = (*ACCOUNT_TYPES, *BUSINESS_ACCOUNT_TYPES) if business else ACCOUNT_TYPES
            offers_equity = not editing and business

        if not asset_only:
            balance_hints = {kind: OPENING_BALANCE_HINTS.get(kind, "Enter the amount owed as a negative balance.")
                for kind in regular if kind.casefold() in LIABILITY_ACCOUNT_TYPES}
            balance_hint = {"field": "type", "messages": balance_hints}

        types = (*regular, "Equity") if offers_equity else regular
        ledger_fields = {"visible_when": "type", "visible_values": regular} if offers_equity else {}
        default_type = TANGIBLE_ASSET if asset_only else "Checking"
        fields = [
            field("name", "Account name", item.name if item else ""),
            field("type", "Account type", item.account_type if item else default_type, kind="choice", options=types,
                **type_properties),
            field("balance", "Opening balance", cents_to_dollars(item.opening_balance) if item else "0",
                hint=balance_hint, **ledger_fields),
            field("opening_date", "Opening date", str(item.opening_date) if item and item.opening_date else "",
                placeholder="YYYY-MM-DD (optional)", **ledger_fields),
        ]
        if not asset_only:
            fields.append(field("last_four", "Account number ending", (item.account_last_four or "") if item else "",
                placeholder="Last 4 digits (optional)", **ledger_fields))

        if not item:
            fields.append(
                field("setup", "After creating", "", kind="choice",
                    options=[choice("", "Open ledger"), choice("file", "Import opening history")], **ledger_fields)
            )

        target = {"editing": editing, "account": context.get("account")}
        if asset_only:
            target["asset_account_only"] = True

        return form(title, "ledger.account", fields, button=submit, context=target)

    if asset_only and values["type"] not in ASSET_ACCOUNT_TYPES:
        raise ValueError("Choose a tangible or intangible asset account type.")

    if not editing and values["type"] == "Equity":
        from . import equity

        return equity.action_account(session, {"name": values["name"]}, {})

    arguments = (values["name"], values["type"], dollars_to_cents(values["balance"]))
    last_four = values.get("last_four")
    date_text = values.get("opening_date")
    opening_date = day(date_text) if date_text else None

    with session.edit():
        if editing:
            session.service.update_account(item.id, *arguments, account_last_four=last_four,
                opening_date=opening_date if "opening_date" in values else False)
            selected = item.id
        else:
            selected = session.service.add_account(*arguments, account_last_four=last_four, opening_date=opening_date)

    context = {"account": selected}
    if item and item.is_archived:
        context["show_archived"] = selected

    if values.get("setup") == "file":
        from . import imports

        context["initialize"] = True
        return {**imports.action_file(session, {}, context), "refresh": True, "account": selected}

    return session.dashboard(context)


def action_archive(session, values, context):
    restore = context.get("restore", False)
    if not values:
        if restore:
            options = account_options(session, archived=True)
            if not options:
                raise ValueError("There are no archived accounts.")

            selected = str(context.get("account", ""))
            if not any(option["value"] == selected for option in options):
                selected = options[0]["value"]

            fields = [field("account", "Account", selected, kind="choice", options=options)]
            return form("Restore Archived Account", "ledger.archive", fields, context={"restore": True},
                button="Restore")

        account = session.service.get_account(account_id(context))
        return form("Archive Account", "ledger.archive", detail=f"Archive {account.name} and keep its ledger history?",
            context={"account": account.id}, button="Archive")

    selected = int(values["account"]) if restore else account_id(context)
    with session.edit():
        session.service.set_account_archived(selected, not restore)

    return session.dashboard({"account": selected if restore else None})


def action_delete_account(session, values, context):
    item = session.service.get_account(account_id(context))
    if not values:
        return form("Delete Account", "ledger.delete_account",
            detail=f"Permanently delete {item.name} and its ledger entries?", context={"account": item.id},
            button="Delete")

    with session.edit():
        session.service.delete_account(item.id)


def action_new_transaction(session, values, context):
    return transaction_editor(session, values, context, None)


def action_edit_transaction(session, values, context):
    # Capture the version before reading the row so a concurrent edit cannot become the baseline for stale fields.
    expected_version = context.get("edit_version")
    version = session.version() if context.get("inline") or expected_version is not None else None
    if expected_version is not None and expected_version != version:
        raise ValueError("Another window changed this database. Cancel the edit and reopen the transaction.")

    item = transaction(session, context)
    posting_kind = session.service.protected_posting_kinds([item.id]).get(item.id)
    if posting_kind == "document":
        return notice("Document Activity", "Review this posting in Invoices, Bills, or Payments and Advances.")
    if posting_kind == "adjustment":
        return notice("Journal Adjustment", "Use Reverse Journal Adjustment to correct this posting.")

    parent_id = session.service.split_parent_transaction_id(item.id)
    if parent_id is not None:
        if not values and session.service.asset_transaction_ids([item.id]):
            from .assets import action_details

            return action_details(session, {}, {"transaction": item.id})

        if values:
            raise ValueError("Edit the original split transaction to change this account allocation.")

        return action_split(session, {}, {"transaction": parent_id})

    if item.transfer_group:
        return notice("Transfer", "To change a transfer, delete it and create it again.")

    if not values and context.get("inline"):
        if item.clearance == "reconciled" and not context.get("reconciled_confirmed"):
            return form(
                "Edit Reconciled Transaction",
                "ledger.begin_edit",
                detail=(
                    "This transaction is part of a completed reconciliation. You can edit its details. "
                    "To change its date or amount, undo the reconciliation first."
                ),
                context={**context, "transaction": item.id},
                button="Continue",
            )

        return {
            "kind": "inline_edit",
            "id": item.id,
            "date": str(item.date),
            "edit_version": version,
            "fields": {"payee": item.payee, "category": item.category, "labels": ", ".join(item.labels),
                "debit": cents_to_dollars(-item.amount) if item.amount < 0 else "",
                "credit": cents_to_dollars(item.amount) if item.amount >= 0 else "", "memo": item.memo},
        }

    return transaction_editor(session, values, context, item)


def action_begin_edit(session, values, context):
    return action_edit_transaction(session, {}, {**context, "reconciled_confirmed": True})


def action_draft_classification(session, values, context):
    payee = values.get("payee", "").strip()
    if not payee:
        return {"kind": "draft_classification", "category": "", "labels": "", "has_direction": False}

    debit = values.get("debit", "").strip()
    credit = values.get("credit", "").strip()
    amount = None
    if bool(debit) != bool(credit):
        try:
            amount = abs(dollars_to_cents(debit or credit)) * (-1 if debit else 1)
        except ValueError:
            pass

    with session.database.connection.read_snapshot():
        category, remembered = session.service.recent_payee_classification(payee, amount) or ("", ())

    return {"kind": "draft_classification", "category": category, "labels": ", ".join(remembered),
        "has_direction": bool(amount)}


def action_transfer_draft(session, values, context):
    draft = {**context["draft"], "transfer": values.get("transfer", "")}
    if not draft["transfer"]:
        raise ValueError("Choose the other account for this transfer.")

    item = transaction(session, context) if "transaction" in context else None
    return transaction_editor(session, draft, context, item)


def transaction_editor(session, values, context, item):
    service = session.service
    account = item.account_id if item else account_id(context)
    title = "Edit Transaction" if item else "New Transaction"
    action = "ledger.edit_transaction" if item else "ledger.new_transaction"
    identity = {"transaction": item.id, "account": account} if item else {"account": account}
    recorded_asset = bool(item and service.asset_transaction_ids([item.id]))
    if not values:
        ledger_account = service.get_account(account)
        if item is None and ledger_account.is_archived:
            raise ValueError("Restore this account before adding transactions.")

        draft = context.get("draft", {})
        fields = [
            field("date", "Date", str(item.date if item else draft.get("date", date.today())), kind="date"),
            field("payee", "Payee", item.payee if item else draft.get("payee", ""), kind="suggest",
                options=service.list_payees()),
            field("category", "Category", item.category if item else draft.get("category", ""), kind="suggest",
                options=service.list_categories()),
            field("debit", "Increase owed" if ledger_account.is_liability else "Money out",
                cents_to_dollars(-item.amount) if item and item.amount < 0 else draft.get("debit", "")),
            field("credit", "Payment" if ledger_account.is_liability else "Money in",
                cents_to_dollars(item.amount) if item and item.amount >= 0 else draft.get("credit", "")),
            field("labels", "Labels (comma separated)", ", ".join(item.labels) if item else draft.get("labels", "")),
            field("memo", "Memo", item.memo if item else draft.get("memo", "")),
        ]
        if not recorded_asset and (not item or not item.transfer_group):
            fields.append(
                field("transfer", "Transfer account", "", kind="choice",
                    options=[choice("", "None"), *account_options(session, exclude=account)])
            )
            fields.append(field("apply", "Apply category and labels to similar transactions", False, kind="toggle"))

        return form(title, action, fields, detail=ledger_account.name, context=identity)

    inline = context.get("inline") or context.get("quick")
    if (
        not item
        and inline
        and not any(
            str(values.get(key, "")).strip() for key in ("payee", "category", "debit", "credit", "labels", "memo")
        )
    ):
        return session.dashboard(context)

    category = values.get("category", "").strip()
    other = values.get("transfer")
    transfer_draft = inline and category.casefold() == "transfer"
    if other or transfer_draft:
        values["category"] = "Transfer"
        if not values.get("payee", "").strip():
            values["payee"] = "Transfer"
    else:
        suggest_labels = (
            not item and not values.get("labels", "").strip() and not values.get("classification_previewed")
        )
        if not category or suggest_labels:
            fill_draft_classification(service, values, category, suggest_labels)

    allow_zero = bool(item and (item.split_categories or (recorded_asset and item.amount == 0)))
    when, payee, amount, category, memo = draft_to_transaction(values, allow_zero=allow_zero)
    assigned_labels = labels(values.get("labels", ""))
    if not other and category.casefold() == "loan principal" and service.business.name():
        from_loan = service.get_account(account).account_type == "Loan"
        types = CASH_ACCOUNT_TYPES if from_loan else ("Loan",)
        targets = service.active_ordinary_accounts(types)
        if not targets:
            if from_loan:
                raise ValueError("Create a cash or bank account to link this loan payment.")
            raise ValueError("Create a Loan account and transfer principal to it. Record interest as an expense.")
        return form("Link Loan Principal", "ledger.transfer_draft",
            [field("transfer", "Cash or bank account" if from_loan else "Loan account", "", kind="choice",
                options=[choice("", "Choose an account"), *(choice(a["id"], a["name"]) for a in targets)])],
            detail="Transfer principal only. For a combined payment, use a split with a separate interest expense.",
            context={**context, **identity, "draft": values}, button="Record Transfer")
    if category.casefold() == "transfer" and not other and not (item and item.transfer_group):
        if transfer_draft:
            accounts = account_options(session, exclude=account)
            if not accounts:
                raise ValueError("Create another account before recording a transfer.")

            return form("Set Up Transfer", "ledger.transfer_draft",
                [field("transfer", "Transfer account", "", kind="choice", options=[choice("", "Choose…"), *accounts])],
                detail=cents_to_dollars(abs(amount)), context={**context, **identity, "draft": values},
                button="Record Transfer")

        raise ValueError("Choose the other account for this transfer.")

    match = service.probable_payee_match(payee) if not other and not (item and item.transfer_group) else None
    decision = values.get("payee_decision")
    if match and not decision:
        return form(
            "Review Payee Match",
            "ledger.payee_match",
            [
                field("decision", "Treat these as the same payee?", "", kind="choice",
                    options=[choice("", "Choose…"), choice("yes", "Use existing payee"), choice("no", "Keep separate")])
            ],
            detail=f"{match.incoming_payee} → {match.candidate_payee}",
            context={**context, **identity, "draft": values, "next_action": action},
            button="Continue",
        )

    if (
        item
        and (when, payee, amount, category, memo, assigned_labels)
        == (item.date, item.payee, item.amount, item.category, item.memo, item.labels)
        and not other
        and not values.get("apply")
    ):
        response = session.dashboard({**context, "account": account})
        response["transaction_edited"] = item.id
        return response

    saved_id = item.id if item else None
    with session.edit(expected_version=context.get("edit_version")):
        if item is None and service.get_account(account).is_archived:
            raise ValueError("Restore this account before adding transactions.")

        if match and decision in {"yes", "no"}:
            service.remember_payee_match(match.incoming_payee, match.candidate_payee, matches=decision == "yes")
            if decision == "yes":
                payee = match.candidate_payee

        if other:
            if item:
                service.convert_transaction_to_transfer(item.id, int(other), when, amount, memo, labels=assigned_labels)
            else:
                group = service.create_transfer_from_entry(account, int(other), when, amount, memo, labels=assigned_labels)
                saved_id = service.transfer_entry_id(group, account)
        elif item:
            service.update_transaction(item.id, when, payee, amount, category, memo, labels=assigned_labels)
        else:
            saved_id = service.add_transaction(account, when, payee, amount, category, memo, labels=assigned_labels)

        if values.get("apply") and not recorded_asset and not other and not (item and item.transfer_group) and amount:
            service.apply_category_to_payee_direction(payee, amount, category)
            service.apply_labels_to_payee_direction(payee, amount, assigned_labels)

    response = session.dashboard({**context, "account": account})
    response["transaction_saved"] = item is None
    response["saved_transaction_id"] = saved_id
    if item:
        response["transaction_edited"] = item.id

    if inline and not recorded_asset and not other and saved_id is not None and amount and not values.get("apply"):
        followup = classification_followup(session, item, saved_id, {**context, "account": account})
        if followup:
            response["followup"] = followup

    return response


def fill_draft_classification(service, values, category, suggest_labels):
    debit, credit = values.get("debit", "").strip(), values.get("credit", "").strip()
    payee = values.get("payee", "").strip()
    if not payee or bool(debit) == bool(credit):
        return

    amount = abs(dollars_to_cents(debit or credit)) * (-1 if debit else 1)
    recent_category, recent_labels = service.recent_payee_classification(payee, amount) or ("", ())
    values["category"] = category or recent_category or "Uncategorized"
    if suggest_labels:
        values["labels"] = ", ".join(recent_labels)


def classification_followup(session, previous, saved_id, context):
    service = session.service
    saved = service.get_transaction(saved_id)
    previous_labels = {label.casefold() for label in previous.labels} if previous else set()
    added = tuple(label for label in saved.labels if label.casefold() not in previous_labels)
    category_changed = not previous or (previous.payee.casefold(), previous.category.casefold(), previous.amount < 0
    ) != (saved.payee.casefold(), saved.category.casefold(), saved.amount < 0)
    category_count = (
        service.matching_payee_direction_count(saved.payee, saved.amount, excluding_transaction_id=saved_id)
        if category_changed and not saved.split_categories
        else 0
    )
    label_count = (
        service.matching_payee_direction_label_count(saved.payee, saved.amount, added, excluding_transaction_id=saved_id
        )
        if added
        else 0
    )
    fields = []
    if category_count:
        fields.append(
            field("category", f"Use {saved.category} for {category_count} other transactions", False, kind="toggle")
        )

    if label_count:
        fields.append(
            field("labels", f"Add {', '.join(added)} to {label_count} other transactions", False, kind="toggle")
        )

    if not fields:
        return None

    direction = "debits" if saved.amount < 0 else "credits"
    return form("Update Matching Transactions", "ledger.apply_classification", fields,
        detail=f"{saved.payee} · {direction}", button="Apply",
        context={**context, "transaction": saved_id, "labels_to_add": added, "undo": session.undo_path.name})


def action_apply_classification(session, values, context):
    if not session.undo_path or session.undo_path.name != context["undo"]:
        raise ValueError("The ledger changed. Reopen the transaction before updating its matches.")

    with session.database.connection.atomic():
        if session.version() != session.undo_version:
            raise ValueError("Another window changed this database. Refresh and try again.")

        item = transaction(session, context)
        if values.get("category"):
            session.service.apply_category_to_payee_direction(item.payee, item.amount, item.category)

        if values.get("labels"):
            session.service.apply_labels_to_payee_direction(item.payee, item.amount, context["labels_to_add"])

    return session.dashboard(context)


def action_payee_match(session, values, context):
    if values.get("decision") not in {"yes", "no"}:
        raise ValueError("Choose whether to use the existing payee.")

    draft = {**context["draft"], "payee_decision": values["decision"]}
    callback = (
        action_edit_transaction if context["next_action"] == "ledger.edit_transaction" else action_new_transaction
    )
    return callback(session, draft, context)


def action_delete_transactions(session, values, context):
    ids = transaction_ids(context)
    with session.database.connection.read_snapshot():
        revision = session.asset_revision()
        if values:
            if values.get("_confirmed") is not True:
                raise ValueError("Confirm that you want to delete the selected transactions.")

            session._check_asset_revision(context.get("asset_revision"), revision)

        registry = session.service.property
        assets = registry.for_transactions(ids, include_split_family=True)
        if assets:
            buttons = [{"title": "View Linked Assets", "action": "property.related",
                "context": {"transactions": ids}}]
            if len(ids) == len(assets) == 1:
                snapshot = registry.snapshot(assets[0])
                if registry.correction_action(snapshot) == "unregister":
                    buttons.append({"title": "Remove Asset…", "action": "property.unregister",
                        "context": {"asset": assets[0], "event": snapshot.events[-1].id,
                            "asset_revision": revision, "return_to_ledger": True}})

            return notice("Linked Asset Activity",
                "Open the linked assets to review their history and correct the entry from Asset Actions.",
                buttons=buttons)

        if not values:
            session.service.check_split_counterpart_edit(ids)
            if session.service.protected_posting_kinds(ids):
                raise ValueError(
                    "Correct posted documents and journal adjustments through their bookkeeping workflows.")

            detail = "Delete the selected transaction?" if len(ids) == 1 else f"Delete {len(ids)} selected transactions?"
            if session.service.has_cross_account_links(ids):
                detail += " Deleting linked entries also affects other accounts."

            return {**form("Delete Transactions", "ledger.delete_transactions", button="Delete", detail=detail,
                context={"selected": ids, "asset_revision": revision}), "destructive": True}

    with session.edit(asset_revision=revision):
        session.service.delete_transactions(ids)


def action_transfer(session, values, context):
    if not values:
        accounts = account_options(session)
        if len(accounts) < 2:
            raise ValueError("Create at least two accounts to transfer money.")

        source = str(context.get("account", ""))
        if not any(option["value"] == source for option in accounts):
            source = accounts[0]["value"]

        return form(
            "Transfer Between Accounts",
            "ledger.transfer",
            [field("source", "From", source, kind="choice", options=accounts),
                field("destination", "To", "", kind="choice", options=[choice("", "Choose account"), *accounts]),
                field("date", "Date", str(date.today()), kind="date"), field("amount", "Amount"), field("memo", "Memo")
            ],
            button="Transfer",
        )

    source, destination = int(values["source"]), int(values["destination"])
    with session.edit():
        group = session.service.create_transfer(source, destination, day(values["date"]),
            dollars_to_cents(values["amount"]), values["memo"])
        account = destination if context.get("account") == destination else source
        saved_id = session.service.transfer_entry_id(group, account)

    return {"kind": "refresh", "saved_transaction_id": saved_id}


def action_split(session, values, context):
    expected_version = context.get("edit_version")
    version = session.version()
    if expected_version is not None and expected_version != version:
        raise ValueError("Another window changed this database. Cancel the edit and reopen the transaction.")

    item = transaction(session, context)
    if session.service.asset_transaction_ids([item.id]):
        raise ValueError("Use Asset Transaction Details to view a recorded asset entry.")

    parent_id = session.service.split_parent_transaction_id(item.id)
    if parent_id is not None:
        if values:
            raise ValueError("Edit the original split transaction to change this account allocation.")

        return action_split(session, {}, {"transaction": parent_id})

    if item.transfer_group or not item.amount or item.category.casefold() == "transfer":
        raise ValueError("Only ordinary nonzero transactions can be split.")

    if not values:
        splits = session.service.transaction_splits(item.id)
        existing_accounts = {line.account_id for line in splits}
        business = session.service.business
        equity_accounts = business.equity_accounts() if business.name() else ()
        allocations = []
        for line in splits:
            row = {"category": "" if line.account_id else line.category, "account": str(line.account_id or ""),
                "counterpart": str(line.counterpart_id or ""), "amount": cents_to_dollars(line.amount)}
            if line.equity_account_id is not None:
                row.update(account=f"equity:{line.equity_account_id}", category="", equity_category=line.category,
                    equity_direction="credit" if line.amount > 0 else "debit")

            allocations.append(row)

        destinations = [choice("", "Category")]
        for account in session.service.list_accounts(include_archived=True):
            if account.id == item.account_id or (account.is_archived and account.id not in existing_accounts):
                continue

            label = f"Account: {account.name}" + (" (archived)" if account.is_archived else "")
            destinations.append(choice(account.id, label))

        destinations.extend(choice(f"equity:{row['id']}", f"Equity: {row['name']}") for row in equity_accounts)
        detail = (f"{item.payee} · {cents_to_dollars(item.amount)}. Enter signed amounts that sum to the transaction. "
            "Choose a category for expenses or income, or an account for principal and escrow transfers.")
        if equity_accounts:
            detail += " Choose an equity account for a contribution or draw."

        return form(
            "Transaction Split",
            "ledger.split",
            [
                field("lines", "Allocations", allocations, kind="split",
                    options=session.service.list_categories(include_system=False), accounts=destinations)
            ],
            detail=detail,
            context={"transaction": item.id, "edit_version": version, "preserve_counterparts": True},
        )

    splits = []
    for row in values["lines"]:
        destination = str(row.get("account") or "")
        category = row["category"].strip()
        if not (destination or category or row["amount"].strip()):
            continue

        amount = dollars_to_cents(row["amount"])
        account_id = equity_id = None
        if destination.startswith("equity:"):
            equity_id = int(destination.removeprefix("equity:"))
            direction = "credit" if amount > 0 else "debit"
            category = row.get("equity_category", "") if row.get("equity_direction") == direction else ""
        elif destination:
            account_id = int(destination)
            category = "Transfer"

        counterpart = row.get("counterpart")
        splits.append(TransactionSplit(category, amount, account_id,
            int(counterpart) if counterpart else None, equity_account_id=equity_id))

    with session.edit(expected_version=expected_version):
        session.service.set_transaction_splits(item.id, splits,
            preserve_counterparts=context.get("preserve_counterparts", False))


def action_flags(session, values, context):
    ids = transaction_ids(context)
    allowed = {"clearance", "state", "reviewed", "tax_related"}
    flags = {key: value for key, value in context.get("flags", {}).items() if key in allowed}
    if "state" in flags:
        session.service.check_split_counterpart_edit(ids)

    if flags.get("state") == "voided" and not values:
        return form("Void Transactions", "ledger.flags", button="Void",
            detail=f"Void {len(ids)} selected transaction(s)?", context=context)

    with session.edit():
        session.service.update_transaction_flags(ids, **flags)


def action_bulk(session, values, context):
    ids = transaction_ids(context)
    if not values:
        unchanged = choice("", "Leave unchanged")
        binary = [unchanged, choice("yes", "Yes"), choice("no", "No")]
        includes_split_posting = session.service.has_split_counterparts(ids)
        includes_protected_posting = bool(session.service.protected_posting_kinds(ids))
        detail = f"{len(ids)} selected transaction(s)"
        fields = []
        if includes_protected_posting:
            detail += ". Correct posted documents and adjustments through their bookkeeping workflows."
        elif includes_split_posting:
            detail += ". To change a linked allocation or its state, open the original transaction."
        else:
            fields.append(
                field("category", "Category", kind="suggest",
                    options=session.service.list_categories(include_system=False))
            )

        fields.append(
            field("clearance", "Clearance", kind="choice", options=[unchanged, choice("none", "Not cleared"), "cleared"]
            )
        )
        if not includes_split_posting and not includes_protected_posting:
            fields.append(field("state", "State", kind="choice", options=[unchanged, "posted", "pending", "voided"]))

        fields.extend(
            [field("reviewed", "Reviewed", kind="choice", options=binary),
                field("tax_related", "Tax-related", kind="choice", options=binary),
                field("label_mode", "Labels", kind="choice", options=[unchanged, "add", "remove", "replace", "clear"]),
                field("labels", "Label names (comma separated)")]
        )
        return form("Edit Selected Transactions", "ledger.bulk", fields, detail=detail, context={"selected": ids})

    flags = {name: values[name] for name in ("category", "clearance", "state") if values.get(name)}
    if flags.get("clearance") == "none":
        flags["clearance"] = ""

    for name in ("reviewed", "tax_related"):
        if values.get(name):
            flags[name] = values[name] == "yes"

    if "state" in flags:
        session.service.check_split_counterpart_edit(ids)

    with session.edit():
        if flags:
            session.service.update_transaction_flags(ids, **flags)

        if values.get("label_mode"):
            session.service.update_transaction_labels(ids, labels(values["labels"]), mode=values["label_mode"])


def action_search(session, values, context):
    if not values:
        accounts = session.service.list_accounts(include_archived=True)
        return form(
            "Search Transactions",
            "ledger.search",
            [
                field("query", "Search"),
                field("accounts", "Accounts (empty includes all)", [], kind="checks",
                    options=[choice(item.id, item.name) for item in accounts]),
                field("start", "From (YYYY-MM-DD)"),
                field("end", "Through (YYYY-MM-DD)"),
                field("minimum", "Minimum signed amount"),
                field("maximum", "Maximum signed amount"),
                field("category", "Category", kind="suggest", options=session.service.list_categories()),
                field("label", "Label", kind="suggest", options=session.service.list_labels()),
                field("status", "Status", "All", kind="choice", options=STATUSES),
                field("archived", "Include archived accounts", True, kind="toggle"),
            ],
            button="Search",
        )

    rows = session.service.search_transactions(values["query"], values["status"], values["archived"],
        account_ids=map(int, values["accounts"]), start=day(values["start"]) if values["start"] else None,
        end=day(values["end"]) if values["end"] else None, minimum_amount=optional_amount(values["minimum"]),
        maximum_amount=optional_amount(values["maximum"]), category=values["category"], label=values["label"])
    return {
        "kind": "table",
        "title": "Search Results",
        "detail": f"{len(rows)} results",
        "table": table(("Account", *LEDGER_HEADERS), ((name, *ledger_row(item)) for name, item in rows),
            (item.id for _, item in rows), "ledger.reveal"),
    }


def action_reconcile(session, values, context):
    account = account_id(context)
    if not values:
        return form("Reconcile Account", "ledger.reconcile",
            [field("date", "Statement date", str(date.today()), kind="date"), field("balance", "Ending balance")],
            context={"account": account}, button="Review")

    statement, ending = day(values["date"]), dollars_to_cents(values["balance"])
    preview = session.service.reconciliation_preview(account, statement, ending)
    options = [
        choice(item.id, f"{item.date} · {item.payee} · {cents_to_dollars(item.amount)}")
        for item in preview.transactions
    ]
    selected = [str(item.id) for item in preview.transactions if item.clearance == "cleared"]
    return form(
        "Reconcile Account",
        "ledger.commit_reconciliation",
        [
            field("transactions", "Transactions on this statement", selected, kind="checks", options=options,
                amounts={str(item.id): item.amount for item in preview.transactions},
                target=str(ending - preview.opening_balance))
        ],
        detail=f"Opening {cents_to_dollars(preview.opening_balance)} · Statement {cents_to_dollars(ending)}",
        context={"account": account, "date": str(statement), "balance": ending},
        button="Reconcile",
    )


def action_commit_reconciliation(session, values, context):
    selected = set(map(int, values["transactions"]))
    session.service.reconcile_account(account_id(context), day(context["date"]), context["balance"], selected)
    session.discard_undo()
    entries = "transaction" if len(selected) == 1 else "transactions"
    return notice("Reconciled", f"Reconciled {len(selected)} {entries}.", refresh=True)


def action_undo_reconciliation(session, values, context):
    account = account_id(context)
    if not values:
        return form("Undo Last Reconciliation", "ledger.undo_reconciliation", button="Undo",
            detail="Reopen the latest reconciled statement for this account.", context={"account": account})

    session.service.undo_latest_reconciliation(account)
    session.discard_undo()


def action_attachment(session, values, context):
    item = transaction(session, context)
    mode = context["mode"]
    title = {"add": "Add Attachment", "save": "Save Attachment As", "delete": "Delete Attachment"}[mode]
    if not values:
        fields = []
        if mode != "add":
            attachments = session.service.list_attachments(item.id)
            if not attachments:
                raise ValueError("This transaction has no attachments.")

            fields.append(
                field("attachment", "Attachment", str(attachments[0].id), kind="choice",
                    options=[choice(a.id, a.file_name) for a in attachments])
            )

        if mode != "delete":
            fields.append(
                field("path", "File", attachments[0].file_name if mode == "save" else "",
                    kind="save" if mode == "save" else "open")
            )

        return form(title, "ledger.attachment", fields, context={"transaction": item.id, "mode": mode},
            button={"add": "Add", "save": "Save", "delete": "Delete"}[mode])

    if mode == "save":
        if int(values["attachment"]) not in {a.id for a in session.service.list_attachments(item.id)}:
            raise ValueError("The attachment is no longer available.")

        destination = destination_path(values["path"], session.database.path)
        with private_output(destination) as output:
            session.service.save_attachment(int(values["attachment"]), output)

        return notice(title, "Attachment saved.")

    with session.edit():
        if mode == "add":
            session.service.add_attachment(item.id, values["path"])
        else:
            if int(values["attachment"]) not in {a.id for a in session.service.list_attachments(item.id)}:
                raise ValueError("The attachment is no longer available.")

            session.service.delete_attachment(int(values["attachment"]))


def action_reveal(session, values, context):
    with session.database.connection.read_snapshot():
        item = transaction(session, context)
        response = session.dashboard(
            {"account": item.account_id, "show_archived": item.account_id, "ledger_through": (str(item.date), item.id)}
        )

    response["reveal"] = item.id
    return response
