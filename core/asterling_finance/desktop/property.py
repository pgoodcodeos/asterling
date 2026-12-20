"""Desktop workflows for individually tracked tangible property."""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .. import property_reports
from ..assets import ASSET_PURCHASE_ACCOUNT_TYPES
from ..business import OWNER_EXPENSE_ROLES
from ..models import CASH_ACCOUNT_TYPES, TANGIBLE_ASSET, cents_to_decimal, cents_to_dollars
from ..property_lifecycle import latest_financial_date
from . import ledger, reports
from .equity import equity_field
from .views import choice, date_fields, dates, day, field, form, notice, optional_amount, table


STATUSES = ("active", "fully_depreciated", "disposed")
ACTIVITIES = ("improvement", "repair", "depreciation", "impairment", "refund", "transfer", "note")
DISPOSALS = ("sale", "scrap", "loss", "donation", "trade_in", "return", "owner_draw", "other")
REGISTER_HEADERS = ("Asset / Event", "Book Value", "Account", "Status / Memo", "Date / Latest activity", "Cost / Amount",
    "Depreciation", "Classification", "Proceeds", "Fees", "Book Gain / Loss")


def _title(key):
    return key.replace("_", " ").capitalize()


def _choice_field(key, label, options, value=""):
    return field(key, label, str(value), kind="choice", options=options)


def _choices(keys):
    return [choice(key, _title(key)) for key in keys]


def _accounts(session, types, *, blank="Choose account"):
    return [choice("", blank), *(choice(item["id"], item["name"])
        for item in session.service.active_ordinary_accounts(types))]


def _button(title, action, /, **context):
    return {"title": title, "action": f"property.{action}", "context": context}


def _form_context(context, **fields):
    if context.get("from_register"):
        fields["cancel_action"] = "property.return"
    return {**context, **fields}


def _int(values, key):
    raw = values.get(key)
    value = str(raw).strip() if raw is not None else ""
    return int(value) if value else None


def _amount(values, key):
    return optional_amount(str(values.get(key) or ""))


def _value(asset, key, default=""):
    value = getattr(asset, key, None)
    return default if value is None else value


def _asset_identity_fields(name="", serial=""):
    return [field("name", "Asset name", name), field("serial", "Serial number", serial)]


def _metadata_fields(asset=None):
    return [field("classification", "Classification", _value(asset, "classification")),
        field("description", "Description", _value(asset, "description")),
        field("manufacturer", "Manufacturer", _value(asset, "manufacturer")),
        field("model", "Model", _value(asset, "model")),
        field("warranty", "Warranty expiration (YYYY-MM-DD)", str(_value(asset, "warranty"))),
        field("location", "Location", _value(asset, "location")), field("notes", "Notes", _value(asset, "notes"))]


def _book_fields(asset):
    fields = [field("in_service", "Placed in service (YYYY-MM-DD)", str(_value(asset, "in_service")))]
    if asset.treatment == "capitalized":
        fields.extend([
            _choice_field("policy", "Book depreciation", _choices(("none", "manual", "monthly", "annual")),
                asset.policy),
            field("life_months", "Useful life in months", str(_value(asset, "life_months"))),
            field("residual", "Residual value", cents_to_decimal(asset.residual)),
        ])

    for key, label in (("original_cost", "Historical original cost"),
            ("tax_basis", "Tax basis"), ("tax_depreciation", "Recorded tax depreciation"),
            ("market_value", "Estimated market value")):
        amount = _value(asset, key, None)
        fields.append(field(key, label, cents_to_decimal(amount) if amount is not None else ""))
    bps = _value(asset, "business_use_bps", None)
    fields.append(field("business_use", "Business use (%)", str(Decimal(bps) / 100) if bps is not None else ""))
    return fields


def _metadata(values):
    metadata = {key: values[key] for key in (
        "classification", "description", "manufacturer", "model", "serial", "location", "notes", "policy"
    ) if key in values}
    for key in ("in_service", "warranty"):
        if key in values:
            metadata[key] = day(values[key].strip()) if values[key].strip() else None
    for key in ("original_cost", "tax_basis", "tax_depreciation", "market_value"):
        if key in values:
            metadata[key] = _amount(values, key)
    if "residual" in values:
        metadata["residual"] = _amount(values, "residual") or 0
    if "life_months" in values:
        metadata["life_months"] = _int(values, "life_months")
    if "business_use" in values:
        metadata["business_use_bps"] = _amount(values, "business_use")
    return metadata


def _correction_buttons(registry, visible, full, context):
    event = full.events[-1]
    if visible.events[-1].id != event.id:
        return []
    action = registry.correction_action(full)
    if action is None:
        return []
    title = "Remove Asset…" if action == "unregister" else "Correct Latest Event…"
    return [{**_button(title, action, event=event.id, **context), "section": 2}]


def _asset_buttons(registry, visible, full, revision):
    asset = full.asset
    actions = [("Edit Details…", "edit", 0), ("Book and Tax Details…", "advanced", 0)]
    if full.disposal is None or full.events[0].day < full.disposal.day:
        actions.append(("Record Activity…", "activity", 1))

    if full.disposal is None:
        if asset.policy in {"monthly", "annual"}:
            actions.append(("Depreciation Schedule…", "schedule", 1))

        actions.append(("Dispose of Asset…", "dispose", 2))

    context = {"asset": asset.id, "from_register": True, "asset_revision": revision}
    return [*({**_button(label, action, **context), "section": section} for label, action, section in actions),
        *_correction_buttons(registry, visible, full, context)]


