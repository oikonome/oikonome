"""This year's job pay with Social Security withheld stands in for the W-2
that has not come yet (specs/business-books.md, "This year's pay with
Social Security withheld").

During the year no W-2 exists, so a W-2 earner's side business was charged
Social Security on a base their job had already used. The pay already
deposited counts instead, but only from a paycheck series the household
said is a person's job pay with Social Security withheld: a pension, a
benefit or pay outside Social Security never counts on a guess, two
people's pay arriving as one series counts for nobody, and only the
series' regular, posted, usual-size checks up to today count.
"""
import datetime as dt
import json
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget, entities, paychecks, selfemploy
from oikonome.sync import restore

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

TODAY = dt.date(2026, 7, 15)
PROFIT = 60_000.0
SE_BASE = round(PROFIT * 0.9235, 2)
MEDICARE_ONLY = round(SE_BASE * 0.029, 2)
UNCAPPED = round(SE_BASE * 0.124 + MEDICARE_ONLY, 2)
PAYER = "Invented Payroll"


def _se(room):
    return round(min(SE_BASE, room) * 0.124 + MEDICARE_ONLY, 2)


def _fortnights(first, last=TODAY):
    d = first
    while d <= last:
        yield d
        d += dt.timedelta(days=14)


class _Household(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"pay-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.ent = entities.create_entity(
            self.conn, name="Side Shop LLC", structure="single_member_llc",
            owner="spouse")
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('biz','it1','Biz Checking',"
            "'depository','checking',0)")
        entities.assign_account(self.conn, "biz", self.ent["id"])
        add_txn(self.conn, dt.date(2026, 3, 1), -PROFIT, "CLIENT",
                account="biz", primary="INCOME", txn_id="rev")
        self._n = 0

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _pay(self, day, amount, name=PAYER, merchant=None,
             detailed="INCOME_WAGES", pending=0):
        self._n += 1
        add_txn(self.conn, day, -amount, name, account="chk",
                primary="INCOME", detailed=detailed, merchant=merchant,
                pending=pending, txn_id=f"pay{self._n}")

    def _regular(self, amount=12_000.0, **kw):
        # every second Friday from January 2: 14 checks by July 15
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._pay(d, amount, **kw)

    def _est(self, year=2026):
        return selfemploy.estimated_tax(self.conn, self.ent["id"], year,
                                        today=TODAY)

    def _series(self, name=None):
        rows = self._est()["paycheck_series"]
        return [s for s in rows if name is None or s["name"] == name]

    def _answer(self, key, answer):
        """Store `answer` for one row or member key as the door would for
        that stream alone; a first-keying key, as the released build
        stored it."""
        series = paychecks.series_members(self.conn, 2026, TODAY)
        streams = paychecks._streams(series)
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg) if key in streams else dict(
                cfg.get(paychecks.SS_KEY) or {})
            if key in streams:
                paychecks._set_answer(got, streams[key], answer,
                                      series.lineage)
            else:
                got[key] = answer
            cfg[paychecks.SS_KEY] = got


