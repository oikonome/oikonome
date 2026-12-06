"""What a person said about whose a charge is is never lost silently
(specs/person-attribution.md).

A store match run never changes a hand edit, and a line of a store's split
takes none; a re-split keeps the people of the lines that survive; a rule
follows its merchant through a fold, a split and its category through a
rename, and a rule that reaches nothing says so; the old owner door never
overwrites a % split; the old per-charge labels become hand edits; and
the people add up to the printed total even for amounts with fractions
of a cent.
"""

import datetime as dt
import random
import unittest
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import (attribution, costco_match, merchant_identity,
                             people, reporting, selfemploy, splits)
from oikonome.engine.compat import as_date, jsonb
from oikonome.web import data

from .util import TODAY, add_txn, make_db, write_config


def _tid(conn):
    return conn.execute("SELECT current_setting('app.tenant_id') AS t"
                        ).fetchone()["t"]


def _client(conn):
    from oikonome.web import api, security
    from oikonome.web.session_user import current_user
    security._limiter._hits.clear()
    app = FastAPI()
    app.include_router(api.router)
    tid = _tid(conn)
    app.dependency_overrides[current_user] = lambda: {
        "tenant_id": tid, "role": "owner"}
    return TestClient(app)


def _edits(conn):
    return ({r["id"]: r["people_override"] for r in conn.execute(
                "SELECT id, people_override FROM transactions "
                "WHERE people_override IS NOT NULL")},
            {(r["txn_id"], r["line"]): r["people"] for r in conn.execute(
                "SELECT txn_id, line, people FROM transaction_splits "
                "WHERE people IS NOT NULL")})


def _receipt(conn, key, day, amount, items):
    conn.execute(
        """INSERT INTO costco_receipts (dedup_key, account, date, amount,
               receipt_type, category, is_refund, items_json)
           VALUES (%s,'main',%s,%s,'warehouse','Food & Drink',0,%s)""",
        (key, as_date(day), amount, jsonb(items)))


class AStoreMatchNeverTouchesAHandEdit(unittest.TestCase):
    def test_a_match_run_never_changes_any_hand_edit(self):
        for seed in range(4):
            rng = random.Random(seed)
            conn = make_db()
            self.addCleanup(conn.close)
            write_config(conn)
            c = _client(conn)
            sam = people.add(conn, "Sam")["id"]
            store_rows = []
            for i in range(12):
                day = TODAY - dt.timedelta(days=3 + i)
                amt = float(40 + i * 7)
                t = add_txn(conn, day, amt, "COSTCO WHSE",
                            txn_id=f"cm{seed}-{i}")
                if rng.random() < 0.6:
                    _receipt(conn, f"r{seed}-{i}", day, -amt, [
                        {"category": "Food & Drink", "amount": amt * 0.6},
                        {"category": "Home", "amount": amt * 0.4}])
                    store_rows.append(t)
                if rng.random() < 0.4:
                    c.post(f"/api/transactions/{t}/people",
                           json={"member": sam})
                if rng.random() < 0.3 and t not in store_rows:
                    splits.set_split(conn, t, [
                        {"category": "FOOD_AND_DRINK", "amount": amt - 10},
                        {"category": "HOME_IMPROVEMENT", "amount": 10}])
                    c.post(f"/api/transactions/{t}/people",
                           json={"member": None, "line": 2})
            costco_match.run_match(conn)
            before = _edits(conn)
            for _ in range(2):
                costco_match.run_match(conn)
                self.assertEqual(_edits(conn), before, seed)

    def test_a_line_of_a_stores_split_takes_no_hand_edit(self):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        sam = people.add(conn, "Sam")["id"]
        people.add(conn, "Alex")
        _receipt(conn, "r1", "2025-07-10", -100.0, [
            {"category": "Home", "amount": 20.0},
            {"category": "Food & Drink", "amount": 76.0}])
        t = add_txn(conn, "2025-07-10", 100.0, "COSTCO WHSE")
        costco_match.run_match(conn)
        r = _client(conn).post(f"/api/transactions/{t}/people",
                               json={"member": sam, "line": 1})
        self.assertEqual(r.status_code, 409)
        self.assertIn("store receipt", r.json()["detail"])

    def test_a_resplit_keeps_the_people_of_the_lines_that_survive(self):
        conn = make_db()
        self.addCleanup(conn.close)
        t = add_txn(conn, TODAY, 50.0, "INVENTED MARKET",
                    primary="FOOD_AND_DRINK")
        splits.set_split(conn, t, [{"category": "FOOD_AND_DRINK", "amount": 30},
                                   {"category": "HOME_IMPROVEMENT",
                                    "amount": 20}])
        conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                     "txn_id = %s", (jsonb([{"member": None, "pct": 100}]), t))
        splits.set_split(conn, t, [{"category": "HOME_IMPROVEMENT",
                                    "amount": 20},
                                   {"category": "TRAVEL", "amount": 30}])
        got = [r["people"] for r in conn.execute(
            "SELECT people FROM transaction_splits WHERE txn_id = %s "
            "ORDER BY line", (t,))]
        self.assertEqual(got, [[{"member": None, "pct": 100}], None])