def _inline_text(value: str) -> str:
    return " ".join(value.split())


def _asset_summary(asset, first_event_day):
    parts = (asset.description or asset.classification, " ".join(filter(None, (asset.manufacturer, asset.model))),
        asset.location, f"Serial {asset.serial}" if asset.serial else "",
        f"Acquired {asset.acquired}" if asset.acquired != first_event_day else "",
        f"Warranty through {asset.warranty}" if asset.warranty else "",
        f"Estimated market value {cents_to_dollars(asset.market_value)}" if asset.market_value is not None else "")
    return " · ".join(filter(None, map(_inline_text, parts)))


def _register_view(session, *, scope_state=None):
    state = session.property_view if scope_state is None else scope_state
    account = state.get("account")
    filters = state.get("filters", {})
    end = filters.get("end", state.get("end"))
    through = day(end) if end else date.today()
    registry = session.service.property
    allowed_ids = state.get("ids")
    query = filters.get("query", "").casefold()
    status = filters.get("status")
    treatment = filters.get("treatment")
    classification = filters.get("classification", "").casefold()
    expanded_id = state.get("expanded")
    with session.database.connection.read_snapshot():
        scope = _account_scope(session, account)
        if account is not None and scope is None:
            if scope_state is not None:
                raise ValueError("Select a tangible asset account, or open the global Asset Register.")

            state.pop("account")
            account = None

        snapshots = [item for item in registry.snapshots(through, asset_ids=allowed_ids) if
            (account is None or item.account_id == account)
            and (not status or item.status == status)
            and (not treatment or item.asset.treatment == treatment)
            and (not classification or item.asset.classification.casefold() == classification)
            and (not query or any(query in str(value).casefold() for value in
                (item.asset.name, item.asset.classification, item.asset.description, item.asset.manufacturer,
                    item.asset.model, item.asset.serial, item.asset.location, item.asset.notes, item.asset.id)))]
        expanded_record = next((item for item in snapshots if item.asset.id == expanded_id), None)
        full_record = expanded_record
        if expanded_record is not None and through != date.max:
            latest = registry.latest_event_day((expanded_id,))
            if latest is not None and latest > through:
                full_record = registry.snapshot(expanded_id)

        account_ids = {item.account_id for item in snapshots if item.account_id is not None}
        if expanded_record is not None:
            account_ids.update(event.account_id for event in expanded_record.events if event.account_id is not None)

        accounts = session.service.account_names(account_ids)
        revision = session.asset_revision() if expanded_record is not None else None

    latest_first = filters.get("sort", "latest") == "latest"
    snapshots.sort(key=lambda item: (-item.events[-1].day.toordinal() if latest_first else 0,
        item.asset.name.casefold(), item.asset.id))
    expanded_id = expanded_record.asset.id if expanded_record is not None else None
    archived = scope is not None and scope["is_archived"]
    rows, ids = [], []
    summaries = {}
    buttons = [] if archived or allowed_ids is not None else [
        _button("New Asset…", "acquire", account=account, from_register=True)]
    buttons.append(_button("Filter and Sort…", "filter"))
    if filters:
        buttons.append(_button("Reset Filters", "reset_filters"))

    if scope is not None or allowed_ids is not None:
        buttons.append(_button("All Assets", "register", global_register=True))

    if scope is not None:
        buttons.append(_button("Account Transactions", "transactions", account=account))

    navigation_actions = [item["action"] for item in buttons]
    for item in snapshots:
        asset = item.asset
        expanded = expanded_id == asset.id
        rows.append((_inline_text(asset.name), cents_to_dollars(item.book_value),
            accounts.get(item.account_id, ""), f"{_title(item.status)} · {_title(asset.treatment)}",
            item.events[-1].day, cents_to_dollars(item.cost), cents_to_dollars(item.depreciation), asset.classification,
            cents_to_dollars(item.disposal.proceeds) if item.disposal and item.disposal.proceeds is not None else "",
            cents_to_dollars(item.disposal.fees) if item.disposal and item.disposal.fees else "",
            "" if item.gain is None else cents_to_dollars(item.gain)))
        ids.append(asset.id)
        summary = _asset_summary(asset, item.events[0].day)
        if summary:
            summaries[str(asset.id)] = summary

        if expanded:
            for event in item.events:
                name = "Trade-in allowance" if event.kind == "trade_allowance" else _title(event.kind)
                rows.append((f"    {name}", "", accounts.get(event.account_id, ""), event.memo, event.day,
                    cents_to_dollars(event.amount), "", "",
                    "" if event.proceeds is None else cents_to_dollars(event.proceeds),
                    cents_to_dollars(event.fees) if event.fees else "", ""))
                ids.append(-event.id if event.transaction_id is not None else None)

            buttons.extend(_asset_buttons(registry, item, full_record, revision))

    title = "Related Assets" if allowed_ids is not None else "Asset Register"
    if scope is not None:
        title = f"{scope['name']} · Assets"

    detail = f"{len(snapshots)} {'asset' if len(snapshots) == 1 else 'assets'} as of {through}"
    if not snapshots:
        if filters:
            detail = "No assets match these filters."
        elif archived:
            detail = f"No tracked assets in this archived account as of {through}."
        elif allowed_ids is not None:
            detail = f"No related assets as of {through}."
        else:
            detail = f"No tracked assets as of {through}."
    selected = state.get("selected")
    selection = selected if selected is not None and selected in ids else expanded_id
    if scope_state is not None:
        session.property_view = scope_state

    return {"kind": "table", "title": title, "detail": detail, "buttons": buttons,
        "navigation_actions": navigation_actions, "expanded_asset": expanded_id,
        "expanded_asset_name": _inline_text(expanded_record.asset.name) if expanded_record is not None else None,
        "selected_row": selection,
        "table": {**table(REGISTER_HEADERS, rows, ids, "property.toggle"), "asset_summaries": summaries}}


