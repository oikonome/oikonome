"""A household's zone is one choice held in two keys: a zone, or the mark
that says it follows the instance. A restore takes that choice whole from
the archive, so a destination's own pick never outlives an archive that
chose the other way and the two keys are never stored together."""
import unittest

from oikonome.engine import budget
from oikonome.sync import export, restore

from .util import make_db


def _stored(conn) -> dict:
    row = conn.execute("SELECT config FROM tenant_settings").fetchone()
    return dict(row["config"]) if row and row["config"] else {}


def _set(conn, **keys):
    with budget.config_txn(conn) as cfg:
        for k, v in keys.items():
            if v is None:
                cfg.pop(k, None)
            else:
                cfg[k] = v


class ARestoredZoneChoice(unittest.TestCase):
    def setUp(self):
        self.src = make_db()
        self.dest = make_db()
        self.addCleanup(self.src.close)
        self.addCleanup(self.dest.close)

    def test_an_archive_that_followed_the_instance_drops_the_places_zone(self):
        _set(self.src, timezone=None, timezone_declined=True)
        _set(self.dest, timezone="America/Denver", timezone_declined=None)
        restore.restore_zip(self.dest, export.build_zip(self.src))
        cfg = _stored(self.dest)
        self.assertTrue(cfg.get("timezone_declined"))
        self.assertNotIn("timezone", cfg)

    def test_an_archive_with_a_zone_drops_the_places_mark(self):
        _set(self.src, timezone="America/Chicago", timezone_declined=None)
        _set(self.dest, timezone=None, timezone_declined=True)
        restore.restore_zip(self.dest, export.build_zip(self.src))
        cfg = _stored(self.dest)
        self.assertEqual(cfg.get("timezone"), "America/Chicago")
        self.assertNotIn("timezone_declined", cfg)


if __name__ == "__main__":
    unittest.main()