def _merchant(conn, name):
    return str(conn.execute(
        "INSERT INTO merchants (name, name_source, kind) VALUES (%s, "
        "'layer1', 'merchant') RETURNING id", (name,)).fetchone()["id"])


def _rule(conn, kind, key, member):
    conn.execute("INSERT INTO person_rules (kind, key, shares) "
                 "VALUES (%s, %s, %s)",
                 (kind, key, jsonb([{"member": member, "pct": 100}])))


def _rules(conn):
    return {(r["kind"], r["key"]): (r["enabled"], r["disabled_reason"])
            for r in conn.execute("SELECT kind, key, enabled, "
                                  "disabled_reason FROM person_rules")}


class RulesFollowTheirKey(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.sam = people.add(self.conn, "Sam")["id"]
        self.alex = people.add(self.conn, "Alex")["id"]

    def test_a_fold_moves_the_losers_rule_and_the_survivors_own_wins(self):
        c = self.conn
        a, b, d = (_merchant(c, n) for n in ("Shop A", "Shop B", "Shop D"))
        _rule(c, "merchant", a, self.sam)
        selfemploy.follow_merchant(c, "Shop B", [a], (b, "Shop B"), [])
        self.assertEqual(_rules(c), {("merchant", b): (True, None)})
        _rule(c, "merchant", d, self.alex)
        selfemploy.follow_merchant(c, "Shop B", [d], (b, "Shop B"), [])
        got = _rules(c)
        self.assertEqual(got[("merchant", b)], (True, None))
        self.assertFalse(got[("merchant", d)][0])
        self.assertIn("Shop B", got[("merchant", d)][1])

    def test_a_split_copies_the_rule_to_every_part(self):
        c = self.conn
        a, b, d = (_merchant(c, n) for n in ("Shop A", "Shop B", "Shop D"))
        _rule(c, "merchant", a, self.sam)
        selfemploy.follow_merchant_split(
            c, a, "Shop A", [(b, "Shop B", []), (d, "Shop D", [])], False)
        self.assertEqual(set(_rules(c)), {("merchant", b), ("merchant", d)})

    def test_a_category_rename_moves_its_rule(self):
        c = self.conn
        add_txn(c, TODAY, 9.0, "INVENTED STUDIO", primary="Lessons")
        _rule(c, "category", "Lessons", self.sam)
        data.rename_category(c, "Lessons", "Classes")
        self.assertEqual(set(_rules(c)), {("category", "Classes")})

    def test_a_rule_that_reaches_nothing_says_so(self):
        c = self.conn
        add_txn(c, TODAY, 9.0, "INVENTED STUDIO", primary="Lessons")
        _rule(c, "category", "Lessons", self.sam)
        _rule(c, "category", "Nothing Here", self.sam)
        rules = {r["key"]: r["matches_nothing"] for r in
                 _client(c).get("/api/people/rules").json()["rules"]}
        self.assertEqual(rules, {"Lessons": False, "Nothing Here": True})

    def test_a_fold_through_the_identity_pass_carries_the_rule(self):
        # the call the nightly fold makes (merchant_identity.fold_twins)
        self.assertIn("selfemploy.follow_merchant(",
                      open(merchant_identity.__file__).read())


class TheOldOwnerDoor(unittest.TestCase):
    def test_it_never_overwrites_a_split_by_percent(self):
        conn = make_db()
        self.addCleanup(conn.close)
        sam = people.add(conn, "Sam")["id"]
        alex = people.add(conn, "Alex")["id"]
        t = add_txn(conn, TODAY, 10.0, "INVENTED")
        split = [{"member": sam, "pct": 50.0}, {"member": alex, "pct": 50.0}]
        conn.execute("UPDATE transactions SET people_override = %s WHERE "
                     "id = %s", (jsonb(split), t))
        c = _client(conn)
        for owner in ("Sam", ""):
            r = c.post(f"/api/transactions/{t}/owner", json={"owner": owner})
            self.assertEqual(r.status_code, 409, owner)
            # an older client cannot show a percent split: it is told how
            self.assertIn("update the app to change this charge's people",
                          r.json()["detail"])
        self.assertEqual(_edits(conn)[0][t], split)
        conn.execute("UPDATE transactions SET people_override = NULL")
        self.assertEqual(c.post(f"/api/transactions/{t}/owner",
                                json={"owner": "Sam"}).status_code, 200)


class TheOldLabelsBecomeHandEdits(unittest.TestCase):
    def test_each_per_charge_label_is_a_hand_edit(self):
        from oikonome.db import migrate
        conn = make_db()
        self.addCleanup(conn.close)
        sam = people.add(conn, "Sam")["id"]
        conn.execute("UPDATE accounts SET default_member_id = %s", (sam,))
        alex = people.add(conn, "Alex")["id"]
        a = add_txn(conn, TODAY, 5.0, "X")
        b = add_txn(conn, TODAY, 6.0, "Y")
        conn.execute("UPDATE transactions SET owner_override = ' alex ' "
                     "WHERE id = %s", (a,))
        conn.execute("UPDATE transactions SET owner_override = 'Joint' "
                     "WHERE id = %s", (b,))
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        admin.execute((migrate.HERE / "migrations" /
                       "242_each_charge_says_whose_it_is.sql").read_text())
        edits = _edits(conn)[0]
        self.assertEqual(edits[a], [{"member": alex, "pct": 100}])
        self.assertEqual(edits[b], [{"member": None, "pct": 100}])


    def test_the_restore_conversion_matches_the_migration(self):
        conn = make_db()
        self.addCleanup(conn.close)
        alex = people.add(conn, "Alex")["id"]
        a = add_txn(conn, TODAY, 5.0, "X")
        b = add_txn(conn, TODAY, 6.0, "Y")
        c = add_txn(conn, TODAY, 7.0, "Z")
        for t, label in ((a, " ALEX"), (b, "ours"), (c, "Nobody Named")):
            conn.execute("UPDATE transactions SET owner_override = %s "
                         "WHERE id = %s", (label, t))
        # "ours" on an account already Shared says nothing new
        self.assertEqual(people.overrides_as_edits(conn), 1)
        edits = _edits(conn)[0]
        self.assertEqual(edits, {a: [{"member": alex, "pct": 100}]})


class SubCentAmounts(unittest.TestCase):
    def test_people_add_up_to_the_printed_total(self):
        rng = random.Random(3)
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        p = [uuid.UUID(people.add(conn, n)["id"]) for n in ("A", "B", "C")]
        for i in range(120):
            t = add_txn(conn, TODAY - dt.timedelta(days=rng.randrange(300)),
                        round(rng.uniform(0.01, 90), 4), f"SUBCENT {i}",
                        primary=rng.choice(("FOOD_AND_DRINK", "TRAVEL")))
            if i % 3:
                conn.execute(
                    "UPDATE transactions SET people_override = %s WHERE "
                    "id = %s", (jsonb([{"member": str(p[i % 3]), "pct": 33.33},
                                       {"member": str(p[0 if i % 3 else 1]),
                                        "pct": 66.67}]
                                      if i % 3 == 1 else
                                      [{"member": str(p[1]), "pct": 100}]),
                                t))
        for rng_key in ("1y", "3m", "all"):
            total = reporting.spending_window(conn, TODAY, rng_key)["total"]
            parts = attribution.spending_by_person(conn, TODAY, rng_key)
            self.assertEqual(sum(parts.values()), round(total * 100), rng_key)




# ---- a machine, a merge or a re-split never drops a line's people --------

def _weighted(conn, t):
    """A charge's people weighted by its lines' amounts, as fractions."""
    amt = {r["line"]: abs(r["amount"]) for r in conn.execute(
        "SELECT line, amount FROM transaction_splits WHERE txn_id = %s",
        (t,))}
    if not amt:
        amt = {0: 1.0}
    total = sum(amt.values())
    out: dict = {}
    for (tid, line), a in attribution.shares_for(conn, [t]).items():
        for m, f in a.parts:
            out[m] = out.get(m, 0.0) + float(f) * amt.get(line, 0) / total
    return {m: round(v, 3) for m, v in out.items() if round(v, 3)}


class AMachineNeverDropsALinesPeople(unittest.TestCase):
    def test_the_stale_sweep_keeps_the_lines_people_as_the_charges(self):
        conn = make_db()
        self.addCleanup(conn.close)
        kid = people.add(conn, "Kid")["id"]
        sam = people.add(conn, "Sam")["id"]
        conn.execute("UPDATE accounts SET default_member_id = %s", (sam,))
        t = add_txn(conn, TODAY, 50.0, "INVENTED DINER",
                    primary="FOOD_AND_DRINK")
        splits.set_split(conn, t, [{"category": "FOOD_AND_DRINK",
                                    "amount": 30},
                                   {"category": "ENTERTAINMENT",
                                    "amount": 20}])
        conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                     "txn_id = %s AND line = 2",
                     (jsonb([{"member": kid, "pct": 100}]), t))
        was = _weighted(conn, t)
        conn.execute("UPDATE transactions SET amount = 58 WHERE id = %s", (t,))
        self.assertEqual(splits.drop_stale(conn), 2)
        self.assertEqual(_weighted(conn, t), was)
        words = attribution.row_people(conn, [t])[t]["words"]
        # line 1 said nothing of its own: its share still follows the rules
        self.assertEqual(words, "40 % Kid — your split by line, kept when "
                                "its lines were removed; the rest follows "
                                "the rules")

    def test_only_a_persons_act_changes_whose_a_hand_edited_charge_is(self):
        for seed in range(6):
            rng = random.Random(seed)
            conn = make_db()
            self.addCleanup(conn.close)
            write_config(conn)
            ps = [people.add(conn, n)["id"] for n in ("A", "B", "C")]
            ids = []
            for i in range(8):
                amt = float(20 + 5 * i)
                t = add_txn(conn, TODAY - dt.timedelta(days=i + 2), amt,
                            "COSTCO WHSE" if i % 2 else f"SHOP {i}",
                            txn_id=f"pp{seed}-{i}")
                ids.append(t)
                splits.set_split(conn, t, [
                    {"category": "FOOD_AND_DRINK", "amount": amt - 7},
                    {"category": "HOME_IMPROVEMENT", "amount": 7}])
                conn.execute(
                    "UPDATE transaction_splits SET people = %s WHERE "
                    "txn_id = %s AND line = %s",
                    (jsonb([{"member": rng.choice(ps), "pct": 100}]), t,
                     rng.choice((1, 2))))
            want = {t: _weighted(conn, t) for t in ids}
            for _step in range(10):
                op = rng.randrange(3)
                t = rng.choice(ids)
                if op == 0:
                    conn.execute("UPDATE transactions SET amount = amount + "
                                 "%s WHERE id = %s", (rng.choice((1, 3.5)),
                                                      t))
                    splits.drop_stale(conn)
                elif op == 1:
                    costco_match.run_match(conn)
                else:
                    conn.execute("UPDATE transactions SET category_primary ="
                                 " 'TRAVEL' WHERE id = %s", (t,))
                for x in ids:
                    got = _weighted(conn, x)
                    self.assertEqual(
                        {m: round(v, 2) for m, v in got.items()},
                        {m: round(v, 2) for m, v in want[x].items()},
                        (seed, _step, x))