def _account_scope(session, account):
    if account is None:
        return None

    return session.database.connection.execute(
        "SELECT name, is_archived FROM accounts WHERE id=? AND account_type=?", (account, TANGIBLE_ASSET)
    ).fetchone()


def _include_activity_day(session, effective_day):
    state = session.property_view
    end = state.get("filters", {}).get("end")
    if end:
        return day(end) >= effective_day

    today = date.today()
    base_end = day(state["end"]) if state.get("end") else today
    if effective_day > max(today, base_end):
        state["end"] = str(effective_day)

    return True


def action_register(session, values, context):
    state = {key: context[key] for key in ("account", "ids", "expanded", "end") if key in context}
    if context.get("global_register"):
        state.pop("account", None)
    elif state.get("account") is not None:
        state["account"] = int(state["account"])

    if state.get("end"):
        state["end"] = str(day(state["end"]))

    return _register_view(session, scope_state=state)


def action_account(session, values, context):
    return action_register(session, values, {"account": ledger.account_id(context)})


def action_transactions(session, values, context):
    account = ledger.account_id(context)
    with session.database.connection.read_snapshot():
        if _account_scope(session, account) is None:
            return _register_view(session)

        return session.dashboard({"account": account, "show_archived": account})


def action_return(session, values, context):
    return _register_view(session)


def action_toggle(session, values, context):
    identity = int(context["transaction"])
    if identity < 0:
        with session.database.connection.read_snapshot():
            row = session.database.connection.execute(
                "SELECT transaction_id FROM asset_events WHERE id=?", (-identity,)
            ).fetchone()
            if row is None or row["transaction_id"] is None:
                return _register_view(session)

            return ledger.action_reveal(session, values, {"transaction": row["transaction_id"]})

    state = session.property_view
    state["expanded"] = None if state.get("expanded") == identity else identity
    state["selected"] = identity
    return _register_view(session)


def action_filter(session, values, context):
    state = session.property_view
    defaults = {"end": state.get("end") or str(date.today()), "query": "", "classification": "", "status": "",
        "treatment": "", "sort": "latest"}
    filters = {**defaults, **state.get("filters", {})}
    if not values:
        fields = [field("end", "As of", filters["end"], kind="date"), field("query", "Search assets", filters["query"]),
            field("classification", "Classification", filters["classification"]),
            _choice_field("status", "Status", [choice("", "All statuses"), *_choices(STATUSES)],
                filters["status"]),
            _choice_field("treatment", "Accounting treatment",
                [choice("", "All treatments"), *_choices(("capitalized", "expensed"))], filters["treatment"]),
            _choice_field("sort", "Sort by", [choice("latest", "Latest activity"), choice("name", "Asset name")],
                filters["sort"])]
        return form("Filter and Sort Assets", "property.filter", fields, button="Apply",
            context={"cancel_action": "property.return"})

    filters.update((key, values[key].strip()) for key in defaults if key in values)
    filters["end"] = str(day(filters["end"]))
    state["filters"] = {key: value for key, value in filters.items() if value != defaults[key]}
    return _register_view(session)


def action_reset_filters(session, values, context):
    session.property_view.pop("filters", None)
    return _register_view(session)


def action_related(session, values, context):
    registry = session.service.property
    with session.database.connection.read_snapshot():
        if "transactions" in context:
            ids = registry.for_transactions(context["transactions"], include_split_family=True)
            if not ids:
                raise ValueError("No tracked assets are linked to these transactions.")

            today = date.today()
            end = max(today, registry.latest_event_day(ids) or today)
        else:
            transaction = _selected_transaction(session, context)
            ids = registry.for_transaction(transaction.id)
            if not ids:
                raise ValueError("This transaction has no tracked property. Use Record as Asset to link a purchase.")

            end = max(date.today(), transaction.date)

        return action_register(session, {}, {"ids": list(ids), "expanded": ids[0] if len(ids) == 1 else None,
            "end": str(end)})


def _funding(values):
    funding = []
    for suffix in ("", "_2", "_3"):
        account = _int(values, f"funding{suffix}")
        amount = _amount(values, f"funding_amount{suffix}")
        if account is None and amount is None:
            continue
        if account is None or amount is None or amount <= 0:
            raise ValueError("Choose a funding account and a positive amount for each funding allocation.")
        funding.append((account, amount))
    return tuple(funding)


def _funding_fields(session):
    accounts = _accounts(session, ASSET_PURCHASE_ACCOUNT_TYPES)
    return [entry for index, suffix in enumerate(("", "_2", "_3"), start=1) for entry in (
        _choice_field(f"funding{suffix}", f"Funding account {index}", accounts),
        field(f"funding_amount{suffix}", f"Amount from funding account {index}"),
    )]


