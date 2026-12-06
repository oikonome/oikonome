"""A bill's raw as an archive restored it may carry the wrong type.

The restore keeps a bill's raw `merchant_names` and `txn_category` as the
archive had them. A number where a list of names or a category belongs
must not take down the Bills page (the merchant-offer summaries), the
nightly detection's category pass, or the next save of that bill: the
readers take only strings and treat anything else as nothing kept.
"""

import json
import unittest

from oikonome.engine import bills, budget

from .util import add_bill, make_db, write_config


def _set_raw(conn, bill_id, **fields):
    raw = conn.execute("SELECT raw FROM bills WHERE id = %s",
                       (bill_id,)).fetchone()["raw"] or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    raw.update(fields)
    conn.execute("UPDATE bills SET raw = %s WHERE id = %s",
                 (json.dumps(raw), bill_id))


class BillsTolerateARestoredRawOfTheWrongType(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        add_bill(self.conn, "Brightline Water", 40.0)
        self.bid = bills._slug("Brightline Water")

    def test_non_string_merchant_names_do_not_break_the_offer_summary(self):
        offer = {"id": 1, "payee": "Brightline",
                 "evidence": {"merchant_name": "Brightline",
                              "bill_payee": "Brightline Water"}}
        for bad in ([7, None], 5, [7, "Brightline Util"]):
            _set_raw(self.conn, self.bid, merchant_names=bad)
            got = bills.merchant_offer_summaries(self.conn, [offer])[1]
            self.assertTrue(got.startswith("0 charges under Brightline"),
                            (bad, got))
            self.assertEqual(
                [r["name"] for r in budget.bill_refs({"merchant_names": bad})],
                ["Brightline Util"] if bad == [7, "Brightline Util"] else [])
            if bad == [7, "Brightline Util"]:
                self.assertIn("the bill counts Brightline Util today", got)
            else:
                self.assertNotIn("the bill counts", got)

    def test_a_non_string_txn_category_stamps_nothing_and_saves(self):
        for bad in (5, True, ["GROCERIES"]):
            _set_raw(self.conn, self.bid, txn_category=bad)
            bills.apply_txn_categories(self.conn)
            # a save that sends no category carries nothing forward
            add_bill(self.conn, "Brightline Water", 45.0)
            raw = self.conn.execute("SELECT raw FROM bills WHERE id = %s",
                                    (self.bid,)).fetchone()["raw"]
            if isinstance(raw, str):
                raw = json.loads(raw)
            self.assertNotIn("txn_category", raw, bad)


if __name__ == "__main__":
    unittest.main()
