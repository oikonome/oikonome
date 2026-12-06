"""Two bills that name one loan are not counted as two payments unless the
household says they are.

What breaks if these fail: a mortgage bill found from the bank feed and a
second one typed in by hand for the same loan make the loan look paid
twice a month, so the Debt page quotes a payoff years too early; or a
payment genuinely made in two halves loses a half; or the household's
answer is lost when a bill is renamed, restored or edited, or is written
for bills the page never listed (specs/debt-plan.md, "Two bills that name
one loan").
"""

import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import bills, debt
from oikonome.sync import export, restore

from .test_a_bill_that_pays_a_loan_moves_its_payoff import (
    _app_dsn, _client, _link, _loan, add_bill)
from .util import TODAY, make_db, seed_accounts, write_config

PLAN = {"method": "avalanche", "extra_monthly": 0,
        "debts": {"home": {"apr": 6.0, "min_payment": 1700.0}}}
QUESTION = "Two bills pay this loan — same payment?"
SOON = TODAY + dt.timedelta(days=3)
FEED, HAND, THIRD = 1750.0, 1700.0, 1800.0


def _setup(conn, plan=PLAN):
    conn.execute("UPDATE accounts SET balance_current = 0 WHERE id = 'card'")
    _loan(conn, "home", name="Example Mortgage", subtype="mortgage",
          balance=240_000.0)
    write_config(conn, debt_plan=plan)


def _two(conn, feed=FEED, hand=HAND):
    """A mortgage bill found from the bank feed, and a second one typed in
    by hand for the same loan."""
    add_bill(conn, "Example Mortgage", feed, next_due=SOON)
    add_bill(conn, "Home Loan", hand, next_due=SOON)
    for p in ("Example Mortgage", "Home Loan"):
        _link(conn, p, "home")


def _row(conn):
    return next(d for d in debt.build(conn, TODAY)["debts"]
                if d["id"] == "home")


def _answer(conn, same, uids=None):
    uids = uids if uids is not None else _row(conn)["same_payment"]["bills"]
    debt.answer_same_payment(conn, {}, TODAY, "home", uids, same)


