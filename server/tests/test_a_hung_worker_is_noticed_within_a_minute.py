"""A worker that stops polling is visible within a minute.

The worker writes a health key to Redis on a fixed interval and lets it
expire just after the next write is due. An operator, or a script watching
a restart, reads that key to tell a live worker from a hung one — so the
interval is how long a hung worker can pass for a live one, and the key's
name is part of what the operator is told.
"""
import unittest

from arq.constants import default_queue_name, health_check_key_suffix
from arq.worker import Worker

from oikonome.jobs import worker


class WorkerHealthInterval(unittest.TestCase):
    def test_the_health_key_is_rewritten_every_minute(self):
        self.assertEqual(worker.WorkerSettings.health_check_interval, 60)

    def test_the_library_reads_the_interval_from_the_settings(self):
        """The setting is only worth anything while the worker is built
        from these attributes under this name."""
        import inspect
        self.assertIn("health_check_interval",
                      inspect.signature(Worker.__init__).parameters)

    def test_the_health_key_keeps_the_name_the_documentation_gives(self):
        """Renaming the queue or the key would move it from under whoever
        is watching it."""
        self.assertFalse(hasattr(worker.WorkerSettings, "queue_name"))
        self.assertFalse(hasattr(worker.WorkerSettings, "health_check_key"))
        self.assertEqual(default_queue_name + health_check_key_suffix,
                         "arq:queue:health-check")


if __name__ == "__main__":
    unittest.main()
