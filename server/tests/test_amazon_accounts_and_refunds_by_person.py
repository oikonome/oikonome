"""Amazon accounts and refunds by person (specs/person-attribution.md,
"Amazon accounts and refunds").

A household's Amazon orders come from more than one Amazon account, often
paid with the same card. Each Amazon account is named once to a person,
and every charge matched to one of its orders is theirs — above the card
user and every store, category and account rule, below a hand edit. A
refund (a credit) follows the charge it is linked to when none of its
links is partial, else the ONE purchase on the same account, at the same
merchant, for the same amount, dated up to 90 days before it; with no
such single purchase the store and category rules decide it, then the
account's person. The people and Shared still add up to every printed
figure.
"""

from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import attribution, people
from oikonome.engine.compat import jsonb

from .test_whose_each_charge_is import (_assert_adds_up, _client, _merchant,
                                        _part, _pin_today, _rule, _spending,
                                        _who)
from .util import TODAY, add_txn, make_db, write_config


def _order(conn, key, account, day, amount, txn_id=None):
    """An Amazon order of `account`, matched to the charge `txn_id`."""
    conn.execute(
        "INSERT INTO amazon_orders (dedup_key, account, date, amount, "
        "is_refund) VALUES (%s, %s, %s, %s, %s)",
        (key, account, day, -abs(amount) if amount > 0 else abs(amount),
         1 if amount < 0 else 0))
    if txn_id:
        conn.execute("INSERT INTO amazon_matches (transaction_id, dedup_key) "
                     "VALUES (%s, %s)", (txn_id, key))


def _list(c):
    r = c.get("/api/people/amazon-accounts")
    assert r.status_code == 200, r.text
    return r.json()


def _name(c, account, member, **kw):
    return c.post("/api/people/amazon-accounts",
                  json={"account": account, "member": member, **kw})


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = people.add(c, "Alex")["id"]
        self.sam = people.add(c, "Sam")["id"]
        self.a = people.parse_id(self.alex)
        self.s = people.parse_id(self.sam)
        self.last = TODAY.replace(day=1) - dt.timedelta(days=12)
        self.c = _client(c)
        _pin_today(self)

    def _at(self, txn_id, merchant):
        self.conn.execute("UPDATE transactions SET merchant_id = %s WHERE "
                          "id = %s", (merchant, txn_id))
        return txn_id

    def _default(self, account, member):
        self.conn.execute(
            "UPDATE accounts SET default_member_id = %s, "
            "default_member_set_at = now() WHERE id = %s", (member, account))


