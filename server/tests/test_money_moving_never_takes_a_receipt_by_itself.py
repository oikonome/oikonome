"""A receipt whose charge never comes (cash, a card not tracked here) is
not paired with a transfer, a card payment or a brokerage buy that happens
to be of the same cents. They stay on offer. A transfer that names the
receipt's store pairs all the same; paying off the store's own card, which
names it too, does not.

Every store and amount is invented.
"""
import datetime as dt
import json
import unittest

from oikonome.engine import receipt_match, receipts

from .util import add_txn, make_db, write_config

OLD = dt.date.today() - dt.timedelta(days=12)


class MoneyMovingNeverTakesAReceipt(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.addCleanup(self.conn.close)

    def _receipt(self, total=250.0, store="Farm Stand"):
        rid = receipts.add(self.conn, None, b"\x89PNG", "image/png")
        self.conn.execute(
            "UPDATE receipts SET status = 'parsed', parsed = %s::jsonb"
            " WHERE id = %s", (json.dumps(
                {"merchant": store, "total": total,
                 "date": OLD.isoformat()}), rid))
        return rid

    def _on(self, rid):
        receipt_match.match_waiting(self.conn)
        return self.conn.execute("SELECT txn_id FROM receipts WHERE id = %s",
                                 (rid,)).fetchone()["txn_id"]

    def test_a_transfer_a_card_payment_and_a_buy_are_only_offered(self):
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype) VALUES"
            " ('br', 'it1', 'Brokerage', 'investment', 'brokerage')")
        for tid, kw in (("save", {"primary": "TRANSFER_OUT"}),
                        ("card", {"primary": "LOAN_PAYMENTS"}),
                        ("buy", {"primary": None, "account": "br"}),
                        ("said", {"override": "TRANSFER_OUT"})):
            with self.subTest(row=tid):
                add_txn(self.conn, OLD, 250.0, "MOVE MONEY", txn_id=tid, **kw)
                rid = self._receipt()
                self.assertIsNone(self._on(rid))
                w = receipt_match.waiting(self.conn)["waiting"][0]
                self.assertEqual([c["txn_id"] for c in w["candidates"]],
                                 [tid])
                self.assertFalse(w["tie"])
                self.conn.execute("DELETE FROM receipts")
                self.conn.execute("DELETE FROM transactions")

    def test_a_purchase_beside_one_is_taken_not_a_tie(self):
        add_txn(self.conn, OLD, 250.0, "MOVE MONEY", txn_id="save",
                primary="TRANSFER_OUT")
        add_txn(self.conn, OLD, 250.0, "NORTHWIND LLC", txn_id="own")
        rid = self._receipt()
        w = receipt_match.waiting(self.conn)["waiting"][0]
        self.assertEqual([c["txn_id"] for c in w["candidates"]],
                         ["own", "save"])
        self.assertEqual(self._on(rid), "own")

    def test_a_transfer_naming_the_store_pairs(self):
        add_txn(self.conn, OLD, 250.0, "FARM STAND 12", txn_id="own",
                primary="TRANSFER_OUT")
        self.assertEqual(self._on(self._receipt()), "own")

    def test_paying_off_the_stores_own_card_is_only_offered(self):
        # to the cent, and in the band a tip would reach
        for tid, amount, kw in (
                ("exact", 250.0, {"primary": "LOAN_PAYMENTS"}),
                ("near", 260.0, {"primary": "LOAN_PAYMENTS"}),
                ("said", 250.0, {"override": "LOAN_PAYMENTS"})):
            with self.subTest(row=tid):
                add_txn(self.conn, OLD, amount, "FARM STAND CARD PAYMENT",
                        txn_id=tid, **kw)
                rid = self._receipt()
                self.assertIsNone(self._on(rid))
                w = receipt_match.waiting(self.conn)["waiting"][0]
                self.assertEqual([c["txn_id"] for c in w["candidates"]],
                                 [tid])
                self.assertFalse(w["tie"])
                self.conn.execute("DELETE FROM receipts")
                self.conn.execute("DELETE FROM transactions")

    def test_the_purchase_beside_the_store_cards_payment_is_taken(self):
        add_txn(self.conn, OLD, 250.0, "FARM STAND CARD PAYMENT",
                txn_id="paid", primary="LOAN_PAYMENTS")
        add_txn(self.conn, OLD, 250.0, "FARM STAND 12", txn_id="own")
        self.assertEqual(self._on(self._receipt()), "own")


if __name__ == "__main__":
    unittest.main()
