"""Fault injection for the installed Linux artifact's workflow verification."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from asterling_finance.desktop.session import Session
from scripts.linux_release_checks import check_library, check_workflows


class LinuxSmokeTests(unittest.TestCase):
    def run_check(self, dispatch):
        with TemporaryDirectory() as directory:
            session = Session()
            try:
                with patch.object(Session, "dispatch", dispatch):
                    check_workflows(session, Path(directory))
            finally:
                session.shutdown()

    def test_check_requires_application_code_from_the_artifact(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "outside the installed artifact"):
                check_library(Path(directory))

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
