from datetime import date
from pathlib import Path

from ..assets import ASSET_ACTIVITIES, ASSET_PURCHASE_ACCOUNT_TYPES, AssetValuation
from ..models import (ASSET_ACCOUNT_TYPES, CASH_ACCOUNT_TYPES, INTANGIBLE_ASSET, TANGIBLE_ASSET, cents_to_decimal,
    cents_to_dollars)
from . import property as tracked_property
from .equity import action_cash, equity_field
from .ledger import transaction
from .manage import action_owner_expense
from .views import choice, day, field, form, optional_amount


PERSONAL_ASSET_ACTIVITIES = ASSET_ACTIVITIES | {"contribution": "Add Existing Asset", "owner_draw": "Remove Asset"}
PERSONAL_ASSET_DESCRIPTIONS = {"contribution": "Existing Asset Added", "owner_draw": "Asset Removed"}


def valuation_fields(valuation=AssetValuation()):
    return [
        field(key, title, cents_to_decimal(amount) if amount is not None else "")
        for (key, title), amount in zip((
            ("original_cost", "Original acquisition cost (optional)"),
            ("tax_basis", "Tax basis (optional)"),
            ("fair_market_value", "Fair market value (optional)"),
        ), valuation.values())
    ]


def valuation_from(values):
    return AssetValuation(*(optional_amount(values.get(key, "")) for key in
        ("original_cost", "tax_basis", "fair_market_value")))


def action_owner_contribution(session, values, context):
    business = session.service.business
    business.require_configured()

    if not values:
        accounts = session.service.active_ordinary_accounts((*CASH_ACCOUNT_TYPES, *ASSET_ACCOUNT_TYPES))
        account_types = {account["account_type"] for account in accounts}
        options = []
        if account_types.intersection(CASH_ACCOUNT_TYPES):
            options.append(choice("cash", "Record a cash contribution"))

        if account_types.intersection(ASSET_ACCOUNT_TYPES):
            options.append(choice("asset", "Capitalize as an asset"))

        if TANGIBLE_ASSET in account_types:
            options.append(choice("tracked", "Contribute individually tracked property"))

        if any(role == "expense" for _, _, role in business.category_roles()):
            options.append(choice("expense", "Record as an expense"))

        if not options:
            raise ValueError("Add a cash, bank, or noncash asset account, or assign the Operating Expense category role.")

        hint = {"field": "treatment", "messages": {
            "cash": "Adds the contribution to the cash or bank account you choose.",
            "asset": "Adds the contribution to the book value in the asset account you choose.",
            "tracked": "Adds book value to a tangible asset account and creates a record in the Asset Register.",
            "expense": "Records the cost in an expense category and credits the owner’s equity account.",
        }}
        return form("Record Owner Contribution", "assets.owner_contribution",
            [field("treatment", "How to record it", options[0]["value"], kind="choice", options=options, hint=hint)],
            context=context, button="Continue")

    treatment = values["treatment"]
    if treatment == "asset":
        return action_record(session, {}, {**context, "activity": "contribution"})

    if treatment == "tracked":
        return tracked_property.action_acquire(session, {}, {**context, "method": "contribution", "contribution": True})

    if treatment == "expense":
        return action_owner_expense(session, {}, {**context, "contribution": True})

    if treatment == "cash":
        return action_cash(session, {}, context)

    raise ValueError("Choose how to record the contribution.")


