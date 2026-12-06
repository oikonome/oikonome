"""An owner read answers by person once the household has people.

With two or more active people an account's person, a charge's hand edit
and the person rules decide whose a charge is; the old owner labels stay
in the table and nothing reads them (specs/person-attribution.md, "The old
owner labels"). The overview then offers the people's names as owners, so
every reader that takes an owner or prints one answers by person too.

What breaks if these fail: the assistant is offered "Sam" as an owner and
a search for Sam's charges finds none on a card answered as Sam's through
the person door; an account answered away from its old label still lists
under the old name; a row, an account or the continuity packet names an
owner the household replaced; the net worth owner lens sums accounts by a
label nobody can see or change any more.
"""

from __future__ import annotations

import datetime as dt
import unittest

from oikonome.engine import continuity, ledger_read as lr, people, reporting

from .util import TODAY, add_txn, make_db, write_config


# an owner search by person states its dates: this month to today
MONTH = {"start_date": TODAY.replace(day=1).isoformat(),
         "end_date": TODAY.isoformat()}


def _search(conn, **kw):
    return lr.search_transactions(
        conn, lr.parse_args("search_transactions", kw))


def _payees(conn, **kw):
    return sorted(t["payee"] for t in _search(conn, **kw)["transactions"])


class _TwoPeople(unittest.TestCase):
    """Sam's card was answered only through the person door (no label);
    the checking account carries the old label "Alex" and was answered
    again as Sam's partner Robin's — Alex is still a person."""

    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.sam = people.add(c, "Sam")["id"]
        self.alex = people.add(c, "Alex")["id"]
        self.robin = people.add(c, "Robin")["id"]
        c.execute("UPDATE accounts SET owner = 'Alex' WHERE id = 'chk'")
        people.set_account_person(c, "card", self.sam)
        people.set_account_person(c, "chk", self.robin)
        add_txn(c, TODAY.replace(day=3), 41.0, "LANTERN GROCERY")
        add_txn(c, TODAY.replace(day=4), 17.0, "OTTER CAFE")
        add_txn(c, TODAY.replace(day=5), 60.0, "FERNHILL GOODS",
                account="chk")


class SearchByOwnerTests(_TwoPeople):

    def test_a_person_s_name_finds_the_charges_on_their_account(self):
        self.assertEqual(_payees(self.conn, owner="Sam", **MONTH),
                         ["LANTERN GROCERY", "OTTER CAFE"])
        got = _search(self.conn, owner="Sam", **MONTH)
        self.assertEqual(got["totals"]["count"], 2)
        self.assertEqual(got["totals"]["out"], 58.0)

    def test_an_account_answered_away_from_its_old_label_follows_the_person(
            self):
        self.assertEqual(_payees(self.conn, owner="Robin", **MONTH),
                         ["FERNHILL GOODS"])
        self.assertEqual(_payees(self.conn, owner="Alex", **MONTH), [])

    def test_every_owner_the_overview_offers_is_a_filter_that_reads_people(
            self):
        ov = lr.get_overview(self.conn, {})
        self.assertEqual(ov["owners"], ["Sam", "Alex", "Robin", "Shared"])
        found = {o: _payees(self.conn, owner=o, **MONTH) for o in ov["owners"]}
        self.assertEqual(found, {"Sam": ["LANTERN GROCERY", "OTTER CAFE"],
                                 "Alex": [], "Robin": ["FERNHILL GOODS"],
                                 "Shared": []})

    def test_the_overview_lists_every_owner_a_row_or_an_account_prints(self):
        # a former member's rows still print their name, and an account
        # Shared on purpose prints "Shared": both are owners to ask by
        people.archive(self.conn, self.robin)
        people.set_account_person(self.conn, "card", None)
        ov = lr.get_overview(self.conn, {})
        printed = {a["owner"] for a in ov["accounts"] if a["owner"]} | {
            t["owner"] for t in _search(self.conn)["transactions"]}
        self.assertEqual(printed, {"Robin", "Shared"})
        self.assertLessEqual(printed, set(ov["owners"]))

    def test_a_word_meaning_everyone_finds_the_shared_charges(self):
        people.set_account_person(self.conn, "chk", None)
        self.assertEqual(_payees(self.conn, owner="Shared", **MONTH),
                         ["FERNHILL GOODS"])

    def test_a_charge_edited_to_another_person_leaves_the_account_s(self):
        from oikonome.web import data
        tid = add_txn(self.conn, TODAY.replace(day=6), 23.0, "QUINCE DELI")
        data.set_txn_owner(self.conn, tid, "Robin")
        self.assertEqual(_payees(self.conn, owner="Robin", **MONTH),
                         ["FERNHILL GOODS", "QUINCE DELI"])
        self.assertNotIn("QUINCE DELI",
                        _payees(self.conn, owner="Sam", **MONTH))

    def test_the_dates_bound_the_rows_a_person_s_search_reads(self):
        add_txn(self.conn, TODAY.replace(day=1) - dt.timedelta(days=50),
                12.0, "ODD CENTS")
        self.assertEqual(
            _payees(self.conn, owner="Sam",
                    start_date=TODAY.replace(day=1).isoformat(),
                    end_date=TODAY.replace(day=4).isoformat()),
            ["LANTERN GROCERY", "OTTER CAFE"])
        self.assertIn("ODD CENTS", _payees(
            self.conn, owner="Sam",
            start_date=(TODAY - dt.timedelta(days=90)).isoformat(),
            end_date=TODAY.isoformat()))


