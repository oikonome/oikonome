"""A bank gone at Plaid can be reconnected at the institution cap, and the
connection it replaces is counted the way the nightly pass counts one it
finds gone: free up to the cap inside the hold window, and holding its
place past that. Counted as a relink, which never holds a place, a bank
that dies again and again would mint a new billed Item every time."""
import os
import unittest
import uuid
from unittest import mock

from starlette.testclient import TestClient

from oikonome.db import tenancy
from oikonome.jobs import worker
from oikonome.sync import base as sync_base
from oikonome.sync import plaid
from oikonome.web import pages

from .test_plaid_link_pages import _patch_client
from .util import _ensure_db, write_config

ASK = {"accept": "application/json"}


def _not_found(_client, _token):
    raise plaid.PlaidError({"error_code": "ITEM_NOT_FOUND"}, 400)


def _down(_client, _token):
    raise plaid.PlaidError({"error_code": "INTERNAL_SERVER_ERROR"}, 500)


class GoneBankReconnectTests(unittest.TestCase):
    def setUp(self):
        _ensure_db()
        # the instance's own keys: an Item on the household's own is not
        # the instance's bill and is never held against the cap
        for p in (mock.patch.dict(os.environ, {
                      "OIKONOME_DEV": "1",
                      "OIKONOME_PLAID_CLIENT_ID": "cid"}),
                  mock.patch.object(sync_base, "institution_cap",
                                    lambda conn=None: 1),
                  mock.patch.object(worker, "queue_first_sync",
                                    lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        import oikonome.web.app as appmod
        from oikonome.web import security
        appmod.DEV_MODE = True
        security._limiter._hits.clear()
        pages._PLAID_LINK.clear()
        self.client = TestClient(appmod.app)
        self.client.post("/api/signup", data={
            "email": f"gone-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        self.tid = self.client.get("/api/me").json()["tenant_id"]
        self.conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(self.conn.close)
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        self.n = 0

    def _link(self, replacing: str = "", remove=_not_found):
        """One bank link through the web door: the new Item's id, or None
        when the start was refused."""
        self.n += 1
        item, token = f"pl-{self.tid}-{self.n}", f"lt-{uuid.uuid4().hex}"
        state = {"link_token": token, "item_id": item}
        with _patch_client(state), \
                mock.patch.object(plaid.Client, "remove_item", remove):
            r = self.client.post(
                "/accounts/plaid/link", headers=ASK,
                data={"replace_item_id": replacing} if replacing else {})
            if r.status_code != 200:
                self.assertEqual(r.status_code, 400, r.text)
                self.assertNotIn("create_body", state)
                return None
            state["link_done"] = True
            s = self.client.get(f"/accounts/plaid/link/{token}/status").json()
        self.assertEqual((s["done"], s["kind"]), (True, "add"), s)
        return item

    def _dies(self, item: str) -> str:
        self.conn.execute("UPDATE items SET status='error:ITEM_NOT_FOUND' "
                          "WHERE id=%s", (item,))
        return item

    def _reason(self, item: str):
        return self.conn.execute(
            "SELECT removed_reason FROM plaid_item_ledger WHERE item_id=%s",
            (item,)).fetchone()["removed_reason"]

    def test_one_death_is_replaced_at_the_cap_and_the_next_holds_its_place(self):
        first = self._link()
        second = self._link(self._dies(first))
        self.assertIsNotNone(second)
        self.assertEqual(self._reason(first), "plaid-gone")
        self.assertEqual(sync_base.institutions_held(self.conn), 1)
        # past one full set of replacements inside the window, the door
        # answers as it does once the nightly pass has archived the bank
        self.assertIsNone(self._link(self._dies(second)))
        self.conn.execute("UPDATE items SET status='archived', "
                          "archived_reason='plaid-gone' WHERE id=%s", (second,))
        plaid.stamp_ledger_removed(second, "plaid-gone")
        self.assertIsNone(self._link())

    def test_a_bank_that_dies_while_its_place_is_spent_is_refused_at_the_exchange(self):
        """The start and the exchange count the place the same way: a start
        accepted on stale figures is still refused where the Item is kept."""
        second = self._dies(self._link(self._dies(self._link())))
        with mock.patch.object(plaid, "place_freed", lambda c, i: 1):
            token = f"lt-{uuid.uuid4().hex}"
            state = {"link_token": token, "item_id": f"pl-{token}"}
            with _patch_client(state):
                r = self.client.post("/accounts/plaid/link", headers=ASK,
                                     data={"replace_item_id": second})
                self.assertEqual(r.status_code, 200, r.text)
        state["link_done"] = True
        with _patch_client(state), \
                mock.patch.object(plaid.Client, "remove_item",
                                  lambda c, t: {}):
            self.client.get(f"/accounts/plaid/link/{token}/status")
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM items WHERE id=%s", (f"pl-{token}",)).fetchone())

    def test_a_release_that_fails_still_records_the_bank_as_gone(self):
        first = self._link()
        self.assertIsNotNone(self._link(self._dies(first), remove=_down))
        self.assertEqual(self._reason(first), "plaid-gone")

    def test_a_settle_that_breaks_still_records_the_bank_as_gone(self):
        first = self._link()
        with mock.patch.object(sync_base, "disconnect_item",
                               side_effect=RuntimeError("lost")):
            self.assertIsNotNone(self._link(self._dies(first)))
        self.assertEqual(self._reason(first), "plaid-gone")


if __name__ == "__main__":
    unittest.main()
