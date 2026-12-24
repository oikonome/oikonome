"""A SimpleFIN reply whose text fields are not strings still syncs.

The bridge URL is the household's own, so a reply's types are whatever
that server sends. Every bank rides on one bridge token: a numeric account
name, an id given as a number, or an object where a description belongs
must cost at most that entry — never raise out of the pull for every bank
on the bridge.
"""

import json
import unittest

import httpx

from oikonome.sync import simplefin

from .util import make_db, write_config

PAYLOAD = {
    "errors": [],
    "accounts": [
        {"id": "acc-ok", "name": "Everyday Checking (1234)",
         "currency": "USD", "balance": "10.00", "org": {"name": "Demo Bank"},
         "transactions": [
             {"id": "t1", "posted": 1752537600, "amount": "-1.00",
              "description": "SAFEWAY", "payee": "Safeway"}]},
        {"id": 42, "name": 1234, "currency": 840, "balance": "5.00",
         "org": {"name": 7, "domain": ["x"]},
         "transactions": [
             {"id": 9, "posted": 1752537600, "amount": "-2.00",
              "description": {"x": 1}, "payee": 5}]},
        {"id": 43, "balance": "1.00", "transactions": []},
        {"id": True, "name": "a boolean is not an id"},
    ],
}


def _transport():
    return httpx.MockTransport(
        lambda request: httpx.Response(200, text=json.dumps(PAYLOAD)))


class MistypedFieldTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_the_pull_survives_and_keeps_every_well_formed_entry(self):
        simplefin.sync(self.conn, "sfin-demo",
                       "https://u:p@bridge.test/simplefin",
                       transport=_transport())
        names = {r["id"]: r["name"] for r in self.conn.execute(
            "SELECT id, name FROM accounts")}
        self.assertEqual(names.get("acc-ok"), "Everyday Checking (1234)")
        self.assertEqual(names.get("42"), "1234")
        self.assertEqual(names.get("43"), "43")
        self.assertNotIn("True", names)
        rows = {r["id"]: r for r in self.conn.execute(
            "SELECT id, name, merchant_name FROM transactions")}
        self.assertIn("sfin:acc-ok:t1", rows)
        self.assertEqual(rows["sfin:42:9"]["name"], "?")

    def test_well_formed_spells_numbers_as_strings_and_drops_objects(self):
        out = simplefin._well_formed(PAYLOAD)
        a = out["accounts"][1]
        self.assertEqual((a["id"], a["name"], a["currency"]),
                         ("42", "1234", "840"))
        self.assertEqual(a["org"], {"name": "7", "domain": None})
        t = a["transactions"][0]
        self.assertEqual((t["id"], t["description"], t["payee"]),
                         ("9", None, "5"))
        self.assertEqual(len(out["accounts"]), 3)


GOOD = ('{"id": "good", "posted": 1752537600, "amount": "-1.00", '
        '"description": "CORNER SHOP"}')


