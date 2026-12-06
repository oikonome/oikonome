"""A restored archive's household-named maps replace the destination's.

Settings keyed by what the household typed (a goal's name, a payee, a payer
word, an account id) are data. When an archive drops an entry from one —
the household deleted the goal, unmarked the payer, removed the cap — the
restore must not bring the destination's entry back, even when its key
happens to contain a credential-shaped word. Real credentials nested in a
key the archive carries (an AI backend's key) are still carried forward.
Exercised through a real restore of an archive, the path production takes.
"""

import csv
import io
import json
import os
import unittest
import zipfile

from oikonome.engine import budget, paychecks
from oikonome.sync import restore

from .util import make_db, write_config

_T1, _T2 = paychecks.CURRENT + "a" * 40, paychecks.CURRENT + "b" * 40
_ANS = [{"answer": "primary", "acct": "acct-1", "who": "f:x"}]

# per map: (the entry the archive drops, the entry it keeps), each as
# {key: value}; credential-shaped keys wherever the map's shape allows one
MAPS = {
    "savings_goal_state": ({"Crypto tokens": {"milestone": 50}},
                           {"Trip": {"milestone": 10}}),
    "paycheck_payers": ({"secretgardenco": True}, {"acmeworks": False}),
    "paycheck_ss_withheld": ({_T1: _ANS}, {_T2: _ANS}),
    "occurrence_caps": ({"Tokenville Shuttle Co": 2}, {"Streamly": 1}),
    "dismissed_hints": ({"Secret Cove Spa": {"amount": 30.0}},
                        {"Harbor Gym": {"amount": 12.0}}),
    "dismissed_health": ({"Password Vault Co": {"on": "2026-06-01"}},
                         {"Maple Water": {"on": "2026-06-02"}}),
    "advisory_fees": ({"tokenbridge advisors": 0.01},
                      {"pinecrest wealth": 0.008}),
    "investment_basis_override": ({"TOKEN1": 1000.0}, {"AB12": 500.0}),
    "ss_estimates": ({"62": 1500.0}, {"67": 2100.0}),
}


def _settings_zip(config: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=["config"])
        w.writeheader()
        w.writerow({"config": json.dumps(config)})
        z.writestr("tenant_settings.csv", s.getvalue())
    return buf.getvalue()


class ARestoreReplacesHouseholdNamedMaps(unittest.TestCase):
    def setUp(self):
        os.environ.pop("OIKONOME_HOSTED", None)
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def test_every_household_named_map_loses_what_the_archive_dropped(self):
        self.assertEqual(
            {p[0] for p in restore._HOUSEHOLD_KEYED} - {"debt_plan"},
            set(MAPS), "a new household-keyed map needs a case here")
        backend = {"id": "a", "url": "http://models.example:11434",
                   "model": "m"}
        dest = {k: {**drop, **keep} for k, (drop, keep) in MAPS.items()}
        dest["debt_plan"] = {"method": "avalanche", "extra_monthly": 50.0,
                             "debts": {"acct-token-9": {"apr": 20.0},
                                       "acct-plain-2": {"apr": 5.0}}}
        dest["llm_backends"] = [{**backend, "api_key": "k-dest"}]
        dest["smtp_password"] = "p-dest"
        write_config(self.conn, **dest)

        archive = {k: dict(keep) for k, (_, keep) in MAPS.items()}
        archive["debt_plan"] = {"method": "avalanche", "extra_monthly": 50.0,
                                "debts": {"acct-plain-2": {"apr": 5.0}}}
        archive["llm_backends"] = [dict(backend)]
        restore.restore_zip(self.conn, _settings_zip(archive))
        cfg = budget.load_config(self.conn)

        for k, (drop, keep) in MAPS.items():
            with self.subTest(map=k):
                got = cfg.get(k) or {}
                for key in drop:
                    self.assertNotIn(key, got)
                for key, value in keep.items():
                    self.assertEqual(got.get(key), value)
        debts = cfg["debt_plan"]["debts"]
        self.assertNotIn("acct-token-9", debts)
        self.assertIn("acct-plain-2", debts)
        # credentials still ride forward onto the entry that stayed
        self.assertEqual(cfg["llm_backends"][0].get("api_key"), "k-dest")
        self.assertEqual(cfg.get("smtp_password"), "p-dest")


if __name__ == "__main__":
    unittest.main()
