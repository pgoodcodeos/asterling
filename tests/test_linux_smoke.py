"""Fault injection for the installed Linux artifact's workflow verification."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from asterling_finance.desktop.session import Session
from scripts.linux_release_checks import check_assets_and_equity, check_library, check_workflows


class LinuxSmokeTests(unittest.TestCase):
    def run_check(self, dispatch, check=check_workflows):
        with TemporaryDirectory() as directory:
            session = Session()
            try:
                with patch.object(Session, "dispatch", dispatch):
                    check(session, Path(directory))
            finally:
                session.shutdown()

    def test_check_requires_application_code_from_the_artifact(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "outside the installed artifact"):
                check_library(Path(directory))

    def test_assets_and_equity_workflows(self):
        self.run_check(Session.dispatch, check_assets_and_equity)

    def test_journal_check_rejects_unbalanced_postings(self):
        original = Session.dispatch

        def broken(session, request):
            response = original(session, request)
            if (request["action"] == "reports.run" and request.get("context", {}).get("mode") == "journal"
                and request.get("values")):
                table = response["table"]
                table["rows"][-1][table["headers"].index("Credit")] = "$999.00"

            return response

        with self.assertRaisesRegex(RuntimeError, "Journal"):
            self.run_check(broken, check_assets_and_equity)

    def test_journal_check_rejects_wrong_balanced_asset_postings(self):
        original = Session.dispatch

        def broken(session, request):
            response = original(session, request)
            if (request["action"] == "reports.run" and request.get("context", {}).get("mode") == "journal"
                and request.get("values")):
                table = response["table"]
                columns = [table["headers"].index(title) for title in ("Debit", "Credit")]
                for row in table["rows"]:
                    for index in columns:
                        if row[index] == "$125.00":
                            row[index] = "$120.00"

            return response

        with self.assertRaisesRegex(RuntimeError, "Journal"):
            self.run_check(broken, check_assets_and_equity)

    def test_journal_check_requires_opening_balances(self):
        original = Session.dispatch

        def broken(session, request):
            if (request["action"] == "reports.run" and request.get("context", {}).get("mode") == "journal"
                and request.get("values", {}).get("opening")):
                request = {**request, "values": {**request["values"], "opening": False}}

            return original(session, request)

        with self.assertRaisesRegex(RuntimeError, "Journal"):
            self.run_check(broken, check_assets_and_equity)

    def test_equity_check_rejects_a_reclassification_edit_that_does_nothing(self):
        original = Session.dispatch

        def broken(session, request):
            if request["action"] == "equity.transfer" and request.get("values", {}).get("amount") == "35":
                return {"kind": "notice", "title": "Ignored"}

            return original(session, request)

        with self.assertRaisesRegex(RuntimeError, "reclassification edit"):
            self.run_check(broken, check_assets_and_equity)

    def test_asset_restore_check_rejects_lost_valuations(self):
        original = Session.dispatch

        def broken(session, request):
            response = original(session, request)
            if request["action"] == "files.restore":
                with session.database.connection:
                    session.database.connection.execute("UPDATE asset_transactions SET fair_market_value = NULL")

            return response

        with self.assertRaisesRegex(RuntimeError, "restored book"):
            self.run_check(broken, check_assets_and_equity)

    def test_restore_check_rejects_an_edit_that_never_happened(self):
        original = Session.dispatch

        def broken(session, request):
            if request["action"] == "files.restore" or (
                request["action"] == "ledger.new_transaction" and request.get("values", {}).get("payee") == "Temporary"
            ):
                return {"kind": "notice", "title": "Ignored"}

            return original(session, request)

        with self.assertRaisesRegex(RuntimeError, "temporary edit"):
            self.run_check(broken)

    def test_restore_check_rejects_a_restore_that_does_nothing(self):
        original = Session.dispatch

        def broken(session, request):
            if request["action"] == "files.restore":
                return {"kind": "notice", "title": "Database Restored"}

            return original(session, request)

        with self.assertRaisesRegex(RuntimeError, "restored book"):
            self.run_check(broken)

    def test_restore_check_rejects_lost_split_categories(self):
        original = Session.dispatch

        def broken(session, request):
            response = original(session, request)
            if request["action"] == "files.restore":
                with session.database.connection:
                    session.database.connection.execute(
                        "UPDATE transaction_splits SET category_id = (SELECT id FROM categories WHERE name = 'Housing') "
                        "WHERE category_id = (SELECT id FROM categories WHERE name = 'Mortgage Interest')"
                    )

            return response

        with self.assertRaisesRegex(RuntimeError, "restored book"):
            self.run_check(broken)
