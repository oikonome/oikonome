"""The worker says, where a script outside the process can read it, what it
is in the middle of.

A restart of the instance decided from the host has to know whether the
nightly run is in flight, whether the email sweep is half-way through a
household, and whether the host is running a console command. Those facts
used to live in counters inside the worker. They are now also a key with a
short lifetime, refreshed from a thread of the worker's own for as long as
the work lasts: a queued job could not do it, since the queue is what is
occupied. A worker that dies stops refreshing, and the key lapses.
"""

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from oikonome.jobs import worker


class _Redis:
    """Records what the publisher writes."""

    def __init__(self):
        self.sets = []
        self.wrote = threading.Event()

    def set(self, name, value, ex=None):
        self.sets.append((name, value, ex))
        self.wrote.set()


class WorkerPublishesWhatItIsBusyWithTests(unittest.TestCase):

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        env = mock.patch.dict(os.environ, {"OIKONOME_STATE_DIR": self.td.name})
        env.start()
        self.addCleanup(env.stop)
        # restores and folder imports are read from the shared test
        # database, where other modules' households live; their own tests
        # are in test_worker_publishes_imports_restores_and_bank_links
        db = mock.patch.object(worker, "_busy_in_database", lambda: None)
        db.start()
        self.addCleanup(db.stop)

    def _published(self):
        r = _Redis()
        return worker._publish_busy(r), r.sets

    def test_an_idle_worker_publishes_nothing(self):
        why, sets = self._published()
        self.assertIsNone(why)
        self.assertEqual(sets, [])

    def test_a_nightly_run_is_published_with_a_lifetime(self):
        with mock.patch.object(worker, "_NIGHTLY_RUNS", 1):
            why, sets = self._published()
        self.assertEqual(why, "nightly")
        self.assertEqual(sets, [("ops:busy", "nightly", 120)])

    def test_a_nightly_step_outliving_its_run_is_still_published(self):
        with mock.patch.object(worker, "_step_threads_running", lambda: 1):
            why, _ = self._published()
        self.assertEqual(why, "nightly")

    def test_an_email_sweep_mid_send_is_published(self):
        with mock.patch.object(worker, "_email_threads_running", lambda: 1):
            why, sets = self._published()
        self.assertEqual(why, "email")
        self.assertEqual(sets, [("ops:busy", "email", 120)])

    def test_a_console_command_on_the_host_is_published(self):
        res = Path(self.td.name) / "ops" / "cmd-results"
        res.mkdir(parents=True)
        (res / "cmd-1.json").write_text(json.dumps({
            "id": "cmd-1", "cmd": "upgrade", "state": "running",
            "started": int(time.time()) - 60}))
        why, sets = self._published()
        self.assertEqual(why, "host-command")
        self.assertEqual(sets, [("ops:busy", "host-command", 120)])

    def test_a_queued_console_command_is_published(self):
        cmd = Path(self.td.name) / "cmd"
        cmd.mkdir()
        (cmd / "command-requested").write_text("x")
        self.assertEqual(self._published()[0], "host-command")

    def test_the_lifetime_outlasts_several_missed_refreshes(self):
        """One slow tick must not let the key lapse under running work."""
        self.assertGreaterEqual(worker.OPS_BUSY_TTL_S,
                                4 * worker.OPS_BUSY_EVERY_S)

    def test_the_publisher_thread_refreshes_while_the_work_lasts(self):
        r, stop = _Redis(), threading.Event()
        with mock.patch.object(worker, "_busy_client", lambda: r), \
             mock.patch.object(worker, "OPS_BUSY_EVERY_S", 0.02), \
             mock.patch.object(worker, "_email_threads_running", lambda: 1):
            t = threading.Thread(target=worker._busy_publisher, args=(stop,),
                                 daemon=True)
            t.start()
            deadline = time.monotonic() + 5
            while len(r.sets) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            stop.set()
            worker._BUSY_WAKE.set()
            t.join(5)
        self.assertGreaterEqual(len(r.sets), 3)
        self.assertFalse(t.is_alive())

    def test_starting_work_is_published_without_waiting_for_the_tick(self):
        r, stop = _Redis(), threading.Event()
        with mock.patch.object(worker, "_busy_client", lambda: r), \
             mock.patch.object(worker, "OPS_BUSY_EVERY_S", 60.0), \
             mock.patch.object(worker, "_sweep", lambda *a, **k: (
                 r.wrote.wait(5), "swept")[1]):
            t = threading.Thread(target=worker._busy_publisher, args=(stop,),
                                 daemon=True)
            t.start()
            time.sleep(0.1)           # the first, idle tick has passed
            self.assertEqual(r.sets, [])
            out = worker._counted_email_sweep()
            stop.set()
            worker._BUSY_WAKE.set()
            t.join(5)
        self.assertEqual(out, "swept")
        self.assertEqual(r.sets[0], ("ops:busy", "email", 120))

    def test_work_starting_while_a_pass_is_under_way_is_not_lost(self):
        """The start lands after this pass has read "idle" and before the
        publisher waits. The next pass must publish it at once, not one
        whole interval later."""
        r, stop = _Redis(), threading.Event()
        working, passes = [], []

        def publish(client):
            passes.append(1)
            if len(passes) == 1:
                # idle was read; now the work starts and raises the flag
                working.append("email")
                worker._BUSY_WAKE.set()
                return
            if working:
                client.set(worker.OPS_BUSY_KEY, working[0],
                           ex=worker.OPS_BUSY_TTL_S)

        with mock.patch.object(worker, "_busy_client", lambda: r), \
             mock.patch.object(worker, "OPS_BUSY_EVERY_S", 60.0), \
             mock.patch.object(worker, "_publish_busy", publish):
            t = threading.Thread(target=worker._busy_publisher, args=(stop,),
                                 daemon=True)
            t.start()
            published = r.wrote.wait(5)
            stop.set()
            worker._BUSY_WAKE.set()
            t.join(5)
        self.assertTrue(published)
        self.assertEqual(r.sets[0], ("ops:busy", "email", 120))

    def test_a_start_between_the_wait_and_the_next_pass_is_not_lost(self):
        """The start lands just as the wait returns. Whatever is done to
        the flag afterwards, the pass that follows must publish it."""
        r, stop = _Redis(), threading.Event()
        working = []

        class Wake(threading.Event):
            def wait(self, timeout=None):
                if not working and not stop.is_set():
                    working.append("nightly")     # starts as the wait ends
                    self.set()
                    return True
                return super().wait(timeout)

        def publish(client):
            if working:
                client.set(worker.OPS_BUSY_KEY, working[0],
                           ex=worker.OPS_BUSY_TTL_S)

        with mock.patch.object(worker, "_busy_client", lambda: r), \
             mock.patch.object(worker, "OPS_BUSY_EVERY_S", 60.0), \
             mock.patch.object(worker, "_BUSY_WAKE", Wake()), \
             mock.patch.object(worker, "_publish_busy", publish):
            t = threading.Thread(target=worker._busy_publisher, args=(stop,),
                                 daemon=True)
            t.start()
            published = r.wrote.wait(5)
            stop.set()
            worker._BUSY_WAKE.set()
            t.join(5)
        self.assertTrue(published)
        self.assertEqual(r.sets[0], ("ops:busy", "nightly", 120))

    def test_a_store_that_is_down_does_not_end_the_publisher(self):
        calls, stop = [], threading.Event()

        def client():
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("down")
            stop.set()
            return _Redis()

        with mock.patch.object(worker, "_busy_client", client), \
             mock.patch.object(worker, "OPS_BUSY_EVERY_S", 0.01):
            t = threading.Thread(target=worker._busy_publisher, args=(stop,),
                                 daemon=True)
            t.start()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 3)

    def test_the_publisher_starts_once_per_process(self):
        started = []
        with mock.patch.object(worker, "_BUSY_PUBLISHER_STARTED",
                               threading.Lock()), \
             mock.patch.object(worker.threading, "Thread") as th:
            th.return_value.start.side_effect = lambda: started.append(1)
            self.assertTrue(worker._start_busy_publisher())
            self.assertFalse(worker._start_busy_publisher())
        self.assertEqual(started, [1])
        self.assertEqual(th.call_args.kwargs["target"],
                         worker._busy_publisher)


if __name__ == "__main__":
    unittest.main()