class WithheldPayInTheEstimateTests(_Household):
    def test_pay_said_to_have_social_security_withheld_closes_the_base(self):
        self._regular()
        (s,) = self._series()
        self.assertIsNone(s["answer"])
        self._answer(s["key"], "spouse")
        est = self._est()
        self.assertEqual(est["ss_wages_source"], "paychecks")
        # 14 checks of 12,000: 168,000 leaves 16,500 of 184,500
        self.assertEqual(est["se_tax"], _se(16_500.0))
        self.assertEqual(
            est["ss_wages_note"],
            "This business is set as the spouse's: the estimate counts "
            "$168,000 of 2026 pay you said is their job pay with Social "
            "Security withheld, received so far, as their W-2 Social "
            "Security wages, leaving $16,500 of the $184,500 Social Security "
            "wage base. Pay still to come is not counted, so the estimate "
            "may be high.")

    def test_a_pension_never_counts_without_a_yes(self):
        """A pension passes the paycheck rules (pay words, a monthly
        cadence) and carries no Social Security wages: nothing counts it
        until the household says it is job pay with Social Security
        withheld, and "no" keeps it out."""
        for m in range(1, 8):
            self._pay(dt.date(2026, m, 1), 4_000.0,
                      name="ACME RETIREMENT DIR DEP",
                      detailed=None)
        (s,) = self._series()
        self.assertEqual(self._est()["se_tax"], UNCAPPED)
        self._answer(s["key"], "no")
        est = self._est()
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertIsNone(est["ss_wages_source"])
        self.assertEqual(self._series()[0]["answer"], "no")

    def test_a_series_tagged_as_a_pension_is_offered_as_no(self):
        for m in range(1, 8):
            self._pay(dt.date(2026, m, 1), 4_000.0,
                      name="COMPANY PENSION DIR DEP",
                      detailed="INCOME_RETIREMENT_PENSION")
        self.assertEqual([s["suggested"] for s in self._series()], ["no"])

    def test_a_payroll_processor_paying_two_employers_is_two_series(self):
        """Both deposits show the processor as the merchant: one mark on
        the payer would count both people's pay. Each series is answered
        alone and counts only its own checks."""
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._pay(d, 12_000.0, name="GUSTO PAY INVENTED MILLS",
                      merchant="Gusto")
            self._pay(d + dt.timedelta(days=1), 9_000.0,
                      name="GUSTO PAY INVENTED FOUNDRY", merchant="Gusto")
        series = self._series()
        self.assertEqual(len(series), 2)
        mills = next(s for s in series if "MILLS" in s["description"])
        self._answer(mills["key"], "spouse")
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_two_people_at_one_employer_into_one_account_count_nothing(self):
        """Two spouses paid by one employer, every second week each, a
        week apart, into one account: the deposits are one series that no
        answer can split, so nothing counts and the note says why."""
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._pay(d, 5_000.0)
            if d + dt.timedelta(days=7) <= TODAY:
                self._pay(d + dt.timedelta(days=7), 3_000.0)
        (s,) = self._series()
        self.assertEqual(s["problem"], "two_people")
        self._answer(s["key"], "spouse")
        est = self._est()
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertIsNone(est["ss_wages_source"])
        self.assertIn(
            "The pay from Invented Payroll is not counted: it arrives as two "
            "sets of checks in the same pay periods, and the app cannot tell "
            "two people's pay apart from one payer. The estimate may be "
            "high.", est["ss_wages_note"])

    def test_an_off_cycle_or_outsized_deposit_is_left_out(self):
        """An expense reimbursement or bonus run through payroll is not
        Social Security wages the check size vouches for: only the
        series' regular checks count."""
        self._regular()
        self._pay(dt.date(2026, 4, 1), 30_000.0)
        self._pay(dt.date(2026, 5, 13), 2_000.0)
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def _weekly_pair(self, first, second):
        # two people, every second Friday each, a week apart
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._pay(d, first)
            if d + dt.timedelta(days=7) <= TODAY:
                self._pay(d + dt.timedelta(days=7), second)

    def test_weekly_pay_is_asked_whether_all_of_it_is_one_persons(self):
        """Two people's equal checks a week apart read exactly as one
        weekly payroll: the question asks whether ALL of it is one
        person's, and the sentence says what was answered."""
        self._weekly_pair(3_000.0, 3_000.0)
        (s,) = self._series()
        self.assertEqual(s["cadence"], "every week")
        self.assertEqual(
            s["question"], "This pay arrives every week. Is all of it one "
            "person's job pay with Social Security withheld?")
        self.assertEqual([a["label"] for a in s["answers"]], [
            "Yes — all of it is the primary earner's",
            "Yes — all of it is the spouse's",
            "No — it is two people's pay, or not wages with Social "
            "Security withheld"])
        self.assertEqual([a["value"] for a in s["answers"]],
                         ["primary", "spouse", "no"])
        self._answer(s["key"], "spouse")
        self.assertIn("including weekly pay you said is all theirs",
                      self._est()["ss_wages_note"])

    def test_a_fortnightly_series_is_asked_the_plain_question(self):
        self._regular()
        (s,) = self._series()
        self.assertEqual(s["question"],
                         "Is Social Security withheld from this pay? "
                         "Pensions, benefits and some public-sector pay are "
                         "not.")
        self.assertEqual(s["answers"][0]["label"],
                         "Yes — the primary earner's job pay")

    def test_weekly_checks_alternating_by_a_stable_amount_count_nothing(self):
        """Two people a week apart whose checks differ by less than the
        size-cluster gap: two tight alternating sizes are two people."""
        self._weekly_pair(3_000.0, 3_300.0)
        (s,) = self._series()
        self.assertEqual(s["problem"], "two_people")
        self._answer(s["key"], "spouse")
        self.assertEqual(self._est()["se_tax"], UNCAPPED)

    def test_a_changing_reference_or_month_keeps_one_series(self):
        refs = iter(("A1B2C3D4", "QXZK7781", "ZQTW0991", "M3N4P5Q6",
                     "WXYZABCD", "K9L8M7N6", "R2K2C3PX", "BQ8BW8BX",
                     "TRAQ1234", "PLMOKNIJ", "H7G6F5E4", "V1V2V3V4",
                     "UUUU0000", "QWER5678"))
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._pay(d, 12_000.0, merchant=PAYER,
                      name=f"INVENTED PAYROLL PPD TRACE {next(refs)} "
                           f"{d.strftime('%B').upper()} {d.day}")
        series = self._series()
        self.assertEqual(len(series), 1, series)
        # answered on its row, as the door writes it: the answer covers
        # every description the series holds
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            paychecks.place_answer(
                got, paychecks.series_members(self.conn, 2026, TODAY),
                series[0]["key"], "spouse")
            cfg[paychecks.SS_KEY] = got
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_each_row_prints_the_banks_description_cleaned(self):
        self._regular(name="INVENTED PAYROLL 4111111111111111")
        (s,) = self._series()
        self.assertNotIn("4111111111111111", s["description"])
        self.assertIn("1111", s["description"])
        self.assertEqual(s["account"], "Test Checking")

    def test_a_pending_deposit_is_not_counted(self):
        self._regular()
        self._pay(dt.date(2026, 7, 14), 12_000.0, pending=1)
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_pay_still_to_come_and_last_years_pay_never_count(self):
        self._regular()
        self._pay(dt.date(2026, 7, 24), 12_000.0)      # after today
        self._pay(dt.date(2025, 12, 19), 12_000.0)     # last year
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_an_unanswered_series_counts_for_nobody_and_is_asked(self):
        self._regular()
        est = self._est()
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertIsNone(est["ss_wages_source"])
        self.assertTrue(est["ss_wages_note"].endswith(
            "1 paycheck this year has not been said to be job pay with "
            "Social Security withheld, so it is not counted and the estimate "
            "may be high. Answer beside this estimate."),
            est["ss_wages_note"])

    def test_the_other_persons_pay_never_closes_this_base(self):
        self._regular()
        (s,) = self._series()
        self._answer(s["key"], "primary")
        self.assertEqual(self._est()["se_tax"], UNCAPPED)

    def test_a_reversed_paycheck_is_taken_back_out(self):
        self._regular()
        self.conn.execute(
            "INSERT INTO transactions (id,account_id,date,amount,name,"
            "merchant_name,category_primary,pending,removed,raw) VALUES "
            "('rev-pay','chk','2026-06-22',60000,%s,%s,'TRANSFER_OUT',0,0,"
            "'{}')", (PAYER, PAYER))
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        est = self._est()
        # 108,000 left leaves 76,500 open: more than the SE base
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertIn("$108,000 of 2026 pay", est["ss_wages_note"])

    def test_shopping_at_the_employer_is_not_pay_taken_back(self):
        """A person who works at a store also buys there: those purchases
        go out to the same payer from the same account, and are spending,
        not a paycheck handed back. Only a transfer or payment back to the
        payer comes off the pay received."""
        self._regular()
        self.conn.execute(
            "INSERT INTO transactions (id,account_id,date,amount,name,"
            "merchant_name,category_primary,pending,removed,raw) VALUES "
            "('shop-1','chk','2026-06-20',40000,%s,%s,'GENERAL_MERCHANDISE',"
            "0,0,'{}'), ('shop-2','chk','2026-06-21',20000,%s,%s,"
            "'GENERAL_MERCHANDISE',0,0,'{\"x\":1}')",
            (PAYER, PAYER, PAYER, PAYER))
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        est = self._est()
        self.assertEqual(est["se_tax"], _se(16_500.0))
        self.assertIn("$168,000 of 2026 pay", est["ss_wages_note"])

    def test_the_years_confirmed_w2_replaces_the_paychecks(self):
        self._regular()
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        self.conn.execute(
            "INSERT INTO income_documents (id, year, form, owner,"
            " owner_chosen, payer, primary_amount, amounts) VALUES"
            " (1, 2026, 'W-2', 'spouse', true, 'Invented Mills', 160000,"
            " %s)", (json.dumps({"1": 160_000, "3": 160_000}),))
        est = self._est()
        self.assertEqual(est["ss_wages_source"], "w2")
        self.assertEqual(est["se_tax"], _se(24_500.0))

    def test_a_finished_year_never_counts_paychecks(self):
        add_txn(self.conn, dt.date(2025, 3, 1), -PROFIT, "CLIENT",
                account="biz", primary="INCOME", txn_id="rev25")
        for d in _fortnights(dt.date(2025, 1, 3), dt.date(2025, 12, 31)):
            self._pay(d, 12_000.0)
        self._regular()
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        est = self._est(2025)
        self.assertIsNone(est["ss_wages_source"])
        self.assertEqual(est["se_tax"], UNCAPPED)

    def test_a_business_not_set_counts_no_paychecks(self):
        self._regular()
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        entities.update_entity(self.conn, self.ent["id"], owner="unknown")
        est = self._est()
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertEqual(est["paycheck_series"], [])

    def test_a_restore_keeps_only_answers_in_shape(self):
        cfg = {paychecks.SS_KEY: {"s" + "a" * 40: "spouse",
                                  "s" + "b" * 40: "no",
                                  "Bad Key": "spouse",
                                  "s" + "c" * 40: "cousin",
                                  "s" + "d" * 40: True}}
        restore.clean_config_shapes(cfg)
        self.assertEqual(cfg[paychecks.SS_KEY],
                         {"s" + "a" * 40: "spouse", "s" + "b" * 40: "no"})
        cfg = {paychecks.SS_KEY: ["spouse"]}
        restore.clean_config_shapes(cfg)
        self.assertNotIn(paychecks.SS_KEY, cfg)


