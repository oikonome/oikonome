"""A pinned charge is one charge's exception. It sits under the chosen
payee while its bank line still reads as the bank's payee, and none of the
readers that learn from the ledger may take it as evidence: not the
adoption of an unnamed row by its line, not the merge proposer, not the
split repair (specs/merchant-identity.md, "A person's answer for one
charge").
"""
import ast
import pathlib
import re
import unittest

from oikonome.engine import (merchant_identity, merchant_merge,
                             merchant_split_repair)

from .payee_fixtures import BANK_LINE, BANK_NAME, MAILER, Shop
from .util import make_db

# Every read of the ledger in the three identity modules either leaves
# pinned rows out (merchant_sql.NOT_PINNED / PINNED in the same function)
# or is named here, with how many such reads the function has and why a
# pinned row belongs in them.
READS_PINNED_ROWS = {
    ("merchant_identity", "_hold_followers"): (
        2, "the row asked about comes from resolve, which skips pinned "
           "rows; the other side is its hold, and a hold is never pinned"),
    ("merchant_identity", "identity_answers"): (
        2, "the same pair: an asking row resolve selected, and its hold"),
    ("merchant_identity", "_prune_empty_locked"): (
        2, "a liveness test: a live pinned row holds its merchant alive"),
    ("merchant_identity", "re_resolve_recleaned"): (
        2, "selects by key; resolve skips the pinned rows and files them "
           "by that key, and the emptiness test counts every pointer"),
    ("merchant_identity", "before_feed"): (
        1, "what the feed's own rows say before it writes them again"),
    ("merchant_identity", "_before_stale"): (
        1, "whether the merchant has a charge beside the batch's: a pinned "
           "one is a charge of its own too"),
    ("merchant_identity", "resolve_again"): (
        2, "where the batch's rows were and went; resolve skips the pinned "
           "rows and files them by their key"),
    ("merchant_identity", "_renamed_to"): (
        1, "a liveness test: a pinned row holds its merchant"),
    ("merchant_identity", "_reconcile"): (
        1, "the orphan re-resolve selects by key, like any row"),
    ("merchant_identity", "_rule_holders"): (
        1, "a person rule follows every row of the key that moved"),
    ("merchant_identity", "_rules_follow_strings"): (
        1, "the same rows, read after the move"),
    ("merchant_identity", "_retire_if_empty"): (
        1, "a liveness test: a pinned row is a pointer"),
    ("merchant_identity", "stats"): (
        1, "a coverage ratio over every row"),
    ("merchant_identity", "_LIVE_OR_SETTLED"): (
        1, "the posted charge that vouches for a hold; the hold is the "
           "evidence, and each reader using this leaves pinned rows out"),
    ("merchant_split_repair", "_renamed_feed_twins"): (
        2, "whether the merchant has a live row, and an ordinary posted "
           "charge of its own: a merchant holding a pinned row is refused "
           "outright by the guard beside them"),
    ("merchant_split_repair", "_first_entity_twins"): (
        1, "the candidate's own rows; a merchant holding a pinned row is "
           "refused outright by the guard beside it"),
    ("merchant_merge", "load_live"): (
        1, "money-in rows only; a pinned row is a charge"),
    ("merchant_merge", "cities_known"): (
        1, "cities the feed put on rows, whatever merchant they sit under"),
    ("merchant_merge", "side_facts"): (
        2, "the facts printed on an offer count what is filed there"),
    ("merchant_merge", "_has_rows"): (
        1, "whether a side holds a counted row; a pinned row is one"),
}
_READ = re.compile(r"\b(?:FROM|JOIN)\s+transactions\b")
# a guard is the fragment used in code; a docstring names it in brackets
_GUARD = re.compile(
    r"(?<!\()merchant_sql\.(?:NOT_PINNED|PINNED|pinned\(|not_pinned\()")


def _units(module):
    """(name, source) for every top-level function and assignment."""
    src = pathlib.Path(module.__file__).read_text()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.Assign)):
            name = (node.name if isinstance(node, ast.FunctionDef)
                    else getattr(node.targets[0], "id", "?"))
            yield name, ast.get_source_segment(src, node) or ""


class PinnedChargeIsNotEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        for n, day in enumerate(("2026-09-04", "2026-10-06", "2026-11-03")):
            self.s.fabrikam(f"f{n}", day, 40.0 + n)
        self.s.resolve()
        self.s.pin(self.t)
        self.fabrikam = self.s.mid("f0")
        self.mailer = self.s.mid("own0")

    def test_an_unnamed_charge_under_the_line_still_joins_the_banks_payee(self):
        before = self.s.live_merchants()
        self.s.row("bare", "2026-11-18", 12.30, BANK_LINE, None)
        self.s.resolve(txn_ids=["bare"])
        self.assertEqual(self.s.mid("bare"), self.fabrikam)
        self.assertEqual(self.s.live_merchants(), before)

    def test_a_whole_ledger_pass_reaches_the_same_answer(self):
        self.s.row("bare", "2026-11-18", 12.30, BANK_LINE, None)
        self.s.resolve(only_unresolved=False)
        self.assertEqual(self.s.mid("bare"), self.fabrikam)
        self.assertEqual(self.s.mid(self.t), self.mailer)

    def test_the_merge_proposer_does_not_read_the_pinned_row(self):
        cands = {c["name"]: c for c in merchant_merge.load_live(self.conn)}
        self.assertEqual(cands[MAILER]["rows"], 1)
        self.assertFalse(any("FABRIKAM" in s.upper()
                             for s in cands[MAILER]["samples"]))
        merchant_merge.run(self.conn)
        pairs = self.conn.execute(
            "SELECT from_merchant_id, into_merchant_id"
            "  FROM merchant_merge_proposals").fetchall()
        both = {self.fabrikam, self.mailer}
        self.assertFalse(any(
            {p["from_merchant_id"], p["into_merchant_id"]} == both
            for p in pairs))

    def test_the_split_repair_sees_no_split_under_the_line(self):
        plan = merchant_split_repair.plan(self.conn)
        touched = [p["descriptor"] for p in plan["merges"] + plan["refused"]]
        self.assertNotIn(BANK_LINE, touched)
        merchant_split_repair.repair(self.conn, apply=True)
        self.assertEqual(self.s.merchant(self.t), MAILER)
        self.assertEqual(self.s.merchant("f0"), BANK_NAME)

    def test_every_ledger_read_in_the_identity_modules_is_accounted_for(self):
        seen = set()
        for module in (merchant_identity, merchant_split_repair,
                       merchant_merge):
            mod = module.__name__.rsplit(".", 1)[-1]
            for name, src in _units(module):
                reads = len(_READ.findall(src))
                if not reads:
                    continue
                guards = len(_GUARD.findall(src))
                allowed, _why = READS_PINNED_ROWS.get((mod, name), (0, ""))
                seen.add((mod, name))
                self.assertEqual(
                    max(reads - guards, 0), allowed,
                    f"{mod}.{name}: {reads} read(s) of transactions, "
                    f"{guards} pinned-row guard(s); leave pinned rows out "
                    "with merchant_sql.NOT_PINNED or name the read in "
                    "READS_PINNED_ROWS with its reason")
        self.assertEqual(set(READS_PINNED_ROWS) - seen, set(),
                         "an entry names a function with no ledger read")


if __name__ == "__main__":
    unittest.main()
