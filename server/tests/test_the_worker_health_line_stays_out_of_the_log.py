"""Refreshing the health key every minute does not write a log line
every minute.

The job library logs "recording health: …" whenever it refreshes the key
and its counters have moved. With a one-minute interval that is a line a
minute on a busy instance, into a container log with no rotation. The
worker drops that one message at start-up and nothing else from the
library's logger.
"""
import inspect
import logging
import unittest

import arq.worker

from oikonome import logsafe
from oikonome.jobs import worker


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class WorkerHealthLine(unittest.TestCase):
    def setUp(self):
        self.logger = arq.worker.logger
        before = list(self.logger.filters)
        level = self.logger.level
        self.capture = _Capture()
        self.logger.addHandler(self.capture)
        self.logger.setLevel(logging.INFO)

        def restore():
            self.logger.removeHandler(self.capture)
            self.logger.setLevel(level)
            self.logger.filters[:] = before
        self.addCleanup(restore)

    def test_the_health_line_is_dropped_and_job_lines_pass(self):
        logsafe.quiet_worker_health()
        self.logger.info("recording health: %s", "Jan-01 j_complete=4")
        self.logger.info("%6.2fs → %s", 0.01, "abc:sync_all()")
        self.logger.warning("job failed")
        self.assertEqual(len(self.capture.lines), 2)
        self.assertFalse([line for line in self.capture.lines
                          if "recording health" in line])

    def test_installing_twice_adds_one_filter(self):
        logsafe.quiet_worker_health()
        logsafe.quiet_worker_health()
        ours = [f for f in self.logger.filters
                if isinstance(f, logsafe._HealthLine)]
        self.assertEqual(len(ours), 1)

    def test_the_library_still_logs_the_line_this_filter_names(self):
        """If the library rewords or moves the message the filter matches
        nothing, silently; this fails instead."""
        self.assertEqual(self.logger.name, "arq.worker")
        self.assertIn("logger.info('recording health: %s', info)",
                      inspect.getsource(arq.worker.Worker.record_health))

    def test_the_worker_installs_it_at_start_up(self):
        self.assertIn("logsafe.quiet_worker_health()",
                      inspect.getsource(worker._startup))


if __name__ == "__main__":
    unittest.main()
