"""Menu layout checks that do not require GTK or a display."""

import unittest
from importlib.util import find_spec

from asterling_finance.desktop.menu import menus

if find_spec("asterling_gtk") is not None:
    from asterling_gtk.menus import command_groups, display_title, title_key, transaction_context_groups


@unittest.skipIf(find_spec("asterling_gtk") is None, "The Linux frontend is required")
class GtkMenuTests(unittest.TestCase):
    def test_grouping_preserves_every_command_and_sorts_each_section(self):
        expected_sizes = {"File": [3, 1, 2, 3, 3, 1], "Accounts": [4, 4, 3],
            "Transactions": [5, 6, 3, 7, 2, 8, 6, 2], "Reports": [6, 6, 4, 2, 5, 8, 1],
            "Manage": [6, 3, 2, 1, 2, 2, 2, 2], "Help": [1, 1]}
        for name, commands in menus().items():
            with self.subTest(menu=name):
                groups = command_groups(commands)
                self.assertEqual([len(group) for group in groups], expected_sizes[name])
                self.assertCountEqual([id(item) for group in groups for item in group], [id(item) for item in commands])
                for group in groups:
                    self.assertEqual({item.get("submenu") for item in group}, {group[0].get("submenu")})
                    titles = [display_title(item) for item in group]
                    self.assertEqual(titles, sorted(titles, key=title_key))

    def test_split_labels_follow_the_selection(self):
        command = next(item for item in menus()["Transactions"] if item["action"] == "ledger.split")
        self.assertEqual(display_title(command), "Edit Transaction Split…")
        self.assertEqual(display_title(command, [{}]), "Split Transaction…")
        self.assertEqual(display_title(command, [{"split": True}]), "Edit Split…")
        self.assertEqual(display_title(command, [{"split_allocation": True}]), "Edit Original Split…")
        self.assertEqual(display_title(command, [{}, {}]), "Edit Transaction Split…")

    def test_personal_books_offer_journal_and_hide_business_commands(self):
        commands = menus()
        visible = {name: [item for group in command_groups(items, business=False) for item in group]
            for name, items in commands.items()}
        modes = {item["context"]["mode"] for item in visible["Reports"]}
        self.assertTrue({"journal", "financial_position", "budget"} <= modes)
        self.assertFalse({"profit", "cash_profit", "month_end", "owner_equity", "marketplace_settlement"} & modes)
        manage = {item["action"] for item in visible["Manage"]}
        self.assertIn("manage.monthly_budget", manage)
        self.assertIn("manage.business", manage)
        self.assertFalse({"manage.roles", "manage.marketplace", "parties.list", "billing.taxes"} & manage)
        transactions = {item["action"] for item in visible["Transactions"]}
        self.assertIn("assets.record", transactions)
        self.assertFalse({"assets.owner_contribution", "manage.owner_expense", "manage.post_prepaid_expenses"}
            & transactions)

    def test_context_menu_offers_state_transitions_and_separates_destructive_actions(self):
        expected = {"posted": [("Mark Pending", "pending")], "pending": [("Mark Posted", "posted")],
            "voided": [("Mark Pending", "pending"), ("Mark Posted", "posted")]}
        for state, transitions in expected.items():
            with self.subTest(state=state):
                detail = {"clearance": "", "reviewed": False, "tax": False, "state": state}
                groups = transaction_context_groups(42, detail, 2)
                self.assertEqual({item["submenu"] for item in groups[1]}, {"Mark Selected Transactions"})
                state_commands = [(item["title"], item["context"]["flags"]["state"]) for item in groups[1]
                    if "state" in item["context"]["flags"]]
                self.assertEqual(state_commands, transitions)
                self.assertIn("Edit Selected Transactions…", [item["title"] for item in groups[0]])
                destructive_titles = [item["title"] for item in groups[-1]]
                self.assertIn("Delete Selected Transactions…", destructive_titles)
                self.assertEqual("Void…" in destructive_titles, state != "voided")
                for group in groups[:-1]:
                    self.assertFalse(any(item["title"].startswith(("Delete", "Void")) for item in group))

    def test_property_actions_target_one_posted_transaction_and_require_allocations_for_bulk(self):
        from asterling_gtk.menus import property_transaction_available

        posted = {"clearance": "", "reviewed": False, "tax": False, "state": "posted",
            "split_allocation": True}
        pending = {**posted, "state": "pending"}
        linked = {"property.acquire", "property.bulk", "property.link_activity", "property.link_disposal"}
        for detail, count, expected in ((posted, 1, linked | {"property.related"}),
                (pending, 1, {"property.related"}), (posted, 2, set())):
            with self.subTest(detail=detail, count=count):
                groups = transaction_context_groups(42, detail, count)
                commands = {item["action"]: item for group in groups for item in group
                    if item["action"].startswith("property.")}
                self.assertEqual(set(commands), expected)
                for action, item in commands.items():
                    self.assertEqual(item["submenu"], "Assets")
                    self.assertEqual(item["context"]["transaction"], 42)
                    self.assertTrue(property_transaction_available(action, item["context"], [detail]))
        self.assertFalse(property_transaction_available("property.bulk", {}, [{**posted, "split_allocation": False}]))
        self.assertFalse(property_transaction_available("property.acquire", {"link": True}, [pending]))
        self.assertTrue(property_transaction_available("property.acquire", {}, []))