class AmazonAccounts(_Household):
    def test_amazon_orders_follow_the_amazon_account_on_one_card(self):
        # Sam's and Alex's Amazon accounts both pay with the Blue card,
        # whose own person is Alex. Each order's charge goes to its
        # account's person; the totals still add up.
        c = self.conn
        self._default("card", self.alex)
        shop = _merchant(c, "Invented Bazaar")
        one = self._at(add_txn(c, self.last, 43.0, "INVENTED BAZAAR"), shop)
        two = self._at(add_txn(c, self.last + dt.timedelta(days=1), 25.0,
                               "INVENTED BAZAAR"), shop)
        three = self._at(add_txn(c, self.last + dt.timedelta(days=2), 15.0,
                                 "INVENTED BAZAAR"), shop)
        _order(c, "o-1", "amz-one", self.last, 43.0, one)
        _order(c, "o-2", "amz-two", self.last, 25.0, two)
        _order(c, "o-3", "amz-one", self.last, 15.0, three)
        # a store rule for the shop is below the Amazon account
        _rule(c, "merchant", str(shop), ((self.a, 100),))
        listed = _list(self.c)["amazon_accounts"]
        self.assertEqual([(r["account"], r["orders"], r["charges"],
                           r["state"]) for r in listed],
                         [("amz-one", 2, 2, "unnamed"),
                          ("amz-two", 1, 1, "unnamed")])
        # not named yet: the lower steps decide
        self.assertEqual(_who(c, one), ("merchant", [(self.a, 1.0)]))
        dry = _name(self.c, "amz-one", self.sam, dry_run=True)
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertEqual((dry.json()["saved"], dry.json()["would_move"]),
                         (False, 2))
        self.assertEqual(_who(c, one), ("merchant", [(self.a, 1.0)]))
        r = _name(self.c, "amz-one", self.sam)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["would_move"], 2)
        r = _name(self.c, "amz-two", "shared")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_who(c, one), ("amazon_account", [(self.s, 1.0)]))
        self.assertEqual(_who(c, three), ("amazon_account", [(self.s, 1.0)]))
        self.assertEqual(_who(c, two), ("amazon_account", [(None, 1.0)]))
        self.assertEqual(
            attribution.row_people(c, [one])[one]["words"],
            "Sam — Amazon account")
        w = _spending(self.c)
        self.assertEqual(_part(w, "Sam")["total"], 58.0)
        self.assertEqual(_part(w, "Shared")["total"], 25.0)
        self.assertEqual(_part(w, "Alex")["total"], 0.0)
        _assert_adds_up(self, w)
        listed = {r["account"]: r for r in _list(self.c)["amazon_accounts"]}
        self.assertEqual((listed["amz-one"]["state"],
                          listed["amz-one"]["member"]), ("person", self.sam))
        self.assertEqual(listed["amz-two"]["state"], "shared")
        # a hand edit still outranks the Amazon account
        c.execute("UPDATE transactions SET people_override = %s WHERE "
                  "id = %s", (jsonb([{"member": self.alex, "pct": 100}]),
                              one))
        self.assertEqual(_who(c, one), ("user", [(self.a, 1.0)]))

    def test_an_amazon_account_ranks_above_the_card_user(self):
        c = self.conn
        token = "u:00000000:" + "3" * 32
        c.execute("INSERT INTO card_users (account_id, token, member_id, "
                  "named_at) VALUES ('card', %s, %s, now())",
                  (token, self.alex))
        t = add_txn(c, self.last, 18.0, "INVENTED BAZAAR")
        c.execute("UPDATE transactions SET card_user = %s WHERE id = %s",
                  (token, t))
        _order(c, "o-9", "amz-one", self.last, 18.0, t)
        self.assertEqual(_who(c, t), ("card_user", [(self.a, 1.0)]))
        self.assertEqual(_name(self.c, "amz-one", self.sam).status_code, 200)
        self.assertEqual(_who(c, t), ("amazon_account", [(self.s, 1.0)]))

    def test_a_store_receipts_split_lines_take_the_amazon_accounts_person(self):
        c = self.conn
        t = add_txn(c, self.last, 27.0, "INVENTED BAZAAR")
        _order(c, "o-4", "amz-one", self.last, 27.0, t)
        c.execute("INSERT INTO transaction_splits (txn_id, line, category, "
                  "amount, source) VALUES (%s, 1, 'GENERAL_MERCHANDISE', 18, "
                  "'amazon'), (%s, 2, 'FOOD_AND_DRINK', 9, 'amazon')",
                  (t, t))
        _name(self.c, "amz-one", self.alex)
        self.assertEqual(_who(c, t, 1), ("amazon_account", [(self.a, 1.0)]))
        self.assertEqual(_who(c, t, 2), ("amazon_account", [(self.a, 1.0)]))

    def test_the_amazon_account_door_refuses_with_words(self):
        c = self.conn
        _order(c, "o-5", "amz-one", self.last, 12.0)
        r = _name(self.c, "amz-gone", self.sam)
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("no longer listed", r.text)
        people.archive(c, self.sam)
        r = _name(self.c, "amz-one", self.sam)
        self.assertEqual(r.status_code, 409, r.text)
        # below two people the list is hidden and the door refused
        self.assertIs(_list(self.c)["shown"], False)
        self.assertIsNone(_list(self.c).get("amazon_accounts"))
        self.assertEqual(c.execute(
            "SELECT count(*) AS n FROM person_rules").fetchone()["n"], 0)

    def test_the_amazon_door_is_not_read_as_a_person_id(self):
        _order(self.conn, "o-6", "amz-one", self.last, 12.0)
        r = self.c.post("/api/people/amazon-accounts",
                        json={"account": "amz-one", "member": self.sam})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("no such person", r.text)

    def test_an_amazon_account_is_not_a_store_or_category_rule(self):
        # the rules list and its doors keep to stores and categories
        _order(self.conn, "o-7", "amz-one", self.last, 12.0)
        _name(self.c, "amz-one", self.sam)
        self.assertEqual(self.c.get("/api/people/rules").json()["rules"], [])
        r = self.c.post("/api/people/rules", json={
            "kind": "amazon_account", "key": "amz-one", "member": self.alex})
        self.assertEqual(r.status_code, 400, r.text)

    def test_a_restore_keeps_the_amazon_accounts_people(self):
        from oikonome.sync import export, restore
        c = self.conn
        t = add_txn(c, self.last, 22.0, "INVENTED BAZAAR")
        _order(c, "o-8", "amz-one", self.last, 22.0, t)
        _order(c, "o-10", "amz-two", self.last, 11.0)
        _name(self.c, "amz-one", self.sam)
        _name(self.c, "amz-two", "shared")
        data = export.build_zip(c)
        # since the backup amz-one was given to Alex: the household's
        # answer stands over the archive's
        _name(self.c, "amz-one", self.alex)
        restore.restore_zip(c, data)
        self.assertEqual(_who(c, t), ("amazon_account", [(self.a, 1.0)]))
        fresh = make_db()
        self.addCleanup(fresh.close)
        restore.restore_zip(fresh, data)
        got = {r["key"]: r["shares"] for r in fresh.execute(
            "SELECT key, shares FROM person_rules WHERE kind = "
            "'amazon_account'")}
        self.assertEqual(sorted(got), ["amz-one", "amz-two"])
        self.assertEqual(got["amz-two"], [{"member": None, "pct": 100.0}])


