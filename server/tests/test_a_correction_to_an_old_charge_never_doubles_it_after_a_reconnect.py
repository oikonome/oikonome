"""After a bank is reconnected onto a restored account, the bank's later
word about an old charge reaches the one row that stands for it.

The new link delivers up to two years of charges the restored history
already holds. The reconnect guard drops those copies, and the ledger goes
on calling each charge by its restored id. The bank then restates one of
them (a new category, a corrected amount) or takes it back weeks after the
guard has closed, naming its own id. Stored as sent, the charge would be
there twice; ignored, the correction would be lost for good.

What these protect:

  * a restated old charge is corrected in place and stays one row, whether
    it was dropped by its date or as a look-alike, and however long ago the
    account was reconnected;
  * a withdrawn one goes, and what a person set by hand on it stays theirs;
  * a hold that posts later is settled, not left beside its posted charge;
  * a correction no held charge can be matched to never adds a row, and the
    household is told on the bank's own line;
  * on an account reconnected before the guard kept its pairs, a correction
    is matched only to the one charge it can be, a withdrawal never takes a
    charge found by that match, and whatever is left alone is told once;
  * a charge that reaches the bank late is new to the link, so it is kept
    even when its date is inside the restored history;
  * an account that was never reconnected is left alone.
"""

import datetime as dt
import json
import unittest

import httpx

from oikonome.sync import adopt, base, plaid
from oikonome.web import data, pages

from .util import make_db, write_config

TODAY = dt.date.today()


def _day(n):
    return TODAY - dt.timedelta(days=n)


def _acct(aid):
    return {"account_id": aid, "name": "Everyday", "type": "depository",
            "subtype": "checking", "mask": "4411",
            "balances": {"current": 100.0, "available": 100.0,
                         "iso_currency_code": "USD"}}


def _charge(tid, aid, days_ago, amount, name, category="GENERAL_MERCHANDISE"):
    return {"transaction_id": tid, "account_id": aid,
            "date": str(_day(days_ago)), "amount": amount, "name": name,
            "merchant_name": name.title(), "pending": False,
            "pending_transaction_id": None,
            "personal_finance_category": {
                "primary": category, "detailed": f"{category}_OTHER",
                "confidence_level": "HIGH"}}


