"""A test that shortens a pooled connection's lock wait puts it back.

The household pool hands the same sessions to every test in the process,
and close() resets the household scope only. A session-level
`SET lock_timeout` left on a connection is therefore inherited by
whichever test borrows it next: a worker that should wait out a held lock
as long as it takes gives up after the earlier test's bound instead, and
only when the two happen to share a process and a connection. The product
never sets a session-level wait on a pooled connection (a request's bound
is transaction-local, sync/reanchor.bounded_lock_wait); the tests that do
must undo it.
"""

from __future__ import annotations

import unittest

from oikonome.db import tenancy

from . import test_a_bill_that_pays_a_loan_moves_its_payoff as loan_moves
from . import test_two_bills_that_name_one_loan_count_once as one_loan
from .util import make_db


def _idle_lock_waits(dsn: str) -> list[str]:
    """`lock_timeout` of every connection sitting idle in the pool."""
    pool = tenancy._pool(dsn)
    held, waits = [], []
    try:
        for _ in range(pool.get_stats().get("pool_available", 0)):
            c = pool.getconn(timeout=5)
            held.append(c)
            waits.append(c.execute("SHOW lock_timeout").fetchone()[
                "lock_timeout"])
    finally:
        for c in held:
            pool.putconn(c)
    return waits


class TheBoundIsPutBack(unittest.TestCase):
    def _run_then_read(self, case: type, name: str) -> list[str]:
        make_db().close()                       # the pool exists
        result = unittest.TestResult()
        case(name).run(result)
        self.assertTrue(result.wasSuccessful(),
                        result.errors + result.failures)
        waits = _idle_lock_waits(loan_moves._app_dsn())
        self.assertTrue(waits)
        return waits

    def test_a_fixture_that_bounds_its_lock_waits_leaves_none_behind(self):
        for case in (loan_moves.ALinkSavedWhileItsLoanMoves,
                     one_loan.AnAnswerWhileABillIsBeingRePointed):
            name = unittest.TestLoader().getTestCaseNames(case)[0]
            waits = self._run_then_read(case, name)
            self.assertEqual(set(waits), {"0"}, (case.__name__, waits))


if __name__ == "__main__":
    unittest.main()
