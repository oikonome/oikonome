"""One person's businesses share one Social Security wage base
(specs/business-books.md, "One wage base per person").

Schedule SE adds a person's net self-employment earnings across all their
businesses before the wage base applies once. Figuring each business
against a whole base charges Social Security past the base (high); a split
that gave out less room than one base leaves would charge too little
(low). The split is `selfemploy.person_se_room`, in proportion to each
business's earnings, a loss counted as 0 so it never lowers another
business's estimate, and never reading the person's total low.
"""
import datetime as dt
import random
import unittest
import uuid
from decimal import Decimal

from oikonome.db import tenancy
from oikonome.engine import entities, selfemploy

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

YEAR = 2025                         # a finished year: nothing projected
TODAY = dt.date(2026, 7, 15)
BASE = 176_100.0                    # 2025's wage base


def _cents(v):
    return Decimal(str(v)).quantize(Decimal("0.01"))


class SplitRoomPropertyTests(unittest.TestCase):
    """For any set of businesses, the Social Security earnings the shares
    charge never fall below what one base charges on the combined
    earnings, and equal it when no business has a loss."""

    def test_the_shares_never_charge_less_than_one_base(self):
        rng = random.Random(20251)
        for _ in range(3000):
            n = rng.randint(1, 6)
            net = {f"b{i}": round(rng.uniform(-60_000, 160_000), 2)
                   if rng.random() < 0.8 else 0.0 for i in range(n)}
            room = round(rng.choice((BASE, rng.uniform(0, BASE), 0.0)), 2)
            earn = {k: max(0.0, v) for k, v in net.items()}
            shares = selfemploy._split_room(room, earn)
            self.assertEqual(sum(_cents(v) for v in shares.values()),
                             _cents(room) if any(earn.values())
                             else sum(_cents(v) for v in shares.values()))
            charged = sum(min(_cents(earn[k]), _cents(shares[k]))
                          for k in earn)
            combined = min(max(Decimal(0), sum(_cents(v)
                                               for v in net.values())),
                           _cents(room))
            self.assertGreaterEqual(charged, combined, (room, net, shares))
            if all(v >= 0 for v in net.values()):
                self.assertEqual(charged, min(sum(_cents(v) for v in
                                                  earn.values()),
                                              _cents(room)),
                                 (room, net, shares))

    def test_no_order_of_the_businesses_changes_a_share(self):
        rng = random.Random(7)
        for _ in range(500):
            earn = {uuid.uuid4().hex: round(rng.uniform(0, 90_000), 2)
                    for _ in range(rng.randint(2, 5))}
            room = round(rng.uniform(0, BASE), 2)
            keys = list(earn)
            rng.shuffle(keys)
            self.assertEqual(selfemploy._split_room(room, earn),
                             selfemploy._split_room(
                                 room, {k: earn[k] for k in keys}))


class SharedBaseInTheEstimateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"swb-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self._n = 0

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _business(self, profit, owner="spouse", structure="sole_prop",
                  year=YEAR, day=None):
        self._n += 1
        ent = entities.create_entity(
            self.conn, name=f"Invented Shop {self._n}", structure=structure,
            owner=owner)
        acct = f"biz{self._n}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Biz Checking',"
            "'depository','checking',0)", (acct,))
        entities.assign_account(self.conn, acct, ent["id"])
        day = day or dt.date(year, 3, 1)
        if profit >= 0:
            add_txn(self.conn, day, -profit, "CLIENT", account=acct,
                    primary="INCOME", txn_id=f"rev{self._n}")
        else:
            add_txn(self.conn, day, -profit, "SUPPLIES", account=acct,
                    txn_id=f"exp{self._n}")
        return ent["id"]

    def _est(self, eid, year=YEAR):
        return selfemploy.estimated_tax(self.conn, eid, year, today=TODAY)

    def _se(self, profit, room):
        base = round(profit * 0.9235, 2)
        return round(min(base, room) * 0.124 + base * 0.029, 2)

    def test_two_businesses_share_the_base_in_proportion_to_profit(self):
        a = self._business(150_000.0)
        b = self._business(50_000.0)
        ea, eb = self._est(a), self._est(b)
        ra, rb = 150_000 * 0.9235, 50_000 * 0.9235
        share_a = round(BASE * ra / (ra + rb), 2)
        self.assertEqual(ea["se_tax"], self._se(150_000.0, share_a))
        self.assertEqual(eb["se_tax"],
                         self._se(50_000.0, round(BASE - share_a, 2)))
        # together: one base's Social Security, not two
        ss = round(ea["se_tax"] + eb["se_tax"]
                   - round(ra * 0.029, 2) - round(rb * 0.029, 2), 2)
        self.assertAlmostEqual(ss, BASE * 0.124, delta=0.02)
        self.assertIn(
            "1 other business is set as the spouse's, and together they "
            f"share one wage base: this business's share of the $176,100 "
            f"wage base is ${share_a:,.0f}, in proportion to each one's "
            "profit.", ea["ss_wages_note"])
        self.assertNotIn("figured separately", ea["ss_wages_note"] or "")

    def test_a_loss_never_lowers_another_businesss_estimate(self):
        a = self._business(150_000.0)
        alone = self._est(a)["se_tax"]
        self._business(-40_000.0)
        self.assertEqual(self._est(a)["se_tax"], alone)
        self.assertEqual(alone, self._se(150_000.0, BASE))

    def test_a_business_not_set_is_left_out_and_charged_in_full(self):
        a = self._business(150_000.0)
        b = self._business(150_000.0, owner="unknown")
        self.assertEqual(self._est(a)["se_tax"], self._se(150_000.0, BASE))
        self.assertEqual(self._est(b)["se_tax"], self._se(150_000.0, BASE))

    def test_another_persons_business_has_its_own_base(self):
        a = self._business(150_000.0, owner="spouse")
        self._business(150_000.0, owner="primary")
        self.assertEqual(self._est(a)["se_tax"], self._se(150_000.0, BASE))

    def test_a_partnership_shares_only_the_households_part(self):
        a = self._business(150_000.0)
        llc = self._business(100_000.0, structure="multi_member_llc")
        for name, pct, ours in (("Member A", 40, True),
                                ("Member B", 60, False)):
            self.conn.execute(
                "INSERT INTO entity_membership (entity_id, member_name,"
                " ownership_pct, is_household) VALUES (%s,%s,%s,%s)",
                (llc, name, pct, ours))
        ra = round(150_000 * 0.9235, 2)
        rl = round(40_000 * 0.9235, 2)
        share_a = round(BASE * ra / (ra + rl), 2)
        self.assertEqual(self._est(a)["se_tax"],
                         self._se(150_000.0, share_a))
        est = self._est(llc)
        theirs = round(60_000 * 0.9235, 2)
        # the other member keeps a whole base of their own
        self.assertEqual(est["business_total"], round(
            self._se(40_000.0, round(BASE - share_a, 2))
            + round(theirs * 0.153, 2), 2))

    def test_a_partnership_with_nobody_marked_is_left_out(self):
        a = self._business(150_000.0)
        self._business(100_000.0, structure="multi_member_llc")
        est = self._est(a)
        self.assertEqual(est["se_tax"], self._se(150_000.0, BASE))
        self.assertIn("1 other business set as the spouse's is figured "
                      "separately", est["ss_wages_note"])

    def test_the_w2_wages_close_the_base_once_for_every_business(self):
        a = self._business(60_000.0)
        b = self._business(60_000.0)
        self.conn.execute(
            "INSERT INTO income_documents (id, year, form, owner,"
            " owner_chosen, payer, primary_amount, amounts) VALUES"
            " (1, %s, 'W-2', 'spouse', true, 'Invented Mills', 150000,"
            " '{\"1\": 150000, \"3\": 150000}')", (YEAR,))
        room = BASE - 150_000.0
        ea, eb = self._est(a), self._est(b)
        self.assertEqual(ea["se_tax"], self._se(60_000.0, room / 2))
        self.assertEqual(eb["se_tax"], self._se(60_000.0, room / 2))
        self.assertIn("this business's share of the $26,100 left after "
                      "W-2 wages is $13,050", ea["ss_wages_note"])

    def test_small_earnings_beside_a_larger_business_owe_tax(self):
        """The $400 floor is the person's combined earnings: a small
        business beside a larger one owes its share."""
        a = self._business(300.0)
        self._business(50_000.0)
        self.assertGreater(self._est(a)["se_tax"], 0)
        self.assertEqual(self._est(a)["se_tax"], self._se(300.0, BASE))

    def test_random_sets_never_read_the_persons_tax_low(self):
        rng = random.Random(4242)
        for round_ in range(4):
            self.conn.execute("DELETE FROM transactions")
            self.conn.execute("DELETE FROM accounts WHERE id LIKE 'biz%%'")
            self.conn.execute("DELETE FROM business_entity")
            nets = []
            ids = []
            for _ in range(rng.randint(2, 4)):
                profit = float(rng.choice((-20_000, 0, 30_000, 90_000,
                                           140_000, 200_000)))
                ids.append(self._business(profit))
                nets.append(round(profit * 0.9235, 2))
            ests = [self._est(e) for e in ids]
            medicare = sum(round(max(0.0, n) * 0.029, 2) for n in nets)
            ss = sum(e["se_tax"] for e in ests) - medicare
            combined = min(max(0.0, sum(nets)), BASE) * 0.124
            # cents of rounding, one per business, are the only slack,
            # and only upward
            self.assertGreaterEqual(round(ss, 2) + 0.01 * len(ids),
                                    round(combined, 2), (round_, nets))
            if all(n >= 0 for n in nets):
                self.assertAlmostEqual(ss, combined,
                                       delta=0.01 * len(ids))

    def test_the_year_in_progress_splits_its_projection(self):
        a = self._business(80_000.0, year=2026, day=dt.date(2026, 3, 1))
        b = self._business(80_000.0, year=2026, day=dt.date(2026, 3, 1))
        ea = selfemploy.estimated_tax(self.conn, a, 2026, today=TODAY)
        eb = selfemploy.estimated_tax(self.conn, b, 2026, today=TODAY)
        self.assertEqual(ea["annualized_total"], eb["annualized_total"])
        projected = round(ea["annualized_taxable_profit"] * 0.9235, 2)
        self.assertEqual(ea["annualized_total"],
                         self._se(ea["annualized_taxable_profit"],
                                  184_500.0 / 2))
        self.assertGreater(projected * 2, 184_500.0)


if __name__ == "__main__":
    unittest.main()
