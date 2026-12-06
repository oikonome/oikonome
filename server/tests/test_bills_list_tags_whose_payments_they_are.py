"""The Bills list says beside each bill whose its payments are, the way
the Transactions list says whose a charge is: decided by the rules that
decide every charge, over the month's payments (else the bill's last
matched payment) — never by what the bill's store-rule picker says.
Every name and amount here is invented.
"""

import datetime as dt
import unittest
import unittest.mock

from oikonome.engine import people
from oikonome.engine.compat import jsonb

from .test_whose_each_charge_is import _client, _merchant, _person, _pin_today
from .util import TODAY, add_bill, add_txn, make_db, write_config


class BillsListTagsWhosePaymentsTheyAre(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = str(_person(c, "Alex"))
        self.sam = str(_person(c, "Sam"))
        self.c = _client(c)
        _pin_today(self)
        self.m = TODAY.replace(day=1)
        self.phone = str(_merchant(c, "Phone Co"))
        add_bill(c, "Phone Co", 70.0,
                 next_due=self.m.replace(day=5).isoformat())
        self._stores("Phone Co", [(self.phone, "Phone Co")])
        self.paid = self._pay(self.m.replace(day=5), 70.0)
        self.last = self._pay(self.m - dt.timedelta(days=26), 70.0)

    def _pay(self, day, amount, *, name="PHONE CO", merchant=None,
             account="card"):
        t = add_txn(self.conn, day, amount, name,
                    primary="RENT_AND_UTILITIES", account=account)
        self.conn.execute("UPDATE transactions SET merchant_id = %s "
                          "WHERE id = %s", (merchant or self.phone, t))
        return t

    def _stores(self, payee, refs):
        self.conn.execute(
            "UPDATE bills SET raw = (raw - 'merchant_names' - "
            "'merchant_offered') || %s WHERE payee = %s",
            (jsonb({"merchant_refs": [{"id": i, "name": n} for i, n in refs],
                    "merchant_pinned": bool(refs)}), payee))

    def _account(self, member, account="card"):
        r = self.c.post(f"/api/accounts/{account}/person",
                        json={"member": member})
        self.assertEqual(r.status_code, 200, r.text)

    def _edit(self, t, *parts):
        self.conn.execute(
            "UPDATE transactions SET people_override = %s WHERE id = %s",
            (jsonb([{"member": m, "pct": p} for m, p in parts]), t))

    def _bill(self, payee="Phone Co", **params):
        r = self.c.get("/api/bills", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return next(b for b in r.json()["bills"] if b["payee"] == payee)

    def test_a_bill_paid_from_a_persons_account_shows_that_person(self):
        self._account(self.sam)
        tag = self._bill()["people_tag"]
        self.assertEqual((tag["label"], tag["members"], tag["shared"]),
                         ("Sam", [self.sam], False))
        self.assertEqual([p["name"] for p in tag["parts"]], ["Sam"])
        self.assertIn("colour", tag["parts"][0])

    def test_a_bill_paid_from_a_shared_account_shows_shared(self):
        self._account("shared")
        tag = self._bill()["people_tag"]
        self.assertEqual((tag["label"], tag["members"], tag["shared"]),
                         ("Shared", [], True))

    def test_a_hand_edited_payment_shows_its_hand_edited_person(self):
        self._account(self.sam)
        self._edit(self.paid, (self.alex, 100))
        self.assertEqual(self._bill()["people_tag"]["label"], "Alex")

    def test_the_tag_follows_the_payment_not_the_bills_store_picker(self):
        # the store rule says Sam, but this month's payment was edited to
        # Alex by hand: the tag is the truth of the payment
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": self.phone, "member": self.sam,
            "new": True})
        self.assertEqual(r.status_code, 200, r.text)
        self._edit(self.paid, (self.alex, 100))
        b = self._bill()
        self.assertEqual(b["person"], self.sam)
        self.assertEqual(b["people_tag"]["label"], "Alex")

    def test_a_split_payment_names_both_the_largest_share_first(self):
        self._edit(self.paid, (self.alex, 30), (None, 70))
        tag = self._bill()["people_tag"]
        self.assertEqual((tag["label"], tag["members"], tag["shared"]),
                         ("Shared + Alex", [self.alex], True))

    def test_two_payments_with_different_people_show_both(self):
        add_bill(self.conn, "Invented Gym", 20.0, frequency="WEEKLY",
                 next_due=self.m.replace(day=1).isoformat())
        gym = str(_merchant(self.conn, "Invented Gym"))
        self._stores("Invented Gym", [(gym, "Invented Gym")])
        first = self._pay(self.m.replace(day=1), 20.0, name="INVENTED GYM",
                          merchant=gym)
        second = self._pay(self.m.replace(day=8), 20.0, name="INVENTED GYM",
                           merchant=gym)
        self._pay(self.m - dt.timedelta(days=6), 20.0, name="INVENTED GYM",
                  merchant=gym)
        self._edit(first, (self.sam, 100))
        self._edit(second, (self.alex, 100))
        tag = self._bill("Invented Gym")["people_tag"]
        self.assertEqual(sorted(tag["members"]), sorted([self.sam, self.alex]))
        self.assertEqual(sorted(tag["label"].split(" + ")), ["Alex", "Sam"])
        self.assertFalse(tag["shared"])

    def test_a_month_with_no_payment_yet_uses_the_last_matched_payment(self):
        self.conn.execute("DELETE FROM transactions WHERE id = %s",
                          (self.paid,))
        self._edit(self.last, (self.alex, 100))
        self.assertEqual(self._bill()["people_tag"]["label"], "Alex")

    def test_a_bill_never_paid_has_no_tag(self):
        add_bill(self.conn, "Invented Water", 33.0,
                 next_due=TODAY.replace(day=28).isoformat())
        self.assertNotIn("people_tag", self._bill("Invented Water"))

    def _payroll(self):
        add_bill(self.conn, "Northwind Payroll", 2000.0, income=True,
                 next_due=TODAY.replace(day=10).isoformat())
        add_txn(self.conn, TODAY.replace(day=10), -2000.0,
                "NORTHWIND PAYROLL", primary="INCOME", account="chk")

    def test_income_has_no_tag(self):
        self._payroll()
        self.assertNotIn("people_tag", self._bill("Northwind Payroll"))

    def test_income_has_no_tag_when_its_account_is_a_persons(self):
        self._payroll()
        self._account(self.alex, "chk")
        self.assertNotIn("people_tag", self._bill("Northwind Payroll"))

    def test_below_two_people_there_is_no_tag(self):
        self._account(self.sam)
        people.archive(self.conn, self.alex)
        self.assertNotIn("people_tag", self._bill())

    def test_the_bills_history_does_not_carry_the_charges_behind_it(self):
        r = self.c.get("/api/bills/history", params={"payee": "Phone Co"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("last_match_txns", r.json()["health"] or {})

    def test_tagging_costs_the_same_statements_for_many_bills(self):
        from oikonome.web.api_bills import people_tags

        def statements(n):
            rows, paid = [], {}
            for i in range(n):
                payee = f"Invented Utility {n}-{i}"
                t = self._pay(TODAY.replace(day=2), 20.0 + i,
                              name=payee.upper())
                rows.append({"payee": payee, "income": False})
                paid[payee] = [{"txn_id": t, "amount": 20.0 + i}]
                self._edit(t, (self.sam, 100))
            seen = []
            real = self.conn.execute

            def spy(*a, **k):
                seen.append(a[0])
                return real(*a, **k)
            with unittest.mock.patch.object(self.conn, "execute", spy):
                got = people_tags(self.conn, rows, paid, {})
            self.assertEqual(len(got), n)
            self.assertTrue(all(v["label"] == "Sam" for v in got.values()))
            return len(seen)
        self.assertEqual(statements(2), statements(12))


if __name__ == "__main__":
    unittest.main()
