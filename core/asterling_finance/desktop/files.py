import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from unicodedata import normalize

from ..database import DEFAULT_DATABASE
from .views import choice, date_fields, dates, destination_path, field, form, notice, private_output

OTHER_DATABASE_LABEL = "Other…"


def _database_label_key(label):
    return normalize("NFKC", label).strip().casefold()


def action_open(session, values, context):
    if not values:
        paths = session.known_databases()
        fields = [field("path", "Database", kind="open")]
        if paths:
            keys = [_database_label_key(path.stem) for path in paths]
            names = Counter([*keys, "", _database_label_key(OTHER_DATABASE_LABEL)])
            options = [choice(path, path.stem if names[key] == 1 else str(path)) for path, key in zip(paths, keys)]
            options.append(choice("", OTHER_DATABASE_LABEL))
            selected = "" if session.database and session.database.path not in paths else str(paths[0])
            fields = [
                field("database", "Database", selected, kind="choice", options=options),
                field("path", "Database file", kind="open", visible_when="database", visible_value=""),
            ]

        return form("Open Database", "files.open", fields, button="Open")

    path = values.get("database") or values.get("path")
    if not path:
        raise ValueError("Choose a database file.")

    session.open(path, remember=True)
    return session.dashboard({})


def action_new(session, values, context):
    if not values:
        suggested = "" if DEFAULT_DATABASE.exists() or DEFAULT_DATABASE.is_symlink() else str(DEFAULT_DATABASE)
        fields = [
            field("path", "Database location", suggested, kind="save"),
            field("business", "Set up business bookkeeping", False, kind="toggle",
                hint="Adds standard business categories. You can also set this up later under Manage → Business Setup."),
            field("name", "Business name", visible_when="business"),
        ]
        return form("New Database", "files.new", fields, button="Create")

    business = values.get("business", False)
    name = values.get("name", "").strip() if business else ""
    if business and not name:
        raise ValueError("Enter a business name.")

    if not values["path"]:
        raise ValueError("Choose a database location.")

    session.open(values["path"], create=True, business_name=name, remember=True)
    return session.dashboard({})


def action_startup(session, values, context):
    if not values:
        preferred = session.startup_database()
        fields = [
            field("specific", "Always open a specific database", preferred is not None, kind="toggle"),
            field("path", "Database", str(preferred or ""), kind="open", visible_when="specific"),
        ]
        return form("Startup Database", "files.startup", fields,
            detail="ASterling opens the last database you used by default.")

    session.set_startup_database(values.get("path", "") if values.get("specific") else None)
    return notice("Startup Database", "Your preference will take effect the next time ASterling opens.")


def action_copy(session, values, context):
    switch = context.get("switch", False)
    title = "Save As" if switch else "Back Up Database"
    if not values:
        name = f"{session.database.path.stem}{'-copy' if switch else '-backup'}.db"
        return form(title, "files.copy", [field("path", "Destination", name, kind="save")], context={"switch": switch},
            button="Save")

    target = destination_path(values["path"], session.database.path)
    if switch:
        session.check_book_location(target)

    session.check_database_destination(target)
    target = session.database.backup_to(target)
    if switch:
        session.open(target, remember=True)
        return session.dashboard({})

    return notice(title, f"Backup saved to {target}.")


@contextmanager
def _exclusive_restore(connection):
    # SQLite backup requires an idle destination. Exclusive locking mode keeps
    # writers out across the version check, backup, replacement and history merge.
    connection.execute("PRAGMA locking_mode = EXCLUSIVE")
    try:
        try:
            connection.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc):
                raise ValueError("Close other windows using this database and try again.") from exc

            raise

        connection.commit()
        yield
    finally:
        connection.execute("PRAGMA locking_mode = NORMAL")

        # SQLite releases the retained lock at the next database access.
        connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()


def action_restore(session, values, context):
    if not values:
        return form("Restore Database", "files.restore", [field("path", "Backup", kind="open")],
            detail="The current books will be saved to a safety backup first.", button="Restore")

    source = session.check_book_location(values["path"])
    with _exclusive_restore(session.database.connection):
        backup = session.restore_book(source)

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

    with _exclusive_restore(session.database.connection):
        _undo(session)


def _undo(session):
    if session.undo_version != session.version():
        session.discard_undo()
        raise ValueError("Another connection changed the database since this edit.")

    # Ordinary Undo restores a snapshot. Preserve the accounting history of
    # the reverted edit and identify it as undone in the restored book.
    backup = session.restore_book(session.undo_path)
    if session.service.business.name():
        connection = session.database.connection
        with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as previous, connection.atomic():
            last = connection.execute("SELECT COALESCE(MAX(id),0) FROM accounting_change_history").fetchone()[0]
            history = previous.execute("SELECT * FROM accounting_change_history WHERE id > ? ORDER BY id", (last,))
            connection.executemany("INSERT INTO accounting_change_history VALUES (?,?,?,?,?,?,?)", history)
            through = connection.execute("SELECT COALESCE(MAX(id),0) FROM accounting_change_history").fetchone()[0]
            if through > last:
                connection.execute("""INSERT INTO accounting_change_history(action,entity,entity_id,details)
                    VALUES ('UNDO','history',?,?)""", (str(through), f"Undid changes {last + 1} through {through}"))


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
