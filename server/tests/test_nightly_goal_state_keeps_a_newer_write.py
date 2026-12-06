"""The nightly's savings-goal state never overwrites a newer settings write.

The milestone step reads the settings at its start, works the goals out
against the ledger and mails what crossed, and only then stores the state.
A restore or a settings save can commit in between. Written back whole,
the state computed from the earlier read put back entries for goals that
no longer exist (a re-created goal then inherited an old milestone and
skipped its mails) and replaced a restored state with the household's
pre-restore one (crossed milestones mailed again, pace lines redrawn).
The write is decided under the settings row lock, against what is stored
then: a state someone else wrote since the read stands, and entries are
kept only for the goals the stored settings still carry, as they were
when the read was taken.
"""

import unittest
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import budget, savings
from oikonome.jobs import worker

from .util import make_db, write_config


def _goal(name, target=1000.0):
    return {"name": name, "target": target, "monthly_plan": 100.0,
            "account_id": "chk", "tokens": [], "start_balance": 0.0}


def _entry(milestone):
    return {"milestone": milestone, "on_pace": None, "plan": None}


class NightlyGoalStateTests(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]

    def other(self):
        c = tenancy.tenant_connect(
            self.tid,
            f"{self.conn.info.dsn} password={self.conn.info.password}")
        self.addCleanup(c.close)
        return c

    def run_with(self, computed, meanwhile=None):
        """Run the milestone step; `meanwhile` commits on a second
        connection after the step's read and before its write."""
        def check(conn, cfg, today=None):
            if meanwhile:
                with budget.config_txn(self.other()) as live:
                    meanwhile(live)
            return [], computed
        with mock.patch.object(savings, "check_milestones", check):
            worker._savings_milestones(self.conn, self.tid)
        return budget.load_config(self.conn).get("savings_goal_state")

    def test_tonights_state_is_stored_when_nothing_else_wrote(self):
        write_config(self.conn, savings_goals=[_goal("car")],
                     savings_goal_state={"car": _entry(0)})
        self.assertEqual(self.run_with({"car": _entry(25)}),
                         {"car": _entry(25)})

    def test_a_restore_that_lands_mid_step_keeps_its_state(self):
        write_config(self.conn, savings_goals=[_goal("car")],
                     savings_goal_state={"car": _entry(0)})

        def restore(live):
            live["savings_goals"] = [_goal("car")]
            live["savings_goal_state"] = {"car": _entry(75)}
        self.assertEqual(self.run_with({"car": _entry(25)}, restore),
                         {"car": _entry(75)})

    def test_every_goal_deleted_mid_step_leaves_no_state(self):
        write_config(self.conn, savings_goals=[_goal("car")],
                     savings_goal_state={"car": _entry(0)})

        def delete_all(live):
            live.pop("savings_goals", None)
            live.pop("savings_goal_state", None)
        self.assertIsNone(self.run_with({"car": _entry(25)}, delete_all))

    def test_a_goal_deleted_mid_step_gets_no_entry(self):
        write_config(self.conn, savings_goals=[_goal("car"), _goal("trip")],
                     savings_goal_state={"car": _entry(0),
                                         "trip": _entry(0)})

        def delete_trip(live):
            live["savings_goals"] = [_goal("car")]
        self.assertEqual(
            self.run_with({"car": _entry(25), "trip": _entry(50)},
                          delete_trip),
            {"car": _entry(25)})

    def test_a_goal_edited_mid_step_keeps_its_stored_entry(self):
        write_config(self.conn, savings_goals=[_goal("car"), _goal("trip")],
                     savings_goal_state={"car": _entry(0),
                                         "trip": _entry(0)})

        def retarget(live):
            live["savings_goals"] = [_goal("car"), _goal("trip", 5000.0)]
        self.assertEqual(
            self.run_with({"car": _entry(25), "trip": _entry(50)}, retarget),
            {"car": _entry(25), "trip": _entry(0)})

    def test_a_goal_renamed_mid_step_keeps_its_plan_for_the_next_night(self):
        write_config(self.conn, savings_goals=[_goal("car")],
                     savings_goal_state={"car": _entry(0)})

        def rename(live):
            live["savings_goals"] = [_goal("new car")]
        self.assertEqual(self.run_with({"car": _entry(25)}, rename),
                         {"car": _entry(25)})


if __name__ == "__main__":
    unittest.main()
