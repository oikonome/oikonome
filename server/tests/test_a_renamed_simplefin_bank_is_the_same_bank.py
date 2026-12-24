"""A SimpleFIN bank the bridge respells is still the same bank.

The bridge names each bank in every reply and can change the spelling, or
leave the name out and send only a web address. The per-bank connection is
filed under that name, so read by name alone a respelled bank looked new:
one the owner had disconnected resumed by itself, and one deleted with its
history had its accounts and transactions written again.
"""

import datetime as dt
import json
import unittest

import httpx

from oikonome.sync import base, simplefin

from .util import make_db, write_config

OLD = {"name": "Demo Bank"}
NEW = {"name": "Demo Bank, N.A.", "domain": "demo.example"}
OTHER = {"name": "Second Bank"}
BRIDGE = "sfin-main"
CHILD = f"{BRIDGE}:demo-bank"


class RenamedBank(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.starts = []
        self._pull(a=OLD, b=OLD, other=OTHER)

    def tearDown(self):
        self.conn.close()

    def _pull(self, **orgs):
        """One routine pull; each account has a row of its own that no
        earlier pull carried."""
        n = len(self.starts)
        day = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)
        payload = {"accounts": [
            {"id": aid, "name": f"Account {aid}", "balance": "10.00",
             "org": org, "transactions": [
                 {"id": f"t{n}", "posted": int(day.timestamp()),
                  "amount": "-5.00", "description": "SHOP"}]}
            for aid, org in orgs.items()]}

        def handler(request):
            self.starts.append(request.url.params.get("start-date"))
            return httpx.Response(200, text=json.dumps(payload))
        self.starts.append(None)
        before = len(self.starts)
        simplefin.sync(self.conn, BRIDGE, "https://u:p@bridge.test/simplefin",
                       since=dt.date.today() - dt.timedelta(days=30),
                       transport=httpx.MockTransport(handler))
        return len(self.starts) - before

    def _banks(self):
        return {r["id"]: r["status"] for r in self.conn.execute(
            "SELECT id, status FROM items "
            "WHERE aggregator='simplefin-org'")}

    def _rows(self, aid):
        return self.conn.execute(
            "SELECT count(*) AS n FROM transactions WHERE account_id=%s",
            (aid,)).fetchone()["n"]

    def _home(self, aid):
        r = self.conn.execute("SELECT item_id FROM accounts WHERE id=%s",
                              (aid,)).fetchone()
        return r and r["item_id"]

    def test_a_disconnected_bank_stays_disconnected(self):
        base.disconnect_item(self.conn, CHILD)
        rows, banks = self._rows("a"), self._banks()
        for spelled in (NEW, {"domain": "demo.example"}, {}):
            with self.subTest(org=spelled):
                # an account the bank opened since comes with it
                fetches = self._pull(a=spelled, b=spelled, other=OTHER,
                                     **({"new": spelled} if spelled else {}))
                self.assertEqual(fetches, 1, "no deep pull for a bank "
                                             "that is not coming back")
                self.assertEqual(self._banks(), banks)
                self.assertEqual(self._rows("a"), rows)
                self.assertIsNone(self._home("new"))
        self.assertGreater(self._rows("other"), 1)

    def test_a_deleted_bank_stays_deleted(self):
        base.disconnect_item(self.conn, CHILD)
        base.purge_item_accounts(self.conn, CHILD)
        banks = self._banks()
        self._pull(a=NEW, b=NEW, new=NEW, other=OTHER)
        self.assertEqual(self._banks(), banks)
        for aid in ("a", "b", "new"):
            self.assertIsNone(self._home(aid))

    def test_a_deleted_bank_added_again_starts_fresh(self):
        """The bridge gives a bank added to it again new account ids."""
        def delete(child):
            base.disconnect_item(self.conn, child)
            base.purge_item_accounts(self.conn, child)
        delete(CHILD)
        # still only listed, then taken off and added again
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertIsNone(self._home("a"))
        self._pull(other=OTHER)
        self._pull(a2=OLD, b2=OLD, other=OTHER)
        again = self._home("a2")
        self.assertEqual(self._banks()[again], "ok")
        self.assertEqual(self._home("b2"), again)
        self.assertEqual(self._pull(a2=OLD, b2=OLD, c2=OLD, other=OTHER), 2)
        self.assertEqual(self._home("c2"), again)
        # the old ids stay out, beside it or alone
        self._pull(a=OLD, a2=OLD, other=OTHER)
        self._pull(a=OLD, other=OTHER)
        self.assertIsNone(self._home("a"))
        # and once more
        delete(again)
        self._pull(a2=OLD, b2=OLD, other=OTHER)
        self.assertIsNone(self._home("a2"))
        self._pull(a3=OLD, other=OTHER)
        self.assertEqual(self._banks()[self._home("a3")], "ok")

    def test_an_account_opened_after_the_deletion_stays_out_alone(self):
        base.disconnect_item(self.conn, CHILD)
        base.purge_item_accounts(self.conn, CHILD)
        banks = self._banks()
        self._pull(a=OLD, b=OLD, late=OLD, other=OTHER)
        self.assertIsNone(self._home("late"), "it came with the old ones")
        self._pull(late=OLD, other=OTHER)
        self.assertIsNone(self._home("late"))
        self.assertEqual(self._banks(), banks)
        # an id never sent beside them is still the bank added again
        self._pull(fresh=OLD, other=OTHER)
        self.assertIsNotNone(self._home("fresh"))

    def _delete(self, child):
        base.disconnect_item(self.conn, child)
        base.purge_item_accounts(self.conn, child)

    def _kept_out(self):
        return [b["id"] for b in simplefin.kept_out_banks(self.conn)]

    def test_a_deleted_bank_still_sent_is_said_and_can_be_added_back(self):
        self._delete(CHILD)
        self.assertEqual(self._kept_out(), [], "not sent since")
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertEqual(simplefin.kept_out_banks(self.conn),
                         [{"id": CHILD, "institution_name": "Demo Bank"}])
        self._pull(other=OTHER)
        self.assertEqual(self._kept_out(), [], "no longer sent")
        # one listed first beside the old ids is kept out with them
        self._pull(a=OLD, b=OLD, a2=OLD, other=OTHER)
        self.assertIsNone(self._home("a2"))
        self.assertTrue(simplefin.add_back(self.conn, CHILD))
        self.assertEqual(self._kept_out(), [])
        self.assertFalse(simplefin.add_back(self.conn, CHILD), "asked twice")
        self.assertEqual(self._pull(a=OLD, b=OLD, a2=OLD, other=OTHER), 2,
                         "its history comes with it")
        homes = {self._home(i) for i in ("a", "b", "a2")}
        self.assertEqual(len(homes), 1)
        self.assertEqual(self._banks()[homes.pop()], "ok")
        self.assertEqual(self._kept_out(), [])

    def test_a_bank_added_back_can_be_deleted_and_added_back_again(self):
        for _ in range(3):
            self._delete(self._home("a"))
            self._pull(a=OLD, b=OLD, other=OTHER)
            self.assertIsNone(self._home("a"))
            self.assertEqual(len(self._kept_out()), 1)
            self.assertTrue(simplefin.add_back(self.conn,
                                               self._kept_out()[0]))
            self._pull(a=OLD, b=OLD, other=OTHER)
            self.assertIsNotNone(self._home("a"))

    def test_adding_one_deletion_back_is_not_undone_by_another(self):
        """The same bank deleted twice, both sets of ids still sent."""
        self._delete(CHILD)
        self._pull(other=OTHER)
        self._pull(a2=OLD, other=OTHER)
        self._delete(self._home("a2"))
        self._pull(a=OLD, a2=OLD, other=OTHER)
        self.assertEqual(len(self._kept_out()), 2)
        simplefin.add_back(self.conn, CHILD)
        self._pull(a=OLD, a2=OLD, other=OTHER)
        self.assertIsNotNone(self._home("a"))
        self.assertIsNone(self._home("a2"))

    def test_an_account_a_new_link_took_over_is_neither_said_nor_back(self):
        self._delete(CHILD)
        base.upsert_item(self.conn, "link", "plaid", "Demo Bank", "tok")
        base.upsert_accounts(self.conn, "link", [base.Account(
            id="new-b", name="Everyday", type="depository",
            balance_current=10.0)])
        self.conn.execute(
            "INSERT INTO account_adoptions (account_id, old_account_id,"
            " item_id) VALUES ('new-b', 'b', 'link')")
        self._pull(b=OLD, other=OTHER)
        self.assertEqual(self._kept_out(), [])
        self.assertFalse(simplefin.add_back(self.conn, CHILD))
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertEqual(self._kept_out(), [CHILD])
        simplefin.add_back(self.conn, CHILD)
        for _ in range(2):
            self._pull(a=OLD, b=OLD, late=OLD, other=OTHER)
            self.assertIsNotNone(self._home("a"))
            self.assertIsNone(self._home("b"))
            self.assertEqual(self._home("late"), self._home("a"))
            self.assertEqual(self._kept_out(), [])

    def test_a_disconnected_bank_or_bridge_has_no_line(self):
        base.disconnect_item(self.conn, CHILD)
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertEqual(self._kept_out(), [], "its history is still here")
        base.purge_item_accounts(self.conn, CHILD)
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertEqual(self._kept_out(), [CHILD])
        base.disconnect_item(self.conn, BRIDGE)
        self.assertEqual(self._kept_out(), [])

    def test_a_bank_deleted_by_an_older_version_is_told_apart_too(self):
        base.disconnect_item(self.conn, CHILD)
        base.purge_item_accounts(self.conn, CHILD)
        self.conn.execute("UPDATE items SET raw='{}' WHERE id=%s", (CHILD,))
        self._pull(a=OLD, b=OLD, other=OTHER)
        self.assertIsNone(self._home("a"))
        self._pull(a=NEW, b=NEW, other=OTHER)
        self.assertIsNone(self._home("a"))
        self._pull(a2=OLD, other=OTHER)
        self.assertIsNotNone(self._home("a2"))

    def test_a_disconnected_bank_is_not_brought_back_by_a_new_id(self):
        base.disconnect_item(self.conn, CHILD)
        self._pull(a2=OLD, other=OTHER)
        self.assertIsNone(self._home("a2"))

    def test_one_deleted_account_of_a_disconnected_bank_stays_deleted(self):
        base.disconnect_item(self.conn, CHILD)
        base.purge_account_data(self.conn, "a")
        self._pull(a=NEW, other=OTHER)
        self.assertIsNone(self._home("a"))

    def test_a_bank_a_new_link_took_over_stays_out(self):
        """The new link keeps the accounts under ids of its own; the
        bridge's id is only on the record of the move."""
        from oikonome.sync import adopt
        base.disconnect_item(self.conn, CHILD)
        base.upsert_item(self.conn, "link", "plaid", "Demo Bank", "tok")
        for old in ("a", "b"):
            base.upsert_accounts(self.conn, "link", [base.Account(
                id=f"new-{old}", name="Everyday", type="depository",
                balance_current=10.0)])
            self.conn.execute("DELETE FROM accounts WHERE id=%s", (old,))
            self.conn.execute(
                "INSERT INTO account_adoptions (account_id, old_account_id,"
                " item_id) VALUES (%s,%s,'link')", (f"new-{old}", old))
        banks = self._banks()
        # one the owner had disconnected first carries no mark of it
        for reason in (adopt.DONOR_RETIRED, None):
            self.conn.execute("UPDATE items SET archived_reason=%s "
                              "WHERE id=%s", (reason, CHILD))
            for spelled in (OLD, NEW, {}):
                with self.subTest(org=spelled, reason=reason):
                    self._pull(a=spelled, b=spelled, other=OTHER)
                    self.assertEqual(self._banks(), banks)
                    self.assertIsNone(self._home("a"))
                    self.assertIsNone(self._home("b"))

    def test_a_live_bank_keeps_its_connection_and_shows_its_new_name(self):
        self._pull(a=NEW, b=NEW, new=NEW, other=OTHER)
        self.assertEqual(self._banks(), {CHILD: "ok",
                                         f"{BRIDGE}:second-bank": "ok"})
        self.assertEqual({self._home(i) for i in ("a", "b", "new")}, {CHILD})
        self.assertEqual(self.conn.execute(
            "SELECT institution_name AS n FROM items WHERE id=%s",
            (CHILD,)).fetchone()["n"], NEW["name"])

    def test_banks_first_sent_without_names_part_once_named(self):
        self._pull(x={}, y={})
        self.assertEqual(self._home("x"), self._home("y"))
        self._pull(x={"name": "North Bank"}, y={"name": "South Bank"})
        self.assertEqual(self._home("x"), f"{BRIDGE}:north-bank")
        self.assertEqual(self._home("y"), f"{BRIDGE}:south-bank")

    def test_a_reconnected_bank_comes_back_under_its_new_name(self):
        from oikonome.web import setup
        base.disconnect_item(self.conn, CHILD)
        day = int(dt.datetime.now(dt.timezone.utc).timestamp()) - 86400
        payload = {"accounts": [
            {"id": "a", "name": "Account a", "org": NEW, "transactions": [
                {"id": "back", "posted": day, "amount": "-5.00"}]}]}
        self.assertTrue(setup.reconnect_bank(
            self.conn, CHILD, transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=json.dumps(payload))))
            ["ok"])
        self.assertEqual(self._banks()[CHILD], "ok")
        self.assertEqual(self._home("a"), CHILD)


if __name__ == "__main__":
    unittest.main()
