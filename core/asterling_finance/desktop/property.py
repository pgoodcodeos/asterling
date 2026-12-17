"""Desktop workflows for individually tracked tangible property."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from .. import property_reports
from ..assets import ASSET_PURCHASE_ACCOUNT_TYPES
from ..models import CASH_ACCOUNT_TYPES, TANGIBLE_ASSET, cents_to_decimal, cents_to_dollars
from . import ledger, reports
from .equity import equity_field
from .views import choice, date_fields, dates, day, field, form, notice, optional_amount, table


STATUSES = ("active", "fully_depreciated", "disposed")
ACTIVITIES = ("improvement", "repair", "depreciation", "impairment", "refund", "transfer", "note")
DISPOSALS = ("sale", "scrap", "loss", "donation", "trade_in", "return", "owner_draw", "other")


def _title(key):
    return key.replace("_", " ").capitalize()


def _choice_field(key, label, options, value=""):
    return field(key, label, str(value), kind="choice", options=options)


def _choices(keys):
    return [choice(key, _title(key)) for key in keys]


def _accounts(session, types, *, blank="Choose account"):
    return [choice("", blank), *(choice(item["id"], item["name"])
        for item in session.service.active_ordinary_accounts(types))]


def _button(title, action, **context):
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


def _metadata_fields(asset=None):
    return [field("classification", "Classification", _value(asset, "classification")),
        field("description", "Description", _value(asset, "description")),
        field("manufacturer", "Manufacturer", _value(asset, "manufacturer")),
        field("model", "Model", _value(asset, "model")), field("serial", "Serial number", _value(asset, "serial")),
        field("warranty", "Warranty expiration (YYYY-MM-DD)", str(_value(asset, "warranty"))),
        field("location", "Location", _value(asset, "location")), field("notes", "Notes", _value(asset, "notes"))]


def _book_fields(asset):
    fields = [
        field("in_service", "Placed in service (YYYY-MM-DD)", str(_value(asset, "in_service"))),
        _choice_field("policy", "Book depreciation", _choices(("none", "manual", "monthly", "annual")),
            _value(asset, "policy", "none")),
        field("life_months", "Useful life in months", str(_value(asset, "life_months"))),
    ]
    for key, label in (("residual", "Residual value"), ("original_cost", "Historical original cost"),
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


def _correction_buttons(registry, visible, full):
    event = full.events[-1]
    if visible.events[-1].id != event.id:
        return []
    action = registry.correction_action(full)
    if action is None:
        return []
    title = "Remove Registration…" if action == "unregister" else "Correct Latest Event…"
    return [_button(title, action, asset=full.asset.id, event=event.id, from_register=True)]


def _register_view(session):
    state = session.property_view
    account = state.get("account")
    through = day(state["end"]) if state.get("end") else date.today()
    registry = session.service.property
    allowed_ids = state.get("ids")
    allowed = set(allowed_ids) if allowed_ids is not None else None
    query = state.get("query", "").casefold().strip()
    status = state.get("status")
    treatment = state.get("treatment")
    classification = state.get("classification", "")
    normalized_classification = classification.casefold().strip()
    expanded_id = state.get("expanded")
    with session.database.connection.read_snapshot():
        snapshots = [item for item in registry.snapshots(through) if
            (account is None or item.account_id == account)
            and (allowed is None or item.asset.id in allowed)
            and (not status or item.status == status)
            and (not treatment or item.asset.treatment == treatment)
            and (not classification or item.asset.classification.casefold() == normalized_classification)
            and (not query or any(query in str(value).casefold() for value in
                (item.asset.name, item.asset.classification, item.asset.description, item.asset.manufacturer,
                    item.asset.model, item.asset.serial, item.asset.location, item.asset.notes, item.asset.id)))]
        expanded_record = next((item for item in snapshots if item.asset.id == expanded_id), None)
        full_record = expanded_record
        if expanded_record is not None and through != date.max:
            full_record = registry.snapshot(expanded_id)
        account_ids = {item.account_id for item in snapshots if item.account_id is not None}
        if account is not None:
            account_ids.add(account)
        if expanded_record is not None:
            account_ids.update(event.account_id for event in expanded_record.events if event.account_id is not None)
        accounts = session.service.account_names(account_ids)
    snapshots.sort(key=lambda item: (item.asset.name.casefold(), item.asset.id))
    if state.get("sort", "latest") == "latest":
        snapshots.sort(key=lambda item: item.events[-1].day, reverse=True)
    headers = ("Asset / Event", "Date / Latest activity", "Account", "Classification", "Status / Memo", "Cost / Amount",
        "Depreciation", "Book value", "Proceeds", "Fees", "Book gain / loss")
    rows, ids = [], []
    buttons = [_button("Filter and Sort…", "filter"), _button("New Asset…", "acquire", account=account, from_register=True)]
    if account is not None:
        buttons.insert(0, _button("Transactions", "transactions", account=account))
    for item in snapshots:
        asset = item.asset
        expanded = expanded_id == asset.id
        rows.append((f"{'▾' if expanded else '▸'} {asset.name}", item.events[-1].day,
            accounts.get(item.account_id, ""), asset.classification,
            f"{_title(item.status)} · {_title(asset.treatment)}", cents_to_dollars(item.cost),
            cents_to_dollars(item.depreciation), cents_to_dollars(item.book_value),
            cents_to_dollars(item.disposal.proceeds) if item.disposal and item.disposal.proceeds is not None else "",
            cents_to_dollars(item.disposal.fees) if item.disposal and item.disposal.fees else "",
            "" if item.gain is None else cents_to_dollars(item.gain)))
        ids.append(asset.id)
        if expanded:
            details = " · ".join(part for part in (
                asset.description, " ".join(filter(None, (asset.manufacturer, asset.model))), asset.serial,
                asset.location, f"Acquired {asset.acquired}", f"Warranty through {asset.warranty}" if asset.warranty else "",
                f"Estimated market value {cents_to_dollars(asset.market_value)}" if asset.market_value is not None
                else "", asset.notes) if part)
            if details:
                rows.append(("    Details", "", "", "", details, "", "", "", "", "", ""))
                ids.append(None)
            for event in item.events:
                rows.append((f"    {'Trade-in allowance' if event.kind == 'trade_allowance' else _title(event.kind)}", event.day, accounts.get(event.account_id, ""), "",
                    event.memo, cents_to_dollars(event.amount), "", "",
                    "" if event.proceeds is None else cents_to_dollars(event.proceeds),
                    cents_to_dollars(event.fees) if event.fees else "", ""))
                ids.append(-event.transaction_id if event.transaction_id is not None else None)
            buttons.extend(_correction_buttons(registry, item, full_record))
            for label, action in (("Edit Details…", "edit"), ("Book and Tax Details…", "advanced"),
                    ("Record Activity…", "activity"), ("Depreciation Schedule…", "schedule"),
                    ("Dispose of Asset…", "dispose")):
                if item.disposal is None or action in {"edit", "advanced", "schedule"}:
                    buttons.append(_button(label, action, asset=asset.id, from_register=True))
    title = "Asset Register" if account is None else f"{accounts[account]} · Assets"
    return {"kind": "table", "title": title,
        "detail": f"{len(snapshots)} assets as of {through} · Open an asset to expand or collapse its history.",
        "buttons": buttons, "table": table(headers, rows, ids, "property.toggle")}


def action_register(session, values, context):
    state = {key: context[key] for key in ("account", "ids", "expanded", "end") if key in context}
    if context.get("global_register"):
        state.pop("account", None)
    elif state.get("account") is not None:
        account = session.service.get_account(state["account"])
        if account.account_type != TANGIBLE_ASSET:
            raise ValueError("Select a tangible asset account, or open the global Asset Register.")
    session.property_view = state
    return _register_view(session)


def action_account(session, values, context):
    return action_register(session, values, {"account": ledger.account_id(context)})


def action_transactions(session, values, context):
    return session.dashboard({"account": context["account"], "show_archived": context["account"]})


def action_return(session, values, context):
    return _register_view(session)


def action_toggle(session, values, context):
    identity = int(context["transaction"])
    if identity < 0:
        return ledger.action_reveal(session, values, {"transaction": -identity})
    state = session.property_view
    state["expanded"] = None if state.get("expanded") == identity else identity
    return _register_view(session)


def action_filter(session, values, context):
    state = session.property_view
    if not values:
        fields = [field("end", "As of", state.get("end", str(date.today())), kind="date"),
            field("query", "Search assets", state.get("query", "")),
            field("classification", "Classification", state.get("classification", "")),
            _choice_field("status", "Status", [choice("", "All statuses"), *_choices(STATUSES)],
                state.get("status", "")),
            _choice_field("treatment", "Accounting treatment",
                [choice("", "All treatments"), *_choices(("capitalized", "expensed"))], state.get("treatment", "")),
            _choice_field("sort", "Sort by", [choice("latest", "Latest activity"), choice("name", "Asset name")],
                state.get("sort", "latest"))]
        return form("Filter and Sort Assets", "property.filter", fields, button="Apply",
            context={"cancel_action": "property.return"})
    day(values["end"])
    state.update((key, values[key]) for key in ("end", "query", "classification", "status", "treatment", "sort")
        if key in values)
    return _register_view(session)


def action_related(session, values, context):
    transaction = _selected_transaction(session, context)
    ids = session.service.property.for_transaction(transaction.id)
    if not ids:
        raise ValueError("This transaction has no tracked property. Use Record as Asset to link a purchase.")
    return action_register(session, {}, {"ids": list(ids), "expanded": ids[0] if len(ids) == 1 else None,
        "end": str(max(date.today(), transaction.date))})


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


def _categories(session):
    return [choice("", "Choose category"), *map(choice, session.service.list_categories(include_system=False))]


def _asset_account(session, selected=None, *, required=False, historical=False):
    blank = "Choose account" if required else "None · expense the purchase"
    if historical:
        blank = "None · previously expensed"
    return _choice_field("asset_account", "Asset account",
        _accounts(session, (TANGIBLE_ASSET,), blank=blank), selected or "")


def _selected_transaction(session, context):
    if "transaction" not in context and len(context.get("selected", ())) != 1:
        raise ValueError("Select one transaction first.")
    return ledger.transaction(session, context)


def _split_source(session, item):
    parent_id = session.service.split_parent_transaction_id(item.id)
    return session.service.get_transaction(parent_id) if parent_id is not None else item


def _link_context(session, context):
    item = _selected_transaction(session, context)
    source = _split_source(session, item)
    splits = session.service.transaction_splits(source.id)
    index = next((index for index, split in enumerate(splits) if split.counterpart_id == item.id), 0)
    return source, splits, index


def _split_field(splits, index):
    return _choice_field("split_index", "Transaction allocation", [
        choice(index, f"{split.category or 'Transfer'} · {cents_to_dollars(abs(split.amount))}")
        for index, split in enumerate(splits)
    ], str(index))


def action_acquire(session, values, context):
    service = session.service
    linked = context.get("link")
    item, splits, index = _link_context(session, context) if linked else (None, (), 0)
    method = "purchase" if linked else context.get("method")
    if method is None:
        if values:
            return action_acquire(session, {}, {**context, "method": values["method"]})
        options = [choice("purchase", "Purchase"), choice("financed", "Purchase with multiple funding sources"),
            choice("opening", "Previously owned property")]
        if service.business.name():
            options.extend([choice("contribution", "Owner property contribution"),
                choice("owner_paid", "Owner-paid purchase")])
        return form("New Asset", "property.acquire", [_choice_field("method", "Acquisition method", options, "purchase")],
            button="Continue", context=_form_context(context))
    if not values:
        default_account = context.get("account")
        if splits and splits[index].account_id is not None:
            default_account = splits[index].account_id
        if default_account is not None and service.get_account(default_account).account_type != TANGIBLE_ASSET:
            default_account = None
        fields = [field("name", "Asset name", item.payee if item else ""),
            _asset_account(session, default_account, required=method in {"contribution", "financed"},
                historical=method == "opening")]
        if item is None:
            fields.append(field("date", "Acquisition date", str(date.today()), kind="date"))
        elif splits:
            fields.append(_split_field(splits, index))
        fields.append(field("amount", "Opening gross book cost" if method == "opening" else "Acquisition amount",
            cents_to_decimal(abs(splits[index].amount if splits else item.amount)) if item else ""))
        if method == "opening":
            fields.append(field("opening_depreciation", "Opening accumulated depreciation"))
        elif method == "financed":
            fields.extend(_funding_fields(session))
        elif method == "purchase" and item is None:
            fields.append(_choice_field("settlement", "Pay from", _accounts(session, ASSET_PURCHASE_ACCOUNT_TYPES)))
        if item is None and method in {"purchase", "owner_paid", "existing"}:
            fields.append(_choice_field("category", "Expense category (if expensed)", _categories(session)))
        if method in {"contribution", "owner_paid"}:
            fields.append(equity_field(service.business, context.get("equity")))
        if method == "opening":
            fields.append(field("opening_day", "Books opening date (YYYY-MM-DD, optional)"))
            fields.append(field("original_cost", "Historical original cost (optional)"))
        fields.extend(_metadata_fields())
        if method != "opening":
            fields.append(field("receipt", "Supporting document (optional)", kind="open"))
        return form("Record as Asset" if linked else "New Asset", "property.acquire", fields,
            detail=f"{item.date} · {item.payee}" if item else "", context=_form_context(context, method=method))
    asset_account = _int(values, "asset_account")
    funding = _funding(values)
    if method == "financed" and (asset_account is None or not funding):
        raise ValueError("Choose a tangible asset account and enter funding allocations.")
    registry = service.property
    with session.edit(asset_revision=context.get("asset_revision")):
        asset_id = registry.acquire(values["name"], item.date if item else day(values["date"]),
            "purchase" if method == "financed" else method, _amount(values, "amount") or 0,
            account_id=asset_account, settlement_account_id=_int(values, "settlement"),
            category=values.get("category", ""), transaction_id=item.id if item else None,
            split_index=_int(values, "split_index") if splits else None,
            opening_depreciation=_amount(values, "opening_depreciation") or 0, funding=funding,
            opening_day=day(values["opening_day"].strip()) if values.get("opening_day", "").strip() else None,
            equity_id=_int(values, "equity"), receipt=Path(values["receipt"]) if values.get("receipt") else None,
            **_metadata(values))
    if context.get("contribution"):
        return session.dashboard({"account": asset_account})
    acquired = registry.snapshot(asset_id).events[0].day
    return action_register(session, {}, {"account": asset_account, "expanded": asset_id,
        "end": str(max(date.today(), acquired))})


def _edit(session, values, context, *, advanced):
    asset_id = int(context["asset"])
    registry = session.service.property
    if not values:
        asset = registry.snapshot(asset_id).asset
        fields = _book_fields(asset) if advanced else [field("name", "Asset name", asset.name),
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
        source = _split_source(session, selected)
        asset_choices = _active_asset_choices(session, source.date)
        if not asset_choices:
            raise ValueError("Add an active asset before linking activity.")
        fields = [_choice_field("asset", "Asset", asset_choices, asset_choices[0]["value"]),
            _choice_field("activity", "Activity", _choices(("repair", "improvement", "refund")), "repair")]
        return form("Link Asset Activity", "property.link_activity", fields, button="Continue",
            context={**context, "transaction": selected.id})
    return action_activity(session, {}, {**context, "link": True,
        "asset": _int(values, "asset"), "activity": values["activity"]})


def action_activity(session, values, context):
    registry = session.service.property
    asset_id = int(context["asset"])
    activity = context.get("activity")
    if activity is None:
        if values:
            return action_activity(session, {}, {**context, "activity": values["activity"]})
        return form("Record Property Activity", "property.activity",
            [_choice_field("activity", "Activity", _choices(ACTIVITIES), "improvement")], button="Continue",
            context=_form_context(context))
    item, splits, index = _link_context(session, context) if context.get("link") else (None, (), 0)
    if not values:
        fields = [] if item else [field("date", "Date", str(date.today()), kind="date")]
        if splits:
            fields.append(_split_field(splits, index))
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
        return form(_title(activity), "property.activity", fields, detail=f"{item.payee} · {item.date}" if item else "",
            context=_form_context(context))
    with session.edit(asset_revision=context.get("asset_revision")):
        registry.activity(asset_id, item.date if item else day(values["date"]), activity, _amount(values, "amount") or 0,
            account_id=_int(values, "asset_account"), settlement_account_id=_int(values, "settlement"),
            category=values.get("category", ""), memo=values.get("memo", ""), transaction_id=item.id if item else None,
            split_index=_int(values, "split_index") if splits else None)
    if item:
        return action_related(session, {}, {"transaction": item.id})
    if activity == "transfer" and session.property_view.get("account"):
        session.property_view["account"] = _int(values, "asset_account")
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
        fields = [] if deposit else [field("date", "Disposal date", str(date.today()), kind="date")]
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
    return _register_view(session)


def action_schedule(session, values, context):
    asset_id = int(context["asset"])
    registry = session.service.property
    through = day(values["through"]) if values else date.today()
    projected = registry.schedule(asset_id, through)
    rows = [(due, cents_to_dollars(amount)) for due, amount in projected]
    return {**form("Depreciation Schedule", "property.schedule",
        [field("through", "Schedule through", str(through), kind="date")], button="Preview Schedule",
        detail="Scheduled entries shown here have yet to be posted.",
        context=_form_context(context), table=table(("Date", "Book depreciation"), rows)),
        "buttons": [_button("Post Through Date…", "post_due", asset=asset_id, through=str(through),
            from_register=context.get("from_register", False))]}


def action_post_due(session, values, context):
    if not values:
        return form("Post Scheduled Depreciation", "property.post_due",
            [field("through", "Post through", context.get("through", str(date.today())), kind="date")],
            button="Post Depreciation", context=_form_context(context))
    with session.edit(asset_revision=context.get("asset_revision")):
        session.service.property.post_due(int(context["asset"]), day(values["through"]))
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
    item, splits, _ = _link_context(session, context)
    if not splits:
        raise ValueError("Split this transaction into allocations before linking multiple assets.")
    if not values:
        fields = []
        accounts = _accounts(session, (TANGIBLE_ASSET,), blank="None · expensed allocation")
        for index, split in enumerate(splits):
            if not split.amount:
                continue
            fields.append(field(f"name_{index}", f"{split.category} · {cents_to_dollars(abs(split.amount))} · Asset name"))
            fields.append(_choice_field(f"asset_{index}", "Asset account", accounts, split.account_id or ""))
        return form("Link Multiple Assets", "property.bulk", fields, button="Link Assets",
            detail="Enter a name for each allocation to track. Leave ordinary expenses blank.",
            context={**context, "transaction": item.id})
    allocations = [dict(name=values[f"name_{index}"], day=item.date, method="purchase", amount=abs(split.amount),
        account_id=_int(values, f"asset_{index}"), category=split.category, transaction_id=item.id, split_index=index)
        for index, split in enumerate(splits) if values.get(f"name_{index}", "").strip()]
    if not allocations:
        raise ValueError("Enter at least one asset name.")
    with session.edit(asset_revision=context.get("asset_revision")):
        ids = session.service.property.acquire_bulk(allocations)
    return action_register(session, {}, {"ids": ids, "expanded": ids[0] if len(ids) == 1 else None,
        "end": str(max(date.today(), item.date))})


def action_unregister(session, values, context):
    registry = session.service.property
    identity = int(context["asset"])
    if not values:
        name = registry.snapshot(identity).asset.name
        return form("Remove Asset Registration", "property.unregister",
            [field("confirm", "Remove the asset record and its details", False, kind="toggle")],
            detail=f"{name} · All ledger entries and attachments will remain. Review the unassigned balance afterward.",
            button="Remove Registration", context=_form_context(context))
    if values.get("confirm") is not True:
        raise ValueError("Confirm that you want to remove this registration.")
    with session.edit(asset_revision=context.get("asset_revision")):
        registry.unregister(identity, int(context["event"]))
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