class AmazonStartDays(_Household):
    """An Amazon account can be named to a person from a start day. Orders
    before that day are decided as if the account were not named; orders
    on or after it go to the named person."""

    def _two_logins(self):
        c = self.conn
        self._default("card", self.alex)
        self.day = self.last
        before = add_txn(c, self.day - dt.timedelta(days=3), 31.0,
                         "INVENTED BAZAAR")
        on = add_txn(c, self.day, 17.0, "INVENTED BAZAAR")
        after = add_txn(c, self.day + dt.timedelta(days=2), 9.0,
                        "INVENTED BAZAAR")
        work = add_txn(c, self.day - dt.timedelta(days=5), 14.0,
                       "INVENTED BAZAAR")
        _order(c, "h-1", "home", self.day - dt.timedelta(days=3), 31.0,
               before)
        _order(c, "h-2", "home", self.day, 17.0, on)
        _order(c, "h-3", "home", self.day + dt.timedelta(days=2), 9.0,
               after)
        _order(c, "w-1", "work", self.day - dt.timedelta(days=5), 14.0, work)
        return before, on, after, work

    def test_a_login_named_from_a_day_gives_only_its_later_orders(self):
        c = self.conn
        before, on, after, work = self._two_logins()
        r = _name(self.c, "home", self.sam, starts=self.day.isoformat())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["starts"], self.day.isoformat())
        self.assertEqual(r.json()["would_move"], 2)
        # no start day: every order of the login
        self.assertEqual(_name(self.c, "work", "shared").status_code, 200)
        self.assertEqual(_who(c, before), ("account", [(self.a, 1.0)]))
        self.assertEqual(_who(c, on), ("amazon_account", [(self.s, 1.0)]))
        self.assertEqual(_who(c, after), ("amazon_account", [(self.s, 1.0)]))
        self.assertEqual(_who(c, work), ("amazon_account", [(None, 1.0)]))
        w = _spending(self.c)
        _assert_adds_up(self, w)

    def test_an_earlier_order_falls_to_the_store_rule_below(self):
        c = self.conn
        shop = _merchant(c, "Invented Bazaar")
        before, on, _after, _work = self._two_logins()
        self._at(before, shop)
        self._at(on, shop)
        _rule(c, "merchant", str(shop), ((None, 100),))
        _name(self.c, "home", self.sam, starts=self.day.isoformat())
        self.assertEqual(_who(c, before), ("merchant", [(None, 1.0)]))
        self.assertEqual(_who(c, on), ("amazon_account", [(self.s, 1.0)]))

    def test_a_dry_run_counts_only_the_orders_from_the_day(self):
        self._two_logins()
        dry = _name(self.c, "home", self.sam, dry_run=True,
                    starts=self.day.isoformat())
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertEqual((dry.json()["saved"], dry.json()["would_move"]),
                         (False, 2))
        whole = _name(self.c, "home", self.sam, dry_run=True)
        self.assertEqual(whole.json()["would_move"], 3)
        # named from the day, moving the day back counts the earlier order
        _name(self.c, "home", self.sam, starts=self.day.isoformat())
        back = _name(self.c, "home", self.sam, dry_run=True,
                     starts=(self.day - dt.timedelta(days=4)).isoformat())
        self.assertEqual(back.json()["would_move"], 1)

    def test_the_list_says_the_day_an_answer_starts(self):
        self._two_logins()
        _name(self.c, "home", self.sam, starts=self.day.isoformat())
        _name(self.c, "work", self.alex)
        listed = {r["account"]: r for r in _list(self.c)["amazon_accounts"]}
        self.assertEqual((listed["home"]["member"], listed["home"]["starts"]),
                         (self.sam, self.day.isoformat()))
        self.assertIsNone(listed["work"]["starts"])

    def test_saving_without_a_day_clears_the_earlier_one(self):
        c = self.conn
        before, *_rest = self._two_logins()
        _name(self.c, "home", self.sam, starts=self.day.isoformat())
        self.assertEqual(_who(c, before), ("account", [(self.a, 1.0)]))
        r = _name(self.c, "home", self.sam, starts=None)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["starts"])
        self.assertEqual(_who(c, before), ("amazon_account", [(self.s, 1.0)]))
        listed = {r["account"]: r for r in _list(self.c)["amazon_accounts"]}
        self.assertIsNone(listed["home"]["starts"])

    def test_the_door_refuses_a_malformed_start_day_with_words(self):
        self._two_logins()
        for bad in ("04/30/26", "2026-13-01", "soon", 20260430):
            r = _name(self.c, "home", self.sam, starts=bad)
            self.assertEqual(r.status_code, 400, (bad, r.text))
            self.assertIn("start day", r.text)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM person_rules").fetchone()["n"], 0)

    def test_only_an_amazon_answer_has_a_start_day(self):
        import psycopg
        with self.assertRaises(psycopg.errors.CheckViolation):
            with self.conn.transaction():
                self.conn.execute(
                    "INSERT INTO person_rules (kind, key, shares, starts_on) "
                    "VALUES ('category', 'FOOD AND DRINK', '[]', "
                    "'2026-01-01')")

    def test_a_restore_keeps_the_day_an_answer_starts(self):
        from oikonome.sync import export, restore
        c = self.conn
        before, on, *_rest = self._two_logins()
        _name(self.c, "home", self.sam, starts=self.day.isoformat())
        data = export.build_zip(c)
        fresh = make_db()
        self.addCleanup(fresh.close)
        restore.restore_zip(fresh, data)
        got = fresh.execute(
            "SELECT starts_on FROM person_rules WHERE kind = "
            "'amazon_account' AND key = 'home'").fetchone()
        self.assertEqual(got["starts_on"], self.day)


