"""A contractor's 1099 mark comes back however many merges are undone.

Merging one marked contractor into another keeps the folded mark (its flag,
its TIN's last four, its note) in the surviving mark's journal, and that
journal is the only copy. When the survivor is itself merged on, or a
string clean splits it, the journal has to travel with it: otherwise undoing
everything leaves the first contractor a payee of its own again with no
mark, missing from the year-end list, and nothing says so.

Names and figures are invented.
"""
import datetime as dt
import unittest

from oikonome.engine import (entities, merchant_dedup, merchant_identity,
                             selfemploy)

from .util import add_txn, make_db

YEAR = 2026
A, B, C = "Aspen Tiling", "Birch Roofing", "Cedar Masonry"
RAW = {A: "ASPEN TILING", B: "BIRCH ROOFING", C: "CEDAR MASONRY"}
TIN = {A: "1111", B: "2222", C: "3333"}


class _Marks(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('biz','it1','Biz Checking',"
            "'depository','checking',4000)")
        self.eid = entities.create_entity(
            self.conn, name="Fabrikam Renovations", structure="sole_prop",
            business_start_date="2025-01-01")["id"]
        entities.assign_account(self.conn, "biz", self.eid)

    def tearDown(self):
        self.conn.close()

    def _pay(self, raw, month=3):
        add_txn(self.conn, dt.date(YEAR, month, 1), 700.0, raw,
                account="biz", primary="GENERAL_SERVICES", merchant=raw,
                txn_id=f"t-{raw}-{month}")

    def _marks(self):
        return {r["merchant"]: (r["reportable"], r["tin_last4"])
                for r in self.conn.execute(
                    "SELECT v.reportable, v.tin_last4, m.name AS merchant "
                    "FROM vendor_1099 v JOIN merchants m "
                    "ON m.id = v.merchant_id").fetchall()}

    def _rename(self, old, new):
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, old, new)

    def _undo(self, raw):
        """Undo the latest change of one bank string."""
        cid = self.conn.execute(
            "SELECT max(id) AS id FROM merchant_renames "
            "WHERE raw_merchant = %s", (raw,)).fetchone()["id"]
        with self.conn.transaction():
            return merchant_dedup.undo(self.conn, cid)