def _categories(session, *, owner_paid=False):
    service = session.service
    if owner_paid:
        names = (name for _, name, role in service.business.category_roles() if role in OWNER_EXPENSE_ROLES)
    else:
        names = service.list_categories(include_system=False)

    return [choice("", "Choose category"), *map(choice, names)]


def _asset_account(session, selected=None, *, required=False, historical=False, purchase=False, linked_posting=None):
    blank = "Choose account" if required else "Expense purchase · no asset account"
    if historical:
        blank = "None · previously expensed"
    options = _accounts(session, (TANGIBLE_ASSET,), blank=blank)
    selected = str(selected)
    selected_option = next((option for option in options if option["value"] == selected), None)
    value = selected if selected_option is not None else ""
    if not purchase:
        return _choice_field("asset_account", "Asset account", options, value)

    if linked_posting is not None and (linked_posting.amount >= 0 or linked_posting.transfer_group):
        if selected_option is None or not value:
            raise ValueError("Choose a posted addition to an active tangible asset account or an ordinary expense.")

        account = selected_option["label"]
        return field("asset_account", "How to record the cost", value, kind="choice",
            options=[choice(value, f"Already capitalized in {account}")],
            hint=f"Links the asset to the existing ledger entry in {account}.")

    messages = {}
    if not required:
        expense = "Keeps the existing expense entry." if linked_posting else "The cost is recorded as an expense."
        messages[""] = f"{expense} The item stays in the Asset Register at zero book value."

    for option in options[1:]:
        account_name = option["label"]
        option["label"] = f"Capitalize in {account_name}"
        messages[option["value"]] = f"The cost is added to the book value in {account_name}."

    return field("asset_account", "How to record the cost", value, kind="choice", options=options,
        hint={"field": "asset_account", "messages": messages})


def _selected_transaction(session, context):
    if "transaction" not in context and len(context.get("selected", ())) != 1:
        raise ValueError("Select one transaction first.")
    return ledger.transaction(session, context)


def _link_context(session, item):
    if item is None:
        return None, (), None

    service = session.service
    parent_id = service.split_parent_transaction_id(item.id)
    source = service.get_transaction(parent_id) if parent_id is not None else item
    if item.state != "posted" or source.state != "posted":
        raise ValueError("Choose a posted transaction.")

    splits = service.transaction_splits(source.id)
    index = next((index for index, split in enumerate(splits) if split.counterpart_id == item.id), None)
    return source, splits, index


def _allocation_label(split, account_name=None):
    return f"{account_name or split.category} · {cents_to_dollars(abs(split.amount))}"


def _purchase_allocations(session, splits):
    accounts = {}
    if any(split.account_id is not None for split in splits):
        accounts = {row["id"]: row["name"] for row in session.service.active_ordinary_accounts((TANGIBLE_ASSET,))}

    return {index: _allocation_label(split, accounts.get(split.account_id)) for index, split in enumerate(splits)
        if split.amount < 0 and split.equity_account_id is None
        and (split.account_id is None or split.account_id in accounts)}


def _ordinary_splits(splits):
    return ((index, split) for index, split in enumerate(splits)
        if split.account_id is None and split.equity_account_id is None)


def _allocation(item, candidates, counterpart, values, context, *, action, title):
    if counterpart is not None:
        candidates = {counterpart: candidates[counterpart]} if counterpart in candidates else {}

    if not candidates:
        raise ValueError("This transaction has no eligible allocation for the selected asset activity.")

    default = next(iter(candidates))
    index = _int(context if "split_index" in context else values, "split_index")
    if index is not None:
        if index not in candidates:
            raise ValueError("Choose an eligible transaction allocation.")

        return index, None

    if len(candidates) == 1:
        return default, None

    if values or "split_index" in context:
        raise ValueError("Choose an eligible transaction allocation.")

    options = [choice(index, label) for index, label in candidates.items()]
    return None, form(title, action, [_choice_field("split_index", "Transaction allocation", options, default)],
        detail=f"{item.date} · {item.payee}", button="Continue", context=_form_context(context, choose_allocation=True))


