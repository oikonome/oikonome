"""The busy key also covers the work a restart would lose that the nightly,
email and console checks do not see.

  * A restore runs on a thread of the WEB process, in one transaction: cut
    by a restart, the whole merge rolls back and the person has to upload
    the archive again. No worker counter sees it, so the worker reads it
    from the restore's own progress row.
  * A folder import's file in hand is reported as interrupted, never run
    again, when its worker goes: the person has to drop that file again.
    Read from the job's own row, which both the nudged job and the minute
    sweep keep a heartbeat on, in whichever worker runs it.
  * Finishing a bank link exchanges a single-use token; a process killed
    between the exchange and the saved row leaves the new bank to be
    handed back, so the person links it again. Counted inside the thread
    that does it, which outlives a job arq stops waiting for.
"""

import asyncio
import threading
import unittest
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine.compat import jsonb
from oikonome.jobs import worker

from .util import _ensure_db, make_db


class _Redis:
    def __init__(self):
        self.sets = []

    def set(self, name, value, ex=None):
        self.sets.append((name, value, ex))


def _published():
    r = _Redis()
    return worker._publish_busy(r), r.sets


class RestoreAndImportAreReadFromTheDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def test_a_restore_running_in_the_web_process_is_published(self):
        self.conn.execute(
            """INSERT INTO job_progress (id, state, progress)
               VALUES ('restore', 'running', %s::jsonb)""",
            (jsonb({"rows": 0}),))
        try:
            with mock.patch.object(worker, "_host_command_running",
                                   lambda base: False):
                why, sets = _published()
            self.assertEqual(why, "restore")
            self.assertEqual(sets, [("ops:busy", "restore", 120)])
        finally:
            self.conn.execute("UPDATE job_progress SET state = 'done'"
                              " WHERE id = 'restore'")

    def test_a_folder_import_with_a_live_heartbeat_is_published(self):
        self.conn.execute("UPDATE job_progress SET state = 'done'"
                          " WHERE id = 'restore'")
        self.conn.execute(
            """INSERT INTO bulk_import_jobs
                   (stage_token_hash, state, decisions, heartbeat_at)
               VALUES ('x', 'running', '[]'::jsonb, now())""")
        try:
            with mock.patch.object(worker, "_host_command_running",
                                   lambda base: False), \
                 mock.patch.object(worker, "_restore_running_anywhere",
                                   lambda admin: False):
                why, _ = _published()
            self.assertEqual(why, "bulk-import")
        finally:
            self.conn.execute("UPDATE bulk_import_jobs SET state = 'done'"
                              " WHERE stage_token_hash = 'x'")

    def test_a_database_that_does_not_answer_publishes_nothing_and_raises_nothing(self):
        def down(*a, **k):
            raise OSError("no database")
        with mock.patch.object(tenancy, "admin_connect", down), \
             mock.patch.object(worker, "_host_command_running",
                               lambda base: False):
            self.assertEqual(_published(), (None, []))


class FinishingABankLinkIsPublishedTests(unittest.TestCase):

    def test_a_link_finish_in_flight_is_published_until_it_ends(self):
        started, release = threading.Event(), threading.Event()

        def finish(*a, **k):
            started.set()
            release.wait(5)
            return "done"

        from oikonome.jobs import plaid_links
        with mock.patch.object(plaid_links, "finish_session", finish), \
             mock.patch.object(worker, "_busy_elsewhere", lambda: None):
            box = {}
            t = threading.Thread(target=lambda: box.setdefault(
                "r", asyncio.run(worker.plaid_link_finish(
                    {"redis": None}, "t", "link-x", None))))
            t.start()
            self.assertTrue(started.wait(5))
            during = _published()
            release.set()
            t.join(5)
            after = _published()
        self.assertEqual(box.get("r"), "done")
        self.assertEqual(during, ("plaid-link", [("ops:busy", "plaid-link",
                                                  120)]))
        self.assertEqual(after, (None, []))


if __name__ == "__main__":
    unittest.main()
