"""Categories, labels, payee matching, and transaction rules."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Iterable

from .database import SQLITE_INTEGER_MAX
from .models import SYSTEM_CATEGORY_NAMES, TransactionRule, alphabetize_labels

if TYPE_CHECKING:
    from .database import Database, FinanceConnection


# Older personal books contain two preinstalled equity categories. Hide only the original, unused rows.
# Keep this a read-only filter so opening a book or restoring a backup never rewrites classifications.
LEGACY_OWNER_DEFAULTS = """
    SELECT c.id FROM categories c
    WHERE c.id IN (2, 3) AND c.business_role = 'owner_equity' AND c.is_system = 0
      AND c.name COLLATE BINARY = CASE c.id WHEN 2 THEN 'Owner Contributions' ELSE 'Owner Draws' END
      AND NOT EXISTS (SELECT 1 FROM business_settings WHERE id = 1)
      AND NOT EXISTS (SELECT 1 FROM monthly_budgets WHERE category_id = c.id)
      AND NOT EXISTS (SELECT 1 FROM transaction_rules WHERE category_id = c.id)
      AND NOT EXISTS (SELECT 1 FROM transaction_splits WHERE category_id = c.id)
      AND NOT EXISTS (SELECT 1 FROM payees WHERE default_debit_category_id = c.id OR default_credit_category_id = c.id)
      AND NOT EXISTS (SELECT 1 FROM transactions WHERE category_id = c.id)