def action_acquire(session, values, context):
    service = session.service
    linked = context.get("link")
    item, splits, counterpart = _link_context(session, _selected_transaction(session, context) if linked else None)
    method = "purchase" if linked else context.get("method")
    if method is None:
        if values:
            return action_acquire(session, {}, {**context, "method": values["method"], "pick_method": True})
        payment_accounts = service.active_ordinary_accounts(ASSET_PURCHASE_ACCOUNT_TYPES)
        has_asset_account = bool(service.active_ordinary_accounts((TANGIBLE_ASSET,)))
        options = []
        notes = []
        if payment_accounts:
            options.append(choice("purchase", "Purchase"))
        else:
            notes.append("To record a purchase paid by the book, first create a payment account, such as Checking or Credit Card.")
        if has_asset_account and len(payment_accounts) >= 2:
            options.append(choice("financed", "Purchase with multiple funding sources"))
        options.append(choice("opening", "Previously owned property"))
        if service.business.name():
            if has_asset_account:
                options.append(choice("contribution", "Owner property contribution"))

            if has_asset_account or len(_categories(session, owner_paid=True)) > 1:
                options.append(choice("owner_paid", "Owner-paid purchase"))
            else:
                notes.append(
                    "Assign an Operating Expense or Tax Review role to a category to expense owner-paid purchases.")

        if not has_asset_account:
            notes.append("Create a tangible asset account first to capitalize a purchase.")
        return form("New Asset", "property.acquire",
            [_choice_field("method", "Acquisition method", options, options[0]["value"])],
            detail=" ".join(notes), button="Continue", context=_form_context(context))

    index = None
    if splits:
        candidates = _purchase_allocations(session, splits)
        index, picker = _allocation(item, candidates, counterpart, values, context,
            action="property.acquire", title="Choose Acquisition Allocation")
        if picker is not None:
            return picker

        if context.get("choose_allocation"):
            context = {key: value for key, value in context.items() if key != "choose_allocation"}
            values = {}

    if not values:
        default_account = context.get("account")
        if item is not None and not splits:
            default_account = item.account_id if item.amount > 0 else None
            if item.transfer_group and item.amount < 0:
                peer = session.database.connection.execute(
                    "SELECT account_id FROM transactions WHERE transfer_group=? AND amount>0 AND transaction_state='posted'",
                    (item.transfer_group,),
                ).fetchone()
                if peer is not None:
                    default_account = peer["account_id"]

        categories = (_categories(session, owner_paid=method == "owner_paid")
            if item is None and method in {"purchase", "owner_paid", "existing"} else [])
        capitalize_only = method == "owner_paid" and len(categories) <= 1
        fields = _asset_identity_fields(item.payee if item else "")
        if not splits:
            fields.append(_asset_account(session, default_account,
                required=method in {"contribution", "financed"} or capitalize_only, historical=method == "opening",
                purchase=method in {"purchase", "owner_paid"}, linked_posting=item))

        if item is None:
            fields.append(field("date", "Acquisition date", str(date.today()), kind="date"))

        fields.append(field("amount", "Opening gross book cost" if method == "opening" else "Acquisition amount",
            cents_to_decimal(abs(splits[index].amount if splits else item.amount)) if item else ""))
        if method == "opening":
            fields.append(field("opening_depreciation", "Opening accumulated depreciation"))
        elif method == "financed":
            fields.extend(_funding_fields(session))
        elif method == "purchase" and item is None:
            fields.append(_choice_field("settlement", "Pay from", _accounts(session, ASSET_PURCHASE_ACCOUNT_TYPES)))
        if categories and not capitalize_only:
            fields.append(field("category", "Expense category", kind="choice", options=categories,
                visible_when="asset_account", visible_value=""))

        if method in {"contribution", "owner_paid"}:
            fields.append(equity_field(service.business, context.get("equity")))
        if method == "opening":
            fields.append(field("opening_day", "Books opening date (YYYY-MM-DD, optional)"))
            fields.append(field("original_cost", "Historical original cost (optional)"))
        fields.extend(_metadata_fields())
        if method != "opening":
            fields.append(field("receipt", "Supporting document (optional)", kind="open"))
        detail = f"{item.date} · {item.payee}" if item else ""
        if method == "owner_paid":
            detail = "The owner is covering the purchase as a contribution. Choose the owner’s equity account."
            if capitalize_only:
                detail += " To expense it instead, assign an Operating Expense or Tax Review role to a category."

        if splits:
            detail += f" · {candidates[index]}"
            context = {**context, "split_index": index}

        view = form("Record as Asset" if linked else "New Asset", "property.acquire", fields, detail=detail,
            context=_form_context(context, method=method))
        if context.get("pick_method"):
            back = {key: value for key, value in context.items() if key not in {"method", "pick_method"}}
            view["buttons"] = [_button("Back to Acquisition Method", "acquire", **back)]
        elif splits and counterpart is None and len(candidates) > 1:
            back = {key: value for key, value in context.items() if key != "split_index"}
            view["buttons"] = [_button("Back to Transaction Allocations", "acquire", **back)]

        return view

    asset_account = splits[index].account_id if splits else _int(values, "asset_account")
    funding = _funding(values)
    if method == "financed" and (asset_account is None or not funding):
        raise ValueError("Choose a tangible asset account and enter funding allocations.")
    registry = service.property
    with session.edit(asset_revision=context.get("asset_revision")):
        asset_id = registry.acquire(values["name"], item.date if item else day(values["date"]),
            "purchase" if method == "financed" else method, _amount(values, "amount") or 0,
            account_id=asset_account, settlement_account_id=_int(values, "settlement"),
            category=values.get("category", "") if asset_account is None else "",
            transaction_id=item.id if item else None, split_index=index,
            opening_depreciation=_amount(values, "opening_depreciation") or 0, funding=funding,
            opening_day=day(values["opening_day"].strip()) if values.get("opening_day", "").strip() else None,
            equity_id=_int(values, "equity"), receipt=Path(values["receipt"]) if values.get("receipt") else None,
            **_metadata(values))
    if context.get("contribution"):
        return session.dashboard({"account": asset_account})
    acquired = registry.snapshot(asset_id).events[0].day
    register_account = None if context.get("from_register") and context.get("account") is None else asset_account
    return action_register(session, {}, {"account": register_account, "expanded": asset_id,
        "end": str(max(date.today(), acquired))})


def _edit(session, values, context, *, advanced):
    asset_id = int(context["asset"])
    registry = session.service.property
    if not values:
        asset = registry.snapshot(asset_id).asset
        fields = _book_fields(asset) if advanced else [*_asset_identity_fields(asset.name, asset.serial),
            *_metadata_fields(asset)]
        return form("Book and Tax Details" if advanced else "Edit Asset Details",
            "property.advanced" if advanced else "property.edit", fields,
            context=_form_context(context))
    data = _metadata(values)
    if "name" in values:
        data["name"] = values["name"]
    with session.edit(asset_revision=context.get("asset_revision")):
        registry.update(asset_id, **data)
    return _register_view(session)