class ADetectedBillAndItsHandEnteredTwin(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_a_feed_bill_and_a_hand_bill_for_one_mortgage_count_once(self):
        _two(self.conn)
        d = _row(self.conn)
        # the larger of the two, never their sum
        self.assertEqual((d["payment"], d["payment_source"]),
                         (FEED, "bills"))
        self.assertEqual(d["payment_from"], "from your Example Mortgage "
                         "bill, $1,750 of each payment, monthly")
        sp = d["same_payment"]
        self.assertEqual(sp["question"], QUESTION)
        self.assertEqual(sp["words"], "Your Example Mortgage and Home Loan "
                         "bills both name this loan. Only the larger, "
                         "Example Mortgage, counts until you say they are "
                         "separate payments.")
        self.assertIsNone(sp["answer"])
        self.assertEqual(len(sp["bills"]), 2)

    def test_marked_separate_payments_both_count(self):
        _two(self.conn)
        _answer(self.conn, False)
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"]),
                         (FEED + HAND, "bills"))
        self.assertEqual(d["payment_from"],
                         "from your Example Mortgage and Home Loan bills")
        sp = d["same_payment"]
        self.assertEqual((sp["question"], sp["answer"]), (None, "separate"))
        self.assertEqual(sp["words"], "You said your Example Mortgage and "
                         "Home Loan bills are separate payments: both count.")

    def test_marked_the_same_payment_stops_the_question(self):
        _two(self.conn)
        _answer(self.conn, True)
        d = _row(self.conn)
        self.assertEqual(d["payment"], FEED)
        sp = d["same_payment"]
        self.assertEqual((sp["question"], sp["answer"]), (None, "same"))
        self.assertEqual(sp["words"], "You said your Example Mortgage and "
                         "Home Loan bills are the same payment: only the "
                         "larger, Example Mortgage, counts.")
        # taken back: asked again
        _answer(self.conn, None)
        self.assertEqual(_row(self.conn)["same_payment"]["question"],
                         QUESTION)

    def test_the_other_bill_counts_once_it_becomes_the_larger(self):
        _two(self.conn)
        _answer(self.conn, True)
        add_bill(self.conn, "Home Loan", 1900.0, next_due=SOON)
        _link(self.conn, "Home Loan", "home")
        d = _row(self.conn)
        self.assertEqual(d["payment"], 1900.0)
        self.assertIn("your Home Loan bill", d["payment_from"])
        # the answer was about the pair, not about which one was larger
        self.assertEqual(d["same_payment"]["answer"], "same")
        self.assertIn("only the larger, Home Loan, counts",
                      d["same_payment"]["words"])

    def test_one_bill_left_counts_alone_and_nothing_is_said(self):
        _two(self.conn)
        _answer(self.conn, True)
        bills.archive_bill(self.conn, "Example Mortgage")
        d = _row(self.conn)
        # the one bill left pays exactly the minimum
        self.assertEqual(d["payment"], HAND)
        self.assertIsNone(d["same_payment"])
        # back from the archive with its mark: the answer stands
        bills.restore_bill(self.conn, "Example Mortgage")
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["same_payment"]["answer"]),
                         (FEED, "same"))

    def test_a_bill_added_later_reopens_the_question_for_all(self):
        _two(self.conn)
        _answer(self.conn, False)
        add_bill(self.conn, "Mortgage Again", THIRD, next_due=SOON)
        _link(self.conn, "Mortgage Again", "home")
        d = _row(self.conn)
        self.assertEqual(d["payment"], THIRD)
        sp = d["same_payment"]
        self.assertEqual(sp["question"],
                         "Three bills pay this loan — same payment?")
        self.assertIn("Only the largest, Mortgage Again, counts", sp["words"])
        self.assertIn('set "This bill pays down" to none', sp["words"])
        _answer(self.conn, False)
        d = _row(self.conn)
        self.assertEqual(d["payment"], FEED + HAND + THIRD)
        self.assertIn("are separate payments: all count",
                      d["same_payment"]["words"])

    def test_an_answer_for_three_does_not_stand_for_the_two_left(self):
        _two(self.conn)
        _answer(self.conn, True)
        add_bill(self.conn, "Mortgage Again", THIRD, next_due=SOON)
        _link(self.conn, "Mortgage Again", "home")
        _answer(self.conn, False)
        bills.archive_bill(self.conn, "Mortgage Again")
        d = _row(self.conn)
        # "separate" was said of three bills; the twins left are another
        # set, never walked as two payments on that answer
        self.assertEqual(d["payment"], FEED)
        self.assertEqual(d["same_payment"]["question"], QUESTION)
        self.assertIsNone(d["same_payment"]["answer"])
        # the three together again: the answer given for them stands
        bills.restore_bill(self.conn, "Mortgage Again")
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["same_payment"]["answer"]),
                         (FEED + HAND + THIRD, "separate"))

    def test_a_rename_keeps_the_answer(self):
        _two(self.conn)
        _answer(self.conn, False)
        self.assertEqual(bills.rename_bill(self.conn, "Home Loan",
                                           "House Payment"), 1)
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["same_payment"]["answer"]),
                         (FEED + HAND, "separate"))

    def test_pointing_a_bill_at_another_loan_drops_its_answer(self):
        _loan(self.conn, "auto")
        _two(self.conn)
        _answer(self.conn, False)
        bills.set_loan_link(self.conn, "Home Loan", "auto", HAND)
        bills.set_loan_link(self.conn, "Home Loan", "home", HAND)
        d = _row(self.conn)
        # the mark went with the old link: asked again, the larger alone
        self.assertEqual(d["payment"], FEED)
        self.assertEqual(d["same_payment"]["question"], QUESTION)
        # the same loan saved again keeps a mark
        _answer(self.conn, False)
        bills.set_loan_link(self.conn, "Home Loan", "home", HAND)
        self.assertEqual(_row(self.conn)["payment"], FEED + HAND)
        bills.set_loan_link(self.conn, "Home Loan", None)
        raw = self.conn.execute("SELECT raw FROM bills WHERE payee = "
                                "'Home Loan'").fetchone()["raw"]
        self.assertNotIn(bills.LOAN_SAME_KEY, raw)

    def test_an_answer_for_other_bills_than_the_ones_listed_is_refused(self):
        _two(self.conn)
        listed = _row(self.conn)["same_payment"]["bills"]
        add_bill(self.conn, "Mortgage Again", THIRD, next_due=SOON)
        _link(self.conn, "Mortgage Again", "home")
        with self.assertRaises(ValueError) as e:
            _answer(self.conn, False, listed)
        self.assertEqual(str(e.exception), debt.SAME_PAYMENT_CHANGED)
        self.assertEqual(_row(self.conn)["payment"], THIRD)
        for uids in ([], listed[:1], listed + ["not-a-bill"]):
            with self.subTest(uids=uids), self.assertRaises(ValueError):
                _answer(self.conn, False, uids)

    def test_an_edit_of_another_field_keeps_the_answer(self):
        _two(self.conn)
        _answer(self.conn, False)
        add_bill(self.conn, "Home Loan", HAND, category="Housing",
                 next_due=SOON)
        self.assertEqual(_row(self.conn)["payment"], FEED + HAND)


