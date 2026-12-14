from __future__ import annotations

import sqlite3
from contextlib import closing

from asterling_finance.classifications import Classifications
from asterling_finance.database import Database
from tests.unittest_support import make_load_tests, raises


def test_v9_migration_creates_validated_budget_table_and_preserves_backup(tmp_path):
    path = tmp_path / "v9.db"
    with closing(Database(path)) as database:
        with database.connection.atomic():
            database.connection.execute("INSERT INTO categories(name) VALUES ('Migration Test')")
            category = database.connection.execute(
                "SELECT id FROM categories WHERE name='Migration Test'"
            ).fetchone()[0]
            database.connection.execute("DROP TABLE monthly_budgets")
            database.connection.execute("PRAGMA user_version=9")

    Database.validate_existing(path)
    with closing(Database(path, initialize=False)) as migrated:
        assert migrated.schema_version == 10
        assert migrated.connection.execute("PRAGMA table_info(monthly_budgets)").fetchall()
        assert [row[2] for row in migrated.connection.execute(
            "PRAGMA index_info(monthly_budgets_category_month)"
        )] == ["category_id", "month"]
        migrated.connection.execute("INSERT INTO monthly_budgets VALUES ('2026-01', ?, 0)", (category,))
        for month in ("0000-01", "2026-00", "2026-13", "2026-1", "2026-01x"):
            with raises(sqlite3.IntegrityError):
                migrated.connection.execute("INSERT INTO monthly_budgets VALUES (?, ?, 1)", (month, category))
        with raises(sqlite3.IntegrityError):
            migrated.connection.execute("INSERT INTO monthly_budgets VALUES ('2026-02', ?, -1)", (category,))
        with raises(sqlite3.IntegrityError):
            migrated.connection.execute("INSERT INTO monthly_budgets VALUES ('2026-02', 999999, 1)")

    backup, = tmp_path.glob("v9.db.before-upgrade-*.bak")
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone()[0] == 9
        assert not original.execute("SELECT 1 FROM sqlite_master WHERE name='monthly_budgets'").fetchone()


def test_v10_validation_rejects_a_monthly_budget_table_without_its_category_foreign_key(tmp_path):
    path = tmp_path / "damaged.db"
    with closing(Database(path)) as database, database.connection.atomic():
        database.connection.execute("DROP TABLE monthly_budgets")
        database.connection.execute("""CREATE TABLE monthly_budgets (
            month TEXT NOT NULL,
            category_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            PRIMARY KEY (month, category_id)
        )""")

    with raises(sqlite3.DatabaseError, match="monthly budget records"):
        Database.validate_existing(path)


def test_category_rename_merge_and_delete_preserve_monthly_budgets(tmp_path):
    with closing(Database(tmp_path / "categories.db")) as database:
        classifications = Classifications(database)
        classifications.add_category("Budget Source")
        classifications.add_category("Budget Target")
        db = database.connection
        source = db.execute("SELECT id FROM categories WHERE name='Budget Source'").fetchone()[0]
        target = db.execute("SELECT id FROM categories WHERE name='Budget Target'").fetchone()[0]
        with db.atomic():
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-01', ?, 100)", (source,))
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-01', ?, 250)", (target,))
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-02', ?, 300)", (source,))

        classifications.rename_classification("Category", "Budget Target", "Target Renamed")
        target_budget = db.execute(
            "SELECT category_id, amount FROM monthly_budgets WHERE month='2026-01' AND category_id=?",
            (target,),
        ).fetchone()
        assert tuple(target_budget) == (target, 250)
        classifications.merge_classifications("Category", "Budget Source", "Target Renamed")
        assert [tuple(row) for row in db.execute(
            "SELECT month, category_id, amount FROM monthly_budgets ORDER BY month"
        )] == [("2026-01", target, 350), ("2026-02", target, 300)]

        with raises(ValueError, match="2026-01.*Manage.*Monthly Budget"):
            classifications.delete_classification("Category", "Target Renamed")
        with db.atomic():
            db.execute("DELETE FROM monthly_budgets WHERE category_id=?", (target,))
        classifications.delete_classification("Category", "Target Renamed")


def test_budget_merge_overflow_is_friendly_and_atomic(tmp_path):
    with closing(Database(tmp_path / "overflow.db")) as database:
        classifications = Classifications(database)
        classifications.add_category("Overflow Source")
        classifications.add_category("Overflow Target")
        db = database.connection
        source = db.execute("SELECT id FROM categories WHERE name='Overflow Source'").fetchone()[0]
        target = db.execute("SELECT id FROM categories WHERE name='Overflow Target'").fetchone()[0]
        maximum = (1 << 63) - 1
        with db.atomic():
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-01', ?, 50)", (source,))
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-02', ?, 1)", (source,))
            db.execute("INSERT INTO monthly_budgets VALUES ('2026-02', ?, ?)", (target, maximum))

        with raises(ValueError, match="maximum supported amount"):
            classifications.merge_classifications("Category", "Overflow Source", "Overflow Target")
        assert db.execute("SELECT id FROM categories WHERE id=?", (source,)).fetchone()
        assert [tuple(row) for row in db.execute(
            "SELECT month, category_id, amount FROM monthly_budgets ORDER BY month, category_id"
        )] == [("2026-01", source, 50), ("2026-02", source, 1), ("2026-02", target, maximum)]


def test_category_merge_combines_many_months_in_place(tmp_path):
    with closing(Database(tmp_path / "many-months.db")) as database:
        classifications = Classifications(database)
        classifications.add_category("Many Month Source")
        classifications.add_category("Many Month Target")
        db = database.connection
        source = db.execute("SELECT id FROM categories WHERE name='Many Month Source'").fetchone()[0]
        target = db.execute("SELECT id FROM categories WHERE name='Many Month Target'").fetchone()[0]
        months = [f"{year:04d}-{month:02d}" for year in range(2000, 2100) for month in range(1, 13)]
        with db.atomic():
            db.executemany(
                "INSERT INTO monthly_budgets VALUES (?, ?, 300)",
                ((month, source) for month in months),
            )
            db.executemany(
                "INSERT INTO monthly_budgets VALUES (?, ?, 125)",
                ((month, target) for month in months[::2]),
            )

        statements = []
        db.set_trace_callback(statements.append)
        classifications.merge_classifications("Category", "Many Month Source", "Many Month Target")
        db.set_trace_callback(None)
        rows = db.execute(
            "SELECT month, amount FROM monthly_budgets WHERE category_id=? ORDER BY month", (target,)
        ).fetchall()
        budget_inserts = [statement for statement in statements
            if statement.lstrip().upper().startswith("INSERT INTO MONTHLY_BUDGETS")]
        assert len(budget_inserts) == 1
        assert len(rows) == 1_200
        assert [tuple(row) for row in rows[:4]] == [
            (months[0], 425), (months[1], 300), (months[2], 425), (months[3], 300),
        ]
        assert db.execute("SELECT 1 FROM categories WHERE id=?", (source,)).fetchone() is None


load_tests = make_load_tests(globals())
