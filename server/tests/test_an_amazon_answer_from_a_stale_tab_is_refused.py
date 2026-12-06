"""An Amazon account's answer from a stale tab never saves over another.

An Amazon account's answer has two halves, the person and the day it
starts, and every save replaces both. A tab (or a phone's cached list)
fills in the half it is not editing from what it showed, so a save made
from a list that changed since would silently undo the other half. Each
listed account therefore carries a version, read from the answer as kept;
a save or dry run sent with a version the answer no longer has is refused
409 with words and changes nothing. A save sent without one (an older
client) is not checked.
"""

from __future__ import annotations

from .test_amazon_accounts_and_refunds_by_person import (_Household, _list,
                                                          _name, _order)
from .util import add_txn


class AStaleAmazonAnswer(_Household):
    def setUp(self):
        super().setUp()
        t = add_txn(self.conn, self.last, 30.0, "INVENTED BAZAAR")
        _order(self.conn, "o-1", "amz-one", self.last, 30.0, t)

    def _row(self):
        return {r["account"]: r for r in
                _list(self.c)["amazon_accounts"]}["amz-one"]

    def test_a_save_from_a_list_that_changed_since_is_refused(self):
        seen = self._row()
        self.assertTrue(seen["version"])
        # another tab names the account with a start day
        r = _name(self.c, "amz-one", self.sam, starts="2025-03-01",
                  version=seen["version"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["version"])
        self.assertEqual(r.json()["version"], self._row()["version"])
        # the stale tab, still showing no answer, picks Alex
        stale = _name(self.c, "amz-one", self.alex, starts=None,
                      version=seen["version"])
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIn("reload", stale.json()["detail"])
        now = self._row()
        self.assertEqual((now["member"], now["starts"]),
                         (self.sam, "2025-03-01"))
        # a dry run from the stale list is refused the same way
        dry = _name(self.c, "amz-one", self.alex, dry_run=True,
                    version=seen["version"])
        self.assertEqual(dry.status_code, 409, dry.text)

    def test_a_save_from_the_current_list_is_taken(self):
        first = _name(self.c, "amz-one", self.sam,
                      version=self._row()["version"])
        self.assertEqual(first.status_code, 200, first.text)
        # the reply's version is what the next save sends
        r = _name(self.c, "amz-one", self.sam, starts="2025-03-01",
                  version=first.json()["version"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._row()["starts"], "2025-03-01")

    def test_a_save_without_a_version_is_not_checked(self):
        _name(self.c, "amz-one", self.sam, starts="2025-03-01")
        r = _name(self.c, "amz-one", self.alex)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._row()["member"], self.alex)