class OwnerPrintedTests(_TwoPeople):

    def test_a_row_names_the_person_it_belongs_to(self):
        rows = {t["payee"]: t["owner"]
                for t in _search(self.conn)["transactions"]}
        self.assertEqual(rows, {"LANTERN GROCERY": "Sam", "OTTER CAFE": "Sam",
                                "FERNHILL GOODS": "Robin"})

    def test_a_charge_divided_between_people_names_each_and_is_found_by_each(
            self):
        from oikonome.engine import attribution
        from oikonome.engine.compat import jsonb
        tid = add_txn(self.conn, TODAY.replace(day=6), 50.0, "QUINCE DELI")
        self.conn.execute(
            "UPDATE transactions SET people_override = %s WHERE id = %s",
            (jsonb(attribution.stored_shares(
                ((self.alex, 60), (self.robin, 40)))), tid))
        rows = {t["payee"]: t["owner"]
                for t in _search(self.conn, query="quince")["transactions"]}
        self.assertEqual(rows, {"QUINCE DELI": "60 % Alex, 40 % Robin"})
        self.assertIn("QUINCE DELI", _payees(self.conn, owner="Alex", **MONTH))
        self.assertIn("QUINCE DELI",
                     _payees(self.conn, owner="Robin", **MONTH))
        self.assertNotIn("QUINCE DELI",
                        _payees(self.conn, owner="Sam", **MONTH))

    def _divide(self, tid, *parts):
        from oikonome.engine import attribution
        from oikonome.engine.compat import jsonb
        self.conn.execute(
            "UPDATE transactions SET people_override = %s WHERE id = %s",
            (jsonb(attribution.stored_shares(parts)), tid))

    def test_a_search_by_owner_says_how_many_divided_charges_it_counts_whole(
            self):
        # 50.00 divided 60 / 40 counts in full under each name: the reply
        # says how many such rows its totals hold, so 50.00 is not read as
        # one person's share
        tid = add_txn(self.conn, TODAY.replace(day=6), 50.0, "QUINCE DELI")
        self._divide(tid, (self.alex, 60), (self.robin, 40))
        for who, out in (("Alex", 50.0), ("Robin", 110.0)):
            got = _search(self.conn, owner=who, **MONTH)
            self.assertEqual(got["totals"]["out"], out)
            self.assertEqual(got["divided_rows_counted_whole"], 1, who)
            self.assertIn("1 of the matched rows is divided", got["note"])
        # a search that matches none of the divided rows says none
        got = _search(self.conn, owner="Robin", query="fernhill", **MONTH)
        self.assertEqual(got["divided_rows_counted_whole"], 0)
        self.assertNotIn("divided", got.get("note") or "")
        # one person's rows alone, and a search by no owner
        got = _search(self.conn, owner="Sam", **MONTH)
        self.assertEqual(got["divided_rows_counted_whole"], 0)
        self.assertNotIn("divided_rows_counted_whole", _search(self.conn))

    def test_a_charge_partly_shared_is_counted_as_divided(self):
        tid = add_txn(self.conn, TODAY.replace(day=6), 50.0, "QUINCE DELI")
        self._divide(tid, (self.sam, 50), (None, 50))
        for who in ("Sam", "Shared"):
            got = _search(self.conn, owner=who, **MONTH)
            self.assertEqual(got["divided_rows_counted_whole"], 1, who)

    def test_the_tool_says_owner_totals_are_whole_rows_before_it_is_called(
            self):
        said = lr.input_schema("search_transactions")["properties"]["owner"][
            "description"]
        self.assertIn("divided_rows_counted_whole", said)

    def test_a_three_way_charge_prints_percents_to_two_decimals(self):
        # thirds that do not come out even print as the row's own words
        # do ("33.33 %"), never with the fraction's spare digits
        from unittest import mock
        from oikonome.engine import attribution
        tid = add_txn(self.conn, TODAY.replace(day=6), 90.0, "QUINCE DELI")
        third = 100 / 3
        parts = [{"member": str(m), "name": n, "colour": None, "pct": third}
                 for m, n in ((self.sam, "Sam"), (self.alex, "Alex"),
                              (self.robin, "Robin"))]
        with mock.patch.object(attribution, "row_people", return_value={
                tid: {"parts": parts, "source": "rule", "lines": None}}):
            rows = {t["payee"]: t["owner"] for t in _search(
                self.conn, query="quince")["transactions"]}
        self.assertEqual(rows, {
            "QUINCE DELI": "33.33 % Sam, 33.33 % Alex, 33.33 % Robin"})

    def test_an_account_names_its_person_not_its_old_label(self):
        ov = lr.get_overview(self.conn, {})
        got = {a["name"]: a["owner"] for a in ov["accounts"]}
        self.assertEqual(got, {"Test Card": "Sam", "Test Checking": "Robin"})

    def test_a_shared_account_says_so_and_a_never_answered_one_names_no_one(
            self):
        people.set_account_person(self.conn, "chk", None)
        self.conn.execute(
            "UPDATE accounts SET default_member_id = NULL, "
            "default_member_set_at = NULL WHERE id = 'card'")
        got = {a["name"]: a["owner"]
               for a in lr.get_overview(self.conn, {})["accounts"]}
        self.assertEqual(got, {"Test Card": None, "Test Checking": "Shared"})

    def test_the_continuity_packet_tags_an_account_with_its_person(self):
        packet = continuity.gather(self.conn, members=[], today=TODAY)
        got = {a["name"]: a["owner"] for g in packet["institutions"]
               for a in g["accounts"]}
        self.assertEqual(got, {"Test Card": "Sam", "Test Checking": "Robin"})


