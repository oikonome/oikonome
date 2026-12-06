"""Whose each charge is (specs/person-attribution.md, "Whose a row is").

The first source that answers wins and answers are never blended; a split
line is decided on its own; nothing is stored, so every change to what
decides a row is seen the next time it is read; a rule change says how
many charges it moves; and the people plus Shared add up to the Spending
tab's own total to the cent, over households holding every kind of row
the tab leaves out.
"""

import datetime as dt
import random
import unittest
import uuid
from unittest import mock
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import attribution, people, reporting
from oikonome.engine.compat import jsonb

from .util import TODAY, add_bill, add_txn, make_db, write_config


def _tid(conn):
    return conn.execute("SELECT current_setting('app.tenant_id') AS t"
                        ).fetchone()["t"]


def _person(conn, name):
    return uuid.UUID(people.add(conn, name)["id"])


def _rule(conn, kind, key, parts):
    conn.execute("INSERT INTO person_rules (kind, key, shares) "
                 "VALUES (%s, %s, %s)",
                 (kind, key, jsonb(attribution.stored_shares(parts))))


def _merchant(conn, name):
    return conn.execute("INSERT INTO merchants (name, name_source, kind) "
                        "VALUES (%s, 'layer1', 'merchant') RETURNING id",
                        (name,)).fetchone()["id"]


def _who(conn, txn_id, line=0):
    a = attribution.shares_for(conn, [txn_id])[(txn_id, line)]
    return a.source, [(m, float(f)) for m, f in a.parts]


