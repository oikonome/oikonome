"""Today's receipt is not paired with yesterday's charge.

The same coffee at the same price two mornings running: yesterday's charge
is in the ledger when today's receipt is read, today's is not. Taken at
once, the receipt stayed on yesterday's charge when its own posted. A
charge from before the receipt waits a couple of days for the receipt's
own and is no rival to one from the day or after. The store's only charge
of that price, dated the day before, waits one day: some banks date every
charge early. A charge with no store to compare waits too, unless it is of
the receipt's own day. A paired receipt stays where it is. What was quick stays quick: the
store's own charge of the day or after pairs at once.

Every store and amount is invented.
"""
import datetime as dt
import unittest

from oikonome.engine import receipt_match, receipts

from .test_a_receipt_snapped_early_meets_its_charge import (
    _attached, _enable_llm, _sync, _txn, _vision)
from .util import make_db, write_config

D = dt.date.today()
STORE, LINE = "Juniper Cafe", "JUNIPER CAFE 31"


def _day(n):
    return dt.timedelta(days=n)


class NotPairedWithAnEarlierPurchase(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        _enable_llm(self.conn)
        self.addCleanup(self.conn.close)
        self.n = 0

    def _read(self, date, store=STORE, total=4.60):
        self.n += 1
        rid = receipts.add(self.conn, None, b"\x89PNG-%d" % self.n,
                           "image/png")
        receipts.parse_one(self.conn, rid, transport=_vision({
            "merchant": store, "date": date and date.isoformat(),
            "total": total, "tax": None, "tip": None, "items": []}))
        return rid

    def _post(self, tid, date, name=LINE, bought=None, pending=False):
        raw = {"authorized_date": bought.isoformat()} if bought else None
        _sync(self.conn, _txn(tid, 4.60, name, date=date, raw=raw,
                              pending=pending))

    def _on(self, rid):
        return _attached(self.conn, rid)[0]

    def _pass(self, days):
        receipt_match.match_waiting(self.conn, today=D + _day(days))

    # -- what no longer goes wrong

    def test_todays_receipt_waits_for_its_own_charge(self):
        self._post("yday", D - _day(1))
        rid = self._read(D)
        self.assertIsNone(self._on(rid))
        # offered meanwhile, for a person to tap
        w = receipt_match.waiting(self.conn)["waiting"][0]
        self.assertEqual([c["txn_id"] for c in w["candidates"]], ["yday"])
        self.assertFalse(w["tie"])
        self._post("today", D)
        self.assertEqual(self._on(rid), "today")

    def test_two_mornings_read_newest_first_each_take_their_own(self):
        self._post("yday", D - _day(1))
        new, old = self._read(D), self._read(D - _day(1))
        self.assertEqual((self._on(new), self._on(old)), (None, "yday"))
        self._post("today", D)
        self.assertEqual((self._on(new), self._on(old)), ("today", "yday"))

    def test_yesterdays_purchase_posting_today_is_still_yesterdays(self):
        # the bank says the day it was bought beside the day it posted
        self._post("yday", D, bought=D - _day(1))
        rid = self._read(D)
        self.assertIsNone(self._on(rid))
        self._post("today", D + _day(1), bought=D)
        self.assertEqual(self._on(rid), "today")

    def test_no_store_and_another_days_charge_waits(self):
        self._post("gas", D - _day(1), name="CORNER GAS")
        rid = receipts.add(self.conn, None, b"\x89PNG-x", "image/png")
        receipts.set_details(self.conn, rid, total=4.60, date=D)
        receipt_match.match_receipt(self.conn, rid)
        self.assertIsNone(self._on(rid))
        self._post("own", D, name="BASKET MARKET")
        self.assertEqual(self._on(rid), "own")

    def test_an_attached_receipt_stays_when_another_charge_posts(self):
        # a later charge at the same price is as likely the next visit
        self._post("own", D - _day(1))
        rid = self._read(D)
        self._pass(1)
        self.assertEqual(self._on(rid), "own")
        self._post("next", D + _day(2))
        self._pass(4)
        self.assertEqual(_attached(self.conn, rid), ("own", "auto"))
        nxt = self._read(D + _day(3))
        self._pass(4)
        self.assertEqual((self._on(rid), self._on(nxt)), ("own", "next"))

    # -- what stays as quick as it was

    def test_the_stores_own_charge_of_the_day_or_after_pairs_at_once(self):
        for i, gap in enumerate((0, 0, 1, 2)):
            with self.subTest(gap=gap, hold=i == 0):
                date = D - _day(20 - 5 * i)
                tid = f"own{i}"
                self._post(tid, date + _day(gap), pending=i == 0)
                rid = self._read(date)
                self.assertEqual(self._on(rid), tid)

    def test_no_store_and_a_charge_of_its_own_day_pairs_at_once(self):
        self._post("own", D, name="BASKET MARKET")
        self.assertEqual(self._on(self._read(D, store=None)), "own")

    def test_the_stores_only_charge_dated_the_day_before_waits_one_day(self):
        # a bank that dates charges early, at every visit
        self._post("own", D - _day(1))
        rid = self._read(D)
        self._pass(0)
        self.assertIsNone(self._on(rid))
        self._pass(1)
        self.assertEqual(self._on(rid), "own")

    def test_a_charge_from_two_days_before_waits_the_full_time(self):
        self._post("before", D - _day(2))
        rid = self._read(D)
        self._pass(receipt_match.OWN_CHARGE_DAYS)
        self.assertIsNone(self._on(rid))
        self._pass(receipt_match.OWN_CHARGE_DAYS + 1)
        self.assertEqual(self._on(rid), "before")

    def test_a_receipt_with_no_date_read_takes_a_charge_from_before_its_photo(self):
        # photographed a day after the purchase: the photo's day says
        # nothing against the charge
        self._post("own", D - _day(1))
        self.assertEqual(self._on(self._read(None)), "own")

    def test_two_purchases_from_the_day_or_after_are_still_a_tie(self):
        self._post("a", D)
        self._post("b", D + _day(1))
        rid = self._read(D)
        self.assertIsNone(self._on(rid))
        self.assertTrue(receipt_match.waiting(self.conn)["waiting"][0]["tie"])


if __name__ == "__main__":
    unittest.main()