class NetWorthOwnerLensTests(_TwoPeople):

    def _total(self, owner):
        return reporting.compute_networth(
            self.conn, owner=owner, today=TODAY)["current_total"]

    def test_a_person_s_lens_sums_the_accounts_answered_as_theirs(self):
        self.assertEqual(self._total("Sam"), -250.0)
        self.assertEqual(self._total("Robin"), 5000.0)
        self.assertEqual(self._total("Alex"), 0.0)

    def test_a_word_meaning_everyone_sums_the_shared_accounts(self):
        people.set_account_person(self.conn, "chk", None)
        self.assertEqual(self._total("joint"), 5000.0)
        self.assertEqual(self._total("Robin"), 0.0)


class OwnerWithCategoryTests(_TwoPeople):
    """A hand-split charge on Sam's card: the grocery line was given to
    Alex, the household line stays Sam's."""

    def setUp(self):
        super().setUp()
        from oikonome.engine import attribution, splits
        from oikonome.engine.compat import jsonb
        c = self.conn
        self.tid = add_txn(c, TODAY.replace(day=7), 90.0, "HARBOR DEPOT")
        splits.set_split(c, self.tid, [
            {"category": "FOOD_AND_DRINK", "amount": 55},
            {"category": "HOME_IMPROVEMENT", "amount": 35}])
        c.execute(
            "UPDATE transaction_splits SET people = %s WHERE txn_id = %s "
            "AND category = 'FOOD_AND_DRINK'",
            (jsonb(attribution.stored_shares(((self.alex, 100),))), self.tid))

    def test_another_person_s_line_is_not_the_owner_s_money_in_a_category(
            self):
        got = _search(self.conn, owner="Sam", category="FOOD_AND_DRINK",
                      **MONTH)
        self.assertEqual([t["payee"] for t in got["transactions"]], [])
        self.assertEqual(got["totals"]["out"], 0.0)
        self.assertEqual(got["by_category"], [])

    def test_the_owner_s_own_line_is_found_and_counted_alone(self):
        got = _search(self.conn, owner="Sam", category="HOME_IMPROVEMENT",
                      **MONTH)
        self.assertEqual([t["payee"] for t in got["transactions"]],
                         ["HARBOR DEPOT"])
        self.assertEqual(got["totals"]["out"], 35.0)
        theirs = _search(self.conn, owner="Alex", category="FOOD_AND_DRINK",
                         **MONTH)
        self.assertEqual(theirs["totals"]["out"], 55.0)

    def test_an_unsplit_charge_in_the_category_is_still_found(self):
        add_txn(self.conn, TODAY.replace(day=8), 9.0, "PIER NOODLES",
                primary="FOOD_AND_DRINK")
        self.assertEqual(
            _payees(self.conn, owner="Sam", category="FOOD_AND_DRINK",
                    **MONTH), ["PIER NOODLES"])