class AMergeThatMovesChargesSaysSo(unittest.TestCase):
    def test_the_disabled_rule_counts_the_charges_and_the_doctor_names_it(self):
        from oikonome.web import doctor
        conn = make_db()
        self.addCleanup(conn.close)
        sam = people.add(conn, "Sam")["id"]
        alex = people.add(conn, "Alex")["id"]
        a, b = _merchant(conn, "Shop A"), _merchant(conn, "Shop B")
        _rule(conn, "merchant", a, alex)
        _rule(conn, "merchant", b, sam)
        for i in range(3):
            t = add_txn(conn, TODAY, 4.0, "SHOP A")
            conn.execute("UPDATE transactions SET merchant_id = %s WHERE "
                         "id = %s", (a, t))
        # as the fold does it: the rules follow, then the rows move
        attribution.follow_merchant(conn, [a], b, "Shop B")
        conn.execute("UPDATE transactions SET merchant_id = %s WHERE "
                     "merchant_id = %s", (b, a))
        selfemploy.follow_merchant(conn, "Shop B", [a], (b, "Shop B"), [])
        c = _client(conn)
        rules = {r["key"]: r for r in c.get("/api/people/rules").json()[
            "rules"]}
        self.assertIn("3 charges moved from Alex to Sam",
                      rules[a]["disabled_reason"])
        named = lambda: [r for r in doctor.checks(_tid(conn))  # noqa: E731
                         if r["name"] == "people rules turned off by a merge"]
        self.assertEqual(len(named()), 1)
        # the rules list says which notes are still to be seen, so the
        # editor offers "mark seen" only on those
        self.assertIs(rules[a]["reason_seen"], False)
        c.post(f"/api/people/rules/{rules[a]['id']}/seen")
        self.assertEqual(named(), [])
        again = {r["key"]: r for r in c.get("/api/people/rules").json()[
            "rules"]}
        self.assertIs(again[a]["reason_seen"], True)