"""

PAYEE_MATCH_MINIMUM_SCORE = 0.82
PAYEE_MATCH_NOISE_WORDS = frozenset(
    {"ach", "auth", "authorized", "card", "checkcard", "co", "com", "company", "corp", "corporation", "credit", "dbt",
        "debit", "inc", "llc", "ltd", "marketplace", "mktp", "online", "order", "payment", "payments", "pending", "pin",
        "pos", "purchase", "purchases", "pymt", "recurring", "sq", "tst", "transaction", "us", "usa", "visa", "www"}
)
PAYEE_TOKEN_ALIASES = {"amazoncom": "amazon", "amzn": "amazon", "mktplace": "marketplace", "mktplc": "marketplace",
    "mktp": "marketplace", "pmt": "payment", "pymnt": "payment"}


@dataclass(frozen=True)
class ClassificationSummary:
    kind: str
    name: str
    transaction_count: int
    possible_duplicate: str | None = None


@dataclass(frozen=True)
class PayeeSummary:
    name: str
    transaction_count: int


@dataclass(frozen=True)
class PayeeMatchSuggestion:
    incoming_payee: str
    candidate_payee: str
    score: float


@dataclass(frozen=True)
class PayeeMatchDecision:
    incoming_payee: str
    candidate_payee: str
    matches: bool


class Classifications:
    def __init__(self, database: Database):
        self.database = database

    @property
    def connection(self) -> FinanceConnection:
        return self.database.connection

    def list_categories(self, *, include_system: bool = True) -> list[str]:
        query = f"SELECT name FROM categories WHERE id NOT IN ({LEGACY_OWNER_DEFAULTS})"
        parameters = ()
        if not include_system:
            query += " AND is_system = 0 AND name NOT IN (?, ?)"
            parameters = tuple(SYSTEM_CATEGORY_NAMES)

        rows = self.connection.execute(f"{query} ORDER BY name COLLATE NOCASE", parameters)
        return [row[0] for row in rows]

    def add_category(self, name: str) -> None:
        name = name.strip()
        if not name:
            raise ValueError("Category name is required.")

        if self._name_exists("labels", name):
            raise ValueError("A category cannot have the same name as a label.")

        with self.connection:
            # Explicitly adding a hidden default makes it an ordinary personal category.
            self.connection.execute(f"""INSERT INTO categories(name) VALUES (?)
                ON CONFLICT(name) DO UPDATE SET name = excluded.name, business_role = NULL
                WHERE categories.id IN ({LEGACY_OWNER_DEFAULTS})""", (name,))

    def list_labels(self) -> list[str]:
        rows = self.connection.execute("SELECT name FROM labels ORDER BY name COLLATE NOCASE")
        return [row[0] for row in rows]

    def add_label(self, name: str) -> None:
        with self.connection:
            self._label_id(name)

    def classification_summaries(self) -> list[ClassificationSummary]:
        rows = self.connection.execute(
            f"""SELECT 'Category' AS kind, c.name,
                      COUNT(DISTINCT classified.transaction_id) AS transaction_count
               FROM categories c
               LEFT JOIN (
                   SELECT id AS transaction_id, category_id FROM transactions
                   UNION ALL
                   SELECT transaction_id, category_id FROM transaction_splits
               ) classified ON classified.category_id = c.id
               WHERE c.id NOT IN ({LEGACY_OWNER_DEFAULTS})
               GROUP BY c.id
               UNION ALL
               SELECT 'Label', l.name, COUNT(DISTINCT tl.transaction_id)
               FROM labels l
               LEFT JOIN transaction_labels tl ON tl.label_id = l.id
               GROUP BY l.id
               ORDER BY kind, name COLLATE NOCASE"""
        ).fetchall()
        duplicates: dict[tuple[str, str], str] = {}
        names_by_kind = {kind: [row["name"] for row in rows if row["kind"] == kind] for kind in ("Category", "Label")}
        for kind, first, second in self._classification_duplicate_pairs(names_by_kind):
            duplicates[(kind, first.casefold())] = second
            duplicates[(kind, second.casefold())] = first

        return [
            ClassificationSummary(row["kind"], row["name"], row["transaction_count"],
                duplicates.get((row["kind"], row["name"].casefold())))
            for row in rows
        ]

    def possible_classification_duplicates(self) -> list[tuple[str, str, str]]:
        return self._classification_duplicate_pairs({"Category": self.list_categories(), "Label": self.list_labels()})

    @classmethod
    def _classification_duplicate_pairs(cls, names_by_kind: dict[str, list[str]]) -> list[tuple[str, str, str]]:
        pairs = []
        for kind, names in names_by_kind.items():
            for index, first in enumerate(names):
                first_key = cls._classification_match_key(first)
                for second in names[index + 1 :]:
                    second_key = cls._classification_match_key(second)
                    similarity = SequenceMatcher(None, first_key, second_key).ratio()
                    if first_key == second_key or (min(len(first_key), len(second_key)) >= 5 and similarity >= 0.86):
                        pairs.append((kind, first, second))

        return pairs

    def _check_principal_change(self, first: str, second: str) -> None:
        names = {first.strip().casefold(), second.strip().casefold()}
        if len(names) == 2 and "loan principal" in names and self.connection.execute(
            "SELECT 1 FROM business_settings WHERE id=1"
        ).fetchone():
            raise ValueError("Loan Principal is reserved for linking loan payments. Reclassify individual entries instead.")

    def rename_classification(self, kind: str, old_name: str, new_name: str) -> None:
        table = self._classification_table(kind)
        old_name, new_name = old_name.strip(), new_name.strip()
        if not new_name:
            raise ValueError("The new name is required.")

        if table == "categories":
            self._check_principal_change(old_name, new_name)
            if self._category_is_system(old_name):
                raise ValueError("This system category cannot be renamed.")

            if new_name.casefold() in SYSTEM_CATEGORY_NAMES:
                raise ValueError("This name is reserved for a system category.")

            if self._name_exists("labels", new_name):
                raise ValueError("A category cannot have the same name as a label.")
        else:
            self.validate_labels((new_name,))

        with self.connection.atomic():
            cursor = self.connection.execute(
                f"""UPDATE {table} SET name = ?
                    WHERE name = ? COLLATE NOCASE""",
                (new_name, old_name))
            if table == "categories" and cursor.rowcount:
                self.connection.execute("""UPDATE billing_draft_lines SET category=?
                    WHERE category_id=(SELECT id FROM categories WHERE name=? COLLATE NOCASE)""", (new_name, new_name))
                self.connection.execute("UPDATE parties SET default_category=? WHERE default_category=? COLLATE NOCASE",
                    (new_name, old_name))

        if not cursor.rowcount:
            raise ValueError(f"{kind.title()} not found.")

    def merge_classifications(self, kind: str, source: str, target: str) -> None:
        table = self._classification_table(kind)
        with self.connection.atomic():
            source_id = self._existing_named_id(table, source)
            target_id = self._existing_named_id(table, target)
            if source_id == target_id:
                raise ValueError("Choose two different names to merge.")

            if table == "categories":
                self._check_principal_change(source, target)
                if self._category_is_system(source) or self._category_is_system(target):
                    raise ValueError("System categories cannot be merged.")

                roles = dict(
                    self.connection.execute("SELECT id, COALESCE(extra.role, business_role) FROM categories LEFT JOIN category_roles_extra extra ON extra.category_id = categories.id WHERE id IN (?, ?)",
                        (source_id, target_id))
                )
                if roles[source_id] and roles[source_id] != roles[target_id]:
                    raise ValueError("Assign the same business reporting role before merging.")

                if self.connection.execute("SELECT 1 FROM document_lines WHERE category_id=?", (source_id,)).fetchone():
                    raise ValueError("A posted document uses this category. Keep its original category.")
                self._merge_category_budgets(source_id, target_id)
                self.connection.execute("""UPDATE billing_draft_lines SET category_id=?,
                    category=(SELECT name FROM categories WHERE id=?) WHERE category_id=?""",
                    (target_id, target_id, source_id))
                self.connection.execute("""UPDATE parties SET default_category=(SELECT name FROM categories WHERE id=?)
                    WHERE default_category=(SELECT name FROM categories WHERE id=?) COLLATE NOCASE""",
                    (target_id, source_id))
                self.connection.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?",
                    (target_id, source_id))
                self.connection.execute("UPDATE transaction_splits SET category_id = ? WHERE category_id = ?",
                    (target_id, source_id))
                self.connection.execute("UPDATE prepaid_expense_allocations SET category_id = ? WHERE category_id = ?",
                    (target_id, source_id))
                for column in ("default_debit_category_id", "default_credit_category_id"):
                    self.connection.execute(f"UPDATE payees SET {column} = ? WHERE {column} = ?", (target_id, source_id)
                    )

                self.connection.execute("UPDATE transaction_rules SET category_id = ? WHERE category_id = ?",
                    (target_id, source_id))
                self.connection.execute("DELETE FROM categories WHERE id = ?", (source_id,))

                return

            self.connection.execute(
                """INSERT OR IGNORE INTO transaction_labels(transaction_id, label_id)
                   SELECT transaction_id, ? FROM transaction_labels
                   WHERE label_id = ?""",
                (target_id, source_id),
            )
            self.connection.execute(
                """INSERT OR IGNORE INTO payee_default_labels(payee_id, direction, label_id)
                   SELECT payee_id, direction, ? FROM payee_default_labels
                   WHERE label_id = ?""",
                (target_id, source_id),
            )
            self.connection.execute(
                """INSERT OR IGNORE INTO transaction_rule_labels(rule_id, label_id, action)
                   SELECT source.rule_id, ?, source.action
                   FROM transaction_rule_labels source
                   WHERE source.label_id = ?
                     AND NOT EXISTS (
                         SELECT 1 FROM transaction_rule_labels target
                         WHERE target.rule_id = source.rule_id AND target.label_id = ?
                     )""",
                (target_id, source_id, target_id),
            )
            self.connection.execute("DELETE FROM labels WHERE id = ?", (source_id,))

    def _merge_category_budgets(self, source_id: int, target_id: int) -> None:
        overflow = self.connection.execute(
            """SELECT 1
               FROM monthly_budgets source
               JOIN monthly_budgets target ON target.month = source.month
               WHERE source.category_id = ? AND target.category_id = ?
                 AND source.amount > ? - target.amount
               LIMIT 1""",
            (source_id, target_id, SQLITE_INTEGER_MAX),
        ).fetchone()
        if overflow:
            raise ValueError("The merged monthly budget exceeds the maximum supported amount.")

        self.connection.execute(
            """INSERT INTO monthly_budgets(month, category_id, amount)
               SELECT month, ?, amount FROM monthly_budgets WHERE category_id = ?
               ON CONFLICT(month, category_id)
               DO UPDATE SET amount = monthly_budgets.amount + excluded.amount""",
            (target_id, source_id),
        )
        self.connection.execute("DELETE FROM monthly_budgets WHERE category_id=?", (source_id,))

    def delete_classification(self, kind: str, name: str) -> None:
        table = self._classification_table(kind)
        if table == "categories" and self._category_is_system(name):
            raise ValueError("This system category cannot be deleted.")

        record_id = self._existing_named_id(table, name)
        if table == "categories":
            budget = self.connection.execute(
                "SELECT month FROM monthly_budgets WHERE category_id=? ORDER BY month LIMIT 1", (record_id,)
            ).fetchone()
            if budget:
                raise ValueError(
                    f"This category has a {budget['month']} budget. Remove it in Manage → Monthly Budget or merge the category."
                )
            used = self.connection.execute(
                """SELECT 1 FROM transactions WHERE category_id = ?
                   UNION ALL
                   SELECT 1 FROM transaction_splits WHERE category_id = ?
                   LIMIT 1""",
                (record_id, record_id),
            ).fetchone()
            if used:
                raise ValueError("This category is used by transactions. Merge it into another category.")

        with self.connection.atomic():
            if table == "categories" and self.connection.execute(
                "SELECT 1 FROM prepaid_expense_allocations WHERE category_id = ? LIMIT 1", (record_id,)
            ).fetchone():
                raise ValueError("This category is used by a prepaid expense. Merge it into another category.")

            if table == "categories" and self.connection.execute("""
                SELECT 1 FROM billing_draft_lines WHERE category_id=?
                UNION ALL SELECT 1 FROM parties WHERE default_category=? COLLATE NOCASE LIMIT 1""",
                (record_id, name.strip())).fetchone():
                raise ValueError("Change the category on the draft or customer or vendor record before deleting it.")
            self.connection.execute(f"DELETE FROM {table} WHERE id = ?", (record_id,))

    def validate_labels(self, labels: Iterable[str] | str, *, category: str | None = None) -> tuple[str, ...]:
        names = self.normalize_labels(labels)
        category_key = category.strip().casefold() if category else None
        for name in names:
            if name.casefold() == category_key or self._name_exists("categories", name):
                raise ValueError("A label cannot have the same name as a category.")

        return names

    def list_payees(self) -> list[str]:
        rows = self.connection.execute("SELECT name FROM payees ORDER BY name COLLATE NOCASE")
        return [row[0] for row in rows]

    def payee_summaries(self) -> list[PayeeSummary]:
        rows = self.connection.execute(
            """SELECT p.name, COUNT(t.id) AS transaction_count
               FROM payees p LEFT JOIN transactions t ON t.payee_id = p.id
               GROUP BY p.id ORDER BY p.name COLLATE NOCASE"""
        )
        return [PayeeSummary(row["name"], row["transaction_count"]) for row in rows]

    def resolved_payee_name(self, name: str) -> str:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Payee is required.")

        alias_filter, parameters = self._payee_decision_filter(cleaned)
        row = self.connection.execute(
            f"""SELECT p.name FROM payee_match_decisions d
               JOIN payees p ON p.id = d.candidate_payee_id
               WHERE {alias_filter} AND d.is_match = 1
               ORDER BY d.incoming_key DESC LIMIT 1""",
            parameters,
        ).fetchone()
        return row["name"] if row else cleaned

    def probable_payee_match(self, name: str) -> PayeeMatchSuggestion | None:
        incoming = name.strip()
        if not incoming:
            return None

        key = self._payee_match_key(incoming)
        if len(key.replace(" ", "")) < 4:
            return None

        if self.connection.execute(
            """SELECT 1 FROM payee_match_decisions
               WHERE incoming_key = ? AND is_match = 1""",
            (key,),
        ).fetchone():
            return None

        if self.connection.execute("SELECT 1 FROM payees WHERE name = ? COLLATE NOCASE", (incoming,)).fetchone():
            return None

        rejected = {
            int(row[0])
            for row in self.connection.execute(
                """SELECT candidate_payee_id FROM payee_match_decisions
                   WHERE incoming_key = ? AND is_match = 0""",
                (key,),
            )
        }
        ranked: list[tuple[float, int, str]] = []
        rows = self.connection.execute(
            """SELECT p.id, p.name,
                      SUM(CASE WHEN t.transfer_group IS NULL THEN 1 ELSE 0 END) AS uses
               FROM payees p LEFT JOIN transactions t ON t.payee_id = p.id
               GROUP BY p.id
               HAVING uses > 0"""
        )
        for row in rows:
            candidate_id = int(row["id"])
            if candidate_id in rejected:
                continue

            score = self._payee_similarity(key, self._payee_match_key(row["name"]))
            if score >= PAYEE_MATCH_MINIMUM_SCORE:
                ranked.append((score, int(row["uses"]), row["name"]))

        if not ranked:
            return None

        ranked.sort(key=lambda value: (-value[0], -value[1], value[2].casefold()))
        best = ranked[0]
        if len(ranked) > 1 and best[0] < 1 and best[0] - ranked[1][0] < 0.05:
            return None

        return PayeeMatchSuggestion(incoming, best[2], best[0])

    def remember_payee_match(self, incoming_name: str, candidate_name: str, matches: bool) -> None:
        incoming = incoming_name.strip()
        key = self._payee_match_key(incoming)
        if not key:
            raise ValueError("Payee is required.")

        with self.connection.atomic():
            candidate_id = self._existing_named_id("payees", candidate_name)
            if matches:
                existing = self.connection.execute("SELECT id, name FROM payees WHERE name = ? COLLATE NOCASE",
                    (incoming,)).fetchone()
                if existing and int(existing["id"]) != candidate_id:
                    if self._payee_is_used_by_transfer(int(existing["id"])):
                        raise ValueError("Payees maintained by linked transfers cannot be matched.")

                    self._merge_payee_ids(int(existing["id"]), candidate_id, existing["name"], candidate_name.strip())

                self.connection.execute("DELETE FROM payee_match_decisions WHERE incoming_key = ?", (key,))

            self.connection.execute(
                """INSERT INTO payee_match_decisions
                   (incoming_key, incoming_name, candidate_payee_id, is_match)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(incoming_key, candidate_payee_id) DO UPDATE SET
                       incoming_name = excluded.incoming_name,
                       is_match = excluded.is_match,
                       created_at = CURRENT_TIMESTAMP""",
                (key, incoming, candidate_id, int(matches)),
            )

    def payee_match_decisions(self) -> list[PayeeMatchDecision]:
        rows = self.connection.execute(
            """SELECT d.incoming_name, p.name AS candidate_name, d.is_match
               FROM payee_match_decisions d
               JOIN payees p ON p.id = d.candidate_payee_id
               ORDER BY d.incoming_name COLLATE NOCASE,
                        p.name COLLATE NOCASE"""
        )
        return [PayeeMatchDecision(row["incoming_name"], row["candidate_name"], bool(row["is_match"])) for row in rows]

    def forget_payee_match(self, incoming_name: str, candidate_name: str) -> None:
        alias_filter, parameters = self._payee_decision_filter(incoming_name)
        with self.connection.atomic():
            candidate_id = self._existing_named_id("payees", candidate_name)
            cursor = self.connection.execute(
                f"""DELETE FROM payee_match_decisions
                    WHERE {alias_filter} AND candidate_payee_id = ?""",
                (*parameters, candidate_id),
            )

        if not cursor.rowcount:
            raise ValueError("Payee match decision not found.")

    def rename_payee(self, old_name: str, new_name: str) -> None:
        old_name, new_name = old_name.strip(), new_name.strip()
        if not new_name:
            raise ValueError("The new payee name is required.")

        with self.connection.atomic():
            payee_id = self._existing_named_id("payees", old_name)
            if self._payee_is_used_by_transfer(payee_id):
                raise ValueError("This payee is maintained by linked transfers. Rename the account instead.")

            self.connection.execute("UPDATE payees SET name = ? WHERE id = ?", (new_name, payee_id))
            self.connection.execute(
                """UPDATE transaction_rules SET replacement_payee = ?
                   WHERE replacement_payee = ? COLLATE NOCASE""",
                (new_name, old_name),
            )

    def merge_payees(self, source: str, target: str) -> None:
        with self.connection.atomic():
            source_id = self._existing_named_id("payees", source)
            target_id = self._existing_named_id("payees", target)
            if source_id == target_id:
                raise ValueError("Choose two different payees to merge.")

            if self._payee_is_used_by_transfer(source_id) or self._payee_is_used_by_transfer(target_id):
                raise ValueError("Payees maintained by linked transfers cannot be merged.")

            self._merge_payee_ids(source_id, target_id, source.strip(), target.strip())

    def _merge_payee_ids(self, source_id: int, target_id: int, source_name: str, target_name: str) -> None:
        """Merge payee records while preserving defaults and fuzzy-match history."""
        decisions = self.connection.execute(
            """SELECT incoming_key, incoming_name, is_match
               FROM payee_match_decisions WHERE candidate_payee_id = ?""",
            (source_id,),
        ).fetchall()
        self.connection.execute(
            """UPDATE payees SET
                   default_debit_category_id = COALESCE(
                       default_debit_category_id,
                       (SELECT default_debit_category_id FROM payees WHERE id = ?)
                   ),
                   default_credit_category_id = COALESCE(
                       default_credit_category_id,
                       (SELECT default_credit_category_id FROM payees WHERE id = ?)
                   )
               WHERE id = ?""",
            (source_id, source_id, target_id),
        )
        self.connection.execute(
            """INSERT OR IGNORE INTO payee_default_labels(payee_id, direction, label_id)
               SELECT ?, direction, label_id FROM payee_default_labels
               WHERE payee_id = ?""",
            (target_id, source_id),
        )
        self.connection.execute("UPDATE transactions SET payee_id = ? WHERE payee_id = ?", (target_id, source_id))
        self.connection.execute(
            """UPDATE transaction_rules SET replacement_payee = ?
               WHERE replacement_payee = ? COLLATE NOCASE""",
            (target_name, source_name),
        )
        self.connection.execute("DELETE FROM payee_match_decisions WHERE candidate_payee_id = ?", (source_id,))
        self.connection.execute("DELETE FROM payees WHERE id = ?", (source_id,))
        for decision in decisions:
            statement = (
                """INSERT OR REPLACE INTO payee_match_decisions
                   (incoming_key, incoming_name, candidate_payee_id, is_match)
                   VALUES (?, ?, ?, 1)"""
                if decision["is_match"]
                else """INSERT OR IGNORE INTO payee_match_decisions
                   (incoming_key, incoming_name, candidate_payee_id, is_match)
                   VALUES (?, ?, ?, 0)"""
            )
            self.connection.execute(statement, (decision["incoming_key"], decision["incoming_name"], target_id))

        alias_key = self._payee_match_key(source_name) or self._exact_payee_key(source_name)
        self.connection.execute(
            """INSERT OR REPLACE INTO payee_match_decisions
               (incoming_key, incoming_name, candidate_payee_id, is_match)
               VALUES (?, ?, ?, 1)""",
            (alias_key, source_name, target_id),
        )

    def delete_unused_payee(self, name: str) -> None:
        payee_id = self._existing_named_id("payees", name)
        used = self.connection.execute("SELECT 1 FROM transactions WHERE payee_id = ? LIMIT 1", (payee_id,)).fetchone()
        if used:
            raise ValueError("This payee is used by transactions. Merge it instead.")

        with self.connection:
            self.connection.execute("DELETE FROM payees WHERE id = ?", (payee_id,))

    def suggested_category(self, payee: str, amount: int | None = None) -> str | None:
        payee = self.resolved_payee_name(payee)
        direction_column = (
            "default_debit_category_id"
            if amount is not None and amount < 0
            else "default_credit_category_id"
            if amount is not None and amount > 0
            else None
        )
        category_expression = (
            f"p.{direction_column}"
            if direction_column
            else "COALESCE(p.default_debit_category_id, p.default_credit_category_id)"
        )
        row = self.connection.execute(
            f"""SELECT c.name FROM payees p
                LEFT JOIN categories c ON c.id = {category_expression}
                WHERE p.name = ? COLLATE NOCASE""",
            (payee.strip(),),
        ).fetchone()
        return row[0] if row and row[0] else None

    def suggested_labels(self, payee: str, amount: int) -> tuple[str, ...]:
        payee = self.resolved_payee_name(payee)
        direction = "debit" if amount < 0 else "credit"
        rows = self.connection.execute(
            """SELECT l.name FROM payees p
               JOIN payee_default_labels d ON d.payee_id = p.id
               JOIN labels l ON l.id = d.label_id
               WHERE p.name = ? COLLATE NOCASE AND d.direction = ?
               ORDER BY l.name COLLATE NOCASE""",
            (payee.strip(), direction),
        )
        return alphabetize_labels(row[0] for row in rows)

    def recent_payee_classification(self, payee: str, amount: int | None = None) -> tuple[str, tuple[str, ...]] | None:
        payee = self.resolved_payee_name(payee).strip()
        if not payee:
            return None

        conditions = ["p.name = ? COLLATE NOCASE", "t.transfer_group IS NULL",
            "NOT EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id = t.id)",
            "t.transaction_state != 'voided'", "c.name != 'Transfer' COLLATE NOCASE"]
        if amount:
            conditions.append("t.amount < 0" if amount < 0 else "t.amount > 0")

        row = self.connection.execute(
            f"""SELECT t.id, c.name
                FROM transactions t
                JOIN payees p ON p.id = t.payee_id
                JOIN categories c ON c.id = t.category_id
                WHERE {" AND ".join(conditions)}
                ORDER BY t.transaction_date DESC, t.id DESC
                LIMIT 1""",
            (payee,),
        ).fetchone()
        if row is None:
            return None

        labels = alphabetize_labels(
            label[0]
            for label in self.connection.execute(
                """SELECT l.name
                   FROM transaction_labels tl
                   JOIN labels l ON l.id = tl.label_id
                   WHERE tl.transaction_id = ?
                   ORDER BY l.name COLLATE NOCASE""",
                (row["id"],),
            )
        )
        return row["name"], labels

    def matching_payee_direction_count(self, payee: str, amount: int, *, excluding_transaction_id: int | None = None
    ) -> int:
        payee = self.resolved_payee_name(payee)
        operator = "<" if amount < 0 else ">"
        parameters: list[object] = [payee.strip()]
        exclusion = ""
        if excluding_transaction_id is not None:
            exclusion = "AND t.id != ?"
            parameters.append(excluding_transaction_id)

        row = self.connection.execute(
            f"""SELECT COUNT(*) FROM transactions t
                JOIN payees p ON p.id = t.payee_id
                WHERE p.name = ? COLLATE NOCASE AND t.amount {operator} 0
                  AND t.transfer_group IS NULL
                  AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                  AND NOT EXISTS (SELECT 1 FROM transaction_splits WHERE transaction_id = t.id)
                  {exclusion}""",
            parameters,
        ).fetchone()
        return int(row[0])

    def matching_payee_direction_label_count(self, payee: str, amount: int, labels: Iterable[str], *,
        excluding_transaction_id: int | None = None) -> int:
        payee = self.resolved_payee_name(payee)
        names = self.normalize_labels(labels)
        if not names:
            return 0

        operator = "<" if amount < 0 else ">"
        placeholders = ",".join("?" for _ in names)
        parameters: list[object] = [payee.strip(), *names, len(names)]
        exclusion = ""
        if excluding_transaction_id is not None:
            exclusion = "AND t.id != ?"
            parameters.append(excluding_transaction_id)

        row = self.connection.execute(
            f"""SELECT COUNT(*) FROM transactions t
                JOIN payees p ON p.id = t.payee_id
                WHERE p.name = ? COLLATE NOCASE AND t.amount {operator} 0
                  AND t.transfer_group IS NULL
                  AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = t.id)
                  AND (
                      SELECT COUNT(*) FROM transaction_labels tl
                      JOIN labels l ON l.id = tl.label_id
                      WHERE tl.transaction_id = t.id
                        AND l.name IN ({placeholders})
                  ) < ?
                  {exclusion}""",
            parameters,
        ).fetchone()
        return int(row[0])

    def apply_category_to_payee_direction(self, payee: str, amount: int, category: str) -> int:
        payee = self.resolved_payee_name(payee)
        if not amount:
            raise ValueError("Transaction amount cannot be zero.")

        if category.strip().casefold() == "transfer":
            raise ValueError("Use the transfer command to create account transfers.")

        operator = "<" if amount < 0 else ">"
        with self.connection:
            category_id = self.category_id(category)
            payee_id = self.payee_id(payee, category_id, amount)
            cursor = self.connection.execute(
                f"""UPDATE transactions SET category_id = ?
                    WHERE payee_id = ? AND amount {operator} 0
                      AND transfer_group IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM split_transfer_links WHERE counterpart_id = transactions.id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM transaction_splits WHERE transaction_id = transactions.id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM asset_transactions WHERE transaction_id = transactions.id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM asset_events WHERE transaction_id = transactions.id
                      )""",
                (category_id, payee_id),
            )

        return cursor.rowcount

    def apply_labels_to_payee_direction(self, payee: str, amount: int, labels: Iterable[str]) -> int:
        payee = self.resolved_payee_name(payee)
        names = self.validate_labels(labels)
        if not names:
            return 0

        operator = "<" if amount < 0 else ">"
        direction = "debit" if amount < 0 else "credit"
        with self.connection:
            payee_id = self.payee_id(payee)
            count = self.connection.execute(
                f"""SELECT COUNT(*) FROM transactions
                    WHERE payee_id = ? AND amount {operator} 0
                      AND transfer_group IS NULL
                      AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = transactions.id)""",
                (payee_id,),
            ).fetchone()[0]
            for name in names:
                label_id = self._label_id(name)
                self.connection.execute(
                    f"""INSERT OR IGNORE INTO transaction_labels(transaction_id, label_id)
                        SELECT id, ? FROM transactions
                        WHERE payee_id = ? AND amount {operator} 0
                          AND transfer_group IS NULL
                          AND NOT EXISTS (SELECT 1 FROM split_transfer_links WHERE counterpart_id = transactions.id)""",
                    (label_id, payee_id),
                )
                self.connection.execute(
                    """INSERT OR IGNORE INTO payee_default_labels
                       (payee_id, direction, label_id) VALUES (?, ?, ?)""",
                    (payee_id, direction, label_id),
                )

        return int(count)

    def list_rules(self) -> list[TransactionRule]:
        labels_by_rule: dict[int, dict[str, list[str]]] = {}
        with self.connection.read_snapshot():
            rows = self.connection.execute(
                """SELECT r.*, c.name AS category FROM transaction_rules r
                   LEFT JOIN categories c ON c.id = r.category_id
                   ORDER BY LENGTH(r.match_text) DESC, r.match_text COLLATE NOCASE"""
            ).fetchall()
            for label in self.connection.execute(
                """SELECT rl.rule_id, l.name, rl.action
                   FROM transaction_rule_labels rl
                   JOIN labels l ON l.id = rl.label_id
                   ORDER BY rl.rule_id, l.name COLLATE NOCASE"""
            ):
                actions = labels_by_rule.setdefault(label["rule_id"], {"add": [], "remove": []})
                actions[label["action"]].append(label["name"])

        result = []
        for row in rows:
            labels = labels_by_rule.get(row["id"], {"add": [], "remove": []})
            result.append(
                TransactionRule(row["id"], row["match_text"], row["replacement_payee"], row["category"],
                    tuple(labels["add"]), tuple(labels["remove"]))
            )

        return result

    def add_rule(self, match_text: str, replacement_payee: str = "", category: str = "", *,
        add_labels: Iterable[str] = (), remove_labels: Iterable[str] = ()) -> int:
        match_text = match_text.strip()
        replacement_payee = replacement_payee.strip()
        category = category.strip()
        added = self.normalize_labels(add_labels)
        removed = self.normalize_labels(remove_labels)
        if not match_text:
            raise ValueError("Rule matching text is required.")

        if not replacement_payee and not category and not added and not removed:
            raise ValueError("A rule must change the payee, category, or labels.")

        overlap = {label.casefold() for label in added} & {label.casefold() for label in removed}
        if overlap:
            raise ValueError("A rule cannot add and remove the same label.")

        if category.casefold() == "transfer":
            raise ValueError("Transaction rules cannot create account transfers.")

        category_id = self.category_id(category) if category else None
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO transaction_rules(match_text, replacement_payee, category_id)
                   VALUES (?, ?, ?)""",
                (match_text, replacement_payee or None, category_id),
            )
            rule_id = int(cursor.lastrowid)
            for action, names in (("add", added), ("remove", removed)):
                self.connection.executemany(
                    """INSERT INTO transaction_rule_labels(rule_id, label_id, action)
                       VALUES (?, ?, ?)""",
                    ((rule_id, self._label_id(name), action) for name in names),
                )

        return rule_id

    def delete_rule(self, rule_id: int) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM transaction_rules WHERE id = ?", (rule_id,))

    def matching_transaction_rule(self, payee: str):
        return self.connection.execute(
            """SELECT r.id, r.replacement_payee, c.name AS category
               FROM transaction_rules r LEFT JOIN categories c ON c.id = r.category_id
               WHERE instr(lower(?), lower(r.match_text)) > 0
               ORDER BY LENGTH(r.match_text) DESC, r.id LIMIT 1""",
            (payee,),
        ).fetchone()

    @staticmethod
    def apply_rule_fields(rule, payee: str, category: str) -> tuple[str, str]:
        if rule is None:
            return payee.strip(), category.strip()

        return (rule["replacement_payee"] or payee.strip(), rule["category"] or category.strip())

    def apply_rule_labels(self, rule, labels: Iterable[str]) -> tuple[str, ...]:
        names = self.normalize_labels(labels)
        if rule is None:
            return names

        current = {label.casefold(): label for label in names}
        changes = self.connection.execute(
            """SELECT l.name, rl.action FROM transaction_rule_labels rl
               JOIN labels l ON l.id = rl.label_id
               WHERE rl.rule_id = ? ORDER BY l.name COLLATE NOCASE""",
            (rule["id"],),
        )
        for change in changes:
            key = change["name"].casefold()
            if change["action"] == "add":
                current[key] = change["name"]
            else:
                current.pop(key, None)

        return tuple(sorted(current.values(), key=str.casefold))

    def category_id(self, name: str, cache: dict[str, int] | None = None) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Category is required.")

        key = name.casefold()
        if cache is not None and key in cache:
            return cache[key]

        if self._name_exists("labels", name):
            raise ValueError("A category cannot have the same name as a label.")

        if key in SYSTEM_CATEGORY_NAMES:
            self.connection.execute("""INSERT OR IGNORE INTO categories(name, is_system) VALUES (?, 1)""", (name,))
            self.connection.execute(
                """UPDATE categories SET is_system = 1
                   WHERE name = ? COLLATE NOCASE""",
                (name,),
            )
            category_id = self._existing_named_id("categories", name)
        else:
            category_id = self.insert_or_get_named_id("categories", name)

        if cache is not None:
            cache[key] = category_id

        return category_id

    def _category_is_system(self, name: str) -> bool:
        name = name.strip()
        if name.casefold() in SYSTEM_CATEGORY_NAMES:
            return True

        row = self.connection.execute("""SELECT is_system FROM categories WHERE name = ? COLLATE NOCASE""", (name,)
        ).fetchone()
        return bool(row and row[0])

    def _label_id(self, name: str, cache: dict[str, int] | None = None) -> int:
        names = self.normalize_labels((name,))
        if not names:
            raise ValueError("Label name is required.")

        name = names[0]
        key = name.casefold()
        if cache is not None and key in cache:
            return cache[key]

        self.validate_labels((name,))
        label_id = self.insert_or_get_named_id("labels", name)
        if cache is not None:
            cache[key] = label_id

        return label_id

    def normalize_labels(self, labels: Iterable[str] | str) -> tuple[str, ...]:
        if isinstance(labels, str):
            labels = re.split(r"[,;]", labels)

        labels = tuple(labels)
        for label in labels:
            name = label.strip()
            if "," in name or ";" in name:
                raise ValueError("Label names cannot contain commas or semicolons.")

        return alphabetize_labels(labels)

    def set_transaction_labels(self, transaction_id: int, labels: Iterable[str], payee_id: int | None = None,
        amount: int | None = None, label_cache: dict[str, int] | None = None) -> None:
        names = self.normalize_labels(labels)
        label_ids = [self._label_id(name, label_cache) for name in names]
        self.connection.execute("DELETE FROM transaction_labels WHERE transaction_id = ?", (transaction_id,))
        self.connection.executemany(
            """INSERT INTO transaction_labels(transaction_id, label_id)
               VALUES (?, ?)""",
            ((transaction_id, label_id) for label_id in label_ids),
        )
        if payee_id is not None and amount:
            self.remember_default_label_ids(payee_id, amount, label_ids)

    def remember_default_label_ids(self, payee_id: int, amount: int, label_ids: Iterable[int]) -> None:
        direction = self.money_direction(amount)
        self.connection.execute(
            """DELETE FROM payee_default_labels
               WHERE payee_id = ? AND direction = ?""",
            (payee_id, direction),
        )
        self.connection.executemany(
            """INSERT INTO payee_default_labels(payee_id, direction, label_id)
               VALUES (?, ?, ?)""",
            ((payee_id, direction, label_id) for label_id in label_ids),
        )

    @staticmethod
    def money_direction(amount: int) -> str:
        return "debit" if amount < 0 else "credit"

    def _name_exists(self, table: str, name: str) -> bool:
        if table not in {"categories", "labels"}:
            raise ValueError("Unknown classification type.")

        return (
            self.connection.execute(f"SELECT 1 FROM {table} WHERE name = ? COLLATE NOCASE", (name.strip(),)).fetchone()
            is not None
        )

    def name_id_cache(self, table: str) -> dict[str, int]:
        if table not in {"categories", "labels", "payees"}:
            raise ValueError("Unknown named record type.")

        return {
            row["name"].casefold(): int(row["id"]) for row in self.connection.execute(f"SELECT id, name FROM {table}")
        }

    @staticmethod
    def _classification_table(kind: str) -> str:
        table = {"category": "categories", "label": "labels"}.get(kind.casefold())
        if table is None:
            raise ValueError("Unknown classification type.")

        return table

    def _existing_named_id(self, table: str, name: str) -> int:
        if table not in {"categories", "labels", "payees"}:
            raise ValueError("Unknown named record type.")

        row = self.connection.execute(f"SELECT id FROM {table} WHERE name = ? COLLATE NOCASE", (name.strip(),)
        ).fetchone()
        if row is None:
            raise ValueError("Classification not found.")

        return int(row[0])

    @staticmethod
    def _classification_match_key(name: str) -> str:
        key = "".join(re.findall(r"[a-z0-9]+", name.casefold()))
        if key.endswith("ies") and len(key) > 4:
            return f"{key[:-3]}y"

        if key.endswith("s") and not key.endswith("ss") and len(key) > 4:
            return key[:-1]

        return key

    @staticmethod
    def _exact_payee_key(name: str) -> str:
        return "exact:" + name.strip().casefold()

    @classmethod
    def _payee_decision_filter(cls, name: str) -> tuple[str, tuple[str, ...]]:
        key = cls._payee_match_key(name)
        if key:
            return "incoming_key = ?", (key,)

        # Older merges used an empty key when the name had no fuzzy match key.
        return ("(incoming_key = ? OR (incoming_key = '' AND incoming_name = ? COLLATE NOCASE))",
            (cls._exact_payee_key(name), name.strip()))

    @staticmethod
    def _payee_match_key(name: str) -> str:
        folded = unicodedata.normalize("NFKD", name.casefold()).encode("ascii", "ignore").decode("ascii")
        tokens = []
        for raw_token in re.findall(r"[a-z0-9]+", folded):
            token = PAYEE_TOKEN_ALIASES.get(raw_token, raw_token)
            has_digit = any(character.isdigit() for character in token)
            has_letter = any(character.isalpha() for character in token)
            if (
                token in PAYEE_MATCH_NOISE_WORDS
                or len(token) < 2
                or token.isdigit()
                or (has_digit and has_letter and len(token) >= 4)
            ):
                continue

            if token.endswith("s") and not token.endswith("ss") and len(token) >= 4:
                token = token[:-1]

            tokens.append(token)

        if not tokens:
            tokens = [token for token in re.findall(r"[a-z0-9]+", folded) if len(token) >= 2 and not token.isdigit()]

        return " ".join(dict.fromkeys(tokens))

    @staticmethod
    def _payee_similarity(first_key: str, second_key: str) -> float:
        if not first_key or not second_key:
            return 0.0

        if first_key == second_key:
            return 1.0

        first_tokens = set(first_key.split())
        second_tokens = set(second_key.split())
        if not first_tokens & second_tokens:
            return SequenceMatcher(None, first_key, second_key).ratio() * 0.75

        union = first_tokens | second_tokens
        jaccard = len(first_tokens & second_tokens) / len(union)
        sequence = SequenceMatcher(None, first_key, second_key).ratio()
        return (0.55 * sequence) + (0.45 * jaccard)

    def insert_or_get_named_id(self, table: str, name: str) -> int:
        if table not in {"categories", "labels", "payees"}:
            raise ValueError("Unknown named record type.")

        cursor = self.connection.execute(f"INSERT OR IGNORE INTO {table}(name) VALUES (?)", (name,))
        if cursor.rowcount:
            return int(cursor.lastrowid)

        row = self.connection.execute(f"SELECT id FROM {table} WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        return int(row[0])

    def payee_id(self, name: str, category_id: int | None = None, amount: int | None = None,
        cache: dict[str, int] | None = None) -> int:
        payee_id = self._cached_payee_id(self.resolved_payee_name(name), cache)
        if category_id is not None and amount:
            direction_column = "default_debit_category_id" if amount < 0 else "default_credit_category_id"
            self.connection.execute(
                f"""UPDATE payees SET {direction_column} = ?
                    WHERE id = ? AND {direction_column} IS NOT ?""",
                (category_id, payee_id, category_id),
            )

        return payee_id

    def account_payee_id(self, name: str, cache: dict[str, int] | None = None) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Payee is required.")

        return self._cached_payee_id(name, cache)

    def _cached_payee_id(self, name: str, cache: dict[str, int] | None) -> int:
        key = name.casefold()
        payee_id = cache.get(key) if cache is not None else None
        if payee_id is None:
            payee_id = self.insert_or_get_named_id("payees", name)
            if cache is not None:
                cache[key] = payee_id

        return payee_id

    def _payee_is_used_by_transfer(self, payee_id: int) -> bool:
        return (
            self.connection.execute(
                """SELECT 1 FROM transactions
               WHERE payee_id = ? AND (transfer_group IS NOT NULL OR EXISTS (
                   SELECT 1 FROM split_transfer_links WHERE counterpart_id = transactions.id
               )) LIMIT 1""",
                (payee_id,),
            ).fetchone()
            is not None
        )
