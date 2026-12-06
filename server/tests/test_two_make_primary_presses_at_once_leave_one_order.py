"""Two "Make primary" presses on one linked account at once leave one of
the two orders asked for, never a mix of both.

A link group's order is one fact — which source is the favourite and
which back it up — and it is written as one rank per member. Written one
autocommit statement at a time, two overlapping reorders interleave: the
group ends with an order neither person chose, or with two members on one
rank. On a tie the money math's SQL election and the app's own election
could each pick a different primary, so the account counted twice or not
at all. The reorder therefore holds the group's rows for the whole write,
and a stored tie (an old archive, say) is broken the same way by both
elections.
"""

import threading
import time
import unittest

from oikonome.db import tenancy
from oikonome.engine import links

from .lock_order_util import tenant_of
from .util import make_db, write_config


def _source(conn, item_id, acct_id):
    conn.execute(
        "INSERT INTO items (id, aggregator, institution_name) "
        "VALUES (%s,'manual',%s) ON CONFLICT (tenant_id, id) DO NOTHING",
        (item_id, item_id))
    conn.execute(
        "INSERT INTO accounts (id, item_id, name, type, subtype, mask, "
        "balance_current, updated_at) "
        "VALUES (%s,%s,%s,'credit','credit card','4321',80,now())",
        (acct_id, item_id, acct_id))


class _PauseAfterFirstRank:
    """The reorder's connection, stopping once after its first rank write
    until the other press has either finished or queued behind it."""

    def __init__(self, conn, other_press):
        self._conn, self._other, self._done = conn, other_press, False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def execute(self, sql, *a, **kw):
        cur = self._conn.execute(sql, *a, **kw)
        if not self._done and sql.lstrip().upper().startswith(
                "UPDATE ACCOUNT_LINKS"):
            self._done = True
            self._other()
        return cur


class TwoReordersAtOnce(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        for n in ("a", "b", "c"):
            _source(self.conn, f"it-{n}", f"acct-{n}")
        self.gid = links.create(self.conn, ["acct-a", "acct-b", "acct-c"])
        self.other = tenancy.tenant_connect(tenant_of(self.conn))

    def tearDown(self):
        self.other.close()
        self.conn.close()

    def _ranks(self):
        return {r["account_id"]: r["home_rank"] for r in self.conn.execute(
            "SELECT account_id, home_rank FROM account_links "
            "WHERE group_id = %s::uuid", (self.gid,)).fetchall()}

    def test_overlapping_reorders_end_as_one_of_the_two(self):
        mine = ["acct-a", "acct-c", "acct-b"]
        theirs = ["acct-b", "acct-c", "acct-a"]
        pid = self.other.execute(
            "SELECT pg_backend_pid() AS p").fetchone()["p"]
        state = {}

        def press_theirs():
            t = threading.Thread(target=lambda: links.reorder(
                self.other, self.gid, theirs))
            t.start()
            state["t"] = t
            admin = tenancy.admin_connect()
            try:
                end = time.monotonic() + 10
                while t.is_alive() and time.monotonic() < end:
                    if admin.execute(
                            "SELECT 1 FROM pg_locks WHERE pid = %s "
                            "AND NOT granted", (pid,)).fetchone():
                        break
                    time.sleep(0.02)
            finally:
                admin.close()

        links.reorder(_PauseAfterFirstRank(self.conn, press_theirs),
                      self.gid, mine)
        state["t"].join(30)
        self.assertFalse(state["t"].is_alive())
        ranks = self._ranks()
        order = sorted(ranks, key=ranks.get)
        self.assertEqual(sorted(ranks.values()), [0, 1, 2], ranks)
        self.assertIn(order, (mine, theirs), ranks)

    def test_a_stored_tie_elects_one_primary_in_sql_and_in_the_app(self):
        # an archive can carry two members on one rank; the later-created
        # member has the lower id, so a tie read in creation order picks
        # the other one
        _source(self.conn, "it-z", "acct-z")
        _source(self.conn, "it-0", "acct-0")
        gid = links.create(self.conn, ["acct-z", "acct-0"])
        self.conn.execute(
            "UPDATE account_links SET home_rank = 0 WHERE group_id = %s::uuid",
            (gid,))
        links.set_shadow_scope(self.conn)
        sql_shadows = set(filter(None, self.conn.execute(
            "SELECT current_setting('app.shadow_ids') AS s"
        ).fetchone()["s"].split(",")))
        app_primary = next(
            m["account_id"] for g in links.groups(self.conn)
            if g["group_id"] == gid for m in g["members"] if m["primary"])
        self.assertEqual(app_primary, "acct-0")
        self.assertNotIn("acct-0", sql_shadows)
        self.assertIn("acct-z", sql_shadows)
        self.assertIn("acct-z", links.shadow_ids(self.conn))
        self.assertNotIn("acct-0", links.shadow_ids(self.conn))


if __name__ == "__main__":
    unittest.main()
