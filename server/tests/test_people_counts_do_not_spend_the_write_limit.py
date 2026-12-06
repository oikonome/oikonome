"""A by-person count never spends the people write limit.

The bill form counts a pick the moment it is made, one dry run per store
the bill pays, and the rule form, the account and the Amazon pickers count
too. A dry run saves nothing, so it is charged to its own, larger hourly
budget: a household naming whose its bills are does not run the shared
write budget dry and lock every people control with "too many requests".
A save still spends the write budget.
"""

from __future__ import annotations

from oikonome.web import security

from .test_amazon_accounts_and_refunds_by_person import (_Household, _name,
                                                          _order)
from .util import add_txn


class ACountKeepsTheWriteBudget(_Household):
    def setUp(self):
        super().setUp()
        t = add_txn(self.conn, self.last, 30.0, "INVENTED BAZAAR")
        _order(self.conn, "o-1", "amz-one", self.last, 30.0, t)
        # the write budget of the test client's address, spent to its end
        key = ("people", security.rate_key("testclient"))
        for _ in range(120):
            security._dual("check", key, 120, 3600)

    def test_a_dry_run_is_answered_when_the_write_budget_is_spent(self):
        dry = _name(self.c, "amz-one", self.sam, dry_run=True)
        self.assertEqual(dry.status_code, 200, dry.text)
        rule = self.c.post("/api/people/rules", json={
            "kind": "category", "key": "Groceries", "member": self.sam,
            "dry_run": True})
        self.assertEqual(rule.status_code, 200, rule.text)

    def test_a_role_check_is_answered_when_the_write_budget_is_spent(self):
        # a role change is checked first, then saved: the check is a count
        body = {"role": "primary", "member": self.sam, "seen": "none"}
        dry = self.c.post("/api/people/roles", json={**body,
                                                     "dry_run": True})
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertFalse(dry.json()["saved"])
        r = self.c.post("/api/people/roles", json=body)
        self.assertEqual(r.status_code, 429, r.text)

    def test_a_save_still_spends_the_write_budget(self):
        r = _name(self.c, "amz-one", self.sam)
        self.assertEqual(r.status_code, 429, r.text)