class Precedence(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.sam = _person(self.conn, "Sam")
        self.alex = _person(self.conn, "Alex")
        self.m = _merchant(self.conn, "Invented Cinema")
        self.t = add_txn(self.conn, TODAY, 30.0, "INVENTED CINEMA",
                         primary="ENTERTAINMENT", account="card")
        self.conn.execute("UPDATE transactions SET merchant_id = %s "
                          "WHERE id = %s", (self.m, self.t))

    def test_a_charge_nothing_names_is_shared(self):
        self.assertEqual(_who(self.conn, self.t), ("shared", [(None, 1.0)]))

    def test_the_first_matching_source_decides_in_the_v1_order(self):
        c = self.conn
        c.execute("UPDATE accounts SET default_member_id = %s "
                  "WHERE id = 'card'", (self.sam,))
        self.assertEqual(_who(c, self.t), ("account", [(self.sam, 1.0)]))
        _rule(c, "category", "ENTERTAINMENT", ((self.alex, 100),))
        self.assertEqual(_who(c, self.t), ("category", [(self.alex, 1.0)]))
        _rule(c, "merchant", str(self.m), ((self.sam, 50), (None, 50)))
        self.assertEqual(_who(c, self.t),
                         ("merchant", [(self.sam, 0.5), (None, 0.5)]))
        c.execute("UPDATE transactions SET people_override = %s WHERE id = %s",
                  (jsonb([{"member": str(self.alex), "pct": 60},
                          {"member": str(self.sam), "pct": 40}]), self.t))
        self.assertEqual(_who(c, self.t),
                         ("user_split", [(self.alex, 0.6), (self.sam, 0.4)]))
        # the order itself, the slots later sources fill included: a hand
        # edit, a pay deposit's answer, the (unread) bill tag, the Amazon account, the card user,
        # a refund's purchase, the (unread) envelope tag, then the rules
        # and the account's person
        self.assertEqual([s.__name__ for s in attribution.STEPS], [
            "_step_hand_edit", "_step_pay_answer", "_step_bill_tag",
            "_step_amazon_account", "_step_card_user", "_step_refund",
            "_step_envelope_tag",
            "_step_merchant_rule", "_step_category_rule",
            "_step_account_default"])

    def test_a_category_rule_matches_both_spellings_of_a_standard_key(self):
        _rule(self.conn, "category", attribution.category_key(
            "ENTERTAINMENT"), ((self.alex, 100),))
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'ENTERTAINMENT' WHERE id = %s", (self.t,))
        self.assertEqual(_who(self.conn, self.t)[0], "category")

    def test_each_split_line_is_decided_on_its_own(self):
        c = self.conn
        _rule(c, "category", "FOOD AND DRINK", ((self.alex, 100),))
        c.execute("INSERT INTO transaction_splits (txn_id, line, category, "
                  "amount) VALUES (%s, 1, 'FOOD_AND_DRINK', 10), "
                  "(%s, 2, 'ENTERTAINMENT', 20)", (self.t, self.t))
        self.assertEqual(_who(c, self.t, 1), ("category", [(self.alex, 1.0)]))
        self.assertEqual(_who(c, self.t, 2), ("shared", [(None, 1.0)]))
        # the charge's own edit covers every line, a line's own beats it
        c.execute("UPDATE transactions SET people_override = %s WHERE id = %s",
                  (jsonb([{"member": str(self.sam), "pct": 100}]), self.t))
        c.execute("UPDATE transaction_splits SET people = %s WHERE txn_id = %s"
                  " AND line = 2", (jsonb([{"member": None, "pct": 100}]),
                                    self.t))
        self.assertEqual(_who(c, self.t, 1), ("user", [(self.sam, 1.0)]))
        self.assertEqual(_who(c, self.t, 2), ("user", [(None, 1.0)]))


class Shares(unittest.TestCase):
    def test_parts_add_to_the_line_by_largest_remainder(self):
        third = Decimal(1) / 3
        self.assertEqual(attribution.allocate(100, [third] * 3), [34, 33, 33])
        self.assertEqual(attribution.allocate(-100, [third] * 3),
                         [-34, -33, -33])
        rng = random.Random(7)
        for _ in range(500):
            cents = rng.randrange(-100000, 100000)
            cut = sorted(rng.randrange(1, 100) for _ in range(3))
            pcts = [cut[0], cut[1] - cut[0], cut[2] - cut[1], 100 - cut[2]]
            fr = [Decimal(p) / 100 for p in pcts if p]
            self.assertEqual(sum(attribution.allocate(cents, fr)), cents)

    def test_a_split_that_does_not_add_to_100_is_refused_never_normalised(self):
        conn = make_db()
        self.addCleanup(conn.close)
        sam = _person(conn, "Sam")
        for bad in ([{"member": str(sam), "pct": 60}],
                    [{"member": str(sam), "pct": 60}, {"member": None,
                                                        "pct": 40.001}],
                    [{"member": str(sam), "pct": 50},
                     {"member": str(sam), "pct": 50}],
                    [{"member": str(sam), "pct": 0}, {"member": None,
                                                       "pct": 100}]):
            with self.assertRaises(people.PeopleError):
                attribution.parse_shares(conn, bad)
        people.archive(conn, sam)
        with self.assertRaises(people.PeopleError) as e:
            attribution.one_person(conn, str(sam))
        self.assertIn("archived", str(e.exception))


class DecidedWhenRead(unittest.TestCase):
    def test_a_change_to_what_decides_a_row_is_seen_at_once(self):
        c = make_db()
        self.addCleanup(c.close)
        sam = _person(c, "Sam")
        t = add_txn(c, TODAY, 12.0, "INVENTED BAKERY",
                    primary="FOOD_AND_DRINK", account="card")
        other = add_txn(c, TODAY, 8.0, "INVENTED BAKERY", account="card",
                        primary="FOOD_AND_DRINK")
        c.execute("UPDATE transactions SET people_override = %s WHERE id = %s",
                  (jsonb([{"member": None, "pct": 100}]), other))
        self.assertEqual(_who(c, t), ("shared", [(None, 1.0)]))
        _rule(c, "category", "FOOD AND DRINK", ((sam, 100),))
        self.assertEqual(_who(c, t), ("category", [(sam, 1.0)]))
        # the hand edit came out as it went in
        self.assertEqual(_who(c, other), ("user", [(None, 1.0)]))
        self.assertFalse(c.execute(
            "SELECT 1 FROM pg_tables WHERE tablename = 'txn_person_shares'"
        ).fetchone())


class Doors(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        from oikonome.web import api, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        app = FastAPI()
        app.include_router(api.router)
        tid = _tid(self.conn)
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": tid, "role": "owner"}
        self.c = TestClient(app)
        self.sam = str(_person(self.conn, "Sam"))
        self.alex = str(_person(self.conn, "Alex"))
        self.t = add_txn(self.conn, TODAY, 40.0, "INVENTED GARDEN",
                         primary="HOME_IMPROVEMENT", account="card")
        self.u = add_txn(self.conn, TODAY, 5.0, "INVENTED GARDEN",
                         primary="HOME_IMPROVEMENT", account="chk")

    def _rows(self, **q):
        r = self.c.get("/api/transactions", params={
            "y": TODAY.year, "m": TODAY.month, **q})
        self.assertEqual(r.status_code, 200, r.text)
        return {x["id"]: x for x in r.json()["rows"]}

    def test_a_hand_split_is_saved_worded_and_filtered_by(self):
        r = self.c.post(f"/api/transactions/{self.t}/people", json={
            "people": [{"member": self.alex, "pct": 60},
                       {"member": self.sam, "pct": 40}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["people"]["words"],
                         "60 % Alex, 40 % Sam — your split")
        rows = self._rows()
        self.assertEqual(rows[self.u]["people"]["words"],
                         "Shared — no rule matched")
        self.assertEqual(set(self._rows(person=self.sam)), {self.t})
        self.assertEqual(set(self._rows(person="shared")), {self.u})
        # the old owner filter answers by the person of that name
        self.assertEqual(set(self._rows(owner="sam")), {self.t})
        r = self.c.post(f"/api/transactions/{self.t}/people", json={
            "people": [{"member": self.alex, "pct": 60},
                       {"member": self.sam, "pct": 30}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("exactly 100", r.json()["detail"])
        r = self.c.delete(f"/api/transactions/{self.t}/people")
        self.assertEqual(r.json()["people"]["source"], "shared")

    def test_a_rule_says_how_many_charges_would_move_before_it_is_saved(self):
        body = {"kind": "category", "key": "HOME_IMPROVEMENT",
                "member": self.sam}
        r = self.c.post("/api/people/rules", json={**body, "dry_run": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["saved"], r.json()["would_move"]),
                         (False, 2))
        self.assertEqual(self.c.get("/api/people/rules").json()["rules"], [])
        r = self.c.post("/api/people/rules", json=body)
        self.assertEqual(r.json()["rule"]["words"], "Sam — category rule")
        # the save counts what the dry run counted, and moves them at once
        self.assertEqual(r.json()["would_move"], 2)
        self.assertEqual(self._rows()[self.t]["people"]["words"],
                         "Sam — category rule")
        rid = r.json()["rule"]["id"]
        r = self.c.post(f"/api/people/rules/{rid}/enabled",
                        json={"enabled": False})
        self.assertEqual(r.json()["would_move"], 2)
        self.assertEqual(self.c.delete(f"/api/people/rules/{rid}"
                                       ).status_code, 200)

    def test_an_account_default_names_a_person_or_shared(self):
        r = self.c.post("/api/accounts/card/person",
                        json={"member": self.alex, "dry_run": True})
        self.assertEqual((r.json()["saved"], r.json()["would_move"]),
                         (False, 1))
        r = self.c.post("/api/accounts/card/person", json={"member": self.alex})
        self.assertTrue(r.json()["saved"])
        self.assertEqual(self._rows()[self.t]["people"]["words"],
                         "Alex — account default")
        people.archive(self.conn, self.sam)
        r = self.c.post("/api/accounts/chk/person", json={"member": self.sam})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.c.post("/api/accounts/nope/person",
                                     json={"member": "shared"}).status_code,
                         404)


# ---- the people add up to the household ---------------------------------

def _household(seed: int):
    """A household holding every kind of row the Spending tab leaves out
    or nets — splits, a partial refund, transfers, card payments, removed
    rows, a linked copy, a business's rows — with people, rules and hand
    edits drawn from `seed`. Every name and amount is invented."""
    rng = random.Random(seed)
    conn = make_db()
    write_config(conn)
    tid = _tid(conn)
    ps = [_person(conn, n) for n in ("Rowan", "Ellis", "Sky")]
    who = [*ps, None]
    cats = ("FOOD_AND_DRINK", "ENTERTAINMENT", "GENERAL_MERCHANDISE",
            "TRANSPORTATION")
    ms = [_merchant(conn, f"Invented Shop {i}") for i in range(4)]
    conn.execute("INSERT INTO accounts (id, item_id, name, type, subtype) "
                 "VALUES ('card2', 'it1', 'Copy Card', 'credit', "
                 "'credit card')")
    group = str(uuid.uuid4())
    conn.execute("INSERT INTO account_links (group_id, account_id, home_rank)"
                 " VALUES (%s, 'card', 0), (%s, 'card2', 1)", (group, group))
    ent = conn.execute("INSERT INTO business_entity (name, structure) VALUES "
                       "('Invented Studio', 'sole_prop') RETURNING id"
                       ).fetchone()["id"]
    conn.execute("UPDATE accounts SET default_member_id = %s WHERE id = 'chk'",
                 (ps[0],))
    _rule(conn, "category", "ENTERTAINMENT", ((ps[1], 70), (None, 30)))
    _rule(conn, "merchant", str(ms[2]), ((ps[2], 33.33), (ps[0], 33.33),
                                         (None, 33.34)))
    start = TODAY.replace(day=1) - dt.timedelta(days=400)
    for i in range(160):
        day = start + dt.timedelta(days=rng.randrange(420))
        if day > TODAY:
            day = TODAY
        amount = round(rng.uniform(0.01, 400), 2)
        kind = rng.randrange(12)
        acct = rng.choice(("card", "chk", "card2"))
        t = add_txn(conn, day, amount, f"INVENTED ROW {i}", account=acct,
                    primary=rng.choice(cats), txn_id=f"inv{seed}-{i}")
        x = conn.execute
        x("UPDATE transactions SET merchant_id = %s WHERE id = %s",
          (rng.choice(ms), t))
        if kind == 0:
            x("UPDATE transactions SET category_override = 'TRANSFER_OUT' "
              "WHERE id = %s", (t,))
        elif kind == 1:
            x("UPDATE transactions SET category_detailed = "
              "'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT' WHERE id = %s", (t,))
        elif kind == 2:
            x("UPDATE transactions SET removed = 1 WHERE id = %s", (t,))
        elif kind == 3:
            x("UPDATE transactions SET entity_id = %s WHERE id = %s", (ent, t))
        elif kind == 4:
            a = round(amount * rng.uniform(0.2, 0.8), 2)
            x("INSERT INTO transaction_splits (txn_id, line, category, "
              "amount) VALUES (%s, 1, 'FOOD_AND_DRINK', %s), (%s, 2, "
              "'ENTERTAINMENT', %s)", (t, a, t, round(amount - a, 2)))
            if rng.random() < 0.5:
                x("UPDATE transaction_splits SET people = %s WHERE txn_id = "
                  "%s AND line = 2", (jsonb([{"member": str(ps[2]),
                                              "pct": 12.5},
                                             {"member": None,
                                              "pct": 87.5}]), t))
        elif kind == 5:
            # a partial refund, netted off its charge
            back = add_txn(conn, day, -round(amount / 3, 2),
                           f"INVENTED REFUND {i}", account=acct,
                           txn_id=f"inv{seed}-{i}-r")
            x("INSERT INTO reimbursements (expense_id, reimburse_id, partial,"
              " amount) VALUES (%s, %s, 1, %s)", (t, back, round(amount / 3,
                                                                 2)))
        elif kind == 6:
            m = rng.choice(who)
            x("UPDATE transactions SET people_override = %s WHERE id = %s",
              (jsonb([{"member": str(m) if m else None, "pct": 100}]), t))
        elif kind == 7:
            x("UPDATE transactions SET people_override = %s WHERE id = %s",
              (jsonb([{"member": str(ps[0]), "pct": 41.17},
                      {"member": str(ps[1]), "pct": 58.83}]), t))
    conn.close()
    return tenancy.tenant_connect(tid)


class TheirSharesAddUpToTheHousehold(unittest.TestCase):
    def test_people_and_shared_add_up_to_the_spending_tab_to_the_cent(self):
        for seed in (1, 2, 3, 4):
            conn = _household(seed)
            self.addCleanup(conn.close)
            for rng in ("1m", "1y", "3m", "all"):
                total = reporting.spending_window(conn, TODAY, rng)["total"]
                parts = attribution.spending_by_person(conn, TODAY, rng)
                self.assertEqual(sum(parts.values()), round(total * 100),
                                 (seed, rng))
                if rng == "1y":
                    # the rules and edits really did divide it
                    self.assertGreater(len([v for v in parts.values() if v]),
                                       2, (seed, rng))


# ---- the pages: Spending, Budget, Transactions ---------------------------

def _client(conn, role="owner"):
    from oikonome.web import api, app as web_app, reporting_api, security
    from oikonome.web.session_user import current_user
    security._limiter._hits.clear()
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(reporting_api.router)
    tid = _tid(conn)
    for dep in {current_user, web_app.current_user}:
        app.dependency_overrides[dep] = lambda: {
            "tenant_id": tid, "role": role}
    return TestClient(app)


def _pin_today(test):
    """The household's day is TODAY, for every page that reads it."""
    p = mock.patch("oikonome.localtime.now_local",
                   return_value=dt.datetime.combine(TODAY, dt.time(12)))
    p.start()
    test.addCleanup(p.stop)


def _spending(c, rng="1m", by="person"):
    r = c.get("/api/reports/spending/window",
              params={"range": rng, **({"by": by} if by else {})})
    assert r.status_code == 200, r.text
    return r.json()


def _budget(c, by="person"):
    r = c.get("/api/today/full", params={"date": TODAY.isoformat(),
                                         **({"by": by} if by else {})})
    assert r.status_code == 200, r.text
    return r.json()


def _cents(x):
    return round(x * 100)


def _part(reply, name):
    return next(p for p in reply["by_person"] if p["name"] == name)


def _assert_adds_up(test, w):
    """Every printed Spending figure equals its people and Shared."""
    parts = w["by_person"]
    test.assertEqual(sum(_cents(p["total"]) for p in parts),
                     _cents(w["total"]))
    for i, (cat, amt, _prev) in enumerate(w["categories"]):
        test.assertEqual(sum(_cents(p["categories"][i]) for p in parts),
                         _cents(amt), cat)
    for p in parts:
        test.assertEqual(_cents(p["total"]),
                         sum(_cents(x) for x in p["categories"]), p["name"])


def _assert_budget_adds_up(test, d):
    parts = d["by_person"]
    test.assertEqual(sum(_cents(p["total"]) for p in parts),
                     _cents(d["variable_actual"]))
    for i, row in enumerate(d["plan_rows"]):
        got = [p["rows"][i] for p in parts]
        if row["label"] in ("Savings", "Excess cash"):
            test.assertEqual(set(got), {None}, row["label"])
            continue
        test.assertEqual(sum(_cents(x) for x in got), _cents(row["actual"]),
                         row["label"])


class Pages(unittest.TestCase):
    """The household on a shared card and a checking account, last month
    (the Spending tab's 1m window) and this month (Budget)."""

    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = _person(c, "Alex")
        self.sam = _person(c, "Sam")
        self.last = (TODAY.replace(day=1) - dt.timedelta(days=10))
        self.c = _client(c)
        _pin_today(self)

    def _charge(self, day, amount, name, cat="FOOD_AND_DRINK", acct="card"):
        return add_txn(self.conn, day, amount, name, primary=cat,
                       account=acct)

    def _edit(self, t, *parts):
        self.conn.execute(
            "UPDATE transactions SET people_override = %s WHERE id = %s",
            (jsonb([{"member": str(m) if m else None, "pct": p}
                    for m, p in parts]), t))

    def test_shared_card_dinners_go_to_each_person_by_their_edit_over_the_account_default(self):
        # Alex and Sam both use the one card, which is Alex's by default;
        # Sam marks his own dinner. Each dinner is then under its diner.
        c = self.conn
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'card'",
                  (self.alex,))
        a = self._charge(self.last, 42.0, "INVENTED BISTRO")
        b = self._charge(self.last + dt.timedelta(days=1), 31.5,
                         "INVENTED NOODLE BAR")
        self.assertEqual(_who(c, b), ("account", [(self.alex, 1.0)]))
        self._edit(b, (self.sam, 100))
        self.assertEqual(_who(c, a), ("account", [(self.alex, 1.0)]))
        self.assertEqual(_who(c, b), ("user", [(self.sam, 1.0)]))
        w = _spending(self.c)
        food = next(i for i, r in enumerate(w["categories"])
                    if r[0] == "FOOD_AND_DRINK")
        self.assertEqual(_part(w, "Alex")["categories"][food], 42.0)
        self.assertEqual(_part(w, "Sam")["categories"][food], 31.5)
        self.assertEqual(_part(w, "Shared")["total"], 0.0)
        _assert_adds_up(self, w)

    def test_a_charge_split_by_percent_adds_up_to_the_cent(self):
        t = self._charge(self.last, 10.01, "INVENTED DELI")
        self._edit(t, (self.alex, 33.33), (self.sam, 33.33), (None, 33.34))
        w = _spending(self.c)
        got = sorted(_cents(p["total"]) for p in w["by_person"])
        self.assertEqual(got, [333, 334, 334])
        _assert_adds_up(self, w)

    def test_store_rules_give_the_mortgage_gym_and_phone_their_people(self):
        c = self.conn
        mort, gym, phone = (_merchant(c, n) for n in (
            "Invented Home Loans", "Corner Gym", "Invented Mobile"))
        for m, amt, cat in ((mort, 1500.0, "LOAN_PAYMENTS"),
                            (gym, 45.0, "PERSONAL_CARE"),
                            (phone, 74.0, "GENERAL_SERVICES")):
            t = self._charge(self.last, amt, f"ROW {amt}", cat=cat,
                             acct="chk")
            c.execute("UPDATE transactions SET merchant_id = %s WHERE id = "
                      "%s", (m, t))
        _rule(c, "merchant", str(mort), ((None, 100),))
        _rule(c, "merchant", str(gym), ((self.sam, 100),))
        _rule(c, "merchant", str(phone), ((self.alex, 50), (self.sam, 50)))
        w = _spending(self.c)
        self.assertEqual(_part(w, "Sam")["total"], 82.0)
        self.assertEqual(_part(w, "Alex")["total"], 37.0)
        self.assertEqual(_part(w, "Shared")["total"], 1500.0)
        _assert_adds_up(self, w)

    def test_a_category_rule_makes_groceries_shared(self):
        c = self.conn
        c.execute("UPDATE accounts SET default_member_id = %s WHERE id = "
                  "'card'", (self.sam,))
        g = self._charge(self.last, 120.0, "INVENTED GROCER",
                         cat="FOOD_AND_DRINK")
        o = self._charge(self.last, 57.0, "INVENTED BOOKS",
                         cat="GENERAL_MERCHANDISE")
        _rule(c, "category", "FOOD AND DRINK", ((None, 100),))
        self.assertEqual(_who(c, g)[0], "category")
        w = _spending(self.c)
        self.assertEqual(_part(w, "Shared")["total"], 120.0)
        self.assertEqual(_part(w, "Sam")["total"], 57.0)
        self.assertEqual(_who(c, o), ("account", [(self.sam, 1.0)]))

    def test_people_and_shared_add_up_to_each_printed_figure(self):
        for seed in (5, 6):
            conn = _household(seed)
            self.addCleanup(conn.close)
            c = _client(conn)
            for rng in ("cur", "1m", "3m", "6m", "1y"):
                _assert_adds_up(self, _spending(c, rng))
            # past a year by person is not cut; the reply says so
            for rng in ("3y", "all"):
                w = _spending(c, rng)
                self.assertNotIn("by_person", w)
                self.assertEqual(w["by_person_note"],
                                 "By person covers up to a year — pick 1Y "
                                 "or shorter.")
            _assert_budget_adds_up(self, _budget(c))

    def test_a_figure_no_counted_charge_carries_goes_wholly_to_shared(self):
        cut = attribution.cut_figures(
            {"a": 12.34, "b": 0, "c": 5.0},
            {"a": {self.sam: Decimal("3"), None: Decimal("-3")},
             "b": {self.sam: Decimal("4")}})
        self.assertEqual(cut.per_group["a"], {None: 1234})
        self.assertEqual(cut.per_group["b"], {self.sam: 0})
        self.assertEqual(cut.per_group["c"], {None: 500})
        self.assertEqual(cut.unplaced, {"a", "c"})
        shared = attribution.listing(self.conn, cut, ["a", "b", "c"])[-1]
        self.assertEqual((shared["name"], shared["unplaced"],
                          shared["note"]),
                         ("Shared", True, attribution.UNPLACED_WORDS))

    def test_a_refund_larger_than_a_persons_spend_still_adds_up(self):
        """A refund credited to one person after their spend moved to
        another leaves that person a negative share: the people and
        Shared still add up to the printed figure to the cent."""
        alex = self.alex
        for printed, exact in (
                (61.17, {self.sam: Decimal("80.10"),
                         alex: Decimal("-25.03"), None: Decimal("6.10")}),
                (-4.01, {self.sam: Decimal("-9.99"),
                         alex: Decimal("5.98")}),
                (0.01, {self.sam: Decimal("33.33"),
                        alex: Decimal("-33.32")})):
            cut = attribution.cut_figures({"g": printed}, {"g": exact})
            self.assertEqual(sum(cut.per_group["g"].values()),
                             round(printed * 100), (printed, cut.per_group))

    def test_budget_spent_by_person_cuts_only_spent_and_plans_stay_household(self):
        c = self.conn
        c.execute("UPDATE accounts SET default_member_id = %s WHERE id = "
                  "'card'", (self.alex,))
        f = self._charge(TODAY - dt.timedelta(days=3), 64.0,
                         "INVENTED MARKET")
        self._edit(f, (self.alex, 25), (self.sam, 75))
        self._charge(TODAY - dt.timedelta(days=2), 33.0, "INVENTED HARDWARE",
                     cat="HOME_IMPROVEMENT")
        add_bill(c, "Invented Power", 90.0,
                 next_due=TODAY.replace(day=5).isoformat())
        self._charge(TODAY.replace(day=5), 90.0, "INVENTED POWER",
                     cat="RENT_AND_UTILITIES", acct="chk")
        plain, by = _budget(self.c, by=""), _budget(self.c)
        self.assertNotIn("by_person", plain)
        # the household's own figures are the same with or without it
        self.assertEqual({k: v for k, v in by.items()
                          if k not in ("by_person", "built_at")},
                         {k: v for k, v in plain.items()
                          if k != "built_at"})
        self.assertEqual(_part(by, "Sam")["total"], 48.0)
        self.assertEqual(_part(by, "Alex")["total"], 49.0)
        food = next(i for i, r in enumerate(by["plan_rows"])
                    if r["label"] == "Food")
        self.assertEqual(_part(by, "Sam")["rows"][food], 48.0)
        # the parts carry spent figures only: no budget, plan or cap
        self.assertEqual(set(_part(by, "Sam")),
                         {"member", "name", "colour", "total", "rows",
                          "unplaced", "note"})
        _assert_budget_adds_up(self, by)

    def test_transactions_rows_carry_people_and_filter_by_person(self):
        a = self._charge(TODAY, 20.0, "INVENTED CAFE")
        b = self._charge(TODAY, 7.0, "INVENTED KIOSK", acct="chk")
        self._edit(a, (self.sam, 100))
        r = self.c.get("/api/transactions",
                       params={"y": TODAY.year, "m": TODAY.month})
        rows = {x["id"]: x for x in r.json()["rows"]}
        self.assertEqual(rows[a]["people"]["words"], "Sam — your choice")
        self.assertEqual(rows[b]["people"]["words"],
                         "Shared — no rule matched")
        for who, want in ((str(self.sam), {a}), ("shared", {b}),
                          (str(self.alex), set())):
            got = self.c.get("/api/transactions", params={
                "y": TODAY.year, "m": TODAY.month, "person": who}).json()
            self.assertEqual({x["id"] for x in got["rows"]}, want, who)

    def test_a_search_with_a_person_filter_is_refused_with_words(self):
        r = self.c.get("/api/transactions",
                       params={"q": "cafe", "person": str(self.sam)})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"],
                         "Filter by person works on one month's list — "
                         "clear the search to use it.")

    def test_no_bill_or_envelope_tag_is_read_in_v1(self):
        # a charge paying a bill, and one an envelope pool draws on, are
        # decided by the same rules as any other: the bill or pool says
        # nothing of whose it is
        c = self.conn
        add_bill(c, "Invented Water", 38.0,
                 next_due=TODAY.replace(day=3).isoformat())
        add_bill(c, "Invented Pet Shop", 600.0, bill_type="envelope",
                 frequency="YEARLY")
        t = self._charge(TODAY.replace(day=3), 38.0, "INVENTED WATER",
                         cat="RENT_AND_UTILITIES", acct="chk")
        e = self._charge(TODAY.replace(day=4), 25.0, "INVENTED PET SHOP")
        self.assertEqual(_who(c, t), ("shared", [(None, 1.0)]))
        self.assertEqual(_who(c, e), ("shared", [(None, 1.0)]))
        for step in (attribution._step_bill_tag,
                     attribution._step_envelope_tag):
            self.assertIsNone(step(attribution.context(c),
                                   {"id": t}, None))

    def test_every_login_sees_every_persons_figures(self):
        t = self._charge(self.last, 18.0, "INVENTED CINEMA")
        self._edit(t, (self.sam, 100))
        owner = _spending(self.c)
        viewer = _spending(_client(self.conn, role="viewer"))
        self.assertEqual(owner["by_person"], viewer["by_person"])
        self.assertEqual(_part(viewer, "Sam")["total"], 18.0)
        self.assertEqual(_budget(self.c)["by_person"],
                         _budget(_client(self.conn, role="viewer"))[
                             "by_person"])

    def test_today_mail_and_year_view_carry_nothing_by_person(self):
        from oikonome.web import report
        t = self._charge(TODAY - dt.timedelta(days=1), 26.0,
                         "INVENTED TEA HOUSE")
        self._edit(t, (self.sam, 100))
        today = _budget(self.c, by="")
        self.assertNotIn("by_person", today)
        self.assertNotIn(str(self.sam), str(today["plan_rows"]))
        year = self.c.get("/api/lens/year", params={"y": TODAY.year})
        self.assertEqual(year.status_code, 200, year.text)
        self.assertNotIn("by_person", year.text)
        self.assertNotIn(str(self.sam), year.text)
        _subj, plain, html = report.build(report.gather(self.conn, TODAY))
        # (the mail's inline logo is base64, so a bare name could appear
        # in it by chance: look for what by person would print)
        for body in (plain, html):
            for said in (str(self.sam), "your choice", "Shared —",
                         "no rule matched"):
                self.assertNotIn(said, body)
        self.assertNotIn("Sam", plain)

    def test_net_worth_has_no_by_person_part(self):
        r = self.c.get("/api/reports/networth")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("by_person", r.text)
        self.assertNotIn(str(self.alex), r.text)

    def test_a_payback_between_members_moves_nothing(self):
        t = self._charge(self.last, 90.0, "INVENTED CONCERT HALL",
                         cat="ENTERTAINMENT")
        self._edit(t, (self.alex, 100))
        before = _spending(self.c)["by_person"]
        # Sam pays Alex back half: money between the two of them, out of
        # one checking and into another
        out = add_txn(self.conn, self.last + dt.timedelta(days=2), 45.0,
                      "TRANSFER TO ALEX", account="chk",
                      primary="TRANSFER_OUT")
        add_txn(self.conn, self.last + dt.timedelta(days=2), -45.0,
                "TRANSFER FROM SAM", account="chk", primary="TRANSFER_IN")
        self._edit(out, (self.sam, 100))
        self.assertEqual(_spending(self.c)["by_person"], before)
        self.assertEqual(_part(_spending(self.c), "Alex")["total"], 90.0)

    def test_by_person_is_absent_below_two_people(self):
        people.archive(self.conn, self.sam)
        self.assertNotIn("by_person", _spending(self.c))
        self.assertNotIn("by_person", _budget(self.c))
        self.assertEqual(_spending(self.c),
                         {**_spending(self.c, by=""),
                          "_built_at": _spending(self.c)["_built_at"]})


class ARuleChange(unittest.TestCase):
    def test_a_rule_change_moves_all_history_but_hand_edits_and_says_how_many(self):
        c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        sam = _person(c, "Sam")
        alex = _person(c, "Alex")
        m = _merchant(c, "Invented Climbing Wall")
        ids = []
        for years_back in range(6):
            t = add_txn(c, TODAY.replace(year=TODAY.year - years_back,
                                         day=2), 22.0, "INVENTED CLIMBING",
                        primary="ENTERTAINMENT")
            c.execute("UPDATE transactions SET merchant_id = %s "
                      "WHERE id = %s", (m, t))
            ids.append(t)
        c.execute("UPDATE transactions SET people_override = %s WHERE id = "
                  "%s", (jsonb([{"member": str(alex), "pct": 100}]), ids[3]))
        api = _client(c)
        r = api.post("/api/people/rules", json={
            "kind": "merchant", "key": str(m), "member": str(sam)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["would_move"], 5)
        for i, t in enumerate(ids):
            self.assertEqual(_who(c, t), ("user", [(alex, 1.0)]) if i == 3
                             else ("merchant", [(sam, 1.0)]), t)



class AMerchantRuleFollowsItsMerchant(unittest.TestCase):
    def test_a_merchant_rule_follows_its_merchant_through_a_fold_a_split_and_a_restore(self):
        from oikonome.engine import selfemploy
        from oikonome.sync import export, restore
        from .test_a_household_round_trips_through_its_export import (
            fresh_tenant)
        c = make_db()
        self.addCleanup(c.close)
        sam = _person(c, "Sam")
        _person(c, "Alex")
        old, kept, part = (_merchant(c, n) for n in (
            "Invented Bike Shop", "Invented Cycle Works", "Invented Cycle Cafe"))
        t = add_txn(c, TODAY, 66.0, "INVENTED BIKE SHOP",
                    primary="GENERAL_MERCHANDISE")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (old, t))
        _rule(c, "merchant", str(old), ((sam, 100),))
        self.assertEqual(_who(c, t), ("merchant", [(sam, 1.0)]))
        # a fold: the charge and the rule both move to the survivor
        selfemploy.follow_merchant(c, "Invented Cycle Works", [old],
                                   (kept, "Invented Cycle Works"), [])
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (kept, t))
        self.assertEqual(_who(c, t), ("merchant", [(sam, 1.0)]))
        # a split: the charge lands on a part, which took the rule
        selfemploy.follow_merchant_split(
            c, kept, "Invented Cycle Works",
            [(part, "Invented Cycle Cafe", [])], True)
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (part, t))
        self.assertEqual(_who(c, t), ("merchant", [(sam, 1.0)]))
        # a restore into another household brings the rule with its
        # merchant, and the charge reads the same
        dest = fresh_tenant()
        self.addCleanup(dest.close)
        restore.restore_outcomes(dest, export.build_zip(c))
        moved = dest.execute("SELECT id FROM household_members "
                             "WHERE name = 'Sam'").fetchone()["id"]
        self.assertEqual(_who(dest, t), ("merchant", [(moved, 1.0)]))


if __name__ == "__main__":
    unittest.main()