class TheSplitDoorSaysWhatAResplitDrops(unittest.TestCase):
    def test_a_dry_run_names_only_the_lines_the_save_would_drop(self):
        conn = make_db()
        self.addCleanup(conn.close)
        kid = people.add(conn, "Kid")["id"]
        people.add(conn, "Sam")
        t = add_txn(conn, TODAY, 50.0, "INVENTED", primary="FOOD_AND_DRINK")
        conn.execute("UPDATE transactions SET people_override = %s WHERE "
                     "id = %s", (jsonb([{"member": kid, "pct": 100}]), t))
        splits.set_split(conn, t, [{"category": "FOOD_AND_DRINK",
                                    "amount": 30},
                                   {"category": "TRAVEL", "amount": 20}])
        conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                     "txn_id = %s AND line = 2",
                     (jsonb([{"member": None, "pct": 100}]), t))
        c = _client(conn)
        new = [{"category": "FOOD_AND_DRINK", "amount": 25},
               {"category": "TRAVEL", "amount": 25}]
        r = c.put(f"/api/transactions/{t}/split",
                  json={"parts": new, "dry_run": True})
        self.assertEqual(r.status_code, 200, r.text)
        # line 1 only inherits the charge's edit: nothing of its own to drop
        self.assertEqual([(d["line"], d["words"]) for d in r.json()["drops"]],
                         [(2, "Shared — your choice")])
        self.assertEqual(len(splits.for_txn(conn, t)), 2)
        self.assertEqual(splits.for_txn(conn, t)[0]["amount"], 30)


