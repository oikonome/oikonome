"""A paycheck answer counts only the pay it was given for
(specs/w2-wages.md, "Before the W-2: an answer records what it was given
for").

An answer records the account and the payer of the deposits it was given
for, and covers a deposit only when the household's own records prove
the deposit is of that stream. The ways it could take in someone else's
pay are checked here: two accounts that look alike, a second employer
through the same processor, a feed name shared by two display payers, a
stream that stops while another under the same names goes on, an account
removed while another holds its last four, and an answer stored under the
first keying. Counting pay nobody was shown reads the estimate LOW; being
asked again is the safe side.
"""
import datetime as dt
import unittest

from oikonome.engine import budget, paychecks

from .test_this_years_paychecks_close_the_wage_base import (
    TODAY, _Household, _fortnights)
from .util import add_txn


def _stream(key="tk", acct="chk", who="f:invented", *deposits):
    """One stream as `_year_series` hands it to the resolver: each deposit
    as (bank line, first-keying key, first-keying series)."""
    return {"key": key, "acct": acct, "who": who,
            "deposits": [tuple(d) for d in deposits]}


def _rec(answer, acct="chk", who="f:invented"):
    return {"answer": answer, "acct": acct, "who": who}


D1 = ("LINE", "s1", "s1")
D2 = ("LINE", "s2", "s2")


