"""A return slip is money back from the moment it is read or typed.

A slip whose total is negative was counted as so much bought while it
waited, had no charge offered, and could not be typed in by hand. It counts
as a return, is offered the refunds it could be, and is paired by the
person: the rules never take money in on their own.

Every store and amount is invented.
"""
import datetime as dt
import unittest

from oikonome.engine import receipt_match, receipts

from .test_a_receipt_no_ai_can_read_takes_its_details_by_hand import (
    _app, _signup, png)
from .test_a_receipt_snapped_early_meets_its_charge import (
    _enable_llm, _vision)
from .util import add_txn, make_db, seed_accounts, write_config

D = dt.date.today()


class AReturnSlipIsMoneyBack(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        _enable_llm(self.conn)
        self.addCleanup(self.conn.close)
        self.n = 0

    def _slip(self, total, amount=None):
        self.n += 1
        rid = receipts.add(self.conn, None, b"\x89PNG-%d" % self.n,
                           "image/png")
        receipts.parse_one(self.conn, rid, transport=_vision({
            "merchant": "Otter Hardware", "date": D.isoformat(),
            "total": total, "tax": None, "tip": None,
            "items": [{"description": "drill",
                       "amount": total if amount is None else amount}]}))
        receipts.set_tag(self.conn, rid, 0, "business")
        return rid

    def _waiting(self, rid):
        return next(w for w in receipt_match.waiting(self.conn)["waiting"]
                    if w["id"] == rid)

    def test_bought_and_returned_nets_to_nothing_while_both_wait(self):
        self._slip(60.0)
        self._slip(-60.0)
        got = receipts.search_items(self.conn)["groups"]
        self.assertEqual([(g["bought"], g["total"]) for g in got], [(0, 0.0)])
        self.assertEqual(
            receipts.report(self.conn, "business", D.year, D.month)["total"], 0)

    def test_lines_printed_positive_under_a_negative_total_are_money_back(self):
        self._slip(-60.0, 60.0)
        self.assertEqual(
            receipts.search_items(self.conn)["rows"][0]["amount"], -60.0)

    def test_lines_read_negative_under_a_positive_total_are_a_purchase(self):
        self._slip(60.0, -60.0)
        self.assertEqual(
            receipts.search_items(self.conn)["rows"][0]["amount"], 60.0)

    def test_it_is_offered_refunds_and_never_paired_by_itself(self):
        rid = self._slip(-60.0)
        add_txn(self.conn, D, 60.0, "OTTER HARDWARE", txn_id="buy")
        add_txn(self.conn, D, -60.0, "OTTER HARDWARE", txn_id="back")
        add_txn(self.conn, D, -75.0, "OTTER HARDWARE", txn_id="other")
        for days in (0, 30):
            receipt_match.match_waiting(self.conn,
                                        today=D + dt.timedelta(days=days))
        w = self._waiting(rid)
        self.assertEqual((w["total"], w["needs_details"]), (-60.0, False))
        self.assertEqual([c["txn_id"] for c in w["candidates"]], ["back"])
        self.assertTrue(receipt_match.match_by_hand(self.conn, rid, "back"))
        self.assertEqual(receipts.for_txn(self.conn, "back")[0]["items"][0]
                         ["amount"], -60.0)

    def test_a_purchase_is_not_offered_a_refund(self):
        rid = self._slip(60.0)
        add_txn(self.conn, D, -60.0, "OTTER HARDWARE", txn_id="back")
        self.assertEqual(self._waiting(rid)["candidates"], [])


class AReturnsTotalIsTypedTests(unittest.TestCase):
    def test_a_negative_total_is_saved_and_zero_refused(self):
        client, tid = _signup(_app(), "retslip")
        from oikonome.db import tenancy
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            add_txn(conn, D, -60.0, "OTTER HARDWARE", txn_id="back",
                    account="chk")
        finally:
            conn.close()
        rid = client.post("/api/receipts",
                          files={"file": png()}).json()["id"]
        r = client.post(f"/api/receipts/{rid}/details",
                        json={"total": -60, "date": D.isoformat()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["txn_id"])
        w = r.json()["waiting"][0]
        self.assertEqual((w["total"], w["candidates"][0]["txn_id"]),
                         (-60.0, "back"))
        for bad in (0, -0.001, -1e13):
            self.assertEqual(client.post(
                f"/api/receipts/{rid}/details",
                json={"total": bad, "date": D.isoformat()}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