class ByPersonRoundsWhereEachPrintedFigureRounds(unittest.TestCase):
    def test_years_and_months_add_up_with_sub_cent_amounts(self):
        rng = random.Random(5)
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        p = [people.add(conn, n)["id"] for n in ("A", "B", "C")]
        for i in range(150):
            t = add_txn(conn, TODAY - dt.timedelta(days=rng.randrange(800)),
                        round(rng.uniform(0.01, 90), 4), f"SUBCENT {i}",
                        primary=rng.choice(("FOOD_AND_DRINK", "TRAVEL")))
            conn.execute("UPDATE transactions SET people_override = %s "
                         "WHERE id = %s", (jsonb(
                             [{"member": p[i % 3], "pct": 33.33},
                              {"member": p[(i + 1) % 3], "pct": 66.67}]), t))
        sp = reporting.compute_spending(conn, TODAY)
        excl, ex_p = reporting.excluded_accounts_sql(conn)
        where = f"{reporting.SPEND_WHERE} {excl}"
        years = attribution.by_person(
            conn, where, tuple(ex_p),
            printed={y: a for y, a, _n in sp["by_year"]},
            group="to_char(t.date, 'YYYY')", per_group=True)
        for y, amt, _n in sp["by_year"]:
            self.assertEqual(sum(years[y].values()), round(amt * 100), y)
        months = attribution.by_person(
            conn, f"{reporting.SPEND_WHERE} AND t.date >= %s::date - "
                  f"INTERVAL '36 months' {excl}", (TODAY, *ex_p),
            printed=dict(sp["by_month"]),
            group="to_char(t.date, 'YYYY-MM')", per_group=True)
        for ym, amt in sp["by_month"]:
            self.assertEqual(sum(months[ym].values()), round(amt * 100), ym)


