"""A household's answer on a paycheck series covers the deposits it was
given for, by their own description, and never more (specs/w2-wages.md,
"Before the W-2: an answer covers the deposits it was given for").

A payer and account with more than three one-off descriptions are one
series under a key of their own, and that fold takes in every
description of the payer and account — the answered pay's own variants,
but also another person's pay through the same processor into the same
account. A deposit counts only when an answer covers its own key, so
the fold never counts pay nobody answered: an earlier answer keeps its
checks counting, and a check that joined since waits to be confirmed.
"""
import datetime as dt
import os
import random
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget, paychecks

from .test_this_years_paychecks_close_the_wage_base import (
    PAYER, TODAY, UNCAPPED, _Household, _fortnights, _se)
from .util import _ensure_db, add_txn, seed_accounts

STABLE = "INVENTED PAYROLL DIR DEP"
# letters only: each one is a description the normalising cannot fold
REFS = ("QXZKAB", "PLMOKN", "TRWQZX", "HGFDSA", "MNBVCX")
DAYS = list(_fortnights(dt.date(2026, 1, 2)))     # 14 checks by July 15
STABLE_DAYS, VARIANT_DAYS = DAYS[:9], DAYS[9:]

FOUNDRY_LINE = "INVENTED PAYROLL FOUNDRY"
SECOND_AMOUNTS = (11_200.0, 12_700.0, 11_900.0, 12_400.0, 11_600.0,
                  12_900.0, 11_300.0, 12_600.0, 11_800.0, 12_200.0,
                  11_500.0, 12_800.0, 11_700.0, 12_300.0)


def _variant(name, i):
    return f"{name} {REFS[i]}"


def _store_key(name, payee=PAYER):
    """Where a deposit's answers are stored: the feed names the payer as
    the fixture's merchant."""
    return paychecks.deposit_key(payee, paychecks.series_words(name))


def _own(name, payee=PAYER, account="chk"):
    """The member key a row lists for a description's deposits."""
    return paychecks._handle(_store_key(name, payee), account,
                             f"f:{paychecks.payer_key(payee)}", payee)


def _said(conn):
    """Each stream of the year with the answer that covers it."""
    return paychecks.resolved(
        paychecks.ss_stored(budget.load_config(conn)),
        paychecks.series_members(conn, 2026, TODAY))


class _Fold(_Household):
    def _stable(self, name=STABLE, merchant=PAYER, amount=12_000.0,
                account="chk", shift=0):
        for d in STABLE_DAYS:
            self._at(d + dt.timedelta(days=shift), amount, name, merchant,
                     account)

    def _variants(self, upto, start=0, name=STABLE, merchant=PAYER,
                  amount=12_000.0):
        for i in range(start, upto):
            self._at(VARIANT_DAYS[i], amount, _variant(name, i), merchant,
                     "chk")

    def _at(self, day, amount, name, merchant, account):
        self._n += 1
        add_txn(self.conn, day, -amount, name, account=account,
                primary="INCOME", detailed="INCOME_WAGES",
                merchant=merchant, txn_id=f"pay{self._n}")

    def _second_stream(self, name=FOUNDRY_LINE):
        # another employer through the same processor into the same
        # account, a week after each check of the first, its checks never
        # the same size twice in a row
        for d, amount in zip(DAYS, SECOND_AMOUNTS):
            self._at(d + dt.timedelta(days=7), amount, name, PAYER, "chk")

    def _fold_key(self):
        (s,) = self._series()
        return s["key"]

    def _key(self, description):
        (s,) = [s for s in self._series() if s["description"] == description]
        return s["key"]

    def _answer_row(self, key, answer, shown=None):
        # what the paycheck-series door writes for one post
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            paychecks.place_answer(
                got, paychecks.series_members(self.conn, 2026, TODAY),
                key, answer, shown=shown)
            cfg[paychecks.SS_KEY] = got

    def _got(self, who):
        return paychecks.received(self.conn, who, 2026, TODAY)


