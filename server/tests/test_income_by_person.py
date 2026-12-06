"""Income by person (specs/person-attribution.md, "Income by person").

A household of two reads its income by person: a paycheck is the income
of whoever held the role it was answered for on the day it landed, two
people's pay in one deposit is Shared, pay that is not one person's job
pay follows its payer's rule alone, and everything else follows the same
rules a charge does. Each printed figure — a month's income, the year's,
a tax year's wages — is cut so the people and Shared add up to it to the
cent. A household of one sees none of it and is asked nothing new.

Every name and figure here is invented.
"""
import datetime as dt
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.engine import attribution, paychecks, people

from .util import add_txn, make_db, write_config

D = dt.date
YEAR = 2026
PAYROLL = "Northwind Payroll"


def _tid(conn):
    return conn.execute("SELECT current_setting('app.tenant_id') AS t"
                        ).fetchone()["t"]


def _client(conn):
    from oikonome.web import api, reporting_api, security
    from oikonome.web.session_user import current_user
    security._limiter._hits.clear()
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(reporting_api.router)
    tid = _tid(conn)
    app.dependency_overrides[current_user] = lambda: {
        "tenant_id": tid, "role": "owner"}
    return TestClient(app)


class _Household(unittest.TestCase):
    """Alex and Sam, one joint checking account, no business."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.c = _client(self.conn)
        self.alex = people.add(self.conn, "Alex")["id"]
        self.sam = people.add(self.conn, "Sam")["id"]
        self._n = 0

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def pay(self, day, amount, name=PAYROLL, account="chk",
            detailed="INCOME_WAGES"):
        self._n += 1
        return add_txn(self.conn, day, -amount, name, account=account,
                       primary="INCOME", detailed=detailed,
                       txn_id=f"pay{self._n}")

    def biweekly(self, first, last, amount, name=PAYROLL):
        out, d = [], first
        while d <= last:
            out.append(self.pay(d, amount, name))
            d += dt.timedelta(days=14)
        return out

    def on(self, day):
        return self.conn.execute(
            "SELECT id FROM transactions WHERE id LIKE 'pay%%' AND date = %s",
            (day,)).fetchone()["id"]

    def view(self, year=YEAR):
        return self.ok(self.c.get(f"/api/reports/cashflow/people?year={year}"))

    def series(self, name=PAYROLL, year=YEAR):
        rows = [r for r in self.view(year)["pay_series"]
                if r["name"] == name]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def answer(self, answer, name=PAYROLL, year=YEAR):
        row = self.series(name, year)
        return self.ok(self.c.post("/api/business/paycheck-series", json={
            "key": row["key"], "answer": answer, "year": year}))

    def role(self, role, member, frm=None):
        body = {"role": role, "member": member,
                "seen": self.ok(self.c.get("/api/people"))[
                    "role_version"][role]}
        if frm:
            body["from"] = frm
        return self.ok(self.c.post("/api/people/roles", json=body))

    def account_is(self, member):
        self.conn.execute("UPDATE accounts SET default_member_id = %s, "
                          "default_member_set_at = now() WHERE id = 'chk'",
                          (member,))

    def who(self, txn_id):
        """A deposit's people as {name: fraction}, and its source."""
        a = attribution.shares_for(self.conn, [txn_id])[(txn_id, 0)]
        names = {self.alex: "Alex", self.sam: "Sam", None: "Shared"}
        return ({names[str(m) if m else None]: float(f)
                 for m, f in a.parts}, a.source)

    def parts(self, view=None):
        """{name: (year part, [month parts])} of the by-person view."""
        view = view or self.view()
        return {p["name"]: (p["total"], p["months"])
                for p in view["by_person"]}

    def rule(self, payer, member):
        """A store rule for the payer of the deposits named `payer`."""
        mid = self.conn.execute(
            "INSERT INTO merchants (name, name_source, kind) VALUES "
            "(%s, 'layer1', 'merchant') RETURNING id", (payer,)
        ).fetchone()["id"]
        self.conn.execute("UPDATE transactions SET merchant_id = %s "
                          "WHERE name = %s", (mid, payer))
        return self.ok(self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": str(mid), "member": member}))


class WhoseEachDepositIs(_Household):
    def test_her_paychecks_are_her_income(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        add_txn(self.conn, D(YEAR, 3, 31), -200.0, "Contoso Bank interest",
                account="chk", primary="INCOME",
                detailed="INCOME_INTEREST_EARNED", txn_id="int1")
        self.account_is(self.alex)
        self.role("spouse", self.sam)
        self.answer("spouse")
        view = self.view()
        got = self.parts(view)
        march = view["months"].index(f"{YEAR}-03")
        # March: two checks are Sam's, the interest follows the account
        self.assertEqual(got["Sam"][1][march], 3000.0)
        self.assertEqual(got["Alex"][1][march], 200.0)
        self.assertEqual(got["Shared"][1][march], 0.0)
        self.assertEqual(view["printed"]["months"][march], 3200.0)
        self.assertEqual(self.who("pay1"), ({"Sam": 1.0}, "pay_spouse"))

    def test_income_by_person_adds_up_to_the_figure_it_prints(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 11, 20), 1640.37)
        for i, cents in enumerate((1, 33, 67, 99)):
            add_txn(self.conn, D(YEAR, 2 + i, 11), -(40 + cents / 100),
                    "Contoso refund desk", account="chk", primary="INCOME",
                    txn_id=f"odd{i}")
        self.ok(self.c.post("/api/transactions/odd0/people", json={
            "people": [{"member": self.alex, "pct": 33.33},
                       {"member": self.sam, "pct": 66.67}]}))
        self.role("primary", self.alex)
        self.answer("primary")
        view = self.view()
        self.assertGreater(len(view["months"]), 10)
        for i, printed in enumerate(view["printed"]["months"]):
            self.assertEqual(
                round(sum(p["months"][i] for p in view["by_person"]), 2),
                printed, view["months"][i])
        self.assertEqual(
            round(sum(p["total"] for p in view["by_person"]), 2),
            view["printed"]["year"])

    def _store(self, txn_id, parts):
        """A store of its own for one deposit, with a rule in `parts`."""
        import uuid
        from psycopg.types.json import Jsonb
        mid = self.conn.execute(
            "INSERT INTO merchants (name, name_source, kind) VALUES "
            "(%s, 'layer1', 'merchant') RETURNING id", (f"Store {txn_id}",)
        ).fetchone()["id"]
        self.conn.execute("UPDATE transactions SET merchant_id = %s "
                          "WHERE id = %s", (mid, txn_id))
        if parts:
            self.conn.execute(
                "INSERT INTO person_rules (kind, key, shares) "
                "VALUES ('merchant', %s, %s)",
                (str(mid), Jsonb(attribution.stored_shares(
                    tuple((uuid.UUID(m), pct) for m, pct in parts)))))

    def test_an_archived_person_in_one_month_keeps_every_row_its_own(self):
        """A person's year is the sum of their months, and each row is
        looked up by its person: an archived person who gets a cent in one
        month must not take another row's money or push Shared out."""
        pat = people.add(self.conn, "Pat")["id"]
        for tid, month, amount in (("c1", 1, 3000.0), ("c2", 2, 0.01),
                                   ("c3", 3, 0.01), ("c4", 4, 100.0)):
            add_txn(self.conn, D(YEAR, month, 12), -amount,
                    f"Contoso credit {tid}", account="chk",
                    primary="INCOME", txn_id=tid)
        self._store("c1", ((self.alex, 100),))
        self._store("c2", ((pat, 40), (self.alex, 30), (self.sam, 30)))
        self._store("c3", ((self.alex, 30), (self.sam, 70)))
        people.archive(self.conn, pat)
        view = self.view()
        got = self.parts(view)
        self.assertEqual({n: t for n, (t, _m) in got.items()},
                         {"Alex": 3000.0, "Sam": 0.01, "Pat": 0.01,
                          "Shared": 100.0})
        for name, (total, months) in got.items():
            self.assertEqual(round(sum(months), 2), total, name)
        self.assertEqual(round(sum(t for t, _m in got.values()), 2),
                         view["printed"]["year"])

    def test_joint_pay_is_shared(self):
        ids = self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 2100.0)
        self.rule(PAYROLL, self.alex)
        self.assertEqual(self.who(ids[0])[0], {"Alex": 1.0})
        row = self.series()
        self.assertIn("joint", [a["value"] for a in row["answers"]])
        self.answer("joint")
        self.assertEqual(self.who(ids[0]), ({"Shared": 1.0}, "pay_joint"))
        self.assertEqual(self.parts()["Alex"][0], 0.0)

    def test_spouse_pay_with_no_spouse_is_shared_and_asks_once(self):
        ids = self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.account_is(self.alex)
        self.answer("spouse")
        self.assertEqual(self.view()["role_unset"], ["spouse"])
        self.assertEqual(self.who(ids[0]),
                         ({"Shared": 1.0}, "pay_unset_spouse"))
        self.assertEqual(self.series()["holders"]["spouse"],
                         "not set — Shared")
        self.role("spouse", self.sam)
        self.assertEqual(self.view()["role_unset"], [])
        self.assertEqual(self.who(ids[0])[0], {"Sam": 1.0})

    def test_not_pay_deposit_follows_its_payer_rule_else_shared_whatever_account(
            self):
        ids = self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 900.0)
        # the account is Sam's own: pay answered "not wages" still is not
        self.account_is(self.sam)
        self.assertEqual(self.who(ids[0]), ({"Sam": 1.0}, "account"))
        self.answer("no")
        self.assertEqual(self.who(ids[0]), ({"Shared": 1.0}, "pay_no"))
        self.rule(PAYROLL, self.alex)
        self.assertEqual(self.who(ids[0]), ({"Alex": 1.0}, "merchant"))

    def test_moving_a_role_keeps_past_pay_with_the_old_holder(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 11, 20), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary")
        self.role("primary", self.sam, f"{YEAR}-07-01")
        self.assertEqual(self.who(self.on(D(YEAR, 6, 26)))[0],
                         {"Alex": 1.0})
        self.assertEqual(self.who(self.on(D(YEAR, 7, 10)))[0], {"Sam": 1.0})
        self.assertEqual(
            self.series()["holders"]["primary"],
            f"Alex until 06/30/{YEAR}, Sam from 07/01/{YEAR}")

    def test_a_role_change_says_how_many_pay_deposits_it_moves(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 11, 20), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary")
        after = self.conn.execute(
            "SELECT count(*) AS n FROM transactions WHERE id LIKE 'pay%%' "
            "AND date >= %s", (D(YEAR, 7, 1),)).fetchone()["n"]
        seen = self.ok(self.c.get("/api/people"))["role_version"]["primary"]
        got = self.ok(self.c.post("/api/people/roles", json={
            "role": "primary", "member": self.sam, "from": f"{YEAR}-07-01",
            "seen": seen, "dry_run": True}))
        self.assertEqual(got["would_move"], after)
        self.assertEqual(got["would_move_text"],
                         f"{after} pay deposits change person.")
        self.assertFalse(got["saved"])
        # nothing was written: the same change still counts the same
        self.assertEqual(self.who("pay1")[0], {"Alex": 1.0})
        got = self.ok(self.c.post("/api/people/roles", json={
            "role": "spouse", "member": self.sam, "seen": "none",
            "dry_run": True}))
        self.assertEqual(got["would_move_text"],
                         "No pay deposit changes person.")

    def test_pay_after_a_move_to_no_one_follows_the_rules(self):
        ids = self.biweekly(D(YEAR, 1, 9), D(YEAR, 11, 20), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary")
        self.role("primary", None, f"{YEAR}-08-01")
        last = ids[-1]
        self.assertEqual(self.who(ids[0])[0], {"Alex": 1.0})
        self.assertEqual(self.who(last), ({"Shared": 1.0}, "shared"))
        self.account_is(self.sam)
        self.assertEqual(self.who(last), ({"Sam": 1.0}, "account"))
        self.rule(PAYROLL, self.alex)
        self.assertEqual(self.who(last), ({"Alex": 1.0}, "merchant"))
        words = attribution.row_people(self.conn, [last])[last]["words"]
        self.assertIn("the primary earner is no one on this date", words)

    def test_a_deposit_of_december_has_one_answer(self):
        ids = self.biweekly(D(YEAR - 1, 7, 4), D(YEAR, 6, 30), 1500.0)
        self.role("spouse", self.sam)
        self.answer("spouse")
        both = paychecks.deposit_people(self.conn, {YEAR - 1, YEAR},
                                        people._today(self.conn))
        self.assertEqual({both[t] for t in ids}, {"spouse"})
        self.assertEqual(len(both), len(ids))

    def test_a_hand_edit_on_a_paycheck_wins(self):
        ids = self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.role("spouse", self.sam)
        self.answer("spouse")
        self.ok(self.c.post(f"/api/transactions/{ids[0]}/people", json={
            "member": self.alex}))
        self.assertEqual(self.who(ids[0]), ({"Alex": 1.0}, "user"))
        self.assertEqual(self.who(ids[1])[0], {"Sam": 1.0})

    def test_a_payer_rule_beats_a_category_rule_on_a_deposit(self):
        add_txn(self.conn, D(YEAR, 4, 6), -1200.0, "Contoso", account="chk",
                primary="INCOME", txn_id="other")
        self.ok(self.c.post("/api/people/rules", json={
            "kind": "category", "key": "INCOME", "member": "shared"}))
        self.assertEqual(self.who("other"), ({"Shared": 1.0}, "category"))
        self.rule("Contoso", self.alex)
        self.assertEqual(self.who("other"), ({"Alex": 1.0}, "merchant"))
        self.assertEqual(self.parts()["Alex"][0], 1200.0)

    def test_a_card_refund_reads_no_pay(self):
        # a page of charges and card refunds never reads the pay series
        add_txn(self.conn, D(YEAR, 3, 3), -25.0, "INVENTED STORE",
                txn_id="back")
        ctx = attribution.context(self.conn)
        attribution.shares_for(self.conn, ["back"], ctx=ctx)
        self.assertEqual(ctx.pay_years, set())


class TheDoorAndTheWords(_Household):
    def test_a_series_that_paid_only_last_year_can_be_answered(self):
        self.biweekly(D(YEAR - 1, 1, 9), D(YEAR - 1, 6, 30), 1500.0)
        row = self.series(year=YEAR - 1)
        # without the year the door places the key among this year's
        r = self.c.post("/api/business/paycheck-series", json={
            "key": row["key"], "answer": "spouse"})
        self.assertEqual(r.status_code, 409, r.text)
        self.answer("spouse", year=YEAR - 1)
        self.assertEqual(self.series(year=YEAR - 1)["answer"], "spouse")
        r = self.c.post("/api/business/paycheck-series", json={
            "key": row["key"], "answer": "spouse", "year": 2099})
        self.assertEqual(r.status_code, 400, r.text)

    def test_a_year_with_no_pay_yet_reads_as_nothing_for_anyone(self):
        from oikonome import localtime
        this = localtime.household_day(self.conn).year
        self.biweekly(D(this - 1, 1, 9), D(this - 1, 6, 30), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary", year=this - 1)
        # the year left out is the household's own year
        for got in (self.view(this),
                    self.ok(self.c.get("/api/reports/cashflow/people"))):
            self.assertTrue(got["shown"])
            self.assertEqual(got["year"], this)
            self.assertEqual(got["printed"]["year"], 0.0)
            self.assertEqual(len(got["by_person"]), 3)
            for p in got["by_person"]:
                self.assertEqual(p["total"], 0.0, p)
                self.assertEqual(len(p["months"]), len(got["months"]))
            self.assertEqual(got["pay_series"], [])
            self.assertEqual(got["role_unset"], [])
            self.assertIn("_built_at", got)

    def test_a_year_before_any_role_was_held_keeps_its_parts_adding_up(self):
        self.biweekly(D(YEAR - 3, 1, 9), D(YEAR - 3, 6, 30), 1500.0)
        self.role("primary", self.alex, f"{YEAR - 1}-03-01")
        self.answer("primary", year=YEAR - 3)
        got = self.view(YEAR - 3)
        # nobody held the role that year: its pay is Shared, to the cent
        parts = self.parts(got)
        self.assertGreater(got["printed"]["year"], 0)
        self.assertEqual(parts["Shared"][0], got["printed"]["year"])
        self.assertEqual(parts["Alex"][0], 0.0)
        self.assertEqual(parts["Sam"][0], 0.0)
        self.assertEqual(self.series(year=YEAR - 3)["answer"], "primary")
        # a year with nothing on the ledger at all is answered, empty
        old = self.view(1990)
        self.assertEqual(old["printed"]["year"], 0.0)
        self.assertEqual(old["pay_series"], [])

    def test_a_year_that_has_not_begun_or_is_no_year_is_refused(self):
        from oikonome import localtime
        this = localtime.household_day(self.conn).year
        for year, words in ((this + 1, "year must be a year that has begun"),
                            (1899, "year out of range"),
                            (2101, "year out of range")):
            r = self.c.get(f"/api/reports/cashflow/people?year={year}")
            self.assertEqual(r.status_code, 400, (year, r.text))
            self.assertEqual(r.json()["detail"], words)

    def test_a_viewer_reads_income_by_person_and_changes_nothing(self):
        from oikonome.web.session_user import current_user
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary")
        as_owner = self.view()
        tid = _tid(self.conn)
        self.c.app.dependency_overrides[current_user] = lambda: {
            "tenant_id": tid, "role": "viewer"}
        got = self.view()
        for key in ("by_person", "printed", "pay_series", "months"):
            self.assertEqual(got[key], as_owner[key], key)
        r = self.c.post("/api/people/roles", json={
            "role": "spouse", "member": self.sam, "seen": "none"})
        self.assertEqual(r.status_code, 403, r.text)
        r = self.c.post("/api/people/roles", json={
            "role": "spouse", "member": self.sam, "seen": "none",
            "dry_run": True})
        self.assertEqual(r.status_code, 403, r.text)

    def test_a_one_person_household_sees_no_new_pay_question(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.answer("joint")
        self.ok(self.c.post(f"/api/people/{self.sam}/archive"))
        view = self.view()
        view.pop("_built_at")
        self.assertEqual(view, {"shown": False})
        today = people._today(self.conn)
        (row,) = paychecks.received(self.conn, "primary", YEAR,
                                    today)["listed"]
        self.assertEqual(row["question"], paychecks.ANSWER_WORDS[False][0])
        # the stored answer's own word is still listed; nothing else is new
        self.assertEqual([a["value"] for a in row["answers"]],
                         [*paychecks.ANSWER_WORDS[False][1], "joint"])
        self.ok(self.c.post("/api/business/paycheck-series", json={
            "key": row["key"], "answer": "none"}))
        (row,) = paychecks.received(self.conn, "primary", YEAR,
                                    today)["listed"]
        self.assertEqual({a["value"]: a["label"] for a in row["answers"]},
                         paychecks.ANSWER_WORDS[False][1])
        cash = self.ok(self.c.get("/api/reports/cashflow"))
        self.assertIsNone(cash.get("reported_wages_by_person"))

    def test_the_weekly_question_offers_two_peoples_pay_on_its_own(self):
        d = D(YEAR, 1, 2)
        while d <= D(YEAR, 6, 30):
            self.pay(d, 800.0)
            d += dt.timedelta(days=7)
        row = self.series()
        labels = {a["value"]: a["label"] for a in row["answers"]}
        self.assertEqual(list(labels), ["primary", "spouse", "no", "joint"])
        self.assertEqual(labels["no"],
                         "No — not wages with Social Security withheld")
        self.assertEqual(labels["joint"], "No — it is two people's pay")


class WagesByPerson(_Household):
    def wages(self, primary=None, spouse=None, wages=None, year=YEAR - 1):
        self.conn.execute(
            "INSERT INTO income_annual (year, wages, primary_wages, "
            "spouse_wages) VALUES (%s, %s, %s, %s)",
            (year, wages, primary, spouse))

    def line(self, year=YEAR - 1):
        cash = self.ok(self.c.get("/api/reports/cashflow"))
        got = cash["reported_wages_by_person"][str(year)]
        self.assertEqual(round(sum(p["amount"] for p in got["parts"]), 2),
                         got["total"])
        return ({p["name"]: p["amount"] for p in got["parts"]}, got["note"])

    def test_a_household_without_a_business_sees_wages_by_person_on_the_income_page(
            self):
        self.wages(primary=61_200.0, spouse=48_300.0)
        self.role("primary", self.sam)
        self.role("spouse", self.alex)
        self.assertEqual(self.line(), (
            {"Alex": 48_300.0, "Sam": 61_200.0, "Shared": 0.0}, None))
        cash = self.ok(self.c.get("/api/reports/cashflow"))
        self.assertEqual(
            cash["reported_wages_by_person"][str(YEAR - 1)]["text"],
            "Alex $48,300.00 · Sam $61,200.00")

    def test_wages_nobody_holds_the_role_for_are_shared(self):
        self.wages(primary=50_000.0, spouse=20_000.0, wages=75_000.0)
        self.role("primary", self.alex)
        # the spouse was never set; the return's wages exceed the W-2s'
        self.assertEqual(self.line(), (
            {"Alex": 50_000.0, "Sam": 0.0, "Shared": 25_000.0}, None))

    def test_a_tax_year_with_a_role_move_splits_at_the_move(self):
        y = YEAR - 1
        self.wages(primary=40_000.01, year=y)
        self.biweekly(D(y, 1, 3), D(y, 12, 31), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary", year=y)
        self.role("primary", self.sam, f"{y}-07-01")
        got, note = self.line(y)
        days = [r["date"] for r in self.conn.execute(
            "SELECT date FROM transactions WHERE id LIKE 'pay%%'")]
        before = sum(1 for d in days if d < D(y, 7, 1))
        self.assertAlmostEqual(got["Alex"], 40_000.01 * before / len(days),
                               delta=0.01)
        self.assertEqual(round(got["Alex"] + got["Sam"], 2), 40_000.01)
        self.assertEqual(got["Shared"], 0.0)
        self.assertEqual(note, "split at the role move (07/01)")

    def test_a_role_first_set_mid_year_leaves_the_earlier_share_shared(self):
        y = YEAR - 1
        self.wages(primary=36_500.0, year=y)
        self.conn.execute("INSERT INTO member_roles (role, member_id, since)"
                          " VALUES ('primary', %s, %s)",
                          (self.alex, D(y, 7, 2)))
        # no answered pay on the ledger: by days (182 of 365 before 07/02)
        got, _note = self.line(y)
        self.assertEqual(got, {"Alex": 18_300.0, "Sam": 0.0,
                               "Shared": 18_200.0})

    def test_wages_by_person_gives_a_no_one_period_to_the_people_its_pay_went_to(
            self):
        y = YEAR - 1
        self.wages(primary=30_000.0, year=y)
        self.biweekly(D(y, 1, 3), D(y, 6, 20), 1500.0)
        self.biweekly(D(y, 7, 4), D(y, 12, 20), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary", year=y)
        self.role("primary", None, f"{y}-07-01")
        got, _note = self.line(y)
        # 13 checks either side; nothing names the later pay: Shared
        self.assertEqual(got, {"Alex": 15_000.0, "Sam": 0.0,
                               "Shared": 15_000.0})
        self.rule(PAYROLL, self.sam)
        got, _note = self.line(y)
        self.assertEqual(got, {"Alex": 15_000.0, "Sam": 15_000.0,
                               "Shared": 0.0})

    def _many_years(self):
        """Five wage years: two plain, one whose role moves to a third
        person mid-year, one whose role holds no one from mid-year, one
        with no wages."""
        moved, empty = YEAR - 2, YEAR - 1
        self.wages(primary=52_000.0, spouse=31_000.0, year=YEAR - 4)
        self.wages(primary=54_000.0, wages=60_000.0, year=YEAR - 3)
        self.wages(primary=40_000.01, spouse=12_500.0, year=moved)
        self.wages(primary=30_000.0, year=empty)
        self.wages(year=YEAR - 5)
        self.biweekly(D(moved, 1, 3), D(moved, 12, 31), 1500.0)
        self.biweekly(D(empty, 1, 2), D(empty, 12, 20), 1500.0)
        self.role("primary", self.alex)
        self.role("spouse", self.sam)
        self.answer("primary", year=moved)
        self.answer("primary", year=empty)
        robin = people.add(self.conn, "Robin")["id"]
        self.role("primary", robin, f"{moved}-07-01")
        self.role("primary", None, f"{empty}-07-01")
        self.rule(PAYROLL, self.sam)

    def _counted(self):
        from oikonome.engine import reporting

        class Counting:
            def __init__(self, conn):
                self._conn, self.statements = conn, []

            def execute(self, sql, *a, **kw):
                self.statements.append(str(sql))
                return self._conn.execute(sql, *a, **kw)

            def __getattr__(self, name):
                return getattr(self._conn, name)
        conn = Counting(self.conn)
        got = reporting._reported_wages_people(
            conn, reporting.reported_income(self.conn),
            people._today(self.conn))
        return got["reported_wages_by_person"], conn.statements

    def test_every_years_line_is_the_one_that_year_reads_on_its_own(self):
        self._many_years()
        today = people._today(self.conn)
        got, _statements = self._counted()
        self.assertEqual(sorted(got), [str(YEAR - y) for y in (4, 3, 2, 1)])
        for year, line in got.items():
            self.assertEqual(
                line, people.wages_by_person(self.conn, int(year), today))
        self.assertEqual(got[str(YEAR - 2)]["note"],
                         "split at the role move (07/01)")
        self.assertEqual(
            {p["name"]: p["amount"] for p in got[str(YEAR - 1)]["parts"]},
            {"Alex": 0.0, "Sam": 15_000.0, "Robin": 15_000.0,
             "Shared": 0.0})
        self.assertEqual(
            got, self.ok(self.c.get("/api/reports/cashflow"))[
                "reported_wages_by_person"])

    def test_the_wage_lines_cost_the_same_for_nine_plain_years_as_for_two(
            self):
        self.role("primary", self.alex)
        for y in (3, 4):
            self.wages(primary=41_000.0 + y, year=YEAR - y)
        two, few = self._counted()
        for y in range(5, 12):
            self.wages(primary=41_000.0 + y, year=YEAR - y)
        nine, many = self._counted()
        self.assertEqual((len(two), len(nine)), (2, 9))
        self.assertEqual(len(many), len(few), many)

    def test_years_that_need_their_answered_pay_share_one_read_of_the_rules(
            self):
        self._many_years()
        _got, statements = self._counted()
        # the rules, the accounts' people and the paycheck verdicts are
        # read once for both years, not once for each
        self.assertEqual(
            sum(1 for s in statements
                if "FROM person_rules" in s and "enabled" in s), 1,
            statements)
        self.assertEqual(
            sum(1 for s in statements if "FROM member_roles" in s), 1,
            statements)
        self.assertEqual(
            sum(1 for s in statements if "FROM household_members" in s
                and "ORDER BY sort" in s), 1, statements)

    def test_the_year_in_progress_has_no_wages_by_person_line_on_income(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.role("primary", self.alex)
        self.answer("primary")
        self.wages(primary=10_000.0, year=YEAR - 1)
        cash = self.ok(self.c.get("/api/reports/cashflow"))
        self.assertEqual(list(cash["reported_wages_by_person"]),
                         [str(YEAR - 1)])
        est = people.wages_by_person(self.conn, YEAR,
                                     people._today(self.conn),
                                     in_progress=True)
        self.assertEqual({p["name"]: p["amount"] for p in est["parts"]}[
            "Alex"], est["total"])
        self.assertGreater(est["total"], 0)


if __name__ == "__main__":
    unittest.main()
