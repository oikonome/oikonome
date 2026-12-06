"""Merchants: one list, a panel beside it, two actions with different names.

A row is a logo, a name and one line of facts; the rest opens beside the
list. Merge picks an EXISTING merchant from a search and Rename is its own
action, because one control that renamed OR merged depending on what was
typed would fork a merchant on a case or whitespace slip. The offers are
a queue with the evidence behind a click. Both clients.
"""

import pathlib
import unittest

import oikonome

_ROOT = pathlib.Path(oikonome.__file__).parent.parent.parent


def _src(*rel: str) -> str:
    return _ROOT.joinpath(*rel).read_text()


# the merge picker's catalog search, in the light form a type-ahead uses
PICKER_CALL = (r'CLIENTmerchantCatalog\(pickQ, "count",\s*'
               r'\{ limit: PICKER_ROWS, picker: true \}\)')

class WebMerchantsShape(unittest.TestCase):
    def setUp(self):
        try:
            self.src = _src("webapp", "src", "pages", "Merchants.tsx")
        except FileNotFoundError:
            self.skipTest("webapp/ not present")

    def test_the_offers_are_a_queue_with_evidence_behind_a_click(self):
        self.assertIn("Needs a look", self.src)
        self.assertIn('"details"', self.src)
        # details open the sum: what is new, what is history, what merging makes
        for word in ("New detection", "History", "After merge"):
            self.assertIn(word, self.src)
        self.assertIn("Merge all", self.src)

    def test_merge_picks_an_existing_merchant_and_rename_is_its_own_action(self):
        self.assertIn("Merge into…", self.src)
        self.assertIn(">Rename<", self.src)
        # the picker searches the catalog, so the target always exists, and
        # asks it for names only (no merge offers built per keystroke)
        self.assertRegex(self.src, PICKER_CALL.replace("CLIENT", r"api\."))
        self.assertNotIn("<datalist", self.src)

    def test_the_list_has_the_four_orders_and_the_three_filters(self):
        for word in ("biggest spend", "recently seen", "one-off", "unnamed", "seen this month"):
            self.assertIn(word, self.src)

    def test_a_row_opens_a_panel_beside_the_list(self):
        self.assertIn('className="side-panel"', self.src)
        self.assertIn("Recent changes", self.src)
        self.assertIn('<details className="card disclosure"', self.src)

    def test_the_list_is_printed_in_the_servers_order(self):
        """The server filters and sorts the catalog by the household's own
        month and its own "unnamed" test. A second pass here, by the
        device's clock and a client pattern, dropped rows the server sent
        (near midnight, or in another time zone)."""
        self.assertIn("const rows = list.data?.merchants ?? [];", self.src)
        for cut in ("localYmd(", "looksUnnamed", "r.filter(",
                    ".sort((a, b)"):
            self.assertNotIn(cut, self.src)


class MobileMerchantsShape(unittest.TestCase):
    def setUp(self):
        try:
            self.list = _src("mobile", "src", "app", "merchants.tsx")
            self.screen = _src("mobile", "src", "app", "merchant.tsx")
            self.pure = _src("mobile", "src", "lib", "pure.ts")
            self.layout = _src("mobile", "src", "app", "_layout.tsx")
        except FileNotFoundError:
            self.skipTest("mobile/ not present")

    def test_the_list_mirrors_the_web(self):
        for word in ("Needs a look", '"details"', "New detection", "History",
                     "After merge", "Merge all", "Recent changes",
                     "MERCHANT_ORDERS", "MERCHANT_FILTERS"):
            self.assertIn(word, self.list)
        # printed in the server's order, never filtered or sorted again by
        # the phone's own clock (the web does the same)
        self.assertIn("const rows = query.data?.merchants ?? [];", self.list)
        self.assertNotIn("sortMerchants", self.list)
        self.assertNotIn("sortMerchants", self.pure)
        # a row opens the merchant's own screen, which the stack knows
        self.assertIn('pathname: "/merchant"', self.list)
        self.assertIn('name="merchant"', self.layout)

    def test_the_screen_has_the_two_actions(self):
        self.assertIn("Merge into…", self.screen)
        self.assertIn("Rename", self.screen)
        self.assertRegex(self.screen, PICKER_CALL.replace("CLIENT", r"client!\."))

    def test_the_orders_and_filters_are_the_webs(self):
        web = _src("webapp", "src", "pages", "Merchants.tsx")
        for word in ("biggest spend", "recently seen", "one-off", "unnamed", "seen this month"):
            self.assertIn(word, self.pure)
            self.assertIn(word, web)


if __name__ == "__main__":
    unittest.main()
