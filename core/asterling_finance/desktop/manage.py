from datetime import date
from pathlib import Path

from .. import prepaid_expenses
from ..business import BUSINESS_CATEGORY_ROLES, OWNER_EXPENSE_ROLES
from ..error_reporting import close_logging, configure_logging
from ..local_data import (LogRetention, clear_generated_local_data, load_log_retention, local_data_summary,
    save_log_retention)
from ..models import cents_to_dollars, dollars_to_cents
from .budgets import action_budget_limit, action_budget_remove, action_monthly_budget
from .equity import equity_field
from .views import choice, day, field, form, labels, notice, table


def action_new_classification(session, values, context):
    kind = context["kind"]
    if not values:
        return form(f"New {kind.title()}", "manage.new_classification", [field("name", "Name")], context={"kind": kind})

    with session.edit():
        if kind == "category":
            session.service.add_category(values["name"])
        else:
            session.service.add_label(values["name"])


def action_classifications(session, values, context):
    summaries = session.service.classification_summaries()
    if not summaries:
        raise ValueError("There are no categories or labels to manage.")

    if not values:
        inventory = table(
            ("Kind", "Name", "Transactions", "Possible Duplicate"),
            (
                (item.kind.title(), item.name, item.transaction_count, item.possible_duplicate or "")
                for item in summaries
            ),
        )
        return form(
            "Categories & Labels",
            "manage.classifications",
            [
                field(
                    "source",
                    "Classification",
                    "",
                    kind="choice",
                    options=[choice("", "Choose…"),
                        *(choice(i, f"{item.kind.title()} · {item.name}") for i, item in enumerate(summaries))],
                ),
                field(
                    "operation",
                    "Action",
                    "rename",
                    kind="choice",
                    options=[choice("rename", "Rename"), choice("merge", "Merge into another"),
                        choice("delete", "Delete unused")],
                ),
            ],
            table=inventory,
            context={"sources": [(item.kind, item.name) for item in summaries]},
            button="Continue",
        )

    if not values["source"]:
        raise ValueError("Choose a category or label.")

    kind, name = context["sources"][int(values["source"])]
    operation = values["operation"]
    if operation == "rename":
        fields = [field("target", "New name", name)]
    elif operation == "merge":
        names = [item.name for item in summaries if item.kind == kind and item.name != name]
        fields = [field("target", "Merge into", "", kind="choice", options=[choice("", "Choose…"), *names])]
    else:
        fields = []

    return form(f"{operation.title()} {kind.title()}", "manage.change_classification", fields, detail=name,
        context={"kind": kind, "name": name, "operation": operation}, button=operation.title())


def action_change_classification(session, values, context):
    kind, name, operation = context["kind"], context["name"], context["operation"]
    with session.edit():
        if operation == "rename":
            session.service.rename_classification(kind, name, values["target"])
        elif operation == "merge":
            session.service.merge_classifications(kind, name, values["target"])
        else:
            session.service.delete_classification(kind, name)

    return action_classifications(session, {}, {}) if session.service.classification_summaries() else None


def action_payees(session, values, context):
    payees = session.service.payee_summaries()
    if not payees:
        raise ValueError("There are no payees to manage.")

    if not values:
        inventory = table(("Payee", "Transactions"), ((item.name, item.transaction_count) for item in payees))
        return form(
            "Manage Payees",
            "manage.payees",
            [
                field("source", "Payee", "", kind="choice", options=[choice("", "Choose…"), *(p.name for p in payees)]),
                field(
                    "operation",
                    "Action",
                    "rename",
                    kind="choice",
                    options=[choice("rename", "Rename"), choice("merge", "Merge into another"),
                        choice("delete", "Delete unused")],
                ),
            ],
            table=inventory,
            button="Continue",
        )

    name, operation = values["source"], values["operation"]
    if not name:
        raise ValueError("Choose a payee.")

    fields = []
    if operation == "rename":
        fields = [field("target", "New name", name)]
    elif operation == "merge":
        fields = [
            field("target", "Merge into", "", kind="choice",
                options=[choice("", "Choose…"), *(p.name for p in payees if p.name != name)])
        ]

    return form(f"{operation.title()} Payee", "manage.change_payee", fields, detail=name,
        context={"name": name, "operation": operation}, button=operation.title())