def action_record(session, values, context):
    activity = context.get("activity")
    if not activity and values:
        return action_record(session, {}, {**context, "activity": values["activity"]})

    personal = not session.service.business.name()
    titles = PERSONAL_ASSET_ACTIVITIES if personal else ASSET_ACTIVITIES
    if not activity:
        options = [choice(key, label) for key, label in titles.items()]
        return form("Record Asset Activity", "assets.record",
            [field("activity", "Activity", "purchase", kind="choice", options=options)], context=context,
            button="Continue")

    if activity not in titles:
        raise ValueError("Choose an asset activity.")

    if not values:
        settlement_types = {"purchase": ASSET_PURCHASE_ACCOUNT_TYPES, "sale": CASH_ACCOUNT_TYPES}.get(activity, ())
        asset_types = ASSET_ACCOUNT_TYPES
        if activity in {"depreciation", "amortization"}:
            asset_types = (INTANGIBLE_ASSET,) if activity == "amortization" else (TANGIBLE_ASSET,)

        accounts = session.service.active_ordinary_accounts((*asset_types, *settlement_types))
        eligible = [item for item in accounts if item["account_type"] in asset_types]

        if not eligible:
            raise ValueError("Create an active account with a matching noncash asset type in Accounts → New Account.")

        selected = next((item["id"] for item in eligible if item["id"] == context.get("account")), eligible[0]["id"])
        amount_labels = {
            "purchase": "Purchase price",
            "contribution": "Book value to add" if personal else "Contribution value for the books",
            "depreciation": "Depreciation amount", "amortization": "Amortization amount",
            "sale": "Sale proceeds", "write_off": "Book value to write off (blank uses full balance)",
            "owner_draw": "Book value to remove (blank uses full balance)" if personal
            else "Book value to withdraw (blank uses full balance)",
        }
        fields = [
            field("asset", "Asset account", str(selected), kind="choice",
                options=[choice(item["id"], item["name"]) for item in eligible]),
            field("date", "Date", str(date.today()), kind="date"),
            field("amount", amount_labels[activity]),
        ]
        if not personal and activity in {"contribution", "owner_draw"}:
            fields.append(equity_field(session.service.business, context.get("equity")))

        if settlement_types:
            funds = [choice(item["id"], item["name"]) for item in accounts if item["account_type"] in settlement_types]
            if not funds:
                raise ValueError("Add an eligible account for the purchase payment or sale proceeds first.")

            title = "Pay from" if activity == "purchase" else "Deposit proceeds to"
            fields.append(field("settlement", title, "", kind="choice", options=[choice("", "Choose account"), *funds]))

        if activity == "sale":
            fields.append(field("carrying_value", "Book value sold (blank uses full balance)"))

        fields.extend([field("payee", "Payee or description (optional)"), field("memo", "Memo")])
        if activity in {"purchase", "contribution"}:
            fields.extend(valuation_fields())

        fields.append(field("receipt", "Supporting document (optional)", kind="open"))
        title = titles[activity]
        if not personal or activity not in PERSONAL_ASSET_DESCRIPTIONS:
            title = f"Record {title}"

        return form(title, "assets.record", fields, context={"activity": activity})

    selected = int(values["asset"])
    payee = values.get("payee", "")
    if personal and not payee.strip():
        payee = PERSONAL_ASSET_DESCRIPTIONS.get(activity, "")

    with session.edit():
        session.service.assets.record(selected, day(values["date"]), activity, optional_amount(values["amount"]),
            settlement_account_id=int(values["settlement"]) if values.get("settlement") else None,
            carrying_value=optional_amount(values.get("carrying_value", "")), payee=payee,
            memo=values.get("memo", ""), valuation=valuation_from(values),
            receipt=Path(values["receipt"]) if values.get("receipt") else None,
            equity_id=int(values["equity"]) if values.get("equity") else None)

    return session.dashboard({"account": selected})


def action_details(session, values, context):
    version = session.version() if not values else None
    selected = transaction(session, context)
    assets = session.service.assets
    if not values:
        entry = assets.details(selected.id)
        if entry is None:
            raise ValueError("Select a transaction recorded through Record Asset Activity or Record Owner Contribution.")

        personal = not session.service.business.name()
        titles = PERSONAL_ASSET_ACTIVITIES if personal else ASSET_ACTIVITIES
        contribution_label = "Book value added" if personal else "Contribution value"
        label = {"purchase": "Capitalized purchase price", "contribution": contribution_label}.get(
            entry.activity, "Change in book value")
        detail = (
            f"{titles[entry.activity]} · {session.service.get_account(entry.account_id).name}\n"
            f"{label} {cents_to_dollars(entry.book_value_change)}\n"
            f"Posted book value through this entry {cents_to_dollars(entry.posted_book_value)}"
        )
        return form("Asset Transaction Details", "assets.details", valuation_fields(entry.valuation), detail=detail,
            context={"transaction": selected.id, "account": selected.account_id, "edit_version": version})

    with session.edit(expected_version=context.get("edit_version")):
        assets.set_valuation(selected.id, valuation_from(values))