class NamesAndKeys(unittest.TestCase):
    def test_a_name_with_a_control_character_is_refused(self):
        conn = make_db()
        self.addCleanup(conn.close)
        with self.assertRaises(people.PeopleError):
            people.add(conn, "Sa\x07m")

    def test_zero_width_spaces_go_from_the_ends_and_joiners_stay(self):
        family = "\U0001F469‍\U0001F467"
        self.assertEqual(people.tidy_name("​ Sam ﻿"), "Sam")
        self.assertEqual(people.tidy_name(f"Team {family}"),
                         f"Team {family}")

    def test_a_category_rule_key_collapses_runs_of_spaces(self):
        self.assertEqual(attribution.category_key("  Kids   lessons "),
                         "Kids lessons")

    def test_a_label_naming_the_accounts_own_person_stays_a_label(self):
        from oikonome.db import migrate
        conn = make_db()
        self.addCleanup(conn.close)
        sam = people.add(conn, "Sam")["id"]
        conn.execute("UPDATE accounts SET default_member_id = %s "
                     "WHERE id = 'card'", (sam,))
        t = add_txn(conn, TODAY, 5.0, "X", account="card")
        conn.execute("UPDATE transactions SET owner_override = 'Sam' "
                     "WHERE id = %s", (t,))
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        admin.execute((migrate.HERE / "migrations" /
                       "242_each_charge_says_whose_it_is.sql").read_text())
        self.assertNotIn(t, _edits(conn)[0])
        self.assertEqual(people.overrides_as_edits(conn), 0)


# ---- a rename or a fold never moves a share between people -------------

def _line_split(conn, t, lines):
    splits.set_split(conn, t, [{"category": c, "amount": a}
                               for c, a, _p in lines])
    for n, (_c, _a, who) in enumerate(lines, 1):
        if who is not None:
            conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                         "txn_id = %s AND line = %s",
                         (jsonb(who), t, n))


class ARenameNeverMovesAShareBetweenPeople(unittest.TestCase):
    def test_two_lines_merged_by_a_rename_keep_both_peoples_shares(self):
        conn = make_db()
        self.addCleanup(conn.close)
        kid = people.add(conn, "Kid")["id"]
        sam = people.add(conn, "Sam")["id"]
        for n in (2, 3):
            t = add_txn(conn, TODAY, 60.0 + 10 * (n - 2), f"INVENTED {n}",
                        primary="Dining")
            lines = [("Kids fun", 20, [{"member": kid, "pct": 100}]),
                     ("Dining", 40, [{"member": sam, "pct": 100}])]
            if n == 3:
                lines.append(("TRAVEL", 10, None))
            _line_split(conn, t, lines)
            was = _weighted(conn, t)
            data.rename_category(conn, "Kids fun", "Dining")
            self.assertEqual(_weighted(conn, t), was, n)

    def test_random_renames_and_merges_never_move_a_share(self):
        cats = ["Lessons", "Classes", "Outings", "Snacks"]
        for seed in range(5):
            rng = random.Random(seed)
            conn = make_db()
            self.addCleanup(conn.close)
            ps = [people.add(conn, n)["id"] for n in ("A", "B", "C")]
            ids = []
            for i in range(6):
                t = add_txn(conn, TODAY, 90.0, f"MIX {i}", primary="Outings",
                            txn_id=f"rn{seed}-{i}")
                pick = rng.sample(cats, 3)
                _line_split(conn, t, [
                    (pick[0], 30, [{"member": rng.choice(ps), "pct": 100}]),
                    (pick[1], 40, None if rng.random() < 0.5 else
                     [{"member": ps[0], "pct": 25.5},
                      {"member": None, "pct": 74.5}]),
                    (pick[2], 20, None)])
                ids.append(t)
            want = {t: _weighted(conn, t) for t in ids}
            names = list(cats)
            for _ in range(3):
                old, new = rng.sample(names, 2)
                data.rename_category(conn, old, new)
                names.remove(old)
                for t in ids:
                    got = {m: round(v, 2) for m, v in
                           _weighted(conn, t).items()}
                    self.assertEqual(got, {m: round(v, 2) for m, v in
                                           want[t].items()}, (seed, old, t))


