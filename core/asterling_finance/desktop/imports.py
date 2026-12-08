from dataclasses import dataclass
from dataclasses import field as attribute
from pathlib import Path

from ..models import ACCOUNT_TYPES, cents_to_dollars, dollars_to_cents
from ..transaction_import import (CSV_DATE_ORDERS, CSVDateOrderRequired, ImportDocument, ImportPreview,
    parse_import_documents)
from .ledger import account_id, account_options
from .views import choice, field, form, labels, notice, table

IMPORT_ACCOUNT_TYPES = {"CHECKING": "Checking", "SAVINGS": "Savings", "MONEYMRKT": "Savings", "CD": "Savings",
    "CREDITCARD": "Credit Card", "CREDITLINE": "Other", "LOAN": "Loan"}


@dataclass
class ImportSelection:
    account: int | None
    account_values: tuple
    categories: dict = attribute(default_factory=dict)
    labels: dict = attribute(default_factory=dict)
    matches: list = attribute(default_factory=list)
    adjustment: bool = False
    apply: bool = False
    expected_entries: tuple = ()
    expected_difference: int | None = None
    destination_confirmed: bool = False


@dataclass
class ImportPlan:
    documents: tuple[ImportDocument, ...]
    selected: int | None
    initialize: bool
    csv_date_order: str | None = None
    selections: list[ImportSelection] = attribute(default_factory=list)
    selection: ImportSelection | None = None
    preview: ImportPreview | None = None
    pending_matches: list[tuple[str, str]] = attribute(default_factory=list)

    @property
    def document(self) -> ImportDocument:
        if len(self.selections) == len(self.documents):
            raise ValueError("Every statement in this file has already been reviewed.")

        return self.documents[len(self.selections)]

    def needs_destination_confirmation(self, account_id: int | None, preview: ImportPreview) -> bool:
        return account_id is not None and not self.initialize and preview.destination_match is None


def action_file(session, values, context):
    if not values:
        return form("Import Transactions", "imports.file", [field("path", "QFX, OFX, QBO, or CSV file", kind="open")],
            context=context, button="Open")

    path = values["path"]
    try:
        documents = parse_import_documents(path)
    except CSVDateOrderRequired as exc:
        return form(
            "Choose CSV Date Order",
            "imports.csv_dates",
            [
                field(
                    "date_order",
                    "Date order",
                    kind="choice",
                    options=[
                        choice("", "Choose date order"),
                        *(choice(order, f"{label} · {exc.interpretations[order]}") for order,
                            label in CSV_DATE_ORDERS.items()),
                    ],
                )
            ],
            detail=f"{Path(path).name} contains the date {exc.value}. Choose how to read it and review the dates before "
            "importing.",
            context={**context, "path": path},
            button="Continue",
        )

    return start_import(session, documents, context)


def action_csv_dates(session, values, context):
    order = values.get("date_order")
    if order not in CSV_DATE_ORDERS:
        raise ValueError("Choose Month first or Day first for this CSV file.")

    documents = parse_import_documents(context["path"], csv_date_order=order)
    return start_import(session, documents, context, csv_date_order=order)


def start_import(session, documents, context, *, csv_date_order=None):
    session.import_plan = ImportPlan(documents, context.get("account"), context.get("initialize", False),
        csv_date_order=csv_date_order)
    if session.import_plan.initialize:
        if len(documents) != 1:
            raise ValueError("Choose a statement containing one account for opening history.")

        account = session.service.get_account(account_id(context))
        return action_destination(session, {"account": str(account.id)}, {})

    return action_destination(session, {}, {})


def current_plan(session):
    if not session.import_plan:
        raise ValueError("Open a transaction file first.")

    return session.import_plan


