"""A setting keyed by what the household typed is data, not a credential.

The export scrub drops any settings key whose NAME looks like a credential
("secret", "token", "password", ...). Some settings are maps keyed by the
household's own words — a savings goal's name, a payee, a payer word, an
account id — so a goal called "Password manager" or a payee called
"Tokenville Shuttle Co" must keep its entry in every export, and so in
every restore: otherwise a goal's pace record restarts, and a payer's
paycheck word and a payee's cap are lost without a note. Those maps' keys
are never read as credential names; their values, and every field name in
the rest of the document, are scrubbed.
"""

import unittest

from oikonome.sync import restore
from oikonome.web.settings_exposure import export_view

HOUSEHOLD = {
    "savings_goal_state": {
        "Password manager": {"milestone": 50, "verdict": True,
                             "plan": None},
        "Crypto tokens": {"milestone": 25, "verdict": None, "plan": None},
        "Trip": {"milestone": 0, "verdict": None, "plan": None}},
    "paycheck_payers": {"secretgardenco": True, "acme": False},
    "occurrence_caps": {"Tokenville Shuttle Co": 2, "mypasswordbox": 1, "Streamly": 1},
    "dismissed_hints": {"Secret Cove Spa": {"amount": 30.0}},
    "dismissed_health": {"Password Vault Co": {"on": "2026-06-01"}},
    "advisory_fees": {"tokenbridge advisors": 0.01},
    "debt_plan": {"method": "avalanche", "extra_monthly": 50.0,
                  "debts": {"acct-token-9": {"apr": 0.2}}},
}


class HouseholdKeysPassThrough(unittest.TestCase):
    def test_household_keyed_entries_survive_the_export(self):
        out = export_view(HOUSEHOLD)
        for key, want in HOUSEHOLD.items():
            self.assertEqual(out.get(key), want, key)

    def test_a_credential_field_inside_an_entry_is_still_scrubbed(self):
        out = restore.scrub_config({"savings_goal_state": {
            "Password manager": {"milestone": 10, "api_key": "x",
                                 "plan": {"secret": "y", "saved": 1.0}}}})
        self.assertEqual(out["savings_goal_state"],
                         {"Password manager": {"milestone": 10,
                                               "plan": {"saved": 1.0}}})

    def test_credential_fields_elsewhere_are_still_scrubbed(self):
        out = restore.scrub_config({
            "smtp_password": "p", "smtp_user": "u", "plaid_secret": "s",
            "llm_api_key": "k", "demo_login": {"password": "p"},
            "llm_backends": [{"id": "a", "api_key": "k", "url": "http://h"}],
            "nested": {"token": "t", "keep": 1},
            "theme": "dark"})
        self.assertEqual(out, {"theme": "dark",
                               "llm_backends": [{"id": "a",
                                                 "url": "http://h"}],
                               "nested": {"keep": 1}})

    def test_a_restore_does_not_bring_back_a_goal_the_archive_removed(self):
        dest = {"savings_goal_state": {"Crypto tokens": {"milestone": 50},
                                       "Trip": {"milestone": 0}},
                "llm_backends": [{"id": "a", "api_key": "k"}]}
        incoming = {"savings_goal_state": {"Trip": {"milestone": 10}},
                    "llm_backends": [{"id": "a"}]}
        got = restore.carry_forward_secrets(dest, incoming)
        self.assertEqual(got["savings_goal_state"],
                         {"Trip": {"milestone": 10}})
        self.assertEqual(got["llm_backends"], [{"id": "a", "api_key": "k"}])


if __name__ == "__main__":
    unittest.main()