class TheResolverCoversOnlyProvenStreamsTests(unittest.TestCase):
    """`resolve_ss(stored, streams, lineage)`."""

    def test_an_answer_covers_its_own_stream(self):
        got = paychecks.resolve_ss({"tk": [_rec("primary")]},
                                   {"h": _stream("tk", "chk", "f:invented",
                                                 D1)})
        self.assertEqual(got, {"h": "primary"})

    def test_an_answer_never_covers_another_account(self):
        got = paychecks.resolve_ss({"tk": [_rec("primary", acct="chk")]},
                                   {"h": _stream("tk", "joint",
                                                 "f:invented", D1)})
        self.assertEqual(got, {})

    def test_an_answer_never_covers_another_payer(self):
        got = paychecks.resolve_ss(
            {"tk": [_rec("primary", who="f:harborclinic")]},
            {"h": _stream("tk", "chk", "f:northwindstaffing", D1)})
        self.assertEqual(got, {})

    def test_answers_for_two_streams_under_one_key_coexist(self):
        stored = {"tk": [_rec("primary", who="f:harborclinic"),
                         _rec("no", who="f:northwindstaffing")]}
        got = paychecks.resolve_ss(stored, {
            "a": _stream("tk", "chk", "f:harborclinic", D1),
            "b": _stream("tk", "chk", "f:northwindstaffing", D1)})
        self.assertEqual(got, {"a": "primary", "b": "no"})

    def test_a_recorded_move_carries_the_answer_to_the_new_account(self):
        lineage = paychecks.Lineage(moves=[("chk", "chk-new")],
                                    live=["chk-new"])
        got = paychecks.resolve_ss({"tk": [_rec("spouse")]},
                                   {"h": _stream("tk", "chk-new",
                                                 "f:invented", D1)}, lineage)
        self.assertEqual(got, {"h": "spouse"})

    def test_a_forked_move_carries_nothing(self):
        lineage = paychecks.Lineage(
            moves=[("chk", "chk-a"), ("chk", "chk-b")],
            live=["chk-a", "chk-b"])
        got = paychecks.resolve_ss({"tk": [_rec("spouse")]},
                                   {"h": _stream("tk", "chk-a",
                                                 "f:invented", D1)}, lineage)
        self.assertEqual(got, {})

    def test_a_move_from_an_account_that_still_exists_is_not_followed(self):
        lineage = paychecks.Lineage(moves=[("chk", "chk-new")],
                                    live=["chk", "chk-new"])
        got = paychecks.resolve_ss({"tk": [_rec("spouse")]},
                                   {"h": _stream("tk", "chk-new",
                                                 "f:invented", D1)}, lineage)
        self.assertEqual(got, {})

    def test_a_journalled_rename_of_the_bank_line_carries_the_answer(self):
        lineage = paychecks.Lineage(renames=[
            ("CEDAR ROW PAYROLL", "Cedar Row", "Cedar Row Bakery")])
        got = paychecks.resolve_ss(
            {"tk": [_rec("spouse", who="d:cedarrow")]},
            {"h": _stream("tk", "chk", "d:cedarrowbakery",
                          ("CEDAR ROW PAYROLL", "s1", "s1"))}, lineage)
        self.assertEqual(got, {"h": "spouse"})

    def test_a_rename_of_another_bank_line_proves_nothing(self):
        lineage = paychecks.Lineage(renames=[
            ("CEDAR ROW PAYROLL", "Cedar Row", "Cedar Row Bakery")])
        got = paychecks.resolve_ss(
            {"tk": [_rec("spouse", who="d:cedarrow")]},
            {"h": _stream("tk", "chk", "d:cedarrowbakery",
                          ("CEDAR ROW BAKERY PAY", "s1", "s1"))},
            lineage)
        self.assertEqual(got, {})

    def test_a_name_split_two_ways_carries_to_neither(self):
        lineage = paychecks.Lineage(renames=[
            ("CEDAR ROW PAYROLL", "Cedar Row", "Cedar Row Bakery"),
            ("CEDAR ROW SUPPLY", "Cedar Row", "Cedar Row Supply")])
        got = paychecks.resolve_ss(
            {"tk": [_rec("spouse", who="d:cedarrow")]},
            {"h": _stream("tk", "chk", "d:cedarrowbakery",
                          ("CEDAR ROW PAYROLL", "s1", "s1"))}, lineage)
        self.assertEqual(got, {})

    def test_a_row_whose_feed_name_was_set_aside_is_not_covered(self):
        """The answer named the feed's payer; the row now shows as its bank
        line because the resolver judged that name wrong for it. Nothing
        stored proves the row was among those answered."""
        got = paychecks.resolve_ss(
            {"tk": [_rec("spouse", who="f:invented")]},
            {"h": _stream("tk", "chk", "d:inventedpayrolldirdep",
                          ("INVENTED PAYROLL DIR DEP", "s1", "s1"))})
        self.assertEqual(got, {})

    def test_a_key_full_of_answers_refuses_another_and_keeps_them_all(self):
        """Dropping an old answer to make room could leave a different one
        covering pay it never covered alone: the new answer is refused."""
        lineage = paychecks.Lineage(moves=[("old", "chk")], live=["chk"])
        stored = {"tk": [_rec("no", acct="old"), _rec("primary")]}
        here = _stream("tk", "chk", "f:invented", D1)
        for i in range(paychecks.ANSWERS_PER_KEY - 2):
            paychecks._set_answer(stored, _stream("tk", f"other{i}",
                                                  "f:invented", D1),
                                  "spouse", lineage)
        before = [dict(r) for r in stored["tk"]]
        with self.assertRaises(paychecks.TooManyAnswers):
            paychecks._set_answer(stored, _stream("tk", "another",
                                                  "f:invented", D1),
                                  "spouse", lineage)
        self.assertEqual(stored["tk"], before)
        self.assertEqual(paychecks.resolve_ss(stored, {"h": here}, lineage),
                         {})

    def test_two_answers_covering_one_deposit_differently_cover_nothing(self):
        lineage = paychecks.Lineage(moves=[("chk", "chk-new")],
                                    live=["chk-new"])
        stored = {"tk": [_rec("spouse", acct="chk"),
                         _rec("no", acct="chk-new")]}
        got = paychecks.resolve_ss(stored, {"h": _stream(
            "tk", "chk-new", "f:invented", D1)}, lineage)
        self.assertEqual(got, {})

    def test_an_old_answer_carries_when_every_deposit_had_it(self):
        got = paychecks.resolve_ss({"s1": "spouse"},
                                   {"h": _stream("tk", "chk", "f:x", D1, D1)})
        self.assertEqual(got, {"h": "spouse"})

    def test_an_old_answer_never_carries_onto_pay_it_did_not_cover(self):
        got = paychecks.resolve_ss({"s1": "spouse"},
                                   {"h": _stream("tk", "chk", "f:x", D1, D2)})
        self.assertEqual(got, {})

    def test_old_answers_that_differ_under_one_stream_carry_nothing(self):
        got = paychecks.resolve_ss({"s1": "spouse", "s2": "primary"},
                                   {"h": _stream("tk", "chk", "f:x", D1, D2)})
        self.assertEqual(got, {})

    def test_a_current_answer_is_never_overridden_by_a_carry(self):
        got = paychecks.resolve_ss({"s1": "spouse", "tk": [_rec("no")]},
                                   {"h": _stream("tk", "chk", "f:invented",
                                                 D1)})
        self.assertEqual(got, {"h": "no"})

    def test_an_old_fold_answer_carries_only_the_members_it_covered(self):
        stored = {"sfold": {"answer": "spouse", "covers": ["s1"]}}
        f1, f2 = ("L", "s1", "sfold"), ("L", "s2", "sfold")
        got = paychecks.resolve_ss(stored, {
            "a": _stream("tk", "chk", "f:x", f1),
            "b": _stream("tk", "chk", "f:y", f2),
            "c": _stream("tk", "chk", "f:z", f1, f2)})
        self.assertEqual(got, {"a": "spouse"})

    def test_an_old_fold_answer_beats_its_members_own_as_it_did(self):
        stored = {"sfold": {"answer": "spouse", "covers": ["s1"]},
                  "s1": "primary", "s2": "primary"}
        got = paychecks.resolve_ss(stored, {
            "a": _stream("tk", "chk", "f:x", ("L", "s1", "sfold")),
            "b": _stream("tk", "chk", "f:y", ("L", "s2", "sfold"))})
        self.assertEqual(got, {"a": "spouse", "b": "primary"})

    def test_a_plain_answer_on_an_old_fold_key_covers_no_deposit(self):
        got = paychecks.resolve_ss({"sfold": "spouse"}, {
            "a": _stream("tk", "chk", "f:x", ("L", "s1", "sfold"))})
        self.assertEqual(got, {})

    def test_the_older_steady_shape_reads_as_covering_its_keys(self):
        stored = {"sfold": {"answer": "primary", "steady": ["s1"]}}
        got = paychecks.resolve_ss(stored, {
            "a": _stream("tk", "chk", "f:x", ("L", "s1", "sfold"))})
        self.assertEqual(got, {"a": "primary"})


