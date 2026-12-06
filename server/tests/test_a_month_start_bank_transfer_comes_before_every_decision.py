"""A month-start bank transfer is counted wherever the walk decides
anything (specs/today-figures.md, "The bank's own transfers to savings are
walked and named"): it moves what checking holds above its kept balance at
the end of the day before, and

- a payday card round is decided on checking AFTER that transfer, so a
  round is never paid with money the walk has already sent to savings (a
  false shortfall);
- a month-end savings sweep goes before the next month-start transfer, so
  the transfer moves only what the sweep left;
- the drawn line's estimated income that arrived before a transfer is
  moved by it too, so the line never sits above the balance the transfer
  leaves.

The transfer rule itself is put in place (forecast.bank_sweeps is
replaced): what is tested is the walk. Figures and names are invented."""

import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import budget, forecast

from .test_a_payday_round_reads_the_recent_habit import _payer
from . import test_bank_transfers_to_savings_are_walked as monthly
from .util import TODAY, add_bill, add_txn

D = dt.date


def _rule(day, keep):
    return {"payday": [], "recent": 0.0, "month": [
        {"account": "sav", "account_name": "Willow Savings",
         "keep": float(keep), "day": int(day)}]}


def _build(conn, sweeps=None, irregular=None):
    rules = sweeps or {"payday": [], "month": [], "recent": 0.0}
    forecast.forget_learned()
    with mock.patch.object(forecast, "bank_sweeps", lambda *a, **k: rules), \
            mock.patch.object(forecast, "irregular_income",
                              lambda *a, **k: irregular):
        try:
            return forecast.build(conn, today=TODAY, days=60)
        finally:
            forecast.forget_learned()


class PaydayRounds(unittest.TestCase):
    def test_a_round_is_never_paid_with_what_the_transfer_moved(self):
        conn = _payer(1, checking=4000)
        try:
            base = _build(conn)
            rounds = base["pace_usual"]["rounds"]
            self.assertTrue(rounds, base["card_habit_debug"])
            # the bank moves everything above $150 on the day of the
            # walk's first round, before the round
            day = D.fromisoformat(rounds[0])
            f = _build(conn, sweeps=_rule(day.day, 150))
        finally:
            conn.close()
        usual = f["pace_usual"]
        self.assertTrue([e for e in usual["bank_events"]
                         if e[0] == day.isoformat()], usual["bank_events"])
        by = dict(usual["series"])
        cushion = f["card_habit"]["cushion"]
        # checking right after every round it paid is at or above the
        # floor the round was decided on
        for r in usual["rounds"]:
            self.assertGreaterEqual(by[r], cushion - 0.01, (r, cushion))


class SweepThenTransfer(monthly._Base):
    def test_the_transfer_moves_only_what_the_sweep_left(self):
        monthly.AtTheStartOfEachMonth.history(self)
        # a yearly bill on 07/20 is the walk's trough, and a second
        # paycheck on each 25th leaves money above the balance at month
        # end: the sweep has room
        add_bill(self.conn, "Fennimore Kilns", 1750.0, frequency="YEARLY",
                 next_due=D(2026, 7, 20))
        for m in (3, 4, 5, 6):
            add_txn(self.conn, D(2026, m, 25), -2000.0, "QUILLON CONSULTING",
                    account="chk", primary="INCOME")
        add_bill(self.conn, "Quillon Consulting", 2000.0,
                 next_due=D(2026, 7, 25), income=True,
                 last_seen=D(2026, 6, 25))
        cfg = budget.load_config(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, "
            "balance_current, balance_available) VALUES ('sav2', 'it1', "
            "'Bramble Savings', 'depository', 'savings', 500, 500)")
        cfg["savings_goals"] = [{"name": "Bramble fund", "account_id": "sav2",
                                 "monthly_plan": 150, "mode": "sweep"}]
        budget.save_config(self.conn, cfg)
        f = _build(self.conn, sweeps=_rule(1, 1900))
        for w in ("pace_usual", "pace_due", "pace"):
            walk = f[w]
            with self.subTest(walk=w):
                self.assertTrue(walk["sweep_events"], walk)
                by = dict(walk["series"])
                days = [d for d, _v in walk["series"]]
                for d, a, p in walk["bank_events"]:
                    self.assertEqual(p, monthly.LABEL)
                    before = by[days[days.index(d) - 1]]
                    # what checking held above the balance, as walked
                    self.assertAlmostEqual(before + a, 1900.0, places=2)


class EstimatesBeforeATransfer(unittest.TestCase):
    def test_the_drawn_line_is_moved_by_the_transfer_too(self):
        conn = _payer(1, checking=4000)
        try:
            irr = {"slow": 2600.0, "payers": ["Juniper Studio"],
                   "weeks": 16}
            firm = _build(conn, sweeps=_rule(1, 1100))
            drawn = _build(conn, sweeps=_rule(1, 1100), irregular=irr)
        finally:
            conn.close()
        label = forecast.IRREGULAR_LABEL
        est = {d: a for d, a, p in drawn["events"] if p == label}
        self.assertTrue(est)
        for w in ("pace_usual", "pace"):
            a, b = dict(firm[w]["series"]), dict(drawn[w]["series"])
            # the decisions are the firm walk's: the same transfers
            self.assertEqual(firm[w]["bank_events"], drawn[w]["bank_events"])
            caps = [d for d, _a, _p in drawn[w]["bank_events"]]
            self.assertTrue(caps)
            last = None
            for d in sorted(b):
                if d in caps:
                    last = d
                if last is None or a[last] < 1100.0 - 0.01:
                    continue
                # after a transfer that left checking at its balance, the
                # line holds only the estimates that came after it
                after = round(sum(v for x, v in est.items()
                                  if last < x <= d), 2)
                with self.subTest(walk=w, day=d):
                    self.assertAlmostEqual(b[d] - a[d], after, places=2)


if __name__ == "__main__":
    unittest.main()
