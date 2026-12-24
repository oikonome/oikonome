"""A time zone given by its older name is the same zone, not UTC.

Hosts and browsers still report names such as US/Pacific, Asia/Calcutta and
Europe/Kiev. Debian ships those aliases in a package of their own, and
without it neither libc nor zoneinfo knows them: the instance's clock turns
into UTC without a word, and a household's own browser offers a zone the
settings door refuses. The image therefore carries the aliases and proves it
while it is built, and a zone that still cannot be loaded is logged.
"""

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from oikonome import localtime

DOCKERFILE = Path(__file__).resolve().parents[2] / "docker" / "Dockerfile"


class ImageCarriesTheAliases(unittest.TestCase):

    def setUp(self):
        text = re.sub(r"(?m)^\s*#.*\n", "", DOCKERFILE.read_text())
        self.server_stage = text[text.index("FROM ${python_image}"):]

    def test_the_alias_package_is_installed(self):
        self.assertRegex(self.server_stage, r"(?s)apt-get install[^&]*\btzdata-legacy\b")

    def test_the_build_stops_when_an_alias_does_not_load(self):
        m = re.search(r"RUN (python -c \"import zoneinfo.*?\")\n",
                      self.server_stage, re.S)
        self.assertIsNotNone(m, "no build-time check of the alias names")
        for name in ("US/Pacific", "Asia/Calcutta", "Europe/Kiev"):
            self.assertIn(name, m.group(1))
        self.assertGreater(m.start(), self.server_stage.index("tzdata-legacy"))


class AnUnknownInstanceZoneIsSaidOnce(unittest.TestCase):

    def test_a_zone_that_cannot_be_loaded_is_logged_once(self):
        with mock.patch.dict(os.environ, {"OIKONOME_TZ": "Nowhere/Invented"}), \
                self.assertLogs("oikonome.localtime", "WARNING") as got:
            localtime.instance_tz()
            localtime.instance_tz()
        self.assertEqual(len(got.records), 1)
        self.assertIn("Nowhere/Invented", got.output[0])

    def test_a_zone_that_loads_is_not(self):
        with mock.patch.dict(os.environ, {"OIKONOME_TZ": "Europe/Paris"}), \
                self.assertNoLogs("oikonome.localtime", "WARNING"):
            self.assertEqual(localtime.instance_tz().key, "Europe/Paris")


if __name__ == "__main__":
    unittest.main()