class _Ledger(_Household):
    def _at(self, day, amount, name, merchant, account="chk", outlet=None):
        self._n += 1
        tid = add_txn(self.conn, day, -amount, name, account=account,
                      primary="INCOME", detailed="INCOME_WAGES",
                      merchant=merchant, txn_id=f"pay{self._n}")
        if outlet:
            self.conn.execute("UPDATE transactions SET merchant_outlet = %s"
                              " WHERE id = %s", (outlet, tid))

    def _stream(self, amount, name, merchant, first=dt.date(2026, 1, 2),
                **kw):
        for d in _fortnights(first):
            self._at(d, amount, name, merchant, **kw)

    def _rows(self):
        return paychecks.received(self.conn, "spouse", 2026,
                                  TODAY)["listed"]

    def _answer_row(self, row, answer):
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            paychecks.place_answer(
                got, paychecks.series_members(self.conn, 2026, TODAY),
                row["key"], answer, shown=frozenset(row["members"]) or None)
            cfg[paychecks.SS_KEY] = got

    def _total(self, who):
        return paychecks.received(self.conn, who, 2026, TODAY)["total"]


class AnAnswerIsNeverLentTests(_Ledger):
    def test_two_accounts_with_one_bank_and_last_four_never_share_a_key(self):
        """Two live accounts at one bank print the same last four. The
        same payroll line lands in each; the answer on one never counts
        the other's."""
        self.conn.execute("UPDATE items SET aggregator = 'plaid',"
                          " institution_id = 'ins_9' WHERE id = 'it1'")
        self.conn.execute("UPDATE accounts SET mask = '4321' WHERE"
                          " id = 'chk'")
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, mask,"
            " balance_current) VALUES ('chk2', 'it1', 'Second Checking',"
            " 'depository', 'checking', '4321', 0)")
        self._stream(2_400.0, "INVENTED PAYROLL DIR DEP", "Invented Payroll")
        self._stream(1_900.0, "INVENTED PAYROLL DIR DEP", "Invented Payroll",
                     account="chk2", first=dt.date(2026, 1, 9))
        rows = self._rows()
        self.assertEqual(len({r["key"] for r in rows}), 2)
        (one,) = [r for r in rows if r["typical"] == 2_400.0]
        self._answer_row(one, "spouse")
        self.assertEqual(self._total("spouse"), 14 * 2_400.0)

    def test_the_other_employers_pay_through_one_processor_stays_unasked(
            self):
        """The primary earner's pay and the spouse's both come through
        one payroll processor into one account. Only the primary's was
        answered: the spouse's never counts for either of them."""
        self._stream(2_900.0, "GUSTO PAY BRIGHT MILLS", "Gusto")
        self._stream(1_700.0, "GUSTO PAY CEDAR ROW", "Gusto",
                     first=dt.date(2026, 1, 9))
        (bright,) = [r for r in self._rows() if r["typical"] == 2_900.0]
        self._answer_row(bright, "primary")
        self.assertEqual(self._total("primary"), 14 * 2_900.0)
        self.assertEqual(self._total("spouse"), 0.0)
        (cedar,) = [r for r in self._rows() if r["typical"] == 1_700.0]
        self.assertIsNone(cedar["answer"])

    def test_one_feed_name_under_two_display_payers_is_two_keys(self):
        """The aggregator names both streams the same and their lines read
        the same words, but one arrives through an identified outlet that
        displays as another payer. The first keying kept them apart by the
        display payer; the key keeps them apart too, so the answer on one
        never covers the other."""
        self._stream(2_600.0, "PAYROLL DEPOSIT", "Northwind Staffing")
        self._stream(1_300.0, "PAYROLL DEPOSIT", "Northwind Staffing",
                     first=dt.date(2026, 1, 9), outlet="Harbor Clinic")
        rows = self._rows()
        self.assertEqual(sorted(r["name"] for r in rows),
                         ["Harbor Clinic", "Northwind Staffing"])
        self.assertEqual(len({r["key"] for r in rows}), 2)
        (mine,) = [r for r in rows if r["name"] == "Northwind Staffing"]
        self._answer_row(mine, "spouse")
        self.assertEqual(self._total("spouse"), 14 * 2_600.0)

    def test_an_answer_stored_under_the_first_keying_still_counts(self):
        self._stream(2_200.0, "INVENTED PAYROLL DIR DEP", "Invented Payroll")
        old = paychecks.series_key(
            "Invented Payroll", "chk",
            paychecks.series_words("INVENTED PAYROLL DIR DEP"))
        self._answer(old, "spouse")
        (row,) = self._rows()
        self.assertTrue(row["key"].startswith("t"))
        self.assertEqual(row["answer"], "spouse")
        self.assertEqual(self._total("spouse"), 14 * 2_200.0)

    def test_an_old_answer_on_one_of_two_streams_never_covers_the_other(
            self):
        """An answer stored under the first keying for the primary's
        stream; the spouse's stream through the same processor into the
        same account was never answered. Neither the carry nor the fold
        lends the answer to the spouse's pay."""
        self._stream(2_900.0, "GUSTO PAY BRIGHT MILLS", "Gusto")
        self._stream(1_700.0, "GUSTO PAY CEDAR ROW", "Gusto",
                     first=dt.date(2026, 1, 9))
        old = paychecks.series_key(
            "Gusto", "chk", paychecks.series_words("GUSTO PAY BRIGHT MILLS"))
        self._answer(old, "primary")
        self.assertEqual(self._total("primary"), 14 * 2_900.0)
        (cedar,) = [r for r in self._rows() if r["typical"] == 1_700.0]
        self.assertIsNone(cedar["answer"])

    def test_forgetting_a_carried_answer_forgets_it(self):
        """A row whose answer came from the first keying is forgotten from
        the current list: the old answer does not come back under it."""
        self._stream(2_200.0, "INVENTED PAYROLL DIR DEP", "Invented Payroll")
        old = paychecks.series_key(
            "Invented Payroll", "chk",
            paychecks.series_words("INVENTED PAYROLL DIR DEP"))
        self._answer(old, "spouse")
        (row,) = self._rows()
        self._answer_row(row, None)
        (row,) = self._rows()
        self.assertIsNone(row["answer"])
        self.assertEqual(self._total("spouse"), 0.0)