def action_destination(session, values, context):
    plan = current_plan(session)
    document = plan.document
    used = {item.account for item in plan.selections}
    available = {item.id: item for item in session.service.list_accounts() if item.id not in used}
    if not values:
        mapped = session.service.suggest_import_account(document)
        if mapped is None and len(plan.documents) == 1:
            mapped = plan.selected

        options = [choice("", "Create a new account"), *(choice(item.id, item.name) for item in available.values())]
        name = document.institution or Path(document.source_name).stem
        if document.account_mask_complete and (ending := document.bank_account_ending):
            name += f" ••••{ending}"

        return form(
            "Import Destination",
            "imports.destination",
            [
                field("account", "Account", str(mapped) if mapped in available else "", kind="choice", options=options),
                field("name", "New account name", name),
                field("type", "New account type", IMPORT_ACCOUNT_TYPES.get(document.account_type, "Checking"),
                    kind="choice", options=ACCOUNT_TYPES),
                field("opening", "New account opening balance", "0"),
            ],
            detail=f"{document.source_name} · Statement {len(plan.selections) + 1} of {len(plan.documents)} · "
            f"{len(document.transactions)} entries",
            button="Preview",
        )

    chosen = values["account"]
    account = int(chosen) if chosen else None
    arguments = ()
    if account is None:
        name = values["name"].strip()
        if not name:
            raise ValueError("Enter a name for the new account.")

        reserved = {item.name.casefold() for item in session.service.list_accounts(True)}
        reserved.update(p.account_values[0].casefold() for p in plan.selections if p.account is None)
        if name.casefold() in reserved:
            raise ValueError("Each account needs a unique name.")

        arguments = (name, values["type"], dollars_to_cents(values["opening"]))
        connection = session.database.connection
        with connection.atomic():
            connection.execute("SAVEPOINT import_preview")
            try:
                temporary = session.service.add_account(*arguments)
                preview = session.service.preview_import(temporary, document)
            finally:
                connection.execute("ROLLBACK TO import_preview")
                connection.execute("RELEASE import_preview")
    else:
        destination = available.get(account)
        if destination is None:
            raise ValueError("Select an available destination account.")

        name = destination.name
        preview = session.service.preview_import(account, document)

    plan.selection = ImportSelection(account, arguments)
    plan.preview = preview
    plan.pending_matches.clear()
    rows = [
        (row.transaction.date, row.transaction.payee, cents_to_dollars(row.transaction.amount), row.category,
            ", ".join(row.labels), "Duplicate" if row.duplicate else "New", row.transaction.memo)
        for row in preview.rows
    ]
    edits = [
        dict(key=row.transaction.external_id, date=str(row.transaction.date), payee=row.transaction.payee,
            amount=cents_to_dollars(row.transaction.amount), category=row.category, labels=", ".join(row.labels))
        for row in preview.rows
        if not row.duplicate
    ]
    fields = []
    needs_confirmation = plan.needs_destination_confirmation(account, preview)
    if needs_confirmation:
        fields.append(field("confirm_account", f"I checked that this file belongs to {name}", False, kind="toggle"))

    fields.append(
        field("entries", "Categories and labels", edits, kind="import", options=session.service.list_categories())
    )
    if preview.reconciliation_difference and not plan.initialize:
        fields.append(
            field("adjust", f"Add balance adjustment of {cents_to_dollars(preview.reconciliation_difference)}", False,
                kind="toggle")
        )

    fields.append(field("apply", "Apply categories and labels to similar entries", False, kind="toggle"))
    detail = (
        f"{preview.imported_count} new · {preview.duplicate_count} duplicates · "
        f"Projected balance {cents_to_dollars(preview.projected_balance)} · Destination {name}"
    )
    if preview.destination_match:
        detail += f" · {preview.destination_match}"
    elif needs_confirmation:
        detail += " · The file could not be matched to this account"

    if plan.csv_date_order:
        detail += f" · CSV date order {CSV_DATE_ORDERS[plan.csv_date_order].lower()}"

    if plan.initialize and document.ledger_balance is not None:
        detail += " · Opening balance will be inferred from the statement"

    return form("Import Preview", "imports.review", fields, detail=detail, button="Continue",
        table=table(("Date", "Payee", "Amount", "Category", "Labels", "Status", "Memo"), rows))


