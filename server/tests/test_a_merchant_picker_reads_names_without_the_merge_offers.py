"""A merchant type-ahead reads names, not the whole Merchants page.

The "merge into…" pickers on the Merchants page and the bill history ask
the catalog for a few names on each debounced keystroke. The full catalog
also builds every pending merge offer (whole-ledger aggregates over both
sides of each pair) and the recent renames, none of which a picker shows.
Asked with `picker`, the catalog answers the names it would list, cut to
the limit, and leaves the offers and the renames out.
"""

import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import merchant_merge

from .util import _ensure_db, add_txn, seed_accounts


class MerchantPickerReadsNamesWithoutTheMergeOffers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        email = f"pick-{uuid.uuid4().hex[:10]}@example.dev"
        r = cls.client.post("/api/signup",
                            data={"email": email,
                                  "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            for i in range(12):
                for d in range(1 + i % 3):
                    add_txn(conn, f"2026-08-{1 + d:02d}", 10 + i,
                            f"Quill Supply {i:02d}")
            add_txn(conn, "2026-08-04", 30, "Aardvark Books")
        finally:
            conn.close()

    def _get(self, **params):
        r = self.client.get("/api/merchants/catalog", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_picker_gets_the_names_the_catalog_lists_up_to_its_limit(self):
        full = self._get(q="quill", limit=9)
        pick = self._get(q="quill", limit=9, picker=1)
        self.assertEqual([m["display"] for m in pick["merchants"]],
                         [m["display"] for m in full["merchants"]])
        self.assertEqual(len(pick["merchants"]), 9)
        self.assertEqual({k: pick["merchants"][0][k]
                          for k in ("display", "rows", "logo")},
                         {k: full["merchants"][0][k]
                          for k in ("display", "rows", "logo")})

    def test_the_picker_builds_no_merge_offer_and_reads_no_rename(self):
        with mock.patch.object(merchant_merge, "pending",
                               side_effect=AssertionError("offers built")):
            pick = self._get(q="quill", limit=9, picker=1)
        self.assertEqual((pick["merges"], pick["recent"]), ([], []))

    def test_the_merchants_page_still_gets_its_offers(self):
        with mock.patch.object(merchant_merge, "pending",
                               return_value=[]) as pending:
            self._get(q="quill")
        pending.assert_called_once()


if __name__ == "__main__":
    unittest.main()