class AnAnswerWhileABillIsBeingRePointed(unittest.TestCase):
    """A bill saved onto another loan while the question is answered: the
    answer is refused or waits, and never lands on a bill that no longer
    names the loan."""

    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)
        _loan(self.conn, "auto")
        _two(self.conn)
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        self.other = tenancy.tenant_connect(tid, _app_dsn())
        for c in (self.conn, self.other):
            c.execute("SET lock_timeout = '5s'")
            # session-level on a pooled connection: put back before the
            # close, or the next borrower's waits end after five seconds
            self.addCleanup(self._unbound_and_close, c)

    @staticmethod
    def _unbound_and_close(c):
        try:
            c.execute("RESET lock_timeout")
        finally:
            c.close()

    def _marks(self):
        return {r["payee"]: bills.loan_same_of(r["raw"]) for r in
                self.conn.execute("SELECT payee, raw FROM bills").fetchall()}

    def test_the_answer_waits_for_the_save_and_is_then_refused(self):
        import threading
        import time
        listed = _row(self.conn)["same_payment"]["bills"]
        out = {}

        def answer():
            try:
                debt.answer_same_payment(self.other, {}, TODAY, "home",
                                         listed, False)
                out["done"] = True
            except Exception as e:              # noqa: BLE001
                out["error"] = e

        with self.conn.transaction():
            bills.set_loan_link(self.conn, "Home Loan", "auto", HAND)
            t = threading.Thread(target=answer)
            t.start()
            time.sleep(0.5)
            # held behind the save's row, not answered over stale bills
            self.assertEqual(out, {})
        t.join(10)
        self.assertEqual(str(out.get("error")), debt.SAME_PAYMENT_CHANGED)
        self.assertEqual(set(self._marks().values()), {None})

    def test_the_write_skips_a_bill_that_names_another_loan(self):
        listed = _row(self.conn)["same_payment"]["bills"]
        bills.set_loan_link(self.conn, "Home Loan", "auto", HAND)
        self.assertEqual(
            bills.set_loan_same(self.conn, "home", listed, False), 1)
        self.assertIsNone(self._marks()["Home Loan"])