def action_edit(session, values, context):
    return _edit(session, values, context, advanced=False)


def action_advanced(session, values, context):
    return _edit(session, values, context, advanced=True)


def _active_asset_choices(session, through):
    return [choice(record.asset.id, f"{record.asset.name} (#{record.asset.id})")
        for record in session.service.property.snapshots(through) if record.disposal is None]


def action_link_activity(session, values, context):
    if not values:
        selected = _selected_transaction(session, context)
        source, splits, counterpart = _link_context(session, selected)
        amounts = ([split.amount for index, split in _ordinary_splits(splits) if counterpart in (None, index)]
            if splits else [source.amount])
        activities = ["repair", "improvement"] if any(amount < 0 for amount in amounts) else []
        if any(amount > 0 for amount in amounts):
            activities.append("refund")

        if source.transfer_group or not activities:
            raise ValueError("Choose an ordinary expense or refund transaction to link to property.")

        asset_choices = _active_asset_choices(session, source.date)
        if not asset_choices:
            raise ValueError("Add an active asset before linking activity.")

        fields = [_choice_field("asset", "Asset", asset_choices, asset_choices[0]["value"]),
            _choice_field("activity", "Activity", _choices(activities), activities[0])]
        return form("Link Asset Activity", "property.link_activity", fields, button="Continue",
            context={**context, "transaction": selected.id})
    return action_activity(session, {}, {**context, "link": True,
        "asset": _int(values, "asset"), "activity": values["activity"]})


def _default_activity_date(snapshot, activity):
    earliest = snapshot.events[0].day
    today = date.today()
    if activity in {"repair", "note"} and snapshot.disposal is not None:
        if snapshot.disposal.day <= earliest:
            raise ValueError("This asset has no recorded history before disposal.")

        today = min(today, snapshot.disposal.day - timedelta(days=1))
    elif activity not in {"repair", "note"}:
        earliest = latest_financial_date(snapshot)
        if activity == "depreciation" and snapshot.asset.in_service is not None:
            earliest = max(earliest, snapshot.asset.in_service)

    return max(earliest, today)


def action_activity(session, values, context):
    registry = session.service.property
    asset_id = int(context["asset"])
    activity = context.get("activity")
    if activity is None:
        if values:
            return action_activity(session, {}, {**context, "activity": values["activity"]})
        current = registry.snapshot(asset_id)
        asset = current.asset
        activities = ACTIVITIES if asset.treatment == "capitalized" else ("repair", "refund", "note")
        if asset.policy == "none":
            activities = tuple(kind for kind in activities if kind != "depreciation")
        if current.disposal is not None:
            activities = ("repair", "note")
        return form("Record Property Activity", "property.activity",
            [_choice_field("activity", "Activity", _choices(activities), activities[0])], button="Continue",
            detail="Enter a repair or note dated before disposal." if current.disposal is not None else "",
            context=_form_context(context))
    selected = _selected_transaction(session, context) if context.get("link") else None
    item, splits, counterpart = _link_context(session, selected)
    index = None
    if splits:
        candidates = {index: _allocation_label(split) for index, split in _ordinary_splits(splits)
            if (split.amount > 0 if activity == "refund" else split.amount < 0)}
        index, picker = _allocation(item, candidates, counterpart, values, context,
            action="property.activity", title="Choose Activity Allocation")
        if picker is not None:
            return picker

        if context.get("choose_allocation"):
            context = {key: value for key, value in context.items() if key != "choose_allocation"}
            values = {}

    if not values:
        fields = []
        if item is None:
            default_day = _default_activity_date(registry.snapshot(asset_id), activity)
            fields.append(field("date", "Date", str(default_day), kind="date"))
        elif activity in {"improvement", "refund"}:
            current = registry.snapshot(asset_id)
            if activity == "improvement" and current.account_id is None:
                raise ValueError("Choose capitalized property for an improvement.")

            if splits and current.account_id is not None:
                raise ValueError("Choose a complete posting for an improvement or refund that changes book value.")

        detail = f"{item.payee} · {item.date}" if item else ""
        if splits:
            context = {**context, "split_index": index}
            detail += f" · {candidates[index]}"

        if activity not in {"transfer", "note"}:
            fields.append(field("amount", "Amount",
                cents_to_decimal(abs(splits[index].amount if splits else item.amount)) if item else ""))
        if activity == "transfer":
            fields.append(_asset_account(session, required=True))
        if activity in {"repair", "improvement", "refund"} and item is None:
            fields.append(_choice_field("settlement", "Payment or refund account",
                _accounts(session, ASSET_PURCHASE_ACCOUNT_TYPES)))
            if activity == "repair":
                fields.append(_choice_field("category", "Expense category", _categories(session)))
        fields.append(field("memo", "Memo"))
        view = form(_title(activity), "property.activity", fields, detail=detail, context=_form_context(context))
        if splits and counterpart is None and len(candidates) > 1:
            back = {key: value for key, value in context.items() if key != "split_index"}
            view["buttons"] = [_button("Back to Transaction Allocations", "activity", **back)]

        return view

    effective_day = item.date if item else day(values["date"])
    account = _int(values, "asset_account")
    with session.edit(asset_revision=context.get("asset_revision")):
        registry.activity(asset_id, effective_day, activity, _amount(values, "amount") or 0,
            account_id=account, settlement_account_id=_int(values, "settlement"),
            category=values.get("category", ""), memo=values.get("memo", ""), transaction_id=item.id if item else None,
            split_index=index)
    if item:
        return action_related(session, {}, {"transaction": item.id})

    state = session.property_view
    visible = _include_activity_day(session, effective_day)
    if activity == "transfer" and state.get("account") is not None and visible:
        state["account"] = account

    return _register_view(session)