class WithheldPayDoorTests(unittest.TestCase):
    """POST /api/business/paycheck-series stores one series' answer, or
    forgets it ("none")."""

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.c = TestClient(appmod.app)
        cls.c.post("/api/signup", data={
            "email": f"withheld-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})

    def _post(self, **body):
        return self.c.post("/api/business/paycheck-series", json=body)

    def test_an_answer_is_stored_changed_and_forgotten(self):
        from unittest import mock
        conn = tenancy.tenant_connect(
            self.c.get("/api/me").json()["tenant_id"])
        self.addCleanup(conn.close)
        seed_accounts(conn)
        for i, d in enumerate(_fortnights(dt.date(2026, 1, 2))):
            add_txn(conn, d, -3_000.0, PAYER, account="chk",
                    primary="INCOME", detailed="INCOME_WAGES",
                    txn_id=f"door{i}")
        patch = mock.patch("oikonome.web.api_business._today",
                           return_value=TODAY)
        patch.start()
        self.addCleanup(patch.stop)
        (row,) = paychecks.received(conn, "spouse", 2026, TODAY)["listed"]
        key = row["key"]
        # a key no row holds is a list that changed: refused, a forget of
        # it changes nothing
        gone = "t" + "e" * 40
        self.assertEqual(self._post(key=gone, answer="spouse").status_code,
                         409)
        self.assertEqual(self._post(key=gone, answer="none").json(),
                         {"ok": True, "key": gone, "answer": None})
        for answer in ("spouse", "no", "primary"):
            r = self._post(key=key, answer=answer)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json(), {"ok": True, "key": key,
                                        "answer": answer})
        r = self._post(key=key, answer="none")
        self.assertIsNone(r.json()["answer"])

    def test_a_body_out_of_shape_is_refused(self):
        self.assertEqual(self._post(key="t" + "e" * 40,
                                    answer="cousin").status_code, 400)
        self.assertEqual(self._post(key="Bad Key",
                                    answer="spouse").status_code, 400)
        # a key a build never writes: a keying letter and forty hex digits
        for bad in ("t", "t" + "q" * 40, "t" + "e" * 39, "u" + "e" * 40):
            self.assertEqual(self._post(key=bad,
                                        answer="spouse").status_code, 400)
        self.assertEqual(self._post(key="t" + "e" * 40).status_code, 400)


if __name__ == "__main__":
    unittest.main()