class _Moving(_Ledger):
    """A ledger read on several days: streams start, stop and age out of
    the window between the answers."""

    def _run(self, amount, name, merchant, first, last, **kw):
        d = first
        while d <= last:
            self._at(d, amount, name, merchant, **kw)
            d += dt.timedelta(days=14)

    def _rows_on(self, day):
        return paychecks.received(self.conn, "spouse", day.year,
                                  day)["listed"]

    def _total_on(self, who, day):
        return paychecks.received(self.conn, who, day.year, day)["total"]

    def _answer_on(self, row, answer, day):
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            paychecks.place_answer(
                got, paychecks.series_members(self.conn, day.year, day),
                row["key"], answer, shown=frozenset(row["members"]) or None)
            cfg[paychecks.SS_KEY] = got


class AnAnswerIsNeverLentAsTimeMovesTests(_Moving):
    def test_an_answer_stays_with_its_payer_after_that_pay_ages_out(self):
        """The primary earner's pay arrives through an identified outlet
        under a processor's feed name and is answered. It stops; someone
        else's pay under the same feed name and words, answered "no", is
        all the window holds a year later. None of it counts as the
        primary earner's."""
        line, feed = "PAYROLL DEPOSIT", "Northwind Staffing"
        self._run(2_600.0, line, feed, dt.date(2025, 1, 3),
                  dt.date(2025, 6, 27), outlet="Harbor Clinic")
        (a,) = self._rows_on(dt.date(2025, 6, 30))
        self._answer_on(a, "primary", dt.date(2025, 6, 30))
        self._run(1_300.0, line, feed, dt.date(2025, 9, 5), TODAY)
        (b,) = [r for r in self._rows_on(dt.date(2026, 3, 1))
                if r["name"] == feed]
        self._answer_on(b, "no", dt.date(2026, 3, 1))
        self.assertEqual(self._total_on("primary", TODAY), 0.0)
        (now,) = self._rows_on(TODAY)
        self.assertEqual(now["answer"], "no")

    def test_an_answer_stays_with_its_account_when_another_holds_its_digits(
            self):
        """The primary earner's pay into an individual account was
        answered. A joint account at the same bank with the same last four
        takes the spouse's pay from the same processor; the individual
        account is then removed. The joint account's pay is never the
        primary earner's."""
        self.conn.execute("UPDATE items SET aggregator = 'plaid',"
                          " institution_id = 'ins_9' WHERE id = 'it1'")
        self.conn.execute("UPDATE accounts SET mask = '4321' WHERE"
                          " id = 'chk'")
        line = "INVENTED PAYROLL DIR DEP"
        self._run(2_400.0, line, "Invented Payroll", dt.date(2026, 1, 2),
                  dt.date(2026, 3, 27))
        (a,) = self._rows_on(dt.date(2026, 3, 30))
        self._answer_on(a, "primary", dt.date(2026, 3, 30))
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, mask,"
            " balance_current) VALUES ('jnt', 'it1', 'Joint', 'depository',"
            " 'checking', '4321', 0)")
        self._run(1_900.0, line, "Invented Payroll", dt.date(2026, 4, 3),
                  TODAY, account="jnt")
        self.conn.execute("UPDATE accounts SET user_removed_at = now()"
                          " WHERE id = 'chk'")
        self.assertEqual(self._total_on("primary", TODAY), 7 * 2_400.0)

    def test_later_pay_whose_feed_name_is_set_aside_never_counts(self):
        """The primary earner's pay through a processor was answered.
        Later checks under the same line arrive with the processor's name
        set aside by the resolver (judged another payer's). They were
        never on screen for the answer and never count as the primary
        earner's."""
        line = "GUSTO PAY BRIGHT MILLS"
        self._run(2_400.0, line, "Gusto", dt.date(2026, 1, 2),
                  dt.date(2026, 3, 27))
        (a,) = self._rows_on(dt.date(2026, 3, 30))
        self._answer_on(a, "primary", dt.date(2026, 3, 30))
        for later in (line, f"{line} 7781"):
            first = self._n
            self._run(1_300.0, later, "Gusto", dt.date(2026, 4, 10), TODAY)
            self.conn.execute(
                "UPDATE transactions SET merchant_name_set_aside ="
                " merchant_name, merchant_name = NULL WHERE id = ANY(%s)",
                ([f"pay{i}" for i in range(first + 1, self._n + 1)],))
            self.assertEqual(self._total_on("primary", TODAY), 7 * 2_400.0)

    def test_an_old_answer_is_not_stored_for_its_row_by_another_rows_post(
            self):
        """An answer stored by the released build for the outlet's pay;
        the household answers an unrelated row on this build. The old
        answer is not written down for the outlet's stream, so when that
        pay stops and someone else's arrives under the same feed name and
        words, none of it counts as the primary earner's."""
        line, feed = "PAYROLL DEPOSIT", "Northwind Staffing"
        self._run(2_600.0, line, feed, dt.date(2025, 1, 3),
                  dt.date(2025, 6, 27), outlet="Harbor Clinic")
        self._run(800.0, "OTHER CO PAYROLL", "Other Co", dt.date(2025, 1, 3),
                  TODAY)
        old = paychecks.series_key("Harbor Clinic", "chk",
                                   paychecks.series_words(line))
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = {old: "primary"}
        day = dt.date(2025, 6, 30)
        self.assertEqual(self._total_on("primary", day), 13 * 2_600.0)
        (other,) = [r for r in self._rows_on(day) if r["name"] == "Other Co"]
        self._answer_on(other, "no", day)
        self._run(1_300.0, line, feed, dt.date(2025, 9, 5), TODAY)
        self.assertEqual(self._total_on("primary", TODAY), 0.0)
        stored = paychecks.ss_stored(budget.load_config(self.conn))
        self.assertEqual(sorted(k[0] for k in stored), ["s", "t"])
        self.assertEqual(
            [r["who"] for v in stored.values() if isinstance(v, list)
             for r in v], ["f:otherco"])


if __name__ == "__main__":
    unittest.main()