class MergedOnTests(_Marks):
    def setUp(self):
        super().setUp()
        for name in (A, B, C):
            self._pay(RAW[name])
        merchant_identity.resolve(self.conn)

    def _mark(self, *names):
        for n in names:
            selfemploy.mark_vendor(self.conn, self.eid, n, tin_last4=TIN[n])

    def _merge_twice(self):
        self._rename(A, B)
        self._rename(B, C)

    def _own(self, *names):
        return {n: (True, TIN[n]) for n in names}

    def test_three_marks_come_back_with_their_own_tins(self):
        self._mark(A, B, C)
        self._merge_twice()
        self.assertEqual(self._marks(), self._own(C))
        for raw in (RAW[A], RAW[B]):
            self._undo(raw)
        self.assertEqual(self._marks(), self._own(B, C))
        self._undo(RAW[A])
        self.assertEqual(self._marks(), self._own(A, B, C))

    def test_the_first_contractor_may_go_all_the_way_home_first(self):
        self._mark(A, B, C)
        self._merge_twice()
        for raw in (RAW[A], RAW[A], RAW[B]):
            self._undo(raw)
        self.assertEqual(self._marks(), self._own(A, B, C))

    def test_a_mark_that_only_passed_through_goes_back_to_its_own_payee(self):
        """The middle payee was never marked: its undo leaves it unmarked."""
        self._mark(A, C)
        self._merge_twice()
        for raw in (RAW[A], RAW[B], RAW[A]):
            self._undo(raw)
        self.assertEqual(self._marks(), self._own(A, C))

    def test_a_merge_onto_an_unmarked_payee_keeps_the_earlier_merge(self):
        self._mark(A, B)
        self._merge_twice()
        for raw in (RAW[A], RAW[B], RAW[A]):
            self._undo(raw)
        self.assertEqual(self._marks(), self._own(A, B))

    def test_a_journal_an_older_release_stored_is_undone_in_any_order(self):
        """It kept one entry per merge, each with every string that moved, so
        whose each was is lost: nobody gets a number that is not his, and who
        misses his is named."""
        from oikonome.engine.compat import jsonb
        self._mark(A, B, C)
        self._merge_twice()
        was = {n: {"reportable": True, "tin_last4": TIN[n]} for n in RAW}
        self.conn.execute("UPDATE vendor_1099 SET merged_from = %s", (jsonb([
            {"from": A, "id": None, "raws": [RAW[A]], "had_into": True,
             "mark": was[A], "into_prior": was[B]},
            {"from": B, "id": None, "raws": [RAW[A], RAW[B]],
             "had_into": True, "mark": was[B], "into_prior": was[C]}]),))
        said = "".join(self._undo(raw)["note"] or ""
                       for raw in (RAW[B], RAW[A], RAW[A]))
        for name, (_marked, tin) in self._own(A, B, C).items():
            has = self._marks().get(name, (None, None))[1]
            self.assertIn(has, (tin, None))
            if has is None:
                self.assertIn(name, said)

    def test_the_note_comes_back_with_the_mark(self):
        self._mark(A, B)
        self.conn.execute("UPDATE vendor_1099 SET note = 'paid by check' "
                          "WHERE merchant = %s", (A,))
        self._rename(A, B)
        self._undo(RAW[A])
        self.assertEqual(self.conn.execute(
            "SELECT note FROM vendor_1099 WHERE merchant = %s",
            (A,)).fetchone()["note"], "paid by check")

    def test_a_fold_made_while_marking_keeps_the_earlier_merge(self):
        """Two marks left following one payee fold when it is marked; the
        folded one's journal waits for its own undo, not the first."""
        self._mark(A, B, C)
        self._rename(A, B)
        from unittest import mock
        with mock.patch.object(selfemploy, "follow_merchant_rename",
                               return_value=0):
            self._rename(B, C)
        self._mark(C)
        self.assertEqual(self._marks(), self._own(C))
        for raw in (RAW[A], RAW[B], RAW[A]):
            self._undo(raw)
        self.assertEqual(self._marks(), self._own(A, B, C))


class SplitOnTests(_Marks):
    """One merchant a string clean split, one part of which a later clean
    split again."""

    OLD = "Joinery"
    RAWS = ("JOINERY ONE", "JOINERY TWO")

    def setUp(self):
        super().setUp()
        for raw in self.RAWS:
            self._pay(raw)
        self._canon({r: self.OLD for r in self.RAWS})
        merchant_identity.resolve(self.conn)
        selfemploy.mark_vendor(self.conn, self.eid, self.OLD,
                               tin_last4="4444")

    def _canon(self, names):
        """The string clean's new answers; the rows follow them."""
        was = {}
        for raw, name in names.items():
            r = self.conn.execute(
                "SELECT merchant_id FROM merchant_canonical "
                "WHERE raw_merchant = %s", (raw,)).fetchone()
            was[raw] = r and r["merchant_id"]
            self.conn.execute(
                "INSERT INTO merchant_canonical (raw_merchant, canonical, "
                "method) VALUES (%s,%s,'layer1') ON CONFLICT (tenant_id, "
                "raw_merchant) DO UPDATE SET canonical = EXCLUDED.canonical",
                (raw, name))
        if all(was.values()):
            merchant_identity.re_resolve_recleaned(self.conn, was)

    def test_a_mark_stays_put_through_two_splits_and_their_undo(self):
        one, two = self.RAWS
        # the first clean makes two parts of the three strings, the second
        # makes two of the first part
        self._pay("JOINERY ONE B")
        self.conn.execute(
            "INSERT INTO merchant_canonical (raw_merchant, canonical, "
            "method) VALUES ('JOINERY ONE B', %s, 'layer1')", (self.OLD,))
        merchant_identity.resolve(self.conn)
        self._canon({one: "Joinery One", "JOINERY ONE B": "Joinery One",
                     two: "Joinery Two"})
        self._canon({one: "Joinery One A", "JOINERY ONE B": "Joinery One B"})
        self.assertEqual(self._marks(), {self.OLD: (True, "4444")})
        for raw in (one, "JOINERY ONE B"):
            self._undo(raw)
        self.assertEqual(self._marks(), {self.OLD: (True, "4444")})
        for raw in (one, "JOINERY ONE B", two):
            self._undo(raw)
        self.assertEqual(self._marks(), {self.OLD: (True, "4444")})
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM vendor_1099").fetchone()["n"], 1)