def action_link_disposal(session, values, context):
    item = _selected_transaction(session, context)
    if item.amount <= 0:
        raise ValueError("Select a deposit for disposal proceeds.")
    if not values:
        assets = _active_asset_choices(session, item.date)
        if not assets:
            raise ValueError("There is no active property to dispose of on the deposit date.")
        return form("Link Disposal Proceeds", "property.link_disposal", [
            _choice_field("asset", "Asset", assets, assets[0]["value"]),
            _choice_field("kind", "Disposal method", _choices(("sale", "return", "other")), "sale"),
        ], button="Continue", context={**context, "transaction": item.id, "deposit": item.id})
    return action_dispose(session, {}, {**context, "asset": _int(values, "asset"), "kind": values["kind"]})


def action_dispose(session, values, context):
    asset_id = int(context["asset"])
    kind = context.get("kind")
    if not kind:
        if values:
            return action_dispose(session, {}, {**context, "kind": values["kind"]})
        return form("Dispose of Asset", "property.dispose",
            [_choice_field("kind", "Disposal method", _choices(DISPOSALS), "sale")], button="Continue",
            context=_form_context(context))
    registry = session.service.property
    deposit = session.service.get_transaction(context["deposit"]) if "deposit" in context else None
    if not values:
        fields = []
        if deposit is None:
            default_day = _default_activity_date(registry.snapshot(asset_id), "dispose")
            fields.append(field("date", "Disposal date", str(default_day), kind="date"))

        if kind == "trade_in":
            fields += [field("proceeds", "Trade-in allowance"), field("name", "Replacement asset"), _asset_account(session, required=True),
                field("amount", "Replacement acquisition price"), *_funding_fields(session)]
        elif kind in {"sale", "return", "other"}:
            fields += [field("proceeds", "Gross proceeds", cents_to_decimal(deposit.amount) if deposit else ""),
                field("fees", "Selling fees")]
            if not deposit:
                fields.append(_choice_field("settlement", "Settlement account", _accounts(session, CASH_ACCOUNT_TYPES)))
        fields.append(field("memo", "Memo"))
        return form(f"Dispose of Asset · {_title(kind)}", "property.dispose", fields,
            detail=f"{deposit.date} · {deposit.payee} · Net deposit {cents_to_dollars(deposit.amount)}" if deposit else "",
            context=_form_context(context))
    with session.edit(asset_revision=context.get("asset_revision")):
        through = deposit.date if deposit else day(values["date"])
        proceeds = _amount(values, "proceeds") or 0
        memo = values.get("memo", "")
        if kind == "trade_in":
            registry.trade_in(asset_id, through, proceeds, values["name"], _amount(values, "amount") or 0,
                account_id=_int(values, "asset_account"), funding=_funding(values), memo=memo)
        else:
            registry.dispose(asset_id, through, kind, proceeds=proceeds, fees=_amount(values, "fees") or 0,
                settlement_account_id=_int(values, "settlement"), transaction_id=deposit.id if deposit else None,
                memo=memo)
    if deposit:
        return action_related(session, {}, {"transaction": deposit.id})

    _include_activity_day(session, through)
    return _register_view(session)


def action_schedule(session, values, context):
    asset_id = int(context["asset"])
    registry = session.service.property
    snapshot = registry.snapshot(asset_id)
    latest = latest_financial_date(snapshot)
    through = day(values["through"]) if values else max(latest, date.today())
    projected = registry.project_schedule(snapshot, through)

    rows = [(due, cents_to_dollars(amount)) for due, amount in projected]
    buttons = []
    detail = "No depreciation is due through this date."
    if rows and through < latest:
        detail = f"Preview only. Choose {latest} or later to post depreciation after the latest financial activity."
    elif rows:
        detail = "Scheduled entries shown here have yet to be posted."
        buttons.append(_button("Post Through Date…", "post_due", asset=asset_id, through=str(through),
            from_register=context.get("from_register", False)))

    return {**form("Depreciation Schedule", "property.schedule",
        [field("through", "Schedule through", str(through), kind="date")], button="Preview Schedule",
        detail=detail, context=_form_context(context), table=table(("Date", "Book depreciation"), rows)),
        "buttons": buttons}


def action_post_due(session, values, context):
    if not values:
        return form("Post Scheduled Depreciation", "property.post_due",
            [field("through", "Post through", context.get("through", str(date.today())), kind="date")],
            button="Post Depreciation", context=_form_context(context))
    through = day(values["through"])
    with session.edit(asset_revision=context.get("asset_revision")):
        posted = session.service.property.post_due(int(context["asset"]), through)

    if posted:
        _include_activity_day(session, through)

    return _register_view(session)