class BadEntryTests(unittest.TestCase):
    """One entry the ledger cannot hold, among good ones, sent as the
    text of the reply: what fails is the reading of it."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _pull(self, *rows, account="", more=""):
        body = ('{"accounts": [{"id": "acc", "name": "Everyday", '
                f'"org": {{"name": "Demo Bank"}}{account}, '
                f'"transactions": [{", ".join((*rows, GOOD))}]}}{more}]}}')
        simplefin.sync(
            self.conn, "sfin-demo", "https://u:p@bridge.test/simplefin",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, text=body)))
        rows = {r["id"]: r for r in self.conn.execute(
            "SELECT * FROM transactions WHERE starts_with(id, 'sfin:')")}
        self.assertIn("sfin:acc:good", rows)
        return rows

    def test_a_date_that_is_no_number_costs_its_row(self):
        rows = self._pull(
            '{"id": "l", "posted": [1752537600], "amount": "-1.00"}',
            '{"id": "o", "posted": {"at": 1752537600}, "amount": "-1.00"}')
        self.assertEqual(set(rows), {"sfin:acc:good"})

    def test_an_id_too_long_to_store_costs_its_entry(self):
        # random text: a repeated character would compress into the index
        import random
        rnd = random.Random(7)
        long = "".join(rnd.choices("abcdefghijklmnopqrstuvwxyz0123456789",
                                   k=6000))
        rows = self._pull(
            f'{{"id": "{long}", "posted": 1752537600, "amount": "-1.00"}}',
            more=f', {{"id": "{long}", "name": "Other"}}')
        self.assertEqual(set(rows), {"sfin:acc:good"})
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM accounts WHERE length(id) > 3000").fetchone())

    def test_a_number_no_double_holds_is_stored_as_unknown(self):
        for n in ("1e999", "-1e999", "NaN", "Infinity", "9" * 400,
                  "9" * 5000):
            with self.subTest(number=n[:12]):
                rows = self._pull(
                    f'{{"id": "odd", "posted": 1752537600, "amount": "-2.00",'
                    f' "extra": {{"score": {n}}}}}',
                    account=f', "balance": {n}')
                self.assertEqual(rows["sfin:acc:odd"]["raw"]["extra"],
                                 {"score": None})
                self.assertIsNone(self.conn.execute(
                    "SELECT balance_current AS b FROM accounts "
                    "WHERE id='acc'").fetchone()["b"])

    def test_counterparties_that_are_no_list_cost_nothing(self):
        rows = self._pull(
            '{"id": "n", "posted": 1752537600, "amount": "-1.00",'
            ' "counterparties": 1}',
            '{"id": "b", "posted": 1752537600, "amount": "-1.00",'
            ' "counterparties": true}')
        self.assertEqual(len(rows), 3)

    def test_a_record_the_database_cannot_hold_costs_its_entry(self):
        bad = {"key": '{"a\\u0000b": 1}', "surrogate": '"\\ud800"',
               "surrogate key": '{"\\udc00": 1}',
               "nested": "[" * 900 + "]" * 900}
        for what, v in bad.items():
            with self.subTest(what=what):
                rows = self._pull(
                    f'{{"id": "odd", "posted": 1752537600, "amount": "-1.00",'
                    f' "extra": {v}}}',
                    more=f', {{"id": "odd", "name": "Other", "extra": {v}}}')
                self.assertEqual(set(rows), {"sfin:acc:good"})
                self.assertIsNone(self.conn.execute(
                    "SELECT 1 FROM accounts WHERE id='odd'").fetchone())
        # a NUL in a value is dropped, never a reason to lose the row
        rows = self._pull('{"id": "nul", "posted": 1752537600, '
                          '"amount": "-1.00", "description": "A\\u0000B"}')
        self.assertIn("sfin:acc:nul", rows)

    def test_a_reply_nested_past_reading_is_a_bad_reply(self):
        with self.assertRaisesRegex(httpx.RemoteProtocolError,
                                    "not JSON"):
            simplefin.fetch(
                "https://u:p@bridge.test/simplefin",
                transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, text="[" * 200_000)))

    def test_a_place_that_is_no_coordinate_is_no_place(self):
        rows = self._pull(
            '{"id": "p", "posted": 1752537600, "amount": "-1.00",'
            ' "location": {"lat": "nan", "lon": "1e999"}}',
            '{"id": "q", "posted": 1752537600, "amount": "-1.00",'
            ' "location": {"lat": "90.5", "lon": "-120.25"}}')
        self.assertIsNone(rows["sfin:acc:p"]["location_lat"])
        self.assertIsNone(rows["sfin:acc:p"]["location_lon"])
        self.assertIsNone(rows["sfin:acc:q"]["location_lat"])
        self.assertEqual(rows["sfin:acc:q"]["location_lon"], -120.25)


if __name__ == "__main__":
    unittest.main()