class APaymentMadeInParts(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_two_half_payments_of_a_known_payment_both_count(self):
        _setup(self.conn)
        _two(self.conn, feed=900.0, hand=900.0)
        d = _row(self.conn)
        # neither reaches the 1,700 payment alone; together about it
        self.assertEqual((d["payment"], d["payment_source"]),
                         (1800.0, "bills"))
        sp = d["same_payment"]
        self.assertEqual(sp["question"], QUESTION)
        self.assertEqual(sp["words"], "Your Example Mortgage and Home Loan "
                         "bills both name this loan. Together they come to "
                         "about the loan's payment, so both count.")
        # and the household may still say they are one
        _answer(self.conn, True)
        self.assertEqual(_row(self.conn)["payment"], 1700.0)

    def test_halves_that_stay_under_the_minimum_ask_nothing(self):
        _setup(self.conn)
        _two(self.conn, feed=850.0, hand=850.0)
        d = _row(self.conn)
        # the minimum is walked whichever way they are counted
        self.assertEqual((d["payment"], d["payment_source"]),
                         (1700.0, "minimum"))
        self.assertIsNone(d["same_payment"])

    def test_parts_far_above_the_payment_count_the_larger_and_ask(self):
        _setup(self.conn)
        _two(self.conn, feed=1200.0, hand=1100.0)
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"]),
                         (1700.0, "minimum"))
        self.assertEqual(d["same_payment"]["question"], QUESTION)
        _answer(self.conn, False)
        self.assertEqual(_row(self.conn)["payment"], 2300.0)

    def test_an_estimated_payment_never_counts_both_unasked(self):
        _setup(self.conn, plan={"method": "avalanche", "extra_monthly": 0,
                                "debts": {}})
        est = _row(self.conn)["min_payment"]
        self.assertEqual(_row(self.conn)["min_basis"], "estimate")
        half = round(est * 0.52, 2)
        _two(self.conn, feed=half, hand=half)
        d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"]),
                         (est, "minimum"))
        self.assertEqual(d["same_payment"]["question"], QUESTION)
        self.assertIn("Only the larger", d["same_payment"]["words"])


class TheAnswerTravelsWithTheBills(unittest.TestCase):
    def test_export_and_restore_keep_the_answer(self):
        src, dest = make_db(), make_db()
        try:
            _setup(src)
            _two(src)
            _answer(src, False)
            restore.restore_zip(dest, export.build_zip(src))
            d = _row(dest)
            self.assertEqual((d["payment"], d["same_payment"]["answer"]),
                             (FEED + HAND, "separate"))
        finally:
            src.close()
            dest.close()


class TheDebtPageAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = _client()
        cls.client.post("/api/signup", data={
            "email": f"twin-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            _setup(conn)
            _two(conn)
        finally:
            conn.close()

    def _home(self, reply=None):
        reply = reply or self.client.get("/api/debt-plan").json()
        return next(d for d in reply["debts"] if d["id"] == "home")

    def _post(self, **body):
        return self.client.post("/api/debt-plan/same-payment", json=body)

    def test_the_page_answers_and_changes_its_mind(self):
        sp = self._home()["same_payment"]
        self.assertEqual(sp["question"], QUESTION)
        r = self._post(account_id="home", bills=sp["bills"], same=False)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._home(r.json())["payment"], FEED + HAND)
        # an older client's bill save sends no such key and keeps the mark
        r = self.client.post("/api/bills/save", json={
            "payee": "Home Loan", "orig_payee": "Home Loan",
            "amount": 1700, "cadence": "MONTHLY:1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._home()["payment"], FEED + HAND)
        r = self._post(account_id="home", bills=sp["bills"], same=None)
        self.assertEqual(self._home(r.json())["same_payment"]["question"],
                         QUESTION)
        r = self._post(account_id="home", bills=sp["bills"], same=True)
        home = self._home(r.json())
        self.assertEqual((home["payment"], home["same_payment"]["answer"]),
                         (FEED, "same"))
        self._post(account_id="home", bills=sp["bills"], same=None)

    def test_a_stale_or_malformed_answer_writes_nothing(self):
        sp = self._home()["same_payment"]
        r = self._post(account_id="home", bills=sp["bills"][:1], same=False)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"], debt.SAME_PAYMENT_CHANGED)
        for body in ({"account_id": "home", "bills": sp["bills"]},
                     {"bills": sp["bills"], "same": True},
                     {"account_id": "home", "same": True},
                     {"account_id": "home", "bills": sp["bills"],
                      "same": "yes"}):
            with self.subTest(body=body):
                self.assertEqual(self._post(**body).status_code, 400)
        self.assertEqual(self._home()["same_payment"]["question"], QUESTION)


if __name__ == "__main__":
    unittest.main()