class OwnerSearchIsBoundedTests(_TwoPeople):
    """Whose a charge is gets decided row by row, so a search by person
    reads a stated range of at most a year, never the whole ledger."""

    def _refused(self, **kw):
        with self.assertRaises(lr.ToolInputError) as cm:
            _search(self.conn, **kw)
        return str(cm.exception)

    def test_a_person_s_search_without_both_dates_is_refused_in_words(self):
        for kw in ({}, {"start_date": MONTH["start_date"]},
                   {"end_date": MONTH["end_date"]}):
            self.assertIn("start_date and end_date",
                          self._refused(owner="Sam", **kw))
        self.assertIn("start_date and end_date", self._refused(owner="Shared"))

    def test_a_range_longer_than_a_year_is_refused(self):
        self.assertIn("366 days", self._refused(
            owner="Sam", start_date="2025-01-01", end_date="2026-07-15"))
        self.assertEqual(_payees(
            self.conn, owner="Sam",
            start_date=(TODAY - dt.timedelta(days=366)).isoformat(),
            end_date=TODAY.isoformat()), ["LANTERN GROCERY", "OTTER CAFE"])

    def test_the_tool_says_so_before_it_is_called(self):
        said = lr.input_schema("search_transactions")["properties"]["owner"][
            "description"]
        self.assertIn("start_date and end_date", said)


class EveryOwnerPrintedIsAFilterTests(_TwoPeople):

    def test_a_former_member_s_name_finds_their_charges_and_accounts(self):
        people.archive(self.conn, self.robin)
        rows = {t["payee"]: t["owner"]
                for t in _search(self.conn)["transactions"]}
        self.assertEqual(rows["FERNHILL GOODS"], "Robin")
        self.assertEqual(_payees(self.conn, owner="Robin", **MONTH),
                         ["FERNHILL GOODS"])
        self.assertEqual(reporting.compute_networth(
            self.conn, owner="Robin", today=TODAY)["current_total"], 5000.0)

    def test_an_owner_that_is_no_one_is_refused_not_read_as_an_old_label(
            self):
        # the old label "Alex" on checking is not what any reader prints;
        # words naming no one must not fall back to it either
        self.conn.execute(
            "UPDATE accounts SET owner = 'Pat' WHERE id = 'chk'")
        for words in ("Pat", "60 % Alex, 40 % Robin", "Alex, Robin"):
            with self.assertRaises(lr.ToolInputError) as cm:
                _search(self.conn, owner=words, **MONTH)
            self.assertIn("one person's name", str(cm.exception), words)


class BelowTwoPeopleTests(unittest.TestCase):
    """Below two active people nothing by person is shown, and every owner
    read answers the labels as it always did."""

    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        people.add(c, "Sam")
        c.execute("UPDATE accounts SET owner = 'Robin' WHERE id = 'card'")
        add_txn(c, TODAY.replace(day=3), 41.0, "LANTERN GROCERY")
        add_txn(c, TODAY.replace(day=5), 60.0, "FERNHILL GOODS",
                account="chk")

    def test_the_labels_still_answer(self):
        c = self.conn
        self.assertEqual(_payees(c, owner="Robin"), ["LANTERN GROCERY"])
        self.assertEqual(_payees(c, owner="Sam"), [])
        ov = lr.get_overview(c, {})
        self.assertEqual(ov["owners"], ["Robin"])
        self.assertEqual({a["name"]: a["owner"] for a in ov["accounts"]},
                         {"Test Card": "Robin", "Test Checking": None})
        self.assertEqual(
            {t["payee"]: t["owner"] for t in _search(c)["transactions"]},
            {"LANTERN GROCERY": "Robin", "FERNHILL GOODS": None})
        self.assertEqual(reporting.compute_networth(
            c, owner="Robin", today=TODAY)["current_total"], -250.0)
        packet = continuity.gather(c, members=[], today=TODAY)
        self.assertEqual(
            {a["name"]: a["owner"] for g in packet["institutions"]
             for a in g["accounts"]},
            {"Test Card": "Robin", "Test Checking": ""})


if __name__ == "__main__":
    unittest.main()