def action_review(session, values, context):
    plan = current_plan(session)
    selected = plan.selection
    preview = plan.preview
    if selected is None or preview is None:
        raise ValueError("Preview the statement before reviewing its entries.")

    if plan.needs_destination_confirmation(selected.account, preview):
        if values.get("confirm_account") is not True:
            raise ValueError("Confirm that the file belongs to the selected destination account.")

        selected.destination_confirmed = True

    entries = values["entries"]
    if any(not row["category"].strip() for row in entries):
        raise ValueError("Choose a category for every new transaction.")

    selected.categories = {row["key"]: row["category"].strip() for row in entries}
    selected.labels = {row["key"]: labels(row["labels"]) for row in entries}
    selected.adjustment = values.get("adjust", False)
    selected.apply = values.get("apply", False)
    selected.expected_entries = tuple(row.transaction.external_id for row in preview.rows if not row.duplicate)
    selected.expected_difference = preview.reconciliation_difference
    seen = set()
    matches = []
    for row in preview.rows:
        payee = row.transaction.payee
        if row.duplicate or payee in seen:
            continue

        seen.add(payee)
        match = session.service.probable_payee_match(payee)
        if match:
            matches.append((match.incoming_payee, match.candidate_payee))

    if matches:
        plan.pending_matches = matches
        return form(
            "Review Payee Matches",
            "imports.matches",
            [
                field(
                    str(index),
                    f"{incoming} → {candidate}",
                    "",
                    kind="choice",
                    options=[choice("", "Decide later"), choice("yes", "Use existing payee"),
                        choice("no", "Keep separate")],
                )
                for index, (incoming, candidate) in enumerate(matches)
            ],
            button="Continue",
        )

    return finish_selection(session)


def action_matches(session, values, context):
    plan = current_plan(session)
    if plan.selection is None or not plan.pending_matches:
        raise ValueError("Review the statement before confirming payee matches.")

    plan.selection.matches = [(incoming, candidate, values[str(index)] == "yes") for index,
        (incoming, candidate) in enumerate(plan.pending_matches) if values[str(index)]]
    return finish_selection(session)


def finish_selection(session):
    plan = current_plan(session)
    if plan.selection is None:
        raise ValueError("Preview the statement before confirming it.")

    plan.selections.append(plan.selection)
    plan.selection = plan.preview = None
    plan.pending_matches.clear()
    if len(plan.selections) < len(plan.documents):
        return action_destination(session, {}, {})

    return form("Import Transactions", "imports.commit", button="Import",
        detail=f"Import the reviewed activity from {len(plan.documents)} statement(s)?")