def action_change_payee(session, values, context):
    name, operation = context["name"], context["operation"]
    with session.edit():
        if operation == "rename":
            session.service.rename_payee(name, values["target"])
        elif operation == "merge":
            session.service.merge_payees(name, values["target"])
        else:
            session.service.delete_unused_payee(name)

    return action_payees(session, {}, {}) if session.service.payee_summaries() else None


def action_forget_payee(session, values, context):
    decisions = session.service.payee_match_decisions()
    if not values:
        if not decisions:
            raise ValueError("There are no saved payee match decisions.")

        return form(
            "Forget a Payee Match Decision",
            "manage.forget_payee",
            [
                field(
                    "decision",
                    "Decision",
                    "0",
                    kind="choice",
                    options=[
                        choice(i,
                            f"{p.incoming_payee} → {p.candidate_payee} ({'accepted' if p.matches else 'rejected'})")
                        for i, p in enumerate(decisions)
                    ],
                )
            ],
            context={"decisions": [(p.incoming_payee, p.candidate_payee) for p in decisions]},
            button="Forget",
        )

    with session.edit():
        session.service.forget_payee_match(*context["decisions"][int(values["decision"])])


def action_rule(session, values, context):
    removing = context.get("remove", False)
    if not values:
        if removing:
            rules = session.service.list_rules()
            if not rules:
                raise ValueError("There are no saved transaction rules.")

            return form(
                "Delete Transaction Rule",
                "manage.rule",
                [
                    field(
                        "rule",
                        "Rule",
                        str(rules[0].id),
                        kind="choice",
                        options=[
                            choice(
                                r.id,
                                f"{r.match_text} → "
                                + ", ".join(
                                    filter(
                                        None,
                                        [r.replacement_payee, r.category, *r.added_labels,
                                            *(f"Remove {label}" for label in r.removed_labels)],
                                    )
                                ),
                            )
                            for r in rules
                        ],
                    )
                ],
                context={"remove": True},
                button="Delete",
            )

        return form(
            "Add Transaction Rule",
            "manage.rule",
            [
                field("match", "Payee contains"),
                field("payee", "Replacement payee"),
                field("category", "Category", kind="suggest",
                    options=session.service.list_categories(include_system=False)),
                field("add", "Add labels (comma separated)"),
                field("remove", "Remove labels (comma separated)"),
            ],
        )

    with session.edit():
        if removing:
            session.service.delete_rule(int(values["rule"]))
        else:
            session.service.add_rule(values["match"], values["payee"], values["category"],
                add_labels=labels(values["add"]), remove_labels=labels(values["remove"]))


def action_duplicates(session, values, context):
    if not values:
        candidates = session.service.duplicate_candidates()
        if not candidates:
            return notice("Duplicate Review", "There are no remaining possible duplicates.", refresh=True)

        kind, first, second = candidates[0]
        names = {item.id: item.name for item in session.service.list_accounts(True)}
        items = (first, second)
        return form(
            "Review Possible Duplicates",
            "manage.duplicates",
            [
                field(
                    "operation",
                    "Action",
                    "",
                    kind="choice",
                    options=[choice("", "Choose…"), choice("first", "Keep first, merge second"),
                        choice("second", "Keep second, merge first"), choice("ignore", "Mark as separate transactions")
                    ],
                )
            ],
            detail=f"{len(candidates)} possible pair(s) · {kind}",
            context={"first": first.id, "second": second.id},
            table=table(
                ("Date", "Account", "Payee", "Amount", "Category", "Memo"),
                (
                    (item.date, names[item.account_id], item.payee, cents_to_dollars(item.amount),
                        item.display_category, item.memo)
                    for item in items
                ),
            ),
            button="Continue",
        )

    first, second = context["first"], context["second"]
    operation = values["operation"]
    if not operation:
        raise ValueError("Choose how to handle this pair.")

    with session.edit():
        if operation == "ignore":
            session.service.ignore_duplicate(first, second)
        else:
            session.service.merge_duplicate(first, second) if operation == "first" else session.service.merge_duplicate(
                second, first)

    return action_duplicates(session, {}, {})


