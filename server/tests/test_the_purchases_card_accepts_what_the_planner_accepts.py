"""The "which purchases count" card refuses only what the planner refuses.

POST /api/settings takes a budget of the household's own with no category
and no merchant (older phones and the old planner wrote them). Both
planners refuse such a budget only when it is ADDED here: a stored one
renamed is a rename, and a row nobody touched is left to the save-time
merge (deleted elsewhere stays deleted). The card on the same screen must
judge the same way, or a rename is refused there, a row another member
deleted blocks every save, and flipping "Shrink budgets…" — which sends
the same rows — is refused for a budget the person never touched.

The predicate is inline in the card, so the check reads the source."""

import pathlib
import re
import unittest

import oikonome

_APP = pathlib.Path(oikonome.__file__).parent.parent.parent
_CARD = _APP / "webapp/src/components/BudgetFineTune.tsx"


class ThePurchasesCardAcceptsWhatThePlannerAccepts(unittest.TestCase):
    def setUp(self):
        self.src = _CARD.read_text()

    def _is_new(self) -> str:
        m = re.search(r"newBudgetRefusal\(sent\.map\([\s\S]*?isNew:"
                      r"([\s\S]*?)\}\)\)\)", self.src)
        self.assertIsNotNone(m, "the card's refusal check was not found")
        return m.group(1)

    def test_a_renamed_stored_budget_is_not_new(self):
        self.assertIn("b.orig === undefined", self._is_new())

    def test_an_untouched_row_is_never_refused(self):
        self.assertRegex(self._is_new(), r"b\.touched")

    def test_rows_seeded_from_the_server_carry_their_stored_name(self):
        self.assertRegex(self.src, r"orig: r\.name")
        for seed in re.findall(r"setBuckets\(([^;]*?next\.rows[^;]*)\);",
                               self.src):
            self.assertIn("seededRows(", seed)
        self.assertRegex(
            self.src, r"useState<BucketRow\[\]>\(\s*\(\) => seededRows\(")


if __name__ == "__main__":
    unittest.main()
