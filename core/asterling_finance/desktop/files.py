from .views import date_fields, dates, destination_path, field, form, notice, private_output


def action_open(session, values, context):
    if not values:
        return form("Open Database", "files.open", [field("path", "Database", kind="open")], button="Open")

    session.open(values["path"])
    return session.dashboard({})


def action_new(session, values, context):
    business = context.get("business", False)
    if not values:
        fields = [field("path", "Database", "Finance.db", kind="save")]
        if business:
            fields.append(field("name", "Business name"))

        return form("New Business Database" if business else "New Database", "files.new", fields,
            context={"business": business}, button="Create")

    name = values.get("name", "").strip()
    if business and not name:
        raise ValueError("Enter a business name.")

    if not values["path"]:
        raise ValueError("Choose a database location.")

    session.open(values["path"], create=True, business_name=name)
    return session.dashboard({})


def action_copy(session, values, context):
    switch = context.get("switch", False)
    title = "Save As" if switch else "Back Up Database"
    if not values:
        name = f"{session.database.path.stem}{'-copy' if switch else '-backup'}.db"
        return form(title, "files.copy", [field("path", "Destination", name, kind="save")], context={"switch": switch},
            button="Save")

    target = session.database.backup_to(destination_path(values["path"], session.database.path))
    if switch:
        session.open(target)
        return session.dashboard({})

    return notice(title, f"Backup saved to {target}.")


def action_restore(session, values, context):
    if not values:
        return form("Restore Database", "files.restore", [field("path", "Backup", kind="open")],
            detail="The current books will be saved to a safety backup first.", button="Restore")

    backup = session.database.restore_from(values["path"])
    session.discard_undo()
    return notice("Database Restored", f"Safety backup saved to {backup}.", refresh=True)


def action_repair(session, values, context):
    if not values:
        return form("Check & Repair Database", "files.repair", button="Check",
            detail="Create a safety backup, check database integrity, and repair supported inconsistencies.")

    result = session.database.diagnose_and_repair()
    session.discard_undo()
    details = [f"Accounts: {result.account_count} · Transactions: {result.transaction_count}",
        f"Consistency repairs: {result.repaired_count}", f"Foreign-key issues: {result.foreign_key_issues}",
        *(result.integrity_errors or ())]
    if result.backup_path:
        details.append(f"Safety backup: {result.backup_path}")

    return notice("Database Check", "\n".join(details), refresh=True)


def action_undo(session, values, context):
    if session.undo_version is None:
        raise ValueError("There is no ordinary change to undo in this session.")

    if session.undo_version != session.version():
        session.discard_undo()
        raise ValueError("Another connection changed the database since this edit.")

    session.database.restore_from(session.undo_path)
    session.discard_undo()


def action_export(session, values, context):
    mode = context["mode"]
    account = context.get("account")
    if mode != "all" and account is None:
        raise ValueError("Select an account first.")

    extension = "qfx" if mode == "qfx" else "csv"
    if not values:
        return form(f"Export {extension.upper()}", "files.export",
            [*date_fields(), field("path", "Destination", f"Transactions.{extension}", kind="save")],
            context={"mode": mode, "account": account}, button="Export")

    start, end = dates(values)
    destination = destination_path(values["path"], session.database.path)
    with private_output(destination) as output:
        if mode == "qfx":
            count = session.service.export_qfx(output, account, start, end)
        else:
            accounts = [item.id for item in session.service.list_accounts(True)] if mode == "all" else [account]
            count = session.service.export_csv(output, accounts, start, end)

    return notice("Export Complete", f"Exported {count} transactions to {destination}.")