class AShareLeftToTheRulesFollowsThem(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.kid = people.add(self.conn, "Kid")["id"]
        self.sam = people.add(self.conn, "Sam")["id"]
        self.alex = people.add(self.conn, "Alex")["id"]

    def test_a_kept_split_leaves_a_ruled_lines_share_to_the_rules(self):
        c = self.conn
        _rule(c, "category", "TRAVEL", self.sam)
        t = add_txn(c, TODAY, 50.0, "INVENTED", primary="TRAVEL")
        _line_split(c, t, [("FOOD_AND_DRINK", 20,
                            [{"member": self.kid, "pct": 100}]),
                           ("TRAVEL", 30, None)])
        c.execute("UPDATE transactions SET amount = 55 WHERE id = %s", (t,))
        splits.drop_stale(c)
        stored = _edits(c)[0][t]
        self.assertIn({"member": "rules", "pct": 60.0,
                       "kept_from_lines": True}, stored)
        self.assertEqual(_weighted(c, t), {uuid.UUID(self.kid): 0.4,
                                           uuid.UUID(self.sam): 0.6})
        # the rules' share moves with the rule; the person's does not
        c.execute("UPDATE person_rules SET shares = %s WHERE key = 'TRAVEL'",
                  (jsonb([{"member": self.alex, "pct": 100}]),))
        self.assertEqual(_weighted(c, t), {uuid.UUID(self.kid): 0.4,
                                           uuid.UUID(self.alex): 0.6})

    def test_the_doors_refuse_a_rules_share(self):
        t = add_txn(self.conn, TODAY, 5.0, "X")
        r = _client(self.conn).post(f"/api/transactions/{t}/people", json={
            "people": [{"member": self.kid, "pct": 50},
                       {"member": "rules", "pct": 50}]})
        self.assertEqual(r.status_code, 400)

    def test_people_and_shared_add_up_with_rules_shares(self):
        rng = random.Random(9)
        c = self.conn
        _rule(c, "category", "TRAVEL", self.sam)
        for i in range(80):
            t = add_txn(c, TODAY - dt.timedelta(days=rng.randrange(200)),
                        round(rng.uniform(0.01, 80), 4), f"PART {i}",
                        primary=rng.choice(("TRAVEL", "FOOD_AND_DRINK")))
            c.execute("UPDATE transactions SET people_override = %s WHERE "
                      "id = %s", (jsonb([{"member": self.kid, "pct": 33.33},
                                         {"member": "rules",
                                          "pct": 66.67}]), t))
        for key in ("1y", "all"):
            total = reporting.spending_window(c, TODAY, key)["total"]
            parts = attribution.spending_by_person(c, TODAY, key)
            self.assertEqual(sum(parts.values()), round(total * 100), key)


class AFoldCountsOnlyTheChargesThatChangedPerson(unittest.TestCase):
    def test_the_survivors_own_charges_are_not_counted(self):
        conn = make_db()
        self.addCleanup(conn.close)
        sam = people.add(conn, "Sam")["id"]
        alex = people.add(conn, "Alex")["id"]
        a, b = _merchant(conn, "Shop A"), _merchant(conn, "Shop B")
        _rule(conn, "merchant", a, alex)
        _rule(conn, "merchant", b, sam)
        for m, n in ((a, 2), (b, 3)):
            for i in range(n):
                t = add_txn(conn, TODAY, 4.0, f"SHOP {m}")
                conn.execute("UPDATE transactions SET merchant_id = %s "
                             "WHERE id = %s", (m, t))
        # the rules follow before the fold moves the rows, as it does
        attribution.follow_merchant(conn, [a], b, "Shop B")
        reason = conn.execute("SELECT disabled_reason FROM person_rules "
                              "WHERE key = %s", (a,)).fetchone()
        self.assertIn("2 charges moved from Alex to Sam",
                      reason["disabled_reason"])


class ASharedLabelOnASharedAccountStaysALabel(unittest.TestCase):
    def test_it_is_not_turned_into_a_hand_edit(self):
        conn = make_db()
        self.addCleanup(conn.close)
        t = add_txn(conn, TODAY, 5.0, "X", account="card")
        conn.execute("UPDATE transactions SET owner_override = 'Joint' "
                     "WHERE id = %s", (t,))
        self.assertEqual(people.overrides_as_edits(conn), 0)
        from oikonome.db import migrate
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        admin.execute((migrate.HERE / "migrations" /
                       "242_each_charge_says_whose_it_is.sql").read_text())
        self.assertNotIn(t, _edits(conn)[0])


if __name__ == "__main__":
    unittest.main()
