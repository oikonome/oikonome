"""A carried card's usual payment leaves checking once for each usual day
(specs/today-figures.md, "Each card is paid its own way",
forecast.carried_to_come): not again when it was already made, and not
skipped when its day passed without it. Figures and names are invented."""

import contextlib
import datetime as dt
import unittest

from oikonome.engine import forecast
from oikonome.engine.compat import as_date

from .util import add_bill, add_txn, make_db, write_config

D = dt.date


def _credit(conn, on, amount, *, pending=0, txn_id=None):
    add_txn(conn, on, -amount, "PAYMENT THANK YOU", primary="LOAN_PAYMENTS",
            detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", pending=pending,
            txn_id=txn_id)


def _next(day, today):
    """The first `day` of a month after today, cut to the month's length."""
    k = 0
    while (on := forecast._rule_date(
            today.year + (today.month - 1 + k) // 12,
            (today.month - 1 + k) % 12 + 1, day)) <= today:
        k += 1
    return on


class TheUsualDays(unittest.TestCase):
    """carried_days: which days of the month, and what each takes."""

    FIRST = D(2025, 1, 1)

    def _days(self, paid, usual, today=D(2026, 12, 10)):
        return forecast.carried_days(
            sorted((d, float(a)) for d, a in paid), usual, self.FIRST, today)

    def _months(self, *on):
        return [(D(2026, m, d), a) for m in range(6, 12) for d, a in on]

    def test_every_usual_payment_keeps_its_own_day_and_amount(self):
        for name, on, usual, want in (
                ("one", [(14, 600)], 600.0, [(14, 600.0)]),
                ("two", [(5, 200), (20, 200)], 400.0,
                 [(5, 200.0), (20, 200.0)]),
                ("two of different size", [(5, 100), (20, 300)], 400.0,
                 [(5, 100.0), (20, 300.0)]),
                ("four", [(3, 100), (10, 100), (17, 100), (24, 100)], 400.0,
                 [(3, 100.0), (10, 100.0), (17, 100.0), (24, 100.0)]),
                ("a minimum above them", [(5, 100), (20, 100)], 260.0,
                 [(5, 130.0), (20, 130.0)])):
            with self.subTest(name):
                self.assertEqual(self._days(self._months(*on), usual), want)

    def test_payments_either_side_of_the_turn_are_one_day(self):
        paid = [(D(2026, m, 15), 200) for m in range(6, 12)] + [
            (d, 300) for d in (D(2026, 6, 1), D(2026, 6, 30), D(2026, 8, 1),
                               D(2026, 8, 31), D(2026, 10, 1),
                               D(2026, 11, 1))]
        self.assertEqual(self._days(paid, 500.0), [(1, 300.0), (15, 200.0)])

    def test_an_autopay_keeps_its_day_beside_payments_that_wander(self):
        hand = [2, 27, 9, 20, 4, 24]
        paid = self._months((15, 400)) + [
            (D(2026, m, d), 100) for m, d in zip(range(6, 12), hand)]
        self.assertIn((15, 400.0), self._days(paid, 500.0))

    def test_a_payment_made_in_fewer_than_half_the_months_is_not_expected(
            self):
        paid = self._months((15, 400))
        two = paid + [(D(2026, 7, 25), 100), (D(2026, 10, 25), 100)]
        self.assertEqual([d for d, _a in self._days(two, 400.0)], [15])
        half = two + [(D(2026, 11, 25), 100)]
        self.assertEqual([d for d, _a in self._days(half, 500.0)], [15, 25])

    def test_a_moved_day_is_followed_from_the_second_payment(self):
        paid = [(D(2026, m, 8), 400) for m in range(4, 10)]
        moved = [(D(2026, 10, 22), 400), (D(2026, 11, 23), 400)]
        self.assertEqual(self._days(paid + moved[:1], 400.0,
                                    D(2026, 11, 2)), [(8, 400.0)])
        self.assertEqual(self._days(paid + moved, 400.0), [(22, 400.0)])
        # two late ones that agree on nothing move no day, nor do two
        # payments of the same stretch
        self.assertEqual(self._days(
            paid + [(D(2026, 10, 17), 400), (D(2026, 11, 25), 400)], 400.0),
            [(8, 400.0)])
        self.assertEqual(forecast._moved_day(
            8, [D(2026, 11, 22), D(2026, 11, 24)]), None)

    def test_an_early_payment_is_an_extra_once_the_usual_one_came_too(self):
        today, day = D(2026, 12, 10), [(15, 600.0)]
        paid = [(D(2026, m, 15), 600.0) for m in range(6, 12)]
        early = (D(2026, 8, 3), 1200.0)
        for name, made, days, want in (
                ("beside the usual one", sorted([*paid, early]), day, True),
                ("in its place",
                 sorted([early, *(p for p in paid if p[0].month != 8)]),
                 day, False),
                ("no early one", paid, day, False),
                ("two days ahead is on the day",
                 sorted([*paid, (D(2026, 8, 13), 50.0)]), day, False),
                ("a card with two usual days", sorted([*paid, early]),
                 [(3, 600.0), (15, 600.0)], False)):
            with self.subTest(name):
                self.assertIs(
                    forecast.carried_early_extra(made, days, today), want)

    def test_an_early_payment_that_cleared_the_balance_settles_all_the_same(
            self):
        self.assertEqual(forecast.carried_to_come(
            [(D(2026, 12, 3), 1200.0, True)], [(15, 600.0)],
            D(2026, 12, 8), D(2027, 1, 14), early_extra=True), [])