def action_verify_transfers(session, values, context):
    if not values:
        return form("Verify Transfer Links", "manage.verify_transfers", button="Verify",
            detail="Create a safety backup, repair transfer links where possible, and report ambiguous entries.")

    result = session.service.verify_and_repair_transfer_links()
    session.discard_undo()
    return notice(
        "Transfer Verification",
        f"Checked {result.linked_pairs_checked} pairs. Repaired {result.existing_pairs_repaired}, "
        f"linked {result.newly_linked_pairs}, and unlinked {result.malformed_entries_unlinked}. "
        f"{result.missing_entries} missing and {result.ambiguous_entries} ambiguous.\n"
        f"Safety backup: {result.backup_path}",
        refresh=True,
    )


def action_business(session, values, context):
    business = session.service.business
    if not values:
        name, default_report = business.settings()
        return form(
            "Business Setup",
            "manage.business",
            [
                field("name", "Business name", name or ""),
                field("seed", "Add standard business categories", not name, kind="toggle"),
                field("default", "Set a keyboard shortcut for Profit & Loss",
                    default_report if name else True, kind="toggle"),
            ],
        )

    with session.edit():
        business.configure(values["name"], seed_categories=values["seed"], default_report=values["default"])


def action_roles(session, values, context):
    business = session.service.business
    business.require_configured()

    if not values:
        roles = [choice(key or "", name) for key, name in BUSINESS_CATEGORY_ROLES.items()]
        return form(
            "Business Category Roles",
            "manage.roles",
            [field(str(key), name, role or "", kind="choice", options=roles) for key, name,
                role in business.category_roles() if name.casefold() != "loan principal"],
            detail="Roles affect all dates. Unassigned, Tax Review and unresolved activity are excluded from profit. "
                "Use Other Income or Other Expense for amounts outside operations.",
        )

    with session.edit():
        business.set_category_roles({int(key): value or None for key, value in values.items() if key != "_confirmed"})


def action_marketplace(session, values, context):
    session.service.business.require_configured()

    if not values:
        return form("Add Marketplace Clearing Account", "manage.marketplace", [field("name", "Marketplace")])

    with session.edit():
        selected = session.service.business.add_marketplace_account(values["name"])

    return session.dashboard({"account": selected})


def action_owner_expense(session, values, context):
    business = session.service.business
    contribution = context.get("contribution", False)
    business.require_configured()

    roles = {"expense"} if contribution else OWNER_EXPENSE_ROLES
    if not values:
        eligible = [choice(key, name) for key, name, role in business.category_roles() if role in roles]
        if not eligible:
            raise ValueError("Assign the operating expense role to a category first." if contribution
                else "Assign an operating expense or tax review role to a category first.")

        today = str(date.today())
        fields = [
            field("date", "Date", today, kind="date"),
            field("payee", "Vendor or contributor" if contribution else "Vendor"),
            field("amount", "Contribution value expensed" if contribution else "Expense amount"),
            field("category", "Category", eligible[0]["value"], kind="choice", options=eligible),
            field("memo", "Memo"),
        ]
        if not contribution:
            fields.append(field("reimburse", "Owner will be reimbursed", False, kind="toggle"))
            accounts = [choice(key, name) for key, name in prepaid_expenses.eligible_accounts(business).items()
                if name.casefold() != prepaid_expenses.PREPAID_ACCOUNT.casefold()]
            fields.extend([
                field("prepaid", "Spread over a prepaid term", False, kind="toggle"),
                field("coverage_start", "Coverage begins", today, kind="date", visible_when="prepaid"),
                field("coverage_months", "Term in months", "12", visible_when="prepaid"),
                field("prepaid_account", "Prepaid asset account", kind="choice", visible_when="prepaid",
                    options=[choice("", "Prepaid Expenses (create if needed)"), *accounts]),
            ])

        equity = equity_field(business, context.get("equity"))
        if not contribution:
            equity.update(visible_when="reimburse", visible_value=False)

        fields.append(equity)
        fields.append(field("receipt", "Receipt (optional)", kind="open"))
        return form("Record Expensed Owner Contribution" if contribution else "Record Owner-Paid Expense",
            "manage.owner_expense", fields, context={"contribution": True} if contribution else None)

    category_id = int(values["category"])
    paid_on = day(values["date"])
    amount = dollars_to_cents(values["amount"])
    reimburse = not contribution and values["reimburse"]
    receipt = Path(values["receipt"]) if values["receipt"] else None
    equity_id = int(values["equity"]) if values.get("equity") else None
    if not contribution and values.get("prepaid"):
        try:
            months = int(values["coverage_months"])
        except ValueError:
            raise ValueError("Enter a positive whole number of months for the prepaid term.") from None

        start = day(values["coverage_start"])
        account_id = int(values["prepaid_account"]) if values.get("prepaid_account") else None
        with session.edit():
            prepaid_expenses.record_owner_paid(business, paid_on, values["payee"], amount, category_id, values["memo"],
                start=start, months=months, reimburse=reimburse, receipt=receipt, equity_id=equity_id, account_id=account_id)

        return notice("Prepaid Expense Recorded",
            "Use Transactions → Post Prepaid Expenses to review and post allocations as they come due.", refresh=True)

    with session.edit():
        if contribution and not any(key == category_id and role in roles for key, _, role in business.category_roles()):
            raise ValueError("Choose an operating expense category for an expensed contribution.")

        business.record_owner_paid_expense(paid_on, values["payee"], amount, category_id, values["memo"],
            reimburse=reimburse, receipt=receipt, equity_id=equity_id)