class AmazonLabels(_Household):
    def test_an_amazon_label_with_edge_spaces_keeps_its_person_through_a_restore(self):
        from oikonome.sync import amazon_orders, export, restore
        c = self.conn
        t = add_txn(c, self.last, 17.0, "INVENTED BAZAAR")
        amazon_orders.import_orders(c, [{
            "dedup_key": "pad-1", "account": " amz-pad ",
            "date": self.last.isoformat(), "amount": -17.0}])
        c.execute("INSERT INTO amazon_matches (transaction_id, dedup_key) "
                  "VALUES (%s, 'pad-1') ON CONFLICT DO NOTHING", (t,))
        c.execute("UPDATE amazon_matches SET dedup_key = 'pad-1' WHERE "
                  "transaction_id = %s", (t,))
        self.assertEqual([r["account"] for r in
                          _list(self.c)["amazon_accounts"]], [" amz-pad "])
        r = _name(self.c, " amz-pad ", self.sam)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_who(c, t), ("amazon_account", [(self.s, 1.0)]))
        data = export.build_zip(c)
        fresh = make_db()
        self.addCleanup(fresh.close)
        restore.restore_zip(fresh, data)
        self.assertEqual(fresh.execute(
            "SELECT key FROM person_rules WHERE kind = 'amazon_account'"
        ).fetchone()["key"], " amz-pad ")
        self.assertEqual(fresh.execute(
            "SELECT account FROM amazon_orders").fetchone()["account"],
            " amz-pad ")
        self.assertEqual(_who(fresh, t), ("amazon_account", [(self.s, 1.0)]))

    def test_an_amazon_dry_run_refuses_an_archived_person_as_the_save_does(self):
        _order(self.conn, "o-ar", "amz-one", self.last, 12.0)
        robin = people.add(self.conn, "Robin")["id"]
        people.archive(self.conn, robin)
        save = _name(self.c, "amz-one", robin)
        dry = _name(self.c, "amz-one", robin, dry_run=True)
        self.assertEqual(save.status_code, 409, save.text)
        self.assertEqual((dry.status_code, dry.json()), (409, save.json()))