class TheRule(unittest.TestCase):
    """carried_to_come alone: $600 a month on the 14th."""

    def _left(self, today, *made, day=14, usual=600.0, days=None, end=None):
        """What is still to come through the next usual day (or `end`)."""
        return forecast.carried_to_come(
            [(d, float(a), bool(c)) for d, a, *cl in made
             for c in [cl[0] if cl else False]],
            days or [(day, usual)], today, end or _next(day, today))

    def test_the_one_rule(self):
        dec, jan = D(2026, 12, 14), D(2027, 1, 14)
        nov = (D(2026, 11, 14), 600)
        for name, today, made, want in (
                ("to come", D(2026, 12, 10), [nov],
                 [(dec, 600.0)]),
                ("made early", D(2026, 12, 11), [nov, (D(2026, 12, 11), 600)],
                 []),
                ("made early in part", D(2026, 12, 11),
                 [nov, (D(2026, 12, 9), 250)], [(dec, 350.0)]),
                ("its day is today, not made", dec, [nov],
                 [(D(2026, 12, 15), 600.0), (jan, 600.0)]),
                ("its day has passed, not made", D(2026, 12, 20), [nov],
                 [(D(2026, 12, 21), 600.0), (jan, 600.0)]),
                ("made on its day", dec, [nov, (dec, 600)], [(jan, 600.0)]),
                ("made late", D(2026, 12, 20), [nov, (D(2026, 12, 18), 600)],
                 [(jan, 600.0)]),
                ("made, smaller than usual", D(2026, 12, 20),
                 [nov, (D(2026, 12, 18), 480)], [(jan, 600.0)]),
                ("an extra payment beside it", D(2026, 12, 20),
                 [nov, (dec, 600), (D(2026, 12, 19), 300)], [(jan, 600.0)]),
                ("skipped: no longer expected", D(2027, 1, 2), [nov],
                 [(jan, 600.0)]),
                ("paid the whole balance, less than usual", D(2026, 12, 11),
                 [nov, (D(2026, 12, 10), 210, True)], []),
                ("more than usual leaves the next one whole",
                 D(2026, 12, 16), [nov, (dec, 1500)], [(jan, 600.0)])):
            with self.subTest(name):
                self.assertEqual(self._left(today, *made), want)

    def test_a_skipped_payment_does_not_come_back_the_day_before_the_next(
            self):
        # December's was skipped: January's alone is to come, every day
        # until it, the last one included
        nov = (D(2026, 11, 14), 600)
        for day in (2, 11, 12, 13):
            with self.subTest(today=day):
                self.assertEqual(self._left(D(2027, 1, day), nov),
                                 [(D(2027, 1, 14), 600.0)])

    def test_the_turn_of_the_month_is_no_edge(self):
        # usually paid on the 31st, or on the 1st
        for name, day, today, made, want in (
                ("July's, paid on the 1st", 31, D(2026, 8, 3),
                 [(D(2026, 8, 1), 600)], [(D(2026, 8, 31), 600.0)]),
                ("July's, not paid yet", 31, D(2026, 8, 3),
                 [(D(2026, 6, 30), 600)],
                 [(D(2026, 8, 4), 600.0), (D(2026, 8, 31), 600.0)]),
                ("the 1st's, paid the day before", 1, D(2026, 7, 31),
                 [(D(2026, 7, 1), 600), (D(2026, 7, 31), 600)], []),
                ("the 1st's, still to come", 1, D(2026, 7, 31),
                 [(D(2026, 7, 1), 600)], [(D(2026, 8, 1), 600.0)]),
                ("the last day of February", 31, D(2027, 2, 28),
                 [(D(2027, 1, 31), 600)],
                 [(D(2027, 3, 1), 600.0), (D(2027, 3, 31), 600.0)])):
            with self.subTest(name):
                self.assertEqual(self._left(today, *made, day=day), want)

    def test_two_payments_a_month_are_each_their_own(self):
        # $200 on the 5th and on the 20th
        days, end = [(5, 200.0), (20, 200.0)], D(2027, 1, 12)
        nov = [(D(2026, 11, 5), 200), (D(2026, 11, 20), 200)]
        one = [*nov, (D(2026, 12, 5), 200)]
        fifth, twentieth = (D(2026, 12, 5), 200.0), (D(2026, 12, 20), 200.0)
        jan = (D(2027, 1, 5), 200.0)
        for name, today, made, want in (
                ("none yet", D(2026, 12, 3), nov, [fifth, twentieth, jan]),
                ("one made", D(2026, 12, 11), one, [twentieth, jan]),
                ("the first one late", D(2026, 12, 9), nov,
                 [(D(2026, 12, 10), 200.0), twentieth, jan]),
                ("the second one late", D(2026, 12, 22), one,
                 [(D(2026, 12, 23), 200.0), jan]),
                ("both made", D(2026, 12, 21),
                 [*one, (D(2026, 12, 20), 200)], [jan]),
                ("the whole month at once", D(2026, 12, 11),
                 [*nov, (D(2026, 12, 5), 400)], [jan]),
                ("the balance cleared", D(2026, 12, 11),
                 [*nov, (D(2026, 12, 5), 150, True)], [jan])):
            with self.subTest(name):
                self.assertEqual(
                    self._left(today, *made, days=days, end=end), want)

    def test_every_day_of_a_steady_year_takes_twelve_payments(self):
        # wherever today falls, what was paid and what is still to come add
        # up to one usual payment for each usual day
        for day in (1, 5, 14, 20, 29, 31):
            for lag in (-9, -2, 0, 3, 11):
                paid = [forecast._rule_date(2025 + k // 12, k % 12 + 1, day)
                        + dt.timedelta(days=lag) for k in range(30)]
                for off in range(0, 365, 3):
                    today = D(2026, 1, 1) + dt.timedelta(days=off)
                    made = [(d, 100) for d in paid if d <= today
                            and (today - d).days <= 46]
                    left = self._left(today, *made, day=day, usual=100.0)
                    nxt = _next(day, today)
                    want = len([d for d in paid
                                if today < d <= nxt + dt.timedelta(days=lag)])
                    with self.subTest(day=day, lag=lag, today=today):
                        self.assertEqual(sum(a for _d, a in left),
                                         100.0 * want)


class InTheWalk(unittest.TestCase):
    """The usual walk's payments on a carried card: $600 a month, made on
    the 12th to the 17th (a usual day of the 14th) June to November 2026."""

    HISTORY = {D(2026, m, d): 600.0 for m, d in
               ((6, 12), (7, 14), (8, 16), (9, 13), (10, 15), (11, 17))}

    def _walk(self, today, extra=None, *, history=None, setup=None,
              debt=9000.0, key="pace_usual"):
        # closed at once: one test walks many days
        with contextlib.closing(make_db()) as conn:
            return self._walked(conn, today, extra, history, setup, debt, key)

    def _walked(self, conn, today, extra, history, setup, debt, key):
        write_config(conn, food_monthly=600, other_monthly=600)
        conn.execute("UPDATE accounts SET balance_available = 9000, "
                     "balance_current = 9000 WHERE id = 'chk'")
        d = D(2026, 5, 1)
        while d < today:
            add_txn(conn, d, 45.0, f"MARKET {d.day % 5}")
            d += dt.timedelta(days=1)
        for on, amt in {**(history or self.HISTORY), **(extra or {})}.items():
            _credit(conn, on, amt)
        conn.execute("UPDATE accounts SET balance_current = %s "
                     "WHERE id = 'card'", (debt,))
        if setup:
            setup(conn)
        forecast.forget_learned()
        f = self.f = forecast.build(conn, today=today)
        t = {c["card"]: c for c in f["card_timing"]}["Test Card"]
        self.assertEqual(t["mode"], "carried")
        w = f[key]
        self.assertAlmostEqual(
            sum(a for _d, a, _c in w["charges"]) + debt,
            sum(a for _d, a, _c in w["outflows"]) + w["stays"]["card"]
            + w["after"].get("card", 0.0), places=1)
        return [(as_date(d), a) for d, a, c in w["outflows"] if c == "card"]

    JAN, FEB = (D(2027, 1, 14), 600.0), (D(2027, 2, 16), 600.0)

    def test_a_payment_already_made_is_not_taken_again(self):
        for day in (11, 12, 13):
            with self.subTest(today=day):
                self.assertEqual(
                    self._walk(D(2026, 12, day), {D(2026, 12, 11): 600.0}),
                    [self.JAN])

    def test_a_payment_its_day_passed_without_is_still_taken(self):
        for day in (14, 15, 16):
            with self.subTest(today=day):
                got = self._walk(D(2026, 12, day))
                self.assertEqual(got[:2], [(D(2026, 12, day + 1), 600.0),
                                           self.JAN])

    def test_a_weekend_landing_is_never_a_day_checking_cannot_pay(self):
        # the 14th of November 2026 is a Saturday, today the Sunday after
        hist = {k: v for k, v in self.HISTORY.items() if k.month != 11}
        got = self._walk(D(2026, 11, 15), history={
            D(2026, 5, 14): 600.0, **hist})
        self.assertEqual(got[0], (D(2026, 11, 16), 600.0))
        # and on the Friday before: the same Monday, once
        got = self._walk(D(2026, 11, 13), history={
            D(2026, 5, 14): 600.0, **hist})
        self.assertEqual(got[:2], [(D(2026, 11, 16), 600.0),
                                   (D(2026, 12, 14), 600.0)])

    def test_several_payments_a_month_are_taken_one_by_one(self):
        # any thirty days hold a month's payments, not one sum or two
        for days, amt in (((5, 20), 200.0), ((3, 10, 17, 24), 100.0)):
            hist = {D(2026, m, d): amt for m in range(6, 12) for d in days}
            for day in (2, 6, 11, 15, 21, 28):
                today = D(2026, 12, day)
                made = {D(2026, 12, d): amt for d in days if d <= day}
                got = self._walk(today, made, history=hist)
                due = [forecast._rule_date(2026 + k // 12, k % 12 + 1, d)
                       for k in (11, 12, 13) for d in days]
                due = [d for d in due if d > today]
                with self.subTest(days=days, today=day):
                    self.assertEqual(
                        got[:len(days) + 1],
                        [(forecast.bill_landing(d), amt)
                         for d in due][:len(days) + 1])

    def test_a_payment_that_cleared_the_balance_settles_the_month(self):
        got = self._walk(D(2026, 12, 11), {D(2026, 12, 11): 350.0}, debt=0.0)
        self.assertEqual([d for d, _a in got], [self.JAN[0]])

    def _leg(self, *, name, pending=0, credit=False, detailed=(
            "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"), primary="LOAN_PAYMENTS"):
        def setup(conn):
            conn.execute("UPDATE accounts SET name = 'Juniper Card', "
                         "display_name = 'Test Card' WHERE id = 'card'")
            add_txn(conn, D(2026, 12, 10), 600.0, name, account="chk",
                    primary=primary, detailed=detailed, pending=pending)
            if credit:
                _credit(conn, D(2026, 12, 11), 600.0, pending=1)
        return setup

    def test_money_already_out_of_checking_is_not_taken_again(self):
        today = D(2026, 12, 11)
        for name, setup in (
                ("the card shows it pending",
                 self._leg(name="ONLINE PMT", credit=True)),
                ("a pending debit inside the available balance",
                 self._leg(name="ONLINE PMT", pending=1, credit=True)),
                ("the card does not show it, its name does",
                 self._leg(name="JUNIPER EPAY"))):
            with self.subTest(name):
                self.assertEqual(self._walk(today, setup=setup), [self.JAN])

    def test_money_still_in_checking_is_taken(self):
        today = D(2026, 12, 11)
        want = [(D(2026, 12, 14), 600.0), self.JAN]

        def pending_only(conn):
            _credit(conn, today, 600.0, pending=1)

        for name, setup in (
                ("a pending credit with no debit", pending_only),
                ("a payment of some other card",
                 self._leg(name="OTTERBROOK EPAY")),
                ("a transfer that names the card's bank",
                 self._leg(name="JUNIPER SAVINGS", primary="TRANSFER_OUT",
                           detailed="TRANSFER_OUT_SAVINGS"))):
            with self.subTest(name):
                self.assertEqual(self._walk(today, setup=setup), want)

    def test_a_payment_on_its_way_leaves_checking_once(self):
        # the card shows it and checking does not: its debit is an event of
        # its own, and the usual payment is not taken beside it
        today = D(2026, 12, 11)
        self.assertEqual(self._walk(today, {today: 600.0}), [self.JAN])
        self.assertEqual([(d, a) for d, a, p in self.f["events"]
                          if p.startswith("Card payment on its way")],
                         [("2026-12-16", -600.0)])

    def test_paying_every_card_today_settles_the_month(self):
        # the whole balance tomorrow, then January's usual payment out of
        # what is charged meanwhile: nothing more for December's day
        got = self._walk(D(2026, 12, 15), key="pace_today")
        self.assertEqual(got[0], (D(2026, 12, 16), 9000.0))
        self.assertEqual([d for d, _a in got[1:]], [self.JAN[0]])

    def test_an_early_extra_payment_leaves_the_autopay_expected(self):
        # $600 on the 15th every month; in August $1,200 more on the 3rd
        # came beside it, and in December it comes again
        steady = {D(2026, m, 15): 600.0 for m in range(6, 12)}
        third, due = {D(2026, 12, 3): 1200.0}, (D(2026, 12, 15), 600.0)
        jan = (D(2027, 1, 15), 600.0)
        both = {**steady, D(2026, 8, 3): 1200.0}
        for day in (3, 8, 14):
            with self.subTest(today=day):
                self.assertEqual(self._walk(D(2026, 12, day), third,
                                            history=both)[:2], [due, jan])
        # its day passed without it: late, as ever
        self.assertEqual(self._walk(D(2026, 12, 16), third,
                                    history=both)[:2],
                         [(D(2026, 12, 17), 600.0), jan])
        # a card never paid twice for one day: the early payment is it
        self.assertEqual(self._walk(D(2026, 12, 8), third,
                                    history=steady)[0], jan)


class APaydayRoundWaitsForIt(unittest.TestCase):
    """A card paid in full after payday beside a carried one: the round is
    affordable only with the carried card's payment counted too."""

    def test_a_round_that_would_overdraw_beside_the_carried_payment_waits(
            self):
        # paid $1,500 every other Thursday, the payday card the day after;
        # the carried card's $600 of the 14th is late, checking holds $650
        today = D(2026, 8, 17)
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn, food_monthly=300, other_monthly=300)
        conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, "
            "balance_current) VALUES ('cc', 'it1', 'Otterbrook Card', "
            "'credit', 'credit card', 6000)")
        kind = {"primary": "LOAN_PAYMENTS",
                "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"}
        pays = [D(2025, 12, 4) + dt.timedelta(days=14 * k) for k in range(19)]
        self.assertLess(pays[-1], today)
        for p in pays:
            add_txn(conn, p, -1500.0, "ALDERWOOD PAYROLL", primary="INCOME",
                    detailed="INCOME_WAGES", account="chk")
            on = p + dt.timedelta(days=1)
            add_txn(conn, on, 420.0, "CARD EPAY", account="chk", **kind)
            add_txn(conn, on, -420.0, "PAYMENT THANK YOU", **kind)
        d = D(2025, 12, 1)
        while d < today:
            add_txn(conn, d, 30.0, f"MARKET {d.day % 5}")
            add_txn(conn, d, 10.0, f"STORE {d.day % 4}", account="cc")
            d += dt.timedelta(days=1)
        for m in range(1, 8):
            on = D(2026, m, 14)
            add_txn(conn, on, 600.0, "OTTERBROOK EPAY", account="chk", **kind)
            add_txn(conn, on, -600.0, "PAYMENT THANK YOU", account="cc",
                    **kind)
        conn.execute("UPDATE accounts SET balance_available = 650, "
                     "balance_current = 650 WHERE id = 'chk'")
        conn.execute("UPDATE accounts SET balance_current = 1700 "
                     "WHERE id = 'card'")
        add_bill(conn, "ALDERWOOD PAYROLL", 1500.0, frequency="WEEKLY",
                 interval=2, next_due=pays[-1] + dt.timedelta(days=14),
                 last_seen=pays[-1], income=True)
        forecast.forget_learned()
        f = forecast.build(conn, today=today)
        w = f["pace_usual"]
        self.assertEqual({c["id"]: c["mode"] for c in f["card_timing"]},
                         {"card": "rounds", "cc": "carried"})
        self.assertIn((D(2026, 8, 18), 600.0),
                      [(as_date(d), a) for d, a, c in w["outflows"]
                       if c == "cc"])
        self.assertEqual(w["round_log"][0]["paid"], [])
        self.assertIsNotNone(w["round_log"][0]["refused"])
        # while a round it does pay leaves checking at $0 or more
        for r in w["round_log"]:
            if r["paid"]:
                nxt = min([p for p in w["rounds"] if p > r["day"]]
                          or ["9999"])
                self.assertGreaterEqual(
                    min(v for s, v in w["series"]
                        if r["day"] <= str(s)[:10] < nxt), -0.005)


if __name__ == "__main__":
    unittest.main()
