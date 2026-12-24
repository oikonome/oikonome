"""'Approve all' never turns a store the household shops at into a bill.

The finder offers an envelope for any merchant charged steadily month
after month, and a general store is charged steadily because people shop
there. Approved in the same click as the rent, its spending leaves the
budgets and becomes a bill. So an envelope offer whose evidence names
general merchandise is tagged everyday shopping where the offer is read
(bills.everyday_shopping_offer — offers filed long ago included), every
bulk approve leaves it out unless the body says `include_everyday`, and
the reply names what was left. It is still approved one at a time.
A food envelope is offered on purpose and is not tagged.
"""

import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills
from oikonome.web.schemas.bills import (BillProposal, ProposalsApproveAll,
                                        ProposalsApproved)

from .util import _ensure_db, seed_accounts, write_config

STORE, GYM, POWER, GROCER = ("prop:store", "prop:gym", "prop:power",
                             "prop:grocer")


class ApproveAllLeavesEverydayShopping(unittest.TestCase):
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
        self.client = TestClient(self.app)
        self.client.post("/api/signup", data={
            "email": f"evday-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = self.client.get("/api/me").json()["tenant_id"]
        self.conn = tenancy.tenant_connect(tid)
        self.addCleanup(self.conn.close)
        seed_accounts(self.conn)
        write_config(self.conn)
        self._envelope(STORE, "BIRCH MART", "GENERAL_MERCHANDISE", 410.0)
        self._envelope(POWER, "ALDER POWER", "RENT_AND_UTILITIES", 130.0)
        self._envelope(GROCER, "PINE GROCER", "FOOD_AND_DRINK", 300.0)
        bills._insert_proposal(
            self.conn, pid=GYM, kind="add", payee="HARBOR GYM", amount=20.0,
            frequency="MONTHLY",
            next_due=dt.date.today() + dt.timedelta(days=10),
            evidence={"hits": 4, "cycle_days": 30,
                      "category": "GENERAL_MERCHANDISE"})
        self.conn.commit()
        self.all = [STORE, GYM, POWER, GROCER]

    def _envelope(self, pid, payee, category, monthly):
        bills._insert_proposal(
            self.conn, pid=pid, kind="add", payee=payee, amount=monthly,
            bill_type="envelope",
            evidence={"monthly_totals": {}, "charges_per_month": {},
                      "category": category,
                      "last_seen": dt.date.today().isoformat()})

    def _status(self, pid):
        return self.conn.execute(
            "SELECT status FROM bill_proposals WHERE id = %s",
            (pid,)).fetchone()["status"]

    def _listed(self) -> dict:
        r = self.client.get("/api/bills")
        self.assertEqual(r.status_code, 200, r.text)
        return {p["id"]: p for p in r.json()["proposals"]}

    def test_the_offer_carries_the_tag_and_its_words(self):
        got = self._listed()
        self.assertTrue(got[STORE]["everyday_shopping"])
        self.assertEqual(got[STORE]["everyday_text"],
                         "Everyday shopping — usually not a bill")
        # a bill at a shop, a utility pool, and a food envelope offered
        # on purpose are not everyday shopping
        for pid in (GYM, POWER, GROCER):
            self.assertFalse(got[pid]["everyday_shopping"], pid)
            self.assertIsNone(got[pid]["everyday_text"], pid)

    def test_an_offer_filed_before_the_tag_existed_is_tagged_too(self):
        # nothing is stored on the offer: the tag is read from the
        # evidence it has always carried, in whatever spelling
        for spelled in ("GENERAL_MERCHANDISE", "General Merchandise",
                        "general merchandise"):
            p = {"kind": "add", "bill_type": "envelope"}
            self.assertTrue(
                bills.everyday_shopping_offer(p, {"category": spelled}))
        self.assertFalse(bills.everyday_shopping_offer(
            {"kind": "add", "bill_type": "envelope"}, {}))
        self.assertFalse(bills.everyday_shopping_offer(
            {"kind": "remove", "bill_type": "envelope"},
            {"category": "GENERAL_MERCHANDISE"}))

    def test_a_bulk_approve_with_the_shown_ids_leaves_it_out(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all,
                                   "reads_left_out": True})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["approved"], 3, body)
        self.assertEqual(body["left_out"], [STORE])
        self.assertEqual(body["failed"], [])
        self.assertEqual(self._status(STORE), "pending")
        for pid in (GYM, POWER, GROCER):
            self.assertEqual(self._status(pid), "approved", pid)
        # it is still listed, for the person to decide
        self.assertIn(STORE, self._listed())

    def test_an_older_client_without_ids_leaves_it_out_too(self):
        r = self.client.post("/api/bills/proposals/approve-all")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["approved"], 3)
        self.assertEqual(r.json()["left_out"], [STORE])
        self.assertEqual(self._status(STORE), "pending")

    def test_a_client_that_does_not_read_left_out_is_told_it_stayed(self):
        # an installed older phone keeps on screen only the offers the
        # reply lists as failed: the skipped offer must be among them or
        # it vanishes from the list as if it had been approved
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["approved"], 3, body)
        self.assertEqual(body["left_out"], [STORE])
        self.assertEqual(body["failed"], [{
            "pid": STORE, "superseded": False,
            "error": "Everyday shopping, usually not a bill. "
                     "Approve it on its own."}])
        self.assertEqual(self._status(STORE), "pending")
        self.assertIn(STORE, self._listed())

    def test_a_client_that_reads_left_out_gets_it_there_alone(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all,
                                   "reads_left_out": True})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["approved"], 3, body)
        self.assertEqual(body["left_out"], [STORE])
        self.assertEqual(body["failed"], [])
        self.assertEqual(self._status(STORE), "pending")

    def test_reads_left_out_must_be_a_real_true_or_false(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all,
                                   "reads_left_out": "yes"})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self._status(GYM), "pending")

    def test_include_everyday_approves_it_with_the_rest(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all,
                                   "include_everyday": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["approved"], 4, r.json())
        self.assertEqual(r.json()["left_out"], [])
        self.assertEqual(self._status(STORE), "approved")

    def test_include_everyday_must_be_a_real_true_or_false(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": self.all,
                                   "include_everyday": "false"})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self._status(GYM), "pending")

    def test_only_what_was_shown_is_reported_as_left_out(self):
        r = self.client.post("/api/bills/proposals/approve-all",
                             json={"pids": [GYM]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["approved"], 1)
        self.assertEqual(r.json()["left_out"], [])

    def test_it_is_still_approved_one_at_a_time(self):
        r = self.client.post("/api/bills/proposal",
                             json={"pid": STORE, "action": "approve"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._status(STORE), "approved")

    def test_the_reply_and_request_shapes_name_the_new_fields(self):
        self.assertIn("left_out", ProposalsApproved.model_fields)
        self.assertIn("include_everyday", ProposalsApproveAll.model_fields)
        self.assertIn("reads_left_out", ProposalsApproveAll.model_fields)
        self.assertIn("everyday_shopping", BillProposal.model_fields)
        self.assertIn("everyday_text", BillProposal.model_fields)
        # a reply from before the field still reads (an older server)
        self.assertEqual(ProposalsApproved.model_validate(
            {"ok": True, "approved": 0, "payees": [], "failed": [],
             "notes": []}).left_out, [])


if __name__ == "__main__":
    unittest.main()
