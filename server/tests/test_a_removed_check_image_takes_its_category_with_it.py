"""A check image removed from a charge takes back the category its payee
gave.

Read off the wrong check, "transfer to savings" keeps that check out of
spending. Removing the image must undo that: the person's own note or
another image files the check again, and with neither the bank's word
stands, as it did before the image. A category a person set is theirs.

Every payee, amount and check number is invented.
"""
import unittest

import httpx

from oikonome.engine import budget, llm_categorize, receipts

from .test_check_images import CHECK_JSON, _check_transport, _enable_llm
from .util import TODAY, make_db, write_config


class ARemovedCheckImageTakesItsCategoryWithIt(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        _enable_llm(self.conn)
        self.addCleanup(self.conn.close)

    def _charge(self, tid="c1", *, number="31", feed="TRANSFER_OUT",
                account="chk", amount=180.0):
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name,"
            " category_primary, category_plaid, category_source,"
            " check_number, removed, raw) VALUES"
            " (%s,%s,%s,%s,%s,%s,%s,%s,%s,0,'{}'::jsonb)",
            (tid, account, TODAY, amount, "CHECK PAID", feed or "SHOPPING",
             feed, "plaid" if feed else "import", number))
        llm_categorize.check_classify(self.conn)
        return tid

    def _image(self, tid, payee, png=b"\x89PNG-1"):
        rid = receipts.add(self.conn, tid, png, "image/png", kind="check")
        receipts.parse_one(self.conn, rid, transport=_check_transport(
            {**CHECK_JSON, "payee": payee}))
        return rid

    def _is(self, tid="c1"):
        r = self.conn.execute(
            "SELECT category_primary, category_source, category_override"
            " FROM transactions WHERE id = %s", (tid,)).fetchone()
        spent = self.conn.execute(
            "SELECT COALESCE(sum(t.amount), 0) AS s FROM transactions t"
            f" WHERE t.id = %s {budget.SPEND_ONLY_SQL}", (tid,)).fetchone()
        return r["category_primary"], r["category_source"], spent["s"]

    def test_a_check_its_image_called_a_transfer_is_spending_again(self):
        self._charge()
        self.assertEqual(self._is(), ("Checks", "check", 180.0))
        for payee in ("Transfer to savings", "Chase Credit Card"):
            rid = self._image("c1", payee, payee.encode())
            self.assertEqual(self._is()[2], 0)
            self.assertEqual(receipts.delete(self.conn, rid), 1)
            self.assertEqual(self._is(), ("Checks", "check", 180.0))

    def test_a_merchants_category_goes_with_the_image(self):
        self._charge()
        rid = self._image("c1", "ACME PLUMBING")
        self.assertEqual(self._is()[0], "GENERAL_SERVICES")
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), ("Checks", "check", 180.0))

    def test_a_charge_that_is_no_check_gets_the_banks_label_back(self):
        self._charge(number=None, feed="GENERAL_MERCHANDISE")
        rid = self._image("c1", "ACME PLUMBING")
        self.assertEqual(self._is()[1], "check_payee")
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(),
                         ("GENERAL_MERCHANDISE", "plaid", 180.0))

    def test_a_charge_the_bank_never_labelled_is_other(self):
        self._charge(number=None, feed=None)
        rid = self._image("c1", "ACME PLUMBING")
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), ("OTHER", None, 180.0))

    def test_a_check_into_the_households_own_account_is_a_transfer_again(self):
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name,"
            " category_primary, removed, raw) VALUES ('dep','card',%s,-180,"
            " 'DEPOSIT','TRANSFER_IN',0,'{}'::jsonb)", (TODAY,))
        self._charge()
        self.assertEqual(self._is()[1], "check_own")
        rid = self._image("c1", "ACME PLUMBING")
        self.assertEqual(self._is()[2], 180.0)
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), ("TRANSFER_OUT", "check_own", 0))

    def test_the_persons_note_files_it_again(self):
        self._charge()
        llm_categorize.upsert_user_rule(self.conn, "BOB LAWN",
                                        "HOME_IMPROVEMENT")
        rid = self._image("c1", "Transfer to savings")
        self.conn.execute(
            "INSERT INTO transaction_notes (txn_id, note) VALUES ('c1', %s)",
            (llm_categorize.answer_note("BOB LAWN"),))
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), ("HOME_IMPROVEMENT", "check_payee", 180.0))

    def test_another_image_still_there_files_it_again(self):
        self._charge()
        self._image("c1", "ACME PLUMBING")
        wrong = self._image("c1", "Transfer to savings", b"\x89PNG-2")
        self.assertEqual(self._is()[2], 0)
        receipts.delete(self.conn, wrong)
        self.assertEqual(self._is(), ("GENERAL_SERVICES", "check_payee", 180.0))

    def test_a_category_a_person_set_stays(self):
        self._charge()
        rid = self._image("c1", "Transfer to savings")
        self.conn.execute("UPDATE transactions SET category_override ="
                          " 'TRAVEL', override_source = 'user'")
        before = self._is()
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), before)

    def test_a_purchase_receipt_removed_changes_no_category(self):
        self._charge()
        self._image("c1", "ACME PLUMBING")
        before = self._is()
        rid = receipts.add(self.conn, "c1", b"\x89PNG-3", "image/png")
        receipts.delete(self.conn, rid)
        self.assertEqual(self._is(), before)

    def test_an_image_removed_while_its_payee_is_classified_leaves_nothing(self):
        self._charge()
        rid = receipts.add(self.conn, "c1", b"\x89PNG-4", "image/png",
                           kind="check")
        inner = _check_transport()

        def handler(request):
            if "image_url" not in request.content.decode():
                receipts.delete(self.conn, rid)
            return inner.handle_request(request)
        receipts.parse_one(self.conn, rid,
                           transport=httpx.MockTransport(handler))
        self.assertEqual(self._is(), ("Checks", "check", 180.0))


if __name__ == "__main__":
    unittest.main()