class Refunds(_Household):
    def setUp(self):
        super().setUp()
        self.shop = _merchant(self.conn, "Invented Outfitters")

    def _charge(self, day, amount, account="card"):
        return self._at(add_txn(self.conn, day, amount, "INVENTED OUTFITTERS",
                                account=account), self.shop)

    def _edit(self, txn_id, member):
        self.conn.execute(
            "UPDATE transactions SET people_override = %s WHERE id = %s",
            (jsonb([{"member": member, "pct": 100}]), txn_id))

    def test_refund_follows_its_one_purchase_else_merchant_rule_then_card_default(self):
        c = self.conn
        self._default("card", self.alex)
        buy = self._charge(self.last, 43.0)
        self._edit(buy, self.sam)
        back = self._charge(self.last + dt.timedelta(days=10), -43.0)
        # exactly one purchase: the refund is Sam's, as the purchase is
        self.assertEqual(_who(c, back), ("refund", [(self.s, 1.0)]))
        self.assertEqual(attribution.row_people(c, [back])[back]["words"],
                         "Sam — follows its purchase")
        # two purchases of that amount: no one purchase, so the card's
        # person decides; a store rule, when there is one, before it
        self._charge(self.last + dt.timedelta(days=2), 43.0)
        self.assertEqual(_who(c, back), ("account", [(self.a, 1.0)]))
        _rule(c, "merchant", str(self.shop), ((None, 100),))
        self.assertEqual(_who(c, back), ("merchant", [(None, 1.0)]))

    def test_a_refund_matches_only_its_account_store_amount_and_90_days(self):
        c = self.conn
        self._default("card", self.alex)
        old = self._charge(self.last - dt.timedelta(days=91), 31.0)
        self._edit(old, self.sam)
        elsewhere = self._charge(self.last, 20.0, account="chk")
        self._edit(elsewhere, self.sam)
        other = self._at(add_txn(c, self.last, 12.0, "INVENTED KIOSK"),
                         _merchant(c, "Invented Kiosk"))
        self._edit(other, self.sam)
        near = self._charge(self.last, 9.0)
        self._edit(near, self.sam)
        for amount in (-31.0, -20.0, -12.0, -9.5):
            t = self._charge(self.last, amount)
            self.assertEqual(_who(c, t), ("account", [(self.a, 1.0)]),
                             amount)
        # 90 days back is still inside
        edge = self._charge(self.last - dt.timedelta(days=90), 7.0)
        self._edit(edge, self.sam)
        t = self._charge(self.last, -7.0)
        self.assertEqual(_who(c, t), ("refund", [(self.s, 1.0)]))

    def test_a_linked_refund_follows_the_charge_it_is_linked_to(self):
        c = self.conn
        self._default("card", self.alex)
        a = add_txn(c, self.last, 33.0, "INVENTED AIRLINE")
        b = add_txn(c, self.last, 11.0, "INVENTED HOTEL")
        self._edit(a, self.sam)
        back = add_txn(c, self.last + dt.timedelta(days=3), -44.0,
                       "INVENTED TRAVEL CREDIT")
        c.execute("INSERT INTO reimbursements (expense_id, reimburse_id, "
                  "amount) VALUES (%s, %s, 33), (%s, %s, 11)",
                  (a, back, b, back))
        # two links, combined by link amount: Sam's 33 and Alex's 11
        self.assertEqual(_who(c, back),
                         ("refund_link", [(self.s, 0.75), (self.a, 0.25)]))
        self.assertIn("follows the charge it pays back",
                      attribution.row_people(c, [back])[back]["words"])

    def test_a_partly_linked_refund_follows_the_chain_not_its_link(self):
        c = self.conn
        self._default("card", self.alex)
        buy = self._charge(self.last, 52.0)
        self._edit(buy, self.sam)
        back = add_txn(c, self.last + dt.timedelta(days=3), -61.0,
                       "INVENTED TRANSFER IN")
        c.execute("INSERT INTO reimbursements (expense_id, reimburse_id, "
                  "partial, amount) VALUES (%s, %s, 1, 52)", (buy, back))
        self.assertEqual(_who(c, back), ("account", [(self.a, 1.0)]))
        self.assertIn(attribution.PARTLY_LINKED,
                      attribution.row_people(c, [back])[back]["words"])

    def test_a_refund_on_one_copy_of_a_linked_card_follows_the_purchase_on_the_other(self):
        c = self.conn
        c.execute("INSERT INTO accounts (id, item_id, name, type, subtype, "
                  "balance_current) VALUES ('card-b', 'it1', 'Card copy', "
                  "'credit', 'credit card', 0)")
        c.execute("INSERT INTO account_links (group_id, account_id, "
                  "home_rank) VALUES ('00000000-0000-4000-8000-00000000000b',"
                  " 'card', 0), ('00000000-0000-4000-8000-00000000000b', "
                  "'card-b', 1)")
        buy = self._charge(self.last, 29.0)
        self._edit(buy, self.sam)
        back = self._charge(self.last + dt.timedelta(days=4), -29.0,
                            account="card-b")
        self.assertEqual(_who(c, back), ("refund", [(self.s, 1.0)]))
        # mirrored on both copies: the credit's own copy's is the one
        twin = self._charge(self.last, 29.0, account="card-b")
        self._edit(twin, self.alex)
        self.assertEqual(_who(c, back), ("refund", [(self.a, 1.0)]))

    def _moved_now(self, change):
        """How many charges change person over the whole ledger when
        `change` runs: what a dry run must have said."""
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions")]
        before = attribution.shares_for(self.conn, ids)
        change()
        return len(attribution.moved(before,
                                     attribution.shares_for(self.conn, ids)))

    def test_a_dry_run_counts_the_refunds_that_follow_a_moved_purchase(self):
        c = self.conn
        buy = self._charge(self.last, 46.0)
        c.execute("UPDATE transactions SET category_primary = 'OTHER' "
                  "WHERE id = %s", (self._charge(
                      self.last + dt.timedelta(days=2), -46.0),))
        dry = self.c.post("/api/people/rules", json={
            "kind": "category", "key": "GENERAL_MERCHANDISE",
            "member": self.sam, "dry_run": True}).json()["would_move"]
        n = self._moved_now(lambda: self.c.post("/api/people/rules", json={
            "kind": "category", "key": "GENERAL_MERCHANDISE",
            "member": self.sam}))
        self.assertEqual((dry, n), (2, 2))
        # an Amazon account's charge and the credit linked to it
        _order(c, "o-f", "amz-one", self.last, 46.0, buy)
        back = add_txn(c, self.last + dt.timedelta(days=3), -46.0,
                       "INVENTED FRIEND", account="chk")
        c.execute("INSERT INTO reimbursements (expense_id, reimburse_id, "
                  "amount) VALUES (%s, %s, 46)", (buy, back))
        dry = _name(self.c, "amz-one", self.alex,
                    dry_run=True).json()["would_move"]
        n = self._moved_now(lambda: _name(self.c, "amz-one", self.alex))
        self.assertEqual((dry, n), (3, 3))
        # an account's person: the linked credit on another account too
        c.execute("DELETE FROM person_rules")
        dry = self.c.post("/api/accounts/card/person", json={
            "member": self.sam, "dry_run": True}).json()["would_move"]
        n = self._moved_now(lambda: self.c.post(
            "/api/accounts/card/person", json={"member": self.sam}))
        self.assertEqual(dry, n)
        self.assertEqual(n, 3)

    def test_a_refund_of_a_split_purchase_combines_its_lines(self):
        c = self.conn
        buy = self._charge(self.last, 44.0)
        c.execute("INSERT INTO transaction_splits (txn_id, line, category, "
                  "amount, source, people) VALUES "
                  "(%s, 1, 'GENERAL_MERCHANDISE', 33, 'user', %s), "
                  "(%s, 2, 'FOOD_AND_DRINK', 11, 'user', %s)",
                  (buy, jsonb([{"member": self.sam, "pct": 100}]), buy,
                   jsonb([{"member": self.alex, "pct": 100}])))
        back = self._charge(self.last + dt.timedelta(days=5), -44.0)
        self.assertEqual(_who(c, back),
                         ("refund", [(self.s, 0.75), (self.a, 0.25)]))

    def test_a_shop_refund_into_checking_follows_its_purchase(self):
        # paid by debit card from checking, refunded into checking
        c = self.conn
        self._default("chk", self.alex)
        buy = self._charge(self.last, 35.0, account="chk")
        self._edit(buy, self.sam)
        back = self._charge(self.last + dt.timedelta(days=4), -35.0,
                            account="chk")
        self.assertEqual(_who(c, back), ("refund", [(self.s, 1.0)]))

    def test_a_refund_follows_its_purchase_when_the_amazon_account_decides(self):
        c = self.conn
        buy = self._charge(self.last, 26.0)
        _order(c, "o-r1", "amz-one", self.last, 26.0, buy)
        _name(self.c, "amz-one", self.sam)
        back = self._charge(self.last + dt.timedelta(days=6), -26.0)
        self.assertEqual(_who(c, back), ("refund", [(self.s, 1.0)]))

    def test_a_credit_a_step_above_decides_is_never_looked_up(self):
        c = self.conn
        buy = self._charge(self.last, 14.0)
        self._edit(buy, self.sam)
        mine = self._charge(self.last + dt.timedelta(days=1), -14.0)
        self._edit(mine, self.alex)
        other = self._charge(self.last + dt.timedelta(days=2), -14.0)
        asked: list = []
        real = attribution._find_refunds

        def spy(conn, ctx, ids):
            asked.append(sorted(ids))
            return real(conn, ctx, ids)
        with mock.patch.object(attribution, "_find_refunds", side_effect=spy):
            got = attribution.shares_for(c, [buy, mine, other])
        self.assertEqual(asked[0], [other])
        self.assertEqual(got[(mine, 0)].source, "user")
        self.assertEqual(got[(other, 0)].source, "refund")
        # one request asks once: the memo answers a second call
        ctx = attribution.context(c)
        attribution.shares_for(c, [other], ctx=ctx)
        with mock.patch.object(attribution, "_PURCHASE_SQL", "BROKEN"):
            self.assertEqual(attribution.shares_for(
                c, [other], ctx=ctx)[(other, 0)].source, "refund")

    def test_people_and_shared_still_add_up_with_refunds(self):
        c = self.conn
        self._default("card", self.alex)
        buy = self._charge(self.last, 43.0)
        self._edit(buy, self.sam)
        self._charge(self.last + dt.timedelta(days=3), -43.0)
        partly = add_txn(c, self.last, 33.33, "INVENTED DINER")
        back = add_txn(c, self.last + dt.timedelta(days=2), -11.11,
                       "INVENTED FRIEND")
        c.execute("INSERT INTO reimbursements (expense_id, reimburse_id, "
                  "partial, amount) VALUES (%s, %s, 1, 11.11)",
                  (partly, back))
        w = _spending(self.c)
        _assert_adds_up(self, w)
        self.assertEqual(_part(w, "Sam")["total"], 43.0)
        self.assertEqual(_part(w, "Alex")["total"], 22.22)


if __name__ == "__main__":
    unittest.main()