class AnyOrderTests(_Marks):
    """Many merges among six payees, undone one string at a time in a random
    order. Whatever the order, the books end as they began, and at every
    step a tax number sits only on the payee it was typed for or on one that
    payee's own charges are filed under."""

    PAYEES = {n.upper(): n for n in (
        "Aspen Tiling", "Birch Roofing", "Cedar Masonry", "Dogwood Paint",
        "Elm Plumbing", "Fir Glazing")}

    def _state(self):
        return sorted((r["name"], r["reportable"], r["tin_last4"], r["note"])
                      for r in self.conn.execute(
                          "SELECT m.name, v.reportable, v.tin_last4, v.note "
                          "FROM vendor_1099 v JOIN merchants m "
                          "ON m.id = v.merchant_id").fetchall())

    def _filed(self):
        return {r["raw"]: r["name"] for r in self.conn.execute(
            "SELECT t.merchant_name AS raw, m.name FROM transactions t "
            "JOIN merchants m ON m.id = t.merchant_id").fetchall()}

    def _check(self, typed, when):
        filed, state = self._filed(), self._state()
        for name, _, tin, _ in state:
            if tin is not None:
                self.assertEqual(filed[typed[tin]], name, when)
        kept = str([r["j"] for r in self.conn.execute(
            "SELECT merged_from AS j FROM vendor_1099").fetchall()]
            + state)
        for tin in typed:
            self.assertIn(tin, kept, when)
        names = [s[0] for s in state]
        self.assertEqual(len(names), len(set(names)), when)

    def _one(self, seed):
        import random
        r = random.Random(seed)
        self.conn.execute("DELETE FROM merchant_renames")
        self.conn.execute("DELETE FROM vendor_1099")
        typed = {}
        for i, (raw, name) in enumerate(self.PAYEES.items(), 1):
            if r.random() < .6:
                selfemploy.mark_vendor(
                    self.conn, self.eid, name, tin_last4=f"{1111 * i}",
                    reportable=r.random() < .7)
                typed[f"{1111 * i}"] = raw
                if r.random() < .5:
                    self.conn.execute("UPDATE vendor_1099 SET note = %s "
                                      "WHERE merchant = %s",
                                      (f"note {i}", name))
        start, log = self._state(), [seed]
        for _ in range(r.randint(1, 5)):
            live = sorted(set(self._filed().values()))
            if len(live) < 2:
                break
            a, b = r.sample(live, 2)
            log.append((a, b))
            self._rename(a, b)
            self._check(typed, log)
        while moved := [j["raw"] for j in self.conn.execute(
                "SELECT DISTINCT raw_merchant AS raw FROM merchant_renames "
                "ORDER BY 1").fetchall()]:
            log.append(raw := r.choice(moved))
            self._undo(raw)
            self._check(typed, log)
        self.assertEqual(self._filed(), self.PAYEES, log)
        self.assertEqual(self._state(), start, log)

    def test_every_tax_number_ends_on_the_payee_it_was_typed_for(self):
        for raw in self.PAYEES:
            self._pay(raw)
        merchant_identity.resolve(self.conn)
        for seed in range(60):
            self._one(seed)


if __name__ == "__main__":
    unittest.main()