class CorrectionsAfterAReconnect(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, plaid_client_id="c", plaid_secret="s",
                     plaid_env="sandbox")

    def _link(self, item):
        base.upsert_item(self.conn, item, "plaid", "Example Credit Union",
                         f"access-sandbox-{item}")
        self.conn.execute("UPDATE items SET institution_id = 'ins_9' "
                          "WHERE id = %s", (item,))

    def _sync(self, item, aid, added=(), modified=(), removed=()):
        def answer(req):
            body = {"/accounts/get": {"accounts": [_acct(aid)]},
                    "/transactions/sync": {
                        "added": list(added), "modified": list(modified),
                        "removed": [{"transaction_id": i, "account_id": aid}
                                    for i in removed],
                        "has_more": False, "next_cursor": "c",
                        "transactions_update_status":
                            "HISTORICAL_UPDATE_COMPLETE"},
                    "/item/get": {"item": {"item_id": item, "webhook": ""},
                                  "status": {}}}.get(req.url.path)
            return httpx.Response(200 if body else 404,
                                  text=json.dumps(body or {}))
        return plaid.sync(self.conn, item,
                          transport=httpx.MockTransport(answer))

    # days ago, amount, name: three far enough back to go by their date,
    # and two alike a day apart, which no one could tell apart
    HISTORY = ((90, 31.0, "HARDWARE BARN"), (60, 22.5, "QUILL AND INK"),
               (45, 18.0, "PET SUPPLY"), (4, 5.25, "HAZELNUT HOUSE"),
               (3, 5.25, "HAZELNUT HOUSE"))

    def _reconnected(self, closed_days_ago=3):
        """The account restored, reconnected, its history delivered again
        under the new link's ids, and the guard closed."""
        self._link("i1")
        self._sync("i1", "a1", [_charge(f"one-{d}", "a1", d, amt, name)
                                for d, amt, name in self.HISTORY])
        self.conn.execute("UPDATE items SET access_token = NULL, "
                          "status = 'restored' WHERE id = 'i1'")
        self._link("i2")
        again = {d: _charge(f"two-{d}", "a2", d, amt, name)
                 for d, amt, name in self.HISTORY}
        self._sync("i2", "a2", again.values())
        self.conn.execute("UPDATE account_adoptions SET adopted_at = "
                          "now() - make_interval(days => %s)",
                          (closed_days_ago,))
        self._sync("i2", "a2")
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM account_adoptions "
            "WHERE reconciled_at IS NULL").fetchone()["n"], 0)
        return again

    def _ledger(self):
        return sorted(((TODAY - r["date"]).days, r["amount"], r["name"])
                      for r in self.conn.execute(
                          "SELECT date, amount, name FROM transactions "
                          "WHERE removed = 0 AND account_id IN ('a1', 'a2')"
                      ).fetchall())

    def _forget_the_pairs(self):
        """An account reconnected before the guard kept them."""
        self.conn.execute("UPDATE account_adoptions SET guard_ledger = NULL")

    def _told(self):
        return next(c["repair_text"] for c in pages._connections(self.conn)
                    if c["id"] == "i2")

    def test_a_restated_old_charge_is_corrected_in_place(self):
        again = self._reconnected()
        before = self._ledger()
        self.assertEqual(before, sorted(self.HISTORY))
        self._sync("i2", "a2", modified=[
            {**t, "personal_finance_category": {
                "primary": "ENTERTAINMENT",
                "detailed": "ENTERTAINMENT_OTHER",
                "confidence_level": "HIGH"}} for t in again.values()])
        self.assertEqual(self._ledger(), before)
        self.assertEqual([r["c"] for r in self.conn.execute(
            "SELECT DISTINCT category_primary AS c FROM transactions "
            "WHERE account_id = 'a2'").fetchall()], ["ENTERTAINMENT"])
        self.assertIsNone(self._told())

    def test_it_holds_long_after_the_guard_ran_out_its_time(self):
        again = self._reconnected(closed_days_ago=400)
        self._sync("i2", "a2", modified=[{**again[60], "name": "QUILL & INK"},
                                         {**again[4], "amount": 5.5},
                                         {**again[90], "date": str(_day(88))}])
        self.assertEqual(self._ledger(), sorted(
            ((88, 31.0, "HARDWARE BARN"), (60, 22.5, "QUILL & INK"),
             (45, 18.0, "PET SUPPLY"), (4, 5.5, "HAZELNUT HOUSE"),
             (3, 5.25, "HAZELNUT HOUSE"))))

    def test_a_withdrawn_old_charge_goes(self):
        self._reconnected()
        self._sync("i2", "a2", removed=["two-90", "two-3"])
        self.assertEqual(self._ledger(), sorted(
            h for h in self.HISTORY if h[0] not in (90, 3)))

    def test_what_a_person_set_stays_theirs(self):
        again = self._reconnected()
        data.set_category(self.conn, "one-90", "Workshop")
        self._sync("i2", "a2", modified=[{**again[90], "amount": 33.0}])
        self.assertEqual(dict(self.conn.execute(
            "SELECT amount, category_override FROM transactions "
            "WHERE date = %s AND removed = 0", (_day(90),)).fetchone()),
            {"amount": 33.0, "category_override": "Workshop"})

    def test_two_charges_alike_but_for_a_word_each_get_their_own(self):
        self.HISTORY = ((90, 9.0, "FERRY LINE NORTH"),
                        (90, 9.0, "FERRY LINE SOUTH"))
        # the same two days ago twice: ids by position, not by day
        self._link("i1")
        self._sync("i1", "a1", [
            _charge(f"one-{i}", "a1", *h) for i, h in
            enumerate(self.HISTORY)])
        self.conn.execute("UPDATE items SET access_token = NULL, "
                          "status = 'restored' WHERE id = 'i1'")
        self._link("i2")
        south, north = (_charge("two-a", "a2", *self.HISTORY[1]),
                        _charge("two-b", "a2", *self.HISTORY[0]))
        self._sync("i2", "a2", [south, north])
        self._sync("i2", "a2", modified=[{**south, "amount": 11.0}])
        self.assertEqual(self._ledger(), [(90, 9.0, "FERRY LINE NORTH"),
                                          (90, 11.0, "FERRY LINE SOUTH")])

    def test_a_hold_that_posts_is_settled_onto_the_row_that_stood_for_it(self):
        self._reconnected()
        self.conn.execute("UPDATE transactions SET pending = 1 "
                          "WHERE date = %s", (_day(3),))
        posted = {**_charge("two-posted", "a2", 2, 5.75, "HAZELNUT HOUSE"),
                  "pending_transaction_id": "two-3"}
        self._sync("i2", "a2", [posted], removed=["two-3"])
        self.assertEqual(self._ledger(), sorted(
            [h for h in self.HISTORY if h[0] != 3]
            + [(2, 5.75, "HAZELNUT HOUSE")]))

    def test_an_account_reconnected_before_the_pairs_were_kept(self):
        again = self._reconnected()
        self._forget_the_pairs()
        self._sync("i2", "a2", modified=[{**again[90], "name": "HARDWARE CO"},
                                         {**again[60], "amount": 99.0}])
        # one is found by its day, amount and name; the other's new amount
        # fits nothing here, so it changes nothing and is told
        self.assertEqual(self._ledger(), sorted(
            [(90, 31.0, "HARDWARE CO")]
            + [h for h in self.HISTORY if h[0] != 90]))
        self.assertIn("1 change", self._told())
        # sent again, it is the same change
        self._sync("i2", "a2", modified=[{**again[60], "amount": 99.0}])
        self.assertIn("1 change", self._told())

    def test_a_charge_the_history_never_held_is_told_when_it_changes(self):
        self._reconnected()
        self._link("i2")
        self.conn.execute("UPDATE account_adoptions SET reconciled_at = NULL,"
                          " adopted_at = now()")
        self._sync("i2", "a2", [_charge("two-odd", "a2", 70, 77.0,
                                        "KITE SHOP")])
        self.assertEqual(self._ledger(), sorted(self.HISTORY))
        self.assertIsNone(self._told())
        self._sync("i2", "a2", removed=["two-odd"])
        self.assertIn("1 change", self._told())

    def _old_reconnect(self, *history):
        """An account whose reconnect is older than the stored pairs."""
        # yesterday's charge ends the history, so the ones asked about are
        # old enough to have been dropped by their date
        self.HISTORY = history + ((1, 2.0, "LAST TEA"),)
        again = self._reconnected(closed_days_ago=40)
        self._forget_the_pairs()
        return again

    def _old(self):
        return [r for r in self._ledger() if r[2] != "LAST TEA"]

    def test_a_changed_tip_never_lands_on_another_charge_of_the_shop(self):
        """The bank's new amount is what another charge two days away cost,
        one a person filed by hand: that one is neither restated nor taken
        away with the first."""
        again = self._old_reconnect((90, 4.5, "BLUE CUP"),
                                    (88, 5.0, "BLUE CUP"))
        data.set_category(self.conn, "one-88", "Client meetings")
        before = self._old()
        self._sync("i2", "a2", modified=[{**again[90], "amount": 5.0}])
        self.assertEqual(self._old(), before)
        self.assertIn("1 change", self._told())
        self._sync("i2", "a2", removed=["two-90"])
        self.assertEqual(self._old(), before)
        self.assertEqual(self.conn.execute(
            "SELECT category_override AS c FROM transactions "
            "WHERE id = 'one-88'").fetchone()["c"], "Client meetings")

    def test_two_charges_of_the_shop_that_day_are_neither_touched(self):
        for i, amount in enumerate((5.0, 4.5)):
            with self.subTest(other=amount):
                if i:
                    self.conn.execute("DELETE FROM items")
                    self.conn.execute("DELETE FROM account_adoptions")
                self._old_reconnect((90, 5.0, "BLUE CUP"))
                self.conn.execute(
                    "INSERT INTO transactions (id, account_id, date, amount,"
                    " name, pending, removed) VALUES ('other','a2',%s,%s,"
                    "'BLUE CUP',0,0)", (_day(90), amount))
                before = self._old()
                self._sync("i2", "a2", modified=[
                    _charge("two-90", "a2", 90, 5.0, "BLUE CUP ROASTERS")])
                self.assertEqual(self._old(), before)
                self.assertIn("1 change", self._told())

    def test_the_only_charge_that_day_at_another_price_is_its_own(self):
        self._old_reconnect((90, 4.5, "BLUE CUP"))
        self._sync("i2", "a2", modified=[
            _charge("two-x", "a2", 90, 5.0, "BLUE CUP")])
        self.assertEqual(self._old(), [(90, 4.5, "BLUE CUP")])
        self.assertIn("1 change", self._told())

    def test_two_corrections_that_fit_one_charge_are_both_left(self):
        self._old_reconnect((90, 5.0, "BLUE CUP"))
        self._sync("i2", "a2", modified=[
            _charge(i, "a2", 90, 5.0, "BLUE CUP ROASTERS")
            for i in ("two-x", "two-y")])
        self.assertEqual(self._old(), [(90, 5.0, "BLUE CUP")])
        self.assertIn("2 changes", self._told())

    def test_a_withdrawal_never_takes_a_guessed_charge(self):
        work = {
            "category": lambda: data.set_category(self.conn, "two-90",
                                                  "Workshop"),
            "note": lambda: self.conn.execute(
                "INSERT INTO transaction_notes (txn_id, note) "
                "VALUES ('two-90', 'for the shed')"),
            "receipt": lambda: self.conn.execute(
                "INSERT INTO receipts (txn_id, status, image, mime) "
                "VALUES ('two-90', 'parsed', 'x', 'image/png')"),
            "repayment": lambda: self.conn.execute(
                "INSERT INTO reimburse_flags (txn_id) VALUES ('two-90')"),
            "nothing": lambda: None}
        for name, do in work.items():
            with self.subTest(name):
                self.conn.execute("DELETE FROM receipts")
                self.conn.execute("DELETE FROM transactions")
                self.conn.execute("DELETE FROM items")
                self.conn.execute("DELETE FROM account_adoptions")
                again = self._old_reconnect((90, 31.0, "HARDWARE BARN"))
                self._sync("i2", "a2", modified=[
                    {**again[90], "name": "HARDWARE CO"}])
                self.assertEqual(self._old(), [(90, 31.0, "HARDWARE CO")])
                do()
                self._sync("i2", "a2", removed=["two-90"])
                self.assertEqual(self._old(), [(90, 31.0, "HARDWARE CO")])
                self.assertIn("1 change", self._told())

    def test_a_withdrawal_of_an_old_charge_with_no_pair_is_told_once(self):
        self._old_reconnect((90, 31.0, "HARDWARE BARN"))
        for _ in range(3):
            self._sync("i2", "a2", removed=["two-90"])
            self.assertEqual(self._old(), [(90, 31.0, "HARDWARE BARN")])
            self.assertIn("1 change", self._told())
        # told from the day it first came, and not again after its time
        self.conn.execute(
            "UPDATE account_adoptions SET guard_ledger = jsonb_set("
            "guard_ledger, '{lost,two-90}', to_jsonb(%s::text))",
            (str(_day(adopt.LOST_DAYS + 1)),))
        self._sync("i2", "a2", removed=["two-90"])
        self.assertIsNone(self._told())

    def test_a_withdrawal_the_guard_knows_nothing_of_is_not_told(self):
        """With the pairs kept, an id in none of them was never dropped."""
        self._reconnected()
        self._sync("i2", "a2", removed=["two-never"])
        self.assertIsNone(self._told())

    def test_a_charge_that_posts_late_is_kept_on_its_own_day(self):
        self._reconnected()
        self._sync("i2", "a2", [_charge("two-late", "a2", 45, 64.0,
                                        "LATE FERRY")])
        self.assertIn((45, 64.0, "LATE FERRY"), self._ledger())
        # and the bank may restate it, like any charge the ledger holds
        self._sync("i2", "a2", modified=[_charge("two-late", "a2", 45, 66.0,
                                                 "LATE FERRY")])
        self.assertIn((45, 66.0, "LATE FERRY"), self._ledger())
        self.assertEqual(len(self._ledger()), len(self.HISTORY) + 1)

    def test_older_than_the_restored_history_was_never_dropped(self):
        self._reconnected()
        self._sync("i2", "a2", modified=[_charge("two-old", "a2", 200, 12.0,
                                                 "OLD MILL")])
        self.assertIn((200, 12.0, "OLD MILL"), self._ledger())

    def test_an_account_never_reconnected_is_left_alone(self):
        self._link("i1")
        self._sync("i1", "a1", [_charge("one-1", "a1", 5, 9.0, "FERRY")])
        self._sync("i1", "a1", modified=[_charge("one-2", "a1", 6, 7.0,
                                                 "BAKERY")])
        self.assertEqual(self._ledger(), [(5, 9.0, "FERRY"),
                                          (6, 7.0, "BAKERY")])


if __name__ == "__main__":
    unittest.main()