def action_report(session, values, context):
    mode = context["mode"]
    titles = {"register": "Asset Register Report", "tax": "Tax Asset Schedule", "rollforward": "Fixed Asset Rollforward"}
    title = titles[mode]
    today = date.today()
    if not values:
        fields = date_fields(today.replace(month=1, day=1), today) if mode == "rollforward" else [
            field("end", "As of", str(today), kind="date")]
        if mode == "register":
            fields += [_choice_field("asset_account", "Account",
                _accounts(session, (TANGIBLE_ASSET,), blank="All accounts and expensed property")),
                field("classification", "Classification"),
                _choice_field("status", "Status", [choice("", "All statuses"), *_choices(STATUSES)])]
        return form(title, "property.report", fields, button="Run Report", context={"mode": mode})
    if mode == "rollforward":
        start, end = dates(values)
    else:
        end = day(values["end"])
    with session.database.connection.read_snapshot():
        if mode == "register":
            result = property_reports.register(session.service, end, account_id=_int(values, "asset_account"),
                classification=values.get("classification", ""), status=values.get("status", ""))
        elif mode == "tax":
            result = property_reports.tax_schedule(session.service, end)
        else:
            result = property_reports.rollforward(session.service, start, end)
    period = (("From", str(start)), ("Through", str(end))) if mode == "rollforward" else (("As of", str(end)),)
    return reports.display(session, title, result, detail=" · ".join(f"{key} {value}" for key, value in period),
        summary=False, csv_period=period)


def action_bulk(session, values, context):
    item, splits, _ = _link_context(session, _selected_transaction(session, context))
    if not splits:
        raise ValueError("Split this transaction into allocations before linking multiple assets.")

    eligible = _purchase_allocations(session, splits)
    if not eligible:
        raise ValueError("This transaction has no eligible purchase allocations.")

    if not values:
        fields = [field(f"name_{index}", f"{label} · Asset name") for index, label in eligible.items()]
        return form("Link Multiple Assets", "property.bulk", fields, button="Link Assets",
            detail="Enter a name for each allocation to track. Leave ordinary expenses blank.",
            context={**context, "transaction": item.id})

    allocations = [dict(name=values[f"name_{index}"], day=item.date, method="purchase", amount=-splits[index].amount,
        account_id=splits[index].account_id, transaction_id=item.id, split_index=index)
        for index in eligible if values.get(f"name_{index}", "").strip()]
    if not allocations:
        raise ValueError("Enter at least one asset name.")
    with session.edit(asset_revision=context.get("asset_revision")):
        ids = session.service.property.acquire_bulk(allocations)
    return action_register(session, {}, {"ids": ids, "expanded": ids[0] if len(ids) == 1 else None,
        "end": str(max(date.today(), item.date))})


def action_unregister(session, values, context):
    registry = session.service.property
    identity = int(context["asset"])
    event = int(context["event"])
    if not values:
        with session.database.connection.read_snapshot():
            snapshot = registry.snapshot(identity)
            registry.check_registration_removal(snapshot, event)
            fields = []
            detail = f"Remove {snapshot.asset.name} and its details. Any ledger entries and attachments will stay."
            if registry.registration_postings(snapshot):
                fields.append(field("delete_postings", "Also delete the linked ledger entries and attachments",
                    False, kind="toggle"))
                detail = (f"Remove {snapshot.asset.name} and its details. Ledger entries stay by default. "
                    "If you delete them, both sides of any linked transfers will be removed.")

            return {**form("Remove Asset", "property.unregister", fields, detail=detail,
                button="Remove Asset", context=_form_context(context)), "destructive": True}

    if values.get("_confirmed") is not True:
        raise ValueError("Confirm that you want to remove this asset.")

    with session.edit(asset_revision=context.get("asset_revision")):
        registry.unregister(identity, event, delete_postings=values.get("delete_postings") is True)

    if context.get("return_to_ledger"):
        return {"kind": "refresh"}

    session.property_view.pop("expanded", None)
    return _register_view(session)


def action_correct(session, values, context):
    asset_id, event_id = int(context["asset"]), int(context["event"])
    registry = session.service.property
    snapshot = registry.snapshot(asset_id)
    event = snapshot.events[-1]
    if event.id != event_id:
        raise ValueError("Only the latest asset event can be corrected.")
    if not values:
        fields = [field("confirm", "Remove this event from the asset history", False, kind="toggle")]
        if event.transaction_id is not None and event.split_index is None:
            label = ("Delete the associated ledger transaction (required)"
                if registry.requires_posting_removal(event) else "Also delete its associated ledger transaction")
            fields.append(field("delete_posting", label, False, kind="toggle"))
        return form("Correct Latest Asset Event", "property.correct", fields,
            detail=f"{snapshot.asset.name} · {_title(event.kind)} · {event.day} · {cents_to_dollars(event.amount)}",
            button="Correct Event", context=_form_context(context))
    if values.get("confirm") is not True:
        raise ValueError("Confirm that you want to remove this event.")
    with session.edit(asset_revision=context.get("asset_revision")):
        retained_id = registry.correct_last_event(asset_id, event_id,
            delete_transaction=values.get("delete_posting") is True)
    if retained_id is None or values.get("delete_posting") is True:
        return _register_view(session)
    return notice("Asset Event Corrected", f"Ledger transaction {retained_id} remains posted.",
        buttons=[_button("Asset Register", "return"),
            {"title": "View Ledger Transaction", "action": "ledger.reveal", "context": {"transaction": retained_id}}])
