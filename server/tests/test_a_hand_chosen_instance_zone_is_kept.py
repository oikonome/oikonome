"""An owner who chooses "follow the instance" for the household's time
zone keeps that choice.

A hosted client adopts its device's zone, unasked, while the household
has no zone of its own. Choosing the instance's zone by hand looks the
same in storage (no zone), so without a mark of its own the next open of
a browser or the phone would adopt the device's zone again and silently
undo the choice. The mark is stored, /api/me tells the clients, and an
adoption sent anyway (an older client) is refused. Choosing a zone by
hand clears it.
"""

import os
import unittest
import uuid

from fastapi.testclient import TestClient

from .util import _ensure_db

PW = "correct-horse-battery"


class AHandChosenInstanceZoneIsKept(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.c = TestClient(self.app)
        r = self.c.post("/api/signup", data={
            "email": f"tz-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        self.assertEqual(r.status_code, 200, r.text)

    def _adopt(self, zone):
        return self.c.post("/api/settings", json={
            "timezone": zone, "timezone_adopted": True})

    def test_a_household_that_never_chose_adopts_the_device_zone(self):
        self.assertFalse(self.c.get("/api/me").json()["timezone_declined"])
        r = self._adopt("Europe/Paris")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get("/api/me").json()["timezone"],
                         "Europe/Paris")

    def test_following_the_instance_by_hand_is_not_undone(self):
        self._adopt("Europe/Paris")
        r = self.c.post("/api/settings", json={"timezone": ""})
        self.assertEqual(r.status_code, 200, r.text)
        me = self.c.get("/api/me").json()
        self.assertEqual(me["timezone_source"], "instance")
        self.assertTrue(me["timezone_declined"])
        # the next open of a client too old to read the mark
        r = self._adopt("Asia/Tokyo")
        self.assertEqual(r.status_code, 409, r.text)
        me = self.c.get("/api/me").json()
        self.assertEqual(me["timezone_source"], "instance")
        self.assertTrue(me["timezone_declined"])

    def test_choosing_a_zone_by_hand_clears_the_mark(self):
        self.c.post("/api/settings", json={"timezone": ""})
        self.c.post("/api/settings", json={"timezone": "America/Denver"})
        me = self.c.get("/api/me").json()
        self.assertFalse(me["timezone_declined"])
        self.assertEqual(me["timezone"], "America/Denver")


if __name__ == "__main__":
    unittest.main()