def action_post_prepaid_expenses(session, values, context):
    business = session.service.business
    business.require_configured()
    title = "Post Prepaid Expenses"
    if "through" in context:
        with session.edit(asset_revision=context["revision"]):
            count = prepaid_expenses.post_due(business, day(context["through"]))

        detail = "Posted 1 allocation." if count == 1 else f"Posted {count} allocations."
        return notice("Prepaid Expenses Posted", detail, refresh=True)

    if not values:
        return form(title, "manage.post_prepaid_expenses",
            [field("through", "Through", str(date.today()), kind="date")], button="Review")

    through = day(values["through"])
    with business.connection.read_snapshot():
        revision = session.asset_revision()
        due = prepaid_expenses.due(business, through)

    if not due:
        return notice(title, f"No prepaid expense allocations are due through {through}.")

    return form(title, "manage.post_prepaid_expenses",
        detail=f"{cents_to_dollars(sum(row['amount'] for row in due))} due through {through}",
        table=table(("Posting Date", "Vendor", "Category", "Amount", "Purchase"), (
            (row["posting_date"], row["payee"], row["category"], cents_to_dollars(row["amount"]),
                f"#{row['purchase_id']} · {row['memo']}")
            for row in due
        )), context={"through": str(through), "revision": revision}, button="Post")


def action_local_data(session, values, context):
    if not values:
        summary = local_data_summary(active_database=session.database.path)
        return form("Clear Generated Local Data", "manage.local_data", button="Clear",
            detail=f"Remove {summary.files} generated local files ({summary.bytes:,} bytes)?")

    close_logging()
    try:
        clear_generated_local_data(active_database=session.database.path)
    finally:
        configure_logging()

    return notice("Local Data", "Generated local data cleared.")


def action_log_retention(session, values, context):
    if not values:
        settings = load_log_retention()
        return form(
            "Log Retention",
            "manage.log_retention",
            [field("automatic", "Automatically delete older logs", settings.automatic_deletion, kind="toggle"),
                field("days", "Keep logs for this many days", str(settings.days))],
        )

    save_log_retention(LogRetention(values["automatic"], int(values["days"])))
    configure_logging()


def action_about(session, values, context):
    from .. import __version__

    return notice("ASterling Finance", f"Version {__version__}\nLocal finance and small-business bookkeeping.")


def action_manual(session, values, context):
    manual = Path(__file__).parent.parent / "manual.md"
    title, *sections = manual.read_text("utf-8").strip().split("\n## ")
    topics = []
    for section in sections:
        heading, _, body = section.partition("\n")
        topics.append({"title": heading, "body": body.strip()})

    title = title.removeprefix("# ").strip()
    detail = "\n\n".join(f'{topic["title"]}\n\n{topic["body"]}' for topic in topics)
    return {"kind": "text", "title": title, "detail": detail, "topics": topics}