class AnAnswerCoversTheDepositsItWasGivenForTests(_Fold):
    def test_an_answer_keeps_counting_when_a_new_variant_joins(self):
        """The fold does not drop the earlier answer: its checks keep
        counting, and the variants' checks wait to be confirmed."""
        self._stable()
        self._variants(3)
        self._answer(self._key(STABLE), "spouse")
        self._variants(5, start=3)
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 5))
        self.assertEqual(self._got("spouse")["total"], 108_000.0)
        est = self._est()
        self.assertEqual(est["ss_wages_source"], "paychecks")
        self.assertIn("$108,000 of 2026 pay", est["ss_wages_note"])
        self.assertTrue(est["ss_wages_note"].endswith(
            "5 paychecks this year have not been said to be job pay with "
            "Social Security withheld, so they are not counted and the "
            "estimate may be high. Answer beside this estimate."),
            est["ss_wages_note"])
        # answering the row again covers the members it has now
        self._answer_row(s["key"], "spouse")
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 0))
        # all 14 checks of 12,000: 168,000 leaves 16,500 of 184,500
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_one_offs_on_the_answered_streams_free_slots_never_count(self):
        """The primary earner's every-second-week pay was answered; the
        spouse's few checks through the same processor into the same
        account, each with its own reference, land on the slots a leave
        left free. The cadence keeps them as regular checks, but no
        answer covers them, so only the answered pay counts."""
        mills = "GUSTO PAY INVENTED MILLS"
        leave = (dt.date(2026, 3, 1), dt.date(2026, 4, 26))
        slots, truth = [], 0.0
        for d in _fortnights(dt.date(2025, 7, 18)):
            if leave[0] <= d < leave[1]:
                slots.append(d)
                continue
            self._at(d, 12_000.0, mills, "Gusto", "chk")
            truth += 12_000.0 if d.year == 2026 else 0.0
        for ref, slot in zip(REFS, slots[:4]):
            self._at(slot + dt.timedelta(days=1), 11_000.0,
                     f"GUSTO PAY INVENTED FOUNDRY {ref}", "Gusto", "chk")
        self._answer(_own(mills, "Gusto"), "primary")
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 4)
        self.assertEqual(self._got("primary")["total"], truth)
        self.assertEqual(self._got("spouse")["total"], 0.0)

    def test_answers_that_disagree_ask_again_and_count_nothing(self):
        """One description was said to be the spouse's, another the
        primary earner's: the fold cannot know which is right, so it is
        asked again and nothing counts."""
        self._stable()
        self._variants(3)
        self._answer(self._key(STABLE), "spouse")
        self._answer(self._key(_variant(STABLE, 0)), "primary")
        self._variants(5, start=3)
        (s,) = self._series()
        self.assertIsNone(s["answer"])
        est = self._est()
        self.assertEqual(est["se_tax"], UNCAPPED)
        self.assertIsNone(est["ss_wages_source"])
        self.assertTrue(est["ss_wages_note"].endswith(
            "1 paycheck this year has not been said to be job pay with "
            "Social Security withheld, so it is not counted and the estimate "
            "may be high. Answer beside this estimate."),
            est["ss_wages_note"])

    def test_the_folds_own_answer_covers_its_members_over_theirs(self):
        self._stable()
        self._variants(3)
        self._answer(self._key(STABLE), "spouse")
        self._answer(self._key(_variant(STABLE, 0)), "primary")
        self._variants(5, start=3)
        self._answer_row(self._fold_key(), "spouse")
        self.assertEqual(self._series()[0]["answer"], "spouse")
        self.assertEqual(self._est()["se_tax"], _se(16_500.0))

    def test_a_check_that_joins_an_answered_fold_waits_to_be_confirmed(self):
        self._stable()
        self._variants(4)
        self._answer_row(self._fold_key(), "spouse")
        self.assertEqual(self._got("spouse")["total"], 13 * 12_000.0)
        self._variants(5, start=4)
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 1))
        self.assertEqual(self._got("spouse")["total"], 13 * 12_000.0)
        self._answer_row(s["key"], "spouse")
        self.assertEqual(self._got("spouse")["total"], 14 * 12_000.0)

    def test_a_member_that_joined_after_the_tab_loaded_is_not_covered(self):
        """The tab showed the fold's members as it loaded; a check under a
        new description joined before the answer was posted. The answer
        covers what the tab showed, and the new check waits."""
        self._stable()
        self._variants(4)
        (s,) = self._series()
        shown = s["members"]
        self.assertEqual(len(shown), 5)
        self._variants(5, start=4)
        self._answer_row(s["key"], "spouse", shown=frozenset(shown))
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 1))
        self.assertEqual(self._got("spouse")["total"], 13 * 12_000.0)
        # the row as loaded now holds the new check too
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        self.assertEqual(self._got("spouse")["total"], 14 * 12_000.0)

    def test_a_row_with_waiting_checks_says_so_beside_its_answer(self):
        """The covered checks still count, so the row keeps their answer
        and says, in the server's words, what waits."""
        self._stable()
        self._variants(4)
        self._answer_row(self._fold_key(), "spouse")
        (s,) = self._series()
        self.assertEqual((s["uncovered_note"], s["uncovered_action"]),
                         (None, None))
        self._variants(5, start=4)
        (s,) = self._series()
        self.assertEqual(s["answer"], "spouse")
        self.assertEqual(
            (s["uncovered_note"], s["uncovered_action"]),
            ("1 more check under this pay is not counted yet",
             "Count it too"))
        self._at(dt.date(2026, 7, 14), 12_000.0, _variant(STABLE, 0) + "X",
                 PAYER, "chk")
        (s,) = self._series()
        self.assertEqual(
            (s["uncovered_note"], s["uncovered_action"]),
            ("2 more checks under this pay are not counted yet",
             "Count them too"))
        # the button posts the same answer for the members the row shows
        self._answer_row(s["key"], s["answer"], shown=frozenset(s["members"]))
        (s,) = self._series()
        self.assertEqual((s["uncovered"], s["uncovered_note"]), (0, None))

    def test_an_unanswered_row_has_no_waiting_words(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered_note"],
                          s["uncovered_action"]), (None, None, None))

    def test_an_answer_for_members_that_all_left_is_refused(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        with self.assertRaises(paychecks.SeriesChanged):
            self._answer_row(s["key"], "spouse",
                             shown=frozenset({"s" + "q" * 40}))
        self.assertIsNone(self._series()[0]["answer"])

    def test_a_grouped_row_lists_every_description_it_holds(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        self.assertEqual(s["descriptions"], [
            {"text": STABLE, "count": 9},
            *({"text": _variant(STABLE, i), "count": 1}
              for i in sorted(range(5), key=lambda i: _variant(STABLE, i)))])
        self.assertIsNone(s["descriptions_more"])

    def test_a_long_grouped_row_is_cut_and_says_how_much_more(self):
        self._stable()
        for i in range(14):
            ref = "".join("QWERTYUIOPASDFGHJKLZ"[(i + j) % 20]
                          for j in range(6))
            self._at(dt.date(2025, 8, 1) + dt.timedelta(days=9 * i),
                     12_000.0, f"{STABLE} {ref}", PAYER, "chk")
        (s,) = self._series()
        self.assertEqual(len(s["descriptions"]),
                         paychecks.DESCRIPTIONS_SHOWN)
        self.assertEqual(s["descriptions"][0], {"text": STABLE, "count": 9})
        self.assertEqual(s["descriptions_more"],
                         "and 3 more descriptions, 3 checks")
        self.assertEqual(len(s["descriptions_rest"]), 3)
        self.assertIsNone(s["descriptions_hidden"])

    def _fifteen(self):
        # the steady pay and 14 one-offs, each under its own reference,
        # all this year: 15 descriptions, 3 past the first view
        self._stable()
        for i in range(14):
            ref = "".join("QWERTYUIOPASDFGHJKLZ"[(i + j) % 20]
                          for j in range(6))
            # Tuesdays, never a steady payday
            self._at(dt.date(2026, 1, 6) + dt.timedelta(days=7 * i),
                     12_000.0, f"{STABLE} {ref}", PAYER, "chk")
        (s,) = self._series()
        return s

    def test_an_answer_covers_only_the_descriptions_listed_on_screen(self):
        """The first view lists 12 descriptions and counts the rest: an
        answer given from it covers only the listed ones' checks, and the
        3 the person was never shown wait."""
        s = self._fifteen()
        listed = {d["text"] for d in s["descriptions"]}
        self.assertEqual(len(listed), 12)
        self.assertEqual(len(s["descriptions_rest"]), 3)
        self.assertEqual(len(s["members"]), 12)
        self.assertEqual(len(s["members_all"]), 15)
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 3))
        self.assertEqual(s["uncovered_note"],
                         "3 more checks under this pay are not counted yet")
        # "show all" lists them; an answer given from that view covers them
        self._answer_row(s["key"], "spouse",
                         shown=frozenset(s["members_all"]))
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 0)

    def test_the_waiting_checks_are_listed_and_the_action_covers_them(self):
        """Answered from the first view, the row names the 3 checks that
        wait — their descriptions and member keys — and the action that
        posts those beside the first view's members covers them."""
        s = self._fifteen()
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 3)
        self.assertEqual(len(s["uncovered_members"]), 3)
        self.assertFalse(set(s["uncovered_members"]) & set(s["members"]))
        self.assertEqual(sorted(d["text"] for d in
                                s["uncovered_descriptions"]),
                         sorted(d["text"] for d in s["descriptions_rest"]))
        self.assertEqual(sum(d["count"] for d in
                             s["uncovered_descriptions"]), 3)
        # the first view posted again covers nothing new
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        (again,) = self._series()
        self.assertEqual(again["uncovered"], 3)
        self._answer_row(s["key"], "spouse", shown=frozenset(
            s["members"] + s["uncovered_members"]))
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 0))
        self.assertEqual((s["uncovered_members"],
                          s["uncovered_descriptions"]), ([], []))

    def test_the_same_answer_from_a_shorter_view_never_lowers_coverage(self):
        """All 15 lines were answered from "show all"; a check joins, and
        after a reload the action posts from the first view: the 15 stay
        covered, and the new check is covered once listed."""
        s = self._fifteen()
        self._answer_row(s["key"], "spouse",
                         shown=frozenset(s["members_all"]))
        self._at(dt.date(2026, 7, 9), 12_000.0, f"{STABLE} ZZYYXQ", PAYER,
                 "chk")
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 1)
        before = self._got("spouse")["total"]
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        (after,) = self._series()
        self.assertEqual(after["uncovered"], 1)
        self.assertEqual(self._got("spouse")["total"], before)
        self._answer_row(s["key"], "spouse", shown=frozenset(
            s["members"] + s["uncovered_members"]))
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 0)

    def test_a_different_answer_replaces_what_the_fold_covers(self):
        """A different answer is a new answer: it covers only the members
        its view showed, never the old answer's."""
        s = self._fifteen()
        self._answer_row(s["key"], "spouse",
                         shown=frozenset(s["members_all"]))
        self._answer_row(s["key"], "primary", shown=frozenset(s["members"]))
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("primary", 3))
        self.assertEqual(_said(self.conn),
                         {m: "primary" for m in s["members"]})

    def test_a_members_checks_that_print_differently_are_one_line(self):
        """Checks of one member differ only in what the normalising leaves
        out (a trace number): they are one line, in the form most of them
        print, with all their checks counted, so answering that line
        covers them all."""
        for n, d in enumerate(STABLE_DAYS):
            self._at(d, 12_000.0, f"{STABLE} {1000 + (n > 5)}", PAYER, "chk")
        self._variants(5)
        (s,) = self._series()
        self.assertEqual(s["descriptions"][0],
                         {"text": f"{STABLE} 1000", "count": 9})
        self.assertEqual(len(s["descriptions"]), 6)
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        (s,) = self._series()
        self.assertEqual(s["uncovered"], 0)

    def test_a_row_that_did_not_fold_lists_no_descriptions(self):
        self._stable()
        (s,) = self._series()
        self.assertEqual((s["descriptions"], s["members"],
                          s["descriptions_more"], s["descriptions_rest"],
                          s["members_all"]), ([], [], None, [], []))

    def test_covered_members_that_disagree_count_nothing(self):
        """The fold was answered as the spouse's; a stale answer since
        says one of its descriptions is the primary earner's — not
        covered by the fold's answer, it makes the row disagree."""
        self._stable()
        self._variants(4)
        fold = self._fold_key()
        self._answer_row(fold, "spouse", shown=frozenset({_own(STABLE)}))
        self._answer(_own(_variant(STABLE, 0)), "primary")
        (s,) = self._series()
        self.assertIsNone(s["answer"])
        for who in ("primary", "spouse"):
            self.assertEqual(self._got(who)["total"], 0.0, who)

    def test_a_second_steady_stream_in_the_fold_counts_for_nobody(self):
        """The first employer's pay was answered as the primary earner's;
        a second employer's steady pay through the same processor and
        account never was. Folded together, only the answered pay
        counts, and the other is asked about."""
        self._stable()
        self._second_stream()
        self._answer(self._key(STABLE), "primary")
        self._variants(5)
        (s,) = self._series()
        # the second stream's 14 checks to date and the 5 one-offs
        self.assertEqual(s["uncovered"], 14 + 5)
        self.assertEqual(self._got("primary")["total"], 9 * 12_000.0)
        self.assertEqual(self._got("spouse")["total"], 0.0)

    def test_a_series_from_the_same_processor_elsewhere_is_not_answered(self):
        """One payroll processor pays two employers, one into checking
        (its description starts to vary and folds) and one into savings:
        the answer given for the first never reaches the second."""
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('sav','it1','Test Savings',"
            "'depository','savings',0)")
        mills, foundry = "GUSTO PAY INVENTED MILLS", "GUSTO PAY INVENTED FOUNDRY"
        self._stable(name=mills, merchant="Gusto")
        self._stable(name=foundry, merchant="Gusto", amount=9_000.0,
                     account="sav", shift=1)
        self._variants(3, name=mills, merchant="Gusto")
        self._answer(self._key(mills), "spouse")
        self._variants(5, start=3, name=mills, merchant="Gusto")
        rows = self._series()
        self.assertEqual(len(rows), 2, rows)
        by_account = {s["account"]: s for s in rows}
        self.assertEqual(by_account["Test Checking"]["answer"], "spouse")
        self.assertIsNone(by_account["Test Savings"]["answer"])
        self.assertEqual(self._got("spouse")["total"], 9 * 12_000.0)

    def test_a_series_that_never_folds_reads_only_its_own_answer(self):
        self._stable()
        self._variants(3)
        self._answer(self._key(_variant(STABLE, 0)), "spouse")
        self.assertIsNone(
            next(s for s in self._series()
                 if s["description"] == STABLE)["answer"])

    def test_a_plain_answer_on_a_fold_covers_no_deposit(self):
        self._stable()
        self._variants(5)
        self._answer(self._fold_key(), "spouse")
        self.assertIsNone(self._series()[0]["answer"])
        self.assertEqual(self._got("spouse")["total"], 0.0)

    def test_a_fold_answer_written_with_its_steady_streams_covers_them(self):
        """The shape an earlier build wrote ("steady", on the first
        keying's fold key) reads as covering exactly the keys it lists."""
        self._stable()
        self._variants(5)
        old = paychecks.series_key
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = {old(PAYER, "chk", "*"): {
                "answer": "spouse", "steady": [old(
                    PAYER, "chk", paychecks.series_words(STABLE))]}}
        self.assertEqual(self._got("spouse")["total"], 9 * 12_000.0)

    def test_counted_pay_never_exceeds_the_pay_answers_cover(self):
        """Randomised households (fixed seed): an answered steady stream,
        another person's one-offs through the same processor and account
        on random days, a leave, the fold sometimes answered on its row
        before more one-offs join. Whatever the shape, what counts for a
        person is never more than the year's deposits whose own key an
        answer for that person covers."""
        rnd = random.Random(1125)
        mills = "GUSTO PAY INVENTED MILLS"
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        for trial in range(24):
            self.conn.execute("DELETE FROM transactions")
            with budget.config_txn(self.conn) as cfg:
                cfg.pop(paychecks.SS_KEY, None)
            deposits = []                 # (day, amount, description)
            first = dt.date(2025, 7, 18) + dt.timedelta(
                days=rnd.randint(0, 200))
            gap_from = dt.date(2026, 1, 1) + dt.timedelta(
                days=rnd.randint(0, 150))
            gap = dt.timedelta(days=rnd.choice([0, 0, 28, 42, 56]))
            d = first
            while d <= TODAY:
                if not gap_from <= d < gap_from + gap:
                    deposits.append((d, 12_000.0 + rnd.randint(-50, 50),
                                     mills))
                d += dt.timedelta(days=14)
            taken = {x for x, _a, _n in deposits}
            extra = []
            for i in range(rnd.randint(4, 10)):
                day = dt.date(2025, 7, 15) + dt.timedelta(
                    days=rnd.randint(0, 365))
                if day in taken:
                    continue
                taken.add(day)
                ref = "".join(rnd.choice(letters) for _ in range(6))
                extra.append((day, 12_000.0 * rnd.choice(
                    (0.7, 0.9, 1.0, 1.1, 1.3)),
                    f"GUSTO PAY INVENTED FOUNDRY {ref}"))
            for day, amount, name in deposits:
                self._at(day, amount, name, "Gusto", "chk")
            self._answer(_own(mills, "Gusto"), "primary")
            late = extra[len(extra) // 2:] if rnd.random() < 0.5 else []
            for day, amount, name in extra:
                if (day, amount, name) not in late:
                    self._at(day, amount, name, "Gusto", "chk")
            if late:
                folded = self._series()
                if len(folded) == 1:
                    self._answer_row(folded[0]["key"], "primary")
                for day, amount, name in late:
                    self._at(day, amount, name, "Gusto", "chk")
            stored = paychecks.ss_stored(budget.load_config(self.conn))
            covered = {k for k, v in stored.items()
                       if any(r["answer"] == "primary" for r in v)}
            bound = sum(
                a for day, a, name in deposits + extra
                if dt.date(2026, 1, 1) <= day <= TODAY
                and _store_key(name, "Gusto") in covered)
            got = self._got("primary")["total"]
            self.assertLessEqual(got, round(bound, 2) + 0.005,
                                 (trial, got, bound))

    def test_a_restore_keeps_a_fold_answer_and_the_keys_it_covers(self):
        from oikonome.sync import restore
        a, f, g, j = ("s" + x * 40 for x in "afbe")
        cfg = {paychecks.SS_KEY: {
            a: "spouse",
            f: {"answer": "primary", "covers": [a]},
            j: {"answer": "no", "steady": [a]},
            g: {"answer": "primary", "covers": ["Bad Key"]},
            "s" + "h" * 40: {"answer": "cousin", "covers": []},
            "s" + "i" * 40: {"answer": "no", "covers": [a] * 101}}}
        restore.clean_config_shapes(cfg)
        self.assertEqual(cfg[paychecks.SS_KEY], {
            a: "spouse", f: {"answer": "primary", "covers": [a]},
            j: {"answer": "no", "steady": [a]}})
        self.assertEqual(paychecks.ss_answers(cfg),
                         {a: "spouse", f: "primary", j: "no"})
        self.assertEqual(paychecks.ss_covers(cfg),
                         {f: frozenset({a}), j: frozenset({a})})

    def test_a_restore_keeps_at_most_the_bound_current_answers_first(self):
        """An archive holding more answers than the door would ever keep
        lands the bound's worth, the current shape first, so the
        household can still answer new rows afterwards."""
        from oikonome.sync import restore
        cap = paychecks.ANSWERS_MAX
        rec = [{"answer": "spouse", "acct": "chk", "who": "f:invented"}]
        mine = "t" + "c" * 40
        v = {"s" + format(i, "040x"): "no" for i in range(cap + 50)}
        v[mine] = rec
        cfg = {paychecks.SS_KEY: v}
        restore.clean_config_shapes(cfg)
        kept = cfg[paychecks.SS_KEY]
        self.assertEqual(paychecks.stored_count(kept), cap)
        self.assertEqual(kept[mine], rec)

    def test_a_restore_never_drops_one_answer_under_a_key_and_keeps_another(
            self):
        """An archive key holding more answers than a key may: when they
        all agree the first ones land; when they differ, dropping some
        could leave another covering pay alone, so none land."""
        from oikonome.sync import restore
        cap = paychecks.ANSWERS_PER_KEY

        def recs(*answers):
            return [{"answer": a, "acct": f"acct{i}", "who": "f:invented"}
                    for i, a in enumerate(answers)]
        same, mixed = "t" + "a" * 40, "t" + "b" * 40
        cfg = {paychecks.SS_KEY: {
            same: recs(*["spouse"] * (cap + 3)),
            mixed: recs("no", *["primary"] * (cap + 2))}}
        restore.clean_config_shapes(cfg)
        kept = cfg[paychecks.SS_KEY]
        self.assertEqual(kept[same], recs(*["spouse"] * (cap + 3))[:cap])
        self.assertNotIn(mixed, kept)

    def test_the_one_function_says_which_answer_covers_each_member(self):
        a, b, c = ("s" + x * 40 for x in "abc")
        f = "s" + "f" * 40
        cover = paychecks.deposit_answers
        # a series that did not fold reads its own answer only
        self.assertEqual(cover({a: "no"}, {}, a, {a}), {a: "no"})
        # a member's own answer covers its own deposits, and no other's
        self.assertEqual(cover({a: "spouse"}, {}, f, {a, b}),
                         {a: "spouse"})
        # a fold's answer covers the members it was given for, over theirs
        self.assertEqual(cover({f: "no", a: "spouse"}, {f: {a, b}}, f,
                               {a, b, c}), {a: "no", b: "no"})
        # a plain answer on a fold key covers nothing
        self.assertEqual(cover({f: "no"}, {}, f, {a, b}), {})
        answer = paychecks.series_answer
        self.assertEqual(answer({a: "spouse"}, {}, f, {a, b}), "spouse")
        self.assertIsNone(answer({a: "spouse", b: "no"}, {}, f, {a, b}))
        self.assertIsNone(answer({}, {}, f, {a, b}))


class AStaleKeyLandsOnTheSeriesItNowBelongsToTests(unittest.TestCase):
    """POST /api/business/paycheck-series with a key a tab showed before
    the fold: it is written on that key alone, or refused when its pay is
    now one of several streams."""

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        try:
            from oikonome.web import security
            security._limiter._hits.clear()
        except Exception:
            pass
        cls.c = TestClient(appmod.app)
        r = cls.c.post("/api/signup", data={
            "email": f"fold-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.c.get("/api/me").json()["tenant_id"]

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.conn.execute("DELETE FROM transactions")
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(paychecks.SS_KEY, None)
        seed_accounts(self.conn)
        self._n = 0
        patch = mock.patch("oikonome.web.api_business._today",
                           return_value=TODAY)
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.conn.close()

    def _pay(self, day, name, amount=12_000.0):
        self._n += 1
        add_txn(self.conn, day, -amount, name, account="chk",
                primary="INCOME", detailed="INCOME_WAGES", merchant=PAYER,
                txn_id=f"fold{self._n}")

    def _listed(self):
        return paychecks.received(self.conn, "spouse", 2026, TODAY)["listed"]

    def _post(self, key, answer):
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": key, "answer": answer})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _stored(self):
        """Each stream with the answer that covers it."""
        return _said(self.conn)

    def _stable_then_fold(self):
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        for i in range(3):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (old,) = [s["key"] for s in self._listed()
                  if s["description"] == STABLE]
        return old

    def test_a_stale_key_of_the_folds_one_stream_covers_only_its_pay(self):
        old = self._stable_then_fold()
        self.assertEqual(self._post(old, "spouse")["key"], old)
        for i in range(3, 5):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        self.assertNotEqual(fold["key"], old)
        self.assertEqual(fold["answer"], "spouse")
        # a tab opened before the fold still shows the old key: it is
        # written on that key alone, and the reply names the fold
        got = self._post(old, "primary")
        self.assertEqual(got, {"ok": True, "key": fold["key"],
                               "answer": "primary"})
        self.assertEqual(self._stored(), {old: "primary"})
        # the fold's own row, from an older client, answers every member
        # it has now, the stale key's included
        self._post(fold["key"], "spouse")
        stored = self._stored()
        self.assertEqual(len(stored), 6)
        self.assertEqual(set(stored.values()), {"spouse"})
        got = self._post(fold["key"], "none")
        self.assertIsNone(got["answer"])
        self.assertEqual(self._stored(), {})
        self.assertIsNone(self._listed()[0]["answer"])

    def _two_streams_folded(self):
        old = self._stable_then_fold()
        for d, amount in zip(DAYS, SECOND_AMOUNTS):
            self._pay(d + dt.timedelta(days=7), FOUNDRY_LINE, amount)
        (other,) = [s["key"] for s in self._listed()
                    if s["description"] == FOUNDRY_LINE]
        self._post(old, "primary")
        for i in range(3, 5):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        return old, other, fold

    def test_a_stale_key_of_one_of_two_streams_is_refused(self):
        """The fold holds two employers' steady pay: an answer a tab gives
        for one of them is refused, and never touches the other stream's
        answer."""
        old, other, fold = self._two_streams_folded()
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": other, "answer": "spouse"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._stored(), {old: "primary"})
        got = self._post(other, "none")
        self.assertEqual(got, {"ok": True, "key": other, "answer": None})
        self.assertEqual(self._stored(), {old: "primary"})

    def test_a_tabs_answer_covers_only_the_members_it_showed(self):
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        for i in range(4):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        self._pay(VARIANT_DAYS[4], _variant(STABLE, 4))
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": fold["members"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(),
                         {m: "spouse" for m in fold["members"]})
        (now,) = self._listed()
        self.assertEqual((now["answer"], now["uncovered"]), ("spouse", 1))
        # an older client sends no list: the members the fold has now
        self._post(fold["key"], "spouse")
        self.assertEqual(len(self._stored()), 6)
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": ["t" + "a" * 40]})
        self.assertEqual(r.status_code, 409, r.text)
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": ["Bad Key"]})
        self.assertEqual(r.status_code, 400, r.text)

    def test_forgetting_a_moved_members_answer_removes_only_that_key(self):
        """A key that is now one of two streams in a fold can still be
        forgotten, and that touches no other key's answer."""
        old, other, fold = self._two_streams_folded()
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            series = paychecks.series_members(self.conn, 2026, TODAY)
            paychecks._set_answer(got, paychecks._streams(series)[other],
                                  "no", series.lineage)
            cfg[paychecks.SS_KEY] = got
        got = self._post(other, "none")
        self.assertEqual(got, {"ok": True, "key": other, "answer": None})
        self.assertEqual(self._stored(), {old: "primary"})

    def test_forgetting_a_stale_key_leaves_the_folds_answer(self):
        old = self._stable_then_fold()
        self._post(old, "primary")
        for i in range(3, 5):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        self._post(fold["key"], "spouse")
        got = self._post(old, "none")
        self.assertEqual(got["key"], fold["key"])
        stored = self._stored()
        self.assertNotIn(old, stored)
        self.assertEqual(len(stored), 5)
        self.assertEqual(set(stored.values()), {"spouse"})

    def test_the_answer_count_is_bounded_but_never_blocks_a_change(self):
        """The bound counts stored answers: a post that would add one past
        it is refused, a change or a forget never is."""
        from oikonome.web import api_business
        cap = api_business.SERIES_ANSWERS_MAX
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        (row,) = self._listed()

        def filler(n):
            return {"t" + format(i, "040d"): [
                {"answer": "no", "acct": "elsewhere", "who": "f:nobody"}]
                for i in range(n)}
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = filler(cap)
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": row["key"], "answer": "no"})
        self.assertEqual(r.status_code, 409, r.text)
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = filler(cap - 1)
        self.assertEqual(self._post(row["key"], "spouse")["answer"], "spouse")
        self.assertEqual(self._post(row["key"], "no")["answer"], "no")
        self.assertEqual(self._post(row["key"], "none")["answer"], None)
        self.assertEqual(paychecks.stored_count(paychecks.ss_stored(
            budget.load_config(self.conn))), cap - 1)

    def test_an_empty_members_list_answers_nothing_on_a_fold(self):
        """`members: []` is a view that showed nothing: refused on a fold,
        where absent means every member; ignored on a plain series."""
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        (plain,) = self._listed()
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": plain["key"], "answer": "spouse",
                              "members": []})
        self.assertEqual(r.status_code, 200, r.text)
        for i in range(5):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": []})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertNotIn(fold["key"], self._stored())

    def test_count_them_too_at_the_door_covers_what_was_listed(self):
        """The door end to end: answered from the first view of a fold,
        the action posts that view's members and the listed waiting ones,
        and covers them; the first view posted again never shrinks it."""
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        for i in range(14):
            ref = "".join("QWERTYUIOPASDFGHJKLZ"[(i + j) % 20]
                          for j in range(6))
            self._pay(dt.date(2026, 1, 6) + dt.timedelta(days=7 * i),
                      f"{STABLE} {ref}")
        (fold,) = self._listed()
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": fold["members"]})
        self.assertEqual(r.status_code, 200, r.text)
        (row,) = self._listed()
        self.assertEqual(row["uncovered"], 3)
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": row["members"]
                              + row["uncovered_members"]})
        self.assertEqual(r.status_code, 200, r.text)
        (row,) = self._listed()
        self.assertEqual(row["uncovered"], 0)
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": fold["key"], "answer": "spouse",
                              "members": row["members"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(self._stored()), 15)

    def test_a_key_in_no_current_series_is_refused_and_stores_nothing(self):
        """An answer is stored with the facts of the deposits its row
        holds; a key no row holds has none, so the list is reloaded."""
        key = "t" + "9" * 40
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": key, "answer": "no"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._post(key, "none"),
                         {"ok": True, "key": key, "answer": None})
        self.assertEqual(paychecks.ss_stored(budget.load_config(self.conn)),
                         {})


class AGroupedAnswerKeepsWhatWasConfirmed(unittest.TestCase):
    def test_a_newly_posted_member_joins_a_hundred_already_answered(self):
        """A fold of more lines than a view lists, a hundred of them
        already answered: "Count them too" posts a line that joined since
        with the first view, and the line is answered while none of the
        hundred is taken back."""
        cap = paychecks.COVERS_MAX
        members = [f"t{i:040x}" for i in range(cap + 5)]
        streams = {m: {"key": m, "acct": "chk", "who": "f:invented",
                       "deposits": [("INVENTED", "s" + "0" * 40,
                                     "s" + "1" * 40)]} for m in members}
        series = {"tfold": {"members": frozenset(members), "steady": set(),
                            "streams": streams}}

        def rec():
            return [{"answer": "spouse", "acct": "chk",
                     "who": "f:invented"}]
        stored = {m: rec() for m in members[:cap]}
        new = members[cap]
        paychecks.place_answer(stored, series, "tfold", "spouse",
                               shown=frozenset(members[:12] + [new]))
        self.assertEqual(stored, {m: rec() for m in members[:cap] + [new]})


if __name__ == "__main__":
    unittest.main()