def action_commit(session, values, context):
    plan = current_plan(session)
    if len(plan.selections) != len(plan.documents):
        raise ValueError("Review every statement before importing.")

    service = session.service
    results = []
    selected_account = None
    single_statement = len(plan.documents) == 1
    with session.database.connection.atomic():
        destinations = []
        for selected, document in zip(plan.selections, plan.documents):
            selected_account = selected.account
            if selected_account is None:
                selected_account = service.add_account(*selected.account_values)

            account = service.get_account(selected_account)
            if account.is_archived:
                raise ValueError(f"{account.name} is archived. Choose an active destination for the import.")

            preview = service.preview_import(selected_account, document)
            if plan.needs_destination_confirmation(selected.account, preview) and not selected.destination_confirmed:
                raise ValueError(
                    "The destination could not be verified again. Reopen the file and confirm the account."
                )

            actual = tuple(row.transaction.external_id for row in preview.rows if not row.duplicate)
            if actual != selected.expected_entries or (
                selected.adjustment and preview.reconciliation_difference != selected.expected_difference
            ):
                raise ValueError("The ledger changed after preview. Reopen the file to review the updated import.")

            # Earlier statements and payee decisions can affect matches in the next preview.
            destinations.append((account, preview if single_statement and not selected.matches else None))

        for selected, document, (account, preview) in zip(plan.selections, plan.documents, destinations):
            selected_account = account.id
            for incoming, candidate, decision in selected.matches:
                service.remember_payee_match(incoming, candidate, decision)

            if preview is None:
                preview = service.preview_import(selected_account, document)

            if selected.adjustment and preview.reconciliation_difference != selected.expected_difference:
                raise ValueError("The adjustment changed during import. Reopen the file and review the balance.")

            if not preview.imported_count and not selected.adjustment:
                results.append((account.name, 0, preview.duplicate_count, None))
                continue

            if plan.initialize:
                _, result = service.initialize_account_from_import(selected_account, document, selected.categories,
                    selected.labels)
            else:
                result = service.commit_import(selected_account, document, selected.categories, selected.labels,
                    add_balance_adjustment=selected.adjustment)

            if selected.apply:
                changes = {}
                for row in preview.rows:
                    if row.duplicate or not row.transaction.amount:
                        continue

                    source = row.transaction
                    payee = service.resolved_payee_name(source.payee)
                    category = selected.categories.get(source.external_id, row.category)
                    if category.casefold() in {"transfer", "balance adjustment"}:
                        continue

                    changes[payee, -1 if source.amount < 0 else 1] = (category,
                        selected.labels.get(source.external_id, row.labels))

                for (payee, direction), (category, assigned_labels) in changes.items():
                    service.apply_category_to_payee_direction(payee, direction, category)
                    service.apply_labels_to_payee_direction(payee, direction, assigned_labels)

            results.append((account.name, result.imported_count, result.duplicate_count, result.batch_id))

        batches = [item[-1] for item in results if item[-1] is not None]
        for batch in batches:
            service.link_mapped_imported_transfers(batch)

    session.discard_undo()
    session.import_plan = None
    detail = "\n".join(f"{name}: {new} imported · {duplicates} duplicates" for name, new, duplicates, _ in results)
    response = notice("Import Complete", detail, refresh=True, account=selected_account)
    if any(service.reviewable_imported_transfers(batch) for batch in batches):
        response["buttons"] = [
            {"title": "Review Transfers", "action": "imports.transfers", "context": {"batches": batches, "skipped": []}}
        ]

    return response


def action_transfers(session, values, context):
    service = session.service
    skipped = context["skipped"]
    if values:
        transaction = context["transaction"]
        target = values["destination"]
        if target == "ignore":
            with session.edit():
                service.ignore_imported_transfer_identifier(transaction)
        elif target == "skip":
            skipped = [*skipped, transaction]
        else:
            with session.edit():
                service.link_imported_transfer(transaction, int(target))
                for batch in context["batches"]:
                    service.link_mapped_imported_transfers(batch)

    for batch in context["batches"]:
        for item in service.reviewable_imported_transfers(batch):
            if item.id not in skipped:
                return form(
                    "Review Imported Transfer",
                    "imports.transfers",
                    [
                        field(
                            "destination",
                            "Other account",
                            "skip",
                            kind="choice",
                            options=[choice("skip", "Skip this transaction"),
                                choice("ignore", "Ignore this account identifier"),
                                *account_options(session, exclude=item.account_id)],
                        )
                    ],
                    detail=f"{item.date} · {item.payee} · {cents_to_dollars(item.amount)}",
                    button="Continue",
                    context={**context, "transaction": item.id, "skipped": skipped},
                )

    return notice("Transfer Review", "Transfer review complete.", refresh=True)


def action_undo(session, values, context):
    if not values:
        batch = session.service.latest_import_batch(context.get("account"))
        if not batch:
            raise ValueError("There is no import to undo for the selected account.")

        return form("Undo Last Import", "imports.undo", button="Undo", context={"batch": batch.id},
            detail=f"Remove the transactions from {batch.source_name}, imported {batch.created_at}?")

    backup = session.database.create_safety_backup("undo-import")
    count = session.service.rollback_import_batch(context["batch"])
    session.discard_undo()
    return notice("Import Undone", f"Removed {count} transactions.\nSafety backup: {backup}", refresh=True)
